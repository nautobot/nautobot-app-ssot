"""Django API serializers for nautobot_ssot app."""

from nautobot.apps.api import NautobotModelSerializer

from nautobot_ssot import models

# Nautobot finds a model's serializer by name in this module, for change logging, CSV export and `?depth=`.
from nautobot_ssot.integrations.proxmox.api.serializers import SSOTProxmoxConfigSerializer


class SyncSerializer(NautobotModelSerializer):  # pylint: disable=too-many-ancestors
    """Sync Serializer."""

    class Meta:
        """Meta attributes."""

        model = models.Sync
        fields = "__all__"


class SyncLogEntrySerializer(NautobotModelSerializer):  # pylint: disable=too-many-ancestors
    """SyncLogEntry Serializer."""

    class Meta:
        """Meta attributes."""

        model = models.SyncLogEntry
        fields = "__all__"


__all__ = (
    "SSOTProxmoxConfigSerializer",
    "SyncLogEntrySerializer",
    "SyncSerializer",
)
