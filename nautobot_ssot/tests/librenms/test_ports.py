"""Tests for syncing LibreNMS ports to Nautobot Interfaces."""

from unittest.mock import MagicMock, patch

from diffsync.enum import DiffSyncModelFlags
from django.apps import apps
from django.contrib.contenttypes.models import ContentType
from nautobot.apps.testing import TestCase
from nautobot.dcim.models import Device, DeviceType, Interface, Location, LocationType, Manufacturer, Platform
from nautobot.extras.models import CustomField, Role, Status

from nautobot_ssot.exceptions import RequestConnectError
from nautobot_ssot.integrations.librenms.diffsync.adapters.librenms import LibrenmsAdapter
from nautobot_ssot.integrations.librenms.diffsync.adapters.nautobot import NautobotAdapter
from nautobot_ssot.integrations.librenms.diffsync.models.librenms import LibrenmsDevice
from nautobot_ssot.integrations.librenms.diffsync.models.nautobot import NautobotDevice, NautobotPort
from nautobot_ssot.integrations.librenms.jobs import LibrenmsDataSource
from nautobot_ssot.integrations.librenms.signals import nautobot_database_ready_callback
from nautobot_ssot.integrations.librenms.utils.librenms import LibreNMSApi
from nautobot_ssot.integrations.librenms.utils.ports import (
    INTERFACE_MODE_FULL,
    INTERFACE_MODE_PORT_ID,
    PORT_COLUMNS,
    librenms_interface_type,
    librenms_port_attributes,
    normalize_mac_address,
    normalize_mtu,
)

PORTS = [
    {
        "port_id": 11,
        "device_id": 1,
        "ifName": "ether1",
        "ifDescr": "ether1 port",
        "ifAlias": "uplink",
        "ifType": "ethernetCsmacd",
        "ifMtu": 1500,
        "ifPhysAddress": "48a98a3453eb",
        "ifAdminStatus": "up",
        "deleted": 0,
    },
    {
        "port_id": 12,
        "device_id": 1,
        "ifName": "bond1",
        "ifDescr": "bond1 port",
        "ifAlias": "",
        "ifType": "ieee8023adLag",
        "ifMtu": 9000,
        "ifPhysAddress": "",
        "ifAdminStatus": "down",
        "deleted": 0,
    },
    {"port_id": 13, "device_id": 1, "ifName": "removed", "deleted": 1},
    {"port_id": 14, "device_id": 1, "ifName": None, "deleted": 0},
    {"port_id": 15, "device_id": 99, "ifName": "ether1", "deleted": 0},
]


def make_job(debug=False):
    """Return a job stand-in with a mocked logger."""
    job = MagicMock(debug=debug, sync_locations=False, source_adapter=None)
    return job


def ports_api(ports=None):
    """Return a mocked LibreNMS API that serves the given ports."""
    api = MagicMock()
    api.get_librenms_ports.return_value = {"status": "ok", "ports": PORTS if ports is None else ports}
    return api


class InterfaceTestData(TestCase):
    """Create a Device with an Interface for each case the sync has to handle."""

    databases = ("default", "job_logs")

    @classmethod
    def setUpTestData(cls):
        status, _ = Status.objects.get_or_create(name="Active")
        for model in (Device, Interface, Location):
            status.content_types.add(ContentType.objects.get_for_model(model))
        location_type, _ = LocationType.objects.get_or_create(name="Site")
        location_type.content_types.add(ContentType.objects.get_for_model(Device))
        location = Location.objects.create(name="GYM", location_type=location_type, status=status)
        manufacturer, _ = Manufacturer.objects.get_or_create(name="Mikrotik")
        role, _ = Role.objects.get_or_create(name="network")
        role.content_types.add(ContentType.objects.get_for_model(Device))
        cls.device = Device.objects.create(
            name="rtr1",
            device_type=DeviceType.objects.create(model="RB4011", manufacturer=manufacturer),
            platform=Platform.objects.create(name="routeros", manufacturer=manufacturer),
            role=role,
            location=location,
            status=status,
        )
        cls.device.custom_field_data.update({"librenms_device_id": 1, "system_of_record": "LibreNMS"})
        cls.device.save()
        cls.ether1 = Interface.objects.create(device=cls.device, name="ether1", type="1000base-t", status=status)
        cls.stale = Interface.objects.create(device=cls.device, name="stale", type="virtual", status=status)
        cls.stale.custom_field_data.update({"system_of_record": "LibreNMS", "librenms_port_id": 50})
        cls.stale.save()
        cls.manual = Interface.objects.create(device=cls.device, name="manual", type="virtual", status=status)

    def load_adapters(self, interface_mode, ports=None):
        """Load Nautobot as the target, and a LibreNMS source holding the same Device and the given ports."""
        job = make_job()
        target = NautobotAdapter(job=job, sync=None, interface_mode=interface_mode)
        target.load()
        source = LibrenmsAdapter(job=job, sync=None, librenms_api=ports_api(ports), interface_mode=interface_mode)
        nautobot_device = target.get("device", "rtr1")
        source.add(source.device(**nautobot_device.get_identifiers(), **nautobot_device.get_attrs()))
        source.load_ports()
        job.source_adapter = source
        return source, target


class TestPortIdSync(InterfaceTestData):
    """With interface sync off, only the LibreNMS Port ID changes."""

    def test_only_the_port_id_is_set_on_matching_interfaces(self):
        source, target = self.load_adapters(INTERFACE_MODE_PORT_ID)
        source.sync_to(target)

        self.ether1.refresh_from_db()
        self.assertEqual(self.ether1.cf["librenms_port_id"], 11)
        self.assertIsNone(self.ether1.mtu)
        self.assertEqual(self.ether1.description, "")
        self.assertEqual(self.ether1.type, "1000base-t")

    def test_no_interfaces_are_created_or_deleted(self):
        source, target = self.load_adapters(INTERFACE_MODE_PORT_ID)
        source.sync_to(target)

        self.assertEqual(
            set(self.device.interfaces.values_list("name", flat=True)),
            {"ether1", "stale", "manual"},
        )

    def test_only_the_port_id_is_loaded(self):
        source, target = self.load_adapters(INTERFACE_MODE_PORT_ID)

        for adapter in (source, target):
            port = adapter.get("port", {"device": "rtr1", "name": "ether1"})
            self.assertEqual(
                port.get_attrs(),
                {"port_id": port.port_id, "enabled": None, "mtu": None, "description": None, "mac_address": None},
            )
        self.assertTrue(
            source.get("port", {"device": "rtr1", "name": "bond1"}).model_flags & DiffSyncModelFlags.SKIP_UNMATCHED_SRC
        )
        self.assertTrue(
            target.get("port", {"device": "rtr1", "name": "stale"}).model_flags & DiffSyncModelFlags.SKIP_UNMATCHED_DST
        )


class TestFullInterfaceSync(InterfaceTestData):
    """With interface sync on, Interfaces are created, updated and deleted."""

    def test_matching_interface_is_updated(self):
        source, target = self.load_adapters(INTERFACE_MODE_FULL)
        source.sync_to(target)

        self.ether1.refresh_from_db()
        self.assertEqual(self.ether1.cf["librenms_port_id"], 11)
        self.assertEqual(self.ether1.mtu, 1500)
        self.assertEqual(self.ether1.description, "uplink")
        self.assertEqual(str(self.ether1.mac_address), "48:A9:8A:34:53:EB")
        self.assertTrue(self.ether1.enabled)
        # The type is only set when the Interface is created.
        self.assertEqual(self.ether1.type, "1000base-t")
        # The Interface wasn't created by the job, so it isn't claimed for LibreNMS.
        self.assertIsNone(self.ether1.cf.get("system_of_record"))

    def test_missing_interface_is_created(self):
        source, target = self.load_adapters(INTERFACE_MODE_FULL)
        source.sync_to(target)

        bond1 = Interface.objects.get(device=self.device, name="bond1")
        self.assertEqual(bond1.type, "lag")
        self.assertFalse(bond1.enabled)
        self.assertEqual(bond1.mtu, 9000)
        self.assertEqual(bond1.cf["librenms_port_id"], 12)
        self.assertEqual(bond1.cf["system_of_record"], "LibreNMS")
        self.assertIsNotNone(bond1.cf["last_synced_from_sor"])

    def test_only_interfaces_created_by_the_job_are_deleted(self):
        source, target = self.load_adapters(INTERFACE_MODE_FULL)
        source.sync_to(target)

        self.assertFalse(Interface.objects.filter(id=self.stale.id).exists())
        self.assertTrue(Interface.objects.filter(id=self.manual.id).exists())

    def test_second_sync_has_no_changes(self):
        source, target = self.load_adapters(INTERFACE_MODE_FULL)
        source.sync_to(target)

        source, target = self.load_adapters(INTERFACE_MODE_FULL)
        summary = source.diff_to(target).summary()

        self.assertEqual((summary["create"], summary["update"], summary["delete"]), (0, 0, 0))


class TestLibrenmsAdapterPorts(TestCase):
    """Test loading ports in the LibreNMS adapter."""

    def make_adapter(self, interface_mode=INTERFACE_MODE_FULL, ports=None, **kwargs):
        """Return a LibreNMS adapter holding Device rtr1 with LibreNMS ID 1."""
        adapter = LibrenmsAdapter(
            job=make_job(), sync=None, librenms_api=ports_api(ports), interface_mode=interface_mode, **kwargs
        )
        adapter.add(
            LibrenmsDevice(
                name="rtr1",
                device_id=1,
                location="GYM",
                status="Active",
                device_type="RB4011",
                manufacturer="Mikrotik",
                system_of_record="LibreNMS",
            )
        )
        return adapter

    def test_ports_are_loaded_under_their_device(self):
        adapter = self.make_adapter()
        adapter.load_ports()

        self.assertEqual(adapter.get("device", "rtr1").interfaces, ["rtr1__ether1", "rtr1__bond1"])
        adapter.lnms_api.get_librenms_ports.assert_called_once_with(columns=PORT_COLUMNS)
        adapter.job.logger.info.assert_called_with("Loaded 2 ports from LibreNMS.")

    def test_full_mode_loads_interface_fields(self):
        adapter = self.make_adapter()
        adapter.load_ports()

        port = adapter.get("port", {"device": "rtr1", "name": "ether1"})
        self.assertEqual(port.port_id, 11)
        self.assertEqual(port.mac_address, "48:A9:8A:34:53:EB")
        self.assertEqual(port.interface_type, "other")
        self.assertFalse(port.model_flags & DiffSyncModelFlags.SKIP_UNMATCHED_SRC)

    def test_interface_name_field_picks_the_port_name(self):
        adapter = self.make_adapter(interface_name_field="ifDescr")
        adapter.load_ports()

        self.assertEqual(adapter.get("device", "rtr1").interfaces, ["rtr1__ether1 port", "rtr1__bond1 port"])

    def test_duplicate_port_names_are_skipped(self):
        adapter = self.make_adapter(ports=[PORTS[0], {**PORTS[0], "port_id": 16}])
        adapter.load_ports()

        self.assertEqual(adapter.get("port", {"device": "rtr1", "name": "ether1"}).port_id, 11)
        adapter.job.logger.warning.assert_called_once_with(
            "LibreNMS has more than one port named ether1 on rtr1. Skipping port 16."
        )

    def test_device_group_asks_each_device_for_its_ports(self):
        adapter = self.make_adapter(device_group="Gear")
        adapter.lnms_api.get_librenms_device_ports.return_value = {"status": "ok", "ports": [{**PORTS[0]}]}
        del adapter.lnms_api.get_librenms_device_ports.return_value["ports"][0]["device_id"]
        adapter.load_ports()

        adapter.lnms_api.get_librenms_ports.assert_not_called()
        adapter.lnms_api.get_librenms_device_ports.assert_called_once_with(1, columns=PORT_COLUMNS)
        self.assertEqual(adapter.get("device", "rtr1").interfaces, ["rtr1__ether1"])

    def test_api_error_leaves_interfaces_alone(self):
        adapter = self.make_adapter()
        adapter.lnms_api.get_librenms_ports.side_effect = RequestConnectError("boom")
        adapter.load_ports()

        self.assertEqual(adapter.get_all("port"), [])
        adapter.job.logger.warning.assert_called_once_with(
            "Unable to load ports from LibreNMS, so Interfaces are left unchanged. boom"
        )

    def test_load_only_loads_ports_when_asked(self):
        for interface_mode, expected in ((None, 0), (INTERFACE_MODE_PORT_ID, 1)):
            adapter = self.make_adapter(interface_mode=interface_mode)
            adapter.lnms_api.get_librenms_devices.return_value = {"count": 0, "devices": []}
            adapter.job.sync_locations = False
            with patch.object(LibrenmsAdapter, "load_ports") as load_ports:
                adapter.load()
            self.assertEqual(load_ports.call_count, expected)


class TestNautobotAdapterPorts(InterfaceTestData):
    """Test loading Interfaces in the Nautobot adapter."""

    def test_interfaces_are_skipped_without_an_interface_mode(self):
        adapter = NautobotAdapter(job=make_job(), sync=None)
        adapter.load()

        self.assertEqual(adapter.get_all("port"), [])

    def test_full_mode_loads_interface_fields(self):
        adapter = NautobotAdapter(job=make_job(debug=True), sync=None, interface_mode=INTERFACE_MODE_FULL)
        adapter.load()

        stale = adapter.get("port", {"device": "rtr1", "name": "stale"})
        self.assertEqual(stale.port_id, 50)
        self.assertEqual(stale.enabled, True)
        self.assertEqual(stale.uuid, self.stale.id)
        self.assertFalse(stale.model_flags & DiffSyncModelFlags.SKIP_UNMATCHED_DST)
        manual = adapter.get("port", {"device": "rtr1", "name": "manual"})
        self.assertTrue(manual.model_flags & DiffSyncModelFlags.SKIP_UNMATCHED_DST)
        adapter.job.logger.debug.assert_any_call("Loading Nautobot Interfaces")


class TestNautobotPort(InterfaceTestData):
    """Test writing Interfaces from the NautobotPort model."""

    def make_adapter(self, debug=True):
        """Return a Nautobot adapter holding Device rtr1."""
        adapter = NautobotAdapter(job=make_job(debug=debug), sync=None, interface_mode=INTERFACE_MODE_FULL)
        adapter.load()
        return adapter

    def test_create_logs_when_the_device_is_unknown(self):
        adapter = self.make_adapter()

        self.assertIsNone(NautobotPort.create(adapter, {"device": "missing", "name": "ether9"}, {"port_id": 9}))
        adapter.job.logger.warning.assert_called_once_with(
            "Skipping Interface ether9: Device missing was not found in Nautobot."
        )

    def test_create_logs_when_the_device_has_no_uuid(self):
        adapter = self.make_adapter()
        adapter.add(
            NautobotDevice(
                name="new",
                location="GYM",
                status="Active",
                device_type="RB4011",
                manufacturer="Mikrotik",
                system_of_record="LibreNMS",
            )
        )

        self.assertIsNone(NautobotPort.create(adapter, {"device": "new", "name": "ether9"}, {"port_id": 9}))

    def test_create_defaults_to_other_without_the_librenms_port(self):
        adapter = self.make_adapter()
        adapter.job.source_adapter = LibrenmsAdapter(job=adapter.job, sync=None, librenms_api=MagicMock())

        port = NautobotPort.create(adapter, {"device": "rtr1", "name": "ether9"}, {"port_id": 9})

        interface = Interface.objects.get(id=port.uuid)
        self.assertEqual(interface.type, "other")
        self.assertTrue(interface.enabled)
        self.assertEqual(interface.cf["librenms_port_id"], 9)

    def test_create_logs_validation_errors(self):
        adapter = self.make_adapter()

        self.assertIsNone(NautobotPort.create(adapter, {"device": "rtr1", "name": "x" * 300}, {"port_id": 9}))
        adapter.job.logger.error.assert_called_once()

    def test_update_logs_validation_errors(self):
        adapter = self.make_adapter()
        port = adapter.get("port", {"device": "rtr1", "name": "ether1"})

        self.assertIsNone(port.update({"mtu": 0}))
        adapter.job.logger.error.assert_called_once()

    def test_update_clears_description_and_mac_address(self):
        Interface.objects.filter(id=self.ether1.id).update(description="old", mac_address="48:A9:8A:34:53:EB")
        port = self.make_adapter(debug=False).get("port", {"device": "rtr1", "name": "ether1"})

        port.update({"description": None, "mac_address": None})

        self.ether1.refresh_from_db()
        self.assertEqual(self.ether1.description, "")
        self.assertFalse(self.ether1.mac_address)

    def test_update_stamps_the_sync_date_on_interfaces_the_job_owns(self):
        port = self.make_adapter().get("port", {"device": "rtr1", "name": "stale"})

        port.update({"port_id": 51, "enabled": False})

        self.stale.refresh_from_db()
        self.assertEqual(self.stale.cf["librenms_port_id"], 51)
        self.assertFalse(self.stale.enabled)
        self.assertIsNotNone(self.stale.cf["last_synced_from_sor"])

    def test_delete_skips_an_interface_that_is_already_gone(self):
        adapter = self.make_adapter()
        port = adapter.get("port", {"device": "rtr1", "name": "stale"})
        self.stale.delete()

        port.delete()

        self.assertFalse(Interface.objects.filter(name="stale").exists())


class TestPortHelpers(TestCase):
    """Test the port value helpers."""

    def test_normalize_mac_address(self):
        self.assertEqual(normalize_mac_address("48a98a3453eb"), "48:A9:8A:34:53:EB")
        self.assertEqual(normalize_mac_address("48:a9:8a:34:53:eb"), "48:A9:8A:34:53:EB")
        self.assertIsNone(normalize_mac_address(""))
        self.assertIsNone(normalize_mac_address("not-a-mac"))

    def test_normalize_mtu(self):
        self.assertEqual(normalize_mtu("1500"), 1500)
        self.assertIsNone(normalize_mtu(0))
        self.assertIsNone(normalize_mtu(65535))
        self.assertIsNone(normalize_mtu(None))

    def test_librenms_interface_type(self):
        self.assertEqual(librenms_interface_type("softwareLoopback"), "virtual")
        self.assertEqual(librenms_interface_type("ethernetCsmacd"), "other")

    def test_long_descriptions_are_cut_to_fit(self):
        self.assertEqual(len(librenms_port_attributes({"ifAlias": "x" * 300})["description"]), 255)

    def test_port_id_custom_field_is_on_interfaces(self):
        nautobot_database_ready_callback(sender=None, apps=apps)

        custom_field = CustomField.objects.get(key="librenms_port_id")
        self.assertIn(ContentType.objects.get_for_model(Interface), custom_field.content_types.all())


class TestLibreNMSApiPorts(TestCase):
    """Test the LibreNMS API calls for ports."""

    def setUp(self):
        self.api = LibreNMSApi(url="https://librenms.example.com", token="token")  # noqa: S106

    def test_get_ports_with_columns(self):
        with patch.object(LibreNMSApi, "api_call") as api_call:
            self.api.get_librenms_ports(columns="port_id,ifName")
            self.api.get_librenms_ports()
        api_call.assert_any_call(path="/api/v0/ports", params={"columns": "port_id,ifName"})
        api_call.assert_any_call(path="/api/v0/ports", params={})

    def test_get_device_ports(self):
        with patch.object(LibreNMSApi, "api_call") as api_call:
            self.api.get_librenms_device_ports(1, columns="ifName")
            self.api.get_librenms_device_ports(1)
        api_call.assert_any_call(path="/api/v0/devices/1/ports", params={"columns": "ifName"})
        api_call.assert_any_call(path="/api/v0/devices/1/ports", params={})


class TestLibrenmsDataSourceInterfaces(TestCase):
    """Test the interface options on the LibreNMS to Nautobot job."""

    def test_interface_mode_follows_the_checkbox(self):
        job = LibrenmsDataSource()
        job.sync_interfaces = False
        self.assertEqual(job.interface_mode, INTERFACE_MODE_PORT_ID)
        job.sync_interfaces = True
        self.assertEqual(job.interface_mode, INTERFACE_MODE_FULL)

    def test_run_stores_the_interface_options(self):
        job = LibrenmsDataSource()
        with patch("nautobot_ssot.integrations.librenms.jobs.DataSource.run"):
            job.run(
                dryrun=True,
                memory_profiling=False,
                debug=False,
                librenms_server=None,
                hostname_field="sysName",
                sync_locations=False,
                location_type=None,
                location_map=None,
                hostname_map=None,
                default_role=None,
                unpermitted_values="None",
                tenant=None,
                sync_interfaces=True,
                interface_name_field="ifDescr",
            )
        self.assertTrue(job.sync_interfaces)
        self.assertEqual(job.interface_name_field, "ifDescr")

    @patch("nautobot_ssot.integrations.librenms.jobs.nautobot.NautobotAdapter")
    def test_load_target_adapter_passes_interface_mode(self, mock_adapter):
        job = LibrenmsDataSource()
        job.tenant = None
        job.sync_interfaces = True

        job.load_target_adapter()

        mock_adapter.assert_called_once_with(job=job, sync=job.sync, tenant=None, interface_mode=INTERFACE_MODE_FULL)
