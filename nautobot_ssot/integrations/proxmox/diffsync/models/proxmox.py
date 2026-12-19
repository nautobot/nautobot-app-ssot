"""Proxmox VE SSoT DiffSync models."""

import random
from typing import Annotated, List, Optional

from diffsync.enum import DiffSyncModelFlags
from diffsync.exceptions import ObjectCrudException, ObjectNotCreated, ObjectNotDeleted
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import MultipleObjectsReturned, ValidationError
from django.db import transaction
from django.db.models import Q
from nautobot.core.choices import ColorChoices
from nautobot.dcim.models import Device, Interface
from nautobot.extras.models import Relationship, RelationshipAssociation, Status
from nautobot.extras.models.tags import Tag
from nautobot.ipam.choices import IPAddressTypeChoices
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
    RelationshipSideEnum,
)
from nautobot_ssot.contrib.typeddicts import InterfaceDict, TagDict
from nautobot_ssot.integrations.proxmox.constants import (
    ACTIVE_STATUS_NAME,
    CONFIG_NODES_RELATIONSHIP_KEY,
    CONFIG_NODES_RELATIONSHIP_LABEL,
    CONFIG_VMS_RELATIONSHIP_KEY,
    CONFIG_VMS_RELATIONSHIP_LABEL,
    HOST_RELATIONSHIP_LABEL,
    NETWORK_PREFIX_TYPE,
    NODE_CPU_COUNT_CF,
    NODE_MEMORY_GB_CF,
    NODE_PVE_VERSION_CF,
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
    """Typed dict to relate a VM interface to an IP, by interface name and the `proxmox_vm_key` of its VM."""

    name: str
    vm_key: str


def vm_interface_sort_key(item):
    """Return the key that orders an IP address's VM interfaces by VM key, then interface name.

    Args:
        item (dict): A VM interface reference with `vm_key` and `name`.

    Returns:
        tuple[str, str]: The VM key and the lowercase interface name.
    """
    return (item["vm_key"], item["name"].lower())


def device_interface_sort_key(item):
    """Return the key that orders an IP address's node interfaces by Device name, then interface name.

    Args:
        item (dict): A node interface reference with `device__name` and `name`.

    Returns:
        tuple[str, str]: The lowercase Device name and interface name.
    """
    return (item["device__name"].lower(), item["name"].lower())


def _config_filter(config, relationship_key) -> dict:
    """Return the lookup that limits objects to the ones linked to a config through a relationship.

    Pass both keys to the same `filter()` or `get()` call, so they apply to the same relationship association.

    Args:
        config (SSOTProxmoxConfig): The config being synced.
        relationship_key (str): Key of the relationship from the config to the objects.

    Returns:
        dict: Lookup kwargs for querysets of the relationship's destination model.
    """
    return {
        "destination_for_associations__relationship__key": relationship_key,
        "destination_for_associations__source_id": config.pk,
    }


def config_vm_filter(config) -> dict:
    """Return the lookup that limits VirtualMachines to the ones a config syncs.

    Args:
        config (SSOTProxmoxConfig): The config being synced.

    Returns:
        dict: Lookup kwargs for VirtualMachine querysets.
    """
    return _config_filter(config, CONFIG_VMS_RELATIONSHIP_KEY)


def config_device_filter(config) -> dict:
    """Return the lookup that limits Devices to the node Devices a config syncs.

    Args:
        config (SSOTProxmoxConfig): The config being synced.

    Returns:
        dict: Lookup kwargs for Device querysets.
    """
    return _config_filter(config, CONFIG_NODES_RELATIONSHIP_KEY)


def synced_objects(queryset):
    """Limit a queryset to objects that have a `last_synced_from_proxmox_on` date.

    Nautobot can add the custom field key with a null value to objects that the sync never changed. The filter
    therefore checks that the key exists and that its value is not null.

    Args:
        queryset (QuerySet): The queryset to limit.

    Returns:
        QuerySet: The objects that the sync manages.
    """
    return queryset.filter(_custom_field_data__has_key=SSOT_CUSTOM_FIELD_KEY).exclude(
        **{f"_custom_field_data__{SSOT_CUSTOM_FIELD_KEY}": None}
    )


def config_vm_interfaces(config):
    """Return the synced interfaces of the VMs that a config syncs.

    Args:
        config (SSOTProxmoxConfig): The config being synced.

    Returns:
        QuerySet: The config's VMInterfaces.
    """
    config_vms = VirtualMachine.objects.filter(**config_vm_filter(config))
    return synced_objects(VMInterface.objects.filter(virtual_machine__in=config_vms))


def config_node_interfaces(config):
    """Return the synced interfaces of the node Devices that a config syncs.

    Args:
        config (SSOTProxmoxConfig): The config being synced.

    Returns:
        QuerySet: The config's node Interfaces.
    """
    return synced_objects(Interface.objects.filter(device__in=Device.objects.filter(**config_device_filter(config))))


def has_data_added_in_nautobot(ip_address, config) -> bool:
    """Return whether an IP address contains data that the sync does not set, such as a DNS name or a description.

    Args:
        ip_address (IPAddress): The IP address to check.
        config (SSOTProxmoxConfig): The config being synced. The check doesn't count these as data added in
            Nautobot: links to the config's own interfaces, and the config's own VMs and node Devices that use the
            IP address as their primary IP.

    Returns:
        bool: `True` if deleting the IP address would lose data that someone added in Nautobot.
    """
    if any(
        (
            ip_address.dns_name,
            ip_address.description,
            ip_address.tenant_id,
            ip_address.role_id,
            ip_address.nat_inside_id,
            ip_address.type != IPAddressTypeChoices.TYPE_HOST,
        )
    ):
        return True
    custom_field_values = (
        value for key, value in ip_address._custom_field_data.items() if key != SSOT_CUSTOM_FIELD_KEY
    )
    if any(value not in (None, "", [], {}) for value in custom_field_values):
        return True
    synced_vm_interfaces = config_vm_interfaces(config).values("pk")
    synced_interfaces = config_node_interfaces(config).values("pk")
    synced_devices = synced_objects(Device.objects.filter(**config_device_filter(config))).values("pk")
    synced_vms = synced_objects(VirtualMachine.objects.filter(**config_vm_filter(config))).values("pk")
    is_primary_ip = Q(primary_ip4=ip_address) | Q(primary_ip6=ip_address)
    return any(
        queryset.exists()
        for queryset in (
            ip_address.tags.exclude(name=get_ssot_tag_name(config)),
            RelationshipAssociation.objects.filter(Q(source_id=ip_address.pk) | Q(destination_id=ip_address.pk)),
            ip_address.notes,
            ip_address.vm_interfaces.exclude(pk__in=synced_vm_interfaces),
            ip_address.interfaces.exclude(pk__in=synced_interfaces),
            Device.objects.filter(is_primary_ip).exclude(pk__in=synced_devices),
            VirtualMachine.objects.filter(is_primary_ip).exclude(pk__in=synced_vms),
        )
    )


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
    # The sync doesn't update a Prefix that already exists in Nautobot, so `_attributes` is empty.
    _attributes = ()

    network: str
    prefix_length: int
    namespace__name: str
    # These values are set only on Prefixes that the sync creates.
    status__name: str = ACTIVE_STATUS_NAME
    type: str = NETWORK_PREFIX_TYPE

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create a Prefix with the `Active` status and the `network` type.

        Args:
            adapter (NBAdapter): The Nautobot sync adapter.
            ids (dict[str, Any]): The natural keys for the Prefix.
            attrs (dict[str, Any]): The attributes to assign to the new Prefix.

        Returns:
            PrefixModel: The created Prefix model.
        """
        return super().create(adapter, ids, {**attrs, "status__name": ACTIVE_STATUS_NAME, "type": NETWORK_PREFIX_TYPE})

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
    """IPAddress DiffSync model.

    An IP address that Proxmox VE no longer reports is deleted. If it contains data added in Nautobot, the sync keeps
    it instead, removes it from the interfaces the sync manages, and sets its status to the config's `REMOVED` status.
    """

    _model = IPAddress
    _modelname = "ip_address"
    # IP addresses are matched on the address without the mask, so a mask change updates the existing IP address
    # instead of creating another one.
    _identifiers = ("host", "namespace__name")
    _attributes = ("mask_length", "status__name", "vm_interfaces", "interfaces")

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

        Node interfaces are looked up on the config's own node Devices, because other configs can have Devices with
        the same name. This method adds or removes only the links to interfaces that the sync manages. It does not
        change links to other interfaces, such as one that Device Onboarding added.

        Args:
            obj (IPAddress): The Nautobot IPAddress to update.
            parameters (dict[str, Any]): The parameters to set on the IPAddress.
            adapter (NBAdapter): The Nautobot sync adapter.
        """
        parameters = dict(parameters)
        namespace_name = parameters.pop("namespace__name", None)
        if namespace_name is not None:
            obj._namespace = Namespace.objects.get(name=namespace_name)  # pylint: disable=protected-access
        vm_interfaces = parameters.pop("vm_interfaces", None)
        if vm_interfaces is not None:
            vm_interfaces = cls._get_vm_interfaces(vm_interfaces, adapter)
        interfaces = parameters.pop("interfaces", None)
        node_interfaces = None if interfaces is None else cls._get_node_interfaces(interfaces, adapter)
        super()._update_obj_with_parameters(obj, parameters, adapter)
        if vm_interfaces is not None:
            cls._set_managed_links(obj.vm_interfaces, vm_interfaces, config_vm_interfaces(adapter.config))
        if node_interfaces is not None:
            cls._set_managed_links(obj.interfaces, node_interfaces, config_node_interfaces(adapter.config))

    @staticmethod
    def _set_managed_links(links, wanted, managed):
        """Add and remove links between an IP address and the config's interfaces, so that they match `wanted`.

        Links to other interfaces, including interfaces of other Proxmox VE configs, are not changed.

        Args:
            links (RelatedManager): The IP address's `vm_interfaces` or `interfaces`.
            wanted (List[Model]): The interfaces Proxmox VE reports for the IP address.
            managed (QuerySet): The config's interfaces of the same model.
        """
        current = set(links.filter(pk__in=managed.values("pk")))
        links.remove(*(current - set(wanted)))
        links.add(*(set(wanted) - current))

    @staticmethod
    def _get_vm_interfaces(interfaces, adapter):
        """Look up VM interfaces on the config's own VMs, by interface name and VM key.

        Args:
            interfaces (List[InterfacesDict]): The VM interfaces, by name and VM key.
            adapter (NBAdapter): The Nautobot sync adapter.

        Returns:
            List[VMInterface]: The Nautobot VMInterfaces.

        Raises:
            ObjectCrudException: If an interface is not found, or more than one interface matches.
        """
        config_vms = VirtualMachine.objects.filter(**config_vm_filter(adapter.config))
        vm_interfaces = []
        for interface in interfaces:
            try:
                vm_interfaces.append(
                    VMInterface.objects.get(
                        name=interface["name"],
                        virtual_machine__in=config_vms,
                        **{f"virtual_machine___custom_field_data__{VM_KEY_CF}": interface["vm_key"]},
                    )
                )
            except (VMInterface.DoesNotExist, MultipleObjectsReturned) as err:
                raise ObjectCrudException(
                    f"Unable to find VM interface {interface['name']} of the VM with key {interface['vm_key']} "
                    "for an IP address."
                ) from err
        return vm_interfaces

    @staticmethod
    def _get_node_interfaces(interfaces, adapter):
        """Look up node interfaces on the config's own node Devices.

        Args:
            interfaces (List[InterfaceDict]): The node interfaces, by name and Device name.
            adapter (NBAdapter): The Nautobot sync adapter.

        Returns:
            List[Interface]: The Nautobot Interfaces.

        Raises:
            ObjectCrudException: If a node Device or one of its interfaces is not found.
        """
        node_interfaces = []
        for interface in interfaces:
            device = adapter.get_node_device(interface["device__name"], f"IP address on {interface['name']}")
            if device is None:
                raise ObjectCrudException(f"No node Device named {interface['device__name']} for an IP address.")
            try:
                node_interfaces.append(device.interfaces.get(name=interface["name"]))
            except Interface.DoesNotExist as err:
                raise ObjectCrudException(f"No interface {interface['name']} on {device} for an IP address.") from err
        return node_interfaces

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create the IP address, or update an IP address with the same address that was added to Nautobot by hand.

        Args:
            adapter (NBAdapter): The Nautobot sync adapter.
            ids (dict[str, Any]): The natural keys for the IP address.
            attrs (dict[str, Any]): The attributes to assign to the IP address.

        Returns:
            IPAddressModel: The model of the created or updated IP address.
        """
        existing = cls._model.objects.filter(host=ids["host"], parent__namespace__name=ids["namespace__name"]).first()
        return cls._create_or_adopt(adapter, ids, attrs, existing)

    @classmethod
    def get_queryset(cls, adapter):
        """Load IP addresses synced from Proxmox VE in the config's node and VM namespaces.

        The queryset is limited by the `last_synced_from_proxmox_on` custom field rather than the SSoT tag, which
        other integrations may delete. IP addresses added by hand are not loaded into the diff. When Proxmox VE reports
        the address of one of them, `create` updates it.

        Only IP addresses on interfaces of VMs and nodes that this run reads are loaded, because the sync deletes or
        retires a loaded IP address that Proxmox VE does not report. This excludes IP addresses of VMs when the
        config's cluster isn't in the Cluster Filters or Proxmox VE returned no VMs, VMs of other configs, skipped VMs,
        VMs whose guest agent did not answer, and nodes that the source adapter did not load.

        Args:
            adapter (NBAdapter): The Nautobot adapter loading the model.

        Returns:
            QuerySet: The IPAddress queryset to load.
        """
        virtual_machines = VirtualMachineModel.get_queryset(adapter)
        if adapter.unread_ip_vmids:
            virtual_machines = virtual_machines.exclude(
                **{f"_custom_field_data__{VMID_CF}__in": adapter.unread_ip_vmids}
            )
        nodes = DeviceModel.get_queryset(adapter)
        if adapter.synced_node_names is not None:
            nodes = nodes.filter(name__in=adapter.synced_node_names)
        return (
            synced_objects(
                cls._model.objects.filter(
                    parent__namespace__in=[adapter.config.node_namespace, adapter.config.vm_namespace]
                )
            )
            .filter(Q(vm_interfaces__virtual_machine__in=virtual_machines) | Q(interfaces__device__in=nodes))
            .distinct()
            .select_related("parent__namespace")
        )

    def delete(self):
        """Delete the IP address, or retire it when it contains data added in Nautobot.

        A retired IP address is removed from the interfaces the sync manages, and its status is set to the config's
        `REMOVED` IP status. Its other data, and its assignments to interfaces the sync does not manage, are not
        changed.

        Returns:
            IPAddressModel: The DiffSync model, removed from the adapter.

        Raises:
            ObjectNotDeleted: If the IP address is not found, or cannot be deleted or retired.
        """
        try:
            ip_address = self.get_from_db()
        except ObjectCrudException as error:
            raise ObjectNotDeleted(error) from error
        config = self.adapter.config
        own_vm_interfaces = ip_address.vm_interfaces.filter(pk__in=config_vm_interfaces(config).values("pk"))
        own_interfaces = ip_address.interfaces.filter(pk__in=config_node_interfaces(config).values("pk"))
        used_by_other_config = (
            synced_objects(ip_address.vm_interfaces.exclude(pk__in=own_vm_interfaces.values("pk"))).exists()
            or synced_objects(ip_address.interfaces.exclude(pk__in=own_interfaces.values("pk"))).exists()
        )
        if used_by_other_config:
            with transaction.atomic():
                ip_address.vm_interfaces.remove(*own_vm_interfaces)
                ip_address.interfaces.remove(*own_interfaces)
            self.adapter.job.logger.info(
                "Kept IP address %s because another Proxmox VE config uses it, and removed it from this config's "
                "interfaces.",
                ip_address,
            )
            # Call DiffSync's base `delete`, which removes the IP address only from the adapter. Contrib's `delete`
            # would also delete it from Nautobot.
            return super(NautobotModel, self).delete()
        if not has_data_added_in_nautobot(ip_address, config):
            return super().delete()
        status_name = self.adapter.config.default_ip_status_map.get("REMOVED")
        try:
            status = Status.objects.get(name=status_name)
        except Status.DoesNotExist as error:
            raise ObjectNotDeleted(
                f"Could not retire IP address {ip_address}: the IP status map has no existing `REMOVED` status."
            ) from error
        try:
            # Unlinking and the status change are saved together, so a failed save leaves the IP address as it was.
            with transaction.atomic():
                ip_address.vm_interfaces.remove(*own_vm_interfaces)
                ip_address.interfaces.remove(*own_interfaces)
                ip_address.status = status
                ip_address.validated_save()
        except ValidationError as error:
            raise ObjectNotDeleted(f"Could not retire IP address {ip_address}: {error}") from error
        self.adapter.job.logger.info(
            "Kept IP address %s because it has data added in Nautobot, and set its status to %s.",
            ip_address,
            status_name,
        )
        # Call the DiffSync base `delete`, not contrib's `delete`, which would delete the IP address.
        return super(NautobotModel, self).delete()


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
    def create(cls, adapter, ids, attrs):
        """Create the interface, or update an interface with the same name that was added to the VM by hand.

        Args:
            adapter (NBAdapter): The Nautobot sync adapter.
            ids (dict[str, Any]): The natural keys for the interface.
            attrs (dict[str, Any]): The attributes to assign to the interface.

        Returns:
            VMInterfaceModel: The model of the created or updated interface.
        """
        existing = cls._model.objects.filter(
            name=ids["name"],
            **{f"virtual_machine___custom_field_data__{VM_KEY_CF}": ids["vm_key"]},
            **{f"virtual_machine__{key}": value for key, value in config_vm_filter(adapter.config).items()},
        ).first()
        return cls._create_or_adopt(adapter, ids, attrs, existing)

    @classmethod
    def get_queryset(cls, adapter):  # pylint: disable=unused-argument
        """Load only the VM interfaces that the sync manages, so interfaces added by hand are not deleted.

        Args:
            adapter (NBAdapter): The Nautobot adapter loading the model.

        Returns:
            QuerySet: The VMInterface queryset to load.
        """
        return synced_objects(cls._model.objects.all())

    @classmethod
    def _update_obj_with_parameters(cls, obj, parameters, adapter):
        """Set the VM from its key, then apply the other parameters.

        Args:
            obj (VMInterface): The Nautobot VMInterface to update.
            parameters (dict[str, Any]): The parameters to set on the VMInterface.
            adapter (NBAdapter): The Nautobot sync adapter.

        Raises:
            ObjectCrudException: If no VM, or more than one VM, has the key.
        """
        parameters = dict(parameters)
        vm_key = parameters.pop("vm_key", None)
        if vm_key is not None:
            try:
                obj.virtual_machine = VirtualMachine.objects.get(
                    **{f"_custom_field_data__{VM_KEY_CF}": vm_key}, **config_vm_filter(adapter.config)
                )
            except VirtualMachine.DoesNotExist as err:
                raise ObjectCrudException(f"No Virtual Machine with key {vm_key} for its interface.") from err
            except VirtualMachine.MultipleObjectsReturned as err:
                raise ObjectCrudException(f"Multiple Virtual Machines with key {vm_key} for its interface.") from err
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

        If an interface with the same name was added to the node Device by hand, the sync updates that interface
        instead.

        Args:
            adapter (NBAdapter): The Nautobot sync adapter.
            ids (dict[str, Any]): The natural keys for the interface.
            attrs (dict[str, Any]): The attributes to assign to the new interface.

        Returns:
            DeviceInterfaceModel: The model of the created or updated interface.
        """
        cls._defer_links(adapter, ids, attrs)
        existing = cls._model.objects.filter(
            name=ids["name"],
            device__name=ids["device__name"],
            **{f"device__{key}": value for key, value in config_device_filter(adapter.config).items()},
        ).first()
        return cls._create_or_adopt(adapter, ids, attrs, existing)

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
        """Load only the node interfaces that the sync manages, so interfaces added by hand are not deleted.

        Args:
            adapter (NBAdapter): The Nautobot adapter loading the model.

        Returns:
            QuerySet: The Interface queryset to load.
        """
        return synced_objects(cls._model.objects.all())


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
        "tenant__name",
        "status__name",
        "clusters",
        "pve_version",
        "cpu_count",
        "memory_gb",
        "primary_ip4__host",
        "proxmox_config__name",
    )
    _children = {"device_interface": "interfaces"}

    name: str
    device_type__model: str
    role__name: str
    location__name: str
    # The config's Default Tenant. `None` when the config has none, and the sync then leaves the tenant unchanged.
    tenant__name: Optional[str] = None
    status__name: str
    # Nautobot models Cluster<->Device as many-to-many. The sync adds the node to the Cluster that Proxmox VE reports
    # and never removes it from a Cluster.
    clusters: List[ClusterRefDict] = []
    # From /nodes/{node}/status.
    pve_version: Annotated[Optional[str], CustomFieldAnnotation(key=NODE_PVE_VERSION_CF)] = None
    cpu_count: Annotated[Optional[int], CustomFieldAnnotation(key=NODE_CPU_COUNT_CF)] = None
    memory_gb: Annotated[Optional[int], CustomFieldAnnotation(key=NODE_MEMORY_GB_CF)] = None
    # Assigned in sync_complete, once the IP and interface exist.
    primary_ip4__host: Optional[str] = None
    proxmox_config__name: Annotated[
        str, CustomRelationshipAnnotation(name=CONFIG_NODES_RELATIONSHIP_LABEL, side=RelationshipSideEnum.DESTINATION)
    ]
    interfaces: List[DeviceInterfaceModel] = []

    @classmethod
    def _update_obj_with_parameters(cls, obj, parameters, adapter):
        """Set the location and device type from the config's objects, then apply the other parameters.

        Location names are unique only per parent and DeviceType models only per manufacturer, so the
        config's exact objects are used instead of a lookup by name. The node is added to the reported Clusters
        and kept in any other Cluster, such as one that a user or another app added.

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
        clusters = parameters.pop("clusters", None)
        super()._update_obj_with_parameters(obj, parameters, adapter)
        if clusters:
            obj.clusters.add(*Cluster.objects.filter(name__in=[cluster["name"] for cluster in clusters]))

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
    def get_queryset(cls, adapter):
        """Load the node Devices that this config synced from Proxmox VE.

        The queryset contains only Devices that the `Proxmox VE Config Nodes` relationship links to the config, so
        nodes with the same name in other Proxmox VE configs are not loaded.

        Args:
            adapter (NBAdapter): The Nautobot adapter loading the model.

        Returns:
            QuerySet: The Device queryset to load.
        """
        return cls._model.objects.filter(**config_device_filter(adapter.config))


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
        "tenant__name",
        "vmid",
        "status__name",
        "vcpus",
        "memory",
        "disk",
        "host_device",
        "proxmox_config__name",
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
    # The config's Default Tenant. `None` when the config has none, and the sync then leaves the tenant unchanged.
    tenant__name: Optional[str] = None
    # VirtualMachine has no host-Device FK, so the node is linked via a custom relationship.
    host_device: Annotated[
        Optional[DeviceRefDict],
        CustomRelationshipAnnotation(name=HOST_RELATIONSHIP_LABEL, side=RelationshipSideEnum.DESTINATION),
    ] = None
    proxmox_config__name: Annotated[
        str, CustomRelationshipAnnotation(name=CONFIG_VMS_RELATIONSHIP_LABEL, side=RelationshipSideEnum.DESTINATION)
    ]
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
        return super().update(attrs)

    @staticmethod
    def _set_host_device(obj, host_device, adapter):
        """Link the VM to its host node Device, or remove the link when the host is unset or not found.

        Args:
            obj (VirtualMachine): The saved Nautobot VirtualMachine.
            host_device (Optional[DeviceRefDict]): The host node Device, by name.
            adapter (NBAdapter): The Nautobot sync adapter.
        """
        relationship = adapter.get_from_orm_cache({"label": HOST_RELATIONSHIP_LABEL}, Relationship)
        device = None
        if host_device is not None:
            device = adapter.get_node_device(host_device["name"], f"VM {obj.name} host")
        if device is None:
            RelationshipAssociation.objects.filter(relationship=relationship, destination_id=obj.id).delete()
            return
        RelationshipAssociation.objects.update_or_create(
            relationship=relationship,
            source_type=relationship.source_type,
            destination_type=relationship.destination_type,
            destination_id=obj.id,
            defaults={"source_id": device.id},
        )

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
        """Update the VM, then set its host link and its tags.

        The host is looked up on the config's own node Devices, because other Devices can have the same name. Tags
        are added and removed one by one so tags made in Nautobot are kept; only Proxmox VE tags that are no longer
        reported are removed.

        Args:
            obj (VirtualMachine): The Nautobot VirtualMachine to update.
            parameters (dict[str, Any]): The parameters to set on the VM.
            adapter (NBAdapter): The Nautobot sync adapter.
        """
        parameters = dict(parameters)
        has_host_device = "host_device" in parameters
        host_device = parameters.pop("host_device", None)
        tags = parameters.pop("tags", None)
        super()._update_obj_with_parameters(obj, parameters, adapter)
        if has_host_device:
            cls._set_host_device(obj, host_device, adapter)
        if tags is None:
            return
        wanted = Tag.objects.filter(name__in=[tag["name"] for tag in tags])
        obj.tags.remove(*obj.tags.filter(pk__in=proxmox_tags()).exclude(pk__in=wanted))
        obj.tags.add(*wanted)

    @classmethod
    def get_queryset(cls, adapter):
        """Load the VMs that this config synced from Proxmox VE.

        The queryset contains only VMs that the `Proxmox VE Config VMs` relationship links to the config, so VMs that
        other Proxmox VE configs sync are not loaded. VMs that the source adapter skipped are not loaded either, so
        the sync does not change them.

        Args:
            adapter (NBAdapter): The Nautobot adapter loading the model.

        Returns:
            QuerySet: The VirtualMachine queryset to load.
        """
        if not adapter.vms_in_scope:
            # The config's cluster is not in the Cluster Filters, so the sync does not change its VMs.
            return cls._model.objects.none()
        # Every VM of the config is loaded, whatever its cluster in Nautobot, so a VM that moved to another cluster is
        # updated instead of created again.
        queryset = cls._model.objects.filter(**config_vm_filter(adapter.config))
        if adapter.skipped_vmids:
            # Skipped VMs are matched on the VMID, which stays the same when a VM is renamed.
            queryset = queryset.exclude(**{f"_custom_field_data__{VMID_CF}__in": adapter.skipped_vmids})
        return queryset


class ClusterModel(ProxmoxModelDiffSync):
    """Cluster DiffSync model."""

    model_flags: DiffSyncModelFlags = DiffSyncModelFlags.SKIP_UNMATCHED_DST

    _model = Cluster
    _modelname = "cluster"
    _identifiers = ("name",)
    # The sync doesn't update a Cluster that already exists in Nautobot, so `_attributes` is empty.
    _attributes = ()

    name: str
    # These values come from the config and are set only on Clusters that the sync creates.
    cluster_type__name: Optional[str] = None
    cluster_group__name: Optional[str] = None

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create a Cluster with the config's Default Cluster Type and Default Cluster Group Name.

        Args:
            adapter (NBAdapter): The Nautobot sync adapter.
            ids (dict[str, Any]): The natural keys for the Cluster.
            attrs (dict[str, Any]): The attributes to assign to the new Cluster.

        Returns:
            ClusterModel: The created Cluster model.
        """
        attrs = {
            **attrs,
            "cluster_type__name": adapter.config.default_cluster_type.name,
            "cluster_group__name": adapter.config.default_clustergroup_name,
        }
        return super().create(adapter, ids, attrs)


class ClusterGroupModel(ProxmoxModelDiffSync):
    """ClusterGroup DiffSync model."""

    model_flags: DiffSyncModelFlags = DiffSyncModelFlags.NATURAL_DELETION_ORDER | DiffSyncModelFlags.SKIP_UNMATCHED_DST

    _model = ClusterGroup
    _modelname = "clustergroup"
    _identifiers = ("name",)
    _attributes = ()

    name: str


class TagModel(ProxmoxModelDiffSync):
    """Tag DiffSync model."""

    # Tags are shared with users and other integrations, so the sync only creates or updates them.
    model_flags: DiffSyncModelFlags = DiffSyncModelFlags.SKIP_UNMATCHED_DST

    _model = Tag
    _modelname = "tag"
    _identifiers = ("name",)
    # The sync doesn't update a Tag that already exists in Nautobot, so `_attributes` is empty.
    _attributes = ()
    _children = {}

    name: str

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create a Tag in Nautobot.

        Every Tag the sync creates, except the SSoT tag, comes from Proxmox VE and is marked as a Proxmox VE tag. Only
        marked tags are removed from VMs when Proxmox VE stops reporting them.

        Args:
            adapter (Adapter): The Nautobot sync adapter.
            ids (dict[str, Any]): The natural keys for the Tag.
            attrs (dict[str, Any]): The attributes to assign to the new Tag.

        Returns:
            TagModel: The created Tag model.

        Raises:
            ObjectNotCreated: If the Tag cannot be saved or marked. The Tag is then not saved at all, so the next
                sync tries again to create and mark it.
        """
        adapter.job.logger.info(f"Creating Nautobot Tag: {ids['name']}")
        _color = random.choice(ColorChoices.values())  # noqa: S311
        is_ssot_tag = ids["name"] == get_ssot_tag_name(adapter.config)
        try:
            # Saving and marking the Tag run in one transaction, so a Tag is never left in Nautobot without its mark.
            with transaction.atomic():
                _new_tag = Tag(
                    name=ids["name"],
                    color=_color,
                    description=SSOT_TAG_DESCRIPTION if is_ssot_tag else "",
                )
                _new_tag.validated_save()
                _new_tag.content_types.set([ContentType.objects.get_for_model(VirtualMachine)])
                _new_tag.validated_save()
                if not is_ssot_tag:
                    mark_proxmox_tag(_new_tag)
        except (ObjectCrudException, ValidationError) as error:
            raise ObjectNotCreated(f"Could not create Tag {ids['name']}: {error}") from error
        return super(NautobotModel, cls).create(adapter=adapter, ids=ids, attrs=attrs)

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
