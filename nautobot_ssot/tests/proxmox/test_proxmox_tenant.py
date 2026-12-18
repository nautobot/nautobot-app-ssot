"""Tests for the config's Default Tenant on node Devices and Virtual Machines."""

from diffsync.enum import DiffSyncFlags
from nautobot.apps.testing import TestCase
from nautobot.dcim.models import Device
from nautobot.tenancy.models import Tenant
from nautobot.virtualization.models import VirtualMachine

from .proxmox_fixtures import (
    ProxmoxSyncTestMixin,
    _get_node_device_dict,
    _get_virtual_machine_dict,
    create_default_proxmox_config,
)


class TestProxmoxTenant(ProxmoxSyncTestMixin, TestCase):
    """Node `pve1` and VM `web01` get the tenant of the config that syncs them."""

    def setUp(self):
        """Create the tenants used by the tests."""
        super().setUp()
        self.team_a = Tenant.objects.create(name="Team A")
        self.team_b = Tenant.objects.create(name="Team B")

    def _set_config_tenant(self, config, tenant):
        """Set a config's Default Tenant.

        Args:
            config (SSOTProxmoxConfig): The config to change.
            tenant (Optional[Tenant]): The new Default Tenant.
        """
        config.default_tenant = tenant
        config.validated_save()

    def _sync(self, config=None):
        """Sync node `pve1` and VM `web01` from a config, with the tenant the Proxmox VE adapter would report.

        Args:
            config (Optional[SSOTProxmoxConfig]): The config to sync. Defaults to the test config.
        """
        config = config or self.config
        tenant_name = config.default_tenant.name if config.default_tenant else None
        source = self._source(config)
        self._seed_cluster(source)
        source.add(
            source.device(
                **_get_node_device_dict(
                    {
                        "name": "pve1",
                        "location__name": config.default_location.name,
                        "proxmox_config__name": config.name,
                        "tenant__name": tenant_name,
                    }
                )
            )
        )
        source.add(
            source.virtual_machine(
                **_get_virtual_machine_dict(
                    {"name": "web01", "proxmox_config__name": config.name, "tenant__name": tenant_name}
                )
            )
        )
        source.sync_to(self._nb_adapter(config=config), flags=DiffSyncFlags.CONTINUE_ON_FAILURE)

    def test_config_tenant_set_and_restored(self):
        """Nodes and VMs get the config's tenant, and a tenant changed by hand is set back."""
        self._set_config_tenant(self.config, self.team_a)
        self._sync()
        Device.objects.filter(name="pve1").update(tenant=self.team_b)
        VirtualMachine.objects.filter(name="web01").update(tenant=self.team_b)

        self._sync()

        self.assertEqual(Device.objects.get(name="pve1").tenant, self.team_a)
        self.assertEqual(VirtualMachine.objects.get(name="web01").tenant, self.team_a)

    def test_config_tenant_change_moves_objects(self):
        """Changing the config's tenant moves its nodes and VMs to the new tenant."""
        self._set_config_tenant(self.config, self.team_a)
        self._sync()

        self._set_config_tenant(self.config, self.team_b)
        self._sync()

        self.assertEqual(Device.objects.get(name="pve1").tenant, self.team_b)
        self.assertEqual(VirtualMachine.objects.get(name="web01").tenant, self.team_b)

    def test_clearing_config_tenant_keeps_object_tenant(self):
        """Clearing the config's Default Tenant leaves the tenant that nodes and VMs already have."""
        self._set_config_tenant(self.config, self.team_a)
        self._sync()

        self._set_config_tenant(self.config, None)
        self._sync()

        self.assertEqual(Device.objects.get(name="pve1").tenant, self.team_a)
        self.assertEqual(VirtualMachine.objects.get(name="web01").tenant, self.team_a)

    def test_without_config_tenant_hand_set_tenant_kept(self):
        """A config without a Default Tenant leaves a tenant set by hand unchanged."""
        self._sync()
        Device.objects.filter(name="pve1").update(tenant=self.team_b)
        VirtualMachine.objects.filter(name="web01").update(tenant=self.team_b)

        self._sync()

        self.assertEqual(Device.objects.get(name="pve1").tenant, self.team_b)
        self.assertEqual(VirtualMachine.objects.get(name="web01").tenant, self.team_b)

    def test_configs_with_different_tenants_share_location(self):
        """Two configs with different tenants each get their own `pve1` in the same Location."""
        other_config = create_default_proxmox_config(name="OtherConfig")
        self._set_config_tenant(self.config, self.team_a)
        self._set_config_tenant(other_config, self.team_b)

        self._sync()
        self._sync(other_config)

        nodes = Device.objects.filter(name="pve1")
        self.assertEqual({node.tenant for node in nodes}, {self.team_a, self.team_b})
        self.assertEqual({node.location for node in nodes}, {self.config.default_location})
