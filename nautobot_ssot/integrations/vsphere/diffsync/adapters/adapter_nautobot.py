"""Nautobot Adapter for vSphere Integration."""

from typing import Any, Dict, List

from diffsync.enum import DiffSyncFlags
from django.core.exceptions import ValidationError
from nautobot.ipam.models import IPAddress, get_default_namespace
from nautobot.virtualization.models import VirtualMachine

from nautobot_ssot.contrib import NautobotAdapter
from nautobot_ssot.integrations.metadata_utils import get_managed_tags
from nautobot_ssot.integrations.vsphere.diffsync.models.vsphere import (
    MANAGED_TAG_INTEGRATION,
    ClusterGroupModel,
    ClusterModel,
    IPAddressModel,
    PrefixModel,
    TagModel,
    VirtualMachineModel,
    VMInterfaceModel,
)
from nautobot_ssot.utils.name_filter import NameFilter


class NBAdapter(NautobotAdapter):
    """Nautobot Adapter for vSphere SSoT."""

    _primary_ips: List[Dict[str, Any]]

    top_level = ("tag", "prefix", "clustergroup", "virtual_machine", "ip_address")
    tag = TagModel
    prefix = PrefixModel
    clustergroup = ClusterGroupModel
    cluster = ClusterModel
    virtual_machine = VirtualMachineModel
    interface = VMInterfaceModel
    ip_address = IPAddressModel

    def __init__(
        self,
        *args,
        job=None,
        sync=None,
        config,
        cluster_filters,
        vm_name_filter=None,
        namespace=None,
        tenant=None,
        **kwargs,
    ):
        """Initialize the adapter.

        `namespace` is the Namespace Prefixes and IP Addresses are synced into, Global when none is given. Only the
        Prefixes and IP Addresses in it are loaded. `tenant` is the Tenant assigned to them, or None to leave their
        Tenant as Nautobot has it.
        """
        super().__init__(*args, job=job, sync=sync, **kwargs)
        self.namespace = namespace or get_default_namespace()
        self.tenant = tenant
        self.config = config
        self.cluster_filters = cluster_filters
        self.vm_name_filter = vm_name_filter or NameFilter()
        self._primary_ips = []
        self._managed_tag_names = None

    def _handle_to_many_relationship(self, database_object, diffsync_model, parameter_name):
        """Load only the Virtual Machine Tags that this integration manages.

        Tags added in Nautobot by users or other apps are left out of the diff, so the sync doesn't remove them.
        """
        related_objects = super()._handle_to_many_relationship(database_object, diffsync_model, parameter_name)
        if diffsync_model is not VirtualMachineModel or parameter_name != "tags":
            return related_objects
        if self._managed_tag_names is None:
            self._managed_tag_names = set(get_managed_tags(MANAGED_TAG_INTEGRATION).values_list("name", flat=True))
        return [tag for tag in related_objects if tag["name"] in self._managed_tag_names]

    def _handle_single_parameter(self, parameters, parameter_name, database_object, diffsync_model):
        """Load a field as none when the job doesn't manage it, as the vSphere side reports it.

        A Virtual Machine's Platform is only loaded when the guest OS is synced, and the Tenant of a Prefix
        or IP Address only when the job assigns one. Otherwise the value set in Nautobot is kept.
        """
        skip_platform = (
            diffsync_model is VirtualMachineModel
            and parameter_name == "platform__name"
            and not self.config.sync_guest_os
        )
        skip_tenant = parameter_name == "tenant__name" and self.tenant is None
        if skip_platform or skip_tenant:
            parameters[parameter_name] = None
            return
        super()._handle_single_parameter(parameters, parameter_name, database_object, diffsync_model)

    def load_param_mac_address(self, parameter_name, database_object):
        """Force mac address to string when loading it into the diffsync store."""
        return str(getattr(database_object, parameter_name))

    def sync_complete(self, source, diff, flags: DiffSyncFlags = DiffSyncFlags.NONE, logger=None):
        """Update devices with their primary IPs once the sync is complete."""
        for info in self._primary_ips:
            try:
                vm = VirtualMachine.objects.get(**info["device"])
            except VirtualMachine.DoesNotExist:
                self.job.logger.warning(
                    f"VirtualMachine not found for {info['device']}, skipping primary IP assignment."
                )
                continue
            for ip in ["primary_ip4", "primary_ip6"]:
                if info[ip]:
                    try:
                        setattr(vm, ip, IPAddress.objects.get(host=info[ip], parent__namespace=self.namespace))
                    except IPAddress.DoesNotExist:
                        self.job.logger.warning(f"IPAddress {info[ip]} not found for {vm}, skipping {ip} assignment.")
                    except IPAddress.MultipleObjectsReturned:
                        self.job.logger.warning(
                            f"Multiple IPAddresses found for host {info[ip]} on {vm}, skipping {ip} assignment."
                        )
            try:
                vm.validated_save()
            except ValidationError as err:
                self.job.logger.error(f"Unable to set primary IP {info} on {vm}: {err}")

    def _load_objects(self, diffsync_model):
        """Overriding _load_objects so we can pass in the config object to the models."""
        parameter_names = self._get_parameter_names(diffsync_model)
        queryset = diffsync_model._get_queryset(self.config, self.cluster_filters)
        if diffsync_model is PrefixModel:
            queryset = queryset.filter(namespace=self.namespace)
        elif diffsync_model is IPAddressModel:
            queryset = queryset.filter(parent__namespace=self.namespace)
        for database_object in queryset:
            if diffsync_model is VirtualMachineModel and not self.vm_name_filter.matches(database_object.name):
                continue
            self._load_single_object(database_object, diffsync_model, parameter_names)
