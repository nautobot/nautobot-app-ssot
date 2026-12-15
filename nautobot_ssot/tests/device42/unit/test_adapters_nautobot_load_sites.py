"""Unit tests for loading Locations in the Device42 Nautobot DiffSync adapter."""

from unittest.mock import MagicMock

from django.contrib.contenttypes.models import ContentType
from nautobot.apps.testing import TestCase
from nautobot.dcim.models import Location, LocationType
from nautobot.extras.models import Status

from nautobot_ssot.integrations.device42.diffsync.adapters.nautobot import NautobotAdapter


class TestNautobotAdapterLoadSites(TestCase):
    """Test that load_sites() loads the Locations of the Building LocationType selected on the Job."""

    def setUp(self):
        """Create a Building Location and a Location of another LocationType."""
        super().setUp()
        status = Status.objects.get_or_create(name="Active")[0]
        status.content_types.add(ContentType.objects.get_for_model(Location))
        self.building_type = LocationType.objects.get_or_create(name="Building")[0]
        other_type = LocationType.objects.get_or_create(name="Campus")[0]
        self.building = Location.objects.create(name="HQ", location_type=self.building_type, status=status)
        Location.objects.create(name="North Campus", location_type=other_type, status=status)
        self.job = MagicMock()
        self.job.building_loctype = self.building_type

    def test_load_sites_loads_only_building_locations(self):
        adapter = NautobotAdapter(job=self.job)
        adapter.load_sites()
        self.assertEqual(adapter.site_map, {"HQ": self.building.id})
        building = adapter.get(adapter.building, {"name": "HQ", "location_type": "Building"})
        self.assertEqual(building.uuid, self.building.id)
        self.assertEqual(len(adapter.get_all(adapter.building)), 1)
