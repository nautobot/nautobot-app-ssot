"""Tests that the sync deletes only the interfaces it manages, and updates hand-made interfaces Proxmox VE reports."""

from nautobot.apps.testing import TestCase
from nautobot.dcim.models import Device, Interface
from nautobot.extras.models import Status
from nautobot.virtualization.models import VirtualMachine, VMInterface

from nautobot_ssot.integrations.proxmox.constants import SSOT_CUSTOM_FIELD_KEY

from .proxmox_fixtures import (
    ProxmoxSyncTestMixin,
    _get_device_interface_dict,
    _get_node_device_dict,
    _get_virtual_machine_dict,
    _get_vm_interface_dict,
)


class TestProxmoxInterfaceOwnership(ProxmoxSyncTestMixin, TestCase):
    """Interfaces added by hand to a synced VM or node are kept, or updated when Proxmox VE reports the same name."""

    def setUp(self):
        """Sync VM `web01` with `net0` and node `pve1` with `vmbr0`."""
        super().setUp()
        self.active = Status.objects.get(name="Active")
        self._sync(vm_interfaces=["net0"], node_interfaces=["vmbr0"])

    def _sync(self, vm_interfaces, node_interfaces):
        """Sync VM `web01` and node `pve1` with the given interfaces.

        Args:
            vm_interfaces (list[str]): Names of the VM's interfaces.
            node_interfaces (list[str]): Names of the node's interfaces.
        """
        source = self._source()
        self._seed_cluster(source)
        vm = source.virtual_machine(**_get_virtual_machine_dict({"name": "web01"}))
        device = source.device(**_get_node_device_dict({"name": "pve1"}))
        source.add(vm)
        source.add(device)
        for name in vm_interfaces:
            interface = source.interface(**_get_vm_interface_dict({"name": name, "virtual_machine__name": "web01"}))
            source.add(interface)
            vm.add_child(interface)
        for name in node_interfaces:
            interface = source.device_interface(**_get_device_interface_dict({"name": name, "device__name": "pve1"}))
            source.add(interface)
            device.add_child(interface)
        source.sync_to(self._nb_adapter())

    def _add_vm_interface(self, name):
        """Add an interface to `web01` by hand.

        Args:
            name (str): The interface name.

        Returns:
            VMInterface: The new interface.
        """
        interface = VMInterface(
            virtual_machine=VirtualMachine.objects.get(name="web01"),
            name=name,
            status=self.active,
            description="added by hand",
        )
        interface.validated_save()
        return interface

    def _add_node_interface(self, name):
        """Add an interface to `pve1` by hand.

        Args:
            name (str): The interface name.

        Returns:
            Interface: The new interface.
        """
        interface = Interface(
            device=Device.objects.get(name="pve1"),
            name=name,
            type="virtual",
            status=self.active,
            description="added by hand",
        )
        interface.validated_save()
        return interface

    def test_hand_added_vm_interface_kept(self):
        """An interface added by hand to a synced VM is not deleted."""
        self._add_vm_interface("mgmt0")

        self._sync(vm_interfaces=["net0"], node_interfaces=["vmbr0"])

        self.assertEqual(
            sorted(VMInterface.objects.filter(virtual_machine__name="web01").values_list("name", flat=True)),
            ["mgmt0", "net0"],
        )

    def test_hand_added_node_interface_kept(self):
        """An interface added by hand to a synced node Device is not deleted."""
        self._add_node_interface("ipmi0")

        self._sync(vm_interfaces=["net0"], node_interfaces=["vmbr0"])

        self.assertEqual(
            sorted(Interface.objects.filter(device__name="pve1").values_list("name", flat=True)),
            ["ipmi0", "vmbr0"],
        )

    def test_synced_interface_removed_from_proxmox_deleted(self):
        """Interfaces the sync created are deleted when Proxmox VE no longer reports them."""
        self._sync(vm_interfaces=["net0", "net1"], node_interfaces=["vmbr0", "eth1"])

        self._sync(vm_interfaces=["net0"], node_interfaces=["vmbr0"])

        self.assertFalse(VMInterface.objects.filter(name="net1").exists())
        self.assertFalse(Interface.objects.filter(name="eth1").exists())

    def test_hand_added_interface_with_proxmox_name_adopted(self):
        """A hand-made interface whose name Proxmox VE reports is updated, and fields the sync does not set are kept."""
        vm_interface = self._add_vm_interface("net1")
        node_interface = self._add_node_interface("eth1")

        self._sync(vm_interfaces=["net0", "net1"], node_interfaces=["vmbr0", "eth1"])

        adopted_vm_interface = VMInterface.objects.get(virtual_machine__name="web01", name="net1")
        self.assertEqual(adopted_vm_interface.pk, vm_interface.pk)
        self.assertEqual(adopted_vm_interface.description, "added by hand")
        self.assertEqual(str(adopted_vm_interface.mac_address), "AA:BB:CC:DD:EE:FF")
        self.assertIsNotNone(adopted_vm_interface.cf[SSOT_CUSTOM_FIELD_KEY])
        adopted_node_interface = Interface.objects.get(device__name="pve1", name="eth1")
        self.assertEqual(adopted_node_interface.pk, node_interface.pk)
        self.assertEqual(adopted_node_interface.description, "added by hand")
        self.assertEqual(adopted_node_interface.type, "1000base-t")
        self.assertIsNotNone(adopted_node_interface.cf[SSOT_CUSTOM_FIELD_KEY])

        # After the update, the sync manages these interfaces like any interface it created.
        self._sync(vm_interfaces=["net0"], node_interfaces=["vmbr0"])

        self.assertFalse(VMInterface.objects.filter(pk=vm_interface.pk).exists())
        self.assertFalse(Interface.objects.filter(pk=node_interface.pk).exists())
