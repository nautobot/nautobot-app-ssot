"""Infoblox Adapter for Infoblox integration with SSoT app."""

import ipaddress
from functools import cached_property

import requests
from diffsync import Adapter
from diffsync.enum import DiffSyncFlags
from diffsync.exceptions import ObjectAlreadyExists
from nautobot.extras.choices import CustomFieldTypeChoices
from nautobot.extras.models import CustomField
from nautobot.extras.plugins.exceptions import PluginImproperlyConfigured

from nautobot_ssot.exceptions import AdapterLoadException
from nautobot_ssot.integrations.infoblox.choices import FixedAddressTypeChoices
from nautobot_ssot.integrations.infoblox.diffsync.models.infoblox import (
    InfobloxDnsARecord,
    InfobloxDnsHostRecord,
    InfobloxDnsPTRRecord,
    InfobloxIPAddress,
    InfobloxNamespace,
    InfobloxNetwork,
    InfobloxVLAN,
    InfobloxVLANView,
)
from nautobot_ssot.integrations.infoblox.utils.client import get_default_ext_attrs
from nautobot_ssot.integrations.infoblox.utils.diffsync import (
    build_vlan_map,
    get_ext_attr_dict,
    get_vlan_view_name,
    map_network_view_to_namespace,
)
from nautobot_ssot.integrations.infoblox.utils.ext_attrs import (
    custom_field_type,
    is_relationship_ext_attr,
    to_custom_field_value,
)


class InfobloxAdapter(Adapter):  # pylint: disable=too-many-instance-attributes
    """DiffSync adapter using requests to communicate to Infoblox server."""

    namespace = InfobloxNamespace
    prefix = InfobloxNetwork
    ipaddress = InfobloxIPAddress
    vlangroup = InfobloxVLANView
    vlan = InfobloxVLAN
    dnshostrecord = InfobloxDnsHostRecord
    dnsarecord = InfobloxDnsARecord
    dnsptrrecord = InfobloxDnsPTRRecord

    top_level = [
        "namespace",
        "vlangroup",
        "vlan",
        "prefix",
        "ipaddress",
        "dnshostrecord",
        "dnsarecord",
        "dnsptrrecord",
    ]

    def __init__(self, *args, job=None, sync=None, conn, config, ext_attr_defs=None, **kwargs):
        """Initialize Infoblox.

        Args:
            job (object, optional): Infoblox job. Defaults to None.
            sync (object, optional): Infoblox DiffSync. Defaults to None.
            conn (object): InfobloxAPI connection.
            config (object): Infoblox config object.
            ext_attr_defs (dict, optional): Infoblox EA definitions keyed by custom field key.
        """
        super().__init__(*args, **kwargs)
        self.job = job
        self.sync = sync
        self.conn = conn
        self.config = config
        self.ext_attr_defs = ext_attr_defs or {}
        self.excluded_attrs = config.cf_fields_ignore.get("extensible_attributes", [])
        self.subnets = []
        # (namespace, network) for each prefix filter entry that Infoblox returned no prefixes for. Nautobot Prefixes
        # under these entries are not deleted.
        self.empty_prefix_filters = []

        if self.conn in [None, False]:
            self.job.logger.error(
                "Improperly configured settings for communicating to Infoblox. Please validate accuracy."
            )
            raise PluginImproperlyConfigured

    @cached_property
    def _cf_types(self) -> dict:
        return dict(CustomField.objects.values_list("key", "type"))

    def _get_ext_attr_dict(self, extattrs: dict, excluded_attrs: list) -> dict:
        """Return EAs keyed by custom field key, each value in the form its Nautobot custom field stores.

        A key with no custom field yet uses the type the sync will create, so both sides of the diff match.
        Relationship EAs (Location, VRF, Role, Tenant) always have a Text custom field. A list stays raw, because
        `process_ext_attrs` matches each item.
        """
        location_ext_attr = self.config.infoblox_location_ext_attr or ""
        result = {}
        for key, value in get_ext_attr_dict(extattrs=extattrs, excluded_attrs=excluded_attrs).items():
            if not is_relationship_ext_attr(key, location_ext_attr):
                value = to_custom_field_value(
                    value, self._cf_types.get(key) or custom_field_type(self.ext_attr_defs.get(key))
                )
            elif not isinstance(value, list):
                # The sync creates these as Text; one an admin made keeps its own type, as in `process_ext_attrs`.
                value = to_custom_field_value(value, self._cf_types.get(key) or CustomFieldTypeChoices.TYPE_TEXT)
            result[key] = value
        return result

    def load_network_views(self, sync_filters: list, network_view_to_namespace_map: dict):
        """Load Namespace DiffSync model.

        Args:
            sync_filters (list): Sync filters containing sync rules
        """
        if self.job.debug:
            self.job.logger.debug("Loading Network Views from Infoblox.")
        network_view_filters = {sf["network_view"] for sf in sync_filters if "network_view" in sf}
        try:
            networkviews = self.conn.get_network_views()
        except requests.exceptions.HTTPError as err:
            self.job.logger.error(f"Error while loading network views: {str(err)}")
            raise AdapterLoadException(str(err)) from err

        default_ext_attrs = get_default_ext_attrs(review_list=networkviews, excluded_attrs=self.excluded_attrs)
        for _nv in networkviews:
            # Do not load Network Views not present in the sync filters
            if _nv["name"] not in network_view_filters:
                continue
            namespace_name = map_network_view_to_namespace(
                value=_nv["name"], network_view_to_namespace_map=network_view_to_namespace_map, direction="nv_to_ns"
            )
            networkview_ext_attrs = self._get_ext_attr_dict(
                extattrs=_nv.get("extattrs", {}), excluded_attrs=self.excluded_attrs
            )
            new_namespace = self.namespace(
                name=namespace_name,
                ext_attrs={**default_ext_attrs, **networkview_ext_attrs},
            )
            self.add(new_namespace)

    def _load_prefixes_filtered(self, sync_filter: dict, ip_version: str = "ipv4"):
        """Loads prefixes from Infoblox based on the provided sync filter.

        Args:
            sync_filter (dict): Sync filter containing sync rules
            ip_version (str): IP version of prefixes, either "ipv4" or "ipv6"

        Returns:
            (tuple): Tuple consisting of list of container prefixes, a list of subnet prefixes and a list of the
                (network view, prefix) filter entries that Infoblox returned no prefixes for
        """
        containers = []
        subnets = []
        empty_entries = []
        prefix_filter_attr = f"prefixes_{ip_version}"
        network_view = sync_filter["network_view"]

        for prefix in sync_filter[prefix_filter_attr]:
            tree = self.conn.get_tree_from_container(
                root_container=prefix, network_view=network_view, raise_on_error=True
            )
            containers.extend(tree)
            # Need to check if the container has children. If it does, we need to get all subnets from the children
            # If it doesn't, we can just get all subnets from the container
            entry_subnets = []
            if tree:
                for subnet in tree:
                    entry_subnets.extend(
                        self.conn.get_child_subnets_from_container(
                            prefix=subnet["network"], network_view=network_view, raise_on_error=True
                        )
                    )
            else:
                entry_subnets.extend(
                    self.conn.get_all_subnets(prefix=prefix, network_view=network_view, raise_on_error=True)
                )
            if not tree and not entry_subnets:
                empty_entries.append((network_view, prefix))
            subnets.extend(entry_subnets)

        return containers, subnets, empty_entries

    def _load_all_prefixes_filtered(self, sync_filters: list, include_ipv4: bool, include_ipv6: bool):
        """Loads all of the Infoblox prefixes based on the sync filter rules.

        Args:
            sync_filters (list): List of dicts, each dict is a single sync filter definition
            include_ipv4 (bool): Whether to include IPv4 prefixes
            include_ipv6 (bool): Whether to include IPv6 prefixes

        Returns:
            (tuple): Tuple consisting of list of container prefixes, a list of subnet prefixes and a list of the
                (network view, prefix) filter entries that Infoblox returned no prefixes for
        """
        all_containers = []
        all_subnets = []
        all_empty_entries = []
        for sync_filter in sync_filters:
            pfx_filter_ipv4 = "prefixes_ipv4" in sync_filter
            pfx_filter_ipv6 = "prefixes_ipv6" in sync_filter
            if pfx_filter_ipv4 and include_ipv4:
                containers, subnets, empty_entries = self._load_prefixes_filtered(
                    sync_filter=sync_filter, ip_version="ipv4"
                )
                all_containers.extend(containers)
                all_subnets.extend(subnets)
                all_empty_entries.extend(empty_entries)
            if pfx_filter_ipv6 and include_ipv6:
                containers, subnets, empty_entries = self._load_prefixes_filtered(
                    sync_filter=sync_filter, ip_version="ipv6"
                )
                all_subnets.extend(subnets)
                all_containers.extend(containers)
                all_empty_entries.extend(empty_entries)
            # Load all prefixes from a network view if there are no prefix filters
            if "network_view" in sync_filter and not (pfx_filter_ipv4 or pfx_filter_ipv6):
                for ipv6, included in ((False, include_ipv4), (True, include_ipv6)):
                    if included:
                        containers, subnets, empty_entries = self._load_network_view_prefixes(
                            network_view=sync_filter["network_view"], ipv6=ipv6
                        )
                        all_containers.extend(containers)
                        all_subnets.extend(subnets)
                        all_empty_entries.extend(empty_entries)

        return all_containers, all_subnets, all_empty_entries

    def _load_network_view_prefixes(self, network_view: str, ipv6: bool):
        """Load all of the Infoblox prefixes of one IP version in a network view.

        Args:
            network_view (str): Name of the network view
            ipv6 (bool): Whether to load IPv6 prefixes instead of IPv4 prefixes

        Returns:
            (tuple): Tuple consisting of list of container prefixes, a list of subnet prefixes and a list holding the
                (network view, 0.0.0.0/0 or ::/0) entry if Infoblox returned no prefixes
        """
        kwargs = {"network_view": network_view, "ipv6": True} if ipv6 else {"network_view": network_view}
        containers = self.conn.get_network_containers(**kwargs, raise_on_error=True)
        subnets = self.conn.get_all_subnets(**kwargs, raise_on_error=True)
        if containers or subnets:
            return containers, subnets, []
        return containers, subnets, [(network_view, "::/0" if ipv6 else "0.0.0.0/0")]

    def _record_empty_prefix_filters(self, empty_entries: list, network_view_to_namespace_map: dict):
        """Warn about each prefix filter entry that Infoblox returned no prefixes for and store it by namespace.

        Args:
            empty_entries (list): (network view, prefix) filter entries that Infoblox returned no prefixes for
            network_view_to_namespace_map (dict): Map of Infoblox network views to Nautobot namespaces
        """
        for network_view, prefix in empty_entries:
            network = ipaddress.ip_network(prefix, strict=False)
            namespace = map_network_view_to_namespace(
                value=network_view, network_view_to_namespace_map=network_view_to_namespace_map, direction="nv_to_ns"
            )
            if network.prefixlen == 0:
                self.job.logger.warning(
                    f"Infoblox returned no IPv{network.version} prefixes for network view {network_view}. "
                    f"IPv{network.version} Prefixes and IP Addresses in Nautobot namespace {namespace} won't be "
                    "deleted. Check the network view name in the sync filters."
                )
            else:
                self.job.logger.warning(
                    f"Infoblox returned no prefixes for sync filter entry {prefix} in network view {network_view}. "
                    "Nautobot Prefixes and IP Addresses under it won't be deleted. Check that it exists in Infoblox "
                    "as a network container or network."
                )
            self.empty_prefix_filters.append((namespace, network))

    def load_prefixes(
        self, include_ipv4: bool, include_ipv6: bool, sync_filters: list, network_view_to_namespace_map: dict
    ):
        """Load InfobloxNetwork DiffSync model.

        Args:
            sync_filters (list): List of dicts, each dict is a single sync filter definition
            include_ipv4 (bool): Whether to include IPv4 prefixes
            include_ipv6 (bool): Whether to include IPv6 prefixes
        """
        if self.job.debug:
            self.job.logger.debug("Loading Subnets from Infoblox.")
        try:
            containers, subnets, empty_entries = self._load_all_prefixes_filtered(
                sync_filters=sync_filters, include_ipv4=include_ipv4, include_ipv6=include_ipv6
            )
        except (requests.exceptions.HTTPError, requests.exceptions.JSONDecodeError) as err:
            self.job.logger.error(f"Error while loading prefixes: {str(err)}")
            raise AdapterLoadException(str(err)) from err

        self._record_empty_prefix_filters(empty_entries, network_view_to_namespace_map)

        all_networks = containers + subnets
        self.subnets = [(x["network"], x["network_view"]) for x in subnets]
        default_ext_attrs = get_default_ext_attrs(review_list=all_networks, excluded_attrs=self.excluded_attrs)
        for _pf in all_networks:
            pf_ext_attrs = self._get_ext_attr_dict(extattrs=_pf.get("extattrs", {}), excluded_attrs=self.excluded_attrs)
            new_pf = self.prefix(
                network=_pf["network"],
                namespace=map_network_view_to_namespace(
                    value=_pf["network_view"],
                    network_view_to_namespace_map=network_view_to_namespace_map,
                    direction="nv_to_ns",
                ),
                description=_pf.get("comment", ""),
                network_type="network" if _pf in subnets else "container",
                ext_attrs={**default_ext_attrs, **pf_ext_attrs},
                vlans=build_vlan_map(vlans=_pf["vlans"]) if _pf.get("vlans") else {},
                ref=_pf.get("_ref"),
            )
            prefix_ranges = _pf.get("ranges")
            if prefix_ranges:
                new_pf.ranges = prefix_ranges
            try:
                self.add(new_pf)
            except ObjectAlreadyExists:
                self.job.logger.warning(f"Duplicate prefix found: {new_pf}.")

    def load_ipaddresses(self, network_view_to_namespace_map: dict):  # pylint: disable=too-many-branches,too-many-locals,too-many-statements
        """Load InfobloxIPAddress DiffSync model."""
        if self.job.debug:
            self.job.logger.debug("Loading IP addresses from Infoblox.")
        # Raise on any Infoblox error. A partial load would make the diff delete the objects that were never loaded.
        try:
            ipaddrs = self.conn.get_all_ipv4address_networks(prefixes=self.subnets)
            # Bulk-fetch all DNS and fixed-address records once before loading.
            a_records = self.conn.get_all_records_by_type("record:a")
            host_records = self.conn.get_all_records_by_type("record:host")
            ptr_records = self.conn.get_all_records_by_type("record:ptr")
            fixed_addresses = self.conn.get_all_records_by_type("fixedaddress")
        except (requests.exceptions.HTTPError, requests.exceptions.JSONDecodeError) as err:
            self.job.logger.error(f"Error while loading IP addresses: {str(err)}")
            raise AdapterLoadException(str(err)) from err

        default_ext_attrs = get_default_ext_attrs(review_list=ipaddrs, excluded_attrs=self.excluded_attrs)
        for _ip in ipaddrs:
            _, prefix_length = _ip["network"].split("/")
            network_view = _ip["network_view"]
            namespace = map_network_view_to_namespace(
                value=network_view, network_view_to_namespace_map=network_view_to_namespace_map, direction="nv_to_ns"
            )

            ip_ext_attrs = self._get_ext_attr_dict(extattrs=_ip.get("extattrs", {}), excluded_attrs=self.excluded_attrs)
            new_ip = self.ipaddress(
                address=_ip["ip_address"],
                prefix=_ip["network"],
                prefix_length=prefix_length,
                namespace=namespace,
                status=self.conn.get_ipaddr_status(_ip),
                description="",
                ip_addr_type="host",
                ext_attrs={**default_ext_attrs, **ip_ext_attrs},
                mac_address="" if not _ip["mac_address"] else _ip["mac_address"],
                fixed_address_comment="",
            )

            # Record references to DNS Records linked to this IP Address.
            # Field `comment` in IP Address records can come from linked fixed address or DNS record.
            # We add extra logic to tell DNS record and fixed address comments apart.
            a_record_ref, host_record_ref, ptr_record_ref = None, None, None
            for ref in _ip["objects"]:
                obj_type = ref.split("/")[0]
                if obj_type == "record:host":
                    new_ip.has_host_record = True
                    host_record_ref = ref
                elif obj_type == "record:a":
                    new_ip.has_a_record = True
                    a_record_ref = ref
                elif obj_type == "record:ptr":
                    new_ip.has_ptr_record = True
                    ptr_record_ref = ref
                # We currently only support RESERVED and MAC_ADDRESS types for fixed address objects.
                elif obj_type == "fixedaddress":
                    if "RESERVATION" in _ip["types"]:
                        new_ip.fixed_address_type = "RESERVED"
                        new_ip.has_fixed_address = True
                        new_ip.fixed_address_ref = ref
                    elif "FA" in _ip["types"]:
                        new_ip.fixed_address_type = "MAC_ADDRESS"
                        new_ip.has_fixed_address = True
                        new_ip.fixed_address_ref = ref

            # We use Nautobot IP Address description for Infoblox Fixed Address name
            if new_ip.has_fixed_address:
                fixed_address = fixed_addresses.get(new_ip.fixed_address_ref) or {}
                new_ip.description = fixed_address.get("name") or ""
                new_ip.fixed_address_comment = fixed_address.get("comment") or ""

            # Default type is `host` but fixed address records must be `dhcp`
            if (
                new_ip.has_fixed_address
                and self.config.fixed_address_type != FixedAddressTypeChoices.DONT_CREATE_RECORD
            ):
                new_ip.ip_addr_type = "dhcp"

            # Load individual DNS records from the pre-fetched record maps
            if new_ip.has_a_record and a_record_ref:
                self._load_dns_a_record_for_ip(
                    a_record=a_records.get(a_record_ref), ref=a_record_ref, ip_record=new_ip, namespace=namespace
                )
            if new_ip.has_host_record and host_record_ref:
                self._load_dns_host_record_for_ip(
                    host_record=host_records.get(host_record_ref),
                    ref=host_record_ref,
                    ip_record=new_ip,
                    namespace=namespace,
                )
            if new_ip.has_ptr_record and ptr_record_ref:
                self._load_dns_ptr_record_for_ip(
                    ptr_record=ptr_records.get(ptr_record_ref),
                    ref=ptr_record_ref,
                    ip_record=new_ip,
                    namespace=namespace,
                )

            if new_ip.has_fixed_address or new_ip.has_a_record or new_ip.has_host_record:
                self.add(new_ip)

    def _load_dns_host_record_for_ip(self, host_record: dict, ref: str, ip_record: object, namespace: str):
        """Load the DNS Host record.

        Args:
            host_record (dict): Pre-fetched Host record dict, or None if not present in the bulk fetch
            ref (list): Host record reference
            ip_record (object): Parent IP Address record
            namespace (str): Namespace of this record
        """
        if not host_record:
            self.job.logger.warning(f"Host record {ref} not found, likely dynamic and expired.")
            return
        record_ext_attrs = self._get_ext_attr_dict(
            extattrs=host_record.get("extattrs", {}), excluded_attrs=self.excluded_attrs
        )

        new_host_record = self.dnshostrecord(
            address=ip_record.address,
            prefix=ip_record.prefix,
            prefix_length=ip_record.prefix_length,
            namespace=namespace,
            dns_name=host_record["name"],
            ip_addr_type=ip_record.ip_addr_type,
            description=host_record.get("comment") or "",
            status=ip_record.status,
            ext_attrs=record_ext_attrs,
            ref=ref,
        )

        self.add(new_host_record)

    def _load_dns_a_record_for_ip(self, a_record: dict, ref: str, ip_record: object, namespace: str):
        """Load the DNS A record.

        Args:
            a_record (dict): Pre-fetched A record dict, or None if not present in the bulk fetch
            ref (list): A record reference
            ip_record (object): Parent IP Address record
            namespace (str): Namespace of this record
        """
        if not a_record:
            self.job.logger.warning(f"A record {ref} not found, likely dynamic and expired.")
            return
        record_ext_attrs = self._get_ext_attr_dict(
            extattrs=a_record.get("extattrs", {}), excluded_attrs=self.excluded_attrs
        )

        new_a_record = self.dnsarecord(
            address=a_record["ipv4addr"],
            prefix=ip_record.prefix,
            prefix_length=ip_record.prefix_length,
            namespace=namespace,
            dns_name=a_record["name"],
            ip_addr_type=ip_record.ip_addr_type,
            description=a_record.get("comment") or "",
            status=ip_record.status,
            ext_attrs=record_ext_attrs,
            ref=ref,
        )

        self.add(new_a_record)

    def _load_dns_ptr_record_for_ip(self, ptr_record: dict, ref: str, ip_record: object, namespace: str):
        """Load the DNS PTR record.

        Args:
            ptr_record (dict): Pre-fetched PTR record dict, or None if not present in the bulk fetch
            ref (list): PTR record reference
            ip_record (object): Parent IP Address record
            namespace (str): Namespace of this record
        """
        if not ptr_record:
            self.job.logger.warning(f"PTR record {ref} not found, likely dynamic and expired.")
            return
        record_ext_attrs = self._get_ext_attr_dict(
            extattrs=ptr_record.get("extattrs", {}), excluded_attrs=self.excluded_attrs
        )

        new_ptr_record = self.dnsptrrecord(
            address=ptr_record["ipv4addr"],
            prefix=ip_record.prefix,
            prefix_length=ip_record.prefix_length,
            namespace=namespace,
            dns_name=ptr_record["ptrdname"],
            ip_addr_type=ip_record.ip_addr_type,
            description=ptr_record.get("comment") or "",
            status=ip_record.status,
            ext_attrs=record_ext_attrs,
            ref=ref,
        )

        self.add(new_ptr_record)

    def load_vlanviews(self):
        """Load InfobloxVLANView DiffSync model."""
        if self.job.debug:
            self.job.logger.debug("Loading VLAN Views from Infoblox.")
        try:
            vlanviews = self.conn.get_vlanviews()
        except requests.exceptions.HTTPError as err:
            self.job.logger.error(f"Error while loading VLAN views: {str(err)}")
            raise AdapterLoadException(str(err)) from err

        default_ext_attrs = get_default_ext_attrs(review_list=vlanviews, excluded_attrs=self.excluded_attrs)
        for _vv in vlanviews:
            vv_ext_attrs = self._get_ext_attr_dict(extattrs=_vv.get("extattrs", {}), excluded_attrs=self.excluded_attrs)
            new_vv = self.vlangroup(
                name=_vv["name"],
                description=_vv["comment"] if _vv.get("comment") else "",
                ext_attrs={**default_ext_attrs, **vv_ext_attrs},
            )
            self.add(new_vv)

    def load_vlans(self):
        """Load InfobloxVlan DiffSync model."""
        if self.job.debug:
            self.job.logger.debug("Loading VLANs from Infoblox.")
        try:
            vlans = self.conn.get_vlans()
        except requests.exceptions.HTTPError as err:
            self.job.logger.error(f"Error while loading VLANs: {str(err)}")
            raise AdapterLoadException(str(err)) from err

        default_ext_attrs = get_default_ext_attrs(review_list=vlans, excluded_attrs=self.excluded_attrs)
        for _vlan in vlans:
            vlan_ext_attrs = self._get_ext_attr_dict(
                extattrs=_vlan.get("extattrs", {}), excluded_attrs=self.excluded_attrs
            )
            new_vlan = self.vlan(
                name=_vlan["name"],
                vid=_vlan["id"],
                status=_vlan["status"],
                vlangroup=get_vlan_view_name(_vlan["_ref"]),
                description=_vlan["comment"] if _vlan.get("comment") else "",
                ext_attrs={**default_ext_attrs, **vlan_ext_attrs},
            )
            self.add(new_vlan)

    def load(self):
        """Load all models by calling other methods."""
        include_ipv4 = self.config.import_ipv4
        include_ipv6 = self.config.import_ipv6
        sync_filters = self.config.infoblox_sync_filters
        network_view_to_namespace_map = self.config.infoblox_network_view_to_namespace_map

        self.load_network_views(sync_filters=sync_filters, network_view_to_namespace_map=network_view_to_namespace_map)
        if self.config.import_subnets:
            self.load_prefixes(
                include_ipv4=include_ipv4,
                include_ipv6=include_ipv6,
                sync_filters=sync_filters,
                network_view_to_namespace_map=network_view_to_namespace_map,
            )
        if self.config.import_ip_addresses:
            self.load_ipaddresses(network_view_to_namespace_map=network_view_to_namespace_map)
        if self.config.import_vlan_views:
            self.load_vlanviews()
        if self.config.import_vlans:
            self.load_vlans()
        for obj in ["namespace", "prefix", "ipaddress", "vlangroup", "vlan"]:
            if obj in self.dict():
                self.job.logger.info(f"Loaded {len(self.dict()[obj])} {obj} from Infoblox.")

    def sync_complete(self, source, diff, flags=DiffSyncFlags.NONE, logger=None):
        """Add tags and custom fields to synced objects."""
        source.tag_involved_objects(target=self)
