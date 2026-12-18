"""Tests that a config only changes the node Devices it syncs (DB-backed)."""

from diffsync.enum import DiffSyncFlags
from django.test import override_settings
from nautobot.apps.testing import TestCase
from nautobot.dcim.choices import DeviceUniquenessChoices
from nautobot.dcim.models import Device, Location
from nautobot.extras.models import RelationshipAssociation, Status
from nautobot.virtualization.models import VirtualMachine

from nautobot_ssot.integrations.proxmox.constants import HOST_RELATIONSHIP_KEY
from nautobot_ssot.integrations.proxmox.diffsync.models.proxmox import config_device_filter

from .proxmox_fixtures import (
    ProxmoxSyncTestMixin,
    _get_device_interface_dict,
    _get_node_device_dict,
    _get_virtual_machine_dict,
    create_default_proxmox_config,
)


class TestProxmoxNodeOwnership(ProxmoxSyncTestMixin, TestCase):
    """Two configs that report a node with the same name do not change each other's Device."""

    def setUp(self):
        """Sync node `pve1` with interface `vmbr0` from the test config, and create a second config."""
        super().setUp()
        self._sync_node(self.config, "vmbr0")
        self.other_config = create_default_proxmox_config(name="OtherConfig")

    def _sync_node(self, config, interface_name, ip_host=None):
        """Sync node `pve1` with one interface, and optionally an IP address on it, from a config.

        Args:
            config (SSOTProxmoxConfig): The config to sync.
            interface_name (str): Name of the node's interface.
            ip_host (Optional[str]): Host of an IP address to assign to the interface.
        """
        source = self._source(config)
        self._seed_cluster(source)
        device = source.device(
            **_get_node_device_dict(
                {
                    "name": "pve1",
                    "location__name": config.default_location.name,
                    "proxmox_config__name": config.name,
                }
            )
        )
        interface = source.device_interface(
            **_get_device_interface_dict({"name": interface_name, "device__name": "pve1"})
        )
        source.add(device)
        source.add(interface)
        device.add_child(interface)
        if ip_host:
            source.add(
                source.prefix(
                    network="10.0.0.0",
                    prefix_length=24,
                    namespace__name="Global",
                    status__name="Active",
                    type="network",
                )
            )
            source.add(
                source.ip_address(
                    host=ip_host,
                    mask_length=24,
                    namespace__name="Global",
                    status__name="Active",
                    vm_interfaces=[],
                    interfaces=[{"name": interface_name, "device__name": "pve1"}],
                )
            )
        # The job syncs with CONTINUE_ON_FAILURE, so a node that cannot be created does not stop the sync.
        source.sync_to(self._nb_adapter(config=config), flags=DiffSyncFlags.CONTINUE_ON_FAILURE)

    def _move_other_config_to_new_location(self):
        """Give the second config its own default Location."""
        self.other_config.default_location = Location.objects.create(
            name="Other Site",
            location_type=self.config.default_location.location_type,
            status=Status.objects.get(name="Active"),
        )
        self.other_config.validated_save()

    def _sync_vm(self, host_name):
        """Sync VM `web01` from the test config, hosted on a node.

        Args:
            host_name (Optional[str]): Name of the VM's host node, or `None` when the node is not synced.

        Returns:
            NBAdapter: The Nautobot adapter the VM was synced to.
        """
        source = self._source()
        self._seed_cluster(source)
        host_device = {"name": host_name} if host_name else None
        source.add(source.virtual_machine(**_get_virtual_machine_dict({"name": "web01", "host_device": host_device})))
        nb_adapter = self._nb_adapter()
        source.sync_to(nb_adapter, flags=DiffSyncFlags.CONTINUE_ON_FAILURE)
        return nb_adapter

    @staticmethod
    def _vm_hosts():
        """Return the Devices linked as hosts of VM `web01`.

        Returns:
            list[uuid.UUID]: IDs of the host Devices.
        """
        vm = VirtualMachine.objects.get(name="web01")
        return list(
            RelationshipAssociation.objects.filter(
                relationship__key=HOST_RELATIONSHIP_KEY, destination_id=vm.id
            ).values_list("source_id", flat=True)
        )

    @staticmethod
    def _node(config):
        """Return the config's `pve1` Device.

        Args:
            config (SSOTProxmoxConfig): The config that syncs the Device.

        Returns:
            Device: The node Device.
        """
        return Device.objects.get(name="pve1", **config_device_filter(config))

    def test_node_from_other_config_not_changed(self):
        """Each config keeps its own `pve1` Device, location, and interfaces."""
        self._move_other_config_to_new_location()

        self._sync_node(self.other_config, "eth0")

        self.assertEqual(Device.objects.filter(name="pve1").count(), 2)
        own_node = self._node(self.config)
        self.assertEqual(own_node.location, self.config.default_location)
        self.assertEqual(list(own_node.interfaces.values_list("name", flat=True)), ["vmbr0"])
        other_node = self._node(self.other_config)
        self.assertEqual(other_node.location, self.other_config.default_location)
        self.assertEqual(list(other_node.interfaces.values_list("name", flat=True)), ["eth0"])

    @override_settings(DEVICE_UNIQUENESS=DeviceUniquenessChoices.LOCATION_TENANT_NAME)
    def test_node_name_conflict_in_same_location_skipped(self):
        """A node whose name is taken in the same Location is not created, and the existing Device is unchanged."""
        self._sync_node(self.other_config, "eth0")

        self.assertEqual(Device.objects.filter(name="pve1").count(), 1)
        own_node = self._node(self.config)
        self.assertEqual(list(own_node.interfaces.values_list("name", flat=True)), ["vmbr0"])

    def test_node_ip_assigned_to_own_config_interface(self):
        """An IP address on a node interface is assigned to the interface on the config's own Device."""
        self._move_other_config_to_new_location()

        self._sync_node(self.other_config, "vmbr0", ip_host="10.0.0.1")

        other_interface = self._node(self.other_config).interfaces.get(name="vmbr0")
        self.assertEqual(list(other_interface.ip_addresses.values_list("host", flat=True)), ["10.0.0.1"])
        own_interface = self._node(self.config).interfaces.get(name="vmbr0")
        self.assertFalse(own_interface.ip_addresses.exists())

    def test_vm_host_is_own_config_node(self):
        """A VM is linked to the config's own `pve1`, not to another config's Device with the same name."""
        self._move_other_config_to_new_location()
        self._sync_node(self.other_config, "eth0")

        self._sync_vm("pve1")

        self.assertEqual(self._vm_hosts(), [self._node(self.config).id])

    def test_vm_host_ignores_unowned_device(self):
        """A VM whose host is only a Device the config does not sync is created without a host link."""
        own_node = self._node(self.config)
        Device.objects.create(
            name="pve2",
            device_type=own_node.device_type,
            role=own_node.role,
            location=own_node.location,
            status=own_node.status,
        )

        nb_adapter = self._sync_vm("pve2")

        self.assertEqual(self._vm_hosts(), [])
        nb_adapter.job.logger.warning.assert_any_call("Device pve2 not found for VM web01 host.")

    def test_vm_host_link_removed_when_host_missing(self):
        """The host link is removed when the VM's node is no longer synced."""
        self._sync_vm("pve1")
        self.assertEqual(self._vm_hosts(), [self._node(self.config).id])

        self._sync_vm(None)

        self.assertEqual(self._vm_hosts(), [])
