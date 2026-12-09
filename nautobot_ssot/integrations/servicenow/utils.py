"""Utility/helper functions for nautobot-ssot-servicenow."""

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from nautobot.extras.choices import SecretsGroupAccessTypeChoices, SecretsGroupSecretTypeChoices

from .exceptions import ServiceNowAuthenticationError
from .models import SSOTServiceNowConfig

# Each credential, the `PLUGINS_CONFIG` key that can supply it, and the REST secret type that holds it in a
# SecretsGroup. Only the credentials of the chosen authentication method need to be present.
CREDENTIALS = (
    ("username", "servicenow_username", SecretsGroupSecretTypeChoices.TYPE_USERNAME),
    ("password", "servicenow_password", SecretsGroupSecretTypeChoices.TYPE_PASSWORD),
    ("client_id", "servicenow_client_id", SecretsGroupSecretTypeChoices.TYPE_KEY),
    ("client_secret", "servicenow_client_secret", SecretsGroupSecretTypeChoices.TYPE_SECRET),
    ("api_key", "servicenow_api_key", SecretsGroupSecretTypeChoices.TYPE_TOKEN),
)


def _get_secret(secrets_group, secret_type, obj):
    """Read one REST secret from `secrets_group`, or return "" if the group has no secret of that type.

    Raises:
        ServiceNowAuthenticationError: If the group has a secret of that type but its value cannot be read.
            Treating it as absent would let the authentication method change without notice.
    """
    if secrets_group is None:
        return ""
    try:
        return secrets_group.get_secret_value(SecretsGroupAccessTypeChoices.TYPE_REST, secret_type, obj=obj)
    except ObjectDoesNotExist:
        return ""
    except Exception as exc:  # pylint: disable=broad-except
        raise ServiceNowAuthenticationError(
            f"Unable to read the REST {secret_type} secret from Secrets Group {secrets_group}: {exc}"
        ) from exc


def get_servicenow_parameters(external_integration=None):
    """Get the instance, credentials and TLS verification setting for connecting to ServiceNow.

    Args:
        external_integration (ExternalIntegration): If given, the instance is its `remote_url`, the credentials
            come from its SecretsGroup, and its `verify_ssl` and `ca_file_path` control TLS verification.
            Otherwise the `PLUGINS_CONFIG` settings are used, falling back to the ServiceNow app configuration.

    Returns:
        dict: `instance`, `username`, `password`, `client_id`, `client_secret`, `api_key` and `verify`.
    """
    if external_integration is not None:
        result = {"instance": external_integration.remote_url}
        for name, _, secret_type in CREDENTIALS:
            result[name] = _get_secret(external_integration.secrets_group, secret_type, external_integration)
        result["verify"] = (external_integration.ca_file_path or True) if external_integration.verify_ssl else False
        return result

    db_config = SSOTServiceNowConfig.load()
    settings_config = settings.PLUGINS_CONFIG.get("nautobot_ssot", {})
    result = {
        "instance": settings_config.get("servicenow_instance", "") or db_config.servicenow_instance,
        "verify": True,
    }
    for name, setting, secret_type in CREDENTIALS:
        result[name] = settings_config.get(setting, "") or _get_secret(
            db_config.servicenow_secrets, secret_type, db_config
        )
    return result
