"""Constants used by IPFabric Integration."""

from django.conf import settings

CONFIG = settings.PLUGINS_CONFIG.get("nautobot_ssot", {})

# Required Settings
IPFABRIC_HOST = CONFIG.get("ipfabric_host")
IPFABRIC_API_TOKEN = CONFIG.get("ipfabric_api_token")
IPFABRIC_SSL_VERIFY = CONFIG.get("ipfabric_ssl_verify")
NAUTOBOT_HOST = CONFIG.get("nautobot_host")
# Optional Settings
IPFABRIC_TIMEOUT = int(CONFIG.get("ipfabric_timeout", 15))
DEFAULT_DEVICE_ROLE = CONFIG.get("ipfabric_default_device_role", "Network Device")
DEFAULT_DEVICE_ROLE_COLOR = CONFIG.get("ipfabric_default_device_role_color", "ff0000")
SYNC_IPF_DEV_TYPE_TO_ROLE = CONFIG.get("ipfabric_sync_ipf_dev_type_to_role", True)
DEFAULT_DEVICE_STATUS = CONFIG.get("ipfabric_default_device_status", "Active")
DEFAULT_DEVICE_STATUS_COLOR = CONFIG.get("ipfabric_default_device_status_color", "ff0000")
DEFAULT_INTERFACE_MAC = CONFIG.get("ipfabric_default_interface_mac", "00:00:00:00:00:01")
DEFAULT_INTERFACE_MTU = int(CONFIG.get("ipfabric_default_interface_mtu", 1500))
DEFAULT_INTERFACE_TYPE = CONFIG.get("ipfabric_default_interface_type", "1000base-t")
DEFAULT_CABLE_STATUS = CONFIG.get("ipfabric_default_cable_status", "Connected")

# What IP Fabric observed of an Interface at the last discovery. Custom fields rather than Nautobot
# fields, because Nautobot's own fields hold the state an Interface is meant to be in.
INTERFACE_L1_CF_NAME = "ipfabric_state_l1"
INTERFACE_L2_CF_NAME = "ipfabric_state_l2"
INTERFACE_REASON_CF_NAME = "ipfabric_state_reason"

INTERFACE_STATE_FIELDS = {
    "state_l1": INTERFACE_L1_CF_NAME,
    "state_l2": INTERFACE_L2_CF_NAME,
    "state_reason": INTERFACE_REASON_CF_NAME,
}
# How IP Fabric reports a console server port is configured on the device. Custom fields rather than
# Nautobot fields: the port's own `label` is often written by hand in a CMDB, and keeping the label the
# device is configured with beside it lets the two be compared rather than one overwriting the other.
CONSOLE_SERVER_PORT_LABEL_CF_NAME = "ipfabric_port_label"
CONSOLE_SERVER_PORT_PINOUT_CF_NAME = "ipfabric_port_pinout"
CONSOLE_SERVER_PORT_FLOW_CONTROL_CF_NAME = "ipfabric_port_flow_control"
CONSOLE_SERVER_PORT_LOGGING_LEVEL_CF_NAME = "ipfabric_port_logging_level"

# Each console server port attribute, the custom field it is written to, and the column of IP
# Fabric's `tables/serial-ports` it is read from.
CONSOLE_SERVER_PORT_FIELDS = {
    "label": (CONSOLE_SERVER_PORT_LABEL_CF_NAME, "label"),
    "pinout": (CONSOLE_SERVER_PORT_PINOUT_CF_NAME, "pinout"),
    "flow_control": (CONSOLE_SERVER_PORT_FLOW_CONTROL_CF_NAME, "flowControl"),
    "logging_level": (CONSOLE_SERVER_PORT_LOGGING_LEVEL_CF_NAME, "loggingLevel"),
}

# What IP Fabric's part inventory reports about an Inventory Item beyond the fields Nautobot has for it.
INVENTORY_ITEM_DESCRIPTION_CF_NAME = "ipfabric_part_description"
INVENTORY_ITEM_VERSION_ID_CF_NAME = "ipfabric_part_version_id"

# Each Inventory Item attribute kept in a custom field, and the custom field it is written to.
INVENTORY_ITEM_CUSTOM_FIELDS = {
    "part_description": INVENTORY_ITEM_DESCRIPTION_CF_NAME,
    "part_version_id": INVENTORY_ITEM_VERSION_ID_CF_NAME,
}

SAFE_DELETE_DEVICE_STATUS = CONFIG.get("ipfabric_safe_delete_device_status", "Offline")
SAFE_DELETE_LOCATION_STATUS = CONFIG.get("ipfabric_safe_delete_location_status", "Decommissioning")
SAFE_DELETE_VLAN_STATUS = CONFIG.get("ipfabric_safe_delete_vlan_status", "Deprecated")
SAFE_DELETE_IPADDRESS_STATUS = CONFIG.get("ipfabric_safe_delete_ipaddress_status", "Deprecated")
SAFE_DELETE_CABLE_STATUS = CONFIG.get("ipfabric_safe_delete_cable_status", "Decommissioning")
SAFE_DELETE_VRF_STATUS = CONFIG.get("ipfabric_safe_delete_vrf_status", "Deprecated")
SAFE_DELETE_PREFIX_STATUS = CONFIG.get("ipfabric_safe_delete_prefix_status", "Deprecated")
# The Tags marking what this sync wrote and what Safe Delete Mode set aside. Configurable so that two
# IP Fabric instances, or another system, can each mark their own objects in one Nautobot.
DEFAULT_SYNCED_TAG_NAME = "SSoT Synced from IPFabric"
SYNCED_TAG_NAME = CONFIG.get("ipfabric_synced_tag", DEFAULT_SYNCED_TAG_NAME)
SAFE_DELETE_TAG_NAME = CONFIG.get("ipfabric_safe_delete_tag", "SSoT Safe Delete")
# How the Devices of a stack are named, from the stack's IP Fabric hostname and each member's number.
# See `utilities.utils.stack_device_name`.
STACK_MEMBER_NAME = CONFIG.get("ipfabric_stack_member_name", "{hostname}-member{member}")
STACK_MASTER_NAME = CONFIG.get("ipfabric_stack_master_name", "{hostname}")
# The serial IP Fabric keys a Device on, which is not what Nautobot's `serial` means. Nautobot
# documents that field as the chassis serial, which IP Fabric reports separately as `snHw`. Recorded
# beside the Device so the two are not confused, and so the key a run matched on stays visible.
DEVICE_UNIQUE_SERIAL_CF_NAME = "ipfabric_unique_serial"

LAST_SYNCHRONIZED_CF_NAME = "last_synced_from_sor"
# Name of the Interface the IP Fabric adapter fabricates to carry a NAT management address. Both
# adapters need it: one to invent it, the other to recognise one an earlier run left behind.
PSEUDO_MANAGEMENT_INTERFACE_NAME = "pseudo_mgmt"
IP_FABRIC_USE_CANONICAL_INTERFACE_NAME = CONFIG.get("ipfabric_use_canonical_interface_name", False)
# How many rows Bulk Write Mode inserts per statement. Tunable because it is the blast radius of a
# refused batch as well as the size of an insert: a batch the database refuses is narrowed by halving
# to find the rows at fault, so a smaller batch costs less to recover from and more statements to
# write. Floored at one, since a batch of none would insert nothing and loop forever.
BULK_WRITE_BATCH_SIZE = max(1, int(CONFIG.get("ipfabric_bulk_write_batch_size", 1000)))
