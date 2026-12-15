"""Tests for skipping Bootstrap Circuit Terminations whose referenced objects are missing (GitHub issue #1466)."""

from unittest.mock import MagicMock

from django.contrib.contenttypes.models import ContentType
from nautobot.apps.testing import TestCase
from nautobot.circuits.models import Circuit, CircuitTermination, CircuitType, Provider, ProviderNetwork
from nautobot.dcim.models import Location, LocationType
from nautobot.extras.choices import CustomFieldTypeChoices
from nautobot.extras.models import CustomField, Status

from nautobot_ssot.integrations.bootstrap.diffsync.adapters.nautobot import NautobotAdapter
from nautobot_ssot.integrations.bootstrap.diffsync.models.nautobot import NautobotCircuitTermination


class TestNautobotCircuitTerminationMissingReferences(TestCase):
    """Verify a Circuit Termination with a missing reference is skipped with a warning instead of failing."""

    @classmethod
    def setUpTestData(cls):
        """Create the custom fields, a Provider, a Circuit, a Provider Network and a Location."""
        content_type = ContentType.objects.get_for_model(CircuitTermination)
        for key, field_type, label in (
            ("system_of_record", CustomFieldTypeChoices.TYPE_TEXT, "System of Record"),
            ("last_synced_from_sor", CustomFieldTypeChoices.TYPE_DATE, "Last sync from System of Record"),
        ):
            custom_field, _ = CustomField.objects.get_or_create(key=key, defaults={"type": field_type, "label": label})
            custom_field.content_types.add(content_type)
        status = Status.objects.get_or_create(name="Active")[0]
        status.content_types.add(
            ContentType.objects.get_for_model(Circuit), ContentType.objects.get_for_model(Location)
        )
        provider = Provider.objects.create(name="Telco")
        ProviderNetwork.objects.create(name="Backbone", provider=provider)
        circuit_type = CircuitType.objects.create(name="Internet")
        Circuit.objects.create(cid="CID-1", provider=provider, circuit_type=circuit_type, status=status)
        site_type = LocationType.objects.get_or_create(name="Site")[0]
        site_type.content_types.add(content_type)
        Location.objects.create(name="HQ", location_type=site_type, status=status)

    def setUp(self):
        """Create a Nautobot adapter with a mocked job."""
        job = MagicMock()
        job.debug = False
        self.adapter = NautobotAdapter(job=job, sync=None)

    def _create(self, name="CID-1__Telco__A", **attrs):
        side = name.rsplit("__", 1)[1]
        return NautobotCircuitTermination.create(
            adapter=self.adapter,
            ids={"name": name, "termination_side": side, "circuit_id": name.split("__", 1)[0]},
            attrs={
                "termination_type": "Location",
                "location": "HQ",
                "provider_network": None,
                "cross_connect_id": "",
                "patch_panel_or_ports": "",
                "description": "",
                "upstream_speed_kbps": None,
                "port_speed_kbps": None,
                "system_of_record": "Bootstrap",
                **attrs,
            },
        )

    def _assert_skipped(self, result, warning):
        self.assertIsNone(result)
        self.assertFalse(CircuitTermination.objects.exists())
        self.adapter.job.logger.warning.assert_called_once_with(warning)

    def test_missing_provider_is_skipped(self):
        self._assert_skipped(
            self._create(name="CID-1__Nobody__A"), "Provider Nobody does not exist in Nautobot. Please create it."
        )

    def test_missing_circuit_is_skipped(self):
        self._assert_skipped(
            self._create(name="CID-404__Telco__A"), "Circuit CID-404 does not exist in Nautobot. Please create it."
        )

    def test_missing_location_is_skipped(self):
        self._assert_skipped(
            self._create(location="Nowhere"), "Location Nowhere does not exist in Nautobot. Please create it."
        )

    def test_missing_provider_network_is_skipped(self):
        self._assert_skipped(
            self._create(termination_type="Provider Network", provider_network="Nowhere"),
            "ProviderNetwork Nowhere does not exist in Nautobot. Please create it.",
        )

    def test_unknown_termination_type_is_skipped(self):
        self._assert_skipped(
            self._create(termination_type="Cloud"),
            "CircuitTermination CID-1__Telco__A has unknown termination type Cloud; "
            "expected Location or Provider Network.",
        )

    def test_location_termination_is_created(self):
        self.assertIsNotNone(self._create())
        self.assertEqual(CircuitTermination.objects.get(term_side="A").location.name, "HQ")

    def test_provider_network_termination_is_created(self):
        self.assertIsNotNone(
            self._create(name="CID-1__Telco__Z", termination_type="Provider Network", provider_network="Backbone")
        )
        self.assertEqual(CircuitTermination.objects.get(term_side="Z").provider_network.name, "Backbone")
