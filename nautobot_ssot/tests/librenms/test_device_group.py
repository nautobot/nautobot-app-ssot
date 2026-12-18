"""Tests for limiting the LibreNMS to Nautobot sync to one LibreNMS device group."""

from unittest.mock import MagicMock, patch

from diffsync.enum import DiffSyncFlags
from django.contrib.contenttypes.models import ContentType
from nautobot.apps.testing import TestCase
from nautobot.dcim.models import Device, DeviceType, Location, LocationType, Manufacturer, Platform
from nautobot.extras.models import JobResult, Role, Status

from nautobot_ssot.integrations.librenms.diffsync.adapters.librenms import LibrenmsAdapter
from nautobot_ssot.integrations.librenms.diffsync.adapters.nautobot import NautobotAdapter
from nautobot_ssot.integrations.librenms.jobs import LibrenmsDataSource
from nautobot_ssot.integrations.librenms.utils.librenms import LibreNMSApi
from nautobot_ssot.tests.librenms.fixtures import (
    DEVICE_FIXTURE_RECV,
    DEVICE_GROUP_FIXTURE_RECV,
    LOCATION_FIXURE_RECV,
)

DEVICES_BY_ID = {device["device_id"]: device for device in DEVICE_FIXTURE_RECV["devices"]}


def get_device_response(device_id):
    """Return the LibreNMS API response for a single device."""
    return {"status": "ok", "devices": [DEVICES_BY_ID[device_id]], "count": 1}


class TestLibreNMSApiDeviceGroup(TestCase):
    """Test the LibreNMS API calls for device groups."""

    def setUp(self):
        super().setUp()
        self.api = LibreNMSApi(url="https://librenms.example.com", token="token")

    def test_devices_by_device_group_quotes_group_name(self):
        with patch.object(LibreNMSApi, "api_call", return_value=DEVICE_GROUP_FIXTURE_RECV) as api_call:
            response = self.api.get_librenms_devices_by_device_group("Branch Office/East")
        api_call.assert_called_once_with(path="/api/v0/devicegroups/Branch%20Office%2FEast")
        self.assertEqual(response, DEVICE_GROUP_FIXTURE_RECV)

    def test_get_device_fetches_single_device(self):
        with patch.object(LibreNMSApi, "api_call", return_value=get_device_response(1)) as api_call:
            response = self.api.get_librenms_device(1)
        api_call.assert_called_once_with(path="/api/v0/devices/1")
        self.assertEqual(response["devices"][0]["device_id"], 1)


class TestLibreNMSAdapterDeviceGroup(TestCase):
    """Test loading only the Devices in a device group."""

    databases = ("default", "job_logs")

    def setUp(self):
        super().setUp()
        self.job = LibrenmsDataSource()
        self.job.debug = False
        self.job.sync_locations = True
        self.job.location_type = LocationType.objects.get_or_create(name="Site")[0]
        info_patcher = patch.object(self.job.logger, "info")
        self.mock_info = info_patcher.start()
        self.addCleanup(info_patcher.stop)
        self.job.job_result = JobResult.objects.create(
            name=self.job.class_path, task_name="fake task", worker="default"
        )

        self.client = MagicMock()
        self.client.get_librenms_devices.return_value = DEVICE_FIXTURE_RECV
        self.client.get_librenms_devices_by_device_group.return_value = DEVICE_GROUP_FIXTURE_RECV
        self.client.get_librenms_device.side_effect = get_device_response
        self.client.get_librenms_locations.return_value = LOCATION_FIXURE_RECV

    def load(self, device_group=None):
        """Load the LibreNMS adapter with an optional device group."""
        adapter = LibrenmsAdapter(job=self.job, sync=None, librenms_api=self.client, device_group=device_group)
        with patch.object(adapter, "load_device") as load_device:
            adapter.load()
        loaded_ids = [call.kwargs["device"]["device_id"] for call in load_device.call_args_list]
        loaded_locations = {location.name for location in adapter.get_all("location")}
        return loaded_ids, loaded_locations

    def test_device_group_loads_only_group_devices(self):
        loaded_ids, _ = self.load(device_group="City Hall Gear")

        self.client.get_librenms_devices_by_device_group.assert_called_once_with("City Hall Gear")
        self.assertEqual([call.args[0] for call in self.client.get_librenms_device.call_args_list], [1, 3])
        self.client.get_librenms_devices.assert_not_called()
        self.assertEqual(loaded_ids, [1, 3])
        self.mock_info.assert_any_call('Limiting the sync to the 2 Devices in device group "City Hall Gear".')

    def test_device_group_loads_only_locations_of_group_devices(self):
        _, loaded_locations = self.load(device_group="City Hall Gear")

        self.assertEqual(loaded_locations, {"City Hall"})
        self.mock_info.assert_any_call("Loading 1 Locations from LibreNMS.")

    def test_no_device_group_loads_all_devices_and_locations(self):
        loaded_ids, loaded_locations = self.load()

        self.client.get_librenms_devices_by_device_group.assert_not_called()
        self.client.get_librenms_device.assert_not_called()
        self.assertEqual(loaded_ids, [device["device_id"] for device in DEVICE_FIXTURE_RECV["devices"]])
        self.assertEqual(loaded_locations, {"City Hall", "GYM"})


class TestLibrenmsDataSourceDeviceGroup(TestCase):
    """Test the Device Group variable on the LibreNMS job."""

    databases = ("default", "job_logs")

    run_kwargs = {
        "dryrun": True,
        "memory_profiling": False,
        "debug": False,
        "librenms_server": None,
        "hostname_field": "sysName",
        "sync_locations": False,
        "location_type": None,
        "location_map": None,
        "hostname_map": None,
        "default_role": None,
        "unpermitted_values": "None",
        "tenant": None,
    }

    def run_job(self, **kwargs):
        """Run the LibreNMS job with mocked adapters and return it."""
        job = LibrenmsDataSource()
        with patch("nautobot_ssot.integrations.librenms.jobs.DataSource.run"):
            job.run(**self.run_kwargs, **kwargs)
        return job

    def test_device_group_skips_unmatched_nautobot_objects(self):
        job = self.run_job(device_group=" City Hall Gear ")

        self.assertEqual(job.device_group, "City Hall Gear")
        self.assertTrue(job.diffsync_flags & DiffSyncFlags.SKIP_UNMATCHED_DST)

    def test_blank_device_group_keeps_default_flags(self):
        job = self.run_job(device_group="  ")

        self.assertEqual(job.device_group, "")
        self.assertFalse(job.diffsync_flags & DiffSyncFlags.SKIP_UNMATCHED_DST)

    def test_missing_device_group_keeps_default_flags(self):
        job = self.run_job()

        self.assertEqual(job.device_group, "")
        self.assertFalse(job.diffsync_flags & DiffSyncFlags.SKIP_UNMATCHED_DST)

    @patch("nautobot_ssot.integrations.librenms.jobs.librenms.LibrenmsAdapter")
    @patch("nautobot_ssot.integrations.librenms.jobs.LibreNMSApi")
    def test_load_source_adapter_passes_device_group(self, mock_api, mock_adapter):
        job = LibrenmsDataSource()
        job.librenms_server = MagicMock(extra_config=None)
        job.device_group = "City Hall Gear"
        job.sync_interfaces = False
        job.interface_name_field = "ifName"

        job.load_source_adapter()

        mock_adapter.assert_called_once_with(
            job=job,
            sync=job.sync,
            librenms_api=mock_api.return_value,
            device_group="City Hall Gear",
            interface_mode="port_id",
            interface_name_field="ifName",
        )
        mock_adapter.return_value.load.assert_called_once()


class TestDeviceGroupDeletionScope(TestCase):
    """Test that Devices outside the device group are not deleted."""

    databases = ("default", "job_logs")

    @classmethod
    def setUpTestData(cls):
        status, _ = Status.objects.get_or_create(name="Active")
        status.content_types.add(ContentType.objects.get_for_model(Device))
        status.content_types.add(ContentType.objects.get_for_model(Location))
        location_type, _ = LocationType.objects.get_or_create(name="Site")
        location_type.content_types.add(ContentType.objects.get_for_model(Device))
        location = Location.objects.create(name="GYM", location_type=location_type, status=status)
        location.custom_field_data["system_of_record"] = "LibreNMS"
        location.save()
        manufacturer, _ = Manufacturer.objects.get_or_create(name="Mikrotik")
        role, _ = Role.objects.get_or_create(name="network")
        role.content_types.add(ContentType.objects.get_for_model(Device))
        device = Device.objects.create(
            name="outside-group-device",
            device_type=DeviceType.objects.create(model="RB4011", manufacturer=manufacturer),
            platform=Platform.objects.create(name="routeros", manufacturer=manufacturer),
            role=role,
            location=location,
            status=status,
        )
        device.custom_field_data["system_of_record"] = "LibreNMS"
        device.save()

    def diff_summary(self, device_group):
        """Return the diff summary for a run with the given device group."""
        job = LibrenmsDataSource()
        with patch("nautobot_ssot.integrations.librenms.jobs.DataSource.run"):
            job.run(
                **{**TestLibrenmsDataSourceDeviceGroup.run_kwargs, "sync_locations": True}, device_group=device_group
            )
        job.job_result = JobResult.objects.create(name=job.class_path, task_name="fake task", worker="default")

        client = MagicMock()
        client.get_librenms_devices.return_value = {"status": "ok", "devices": [], "count": 0}
        client.get_librenms_devices_by_device_group.return_value = {"status": "ok", "devices": [], "count": 0}
        client.get_librenms_locations.return_value = {"status": "ok", "locations": [], "count": 0}
        source = LibrenmsAdapter(job=job, sync=None, librenms_api=client, device_group=job.device_group)
        source.load()
        target = NautobotAdapter(job=job, sync=None)
        target.load()
        return source.diff_to(target, flags=job.diffsync_flags).summary()

    def test_device_group_run_does_not_delete_objects_outside_group(self):
        self.assertEqual(self.diff_summary(device_group="City Hall Gear")["delete"], 0)

    def test_full_run_deletes_objects_missing_from_librenms(self):
        self.assertEqual(self.diff_summary(device_group="")["delete"], 2)
