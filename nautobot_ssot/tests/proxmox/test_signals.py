"""Tests for the Proxmox VE integration's signal handlers."""

from unittest.mock import patch

from django.apps import apps as django_apps
from nautobot.apps.testing import TestCase
from nautobot.dcim.models import DeviceType, Location, LocationType, Manufacturer
from nautobot.extras.models import ExternalIntegration, Relationship, SecretsGroup

from nautobot_ssot.integrations.proxmox import signals
from nautobot_ssot.integrations.proxmox.constants import (
    CONFIG_NODES_RELATIONSHIP_KEY,
    CONFIG_VMS_RELATIONSHIP_KEY,
    HOST_RELATIONSHIP_KEY,
    NODE_DEVICE_TYPE_NAME,
    NODE_MANUFACTURER_NAME,
)
from nautobot_ssot.integrations.proxmox.models import SSOTProxmoxConfig


class TestProxmoxSignals(TestCase):
    """Tests for the nautobot_database_ready signal receivers."""

    def setUp(self):
        """Create all prerequisites, then delete existing configs so each test starts with none."""
        with patch.dict(signals.config, {"proxmox_create_default_secrets": True}):
            signals.nautobot_database_ready_callback(sender=None, apps=django_apps)
        # A --keepdb test database already has a default config, which would make the create step a no-op.
        SSOTProxmoxConfig.objects.all().delete()

    def test_create_default_proxmox_config_creates_objects(self):
        """The default SecretsGroup/ExternalIntegration/SSOTProxmoxConfig are created."""
        with patch.dict(signals.config, {"proxmox_create_default_secrets": True}):
            signals.create_default_proxmox_config(sender=None, apps=django_apps)

        self.assertTrue(SecretsGroup.objects.filter(name="ProxmoxSSOTDefaultSecretGroup").exists())
        self.assertTrue(ExternalIntegration.objects.get(name="DefaultProxmoxInstance").verify_ssl)
        default_config = SSOTProxmoxConfig.objects.get(name="ProxmoxConfigDefault")
        self.assertFalse(default_config.sync_nodes_as_devices)
        self.assertIsNone(default_config.default_location)

    def test_create_default_proxmox_config_opt_out(self):
        """No SSOTProxmoxConfig is created when proxmox_create_default_secrets is disabled."""
        with patch.dict(signals.config, {"proxmox_create_default_secrets": False}):
            signals.create_default_proxmox_config(sender=None, apps=django_apps)

        self.assertFalse(SSOTProxmoxConfig.objects.filter(name="ProxmoxConfigDefault").exists())

    def test_signals_create_no_locations(self):
        """The signal handlers create no Location or LocationType, which other integrations would sync."""
        location_count = Location.objects.count()
        location_type_count = LocationType.objects.count()

        with patch.dict(signals.config, {"proxmox_create_default_secrets": True}):
            signals.nautobot_database_ready_callback(sender=None, apps=django_apps)
            signals.create_default_proxmox_config(sender=None, apps=django_apps)

        self.assertEqual(Location.objects.count(), location_count)
        self.assertEqual(LocationType.objects.count(), location_type_count)

    def _run_handlers(self):
        """Run both `nautobot_database_ready` handlers, as `migrate` and `post_upgrade` do."""
        with patch.dict(signals.config, {"proxmox_create_default_secrets": True}):
            signals.nautobot_database_ready_callback(sender=None, apps=django_apps)
            signals.create_default_proxmox_config(sender=None, apps=django_apps)

    def test_renamed_relationship_labels_kept(self):
        """Relationships whose labels were renamed are found by key, and keep the new labels."""
        keys = (HOST_RELATIONSHIP_KEY, CONFIG_VMS_RELATIONSHIP_KEY, CONFIG_NODES_RELATIONSHIP_KEY)
        for key in keys:
            Relationship.objects.filter(key=key).update(label=f"Renamed {key}")

        self._run_handlers()

        for key in keys:
            self.assertEqual(Relationship.objects.get(key=key).label, f"Renamed {key}")

    def test_default_config_uses_proxmox_device_type(self):
        """A second "Proxmox Node" DeviceType under another manufacturer does not stop the default config."""
        other_manufacturer = Manufacturer.objects.create(name="Other Vendor")
        DeviceType.objects.create(manufacturer=other_manufacturer, model=NODE_DEVICE_TYPE_NAME)

        self._run_handlers()

        default_config = SSOTProxmoxConfig.objects.get(name="ProxmoxConfigDefault")
        self.assertEqual(default_config.default_device_type.manufacturer.name, NODE_MANUFACTURER_NAME)

    def test_default_objects_not_recreated_when_config_exists(self):
        """With a config present, a renamed default ExternalIntegration is not created again."""
        self._run_handlers()
        ExternalIntegration.objects.filter(name="DefaultProxmoxInstance").update(name="Renamed instance")

        self._run_handlers()

        self.assertFalse(ExternalIntegration.objects.filter(name="DefaultProxmoxInstance").exists())
        self.assertEqual(SSOTProxmoxConfig.objects.count(), 1)
