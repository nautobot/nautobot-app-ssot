"""Unit tests for the Nautobot DiffSync adapter."""

from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from nautobot.apps.testing import TestCase
from nautobot.dcim.models import (
    Device,
    DeviceType,
    Interface,
    Location,
    LocationType,
    Manufacturer,
    Platform,
    SoftwareVersion,
)
from nautobot.extras.management import populate_status_choices
from nautobot.extras.models import JobResult, Note, Role, Status
from nautobot.ipam.models import IPAddress, IPAddressToInterface, Namespace, Prefix

from nautobot_ssot.integrations.meraki.diffsync.adapters.nautobot import NautobotAdapter
from nautobot_ssot.integrations.meraki.jobs import MerakiDataSource

User = get_user_model()


class NautobotDiffSyncTestCase(TestCase):
    """Test the NautobotAdapter class."""

    databases = ("default", "job_logs")

    @classmethod
    def setUpTestData(cls):  # pylint: disable=too-many-locals disable=too-many-statements
        """Per-test-case data setup."""
        super().setUpTestData()
        populate_status_choices()
        cls.status_active = Status.objects.get(name="Active")

        cls.region_type = LocationType.objects.get_or_create(name="Region", defaults={"nestable": True})[0]
        global_region = Location.objects.create(
            name="Global Region",
            location_type=cls.region_type,
            status=cls.status_active,
        )
        global_region.validated_save()
        cls.global_region = global_region
        cls.eu_region = Location.objects.create(
            name="EU Region", location_type=cls.region_type, status=cls.status_active
        )
        cls.site_type = LocationType.objects.get_or_create(name="Site")[0]
        cls.site_type.content_types.add(ContentType.objects.get_for_model(Device))
        cls.site_type.content_types.add(ContentType.objects.get_for_model(Prefix))
        site1 = Location.objects.create(
            name="Lab",
            location_type=cls.site_type,
            status=cls.status_active,
            time_zone="America/Chicago",
        )
        site1.validated_save()
        site1.tags.set(["Test"])
        site1.validated_save()
        site_note = Note.objects.create(
            note="Test",
            user=User.objects.first(),
            assigned_object_type=ContentType.objects.get_for_model(Location),
            assigned_object_id=site1.id,
        )
        site_note.validated_save()

        cisco_manu = Manufacturer.objects.get_or_create(name="Cisco Meraki")[0]
        cisco_manu.validated_save()

        meraki_plat = Platform.objects.get_or_create(name="Cisco Meraki")[0]

        mx84 = DeviceType.objects.create(model="MX84", manufacturer=cisco_manu)
        mx84.validated_save()

        core_role = Role.objects.get_or_create(name="CORE")[0]
        core_role.content_types.add(ContentType.objects.get_for_model(Device))

        lab01 = Device.objects.create(
            name="Lab01",
            serial="ABC-123-456",
            status=cls.status_active,
            role=core_role,
            device_type=mx84,
            platform=meraki_plat,
            location=site1,
        )
        lab01.validated_save()
        lab01.custom_field_data["system_of_record"] = "Meraki SSoT"
        lab01.custom_field_data["os_version"] = "10.1.1"
        lab01.validated_save()
        lab01_note = Note.objects.create(
            note="Lab01 Test Note",
            user=User.objects.first(),
            assigned_object_type=ContentType.objects.get_for_model(Device),
            assigned_object_id=lab01.id,
        )
        lab01_note.validated_save()

        lab01_mgmt = Interface.objects.create(
            name="wan1",
            device=lab01,
            description="Primary WAN uplink",
            enabled=True,
            mode="access",
            mgmt_only=True,
            type="1000base-t",
            status=cls.status_active,
        )
        lab01_mgmt.validated_save()
        lab01_mgmt.custom_field_data["system_of_record"] = "Meraki SSoT"
        lab01_mgmt.validated_save()

        test_ns = Namespace.objects.create(name="Test")
        lab_prefix = Prefix.objects.create(
            prefix="10.0.0.0/24", location=site1, namespace=test_ns, status=cls.status_active
        )
        lab01_mgmt_ip = IPAddress.objects.create(address="10.0.0.1/24", parent=lab_prefix, status=cls.status_active)
        lab_prefix.custom_field_data["system_of_record"] = "Meraki SSoT"
        lab_prefix.validated_save()
        lab01_mgmt_ip.custom_field_data["system_of_record"] = "Meraki SSoT"
        lab01_mgmt_ip.validated_save()
        IPAddressToInterface.objects.create(ip_address=lab01_mgmt_ip, interface=lab01_mgmt)

        job = MerakiDataSource()
        job.logger.warning = MagicMock()
        job.parent_location = global_region
        job.location_map = {}
        job.hostname_mapping = []
        job.devicetype_mapping = [("MS", "Switch"), ("MX", "Firewall")]
        job.network_loctype = cls.site_type
        job.tenant = None
        job.device_status = None
        job.job_result = JobResult.objects.create(name=job.class_path, task_name="fake task", worker="default")
        cls.nb_adapter = NautobotAdapter(job=job, sync=None)

    def test_data_loading(self):
        """Test the load() function."""
        self.nb_adapter.load()
        self.assertEqual(
            {f"{site.name}__None" for site in Location.objects.filter(location_type=self.site_type)},
            {site.get_unique_id() for site in self.nb_adapter.get_all("network")},
        )
        self.assertEqual(
            {dev.name for dev in Device.objects.all()},
            {dev.get_unique_id() for dev in self.nb_adapter.get_all("device")},
        )
        self.assertEqual({"wan1__Lab01"}, {port.get_unique_id() for port in self.nb_adapter.get_all("port")})
        self.assertEqual(
            "Primary WAN uplink", self.nb_adapter.get("port", {"name": "wan1", "device": "Lab01"}).description
        )
        self.assertEqual(
            {f"{pf.prefix}__{pf.namespace.name}" for pf in Prefix.objects.all()},
            {pf.get_unique_id() for pf in self.nb_adapter.get_all("prefix")},
        )
        self.assertEqual(
            {f"{ipaddr.host}__None" for ipaddr in IPAddress.objects.all()},
            {ipaddr.get_unique_id() for ipaddr in self.nb_adapter.get_all("ipaddress")},
        )
        self.assertEqual(
            {"10.0.0.1__Lab01__Test__wan1"},
            {map.get_unique_id() for map in self.nb_adapter.get_all("ipassignment")},
        )

    def test_ipassignment_primary_for_synced_device(self):
        """Validate an IP marked primary for the synced device loads as primary."""
        lab01 = Device.objects.get(name="Lab01")
        lab01_mgmt_ip = IPAddress.objects.get(host="10.0.0.1")
        lab01.primary_ip4 = lab01_mgmt_ip
        lab01.validated_save()

        self.nb_adapter.load()

        assignment = self.nb_adapter.get("ipassignment", "10.0.0.1__Lab01__Test__wan1")
        self.assertTrue(assignment.primary)

    def test_ipassignment_primary_for_other_device(self):
        """Validate an IP primary for a different device is not marked primary for the synced device."""
        lab01_mgmt_ip = IPAddress.objects.get(host="10.0.0.1")
        lab01 = Device.objects.get(name="Lab01")

        # Assign the same IP to a second device and make it that device's primary.
        lab02 = Device.objects.create(
            name="Lab02",
            serial="DEF-456-789",
            status=self.status_active,
            role=lab01.role,
            device_type=lab01.device_type,
            platform=lab01.platform,
            location=lab01.location,
        )
        lab02.custom_field_data["system_of_record"] = "Meraki SSoT"
        lab02.validated_save()
        lab02_mgmt = Interface.objects.create(
            name="wan1",
            device=lab02,
            enabled=True,
            mode="access",
            mgmt_only=True,
            type="1000base-t",
            status=self.status_active,
        )
        lab02_mgmt.custom_field_data["system_of_record"] = "Meraki SSoT"
        lab02_mgmt.validated_save()
        IPAddressToInterface.objects.create(ip_address=lab01_mgmt_ip, interface=lab02_mgmt)
        lab02.primary_ip4 = lab01_mgmt_ip
        lab02.validated_save()

        self.nb_adapter.load()

        # The IP is only primary for Lab02, so the Lab01 assignment must not be flagged primary.
        lab01_assignment = self.nb_adapter.get("ipassignment", "10.0.0.1__Lab01__Test__wan1")
        self.assertFalse(lab01_assignment.primary)
        lab02_assignment = self.nb_adapter.get("ipassignment", "10.0.0.1__Lab02__Test__wan1")
        self.assertTrue(lab02_assignment.primary)

    def test_sync_complete_deletes_deferred_osversion(self):
        """Validate a deferred SoftwareVersion is deleted once the Device has moved to the new version."""
        self.nb_adapter.job.debug = False
        lab01 = Device.objects.get(name="Lab01")
        old_version = SoftwareVersion.objects.create(
            version="15.42", platform=lab01.platform, status=self.status_active
        )
        new_version = SoftwareVersion.objects.create(
            version="16.00", platform=lab01.platform, status=self.status_active
        )
        lab01.software_version = old_version
        lab01.validated_save()

        # NautobotDevice.update() repoints the Device during the sync, before sync_complete runs.
        lab01.software_version = new_version
        lab01.validated_save()
        self.nb_adapter.objects_to_delete["osversions"].append(old_version)

        self.nb_adapter.sync_complete(source=MagicMock(), diff=MagicMock())

        self.assertFalse(SoftwareVersion.objects.filter(version="15.42").exists())
        self.assertEqual([], self.nb_adapter.objects_to_delete["osversions"])

    def test_sync_complete_warns_on_still_referenced_osversion(self):
        """Validate a SoftwareVersion still in use logs a warning instead of raising ProtectedError."""
        self.nb_adapter.job.debug = False
        lab01 = Device.objects.get(name="Lab01")
        old_version = SoftwareVersion.objects.create(
            version="15.42", platform=lab01.platform, status=self.status_active
        )
        lab01.software_version = old_version
        lab01.validated_save()
        self.nb_adapter.objects_to_delete["osversions"].append(old_version)

        self.nb_adapter.sync_complete(source=MagicMock(), diff=MagicMock())

        self.nb_adapter.job.logger.warning.assert_called_once_with(f"Deletion failed protected object: {old_version}")
        self.assertTrue(SoftwareVersion.objects.filter(version="15.42").exists())

    def test_sync_complete_deletes_device_before_osversion(self):
        """Validate a Device queued for deletion is removed before its SoftwareVersion, releasing the protected FK."""
        self.nb_adapter.job.debug = False
        lab01 = Device.objects.get(name="Lab01")
        old_version = SoftwareVersion.objects.create(
            version="15.42", platform=lab01.platform, status=self.status_active
        )
        lab01.software_version = old_version
        lab01.validated_save()
        self.nb_adapter.objects_to_delete["devices"].append(lab01)
        self.nb_adapter.objects_to_delete["osversions"].append(old_version)

        self.nb_adapter.sync_complete(source=MagicMock(), diff=MagicMock())

        # Had the SoftwareVersion been processed before the Device, the protected FK would have blocked its deletion.
        self.assertFalse(Device.objects.filter(name="Lab01").exists())
        self.assertFalse(SoftwareVersion.objects.filter(version="15.42").exists())

    def test_sync_existing_device_to_new_model(self):
        """Validate an existing Device can move to a model that has no DeviceType yet (no DeviceType.DoesNotExist).

        Starting point (from setUpTestData): Lab01 is an MX84 owned by the Meraki SSoT, and Nautobot has no MX85
        DeviceType.

        `meraki_side` plays the part of the Meraki adapter without calling the Meraki API: it is a NautobotAdapter
        loaded with Nautobot's current state, then changed to report Lab01 as an MX85 (e.g. after an RMA swap).
        Syncing it to `target` yields exactly one hardware create and one device update. DiffSync only reads data
        from `meraki_side` and runs create/update on `target`, so only the Nautobot side's code is under test.
        """
        # Preconditions: the test only exercises the bug if Lab01 really changes model to one with no DeviceType yet.
        self.assertEqual("MX84", Device.objects.get(name="Lab01").device_type.model)
        self.assertFalse(DeviceType.objects.filter(model="MX85").exists())

        self.nb_adapter.job.debug = False
        target = NautobotAdapter(job=self.nb_adapter.job, sync=None)
        target.load()
        meraki_side = NautobotAdapter(job=self.nb_adapter.job, sync=None)
        meraki_side.load()
        meraki_side.add(meraki_side.hardware(model="MX85"))
        meraki_side.get(meraki_side.device, "Lab01").model = "MX85"

        meraki_side.sync_to(target)

        self.assertEqual("MX85", Device.objects.get(name="Lab01").device_type.model)
        self.assertTrue(DeviceType.objects.filter(model="MX85", manufacturer__name="Cisco Meraki").exists())

    def test_load_region_map_parent_location_only(self):
        """Validate region_map contains only the default Parent Location when Location Mapping is undefined."""
        self.nb_adapter.job.network_loctype.parent = self.region_type
        self.nb_adapter.job.parent_location = self.global_region
        self.nb_adapter.job.location_map = {}
        self.nb_adapter.load_region_map()
        self.assertEqual({"Global Region": self.global_region.id}, self.nb_adapter.region_map)

    def test_load_region_map_location_map_only(self):
        """Validate region_map is built from Location Mapping when Parent Location is undefined."""
        self.nb_adapter.job.network_loctype.parent = self.region_type
        self.nb_adapter.job.parent_location = None
        self.nb_adapter.job.location_map = {"Lab": {"parent": "EU Region"}, "HQ": {"name": "New York"}}
        self.nb_adapter.load_region_map()
        self.assertEqual({"EU Region": self.eu_region.id}, self.nb_adapter.region_map)

    def test_load_region_map_parent_location_and_location_map(self):
        """Validate region_map includes both the default Parent Location and Location Mapping parents."""
        self.nb_adapter.job.network_loctype.parent = self.region_type
        self.nb_adapter.job.parent_location = self.global_region
        self.nb_adapter.job.location_map = {"Lab": {"parent": "EU Region"}}
        self.nb_adapter.load_region_map()
        self.assertEqual(
            {"Global Region": self.global_region.id, "EU Region": self.eu_region.id}, self.nb_adapter.region_map
        )

    def test_load_region_map_missing_mapped_parent(self):
        """Validate a missing parent Location in Location Mapping is logged and excluded from region_map."""
        self.nb_adapter.job.network_loctype.parent = self.region_type
        self.nb_adapter.job.parent_location = self.global_region
        self.nb_adapter.job.location_map = {"Lab": {"parent": "Missing Region"}}
        with patch.object(self.nb_adapter.job.logger, "error") as mock_error:
            self.nb_adapter.load_region_map()
        mock_error.assert_called_once()
        self.assertEqual({"Global Region": self.global_region.id}, self.nb_adapter.region_map)

    def test_load_region_map_ambiguous_mapped_parent(self):
        """Validate a parent Location in Location Mapping that matches multiple Locations is logged and excluded."""
        self.nb_adapter.job.network_loctype.parent = self.region_type
        self.nb_adapter.job.parent_location = self.global_region
        self.nb_adapter.job.location_map = {"Lab": {"parent": "EU Region"}}
        with (
            patch.object(Location.objects, "get", side_effect=Location.MultipleObjectsReturned),
            patch.object(self.nb_adapter.job.logger, "error") as mock_error,
        ):
            self.nb_adapter.load_region_map()
        mock_error.assert_called_once()
        self.assertIn("Multiple Locations named EU Region", mock_error.call_args.args[0])
        self.assertEqual({"Global Region": self.global_region.id}, self.nb_adapter.region_map)
