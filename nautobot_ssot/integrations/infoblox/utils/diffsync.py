"""Utilities for DiffSync related stuff."""

from typing import Optional

from django.contrib.contenttypes.models import ContentType
from nautobot.extras.models import CustomField, Tag
from nautobot.ipam.models import VLAN, IPAddress, Namespace, Prefix

from nautobot_ssot.integrations.infoblox.constant import TAG_COLOR
from nautobot_ssot.integrations.infoblox.utils.ext_attrs import custom_field_key

# Custom fields managed by the integration itself; never compared as Extensibility Attributes.
DEFAULT_EXCLUDED_CFS = frozenset(
    {
        "dhcp_ranges",
        "dns_a_record_comment",
        "dns_host_record_comment",
        "dns_ptr_record_comment",
        "fixed_address_comment",
        "mac_address",
        "ssot_synced_to_infoblox",
    }
)


def create_tag_sync_from_infoblox():
    """Create tag for tagging objects that have been created by Infoblox."""
    tag, _ = Tag.objects.get_or_create(
        name="SSoT Synced from Infoblox",
        defaults={
            "name": "SSoT Synced from Infoblox",
            "description": "Object synced at some point from Infoblox",
            "color": TAG_COLOR,
        },
    )
    for model in [IPAddress, Namespace, Prefix, VLAN]:
        tag.content_types.add(ContentType.objects.get_for_model(model))
    return tag


def get_vlan_view_name(reference):
    """Get the Infoblox vlanview name by the reference resource string.

    Args:
        reference (str): Vlan view Reference resource.

    Returns:
        (str): Vlan view name.

    Returns Response:
        "Nautobot"
    """
    return reference.split("/")[1].split(":")[-1]


def nautobot_vlan_status(status: str) -> str:
    """Return VLAN Status from mapping."""
    statuses = {
        "Active": "ASSIGNED",
        "Deprecated": "UNASSIGNED",
        "Reserved": "RESERVED",
    }
    return statuses[status]


def get_ext_attr_dict(extattrs: dict, excluded_attrs: Optional[list] = None):
    """Rebuild Extensibility Attributes dict into standard k/v pattern.

    The standard extattrs dict pattern is to have the dict look like so:

    {<attribute_key>: {"value": <actual_value>}}

    Args:
        extattrs (dict): Extensibility Attributes dict for object.
        excluded_attrs (list): Extensibility Attributes to exclude, by Infoblox name (`Site Code`) or by the
            Nautobot custom field key derived from it (`site_code`). Both forms must match exactly; the
            custom field key is lowercase.

    Returns:
        dict: Standardized dictionary for Extensibility Attributes.
    """
    excluded = set(excluded_attrs or [])
    fixed_dict = {}
    for key, value in extattrs.items():
        cf_key = custom_field_key(key)
        # Accept either the Infoblox EA name or the Nautobot custom field key derived from it.
        if key in excluded or cf_key in excluded:
            continue
        fixed_dict[cf_key] = value["value"]
    return fixed_dict


def build_vlan_map(vlans: list):
    """Build map of VLAN ID to VLAN name.

    Args:
        vlans (list): List of VLANs assigned to

    Returns:
        dict: Dictionary mapping VLAN ID to VLAN name, VLAN ID, and VLAN View (group).
    """
    vlan_map = {}
    for vlan in vlans:
        vlan_map[vlan["id"]] = {"vid": vlan["id"], "name": vlan["name"], "group": get_vlan_view_name(vlan["vlan"])}
    return vlan_map


def get_valid_custom_fields(cfs: dict, excluded_cfs: Optional[list] = None):
    """Remove custom fields that are on the excluded list.

    Args:
        cfs: custom fields
        excluded_cfs: list of excluded custom fields
    """
    excluded = DEFAULT_EXCLUDED_CFS.union(excluded_cfs or [])
    return {cf_name: val for cf_name, val in cfs.items() if cf_name not in excluded}


def get_default_custom_fields(cf_contenttype: ContentType, excluded_cfs: Optional[list] = None) -> dict:
    """Get default Custom Fields for specific ContentType.

    Args:
        cf_contenttype (ContentType): Specific ContentType to get all Custom Fields for.

    Returns:
        dict: Dictionary of all Custom Fields for a specific object type.
    """
    excluded = DEFAULT_EXCLUDED_CFS.union(excluded_cfs or [])
    customfields = CustomField.objects.filter(content_types=cf_contenttype)
    return {customfield.key: None for customfield in customfields if customfield.key not in excluded}


def map_network_view_to_namespace(value: str, network_view_to_namespace_map: dict, direction: str) -> str:
    """Remaps Infoblox Network View name to Nautobot Namespace name.

    This matters most for mapping default "default" Network View to default Namespace "Global".

    Args:
        network_view (str): Infoblox Network View name

    Returns:
        (str) corresponding Nautobot Namespace name
    """
    network_view_to_namespace = network_view_to_namespace_map

    namespace_to_network_view = {ns: nv for nv, ns in network_view_to_namespace.items()}

    if direction == "nv_to_ns":
        return network_view_to_namespace.get(value, value)
    if direction == "ns_to_nv":
        return namespace_to_network_view.get(value, value)

    return None


def validate_dns_name(infoblox_client: object, dns_name: str, network_view: str) -> bool:
    """Checks if DNS name matches any of the zones found in Infoblox.

    Args:
        (object) infoblox_conn: Infoblox API client
        (str) dns_name: DNS name
        (str) network_view: network view name

    Returns:
        (bool)
    """
    dns_view = infoblox_client.get_dns_view_for_network_view(network_view=network_view)
    zones = infoblox_client.get_authoritative_zones_for_dns_view(view=dns_view)
    dns_name_valid = False
    for zone in zones:
        if zone["fqdn"] in dns_name:
            dns_name_valid = True
            break

    return dns_name_valid
