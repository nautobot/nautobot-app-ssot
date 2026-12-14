"""Itential SSoT utilities."""

import json
from typing import Optional, Tuple

from django.utils.crypto import salted_hmac

CREDENTIAL_VARIABLES = ("ansible_username", "ansible_password")


def split_credentials(variables: Optional[dict]) -> Tuple[dict, dict, Optional[str]]:
    """Separate the credentials from a set of Ansible variables.

    Credentials must not be compared as plain DiffSync attributes, because the calculated diff is stored in the
    database and shown to users. The returned fingerprint is compared instead, so a credential change is still
    detected. It is keyed with the Nautobot `SECRET_KEY`, so the credentials cannot be guessed from it.

    Args:
        variables (dict, optional): Ansible variables, which may include credentials.

    Returns:
        tuple: The variables without credentials, the credentials, and the credentials fingerprint (`None` when there
            are no credentials).
    """
    variables = dict(variables or {})
    credentials = {key: variables.pop(key) for key in CREDENTIAL_VARIABLES if key in variables}
    if not credentials:
        return variables, credentials, None
    fingerprint = salted_hmac(
        "nautobot_ssot.itential.credentials", json.dumps(credentials, sort_keys=True), algorithm="sha256"
    ).hexdigest()
    return variables, credentials, fingerprint
