"""Itential SSoT models."""

from nautobot_ssot.integrations.itential.diffsync.models import base


def _variables_with_credentials(adapter, model_type, unique_id, variables):
    """Return the variables to send to Automation Gateway, with the credentials from the Nautobot source model."""
    source = adapter.job.source_adapter.get(model_type, unique_id)
    return {**(variables or {}), **(source.credentials or {})}


class ItentialAnsibleDeviceModel(base.BaseAnsibleDeviceDiffsyncModel):
    """Itential Ansible Device DiffSyncModel."""

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create device in Automation Gateway."""
        variables = _variables_with_credentials(
            adapter, cls.get_type(), cls.create_unique_id(**ids), attrs.get("variables")
        )
        adapter.api_client.create_device(device_name=ids.get("name"), variables=variables)
        adapter.api_client.add_device_to_group(group_name="all", device_name=ids.get("name"))
        return super().create(ids=ids, adapter=adapter, attrs=attrs)

    def delete(self):
        """Delete device in Automation Gateway."""
        self.adapter.api_client.delete_device_from_group(group_name="all", device_name=self.name)
        self.adapter.api_client.delete_device(device_name=self.name)
        return super().delete()

    def update(self, attrs):
        """Update device in Automation Gateway."""
        variables = _variables_with_credentials(
            self.adapter, self.get_type(), self.get_unique_id(), attrs.get("variables", self.variables)
        )
        self.adapter.api_client.update_device(device_name=self.name, variables=variables)
        return super().update(attrs)


class ItentialDefaultAnsibleGroupModel(base.BaseAnsibleDefaultGroupDiffsyncModel):
    """Itential Default Ansible Group DiffsyncModel."""

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create default group in Automation Gateway."""
        variables = _variables_with_credentials(
            adapter, cls.get_type(), cls.create_unique_id(**ids), attrs.get("variables")
        )
        adapter.api_client.create_group(group_name=ids.get("name"), variables=variables)
        return super().create(ids=ids, adapter=adapter, attrs=attrs)

    def update(self, attrs):
        """Update default group in Automation Gateway."""
        variables = _variables_with_credentials(
            self.adapter, self.get_type(), self.get_unique_id(), attrs.get("variables", self.variables)
        )
        self.adapter.api_client.update_device(device_name=self.name, variables=variables)
        return super().update(attrs)

    def delete(self):
        """Delete default group in Automation Gateway."""
        raise NotImplementedError
