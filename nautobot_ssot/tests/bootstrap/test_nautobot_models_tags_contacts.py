"""Tests for Bootstrap Location contact fields and Tag handling on Nautobot models (GitHub issue #1444)."""

from unittest.mock import MagicMock

from django.contrib.contenttypes.models import ContentType
from nautobot.apps.testing import TestCase
from nautobot.circuits.models import Circuit, CircuitTermination, CircuitType, Provider, ProviderNetwork
from nautobot.dcim.models import Location, LocationType
from nautobot.extras.choices import CustomFieldTypeChoices
from nautobot.extras.models import CustomField, Status, Tag

from nautobot_ssot.integrations.bootstrap.diffsync.adapters.nautobot import NautobotAdapter
from nautobot_ssot.integrations.bootstrap.diffsync.models.nautobot import (
    NautobotCircuit,
    NautobotCircuitTermination,
    NautobotLocation,
    NautobotProvider,
    NautobotProviderNetwork,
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
        models = (Location, Provider, ProviderNetwork, Circuit, CircuitTermination)
        content_types = [ContentType.objects.get_for_model(model) for model in models]
        for key, field_type, label in (
            ("system_of_record", CustomFieldTypeChoices.TYPE_TEXT, "System of Record"),
            ("last_synced_from_sor", CustomFieldTypeChoices.TYPE_DATE, "Last sync from System of Record"),
        ):
            custom_field, _ = CustomField.objects.get_or_create(key=key, defaults={"type": field_type, "label": label})
            custom_field.content_types.add(*content_types)

        cls.status = Status.objects.get_or_create(name="Active")[0]
        cls.status.content_types.add(*content_types)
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

    def test_location_update_assigns_tags(self):
        """Updating Tags assigns the Tags that exist."""
        self._location_model().update({"tags": ["Bootstrap Tag"]})
        self.assertEqual(list(self.location.tags.all()), [self.tag])

    def test_location_update_warns_about_missing_tags(self):
        """Updating Tags warns about a Tag that does not exist and still assigns the others."""
        self._location_model().update({"tags": ["Bootstrap Tag", "Missing Tag"]})
        self.assertEqual(list(self.location.tags.all()), [self.tag])
        self.adapter.job.logger.warning.assert_any_call("Tag Missing Tag does not exist in Nautobot.")

    def test_location_update_clears_tags(self):
        """Updating to an empty list of Tags removes the Location's Tags."""
        self.location.tags.add(self.tag)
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

    def test_provider_network_create_with_tags(self):
        """A Provider Network with Tags is created with them."""
        Provider.objects.create(name="Telco")
        NautobotProviderNetwork.create(
            adapter=self.adapter,
            ids={"name": "Backbone", "provider": "Telco"},
            attrs={"description": "", "comments": "", "tags": ["Bootstrap Tag"], "system_of_record": "Bootstrap"},
        )
        self.assertEqual(list(ProviderNetwork.objects.get(name="Backbone").tags.all()), [self.tag])

    def test_circuit_create_with_tags(self):
        """A Circuit with Tags is created with them."""
        Provider.objects.create(name="Telco")
        CircuitType.objects.create(name="Internet")
        NautobotCircuit.create(
            adapter=self.adapter,
            ids={"circuit_id": "CID-1", "provider": "Telco"},
            attrs={
                "circuit_type": "Internet",
                "status": "Active",
                "date_installed": None,
                "commit_rate_kbps": None,
                "description": "",
                "tags": ["Bootstrap Tag"],
                "system_of_record": "Bootstrap",
            },
        )
        self.assertEqual(list(Circuit.objects.get(cid="CID-1").tags.all()), [self.tag])

    def _create_circuit_termination(self, side, **extra_attrs):
        provider = Provider.objects.get_or_create(name="Telco")[0]
        circuit_type = CircuitType.objects.get_or_create(name="Internet")[0]
        circuit = Circuit.objects.get_or_create(
            cid="CID-1", provider=provider, defaults={"circuit_type": circuit_type, "status": self.status}
        )[0]
        NautobotCircuitTermination.create(
            adapter=self.adapter,
            ids={"name": f"CID-1__Telco__{side}", "termination_side": side, "circuit_id": "CID-1"},
            attrs={
                "termination_type": "Location",
                "location": "HQ",
                "cross_connect_id": "",
                "patch_panel_or_ports": "",
                "description": "",
                "upstream_speed_kbps": None,
                "port_speed_kbps": None,
                "system_of_record": "Bootstrap",
                **extra_attrs,
            },
        )
        return CircuitTermination.objects.get(circuit=circuit, term_side=side)

    def test_circuit_termination_create_without_tags(self):
        """A Circuit Termination without Tags is created."""
        self.assertEqual(list(self._create_circuit_termination("A").tags.all()), [])

    def test_circuit_termination_create_with_tags(self):
        """A Circuit Termination with Tags is created with them."""
        self.assertEqual(list(self._create_circuit_termination("Z", tags=["Bootstrap Tag"]).tags.all()), [self.tag])
