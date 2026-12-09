"""Unit tests for the Nautobot DiffSync adapter class."""

from unittest.mock import MagicMock

from diffsync.enum import DiffSyncModelFlags
from django.contrib.contenttypes.models import ContentType
from django.test import override_settings
from nautobot.apps.testing import TestCase
from nautobot.dcim.models import Device, DeviceType, Interface, Location, LocationType, Manufacturer, Platform
from nautobot.extras.models import CustomField, JobResult, Role, Status
from nautobot.ipam.models import IPAddress as OrmIPAddress
from nautobot.ipam.models import IPAddressToInterface
from nautobot.ipam.models import Namespace as OrmNamespace
from nautobot.ipam.models import Prefix as OrmPrefix

from nautobot_ssot.integrations.aristacv.diffsync.adapters.cloudvision import CloudvisionAdapter
from nautobot_ssot.integrations.aristacv.diffsync.adapters.nautobot import NautobotAdapter
from nautobot_ssot.integrations.aristacv.jobs import CloudVisionDataSource
from nautobot_ssot.utils.name_filter import NameFilter


class NautobotAdapterTestCase(TestCase):
    """Test the NautobotAdapter class."""

    job_class = CloudVisionDataSource
    databases = (
        "default",
        "job_logs",
    )

    @classmethod
    def setUpTestData(cls):
        """Create Nautobot objects to test with."""
        status_active, _ = Status.objects.get_or_create(name="Active")
        arista_manu, _ = Manufacturer.objects.get_or_create(name="Arista")

        loc_type = LocationType.objects.get_or_create(name="Site")[0]
        hq_site, _ = Location.objects.get_or_create(name="HQ", status=status_active, location_type=loc_type)

        csr_devicetype, _ = DeviceType.objects.get_or_create(model="CSR1000v", manufacturer=arista_manu)
        rtr_devicerole, _ = Role.objects.get_or_create(name="Router")

        Device.objects.get_or_create(
            name="ams01-rtr-01",
            device_type=csr_devicetype,
            status=status_active,
            role=rtr_devicerole,
            location=hq_site,
        )
        Device.objects.get_or_create(
            name="ams01-rtr-02",
            device_type=csr_devicetype,
            status=status_active,
            role=rtr_devicerole,
            location=hq_site,
        )

        cls.job = cls.job_class()
        cls.job.job_result = JobResult.objects.create(name=cls.job.class_path, task_name="fake task", worker="default")
        cls.nb_adapter = NautobotAdapter(job=cls.job)

    def test_load_devices(self):
        """Test the load_devices() function."""
        self.nb_adapter.load_devices()
        self.assertEqual(
            {dev.name for dev in Device.objects.filter(device_type__manufacturer__name="Arista")},
            {dev.get_unique_id() for dev in self.nb_adapter.get_all("device")},
        )

    @override_settings(
        PLUGINS_CONFIG={
            "nautobot_ssot": {
                "aristacv_cvaas_url": "https://www.arista.io",
                "aristacv_cvp_user": "admin",
            },
        },
    )
    def test_load_namespaces(self):
        """Test load_namespaces() loads namespaces and sets SKIP_UNMATCHED_DST when delete_namespaces_on_sync is False."""
        ns, _ = OrmNamespace.objects.get_or_create(name="TestNS")
        self.nb_adapter.load_namespaces()
        loaded = self.nb_adapter.get_all("namespace")
        self.assertIn(ns.name, {n.get_unique_id() for n in loaded})
        for model in loaded:
            self.assertEqual(model.model_flags, DiffSyncModelFlags.SKIP_UNMATCHED_DST)

    @override_settings(
        PLUGINS_CONFIG={
            "nautobot_ssot": {
                "aristacv_cvaas_url": "https://www.arista.io",
                "aristacv_cvp_user": "admin",
                "aristacv_delete_namespaces_on_sync": True,
            },
        },
    )
    def test_load_namespaces_delete_on_sync(self):
        """Test load_namespaces() does not set SKIP_UNMATCHED_DST when delete_namespaces_on_sync is True."""
        ns, _ = OrmNamespace.objects.get_or_create(name="TestNSDelete")
        self.job.app_config = self.job.app_config._replace(delete_namespaces_on_sync=True)
        self.nb_adapter.load_namespaces()
        loaded = self.nb_adapter.get_all("namespace")
        self.assertIn(ns.name, {n.get_unique_id() for n in loaded})
        for model in loaded:
            self.assertNotEqual(model.model_flags, DiffSyncModelFlags.SKIP_UNMATCHED_DST)

    @override_settings(
        PLUGINS_CONFIG={
            "nautobot_ssot": {
                "aristacv_cvaas_url": "https://www.arista.io",
                "aristacv_cvp_user": "admin",
            },
        },
    )
    def test_load_prefixes(self):
        """Test load_prefixes() loads prefixes and sets SKIP_UNMATCHED_DST when delete_prefixes_on_sync is False."""
        ns, _ = OrmNamespace.objects.get_or_create(name="PrefixNS")
        status_active = Status.objects.get(name="Active")
        pf = OrmPrefix.objects.create(prefix="10.1.0.0/24", namespace=ns, status=status_active)
        self.nb_adapter.load_prefixes()
        loaded = self.nb_adapter.get_all("prefix")
        expected_id = f"{pf.prefix}__{pf.namespace.name}"
        self.assertIn(expected_id, {p.get_unique_id() for p in loaded})
        for model in loaded:
            self.assertEqual(model.model_flags, DiffSyncModelFlags.SKIP_UNMATCHED_DST)

    @override_settings(
        PLUGINS_CONFIG={
            "nautobot_ssot": {
                "aristacv_cvaas_url": "https://www.arista.io",
                "aristacv_cvp_user": "admin",
                "aristacv_delete_prefixes_on_sync": True,
            },
        },
    )
    def test_load_prefixes_delete_on_sync(self):
        """Test load_prefixes() does not set SKIP_UNMATCHED_DST when delete_prefixes_on_sync is True."""
        ns, _ = OrmNamespace.objects.get_or_create(name="PrefixNSDelete")
        status_active = Status.objects.get(name="Active")
        OrmPrefix.objects.create(prefix="10.2.0.0/24", namespace=ns, status=status_active)
        self.job.app_config = self.job.app_config._replace(delete_prefixes_on_sync=True)
        self.nb_adapter.load_prefixes()
        loaded = self.nb_adapter.get_all("prefix")
        expected_id = "10.2.0.0/24__PrefixNSDelete"
        our_prefix = next(p for p in loaded if p.get_unique_id() == expected_id)
        self.assertNotEqual(our_prefix.model_flags, DiffSyncModelFlags.SKIP_UNMATCHED_DST)

    @override_settings(
        PLUGINS_CONFIG={
            "nautobot_ssot": {
                "aristacv_cvaas_url": "https://www.arista.io",
                "aristacv_cvp_user": "admin",
            },
        },
    )
    def test_load_ip_addresses(self):
        """Test load_ip_addresses() loads IPs not attached to Arista devices and sets SKIP_UNMATCHED_DST when delete_ipaddresses_on_sync is False."""
        ns, _ = OrmNamespace.objects.get_or_create(name="IPNS")
        status_active = Status.objects.get(name="Active")
        OrmPrefix.objects.create(prefix="10.4.0.0/24", namespace=ns, status=status_active)
        ipaddr = OrmIPAddress.objects.create(address="10.4.0.1/24", namespace=ns, status=status_active)
        self.nb_adapter.load_ip_addresses()
        loaded = self.nb_adapter.get_all("ipaddr")
        expected_id = f"{ipaddr.address}__10.4.0.0/24__{ns.name}"
        self.assertIn(expected_id, {ip.get_unique_id() for ip in loaded})
        for model in loaded:
            self.assertEqual(model.model_flags, DiffSyncModelFlags.SKIP_UNMATCHED_DST)

    @override_settings(
        PLUGINS_CONFIG={
            "nautobot_ssot": {
                "aristacv_cvaas_url": "https://www.arista.io",
                "aristacv_cvp_user": "admin",
                "aristacv_delete_ipaddresses_on_sync": True,
            },
        },
    )
    def test_load_ip_addresses_delete_on_sync(self):
        """Test load_ip_addresses() does not set SKIP_UNMATCHED_DST when delete_ipaddresses_on_sync is True."""
        ns, _ = OrmNamespace.objects.get_or_create(name="IPNSDelete")
        status_active = Status.objects.get(name="Active")
        OrmPrefix.objects.create(prefix="10.5.0.0/24", namespace=ns, status=status_active)
        OrmIPAddress.objects.create(address="10.5.0.1/24", namespace=ns, status=status_active)
        self.job.app_config = self.job.app_config._replace(delete_ipaddresses_on_sync=True)
        self.nb_adapter.load_ip_addresses()
        loaded = self.nb_adapter.get_all("ipaddr")
        expected_id = f"10.5.0.1/24__10.5.0.0/24__{ns.name}"
        our_ip = next(ip for ip in loaded if ip.get_unique_id() == expected_id)
        self.assertNotEqual(our_ip.model_flags, DiffSyncModelFlags.SKIP_UNMATCHED_DST)

    @override_settings(
        PLUGINS_CONFIG={
            "nautobot_ssot": {
                "aristacv_cvaas_url": "https://www.arista.io",
                "aristacv_cvp_user": "admin",
            },
        },
    )
    def test_load_includes_namespaces_and_prefixes(self):
        """Test load() populates namespaces, prefixes, and IP addresses."""
        OrmNamespace.objects.get_or_create(name="LoadTestNS")
        ns, _ = OrmNamespace.objects.get_or_create(name="LoadTestPrefixNS")
        status_active = Status.objects.get(name="Active")
        OrmPrefix.objects.create(prefix="10.3.0.0/24", namespace=ns, status=status_active)
        OrmIPAddress.objects.create(address="10.3.0.1/24", namespace=ns, status=status_active)
        self.nb_adapter.load()
        self.assertGreater(len(self.nb_adapter.get_all("namespace")), 0)
        self.assertGreater(len(self.nb_adapter.get_all("prefix")), 0)
        self.assertGreater(len(self.nb_adapter.get_all("ipaddr")), 0)


class NautobotAdapterDeviceFilterTestCase(TestCase):
    """Test that the device filter limits what the NautobotAdapter loads and deletes."""

    databases = ("default", "job_logs")

    @classmethod
    def setUpTestData(cls):
        """Create two leaf devices and a spine device, each with an interface, plus some IP addresses."""
        cls.status = Status.objects.get_or_create(name="Active")[0]
        manufacturer = Manufacturer.objects.get_or_create(name="Arista")[0]
        cls.device_type = DeviceType.objects.get_or_create(model="DCS-7050SX3", manufacturer=manufacturer)[0]
        cls.role = Role.objects.get_or_create(name="Switch")[0]
        location_type = LocationType.objects.get_or_create(name="Site")[0]
        cls.location = Location.objects.get_or_create(name="DC1", status=cls.status, location_type=location_type)[0]
        device_ct = ContentType.objects.get_for_model(Device)
        cls.status.content_types.add(device_ct)
        cls.role.content_types.add(device_ct)
        location_type.content_types.add(device_ct)
        cls.platform = Platform.objects.get_or_create(name="arista.eos.eos")[0]
        custom_field = CustomField.objects.get_or_create(key="arista_bgp", defaults={"label": "bgp", "type": "text"})[0]
        custom_field.content_types.add(device_ct)
        for name in ("leaf1", "leaf2", "spine1"):
            device = cls._create_device(name)
            Interface.objects.create(device=device, name="Ethernet1", status=cls.status, type="1000base-t")

        cls.namespace = OrmNamespace.objects.get(name="Global")
        OrmPrefix.objects.create(prefix="10.20.0.0/24", namespace=cls.namespace, status=cls.status)
        cls.leaf_ip = cls._create_ip("10.20.0.1/24", "leaf1")
        cls.spine_ip = cls._create_ip("10.20.0.2/24", "spine1")
        cls.shared_ip = cls._create_ip("10.20.0.3/24", "leaf2", "spine1")
        cls.unassigned_ip = cls._create_ip("10.20.0.4/24")

    @classmethod
    def _create_device(cls, name):
        """Create an Arista device."""
        return Device.objects.create(
            name=name,
            device_type=cls.device_type,
            role=cls.role,
            location=cls.location,
            status=cls.status,
            platform=cls.platform,
            _custom_field_data={"arista_bgp": "enabled"},
        )

    @classmethod
    def _create_ip(cls, address, *device_names):
        """Create an IP address and assign it to Ethernet1 on each named device."""
        ipaddr = OrmIPAddress.objects.create(address=address, namespace=cls.namespace, status=cls.status)
        for name in device_names:
            IPAddressToInterface.objects.create(
                ip_address=ipaddr, interface=Interface.objects.get(device__name=name, name="Ethernet1")
            )
        return ipaddr

    def setUp(self):
        """Set up a job that deletes everything missing from CloudVision."""
        self.job = CloudVisionDataSource()
        self.job.job_result = JobResult.objects.create(
            name=self.job.class_path, task_name="fake task", worker="default"
        )
        self.job.debug = False
        self.job.app_config = self.job.app_config._replace(
            create_controller=False,
            delete_devices_on_sync=True,
            delete_ipaddresses_on_sync=True,
            delete_namespaces_on_sync=True,
            delete_prefixes_on_sync=True,
        )

    def _load(self, device_filter=None):
        """Return a loaded NautobotAdapter."""
        adapter = NautobotAdapter(job=self.job, device_filter=device_filter)
        adapter.load()
        return adapter

    def _skips_deletion(self, adapter, model_name, unique_id):
        """Return True if the loaded object is flagged to be left alone when missing from CloudVision."""
        return adapter.get(model_name, unique_id).model_flags == DiffSyncModelFlags.SKIP_UNMATCHED_DST

    def test_filtered_load_only_includes_matching_devices(self):
        adapter = self._load(NameFilter(include="^leaf"))
        self.assertEqual({dev.name for dev in adapter.get_all("device")}, {"leaf1", "leaf2"})
        self.assertEqual({port.device for port in adapter.get_all("port")}, {"leaf1", "leaf2"})
        self.assertEqual(
            {(assignment.address, assignment.device) for assignment in adapter.get_all("ipassignment")},
            {("10.20.0.1/24", "leaf1"), ("10.20.0.3/24", "leaf2")},
        )
        self.assertTrue(adapter.get_all("cf"))
        self.assertEqual({cf.device_name for cf in adapter.get_all("cf")}, {"leaf1", "leaf2"})

    def test_filtered_load_only_deletes_ips_owned_by_matching_devices(self):
        adapter = self._load(NameFilter(exclude="^spine"))
        self.assertFalse(self._skips_deletion(adapter, "ipaddr", "10.20.0.1/24__10.20.0.0/24__Global"))
        for address in ("10.20.0.2/24", "10.20.0.3/24", "10.20.0.4/24"):
            self.assertTrue(self._skips_deletion(adapter, "ipaddr", f"{address}__10.20.0.0/24__Global"))

    def test_filtered_load_never_deletes_namespaces_or_prefixes(self):
        adapter = self._load(NameFilter(include="^leaf"))
        self.assertTrue(self._skips_deletion(adapter, "namespace", "Global"))
        self.assertTrue(self._skips_deletion(adapter, "prefix", "10.20.0.0/24__Global"))

    def test_unfiltered_load_is_unchanged(self):
        adapter = self._load()
        self.assertEqual({dev.name for dev in adapter.get_all("device")}, {"leaf1", "leaf2", "spine1"})
        self.assertEqual({port.device for port in adapter.get_all("port")}, {"leaf1", "leaf2", "spine1"})
        self.assertEqual(len(adapter.get_all("ipassignment")), 4)
        for address in ("10.20.0.1/24", "10.20.0.2/24", "10.20.0.3/24", "10.20.0.4/24"):
            self.assertFalse(self._skips_deletion(adapter, "ipaddr", f"{address}__10.20.0.0/24__Global"))
        self.assertFalse(self._skips_deletion(adapter, "namespace", "Global"))
        self.assertFalse(self._skips_deletion(adapter, "prefix", "10.20.0.0/24__Global"))

    def test_filter_keeps_cloudvision_controller(self):
        self._create_device("CloudVision")
        self.assertNotIn("CloudVision", {dev.name for dev in self._load(NameFilter(include="^leaf")).get_all("device")})
        self.job.app_config = self.job.app_config._replace(create_controller=True)
        self.assertIn("CloudVision", {dev.name for dev in self._load(NameFilter(include="^leaf")).get_all("device")})

    def _sync_leaf_only_cloudvision(self, device_filter=None):
        """Sync from a CloudVision adapter that only has leaf1, with a changed serial so the sync has work to do."""
        self.job.app_config = self.job.app_config._replace(
            delete_namespaces_on_sync=False, delete_prefixes_on_sync=False
        )
        cloudvision = CloudvisionAdapter(job=self.job, conn=MagicMock(), device_filter=device_filter)
        cloudvision.add(
            cloudvision.device(name="leaf1", device_model="DCS-7050SX3", serial="NEW123", status="Active", uuid=None)
        )
        self._load(device_filter).sync_from(cloudvision)

    def test_filtered_sync_does_not_delete_devices_outside_filter(self):
        self._sync_leaf_only_cloudvision(NameFilter(include="^leaf1$"))
        self.assertEqual(Device.objects.get(name="leaf1").serial, "NEW123")
        self.assertTrue(Device.objects.filter(name="leaf2").exists())
        self.assertTrue(Device.objects.filter(name="spine1").exists())
        self.assertTrue(Interface.objects.filter(device__name="spine1").exists())
        self.assertEqual(
            OrmIPAddress.objects.filter(id__in=[self.spine_ip.id, self.shared_ip.id, self.unassigned_ip.id]).count(), 3
        )
        self.assertFalse(OrmIPAddress.objects.filter(id=self.leaf_ip.id).exists())

    def test_unfiltered_sync_deletes_devices_missing_from_cloudvision(self):
        self._sync_leaf_only_cloudvision()
        arista_devices = Device.objects.filter(device_type__manufacturer__name="Arista")
        self.assertEqual(set(arista_devices.values_list("name", flat=True)), {"leaf1"})
