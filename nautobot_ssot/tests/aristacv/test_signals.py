"""Tests for the Arista CloudVision signal handlers."""

from django.test import override_settings
from nautobot.apps.testing import TestCase
from nautobot.dcim.models import Manufacturer, Platform
from nautobot.extras.models import CustomField

from nautobot_ssot.integrations.aristacv.constants import CLOUDVISION_PLATFORM
from nautobot_ssot.integrations.aristacv.signals import (
    post_migrate_create_custom_fields,
    post_migrate_create_platform,
)


class TestPostMigrateCreatePlatform(TestCase):
    """Test the platform created by the post_migrate signal."""

    @classmethod
    def setUpTestData(cls):
        cls.arista_manu = Manufacturer.objects.get_or_create(name="Arista")[0]

    @override_settings(
        PLUGINS_CONFIG={
            "nautobot_ssot": {
                "aristacv_cvaas_url": "https://www.arista.io",
                "aristacv_cvp_user": "admin",
            },
        },
    )
    def test_creates_default_platform(self):
        Platform.objects.filter(name="arista.eos.eos").delete()
        post_migrate_create_platform()
        platform = Platform.objects.get(name="arista.eos.eos")
        self.assertEqual(platform.manufacturer, self.arista_manu)
        self.assertEqual(platform.network_driver, "arista_eos")
        self.assertEqual(platform.napalm_driver, "eos")

    @override_settings(
        PLUGINS_CONFIG={
            "nautobot_ssot": {
                "aristacv_cvaas_url": "https://www.arista.io",
                "aristacv_cvp_user": "admin",
                "aristacv_platform_name": "Arista EOS",
            },
        },
    )
    def test_uses_existing_platform_from_setting(self):
        Platform.objects.filter(name="arista.eos.eos").delete()
        existing = Platform.objects.create(name="Arista EOS", manufacturer=self.arista_manu)
        post_migrate_create_platform()
        existing.refresh_from_db()
        self.assertEqual(existing.network_driver, "arista_eos")
        self.assertEqual(existing.napalm_driver, "eos")
        self.assertFalse(Platform.objects.filter(name="arista.eos.eos").exists())

    @override_settings(
        PLUGINS_CONFIG={
            "nautobot_ssot": {
                "aristacv_cvaas_url": "https://www.arista.io",
                "aristacv_cvp_user": "admin",
                "aristacv_platform_name": "Arista EOS",
            },
        },
    )
    def test_keeps_values_on_existing_platform(self):
        other_manu = Manufacturer.objects.create(name="Other")
        existing = Platform.objects.create(
            name="Arista EOS", manufacturer=other_manu, napalm_driver="custom", network_driver="custom_eos"
        )
        post_migrate_create_platform()
        existing.refresh_from_db()
        self.assertEqual(existing.manufacturer, other_manu)
        self.assertEqual(existing.napalm_driver, "custom")
        self.assertEqual(existing.network_driver, "custom_eos")

    @override_settings(
        PLUGINS_CONFIG={
            "nautobot_ssot": {
                "aristacv_cvaas_url": "https://www.arista.io",
                "aristacv_cvp_user": "admin",
                "aristacv_create_controller": True,
            },
        },
    )
    def test_creates_controller_platform(self):
        Platform.objects.filter(name=CLOUDVISION_PLATFORM).delete()
        post_migrate_create_platform()
        platform = Platform.objects.get(name=CLOUDVISION_PLATFORM)
        self.assertEqual(platform.manufacturer, self.arista_manu)


class TestPostMigrateCreateCustomFields(TestCase):
    """Test the custom fields created by the post_migrate signal."""

    def test_custom_fields_on_advanced_tab(self):
        post_migrate_create_custom_fields()
        custom_fields = CustomField.objects.filter(key__startswith="arista_")
        self.assertTrue(custom_fields.exists())
        self.assertFalse(custom_fields.filter(advanced_ui=False).exists())

    def test_existing_custom_field_moved_to_advanced_tab(self):
        CustomField.objects.create(key="arista_eos", label="EOS Version", type="text", advanced_ui=False)
        post_migrate_create_custom_fields()
        self.assertTrue(CustomField.objects.get(key="arista_eos").advanced_ui)
