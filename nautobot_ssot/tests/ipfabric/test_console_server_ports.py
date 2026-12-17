"""Tests for syncing the serial ports IP Fabric reports to Nautobot Console Server Ports."""

from unittest.mock import MagicMock, patch

from django.apps import apps as global_apps
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from nautobot.apps.testing import TestCase
from nautobot.dcim.models import (
    ConsoleServerPort,
    Device,
    DeviceType,
    Location,
    LocationType,
    Manufacturer,
)
from nautobot.extras.management import populate_status_choices
from nautobot.extras.models import CustomField, Role, Status

from nautobot_ssot.integrations.ipfabric.constants import (
    CONSOLE_SERVER_PORT_FLOW_CONTROL_CF_NAME,
    CONSOLE_SERVER_PORT_LABEL_CF_NAME,
    CONSOLE_SERVER_PORT_LOGGING_LEVEL_CF_NAME,
    CONSOLE_SERVER_PORT_PINOUT_CF_NAME,
    SAFE_DELETE_TAG_NAME,
    SYNCED_TAG_NAME,
)
from nautobot_ssot.integrations.ipfabric.diffsync.adapter_nautobot import DELETE_ORDER, NautobotDiffSync
from nautobot_ssot.integrations.ipfabric.diffsync.diffsync_models import ConsoleServerPort as ConsoleServerPortModel
from nautobot_ssot.integrations.ipfabric.signals import nautobot_database_ready_callback
from nautobot_ssot.integrations.ipfabric.sync_scope import REGISTRY, SYNCABLE_OBJECTS
from nautobot_ssot.integrations.ipfabric.utilities import nbutils
from nautobot_ssot.integrations.ipfabric.utilities.utils import job_scoped_cache
from nautobot_ssot.tests.ipfabric.test_ipfabric_adapter import build_adapter, mock_ipfabric_client

CUSTOM_FIELDS = (
    CONSOLE_SERVER_PORT_LABEL_CF_NAME,
    CONSOLE_SERVER_PORT_PINOUT_CF_NAME,
    CONSOLE_SERVER_PORT_FLOW_CONTROL_CF_NAME,
    CONSOLE_SERVER_PORT_LOGGING_LEVEL_CF_NAME,
)


def logged(log_method):
    """Return each message a mocked logger method was called with, formatted as it would be logged."""
    return [
        call.args[0] % call.args[1:] if len(call.args) > 1 else str(call.args[0]) for call in log_method.call_args_list
    ]


def serial_port_row(hostname="nyc-rtr-01", name="port01", **overrides):
    """Return a row of IP Fabric's `tables/serial-ports`."""
    row = {
        "hostname": hostname,
        "name": name,
        "label": "rack-a-switch",
        "pinout": "X2",
        "flowControl": "none",
        "loggingLevel": "disabled",
    }
    row.update(overrides)
    return row


class TestConsoleServerPortScope(TestCase):
    """How the object type is offered on the job form."""

    def test_off_unless_selected(self):
        self.assertFalse(REGISTRY.scope_from_job_kwargs({}).console_server_ports)

    def test_needs_no_other_object_type(self):
        syncable = next(item for item in SYNCABLE_OBJECTS if item.key == "console_server_ports")
        self.assertEqual(tuple(syncable.requires), ())

    def test_ports_are_deleted_before_their_device(self):
        self.assertLess(DELETE_ORDER.index("_consoleserverport"), DELETE_ORDER.index("_device"))


class TestLoadingFromIPFabric(TestCase):
    """What the IP Fabric adapter reports for each serial port."""

    def loaded(self, rows, **scope):
        """Return the adapter loaded over the fixtures, with `rows` as the serial port table."""
        client = mock_ipfabric_client()
        client.technology.serial_ports.all.return_value = rows
        scope.setdefault("sync_console_server_ports", True)
        return build_adapter(client=client, **scope)

    def ports(self, adapter):
        """Return the loaded ports keyed by `(device name, port name)`."""
        return {(port.device_name, port.name): port for port in adapter.get_all("console_server_port")}

    def test_a_reported_port_is_loaded_under_its_device(self):
        adapter = self.loaded([serial_port_row()])

        port = self.ports(adapter)[("nyc-rtr-01", "port01")]
        self.assertEqual(port.label, "rack-a-switch")
        self.assertEqual(port.pinout, "X2")
        self.assertEqual(port.flow_control, "none")
        self.assertEqual(port.logging_level, "disabled")
        device = adapter.get("device", {"name": "nyc-rtr-01"})
        self.assertEqual(device.console_server_ports, [port.get_unique_id()])
        self.assertEqual(adapter.devices_with_console_server_ports, {"nyc-rtr-01"})

    def test_the_table_is_asked_for_only_the_columns_the_sync_reads(self):
        adapter = self.loaded([])

        columns = adapter.client.technology.serial_ports.all.call_args.kwargs["columns"]
        self.assertEqual(set(columns), {"hostname", "name", "label", "pinout", "flowControl", "loggingLevel"})

    def test_a_blank_value_is_read_as_none_and_a_number_as_text(self):
        adapter = self.loaded([serial_port_row(label="", loggingLevel=2, pinout=None)])

        port = self.ports(adapter)[("nyc-rtr-01", "port01")]
        self.assertIsNone(port.label)
        self.assertIsNone(port.pinout)
        self.assertEqual(port.logging_level, "2")

    def test_a_port_on_a_device_this_run_did_not_load_is_skipped(self):
        adapter = self.loaded([serial_port_row(hostname="not-a-device")])

        self.assertEqual(self.ports(adapter), {})
        self.assertEqual(adapter.devices_with_console_server_ports, set())

    def test_a_row_without_a_device_or_a_port_name_is_skipped(self):
        adapter = self.loaded([serial_port_row(hostname=None), serial_port_row(name="")])

        self.assertEqual(self.ports(adapter), {})

    def test_a_duplicate_port_is_reported_and_loaded_once(self):
        logger = MagicMock()
        client = mock_ipfabric_client()
        client.technology.serial_ports.all.return_value = [serial_port_row(), serial_port_row(label="other")]

        adapter = build_adapter(client=client, logger=logger, sync_console_server_ports=True)

        self.assertEqual(len(self.ports(adapter)), 1)
        warnings = logged(logger.warning)
        self.assertTrue(
            any("Duplicate serial port discovered, nyc-rtr-01:port01" in line for line in warnings), warnings
        )

    def test_out_of_scope_the_table_is_not_read(self):
        adapter = self.loaded([serial_port_row()], sync_console_server_ports=False)

        adapter.client.technology.serial_ports.all.assert_not_called()
        self.assertEqual(self.ports(adapter), {})


class _ConsoleServerPortTestCase(TestCase):
    """A Device in Nautobot that IP Fabric reports serial ports on."""

    def setUp(self):
        super().setUp()
        populate_status_choices()
        job_scoped_cache.clear_all()
        self.addCleanup(job_scoped_cache.clear_all)
        nautobot_database_ready_callback(sender=None, apps=global_apps)
        active = Status.objects.get(name="Active")
        device_ct = ContentType.objects.get_for_model(Device)
        role = Role.objects.create(name="csp-role")
        role.content_types.add(device_ct)
        location_type, _ = LocationType.objects.get_or_create(name="csp-site")
        location_type.content_types.add(device_ct)
        location = Location.objects.create(name="csp-site1", location_type=location_type, status=active)
        manufacturer = Manufacturer.objects.create(name="Opengear")
        self.device_type = DeviceType.objects.create(model="CM8100", manufacturer=manufacturer)
        self.device = Device.objects.create(
            name="console-01", status=active, role=role, location=location, device_type=self.device_type
        )

    def adapter(self, safe_delete_mode=False, loaded_devices=("console-01",)):
        """Return a Nautobot adapter covering every object type, loaded for `loaded_devices`."""
        job = MagicMock()
        job.debug = False
        adapter = NautobotDiffSync(
            job=job,
            sync=MagicMock(),
            sync_ipfabric_tagged_only=False,
            location_filter=None,
            safe_delete_mode=safe_delete_mode,
            scope=REGISTRY.scope(syncable.key for syncable in SYNCABLE_OBJECTS),
            devices_with_console_server_ports=set(loaded_devices),
        )
        adapter.load()
        return adapter

    def create(self, adapter, name="port01", **attrs):
        """Run `ConsoleServerPort.create` for a port on this test's Device."""
        reported = {"label": "rack-a-switch", "pinout": "X2", "flow_control": "none", "logging_level": "disabled"}
        reported.update(attrs)
        return ConsoleServerPortModel.create(adapter, ids={"name": name, "device_name": "console-01"}, attrs=reported)

    def warned(self, adapter, fragment):
        """Return whether the adapter's job logged a warning containing `fragment`."""
        return any(fragment in message for message in logged(adapter.job.logger.warning))


class TestTheCustomFields(_ConsoleServerPortTestCase):
    """The custom fields the port's configuration is recorded in."""

    def test_each_is_a_text_field_on_console_server_ports(self):
        content_type = ContentType.objects.get_for_model(ConsoleServerPort)
        for key in CUSTOM_FIELDS:
            with self.subTest(key=key):
                custom_field = CustomField.objects.get(key=key)
                self.assertEqual(custom_field.type, "text")
                self.assertIn(content_type, custom_field.content_types.all())

    def test_a_port_carries_the_system_of_record_fields(self):
        content_type = ContentType.objects.get_for_model(ConsoleServerPort)
        for key in ("system_of_record", "last_synced_from_sor"):
            with self.subTest(key=key):
                self.assertIn(content_type, CustomField.objects.get(key=key).content_types.all())


class TestWritingConsoleServerPorts(_ConsoleServerPortTestCase):
    """What reaches Nautobot when the sync creates, updates or deletes a port."""

    def test_a_new_port_is_created_with_what_ip_fabric_reports(self):
        self.assertIsNotNone(self.create(self.adapter()))

        port = ConsoleServerPort.objects.get(device=self.device, name="port01")
        self.assertEqual(port.cf[CONSOLE_SERVER_PORT_LABEL_CF_NAME], "rack-a-switch")
        self.assertEqual(port.cf[CONSOLE_SERVER_PORT_PINOUT_CF_NAME], "X2")
        self.assertEqual(port.cf[CONSOLE_SERVER_PORT_FLOW_CONTROL_CF_NAME], "none")
        self.assertEqual(port.cf[CONSOLE_SERVER_PORT_LOGGING_LEVEL_CF_NAME], "disabled")
        self.assertEqual(port.cf["system_of_record"], "IPFabric")
        self.assertTrue(port.tags.filter(name=SYNCED_TAG_NAME).exists())
        self.assertEqual(port.label, "")

    def test_a_port_nautobot_holds_is_adopted_rather_than_duplicated(self):
        """Such as one created from the Device Type, which shares the name Nautobot makes unique."""
        ConsoleServerPort.objects.create(device=self.device, name="port01", label="typed by hand")

        self.create(self.adapter())

        port = ConsoleServerPort.objects.get(device=self.device, name="port01")
        self.assertEqual(ConsoleServerPort.objects.filter(device=self.device).count(), 1)
        self.assertEqual(port.label, "typed by hand")
        self.assertEqual(port.cf[CONSOLE_SERVER_PORT_LABEL_CF_NAME], "rack-a-switch")
        self.assertTrue(port.tags.filter(name=SYNCED_TAG_NAME).exists())

    def test_an_update_sets_only_what_changed(self):
        self.create(self.adapter())
        adapter = self.adapter()
        model = adapter.get("console_server_port", {"name": "port01", "device_name": "console-01"})

        self.assertIsNotNone(model.update({"pinout": "X1"}))

        port = ConsoleServerPort.objects.get(device=self.device, name="port01")
        self.assertEqual(port.cf[CONSOLE_SERVER_PORT_PINOUT_CF_NAME], "X1")
        self.assertEqual(port.cf[CONSOLE_SERVER_PORT_LABEL_CF_NAME], "rack-a-switch")

    def test_a_delete_removes_the_port_once_the_sync_completes(self):
        self.create(self.adapter())
        adapter = self.adapter()
        model = adapter.get("console_server_port", {"name": "port01", "device_name": "console-01"})

        self.assertIsNotNone(model.delete())
        adapter.sync_complete(MagicMock(), MagicMock())

        self.assertFalse(ConsoleServerPort.objects.filter(device=self.device).exists())

    def test_safe_delete_mode_tags_the_port_rather_than_deleting_it(self):
        self.create(self.adapter())
        adapter = self.adapter(safe_delete_mode=True)
        model = adapter.get("console_server_port", {"name": "port01", "device_name": "console-01"})

        model.delete()
        adapter.sync_complete(MagicMock(), MagicMock())

        port = ConsoleServerPort.objects.get(device=self.device, name="port01")
        self.assertTrue(port.tags.filter(name=SAFE_DELETE_TAG_NAME).exists())

    def test_a_device_out_of_scope_is_reported_and_nothing_is_written(self):
        adapter = self.adapter()
        model = ConsoleServerPortModel(adapter=adapter, name="port01", device_name="not-a-device")

        self.assertIsNone(
            ConsoleServerPortModel.create(adapter, ids={"name": "port01", "device_name": "not-a-device"}, attrs={})
        )
        self.assertIsNone(model.update({"pinout": "X1"}))
        self.assertIsNone(model.delete())
        self.assertTrue(self.warned(adapter, "Unable to find a Device named not-a-device"))
        self.assertFalse(ConsoleServerPort.objects.exists())

    def test_deleting_a_port_nautobot_no_longer_holds_is_reported(self):
        adapter = self.adapter()
        model = ConsoleServerPortModel(adapter=adapter, name="port99", device_name="console-01")

        self.assertIsNone(model.delete())
        adapter.job.logger.error.assert_called_once()

    def test_a_write_nautobot_refuses_is_reported_and_not_recorded(self):
        adapter = self.adapter()
        with patch.object(ConsoleServerPort, "validated_save", side_effect=ValidationError("refused")):
            self.assertIsNone(self.create(adapter))
            model = ConsoleServerPortModel(adapter=adapter, name="port01", device_name="console-01")
            ConsoleServerPort.objects.create(device=self.device, name="port01")
            self.assertIsNone(model.update({"pinout": "X1"}))

        self.assertEqual(adapter.job.logger.error.call_count, 2)
        self.assertIn(
            "Unable to write Console Server Port port01 on Device console-01", logged(adapter.job.logger.error)[-1]
        )


class TestLoadingFromNautobot(_ConsoleServerPortTestCase):
    """What the Nautobot adapter reads back."""

    def test_a_port_is_loaded_with_its_custom_fields(self):
        port = ConsoleServerPort.objects.create(device=self.device, name="port01")
        port.cf[CONSOLE_SERVER_PORT_PINOUT_CF_NAME] = "X2"
        port.validated_save()

        loaded = self.adapter().get("console_server_port", {"name": "port01", "device_name": "console-01"})

        self.assertEqual(loaded.pinout, "X2")
        self.assertIsNone(loaded.label)

    def test_a_device_ip_fabric_reports_no_ports_on_keeps_its_ports_out_of_the_diff(self):
        """Its ports, such as those created from the Device Type, are not compared or deleted."""
        ConsoleServerPort.objects.create(device=self.device, name="port01")

        adapter = self.adapter(loaded_devices=())

        self.assertEqual(adapter.get_all("console_server_port"), [])

    def test_a_duplicate_port_is_reported(self):
        ConsoleServerPort.objects.create(device=self.device, name="port01")
        adapter = self.adapter()
        device = Device.objects.get(pk=self.device.pk)

        adapter.load_console_server_ports(device, adapter.get("device", {"name": "console-01"}))

        self.assertTrue(self.warned(adapter, "Duplicate Console Server Port discovered, console-01:port01"))


class TestTheWriteHelper(_ConsoleServerPortTestCase):
    """`write_console_server_port` on its own."""

    def test_without_a_logger_a_refused_write_returns_none(self):
        with patch.object(ConsoleServerPort, "validated_save", side_effect=ValidationError("refused")):
            self.assertIsNone(nbutils.write_console_server_port(self.device, "port01", {}))
