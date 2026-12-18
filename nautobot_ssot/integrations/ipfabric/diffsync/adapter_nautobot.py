# pylint: disable=duplicate-code
# pylint: disable=too-many-arguments
# Load method is packed with conditionals  #  pylint: disable=too-many-branches
# The adapter carries the job's options  #  pylint: disable=too-many-instance-attributes
# One module loads every synced model  #  pylint: disable=too-many-lines
"""DiffSync adapter class for Nautobot as source-of-truth."""

import ipaddress
from collections import defaultdict
from typing import Any, ClassVar, Dict, List, Optional, Tuple

from diffsync import Adapter
from diffsync.exceptions import ObjectAlreadyExists, ObjectNotFound
from django.core.exceptions import ValidationError
from django.db import Error as DjangoBaseDBError
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError, Q
from nautobot.core.choices import ColorChoices
from nautobot.dcim.models import Cable, Device, Location
from nautobot.extras.models import Tag
from nautobot.ipam.models import VLAN, VRF, Interface, IPAddress, Prefix, RouteTarget, VRFDeviceAssignment
from netutils.mac import mac_to_format

import nautobot_ssot.integrations.ipfabric.utilities.cables as tonb_cables
import nautobot_ssot.integrations.ipfabric.utilities.nbutils as tonb_utils
from nautobot_ssot.integrations.ipfabric.bulk_writes import PendingWrites
from nautobot_ssot.integrations.ipfabric.constants import (
    CONSOLE_SERVER_PORT_FIELDS,
    DEFAULT_INTERFACE_MAC,
    DEFAULT_INTERFACE_MTU,
    DEVICE_UNIQUE_SERIAL_CF_NAME,
    INTERFACE_L1_CF_NAME,
    INTERFACE_L2_CF_NAME,
    INTERFACE_REASON_CF_NAME,
    INVENTORY_ITEM_CUSTOM_FIELDS,
    PSEUDO_MANAGEMENT_INTERFACE_NAME,
    SAFE_DELETE_IPADDRESS_STATUS,
    SAFE_DELETE_PREFIX_STATUS,
    SAFE_DELETE_TAG_NAME,
    SYNC_IPF_DEV_TYPE_TO_ROLE,
    SYNCED_TAG_NAME,
)
from nautobot_ssot.integrations.ipfabric.diffsync import DiffSyncModelAdapters
from nautobot_ssot.integrations.ipfabric.diffsync.unreported_sites import shield_unreported_sites
from nautobot_ssot.integrations.ipfabric.utilities.utils import job_scoped_cache

# How many objects to delete per statement. Django walks the relations of a whole batch once, so
# larger batches cost fewer queries, at the price of a longer `IN` list and a wider lock.
DELETE_BATCH_SIZE = 1000

# The order `sync_complete` deletes the groupings in, children before whatever they hang off: a
# Cable terminates on an Interface and an IP Address sits on one, so both go before the Interface,
# and an Interface before its Device. `safe_delete` derives the grouping from the object's class
# name, so a model added later lands in a grouping nothing here names; those are drained last and
# reported, rather than accumulating unread as `_ipaddress` and `_cable` did.
#
# VRFs come after the Interfaces and Devices that may point at one, and Route Targets after the VRFs
# that name them. Assignments come before both ends they join, which Nautobot would otherwise cascade
# away underneath them.
DELETE_ORDER = (
    "_cable",
    "_ipaddress",
    # After the addresses, since Nautobot will not delete a Prefix that still holds any.
    "_prefix",
    "_vlan",
    "_interface",
    "_consoleserverport",
    "_inventoryitem",
    "_vrfdeviceassignment",
    "_device",
    "_location",
    "_vrf",
    "_routetarget",
)

# How many rows bulk mode will hold before writing them. Without a ceiling a sync of a hundred
# thousand Interfaces would keep every one of them, and their addresses, in memory until the end.
PENDING_WRITE_HIGH_WATER = 5000


def network_order(prefix: str):
    """Sort key putting networks in address order, IPv4 before IPv6, since the two do not compare."""
    network = ipaddress.ip_network(prefix)
    return network.version, network


def delete_objects(queued_deletions: List, logger):
    """Delete the queued objects, given as `(model, pk)` pairs, in as few statements as they allow.

    Deleting one at a time makes Django walk that object's relations and issue its own statements;
    deleting a batch walks them once. A batch Nautobot refuses is retried an object at a time, so one
    protected object neither takes the rest with it nor goes unreported.
    """
    by_model = defaultdict(list)
    for model, pk in queued_deletions:
        by_model[model].append(pk)

    for model, pks in by_model.items():
        for start in range(0, len(pks), DELETE_BATCH_SIZE):
            batch = pks[start : start + DELETE_BATCH_SIZE]
            try:
                # Its own savepoint, so a refused batch leaves the transaction usable. Not under
                # deferred change logging, which on Nautobot 3.2 cannot record a delete of anything
                # taggable; see `change_logging_not_deferred`.
                with transaction.atomic():
                    model.objects.filter(pk__in=batch).delete()
            except IntegrityError:
                delete_objects_one_at_a_time([(model, pk) for pk in batch], logger=logger)


def delete_objects_one_at_a_time(queued_deletions: List, logger):
    """Delete the queued `(model, pk)` pairs individually, naming each one Nautobot refuses."""
    for model, pk in queued_deletions:
        try:
            with transaction.atomic():
                model.objects.filter(pk=pk).delete()
        except ProtectedError:
            logger.warning("Deletion failed protected object", extra={"object": f"{model.__name__} {pk}"})
        except IntegrityError:
            logger.warning(f"Deletion failed due to IntegrityError with {model.__name__} {pk}")


class NautobotDiffSync(DiffSyncModelAdapters):  # pylint: disable=too-many-public-methods
    """Nautobot adapter for DiffSync."""

    _vlan: ClassVar[Any] = VLAN
    _device: ClassVar[Any] = Device
    _location: ClassVar[Any] = Location
    _interface: ClassVar[Any] = Interface

    def __init__(
        self,
        job,
        sync,
        sync_ipfabric_tagged_only: bool,
        location_filter: Optional[Location],
        *args,
        bulk_write_mode: bool = False,
        stack_device_names: Optional[Dict[str, Dict[int, str]]] = None,
        **kwargs,
    ):
        """Initialize the NautobotDiffSync.

        `stack_device_names` holds each stack's Device names by member number, keyed by its Virtual
        Chassis name, as the IP Fabric adapter names them. See `rename_stack_devices`.
        """
        super().__init__(*args, **kwargs)
        self.stack_device_names = stack_device_names or {}
        self.job = job
        self.sync = sync
        self.sync_ipfabric_tagged_only = sync_ipfabric_tagged_only
        self.location_filter = location_filter
        # Present only in bulk write mode, so that whether writes are batched is one fact rather
        # than two. Passed in rather than set on the class, so two runs in one worker cannot see
        # each other's choice.
        self.pending = PendingWrites(job.logger) if bulk_write_mode else None
        # Per adapter rather than per class, so that a run which fails before `sync_complete` cannot
        # leave objects queued for a later run in the same worker to delete.
        self.objects_to_delete = defaultdict(list)
        # Placeholder Interfaces found while strict about Interfaces, reported once loading is done.
        self.placeholder_interfaces = []
        self.ssot_tag = tonb_utils.get_or_create_tag_object(
            tag_name=SYNCED_TAG_NAME,
            tag_color=ColorChoices.COLOR_LIGHT_GREEN,
            description="Object synced at some point from IPFabric to Nautobot",
            app_label="dcim",
            model="device",
            logger=self.job.logger,
        )
        self.safe_delete_tag = tonb_utils.get_or_create_tag_object(
            tag_name=SAFE_DELETE_TAG_NAME,
            tag_color=ColorChoices.COLOR_RED,
            description="Safe Delete Mode tag to flag an object, but not delete from Nautobot.",
            app_label="dcim",
            model="device",
            logger=self.job.logger,
        )

    def sync_complete(self, source: Adapter, *args, **kwargs):
        """Clean up function for DiffSync sync.

        Once the sync is complete, this function runs deleting any objects
        from Nautobot that need to be deleted in a specific order.

        Args:
            source (Adapter): DiffSync Adapter
        """
        try:
            # Deletion reads objects back from the database, so anything bulk mode has queued has to
            # be written before it runs.
            self.flush_pending_writes()

            unordered = sorted(set(self.objects_to_delete) - set(DELETE_ORDER))
            if unordered:
                self.job.logger.warning(
                    "Deleting %s after everything else, as no order is declared for them. Add them to "
                    "`DELETE_ORDER` so they are removed before whatever they hang off.",
                    ", ".join(unordered),
                )
            for grouping in (*DELETE_ORDER, *unordered):
                if not self.safe_delete_mode:
                    delete_objects(self.objects_to_delete[grouping], logger=self.job.logger)
                self.objects_to_delete[grouping] = []
        finally:
            # Thread local, so on a long lived worker these hold what this run cached until something
            # empties them. Emptied even when the writes above fail, so that a failure cannot hand a
            # later run objects whose rows were rolled back.
            job_scoped_cache.clear_all()
        self.report_safe_delete_tally()
        self.report_prefix_findings()
        self.report_objects_of_another_tenant()
        return super().sync_complete(source, *args, **kwargs)

    def report_prefix_findings(self):
        """Report what strictness held back, and the Locations and VLANs no Prefix could be recorded at."""
        if self.prefixes_not_created:
            self.job.logger.warning(
                "Not creating %d Prefixes IP Fabric reports, as Nautobot holds none of them and this run "
                "is strict about Prefixes: %s",
                len(self.prefixes_not_created),
                ", ".join(sorted(self.prefixes_not_created, key=network_order)),
            )
            self.prefixes_not_created.clear()
        if self.addresses_outside_every_prefix:
            self.job.logger.warning(
                "Not syncing %d addresses, as no Prefix Nautobot holds covers them and this run is "
                "strict about Prefixes: %s",
                len(self.addresses_outside_every_prefix),
                ", ".join(sorted(self.addresses_outside_every_prefix)),
            )
            self.addresses_outside_every_prefix.clear()
        for location_name, count in sorted(self.prefix_locations_not_found.items()):
            self.job.logger.warning(
                "Not recording %d Prefixes at the Location named %s, as Nautobot holds no Location of that name.",
                count,
                location_name,
            )
        self.prefix_locations_not_found.clear()
        for (location_name, vid), count in sorted(self.prefix_vlans_not_found.items()):
            self.job.logger.warning(
                "Not recording VLAN %d at %s on %d Prefixes, as Nautobot holds no such VLAN.",
                vid,
                location_name,
                count,
            )
        self.prefix_vlans_not_found.clear()

    def report_objects_of_another_tenant(self):
        """Report the objects not touched because they belong to another Tenant, once per model."""
        for model_name, names in sorted(self.objects_of_another_tenant.items()):
            self.job.logger.warning(
                "Not syncing %d %s IP Fabric reports, as they belong to a Tenant other than %s: %s",
                len(names),
                model_name,
                self.tenant,
                ", ".join(sorted(names)),
            )
        self.objects_of_another_tenant.clear()

    def report_safe_delete_tally(self):
        """Report what Safe Delete Mode did, one line per object type and outcome."""
        for (model_name, outcome), count in sorted(self.safe_delete_tally.items()):
            self.job.logger.warning("%d %s objects %s.", count, model_name, outcome)
        self.safe_delete_tally.clear()

    def flush_pending_writes_if_full(self) -> None:
        """Write the queue if it has grown past what is worth holding in memory.

        Called once a model has finished its own work, which is the only safe point: a queue flushed
        part way through an operation would miss whatever that operation went on to set, such as a
        Device's virtual chassis fields.
        """
        if len(self.pending) >= PENDING_WRITE_HIGH_WATER:
            self.flush_pending_writes()

    def load_interfaces(self, device_record: Device, diffsync_device):
        """Import a single Nautobot Interface object as a DiffSync Interface model."""
        for interface_record in device_record.interfaces.all():
            if interface_record.name == PSEUDO_MANAGEMENT_INTERFACE_NAME and (
                not self.carries_pseudo_management_interface()
            ):
                # The IP Fabric adapter only fabricates this Interface to carry a NAT management
                # address, and reports none either with addresses out of scope or while strict about
                # Interfaces. Skipped here to match: reporting one an earlier run created would leave
                # it looking absent from the source, and deleted. Counted so that the ones already in
                # Nautobot can be found, since strictness stops new ones rather than removing old.
                if self.strict.interfaces:
                    self.placeholder_interfaces.append(f"{device_record.name}:{interface_record.name}")
                continue
            interface = self.interface(
                status=device_record.status.name,
                name=interface_record.name,
                device_name=device_record.name,
                description=interface_record.description if interface_record.description else None,
                # No admin state where IP Fabric reported none it could read: see
                # `interfaces_without_admin_state`.
                enabled=(
                    None
                    if (device_record.name, interface_record.name) in self.interfaces_without_admin_state
                    else interface_record.enabled
                ),
                mac_address=(
                    mac_to_format(str(interface_record.mac_address), "MAC_COLON_TWO").upper()
                    if interface_record.mac_address
                    else DEFAULT_INTERFACE_MAC
                ),
                mtu=interface_record.mtu if interface_record.mtu else DEFAULT_INTERFACE_MTU,
                # No type where neither IP Fabric's media type nor the name resolved to one: see
                # `interfaces_without_a_type`.
                type=(
                    None
                    if (device_record.name, interface_record.name) in self.interfaces_without_a_type
                    else interface_record.type
                ),
                parent_interface=(
                    interface_record.parent_interface.name if interface_record.parent_interface else None
                ),
                lag=interface_record.lag.name if interface_record.lag else None,
                mgmt_only=interface_record.mgmt_only if interface_record.mgmt_only else False,
                state_l1=interface_record.cf.get(INTERFACE_L1_CF_NAME),
                state_l2=interface_record.cf.get(INTERFACE_L2_CF_NAME),
                state_reason=interface_record.cf.get(INTERFACE_REASON_CF_NAME),
                pk=interface_record.pk,
            )
            self.add(interface)
            diffsync_device.add_child(interface)
            self.load_interface_addresses(device_record, interface_record, interface)

    def load_console_server_ports(self, device_record: Device, diffsync_device):
        """Add a Device's Console Server Ports as DiffSync ConsoleServerPort models under it.

        Called only for a Device IP Fabric reports serial ports on. See
        `devices_with_console_server_ports`.
        """
        for port_record in device_record.console_server_ports.all():
            port = self.console_server_port(
                adapter=self,
                name=port_record.name,
                device_name=device_record.name,
                **{
                    attribute: port_record.cf.get(custom_field) or None
                    for attribute, (custom_field, _) in CONSOLE_SERVER_PORT_FIELDS.items()
                },
            )
            try:
                self.add(port)
            except ObjectAlreadyExists:
                self.job.logger.warning(
                    "Duplicate Console Server Port discovered, %s:%s", device_record.name, port_record.name
                )
                continue
            diffsync_device.add_child(port)

    def load_inventory_items(self, device_record: Device, diffsync_device):
        """Add a Device's top-level Inventory Items as DiffSync InventoryItem models under it.

        Called only for a Device IP Fabric reports parts for. See `devices_with_inventory_items`.
        Items nested under another item are left out, as IP Fabric reports none.
        """
        for item_record in device_record.inventory_items.all():
            if item_record.parent_id is not None:
                continue
            item = self.inventory_item(
                adapter=self,
                name=item_record.name,
                device_name=device_record.name,
                part_id=item_record.part_id or None,
                serial=item_record.serial or None,
                manufacturer_name=item_record.manufacturer.name if item_record.manufacturer else None,
                **{
                    attribute: item_record.cf.get(custom_field) or None
                    for attribute, custom_field in INVENTORY_ITEM_CUSTOM_FIELDS.items()
                },
            )
            try:
                self.add(item)
            except ObjectAlreadyExists:
                self.job.logger.warning(
                    "Duplicate Inventory Item discovered, %s:%s", device_record.name, item_record.name
                )
                continue
            diffsync_device.add_child(item)

    def load_interface_addresses(self, device_record: Device, interface_record, interface):
        """Add each address on the Interface as a DiffSync model of its own.

        An address IP Fabric reports no usable subnet for is withheld here as well as there, so that
        the mask Nautobot holds is left alone rather than diffed against one the source does not
        have. Withheld per address rather than per Interface: an Interface carrying a second address
        that is fine must still report that one. See `addresses_without_a_subnet`.
        """
        if not self.scope.ip_addresses:
            return
        # Both, not whichever comes first: a dual stack Device carries a primary of each version,
        # and comparing against one of them would report the other's address as never primary while
        # the source says it is, which is a difference no sync could ever apply away. Both are
        # `select_related` while addresses are in scope, so neither costs a query here.
        device_primary_ips = {addr for addr in (device_record.primary_ip4, device_record.primary_ip6) if addr}
        namespace = tonb_utils.get_run_namespace() if tonb_utils.namespace_chosen() else None
        for address_record in interface_record.ip_addresses.all():
            if (device_record.name, interface_record.name, address_record.host) in self.addresses_without_a_subnet:
                continue
            if namespace is not None and address_record.parent.namespace_id != namespace.pk:
                # Another Namespace's address, which a run for this one neither reads nor removes.
                continue
            address = self.interface_address(
                device_name=device_record.name,
                interface_name=interface_record.name,
                host=address_record.host,
                mask_length=address_record.mask_length,
                is_primary=self.scope.primary_ip and address_record in device_primary_ips,
                status=address_record.status.name,
            )
            self.add(address)
            interface.add_child(address)

    def load_cables(self, device_queryset):
        """Add Nautobot Cable objects as DiffSync Cable models.

        Only links whose Interfaces were both loaded are added, matching the endpoints IP Fabric can
        report. A Cable with one end out of scope would otherwise look absent from IP Fabric and be
        deleted on every run.
        """
        endpoints_by_cable = defaultdict(list)
        # Under Sync Tagged Only, a Cable another process made between two synced Devices is not
        # this sync's to reconcile, so only the ones carrying its Tag are loaded.
        tagged_cables = tonb_utils.get_tagged_pks(Cable, self.ssot_tag.id) if self.sync_ipfabric_tagged_only else None
        for interface_record in tonb_cables.cabled_interfaces(device_queryset):
            endpoint = (interface_record.device.name, interface_record.name)
            try:
                self.get(self.interface, {"name": endpoint[1], "device_name": endpoint[0]})
            except ObjectNotFound:
                # The Interface's Device was skipped while loading, so the link is out of scope.
                continue
            if tagged_cables is not None and interface_record.cable.pk not in tagged_cables:
                continue
            endpoints_by_cable[interface_record.cable].append(endpoint)

        for cable_record, endpoints in endpoints_by_cable.items():
            if len(endpoints) == 1:
                if self.job.debug:
                    self.job.logger.debug("Not loading Cable %s as only one of its ends is in scope", cable_record.pk)
                continue
            if len(endpoints) > 2:
                self.job.logger.warning(
                    f"Not loading Cable {cable_record.pk} as it terminates on {len(endpoints)} in scope Interfaces, "
                    "which IP Fabric's point to point connectivity matrix cannot describe"
                )
                continue
            endpoint_a, endpoint_b = tonb_cables.canonical_endpoints(*endpoints)
            cable = self.cable(
                termination_a_device=endpoint_a[0],
                termination_a_name=endpoint_a[1],
                termination_b_device=endpoint_b[0],
                termination_b_name=endpoint_b[1],
                status=cable_record.status.name,
                cable_pk=cable_record.pk,
            )
            try:
                self.add(cable)
            except ObjectAlreadyExists:
                self.job.logger.warning(f"Duplicate Cable discovered, {cable.get_unique_id()}")

    def get_in_scope_devices(self):
        """Return the Devices this sync covers, through the scope every write finds its Device in.

        Shared by Device loading and Cable loading, so that Cables cannot load for Devices whose
        Interfaces did not.
        """
        return self.device_scope.devices()

    def software_of(self, device_record: Device) -> Tuple[Optional[str], Optional[str]]:
        """Return the software version and images to report for a Device.

        None for either where it is out of scope, or where IP Fabric reported nothing to compare with:
        see `devices_without_a_software_version` and `devices_without_a_software_image`.
        """
        version = image = None
        if (
            self.scope.software_versions
            and device_record.software_version
            and device_record.name not in self.devices_without_a_software_version
        ):
            version = device_record.software_version.version
        if self.scope.software_images and device_record.name not in self.devices_without_a_software_image:
            # Lowercased as the IP Fabric side reports it, since an existing image is matched ignoring case.
            image = (
                ", ".join(
                    sorted(
                        image_file.image_file_name.lower() for image_file in device_record.software_image_files.all()
                    )
                )
                or None
            )
        return version, image

    def load_devices(self, filtered_devices: List, locations_by_name: Dict[str, Any]):
        """Load Devices from Nautobot, placing each under the Location it belongs to.

        Every Location's Devices come from one query, streamed in chunks. Querying per Location
        instead would repeat the Interface and IP Address prefetches once per Location, which for
        an estate of many Locations is where the load spends most of its queries.
        """
        related = [
            "location",
            "device_type__manufacturer",
            "role",
            "status",
            "platform",
            "virtual_chassis",
            "virtual_chassis__master",
        ]
        if self.scope.software_versions:
            related.append("software_version")
        # Only fetch the relations something in scope reads: the primary IP decides whether an
        # Interface holds it, and the Interfaces themselves are only walked when they are in scope.
        prefetch = []
        if self.scope.ip_addresses:
            related += ["primary_ip4", "primary_ip6"]
            # `__status` because each address reports its own; without it the walk below costs a
            # query per address, which is a hundred thousand of them on a real estate.
            prefetch.append("interfaces__ip_addresses__status")
            if tonb_utils.namespace_chosen():
                # Each address's Namespace is read through its parent to keep only the chosen one's.
                prefetch.append("interfaces__ip_addresses__parent")
        elif self.scope.interfaces:
            prefetch.append("interfaces")
        if self.scope.software_images:
            prefetch.append("software_image_files")
        if self.scope.console_server_ports:
            prefetch.append("console_server_ports")
        if self.scope.inventory_items:
            prefetch.append("inventory_items__manufacturer")
        if self.scope.interfaces:
            # Each Interface reports the port it hangs off by name, which is one query per
            # Interface without this.
            prefetch.append("interfaces__parent_interface")
            prefetch.append("interfaces__lag")
        devices = filtered_devices.select_related(*related)
        if prefetch:
            devices = devices.prefetch_related(*prefetch)
        optimized_query = devices.iterator(1000)
        for device_record in optimized_query:
            location = locations_by_name.get(device_record.location.name)
            if location is None:
                # Its Location failed to load, so there is no parent to add the Device to.
                self.job.logger.error("Unable to find Location, %s.", device_record.location.name)
                continue
            if self.job.debug:
                self.job.logger.debug("Loading Nautobot Device: %s", device_record.name)
            ipfabric_type = device_record.role.cf.get("ipfabric_type")
            device_role = str(ipfabric_type) if ipfabric_type else device_record.role.name
            device = self.device(
                name=device_record.name,
                model=str(device_record.device_type),
                role=device_role if SYNC_IPF_DEV_TYPE_TO_ROLE else None,
                location_name=device_record.location.name,
                vendor=str(device_record.device_type.manufacturer),
                status=device_record.status.name,
                # No serial where IP Fabric reported no chassis serial for it: see
                # `devices_without_a_hardware_serial`.
                serial_number=(
                    None
                    if device_record.name in self.devices_without_a_hardware_serial
                    else (device_record.serial or "")
                ),
                unique_serial=device_record.cf.get(DEVICE_UNIQUE_SERIAL_CF_NAME),
            )
            if device_record.platform:
                device.platform = device_record.platform.name
            device.software_version, device.software_image = self.software_of(device_record)
            if device_record.virtual_chassis:
                device.vc_name = device_record.virtual_chassis.name
                device.vc_position = device_record.vc_position
                device.vc_priority = device_record.vc_priority
                device.vc_master = bool(device_record.virtual_chassis.master == device_record)
            try:
                self.add(device)
            except ObjectAlreadyExists:
                self.job.logger.warning(f"Duplicate device discovered, {device_record.name}")
                continue

            location.add_child(device)
            self.load_device_children(device_record, device)

    def load_device_children(self, device_record: Device, diffsync_device):
        """Add the Interfaces, Console Server Ports and Inventory Items in scope under a Device."""
        if self.scope.interfaces:
            self.load_interfaces(device_record=device_record, diffsync_device=diffsync_device)
        if self.scope.console_server_ports and device_record.name in self.devices_with_console_server_ports:
            self.load_console_server_ports(device_record, diffsync_device)
        if self.scope.inventory_items and device_record.name in self.devices_with_inventory_items:
            self.load_inventory_items(device_record, diffsync_device)

    def load_vlans(self, location_objects, locations_by_name: Dict[str, Any]):
        """Add Nautobot VLAN objects as DiffSync VLAN models.

        One query covers every Location. A VLAN assigned to several of them is loaded once per
        Location, as each is a separate DiffSync VLAN, matching how IP Fabric reports VLANs per site.
        """
        vlans = VLAN.objects.filter(locations__in=location_objects)
        if self.sync_ipfabric_tagged_only and not self.tagged_locations_only:
            # The Locations are another App's and untagged, so a VLAN there is read only if this sync
            # tagged it. One it reports and did not tag is found and adopted when it is created.
            vlans = vlans.filter(tags=self.ssot_tag)
        if self.tenant is not None:
            vlans = vlans.filter(tenant=self.tenant)
        filtered_vlans = vlans.select_related("status").prefetch_related("locations").distinct()
        for vlan_record in filtered_vlans:
            for location_record in vlan_record.locations.all():
                location = locations_by_name.get(location_record.name)
                if location is None:
                    # A Location the VLAN is also assigned to, but which this sync does not cover.
                    continue
                vlan = self.vlan(
                    name=vlan_record.name,
                    location=location_record.name,
                    status=vlan_record.status.name,
                    vid=vlan_record.vid,
                    vlan_pk=vlan_record.pk,
                    description=vlan_record.description,
                    # Whether it is in a group at all, not which one. A VLAN another system already
                    # filed keeps that group: the constraint is what this needs, and moving it would
                    # fight whoever put it there, or thrash a VLAN shared between two Locations.
                    in_vlan_group=vlan_record.vlan_group_id is not None,
                )
                try:
                    self.add(vlan)
                except ObjectAlreadyExists:
                    # Nautobot does not constrain a VLAN ID to be unique at a Location, so two can
                    # carry the same one.
                    self.job.logger.warning(
                        f"Duplicate VLAN discovered at {location_record.name}: VLAN ID "
                        f"{vlan_record.vid}, named {vlan_record.name}"
                    )
                    continue
                location.add_child(vlan)

    def load_interface_vlans(self, filtered_devices):
        """Add each Nautobot Interface's 802.1Q mode and VLANs as DiffSync InterfaceVlan models.

        Only Interfaces that are in a mode are loaded, matching what IP Fabric's switchport table
        reports. A VLAN this run did not load is left out of the tagged list rather than reported as
        removed, since the run holds no opinion about it; that is the ordinary state under a Site
        Filter, where a trunk may name another site's VLANs.
        """
        interfaces = (
            Interface.objects.filter(device__in=filtered_devices)
            .exclude(mode="")
            .select_related("device", "untagged_vlan")
            .prefetch_related("tagged_vlans")
        )
        for interface in interfaces:
            untagged = interface.untagged_vlan.vid if interface.untagged_vlan is not None else None
            self.add(
                self.interface_vlan(
                    adapter=self,
                    device_name=interface.device.name,
                    interface_name=interface.name,
                    mode=interface.mode,
                    untagged_vid=untagged,
                    tagged_vids=sorted(vlan.vid for vlan in interface.tagged_vlans.all()),
                )
            )

    def load_interface_vrfs(self, filtered_devices):
        """Add the VRF each Nautobot Interface is in as DiffSync InterfaceVrf models.

        Only Interfaces that are in one are loaded, matching what IP Fabric's VRF interfaces table
        reports, and only those whose VRF this run loaded.
        """
        interfaces = Interface.objects.filter(
            device__in=filtered_devices,
            vrf__isnull=False,
            vrf__namespace=tonb_utils.get_run_namespace(),
        ).values_list("device__name", "name", "vrf__name")
        for device_name, interface_name, vrf_name in interfaces:
            try:
                self.get(self.vrf, vrf_name)
            except ObjectNotFound:
                # Its VRF was not loaded, so this run holds no opinion about the Interface either.
                continue
            self.add(
                self.interface_vrf(
                    adapter=self,
                    device_name=device_name,
                    interface_name=interface_name,
                    vrf_name=vrf_name,
                )
            )

    def load_vrf_device_assignments(self, filtered_devices):
        """Add Nautobot's VRF to Device assignments as DiffSync models.

        Scoped to the Devices this run covers and to the VRFs it loaded, so that an assignment the
        source cannot describe is not reported as absent from it. That is also why no flag is needed
        for a Location filtered run, unlike the VRFs themselves: an assignment belongs to a Device,
        and Devices are already narrowed by the filter, so both sides narrow together.
        """
        assignments = VRFDeviceAssignment.objects.filter(
            vrf__namespace=tonb_utils.get_run_namespace(),
            device__in=filtered_devices,
        ).values_list("vrf__name", "device__name")
        for vrf_name, device_name in assignments:
            try:
                self.get(self.vrf, vrf_name)
            except ObjectNotFound:
                # Its VRF was not loaded, so this run holds no opinion about the assignment either.
                continue
            self.add(self.vrf_device_assignment(adapter=self, vrf_name=vrf_name, device_name=device_name))

    def load_route_targets(self):
        """Add the Route Targets this integration created as DiffSync RouteTarget models.

        Scoped to the ones carrying the sync's Tag, rather than every Route Target Nautobot holds.
        A Route Target has no Location, no Device and no Namespace, being a bare value unique
        across the whole of Nautobot, so there is no containment to bound a load by, and loading
        all of them would have this sync delete every Route Target another system owns the moment
        IP Fabric stopped reporting it.

        A Route Target IP Fabric reports that is absent here is still adopted rather than duplicated,
        since the name is unique: it is reported as a create, and creating it marks the one Nautobot
        already holds. That is what lets a first run converge against an existing estate.
        """
        route_targets = RouteTarget.objects.filter(tags=self.ssot_tag)
        if self.tenant is not None:
            route_targets = route_targets.filter(tenant=self.tenant)
        for route_target in route_targets.values_list("name", flat=True):
            self.add(self.network_wide(self.route_target, name=route_target))

    def load_vrfs(self):
        """Add Nautobot VRFs in the run's Namespace as DiffSync Vrf models.

        A name the Namespace holds twice is loaded as neither of them. Nautobot constrains a VRF to
        a unique route distinguisher within its Namespace but not to a unique name, while IP Fabric
        reports a VRF name as network wide, so there is nothing to say which of the two its report
        describes. Loading one would have the sync write IP Fabric's values over whichever came
        first; loading neither leaves both alone and reports why.
        """
        vrfs = VRF.objects.filter(namespace=tonb_utils.get_run_namespace()).select_related("status")
        if self.tenant is not None:
            vrfs = vrfs.filter(tenant=self.tenant)
        if self.scope.route_targets:
            vrfs = vrfs.prefetch_related("import_targets", "export_targets")
        by_name = defaultdict(list)
        for vrf_record in vrfs:
            by_name[vrf_record.name].append(vrf_record)

        for name, vrf_records in by_name.items():
            if len(vrf_records) > 1:
                self.ambiguous_vrf_names.add(name)
                self.job.logger.warning(
                    "Not syncing the VRF named %s, as Namespace %s holds %d VRFs of that name "
                    "and IP Fabric reports nothing that tells them apart",
                    name,
                    tonb_utils.get_run_namespace(),
                    len(vrf_records),
                )
                continue
            vrf_record = vrf_records[0]
            # Reported as none when route targets are out of scope, which is what the IP Fabric
            # adapter reports as well, so the two match and neither list is written.
            import_targets, export_targets = [], []
            if self.scope.route_targets:
                import_targets = sorted(target.name for target in vrf_record.import_targets.all())
                export_targets = sorted(target.name for target in vrf_record.export_targets.all())
            self.add(
                self.network_wide(
                    self.vrf,
                    name=name,
                    rd=vrf_record.rd or None,
                    status=vrf_record.status.name if vrf_record.status else "Active",
                    import_targets=import_targets,
                    export_targets=export_targets,
                    conflict=vrf_record.custom_field_data.get(tonb_utils.VRF_CONFLICT_CF_NAME) or "",
                )
            )

    def load_prefixes(self):
        """Add the Prefixes this integration created or adopted as DiffSync Prefix models.

        Scoped to the ones carrying the sync's Tag, as Route Targets are, rather than every Prefix
        in the run's Namespace. Prefixes are the shape another IPAM system governs, and loading
        all of them would have this sync delete every Prefix IP Fabric does not report the moment
        Prefixes were selected. One IP Fabric reports that is absent here is adopted rather than
        duplicated when it is created.

        A Prefix's status is reported as Active unless it is the one Safe Delete Mode marks it with,
        since IP Fabric reports no status of its own: a Prefix held as Reserved is left so, while
        one this sync marked is restored when IP Fabric reports it again.

        Each Location a loaded Prefix is recorded at is loaded as well, network wide like the Prefix,
        so that a Location filtered run does not take a Prefix out of the Locations it cannot see. So is
        its VLAN, or the VLANs IP Fabric disagreed between; see `load_prefix_vlan`.
        """
        prefixes = (
            Prefix.objects.filter(namespace=tonb_utils.get_run_namespace(), tags=self.ssot_tag)
            .select_related("status", "vlan")
            .prefetch_related("locations", "vlan__locations")
        )
        if self.tenant is not None:
            prefixes = prefixes.filter(tenant=self.tenant)
        for prefix_record in prefixes:
            prefix = ipaddress.ip_network(str(prefix_record.prefix)).with_prefixlen
            status = prefix_record.status.name if prefix_record.status else "Active"
            self.add(
                self.network_wide(
                    self.prefix,
                    prefix=prefix,
                    status=status if status == SAFE_DELETE_PREFIX_STATUS else "Active",
                )
            )
            for location in prefix_record.locations.all():
                self.add(self.network_wide(self.prefix_location, prefix=prefix, location_name=location.name))
            self.load_prefix_vlan(prefix, prefix_record)

    def load_host_addresses(self):
        """Add the IP Addresses of the hosts this integration synced as DiffSync HostAddress models.

        Those are the addresses carrying the sync's Tag that no Interface holds. Each is network wide,
        like the Prefix it sits under, so a Location filtered run does not remove the hosts of the
        sites it cannot see. An address carrying the Tag that an Interface used to hold is read here
        too, and removed like a host IP Fabric no longer reports.

        Status is reported as Active unless it is Safe Delete Mode's, as for a Prefix, so that a host
        this sync marked is restored when IP Fabric discovers it again.
        """
        addresses = IPAddress.objects.filter(
            tags=self.ssot_tag, interfaces__isnull=True, vm_interfaces__isnull=True, **tonb_utils.run_namespace_filter()
        ).select_related("status")
        if self.tenant is not None:
            addresses = addresses.filter(tenant=self.tenant)
        for address_record in addresses:
            status = address_record.status.name if address_record.status else "Active"
            host_address = self.network_wide(
                self.host_address,
                host=str(address_record.host),
                mask_length=address_record.mask_length,
                dns_name=address_record.dns_name or "",
                mac_address=address_record.custom_field_data.get(tonb_utils.HOST_MAC_CF_NAME) or "",
                status=status if status == SAFE_DELETE_IPADDRESS_STATUS else "Active",
            )
            try:
                self.add(host_address)
            except ObjectAlreadyExists:
                # The same host in two Namespaces, read together when no Namespace is chosen.
                self.job.logger.warning(
                    "Not syncing the host %s, as more than one Namespace holds an IP Address of it",
                    address_record.host,
                )

    def load_prefix_vlan(self, prefix: str, prefix_record: Prefix):
        """Add a Prefix's VLAN, or the conflict recorded in its place, as a DiffSync PrefixVlan model.

        A VLAN is named by its ID and its first Location by name, as the IP Fabric adapter names the
        VLAN at the site it reports; see `first_locations_of_vlans`.
        """
        conflict = prefix_record.custom_field_data.get(tonb_utils.PREFIX_VLAN_CONFLICT_CF_NAME) or ""
        vlan_record = prefix_record.vlan
        if vlan_record is None and not conflict:
            return
        vid = location_name = None
        if vlan_record is not None:
            vid = vlan_record.vid
            location_name = min((location.name for location in vlan_record.locations.all()), default=None)
        self.add(
            self.network_wide(self.prefix_vlan, prefix=prefix, vid=vid, location_name=location_name, conflict=conflict)
        )

    def diff_from(self, source, *args, **kwargs):
        """Flag the Cables and assignments at sites `source` does not report, then diff against `source`.

        `sync_from` calls this method too, so a sync leaves those Cables and assignments in place just as
        its preview does.
        """
        if not self.scope.locations:
            shield_unreported_sites(self, {location.name for location in source.get_all("location")})
        return super().diff_from(source, *args, **kwargs)

    def get_initial_location(self, ssot_tag: Tag):
        """Identify the location objects based on user defined job inputs.

        Args:
            ssot_tag (Tag): Tag used for filtering
        """
        # Simple check / validate Tag is present.
        if self.tagged_locations_only:
            location_objects = Location.objects.filter(tags__name=ssot_tag.name)
            if self.location_filter:
                location_objects = location_objects.filter(name=self.location_filter.name)
                if not location_objects:
                    self.job.logger.warning(
                        f"{self.location_filter.name} was used to filter, alongside SSoT Tag. {self.location_filter.name} is not tagged."
                    )
        elif self.sync_ipfabric_tagged_only:
            # Another App owns these Locations, so they are never tagged. Read only the Locations that hold
            # a Device or VLAN this sync tagged, not every Location in Nautobot. If IP Fabric reports a
            # site that holds neither, the sync does not read it. It looks the site up by name when it
            # places a Device there.
            holding = Q(devices__in=self.device_scope.devices())
            if self.scope.vlans:
                # Count a VLAN only if `load_vlans` would read it at these Locations.
                vlans = Q(vlans__tags=ssot_tag)
                if self.tenant is not None:
                    vlans &= Q(vlans__tenant=self.tenant)
                holding |= vlans
            location_objects = Location.objects.filter(holding).distinct()
            if self.location_filter:
                location_objects = location_objects.filter(name=self.location_filter.name)
        elif self.location_filter:
            location_objects = Location.objects.filter(name=self.location_filter.name)
        else:
            location_objects = Location.objects.all()
        return location_objects.select_related("status")

    @transaction.atomic
    def load_data(self):
        """Add Nautobot Location objects as DiffSync Location models."""
        # Not a child of any Location, so loaded before the tree below and regardless of whether
        # that tree has a root: an estate with no Locations still has VRFs to report.
        if self.scope.route_targets:
            self.load_route_targets()
        if self.scope.vrfs:
            self.load_vrfs()
        if self.scope.prefixes:
            self.load_prefixes()
        if self.scope.host_addresses:
            self.load_host_addresses()

        location_objects = self.get_initial_location(self.ssot_tag)
        # The parent object that stores all children, is the Location.
        if self.job.debug:
            self.job.logger.debug("Found %s Nautobot Location objects to start sync from", len(location_objects))

        if not location_objects:
            self.job.logger.warning("No Nautobot records to load.")
            return

        locations_by_name = {}
        for location_record in location_objects:
            try:
                location = self.location_model(
                    location_record.name,
                    site_id=location_record.custom_field_data.get("ipfabric_site_id"),
                    status=location_record.status.name,
                )
            except AttributeError:
                self.job.logger.error(
                    "Error loading %s, invalid or missing attributes on object. Skipping...", location_record
                )
                continue
            try:
                self.add(location)
            except ObjectAlreadyExists:
                # Nautobot requires a Location name to be unique only within its parent, but the sync
                # identifies a site by name alone. Keep the first Location read, and load the Devices and
                # VLANs of every Location with that name under it.
                self.job.logger.warning(
                    "More than one Location is named %s; "
                    "loading the Devices and VLANs from all of them under the first",
                    location_record.name,
                )
                continue
            locations_by_name[location_record.name] = location

        # Children are loaded once for every Location rather than once per Location, so that the
        # number of queries a load takes does not grow with the number of Locations in scope.
        self.load_devices(self.get_in_scope_devices(), locations_by_name)
        if self.scope.vlans:
            self.load_vlans(location_objects, locations_by_name)

        # Loaded after every Location, as a link may terminate on Devices in two of them.
        if self.scope.cables:
            self.load_cables(self.get_in_scope_devices())

        # Loaded last, as it needs the Devices above and the VRFs loaded before them.
        if self.scope.device_vrfs:
            self.load_vrf_device_assignments(self.get_in_scope_devices())
        if self.scope.interface_vrfs:
            self.load_interface_vrfs(self.get_in_scope_devices())
        if self.scope.interface_vlans:
            self.load_interface_vlans(self.get_in_scope_devices())

        if self.placeholder_interfaces:
            self.job.logger.warning(
                "Leaving %d placeholder Interfaces in place, as being strict about Interfaces stops "
                "new ones rather than removing those an earlier run created: %s",
                len(self.placeholder_interfaces),
                ", ".join(sorted(self.placeholder_interfaces)),
            )

    def rename_stack_devices(self):
        """Rename the stack Devices this sync wrote to the names the configured formats give them.

        A Device is identified by its name, so changing `ipfabric_stack_member_name` or
        `ipfabric_stack_master_name` would otherwise read as every stack Device removed and another
        created, taking the master's Interfaces, addresses and Cables with it. Renamed first, each is
        found under its new name and keeps all of that. A Device is matched by its Virtual Chassis and
        its position in it, and only one carrying the sync's Tag is renamed. A dry run reports the
        renames rather than making them, so its diff shows the old names removed and the new created.
        """
        renames = []
        for vc_name, names in self.stack_device_names.items():
            devices = Device.objects.filter(virtual_chassis__name=vc_name, vc_position__in=names, tags=self.ssot_tag)
            if self.tenant is not None:
                devices = devices.filter(tenant=self.tenant)
            renames.extend(
                (device, names[device.vc_position]) for device in devices if device.name != names[device.vc_position]
            )
        if not renames:
            return
        if self.job.dryrun:
            self.job.logger.info(
                "A sync would rename %d stack Devices to the configured format: %s",
                len(renames),
                ", ".join(f"{device.name} to {name}" for device, name in renames),
            )
            return
        renamed = []
        for device, name in renames:
            old_name, device.name = device.name, name
            try:
                device.validated_save()
            except (DjangoBaseDBError, ValidationError) as err:
                self.job.logger.error("Unable to rename the stack Device %s to %s. Error: %s", old_name, name, err)
                continue
            renamed.append(f"{old_name} to {name}")
        if renamed:
            self.job.logger.info(
                "Renamed %d stack Devices to the configured format: %s", len(renamed), ", ".join(renamed)
            )

    def load(self):
        """Load data from Nautobot."""
        self.rename_stack_devices()
        self.load_data()
