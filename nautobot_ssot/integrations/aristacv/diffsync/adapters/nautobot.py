"""DiffSync adapter for Nautobot."""

from collections import defaultdict

from diffsync import Adapter
from diffsync.enum import DiffSyncModelFlags
from diffsync.exceptions import ObjectAlreadyExists, ObjectNotFound
from django.contrib.contenttypes.models import ContentType
from django.db.models import ProtectedError
from nautobot.dcim.models import Device as OrmDevice
from nautobot.dcim.models import Interface as OrmInterface
from nautobot.extras.models import Relationship as OrmRelationship
from nautobot.extras.models import RelationshipAssociation as OrmRelationshipAssociation
from nautobot.ipam.models import IPAddress as OrmIPAddress
from nautobot.ipam.models import IPAddressToInterface
from nautobot.ipam.models import Namespace as OrmNamespace
from nautobot.ipam.models import Prefix as OrmPrefix

from nautobot_ssot.integrations.aristacv.constants import CUSTOM_FIELD_PREFIX
from nautobot_ssot.integrations.aristacv.diffsync.models.nautobot import (
    NautobotCustomField,
    NautobotDevice,
    NautobotIPAddress,
    NautobotIPAssignment,
    NautobotNamespace,
    NautobotPort,
    NautobotPrefix,
)
from nautobot_ssot.integrations.aristacv.types import CloudVisionAppConfig
from nautobot_ssot.utils.name_filter import NameFilter


class NautobotAdapter(Adapter):
    """DiffSync adapter implementation for Nautobot custom fields."""

    device = NautobotDevice
    port = NautobotPort
    namespace = NautobotNamespace
    prefix = NautobotPrefix
    ipaddr = NautobotIPAddress
    ipassignment = NautobotIPAssignment
    cf = NautobotCustomField

    top_level = ["device", "namespace", "prefix", "ipaddr", "ipassignment", "cf"]

    def __init__(self, *args, job=None, device_filter=None, **kwargs):
        """Initialize the Nautobot DiffSync adapter."""
        super().__init__(*args, **kwargs)
        self.job = job
        self.device_filter = device_filter or NameFilter()
        self.objects_to_delete = defaultdict(list)

    def device_in_scope(self, name: str) -> bool:
        """Return True if the device with this name is part of the sync.

        The CloudVision controller device is always included when `create_controller` is enabled, because the
        CloudVision adapter always loads it.
        """
        if not self.device_filter:
            return True
        if name == "CloudVision" and self.job.app_config.create_controller:
            return True
        return self.device_filter.matches(name)

    def ip_in_scope(self, mappings) -> bool:
        """Return True if this sync may delete an IP address that has these interface assignments.

        When a device filter is set, the address must be assigned to at least one device, and every device it is
        assigned to must pass the filter.
        """
        if not self.device_filter:
            return True
        device_names = {mapping.interface.device.name for mapping in mappings}
        return bool(device_names) and all(self.device_in_scope(name) for name in device_names)

    def load_devices(self):
        """Add Nautobot Device objects as DiffSync Device models."""
        for dev in OrmDevice.objects.filter(device_type__manufacturer__name="Arista"):
            if not self.device_in_scope(dev.name):
                continue
            try:
                new_device = self.device(
                    name=dev.name,
                    device_model=dev.device_type.model,
                    serial=dev.serial,
                    status=dev.status.name,
                    version=dev.software_version.version if dev.software_version else None,
                    uuid=dev.id,
                )
                self.add(new_device)
            except ObjectAlreadyExists as err:
                self.job.logger.warning(f"Unable to load {dev.name} as it appears to be a duplicate. {err}")
                continue

            self.load_custom_fields(dev=dev)

    def load_custom_fields(self, dev: OrmDevice):
        """Load device custom field data from Nautobot and populate DiffSync models."""
        for cf_name, cf_value in dev.custom_field_data.items():
            if cf_name.startswith(CUSTOM_FIELD_PREFIX):
                try:
                    new_cf = self.cf(
                        name=cf_name,
                        value=cf_value if cf_value is not None else "",
                        device_name=dev.name,
                    )
                    self.add(new_cf)
                except AttributeError as err:
                    self.job.logger.warning(f"Unable to load {cf_name}. {err}")
                    continue

    def load_interfaces(self):
        """Add Nautobot Interface objects as DiffSync Port models."""
        for intf in OrmInterface.objects.filter(device__device_type__manufacturer__name="Arista").select_related(
            "lag", "device"
        ):
            if not self.device_in_scope(intf.device.name):
                continue
            new_port = self.port(
                name=intf.name,
                device=intf.device.name,
                description=intf.description,
                mac_addr=str(intf.mac_address).lower() if intf.mac_address else "",
                enabled=intf.enabled,
                mode=intf.mode,
                mtu=intf.mtu,
                port_type=intf.type,
                status=intf.status.name,
                lag=intf.lag.name if intf.lag else None,
                uuid=intf.id,
            )
            self.add(new_port)
            try:
                dev = self.get(self.device, intf.device.name)
                dev.add_child(new_port)
            except ObjectNotFound as err:
                self.job.logger.warning(
                    f"Unable to find Device {intf.device.name} in diff to assign to port {intf.name}. {err}"
                )

    def load_namespaces(self):
        """Add Nautobot Namespace objects as DiffSync Namespace models."""
        for ns in OrmNamespace.objects.all():
            new_ns = self.namespace(
                name=ns.name,
                uuid=ns.id,
            )
            # A filtered sync only sees the namespaces of some devices, so it never deletes them.
            if not self.job.app_config.delete_namespaces_on_sync or self.device_filter:
                new_ns.model_flags = DiffSyncModelFlags.SKIP_UNMATCHED_DST
            self.add(new_ns)

    def load_prefixes(self):
        """Add Nautobot Prefix objects as DiffSync Prefix models."""
        for pf in OrmPrefix.objects.all():
            new_pf = self.prefix(
                prefix=str(pf.prefix),
                namespace=pf.namespace.name,
                uuid=pf.id,
            )
            # A filtered sync only sees the prefixes of some devices, so it never deletes them.
            if not self.job.app_config.delete_prefixes_on_sync or self.device_filter:
                new_pf.model_flags = DiffSyncModelFlags.SKIP_UNMATCHED_DST
            self.add(new_pf)

    def load_ip_addresses(self):
        """Add Nautobot IPAddress objects as DiffSync IPAddress models."""
        for ipaddr in OrmIPAddress.objects.all():
            new_ip = self.ipaddr(
                address=str(ipaddr.address),
                prefix=str(ipaddr.parent.prefix),
                namespace=ipaddr.parent.namespace.name,
                uuid=ipaddr.id,
            )
            ip_to_intfs = list(
                IPAddressToInterface.objects.filter(
                    ip_address=ipaddr, interface__device__device_type__manufacturer__name="Arista"
                ).select_related("interface__device")
            )
            if not self.job.app_config.delete_ipaddresses_on_sync or not self.ip_in_scope(ip_to_intfs):
                new_ip.model_flags = DiffSyncModelFlags.SKIP_UNMATCHED_DST
            self.add(new_ip)
            for mapping in ip_to_intfs:
                if not self.device_in_scope(mapping.interface.device.name):
                    continue
                new_map = self.ipassignment(
                    address=str(ipaddr.address),
                    namespace=mapping.ip_address.parent.namespace.name,
                    device=mapping.interface.device.name,
                    interface=mapping.interface.name,
                    primary=len(mapping.ip_address.primary_ip4_for.all()) > 0
                    or len(mapping.ip_address.primary_ip6_for.all()) > 0,
                    uuid=mapping.id,
                )
                try:
                    self.add(new_map)
                except ObjectAlreadyExists as err:
                    self.job.logger.warning(
                        "Unable to attach %sDevice: %sInterface: %s. Error: %s",
                        ipaddr.address,
                        mapping.interface.device.name,
                        mapping.interface.name,
                        err,
                    )

    def sync_complete(self, source: Adapter, *args, **kwargs):
        """Perform actions after sync is completed.

        Args:
            source (Adapter): Source DiffSync Adapter DataSource.
        """
        for grouping in (
            "ipaddresses",
            "prefixes",
            "namespaces",
            "interfaces",
            "devices",
        ):
            for nautobot_object in self.objects_to_delete[grouping]:
                try:
                    if self.job.debug:
                        self.job.logger.info(f"Deleting {nautobot_object}.")
                    nautobot_object.delete()
                except ProtectedError as err:
                    self.job.logger.warning(f"Deletion failed for protected object: {nautobot_object}. {err}")
            self.objects_to_delete[grouping] = []

        config: CloudVisionAppConfig = self.job.app_config  # type: ignore
        # if Controller is created we need to ensure all imported Devices have RelationshipAssociation to it.
        if config.create_controller:
            self.job.logger.info("Creating Relationships between CloudVision and connected Devices.")
            controller_relation = OrmRelationship.objects.get(label="Controller -> Device")
            device_ct = ContentType.objects.get_for_model(OrmDevice)
            cvp = OrmDevice.objects.get(name="CloudVision")
            loaded_devices = source.dict()["device"]
            for dev in loaded_devices:
                if dev != "CloudVision":
                    try:
                        device = OrmDevice.objects.get(name=dev)
                        relations = device.get_relationships()
                        if len(relations["destination"][controller_relation]) == 0:
                            new_assoc = OrmRelationshipAssociation(
                                relationship=controller_relation,
                                source_type=device_ct,
                                source=cvp,
                                destination_type=device_ct,
                                destination=device,
                            )
                            new_assoc.validated_save()
                    except OrmDevice.DoesNotExist:
                        self.job.logger.info(
                            f"Unable to find Device {dev['name']} to create Relationship to Controller."
                        )

    def load(self):
        """Load Nautobot models into DiffSync models."""
        self.load_devices()
        self.load_interfaces()
        self.load_namespaces()
        self.load_prefixes()
        self.load_ip_addresses()
