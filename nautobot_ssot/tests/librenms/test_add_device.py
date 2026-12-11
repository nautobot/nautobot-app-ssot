"""Tests for the SNMP and poller group fields sent when adding a Device to LibreNMS."""

import os
from unittest.mock import MagicMock, patch

from diffsync import Adapter
from django.apps import apps as django_apps
from django.contrib.contenttypes.models import ContentType
from nautobot.apps.testing import TestCase
from nautobot.dcim.models import Device, DeviceType, Location, LocationType, Manufacturer
from nautobot.extras.choices import (
    CustomFieldTypeChoices,
    SecretsGroupAccessTypeChoices,
    SecretsGroupSecretTypeChoices,
)
from nautobot.extras.models import CustomField, Role, Secret, SecretsGroup, SecretsGroupAssociation, Status

from nautobot_ssot.integrations.librenms.diffsync.models.librenms import LibrenmsDevice
from nautobot_ssot.integrations.librenms.jobs import LibrenmsDataTarget
from nautobot_ssot.integrations.librenms.signals import nautobot_database_ready_callback
from nautobot_ssot.integrations.librenms.utils.add_device import (
    POLLER_GROUP_CUSTOM_FIELD,
    SnmpSettingsError,
    get_poller_group,
    get_snmp_settings,
)
from nautobot_ssot.tests.librenms.fixtures import ADD_LIBRENMS_DEVICE_SUCCESS

DEVICE_NAME = "snmp-device"
SECRET_ENV = {
    "LNMS_TEST_COMMUNITY": "public-test",
    "LNMS_TEST_USERNAME": "snmpuser",
    "LNMS_TEST_AUTHKEY": "authsecret",
    "LNMS_TEST_PRIVKEY": "privsecret",
}
BASE_PAYLOAD = {"hostname": "10.0.0.1", "display": DEVICE_NAME, "location": "Test Location"}
ATTRS = {
    "status": "Active",
    "location": "Test Location",
    "device_type": "Test Device Type",
    "manufacturer": "Generic",
    "system_of_record": "Nautobot",
}


def make_device():
    """Create a Nautobot Device to add to LibreNMS."""
    status = Status.objects.get_or_create(name="Active")[0]
    manufacturer = Manufacturer.objects.get_or_create(name="Generic")[0]
    device_type = DeviceType.objects.get_or_create(manufacturer=manufacturer, model="Test Device Type")[0]
    location_type = LocationType.objects.get_or_create(name="Site")[0]
    location = Location.objects.get_or_create(name="Test Location", location_type=location_type, status=status)[0]
    role = Role.objects.get_or_create(name="Test Role")[0]
    return Device.objects.create(name=DEVICE_NAME, status=status, device_type=device_type, location=location, role=role)


def make_secrets_group(name, secret_types):
    """Create a Secrets Group with SNMP secrets read from environment variables."""
    secrets_group = SecretsGroup.objects.create(name=name)
    variables = {
        SecretsGroupSecretTypeChoices.TYPE_SECRET: "LNMS_TEST_COMMUNITY",
        SecretsGroupSecretTypeChoices.TYPE_USERNAME: "LNMS_TEST_USERNAME",
        SecretsGroupSecretTypeChoices.TYPE_AUTHKEY: "LNMS_TEST_AUTHKEY",
        SecretsGroupSecretTypeChoices.TYPE_PRIVKEY: "LNMS_TEST_PRIVKEY",
    }
    for secret_type in secret_types:
        secret = Secret.objects.create(
            name=f"{name} {secret_type}",
            provider="environment-variable",
            parameters={"variable": variables[secret_type]},
        )
        SecretsGroupAssociation.objects.create(
            secrets_group=secrets_group,
            secret=secret,
            access_type=SecretsGroupAccessTypeChoices.TYPE_SNMP,
            secret_type=secret_type,
        )
    return secrets_group


class LibrenmsDeviceCreateTestCase(TestCase):
    """Base test case that creates a Device and a mock adapter for LibrenmsDevice.create() tests."""

    def setUp(self):
        """Create the Device and a mock adapter."""
        super().setUp()
        self.device = make_device()
        self.adapter = MagicMock(spec=Adapter)
        self.adapter.job = MagicMock()
        self.adapter.lnms_api = MagicMock()
        self.adapter.job.force_add = False
        self.adapter.job.ping_fallback = False
        self.adapter.job.poller_group = None
        self.set_source_device(self.device)
        self.adapter.lnms_api.create_librenms_device.return_value = ADD_LIBRENMS_DEVICE_SUCCESS

    def set_source_device(self, device):
        """Make the Nautobot adapter data point to the given Device, as the Nautobot adapter does on load."""
        self.adapter.job.source_adapter.dict.return_value = {
            "device": {DEVICE_NAME: {"ip_address": "10.0.0.1", "uuid": device.id}}
        }

    def set_snmp_context(self, snmp):
        """Put SNMP settings in the Device's local config context."""
        self.device.local_config_context_data = {"librenms": {"snmp": snmp}}
        self.device.save()

    def set_poller_group_cf(self, value):
        """Set the poller group custom field on the Device."""
        self.device.custom_field_data[POLLER_GROUP_CUSTOM_FIELD] = value
        self.device.save()

    def create_and_get_payload(self):
        """Run create() and return the payload sent to LibreNMS."""
        LibrenmsDevice.create(self.adapter, {"name": DEVICE_NAME}, dict(ATTRS))
        self.adapter.lnms_api.create_librenms_device.assert_called_once()
        return self.adapter.lnms_api.create_librenms_device.call_args.args[0]

    def assert_skipped(self, message):
        """Check the device was not sent to LibreNMS and a warning names it."""
        LibrenmsDevice.create(self.adapter, {"name": DEVICE_NAME}, dict(ATTRS))
        self.adapter.lnms_api.create_librenms_device.assert_not_called()
        warning = self.adapter.job.logger.warning.call_args.args[0]
        self.assertIn(DEVICE_NAME, warning)
        self.assertIn(message, warning)
        self.assert_no_secret_logged()

    def assert_no_secret_logged(self):
        """Check that no secret value appears in any log message."""
        logged = " ".join(str(log_call) for log_call in self.adapter.job.logger.mock_calls)
        for value in SECRET_ENV.values():
            self.assertNotIn(value, logged)


@patch.dict(os.environ, SECRET_ENV)
class TestLibrenmsDeviceCreateSnmp(LibrenmsDeviceCreateTestCase):
    """Test the SNMP and poller group fields in the LibreNMS add device payload."""

    def test_no_config_context(self):
        """A Device without librenms settings gets the same payload as before."""
        self.assertEqual(self.create_and_get_payload(), BASE_PAYLOAD)

    def test_v2c_payload(self):
        """SNMP v2c sends the community from the Secrets Group."""
        make_secrets_group("LibreNMS v2c", [SecretsGroupSecretTypeChoices.TYPE_SECRET])
        self.set_snmp_context({"version": "v2c", "secrets_group": "LibreNMS v2c", "port": 1161, "transport": "tcp"})
        expected = {**BASE_PAYLOAD, "snmpver": "v2c", "port": 1161, "transport": "tcp", "community": "public-test"}
        self.assertEqual(self.create_and_get_payload(), expected)

    def test_v3_auth_priv_payload(self):
        """SNMP v3 authPriv sends the auth name, both passwords and both algorithms."""
        make_secrets_group(
            "LibreNMS v3",
            [
                SecretsGroupSecretTypeChoices.TYPE_USERNAME,
                SecretsGroupSecretTypeChoices.TYPE_AUTHKEY,
                SecretsGroupSecretTypeChoices.TYPE_PRIVKEY,
            ],
        )
        self.set_snmp_context(
            {
                "version": "v3",
                "secrets_group": "LibreNMS v3",
                "authlevel": "authPriv",
                "authalgo": "SHA",
                "cryptoalgo": "AES",
            }
        )
        expected = {
            **BASE_PAYLOAD,
            "snmpver": "v3",
            "authlevel": "authPriv",
            "authname": "snmpuser",
            "authpass": "authsecret",
            "authalgo": "SHA",
            "cryptopass": "privsecret",
            "cryptoalgo": "AES",
        }
        self.assertEqual(self.create_and_get_payload(), expected)

    def test_v3_no_auth_no_priv_payload(self):
        """SNMP v3 noAuthNoPriv sends only the auth name."""
        make_secrets_group("LibreNMS v3 noauth", [SecretsGroupSecretTypeChoices.TYPE_USERNAME])
        self.set_snmp_context({"version": "v3", "secrets_group": "LibreNMS v3 noauth", "authlevel": "noAuthNoPriv"})
        expected = {**BASE_PAYLOAD, "snmpver": "v3", "authlevel": "noAuthNoPriv", "authname": "snmpuser"}
        self.assertEqual(self.create_and_get_payload(), expected)

    def test_missing_secrets_group(self):
        """A Secrets Group that doesn't exist skips the device."""
        self.set_snmp_context({"version": "v2c", "secrets_group": "Missing Group"})
        self.assert_skipped('Secrets Group "Missing Group" does not exist.')

    def test_missing_secret(self):
        """A Secrets Group without the needed secret skips the device."""
        make_secrets_group("LibreNMS v3 partial", [SecretsGroupSecretTypeChoices.TYPE_USERNAME])
        self.set_snmp_context({"version": "v3", "secrets_group": "LibreNMS v3 partial"})
        self.assert_skipped('secret type "authentication-key"')

    def test_unreadable_secret(self):
        """A secret whose value can't be read skips the device."""
        make_secrets_group("LibreNMS v2c", [SecretsGroupSecretTypeChoices.TYPE_SECRET])
        self.set_snmp_context({"version": "v2c", "secrets_group": "LibreNMS v2c"})
        with patch.dict(os.environ):
            del os.environ["LNMS_TEST_COMMUNITY"]
            self.assert_skipped('Could not read the SNMP "secret" secret')

    def test_poller_group_from_custom_field(self):
        """The custom field sets the poller group and wins over the job variable."""
        self.adapter.job.poller_group = 2
        self.set_poller_group_cf(5)
        self.assertEqual(self.create_and_get_payload(), {**BASE_PAYLOAD, "poller_group": 5})

    def test_poller_group_from_job_variable(self):
        """The job variable is used when the custom field is empty."""
        self.adapter.job.poller_group = 2
        self.assertEqual(self.create_and_get_payload(), {**BASE_PAYLOAD, "poller_group": 2})

    def test_poller_group_zero_from_custom_field(self):
        """A custom field value of 0 is kept, since 0 is the LibreNMS default poller group."""
        self.adapter.job.poller_group = 2
        self.set_poller_group_cf(0)
        self.assertEqual(self.create_and_get_payload(), {**BASE_PAYLOAD, "poller_group": 0})

    def test_poller_group_not_set(self):
        """No poller group is sent when neither the custom field nor the job variable is set."""
        self.assertNotIn("poller_group", self.create_and_get_payload())

    def test_no_nautobot_device(self):
        """A device missing from Nautobot still gets the job variable poller group."""
        self.device.delete()
        self.adapter.job.poller_group = 3
        self.adapter.lnms_api.create_librenms_device.return_value = {}
        self.assertEqual(self.create_and_get_payload(), {**BASE_PAYLOAD, "poller_group": 3})


@patch.dict(os.environ, SECRET_ENV)
class TestLibrenmsDeviceCreateSnmpVersions(LibrenmsDeviceCreateTestCase):
    """Test the payload for each SNMP version and auth level, and the Device the settings come from."""

    def test_v1_payload(self):
        """SNMP v1 sends the community from the Secrets Group."""
        make_secrets_group("LibreNMS v1", [SecretsGroupSecretTypeChoices.TYPE_SECRET])
        self.set_snmp_context({"version": "v1", "secrets_group": "LibreNMS v1"})
        self.assertEqual(self.create_and_get_payload(), {**BASE_PAYLOAD, "snmpver": "v1", "community": "public-test"})

    def test_v3_auth_no_priv_payload(self):
        """SNMP v3 authNoPriv sends the auth password and algorithm but no privacy fields."""
        make_secrets_group(
            "LibreNMS v3 auth",
            [SecretsGroupSecretTypeChoices.TYPE_USERNAME, SecretsGroupSecretTypeChoices.TYPE_AUTHKEY],
        )
        self.set_snmp_context(
            {
                "version": "v3",
                "secrets_group": "LibreNMS v3 auth",
                "authlevel": "authNoPriv",
                "authalgo": "SHA",
                "cryptoalgo": "AES",
            }
        )
        expected = {
            **BASE_PAYLOAD,
            "snmpver": "v3",
            "authlevel": "authNoPriv",
            "authname": "snmpuser",
            "authpass": "authsecret",
            "authalgo": "SHA",
        }
        self.assertEqual(self.create_and_get_payload(), expected)

    def test_v3_authlevel_defaults_to_auth_priv(self):
        """SNMP v3 without an authlevel uses authPriv."""
        make_secrets_group(
            "LibreNMS v3 default",
            [
                SecretsGroupSecretTypeChoices.TYPE_USERNAME,
                SecretsGroupSecretTypeChoices.TYPE_AUTHKEY,
                SecretsGroupSecretTypeChoices.TYPE_PRIVKEY,
            ],
        )
        self.set_snmp_context({"version": "v3", "secrets_group": "LibreNMS v3 default"})
        payload = self.create_and_get_payload()
        self.assertEqual(payload["authlevel"], "authPriv")
        self.assertEqual(payload["cryptopass"], "privsecret")

    def test_settings_come_from_loaded_device(self):
        """With two Devices of the same name, the settings come from the Device the Nautobot adapter loaded."""
        make_secrets_group("LibreNMS v2c", [SecretsGroupSecretTypeChoices.TYPE_SECRET])
        self.set_snmp_context({"version": "v2c", "secrets_group": "Missing Group"})
        other_location = Location.objects.create(
            name="Other Location", location_type=self.device.location.location_type, status=self.device.status
        )
        other_device = Device.objects.create(
            name=DEVICE_NAME,
            status=self.device.status,
            device_type=self.device.device_type,
            location=other_location,
            role=self.device.role,
            local_config_context_data={"librenms": {"snmp": {"version": "v2c", "secrets_group": "LibreNMS v2c"}}},
        )
        self.set_source_device(other_device)
        self.assertEqual(self.create_and_get_payload(), {**BASE_PAYLOAD, "snmpver": "v2c", "community": "public-test"})

    def test_missing_secret_not_logged(self):
        """The secrets that were read before a missing secret don't appear in the logs."""
        make_secrets_group(
            "LibreNMS v3 no priv",
            [SecretsGroupSecretTypeChoices.TYPE_USERNAME, SecretsGroupSecretTypeChoices.TYPE_AUTHKEY],
        )
        self.set_snmp_context({"version": "v3", "secrets_group": "LibreNMS v3 no priv"})
        self.assert_skipped('secret type "private-key"')


class TestLibrenmsPollerGroupCustomField(TestCase):
    """Test the custom field that the LibreNMS integration creates for the poller group."""

    def test_signal_creates_poller_group_custom_field(self):
        """The database ready callback creates the poller group custom field on Device."""
        CustomField.objects.filter(key=POLLER_GROUP_CUSTOM_FIELD).delete()
        nautobot_database_ready_callback(sender=None, apps=django_apps)
        custom_field = CustomField.objects.get(key=POLLER_GROUP_CUSTOM_FIELD)
        self.assertEqual(custom_field.type, CustomFieldTypeChoices.TYPE_INTEGER)
        self.assertIn(ContentType.objects.get_for_model(Device), custom_field.content_types.all())


class TestGetSnmpSettings(TestCase):
    """Test validation of the librenms.snmp config context."""

    def test_invalid_settings(self):
        """Invalid settings raise SnmpSettingsError with a clear message."""
        cases = [
            ("not-a-dict", "must be an object"),
            ({"version": "v4", "secrets_group": "Group"}, 'Unsupported SNMP version "v4"'),
            ({"version": "v2c"}, "secrets_group is not set"),
        ]
        for snmp, message in cases:
            with self.subTest(snmp=snmp):
                device = MagicMock()
                device.get_config_context.return_value = {"librenms": {"snmp": snmp}}
                with self.assertRaisesRegex(SnmpSettingsError, message):
                    get_snmp_settings(device)

    def test_invalid_authlevel(self):
        """An unknown v3 authlevel raises SnmpSettingsError."""
        SecretsGroup.objects.create(name="Group")
        device = MagicMock()
        device.get_config_context.return_value = {
            "librenms": {"snmp": {"version": "v3", "secrets_group": "Group", "authlevel": "everything"}}
        }
        with self.assertRaisesRegex(SnmpSettingsError, 'Unsupported SNMP authlevel "everything"'):
            get_snmp_settings(device)

    def test_librenms_key_not_a_dict(self):
        """A librenms key that isn't an object means no SNMP settings."""
        device = MagicMock()
        device.get_config_context.return_value = {"librenms": "ignored"}
        self.assertEqual(get_snmp_settings(device), {})

    def test_get_poller_group_without_device(self):
        """Without a Device, the default is returned."""
        self.assertEqual(get_poller_group(None, default=4), 4)


class TestLibrenmsDataTargetPollerGroup(TestCase):
    """Test the Nautobot to LibreNMS job keeps the default poller group."""

    @patch("nautobot_ssot.jobs.base.DataSyncBaseJob.run")
    def test_run_sets_poller_group(self, mock_run):
        """The poller_group job variable is stored on the job for the models to read."""
        job = LibrenmsDataTarget()
        job.run(poller_group=7, dryrun=True, memory_profiling=False)
        self.assertEqual(job.poller_group, 7)
        mock_run.assert_called_once()
