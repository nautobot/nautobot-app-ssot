"""Tests for Bootstrap Location contact fields and Tag handling on Nautobot models (GitHub issue #1444)."""

from unittest.mock import MagicMock

from django.contrib.contenttypes.models import ContentType
from nautobot.apps.testing import TestCase
from nautobot.circuits.models import Circuit, CircuitTermination, CircuitType, Provider
from nautobot.dcim.models import Location, LocationType
from nautobot.extras.choices import CustomFieldTypeChoices
from nautobot.extras.models import CustomField, Status, Tag

from nautobot_ssot.integrations.bootstrap.diffsync.adapters.nautobot import NautobotAdapter
from nautobot_ssot.integrations.bootstrap.diffsync.models.nautobot import (
    NautobotCircuitTermination,
    NautobotLocation,
    NautobotProvider,
)


def _mock_job():
    """Return a minimal mocked Job usable by the Bootstrap models."""
    job = MagicMock()
    job.debug = False
    job.data_source = "Bootstrap"
    return job


class TestNautobotModelsTagsAndContacts(TestCase):
    """Verify Location contact fields are updated separately and Tags are looked up correctly."""

    @classmethod
    def setUpTestData(cls):
        """Create the custom fields, statuses, tags and objects the Bootstrap models use."""
        models = (Location, Provider, CircuitTermination)
        content_types = [ContentType.objects.get_for_model(model) for model in models]
        for key, field_type, label in (
            ("system_of_record", CustomFieldTypeChoices.TYPE_TEXT, "System of Record"),
            ("last_synced_from_sor", CustomFieldTypeChoices.TYPE_DATE, "Last sync from System of Record"),
        ):
            custom_field, _ = CustomField.objects.get_or_create(key=key, defaults={"type": field_type, "label": label})
            custom_field.content_types.add(*content_types)

        cls.status = Status.objects.get_or_create(name="Active")[0]
        cls.status.content_types.add(*content_types, ContentType.objects.get_for_model(Circuit))
        cls.tag = Tag.objects.create(name="Bootstrap Tag")
        cls.tag.content_types.add(*content_types)
        cls.site_type = LocationType.objects.get_or_create(name="Site")[0]
        cls.site_type.content_types.add(ContentType.objects.get_for_model(CircuitTermination))
        cls.location = Location.objects.create(
            name="HQ", location_type=cls.site_type, status=cls.status, contact_name="Jane Doe"
        )

    def setUp(self):
        """Create a Nautobot adapter with a mocked job."""
        self.adapter = NautobotAdapter(job=_mock_job(), sync=None)

    def _location_model(self):
        location = NautobotLocation(name="HQ", location_type="Site", status="Active", system_of_record="Bootstrap")
        location.adapter = self.adapter
        return location

    def test_location_update_sets_each_contact_field(self):
        """Updating contact phone and email sets those fields and leaves the contact name alone."""
        self._location_model().update({"contact_phone": "555-0100", "contact_email": "noc@example.com"})
        self.location.refresh_from_db()
        self.assertEqual(self.location.contact_name, "Jane Doe")
        self.assertEqual(self.location.contact_phone, "555-0100")
        self.assertEqual(self.location.contact_email, "noc@example.com")

    def test_location_update_tags(self):
        """Updating Tags assigns the ones that exist and warns about the ones that do not."""
        self._location_model().update({"tags": ["Bootstrap Tag", "Missing Tag"]})
        self.assertEqual(list(self.location.tags.all()), [self.tag])
        self.adapter.job.logger.warning.assert_any_call("Tag Missing Tag does not exist in Nautobot.")

        self._location_model().update({"tags": []})
        self.assertEqual(list(self.location.tags.all()), [])

    def test_provider_create_with_tags(self):
        """A Provider with Tags is created with them."""
        NautobotProvider.create(
            adapter=self.adapter,
            ids={"name": "Telco"},
            attrs={
                "asn": None,
                "account_number": "",
                "portal_url": "",
                "noc_contact": "",
                "admin_contact": "",
                "tags": ["Bootstrap Tag"],
                "system_of_record": "Bootstrap",
            },
        )
        self.assertEqual(list(Provider.objects.get(name="Telco").tags.all()), [self.tag])

    def test_circuit_termination_create_with_and_without_tags(self):
        """Circuit Terminations are created whether or not they have Tags."""
        provider = Provider.objects.create(name="Telco")
        circuit_type = CircuitType.objects.create(name="Internet")
        circuit = Circuit.objects.create(cid="CID-1", provider=provider, circuit_type=circuit_type, status=self.status)
        attrs = {
            "termination_type": "Location",
            "location": "HQ",
            "cross_connect_id": "",
            "patch_panel_or_ports": "",
            "description": "",
            "upstream_speed_kbps": None,
            "port_speed_kbps": None,
            "system_of_record": "Bootstrap",
        }
        NautobotCircuitTermination.create(
            adapter=self.adapter,
            ids={"name": "CID-1__Telco__A", "termination_side": "A", "circuit_id": "CID-1"},
            attrs=attrs,
        )
        NautobotCircuitTermination.create(
            adapter=self.adapter,
            ids={"name": "CID-1__Telco__Z", "termination_side": "Z", "circuit_id": "CID-1"},
            attrs={**attrs, "tags": ["Bootstrap Tag"]},
        )
        self.assertEqual(list(CircuitTermination.objects.get(circuit=circuit, term_side="A").tags.all()), [])
        self.assertEqual(list(CircuitTermination.objects.get(circuit=circuit, term_side="Z").tags.all()), [self.tag])
