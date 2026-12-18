"""Models implementation for SSOT Proxmox VE."""

import urllib.parse

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import models

try:
    from nautobot.apps.constants import CHARFIELD_MAX_LENGTH
except ImportError:
    CHARFIELD_MAX_LENGTH = 255

from nautobot.core.models.generics import PrimaryModel
from nautobot.dcim.choices import InterfaceTypeChoices
from nautobot.dcim.models import Device
from nautobot.extras.choices import (
    SecretsGroupAccessTypeChoices,
    SecretsGroupSecretTypeChoices,
)
from nautobot.extras.models import SecretsGroupAssociation
from nautobot.extras.models.statuses import Status
from nautobot.extras.secrets.exceptions import SecretError
from nautobot.ipam.models import IPAddress, get_default_namespace_pk
from nautobot.virtualization.models import VirtualMachine

from nautobot_ssot.integrations.proxmox.choices import PrimaryIpSortByChoices
from nautobot_ssot.integrations.proxmox.constants import NODE_INTERFACE_TYPE_MAP

HTTPS_URL_ERROR = "Use an https:// URL. To accept a self-signed or otherwise invalid certificate, turn off Verify SSL."


def is_https_url(url):
    """Return whether `url` uses `https`, the only scheme the Proxmox VE API serves.

    Args:
        url (Optional[str]): The URL.

    Returns:
        bool: `True` if the URL starts with `https://`.
    """
    return urllib.parse.urlparse((url or "").strip()).scheme == "https"


def _get_default_vm_status_map():
    """Return the default value for `default_vm_status_map`.

    Returns:
        dict[str, str]: Proxmox VE resource status (`/cluster/resources`) to Nautobot Status name.
    """
    return {"running": "Active", "stopped": "Offline", "paused": "Suspended"}


def _get_default_ip_status_map():
    """Return the default value for `default_ip_status_map`.

    Returns:
        dict[str, str]: IP status to Nautobot Status name.
    """
    return {"PREFERRED": "Active", "REMOVED": "Deprecated"}


def _get_default_node_interface_type_map():
    """Return the default value for `default_node_interface_type_map`.

    Returns:
        dict[str, str]: Proxmox VE node interface type (`/nodes/{node}/network`) to Nautobot interface type.
    """
    return dict(NODE_INTERFACE_TYPE_MAP)


def _validate_status_name(field_name, key, value, model):
    """Check that a status map value names an existing Status that can be used on `model`.

    Args:
        field_name (str): Model field being validated, used as the error key.
        key (str): Map key the value belongs to.
        value (str): Status name to look up.
        model (Type[Model]): The model the status is set on, such as `VirtualMachine` or `IPAddress`.

    Raises:
        ValidationError: If the value is not a string, no Status has that name, or the Status is not enabled for
            `model`.
    """
    if not isinstance(value, str):
        raise ValidationError({field_name: f"Value of '{key}' must be a string."})
    if not Status.objects.filter(name=value).exists():
        raise ValidationError({field_name: f"No existing status found for '{value}'."})
    if not Status.objects.get_for_model(model).filter(name=value).exists():
        raise ValidationError(
            {
                field_name: f"Status '{value}' is not enabled for {model._meta.verbose_name_plural}. Add "
                f"{model._meta.verbose_name} to its Content Types, or choose another status."
            }
        )


class SSOTProxmoxConfig(PrimaryModel):  # pylint: disable=too-many-ancestors
    """SSOT Proxmox VE Configuration model."""

    name = models.CharField(max_length=CHARFIELD_MAX_LENGTH, unique=True)
    description = models.CharField(
        max_length=CHARFIELD_MAX_LENGTH,
        blank=True,
    )
    proxmox_instance = models.ForeignKey(
        to="extras.ExternalIntegration",
        on_delete=models.PROTECT,
        verbose_name="Proxmox VE Instance Config",
        help_text="Proxmox VE Instance",
    )
    enable_sync_to_nautobot = models.BooleanField(
        default=True,
        verbose_name="Sync to Nautobot",
        help_text="Enable syncing of data from Proxmox VE to Nautobot.",
    )
    use_clusters = models.BooleanField(
        default=True,
        verbose_name="Use Clusters",
        help_text="Enable use of Clusters. If set to False, all Virtual Machines will be placed in the default cluster.",
    )
    sync_lxc = models.BooleanField(
        default=True,
        verbose_name="Sync LXC Containers",
        help_text="Enable syncing of LXC containers as Virtual Machines (in addition to QEMU VMs).",
    )
    sync_nodes_as_devices = models.BooleanField(
        default=True,
        verbose_name="Sync Nodes as Devices",
        help_text="Model Proxmox VE nodes as Nautobot Devices and link Virtual Machines to their host.",
    )
    sync_proxmox_tags = models.BooleanField(
        default=True,
        verbose_name="Sync Proxmox VE Tags",
        help_text="Enable syncing of Proxmox VE tags on VMs to Nautobot VMs as Tags.",
    )
    default_ssot_tag = models.ForeignKey(
        to="extras.Tag",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="SSoT Tag",
        help_text="Tag applied to every object synced from Proxmox VE, for visibility in the Nautobot UI. It does "
        "not affect which objects this integration manages; that is decided by the 'last_synced_from_proxmox_on' "
        "custom field. If the tag is deleted, this field is cleared and the sync applies the built-in "
        "'SSoT Synced from Proxmox' tag.",
    )
    default_vm_status_map = models.JSONField(default=_get_default_vm_status_map, encoder=DjangoJSONEncoder)
    default_ip_status_map = models.JSONField(default=_get_default_ip_status_map, encoder=DjangoJSONEncoder, blank=True)
    default_node_interface_type_map = models.JSONField(
        default=_get_default_node_interface_type_map, encoder=DjangoJSONEncoder, blank=True
    )
    # Same field definitions as the vSphere config model.
    # pylint: disable=duplicate-code
    primary_ip_sort_by = models.CharField(
        max_length=CHARFIELD_MAX_LENGTH,
        default=PrimaryIpSortByChoices.LOWEST,
        choices=PrimaryIpSortByChoices,
        verbose_name="Primary IP Sort Logic",
        help_text="Choose what logic to use to determine Virtual Machine primary IP.",
    )
    default_ignore_link_local = models.BooleanField(
        default=True,
        verbose_name="Ignore Link Local",
        help_text="Ignore link-local (and APIPA) addresses on Virtual Machine and node interfaces.",
    )
    job_enabled = models.BooleanField(
        default=False,
        verbose_name="Enabled for Sync Job",
        help_text="Enable use of this configuration in the sync jobs.",
    )
    # pylint: enable=duplicate-code
    default_clustergroup_name = models.CharField(
        max_length=CHARFIELD_MAX_LENGTH,
        verbose_name="Default Cluster Group Name",
        default="Proxmox VE Default Cluster Group",
    )
    default_cluster_name = models.CharField(
        max_length=CHARFIELD_MAX_LENGTH, verbose_name="Default Cluster Name", default="Proxmox VE Default Cluster"
    )
    default_cluster_type = models.ForeignKey(
        to="virtualization.ClusterType",
        on_delete=models.PROTECT,
        verbose_name="Default Cluster Type",
    )
    default_location = models.ForeignKey(
        to="dcim.Location",
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        verbose_name="Default Location",
        help_text="Location assigned to Devices created for Proxmox VE nodes. Required when Sync Nodes as Devices is on.",
    )
    default_tenant = models.ForeignKey(
        to="tenancy.Tenant",
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        verbose_name="Default Tenant",
        help_text="Tenant assigned to node Devices and Virtual Machines. When empty, the sync does not change their tenant.",
    )
    default_device_type = models.ForeignKey(
        to="dcim.DeviceType",
        on_delete=models.PROTECT,
        verbose_name="Default Node Device Type",
        help_text="DeviceType assigned to Devices created for Proxmox VE nodes.",
    )
    default_device_role = models.ForeignKey(
        to="extras.Role",
        on_delete=models.PROTECT,
        verbose_name="Default Node Device Role",
        help_text="Role assigned to Devices created for Proxmox VE nodes.",
    )
    node_namespace = models.ForeignKey(
        to="ipam.Namespace",
        on_delete=models.PROTECT,
        default=get_default_namespace_pk,
        related_name="+",
        verbose_name="Node Namespace",
        help_text="Namespace for the Prefixes and IP addresses of Proxmox VE nodes.",
    )
    vm_namespace = models.ForeignKey(
        to="ipam.Namespace",
        on_delete=models.PROTECT,
        default=get_default_namespace_pk,
        related_name="+",
        verbose_name="VM Namespace",
        help_text="Namespace for the Prefixes and IP addresses of Virtual Machines and containers.",
    )
    is_saved_view_model = False
    is_dynamic_group_associable_model = False
    is_metadata_associable_model = False
    is_contact_associable_model = False
    is_data_compliance_model = False

    class Meta:
        """Meta class for SSOTProxmoxConfig."""

        verbose_name = "SSOT Proxmox VE Config"
        verbose_name_plural = "SSOT Proxmox VE Configs"

    def __str__(self):
        """Return the config name."""
        return self.name

    def _clean_default_vm_status_map(self):
        """Validate the default_vm_status_map field.

        Raises:
            ValidationError: If the map is not a non-empty dict of existing Status names.
        """
        if not isinstance(self.default_vm_status_map, dict):
            raise ValidationError({"default_vm_status_map": "Virtual Machine status map must be a dict."})

        if not self.default_vm_status_map:
            raise ValidationError({"default_vm_status_map": "Virtual Machine status map must not be empty."})

        for key, value in self.default_vm_status_map.items():
            _validate_status_name("default_vm_status_map", key, value, VirtualMachine)

    def _clean_default_ip_status_map(self):
        """Validate the default_ip_status_map field.

        Raises:
            ValidationError: If the map is not a dict with exactly the required keys and existing Status names.
        """
        if not isinstance(self.default_ip_status_map, dict):
            raise ValidationError({"default_ip_status_map": "IP status map must be a dict."})

        required_keys = {"PREFERRED", "REMOVED"}
        if set(self.default_ip_status_map) != required_keys:
            raise ValidationError(
                {"default_ip_status_map": f"IP status map keys must be exactly: {', '.join(sorted(required_keys))}."}
            )

        for key, value in self.default_ip_status_map.items():
            _validate_status_name("default_ip_status_map", key, value, IPAddress)

    def _clean_default_node_interface_type_map(self):
        """Validate the default_node_interface_type_map field.

        Raises:
            ValidationError: If the map is not a dict of known Proxmox types to valid Nautobot interface types.
        """
        # An empty value is allowed; the sync falls back to the built-in default map.
        if not self.default_node_interface_type_map:
            return

        if not isinstance(self.default_node_interface_type_map, dict):
            raise ValidationError({"default_node_interface_type_map": "Node interface type map must be a dict."})

        allowed_keys = set(NODE_INTERFACE_TYPE_MAP)
        valid_types = set(InterfaceTypeChoices.values())
        for key, value in self.default_node_interface_type_map.items():
            if key not in allowed_keys:
                raise ValidationError(
                    {
                        "default_node_interface_type_map": f"Unknown Proxmox interface type '{key}'. "
                        f"Allowed keys: {', '.join(sorted(allowed_keys))}."
                    }
                )
            # A list or object value can't be looked up in a set, so the type is checked first.
            if not isinstance(value, str) or value not in valid_types:
                raise ValidationError(
                    {"default_node_interface_type_map": f"'{value}' is not a valid Nautobot interface type."}
                )

    def _clean_proxmox_instance(self):
        """Validate the proxmox_instance field.

        The SecretsGroup must contain a REST Username secret (Token ID, `user@realm!tokenid`) and a REST Token secret.

        Raises:
            ValidationError: If the URL does not use `https`, the SecretsGroup or either secret is missing, or a
                secret's value cannot be read.
        """
        if not self.proxmox_instance_id:
            # Django reports the missing required field itself.
            return
        if not is_https_url(self.proxmox_instance.remote_url):
            raise ValidationError(
                {"proxmox_instance": f"The Proxmox VE instance's Remote URL is invalid. {HTTPS_URL_ERROR}"}
            )
        if not self.proxmox_instance.secrets_group:
            raise ValidationError({"proxmox_instance": "Proxmox VE instance must have Secrets group assigned."})
        secrets_group = self.proxmox_instance.secrets_group
        for secret_type, label, contents in (
            (SecretsGroupSecretTypeChoices.TYPE_USERNAME, "Username", "API Token ID (user@realm!tokenid)"),
            (SecretsGroupSecretTypeChoices.TYPE_TOKEN, "Token", "API Token Secret"),
        ):
            try:
                secrets_group.get_secret_value(
                    access_type=SecretsGroupAccessTypeChoices.TYPE_REST, secret_type=secret_type
                )
            except SecretsGroupAssociation.DoesNotExist as error:
                raise ValidationError(
                    {
                        "proxmox_instance": "Secrets group for the Proxmox VE instance must have a secret with type "
                        f"{label} and access type REST that contains the {contents}."
                    }
                ) from error
            except SecretError as error:
                raise ValidationError(
                    {
                        "proxmox_instance": f"The REST {label} secret ({contents}) in Secrets group {secrets_group} "
                        f"could not be read: {error.message}"
                    }
                ) from error

    def clean(self):
        """Validate the config."""
        super().clean()
        self._clean_proxmox_instance()
        if self.sync_nodes_as_devices and not self.default_location_id:
            raise ValidationError(
                {"default_location": "A Default Location is required when Sync Nodes as Devices is on."}
            )
        device_ct = ContentType.objects.get_for_model(Device)
        if (
            self.sync_nodes_as_devices
            and not self.default_location.location_type.content_types.filter(pk=device_ct.pk).exists()
        ):
            raise ValidationError(
                {
                    "default_location": f"The Location Type of '{self.default_location}' doesn't allow Devices. "
                    "Choose a Location whose type allows Devices, or turn off Sync Nodes as Devices."
                }
            )
        self._clean_default_vm_status_map()
        self._clean_default_ip_status_map()
        self._clean_default_node_interface_type_map()
