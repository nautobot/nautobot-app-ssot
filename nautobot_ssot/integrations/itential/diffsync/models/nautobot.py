"""Itential SSoT Nautobot models."""

from typing import Optional

from nautobot_ssot.integrations.itential.diffsync.models import base


class NautobotAnsibleDeviceModel(base.BaseAnsibleDeviceDiffsyncModel):
    """Nautobot => Itential Ansible Device DiffSyncModel."""

    # Not a DiffSync attribute, so the values never appear in a diff; only `credentials_fingerprint` is compared.
    credentials: Optional[dict] = None

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create device in Nautobot.."""
        raise NotImplementedError

    def update(self, attrs):
        """Update device in Nautobot."""
        raise NotImplementedError

    def delete(self):
        """Delete device in Nautobot."""
        raise NotImplementedError


class NautobotDefaultAnsibleGroupModel(base.BaseAnsibleDefaultGroupDiffsyncModel):
    """Nautobot => Itential Default Ansible Group DiffsyncModel."""

    # Not a DiffSync attribute, so the values never appear in a diff; only `credentials_fingerprint` is compared.
    credentials: Optional[dict] = None

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create default group in Nautobot.."""
        raise NotImplementedError

    def update(self, attrs):
        """Update default group in Nautobot."""
        raise NotImplementedError

    def delete(self):
        """Delete default group in Nautobot."""
        raise NotImplementedError
