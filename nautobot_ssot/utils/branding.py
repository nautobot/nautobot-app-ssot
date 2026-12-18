"""The name and logo of the Nautobot this App runs in, as its custom branding sets them."""

from django.conf import settings

# The name a Nautobot without custom branding goes by, and the one Syncs recorded before any branding was set carry.
DEFAULT_NAUTOBOT_NAME = "Nautobot"


def nautobot_name() -> str:
    """Return the name this Nautobot is branded with: `Nautobot` unless `BRANDING_TITLE` sets another."""
    return settings.BRANDING_TITLE


def nautobot_logo() -> str:
    """Return the URL of this Nautobot's logo: the one `BRANDING_FILEPATHS` sets, else the stock Nautobot logo."""
    # Imported here rather than at the top, as the template helpers load models this module must not wait on.
    from nautobot.core.templatetags.helpers import custom_branding_or_static  # pylint: disable=import-outside-toplevel

    return custom_branding_or_static("logo", "img/nautobot_logo.png")


def is_nautobot(system_name: str) -> bool:
    """Return whether the source or target of a Sync is this Nautobot.

    A Sync recorded before custom branding was set names it `Nautobot`, so that name counts as well as the
    current one.
    """
    return system_name in (DEFAULT_NAUTOBOT_NAME, nautobot_name())
