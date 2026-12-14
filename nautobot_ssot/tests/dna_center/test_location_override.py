"""Tests for the DNA Center job Location Override option."""

import uuid
from unittest.mock import MagicMock

from django.contrib.contenttypes.models import ContentType
from django.test import override_settings
from nautobot.apps.testing import TestCase
from nautobot.dcim.models import (
    Controller,
    ControllerManagedDeviceGroup,
    Device,
    DeviceType,
    Location,
    LocationType,
    Manufacturer,
)
from nautobot.extras.management import populate_status_choices
from nautobot.extras.models import JobResult, Role, Status

from nautobot_ssot.exceptions import ConfigurationError
from nautobot_ssot.integrations.dna_center.diffsync.adapters.dna_center import DnaCenterAdapter
from nautobot_ssot.integrations.dna_center.diffsync.adapters.nautobot import NautobotAdapter
from nautobot_ssot.integrations.dna_center.diffsync.models.nautobot import NautobotDevice
from nautobot_ssot.integrations.dna_center.jobs import DnaCenterDataSource
from nautobot_ssot.tests.dna_center.fixtures import DEVICE_DETAIL_FIXTURE, DEVICE_FIXTURE

LOADED_HOSTNAMES = sorted(dev["hostname"] for dev in DEVICE_FIXTURE if dev.get("hostname"))


class LocationOverrideTestCase(TestCase):  # pylint: disable=too-many-instance-attributes
    """Shared setup for the Location Override tests."""

    databases = ("default", "job_logs")

    def setUp(self):
        """Build LocationTypes, Locations, and a job with the override set."""
        super().setUp()
        populate_status_choices()
        self.status_active = Status.objects.get(name="Active")
        device_ct = ContentType.objects.get_for_model(Device)
        self.area_loctype = LocationType.objects.get_or_create(name="Area", nestable=True)[0]
        self.building_loctype = LocationType.objects.get_or_create(name="Building", parent=self.area_loctype)[0]
        self.building_loctype.content_types.add(device_ct)
        self.floor_loctype = LocationType.objects.get_or_create(name="Floor", parent=self.building_loctype)[0]
        self.floor_loctype.content_types.add(device_ct)

        self.area = Location.objects.create(name="NY", location_type=self.area_loctype, status=self.status_active)
        self.override = Location.objects.create(
            name="Lab", parent=self.area, location_type=self.building_loctype, status=self.status_active
        )
        self.other_building = Location.objects.create(
            name="HQ", parent=self.area, location_type=self.building_loctype, status=self.status_active
        )
        self.other_floor = Location.objects.create(
            name="HQ - Floor 1",
            parent=self.other_building,
            location_type=self.floor_loctype,
            status=self.status_active,
        )

        dnac = Controller.objects.create(name="DNA Center", status=self.status_active, location=self.other_building)
        self.job = DnaCenterDataSource()
        self.job.job_result = JobResult.objects.create(
            name=self.job.class_path, task_name="fake task", user=None, id=uuid.uuid4()
        )
        self.job.logger.info = MagicMock()
        self.job.logger.warning = MagicMock()
        self.job.logger.error = MagicMock()
        self.job.dnac = dnac
        self.job.area_loctype = self.area_loctype
        self.job.building_loctype = self.building_loctype
        self.job.floor_loctype = self.floor_loctype
        self.job.location_override = self.override
        self.job.location_map = {}
        self.job.hostname_map = {}
        self.job.debug = False
        self.job.bulk_import = False
        self.job.controller_group = ControllerManagedDeviceGroup.objects.create(
            name="DNA Center Managed Devices", controller=dnac
        )

    def build_dnac_adapter(self, location_override):
        """Return a DNA Center adapter that uses a mocked client."""
        client = MagicMock()
        client.get_devices.return_value = DEVICE_FIXTURE
        client.get_device_detail.return_value = DEVICE_DETAIL_FIXTURE
        client.get_model_name.return_value = "WS-C3850-24P-L"
        adapter = DnaCenterAdapter(
            job=self.job, sync=None, client=client, tenant=None, location_override=location_override
        )
        adapter.load_ports = MagicMock()
        return adapter

    def create_device(self, name, location):
        """Create a Device from DNA Center in the given Location."""
        manufacturer = Manufacturer.objects.get_or_create(name="Cisco")[0]
        role = Role.objects.get_or_create(name="LEAF")[0]
        role.content_types.add(ContentType.objects.get_for_model(Device))
        device = Device.objects.create(
            name=name,
            location=location,
            status=self.status_active,
            device_type=DeviceType.objects.get_or_create(model="WS-C3850-24P-L", manufacturer=manufacturer)[0],
            role=role,
        )
        device.custom_field_data["system_of_record"] = "DNA Center"
        device.validated_save()
        return device


class TestDnaCenterAdapterLocationOverride(LocationOverrideTestCase):
    """Test the DNA Center adapter with a Location Override."""

    def test_load_skips_locations(self):
        """Areas, Buildings, and Floors aren't loaded and Devices get the override."""
        adapter = self.build_dnac_adapter(location_override=self.override)
        adapter.load()
        adapter.conn.get_locations.assert_not_called()
        adapter.conn.parse_site_hierarchy.assert_not_called()
        self.assertEqual(adapter.get_all("area"), [])
        self.assertEqual(adapter.get_all("building"), [])
        self.assertEqual(adapter.get_all("floor"), [])
        self.assertEqual(LOADED_HOSTNAMES, sorted(dev.name for dev in adapter.get_all("device")))
        for dev in adapter.get_all("device"):
            self.assertEqual((dev.area, dev.site, dev.floor), ("NY", "Lab", None))

    def test_load_imports_devices_without_building(self):
        """Devices without a building in DNA Center are still imported with the override."""
        adapter = self.build_dnac_adapter(location_override=self.override)
        adapter.conn.get_device_detail.return_value = {}
        adapter.load_devices()
        self.assertEqual(LOADED_HOSTNAMES, sorted(dev.name for dev in adapter.get_all("device")))
        self.assertEqual(adapter.failed_import_devices, [])

    def test_location_names_without_parent(self):
        """An override without a parent uses an empty area name."""
        top_loctype = LocationType.objects.create(name="Campus")
        top_loctype.content_types.add(ContentType.objects.get_for_model(Device))
        campus = Location.objects.create(name="Campus 1", location_type=top_loctype, status=self.status_active)
        adapter = self.build_dnac_adapter(location_override=campus)
        self.assertEqual(adapter.get_device_location_names(dev_details={}, loc_data={}), ("", "Campus 1", None))

    @override_settings(PLUGINS_CONFIG={"nautobot_ssot": {"dna_center_import_global": False}})
    def test_device_location_data_missing_building(self):
        """Without an override a Device with no building in DNA Center is skipped."""
        self.job.debug = True
        adapter = self.build_dnac_adapter(location_override=None)
        adapter.dnac_location_map = {"1": {"name": "NY", "parent": None}}
        adapter.conn.parse_site_hierarchy.return_value = {"areas": ["NY"], "building": "Unassigned"}
        dev = {"hostname": "leaf1.abc.inc"}
        self.assertIsNone(adapter.get_device_location_data(dev, {"siteHierarchyGraphId": "/global/1/"}))
        self.job.logger.warning.assert_called_with("Device leaf1.abc.inc is missing building so will not be imported.")
        self.assertEqual(adapter.failed_import_devices[0]["field_validation"]["reason"], "Missing building assignment.")

    def test_load_without_override(self):
        """Locations are loaded from DNA Center when no override is set."""
        adapter = self.build_dnac_adapter(location_override=None)
        adapter.load_locations = MagicMock()
        adapter.load_devices = MagicMock()
        adapter.load()
        adapter.load_locations.assert_called_once()
        adapter.load_devices.assert_called_once()


class TestNautobotAdapterLocationOverride(LocationOverrideTestCase):
    """Test the Nautobot adapter with a Location Override."""

    def test_load_skips_locations(self):
        """Locations aren't loaded and Devices use their current Location."""
        self.create_device(name="leaf1.abc.inc", location=self.override)
        self.create_device(name="leaf2.abc.inc", location=self.other_floor)
        adapter = NautobotAdapter(job=self.job, sync=None, location_override=self.override)
        adapter.load()
        self.assertEqual(adapter.get_all("area"), [])
        self.assertEqual(adapter.get_all("building"), [])
        self.assertEqual(adapter.get_all("floor"), [])
        leaf1 = adapter.get("device", "leaf1.abc.inc")
        self.assertEqual((leaf1.area, leaf1.site, leaf1.floor), ("NY", "Lab", None))
        leaf2 = adapter.get("device", "leaf2.abc.inc")
        self.assertEqual((leaf2.area, leaf2.site, leaf2.floor), ("HQ", "HQ - Floor 1", None))

    def test_load_device_without_parent_location(self):
        """A Device in a Location without a parent gets an empty area name."""
        top_loctype = LocationType.objects.create(name="Campus")
        top_loctype.content_types.add(ContentType.objects.get_for_model(Device))
        campus = Location.objects.create(name="Campus 1", location_type=top_loctype, status=self.status_active)
        self.create_device(name="leaf1.abc.inc", location=campus)
        adapter = NautobotAdapter(job=self.job, sync=None, location_override=campus)
        adapter.load_devices()
        leaf1 = adapter.get("device", "leaf1.abc.inc")
        self.assertEqual((leaf1.area, leaf1.site, leaf1.floor), ("", "Campus 1", None))

    def test_repeat_load_has_no_location_diff(self):
        """Device Locations from both adapters match once Devices are in the override."""
        for hostname in LOADED_HOSTNAMES:
            self.create_device(name=hostname, location=self.override)
        dnac_adapter = self.build_dnac_adapter(location_override=self.override)
        dnac_adapter.load_devices()
        nb_adapter = NautobotAdapter(job=self.job, sync=None, location_override=self.override)
        nb_adapter.load_devices()
        for dnac_dev in dnac_adapter.get_all("device"):
            nb_dev = nb_adapter.get("device", dnac_dev.name)
            self.assertEqual(
                (dnac_dev.area, dnac_dev.site, dnac_dev.floor),
                (nb_dev.area, nb_dev.site, nb_dev.floor),
            )

    def test_load_without_override(self):
        """Locations are loaded from Nautobot when no override is set."""
        self.create_device(name="leaf1.abc.inc", location=self.other_building)
        adapter = NautobotAdapter(job=self.job, sync=None)
        adapter.load()
        leaf1 = adapter.get("device", "leaf1.abc.inc")
        self.assertEqual((leaf1.area, leaf1.site, leaf1.floor), ("NY", "HQ", None))
        self.assertEqual(["NY__None__None"], [area.get_unique_id() for area in adapter.get_all("area")])
        self.assertEqual(["HQ__NY", "Lab__NY"], sorted(bldg.get_unique_id() for bldg in adapter.get_all("building")))
        self.assertEqual(["HQ - Floor 1__HQ__NY"], [floor.get_unique_id() for floor in adapter.get_all("floor")])


class TestNautobotDeviceLocationOverride(LocationOverrideTestCase):
    """Test NautobotDevice create and update with a Location Override."""

    def device_attrs(self):
        """Return attributes for a Device that is assigned to the override."""
        return {
            "area": "NY",
            "site": "Lab",
            "floor": None,
            "serial": "",
            "status": "Active",
            "role": "LEAF",
            "vendor": "Cisco",
            "model": "WS-C3850-24P-L",
            "version": None,
            "platform": "cisco_ios",
            "tenant": None,
            "controller_group": "DNA Center Managed Devices",
        }

    def test_create_uses_override(self):
        """A new Device is put in the override, not a Building from the site map."""
        adapter = NautobotAdapter(job=self.job, sync=None, location_override=self.override)
        adapter.status_map = {"Active": self.status_active.id}
        NautobotDevice.create(adapter, {"name": "leaf1.abc.inc"}, self.device_attrs())
        self.assertEqual(adapter.objects_to_create["devices"][0].location_id, self.override.id)

    def test_create_without_override(self):
        """A new Device is put in the Building from the site map when no override is set."""
        adapter = NautobotAdapter(job=self.job, sync=None)
        adapter.status_map = {"Active": self.status_active.id}
        adapter.site_map = {"NY": {"HQ": self.other_building.id}}
        attrs = self.device_attrs()
        attrs["site"] = "HQ"
        NautobotDevice.create(adapter, {"name": "leaf1.abc.inc"}, attrs)
        self.assertEqual(adapter.objects_to_create["devices"][0].location_id, self.other_building.id)

    def test_update_moves_device_to_override(self):
        """A Device in another Location is moved to the override."""
        device = self.create_device(name="leaf1.abc.inc", location=self.other_floor)
        adapter = NautobotAdapter(job=self.job, sync=None, location_override=self.override)
        adapter.load_devices()
        diffsync_dev = adapter.get("device", "leaf1.abc.inc")
        diffsync_dev.update(attrs={"area": "NY", "site": "Lab"})
        device.refresh_from_db()
        self.assertEqual(device.location, self.override)

    def test_update_without_override(self):
        """Without an override a Device is moved to the Building from the site map."""
        device = self.create_device(name="leaf1.abc.inc", location=self.other_floor)
        adapter = NautobotAdapter(job=self.job, sync=None)
        adapter.site_map = {"NY": {"Lab": self.override.id}}
        adapter.load_devices()
        adapter.get("device", "leaf1.abc.inc").update(attrs={"site": "Lab"})
        device.refresh_from_db()
        self.assertEqual(device.location, self.override)

    def test_update_keeps_location_without_location_attrs(self):
        """Updating other fields doesn't change the Device Location."""
        device = self.create_device(name="leaf1.abc.inc", location=self.other_floor)
        adapter = NautobotAdapter(job=self.job, sync=None, location_override=self.override)
        adapter.load_devices()
        diffsync_dev = adapter.get("device", "leaf1.abc.inc")
        diffsync_dev.update(attrs={"serial": "ABC123"})
        device.refresh_from_db()
        self.assertEqual(device.location, self.other_floor)
        self.assertEqual(device.serial, "ABC123")


class TestLocationOverrideValidation(LocationOverrideTestCase):
    """Test the Location Override check in validate_locationtypes."""

    def test_override_without_device_content_type(self):
        """An override whose LocationType doesn't allow Devices raises an error."""
        no_device_area = Location.objects.create(name="NJ", location_type=self.area_loctype, status=self.status_active)
        self.job.location_override = no_device_area
        with self.assertRaises(ConfigurationError) as err:
            self.job.validate_locationtypes()
        self.assertEqual(
            str(err.exception),
            "Area LocationType does not allow Devices. Add the Device ContentType or pick another Location Override.",
        )

    def test_override_with_device_content_type(self):
        """An override whose LocationType allows Devices doesn't raise an error."""
        self.job.validate_locationtypes()

    def test_override_skips_location_type_hierarchy_checks(self):
        """With an override, LocationTypes that aren't related don't raise an error."""
        self.job.area_loctype = LocationType.objects.create(name="Region", nestable=False)
        self.job.building_loctype = LocationType.objects.create(name="Site")
        self.job.validate_locationtypes()

    def test_override_without_location_types(self):
        """With an override, the Area, Building, and Floor LocationTypes can be left empty."""
        self.job.area_loctype = None
        self.job.building_loctype = None
        self.job.floor_loctype = None
        self.job.validate_locationtypes()

    def test_no_override_requires_location_types(self):
        """Without an override, a missing LocationType raises an error that lists it."""
        self.job.location_override = None
        self.job.building_loctype = None
        self.job.floor_loctype = None
        with self.assertRaises(ConfigurationError) as err:
            self.job.validate_locationtypes()
        self.assertEqual(
            str(err.exception),
            "Select a LocationType for each of: Building, Floor. They are required unless a Location Override is set.",
        )

    def test_no_override(self):
        """Validation doesn't raise an error when no override is set."""
        self.job.location_override = None
        self.job.validate_locationtypes()
