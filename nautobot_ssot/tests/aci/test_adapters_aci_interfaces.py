"""Tests for loading APIC interfaces from the ACI device type files (GitHub issue #185)."""

import os
from unittest.mock import MagicMock

from django.test import SimpleTestCase

from nautobot_ssot.integrations.aci.diffsync.adapters.aci import AciAdapter
from nautobot_ssot.integrations.aci.diffsync.utils import load_yamlfile

DEVICE_TYPES_DIR = os.path.join(
    os.path.dirname(__file__), "..", "..", "integrations", "aci", "diffsync", "device-types"
)


class TestAciAdapterApicInterfaces(SimpleTestCase):
    """Verify every APIC model gets a mgmt0 interface so its management IP can be assigned."""

    def _load_interfaces(self, model):
        client = MagicMock(site="Site1")
        client.get_nodes.return_value = {}
        client.get_controllers.return_value = {"apic1": {"name": "apic1", "model": model}}
        client.get_interfaces.return_value = {"apic1": {}}
        adapter = AciAdapter(client=client, tenant_prefix="Prefix")
        adapter.load_interfaces()
        return {interface.name: interface for interface in adapter.get_all("interface")}

    def test_every_apic_device_type_defines_mgmt0(self):
        for file_name in sorted(os.listdir(DEVICE_TYPES_DIR)):
            if not file_name.startswith("APIC-"):
                continue
            with self.subTest(device_type=file_name):
                device_specs = load_yamlfile(os.path.join(DEVICE_TYPES_DIR, file_name))
                self.assertIn("mgmt0", [interface["name"] for interface in device_specs["interfaces"]])

    def test_apic_server_l2_gets_mgmt0_interface(self):
        interfaces = self._load_interfaces("APIC-SERVER-L2")
        self.assertIn("mgmt0", interfaces)
        self.assertEqual(interfaces["mgmt0"].device, "apic1")

    def test_device_type_interface_keeps_its_type(self):
        interfaces = self._load_interfaces("APIC-SERVER-L2")
        self.assertEqual(interfaces["mgmt0"].type, "10gbase-t")
        self.assertEqual(self._load_interfaces("APIC-SIM")["mgmt0"].type, "1000base-t")
