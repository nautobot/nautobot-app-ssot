"""Proxmox VE SSoT base DiffSync model."""

from collections import defaultdict

from diffsync.exceptions import ObjectCrudException, ObjectNotCreated
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.utils import timezone
from nautobot.dcim.models import Device, Interface
from nautobot.extras.models import MetadataType, ObjectMetadata
from nautobot.extras.models.tags import Tag
from nautobot.ipam.models import IPAddress
from nautobot.virtualization.models import VirtualMachine, VMInterface

from nautobot_ssot.contrib import NautobotModel
from nautobot_ssot.integrations.proxmox.constants import (
    PROXMOX_TAG_METADATA_TYPE,
    SSOT_CUSTOM_FIELD_KEY,
    get_ssot_tag_name,
)


def _proxmox_tag_metadata():
    """Return the ObjectMetadata rows that mark Tags as coming from Proxmox VE.

    Returns:
        QuerySet: The matching ObjectMetadata rows.
    """
    return ObjectMetadata.objects.filter(
        metadata_type__name=PROXMOX_TAG_METADATA_TYPE,
        assigned_object_type=ContentType.objects.get_for_model(Tag),
    )


def proxmox_tags():
    """Return the Tags marked as coming from Proxmox VE.

    Returns:
        QuerySet: The marked Tags.
    """
    return Tag.objects.filter(pk__in=_proxmox_tag_metadata().values_list("assigned_object_id", flat=True))


def mark_proxmox_tag(tag):
    """Mark a Tag as coming from Proxmox VE, so the sync manages it on VMs.

    Args:
        tag (Tag): The Tag to mark.

    Raises:
        ObjectCrudException: If the "Proxmox VE Tag" MetadataType is missing, or the mark cannot be saved.
    """
    if _proxmox_tag_metadata().filter(assigned_object_id=tag.pk).exists():
        return
    try:
        metadata_type = MetadataType.objects.get(name=PROXMOX_TAG_METADATA_TYPE)
    except MetadataType.DoesNotExist as error:
        raise ObjectCrudException(
            f"No MetadataType '{PROXMOX_TAG_METADATA_TYPE}'. Run `nautobot-server post_upgrade` to create it."
        ) from error
    try:
        metadata = ObjectMetadata(metadata_type=metadata_type, assigned_object=tag, scoped_fields=[])
        # The `value` setter validates the value, so the assignment is inside the `try` too.
        metadata.value = True
        metadata.validated_save()
    except ValidationError as error:
        raise ObjectCrudException(f"Could not mark Tag {tag} as a Proxmox VE tag: {error}") from error


class ProxmoxModelDiffSync(NautobotModel):
    """Base model that marks synced objects and passes `config` to the load queryset.

    Devices, node interfaces, Virtual Machines, VM interfaces and IP addresses get the last-synced custom field and the
    SSoT tag.
    """

    @classmethod
    def _update_obj_with_parameters(cls, obj, parameters, adapter):
        """Set the last-synced custom field, update the object with the parameters, then apply the SSoT tag.

        The custom field is set before the parent class saves the object, so setting it needs no extra save.

        Args:
            obj (Any): The Nautobot ORM object to update.
            parameters (dict[str, Any]): The parameters to update the object with.
            adapter (Adapter): The adapter used to look up related objects in the cache.
        """
        synced = isinstance(obj, (Device, Interface, VirtualMachine, VMInterface, IPAddress))
        if synced:
            obj.cf[SSOT_CUSTOM_FIELD_KEY] = timezone.now().date().isoformat()
        super()._update_obj_with_parameters(obj, parameters, adapter)
        if synced:
            tag, _ = Tag.objects.get_or_create(name=get_ssot_tag_name(getattr(adapter, "config", None)))
            obj.tags.add(tag)

    @classmethod
    def _get_queryset(cls, adapter):
        """Return the load queryset with foreign-key fields prefetched.

        Args:
            adapter (NBAdapter): The Nautobot adapter loading the model.

        Returns:
            QuerySet: The prefetched queryset to load the model from.
        """
        available_fields = {field.name for field in cls._model._meta.get_fields()}
        parameter_names = [
            parameter for parameter in list(cls._identifiers) + list(cls._attributes) if parameter in available_fields
        ]
        prefetch_related_parameters = [parameter.split("__")[0] for parameter in parameter_names if "__" in parameter]
        qs = cls.get_queryset(adapter)
        return qs.prefetch_related(*prefetch_related_parameters)

    @classmethod
    def get_queryset(cls, adapter):  # pylint: disable=unused-argument
        """Return the queryset used to load the model.

        Args:
            adapter (NBAdapter): The Nautobot adapter loading the model.

        Returns:
            QuerySet: The queryset to load the model from.
        """
        return cls._model.objects.all()

    @classmethod
    def _create_or_adopt(cls, adapter, ids, attrs, existing):
        """Create the object, or, when `existing` is given, apply the parameters to `existing` instead.

        Args:
            adapter (NBAdapter): The Nautobot sync adapter.
            ids (dict[str, Any]): The natural keys for the object.
            attrs (dict[str, Any]): The attributes to assign to the object.
            existing (Optional[Any]): A Nautobot object that the sync did not create. When it is given, the sync updates
                it instead of creating a new object.

        Returns:
            ProxmoxModelDiffSync: The DiffSync model for the object.

        Raises:
            ObjectNotCreated: If the parameters cannot be applied to `existing`.
        """
        if existing is None:
            return super().create(adapter, ids, attrs)
        try:
            cls._update_obj_with_parameters(existing, {**ids, **attrs}, adapter)
        except ObjectCrudException as error:
            raise ObjectNotCreated(error) from error
        adapter.job.logger.info("Adopted existing %s %s.", existing._meta.verbose_name, existing)
        # Call the DiffSync base `create`, not contrib's `create`, which would create a second object.
        return super(NautobotModel, cls).create(adapter, ids, attrs)

    @classmethod
    def _update_obj_save_first(cls, obj, parameters, adapter):
        """Save the ORM object with `save()` before relationship handling.

        Works around nautobot/nautobot#6738 for objects like Prefix whose validation needs a saved object.

        Args:
            obj (Any): The Nautobot ORM object to save.
            parameters (dict[str, Any]): The parameters to set on the object.
            adapter (Adapter): The adapter used to look up related objects in the cache.

        Raises:
            ObjectCrudException: If saving the object fails.
        """
        relationship_fields = {
            "foreign_keys": defaultdict(dict),
            "many_to_many_fields": defaultdict(list),
            "custom_relationship_foreign_keys": defaultdict(dict),
            "custom_relationship_many_to_many_fields": defaultdict(dict),
        }
        for field, value in parameters.items():
            cls._handle_single_field(field, obj, value, relationship_fields, adapter)

        cls._lookup_and_set_foreign_keys(relationship_fields["foreign_keys"], obj, adapter)

        try:
            obj.save()
        except (ValidationError, ValueError) as error:
            raise ObjectCrudException(
                f"Validated save failed for Django object:\n{error}\nParameters: {parameters}"
            ) from error

        cls._lookup_and_set_custom_relationship_foreign_keys(
            relationship_fields["custom_relationship_foreign_keys"], obj, adapter
        )
        cls._set_custom_relationship_to_many_fields(
            relationship_fields["custom_relationship_many_to_many_fields"], obj, adapter
        )
        cls._set_many_to_many_fields(relationship_fields["many_to_many_fields"], obj)
