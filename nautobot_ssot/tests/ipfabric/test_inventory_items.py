"""Tests for syncing the parts IP Fabric reports to Nautobot Inventory Items."""

from unittest.mock import MagicMock, patch

from django.apps import apps as global_apps
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from nautobot.apps.testing import TestCase
from nautobot.dcim.models import (
    Device,
    DeviceType,
    InventoryItem,
    Location,
    LocationType,
    Manufacturer,
)
from nautobot.extras.management import populate_status_choices
from nautobot.extras.models import CustomField, Role, Status

from nautobot_ssot.integrations.ipfabric.constants import (
    INVENTORY_ITEM_DESCRIPTION_CF_NAME,
    INVENTORY_ITEM_VERSION_ID_CF_NAME,
    SAFE_DELETE_TAG_NAME,
    SYNCED_TAG_NAME,
)
from nautobot_ssot.integrations.ipfabric.diffsync.adapter_nautobot import DELETE_ORDER, NautobotDiffSync
from nautobot_ssot.integrations.ipfabric.diffsync.diffsync_models import InventoryItem as InventoryItemModel
from nautobot_ssot.integrations.ipfabric.signals import nautobot_database_ready_callback
from nautobot_ssot.integrations.ipfabric.sync_scope import REGISTRY, SYNCABLE_OBJECTS
from nautobot_ssot.integrations.ipfabric.utilities import nbutils
from nautobot_ssot.integrations.ipfabric.utilities.utils import job_scoped_cache
from nautobot_ssot.tests.ipfabric.test_ipfabric_adapter import build_adapter, mock_ipfabric_client


def logged(log_method):
    """Return each message a mocked logger method was called with, formatted as it would be logged."""
    return [
        call.args[0] % call.args[1:] if len(call.args) > 1 else str(call.args[0]) for call in log_method.call_args_list
    ]


def part_row(hostname="nyc-rtr-01", name="Power Supply 1", **overrides):
    """Return a row of IP Fabric's `tables/inventory/pn`."""
    row = {
        "hostname": hostname,
        "name": name,
        "dscr": "AC Power Supply",
        "pid": "PWR-C1-350WAC",
        "sn": "LIT1234ABCD",
        "vid": "V02",
        "vendor": "cisco",
    }
    row.update(overrides)
    return row


class TestInventoryItemScope(TestCase):
    """How the object type is offered on the job form."""

    def test_off_unless_selected(self):
        self.assertFalse(REGISTRY.scope_from_job_kwargs({}).inventory_items)

    def test_needs_no_other_object_type(self):
        syncable = next(item for item in SYNCABLE_OBJECTS if item.key == "inventory_items")
        self.assertEqual(tuple(syncable.requires), ())

    def test_items_are_deleted_before_their_device(self):
        self.assertLess(DELETE_ORDER.index("_inventoryitem"), DELETE_ORDER.index("_device"))


class TestLoadingFromIPFabric(TestCase):
    """What the IP Fabric adapter reports for each part."""

    def loaded(self, rows, logger=None, **scope):
        """Return the adapter loaded over the fixtures, with `rows` as the part number table."""
        client = mock_ipfabric_client()
        client.inventory.pn.all.return_value = rows
        scope.setdefault("sync_inventory_items", True)
        return build_adapter(client=client, logger=logger, **scope)

    def items(self, adapter):
        """Return the loaded items keyed by `(device name, item name)`."""
        return {(item.device_name, item.name): item for item in adapter.get_all("inventory_item")}

    def test_a_reported_part_is_loaded_under_its_device(self):
        adapter = self.loaded([part_row()])

        item = self.items(adapter)[("nyc-rtr-01", "Power Supply 1")]
        self.assertEqual(item.part_id, "PWR-C1-350WAC")
        self.assertEqual(item.serial, "LIT1234ABCD")
        self.assertEqual(item.manufacturer_name, "Cisco")
        self.assertEqual(item.part_description, "AC Power Supply")
        self.assertEqual(item.part_version_id, "V02")
        device = adapter.get("device", {"name": "nyc-rtr-01"})
        self.assertEqual(device.inventory_items, [item.get_unique_id()])
        self.assertEqual(adapter.devices_with_inventory_items, {"nyc-rtr-01"})

    def test_the_table_is_asked_for_the_columns_the_sync_reads_where_the_model_is_known(self):
        adapter = self.loaded([])

        kwargs = adapter.client.inventory.pn.all.call_args.kwargs
        self.assertEqual(set(kwargs["columns"]), {"hostname", "name", "dscr", "pid", "sn", "vid", "vendor"})
        self.assertEqual(kwargs["filters"], {"model": ["empty", False]})

    def test_a_part_without_a_name_is_named_by_its_part_number(self):
        adapter = self.loaded([part_row(name="", pid="SFP-10G-SR")])

        self.assertIn(("nyc-rtr-01", "SFP-10G-SR"), self.items(adapter))

    def test_parts_sharing_a_name_are_told_apart_by_serial(self):
        adapter = self.loaded(
            [
                part_row(name=None, pid="SFP-10G-SR", sn="AAA"),
                part_row(name=None, pid="SFP-10G-SR", sn="BBB"),
                part_row(name=None, pid="SFP-10G-SR", sn=""),
            ]
        )

        self.assertEqual(
            set(self.items(adapter)),
            {
                ("nyc-rtr-01", "SFP-10G-SR (AAA)"),
                ("nyc-rtr-01", "SFP-10G-SR (BBB)"),
                ("nyc-rtr-01", "SFP-10G-SR"),
            },
        )

    def test_parts_still_sharing_a_name_are_reported_and_loaded_once(self):
        logger = MagicMock()
        adapter = self.loaded([part_row(sn=None), part_row(sn=None)], logger=logger)

        self.assertEqual(len(self.items(adapter)), 1)
        warnings = logged(logger.warning)
        self.assertTrue(
            any("Duplicate part discovered, nyc-rtr-01:Power Supply 1" in line for line in warnings), warnings
        )

    def test_a_blank_value_is_read_as_none(self):
        adapter = self.loaded([part_row(dscr="  ", vid="", vendor=None, sn=None)])

        item = self.items(adapter)[("nyc-rtr-01", "Power Supply 1")]
        self.assertIsNone(item.part_description)
        self.assertIsNone(item.part_version_id)
        self.assertIsNone(item.manufacturer_name)
        self.assertIsNone(item.serial)

    def test_a_part_on_a_device_this_run_did_not_load_is_skipped(self):
        adapter = self.loaded([part_row(hostname="not-a-device")])

        self.assertEqual(self.items(adapter), {})
        self.assertEqual(adapter.devices_with_inventory_items, set())

    def test_a_row_without_a_device_or_any_name_is_skipped(self):
        adapter = self.loaded([part_row(hostname=None), part_row(name="", pid=None)])

        self.assertEqual(self.items(adapter), {})

    def test_out_of_scope_the_table_is_not_read(self):
        adapter = self.loaded([part_row()], sync_inventory_items=False)

        adapter.client.inventory.pn.all.assert_not_called()
        self.assertEqual(self.items(adapter), {})


class _InventoryItemTestCase(TestCase):
    """A Device in Nautobot that IP Fabric reports parts for."""

    def setUp(self):
        super().setUp()
        populate_status_choices()
        job_scoped_cache.clear_all()
        self.addCleanup(job_scoped_cache.clear_all)
        nautobot_database_ready_callback(sender=None, apps=global_apps)
        active = Status.objects.get(name="Active")
        device_ct = ContentType.objects.get_for_model(Device)
        role = Role.objects.create(name="inv-role")
        role.content_types.add(device_ct)
        location_type, _ = LocationType.objects.get_or_create(name="inv-site")
        location_type.content_types.add(device_ct)
        location = Location.objects.create(name="inv-site1", location_type=location_type, status=active)
        self.manufacturer = Manufacturer.objects.create(name="Cisco")
        device_type = DeviceType.objects.create(model="C9300-48P", manufacturer=self.manufacturer)
        self.device = Device.objects.create(
            name="switch-01", status=active, role=role, location=location, device_type=device_type
        )

    def adapter(self, safe_delete_mode=False, loaded_devices=("switch-01",), scope=None):
        """Return a Nautobot adapter covering every object type, loaded for `loaded_devices`."""
        if scope is None:
            scope = [syncable.key for syncable in SYNCABLE_OBJECTS]
        adapter = NautobotDiffSync(
            job=MagicMock(debug=False),
            sync=MagicMock(),
            scope=REGISTRY.scope(scope),
            devices_with_inventory_items=set(loaded_devices),
            safe_delete_mode=safe_delete_mode,
            sync_ipfabric_tagged_only=False,
            location_filter=None,
        )
        adapter.load()
        return adapter

    def create(self, adapter, name="Power Supply 1", **attrs):
        """Run `InventoryItem.create` for an item on this test's Device."""
        reported = {
            "part_id": "PWR-C1-350WAC",
            "serial": "LIT1234ABCD",
            "manufacturer_name": "Cisco",
            "part_description": "AC Power Supply",
            "part_version_id": "V02",
        }
        reported.update(attrs)
        return InventoryItemModel.create(adapter, ids={"name": name, "device_name": "switch-01"}, attrs=reported)

    def warned(self, adapter, fragment):
        """Return whether the adapter's job logged a warning containing `fragment`."""
        return any(fragment in message for message in logged(adapter.job.logger.warning))


class TestTheCustomFields(_InventoryItemTestCase):
    """The custom fields a part's description and version ID are recorded in."""

    def test_each_is_a_text_field_on_inventory_items(self):
        content_type = ContentType.objects.get_for_model(InventoryItem)
        for key in (INVENTORY_ITEM_DESCRIPTION_CF_NAME, INVENTORY_ITEM_VERSION_ID_CF_NAME):
            with self.subTest(key=key):
                custom_field = CustomField.objects.get(key=key)
                self.assertEqual(custom_field.type, "text")
                self.assertIn(content_type, custom_field.content_types.all())

    def test_an_item_carries_the_system_of_record_fields(self):
        content_type = ContentType.objects.get_for_model(InventoryItem)
        for key in ("system_of_record", "last_synced_from_sor"):
            with self.subTest(key=key):
                self.assertIn(content_type, CustomField.objects.get(key=key).content_types.all())


class TestWritingInventoryItems(_InventoryItemTestCase):
    """What reaches Nautobot when the sync creates, updates or deletes an item."""

    def test_a_new_item_is_created_with_what_ip_fabric_reports(self):
        self.assertIsNotNone(self.create(self.adapter()))

        item = InventoryItem.objects.get(device=self.device, name="Power Supply 1")
        self.assertEqual(item.part_id, "PWR-C1-350WAC")
        self.assertEqual(item.serial, "LIT1234ABCD")
        self.assertEqual(item.manufacturer, self.manufacturer)
        self.assertTrue(item.discovered)
        self.assertEqual(item.cf[INVENTORY_ITEM_DESCRIPTION_CF_NAME], "AC Power Supply")
        self.assertEqual(item.cf[INVENTORY_ITEM_VERSION_ID_CF_NAME], "V02")
        self.assertEqual(item.cf["system_of_record"], "IPFabric")
        self.assertTrue(item.tags.filter(name=SYNCED_TAG_NAME).exists())

    def test_a_missing_manufacturer_is_created_when_manufacturers_are_synced(self):
        self.create(self.adapter(), manufacturer_name="Finisar")

        item = InventoryItem.objects.get(device=self.device, name="Power Supply 1")
        self.assertEqual(item.manufacturer.name, "Finisar")

    def test_a_missing_manufacturer_out_of_scope_leaves_the_item_without_one(self):
        keys = [syncable.key for syncable in SYNCABLE_OBJECTS if syncable.key != "manufacturers"]
        self.assertIsNotNone(self.create(self.adapter(scope=keys), manufacturer_name="Finisar"))

        item = InventoryItem.objects.get(device=self.device, name="Power Supply 1")
        self.assertIsNone(item.manufacturer)
        self.assertFalse(Manufacturer.objects.filter(name="Finisar").exists())

    def test_an_item_nautobot_holds_is_adopted_rather_than_duplicated(self):
        InventoryItem.objects.create(device=self.device, name="Power Supply 1", asset_tag="A-100")

        self.create(self.adapter(), serial=None)

        item = InventoryItem.objects.get(device=self.device, name="Power Supply 1")
        self.assertEqual(item.asset_tag, "A-100")
        self.assertEqual(item.part_id, "PWR-C1-350WAC")
        self.assertEqual(item.serial, "")
        self.assertTrue(item.tags.filter(name=SYNCED_TAG_NAME).exists())

    def test_an_item_nested_under_another_is_not_adopted(self):
        parent = InventoryItem.objects.create(device=self.device, name="Chassis")
        nested = InventoryItem.objects.create(device=self.device, name="Power Supply 1", parent=parent)

        self.create(self.adapter())

        self.assertEqual(InventoryItem.objects.filter(device=self.device, name="Power Supply 1").count(), 2)
        nested.refresh_from_db()
        self.assertEqual(nested.part_id, "")

    def test_an_update_sets_only_what_changed(self):
        self.create(self.adapter())
        adapter = self.adapter()
        model = adapter.get("inventory_item", {"name": "Power Supply 1", "device_name": "switch-01"})

        self.assertIsNotNone(model.update({"part_version_id": "V03", "manufacturer_name": None}))

        item = InventoryItem.objects.get(device=self.device, name="Power Supply 1")
        self.assertEqual(item.cf[INVENTORY_ITEM_VERSION_ID_CF_NAME], "V03")
        self.assertIsNone(item.manufacturer)
        self.assertEqual(item.cf[INVENTORY_ITEM_DESCRIPTION_CF_NAME], "AC Power Supply")
        self.assertEqual(item.serial, "LIT1234ABCD")

    def test_a_delete_removes_the_item_once_the_sync_completes(self):
        self.create(self.adapter())
        adapter = self.adapter()
        model = adapter.get("inventory_item", {"name": "Power Supply 1", "device_name": "switch-01"})

        self.assertIsNotNone(model.delete())
        adapter.sync_complete(MagicMock(), MagicMock())

        self.assertFalse(InventoryItem.objects.filter(device=self.device).exists())

    def test_safe_delete_mode_tags_the_item_rather_than_deleting_it(self):
        self.create(self.adapter())
        adapter = self.adapter(safe_delete_mode=True)
        model = adapter.get("inventory_item", {"name": "Power Supply 1", "device_name": "switch-01"})

        model.delete()
        adapter.sync_complete(MagicMock(), MagicMock())

        item = InventoryItem.objects.get(device=self.device, name="Power Supply 1")
        self.assertTrue(item.tags.filter(name=SAFE_DELETE_TAG_NAME).exists())

    def test_a_device_out_of_scope_is_reported_and_nothing_is_written(self):
        adapter = self.adapter()
        model = InventoryItemModel(adapter=adapter, name="Power Supply 1", device_name="not-a-device")

        self.assertIsNone(
            InventoryItemModel.create(adapter, ids={"name": "Power Supply 1", "device_name": "not-a-device"}, attrs={})
        )
        self.assertIsNone(model.update({"serial": "X"}))
        self.assertIsNone(model.delete())
        self.assertTrue(self.warned(adapter, "Unable to find a Device named not-a-device"))
        self.assertFalse(InventoryItem.objects.exists())

    def test_deleting_an_item_nautobot_no_longer_holds_is_reported(self):
        adapter = self.adapter()
        model = InventoryItemModel(adapter=adapter, name="Fan 9", device_name="switch-01")

        self.assertIsNone(model.delete())
        adapter.job.logger.error.assert_called_once()

    def test_a_write_nautobot_refuses_is_reported_and_not_recorded(self):
        adapter = self.adapter()
        with patch.object(InventoryItem, "validated_save", side_effect=ValidationError("refused")):
            self.assertIsNone(self.create(adapter))
            model = InventoryItemModel(adapter=adapter, name="Power Supply 1", device_name="switch-01")
            InventoryItem.objects.create(device=self.device, name="Power Supply 1")
            self.assertIsNone(model.update({"serial": "X"}))

        self.assertEqual(adapter.job.logger.error.call_count, 2)
        self.assertIn(
            "Unable to write Inventory Item Power Supply 1 on Device switch-01", logged(adapter.job.logger.error)[-1]
        )


class TestLoadingFromNautobot(_InventoryItemTestCase):
    """What the Nautobot adapter reads back."""

    def test_an_item_is_loaded_with_its_fields(self):
        item = InventoryItem.objects.create(
            device=self.device, name="Power Supply 1", part_id="PWR-C1-350WAC", manufacturer=self.manufacturer
        )
        item.cf[INVENTORY_ITEM_VERSION_ID_CF_NAME] = "V02"
        item.validated_save()

        loaded = self.adapter().get("inventory_item", {"name": "Power Supply 1", "device_name": "switch-01"})

        self.assertEqual(loaded.part_id, "PWR-C1-350WAC")
        self.assertEqual(loaded.manufacturer_name, "Cisco")
        self.assertEqual(loaded.part_version_id, "V02")
        self.assertIsNone(loaded.serial)
        self.assertIsNone(loaded.part_description)

    def test_an_item_without_a_manufacturer_is_loaded_with_none(self):
        InventoryItem.objects.create(device=self.device, name="Fan 1")

        loaded = self.adapter().get("inventory_item", {"name": "Fan 1", "device_name": "switch-01"})

        self.assertIsNone(loaded.manufacturer_name)

    def test_an_item_nested_under_another_is_left_out(self):
        parent = InventoryItem.objects.create(device=self.device, name="Chassis")
        InventoryItem.objects.create(device=self.device, name="Fan 1", parent=parent)

        names = [item.name for item in self.adapter().get_all("inventory_item")]

        self.assertEqual(names, ["Chassis"])

    def test_a_device_ip_fabric_reports_no_parts_for_keeps_its_items_out_of_the_diff(self):
        InventoryItem.objects.create(device=self.device, name="Fan 1")

        adapter = self.adapter(loaded_devices=())

        self.assertEqual(adapter.get_all("inventory_item"), [])

    def test_a_duplicate_item_is_reported(self):
        InventoryItem.objects.create(device=self.device, name="Fan 1")
        adapter = self.adapter()
        device = Device.objects.get(pk=self.device.pk)

        adapter.load_inventory_items(device, adapter.get("device", {"name": "switch-01"}))

        self.assertTrue(self.warned(adapter, "Duplicate Inventory Item discovered, switch-01:Fan 1"))


class TestTheWriteHelper(_InventoryItemTestCase):
    """`write_inventory_item` on its own."""

    def test_without_a_logger_a_refused_write_returns_none(self):
        with patch.object(InventoryItem, "validated_save", side_effect=ValidationError("refused")):
            self.assertIsNone(nbutils.write_inventory_item(self.device, "Fan 1", {}))
