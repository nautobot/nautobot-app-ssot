"""Forms implementation for SSOT Proxmox VE."""

from django import forms
from nautobot.apps.forms import JSONField, StaticSelect2
from nautobot.dcim.models import DeviceType
from nautobot.extras.forms import NautobotFilterForm, NautobotModelForm
from nautobot.extras.models import Role, SecretsGroup, Tag
from nautobot.virtualization.models import ClusterType

from nautobot_ssot.integrations.proxmox.choices import PrimaryIpSortByChoices
from nautobot_ssot.integrations.proxmox.constants import (
    CLUSTER_TYPE_NAME,
    NODE_DEVICE_ROLE_NAME,
    NODE_DEVICE_TYPE_NAME,
    NODE_MANUFACTURER_NAME,
    SSOT_TAG_NAME,
)
from nautobot_ssot.integrations.proxmox.models import HTTPS_URL_ERROR, SSOTProxmoxConfig, is_https_url


class SSOTProxmoxConfigForm(NautobotModelForm):  # pylint: disable=too-many-ancestors
    """SSOTProxmoxConfig creation/edit form."""

    default_vm_status_map = JSONField(
        required=True,
        label="Virtual Machine Status Map",
        help_text="Maps Proxmox VE Virtual Machine statuses to Nautobot statuses.",
    )
    default_ip_status_map = JSONField(
        required=True,
        label="IP Status Map",
        help_text="Maps IP statuses to Nautobot statuses for the IP addresses of VMs and nodes.",
    )
    default_node_interface_type_map = JSONField(
        required=False,
        label="Node Interface Type Map",
        help_text="Maps Proxmox VE node interface types (eth, bond, bridge, vlan, ...) to Nautobot interface types.",
    )
    primary_ip_sort_by = forms.ChoiceField(
        choices=PrimaryIpSortByChoices,
        required=True,
        label="Primary IP Sort Logic",
        widget=StaticSelect2(),
    )
    proxmox_secrets_group = forms.ModelChoiceField(
        queryset=SecretsGroup.objects.all(),
        required=True,
        label="Secrets Group",
        help_text="Existing Secrets Group that contains the REST Username (Token ID) and REST Token "
        "(Token Secret) associations for the Proxmox VE instance.",
    )
    proxmox_remote_url = forms.CharField(
        required=True,
        label="Remote URL",
        help_text="Base URL of the Proxmox VE instance, e.g. https://pve.example.com:8006",
    )
    proxmox_verify_ssl = forms.BooleanField(
        required=False,
        label="Verify SSL",
        help_text="Verify the Proxmox VE instance's SSL certificate.",
    )
    proxmox_timeout = forms.IntegerField(
        required=False,
        initial=30,
        label="Timeout (seconds)",
        help_text="Request timeout, in seconds, for calls to the Proxmox VE instance.",
    )

    class Meta:
        """Meta attributes for the SSOTProxmoxConfigForm class."""

        model = SSOTProxmoxConfig
        fields = "__all__"

    # The requesting user; changing the ExternalIntegration needs their `extras.change_externalintegration` permission.
    user = None

    # These fields are saved on the selected ExternalIntegration, not on the config. They're shown only on the Edit
    # form.
    integration_fields = ("proxmox_secrets_group", "proxmox_remote_url", "proxmox_verify_ssl", "proxmox_timeout")

    def __init__(self, *args, user=None, **kwargs):
        """Populate the Proxmox instance pass-through fields from the related ExternalIntegration.

        Args:
            *args: Positional arguments for `NautobotModelForm`.
            user (Optional[User]): The requesting user. Defaults to the class's `user`.
            **kwargs: Keyword arguments for `NautobotModelForm`.
        """
        super().__init__(*args, **kwargs)
        if user is not None:
            self.user = user
        instance = getattr(self.instance, "proxmox_instance", None)
        if instance:
            self.fields["proxmox_secrets_group"].initial = instance.secrets_group
            self.fields["proxmox_remote_url"].initial = instance.remote_url
            self.fields["proxmox_verify_ssl"].initial = instance.verify_ssl
            self.fields["proxmox_timeout"].initial = instance.timeout

        if self.instance._state.adding:  # pylint: disable=protected-access
            # A new config uses the selected ExternalIntegration without changing it. The integration's fields can't be
            # filled in before an integration is selected, and saving them empty would overwrite its values, so
            # they're shown only on the Edit form.
            for field_name in self.integration_fields:
                del self.fields[field_name]
            # The UUID pk is set at instantiation, so `pk` can't detect a new instance.
            # Pre-fill the defaults that signals.py creates. `.first()` returns `None` for a missing default, so the form
            # still renders.
            self.fields["default_ssot_tag"].initial = Tag.objects.filter(name=SSOT_TAG_NAME).first()
            self.fields["default_cluster_type"].initial = ClusterType.objects.filter(name=CLUSTER_TYPE_NAME).first()
            self.fields["default_device_type"].initial = DeviceType.objects.filter(
                manufacturer__name=NODE_MANUFACTURER_NAME, model=NODE_DEVICE_TYPE_NAME
            ).first()
            self.fields["default_device_role"].initial = Role.objects.filter(name=NODE_DEVICE_ROLE_NAME).first()

    def clean_proxmox_remote_url(self):
        """Require an `https://` URL, since Proxmox VE serves its API only over HTTPS.

        Returns:
            str: The URL.

        Raises:
            ValidationError: If the URL does not use `https`.
        """
        url = self.cleaned_data["proxmox_remote_url"].strip()
        if not is_https_url(url):
            raise forms.ValidationError(HTTPS_URL_ERROR)
        return url

    def clean(self):
        """Apply the pass-through fields to the selected ExternalIntegration before model validation (Edit form only).

        Done here, not in save(), because full_clean() validates the integration's secrets group next.
        NautobotModelForm's super().clean() returns None, so `self.cleaned_data` is used instead.

        Returns:
            dict: The cleaned form data.
        """
        super().clean()
        integration = self.cleaned_data.get("proxmox_instance")
        if not integration or "proxmox_secrets_group" not in self.fields:
            return self.cleaned_data
        values = {
            "secrets_group": self.cleaned_data.get("proxmox_secrets_group"),
            "remote_url": self.cleaned_data.get("proxmox_remote_url"),
            "verify_ssl": self.cleaned_data.get("proxmox_verify_ssl"),
            "timeout": self.cleaned_data.get("proxmox_timeout") or 30,
        }
        changed = any(getattr(integration, field) != value for field, value in values.items())
        if changed and not (self.user and self.user.has_perm("extras.change_externalintegration", integration)):
            raise forms.ValidationError(
                f"You do not have permission to change the External Integration {integration}. Ask an "
                "administrator to change its Secrets Group, Remote URL, Verify SSL or Timeout, or select another "
                "Proxmox VE instance."
            )
        for field, value in values.items():
            setattr(integration, field, value)
        return self.cleaned_data

    def save(self, commit=True):
        """Save the config and the ExternalIntegration updated in clean().

        Args:
            commit (bool): Whether to save to the database.

        Returns:
            SSOTProxmoxConfig: The saved config.
        """
        config = super().save(commit=commit)
        if commit:
            config.proxmox_instance.validated_save()
        return config


class SSOTProxmoxConfigFilterForm(NautobotFilterForm):  # pylint: disable=too-many-ancestors
    """Filter form for SSOTProxmoxConfig filter searches."""

    model = SSOTProxmoxConfig

    class Meta:
        """Meta attributes for the SSOTProxmoxConfigFilterForm class."""

        model = SSOTProxmoxConfig
        fields = "__all__"
