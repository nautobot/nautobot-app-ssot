"""Proxmox VE SSoT DiffSync models."""

import random
from typing import Annotated, List, Optional

from diffsync.enum import DiffSyncModelFlags
from diffsync.exceptions import ObjectCrudException
from django.contrib.contenttypes.models import ContentType
from nautobot.core.choices import ColorChoices
from nautobot.dcim.models import Device, Interface
from nautobot.extras.models.tags import Tag
from nautobot.ipam.models import IPAddress, Namespace, Prefix
from nautobot.virtualization.models import (
    Cluster,
    ClusterGroup,
    VirtualMachine,
    VMInterface,
)
from typing_extensions import TypedDict

from nautobot_ssot.contrib import (
    CustomFieldAnnotation,
    CustomRelationshipAnnotation,
    NautobotModel,
    ObjectMetadataAnnotation,
    RelationshipSideEnum,
)
from nautobot_ssot.contrib.typeddicts import InterfaceDict, TagDict
from nautobot_ssot.integrations.proxmox.constants import (
    HOST_RELATIONSHIP_LABEL,
    NODE_CPU_COUNT_CF,
    NODE_MEMORY_GB_CF,
    NODE_PVE_VERSION_CF,
    PROXMOX_TAG_METADATA_TYPE,
    SSOT_CUSTOM_FIELD_KEY,
    SSOT_TAG_DESCRIPTION,
    VM_KEY_CF,
    VMID_CF,
    get_ssot_tag_name,
)
from nautobot_ssot.integrations.proxmox.diffsync.models.base import (
    ProxmoxModelDiffSync,
    mark_proxmox_tag,
    proxmox_tags,
)


class InterfacesDict(TypedDict):
    """Typed dict to relate an interface to an IP."""

    name: str
    virtual_machine__name: str


def vm_interface_sort_key(item):
    """Return the key that orders an IP address's VM interfaces by VM name, then interface name.

    Args:
        item (dict): A VM interface reference with `virtual_machine__name` and `name`.

    Returns:
        tuple[str, str]: The lowercase VM name and interface name.
    """
    return (item["virtual_machine__name"].lower(), item["name"].lower())


def device_interface_sort_key(item):
    """Return the key that orders an IP address's node interfaces by Device name, then interface name.

    Args:
        item (dict): A node interface reference with `device__name` and `name`.

    Returns:
        tuple[str, str]: The lowercase Device name and interface name.
    """
    return (item["device__name"].lower(), item["name"].lower())


class ClusterRefDict(TypedDict):
    """Typed dict to relate a node Device to its Cluster (many-to-many)."""

    name: str


class DeviceRefDict(TypedDict):
    """Typed dict to relate a Virtual Machine to its host node Device (custom relationship)."""

    name: str


class PrefixModel(ProxmoxModelDiffSync):
    """Prefix model."""

    # A cluster-filtered sync does not load every Prefix, so the sync never deletes Prefixes.
    model_flags: DiffSyncModelFlags = DiffSyncModelFlags.SKIP_UNMATCHED_DST

    _model = Prefix
    _modelname = "prefix"
    _identifiers = ("network", "prefix_length", "namespace__name")
    _attributes = ("type", "status__name")

    network: str
    prefix_length: int
    namespace__name: str
    status__name: str
    type: str

    # TODO(2.4): Save with `save()` before `validated_save()` due to nautobot/nautobot#6738.
    @classmethod
    def _update_obj_with_parameters(cls, obj, parameters, adapter):
        """Update a given Nautobot ORM object with the given parameters.

        Args:
            obj (Prefix): The Nautobot Prefix to update.
            parameters (dict[str, Any]): The parameters to set on the Prefix.
            adapter (Adapter): The adapter used to look up related objects in the cache.
        """
        cls._update_obj_save_first(obj, parameters, adapter)


class IPAddressModel(ProxmoxModelDiffSync):
    """IPAddress DiffSync model."""

    model_flags: DiffSyncModelFlags = DiffSyncModelFlags.SKIP_UNMATCHED_DST

    _model = IPAddress
    _modelname = "ip_address"
    _identifiers = ("host", "mask_length", "namespace__name")
    _attributes = ("status__name", "vm_interfaces", "interfaces")

    host: str
    mask_length: int
    # IPAddress has no namespace field; Nautobot takes the namespace from the parent Prefix. The Nautobot adapter
    # reads it from `parent.namespace`, and `_update_obj_with_parameters` sets it on a new IP address.
    namespace__name: str
    status__name: str
    vm_interfaces: List[InterfacesDict] = []
    interfaces: List[InterfaceDict] = []

    @classmethod
    def _update_obj_with_parameters(cls, obj, parameters, adapter):
        """Place a new IP address in its namespace, then apply the other parameters.

        Args:
            obj (IPAddress): The Nautobot IPAddress to update.
            parameters (dict[str, Any]): The parameters to set on the IPAddress.
            adapter (NBAdapter): The Nautobot sync adapter.
        """
        parameters = dict(parameters)
        namespace_name = parameters.pop("namespace__name", None)
        if namespace_name is not None:
            obj._namespace = Namespace.objects.get(name=namespace_name)  # pylint: disable=protected-access
        super()._update_obj_with_parameters(obj, parameters, adapter)

    @classmethod
    def get_queryset(cls, adapter):
        """Load IP addresses synced from Proxmox VE in the config's node and VM namespaces.

        Scoped by the `last_synced_from_proxmox_on` custom field rather than the SSoT tag, which
        other integrations may delete.

        Args:
            adapter (NBAdapter): The Nautobot adapter loading the model.

        Returns:
            QuerySet: The IPAddress queryset to load.
        """
        return cls._model.objects.filter(
            _custom_field_data__has_key=SSOT_CUSTOM_FIELD_KEY,
            parent__namespace__in=[adapter.config.node_namespace, adapter.config.vm_namespace],
        ).select_related("parent__namespace")


class VMInterfaceModel(ProxmoxModelDiffSync):
    """VMInterface DiffSync model."""

    model_flags: DiffSyncModelFlags = DiffSyncModelFlags.NATURAL_DELETION_ORDER

    _model = VMInterface
    _modelname = "interface"
    _identifiers = ("name", "vm_key")
    _attributes = ("enabled", "mac_address", "status__name")

    name: str
    # The `proxmox_vm_key` of the interface's VM. Matching on the key keeps the interfaces when the VM is renamed.
    vm_key: str
    enabled: bool
    status__name: str
    mac_address: Optional[str] = None

    @classmethod
    def _update_obj_with_parameters(cls, obj, parameters, adapter):
        """Set the VM from its key, then apply the other parameters.

        Args:
            obj (VMInterface): The Nautobot VMInterface to update.
            parameters (dict[str, Any]): The parameters to set on the VMInterface.
            adapter (NBAdapter): The Nautobot sync adapter.

        Raises:
            ObjectCrudException: If no VM has the key.
        """
        parameters = dict(parameters)
        vm_key = parameters.pop("vm_key", None)
        if vm_key is not None:
            try:
                obj.virtual_machine = VirtualMachine.objects.get(**{f"_custom_field_data__{VM_KEY_CF}": vm_key})
            except VirtualMachine.DoesNotExist as err:
                raise ObjectCrudException(f"No Virtual Machine with key {vm_key} for its interface.") from err
        super()._update_obj_with_parameters(obj, parameters, adapter)


class DeviceInterfaceModel(ProxmoxModelDiffSync):
    """DCIM Interface DiffSync model representing a Proxmox VE node's network interface."""

    model_flags: DiffSyncModelFlags = DiffSyncModelFlags.NATURAL_DELETION_ORDER

    _model = Interface
    _modelname = "device_interface"
    _identifiers = ("name", "device__name")
    _attributes = ("type", "enabled", "status__name", "mtu", "bridge__name", "lag__name", "parent_interface__name")

    name: str
    device__name: str
    type: str
    enabled: bool
    status__name: str
    mtu: Optional[int] = None
    # Names of the bridge, LAG and VLAN parent interfaces on the same Device. The Nautobot adapter sets these links in
    # `sync_complete`, after every interface exists, so the order in which interfaces are created does not matter.
    bridge__name: Optional[str] = None
    lag__name: Optional[str] = None
    parent_interface__name: Optional[str] = None

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create the interface, deferring intra-device relationship links until all exist.

        Args:
            adapter (Adapter): The Nautobot sync adapter.
            ids (dict[str, Any]): The natural keys for the interface.
            attrs (dict[str, Any]): The attributes to assign to the new interface.

        Returns:
            DeviceInterfaceModel: The created interface model.
        """
        cls._defer_links(adapter, ids, attrs)
        return super().create(adapter, ids, attrs)

    def update(self, attrs):
        """Update the interface, deferring intra-device relationship links until all exist.

        Args:
            attrs (dict[str, Any]): The attributes to update on the interface.

        Returns:
            DeviceInterfaceModel: The updated interface model.
        """
        ids = {"name": self.name, "device__name": self.device__name}
        self._defer_links(self.adapter, ids, attrs)
        return super().update(attrs)

    @classmethod
    def _update_obj_with_parameters(cls, obj, parameters, adapter):
        """Set the node Device from the config's location, then apply the other parameters.

        Device names are unique only per location, so a lookup by name alone can match several Devices.

        Args:
            obj (Interface): The Nautobot Interface to update.
            parameters (dict[str, Any]): The parameters to set on the Interface.
            adapter (NBAdapter): The Nautobot sync adapter.

        Raises:
            ObjectCrudException: If the node Device is not found or its name matches several Devices.
        """
        parameters = dict(parameters)
        device_name = parameters.pop("device__name", None)
        if device_name is not None:
            device = adapter.get_node_device(device_name, f"interface {parameters.get('name')}")
            if device is None:
                raise ObjectCrudException(f"No single node Device named {device_name} for its interface.")
            obj.device = device
        super()._update_obj_with_parameters(obj, parameters, adapter)

    @staticmethod
    def _defer_links(adapter, ids, attrs):
        """Pop relationship attributes and queue them for resolution in sync_complete.

        Args:
            adapter (Adapter): The Nautobot sync adapter that stores the deferred-link queue.
            ids (dict[str, Any]): The natural keys for the interface (`name`/`device__name`).
            attrs (dict[str, Any]): The attributes being created/updated; link keys are popped from it.
        """
        link_keys = ("bridge__name", "lag__name", "parent_interface__name")
        # Only queue the keys in this diff; absent keys keep their current link.
        links = {key: attrs.pop(key) for key in link_keys if key in attrs}
        if links:
            adapter._interface_links.append({"device__name": ids["device__name"], "name": ids["name"], **links})

    @classmethod
    def get_queryset(cls, adapter):  # pylint: disable=unused-argument
        """Only load Interfaces on Devices previously synced from Proxmox VE.

        Scoped by the host Device's `last_synced_from_proxmox_on` custom field, because the sync does not set that
        custom field on Interfaces.

        Args:
            adapter (NBAdapter): The Nautobot adapter loading the model.

        Returns:
            QuerySet: The Interface queryset to load.
        """
        return cls._model.objects.filter(device___custom_field_data__has_key=SSOT_CUSTOM_FIELD_KEY)


class DeviceModel(ProxmoxModelDiffSync):
    """Device DiffSync model representing a Proxmox VE node (hypervisor host)."""

    model_flags: DiffSyncModelFlags = DiffSyncModelFlags.SKIP_UNMATCHED_DST

    _model = Device
    _modelname = "device"
    _identifiers = ("name",)
    _attributes = (
        "device_type__model",
        "role__name",
        "location__name",
        "status__name",
        "clusters",
        "pve_version",
        "cpu_count",
        "memory_gb",
        "primary_ip4__host",
    )
    _children = {"device_interface": "interfaces"}

    name: str
    device_type__model: str
    role__name: str
    location__name: str
    status__name: str
    # Nautobot models Cluster<->Device as many-to-many.
    clusters: List[ClusterRefDict] = []
    # From /nodes/{node}/status.
    pve_version: Annotated[Optional[str], CustomFieldAnnotation(key=NODE_PVE_VERSION_CF)] = None
    cpu_count: Annotated[Optional[int], CustomFieldAnnotation(key=NODE_CPU_COUNT_CF)] = None
    memory_gb: Annotated[Optional[int], CustomFieldAnnotation(key=NODE_MEMORY_GB_CF)] = None
    # Assigned in sync_complete, once the IP and interface exist.
    primary_ip4__host: Optional[str] = None
    interfaces: List[DeviceInterfaceModel] = []

    @classmethod
    def _update_obj_with_parameters(cls, obj, parameters, adapter):
        """Set the location and device type from the config's objects, then apply the other parameters.

        Location names are unique only per parent and DeviceType models only per manufacturer, so the
        config's exact objects are used instead of a lookup by name.

        Args:
            obj (Device): The Nautobot Device to update.
            parameters (dict[str, Any]): The parameters to set on the Device.
            adapter (Adapter): The adapter used to look up related objects in the cache.
        """
        parameters = dict(parameters)
        if parameters.pop("location__name", None) is not None:
            obj.location = adapter.config.default_location
        if parameters.pop("device_type__model", None) is not None:
            obj.device_type = adapter.config.default_device_type
        super()._update_obj_with_parameters(obj, parameters, adapter)

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create the node Device, deferring primary IP assignment until its IP exists.

        Args:
            adapter (Adapter): The Nautobot sync adapter.
            ids (dict[str, Any]): The natural keys for the Device.
            attrs (dict[str, Any]): The attributes to assign to the new Device.

        Returns:
            DeviceModel: The created Device model.
        """
        if attrs.get("primary_ip4__host"):
            adapter._device_primary_ips.append({"name": ids["name"], "primary_ip4": attrs.pop("primary_ip4__host")})
        return super().create(adapter, ids, attrs)

    def update(self, attrs):
        """Update the node Device, deferring primary IP assignment until its IP exists.

        Args:
            attrs (dict[str, Any]): The attributes to update on the Device.

        Returns:
            DeviceModel: The updated Device model.
        """
        # A None value is queued too, so a removed primary IP is cleared.
        if "primary_ip4__host" in attrs:
            self.adapter._device_primary_ips.append({"name": self.name, "primary_ip4": attrs.pop("primary_ip4__host")})
        return super().update(attrs)

    @classmethod
    def get_queryset(cls, adapter):  # pylint: disable=unused-argument
        """Only load Devices previously synced from Proxmox VE.

        Scoped by the `last_synced_from_proxmox_on` custom field rather than the SSoT tag, which
        other integrations may delete.

        Args:
            adapter (NBAdapter): The Nautobot adapter loading the model.

        Returns:
            QuerySet: The Device queryset to load.
        """
        return cls._model.objects.filter(_custom_field_data__has_key=SSOT_CUSTOM_FIELD_KEY)


class VirtualMachineModel(ProxmoxModelDiffSync):
    """Virtual Machine DiffSync model (QEMU VM or LXC container)."""

    model_flags: DiffSyncModelFlags = DiffSyncModelFlags.NATURAL_DELETION_ORDER

    _model = VirtualMachine
    _modelname = "virtual_machine"
    # Matched on the key, so a rename or a move between clusters updates the VM instead of recreating it.
    _identifiers = ("vm_key",)
    _attributes = (
        "name",
        "cluster__name",
        "vmid",
        "status__name",
        "vcpus",
        "memory",
        "disk",
        "host_device",
        "primary_ip4__host",
        "primary_ip6__host",
        "tags",
    )
    _children = {"interface": "interfaces"}

    # `uuid:<SMBIOS UUID>` for QEMU VMs that have one, otherwise `vmid:<config pk>:<VMID>`.
    vm_key: Annotated[str, CustomFieldAnnotation(key=VM_KEY_CF)]
    name: str
    vmid: Annotated[Optional[int], CustomFieldAnnotation(key=VMID_CF)] = None
    status__name: str
    vcpus: Optional[int] = None
    memory: Optional[int] = None
    disk: Optional[int] = None
    cluster__name: str
    # VirtualMachine has no host-Device FK, so the node is linked via a custom relationship.
    host_device: Annotated[
        Optional[DeviceRefDict],
        CustomRelationshipAnnotation(name=HOST_RELATIONSHIP_LABEL, side=RelationshipSideEnum.DESTINATION),
    ] = None
    primary_ip4__host: Optional[str] = None
    primary_ip6__host: Optional[str] = None
    tags: List[TagDict] = []

    interfaces: List[VMInterfaceModel] = []

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create the VM, deferring primary IP assignment until interfaces/IPs exist.

        Args:
            adapter (Adapter): The Nautobot sync adapter.
            ids (dict[str, Any]): The natural keys for the VM.
            attrs (dict[str, Any]): The attributes to assign to the new VM.

        Returns:
            VirtualMachineModel: The created VM model.
        """
        primary_ips = cls._pop_primary_ips(attrs)
        # A new VM has nothing to clear, so only queue set values.
        primary_ips = {key: value for key, value in primary_ips.items() if value}
        if primary_ips:
            adapter._primary_ips.append({"vm_key": ids["vm_key"], **primary_ips})
        # Remove a `None` host_device, so contrib does not build a relationship from a missing value.
        if attrs.get("host_device") is None:
            attrs.pop("host_device", None)
        return super().create(adapter, ids, attrs)

    def update(self, attrs):
        """Update the VM, deferring primary IP assignment until interfaces/IPs exist.

        Args:
            attrs (dict[str, Any]): The attributes to update on the VM.

        Returns:
            VirtualMachineModel: The updated VM model.
        """
        # A None value is queued too, so a removed primary IP is cleared.
        primary_ips = self._pop_primary_ips(attrs)
        if primary_ips:
            self.adapter._primary_ips.append({"vm_key": self.vm_key, **primary_ips})
        if "host_device" in attrs and attrs["host_device"] is None:
            attrs.pop("host_device")
        return super().update(attrs)

    @staticmethod
    def _pop_primary_ips(attrs):
        """Pop the primary IP attributes present in `attrs`.

        Args:
            attrs (dict[str, Any]): The attributes being created/updated; primary IP keys are popped from it.

        Returns:
            dict[str, Optional[str]]: `primary_ip4`/`primary_ip6` mapped to their host, for keys in `attrs`.
        """
        return {
            field: attrs.pop(f"{field}__host") for field in ("primary_ip4", "primary_ip6") if f"{field}__host" in attrs
        }

    @classmethod
    def _update_obj_with_parameters(cls, obj, parameters, adapter):
        """Update the VM, adding and removing tags one by one so tags made in Nautobot are kept.

        Only Proxmox VE tags that are no longer reported are removed.

        Args:
            obj (VirtualMachine): The Nautobot VirtualMachine to update.
            parameters (dict[str, Any]): The parameters to set on the VM.
            adapter (Adapter): The adapter used to look up related objects in the cache.
        """
        parameters = dict(parameters)
        tags = parameters.pop("tags", None)
        super()._update_obj_with_parameters(obj, parameters, adapter)
        if tags is None:
            return
        wanted = Tag.objects.filter(name__in=[tag["name"] for tag in tags])
        obj.tags.remove(*obj.tags.filter(pk__in=proxmox_tags()).exclude(pk__in=wanted))
        obj.tags.add(*wanted)

    @classmethod
    def get_queryset(cls, adapter):
        """Load existing Proxmox-synced VMs in the cluster this sync reads from Proxmox VE.

        Scoped by the `last_synced_from_proxmox_on` custom field rather than the SSoT tag, which
        other integrations may delete. Limiting to the source cluster keeps VMs from other Proxmox VE
        configs out of the diff, and VMs the source adapter skipped are left out so they stay unchanged.

        Args:
            adapter (NBAdapter): The Nautobot adapter loading the model.

        Returns:
            QuerySet: The VirtualMachine queryset to load.
        """
        queryset = cls._model.objects.filter(_custom_field_data__has_key=SSOT_CUSTOM_FIELD_KEY)
        if adapter.cluster_name is not None:
            queryset = queryset.filter(cluster__name=adapter.cluster_name)
        if adapter.cluster_filters:
            queryset = queryset.filter(cluster__in=adapter.cluster_filters)
        if adapter.skipped_vm_names:
            queryset = queryset.exclude(name__in=adapter.skipped_vm_names)
        return queryset


class ClusterModel(ProxmoxModelDiffSync):
    """Cluster DiffSync model."""

    model_flags: DiffSyncModelFlags = DiffSyncModelFlags.NATURAL_DELETION_ORDER | DiffSyncModelFlags.SKIP_UNMATCHED_DST

    _model = Cluster
    _modelname = "cluster"
    _identifiers = ("name",)
    _attributes = (
        "cluster_type__name",
        "cluster_group__name",
    )

    name: str
    cluster_type__name: str
    cluster_group__name: Optional[str] = None

    @classmethod
    def get_queryset(cls, adapter):
        """Return the queryset for the model, honoring cluster filters.

        Args:
            adapter (NBAdapter): The Nautobot adapter loading the model.

        Returns:
            QuerySet: The Cluster queryset to load.
        """
        if adapter.cluster_filters:
            return adapter.cluster_filters
        return cls._model.objects.all()


class ClusterGroupModel(ProxmoxModelDiffSync):
    """ClusterGroup DiffSync model."""

    model_flags: DiffSyncModelFlags = DiffSyncModelFlags.NATURAL_DELETION_ORDER | DiffSyncModelFlags.SKIP_UNMATCHED_DST

    _model = ClusterGroup
    _modelname = "clustergroup"
    _identifiers = ("name",)
    _attributes = ()
    _children = {"cluster": "clusters"}

    name: str
    clusters: Optional[List[ClusterModel]] = list()


class TagModel(ProxmoxModelDiffSync):
    """Tag DiffSync model."""

    # Tags are shared with users and other integrations, so the sync only creates or updates them.
    model_flags: DiffSyncModelFlags = DiffSyncModelFlags.SKIP_UNMATCHED_DST

    _model = Tag
    _modelname = "tag"
    _identifiers = ("name",)
    # Proxmox VE has no tag descriptions, so the sync leaves a Tag's description to Nautobot users.
    _attributes = ("proxmox_tag",)
    _children = {}

    name: str
    # True for tags read from Proxmox VE; the SSoT tag and tags made in Nautobot stay unmarked.
    proxmox_tag: Annotated[Optional[bool], ObjectMetadataAnnotation(metadata_type_name=PROXMOX_TAG_METADATA_TYPE)] = (
        None
    )

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create a Tag in Nautobot.

        Args:
            adapter (Adapter): The Nautobot sync adapter.
            ids (dict[str, Any]): The natural keys for the Tag.
            attrs (dict[str, Any]): The attributes to assign to the new Tag.

        Returns:
            TagModel: The created Tag model.
        """
        adapter.job.logger.info(f"Creating Nautobot Tag: {ids['name']}")
        _color = random.choice(ColorChoices.values())  # noqa: S311
        is_ssot_tag = ids["name"] == get_ssot_tag_name(adapter.config)
        _new_tag = Tag(
            name=ids["name"],
            color=_color,
            description=SSOT_TAG_DESCRIPTION if is_ssot_tag else "",
        )
        _new_tag.validated_save()
        _new_tag.content_types.set([ContentType.objects.get_for_model(VirtualMachine)])
        _new_tag.validated_save()
        if attrs.get("proxmox_tag"):
            mark_proxmox_tag(_new_tag)
        return super(NautobotModel, cls).create(adapter=adapter, ids=ids, attrs=attrs)

    def update(self, attrs):
        """Update a Tag in Nautobot.

        Args:
            attrs (dict[str, Any]): The attributes to update on the Tag.

        Returns:
            TagModel: The updated Tag model.
        """
        self.adapter.job.logger.info(f"Updating Tag {self.name}")
        if attrs.get("proxmox_tag"):
            mark_proxmox_tag(Tag.objects.get(name=self.name))
        return super(NautobotModel, self).update(attrs)

    def delete(self):
        """Delete a Tag in Nautobot.

        Returns:
            TagModel: The deleted Tag model, or None if the Tag was not found.
        """
        self.adapter.job.logger.debug(f"Delete Tag: {self.name}")
        try:
            _tag = Tag.objects.get(name=self.name)
            super().delete()
            _tag.delete()
            return self
        except Tag.DoesNotExist as err:
            self.adapter.job.logger.warning(f"Unable to find Tag {self.name} for deletion. {err}")
