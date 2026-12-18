# pylint: disable=duplicate-code
# One module reads every IP Fabric table the sync needs.
# pylint: disable=too-many-lines
"""DiffSync adapter class for Ip Fabric."""

import ipaddress
from collections import Counter, defaultdict
from itertools import chain
from typing import Optional

from diffsync import ObjectAlreadyExists
from diffsync.exceptions import ObjectNotFound
from nautobot.dcim.choices import InterfaceModeChoices, InterfaceTypeChoices
from nautobot.dcim.constants import NONCONNECTABLE_IFACE_TYPES
from nautobot.dcim.models import Device
from nautobot.ipam.models import VLAN
from netutils.interface import canonical_interface_name
from netutils.mac import mac_to_format

from nautobot_ssot.integrations.ipfabric.constants import (
    CONSOLE_SERVER_PORT_FIELDS,
    DEFAULT_CABLE_STATUS,
    DEFAULT_DEVICE_ROLE,
    DEFAULT_DEVICE_STATUS,
    DEFAULT_INTERFACE_MAC,
    DEFAULT_INTERFACE_MTU,
    IP_FABRIC_USE_CANONICAL_INTERFACE_NAME,
    PSEUDO_MANAGEMENT_INTERFACE_NAME,
    STACK_MASTER_NAME,
    STACK_MEMBER_NAME,
    SYNC_IPF_DEV_TYPE_TO_ROLE,
)
from nautobot_ssot.integrations.ipfabric.diffsync import DiffSyncModelAdapters
from nautobot_ssot.integrations.ipfabric.utilities import utils as ipfabric_utils
from nautobot_ssot.integrations.ipfabric.utilities.cables import canonical_endpoints
from nautobot_ssot.integrations.ipfabric.utilities.nbutils import (
    PREFIX_VLAN_CONFLICT_CF_NAME,
    first_locations_of_vlans,
    get_run_namespace,
    normalise_mac,
    vlan_group_can_hold,
)
from nautobot_ssot.integrations.ipfabric.utilities.utils import host_route_length, parse_vlan_ranges, stack_device_name

try:
    from ipfabric import IPFClient
except ImportError:
    IPFClient = None


# What a device means by trunking every VLAN, which differs by platform.
TRUNK_ALL_VLAN_RANGES = ("1-4094", "1-4095")

device_serial_max_length = Device._meta.get_field("serial").max_length
name_max_length = VLAN._meta.get_field("name").max_length

# The kinds of interface a tunnel is configured on, by the letters their names start with. A link
# IP Fabric reports over one is a peering reached over IP, so it is not moved onto a Cable between
# the ports beneath: Junos secure, GRE, IP-IP, logical and virtual tunnels, and flexible tunnels.
TUNNEL_NAME_KINDS = frozenset({"st", "gr", "gre", "ip", "lt", "vt", "fti", "tu", "tunnel"})

# The columns of IP Fabric's FHRP group state table that carry a group's virtual addresses: one
# address each, and a list of any secondary ones.
FHRP_VIRTUAL_ADDRESS_COLUMNS = ("virtualIp", "virtualIpv6")
FHRP_SECONDARY_ADDRESSES_COLUMN = "secondaryVirtualIpAddresses"

# Marks a record whose address has no subnet of its own to report, and so may take the subnet of an
# address already resolved for its Interface. True of an FHRP virtual address, which is configured
# against a group rather than an interface. Not true of a managed address the table simply did not
# cover: there the subnet is missing data, and inferring one would write the address under a parent
# Prefix IP Fabric never reported.
INHERITS_SUBNET = "_inherits_subnet"

# Read by path: ipfabric 7.3.1, the oldest SDK release this package allows, has no attribute for it.
IPV6_MANAGED_IP_SUMMARY = "tables/addressing/ipv6-managed-ip-summary"


# Physical states that say somebody turned the port off, compared with case and punctuation stripped
# since the same state is written `adminDown`, `admin-down` and `admin down` across platforms. Never
# by substring: `errDisabled` is a fault the switch found, not a state anybody asked for.
ADMINISTRATIVELY_DOWN_L1_STATES = frozenset({"admindown", "administrativelydown", "shutdown", "disabled"})


def holdable_serial(reported):
    """Return a chassis serial Nautobot can hold, or None where there is none to record.

    None rather than an empty string, because the two mean different things to the diff. An empty
    string is a value, and reporting it would drive Nautobot's serial to empty on every run; None is
    an absence, which both adapters report so the value Nautobot holds is left alone.

    Longer than the field holds is refused rather than truncated: a serial is an identity, and a
    prefix of one names no chassis.
    """
    reported = (reported or "").strip()
    if not reported or len(reported) > device_serial_max_length:
        return None
    return reported


def bare(reported):
    """Return a reported state with its case and punctuation removed, for comparing whole."""
    return "".join(character for character in str(reported or "").lower() if character.isalnum())


def names_the_administrator(state):
    """Whether a reported state or reason says somebody turned the port off."""
    return state in ADMINISTRATIVELY_DOWN_L1_STATES or state.startswith("admin")


def admin_state_of(reported_l1, reported_reason=None):
    """Return whether an Interface is administratively enabled, or None where that cannot be read.

    Nautobot's `enabled` is whether an Interface is meant to be up, not whether it was found up. The
    physical state answers that on its own only when it names the administrator. Most platforms
    report a shut port as plain `down` and put the administrative fact in the reason instead, so a
    port that is down is only administratively down if the reason says so. Down for any other reason
    is enabled as far as Nautobot is concerned: the Interface is meant to be running and is not,
    which is an operational problem rather than an intent.

    Anything else returns None, and the caller reports it rather than asserting either way.
    """
    state = bare(reported_l1)
    if names_the_administrator(state):
        return False
    if state == "up":
        # Reachable at layer one, so whatever the reason says it is not a shut port.
        return True
    if names_the_administrator(bare(reported_reason)):
        return False
    if state == "down":
        return True
    return None


def vlan_id_of(value) -> Optional[int]:
    """Return a usable VLAN ID from whatever the switchport table reports, or None."""
    try:
        vlan_id = int(value)
    except (TypeError, ValueError):
        return None
    return vlan_id if 1 <= vlan_id <= 4094 else None


def switchport_vlans(row) -> Optional[tuple]:
    """Return the Nautobot 802.1Q mode and VLAN IDs a switchport row describes.

    Returns None where IP Fabric reports a mode with no Nautobot equivalent, which the caller
    reports rather than guessing at. A trunk carrying every VLAN is `tagged-all` rather than four
    thousand tagged VLANs, which is both what Nautobot means by it and what the device means.
    """
    mode = (row.get("mode") or "").strip().lower()
    if mode == "access":
        return InterfaceModeChoices.MODE_ACCESS, vlan_id_of(row.get("accVlan")), []
    if mode == "trunk":
        native = vlan_id_of(row.get("nativeVlan"))
        trunk = (row.get("trunkVlan") or "").strip()
        if trunk in TRUNK_ALL_VLAN_RANGES:
            return InterfaceModeChoices.MODE_TAGGED_ALL, native, []
        return InterfaceModeChoices.MODE_TAGGED, native, parse_vlan_ranges(trunk)
    return None


class IPFabricDiffSync(DiffSyncModelAdapters):  # pylint: disable=too-many-instance-attributes,too-many-public-methods
    """IPFabric adapter for DiffSync: it carries an index per table it reads ahead."""

    def __init__(self, job, sync, client: IPFClient, location_filter, *args, **kwargs):
        """Initialize the NautobotDiffSync."""
        super().__init__(*args, **kwargs)
        self.job = job
        self.sync = sync
        self.client = client
        # Resolved once addressing is read, and empty when addresses are out of scope.
        self.prefix_length_by_address = {}
        # Addresses already reported as having no subnet, so that an address on many Interfaces is
        # reported once. A job log entry is a database write, so this is I/O rather than noise.
        self._reported_missing_subnet = set()
        # Every address IP Fabric reports, indexed by the Interface it sits on.
        self.addresses_by_interface = defaultdict(list)
        # Physical states that name no admin state, counted so each is reported once for the run.
        self.unreadable_admin_states = Counter()
        # Counted rather than named, each being one per Device or per reported link: a job log entry
        # is a database write, so an estate reports these by the thousand or not at all.
        self.pseudo_management_interfaces = 0

        self.self_linking_endpoints = Counter()
        # Why each unresolved Interface type went unresolved, counted per distinct cause rather than
        # per Interface: a site reporting one unknown media string reports it on hundreds of ports,
        # and what makes the mapping improvable is the set of values, not the volume.
        self.unmappable_media_types = Counter()
        self.unnamed_interface_kinds = Counter()
        # Interfaces another table attests but `tables/inventory/interfaces` did not return,
        # counted by the letters their names start with so the kinds it omits are legible.
        self.interfaces_the_inventory_left_out = Counter()
        # Subinterfaces put in their port, and those whose port this run did not see, the second
        # counted by kind so an estate reporting units without ports is legible.
        self.subinterfaces = 0
        self.subinterfaces_without_their_port = Counter()
        # The port channel each Interface belongs to, keyed as the inventory names them.
        self.lag_by_member = {}
        self.lag_members = 0
        # Links IP Fabric reported between subinterfaces, recorded between the ports instead. A set,
        # because the matrix reports each link once from each of its two ends.
        self.links_moved_to_their_ports = set()
        # Keyed as the Interface models are, so a switchport row can be matched against it.
        self.access_vlan_by_interface = {}
        # VLAN IDs a switchport allows that this run has no VLAN for at that Location. Dropped from
        # what the source reports so the two sides agree, and reported once rather than diffed every
        # run, which is the treatment an address with no reported subnet mask already gets.
        self.unreachable_interface_vlans = defaultdict(set)
        # The managed IP rows that name a VLAN, kept from the address read for the Prefix VLANs when
        # both are in scope, so those tables are not requested twice. None when they were not read.
        self.rows_naming_a_vlan = None
        # The Nautobot name of each stack master whose name differs from its IP Fabric hostname, which
        # every other table names the stack by; see `device_name_of`.
        self.device_names = {}
        # Each stack's Device names by member number, keyed by the Virtual Chassis name, so the
        # Nautobot side can rename a stack's Devices to them before it loads.
        self.stack_device_names = {}
        # Held because a VRF is network wide while this filter is not, so a filtered run must not
        # delete the VRFs of the sites it cannot see; see `DiffSyncModelAdapters.network_wide`.
        self.location_filter = location_filter
        if location_filter:
            self.client.attribute_filters = {"siteName": ["ieq", location_filter]}
            self.job.logger.info("Applied IP Fabric Attribute Filter: %s", self.client.attribute_filters)

    def load_sites(self):
        """Add IP Fabric Location objects as DiffSync Location models.

        Loaded even when Locations are out of scope, since Devices and VLANs are their children, but
        then as tree nodes carrying placeholder attributes rather than as data to write.
        """
        sites = self.client.inventory.sites.all()
        for site in sites:
            try:
                self.add(self.location_model(site["siteName"], site_id=site["id"], status="Active"))
            except ObjectAlreadyExists:
                self.job.logger.warning(f"Duplicate Location discovered, {site}")

    def load_device_interfaces(self, device_model, device_interfaces, device_primary_ips):
        """Create and load DiffSync Interface model objects for a specific device."""
        # The pseudo interface exists only to carry a NAT management address, so with addresses out
        # of scope there is nothing for it to hold, and strict about Interfaces there is nothing this
        # side may invent. Skipped rather than passed a null address, which
        # `pseudo_management_interface` reads as "no Interface claims it", fabricating one for it.
        pseudo_interface = (
            pseudo_management_interface(device_model.name, device_interfaces, device_primary_ips)
            if self.carries_pseudo_management_interface()
            else None
        )

        if pseudo_interface:
            device_interfaces.append(pseudo_interface)
            self.pseudo_management_interfaces += 1

        device_interfaces.extend(self.interfaces_only_the_address_table_names(device_interfaces))

        # A port channel before its members, and a port before anything configured on it, so
        # whatever an Interface points at exists by the time DiffSync reaches it.
        device_interfaces.sort(
            key=lambda iface: (
                (iface.get("sn"), iface["intName"]) in self.lag_by_member,
                iface["intName"].count("."),
            )
        )

        ports = {
            canonical_interface_name(iface["intName"]) if IP_FABRIC_USE_CANONICAL_INTERFACE_NAME else iface["intName"]
            for iface in device_interfaces
        }

        for iface in device_interfaces:
            iface_name = iface["intName"]
            if IP_FABRIC_USE_CANONICAL_INTERFACE_NAME:
                iface_name = canonical_interface_name(iface_name)

            parent, lag = self.interfaces_related_to(iface, iface_name, ports)

            enabled = admin_state_of(iface.get("l1"), iface.get("reason"))
            if enabled is None:
                # Registered so the Nautobot side reports no admin state either and the value it
                # holds is left alone rather than diffed against a guess.
                self.interfaces_without_admin_state.add((self.device_name_of(iface.get("hostname")), iface_name))
                if bare(iface.get("l1")):
                    # Only a state IP Fabric actually reported. The pseudo management Interface is
                    # fabricated here, so naming IP Fabric as the source of nothing would be noise.
                    self.unreadable_admin_states[iface.get("l1")] += 1

            interface_type = ipfabric_utils.convert_media_type(iface.get("media"), iface_name)
            # Not for a subinterface under its port, which is virtual whatever its media type says.
            # Registered, it would have its type withheld on the Nautobot side while this side
            # reports it as virtual, and the difference would be diffed on every run.
            if interface_type is None and parent is None:
                # Registered so the Nautobot side reports no type either and the one it holds is
                # kept rather than overwritten with a default that reads as a real resolution.
                self.interfaces_without_a_type.add((self.device_name_of(iface.get("hostname")), iface_name))
                if iface is not pseudo_interface:
                    # Only an Interface IP Fabric actually reported. The pseudo management Interface
                    # is fabricated here, so counting it would report this adapter's own invention
                    # as a gap in the source's media types.
                    if iface.get("media"):
                        self.unmappable_media_types[iface.get("media")] += 1
                    else:
                        self.unnamed_interface_kinds[ipfabric_utils.interface_name_kind(iface_name)] += 1

            try:
                interface = self.interface(
                    name=iface_name,
                    device_name=self.device_name_of(iface.get("hostname")),
                    description=iface.get("dscr", ""),
                    enabled=enabled,
                    mac_address=(
                        mac_to_format(iface.get("mac"), "MAC_COLON_TWO").upper()
                        if iface.get("mac")
                        else DEFAULT_INTERFACE_MAC
                    ),
                    mtu=iface.get("mtu") if iface.get("mtu") else DEFAULT_INTERFACE_MTU,
                    # Nautobot accepts a parent only on a virtual Interface, which is what a
                    # subinterface is: it has no media of its own, only the port's.
                    type=(InterfaceTypeChoices.TYPE_VIRTUAL if parent is not None else interface_type),
                    parent_interface=parent,
                    lag=lag,
                    mgmt_only=iface.get("mgmt_only", False),
                    status="Active",
                    state_l1=iface.get("l1"),
                    state_l2=iface.get("l2"),
                    state_reason=iface.get("reason"),
                )
                self.add(interface)
                device_model.add_child(interface)
            except ObjectAlreadyExists:
                self.job.logger.warning(f"Duplicate Interface discovered, {iface}")
                continue
            # Addresses are their own models under the Interface. Out of scope none is reported, so
            # the Nautobot adapter reports none either and what it holds is left alone.
            if self.scope.ip_addresses:
                self.load_interface_addresses(interface, iface, iface_name, device_primary_ips)
            if self.scope.interface_vlans:
                self.note_addressed_vlan(iface, interface.device_name, iface_name)

    def interfaces_related_to(self, iface, iface_name, ports):
        """Return the names of the port an Interface is configured on and the port channel it is in.

        Either is None where there is none to set, and the counts behind the job's summary are kept
        as they are resolved.
        """
        # Only where the port is one this Device reported: the parent has to be a real Interface
        # for Nautobot to point at, and a name with a dot in it is not proof of one.
        parent = ipfabric_utils.parent_interface_name(iface_name)
        if parent is not None and parent not in ports:
            self.subinterfaces_without_their_port[ipfabric_utils.interface_name_kind(iface_name)] += 1
            parent = None
        if parent is not None:
            self.subinterfaces += 1

        lag = self.lag_by_member.get((iface.get("sn"), iface["intName"]))
        if lag is not None and IP_FABRIC_USE_CANONICAL_INTERFACE_NAME:
            lag = canonical_interface_name(lag)
        if lag is not None and parent is not None:
            # Nautobot refuses a port channel on a virtual Interface, and a subinterface is
            # one. Reported rather than silently dropped, being a shape nothing expects.
            self.job.logger.warning(
                "Not putting %s on Device %s in port channel %s, as it is configured on %s and "
                "so is virtual, which Nautobot does not allow in a port channel.",
                iface_name,
                iface.get("hostname"),
                lag,
                parent,
            )
            lag = None
        if lag is not None:
            self.lag_members += 1
        return parent, lag

    def note_addressed_vlan(self, iface, device_name, iface_name) -> None:
        """Record the VLAN the managed address table reports for an addressed Interface.

        An Interface with an address in a VLAN is in that VLAN, and the switchport table does not
        cover a routed interface such as an SVI. Read here because this is where the Interface's
        serial and its canonical name are both known.
        """
        for record in self.addresses_by_interface.get((iface.get("sn"), iface["intName"]), ()):
            vlan_id = vlan_id_of(record.get("vlanId"))
            if vlan_id is not None:
                self.access_vlan_by_interface[(device_name, iface_name)] = vlan_id
                return

    def load_lag_membership(self):
        """Index the port channel each Interface belongs to, from IP Fabric's member status table.

        The table reports one row per port channel, naming its members in a single column with each
        member's state in brackets after it. Rows carrying no members describe a port channel with
        nothing in it, which has no membership to record.
        """
        for row in self.client.technology.port_channels.member_status_table.all(
            columns=["sn", "hostname", "intName", "members"]
        ):
            serial, lag_name = row.get("sn"), row.get("intName")
            if not serial or not lag_name:
                continue
            for member in ipfabric_utils.lag_member_names(row.get("members")):
                self.lag_by_member[(serial, member)] = lag_name

    def interfaces_only_the_address_table_names(self, device_interfaces):
        """Return records for the Interfaces an address sits on that the inventory did not return.

        `tables/inventory/interfaces` is the only table this sync reads Interfaces from, and it does
        not always carry the virtual ones: an SVI, a loopback or a tunnel may be absent from it
        while the managed address table reports an address configured on it. Nothing could then
        attach that address, and the Interface was missing from Nautobot with nothing said.

        An Interface named here is not invented, which is what separates this from the pseudo
        management Interface: IP Fabric states that an address is configured on it, so the port
        exists and only the inventory is silent. The record carries no media type, no MAC and no
        state, because the only table that reports those is the one that left it out; the name is
        what the type is read from.
        """
        reported = {iface["intName"] for iface in device_interfaces}
        serials = {iface.get("sn") for iface in device_interfaces if iface.get("sn")}
        hostname = next((iface.get("hostname") for iface in device_interfaces if iface.get("hostname")), None)
        invented = []
        for (serial, interface_name), records in self.addresses_by_interface.items():
            if serial not in serials or interface_name in reported:
                continue
            self.interfaces_the_inventory_left_out[ipfabric_utils.interface_name_kind(interface_name)] += 1
            invented.append(
                {
                    "intName": interface_name,
                    "hostname": records[0].get("hostname") or hostname,
                    "sn": serial,
                    "dscr": "",
                }
            )
        return invented

    def prefix_length_of(self, record, iface_name, resolved):
        """Return the prefix length IP Fabric reports for a record's address, or None if it has none.

        Four sources, in order, so that every address resolves the same way whichever table it came
        from. The managed address table first, which is the only place IP Fabric says what subnet an
        address was configured with. Then the record's own subnet, which only the Interface this
        adapter fabricates carries, and it says so itself. Then a subnet already resolved for this
        Interface that contains the address, for a record marked `INHERITS_SUBNET`. A NAT management
        address resolves at the second rung,
        where a host route is the value rather than a fallback; whether it is carried at all is the
        separate question `strict.interfaces` answers.

        Where nothing resolves it and addresses are not among the object types this run is strict
        about, it falls back to a host route, reported once per address so that every address it was
        applied to can be found. Once per address rather than once per use, because one address can
        be on many Interfaces and a job log entry is a database write; the length is chosen per
        address anyway, so there is nothing a second report would add.
        """
        host = record["ip"]
        # One length per address rather than per device: see `prefix_lengths_by_address`.
        length = self.prefix_length_by_address.get(host)
        if length is not None:
            return length
        if record.get("net"):
            own_length = reported_prefix_length(record["net"])
            if own_length is not None:
                return own_length
        if record.get(INHERITS_SUBNET):
            containing = containing_prefix_length(host, resolved)
            if containing is not None:
                return containing
        first_sighting = host not in self._reported_missing_subnet
        self._reported_missing_subnet.add(host)
        if not self.strict.ip_addresses:
            if first_sighting:
                self.job.logger.warning(
                    "IP Fabric reports no subnet for %s, so it is synced as a host route, first seen "
                    "on Interface %s of Device %s. Select IP Addresses under Strict Objects to leave "
                    "it alone instead.",
                    host,
                    iface_name,
                    record.get("hostname"),
                )
            return host_route_length(host)
        if first_sighting and self.job.debug:
            self.job.logger.debug(
                "IP Fabric reports no subnet for %s on Interface %s of Device %s, so the address is not synced",
                host,
                iface_name,
                record.get("hostname"),
            )
        return None

    def load_interface_addresses(self, interface_model, iface, iface_name, device_primary_ips):
        """Add every address IP Fabric reports on the Interface as a model of its own.

        The management address of the Interface this adapter fabricates is not in the address table,
        since it belongs to no interface, so it is taken from the Interface record itself. Every
        other address comes from the table, which is what carries the secondary, virtual and IPv6
        ones the record does not name.
        """
        serial = iface.get("sn")
        reported = list(self.addresses_by_interface.get((serial, iface["intName"]), ()))
        # `loginIpv4` is what a release before 7.3 names it, so both keys are read.
        own_address = iface.get("primaryIp") or iface.get("loginIpv4")
        if own_address and not any(record.get("ip") == own_address for record in reported):
            reported.append({**iface, "ip": own_address})

        # Records that resolve on their own first, so one that inherits can take the length of a
        # subnet already resolved for this Interface.
        reported.sort(key=lambda record: bool(record.get(INHERITS_SUBNET)))
        resolved = {}

        for record in reported:
            host = record.get("ip")
            if not host:
                continue
            length = self.prefix_length_of(record, iface_name, resolved)
            if length is None:
                # Withheld rather than carrying a length this side does not know, so that the
                # Nautobot adapter withholds the same address and the mask it holds is left alone.
                # Written, the address would land under the wrong parent Prefix.
                self.addresses_without_a_subnet.add((self.device_name_of(iface.get("hostname")), iface_name, host))
                continue
            resolved[host] = length
            try:
                address = self.interface_address(
                    device_name=self.device_name_of(iface.get("hostname")),
                    interface_name=iface_name,
                    host=host,
                    mask_length=length,
                    is_primary=self.scope.primary_ip and host in device_primary_ips,
                    status="Active",
                )
                self.add(address)
                interface_model.add_child(address)
            except ObjectAlreadyExists:
                # One address reported twice for an Interface, which the two tables can do for a
                # virtual address that is also configured on it.
                self.job.logger.warning("Duplicate address %s discovered on Interface %s", host, iface_name)

    def device_name_of(self, hostname: Optional[str]) -> Optional[str]:
        """Return the Nautobot name of the Device IP Fabric names by a hostname.

        The same hostname except for a stack master given a name of its own by `ipfabric_stack_master_name`.
        """
        return self.device_names.get(hostname, hostname)

    def link_endpoint(self, link, side):
        """Return the "local" or "remote" side of a connectivity matrix entry as an endpoint."""
        hostname = link.get(f"{side}Host")
        interface_name = link.get(f"{side}Int")
        if not hostname or not interface_name:
            return None
        if IP_FABRIC_USE_CANONICAL_INTERFACE_NAME:
            interface_name = canonical_interface_name(interface_name)
        return self.device_name_of(hostname), interface_name

    def endpoints_are_cableable(self, *endpoints):
        """Determine whether a Cable can be synced between the given endpoints.

        Both Interfaces must have been loaded, since a Location filter or a stack member's interfaces
        being reported against its master can leave one end out of scope. Both must also be of a type
        Nautobot will cable, as `Cable.clean()` rejects the virtual and wireless types that IP Fabric
        reports tunnel links over.
        """
        for device_name, interface_name in endpoints:
            try:
                interface = self.get(self.interface, {"name": interface_name, "device_name": device_name})
            except ObjectNotFound:
                if self.job.debug:
                    self.job.logger.debug(
                        "Not syncing a Cable for %s:%s as no such Interface was loaded", device_name, interface_name
                    )
                return False
            if interface.type in NONCONNECTABLE_IFACE_TYPES:
                if self.job.debug:
                    self.job.logger.debug(
                        "Not syncing a Cable for %s:%s as Nautobot will not cable a %s Interface",
                        device_name,
                        interface_name,
                        interface.type,
                    )
                return False
        return True

    def reported_links(self):
        """Return the links the connectivity matrix describes, as canonically ordered endpoint pairs.

        A set, because the matrix reports each link once from each of its two devices and both
        reports reduce to the same pair.
        """
        links = set()
        for link in self.client.technology.interfaces.connectivity_matrix.all():
            local = self.link_endpoint(link, "local")
            remote = self.link_endpoint(link, "remote")
            if not local or not remote:
                if self.job.debug:
                    self.job.logger.debug("Skipping connectivity matrix entry with an incomplete endpoint, %s", link)
                continue
            if local == remote:
                self.self_linking_endpoints[local] += 1
                continue
            port_a, port_b = self.cabled_port_of(local), self.cabled_port_of(remote)
            if port_a == port_b:
                # Two units of one port linked to each other, which is a hairpin inside the device
                # rather than anything a Cable could run between.
                continue
            if (port_a, port_b) != (local, remote):
                self.links_moved_to_their_ports.add(canonical_endpoints(local, remote))
            links.add(canonical_endpoints(port_a, port_b))
        return links

    def cabled_port_of(self, endpoint):
        """Return the Interface a link reported on this endpoint is cabled to.

        IP Fabric reports a link between the interfaces the adjacency was seen on, which for a
        subinterface is the logical unit. No Cable lands on a unit: it runs between the ports the
        units are configured on, so a link seen on `ge-0/0/0.0` at each end is a Cable between the
        two `ge-0/0/0`. Reported on the units, the link could not be recorded at all, a unit being
        virtual and Nautobot refusing a Cable on a virtual Interface.

        Not for a tunnel. Its peer is reached over IP rather than along a Cable, so `st0.0` to
        `st0.0` is a peering, and moving it to `st0` would record a Cable that does not exist. The
        endpoint is kept, and the link goes uncabled as a virtual Interface's does.

        Only where the unit was put under a port this run loaded, which is what `parent_interface`
        already guarantees, so a link is never moved onto a port nothing reported.
        """
        device_name, interface_name = endpoint
        try:
            interface = self.get(self.interface, {"name": interface_name, "device_name": device_name})
        except ObjectNotFound:
            return endpoint
        port = interface.parent_interface
        if not port or ipfabric_utils.interface_name_kind(port).lower() in TUNNEL_NAME_KINDS:
            return endpoint
        return device_name, port

    def recordable_links(self):
        """Return the reported links Nautobot can record, which is at most one per Interface.

        An Interface terminates at most one Cable in every version this app supports. The versions
        that model breakout cables give one Cable several terminations per side; they do not give an
        Interface several Cables. IP Fabric describes a cloud subnet as a link from each Interface in
        it to the subnet, so one Interface can be reported on many links and only one can be kept.

        Taken in sorted order, so that the link kept is the same one on every run. Choosing
        differently between runs would leave each run deleting the Cable the run before it made.
        """
        taken = set()
        recordable = []
        unrecordable = defaultdict(int)
        for endpoints in sorted(self.reported_links()):
            if not self.endpoints_are_cableable(*endpoints):
                continue
            occupied = [endpoint for endpoint in endpoints if endpoint in taken]
            if occupied:
                for endpoint in occupied:
                    unrecordable[endpoint] += 1
                continue
            taken.update(endpoints)
            recordable.append(endpoints)

        for (device_name, interface_name), count in sorted(unrecordable.items()):
            self.job.logger.warning(
                "%s:%s is reported on %d further link(s), which Nautobot cannot record because an "
                "Interface terminates at most one Cable",
                device_name,
                interface_name,
                count,
            )
        return recordable

    def load_cables(self):
        """Add IP Fabric connectivity matrix entries as DiffSync Cable models."""
        for endpoint_a, endpoint_b in self.recordable_links():
            self.add(
                self.cable(
                    termination_a_device=endpoint_a[0],
                    termination_a_name=endpoint_a[1],
                    termination_b_device=endpoint_b[0],
                    termination_b_name=endpoint_b[1],
                    status=DEFAULT_CABLE_STATUS,
                )
            )

    def index_by_interface(self, record) -> None:
        """Index an address record by the Interface it sits on, where it names one.

        A record naming no Interface still decides the length chosen for its address, since that is
        resolved per address across every device reporting it; it simply cannot be attached to an
        Interface here.
        """
        interface_name = record.get("intName")
        if interface_name:
            self.addresses_by_interface[(record.get("sn"), interface_name)].append(record)

    def fhrp_addresses(self):
        """Yield the FHRP virtual addresses IP Fabric reports, as address table records.

        A virtual address is configured on the device and renders into its configuration, so it
        belongs in Nautobot alongside the interface's own addresses. Shaped like a managed address
        record so that one loader handles all three sources.

        Read from the group state table, which has a row per device, Interface and group. The group
        members table lists a group's devices as text and names no Interface.
        """
        rows = self.client.technology.fhrp.group_state.all(
            columns=["sn", "hostname", "intName", *FHRP_VIRTUAL_ADDRESS_COLUMNS, FHRP_SECONDARY_ADDRESSES_COLUMN]
        )
        for row in rows:
            addresses = [row.get(column) for column in FHRP_VIRTUAL_ADDRESS_COLUMNS]
            # The spec types this column only as an array, so anything but an address string is skipped.
            addresses += [entry for entry in row.get(FHRP_SECONDARY_ADDRESSES_COLUMN) or () if isinstance(entry, str)]
            for address in addresses:
                if not address:
                    continue
                # A virtual address has no subnet of its own in this table; it sits in the subnet of
                # the interface holding it, which the managed address tables report.
                yield {
                    "sn": row.get("sn"),
                    "hostname": row.get("hostname"),
                    "intName": row.get("intName"),
                    "ip": address,
                    INHERITS_SUBNET: True,
                }

    def load_vrfs(self):
        """Add IP Fabric VRFs as DiffSync Vrf models.

        Two tables feed this. The VRF detail table names every VRF and the route distinguisher each
        device carrying it reports, and the L3 VPN route targets table adds the targets. The VRF
        summary table is not read: it names the same VRFs but carries no route distinguisher, so the
        detail table has to be read regardless and answers both questions.
        """
        detail_rows = self.client.technology.routing.vrf_detail.all(columns=["sn", "hostname", "vrf", "rd"])
        target_rows = []
        if self.scope.route_targets:
            target_rows = self.client.technology.mpls.l3vpn_vrf_targets.all(
                columns=["sn", "hostname", "vrf", "rd", "af", "importRT", "exportRT"]
            )
        reconciled = reconcile_vrfs(detail_rows, target_rows)
        self.load_route_targets(reconciled)
        for name, attrs in reconciled.items():
            if attrs["conflict"]:
                self.job.logger.warning("%s, so none is recorded for the VRF named %s", attrs["conflict"], name)
            self.add(self.network_wide(self.vrf, name=name, status="Active", **attrs))
        if self.scope.device_vrfs:
            self.load_vrf_device_assignments(detail_rows)
        if self.scope.interface_vrfs:
            self.load_interface_vrfs()

    def load_console_server_ports(self):
        """Add the serial ports IP Fabric reports as DiffSync ConsoleServerPort models under their Device.

        Only Devices this run loaded are covered. Each Device that reports a port is recorded in
        `devices_with_console_server_ports`, so the Nautobot side compares the ports of those
        Devices and leaves every other Device's ports alone.
        """
        columns = ["hostname", "name", *(column for _, column in CONSOLE_SERVER_PORT_FIELDS.values())]
        for row in self.client.technology.serial_ports.all(columns=columns):
            device_name, port_name = self.device_name_of(row.get("hostname")), row.get("name")
            if not device_name or not port_name:
                continue
            try:
                device = self.get(self.device, {"name": device_name})
            except ObjectNotFound:
                if self.job.debug:
                    self.job.logger.debug(
                        "Not syncing the serial port %s of %s, as no such Device was loaded", port_name, device_name
                    )
                continue
            # Text, because the custom fields are text. An empty value is read as none, so a field IP
            # Fabric leaves blank compares equal to an unset custom field on the Nautobot side.
            reported = {
                attribute: (None if row.get(column) in (None, "") else str(row[column]))
                for attribute, (_, column) in CONSOLE_SERVER_PORT_FIELDS.items()
            }
            try:
                port = self.console_server_port(adapter=self, name=port_name, device_name=device_name, **reported)
                self.add(port)
            except ObjectAlreadyExists:
                self.job.logger.warning("Duplicate serial port discovered, %s:%s", device_name, port_name)
                continue
            device.add_child(port)
            self.devices_with_console_server_ports.add(device_name)

    def load_inventory_items(self):
        """Add the parts IP Fabric reports as DiffSync InventoryItem models under their Device.

        A part is named by its part name, or its part number when it has none. Two parts of the same
        model in one Device, such as a pair of optics, then share a name, which cannot identify
        either. Each of those is told apart by its serial number instead, and a part that still
        shares its name with another is skipped with a warning.

        Only Devices this run loaded are covered. Each Device that reports a part is recorded in
        `devices_with_inventory_items`, so the Nautobot side compares the items of those Devices
        and leaves every other Device's items alone.
        """

        def text(value) -> Optional[str]:
            # A blank value is read as none, so a field IP Fabric leaves blank compares equal to an
            # empty field on the Nautobot side.
            return None if value is None else str(value).strip() or None

        parts_by_device = defaultdict(list)
        rows = self.client.inventory.pn.all(
            columns=["hostname", "name", "dscr", "pid", "sn", "vid", "vendor"],
            filters={"model": ["empty", False]},
        )
        for row in rows:
            device_name = self.device_name_of(row.get("hostname"))
            base_name = text(row.get("name")) or text(row.get("pid"))
            if not device_name or not base_name:
                continue
            try:
                device = self.get(self.device, {"name": device_name})
            except ObjectNotFound:
                if self.job.debug:
                    self.job.logger.debug(
                        "Not syncing the part %s of %s, as no such Device was loaded", base_name, device_name
                    )
                continue
            parts_by_device[device_name].append((device, base_name, row))

        for device_name, parts in parts_by_device.items():
            shared = Counter(base_name for _, base_name, _ in parts)
            for device, base_name, row in parts:
                serial = text(row.get("sn"))
                name = f"{base_name} ({serial})" if shared[base_name] > 1 and serial else base_name
                vendor = text(row.get("vendor"))
                try:
                    item = self.inventory_item(
                        adapter=self,
                        name=name,
                        device_name=device_name,
                        part_id=text(row.get("pid")),
                        serial=serial,
                        # Capitalized as a Device's vendor is, so both name the same Manufacturer.
                        manufacturer_name=vendor.capitalize() if vendor else None,
                        part_description=text(row.get("dscr")),
                        part_version_id=text(row.get("vid")),
                    )
                    self.add(item)
                except ObjectAlreadyExists:
                    self.job.logger.warning("Duplicate part discovered, %s:%s", device_name, name)
                    continue
                device.add_child(item)
                self.devices_with_inventory_items.add(device_name)

    def load_interface_vlans(self):
        """Add each switchport's 802.1Q mode and VLANs as DiffSync InterfaceVlan models.

        Only Interfaces this run loaded are covered, for the reason the VRFs are: an Interface the
        sync never saw would be reported as absent from Nautobot on every run.
        """
        rows = self.client.technology.interfaces.switchport.all(
            columns=["sn", "hostname", "intName", "mode", "accVlan", "nativeVlan", "trunkVlan"]
        )
        unreadable_modes = Counter()
        for row in rows:
            device_name, interface_name = self.device_name_of(row.get("hostname")), row.get("intName")
            if not device_name or not interface_name:
                continue
            if IP_FABRIC_USE_CANONICAL_INTERFACE_NAME:
                interface_name = canonical_interface_name(interface_name)
            try:
                self.get(self.interface, {"name": interface_name, "device_name": device_name})
            except ObjectNotFound:
                if self.job.debug:
                    self.job.logger.debug(
                        "Not syncing the VLANs of %s:%s, as no such Interface was loaded",
                        device_name,
                        interface_name,
                    )
                continue
            switchport = switchport_vlans(row)
            if switchport is None:
                unreadable_modes[row.get("mode")] += 1
                continue
            mode, untagged_vid, tagged_vids = switchport
            untagged_vid, tagged_vids = self.vlans_this_run_can_reach(
                device_name, interface_name, untagged_vid, tagged_vids
            )
            try:
                self.add(
                    self.interface_vlan(
                        adapter=self,
                        device_name=device_name,
                        interface_name=interface_name,
                        mode=mode,
                        untagged_vid=untagged_vid,
                        tagged_vids=tagged_vids,
                    )
                )
            except ObjectAlreadyExists:
                self.job.logger.warning("Duplicate Interface VLAN discovered, %s:%s", device_name, interface_name)
        if self.unreachable_interface_vlans:
            dropped = sorted({vid for vids in self.unreachable_interface_vlans.values() for vid in vids})
            self.job.logger.warning(
                "Not putting %d Interfaces in the VLANs %s that their switchports allow: this run "
                "loaded no VLAN with those IDs at their Locations, which is ordinary under a "
                "Location filter. The Interfaces are synced with the VLANs that are there.",
                len(self.unreachable_interface_vlans),
                ", ".join(str(vid) for vid in dropped),
            )
        for reported_mode, count in sorted(unreadable_modes.items(), key=lambda item: str(item[0])):
            self.job.logger.warning(
                "Not syncing the VLANs of %d Interfaces, as IP Fabric reports a switchport mode of "
                "%s, which has no Nautobot equivalent.",
                count,
                reported_mode or "nothing",
            )
        self.load_addressed_interface_vlans()

    def vlans_this_run_can_reach(self, device_name, interface_name, untagged_vid, tagged_vids):
        """Drop the VLAN IDs this run has no VLAN for at the Interface's Location.

        A trunk names the VLANs the port allows, which can include one configured at another site,
        or one IP Fabric reports no VLAN row for. Nothing can point an Interface at a VLAN that is
        not there, so reporting it would leave the difference diffed on every run and never applied.
        Dropped here instead, so that both sides describe the same set and the sync settles.
        """
        try:
            device = self.get(self.device, {"name": device_name})
        except ObjectNotFound:
            return untagged_vid, tagged_vids
        location = device.location_name

        def reachable(vid):
            try:
                self.get(self.vlan, {"vid": vid, "location": location})
            except ObjectNotFound:
                self.unreachable_interface_vlans[(device_name, interface_name)].add(vid)
                return False
            return True

        kept = [vid for vid in tagged_vids if reachable(vid)]
        if untagged_vid is not None and not reachable(untagged_vid):
            untagged_vid = None
        return untagged_vid, kept

    def load_addressed_interface_vlans(self):
        """Add the VLAN an addressed Interface sits in, where no switchport row covers it.

        The switchport table describes switchports; a routed interface such as an SVI is not one,
        and the managed address table is where IP Fabric says which VLAN it is in. The switchport
        table wins where both speak, since it is the direct statement of the port's configuration.
        """
        for (device_name, interface_name), vlan_id in self.access_vlan_by_interface.items():
            try:
                self.get(self.interface_vlan, {"device_name": device_name, "interface_name": interface_name})
            except ObjectNotFound:
                pass
            else:
                continue
            try:
                self.get(self.interface, {"name": interface_name, "device_name": device_name})
            except ObjectNotFound:
                continue
            self.add(
                self.interface_vlan(
                    adapter=self,
                    device_name=device_name,
                    interface_name=interface_name,
                    mode=InterfaceModeChoices.MODE_ACCESS,
                    untagged_vid=vlan_id,
                    tagged_vids=[],
                )
            )

    def load_prefixes(self):
        """Add the networks IP Fabric reports as DiffSync Prefix models, with the Locations each is at.

        Read from the managed IP summary tables, which list each network once per site it is
        configured at. A network seen at several sites is one Prefix with several Locations, since
        the run's Namespace holds one of each network. Network wide, as a VRF is, so a run narrowed
        to one site cannot delete what the others see.

        A Location is recorded only where this run loaded a Location of that name, so a pair is never
        reported for a site the Location tree does not hold.
        """
        columns = ["net", "siteName"]
        rows = chain(
            self.client.technology.addressing.managed_ipv4_summary.all(columns=columns),
            self.client.fetch_all(IPV6_MANAGED_IP_SUMMARY, columns=columns),
        )
        by_prefix = sites_by_prefix(rows, logger=self.job.logger)
        loaded_sites = {location.name for location in self.get_all(self.location)}
        for prefix, sites in by_prefix.items():
            self.add(self.network_wide(self.prefix, prefix=prefix, status="Active"))
            for site in sorted(sites & loaded_sites):
                self.add(self.network_wide(self.prefix_location, prefix=prefix, location_name=site))
        self.load_prefix_vlans(by_prefix)
        if self.scope.host_addresses:
            self.load_host_addresses(by_prefix)
        overlapping = prefixes_overlapping_other_sites(by_prefix)
        if overlapping:
            self.job.logger.warning(
                "%d networks IP Fabric reports overlap a network it reports only at other sites, for "
                "example %s. They are synced as nested Prefixes in Namespace %s, which can "
                "hold only one of each network, so a range reused at unrelated sites reads there as "
                "one hierarchy.",
                len(overlapping),
                ", ".join(overlapping[:5]),
                get_run_namespace(),
            )

    def load_prefix_vlans(self, by_prefix):
        """Add the VLAN each loaded network is in as DiffSync PrefixVlan models.

        Read from the managed IP tables, which name the VLAN an address sits in: the rows the address
        read kept, or else a request filtered to the rows that name one. A network whose addresses
        disagree is recorded with none and the pairs they named, and the job reports how many with a
        few examples. A VLAN Nautobot already holds is named by its first Location, as the Nautobot
        adapter names it, so a VLAN at several Locations reads the same on both sides.
        """
        rows = self.rows_naming_a_vlan
        if rows is None:
            columns = ["net", "siteName", "vlanId"]
            names_a_vlan = {"vlanId": ["empty", False]}
            rows = chain(
                self.client.technology.addressing.managed_ip_ipv4.all(columns=columns, filters=names_a_vlan),
                self.client.technology.addressing.managed_ip_ipv6.all(columns=columns, filters=names_a_vlan),
            )
        agreed = {}
        for prefix, pairs in vlans_by_prefix(rows).items():
            if prefix in by_prefix:
                agreed[prefix] = agreed_prefix_vlan(pairs)
        first_locations = first_locations_of_vlans(
            (attrs["location_name"], attrs["vid"]) for attrs in agreed.values() if attrs["vid"] is not None
        )
        disagreeing = []
        for prefix, attrs in agreed.items():
            if attrs["conflict"]:
                disagreeing.append(prefix)
            else:
                attrs["location_name"] = first_locations.get(
                    (attrs["location_name"], attrs["vid"]), attrs["location_name"]
                )
            self.add(self.network_wide(self.prefix_vlan, prefix=prefix, **attrs))
        if disagreeing:
            self.job.logger.warning(
                "Not recording a VLAN for %d Prefixes, as their addresses are in different VLANs, for "
                "example %s. Each Prefix's %s custom field names the VLANs.",
                len(disagreeing),
                ", ".join(sorted(disagreeing)[:5]),
                PREFIX_VLAN_CONFLICT_CF_NAME,
            )

    def load_host_addresses(self, by_prefix):
        """Add the hosts IP Fabric discovers as DiffSync HostAddress models.

        Read from the IPv4 and IPv6 host tables. A host whose address is on an Interface IP Fabric
        reports is an interface address, and is left to that model. One reported more than once, as
        one address in two VRFs can be, keeps no DNS name or MAC address, since which host they belong
        to is not known. A host reports no mask, so it takes the length of the most specific network
        loaded here that covers it; one no network covers is counted and reported instead.
        """
        on_interfaces = {
            host_of(record["ip"])
            for records in self.addresses_by_interface.values()
            for record in records
            if record.get("ip")
        }
        rows = [
            *self.client.inventory.hosts.all(columns=["ip", "dnsName", "mac"]),
            *(
                {"ip": row.get("ipv6"), "mac": row.get("mac")}
                for row in self.client.inventory.hosts_ipv6.all(columns=["ipv6", "mac"])
            ),
        ]
        hosts = reported_hosts(rows)
        lengths = covering_lengths(hosts, by_prefix)
        uncovered = []
        for host, (dns_name, mac_address) in hosts.items():
            if host in on_interfaces:
                continue
            if host not in lengths:
                uncovered.append(host)
                continue
            self.add(
                self.network_wide(
                    self.host_address,
                    host=host,
                    mask_length=lengths[host],
                    dns_name=dns_name,
                    mac_address=mac_address,
                )
            )
        if uncovered:
            self.job.logger.warning(
                "Not syncing %d hosts IP Fabric discovers, as no network it reports covers them, for example %s.",
                len(uncovered),
                ", ".join(sorted(uncovered)[:5]),
            )

    def load_interface_vrfs(self):
        """Add the VRF each Interface is in as DiffSync InterfaceVrf models.

        Read from IP Fabric's VRF interfaces table rather than from the managed addressing it
        already reads, because an Interface can be in a VRF while carrying no address at all.

        Only Interfaces this run loaded are covered, for the reason the Device assignments are: an
        Interface the sync never saw would be reported as absent from Nautobot on every run.
        """
        rows = self.client.technology.routing.vrf_interfaces.all(columns=["sn", "hostname", "intName", "vrf"])
        for row in rows:
            device_name, interface_name, vrf_name = (
                self.device_name_of(row.get("hostname")),
                row.get("intName"),
                row.get("vrf"),
            )
            if not device_name or not interface_name or not vrf_name:
                continue
            if IP_FABRIC_USE_CANONICAL_INTERFACE_NAME:
                interface_name = canonical_interface_name(interface_name)
            try:
                self.get(self.interface, {"name": interface_name, "device_name": device_name})
            except ObjectNotFound:
                if self.job.debug:
                    self.job.logger.debug(
                        "Not syncing the VRF of %s:%s, as no such Interface was loaded",
                        device_name,
                        interface_name,
                    )
                continue
            try:
                self.add(
                    self.interface_vrf(
                        adapter=self,
                        device_name=device_name,
                        interface_name=interface_name,
                        vrf_name=vrf_name,
                    )
                )
            except ObjectAlreadyExists:
                self.job.logger.warning("Duplicate Interface VRF discovered, %s:%s", device_name, interface_name)

    def load_vrf_device_assignments(self, detail_rows):
        """Add the Devices each VRF is configured on as DiffSync VrfDeviceAssignment models.

        Only Devices this run loaded are assigned. A Location filter, or a stack member whose VRFs
        are reported against its master, can leave a hostname the VRF detail table names outside the
        run, and an assignment to a Device the sync never saw would be reported as absent from
        Nautobot on every run and never written.
        """
        unknown_devices = set()
        assigned = 0
        for vrf_name, device_name in sorted(
            {
                (row.get("vrf"), self.device_name_of(row.get("hostname")))
                for row in detail_rows
                if row.get("vrf") and row.get("hostname")
            }
        ):
            try:
                self.get(self.device, {"name": device_name})
            except ObjectNotFound:
                unknown_devices.add(device_name)
                continue
            self.add(self.vrf_device_assignment(adapter=self, vrf_name=vrf_name, device_name=device_name))
            assigned += 1

        if not unknown_devices:
            return
        if assigned:
            # Some matched, so the rest are the Devices this run does not cover, which a Location
            # filter or Sync Tagged Only is expected to leave out.
            if self.job.debug:
                self.job.logger.debug(
                    "Not syncing the VRFs IP Fabric reports on %s, as no such Devices were loaded",
                    ", ".join(sorted(unknown_devices)),
                )
            return
        # Nothing matched at all, which is not a narrowed run but a disagreement about names: the
        # VRF table reports a hostname the Device inventory does not. Reported rather than left to
        # look like a network with no VRFs on any device.
        self.job.logger.warning(
            "IP Fabric reports VRFs on %d device(s), none of which match a Device this run loaded, so "
            "no VRF will be assigned to any Device. The first few are %s",
            len(unknown_devices),
            ", ".join(sorted(unknown_devices)[:5]),
        )

    def load_route_targets(self, reconciled):
        """Add the Route Targets the reconciled VRFs name as DiffSync RouteTarget models.

        Taken from what was reconciled rather than from the table directly, so that a target only
        one device of a VRF reported is not created: that VRF records no targets at all, and a
        Route Target nothing points at would be left behind on every run.
        """
        named = set()
        for attrs in reconciled.values():
            named.update(attrs["import_targets"])
            named.update(attrs["export_targets"])
        for name in sorted(named):
            self.add(self.network_wide(self.route_target, name=name))

    def load_data(self):
        """Load shared data from IP Fabric.

        Each table is fetched only when something in scope reads it. These are the largest requests
        the job makes, so a narrowed sync should not pay to download and index a table it will never
        look at.
        """
        stacks, interfaces = defaultdict(list), defaultdict(list)
        vlans_by_location = defaultdict(list)

        if self.scope.vlans:
            for vlan in self.client.fetch_all("tables/vlan/site-summary"):
                vlans_by_location[vlan["siteName"]].append(vlan)

        # The managed address table carries the VLAN an addressed Interface sits in as well as the
        # address itself, and the switchport table does not cover a routed Interface such as an SVI.
        # So it is read for either, or an SVI's VLAN would be absent from the source while the
        # Nautobot side still reported it, and the difference would clear what an earlier run wrote.
        if self.scope.ip_addresses or self.scope.interface_vlans:
            self.load_managed_addresses()

        # Get all interfaces for devices
        if self.scope.interfaces:
            for interface in self.client.inventory.interfaces.all():
                interfaces[interface["sn"]].append(interface)
            self.load_lag_membership()

        # Get all stacks for devices. Stack membership is Device data, so it is read whatever else is
        # in scope.
        for stack in self.client.technology.platforms.stacks_members.all(
            columns=["master", "member", "memberSn", "pn", "sn"]
        ):
            stacks[stack["sn"]].append(stack)
        return vlans_by_location, stacks, interfaces

    def load_managed_addresses(self):
        """Index the managed address tables' rows by Interface, and choose each address's mask.

        No filter on `type`: a secondary address is configured on the device and renders into its
        configuration, so it belongs in Nautobot alongside the primary one. Only the columns the sync
        reads are asked for, since every row of these two unfiltered tables carries each one.
        """
        reported_addresses = []
        ip_columns = ["sn", "intName", "net", "ip", "vlanId"]
        if self.scope.prefixes:
            # The site as well, so a Prefix's VLAN is read from these rows rather than asked for again.
            ip_columns.append("siteName")
            self.rows_naming_a_vlan = []
        for table in (
            self.client.technology.addressing.managed_ip_ipv4,
            self.client.technology.addressing.managed_ip_ipv6,
        ):
            for ip_address in table.all(columns=ip_columns):
                if self.scope.ip_addresses:
                    reported_addresses.append(ip_address)
                if self.rows_naming_a_vlan is not None and ip_address.get("vlanId"):
                    self.rows_naming_a_vlan.append(ip_address)
                self.index_by_interface(ip_address)
        if self.scope.ip_addresses:
            for virtual in self.fhrp_addresses():
                self.index_by_interface(virtual)
            self.prefix_length_by_address = prefix_lengths_by_address(reported_addresses, logger=self.job.logger)

    def load(self):  # pylint: disable=too-many-locals,too-many-statements,too-many-branches
        """Load data from IP Fabric."""
        # Before anything is named, so that a format that cannot name a stack stops the run here.
        ipfabric_utils.check_stack_name_formats(STACK_MEMBER_NAME, STACK_MASTER_NAME)
        self.load_sites()
        vlans_by_location, stacks, interfaces = self.load_data()

        for location in self.get_all(self.location):
            if location.name is None:
                continue
            location_vlans = vlans_by_location.get(location.name, [])
            may_group = self.may_create("vlan_groups")
            for vlan_record in location_vlans:
                vlan_name = vlan_record.get("vlanName")
                vlan_id = vlan_record["vlanId"]
                vlan_desc = vlan_record.get("dscr")
                if not vlan_id or not 1 <= vlan_id <= 4094:
                    self.job.logger.warning(f"Not syncing VLAN, NAME: {vlan_name} due to invalid VLAN ID: {vlan_id}.")
                    continue
                description = vlan_desc if vlan_desc else f"VLAN ID: {vlan_id}"
                vlan_label = vlan_name if vlan_name else f"{vlan_record['siteName']}:{vlan_id}"
                if len(vlan_label) > name_max_length:
                    self.job.logger.warning(
                        f"Truncating the name of VLAN {vlan_id} at {vlan_record['siteName']} to the "
                        f"{name_max_length} characters Nautobot holds: {vlan_label}"
                    )
                    vlan_label = vlan_label[:name_max_length]
                # Asked per VLAN rather than per Location: a group holds one VLAN of a name, so
                # whether this one can be filed depends on the name it carries. Reported as an
                # attribute so a VLAN Nautobot already holds ungrouped is adopted, rather than the
                # group reaching only the VLANs this run creates.
                in_vlan_group = vlan_group_can_hold(vlan_record["siteName"], vlan_label, vlan_id, create=may_group)
                try:
                    vlan = self.vlan(
                        name=vlan_label,
                        location=vlan_record["siteName"],
                        vid=vlan_id,
                        status="Active",
                        description=description,
                        in_vlan_group=in_vlan_group,
                    )
                    self.add(vlan)
                    location.add_child(vlan)
                except ObjectAlreadyExists:
                    self.job.logger.warning(
                        f"Duplicate VLAN discovered at {vlan_record['siteName']}: VLAN ID {vlan_id}"
                    )
            for device in self.client.devices.by_site.get(location.name, []):
                base_args = {
                    "diffsync": self,
                    "location_name": device.site,
                    "model": device.model or f"Default-{device.vendor}",
                    "vendor": device.vendor.capitalize(),
                    "role": device.dev_type or DEFAULT_DEVICE_ROLE if SYNC_IPF_DEV_TYPE_TO_ROLE else None,
                    "status": DEFAULT_DEVICE_STATUS,
                    "platform": device.family,
                }
                base_args["unique_serial"] = device.sn
                if self.scope.software_versions:
                    # A Software Version needs a Platform, which comes from the family, so a Device
                    # with no family has no version to report.
                    base_args["software_version"] = (device.version or None) if device.family else None
                if self.scope.software_images:
                    # An image belongs to a Software Version, so there is none to report without one.
                    base_args["software_image"] = (
                        ipfabric_utils.software_image_name(device.image) if base_args["software_version"] else None
                    )
                if device.sn not in stacks:
                    # `snHw` rather than `sn`: Nautobot documents `serial` as the chassis serial,
                    # while `sn` is the key IP Fabric identifies the Device by. The latter goes to a
                    # custom field, so neither is lost and each is where it belongs.
                    args = base_args.copy()
                    args["name"] = device.hostname
                    args["serial_number"] = holdable_serial(device.sn_hw)
                    member_devices = [args]
                else:
                    # member with the lowest member number will be considered master,
                    # and vc_priority and vc_position will both be derived from the member field,
                    # as the role field will depend on operational state and not config,
                    # and this will cause uneccessary diffs.
                    stack_members = stacks[device.sn]
                    stack_members.sort(key=lambda x: x["member"])
                    member_devices = []
                    for index, member in enumerate(stack_members):
                        # using `or` syntax in case memberSn is defined as None
                        member_sn = member.get("memberSn") or ""
                        args = base_args.copy()
                        if pn := member.get("pn"):
                            args["model"] = pn
                        args.update(
                            {
                                # Each member is its own chassis, so the member's serial is the
                                # chassis serial for it. The stack's `snHw` describes the master.
                                "serial_number": holdable_serial(member_sn),
                                "name": stack_device_name(STACK_MEMBER_NAME, device.hostname, member.get("member")),
                                "vc_name": device.hostname,
                                "vc_master": False,
                                "vc_priority": member.get("member"),
                                "vc_position": member.get("member"),
                            }
                        )
                        if index == 0:
                            args.update(
                                {
                                    "name": stack_device_name(STACK_MASTER_NAME, device.hostname, member.get("member")),
                                    "vc_master": True,
                                }
                            )
                        member_devices.append(args)
                    # The master is the first member, and the stack's hostname names it in every other table.
                    if member_devices[0]["name"] != device.hostname:
                        self.device_names[device.hostname] = member_devices[0]["name"]
                    # By number, as Nautobot holds a Device's position, where IP Fabric reports a string.
                    self.stack_device_names[device.hostname] = {
                        int(dev["vc_position"]): dev["name"] for dev in member_devices
                    }

                for index, dev in enumerate(member_devices):
                    if self.scope.software_versions and dev["software_version"] is None:
                        self.devices_without_a_software_version.add(dev["name"])
                    if self.scope.software_images and dev["software_image"] is None:
                        self.devices_without_a_software_image.add(dev["name"])
                    if dev["serial_number"] is None:
                        # Registered under the name the Device is written with, which the master of
                        # a stack takes only after its member name has been replaced above. The
                        # Nautobot side reports no serial for these, so the one it holds is left
                        # alone rather than driven to empty on every run.
                        self.devices_without_a_hardware_serial.add(dev["name"])
                    try:
                        device_model = self.device(**dev)
                        self.add(device_model)
                        location.add_child(device_model)
                        if index == 0 and self.scope.interfaces:
                            self.load_device_interfaces(
                                device_model,
                                interfaces.get(device.sn, []),
                                primary_addresses_of(device),
                            )
                    except ObjectAlreadyExists:
                        self.job.logger.warning(f"Duplicate Device discovered, {device.model_dump()}")

        if self.scope.console_server_ports:
            self.load_console_server_ports()

        if self.scope.inventory_items:
            self.load_inventory_items()

        if self.scope.cables:
            self.load_cables()
            if self.links_moved_to_their_ports:
                self.job.logger.info(
                    "Recording %d links IP Fabric reports between subinterfaces as Cables between the "
                    "ports they are configured on, a Cable landing on a port rather than on a unit.",
                    len(self.links_moved_to_their_ports),
                )

        if self.scope.vrfs:
            self.load_vrfs()

        if self.scope.interface_vlans:
            self.load_interface_vlans()
        if self.scope.prefixes:
            self.load_prefixes()

        # Read only while loading, and it holds a record per address, so it is not carried into the
        # diff and sync phases where both adapters' models are already resident.
        self.addresses_by_interface.clear()
        self.access_vlan_by_interface.clear()

        if self.pseudo_management_interfaces:
            self.job.logger.info(
                "Fabricated a pseudo management Interface for %d Devices, each reached on an address "
                "no Interface IP Fabric reports carries.",
                self.pseudo_management_interfaces,
            )

        if self.devices_without_a_hardware_serial:
            self.job.logger.warning(
                "IP Fabric reports no chassis serial for %d Devices, or one longer than the %d "
                "characters Nautobot holds, so the serial Nautobot has for them is left alone. A "
                "Device with no chassis, such as a virtual one, has none to report. The serial IP "
                "Fabric identifies each Device by is recorded as IPFabric Unique Serial Number "
                "whether or not a chassis serial was reported.",
                len(self.devices_without_a_hardware_serial),
                device_serial_max_length,
            )

        for (device_name, interface_name), count in sorted(self.self_linking_endpoints.items()):
            self.job.logger.warning(
                "Skipped %d connectivity matrix entries that link %s:%s to itself.",
                count,
                device_name,
                interface_name,
            )

        for reported_state, count in sorted(self.unreadable_admin_states.items(), key=lambda item: str(item[0])):
            self.job.logger.warning(
                "IP Fabric reports a physical state of %s for %d Interfaces, which names no "
                "administrative state, so whether Nautobot has them enabled is left alone.",
                reported_state,
                count,
            )

        for reported_media, count in sorted(self.unmappable_media_types.items(), key=lambda item: str(item[0])):
            self.job.logger.warning(
                "IP Fabric reports a media type of %s for %d Interfaces, which names no Nautobot "
                "Interface type, so the type Nautobot holds for them is left alone.",
                reported_media,
                count,
            )

        for kind, count in sorted(self.unnamed_interface_kinds.items(), key=lambda item: str(item[0])):
            self.job.logger.warning(
                "IP Fabric reports no media type for %d Interfaces named %s, and that name implies "
                "no Nautobot Interface type either, so the type Nautobot holds for them is left "
                "alone.",
                count,
                f"{kind}..." if kind else "with no leading letters",
            )

        for kind, count in sorted(self.interfaces_the_inventory_left_out.items(), key=lambda item: str(item[0])):
            self.job.logger.warning(
                "Syncing %d Interfaces named %s that IP Fabric's interface inventory did not "
                "return, having reported an address configured on each. The inventory is the only "
                "table this sync reads Interfaces from, and it does not always carry the virtual "
                "ones.",
                count,
                f"{kind}..." if kind else "with no leading letters",
            )

        if self.addresses_without_a_subnet:
            self.job.logger.warning(
                "Not syncing %d Interface addresses because IP Fabric reports no usable subnet for "
                "them. Enable debug logging to see which addresses those were.",
                len(self.addresses_without_a_subnet),
            )


def primary_addresses_of(device):
    """Return the addresses IP Fabric logs in to the Device on, as host strings.

    These are the addresses Nautobot records as the Device's primary ones. `loginIpv4` and
    `loginIpv6` are reported separately, so a dual stack Device names one of each and Nautobot can
    carry a `primary_ip4` and a `primary_ip6` rather than only whichever came first. `loginIp` is the
    older single column, read where the newer two are absent. SDK 8 dropped it from the Device model,
    so it is read only where the SDK still has it.

    Each is expected to be among the addresses the Interfaces already reported, which is where its
    prefix length comes from; marking one primary does not resolve an address of its own. The
    exception is an address reached through NAT, which belongs to no interface at all and is what
    `pseudo_management_interface` exists for.
    """
    hosts = {str(address) for address in (device.login_ipv4, device.login_ipv6) if address}
    if hosts:
        return hosts
    login_ip = getattr(device, "login_ip", None)
    return {str(login_ip.ip)} if login_ip else set()


def pseudo_management_interface(hostname, device_interfaces, device_primary_ips):
    """Return a dict for a non-existing interface for a NAT management address.

    Fabricated only for a primary address no Interface reports, since every other one is already
    carried by the Interface holding it. Where more than one is unreported the first is carried, as
    the record describes a single address; a Device reached through NAT on both IP versions is not
    something IP Fabric has been seen to report.
    """
    reported = {iface.get("primaryIp") for iface in device_interfaces}
    unreported = sorted(device_primary_ips - reported)
    if not unreported:
        return None
    device_primary_ip = unreported[0]
    return {
        "hostname": hostname,
        "intName": PSEUDO_MANAGEMENT_INTERFACE_NAME,
        "dscr": "pseudo interface for NAT IP address",
        "primaryIp": device_primary_ip,
        # Declared here rather than recognised by name in `prefix_length_of`. A NAT address belongs
        # to no interface, so the managed address table reports no subnet for it and a host route is
        # the whole of it: the value, not a fallback. Known for certain where the dict is built.
        "net": f"{device_primary_ip}/{host_route_length(device_primary_ip)}",
        "type": "virtual",
        "mgmt_only": True,
    }


def containing_prefix_length(host, resolved):
    """Return the length of the subnet among `resolved` that contains `host`, or None.

    An FHRP virtual address has no subnet of its own in the FHRP tables. It sits in the subnet of the
    interface holding it, so the length is taken from whichever of that Interface's own addresses
    covers it. The narrowest is chosen, matching how Nautobot parents an address.
    """
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return None
    lengths = []
    for sibling, length in resolved.items():
        try:
            network = ipaddress.ip_network(f"{sibling}/{length}", strict=False)
        except ValueError:
            continue
        if address in network:
            lengths.append(length)
    return max(lengths) if lengths else None


def reported_prefix_length(net):
    """Return the prefix length of a subnet IP Fabric reported, or None if it did not report one.

    A value that does not parse is not a subnet an address can be described with. The caller reports
    and skips it rather than raising: one unusable row would otherwise end the job while it was still
    reading, losing every address that was fine.

    Either IP version is accepted. The length is what the sync records, so a v6 prefix needs no
    conversion into a v4 netmask to be usable.

    Whether the subnet contains the address it was reported for is not checked here. That is a
    different kind of wrong data, and one this sync has no better answer for than the mask itself.
    """
    try:
        return ipaddress.ip_network(net, strict=False).prefixlen
    except ValueError:
        return None


def prefix_lengths_by_address(reported_addresses, logger):
    """Return one prefix length per address, the narrowest of those reported for it.

    IP Fabric indexes addressing by serial number and so describes a subnet per device. An address
    on two devices can therefore be reported in two subnets, while Nautobot holds one mask per
    address, so two Interfaces sharing an address cannot each carry the mask reported for them. One
    mask is chosen here, for every Interface holding that address, so that the two sides agree.

    The narrowest report is the one chosen, because it agrees with the address's parent: Nautobot
    parents an address to the most specific Prefix containing it. A fixed rule rather than the order
    IP Fabric answers in, which is not guaranteed.

    A length rather than a netmask, so that the same choice serves an IPv6 address as an IPv4 one.

    Every record is folded in, whichever device reported it. Grouping them per device first would
    hide one device reporting the same address in two subnets, which is as much a disagreement worth
    naming as two devices doing so.
    """
    lengths = {}
    contested = set()
    unusable = set()
    for record in reported_addresses:
        address = record.get("ip")
        if not address or not record.get("net"):
            continue
        length = reported_prefix_length(record["net"])
        if length is None:
            unusable.add(record["net"])
            continue
        if address in lengths and lengths[address] != length:
            contested.add(address)
        lengths[address] = max(length, lengths.get(address, 0))
    if unusable:
        # Per distinct value rather than per row: the table holds a record per device, so a column
        # the appliance fills wrongly is one problem reported once, not once per device.
        logger.warning(
            "IP Fabric reports %d subnet values that are not usable subnets: %s",
            len(unusable),
            ", ".join(repr(net) for net in sorted(unusable, key=str)),
        )
    for address in sorted(contested):
        logger.warning(
            "IP Fabric reports %s in more than one subnet, so its Interfaces cannot each carry "
            "the mask reported for them; using the narrowest, /%d",
            address,
            lengths[address],
        )
    return lengths


def sites_by_prefix(rows, logger):
    """Return the sites IP Fabric reports each network at, keyed by the network in CIDR notation.

    Normalised through `ipaddress`, so that the key is the form both adapters write and a network
    reported with host bits set is the network it names. A row naming no network, or one that is not
    a network at all, is skipped, and the second is reported.
    """
    by_prefix = defaultdict(set)
    for row in rows:
        net = row.get("net")
        if not net:
            continue
        try:
            prefix = ipaddress.ip_network(net, strict=False).with_prefixlen
        except ValueError:
            logger.warning("Not syncing a Prefix of %s, as IP Fabric reports it and it is not a network", net)
            continue
        by_prefix[prefix].add(row.get("siteName"))
    return {prefix: {site for site in sites if site} for prefix, sites in by_prefix.items()}


def vlans_by_prefix(rows):
    """Return the site and VLAN ID pairs IP Fabric reports each network's addresses in.

    Keyed as `sites_by_prefix` keys a network. A row with no network, no site or no usable VLAN ID
    is skipped; `sites_by_prefix` already reported anything that is not a network.
    """
    by_prefix = defaultdict(set)
    for row in rows:
        vlan_id = vlan_id_of(row.get("vlanId"))
        site = row.get("siteName")
        if vlan_id is None or not site or not row.get("net"):
            continue
        try:
            prefix = ipaddress.ip_network(row["net"], strict=False).with_prefixlen
        except ValueError:
            continue
        by_prefix[prefix].add((site, vlan_id))
    return dict(by_prefix)


def agreed_prefix_vlan(pairs):
    """Return the PrefixVlan attributes for the site and VLAN ID pairs a network's addresses name.

    One pair is the Prefix's VLAN. More than one leaves it without a VLAN and names them all as the
    conflict, since Nautobot holds one VLAN per Prefix and choosing one would be a guess.
    """
    if len(pairs) == 1:
        site, vlan_id = next(iter(pairs))
        return {"vid": vlan_id, "location_name": site, "conflict": ""}
    named = ", ".join(f"VLAN {vlan_id} at {site}" for site, vlan_id in sorted(pairs))
    return {"vid": None, "location_name": None, "conflict": f"IP Fabric reports this network in {named}"}


def host_of(address: str) -> str:
    """Return an address's host in the form `ipaddress` prints it, dropping any mask."""
    return str(ipaddress.ip_address(str(address).split("/", maxsplit=1)[0]))


def reported_hosts(rows):
    """Return each host address IP Fabric reports, with its DNS name and normalised MAC address.

    An address reported more than once keeps neither, since which of its hosts they describe is not
    known. A row whose address is not one is skipped.
    """
    details = {}
    times_reported = Counter()
    for row in rows:
        try:
            host = host_of(row.get("ip") or "")
        except ValueError:
            continue
        times_reported[host] += 1
        details[host] = ((row.get("dnsName") or "").strip(), normalise_mac(row.get("mac")))
    return {host: ("", "") if times_reported[host] > 1 else pair for host, pair in details.items()}


def covering_lengths(hosts, prefixes):
    """Return, for each host, the length of the most specific of the given networks that covers it."""
    networks = {ipaddress.ip_network(prefix) for prefix in prefixes}
    lengths = {}
    for host in hosts:
        address = ipaddress.ip_address(host)
        for length in range(address.max_prefixlen, -1, -1):
            if ipaddress.ip_network(f"{host}/{length}", strict=False) in networks:
                lengths[host] = length
                break
    return lengths


def prefixes_overlapping_other_sites(by_prefix):
    """Return the networks that contain, or sit inside, a network reported at none of the same sites.

    Nesting among the networks of one site is the ordinary shape of an address plan. Nesting between
    networks that share no site is more often the same range used twice, which one Namespace cannot
    tell apart. Each network's supernets are looked up rather than every pair compared, so this is
    linear in the number of networks.
    """
    networks = {prefix: ipaddress.ip_network(prefix) for prefix in by_prefix}
    overlapping = set()
    for prefix, network in networks.items():
        for length in range(network.prefixlen - 1, -1, -1):
            supernet = network.supernet(new_prefix=length).with_prefixlen
            if supernet in by_prefix and not by_prefix[supernet] & by_prefix[prefix]:
                overlapping.update((prefix, supernet))
    return sorted(overlapping, key=lambda prefix: (networks[prefix].version, networks[prefix]))


def agreed_targets(by_device):
    """Return the one set of route targets every device reported, and whether they disagreed.

    The targets come back empty where the devices disagreed, since there is then no one set to
    record for the VRF.
    """
    reported = {frozenset(targets) for targets in by_device.values()}
    if len(reported) > 1:
        return [], True
    return sorted(next(iter(reported), frozenset())), False


def reconcile_vrfs(detail_rows, target_rows):  # pylint: disable=too-many-locals
    """Return the network wide value of each VRF's attributes, keyed by VRF name.

    IP Fabric reports a route distinguisher per device and route targets per device and address
    family, while Nautobot holds one of each per VRF. Where every device carrying a VRF reports the
    same value, that value is the VRF's. Where they disagree the network is misconfigured, and the
    disagreement is recorded rather than one report being picked arbitrarily: a VRF silently
    carrying one device's route distinguisher is worse than one carrying none and saying why.

    The two are reconciled independently, so a VRF whose devices agree on its route distinguisher
    but not on its route targets still records the route distinguisher.

    Address families are combined rather than reconciled against each other, because Nautobot holds
    one set of targets per VRF: a device importing one target for IPv4 and another for IPv6 imports
    both.

    The detail table names every VRF and its route distinguisher on each device carrying it, and the
    L3 VPN route targets table adds the targets. The latter is empty where route targets are out of
    scope, which leaves every VRF reporting none of them.
    """
    route_distinguishers = defaultdict(set)
    imports, exports = defaultdict(dict), defaultdict(dict)
    names = set()

    for row in chain(detail_rows, target_rows):
        if name := row.get("vrf"):
            names.add(name)
            if rd := row.get("rd"):
                route_distinguishers[name].add(rd)

    for row in target_rows:
        name = row.get("vrf")
        if not name:
            continue
        # Keyed by serial number rather than hostname, since two sites may hold a device of one name
        # and the reports of each are their own.
        device = row.get("sn") or row.get("hostname")
        imports[name].setdefault(device, set()).update(row.get("importRT") or ())
        exports[name].setdefault(device, set()).update(row.get("exportRT") or ())

    reconciled = {}
    for name in sorted(names):
        conflicts = []
        reported_rds = route_distinguishers.get(name, set())
        if len(reported_rds) > 1:
            conflicts.append("route distinguisher")
            route_distinguisher = None
        else:
            route_distinguisher = next(iter(reported_rds), None)

        import_targets, imports_disagree = agreed_targets(imports.get(name, {}))
        export_targets, exports_disagree = agreed_targets(exports.get(name, {}))
        if imports_disagree or exports_disagree:
            conflicts.append("route targets")

        conflict = f"IP Fabric's devices disagree about this VRF's {' and '.join(conflicts)}" if conflicts else ""
        reconciled[name] = {
            "rd": route_distinguisher,
            "import_targets": import_targets,
            "export_targets": export_targets,
            "conflict": conflict,
        }
    return reconciled
