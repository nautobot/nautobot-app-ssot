"""Constants for the Proxmox VE SSoT integration."""

from nautobot.dcim.choices import InterfaceTypeChoices

# SSoT tag applied to every synced object.
SSOT_TAG_NAME = "SSoT Synced from Proxmox"
SSOT_TAG_DESCRIPTION = "Object synced at some point from Proxmox VE to Nautobot"

# Custom field that is set to the date of the last sync.
SSOT_CUSTOM_FIELD_KEY = "last_synced_from_proxmox_on"
SSOT_CUSTOM_FIELD_LABEL = "Last synced from Proxmox on"

# VirtualMachine custom fields. The key identifies a VM across renames; see `VirtualMachineModel`.
VM_KEY_CF = "proxmox_vm_key"
VM_KEY_CF_LABEL = "Proxmox VM Key"
VMID_CF = "proxmox_vmid"
VMID_CF_LABEL = "Proxmox VMID"

# MetadataType marking Tags that come from Proxmox VE; the sync only adds or removes marked tags on VMs.
PROXMOX_TAG_METADATA_TYPE = "Proxmox VE Tag"
PROXMOX_TAG_METADATA_DESCRIPTION = "Tag read from Proxmox VE and managed on VMs by the Proxmox VE sync"

# Custom relationship linking a VirtualMachine to its host node Device (one-to-many).
HOST_RELATIONSHIP_LABEL = "Proxmox VM Host"
HOST_RELATIONSHIP_KEY = "proxmox_vm_host"

# Custom relationships that link VirtualMachines and node Devices to the config that syncs them (one-to-many). A config
# loads, updates, and deletes only the VMs and nodes that these relationships link to it.
CONFIG_VMS_RELATIONSHIP_LABEL = "Proxmox VE Config VMs"
CONFIG_VMS_RELATIONSHIP_KEY = "proxmox_config_vms"
CONFIG_NODES_RELATIONSHIP_LABEL = "Proxmox VE Config Nodes"
CONFIG_NODES_RELATIONSHIP_KEY = "proxmox_config_nodes"
# Nautobot displays this label for the linked config on the VM or Device page.
CONFIG_RELATIONSHIP_DESTINATION_LABEL = "Proxmox VE Config"

# Node hardware/version detail stored on the node Device's custom fields.
NODE_PVE_VERSION_CF = "proxmox_pve_version"
NODE_CPU_COUNT_CF = "proxmox_cpu_count"
NODE_MEMORY_GB_CF = "proxmox_memory_gb"

# ClusterType created for Proxmox VE clusters.
CLUSTER_TYPE_NAME = "Proxmox VE"

# Node-as-Device prerequisites created for Proxmox VE nodes.
NODE_MANUFACTURER_NAME = "Proxmox"
NODE_DEVICE_TYPE_NAME = "Proxmox Node"
NODE_DEVICE_ROLE_NAME = "Proxmox Node"

# Maps Proxmox VE node network interface types to Nautobot DCIM interface types.
NODE_INTERFACE_TYPE_MAP = {
    "eth": InterfaceTypeChoices.TYPE_1GE_FIXED,
    "bond": InterfaceTypeChoices.TYPE_LAG,
    "OVSBond": InterfaceTypeChoices.TYPE_LAG,
    "bridge": InterfaceTypeChoices.TYPE_BRIDGE,
    "OVSBridge": InterfaceTypeChoices.TYPE_BRIDGE,
    "vlan": InterfaceTypeChoices.TYPE_VIRTUAL,
}

# Values used when building Nautobot Status/Namespace/Prefix objects during Proxmox VE sync.
ACTIVE_STATUS_NAME = "Active"
GLOBAL_NAMESPACE_NAME = "Global"
NETWORK_PREFIX_TYPE = "network"


def get_ssot_tag_name(config) -> str:
    """Return the configured SSoT sync tag name, falling back to the built-in default.

    Args:
        config (Optional[SSOTProxmoxConfig]): The integration configuration object, or `None`.

    Returns:
        str: The tag name to use for SSoT-synced objects.
    """
    return getattr(getattr(config, "default_ssot_tag", None), "name", None) or SSOT_TAG_NAME
