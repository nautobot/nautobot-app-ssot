"""Tests for NameFilter."""

from django.test import SimpleTestCase

from nautobot_ssot.utils.name_filter import NameFilter


class TestNameFilter(SimpleTestCase):
    """Test the include and exclude patterns."""

    def test_no_patterns_keeps_every_name(self):
        name_filter = NameFilter()
        self.assertFalse(name_filter)
        self.assertTrue(name_filter.matches("anything"))
        self.assertEqual(str(name_filter), "none")

    def test_blank_patterns_are_ignored(self):
        self.assertFalse(NameFilter("", ""))

    def test_include_keeps_only_matching_names(self):
        name_filter = NameFilter(include=r"^web-")
        self.assertTrue(name_filter.matches("web-01"))
        self.assertFalse(name_filter.matches("db-01"))

    def test_include_matches_anywhere_in_the_name(self):
        self.assertTrue(NameFilter(include="prod").matches("web-prod-01"))

    def test_exclude_drops_matching_names(self):
        name_filter = NameFilter(exclude=r"^vCLS-")
        self.assertFalse(name_filter.matches("vCLS-5c6bb80f"))
        self.assertTrue(name_filter.matches("web-01"))

    def test_exclude_wins_over_include(self):
        name_filter = NameFilter(include=r"^web-", exclude=r"-test$")
        self.assertTrue(name_filter.matches("web-01"))
        self.assertFalse(name_filter.matches("web-01-test"))
        self.assertEqual(str(name_filter), "include '^web-', exclude '-test$'")

    def test_invalid_pattern_raises_value_error(self):
        with self.assertRaisesRegex(ValueError, "Invalid exclude pattern"):
            NameFilter(exclude="web-(")
