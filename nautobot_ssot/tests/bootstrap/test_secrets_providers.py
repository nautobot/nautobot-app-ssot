"""Tests for Bootstrap Secrets using any installed secrets provider (GitHub issue #976)."""

from unittest.mock import MagicMock, patch

from django import forms
from django.contrib.contenttypes.models import ContentType
from nautobot.apps.testing import TestCase
from nautobot.extras.choices import CustomFieldTypeChoices
from nautobot.extras.models import CustomField, Secret
from nautobot.extras.registry import registry
from nautobot.extras.secrets import SecretsProvider

from nautobot_ssot.integrations.bootstrap.diffsync.adapters.bootstrap import BootstrapAdapter
from nautobot_ssot.integrations.bootstrap.diffsync.adapters.nautobot import NautobotAdapter
from nautobot_ssot.integrations.bootstrap.diffsync.models.nautobot import NautobotSecret


class VaultSecretsProvider(SecretsProvider):
    """Stand-in for a secrets provider added by another app."""

    slug = "custom-vault"
    name = "Custom Vault"

    class ParametersForm(forms.Form):
        """Parameters for the custom provider."""

        secret_path = forms.CharField(required=True)
        key = forms.CharField(required=False)

    @classmethod
    def get_value_for_secret(cls, secret, obj=None, **kwargs):
        """Return a fixed value."""
        return "value"


def _mock_job():
    job = MagicMock()
    job.debug = False
    job.data_source = "Bootstrap"
    return job


@patch.dict(registry["secrets_providers"], {VaultSecretsProvider.slug: VaultSecretsProvider})
class TestBootstrapSecretsProviders(TestCase):
    """Verify Secrets load with any installed provider and keep that provider's parameters."""

    @classmethod
    def setUpTestData(cls):
        """Create the custom fields the Bootstrap Secret model sets."""
        content_type = ContentType.objects.get_for_model(Secret)
        for key, field_type, label in (
            ("system_of_record", CustomFieldTypeChoices.TYPE_TEXT, "System of Record"),
            ("last_synced_from_sor", CustomFieldTypeChoices.TYPE_DATE, "Last sync from System of Record"),
        ):
            custom_field, _ = CustomField.objects.get_or_create(key=key, defaults={"type": field_type, "label": label})
            custom_field.content_types.add(content_type)

    def setUp(self):
        """Create a Bootstrap adapter with no branch overrides."""
        self.adapter = BootstrapAdapter(job=_mock_job(), sync=None, client=MagicMock())
        self.adapter.branch_vars = {}

    def _load(self, provider, parameters):
        self.adapter.load_secret({"name": "Token", "provider": provider, "parameters": parameters})
        return self.adapter.get_all("secret")

    def test_environment_variable_secret_drops_blank_path(self):
        (secret,) = self._load("environment-variable", {"variable": "TOKEN", "path": None})
        self.assertEqual(secret.parameters, {"variable": "TOKEN"})

    def test_text_file_secret_stores_path(self):
        (secret,) = self._load("text-file", {"variable": "", "path": "/run/secrets/token"})
        self.assertEqual(secret.parameters, {"path": "/run/secrets/token"})

    def test_custom_provider_secret_keeps_its_parameters(self):
        (secret,) = self._load("custom-vault", {"secret_path": "network/token", "key": "value"})
        self.assertEqual(secret.provider, "custom-vault")
        self.assertEqual(secret.parameters, {"secret_path": "network/token", "key": "value"})

    def test_unknown_provider_is_skipped(self):
        self.assertEqual(self._load("not-installed", {"variable": "TOKEN"}), [])
        self.adapter.job.logger.warning.assert_called_once_with(
            "Secret Token uses secrets provider not-installed, which is not installed in Nautobot; skipping it."
        )

    def test_invalid_parameters_are_skipped(self):
        self.assertEqual(self._load("custom-vault", {"key": "value"}), [])
        self.adapter.job.logger.warning.assert_called_once_with(
            "Secret Token has invalid parameters for secrets provider custom-vault "
            "(secret_path: This field is required.); skipping it."
        )

    def test_form_wide_errors_have_no_field_name(self):
        self.assertEqual(self._load("text-file", {"path": "relative/token"}), [])
        self.adapter.job.logger.warning.assert_called_once_with(
            "Secret Token has invalid parameters for secrets provider text-file "
            "(Path must be an absolute path, not a relative one); skipping it."
        )

    def test_missing_parameters_are_skipped(self):
        self.adapter.load_secret({"name": "Token", "provider": "environment-variable"})
        self.assertEqual(self.adapter.get_all("secret"), [])

    def test_existing_environment_variable_secret_has_no_diff(self):
        Secret.objects.create(
            name="Token",
            provider="environment-variable",
            parameters={"variable": "TOKEN"},
            _custom_field_data={"system_of_record": "Bootstrap"},
        )
        nautobot_adapter = NautobotAdapter(job=_mock_job(), sync=None)
        nautobot_adapter.load_secret()
        self._load("environment-variable", {"variable": "TOKEN", "path": None})
        self.assertFalse(nautobot_adapter.diff_from(self.adapter).has_diffs())

    def test_update_replaces_text_file_parameters(self):
        secret = Secret.objects.create(
            name="Token", provider="text-file", parameters={"variable": "/run/secrets/token"}
        )
        model = NautobotSecret(
            name="Token",
            provider="text-file",
            parameters={"variable": "/run/secrets/token"},
            system_of_record="Bootstrap",
            uuid=secret.id,
        )
        model.adapter = NautobotAdapter(job=_mock_job(), sync=None)
        model.update({"parameters": {"path": "/run/secrets/token"}})
        secret.refresh_from_db()
        self.assertEqual(secret.parameters, {"path": "/run/secrets/token"})
