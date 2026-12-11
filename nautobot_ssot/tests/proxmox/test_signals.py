"""Tests for the Proxmox VE integration's signal handlers."""

from unittest.mock import patch

from django.apps import apps as django_apps
from nautobot.apps.testing import TestCase
from nautobot.dcim.models import Location, LocationType
from nautobot.extras.models import ExternalIntegration, SecretsGroup

from nautobot_ssot.integrations.proxmox import signals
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
        self.assertTrue(ExternalIntegration.objects.filter(name="DefaultProxmoxInstance").exists())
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
