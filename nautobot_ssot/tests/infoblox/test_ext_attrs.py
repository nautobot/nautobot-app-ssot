"""Tests for mapping Infoblox Extensibility Attribute types and values to Nautobot custom fields."""

import unittest
from unittest.mock import Mock

from nautobot.apps.testing import TestCase
from nautobot.extras.choices import CustomFieldTypeChoices

from nautobot_ssot.integrations.infoblox.diffsync.adapters.infoblox import InfobloxAdapter
from nautobot_ssot.integrations.infoblox.utils import ext_attrs

from .fixtures_infoblox import create_default_infoblox_config


def _definition(ea_type, multi=False, name="Test EA"):
    return {"name": name, "type": ea_type, "multi": multi}


class TestCustomFieldType(unittest.TestCase):
    """Only single-value Integer, Date, URL and List EAs get a typed custom field."""

    def test_maps_each_infoblox_type(self):
        for definition, expected in (
            (None, CustomFieldTypeChoices.TYPE_TEXT),
            (_definition("STRING"), CustomFieldTypeChoices.TYPE_TEXT),
            (_definition("EMAIL"), CustomFieldTypeChoices.TYPE_TEXT),
            (_definition("INTEGER"), CustomFieldTypeChoices.TYPE_INTEGER),
            (_definition("DATE"), CustomFieldTypeChoices.TYPE_DATE),
            (_definition("URL"), CustomFieldTypeChoices.TYPE_URL),
            (_definition("ENUM"), CustomFieldTypeChoices.TYPE_SELECT),
            (_definition("ENUM", multi=True), CustomFieldTypeChoices.TYPE_TEXT),
            (_definition("INTEGER", multi=True), CustomFieldTypeChoices.TYPE_TEXT),
        ):
            with self.subTest(definition=definition):
                self.assertEqual(ext_attrs.custom_field_type(definition), expected)


class TestToCustomFieldValue(unittest.TestCase):
    """EA values read from Infoblox take the form their custom field stores."""

    def test_converts_by_custom_field_type(self):
        for value, cf_type, expected in (
            (None, CustomFieldTypeChoices.TYPE_INTEGER, None),
            ("42", CustomFieldTypeChoices.TYPE_INTEGER, 42),
            (0, CustomFieldTypeChoices.TYPE_INTEGER, 0),
            (1767225600, CustomFieldTypeChoices.TYPE_DATE, "2026-01-01"),
            ("2026-01-01T00:00:00Z", CustomFieldTypeChoices.TYPE_DATE, "2026-01-01"),
            ("2026-01-01T23:30:00-05:00", CustomFieldTypeChoices.TYPE_DATE, "2026-01-02"),
            ("1767225600", CustomFieldTypeChoices.TYPE_DATE, "2026-01-01"),
            ("07", CustomFieldTypeChoices.TYPE_DATE, "07"),
            (42, CustomFieldTypeChoices.TYPE_TEXT, "42"),
            (["a", "b"], CustomFieldTypeChoices.TYPE_TEXT, "['a', 'b']"),
            ("gold", CustomFieldTypeChoices.TYPE_SELECT, "gold"),
            ("not a number", CustomFieldTypeChoices.TYPE_INTEGER, "not a number"),
            (["a", "b"], CustomFieldTypeChoices.TYPE_MULTISELECT, ["a", "b"]),
            (["a", "b"], CustomFieldTypeChoices.TYPE_JSON, ["a", "b"]),
        ):
            with self.subTest(value=value, cf_type=cf_type):
                self.assertEqual(ext_attrs.to_custom_field_value(value, cf_type), expected)


class TestIndexDefinitions(unittest.TestCase):
    """EA definitions are indexed by the custom field key the sync uses."""

    def test_indexes_by_custom_field_key_and_drops_shared_keys(self):
        index, shared = ext_attrs.index_definitions(
            [
                {"name": "Site Code", "type": "STRING"},
                {"name": "Owners", "type": "ENUM", "flags": "IV"},
                {"name": "Asset Tag", "type": "STRING", "flags": "M"},
                {"name": "Cost Center", "type": "INTEGER"},
                {"name": "cost-center", "type": "STRING"},
            ]
        )
        self.assertEqual(
            index,
            {
                "site_code": {"name": "Site Code", "type": "STRING", "multi": False},
                "owners": {"name": "Owners", "type": "ENUM", "multi": True},
                "asset_tag": {"name": "Asset Tag", "type": "STRING", "multi": False},
            },
        )
        self.assertEqual(shared, ["cost_center"])


class TestExtAttrsUpdate(unittest.TestCase):
    """The WAPI payload sets only the single-value EAs whose Nautobot value differs."""

    DEFINITIONS = {
        "owner": _definition("STRING", name="Owner"),
        "cost": _definition("INTEGER", name="Cost"),
        "renewal": _definition("DATE", name="Renewal"),
        "tags": _definition("STRING", multi=True, name="Tags"),
        "tenant": _definition("STRING", name="Tenant"),
        "ignored": _definition("STRING", name="Ignored"),
    }

    def test_builds_the_update_payload(self):
        for name, desired, current, expected in (
            ("changed value is set", {"owner": "b"}, {"owner": "a"}, {"extattrs+": {"Owner": {"value": "b"}}}),
            ("new value is set", {"owner": "b"}, {}, {"extattrs+": {"Owner": {"value": "b"}}}),
            ("equal value is skipped", {"owner": "a"}, {"owner": "a"}, {}),
            ("unchanged legacy Text integer is skipped", {"cost": "7"}, {"cost": "7"}, {}),
            ("unchanged legacy Text epoch is skipped", {"renewal": "1767250000"}, {"renewal": "1767250000"}, {}),
            ("legacy Text 07 matches 7 in Infoblox", {"cost": "07"}, {"cost": "7"}, {}),
            ("edited legacy Text date matches the epoch", {"renewal": "2026-01-01"}, {"renewal": "1767225600"}, {}),
            ("integer is sent as int", {"cost": 5}, {}, {"extattrs+": {"Cost": {"value": 5}}}),
            (
                "unconvertible Infoblox value is replaced",
                {"cost": 5},
                {"cost": "n/a"},
                {"extattrs+": {"Cost": {"value": 5}}},
            ),
            ("cleared value never removes", {"owner": None}, {"owner": "a"}, {}),
            ("empty string never removes", {"owner": ""}, {"owner": "a"}, {}),
            ("multi-value EA is skipped", {"tags": "['a']"}, {}, {}),
            ("list for a single-value EA is skipped", {"owner": ["a"]}, {}, {}),
            ("relationship EA is skipped", {"tenant": "x"}, {}, {}),
            ("excluded EA is skipped", {"ignored": "x"}, {}, {}),
            ("key without definition is skipped", {"other": "x"}, {}, {}),
        ):
            with self.subTest(name):
                self.assertEqual(
                    ext_attrs.ext_attrs_update(desired, current, self.DEFINITIONS, "", ["Ignored"], Mock(), "pfx"),
                    expected,
                )

    def test_value_that_cant_be_written_is_skipped_with_a_warning(self):
        logger = Mock()
        payload = ext_attrs.ext_attrs_update(
            {"cost": "n/a", "renewal": "TBD", "owner": "b"}, {}, self.DEFINITIONS, "", [], logger, "10.0.0.0/24-default"
        )
        self.assertEqual(payload, {"extattrs+": {"Owner": {"value": "b"}}})
        self.assertEqual(logger.warning.call_count, 2)
        self.assertIn("10.0.0.0/24-default", logger.warning.call_args.args)

    def test_configured_location_ext_attr_is_skipped(self):
        definitions = {"region_site": _definition("STRING", name="Region Site")}
        payload = ext_attrs.ext_attrs_update({"region_site": "x"}, {}, definitions, "Region Site", [], Mock(), "pfx")
        self.assertEqual(payload, {})

    def test_default_location_ext_attr_is_written_when_another_is_configured(self):
        definitions = {"site": _definition("STRING", name="Site")}
        payload = ext_attrs.ext_attrs_update({"site": "x"}, {}, definitions, "Region Site", [], Mock(), "pfx")
        self.assertEqual(payload, {"extattrs+": {"Site": {"value": "x"}}})

    def test_location_ext_attr_without_letters_or_digits_skips_the_default_location_ext_attrs(self):
        definitions = {"site": _definition("STRING", name="Site")}
        payload = ext_attrs.ext_attrs_update({"site": "x"}, {}, definitions, "!!!", [], Mock(), "pfx")
        self.assertEqual(payload, {})


class TestInfobloxAdapterTypedExtAttrs(TestCase):
    """The Infoblox adapter loads what EA typing and write-back need."""

    DEFINITIONS = {"cost": {"name": "Cost", "type": "INTEGER", "multi": False}}

    def setUp(self):
        self.conn = Mock()
        self.adapter = InfobloxAdapter(
            job=Mock(debug=False),
            sync=Mock(),
            conn=self.conn,
            config=create_default_infoblox_config(),
            ext_attr_defs=self.DEFINITIONS,
        )

    def test_network_view_ext_attrs_are_typed(self):
        self.conn.get_network_views.return_value = [{"name": "default", "extattrs": {"Cost": {"value": "42"}}}]
        self.adapter.load_network_views(
            sync_filters=[{"network_view": "default"}], network_view_to_namespace_map={"default": "Global"}
        )
        self.assertEqual(self.adapter.get_all("namespace")[0].ext_attrs["cost"], 42)

    def test_vlan_view_ext_attrs_are_typed(self):
        self.conn.get_vlanviews.return_value = [{"name": "Campus", "extattrs": {"Cost": {"value": "42"}}}]
        self.adapter.load_vlanviews()
        self.assertEqual(self.adapter.get_all("vlangroup")[0].ext_attrs["cost"], 42)

    def test_loaded_prefix_keeps_its_infoblox_ref(self):
        """EA write-back on a Prefix update targets the `_ref` read at load."""
        self.conn.get_tree_from_container.return_value = []
        self.conn.get_all_subnets.return_value = [
            {"network": "10.1.0.0/16", "network_view": "default", "extattrs": {}, "vlans": [], "_ref": "network/abc"}
        ]
        self.adapter.load_prefixes(
            include_ipv4=True,
            include_ipv6=False,
            sync_filters=[{"network_view": "default", "prefixes_ipv4": ["10.0.0.0/8"]}],
            network_view_to_namespace_map={"default": "Global"},
        )
        self.assertEqual(self.adapter.get("prefix", "10.1.0.0/16__Global").ref, "network/abc")
