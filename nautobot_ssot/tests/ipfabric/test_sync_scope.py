"""Unit tests for IP Fabric's out of scope Location handling.

The per object type controls themselves are tested in `nautobot_ssot/tests/utils/test_sync_scope.py`.
"""

from diffsync.enum import DiffSyncModelFlags
from nautobot.apps.testing import TestCase

from nautobot_ssot.integrations.ipfabric.diffsync.diffsync_models import Location
from nautobot_ssot.integrations.ipfabric.sync_scope import (
    REGISTRY,
    SYNCABLE_OBJECTS,
    UNSYNCED_LOCATION_ATTRS,
    UNSYNCED_LOCATION_FLAGS,
)


class UnsyncedLocationTestCase(TestCase):
    """Test the pieces that make an out of scope Location a tree node rather than synced data."""

    def test_locations_are_selectable(self):
        """Locations must appear on the form, unlike the always on Devices."""
        self.assertIn("sync_locations", REGISTRY.form_fields())

    def test_locations_default_to_on(self):
        """Deselecting Locations has to be a deliberate act, not the shipped behaviour."""
        self.assertTrue(REGISTRY.scope_from_job_kwargs({}).locations)

    def test_nothing_requires_locations(self):
        """Devices at Locations that already exist must still sync with Locations out of scope."""
        for syncable in SYNCABLE_OBJECTS:
            self.assertNotIn("locations", syncable.requires, syncable.key)

    def test_placeholder_attributes_cover_every_location_attribute(self):
        """A real attribute left out of the placeholder would still diff, and so still be written."""
        self.assertEqual(set(UNSYNCED_LOCATION_ATTRS), set(Location._attributes))  # pylint: disable=protected-access

    def test_flags_skip_deletion_only(self):
        """Deletes need a flag; creates are declined in `Location.create` so children are reached."""
        self.assertTrue(UNSYNCED_LOCATION_FLAGS & DiffSyncModelFlags.SKIP_UNMATCHED_DST)
        self.assertFalse(
            UNSYNCED_LOCATION_FLAGS & DiffSyncModelFlags.SKIP_UNMATCHED_SRC,
            "Skipping unmatched source Locations would drop the Devices at them from the diff.",
        )

    def test_flags_do_not_ignore_the_location(self):
        """IGNORE would drop the Location's children from the diff along with the Location."""
        self.assertFalse(UNSYNCED_LOCATION_FLAGS & DiffSyncModelFlags.IGNORE)
