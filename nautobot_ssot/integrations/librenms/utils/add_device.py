"""SNMP and poller group fields sent when adding a Device to LibreNMS."""

from nautobot.extras.choices import SecretsGroupAccessTypeChoices, SecretsGroupSecretTypeChoices
from nautobot.extras.models import SecretsGroup, SecretsGroupAssociation
from nautobot.extras.secrets.exceptions import SecretError

POLLER_GROUP_CUSTOM_FIELD = "librenms_poller_group"
SNMP_VERSIONS = ("v1", "v2c", "v3")
SNMP_AUTH_LEVELS = ("noAuthNoPriv", "authNoPriv", "authPriv")


class SnmpSettingsError(Exception):
    """Raised when a Device's LibreNMS SNMP settings can't be used."""


def _get_snmp_secret(secrets_group, secret_type, device):
    """Read one SNMP secret from a Secrets Group."""
    try:
        return secrets_group.get_secret_value(
            access_type=SecretsGroupAccessTypeChoices.TYPE_SNMP,
            secret_type=secret_type,
            obj=device,
        )
    except SecretsGroupAssociation.DoesNotExist as err:
        raise SnmpSettingsError(
            f'Secrets Group "{secrets_group.name}" has no secret with access type SNMP and secret type "{secret_type}".'
        ) from err
    except SecretError as err:
        raise SnmpSettingsError(
            f'Could not read the SNMP "{secret_type}" secret from Secrets Group "{secrets_group.name}": {err}'
        ) from err


def get_snmp_settings(device):
    """Build the LibreNMS SNMP fields for a Device from the `librenms.snmp` key in its config context.

    Args:
        device (Device): Nautobot Device being added to LibreNMS.

    Returns:
        dict: Fields for the LibreNMS add device API, or an empty dict when the Device has no SNMP settings.

    Raises:
        SnmpSettingsError: The settings exist but are invalid, or a Secrets Group or secret is missing or can't be read.
    """
    librenms_context = device.get_config_context().get("librenms")
    snmp = librenms_context.get("snmp") if isinstance(librenms_context, dict) else None
    if snmp is None:
        return {}
    if not isinstance(snmp, dict):
        raise SnmpSettingsError("Config context key librenms.snmp must be an object.")

    version = snmp.get("version")
    if version not in SNMP_VERSIONS:
        raise SnmpSettingsError(f'Unsupported SNMP version "{version}". Use v1, v2c or v3.')
    group_name = snmp.get("secrets_group")
    if not group_name:
        raise SnmpSettingsError("Config context key librenms.snmp.secrets_group is not set.")
    try:
        secrets_group = SecretsGroup.objects.get(name=group_name)
    except SecretsGroup.DoesNotExist as err:
        raise SnmpSettingsError(f'Secrets Group "{group_name}" does not exist.') from err

    fields = {"snmpver": version}
    for key in ("port", "transport"):
        if snmp.get(key) is not None:
            fields[key] = snmp[key]

    if version != "v3":
        fields["community"] = _get_snmp_secret(secrets_group, SecretsGroupSecretTypeChoices.TYPE_SECRET, device)
        return fields

    fields.update(_get_v3_settings(snmp, secrets_group, device))
    return fields


def _get_v3_settings(snmp, secrets_group, device):
    """Build the SNMPv3 auth and privacy fields for a Device."""
    authlevel = snmp.get("authlevel", "authPriv")
    if authlevel not in SNMP_AUTH_LEVELS:
        raise SnmpSettingsError(f'Unsupported SNMP authlevel "{authlevel}". Use noAuthNoPriv, authNoPriv or authPriv.')
    fields = {
        "authlevel": authlevel,
        "authname": _get_snmp_secret(secrets_group, SecretsGroupSecretTypeChoices.TYPE_USERNAME, device),
    }
    if authlevel in ("authNoPriv", "authPriv"):
        fields["authpass"] = _get_snmp_secret(secrets_group, SecretsGroupSecretTypeChoices.TYPE_AUTHKEY, device)
        if snmp.get("authalgo"):
            fields["authalgo"] = snmp["authalgo"]
    if authlevel == "authPriv":
        fields["cryptopass"] = _get_snmp_secret(secrets_group, SecretsGroupSecretTypeChoices.TYPE_PRIVKEY, device)
        if snmp.get("cryptoalgo"):
            fields["cryptoalgo"] = snmp["cryptoalgo"]
    return fields


def get_poller_group(device, default=None):
    """Return the LibreNMS poller group ID for a Device.

    The value of the Device's `librenms_poller_group` custom field is used first. If the custom field is empty, or
    there is no Device, `default` is returned.
    """
    if device is not None:
        value = device.custom_field_data.get(POLLER_GROUP_CUSTOM_FIELD)
        if value is not None:
            return value
    return default
