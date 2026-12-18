"""Unit tests for the Proxmox VE DiffSync source adapter (DB-free)."""

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from nautobot_ssot.integrations.proxmox.diffsync.adapters.adapter_proxmox import (
    ProxmoxDiffSync,
    build_vm_key,
    bytes_to_gb,
    bytes_to_mb,
    mac_from_net_parts,
    parse_net_config,
)

from .proxmox_fixtures import json_fixture, real_path


def _default_config():
    """Build a stand-in SSOTProxmoxConfig for the adapter.

    Returns:
        SimpleNamespace: Object with the attributes the adapter reads.
    """
    return SimpleNamespace(
        pk="test-config",
        name="ProxmoxUnitTestConfig",
        node_namespace=SimpleNamespace(name="Global"),
        vm_namespace=SimpleNamespace(name="Global"),
        use_clusters=True,
        sync_lxc=True,
        sync_nodes_as_devices=True,
        sync_proxmox_tags=True,
        default_ssot_tag=SimpleNamespace(name="SSoT Synced from Proxmox"),
        default_vm_status_map={"running": "Active", "stopped": "Offline", "paused": "Suspended"},
        default_ip_status_map={"PREFERRED": "Active", "REMOVED": "Deprecated"},
        default_node_interface_type_map=None,
        primary_ip_sort_by="Lowest",
        default_ignore_link_local=True,
        default_clustergroup_name="Proxmox VE Default Cluster Group",
        default_cluster_name="Proxmox VE Default Cluster",
        default_cluster_type=SimpleNamespace(name="Proxmox VE"),
        default_location=SimpleNamespace(name="Proxmox VE Default Location"),
        default_tenant=None,
        default_device_type=SimpleNamespace(model="Proxmox Node"),
        default_device_role=SimpleNamespace(name="Proxmox Node"),
    )


def _vm(adapter, name):
    """Return the loaded VM with the given name.

    Args:
        adapter (ProxmoxDiffSync): The loaded adapter.
        name (str): The VM name.

    Returns:
        VirtualMachineModel: The VM.
    """
    return next(vm for vm in adapter.get_all("virtual_machine") if vm.name == name)


class TestProxmoxAdapter(unittest.TestCase):  # pylint: disable=too-many-public-methods
    """Test cases for ProxmoxDiffSync source loading."""

    def setUp(self):
        """Load the adapter from JSON fixtures through a mocked client."""
        self.client = MagicMock()
        self.client.get_cluster_status.return_value = json_fixture(f"{real_path}/cluster_status.json")
        self.client.get_nodes.return_value = json_fixture(f"{real_path}/nodes.json")
        self.client.get_resources.return_value = json_fixture(f"{real_path}/resources_vm.json")
        self.client.get_qemu_config.return_value = json_fixture(f"{real_path}/qemu_config.json")
        self.client.get_qemu_agent_interfaces.return_value = json_fixture(f"{real_path}/qemu_agent_interfaces.json")
        self.client.get_lxc_config.return_value = json_fixture(f"{real_path}/lxc_config.json")
        self.client.get_node_network.return_value = json_fixture(f"{real_path}/node_network.json")
        self.client.get_node_status.return_value = json_fixture(f"{real_path}/node_status.json")

        self.adapter = ProxmoxDiffSync(
            job=MagicMock(),
            sync=MagicMock(),
            client=self.client,
            config=_default_config(),
            cluster_filters=None,
        )
        self.adapter.load()

    def test_cluster_and_group_loaded(self):
        """The cluster and its default ClusterGroup are loaded."""
        self.assertIsNotNone(self.adapter.get("cluster", "pve-cluster"))
        self.assertIsNotNone(self.adapter.get("clustergroup", "Proxmox VE Default Cluster Group"))

    def test_nodes_loaded_as_devices(self):
        """Each node is loaded as a Device with the default attributes."""
        for node in ("pve1", "pve2"):
            device = self.adapter.get("device", node)
            self.assertEqual(device.device_type__model, "Proxmox Node")
            self.assertEqual(device.role__name, "Proxmox Node")
            self.assertEqual(device.location__name, "Proxmox VE Default Location")
            self.assertEqual(device.status__name, "Active")
            self.assertEqual(device.clusters, [{"name": "pve-cluster"}])

    def test_node_hardware_custom_fields(self):
        """Node version, CPU, memory and primary IP are loaded."""
        device = self.adapter.get("device", "pve1")
        self.assertEqual(device.pve_version, "pve-manager/8.1.4/example")
        self.assertEqual(device.cpu_count, 16)
        self.assertEqual(device.memory_gb, 62)  # 67430219776 bytes -> GB
        self.assertEqual(device.primary_ip4__host, "10.0.0.1")

    def test_node_interfaces_loaded(self):
        """Node interfaces are loaded with their type, state and MTU."""
        eth0 = self.adapter.get("device_interface", {"name": "eth0", "device__name": "pve1"})
        self.assertEqual(eth0.type, "1000base-t")
        self.assertTrue(eth0.enabled)
        self.assertEqual(eth0.status__name, "Active")
        self.assertEqual(eth0.mtu, 1500)

        vmbr0 = self.adapter.get("device_interface", {"name": "vmbr0", "device__name": "pve1"})
        self.assertEqual(vmbr0.type, "bridge")

        bond0 = self.adapter.get("device_interface", {"name": "bond0", "device__name": "pve1"})
        self.assertEqual(bond0.type, "lag")
        self.assertEqual(bond0.mtu, 9000)

    def test_custom_ssot_tag_name(self):
        """A custom default_ssot_tag is used for the marker tag and applied to synced VMs."""
        config = _default_config()
        config.default_ssot_tag = SimpleNamespace(name="Synced From My PVE")
        adapter = ProxmoxDiffSync(
            job=MagicMock(),
            sync=MagicMock(),
            client=self.client,
            config=config,
            cluster_filters=None,
        )
        adapter.load()

        adapter.get("tag", "Synced From My PVE")
        vm = _vm(adapter, "web01")
        tag_names = [t["name"] for t in vm.tags]
        self.assertIn("Synced From My PVE", tag_names)
        self.assertNotIn("SSoT Synced from Proxmox", tag_names)

    def test_node_interface_default_type_map_fallback(self):
        """Without a custom type map, eth interfaces map to 1000base-t."""
        eth0 = self.adapter.get("device_interface", {"name": "eth0", "device__name": "pve1"})
        self.assertEqual(eth0.type, "1000base-t")

    def test_node_interface_custom_type_map(self):
        """A custom type map overrides the built-in interface types."""
        config = _default_config()
        config.default_node_interface_type_map = {
            "eth": "10gbase-t",
            "bond": "lag",
            "bridge": "bridge",
            "vlan": "virtual",
        }
        adapter = ProxmoxDiffSync(
            job=MagicMock(),
            sync=MagicMock(),
            client=self.client,
            config=config,
            cluster_filters=None,
        )
        adapter.load()

        eth0 = adapter.get("device_interface", {"name": "eth0", "device__name": "pve1"})
        self.assertEqual(eth0.type, "10gbase-t")
        eth1 = adapter.get("device_interface", {"name": "eth1", "device__name": "pve1"})
        self.assertEqual(eth1.type, "10gbase-t")
        bond0 = adapter.get("device_interface", {"name": "bond0", "device__name": "pve1"})
        self.assertEqual(bond0.type, "lag")
        vmbr0 = adapter.get("device_interface", {"name": "vmbr0", "device__name": "pve1"})
        self.assertEqual(vmbr0.type, "bridge")

    def test_node_interface_topology(self):
        """Node interface bridge, LAG and VLAN parent links are loaded."""
        eth0 = self.adapter.get("device_interface", {"name": "eth0", "device__name": "pve1"})
        self.assertEqual(eth0.bridge__name, "vmbr0")
        eth1 = self.adapter.get("device_interface", {"name": "eth1", "device__name": "pve1"})
        self.assertEqual(eth1.lag__name, "bond0")
        vlan = self.adapter.get("device_interface", {"name": "vmbr0.10", "device__name": "pve1"})
        self.assertEqual(vlan.parent_interface__name, "vmbr0")

    def test_node_interface_ip(self):
        """A node interface IP and its Prefix are loaded."""
        ip = self.adapter.get("ip_address", "10.0.0.1__Global")
        self.assertEqual(ip.mask_length, 24)
        self.assertIn({"name": "vmbr0", "device__name": "pve1"}, ip.interfaces)
        prefix = self.adapter.get("prefix", "10.0.0.0__24__Global")
        self.assertEqual(prefix.type, "network")

    def test_template_is_skipped(self):
        """VM templates are not loaded."""
        names = [vm.name for vm in self.adapter.get_all("virtual_machine")]
        self.assertNotIn("ubuntu-template", names)

    def test_qemu_vm_loaded(self):
        """A QEMU VM is loaded with its config, resources, host, tags and primary IP."""
        vm = _vm(self.adapter, "web01")
        self.assertEqual(vm.proxmox_config__name, "ProxmoxUnitTestConfig")
        self.assertEqual(vm.vcpus, 4)
        self.assertEqual(vm.memory, 4096)  # 4 GiB -> MB
        self.assertEqual(vm.disk, 32)  # 32 GiB
        self.assertEqual(vm.status__name, "Active")
        self.assertEqual(vm.host_device, {"name": "pve1"})
        tag_names = [tag["name"] for tag in vm.tags]
        self.assertIn("prod", tag_names)
        self.assertIn("web", tag_names)
        self.assertIn("SSoT Synced from Proxmox", tag_names)
        # The primary IP comes from the guest agent, and the link-local IPv6 address is ignored.
        self.assertEqual(vm.primary_ip4__host, "10.0.10.50")
        self.assertIsNone(vm.primary_ip6__host)

    def test_lxc_vm_loaded(self):
        """An LXC container is loaded with its resources, host and primary IP."""
        vm = _vm(self.adapter, "ct-dns")
        self.assertEqual(vm.vcpus, 1)
        self.assertEqual(vm.memory, 512)
        self.assertEqual(vm.disk, 8)
        self.assertEqual(vm.host_device, {"name": "pve2"})
        self.assertEqual(vm.primary_ip4__host, "10.0.20.10")

    def test_qemu_interface_and_ip(self):
        """A QEMU interface and its guest-agent IP are loaded; link-local IPv6 is skipped."""
        interface = self.adapter.get("interface", {"name": "net0", "vm_key": _vm(self.adapter, "web01").vm_key})
        self.assertEqual(interface.mac_address, "AA:BB:CC:DD:EE:01")
        ip = self.adapter.get("ip_address", "10.0.10.50__Global")
        self.assertEqual(ip.host, "10.0.10.50")
        self.assertEqual(ip.mask_length, 24)
        self.assertEqual(ip.vm_interfaces, [{"name": "net0", "vm_key": _vm(self.adapter, "web01").vm_key}])
        with self.assertRaises(Exception):  # diffsync ObjectNotFound
            self.adapter.get("ip_address", "fe80::a8bb:ccff:fedd:ee01__Global")

    def test_lxc_interface_and_ip_from_config(self):
        """An LXC interface, IP and Prefix are loaded from the container config."""
        interface = self.adapter.get("interface", {"name": "eth0", "vm_key": _vm(self.adapter, "ct-dns").vm_key})
        self.assertEqual(interface.mac_address, "AA:BB:CC:DD:EE:02")
        ip = self.adapter.get("ip_address", "10.0.20.10__Global")
        self.assertEqual(ip.mask_length, 24)
        prefix = self.adapter.get("prefix", "10.0.20.0__24__Global")
        self.assertEqual(prefix.type, "network")

    def test_load_virtual_machines_skips_unknown_status(self):
        """A VM whose status is not in default_vm_status_map is not loaded and is recorded as skipped."""
        self.client.get_resources.return_value = [
            {
                "vmid": 999,
                "type": "qemu",
                "node": "pve1",
                "name": "weird-vm",
                "status": "unknownstatus",
                "maxcpu": 1,
                "maxmem": 1073741824,
                "maxdisk": 1073741824,
                "template": 0,
            }
        ]
        adapter = ProxmoxDiffSync(
            job=MagicMock(),
            sync=MagicMock(),
            client=self.client,
            config=_default_config(),
            cluster_filters=None,
        )
        adapter.load()
        names = [vm.name for vm in adapter.get_all("virtual_machine")]
        self.assertNotIn("weird-vm", names)
        self.assertEqual(adapter.skipped_vmids, {999})

    def test_load_virtual_machines_skips_duplicate_name(self):
        """Two VMs with the same name are both skipped and recorded, and a warning lists their VMIDs."""
        self.client.get_resources.return_value = [
            {
                "vmid": 101,
                "type": "qemu",
                "node": "pve1",
                "name": "dup-vm",
                "status": "running",
                "maxcpu": 1,
                "maxmem": 1073741824,
                "maxdisk": 1073741824,
                "template": 0,
            },
            {
                "vmid": 102,
                "type": "qemu",
                "node": "pve1",
                "name": "dup-vm",
                "status": "running",
                "maxcpu": 2,
                "maxmem": 2147483648,
                "maxdisk": 2147483648,
                "template": 0,
            },
        ]
        job = MagicMock()
        adapter = ProxmoxDiffSync(
            job=job, sync=MagicMock(), client=self.client, config=_default_config(), cluster_filters=None
        )
        adapter.load()

        self.assertNotIn("dup-vm", [vm.name for vm in adapter.get_all("virtual_machine")])
        self.assertEqual(adapter.skipped_vmids, {101, 102})
        warnings = [call.args for call in job.logger.warning.call_args_list]
        self.assertIn("101, 102", [args[1] for args in warnings if "same name" in args[0]])

    def test_load_clusters_use_clusters_false_uses_default_cluster_name(self):
        """With use_clusters disabled, the default cluster name is used."""
        config = _default_config()
        config.use_clusters = False
        adapter = ProxmoxDiffSync(
            job=MagicMock(),
            sync=MagicMock(),
            client=self.client,
            config=config,
            cluster_filters=None,
        )
        adapter.load_clusters()
        self.assertEqual(adapter.cluster_name, config.default_cluster_name)
        self.assertIsNotNone(adapter.get("cluster", config.default_cluster_name))

    def _load(self, cluster_filters=None):
        """Build and load an adapter with the current client mocks.

        Args:
            cluster_filters (Optional[list]): Clusters to limit the sync to.

        Returns:
            ProxmoxDiffSync: The loaded adapter.
        """
        adapter = ProxmoxDiffSync(
            job=MagicMock(),
            sync=MagicMock(),
            client=self.client,
            config=_default_config(),
            cluster_filters=cluster_filters,
        )
        adapter.load()
        return adapter

    def test_offline_node_is_skipped(self):
        """A node not reported as online is not loaded."""
        self.client.get_nodes.return_value = [
            {"node": "pve1", "status": "online"},
            {"node": "pve2", "status": "offline"},
        ]
        adapter = self._load()
        names = [device.name for device in adapter.get_all("device")]
        self.assertIn("pve1", names)
        self.assertNotIn("pve2", names)

    def test_node_skipped_when_network_unreadable(self):
        """A node whose network config cannot be read is not loaded."""
        network = json_fixture(f"{real_path}/node_network.json")
        self.client.get_node_network.side_effect = lambda node: None if node == "pve2" else network
        adapter = self._load()
        names = [device.name for device in adapter.get_all("device")]
        self.assertIn("pve1", names)
        self.assertNotIn("pve2", names)
        self.assertEqual([iface for iface in adapter.get_all("device_interface") if iface.device__name == "pve2"], [])

    def test_vm_skipped_when_config_unreadable(self):
        """A VM whose config cannot be read is not loaded and is recorded as skipped."""
        self.client.get_lxc_config.return_value = None
        adapter = self._load()
        names = [vm.name for vm in adapter.get_all("virtual_machine")]
        self.assertIn("web01", names)
        self.assertNotIn("ct-dns", names)
        self.assertEqual(adapter.skipped_vmids, {200})

    def test_cluster_filter_excluding_cluster_skips_vms(self):
        """VMs are not loaded when the cluster filters do not include this cluster."""
        self.client.get_resources.reset_mock()
        adapter = self._load(cluster_filters=[SimpleNamespace(name="other-cluster")])
        self.assertEqual(list(adapter.get_all("virtual_machine")), [])
        self.assertFalse(adapter.vms_in_scope)
        self.client.get_resources.assert_not_called()

    def test_cluster_filter_including_cluster_loads_vms(self):
        """VMs are loaded when the cluster filters include this cluster."""
        adapter = self._load(cluster_filters=[SimpleNamespace(name="pve-cluster")])
        self.assertIn("web01", [vm.name for vm in adapter.get_all("virtual_machine")])
        self.assertTrue(adapter.vms_in_scope)

    def test_config_tenant_set_on_vms_and_nodes(self):
        """VMs and nodes get the config's Default Tenant, or no tenant when the config has none."""
        self.assertEqual({vm.tenant__name for vm in self._load().get_all("virtual_machine")}, {None})

        config = _default_config()
        config.default_tenant = SimpleNamespace(name="Team A")
        adapter = ProxmoxDiffSync(
            job=MagicMock(), sync=MagicMock(), client=self.client, config=config, cluster_filters=None
        )
        adapter.load()

        self.assertEqual({vm.tenant__name for vm in adapter.get_all("virtual_machine")}, {"Team A"})
        self.assertEqual({device.tenant__name for device in adapter.get_all("device")}, {"Team A"})

    def test_empty_vm_list_with_config_vms_skips_vms(self):
        """An empty VM list while Nautobot has VMs for the config leaves the VMs unchanged, with an error."""
        self.client.get_resources.return_value = []
        job = MagicMock()
        adapter = ProxmoxDiffSync(
            job=job, sync=MagicMock(), client=self.client, config=_default_config(), cluster_filters=None
        )
        with patch.object(ProxmoxDiffSync, "_count_config_vms", return_value=2):
            adapter.load()

        self.assertFalse(adapter.vms_in_scope)
        self.assertIn("returned no Virtual Machines", job.logger.error.call_args.args[0])

    def test_empty_vm_list_without_config_vms_loads_normally(self):
        """An empty VM list on a config with no VMs in Nautobot, such as a new empty cluster, is not an error."""
        self.client.get_resources.return_value = []
        job = MagicMock()
        adapter = ProxmoxDiffSync(
            job=job, sync=MagicMock(), client=self.client, config=_default_config(), cluster_filters=None
        )
        with patch.object(ProxmoxDiffSync, "_count_config_vms", return_value=0):
            adapter.load()

        self.assertTrue(adapter.vms_in_scope)
        job.logger.error.assert_not_called()

    def test_guest_agent_without_answer_marks_ips_unread(self):
        """A running QEMU VM whose guest agent does not answer is loaded, and its IP addresses are marked unread."""
        self.assertEqual(self._load().unread_ip_vmids, set())

        self.client.get_qemu_agent_interfaces.return_value = None
        adapter = self._load()

        self.assertEqual(adapter.unread_ip_vmids, {100})
        self.assertIn("web01", [vm.name for vm in adapter.get_all("virtual_machine")])

    def test_invalid_guest_agent_ip_is_skipped(self):
        """An invalid IP from the guest agent is skipped with a warning, and the other IPs still load."""
        agent_interfaces = json_fixture(f"{real_path}/qemu_agent_interfaces.json")
        agent_interfaces[1]["ip-addresses"].append({"ip-address": "not-an-ip", "ip-address-type": "ipv4", "prefix": 24})
        self.client.get_qemu_agent_interfaces.return_value = agent_interfaces
        job = MagicMock()
        adapter = ProxmoxDiffSync(
            job=job, sync=MagicMock(), client=self.client, config=_default_config(), cluster_filters=None
        )
        adapter.load()

        adapter.get("ip_address", "10.0.10.50__Global")
        warnings = [call.args for call in job.logger.warning.call_args_list]
        self.assertTrue(any("not-an-ip" in args for args in warnings), warnings)

    def test_qemu_vm_keyed_on_smbios_uuid(self):
        """A QEMU VM with an SMBIOS UUID in its config is keyed on that UUID and keeps its VMID."""
        qemu_config = dict(json_fixture(f"{real_path}/qemu_config.json"))
        qemu_config["smbios1"] = "uuid=7b3a2c1d-0000-4000-8000-000000000001"
        self.client.get_qemu_config.return_value = qemu_config
        adapter = ProxmoxDiffSync(
            job=MagicMock(), sync=MagicMock(), client=self.client, config=_default_config(), cluster_filters=None
        )
        adapter.load()

        vm = _vm(adapter, "web01")
        self.assertEqual(vm.vm_key, "uuid:7b3a2c1d-0000-4000-8000-000000000001")
        self.assertIsNotNone(vm.vmid)

    def test_node_and_vm_ips_use_their_namespaces(self):
        """Node IPs and their Prefixes go in the node namespace, VM IPs and theirs in the VM namespace."""
        config = _default_config()
        config.node_namespace = SimpleNamespace(name="Infra")
        config.vm_namespace = SimpleNamespace(name="Tenants")
        adapter = ProxmoxDiffSync(
            job=MagicMock(), sync=MagicMock(), client=self.client, config=config, cluster_filters=None
        )
        adapter.load()

        adapter.get("ip_address", "10.0.0.1__Infra")
        adapter.get("prefix", "10.0.0.0__24__Infra")
        adapter.get("ip_address", "10.0.10.50__Tenants")
        adapter.get("prefix", "10.0.10.0__24__Tenants")


class TestProxmoxHelpers(unittest.TestCase):
    """Test cases for the Proxmox adapter helper functions."""

    def test_parse_net_config_qemu(self):
        """A QEMU net string is parsed and its MAC extracted."""
        parts = parse_net_config("virtio=AA:BB:CC:DD:EE:01,bridge=vmbr0,tag=10")
        self.assertEqual(parts["virtio"], "AA:BB:CC:DD:EE:01")
        self.assertEqual(parts["bridge"], "vmbr0")
        self.assertEqual(mac_from_net_parts(parts), "AA:BB:CC:DD:EE:01")

    def test_parse_net_config_lxc(self):
        """An LXC net string is parsed and its MAC extracted."""
        parts = parse_net_config("name=eth0,bridge=vmbr0,hwaddr=AA:BB:CC:DD:EE:02,ip=10.0.20.10/24")
        self.assertEqual(parts["name"], "eth0")
        self.assertEqual(parts["ip"], "10.0.20.10/24")
        self.assertEqual(mac_from_net_parts(parts), "AA:BB:CC:DD:EE:02")

    def test_build_vm_key(self):
        """QEMU VMs are keyed on their SMBIOS UUID; LXC and QEMU without one on the config and VMID."""
        smbios = {"smbios1": "uuid=7B3A2C1D-0000-4000-8000-000000000001,manufacturer=QEMU"}
        cases = (
            ({"type": "qemu", "vmid": 100}, smbios, "uuid:7b3a2c1d-0000-4000-8000-000000000001"),
            ({"type": "qemu", "vmid": 100}, {}, "vmid:cfg:100"),
            ({"type": "lxc", "vmid": 101}, smbios, "vmid:cfg:101"),
        )
        for resource, vm_config, expected in cases:
            with self.subTest(resource=resource, vm_config=vm_config):
                self.assertEqual(build_vm_key(resource, vm_config, "cfg"), expected)

    def test_byte_conversions(self):
        """Byte counts convert to MB/GB, and empty values return None."""
        self.assertEqual(bytes_to_mb(4294967296), 4096)
        self.assertEqual(bytes_to_gb(34359738368), 32)
        self.assertIsNone(bytes_to_mb(None))
        self.assertIsNone(bytes_to_gb(0))
