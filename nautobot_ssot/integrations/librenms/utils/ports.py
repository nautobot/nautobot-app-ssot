"""Helpers for syncing LibreNMS ports to Nautobot Interfaces."""

from nautobot.apps.models import mac_unix_expanded_uppercase
from nautobot.core.constants import CHARFIELD_MAX_LENGTH
from nautobot.dcim.choices import InterfaceTypeChoices
from nautobot.dcim.constants import INTERFACE_MTU_MAX, INTERFACE_MTU_MIN
from netaddr import EUI, AddrFormatError

# Only set the LibreNMS Port ID on Interfaces that already exist in Nautobot.
INTERFACE_MODE_PORT_ID = "port_id"
# Create, update and delete Interfaces from LibreNMS ports.
INTERFACE_MODE_FULL = "full"

# Without a column list LibreNMS returns only port_id and ifName for each port.
PORT_COLUMNS = ",".join(
    (
        "port_id",
        "device_id",
        "ifName",
        "ifDescr",
        "ifAlias",
        "ifType",
        "ifMtu",
        "ifPhysAddress",
        "ifAdminStatus",
        "deleted",
    )
)

# LibreNMS reports the IANA ifType. Anything not listed here becomes "other", since the
# ifType of a physical port doesn't say which Nautobot media type it is.
LIBRENMS_IFTYPE_TO_INTERFACE_TYPE = {
    "bridge": InterfaceTypeChoices.TYPE_BRIDGE,
    "ieee8023adLag": InterfaceTypeChoices.TYPE_LAG,
    "l2vlan": InterfaceTypeChoices.TYPE_VIRTUAL,
    "l3ipvlan": InterfaceTypeChoices.TYPE_VIRTUAL,
    "propVirtual": InterfaceTypeChoices.TYPE_VIRTUAL,
    "softwareLoopback": InterfaceTypeChoices.TYPE_VIRTUAL,
    "tunnel": InterfaceTypeChoices.TYPE_VIRTUAL,
}


def normalize_mac_address(value):
    """Return a MAC address in Nautobot's format, or None when it is empty or invalid.

    Args:
        value: MAC address from LibreNMS (`48a98a3453eb`) or Nautobot (`48:A9:8A:34:53:EB`).

    Returns:
        str: MAC address such as `48:A9:8A:34:53:EB`, or None.
    """
    if not value:
        return None
    try:
        return str(EUI(str(value), version=48, dialect=mac_unix_expanded_uppercase))
    except (AddrFormatError, TypeError, ValueError):
        return None


def normalize_mtu(value):
    """Return the MTU as an integer, or None when Nautobot wouldn't accept it."""
    try:
        mtu = int(value)
    except (TypeError, ValueError):
        return None
    if INTERFACE_MTU_MIN <= mtu <= INTERFACE_MTU_MAX:
        return mtu
    return None


def librenms_interface_type(if_type):
    """Return the Nautobot Interface type for a LibreNMS ifType."""
    return LIBRENMS_IFTYPE_TO_INTERFACE_TYPE.get(if_type, InterfaceTypeChoices.TYPE_OTHER)


def librenms_port_attributes(port: dict) -> dict:
    """Return the Interface fields that a full interface sync keeps in step with a LibreNMS port."""
    return {
        "enabled": port.get("ifAdminStatus") != "down",
        "mtu": normalize_mtu(port.get("ifMtu")),
        "description": (port.get("ifAlias") or "")[:CHARFIELD_MAX_LENGTH],
        "mac_address": normalize_mac_address(port.get("ifPhysAddress")),
    }


def nautobot_interface_attributes(interface) -> dict:
    """Return the same fields as `librenms_port_attributes` for a Nautobot Interface."""
    return {
        "enabled": interface.enabled,
        "mtu": interface.mtu,
        "description": interface.description,
        "mac_address": normalize_mac_address(interface.mac_address),
    }
