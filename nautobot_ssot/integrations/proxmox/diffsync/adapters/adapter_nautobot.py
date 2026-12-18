"""Nautobot Adapter for the Proxmox VE Integration."""

from typing import Any, Dict, List

from diffsync.enum import DiffSyncFlags
from django.core.exceptions import ValidationError
from django.db.models import Q
from nautobot.dcim.models import Device, Interface
from nautobot.ipam.models import IPAddress
from nautobot.virtualization.models import VirtualMachine

from nautobot_ssot.contrib import NautobotAdapter
from nautobot_ssot.integrations.proxmox.constants import (
    VM_KEY_CF,
    VMID_CF,
    get_ssot_tag_name,
)
from nautobot_ssot.integrations.proxmox.diffsync.models.base import proxmox_tags
from nautobot_ssot.integrations.proxmox.diffsync.models.proxmox import (
    ClusterGroupModel,
    ClusterModel,
    DeviceInterfaceModel,
    DeviceModel,
    IPAddressModel,
    PrefixModel,
    TagModel,
    VirtualMachineModel,
    VMInterfaceModel,
    config_device_filter,
    config_node_interfaces,
    config_vm_filter,
    config_vm_interfaces,
    device_interface_sort_key,
    vm_interface_sort_key,
)


class NBAdapter(NautobotAdapter):
    """Nautobot Adapter for Proxmox VE SSoT."""

    _primary_ips: List[Dict[str, Any]]
    _device_primary_ips: List[Dict[str, Any]]
    _interface_links: List[Dict[str, Any]]

    top_level = ("tag", "prefix", "clustergroup", "cluster", "device", "virtual_machine", "ip_address")
    tag = TagModel
    prefix = PrefixModel
    clustergroup = ClusterGroupModel
    cluster = ClusterModel
    device = DeviceModel
    device_interface = DeviceInterfaceModel
    virtual_machine = VirtualMachineModel
    interface = VMInterfaceModel
    ip_address = IPAddressModel

    def __init__(  # pylint: disable=too-many-arguments
        self,
        *args,
        job=None,
        sync=None,
        config,
        cluster_filters,
        skipped_vmids=(),
        unread_ip_vmids=(),
        synced_node_names=None,
        vms_in_scope=True,
        node_cluster_name=None,
        **kwargs,
    ):
        """Initialize the adapter.

        Args:
            job (ProxmoxDataSource): The running SSoT job.
            sync (Sync): The Sync record for this run.
            config (SSOTProxmoxConfig): The integration config.
            cluster_filters (QuerySet): Clusters to limit the sync to.
            skipped_vmids (Iterable[int]): VMIDs of VMs the source adapter skipped; they are not loaded.
            unread_ip_vmids (Iterable[int]): VMIDs of VMs whose IP addresses the source adapter could not read; their
                IP addresses are not loaded.
            synced_node_names (Optional[Iterable[str]]): Names of the nodes the source adapter loaded. Only IP addresses
                on these nodes are loaded. `None` loads IP addresses on every node the config syncs.
            vms_in_scope (bool): Whether the config's cluster is in the Cluster Filters. When `False`, no VMs are
                loaded, so the sync does not change the config's VMs.
            node_cluster_name (Optional[str]): Name of the Cluster that Proxmox VE reports for the nodes. Only a node's
                membership in this Cluster is loaded, because the sync never removes nodes from other Clusters.
                `None` loads every Cluster of a node.
        """
        super().__init__(*args, job=job, sync=sync, **kwargs)
        self.config = config
        self.cluster_filters = cluster_filters
        self.skipped_vmids = set(skipped_vmids)
        self.unread_ip_vmids = set(unread_ip_vmids)
        self.synced_node_names = None if synced_node_names is None else set(synced_node_names)
        self.vms_in_scope = vms_in_scope
        self.node_cluster_name = node_cluster_name
        self._primary_ips = []
        self._device_primary_ips = []
        self._interface_links = []

    def load_param_mac_address(self, parameter_name, database_object):
        """Load the MAC address as a string.

        Args:
            parameter_name (str): The attribute name to read.
            database_object (Model): The ORM object to read from.

        Returns:
            Optional[str]: The MAC address as a string, or `None` if it is not set.
        """
        value = getattr(database_object, parameter_name)
        return str(value) if value else None

    def _load_tenant_name(self, database_object):
        """Load the tenant name, or `None` when the config has no Default Tenant.

        When the config has no Default Tenant, both adapters report `None`, so the sync does not change the tenant.

        Args:
            database_object (Model): The node Device or VirtualMachine to read from.

        Returns:
            Optional[str]: The tenant name, or `None`.
        """
        if not self.config.default_tenant_id or not database_object.tenant_id:
            return None
        return database_object.tenant.name

    def _handle_single_parameter(self, parameters, parameter_name, database_object, diffsync_model):
        """Load the parameters that are not plain model fields, and pass every other parameter to the parent class.

        These are the tenant of a node or VM, the primary IPs of a VM whose IP addresses were not read, a VM's managed
        tags, a VM interface's VM key, an IP address's namespace, and an IP address's links to interfaces the sync
        manages, sorted. Links to other interfaces are not loaded, because the sync does not change them.

        Args:
            parameters (dict[str, Any]): The parameters being built for the DiffSync model.
            parameter_name (str): The parameter to load.
            database_object (Model): The ORM object to read from.
            diffsync_model (Type[DiffSyncModel]): The DiffSync model being loaded.
        """
        if diffsync_model in (DeviceModel, VirtualMachineModel) and parameter_name == "tenant__name":
            parameters[parameter_name] = self._load_tenant_name(database_object)
            return
        if (
            diffsync_model is VirtualMachineModel
            and parameter_name in ("primary_ip4__host", "primary_ip6__host")
            and database_object._custom_field_data.get(VMID_CF) in self.unread_ip_vmids
        ):
            # The sync could not read this VM's IP addresses, so it does not change its primary IPs.
            parameters[parameter_name] = None
            return
        if diffsync_model is DeviceModel and parameter_name == "clusters" and self.node_cluster_name is not None:
            clusters = database_object.clusters.filter(name=self.node_cluster_name)
            parameters[parameter_name] = [{"name": cluster.name} for cluster in clusters]
            return
        if diffsync_model is VirtualMachineModel and parameter_name == "tags":
            parameters[parameter_name] = self._load_managed_vm_tags(database_object)
            return
        if diffsync_model is VMInterfaceModel and parameter_name == "vm_key":
            parameters[parameter_name] = database_object.virtual_machine.cf.get(VM_KEY_CF)
            return
        if diffsync_model is IPAddressModel and parameter_name == "namespace__name":
            parameters[parameter_name] = database_object.parent.namespace.name
            return
        if diffsync_model is IPAddressModel and parameter_name == "vm_interfaces":
            links = database_object.vm_interfaces.filter(
                pk__in=config_vm_interfaces(self.config).values("pk")
            ).select_related("virtual_machine")
            items = (
                {"name": link.name, "vm_key": link.virtual_machine._custom_field_data.get(VM_KEY_CF)} for link in links
            )
            parameters[parameter_name] = sorted(items, key=vm_interface_sort_key)
            return
        if diffsync_model is IPAddressModel and parameter_name == "interfaces":
            links = database_object.interfaces.filter(
                pk__in=config_node_interfaces(self.config).values("pk")
            ).select_related("device")
            items = ({"name": link.name, "device__name": link.device.name} for link in links)
            parameters[parameter_name] = sorted(items, key=device_interface_sort_key)
            return
        super()._handle_single_parameter(parameters, parameter_name, database_object, diffsync_model)

    def _load_managed_vm_tags(self, virtual_machine):
        """Load the VM tags the sync manages, leaving out tags made in Nautobot.

        Proxmox VE tags are loaded only while `sync_proxmox_tags` is on, so turning it off keeps them on VMs.

        Args:
            virtual_machine (VirtualMachine): The VM to read tags from.

        Returns:
            List[dict]: The managed tag names, sorted the same way as the Proxmox VE adapter.
        """
        managed = Q(name=get_ssot_tag_name(self.config))
        if self.config.sync_proxmox_tags:
            managed |= Q(pk__in=proxmox_tags())
        tags = virtual_machine.tags.filter(managed)
        return sorted(({"name": tag.name} for tag in tags), key=lambda item: item["name"].lower())

    def _safe_get(self, model, lookup_kwargs, not_found_message, multiple_message=None):
        """Get a single object, logging a warning if it cannot be found.

        Args:
            model (Type[Model]): The Django model class to query.
            lookup_kwargs (dict): Keyword arguments for `.objects.get()`.
            not_found_message (str): Warning to log if the object does not exist.
            multiple_message (Optional[str]): Warning to log if multiple objects match. If `None`,
                `MultipleObjectsReturned` propagates to the caller.

        Returns:
            Optional[Model]: The model instance, or `None` if the lookup failed.
        """
        try:
            return model.objects.get(**lookup_kwargs)
        except model.DoesNotExist:
            self.job.logger.warning(not_found_message)
            return None
        except model.MultipleObjectsReturned:
            if multiple_message is None:
                raise
            self.job.logger.warning(multiple_message)
            return None

    def get_node_device(self, name, purpose):
        """Get a node Device that this config syncs.

        Args:
            name (str): The node Device name.
            purpose (str): What the Device is needed for, used in warnings.

        Returns:
            Optional[Device]: The Device, or `None` if it was not found or the name matched several.
        """
        return self._safe_get(
            Device,
            {"name": name, **config_device_filter(self.config)},
            f"Device {name} not found for {purpose}.",
            f"Multiple Devices named {name} found for {purpose}, skipping.",
        )

    def _safe_validated_save(self, obj, error_context):
        """Call `validated_save()`, logging an error on `ValidationError`.

        Args:
            obj (Any): The Nautobot ORM object to save.
            error_context (str): Description of the operation, used in the error message.

        Returns:
            bool: `True` if the save succeeded, `False` if a `ValidationError` was raised.
        """
        try:
            obj.validated_save()
            return True
        except ValidationError as err:
            self.job.logger.error(f"Unable to {error_context}: {err}")
            return False

    def sync_complete(self, source, diff, flags: DiffSyncFlags = DiffSyncFlags.NONE, logger=None):
        """Assign deferred primary IPs and interface relationships once the sync is complete.

        Args:
            source (Adapter): The source adapter.
            diff (Diff): The diff that was applied.
            flags (DiffSyncFlags): Flags used for the sync.
            logger (Optional[Logger]): Logger passed by DiffSync.
        """
        for info in self._primary_ips:
            vm = self._safe_get(
                VirtualMachine,
                {f"_custom_field_data__{VM_KEY_CF}": info["vm_key"], **config_vm_filter(self.config)},
                f"VirtualMachine with key {info['vm_key']} not found, skipping primary IP assignment.",
            )
            if vm is None:
                continue
            for ip in ["primary_ip4", "primary_ip6"]:
                # A key that is absent was not in the diff, so the current primary IP is kept. A `None` value clears it.
                if ip not in info:
                    continue
                if info[ip] is None:
                    setattr(vm, ip, None)
                    continue
                ip_obj = self._safe_get(
                    IPAddress,
                    {"host": info[ip], "parent__namespace": self.config.vm_namespace},
                    f"IPAddress {info[ip]} not found for {vm}, skipping {ip} assignment.",
                )
                if ip_obj is not None:
                    setattr(vm, ip, ip_obj)
            self._safe_validated_save(vm, f"set primary IP {info} on {vm}")

        self._link_node_interfaces()
        self._assign_device_primary_ips()

    def _link_node_interfaces(self):
        """Resolve deferred bridge/bond/VLAN relationships between a node's interfaces."""
        relation_fields = {
            "bridge__name": "bridge",
            "lag__name": "lag",
            "parent_interface__name": "parent_interface",
        }
        for link in self._interface_links:
            device = self.get_node_device(link["device__name"], f"linking interface {link['name']}")
            if device is None:
                continue
            interface = self._safe_get(
                Interface,
                {"device": device, "name": link["name"]},
                f"Interface {link['name']} on {device} not found for linking.",
            )
            if interface is None:
                continue
            changed = False
            for source_key, field_name in relation_fields.items():
                # Keys not in the diff keep their current link.
                if source_key not in link:
                    continue
                target_name = link[source_key]
                current = getattr(interface, field_name)
                if target_name:
                    related = self._safe_get(
                        Interface,
                        {"device": device, "name": target_name},
                        f"Related interface {target_name} on {device} not found, skipping {field_name}.",
                    )
                    if related is None:
                        continue
                    if current != related:
                        setattr(interface, field_name, related)
                        changed = True
                elif current is not None:
                    setattr(interface, field_name, None)
                    changed = True
            if changed:
                self._safe_validated_save(interface, f"link interface {interface} relationships")

    def _assign_device_primary_ips(self):
        """Assign deferred primary IPv4 addresses to node Devices."""
        for info in self._device_primary_ips:
            device = self.get_node_device(info["name"], "primary IP assignment")
            if device is None:
                continue
            if info["primary_ip4"] is None:
                device.primary_ip4 = None
                self._safe_validated_save(device, f"clear primary IP on {device}")
                continue
            ip_obj = self._safe_get(
                IPAddress,
                {"host": info["primary_ip4"], "parent__namespace": self.config.node_namespace},
                f"IPAddress {info['primary_ip4']} not found for {device}, skipping.",
            )
            if ip_obj is None:
                continue
            device.primary_ip4 = ip_obj
            self._safe_validated_save(device, f"set primary IP {info} on {device}")

    def _handle_children(self, database_object, diffsync_model):
        """Load the children of a loaded object, and load only the interfaces that the sync manages.

        contrib loads children through the parent's related manager, which does not call the child model's
        `get_queryset`. This method filters interfaces through `get_queryset`, so interfaces added by hand are not
        loaded into the diff and are not deleted.

        Args:
            database_object (Any): The Nautobot object whose children are loaded.
            diffsync_model (DiffSyncModel): The loaded DiffSync model for `database_object`.
        """
        if not isinstance(diffsync_model, (VirtualMachineModel, DeviceModel)):
            super()._handle_children(database_object, diffsync_model)
            return
        for children_parameter, children_field in diffsync_model._children.items():
            child_model = self._get_diffsync_class(model_name=children_parameter)
            children = getattr(database_object, children_field).filter(
                pk__in=child_model.get_queryset(self).values("pk")
            )
            parameter_names = self._get_parameter_names(child_model)
            for child in children:
                diffsync_model.add_child(self._load_single_object(child, child_model, parameter_names))

    def _load_objects(self, diffsync_model):
        """Load objects using a queryset filtered by the config and cluster filters.

        Args:
            diffsync_model (Type[DiffSyncModel]): The DiffSync model class to load.
        """
        parameter_names = self._get_parameter_names(diffsync_model)
        for database_object in diffsync_model._get_queryset(self):
            self._load_single_object(database_object, diffsync_model, parameter_names)
