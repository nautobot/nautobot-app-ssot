"""Adapter for Proxmox VE objects."""

#  pylint: disable=too-many-arguments
#  pylint: disable=too-many-branches
#  pylint: disable=too-many-locals
import ipaddress
import re
from collections import defaultdict
from typing import Callable, Dict, Iterable, List, Optional, Tuple, Union

from diffsync import Adapter
from nautobot.dcim.choices import InterfaceTypeChoices
from nautobot.virtualization.models import VirtualMachine

from nautobot_ssot.integrations.proxmox.choices import PrimaryIpSortByChoices
from nautobot_ssot.integrations.proxmox.constants import (
    ACTIVE_STATUS_NAME,
    NODE_INTERFACE_TYPE_MAP,
    get_ssot_tag_name,
)
from nautobot_ssot.integrations.proxmox.diffsync.models.proxmox import (
    ClusterGroupModel,
    ClusterModel,
    DeviceInterfaceModel,
    DeviceModel,
    IPAddressModel,
    PrefixModel,
    TagModel,
    VirtualMachineModel,
    VMInterfaceModel,
    config_vm_filter,
    device_interface_sort_key,
    vm_interface_sort_key,
)

MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$")


def create_ipaddr(address: str) -> Union[ipaddress.IPv4Address, ipaddress.IPv6Address]:
    """Create an IPv4 or IPv6 address object from a string.

    Args:
        address (str): The IP address string to parse.

    Returns:
        Union[ipaddress.IPv4Address, ipaddress.IPv6Address]: The parsed address object.
    """
    try:
        ip_address = ipaddress.IPv4Address(address)
    except ipaddress.AddressValueError:
        ip_address = ipaddress.IPv6Address(address)
    return ip_address


def parse_net_config(net_string: str) -> Dict[str, str]:
    """Parse a Proxmox `netN` config string into a dict of key/value pairs.

    QEMU example: `virtio=AA:BB:CC:DD:EE:FF,bridge=vmbr0,tag=10`
    LXC example:  `name=eth0,bridge=vmbr0,hwaddr=AA:BB:CC:DD:EE:FF,ip=10.0.0.5/24,gw=10.0.0.1`

    Args:
        net_string (str): The raw Proxmox `netN` configuration string.

    Returns:
        dict: The parsed key/value pairs from the config string.
    """
    parts = {}
    for item in net_string.split(","):
        if "=" in item:
            key, value = item.split("=", 1)
            parts[key.strip()] = value.strip()
    return parts


def mac_from_net_parts(parts: Dict[str, str]) -> Optional[str]:
    """Return the MAC address from parsed `netN` parts (QEMU `<model>=` or LXC `hwaddr=`).

    Args:
        parts (dict): The parsed `netN` key/value pairs from `parse_net_config`.

    Returns:
        Optional[str]: The MAC address if found, otherwise `None`.
    """
    if parts.get("hwaddr"):
        return parts["hwaddr"]
    for value in parts.values():
        if MAC_RE.match(value):
            return value
    return None


def build_vm_key(resource: dict, vm_config: dict, config_pk) -> str:
    """Build the key that identifies a VM across renames and moves between clusters.

    QEMU VMs use the SMBIOS UUID from their config, which Proxmox VE never reuses. LXC containers and QEMU VMs
    without an SMBIOS UUID use the VMID, scoped to the config because each Proxmox VE instance numbers VMs
    from 100.

    Args:
        resource (dict): The Proxmox VE VM/container resource entry.
        vm_config (dict): The VM's QEMU or LXC config.
        config_pk (UUID): The primary key of the `SSOTProxmoxConfig` being synced.

    Returns:
        str: `uuid:<SMBIOS UUID>` or `vmid:<config pk>:<VMID>`.
    """
    if resource.get("type") == "qemu":
        smbios_uuid = parse_net_config(vm_config.get("smbios1") or "").get("uuid")
        if smbios_uuid:
            return f"uuid:{smbios_uuid.lower()}"
    return f"vmid:{config_pk}:{resource.get('vmid')}"


def bytes_to_mb(value: Optional[int]) -> Optional[int]:
    """Convert a byte count to whole MB (Nautobot VirtualMachine.memory is in MB).

    Args:
        value (Optional[int]): The byte count to convert.

    Returns:
        Optional[int]: The value in whole MB, or `None` if `value` is falsy.
    """
    return int(value / 1024**2) if value else None


def bytes_to_gb(value: Optional[int]) -> Optional[int]:
    """Convert a byte count to whole GB (Nautobot VirtualMachine.disk is in GB).

    Args:
        value (Optional[int]): The byte count to convert.

    Returns:
        Optional[int]: The value in whole GB, or `None` if `value` is falsy.
    """
    return int(value / 1024**3) if value else None


class ProxmoxDiffSync(Adapter):
    """Proxmox VE adapter for DiffSync."""

    tag = TagModel
    clustergroup = ClusterGroupModel
    cluster = ClusterModel
    device = DeviceModel
    device_interface = DeviceInterfaceModel
    virtual_machine = VirtualMachineModel
    interface = VMInterfaceModel
    ip_address = IPAddressModel
    prefix = PrefixModel

    top_level = ["tag", "prefix", "clustergroup", "cluster", "device", "virtual_machine", "ip_address"]

    def __init__(self, *args, job=None, sync=None, client, config, cluster_filters, **kwargs):
        """Initialize the ProxmoxDiffSync.

        Args:
            job (ProxmoxDataSource): The running SSoT job.
            sync (Sync): The Sync record for this run.
            client (ProxmoxClient): Authenticated Proxmox VE API client.
            config (SSOTProxmoxConfig): The integration config.
            cluster_filters (QuerySet): Clusters to limit the sync to.
        """
        super().__init__(*args, **kwargs)
        self.job = job
        self.sync = sync
        self.client = client
        self.config = config
        self.cluster_filters = cluster_filters
        # Set to `False` when the config's cluster is not in the Cluster Filters, or when Proxmox VE returns no VMs
        # while Nautobot has some. The Nautobot adapter then loads no VMs, so the sync doesn't change them.
        self.vms_in_scope = True
        self.ip_address_map = {}
        # Proxmox node name -> Device name.
        self.node_device_map = {}
        # Proxmox node name -> management IP from /cluster/status, preferred as the node primary IP.
        self.node_mgmt_ip = {}
        self.cluster_name = None
        # VMIDs of VMs skipped for an unmapped status or an unreadable config. The Nautobot adapter does not load them,
        # so the sync does not change them.
        self.skipped_vmids = set()
        # VMIDs of QEMU VMs whose IP addresses could not be read, because the VM is not running or its guest agent did
        # not answer. The Nautobot adapter does not load their IP addresses, so the sync does not change them.
        self.unread_ip_vmids = set()

    def load_clusters(self) -> None:
        """Load the Cluster Group and Cluster from Proxmox VE cluster status."""
        status = self.client.get_cluster_status()
        cluster_entry = next((entry for entry in status if entry.get("type") == "cluster"), None)

        for entry in status:
            if entry.get("type") == "node" and entry.get("name") and entry.get("ip"):
                self.node_mgmt_ip[entry["name"]] = entry["ip"]

        if self.config.use_clusters and cluster_entry:
            self.cluster_name = cluster_entry["name"]
        else:
            self.cluster_name = self.config.default_cluster_name

        self.get_or_instantiate(self.clustergroup, {"name": self.config.default_clustergroup_name})
        self.get_or_instantiate(self.cluster, {"name": self.cluster_name})

    def load_nodes(self) -> None:
        """Load Proxmox VE nodes as Nautobot Devices."""
        nodes = self.client.get_nodes()
        self.job.log_debug(message=f"Loading Proxmox VE nodes: {nodes}")
        for node in nodes:
            node_name = node.get("node")
            if not node_name:
                continue
            # The sync skips this node, so its Device and interfaces are absent from the source and are not changed in
            # Nautobot.
            if node.get("status") != "online":
                self.job.logger.warning(f"Node {node_name} is {node.get('status')}, skipping.")
                continue
            node_status = self.client.get_node_status(node_name)
            node_network = self.client.get_node_network(node_name)
            if node_status is None or node_network is None:
                self.job.logger.warning(
                    "Unable to read status or network config for node %s, skipping: %s",
                    node_name,
                    self.client.last_error,
                )
                continue
            memory_total = (node_status.get("memory") or {}).get("total")
            diffsync_device, _ = self.get_or_instantiate(
                self.device,
                {"name": node_name},
                {
                    "device_type__model": self.config.default_device_type.model,
                    "role__name": self.config.default_device_role.name,
                    "location__name": self.config.default_location.name,
                    "tenant__name": self._tenant_name,
                    "status__name": ACTIVE_STATUS_NAME,
                    "clusters": [{"name": self.cluster_name}],
                    "pve_version": node_status.get("pveversion"),
                    "cpu_count": (node_status.get("cpuinfo") or {}).get("cpus"),
                    "memory_gb": bytes_to_gb(memory_total),
                    "proxmox_config__name": self.config.name,
                },
            )
            self.node_device_map[node_name] = node_name
            self.load_node_interfaces(node_name, diffsync_device, node_network)

    def load_node_interfaces(self, node_name: str, diffsync_device: DeviceModel, interfaces: List[dict]) -> None:
        """Load a node's network interfaces as DCIM Interfaces on its Device, with their links and IPs.

        Args:
            node_name (str): The Proxmox VE node name.
            diffsync_device (DeviceModel): The node's Device DiffSync model.
            interfaces (List[dict]): The node's `/nodes/{node}/network` entries.
        """
        self.job.log_debug(message=f"Loading network interfaces for node {node_name}: {interfaces}")

        # First pass: map each member interface to its bridge, bond, or VLAN parent.
        member_bridge, member_lag, member_parent = {}, {}, {}
        for entry in interfaces:
            iface_name = entry.get("iface")
            iface_type = entry.get("type")
            if iface_type in ("bridge", "OVSBridge"):
                for port in (entry.get("bridge_ports") or "").split():
                    member_bridge[port] = iface_name
            elif iface_type in ("bond", "OVSBond"):
                for slave in (entry.get("slaves") or "").split():
                    member_lag[slave] = iface_name
            if iface_type == "vlan":
                raw = entry.get("vlan-raw-device") or (iface_name.split(".")[0] if "." in iface_name else None)
                if raw and raw != iface_name:
                    member_parent[iface_name] = raw

        # Second pass: create the interfaces, their relationships, and their IPs.
        # Fall back to the built-in type map if the config field is empty.
        type_map = self.config.default_node_interface_type_map or NODE_INTERFACE_TYPE_MAP
        node_ipv4 = []
        for entry in interfaces:
            iface_name = entry.get("iface")
            if not iface_name:
                continue
            mtu = entry.get("mtu")
            diffsync_interface, _ = self.get_or_instantiate(
                self.device_interface,
                {"name": iface_name, "device__name": node_name},
                {
                    "type": type_map.get(entry.get("type"), InterfaceTypeChoices.TYPE_OTHER),
                    "enabled": bool(entry.get("active")),
                    "status__name": ACTIVE_STATUS_NAME,
                    "mtu": int(mtu) if mtu else None,
                    "bridge__name": member_bridge.get(iface_name),
                    "lag__name": member_lag.get(iface_name),
                    "parent_interface__name": member_parent.get(iface_name),
                },
            )
            diffsync_device.add_child(diffsync_interface)
            node_ipv4 += self._load_node_interface_ips(entry, iface_name, node_name)

        self._set_node_primary_ip(node_name, diffsync_device, node_ipv4)

    def _load_node_interface_ips(self, entry: dict, iface_name: str, node_name: str) -> List[ipaddress.IPv4Address]:
        """Record IPs configured on a node interface.

        Args:
            entry (dict): The Proxmox network entry for this interface.
            iface_name (str): The interface name.
            node_name (str): The Proxmox VE node name.

        Returns:
            List[ipaddress.IPv4Address]: The IPv4 addresses found on this interface.
        """
        ipv4_found = []
        assignment = {"name": iface_name, "device__name": node_name}
        node_namespace = self.config.node_namespace.name
        for cidr_key in ("cidr", "cidr6"):
            cidr = entry.get(cidr_key)
            if cidr and "/" in cidr:
                host, _, prefix_length = cidr.partition("/")
                ipv4, _ = self._record_ip(host, int(prefix_length), "interfaces", assignment, node_namespace)
                ipv4_found += ipv4
        # Fallback for IPv4 entries that have `address` and `netmask` but no `cidr`.
        if not entry.get("cidr") and entry.get("address") and entry.get("netmask"):
            netmask = entry["netmask"]
            try:
                prefix_length = bin(int(ipaddress.IPv4Address(netmask))).count("1")
            except ipaddress.AddressValueError:
                prefix_length = None
            if prefix_length is not None:
                ipv4, _ = self._record_ip(entry["address"], prefix_length, "interfaces", assignment, node_namespace)
                ipv4_found += ipv4
        return ipv4_found

    def _set_node_primary_ip(
        self, node_name: str, diffsync_device: DeviceModel, node_ipv4: List[ipaddress.IPv4Address]
    ) -> None:
        """Set the node Device's primary IPv4, preferring the cluster management IP.

        Args:
            node_name (str): The Proxmox VE node name.
            diffsync_device (DeviceModel): The node's Device DiffSync model.
            node_ipv4 (List[ipaddress.IPv4Address]): IPv4 addresses found on the node's interfaces.
        """
        mgmt_ip = self.node_mgmt_ip.get(node_name)
        if mgmt_ip and any(str(addr) == mgmt_ip for addr in node_ipv4):
            diffsync_device.primary_ip4__host = mgmt_ip
        elif node_ipv4:
            node_ipv4.sort()
            diffsync_device.primary_ip4__host = str(node_ipv4[0])

    def _vm_tag_list(self, resource: dict) -> List[dict]:
        """Build the tag list for a VM, always including the SSoT tag.

        Args:
            resource (dict): The Proxmox VE VM/container resource entry.

        Returns:
            List[dict]: The tag identifiers to assign to the VM, sorted by name.
        """
        tags = [{"name": get_ssot_tag_name(self.config)}]
        if self.config.sync_proxmox_tags and resource.get("tags"):
            for raw_tag in re.split(r"[;,]", resource["tags"]):
                raw_tag = raw_tag.strip()
                if raw_tag:
                    self.get_or_instantiate(self.tag, {"name": raw_tag})
                    tags.append({"name": raw_tag})
        return sorted(tags, key=lambda item: item["name"].lower())

    def load_virtual_machines(self) -> None:
        """Load QEMU VMs (and LXC containers if enabled) from /cluster/resources."""
        if self.cluster_filters and self.cluster_name not in {cluster.name for cluster in self.cluster_filters}:
            self.vms_in_scope = False
            self.job.logger.info(f"Cluster '{self.cluster_name}' is not in the selected Cluster Filters, skipping VMs.")
            return
        all_resources = self.client.get_resources(resource_type="vm")
        if not all_resources:
            nautobot_vm_count = self._count_config_vms()
            if nautobot_vm_count:
                # An API token without VM permissions gets an empty list rather than an error.
                self.vms_in_scope = False
                self.job.logger.error(
                    "Proxmox VE returned no Virtual Machines, but Nautobot has %s for this config. Virtual Machines "
                    "were not changed. Check that the API token has the VM.Audit permission. If the cluster really "
                    "has no Virtual Machines, delete them in Nautobot.",
                    nautobot_vm_count,
                )
                return
        resources = [resource for resource in all_resources if self._is_vm(resource)]
        duplicate_names = self._duplicate_vm_names(resources)
        for resource in resources:
            name = self._vm_name(resource)
            if name in duplicate_names:
                self.skipped_vmids.add(resource.get("vmid"))
                continue
            node = resource.get("node")
            status_key = resource.get("status", "stopped")
            status_name = self.config.default_vm_status_map.get(status_key)
            if not status_name:
                self.job.logger.warning(f"Unknown Proxmox VM status '{status_key}' for {name}, skipping.")
                self.skipped_vmids.add(resource.get("vmid"))
                continue

            # Read the config first, so an unreadable VM is skipped rather than synced without interfaces.
            vm_config = self._get_vm_config(resource)
            if vm_config is None:
                self.job.logger.warning(
                    "Unable to read config for %s on node %s, skipping: %s", name, node, self.client.last_error
                )
                self.skipped_vmids.add(resource.get("vmid"))
                continue

            attrs = {
                "name": name,
                "cluster__name": self.cluster_name,
                "vmid": resource.get("vmid"),
                "status__name": status_name,
                "vcpus": resource.get("maxcpu"),
                "memory": bytes_to_mb(resource.get("maxmem")),
                "disk": bytes_to_gb(resource.get("maxdisk")),
                "tags": self._vm_tag_list(resource),
                "proxmox_config__name": self.config.name,
                "tenant__name": self._tenant_name,
            }
            # A host Device only exists when nodes are synced.
            if self.config.sync_nodes_as_devices and node in self.node_device_map:
                attrs["host_device"] = {"name": self.node_device_map[node]}

            vm_key = build_vm_key(resource, vm_config, self.config.pk)
            diffsync_vm, created = self.get_or_instantiate(self.virtual_machine, {"vm_key": vm_key}, attrs)
            if not created:
                self.job.logger.warning(
                    f"Virtual Machine '{name}' has the same key as another VM ({vm_key}), skipping."
                )
                continue

            self.load_vm_interfaces(resource, vm_config, diffsync_vm)

    def _count_config_vms(self) -> int:
        """Return the number of Virtual Machines in Nautobot that this config syncs.

        Returns:
            int: The number of the config's VMs.
        """
        return VirtualMachine.objects.filter(**config_vm_filter(self.config)).count()

    def _is_vm(self, resource: dict) -> bool:
        """Return whether a `/cluster/resources` entry is a QEMU VM or LXC container that the config syncs.

        Templates, and LXC containers when *Sync LXC* is disabled, are not synced. The VMIDs of skipped containers
        are added to `skipped_vmids`. The Nautobot adapter doesn't load those VMIDs, so the sync doesn't change the
        containers that are already in Nautobot.

        Args:
            resource (dict): An entry from `/cluster/resources`.

        Returns:
            bool: `True` if the entry is synced.
        """
        resource_type = resource.get("type")
        if resource_type not in ("qemu", "lxc"):
            return False
        if resource_type == "lxc" and not self.config.sync_lxc:
            self.skipped_vmids.add(resource.get("vmid"))
            return False
        if resource.get("template"):
            self.job.log_debug(message=f"Skipping template {resource.get('name')}.")
            return False
        return True

    @staticmethod
    def _vm_name(resource: dict) -> str:
        """Return the Nautobot name of a VM: its Proxmox VE name, or `<type>-<vmid>` when it has none.

        Args:
            resource (dict): An entry from `/cluster/resources`.

        Returns:
            str: The VM name.
        """
        return resource.get("name") or f"{resource.get('type')}-{resource.get('vmid')}"

    def _duplicate_vm_names(self, resources: List[dict]) -> set:
        """Return the names that more than one VM has, and log a warning for each.

        VMs with a duplicated name are not synced, so the sync does not choose between them by the order that
        Proxmox VE lists them in.

        Args:
            resources (List[dict]): The synced entries from `/cluster/resources`.

        Returns:
            set: The duplicated names.
        """
        vmids_by_name = defaultdict(list)
        for resource in resources:
            vmids_by_name[self._vm_name(resource)].append(resource.get("vmid"))
        duplicates = {name: vmids for name, vmids in vmids_by_name.items() if len(vmids) > 1}
        for name, vmids in duplicates.items():
            self.job.logger.warning(
                "Virtual Machines %s in cluster '%s' have the same name '%s'. They are not synced, and their "
                "records in Nautobot are not changed, until each of them has a unique name in Proxmox VE.",
                ", ".join(str(vmid) for vmid in sorted(vmids)),
                self.cluster_name,
                name,
            )
        return set(duplicates)

    def _get_vm_config(self, resource: dict) -> Optional[dict]:
        """Return a VM's QEMU or LXC config.

        Args:
            resource (dict): The Proxmox VE VM/container resource entry.

        Returns:
            Optional[dict]: The VM config, or `None` if it could not be read.
        """
        if resource.get("type") == "qemu":
            return self.client.get_qemu_config(resource.get("node"), resource.get("vmid"))
        return self.client.get_lxc_config(resource.get("node"), resource.get("vmid"))

    def load_vm_interfaces(self, resource: dict, vm_config: dict, diffsync_vm: VirtualMachineModel) -> None:
        """Load interfaces and IPs for a VM using the QEMU or LXC code path.

        Args:
            resource (dict): The Proxmox VE VM/container resource entry.
            vm_config (dict): The VM's QEMU or LXC config.
            diffsync_vm (VirtualMachineModel): The VM DiffSync model to attach interfaces to.
        """
        node = resource.get("node")
        vmid = resource.get("vmid")
        resource_type = resource.get("type")

        if resource_type == "qemu":
            agent_interfaces = None
            if resource.get("status") == "running":
                agent_interfaces = self.client.get_qemu_agent_interfaces(node, vmid)
            if agent_interfaces is None:
                self.unread_ip_vmids.add(vmid)
            self._load_qemu_interfaces(vm_config, agent_interfaces or [], diffsync_vm)
        else:
            self._load_lxc_interfaces(vm_config, diffsync_vm)

    def _instantiate_interface(self, name: str, mac: Optional[str], diffsync_vm: VirtualMachineModel):
        """Create/get a VMInterface DiffSync model and attach it to the VM.

        Args:
            name (str): The interface name.
            mac (Optional[str]): The interface's MAC address, if known.
            diffsync_vm (VirtualMachineModel): The VM DiffSync model to attach the interface to.

        Returns:
            VMInterfaceModel: The created/existing VMInterface DiffSync model.
        """
        diffsync_interface, _ = self.get_or_instantiate(
            self.interface,
            {"name": name, "vm_key": diffsync_vm.vm_key},
            {
                "enabled": True,
                "status__name": ACTIVE_STATUS_NAME,
                "mac_address": mac.upper() if mac else None,
            },
        )
        diffsync_vm.add_child(diffsync_interface)
        return diffsync_interface

    def _load_vm_interfaces_from_config(
        self,
        vm_config: dict,
        diffsync_vm: VirtualMachineModel,
        get_name: Callable[[str, dict], str],
        get_ip_pairs: Callable[[str, dict, Optional[str]], Iterable[tuple]],
    ) -> None:
        """Create interfaces and record IPs from a VM's `netN` config entries.

        Args:
            vm_config (dict): The VM's QEMU or LXC config.
            diffsync_vm (VirtualMachineModel): The VM DiffSync model to attach interfaces to.
            get_name (Callable[[str, dict], str]): Returns the interface name for a `netN` key and its parts.
            get_ip_pairs (Callable[[str, dict, Optional[str]], Iterable[tuple]]): Yields `(host, prefix_length)`
                for a `netN` key, its parts, and its MAC.
        """
        addrs4, addrs6 = [], []
        for key, value in vm_config.items():
            if not re.match(r"^net\d+$", key) or not isinstance(value, str):
                continue
            parts = parse_net_config(value)
            mac = mac_from_net_parts(parts)
            diffsync_interface = self._instantiate_interface(get_name(key, parts), mac, diffsync_vm)
            assignment = {"name": diffsync_interface.name, "vm_key": diffsync_vm.vm_key}

            for host, prefix_length in get_ip_pairs(key, parts, mac):
                ipv4, ipv6 = self._record_ip(
                    host, prefix_length, "vm_interfaces", assignment, self.config.vm_namespace.name
                )
                addrs4 += ipv4
                addrs6 += ipv6

        self.load_primary_ip(addrs4, addrs6, diffsync_vm)

    def _load_qemu_interfaces(
        self, vm_config: dict, agent_interfaces: List[dict], diffsync_vm: VirtualMachineModel
    ) -> None:
        """Load QEMU VM interfaces from config, with IPs from the guest agent matched by MAC.

        Args:
            vm_config (dict): The VM's Proxmox QEMU config, as returned by the client.
            agent_interfaces (List[dict]): Interfaces reported by the QEMU guest agent.
            diffsync_vm (VirtualMachineModel): The VM DiffSync model to attach interfaces to.
        """
        agent_by_mac = {}
        for iface in agent_interfaces:
            hw = iface.get("hardware-address")
            if hw:
                agent_by_mac[hw.lower()] = iface

        def qemu_ip_pairs(key, parts, mac):  # pylint: disable=unused-argument
            agent_iface = agent_by_mac.get(mac.lower()) if mac else None
            if not agent_iface:
                return
            for ip_entry in agent_iface.get("ip-addresses", []) or []:
                yield ip_entry.get("ip-address"), ip_entry.get("prefix")

        self._load_vm_interfaces_from_config(
            vm_config, diffsync_vm, get_name=lambda key, parts: key, get_ip_pairs=qemu_ip_pairs
        )

    def _load_lxc_interfaces(self, vm_config: dict, diffsync_vm: VirtualMachineModel) -> None:
        """Load LXC container interfaces and IPs from the container config.

        Args:
            vm_config (dict): The VM's Proxmox LXC config, as returned by the client.
            diffsync_vm (VirtualMachineModel): The VM DiffSync model to attach interfaces to.
        """

        def lxc_ip_pairs(key, parts, mac):  # pylint: disable=unused-argument
            for ip_key in ("ip", "ip6"):
                cidr = parts.get(ip_key)
                if not cidr or cidr in ("dhcp", "manual", "auto") or "/" not in cidr:
                    continue
                host, _, prefix_length = cidr.partition("/")
                yield host, int(prefix_length)

        self._load_vm_interfaces_from_config(
            vm_config,
            diffsync_vm,
            get_name=lambda key, parts: parts.get("name") or key,
            get_ip_pairs=lxc_ip_pairs,
        )

    def _record_ip(  # pylint: disable=too-many-arguments
        self,
        host: Optional[str],
        prefix_length: Optional[int],
        assignment_key: str,
        assignment_value: dict,
        namespace_name: str,
    ) -> Tuple[list, list]:
        """Record an IP, its Prefix, and its interface assignment.

        Args:
            host (Optional[str]): The IP address string.
            prefix_length (Optional[int]): The mask length.
            assignment_key (str): `"vm_interfaces"` or `"interfaces"`.
            assignment_value (dict): The interface dict to assign the IP to.
            namespace_name (str): The namespace for the IP and its Prefix.

        Returns:
            Tuple[list, list]: `([ipv4], [ipv6])` for primary IP selection.
        """
        if not host or prefix_length is None:
            return [], []
        try:
            addr = create_ipaddr(host)
            prefix_network = str(ipaddress.ip_network(f"{addr}/{prefix_length}", strict=False)).split("/")[0]
        except ValueError:
            self.job.logger.warning(
                "Skipping invalid IP address %s/%s on interface %s.", host, prefix_length, assignment_value
            )
            return [], []
        if self.config.default_ignore_link_local and addr.is_link_local:
            self.job.log_debug(message=f"Skipping link-local/APIPA address: {host}")
            return [], []

        self.get_or_instantiate(
            self.prefix,
            {
                "network": prefix_network,
                "prefix_length": int(prefix_length),
                "namespace__name": namespace_name,
            },
        )

        ip_info = self.ip_address_map.setdefault(
            (namespace_name, host),
            {
                "mask_length": int(prefix_length),
                "status__name": self.config.default_ip_status_map["PREFERRED"],
                "vm_interfaces": [],
                "interfaces": [],
            },
        )
        if assignment_value not in ip_info[assignment_key]:
            ip_info[assignment_key].append(assignment_value)

        if addr.version == 4:
            return [addr], []
        return [], [addr]

    def load_primary_ip(self, ipv4_addresses: list, ipv6_addresses: list, diffsync_vm: VirtualMachineModel) -> None:
        """Determine the primary IP(s) of a Virtual Machine per the configured sort logic.

        Args:
            ipv4_addresses (list): The VM's candidate IPv4 addresses.
            ipv6_addresses (list): The VM's candidate IPv6 addresses.
            diffsync_vm (VirtualMachineModel): The VM DiffSync model to set primary IPs on.
        """
        ipv4_addresses.sort()
        ipv6_addresses.sort()
        index = 0 if self.config.primary_ip_sort_by == PrimaryIpSortByChoices.LOWEST else -1
        if ipv4_addresses:
            diffsync_vm.primary_ip4__host = str(ipv4_addresses[index])
        if ipv6_addresses:
            diffsync_vm.primary_ip6__host = str(ipv6_addresses[index])

    def load_ip_map(self) -> None:
        """Load all IP Addresses accumulated in the IP map into DiffSync."""
        for (namespace_name, ip), info in self.ip_address_map.items():
            self.get_or_instantiate(
                self.ip_address,
                {
                    "host": ip,
                    "mask_length": info["mask_length"],
                    "namespace__name": namespace_name,
                },
                {
                    "status__name": info["status__name"],
                    "vm_interfaces": sorted(info["vm_interfaces"], key=vm_interface_sort_key),
                    "interfaces": sorted(info["interfaces"], key=device_interface_sort_key),
                },
            )

    @property
    def _tenant_name(self):
        """Return the name of the config's Default Tenant, or `None` when the config has none."""
        return self.config.default_tenant.name if self.config.default_tenant else None

    def load(self) -> None:
        """Load data from Proxmox VE."""
        # The SSoT tag is always required, regardless of settings.
        self.get_or_instantiate(self.tag, {"name": get_ssot_tag_name(self.config)})

        self.load_clusters()
        if self.config.sync_nodes_as_devices:
            self.load_nodes()
        self.load_virtual_machines()
        self.load_ip_map()
        self.job.logger.info("Finished loading data from Proxmox VE.")
