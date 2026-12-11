"""Tests of CloudVision utility methods."""

from django.test import override_settings
from nautobot.apps.testing import TestCase
from nautobot.dcim.models import DeviceType, Location, LocationType, Manufacturer, Platform, SoftwareVersion
from nautobot.extras.management import populate_status_choices
from nautobot.extras.models import Role, Status, Tag

from nautobot_ssot.integrations.aristacv.constants import ARISTA_PLATFORM, CLOUDVISION_PLATFORM
from nautobot_ssot.integrations.aristacv.utils import nautobot


class TestNautobotUtils(TestCase):
    """Test Nautobot utility methods."""

    databases = ("default", "job_logs")

    @classmethod
    def setUpTestData(cls):
        """Configure shared test vars."""
        populate_status_choices()
        cls.arista_manu = Manufacturer.objects.get_or_create(name="Arista")[0]
        cls.arista_platform = Platform.objects.get_or_create(name=ARISTA_PLATFORM, manufacturer=cls.arista_manu)[0]

    def test_verify_site_success(self):
        """Test the verify_site method for existing Site."""
        loc_type = LocationType.objects.get_or_create(name="Site")[0]
        test_site, _ = Location.objects.get_or_create(
            name="Test", location_type=loc_type, status=Status.objects.get(name="Active")
        )
        result = nautobot.verify_site(site_name="Test")
        self.assertEqual(result, test_site)

    def test_verify_site_fail(self):
        """Test the verify_site method for non-existing Site."""
        result = nautobot.verify_site(site_name="Test2")
        self.assertEqual(result.name, "Test2")
        self.assertTrue(isinstance(result, Location))

    def test_verify_device_type_object_success(self):
        """Test the verify_device_type_object for existing DeviceType."""
        new_dt, _ = DeviceType.objects.get_or_create(model="DCS-7150S-24", manufacturer=self.arista_manu)
        result = nautobot.verify_device_type_object(device_type="DCS-7150S-24")
        self.assertEqual(result, new_dt)

    def test_verify_device_type_object_fail(self):
        """Test the verify_device_type_object for non-existing DeviceType."""
        result = nautobot.verify_device_type_object(device_type="DCS-7150S-24")
        self.assertEqual(result.model, "DCS-7150S-24")
        self.assertTrue(isinstance(result, DeviceType))

    def test_verify_software_version_object_success(self):
        """Test the verify_software_version_object method for existing SoftwareVersion."""
        existing = SoftwareVersion.objects.create(
            version="4.28.1F",
            platform=self.arista_platform,
            status=Status.objects.get(name="Active"),
        )
        result = nautobot.verify_software_version_object(version="4.28.1F", platform=self.arista_platform)
        self.assertEqual(result, existing)

    def test_verify_software_version_object_fail(self):
        """Test the verify_software_version_object method for non-existing SoftwareVersion."""
        result = nautobot.verify_software_version_object(version="4.29.0F", platform=self.arista_platform)
        self.assertEqual(result.version, "4.29.0F")
        self.assertEqual(result.platform, self.arista_platform)
        self.assertEqual(result.status, Status.objects.get(name="Active"))
        self.assertTrue(isinstance(result, SoftwareVersion))

    def test_verify_device_role_object_success(self):
        """Test the verify_device_role_object method for existing DeviceRole."""
        new_dr, _ = Role.objects.get_or_create(name="Edge Router")
        result = nautobot.verify_device_role_object(role_name="Edge Router", role_color="ff0000")
        self.assertEqual(result, new_dr)

    def test_verify_device_role_object_fail(self):
        """Test the verify_device_role_object method for non-existing Role."""
        result = nautobot.verify_device_role_object(role_name="Distro Switch", role_color="ff0000")
        self.assertEqual(result.name, "Distro Switch")
        self.assertEqual(result.color, "ff0000")

    def test_verify_import_tag_success(self):
        """Test the verify_import_tag method for existing Tag."""
        new_tag, _ = Tag.objects.get_or_create(name="cloudvision_imported")
        result = nautobot.verify_import_tag()
        self.assertEqual(result, new_tag)

    def test_verify_import_tag_fail(self):
        """Test the verify_import_tag method for non-existing Tag."""
        result = nautobot.verify_import_tag()
        self.assertEqual(result.name, "cloudvision_imported")

    @override_settings(
        PLUGINS_CONFIG={
            "nautobot_ssot": {
                "aristacv_hostname_patterns": [r"(?P<site>\w{2,3}\d+)-(?P<role>\w+)-\d+"],
                "aristacv_site_mappings": {"ams01": "Amsterdam"},
                "aristacv_role_mappings": {"leaf": "leaf"},
            },
        },
    )
    def test_parse_hostname(self):
        """Test the parse_hostname method."""
        config = nautobot.get_config()
        host = "ams01-leaf-01"
        results = nautobot.parse_hostname(host, config.hostname_patterns)
        expected = ("ams01", "leaf")
        self.assertEqual(results, expected)

    @override_settings(
        PLUGINS_CONFIG={
            "nautobot_ssot": {
                "aristacv_hostname_patterns": [r"(?P<site>\w{2,3}\d+)-.+-\d+"],
                "aristacv_site_mappings": {"ams01": "Amsterdam"},
                "aristacv_role_mappings": {},
            },
        },
    )
    def test_parse_hostname_only_site(self):
        """Test the parse_hostname method with only site specified."""
        config = nautobot.get_config()
        host = "ams01-leaf-01"
        results = nautobot.parse_hostname(host, config.hostname_patterns)
        expected = ("ams01", None)
        self.assertEqual(results, expected)

    @override_settings(
        PLUGINS_CONFIG={
            "nautobot_ssot": {
                "aristacv_hostname_patterns": [r".+-(?P<role>\w+)-\d+"],
                "aristacv_site_mappings": {},
                "aristacv_role_mappings": {"leaf": "leaf"},
            },
        },
    )
    def test_parse_hostname_only_role(self):
        """Test the parse_hostname method with only role specified."""
        config = nautobot.get_config()
        host = "ams01-leaf-01"
        results = nautobot.parse_hostname(host, config.hostname_patterns)
        expected = (None, "leaf")
        self.assertEqual(results, expected)

    @override_settings(
        PLUGINS_CONFIG={
            "nautobot_ssot": {
                "aristacv_cvaas_url": "https://www.arista.io",
                "aristacv_cvp_user": "admin",
            },
        },
    )
    def test_get_config_delete_namespaces_prefixes_default(self):
        """With no delete_ipaddresses/namespaces/prefixes settings, get_config returns False for all."""
        config = nautobot.get_config()
        self.assertFalse(config.delete_ipaddresses_on_sync)
        self.assertFalse(config.delete_namespaces_on_sync)
        self.assertFalse(config.delete_prefixes_on_sync)

    @override_settings(
        PLUGINS_CONFIG={
            "nautobot_ssot": {
                "aristacv_cvaas_url": "https://www.arista.io",
                "aristacv_cvp_user": "admin",
                "aristacv_delete_ipaddresses_on_sync": True,
                "aristacv_delete_namespaces_on_sync": True,
                "aristacv_delete_prefixes_on_sync": True,
            },
        },
    )
    def test_get_config_delete_namespaces_prefixes_override(self):
        """With delete_ipaddresses/namespaces/prefixes set True, get_config returns True for all."""
        config = nautobot.get_config()
        self.assertTrue(config.delete_ipaddresses_on_sync)
        self.assertTrue(config.delete_namespaces_on_sync)
        self.assertTrue(config.delete_prefixes_on_sync)

    @override_settings(
        PLUGINS_CONFIG={
            "nautobot_ssot": {
                "aristacv_cvaas_url": "https://www.arista.io",
                "aristacv_cvp_user": "admin",
            },
        },
    )
    def test_get_config_platform_name_default(self):
        self.assertEqual(nautobot.get_config().platform_name, ARISTA_PLATFORM)

    @override_settings(
        PLUGINS_CONFIG={
            "nautobot_ssot": {
                "aristacv_cvaas_url": "https://www.arista.io",
                "aristacv_cvp_user": "admin",
                "aristacv_platform_name": "",
            },
        },
    )
    def test_get_config_platform_name_empty_uses_default(self):
        self.assertEqual(nautobot.get_config().platform_name, ARISTA_PLATFORM)

    @override_settings(
        PLUGINS_CONFIG={
            "nautobot_ssot": {
                "aristacv_cvaas_url": "https://www.arista.io",
                "aristacv_cvp_user": "admin",
                "aristacv_platform_name": "Arista EOS",
            },
        },
    )
    def test_get_config_platform_name_override(self):
        self.assertEqual(nautobot.get_config().platform_name, "Arista EOS")


class TestVerifyPlatform(TestCase):
    """Test the verify_platform method."""

    @classmethod
    def setUpTestData(cls):
        """Configure shared test vars."""
        cls.arista_manu = Manufacturer.objects.get_or_create(name="Arista")[0]

    def test_verify_platform_creates_platform(self):
        """Test the verify_platform method creates a missing Platform with the Arista defaults."""
        result = nautobot.verify_platform("New EOS")
        self.assertEqual(result.name, "New EOS")
        self.assertEqual(result.manufacturer, self.arista_manu)
        self.assertEqual(result.napalm_driver, "eos")
        self.assertEqual(result.network_driver, "arista_eos")

    def test_verify_platform_keeps_existing_values(self):
        """Test the verify_platform method only fills in blank fields on an existing Platform."""
        other_manu = Manufacturer.objects.create(name="Other")
        existing = Platform.objects.create(name="Custom EOS", manufacturer=other_manu, network_driver="custom_eos")
        result = nautobot.verify_platform("Custom EOS")
        existing.refresh_from_db()
        self.assertEqual(result, existing)
        self.assertEqual(existing.manufacturer, other_manu)
        self.assertEqual(existing.network_driver, "custom_eos")
        self.assertEqual(existing.napalm_driver, "eos")

    def test_verify_controller_platform_creates_platform(self):
        """Test the verify_controller_platform method creates the controller Platform when it is missing."""
        Platform.objects.filter(name=CLOUDVISION_PLATFORM).delete()
        result = nautobot.verify_controller_platform()
        self.assertEqual(result.name, CLOUDVISION_PLATFORM)
        self.assertEqual(result.manufacturer, self.arista_manu)

    def test_verify_controller_platform_returns_existing(self):
        """Test the verify_controller_platform method returns an existing controller Platform unchanged."""
        other_manu = Manufacturer.objects.create(name="Other")
        existing = Platform.objects.update_or_create(name=CLOUDVISION_PLATFORM, defaults={"manufacturer": other_manu})[
            0
        ]
        result = nautobot.verify_controller_platform()
        self.assertEqual(result, existing)
        self.assertEqual(result.manufacturer, other_manu)
