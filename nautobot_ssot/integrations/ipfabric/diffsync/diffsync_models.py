# pylint: disable=duplicate-code
# Ignore return statements for updates and deletes, #  pylint:disable=R1710
# Ignore too many args #  pylint:disable=too-many-locals
# One module holds every synced model #  pylint:disable=too-many-lines
"""DiffSyncModel subclasses for Nautobot-to-IPFabric data sync."""

import functools
from typing import Any, ClassVar, List, Optional
from uuid import UUID

from diffsync import DiffSyncModel
from django.core.exceptions import ValidationError
from django.db import Error as DjangoBaseDBError
from django.db.models import ProtectedError, Q
from nautobot.core.choices import ColorChoices
from nautobot.dcim.constants import NONCONNECTABLE_IFACE_TYPES
from nautobot.dcim.models import (
    Cable as NautobotCable,
)
from nautobot.dcim.models import (
    Device as NautobotDevice,
)
from nautobot.dcim.models import (
    Interface as NautobotInterface,
)
from nautobot.dcim.models import (
    Location as NautobotLocation,
)
from nautobot.extras.models import Tag
from nautobot.ipam.models import VLAN, IPAddress
from nautobot.ipam.models import Prefix as NautobotPrefix
from nautobot.ipam.models import RouteTarget as NautobotRouteTarget

import nautobot_ssot.integrations.ipfabric.utilities.cables as tonb_cables
import nautobot_ssot.integrations.ipfabric.utilities.nbutils as tonb_nbutils
from nautobot_ssot.integrations.ipfabric.constants import (
    CONSOLE_SERVER_PORT_FIELDS,
    DEFAULT_CABLE_STATUS,
    DEFAULT_DEVICE_ROLE,
    DEFAULT_DEVICE_ROLE_COLOR,
    DEFAULT_DEVICE_STATUS,
    DEFAULT_DEVICE_STATUS_COLOR,
    DEFAULT_INTERFACE_MAC,
    DEVICE_UNIQUE_SERIAL_CF_NAME,
    INTERFACE_STATE_FIELDS,
    LAST_SYNCHRONIZED_CF_NAME,
    SAFE_DELETE_CABLE_STATUS,
    SAFE_DELETE_DEVICE_STATUS,
    SAFE_DELETE_IPADDRESS_STATUS,
    SAFE_DELETE_LOCATION_STATUS,
    SAFE_DELETE_PREFIX_STATUS,
    SAFE_DELETE_VLAN_STATUS,
    SAFE_DELETE_VRF_STATUS,
    SYNC_IPF_DEV_TYPE_TO_ROLE,
    SYNCED_TAG_NAME,
)
from nautobot_ssot.integrations.ipfabric.writers import ImmediateWriter


def record_other_tenant(adapter, error: tonb_nbutils.BelongsToAnotherTenant) -> None:
    """Note an object skipped for belonging to another Tenant, for the report at the end of the run."""
    nautobot_object = error.nautobot_object
    model_name = nautobot_object._meta.verbose_name_plural  # pylint: disable=protected-access
    adapter.objects_of_another_tenant[model_name].append(str(nautobot_object))


def prefix_was_skipped(adapter, prefix: str) -> bool:
    """Return whether a Prefix was already reported as one this run may not create, or another Tenant's."""
    return prefix in adapter.prefixes_not_created or prefix in adapter.objects_of_another_tenant.get("prefixes", ())


def resolve_location(adapter, location_name: str, location_id: Optional[str] = None):
    """Return the Nautobot Location a synced object belongs to, creating one only if this run may."""
    if adapter.may_create("locations"):
        return tonb_nbutils.get_or_create_location_object(
            location_name=location_name,
            location_id=location_id,
            logger=adapter.job.logger,
            writer=adapter.writer,
            tenant=adapter.tenant,
        )
    return tonb_nbutils.get_location_object(location_name, logger=adapter.job.logger)


def resolve_manufacturer(adapter, vendor_name: str):
    """Return the Nautobot Manufacturer for a vendor IP Fabric reports, creating one only if this run may."""
    if adapter.may_create("manufacturers"):
        return tonb_nbutils.get_or_create_manufacturer_object(vendor_name, logger=adapter.job.logger)
    return tonb_nbutils.get_manufacturer_object(vendor_name, logger=adapter.job.logger)


def resolve_device_type(adapter, device_type_name: str, vendor_name: str):
    """Return the Nautobot DeviceType for a model IP Fabric reports.

    An existing DeviceType is used either way. Creating one needs a Manufacturer, so that is resolved
    through its own controls first: a sync told not to add vendors must not add one to add a model.
    """
    existing = tonb_nbutils.get_device_type_object(device_type_name, logger=adapter.job.logger)
    if existing or not adapter.may_create("device_types"):
        return existing
    manufacturer_object = resolve_manufacturer(adapter, vendor_name)
    if not manufacturer_object:
        adapter.job.logger.warning(
            f"Unable to get or create a DeviceType named {device_type_name}, as no Manufacturer named "
            f"{vendor_name} could be resolved"
        )
        return None
    return tonb_nbutils.get_or_create_device_type_object(
        device_type=device_type_name,
        vendor_name=vendor_name,
        logger=adapter.job.logger,
        manufacturer_obj=manufacturer_object,
    )


def resolve_role(adapter, role_name: str):
    """Return the Nautobot Role for a device type IP Fabric reports, creating one only if this run may."""
    if adapter.may_create("roles"):
        return tonb_nbutils.get_or_create_device_role_object(
            role_name=role_name,
            role_color=DEFAULT_DEVICE_ROLE_COLOR,
            logger=adapter.job.logger,
        )
    return tonb_nbutils.get_device_role_object(role_name, logger=adapter.job.logger)


def resolve_status(adapter, status_name: str, status_color: str = ColorChoices.COLOR_GREY, **kwargs):
    """Return the Nautobot Status of the given name, creating one only if this run may."""
    return tonb_nbutils.get_or_create_status_object(
        status_name,
        status_color=status_color,
        create=adapter.may_create("statuses"),
        logger=adapter.job.logger,
        **kwargs,
    )


def resolve_virtual_chassis(adapter, name: str):
    """Return the Nautobot VirtualChassis of the given name, creating one only if this run may."""
    if adapter.may_create("virtual_chassis"):
        return tonb_nbutils.get_or_create_virtual_chassis_object(name, logger=adapter.job.logger)
    return tonb_nbutils.get_virtual_chassis_object(name, logger=adapter.job.logger)


def resolve_software_version(adapter, platform_object, version: str):
    """Return the Nautobot SoftwareVersion of a Platform, creating it if Nautobot holds none."""
    return tonb_nbutils.get_or_create_software_version(platform_object, version, logger=adapter.job.logger)


def resolve_software_image(adapter, software_version_object, image_file_name: str, device_type_object):
    """Return a Software Version's image file, mapped to the Device Type running it."""
    return tonb_nbutils.get_or_create_software_image(
        software_version_object, image_file_name, device_type_object, logger=adapter.job.logger
    )


def resolve_platform(adapter, platform_name: str, manufacturer_object):
    """Return the Nautobot Platform for a family IP Fabric reports.

    Creates one only if this run may, and only when a Manufacturer to file it under was resolved.
    Otherwise the Platform is matched on its name alone, since the system that owns it decides its
    Manufacturer.
    """
    if not adapter.may_create("platforms"):
        return tonb_nbutils.get_platform_object(platform_name, logger=adapter.job.logger)
    if not manufacturer_object:
        return None
    return tonb_nbutils.get_or_create_platform_object(
        platform=platform_name,
        manufacturer_obj=manufacturer_object,
        logger=adapter.job.logger,
    )


WRITE_OPERATIONS = ("create", "update", "delete")


def model_operation(operation, *, flush_first: bool):
    """Return a model operation that runs inside `deferred_change_logging`.

    With `flush_first`, anything Bulk Write Mode has queued is written before the operation runs, for
    a model that writes object by object and reads back what the run has written so far.
    """

    @functools.wraps(operation)
    def wrapped_operation(*args, **kwargs):
        with tonb_nbutils.deferred_change_logging():
            if flush_first:
                # `create` is a classmethod given the adapter; `update` and `delete` run on a model bound to one.
                first = args[0]
                if isinstance(first, type):
                    # Looked up by key rather than truth: an adapter holding no models yet is falsy.
                    adapter = kwargs["adapter"] if "adapter" in kwargs else args[1]
                else:
                    adapter = first.adapter
                if adapter.pending is not None:
                    adapter.flush_pending_writes()
            return operation(*args, **kwargs)

    wrapped_operation.defers_change_logging = True
    return wrapped_operation


# pylint: disable=too-many-branches,too-many-statements
class DiffSyncExtras(DiffSyncModel):
    """Additional components to mix and subclass from with `DiffSyncModel`."""

    # Whether the model's writes go through Bulk Write Mode's queue. One that writes object by object
    # reads back from the database what the run has written, so the queue is written first.
    batched: ClassVar[bool] = True

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs):
        """Defer the change logging of every write operation a model defines.

        Applied here rather than by hand, so that a new model, or a renamed operation, cannot write
        without it. Run once pydantic has built the class, so replacing the operations cannot affect
        how its fields are collected. The deferral does nothing inside a scope that already defers,
        so it composes with an operation that calls another. A model that is not `batched` has the
        queue written before each of its operations too.
        """
        super().__pydantic_init_subclass__(**kwargs)
        for name in WRITE_OPERATIONS:
            operation = cls.__dict__.get(name)
            if isinstance(operation, classmethod):
                setattr(cls, name, classmethod(model_operation(operation.__func__, flush_first=not cls.batched)))
            elif operation is not None:
                setattr(cls, name, model_operation(operation, flush_first=not cls.batched))

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Record the object in the store, writing any batch that has grown large enough first.

        Every model reaches here through `super().create()` once its own work is done, which is the
        one point at which writing a queued batch is safe: flushed any earlier, the batch would miss
        whatever the model went on to set.
        """
        if adapter.pending is not None:
            adapter.flush_pending_writes_if_full()
        return super().create(adapter=adapter, ids=ids, attrs=attrs)

    def safe_delete(
        self,
        nautobot_object: Any,
        safe_delete_status: Optional[str] = None,
        safe_delete_tag: Optional[Tag] = None,
    ):
        """Safe delete an object, by adding tags or changing it's default status.

        Args:
            nautobot_object (Any): Any type of Nautobot object
            safe_delete_status (Optional[str], optional): Status name, optional as some objects don't have status field. Defaults to None.
        """
        update = False
        model_name = type(nautobot_object).__name__
        if not self.adapter.safe_delete_mode:
            self.adapter.safe_delete_tally[(model_name, "deleted, Safe Delete Mode being off")] += 1
            # This allows private class naming of nautobot objects to be ordered for delete()
            # Example definition in adapter class var: _site = Location
            # The model and primary key rather than the instance: deletion needs no more than that,
            # and a teardown of a hundred thousand Interfaces would otherwise hold every one of them,
            # with whatever its queryset selected alongside, until the end of the run.
            self.adapter.objects_to_delete[f"_{nautobot_object.__class__.__name__.lower()}"].append(
                (type(nautobot_object), nautobot_object.pk)
            )
            super().delete()
        else:
            if safe_delete_status:
                # Created whatever this run may create otherwise. Safe Delete Mode's statuses are
                # the integration's own vocabulary rather than anything IP Fabric reported, and
                # refusing to create one would leave a record neither deleted nor marked, which is
                # the one outcome Safe Delete Mode exists to prevent.
                safe_delete_status = tonb_nbutils.get_or_create_status_object(
                    safe_delete_status.capitalize(), ColorChoices.COLOR_RED
                )
                if hasattr(nautobot_object, "status"):
                    if not nautobot_object.status == safe_delete_status:
                        nautobot_object.status = safe_delete_status
                        self.adapter.safe_delete_tally[(model_name, f"marked {safe_delete_status}")] += 1
                        update = True
                else:
                    # Not everything has a status. This may come in handy once more models are synced.
                    self.adapter.safe_delete_tally[(model_name, "left unmarked, having no Status")] += 1
            tags_to_add = ()
            if hasattr(nautobot_object, "tags") and safe_delete_tag:
                already_tagged = tonb_nbutils.get_tagged_pks(type(nautobot_object), safe_delete_tag.id)
                if nautobot_object.pk not in already_tagged:
                    # Applied below alongside the synced from tag, as one call to `tags.add`.
                    tags_to_add = (safe_delete_tag,)
                    self.adapter.safe_delete_tally[(model_name, f"tagged `{safe_delete_tag.name}`")] += 1
                    update = True
                else:
                    # Already tagged by an earlier run, so this one changes nothing. Counted rather
                    # than reported: in steady state that is every tagged object, every run.
                    self.adapter.safe_delete_tally[(model_name, "already tagged, so left alone")] += 1
            if update:
                tonb_nbutils.tag_object(
                    nautobot_object=nautobot_object,
                    custom_field=LAST_SYNCHRONIZED_CF_NAME,
                    extra_tags=tags_to_add,
                )
        return self


class Location(DiffSyncExtras):
    """Location model."""

    _modelname = "location"
    _identifiers = ("name",)
    _attributes = ("site_id", "status")
    _children = {"device": "devices", "vlan": "vlans"}

    name: str
    site_id: Optional[str] = None
    status: str
    devices: List["Device"] = []
    vlans: List["Vlan"] = []

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create Location in Nautobot, or find it when Locations are out of scope.

        Out of scope the model is returned whether or not the Location was found, because DiffSync
        stops descending when a create yields nothing and the Devices at this Location are still
        worth attempting. Each reports its own outcome, so a Location another app has not created yet
        shows up as the Devices that could not be placed rather than as silence.
        """
        location = resolve_location(adapter, ids["name"], attrs["site_id"])
        if not location:
            if adapter.scope.locations:
                return None
            adapter.job.logger.warning(
                f"No Location named {ids['name']} exists and Locations are out of scope, so it will not be "
                "created here. Devices at it will be attempted and will fail until another sync creates it."
            )
        return super().create(ids=ids, adapter=adapter, attrs=attrs)

    def delete(self) -> Optional["DiffSyncModel"]:
        """Delete Location in Nautobot."""
        try:
            location = NautobotLocation.objects.get(name=self.name)
        except NautobotLocation.MultipleObjectsReturned:
            self.adapter.job.logger.error(
                f"Multiple Locations found with the name {self.name}, unable to determine which one to delete"
            )
        except NautobotLocation.DoesNotExist:
            self.adapter.job.logger.error(f"Unable to find a Location with the name {self.name} to delete")
        else:
            self.safe_delete(
                location,
                SAFE_DELETE_LOCATION_STATUS,
                self.adapter.safe_delete_tag,
            )
            return super().delete()
        return None

    def update(self, attrs):
        """Update Location Object in Nautobot."""
        try:
            location = NautobotLocation.objects.get(name=self.name)
        except NautobotLocation.MultipleObjectsReturned:
            self.adapter.job.logger.error(
                f"Multiple Locations found with the name {self.name}, unable to determine which one to update"
            )
        except NautobotLocation.DoesNotExist:
            self.adapter.job.logger.error(f"Unable to find a Location with the name {self.name} to update")
        else:
            site_id = attrs.get("site_id")
            if site_id:
                location.custom_field_data["ipfabric_site_id"] = site_id
            active_status = attrs.get("status")
            if active_status == "Active":
                if location.status != active_status:
                    location.status = resolve_status(self.adapter, active_status, ColorChoices.COLOR_GREEN)
                location.tags.remove(self.adapter.safe_delete_tag)
            try:
                # Calls validated_save() on the object
                tonb_nbutils.tag_object(nautobot_object=location, custom_field=LAST_SYNCHRONIZED_CF_NAME)
            except (DjangoBaseDBError, ValidationError):
                self.adapter.job.logger.error(f"Unable to update the existing Location named {self.name} with {attrs}")
            else:
                return super().update(attrs)
        return None


class Device(DiffSyncExtras):
    """Device model."""

    _modelname = "device"
    _identifiers = ("name",)
    _attributes = (
        "location_name",
        "model",
        "vendor",
        "serial_number",
        "unique_serial",
        "role",
        "status",
        "platform",
        "software_version",
        "software_image",
        "vc_name",
        "vc_priority",
        "vc_position",
        "vc_master",
    )
    _children = {
        "interface": "interfaces",
        "console_server_port": "console_server_ports",
        "inventory_item": "inventory_items",
    }

    name: str
    location_name: Optional[str] = None
    model: Optional[str] = None
    vendor: Optional[str] = None
    serial_number: Optional[str] = None
    # IP Fabric's own key for the Device, kept in a custom field rather than in `serial`, which
    # Nautobot means as the chassis serial.
    unique_serial: Optional[str] = None
    role: Optional[str] = None
    status: Optional[str] = None
    platform: Optional[str] = None
    software_version: Optional[str] = None
    software_image: Optional[str] = None
    vc_name: Optional[str] = None
    vc_priority: Optional[int] = None
    vc_position: Optional[int] = None
    vc_master: Optional[bool] = None

    mgmt_address: Optional[str] = None

    interfaces: List["Interface"] = []
    console_server_ports: List["ConsoleServerPort"] = []
    inventory_items: List["InventoryItem"] = []

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create Device in Nautobot under its parent location."""
        # Get DeviceType
        device_name = ids["name"]
        device_type_name = attrs["model"]
        vendor_name = attrs["vendor"]
        device_type_object = resolve_device_type(adapter, device_type_name, vendor_name)
        if not device_type_object:
            adapter.job.logger.warning(
                f"Unable to create a Device with the name {device_name} because of a failure "
                f"to get or create a DeviceType named {device_type_name} with a Manufacturer named {vendor_name}"
            )
        # Get Platform
        platform = attrs.get("platform")
        if platform and device_type_object:
            platform_object = resolve_platform(adapter, platform, device_type_object.manufacturer)
            if not platform_object:
                adapter.job.logger.warning(
                    f"Unable to get or create a Platform named {platform}, "
                    f"Device named {device_name} will not have a Platform assigned"
                )
        elif platform:
            adapter.job.logger.warning(
                f"Unable to get or create a Platform named {platform} since the DeviceType could not be retrieved, "
                f"Device named {device_name} will not have a Platform assigned"
            )
        else:
            platform_object = None

        # Get Role, update if missing cf and create otherwise
        role_name = attrs.get("role") or DEFAULT_DEVICE_ROLE
        device_role_object = resolve_role(adapter, role_name)
        if device_role_object:
            # Only while this run may create Roles: the custom field records what IP Fabric called
            # the role, so writing it claims the Role for this sync. Strict, the Role was matched on
            # its name and belongs to whatever system set that name, which is exactly what strictness
            # refuses to take over -- as does deselecting Roles altogether.
            if adapter.may_create("roles") and device_role_object.cf.get("ipfabric_type") != role_name:
                device_role_object.cf["ipfabric_type"] = role_name
                try:
                    device_role_object.validated_save()
                except (DjangoBaseDBError, ValidationError):
                    adapter.job.logger.error(
                        f"Unable to perform a validated_save() on Role {role_name} with an ID of {device_role_object.id}"
                    )
        else:
            adapter.job.logger.warning(
                f"Unable to create a Device with the name {device_name} because of a failure "
                f"to get or create a Role named {role_name}"
            )
        # Get Status
        device_status_object = resolve_status(adapter, DEFAULT_DEVICE_STATUS, DEFAULT_DEVICE_STATUS_COLOR)
        if not device_status_object:
            adapter.job.logger.warning(
                f"Unable to create a Device with the name {device_name} because of a failure "
                f"to get or create a Status named {DEFAULT_DEVICE_STATUS}"
            )
        # Get Location
        location_name = attrs["location_name"]
        location_object = resolve_location(adapter, location_name)
        if not location_object:
            adapter.job.logger.warning(
                f"Unable to create Device with name {device_name} because of a failure "
                f"to get or create a Location named {location_name}"
            )

        if device_type_object and location_object and device_role_object and device_status_object:
            writer = adapter.writer
            lookup = {
                "name": device_name,
                # Empty rather than absent: `Device.serial` is not nullable, and a new Device has
                # no earlier value to keep, so reporting no serial means it starts without one.
                "serial": attrs.get("serial_number") or "",
                "status": device_status_object,
                "device_type": device_type_object,
                "role": device_role_object,
                "location": location_object,
            }
            try:
                if not writer.batched:
                    # Deliberately a get-or-create, which inserts without `full_clean()`. A Platform
                    # owned by another system may name a different Manufacturer to the DeviceType,
                    # which `Device.clean()` rejects but this integration accepts; validating before
                    # the insert would stop such a Device being written at all.
                    new_device, created = NautobotDevice.objects.get_or_create(
                        defaults={"platform": platform_object, "tenant": adapter.tenant}, **lookup
                    )
                    queue_new = False
                else:
                    try:
                        new_device = NautobotDevice.objects.get(**lookup)
                        created = queue_new = False
                    except NautobotDevice.DoesNotExist:
                        new_device = NautobotDevice(platform=platform_object, tenant=adapter.tenant, **lookup)
                        created = queue_new = True
                if not created:
                    tonb_nbutils.claim_for_tenant(new_device, adapter.tenant)
            except tonb_nbutils.BelongsToAnotherTenant as error:
                record_other_tenant(adapter, error)
            except NautobotDevice.MultipleObjectsReturned:
                adapter.job.logger.error(
                    f"Multiple Devices returned with name {device_name} at Location {location_name}"
                )
            except (DjangoBaseDBError, ValidationError):
                adapter.job.logger.error(
                    f"Unable to create a new Device named {device_name} at Location {location_name}"
                )
            else:
                if attrs.get("software_version") and platform_object:
                    software_version_object = resolve_software_version(
                        adapter, platform_object, attrs["software_version"]
                    )
                    if software_version_object:
                        new_device.software_version = software_version_object
                if attrs.get("unique_serial"):
                    # Set before either write, so a queued Device carries it on the insert rather
                    # than needing a second statement to add it.
                    new_device.cf[DEVICE_UNIQUE_SERIAL_CF_NAME] = attrs["unique_serial"]
                if queue_new:
                    writer.create(new_device, key=device_name)
                # Before the validated save below, which accepts the image because it is mapped to the
                # Device Type by the time it is set.
                if attrs.get("software_image") and new_device.software_version:
                    image = resolve_software_image(
                        adapter, new_device.software_version, attrs["software_image"], device_type_object
                    )
                    if image:
                        tonb_nbutils.assign_software_image(new_device, image, writer=writer)
                if not queue_new:
                    try:
                        # Validated save happens inside of tag_objet
                        tonb_nbutils.tag_object(nautobot_object=new_device, custom_field=LAST_SYNCHRONIZED_CF_NAME)
                    except (DjangoBaseDBError, ValidationError) as error:
                        adapter.job.logger.error(
                            f"Unable to perform a validated_save() on Device {device_name} with an ID of {new_device.id}"
                        )
                        message = f"Unable to create device: {device_name}. A validation error occured. Enable debug for more information."
                        if adapter.job.debug:
                            adapter.job.logger.debug(error)
                        adapter.job.logger.error(message)

                vc_name = attrs.get("vc_name")
                if vc_name:
                    try:
                        vc = resolve_virtual_chassis(adapter, vc_name)
                        if vc:
                            tonb_nbutils.assign_device_to_virtual_chassis(
                                new_device,
                                vc,
                                master=attrs.get("vc_master", False),
                                position=attrs.get("vc_position"),
                                priority=attrs.get("vc_priority"),
                                writer=writer,
                            )
                    except (DjangoBaseDBError, ValidationError):
                        adapter.job.logger.error(f"Unable to update Device {device_name} with VirtualChassis data")
                return super().create(ids=ids, adapter=adapter, attrs=attrs)
        return None

    def delete(self) -> Optional["DiffSyncModel"]:
        """Delete device in Nautobot."""
        try:
            device_object = NautobotDevice.objects.get(name=self.name)
        except NautobotDevice.MultipleObjectsReturned:
            self.adapter.job.logger.error(
                f"Multiple Devices found with the name {self.name}, unable to determine which one to delete"
            )
        except NautobotDevice.DoesNotExist:
            self.adapter.job.logger.error(f"Unable to find a Device with the name {self.name} to delete")
        else:
            self.safe_delete(
                device_object,
                SAFE_DELETE_DEVICE_STATUS,
                self.adapter.safe_delete_tag,
            )
            return super().delete()
        return None

    def update(self, attrs):
        """Update devices in Nautobot based on Source."""
        try:
            _device = NautobotDevice.objects.get(name=self.name)
        except NautobotDevice.MultipleObjectsReturned:
            self.adapter.job.logger.error(
                f"Multiple Devices found with the name {self.name}, unable to determine which one to update"
            )
        except NautobotDevice.DoesNotExist:
            self.adapter.job.logger.error(f"Unable to find a Device with the name {self.name} to update")
        else:
            return_super = True
            if attrs.get("status") == "Active":
                if not _device.status.name == "Active":
                    _device.status = resolve_status(self.adapter, "Active", ColorChoices.COLOR_GREEN)
                _device.tags.remove(self.adapter.safe_delete_tag)

            vendor_name = attrs.get("vendor") or self.vendor
            device_type_name = attrs.get("model")
            if device_type_name:
                device_type_object = resolve_device_type(self.adapter, device_type_name, vendor_name)
                if device_type_object:
                    _device.type = device_type_object
                else:
                    self.adapter.job.logger.warning(
                        f"Unable to update Device {self.name} with a DeviceType of {device_type_name}"
                    )
                    return_super = False
            platform_name = attrs.get("platform")
            if platform_name:
                # Resolved rather than fetched directly, so that a Platform is not created under a
                # Manufacturer this sync is not permitted to add.
                manufacturer_object = resolve_manufacturer(self.adapter, vendor_name)
                platform_object = resolve_platform(self.adapter, platform_name, manufacturer_object)
                if platform_object:
                    _device.platform = platform_object
                else:
                    self.adapter.job.logger.warning(
                        f"Unable to update Device {self.name} with a Platform of {platform_name}"
                    )
                    return_super = False
            # Resolved again when the Platform changes too, since a Software Version belongs to one.
            software_version = attrs.get("software_version", self.software_version)
            if software_version and ("software_version" in attrs or platform_name) and _device.platform:
                software_version_object = resolve_software_version(self.adapter, _device.platform, software_version)
                if software_version_object:
                    _device.software_version = software_version_object
                else:
                    return_super = False
            # Resolved again when the version moves too, since an image belongs to one version.
            software_image = attrs.get("software_image", self.software_image)
            version_moved = "software_version" in attrs or bool(platform_name)
            if software_image and ("software_image" in attrs or version_moved) and _device.software_version:
                image = resolve_software_image(
                    self.adapter, _device.software_version, software_image, _device.device_type
                )
                if image:
                    tonb_nbutils.assign_software_image(_device, image, writer=self.adapter.writer)
                else:
                    return_super = False
            elif version_moved and self.adapter.scope.software_images and _device.software_version:
                # No image reported to move with the version, and one filed under another version
                # does not describe what the Device runs now.
                _device.software_image_files.remove(
                    *_device.software_image_files.exclude(software_version=_device.software_version)
                )

            location_name = attrs.get("location_name")
            if location_name:
                location = resolve_location(self.adapter, location_name)
                if location and self.adapter.writer.holds(location):
                    # A Location this run only queued has no row for the save below to point at, so
                    # the queue is written first and the move is validated and saved with the rest
                    # of the update, or refused with it.
                    self.adapter.flush_pending_writes()
                if location and not self.adapter.writer.holds(location):
                    _device.location = location
                else:
                    self.adapter.job.logger.warning(
                        f"Unable to update Device {self.name} with a Location named {location_name}"
                    )
                    return_super = False
            if attrs.get("serial_number"):
                _device.serial = attrs.get("serial_number")
            if "unique_serial" in attrs:
                # Set even where this run reports none, so a value an earlier run wrote is cleared
                # rather than left claiming a key IP Fabric no longer reports.
                _device.cf[DEVICE_UNIQUE_SERIAL_CF_NAME] = attrs["unique_serial"]
            if SYNC_IPF_DEV_TYPE_TO_ROLE and (role_name := attrs.get("role")):
                device_role_object = resolve_role(self.adapter, role_name)
                if device_role_object:
                    _device.role = device_role_object
                else:
                    self.adapter.job.logger.warning(
                        f"Unable to update Device {self.name} with a Role named {role_name}"
                    )
                    return_super = False
            # tonb_nbutils.tag_object calls validated_save()
            try:
                tonb_nbutils.tag_object(nautobot_object=_device, custom_field=LAST_SYNCHRONIZED_CF_NAME)
            except (DjangoBaseDBError, ValidationError) as err:
                self.adapter.job.logger.error(
                    f"Unable to update the existing Device named {self.name} with {attrs}. Error: {err}"
                )
                return_super = False

            vc_name = attrs.get("vc_name") or self.vc_name
            vc_attrs_present = any(k in attrs for k in ("vc_name", "vc_master", "vc_position", "vc_priority"))
            if vc_attrs_present and vc_name:
                try:
                    vc = resolve_virtual_chassis(self.adapter, vc_name)
                    if vc:
                        tonb_nbutils.assign_device_to_virtual_chassis(
                            _device,
                            vc,
                            master=attrs.get("vc_master", False),
                            position=attrs.get("vc_position"),
                            priority=attrs.get("vc_priority"),
                            writer=self.adapter.writer,
                        )
                except (DjangoBaseDBError, ValidationError):
                    self.adapter.job.logger.error(f"Unable to update VirtualChassis {vc_name} for Device {self.name}")
                    return_super = False
            if return_super:
                return super().update(attrs)
        return None


class Interface(DiffSyncExtras):
    """Interface model."""

    _modelname = "interface"
    _identifiers = (
        "name",
        "device_name",
    )
    _shortname = ("name",)
    _attributes = (
        "description",
        "enabled",
        "mac_address",
        "mtu",
        "type",
        "parent_interface",
        "lag",
        "mgmt_only",
        "status",
        "state_l1",
        "state_l2",
        "state_reason",
    )
    _children = {"interface_address": "addresses"}

    name: str
    device_name: str
    description: Optional[str] = None
    enabled: Optional[bool] = None
    mac_address: Optional[str] = None
    mtu: Optional[int] = None
    type: Optional[str] = None
    # The port a subinterface hangs off. Nautobot accepts one only on a virtual Interface, so this
    # is set with the type together or not at all.
    parent_interface: Optional[str] = None
    # The port channel this Interface is a member of. Nautobot refuses one on a virtual Interface.
    lag: Optional[str] = None
    mgmt_only: Optional[bool] = None
    status: str
    # What the last discovery found, as opposed to what the Interface is meant to be.
    state_l1: Optional[str] = None
    state_l2: Optional[str] = None
    state_reason: Optional[str] = None
    addresses: List["InterfaceAddress"] = []

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create interface in Nautobot under its parent device."""
        device_name = ids["device_name"]
        interface_name = ids["name"]
        # A Device queued earlier in this run is not in the database yet, so it is looked for there
        # first. `get_syncable_device` is cached, so it is asked second rather than taught about the
        # queue.
        device_obj = adapter.writer.find(NautobotDevice, device_name) or tonb_nbutils.get_syncable_device(
            device_name, scope=adapter.device_scope
        )
        if not device_obj:
            adapter.job.logger.warning(
                f"Unable to create an Interface with the name {interface_name} because of a failure "
                f"to get a Device named {device_name}"
            )
            return None
        if not attrs.get("mac_address"):
            attrs["mac_address"] = DEFAULT_INTERFACE_MAC
        # Addresses are written by `InterfaceAddress`, each as its own child of this Interface, so
        # nothing is assigned here.
        interface_obj = tonb_nbutils.create_interface(
            create_statuses=adapter.may_create("statuses"),
            device_obj=device_obj,
            interface_details={**ids, **attrs},
            logger=adapter.job.logger,
            writer=adapter.writer,
        )
        if not interface_obj:
            adapter.job.logger.warning(
                f"Unable to get or create an Interface named {interface_name} on a Device named {device_name}"
            )
            return None
        return super().create(ids=ids, adapter=adapter, attrs=attrs)

    def delete(self) -> Optional["DiffSyncModel"]:
        """Delete Interface Object."""
        device = tonb_nbutils.get_syncable_device(self.device_name, scope=self.adapter.device_scope)
        if device:
            return_super = True
            # Every Interface of the Device at once, so removing many of them costs one lookup
            # rather than one each. Nautobot makes `(device, name)` unique, so there is no
            # ambiguous match to report.
            interface = tonb_nbutils.get_device_interfaces_by_name(device).get(self.name)
            if interface is None:
                self.adapter.job.logger.error(
                    f"Unable to find an Interface with the name {self.name} on Device named {self.device_name} "
                    f"with an ID of {device.id} to delete"
                )
                return_super = False
            else:
                # The addresses on it are not touched here. Each is an `InterfaceAddress` child of
                # this Interface, so DiffSync deletes them in their own right, and that model is
                # what knows to leave an address a second Interface also holds.
                # Attached interfaces do not have a status to update.
                self.safe_delete(interface, None, self.adapter.safe_delete_tag)
            if return_super:
                return super().delete()
        else:
            self.adapter.job.logger.warning(
                f"Unable to retrieve Device named {self.device_name}, so Interface named {self.name} "
                "will not be deleted."
            )

        return None

    def update(self, attrs):
        """Update Interface object in Nautobot."""
        device = tonb_nbutils.get_syncable_device(self.device_name, scope=self.adapter.device_scope)
        if device:
            return_super = True
            # Every Interface of the Device at once, so a Device with many of them changing costs
            # one lookup rather than one each. Nautobot makes `(device, name)` unique, so there is
            # no ambiguous match to report.
            interface = tonb_nbutils.get_device_interfaces_by_name(device).get(self.name)
            if interface is None:
                self.adapter.job.logger.error(
                    f"Unable to find an Interface with the name {self.name} on Device named {device.name} "
                    f"with an ID of {device.id} to update"
                )
                return_super = False
            else:
                attrs = self.clear_the_way_to_virtual(interface, attrs)
                if attrs.get("description"):
                    interface.description = attrs["description"]
                if attrs.get("enabled") is not None:
                    # `False` is a value here, not an absence: it disables the Interface.
                    interface.enabled = attrs["enabled"]
                if attrs.get("mac_address"):
                    interface.mac_address = attrs["mac_address"]
                if attrs.get("mtu"):
                    interface.mtu = attrs["mtu"]
                if attrs.get("mode"):
                    interface.mode = attrs["mode"]
                if attrs.get("type"):
                    interface.type = attrs["type"]
                # Each is set even where this run reports none, so an Interface taken out of a port
                # channel stops claiming membership of it, and a subinterface whose port stops being
                # reported is taken out from under it rather than left pointing at it.
                for field in ("lag", "parent_interface"):
                    if field not in attrs:
                        continue
                    related = (
                        tonb_nbutils.resolve_parent_interface(device, attrs[field], writer=self.adapter.writer)
                        if attrs[field]
                        else None
                    )
                    if related is not None and self.adapter.writer.holds(related):
                        # Queued this run, so it has no row for the save below to point at until the
                        # queue is written. Set before the save, it stands or falls with the update.
                        self.adapter.flush_pending_writes()
                    if related is not None and self.adapter.writer.holds(related):
                        # Its insert was refused when the queue was written.
                        self.adapter.job.logger.warning(
                            f"Unable to set {field} on Interface {self.name} on Device {device.name}: "
                            f"{attrs[field]} could not be written"
                        )
                        return_super = False
                    else:
                        setattr(interface, field, related)
                if attrs.get("mgmt_only"):
                    interface.mgmt_only = attrs["mgmt_only"]
                # Set even where IP Fabric now reports nothing, so a state that stops being
                # reported is cleared rather than left saying what an earlier run found.
                for attribute, custom_field in INTERFACE_STATE_FIELDS.items():
                    if attribute in attrs:
                        interface.cf[custom_field] = attrs[attribute]
                try:
                    tonb_nbutils.tag_object(nautobot_object=interface, custom_field=LAST_SYNCHRONIZED_CF_NAME)
                except (DjangoBaseDBError, ValidationError) as error:
                    # Naming what was refused, and what was being written: without them an
                    # operator reading the Job Result has no way to tell a rejected type from a
                    # rejected relation, and the attributes are what say which.
                    self.adapter.job.logger.error(
                        "Unable to write Interface %s on Device %s: %s. The sync was setting %s.",
                        self.name,
                        device.name,
                        error,
                        ", ".join(f"{field}={value!r}" for field, value in sorted(attrs.items())) or "nothing",
                    )
                    return_super = False
            if return_super:
                return super().update(attrs)

        else:
            self.adapter.job.logger.warning(
                f"Unable to retrieve a Device named {self.device_name}, so unable to update "
                f"its interface named {self.name}"
            )
        return None

    def clear_the_way_to_virtual(self, interface, attrs):
        """Remove a Cable that would stop an Interface becoming virtual, or hold the change back.

        Nautobot refuses a Cable on a virtual Interface. A Junos tunnel unit such as `st0.0` was
        synced with the default type in earlier releases, since nothing in its name resolves one, and
        so was cabled from IP Fabric's connectivity matrix, which reports tunnel adjacencies as links.
        Typed as what it is, the Cable is one Nautobot does not allow and this sync would not create.

        It is removed rather than left to the Cable's own diff, which runs after every Interface and
        so too late for this one. Under Safe Delete Mode nothing is removed, so the type and the
        parent that depends on it are held back instead, and the Interface is left as it was. Both
        outcomes are counted rather than named, reported with the rest of Safe Delete's tally.
        """
        if attrs.get("type") not in NONCONNECTABLE_IFACE_TYPES or interface.cable is None:
            return attrs
        if self.adapter.safe_delete_mode:
            self.adapter.safe_delete_tally[
                (
                    "Interface",
                    "left with their type and parent unchanged, a Cable they hold being kept by Safe Delete Mode",
                )
            ] += 1
            return {field: value for field, value in attrs.items() if field not in ("type", "parent_interface")}
        try:
            with tonb_nbutils.change_logging_not_deferred():
                interface.cable.delete()
        except (ProtectedError, DjangoBaseDBError) as error:
            self.adapter.job.logger.error(
                "Unable to remove the Cable on Interface %s on Device %s, so it cannot be made virtual: %s",
                self.name,
                self.device_name,
                error,
            )
            return {field: value for field, value in attrs.items() if field not in ("type", "parent_interface")}
        interface.refresh_from_db()
        self.adapter.safe_delete_tally[("Cable", "deleted, the Interface they ended on being virtual")] += 1
        return attrs


class InterfaceAddress(DiffSyncExtras):
    """An IP Address configured on a Device Interface.

    Its own model rather than a field of the Interface, because an Interface can carry several: a
    secondary address, an FHRP virtual address, and IPv6 alongside IPv4. As a model each one diffs on
    its own, so an Interface gaining a third address reports that address rather than its whole set,
    and one IP Fabric stops reporting is removed without touching the rest.

    Identified by host rather than by address. Nautobot makes an address unique within its parent
    Prefix and the mask is the attribute that changes, so keying on the mask as well would report a
    corrected mask as one address replacing another.
    """

    _modelname = "interface_address"
    _identifiers = ("device_name", "interface_name", "host")
    _attributes = ("mask_length", "is_primary", "status")

    device_name: str
    interface_name: str
    host: str
    mask_length: int
    is_primary: bool = False
    status: str = "Active"

    @staticmethod
    def find_interface(adapter, device_name: str, interface_name: str):
        """Return the `(Device, Interface)` to hang the address off, reporting whichever is missing.

        The Interface may have been queued earlier in this run rather than written, so the queue is
        asked first, as `Interface.create` asks it for its Device. A queued Interface is keyed on its
        Device's primary key, so the Device is resolved first in that case.

        Otherwise it is read afresh. The by Device lookup a delete uses is cached, so it would see
        neither an Interface this run created nor an address written onto one it did.
        """
        if adapter.writer.batched:
            # Only when batched, since resolving the Device first costs a query nothing is queued for.
            device = adapter.writer.find(NautobotDevice, device_name) or tonb_nbutils.get_syncable_device(
                device_name, scope=adapter.device_scope
            )
            if device is not None:
                queued = adapter.writer.find(NautobotInterface, (device.pk, interface_name))
                if queued is not None:
                    return device, queued
        interface = tonb_nbutils.get_tagged_interface(
            device_name,
            interface_name,
            scope=adapter.device_scope,
            logger=adapter.job.logger,
        )
        if interface is None:
            return None, None
        return interface.device, interface

    @staticmethod
    def primary_field(address_object) -> str:
        """Return the Device field that records an address of this version as primary."""
        return "primary_ip4" if address_object.ip_version == 4 else "primary_ip6"

    @classmethod
    def clear_primary(cls, adapter, device, address_object) -> None:
        """Stop the Device recording the address as its primary one.

        Cleared only where the Device still points at this address. Whichever address becomes
        primary instead is a different model, and DiffSync does not order the two, so a demotion
        that cleared the field outright could undo a promotion already applied. Keyed on identity,
        the two settle in either order: applied after the promotion this is a no-op, and applied
        before it the promotion writes the field again.
        """
        field = cls.primary_field(address_object)
        if getattr(device, f"{field}_id") != address_object.pk:
            return
        try:
            adapter.writer.set_later(device, {field: None})
        except (DjangoBaseDBError, ValidationError):
            adapter.job.logger.error(
                f"Unable to stop recording {address_object.address} as the {field} of Device named {device.name}"
            )

    @classmethod
    def assign_primary(cls, adapter, device, address_object) -> None:
        """Record the address as the Device's primary one for its IP version.

        A validated save, so the refusal is reported rather than written. It validates the whole
        Device, so a Device this sync deliberately wrote despite `Device.clean()`, one whose
        Platform names a different Manufacturer to its DeviceType, is refused here for a reason
        that has nothing to do with the address, and keeps whatever primary it had.
        """
        field = cls.primary_field(address_object)
        try:
            # Batched, deferred for the same reason `Interface.create` defers it: the address is only
            # queued, and the Device may be too, so its insert would carry a foreign key to a row not
            # yet written.
            adapter.writer.set_later(device, {field: address_object})
        except (DjangoBaseDBError, ValidationError):
            adapter.job.logger.error(
                f"Unable to record {address_object.address} as the {field} of Device named {device.name}"
            )

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create the address in Nautobot and assign it to its Interface."""
        device, interface = cls.find_interface(adapter, ids["device_name"], ids["interface_name"])
        if interface is None:
            return None
        address = f"{ids['host']}/{attrs['mask_length']}"
        if adapter.strict.prefixes and not tonb_nbutils.covering_prefix_exists(address):
            # A Prefix created here would hide the unaccounted address space strict mode is meant to surface.
            adapter.addresses_outside_every_prefix.append(f"{address} on {ids['device_name']}:{ids['interface_name']}")
            return None
        try:
            address_object = tonb_nbutils.create_ip(
                ip_address=ids["host"],
                mask_length=attrs["mask_length"],
                status=attrs.get("status", "Active"),
                object_pk=interface,
                logger=adapter.job.logger,
                writer=adapter.writer,
                tenant=adapter.tenant,
            )
        except tonb_nbutils.BelongsToAnotherTenant as error:
            record_other_tenant(adapter, error)
            return None
        if address_object is None:
            adapter.job.logger.warning(
                f"Unable to write an IPAddress of {ids['host']}/{attrs['mask_length']} for Interface "
                f"named {ids['interface_name']} on Device named {ids['device_name']}"
            )
            return None
        if attrs.get("is_primary"):
            cls.assign_primary(adapter, device, address_object)
        return super().create(ids=ids, adapter=adapter, attrs=attrs)

    def update(self, attrs):
        """Correct the mask IP Fabric reports for the address, and whether it is the Device's primary."""
        device, interface = self.find_interface(self.adapter, self.device_name, self.interface_name)
        if interface is None:
            return None
        try:
            address_object = interface.ip_addresses.get(host=self.host, **tonb_nbutils.run_namespace_filter())
        except IPAddress.DoesNotExist:
            self.adapter.job.logger.error(
                f"Unable to find an IPAddress of {self.host} on Interface named {self.interface_name} "
                f"on Device named {self.device_name} to update"
            )
            return None
        except IPAddress.MultipleObjectsReturned:
            self.adapter.job.logger.error(
                f"Multiple IPAddresses of {self.host} on Interface named {self.interface_name} on "
                f"Device named {self.device_name}, so none is updated"
            )
            return None
        if "mask_length" in attrs:
            address_object.mask_length = attrs["mask_length"]
            try:
                address_object.validated_save()
            except (DjangoBaseDBError, ValidationError):
                self.adapter.job.logger.error(
                    f"Unable to change the mask of IPAddress {self.host} to /{attrs['mask_length']} on "
                    f"Interface named {self.interface_name} on Device named {self.device_name}"
                )
                return None
        if "is_primary" in attrs:
            # `in attrs` rather than a truth test: an address that stops being primary reports
            # `False`, which is a value to act on rather than an attribute left unset.
            if attrs["is_primary"]:
                self.assign_primary(self.adapter, device, address_object)
            else:
                self.clear_primary(self.adapter, device, address_object)
        return super().update(attrs)

    def delete(self) -> Optional["DiffSyncModel"]:
        """Remove the address IP Fabric no longer reports for the Interface.

        Deleted only where no other Interface holds it. An address IP Fabric reports on two
        Interfaces is one row in Nautobot, and removing it for one would take it from both.
        """
        _device, interface = self.find_interface(self.adapter, self.device_name, self.interface_name)
        if interface is None:
            return None
        address_object = interface.ip_addresses.filter(host=self.host, **tonb_nbutils.run_namespace_filter()).first()
        if address_object is None:
            self.adapter.job.logger.warning(
                f"Unable to find an IPAddress of {self.host} on Interface named {self.interface_name} "
                f"on Device named {self.device_name} to delete"
            )
            return None
        if any(other.id != interface.id for other in address_object.interfaces.all()):
            interface.ip_addresses.remove(address_object)
            return super().delete()
        self.safe_delete(address_object, SAFE_DELETE_IPADDRESS_STATUS, self.adapter.safe_delete_tag)
        return super().delete()


class Vlan(DiffSyncExtras):
    """VLAN model."""

    _modelname = "vlan"
    _identifiers = ("vid", "location")
    _shortname = ("vid",)
    _attributes = ("name", "status", "description", "in_vlan_group")

    name: str
    vid: int
    status: str
    location: str
    description: Optional[str] = None
    # Whether the VLAN is filed under a VLAN Group, which is what makes Nautobot constrain one VLAN
    # ID to one VLAN at a Location. Diffed rather than applied on create alone, or a VLAN Nautobot
    # already held would stay ungrouped and unconstrained for as long as nothing else about it
    # changed. False on both sides where the Location's group cannot be had.
    in_vlan_group: bool = False
    vlan_pk: Optional[UUID] = None

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create VLANs in Nautobot under the site."""
        status = attrs["status"].lower().capitalize()
        location_name = ids["location"]
        vlan_id = ids["vid"]
        vlan_name = attrs["name"]
        # A Location queued earlier in this run is not in the database yet, so it is looked for
        # there first. Falls through to the database, which is where it is on any other run.
        location = adapter.writer.find(NautobotLocation, location_name)
        if location is not None and attrs.get("in_vlan_group") and adapter.writer.holds(location):
            # A VLAN Group points at a Location, so the Location has to exist before the group can.
            # Under Bulk Write Mode it is still queued at this point, so the queue is written out
            # first. That costs one batch boundary on the run's first VLAN and nothing afterwards,
            # since the Location is in the database from then on.
            adapter.flush_pending_writes()
            location = None
        # Cached for the run, since every VLAN at a site asks the same question. The lookup reports
        # an ambiguous or missing Location itself, leaving only the consequence to say here.
        location = location or tonb_nbutils.get_location_object(location_name, logger=adapter.job.logger)
        if location is None:
            adapter.job.logger.error(
                f"Unable to retrieve a Location with the name {location_name}, "
                f"unable to create a VLAN named {vlan_name} and VLAN ID {vlan_id}"
            )
        else:
            description = attrs.get("description")
            if adapter.job.debug:
                adapter.job.logger.debug("Creating VLAN: %s description: %s", vlan_name, description)
            # The Location's VLAN Group is what makes one VLAN ID mean one VLAN there, which is
            # what this model identifies a VLAN by.
            vlan_group = tonb_nbutils.get_vlan_group_for_location(
                location,
                create=adapter.may_create("vlan_groups"),
                logger=adapter.job.logger,
            )
            try:
                vlan = tonb_nbutils.create_vlan(
                    vlan_name=vlan_name,
                    vlan_id=vlan_id,
                    vlan_status=status,
                    location_obj=location,
                    description=description,
                    logger=adapter.job.logger,
                    writer=adapter.writer,
                    vlan_group=vlan_group,
                    tenant=adapter.tenant,
                )
            except tonb_nbutils.BelongsToAnotherTenant as error:
                record_other_tenant(adapter, error)
                return None
            if vlan:
                return super().create(ids=ids, adapter=adapter, attrs=attrs)
            if adapter.job.debug:
                adapter.job.logger.debug(
                    f"Unable to get or create a VLAN named {vlan_name} with VLAN ID {vlan_id} at location named {location_name}"
                )
        return None

    def delete(self) -> Optional["DiffSyncModel"]:
        """Delete."""
        try:
            vlan = VLAN.objects.get(pk=self.vlan_pk)
        except VLAN.DoesNotExist:
            self.adapter.job.logger.error(
                f"Unable to find a VLAN with VLAN ID {self.vid} at {self.location} and an ID of {self.vlan_pk}"
            )
        else:
            self.safe_delete(
                vlan,
                SAFE_DELETE_VLAN_STATUS,
                self.adapter.safe_delete_tag,
            )
            return super().delete()
        return None

    def update(self, attrs):
        """Update VLAN object in Nautobot."""
        try:
            vlan = VLAN.objects.get(pk=self.vlan_pk)
        except VLAN.DoesNotExist:
            self.adapter.job.logger.error(
                f"Could not find a VLAN with VLAN ID {self.vid} at a Location named {self.location} "
                f"and an ID of {self.vlan_pk}, unable to perform updates"
            )
            return None
        if "name" in attrs:
            vlan.name = attrs["name"]
        if attrs.get("status") == "Active":
            if not vlan.status == "Active":
                vlan.status = resolve_status(self.adapter, "Active", ColorChoices.COLOR_GREEN)
            vlan.tags.remove(self.adapter.safe_delete_tag)
        if attrs.get("description"):
            vlan.description = attrs.get("description")
        if attrs.get("in_vlan_group") and vlan.vlan_group_id is None:
            self.file_under_location_group(vlan)
        try:
            tonb_nbutils.tag_object(nautobot_object=vlan, custom_field=LAST_SYNCHRONIZED_CF_NAME)
        except (DjangoBaseDBError, ValidationError):
            self.adapter.job.logger.warning(
                f"Unable to perform a validated_save() on VLAN {vlan.name} with an ID of {vlan.id}"
            )
            return None
        return super().update(attrs)

    def file_under_location_group(self, vlan):
        """Put a VLAN Nautobot holds ungrouped into its Location's VLAN Group.

        What adopts the VLANs that predate the group. Only ever fills an empty group: one already
        filed keeps the group it has, since the constraint is what this needs and re-filing would
        fight whatever put it there.
        """
        location = NautobotLocation.objects.filter(name=self.location).first()
        if location is None:
            return
        group = tonb_nbutils.get_vlan_group_for_location(
            location,
            create=self.adapter.may_create("vlan_groups"),
            logger=self.adapter.job.logger,
        )
        if group is None:
            return
        clash = (
            VLAN.objects.filter(vlan_group=group)
            .filter(Q(vid=vlan.vid) | Q(name=vlan.name))
            .exclude(pk=vlan.pk)
            .first()
        )
        if clash is not None:
            self.adapter.job.logger.warning(
                "VLAN %s (VLAN ID %s) at %s is left ungrouped: the VLAN Group there already holds "
                "%s (VLAN ID %s), and a group makes both the VLAN ID and the name unique within it.",
                vlan.name,
                vlan.vid,
                self.location,
                clash.name,
                clash.vid,
            )
            return
        vlan.vlan_group = group


class RouteTarget(DiffSyncExtras):
    """Route Target model.

    Carries no attributes, only its identity. IP Fabric reports a route target as the value itself
    and nothing else, so there is never anything to update: a target either exists in Nautobot or it
    does not. Nautobot's own description and tenant are left alone, which lets an operator annotate
    one without the sync overwriting the annotation on the next run.

    Top level and ahead of VRFs, so the targets a VRF names exist by the time it is written.
    """

    _modelname = "route_target"
    _identifiers = ("name",)

    name: str

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create a Route Target in Nautobot."""
        try:
            route_target = tonb_nbutils.create_route_target(
                ids["name"], logger=adapter.job.logger, tenant=adapter.tenant
            )
        except tonb_nbutils.BelongsToAnotherTenant as error:
            record_other_tenant(adapter, error)
            return None
        if route_target is None:
            return None
        return super().create(ids=ids, adapter=adapter, attrs=attrs)

    def delete(self) -> Optional["DiffSyncModel"]:
        """Delete a Route Target in Nautobot."""
        route_target = NautobotRouteTarget.objects.filter(name=self.name).first()
        if route_target is None:
            self.adapter.job.logger.error("Unable to find a Route Target named %s to delete", self.name)
            return None
        # No Status to move it to, so a safe delete marks it with the Tag alone.
        self.safe_delete(route_target, None, self.adapter.safe_delete_tag)
        return super().delete()


class Vrf(DiffSyncExtras):
    """VRF model.

    Top level rather than a child of a Location, because IP Fabric reports a VRF as network wide:
    the same routing instance is configured on devices at many sites, and Nautobot holds one VRF for
    it. Which devices carry it is a separate relationship, not an attribute of the VRF.
    """

    _modelname = "vrf"
    _identifiers = ("name",)
    _attributes = ("rd", "status", "import_targets", "export_targets", "conflict")

    name: str
    rd: Optional[str] = None
    status: str
    # Sorted by both adapters, so that two reports of one set do not diff on ordering alone.
    import_targets: List[str] = []
    export_targets: List[str] = []
    conflict: str = ""

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create a VRF in the run's Namespace."""
        name = ids["name"]
        if name in adapter.ambiguous_vrf_names:
            adapter.job.logger.error(
                "Not creating a VRF named %s, as Namespace %s already holds more than one "
                "VRF of that name and IP Fabric reports nothing that tells them apart",
                name,
                tonb_nbutils.get_run_namespace(),
            )
            return None
        try:
            vrf_obj = tonb_nbutils.create_vrf(
                name=name,
                rd=attrs.get("rd"),
                vrf_status=attrs["status"],
                conflict=attrs.get("conflict", ""),
                logger=adapter.job.logger,
                writer=adapter.writer,
                tenant=adapter.tenant,
            )
        except tonb_nbutils.BelongsToAnotherTenant as error:
            record_other_tenant(adapter, error)
            return None
        if vrf_obj is None:
            return None
        tonb_nbutils.set_route_targets(
            vrf_obj,
            attrs.get("import_targets") or (),
            attrs.get("export_targets") or (),
            logger=adapter.job.logger,
            writer=adapter.writer,
        )
        return super().create(ids=ids, adapter=adapter, attrs=attrs)

    def update(self, attrs):
        """Update a VRF in Nautobot."""
        vrf_obj = tonb_nbutils.get_vrf(self.name, logger=self.adapter.job.logger)
        if vrf_obj is None:
            self.adapter.job.logger.error("Unable to find a VRF named %s to update", self.name)
            return None
        if "rd" in attrs:
            # Emptied rather than left alone when IP Fabric no longer reports one, so that a route
            # distinguisher removed from the network does not survive in Nautobot indefinitely.
            vrf_obj.rd = attrs["rd"] or None
        if "conflict" in attrs:
            vrf_obj.cf[tonb_nbutils.VRF_CONFLICT_CF_NAME] = attrs["conflict"]
        status = attrs.get("status")
        if status == "Active":
            if vrf_obj.status is None or vrf_obj.status.name != status:
                vrf_obj.status = tonb_nbutils.get_or_create_status_object(
                    status, ColorChoices.COLOR_GREEN, app_label="ipam", model="vrf"
                )
            vrf_obj.tags.remove(self.adapter.safe_delete_tag)
        try:
            # Calls validated_save() on the object.
            tonb_nbutils.tag_object(nautobot_object=vrf_obj, custom_field=LAST_SYNCHRONIZED_CF_NAME)
        except (DjangoBaseDBError, ValidationError) as err:
            self.adapter.job.logger.error("Unable to update the VRF named %s with %s. Error: %s", self.name, attrs, err)
            return None
        if "import_targets" in attrs or "export_targets" in attrs:
            # Read from the model for whichever of the two did not change, since both are written
            # together and `attrs` carries only what differs.
            tonb_nbutils.set_route_targets(
                vrf_obj,
                attrs.get("import_targets", self.import_targets),
                attrs.get("export_targets", self.export_targets),
                logger=self.adapter.job.logger,
                writer=self.adapter.writer,
            )
        return super().update(attrs)

    def delete(self) -> Optional["DiffSyncModel"]:
        """Delete a VRF in Nautobot."""
        vrf_obj = tonb_nbutils.get_vrf(self.name, logger=self.adapter.job.logger)
        if vrf_obj is None:
            self.adapter.job.logger.error("Unable to find a VRF named %s to delete", self.name)
            return None
        self.safe_delete(
            vrf_obj,
            SAFE_DELETE_VRF_STATUS,
            self.adapter.safe_delete_tag,
        )
        return super().delete()


class VrfDeviceAssignment(DiffSyncExtras):
    """The record that a Device carries a VRF.

    A model of its own rather than a list of VRFs on the Device, because that is the shape of the
    data at both ends: IP Fabric reports one row per device per VRF, and Nautobot holds one
    `VRFDeviceAssignment` per pair. Each therefore diffs alone, so a Device that picks up one more
    VRF reports that assignment rather than its whole set.

    Carries no attributes. The assignment's own route distinguisher and name are inherited from the
    VRF when it is written, so there is nothing about a pair that can change without the pair itself
    changing.

    Top level and last, since it needs both the VRF and the Device to have been written.
    """

    _modelname = "vrf_device_assignment"
    _identifiers = ("vrf_name", "device_name")

    vrf_name: str
    device_name: str

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Assign a VRF to a Device in Nautobot."""
        assignment = tonb_nbutils.create_vrf_device_assignment(
            vrf_name=ids["vrf_name"],
            device_name=ids["device_name"],
            scope=adapter.device_scope,
            logger=adapter.job.logger,
            writer=adapter.writer,
        )
        if assignment is None:
            return None
        return super().create(ids=ids, adapter=adapter, attrs=attrs)

    def delete(self) -> Optional["DiffSyncModel"]:
        """Remove a VRF from a Device in Nautobot."""
        assignment = tonb_nbutils.get_vrf_device_assignment(self.vrf_name, self.device_name)
        if assignment is None:
            self.adapter.job.logger.error(
                "Unable to find the VRF named %s on the Device named %s to remove it",
                self.vrf_name,
                self.device_name,
            )
            return None
        # Neither a Status nor a Tag to mark, so Safe Delete Mode leaves the assignment in place.
        self.safe_delete(assignment, None, None)
        return super().delete()


class ConsoleServerPort(DiffSyncExtras):
    """A serial port on a console server, such as an Opengear device.

    A child of its Device, as an Interface is, so it is written after the Device and removed with it.

    Each port is written on its own rather than through Bulk Write Mode's queue. A port Nautobot
    already holds is updated under its name rather than duplicated, and the ports Nautobot creates
    from a Device Type exist only once the Device has been saved.

    What IP Fabric reports about the port's configuration is kept in custom fields. Nautobot's own
    `label` is left alone, because a CMDB often has a label typed in by hand.
    """

    batched: ClassVar[bool] = False

    _modelname = "console_server_port"
    _identifiers = ("name", "device_name")
    _shortname = ("name",)
    _attributes = tuple(CONSOLE_SERVER_PORT_FIELDS)

    name: str
    device_name: str
    label: Optional[str] = None
    pinout: Optional[str] = None
    flow_control: Optional[str] = None
    logging_level: Optional[str] = None

    @staticmethod
    def find_device(adapter, device_name: str):
        """Return the Nautobot Device a port is on, or None after logging why none was found."""
        device = adapter.writer.find(NautobotDevice, device_name) or tonb_nbutils.get_syncable_device(
            device_name, scope=adapter.device_scope
        )
        if device is None:
            adapter.job.logger.warning(
                "Unable to find a Device named %s, so its Console Server Ports are not synced.", device_name
            )
        return device

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create a Console Server Port in Nautobot, or update the one of that name the Device has."""
        device = cls.find_device(adapter, ids["device_name"])
        if device is None:
            return None
        if not tonb_nbutils.write_console_server_port(device, ids["name"], attrs, logger=adapter.job.logger):
            return None
        return super().create(ids=ids, adapter=adapter, attrs=attrs)

    def update(self, attrs):
        """Update what IP Fabric reports about a Console Server Port in Nautobot."""
        device = self.find_device(self.adapter, self.device_name)
        if device is None:
            return None
        if not tonb_nbutils.write_console_server_port(device, self.name, attrs, logger=self.adapter.job.logger):
            return None
        return super().update(attrs)

    def delete(self) -> Optional["DiffSyncModel"]:
        """Delete a Console Server Port from Nautobot, or mark it under Safe Delete Mode."""
        device = self.find_device(self.adapter, self.device_name)
        if device is None:
            return None
        port = device.console_server_ports.filter(name=self.name).first()
        if port is None:
            self.adapter.job.logger.error(
                "Unable to find a Console Server Port named %s on Device %s to delete.", self.name, self.device_name
            )
            return None
        # Console Server Ports have no Status, so Safe Delete Mode tags one rather than marking it.
        self.safe_delete(port, None, self.adapter.safe_delete_tag)
        return super().delete()


class InventoryItem(DiffSyncExtras):
    """A part IP Fabric reports in a Device, such as a line card, power supply or optic.

    A child of its Device, as an Interface is, so it is written after the Device and removed with it.
    Only top-level Inventory Items are covered: IP Fabric reports parts as a flat list, so an item
    nested under another one was put there by hand.

    Each item is written on its own rather than through Bulk Write Mode's queue, so that an item
    Nautobot already holds is updated under its name rather than duplicated.
    """

    batched: ClassVar[bool] = False

    _modelname = "inventory_item"
    _identifiers = ("name", "device_name")
    _shortname = ("name",)
    _attributes = ("part_id", "serial", "manufacturer_name", "part_description", "part_version_id")

    name: str
    device_name: str
    part_id: Optional[str] = None
    serial: Optional[str] = None
    manufacturer_name: Optional[str] = None
    part_description: Optional[str] = None
    part_version_id: Optional[str] = None

    @staticmethod
    def find_device(adapter, device_name: str):
        """Return the Nautobot Device an item is in, or None after logging why none was found."""
        device = adapter.writer.find(NautobotDevice, device_name) or tonb_nbutils.get_syncable_device(
            device_name, scope=adapter.device_scope
        )
        if device is None:
            adapter.job.logger.warning(
                "Unable to find a Device named %s, so its Inventory Items are not synced.", device_name
            )
        return device

    @staticmethod
    def to_nautobot(adapter, attrs: dict) -> dict:
        """Return the attributes being written, with the Manufacturer named by `manufacturer_name` in its place.

        A Manufacturer that cannot be found or created, such as one outside the sync's scope that
        Nautobot does not hold, is written as none rather than holding back the rest of the item.
        """
        values = {key: value for key, value in attrs.items() if key != "manufacturer_name"}
        if "manufacturer_name" in attrs:
            name = attrs["manufacturer_name"]
            values["manufacturer"] = resolve_manufacturer(adapter, name) if name else None
        return values

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create an Inventory Item in Nautobot, or update the one of that name the Device has."""
        device = cls.find_device(adapter, ids["device_name"])
        if device is None:
            return None
        values = cls.to_nautobot(adapter, attrs)
        if not tonb_nbutils.write_inventory_item(device, ids["name"], values, logger=adapter.job.logger):
            return None
        return super().create(ids=ids, adapter=adapter, attrs=attrs)

    def update(self, attrs):
        """Update what IP Fabric reports about an Inventory Item in Nautobot."""
        device = self.find_device(self.adapter, self.device_name)
        if device is None:
            return None
        values = self.to_nautobot(self.adapter, attrs)
        if not tonb_nbutils.write_inventory_item(device, self.name, values, logger=self.adapter.job.logger):
            return None
        return super().update(attrs)

    def delete(self) -> Optional["DiffSyncModel"]:
        """Delete an Inventory Item from Nautobot, or mark it under Safe Delete Mode."""
        device = self.find_device(self.adapter, self.device_name)
        if device is None:
            return None
        item = device.inventory_items.filter(name=self.name, parent__isnull=True).first()
        if item is None:
            self.adapter.job.logger.error(
                "Unable to find an Inventory Item named %s on Device %s to delete.", self.name, self.device_name
            )
            return None
        # Inventory Items have no Status, so Safe Delete Mode tags one rather than marking it.
        self.safe_delete(item, None, self.adapter.safe_delete_tag)
        return super().delete()


class InterfaceVlan(DiffSyncExtras):
    """The 802.1Q configuration of a switchport: its mode and the VLANs it carries.

    A model of its own rather than attributes of the Interface, for the same reason the VRF is one:
    Nautobot refuses an Interface a VLAN that is not available at its Device's Location, and VLANs
    are written as children of that Location, which happens after the Devices under it. Kept top
    level and last, it is written once both the Interface and the VLANs exist.

    Only switchports carry one of these, on either side. An Interface IP Fabric stops reporting as a
    switchport is therefore a delete, which clears the mode and the VLANs it carried rather than
    removing anything; the Interface and the VLANs both remain.

    VLAN IDs rather than VLAN names, because a VLAN is identified by its ID at a Location and the
    switchport table reports IDs.
    """

    _modelname = "interface_vlan"
    _identifiers = ("device_name", "interface_name")
    _attributes = ("mode", "untagged_vid", "tagged_vids")

    device_name: str
    interface_name: str
    mode: str
    untagged_vid: Optional[int] = None
    tagged_vids: List[int] = []

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Set an Interface's 802.1Q mode and VLANs in Nautobot."""
        if not tonb_nbutils.set_interface_vlans(
            device_name=ids["device_name"],
            interface_name=ids["interface_name"],
            mode=attrs["mode"],
            untagged_vid=attrs.get("untagged_vid"),
            tagged_vids=attrs.get("tagged_vids") or [],
            scope=adapter.device_scope,
            logger=adapter.job.logger,
            writer=adapter.writer,
        ):
            return None
        return super().create(ids=ids, adapter=adapter, attrs=attrs)

    def update(self, attrs):
        """Change an Interface's 802.1Q mode or the VLANs it carries."""
        if not tonb_nbutils.set_interface_vlans(
            device_name=self.device_name,
            interface_name=self.interface_name,
            mode=attrs.get("mode", self.mode),
            untagged_vid=attrs["untagged_vid"] if "untagged_vid" in attrs else self.untagged_vid,
            tagged_vids=attrs["tagged_vids"] if "tagged_vids" in attrs else self.tagged_vids,
            scope=self.adapter.device_scope,
            logger=self.adapter.job.logger,
            writer=self.adapter.writer,
        ):
            return None
        return super().update(attrs)

    def delete(self) -> Optional["DiffSyncModel"]:
        """Take an Interface out of 802.1Q mode in Nautobot.

        Nothing is deleted, so Safe Delete Mode does not apply: the Interface and the VLANs both
        remain, and what goes is the mode and the references between them.
        """
        if not tonb_nbutils.set_interface_vlans(
            device_name=self.device_name,
            interface_name=self.interface_name,
            mode="",
            untagged_vid=None,
            tagged_vids=[],
            scope=self.adapter.device_scope,
            logger=self.adapter.job.logger,
            writer=self.adapter.writer,
        ):
            return None
        return super().delete()


class InterfaceVrf(DiffSyncExtras):
    """The VRF an Interface belongs to.

    A model of its own rather than an attribute of the Interface, because of when it can be
    written rather than where it belongs: Nautobot refuses an Interface a VRF that is not assigned
    to the Interface's Device, and those assignments cannot exist until every Device has been
    written, which is after its Interfaces have been. Kept top level and last, it is written once
    both are there.

    Only Interfaces that are in a VRF carry one of these, on either side. An Interface IP Fabric
    stops reporting a VRF for is therefore a delete, which takes the Interface out of the VRF
    rather than removing anything; the Interface and the VRF both remain.
    """

    _modelname = "interface_vrf"
    _identifiers = ("device_name", "interface_name")
    _attributes = ("vrf_name",)

    device_name: str
    interface_name: str
    vrf_name: str

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Put an Interface in a VRF in Nautobot."""
        if not tonb_nbutils.set_interface_vrf(
            device_name=ids["device_name"],
            interface_name=ids["interface_name"],
            vrf_name=attrs["vrf_name"],
            scope=adapter.device_scope,
            logger=adapter.job.logger,
            writer=adapter.writer,
        ):
            return None
        return super().create(ids=ids, adapter=adapter, attrs=attrs)

    def update(self, attrs):
        """Move an Interface from one VRF to another in Nautobot."""
        if not tonb_nbutils.set_interface_vrf(
            device_name=self.device_name,
            interface_name=self.interface_name,
            vrf_name=attrs["vrf_name"],
            scope=self.adapter.device_scope,
            logger=self.adapter.job.logger,
            writer=self.adapter.writer,
        ):
            return None
        return super().update(attrs)

    def delete(self) -> Optional["DiffSyncModel"]:
        """Take an Interface out of its VRF in Nautobot.

        Nothing is deleted, so Safe Delete Mode does not apply: the Interface and the VRF both
        remain, and what goes is the reference between them, which is an attribute of the Interface.
        """
        if not tonb_nbutils.set_interface_vrf(
            device_name=self.device_name,
            interface_name=self.interface_name,
            vrf_name=None,
            scope=self.adapter.device_scope,
            logger=self.adapter.job.logger,
            writer=self.adapter.writer,
        ):
            return None
        return super().delete()


class Prefix(DiffSyncExtras):
    """Prefix model.

    Top level and first, so the addresses written under each Interface land in a synced Prefix
    rather than one created for them. The Locations a Prefix is seen at are a separate model, written
    after the Locations themselves.

    Identified by the network in CIDR notation, which is unique within the run's Namespace. The
    Nautobot adapter reports any status other than the Safe Delete Mode one as Active, so a Prefix's
    own status is left alone.
    """

    _modelname = "prefix"
    _identifiers = ("prefix",)
    _attributes = ("status",)

    prefix: str
    status: str = "Active"

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create a Prefix in the run's Namespace, or adopt the one already there.

        Strict about Prefixes, one already there is adopted and none is created. A network Nautobot
        does not hold is recorded instead, and reported with the others once the sync is over.
        """
        create = not adapter.strict.prefixes
        try:
            prefix_obj = tonb_nbutils.create_prefix(
                ids["prefix"], create=create, logger=adapter.job.logger, tenant=adapter.tenant
            )
        except tonb_nbutils.BelongsToAnotherTenant as error:
            record_other_tenant(adapter, error)
            return None
        if prefix_obj is None:
            if not create:
                adapter.prefixes_not_created.add(ids["prefix"])
            return None
        return super().create(ids=ids, adapter=adapter, attrs=attrs)

    def update(self, attrs):
        """Restore a Prefix Safe Delete Mode marked, now that IP Fabric reports it again.

        Status is the only attribute and both sides report it as Active otherwise, so this is the only
        update a Prefix gets.
        """
        prefix_obj = tonb_nbutils.get_prefix(self.prefix)
        if prefix_obj is None:
            self.adapter.job.logger.error("Unable to find a Prefix of %s to update", self.prefix)
            return None
        prefix_obj.status = tonb_nbutils.get_status_for_model(NautobotPrefix, "Active")
        prefix_obj.tags.remove(self.adapter.safe_delete_tag)
        try:
            # Calls validated_save() on the object.
            tonb_nbutils.tag_object(nautobot_object=prefix_obj, custom_field=LAST_SYNCHRONIZED_CF_NAME)
        except (DjangoBaseDBError, ValidationError) as err:
            self.adapter.job.logger.error("Unable to update the Prefix %s with %s. Error: %s", self.prefix, attrs, err)
            return None
        return super().update(attrs)

    def delete(self) -> Optional["DiffSyncModel"]:
        """Delete a Prefix IP Fabric no longer reports.

        Nautobot refuses to delete a Prefix that still holds addresses. That refusal is logged when
        the queued deletions run, and the Prefix stays.
        """
        prefix_obj = tonb_nbutils.get_prefix(self.prefix)
        if prefix_obj is None:
            self.adapter.job.logger.error("Unable to find a Prefix of %s to delete", self.prefix)
            return None
        self.safe_delete(prefix_obj, SAFE_DELETE_PREFIX_STATUS, self.adapter.safe_delete_tag)
        return super().delete()


class PrefixLocation(DiffSyncExtras):
    """The record that a Prefix is seen at a Location.

    A model of its own rather than a list on the Prefix, for when it can be written: the Prefix has
    to exist before the addresses under it, which are written with their Location, and the Location
    may only be created by this same run. Top level and after the Location tree, it is written once
    both are there. As a model of its own each pair also diffs alone, so a network newly seen at one
    more site reports that one assignment rather than the Prefix's whole set.

    Carries no attributes, and removing one deletes nothing: the Prefix and the Location both remain,
    so Safe Delete Mode does not apply.
    """

    _modelname = "prefix_location"
    _identifiers = ("prefix", "location_name")

    prefix: str
    location_name: str

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Record a Prefix at a Location in Nautobot."""
        if prefix_was_skipped(adapter, ids["prefix"]):
            return None
        if not tonb_nbutils.add_prefix_location(
            ids["prefix"], ids["location_name"], logger=adapter.job.logger, writer=adapter.writer
        ):
            adapter.prefix_locations_not_found[ids["location_name"]] += 1
            return None
        return super().create(ids=ids, adapter=adapter, attrs=attrs)

    def delete(self) -> Optional["DiffSyncModel"]:
        """Stop recording a Prefix at a Location IP Fabric no longer sees it at."""
        if not tonb_nbutils.remove_prefix_location(self.prefix, self.location_name, logger=self.adapter.job.logger):
            return None
        return super().delete()


class PrefixVlan(DiffSyncExtras):
    """The VLAN a Prefix is in.

    A model of its own for the same reason the Locations of a Prefix are: VLANs are written as
    children of their Location, after the Prefix, so the VLAN is set once both exist. Only a network
    IP Fabric reports a VLAN for carries one of these, on either side, so a network IP Fabric stops
    reporting a VLAN for is a delete, which takes the Prefix out of its VLAN and deletes nothing.

    Nautobot holds one VLAN per Prefix, while IP Fabric reports one per address. Where the addresses
    of a network name more than one site and VLAN ID, none is recorded and `conflict` names them, as a
    VRF's route distinguisher is handled.
    """

    _modelname = "prefix_vlan"
    # Written object by object, after what it terminates on or points at; see `DiffSyncExtras.batched`.
    batched: ClassVar[bool] = False
    _identifiers = ("prefix",)
    _attributes = ("vid", "location_name", "conflict")

    prefix: str
    vid: Optional[int] = None
    location_name: Optional[str] = None
    conflict: str = ""

    @staticmethod
    def write(adapter, prefix: str, attrs) -> bool:
        """Set the Prefix's VLAN and conflict to `attrs`, returning whether it was written.

        A VLAN Nautobot does not hold is counted and reported once at the end of the sync, and the
        Prefix is left as it is, so that a later run sets it once the VLAN exists.
        """
        vlan_obj = None
        if attrs["vid"] is not None:
            vlan_obj = tonb_nbutils.get_vlan_at_location_name(attrs["vid"], attrs["location_name"])
            if vlan_obj is None:
                adapter.prefix_vlans_not_found[(attrs["location_name"], attrs["vid"])] += 1
                return False
        return tonb_nbutils.set_prefix_vlan(prefix, vlan_obj, attrs["conflict"], logger=adapter.job.logger)

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Record the VLAN IP Fabric reports a Prefix in."""
        if prefix_was_skipped(adapter, ids["prefix"]):
            return None
        if not cls.write(adapter, ids["prefix"], {"vid": None, "location_name": None, "conflict": "", **attrs}):
            return None
        return super().create(ids=ids, adapter=adapter, attrs=attrs)

    def update(self, attrs):
        """Move a Prefix to the VLAN IP Fabric now reports, or record that it reports more than one."""
        merged = {"vid": self.vid, "location_name": self.location_name, "conflict": self.conflict, **attrs}
        if not self.write(self.adapter, self.prefix, merged):
            return None
        return super().update(attrs)

    def delete(self) -> Optional["DiffSyncModel"]:
        """Take a Prefix out of the VLAN IP Fabric no longer reports it in."""
        if not tonb_nbutils.set_prefix_vlan(self.prefix, None, "", logger=self.adapter.job.logger):
            return None
        return super().delete()


class HostAddress(DiffSyncExtras):
    """The IP Address of a host IP Fabric discovers, such as a server or virtual machine seen in ARP.

    Top level and after the Prefixes, since a host is reported without a mask and takes the length of
    the synced Prefix that covers it. Matched as an interface address is, so an address Nautobot holds
    already is adopted rather than duplicated. One an Interface holds is an interface address, and is
    neither loaded nor removed here.
    """

    _modelname = "host_address"
    # Written object by object, since a host's details are saved onto its address; see `DiffSyncExtras.batched`.
    batched: ClassVar[bool] = False
    _identifiers = ("host",)
    _attributes = ("mask_length", "dns_name", "mac_address", "status")

    host: str
    mask_length: int
    dns_name: str = ""
    mac_address: str = ""
    status: str = "Active"

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create, or adopt, the IP Address of a host IP Fabric discovered."""
        address = f"{ids['host']}/{attrs['mask_length']}"
        if adapter.strict.prefixes and not tonb_nbutils.covering_prefix_exists(address):
            # Reported with the addresses on Interfaces that no Prefix covers.
            adapter.addresses_outside_every_prefix.append(f"{address} (host)")
            return None
        try:
            # Written at once, since the host's details are saved onto it straight after.
            ip_obj = tonb_nbutils.create_ip(
                ids["host"],
                attrs["mask_length"],
                logger=adapter.job.logger,
                writer=ImmediateWriter(),
                tenant=adapter.tenant,
            )
        except tonb_nbutils.BelongsToAnotherTenant as error:
            record_other_tenant(adapter, error)
            return None
        if ip_obj is None or not tonb_nbutils.set_host_details(
            ip_obj, attrs.get("dns_name", ""), attrs.get("mac_address", ""), logger=adapter.job.logger
        ):
            return None
        return super().create(ids=ids, adapter=adapter, attrs=attrs)

    def update(self, attrs):
        """Correct a host's mask, DNS name or MAC address, or restore one Safe Delete Mode marked."""
        ip_obj = tonb_nbutils.get_host_address(self.host)
        if ip_obj is None:
            self.adapter.job.logger.error("Unable to find an IP Address of %s to update", self.host)
            return None
        if "mask_length" in attrs:
            ip_obj.mask_length = attrs["mask_length"]
        if attrs.get("status") == "Active":
            # The Nautobot side reports any status other than Safe Delete Mode's as Active, so this
            # is a host that IP Fabric reports again.
            ip_obj.status = tonb_nbutils.get_status_for_model(IPAddress, "Active")
            ip_obj.tags.remove(self.adapter.safe_delete_tag)
        merged = {"dns_name": self.dns_name, "mac_address": self.mac_address, **attrs}
        if not tonb_nbutils.set_host_details(
            ip_obj, merged["dns_name"], merged["mac_address"], logger=self.adapter.job.logger
        ):
            return None
        return super().update(attrs)

    def delete(self) -> Optional["DiffSyncModel"]:
        """Remove a host IP Fabric no longer reports, through Safe Delete Mode like any other object.

        An address an Interface has come to hold since the load belongs to that Interface instead, and
        is left alone.
        """
        ip_obj = tonb_nbutils.get_host_address(self.host)
        if ip_obj is None:
            self.adapter.job.logger.error("Unable to find an IP Address of %s to delete", self.host)
            return None
        if not ip_obj.interfaces.exists():
            self.safe_delete(ip_obj, SAFE_DELETE_IPADDRESS_STATUS, self.adapter.safe_delete_tag)
        return super().delete()


class Cable(DiffSyncExtras):
    """Cable model.

    Neither system has a stable identifier for a link, so a Cable is identified by its two endpoints
    ordered by `cables.canonical_endpoints`.
    """

    _modelname = "cable"
    # Written object by object, after what it terminates on or points at; see `DiffSyncExtras.batched`.
    batched: ClassVar[bool] = False
    _identifiers = (
        "termination_a_device",
        "termination_a_name",
        "termination_b_device",
        "termination_b_name",
    )
    _attributes = ("status",)

    termination_a_device: str
    termination_a_name: str
    termination_b_device: str
    termination_b_name: str
    status: str
    cable_pk: Optional[UUID] = None

    @staticmethod
    def describe(ids) -> str:
        """Render a link's endpoints for log messages."""
        return (
            f"{ids['termination_a_device']}:{ids['termination_a_name']} <-> "
            f"{ids['termination_b_device']}:{ids['termination_b_name']}"
        )

    @staticmethod
    def resolve_interfaces(adapter, ids):
        """Return the two Nautobot Interfaces a link terminates on, or (None, None) if either is missing.

        Cables keep the per-object write path, so this reads its Interfaces back from the database,
        where the Devices and Interfaces created earlier in the sync are by now: a Cable is not
        `batched`, so anything Bulk Write Mode queued is written before its operations run.
        """
        interface_a = tonb_nbutils.get_tagged_interface(
            ids["termination_a_device"],
            ids["termination_a_name"],
            scope=adapter.device_scope,
            logger=adapter.job.logger,
        )
        interface_b = tonb_nbutils.get_tagged_interface(
            ids["termination_b_device"],
            ids["termination_b_name"],
            scope=adapter.device_scope,
            logger=adapter.job.logger,
        )
        if not interface_a or not interface_b:
            return None, None
        return interface_a, interface_b

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create a Cable in Nautobot between the two Interfaces it terminates on."""
        job_logger = adapter.job.logger
        link = cls.describe(ids)
        interface_a, interface_b = cls.resolve_interfaces(adapter, ids)
        if not interface_a:
            job_logger.warning(f"Unable to create a Cable for {link} because an Interface could not be retrieved")
            return None

        existing_cable = interface_a.cable
        if existing_cable and tonb_cables.cable_connects(existing_cable, interface_a, interface_b):
            # Already recorded, so correct it in place rather than replacing it.
            if not tonb_cables.update_cable_status(
                existing_cable,
                attrs["status"],
                logger=job_logger,
                create_statuses=adapter.may_create("statuses"),
            ):
                return None
            return super().create(ids=ids, adapter=adapter, attrs=attrs)

        if not cls.release_interfaces(adapter, link, interface_a, interface_b):
            return None
        if tonb_cables.create_cable(
            interface_a,
            interface_b,
            attrs["status"],
            logger=job_logger,
            create_statuses=adapter.may_create("statuses"),
        ):
            return super().create(ids=ids, adapter=adapter, attrs=attrs)
        return None

    @classmethod
    def release_interfaces(cls, adapter, link, *interfaces) -> bool:
        """Remove any Cable occupying an Interface this link needs, returning False on a conflict.

        Nautobot permits one Cable per Interface, so a link that has moved cannot be recorded until
        the Cable holding its Interface is gone. Safe delete mode removes nothing, so there the
        conflict is reported and left for an operator instead.
        """
        for interface in interfaces:
            cable = interface.cable
            if cable is None:
                continue
            if adapter.safe_delete_mode:
                adapter.job.logger.warning(
                    f"Not creating a Cable for {link} because {interface.device.name}:{interface.name} is already "
                    f"cabled and Safe Delete Mode will not remove the existing Cable with an ID of {cable.id}"
                )
                return False
            if adapter.sync_ipfabric_tagged_only and not cable.tags.filter(name=SYNCED_TAG_NAME).exists():
                adapter.job.logger.warning(
                    f"Not creating a Cable for {link} because {interface.device.name}:{interface.name} is already "
                    f"cabled, and the existing Cable with an ID of {cable.id} does not carry the "
                    f"'{SYNCED_TAG_NAME}' Tag, so Sync Tagged Only will not remove it"
                )
                return False
            adapter.job.logger.info(
                f"Removing the Cable with an ID of {cable.id} from {interface.device.name}:{interface.name} "
                f"so that {link} can be recorded"
            )
            try:
                with tonb_nbutils.change_logging_not_deferred():
                    cable.delete()
            except (ProtectedError, DjangoBaseDBError) as err:
                adapter.job.logger.error(
                    f"Unable to remove the Cable with an ID of {cable.id} from "
                    f"{interface.device.name}:{interface.name}, so {link} will not be created. Error: {err}"
                )
                return False
        return True

    def retrieve_cable(self):
        """Return the Nautobot Cable this model represents, or None when it is no longer present."""
        if self.cable_pk:
            # Recorded by the Nautobot adapter while loading, so the endpoints need not be walked again.
            return NautobotCable.objects.filter(pk=self.cable_pk).select_related("status").first()
        interface_a, interface_b = self.resolve_interfaces(self.adapter, self.get_identifiers())
        if not interface_a:
            return None
        cable = interface_a.cable
        if cable and tonb_cables.cable_connects(cable, interface_a, interface_b):
            return cable
        return None

    def update(self, attrs):
        """Update a Cable's Status in Nautobot."""
        link = self.describe(self.get_identifiers())
        cable = self.retrieve_cable()
        if cable is None:
            self.adapter.job.logger.error(f"Unable to find a Cable for {link} to update")
            return None
        status = attrs.get("status")
        if status:
            if not tonb_cables.update_cable_status(
                cable,
                status,
                logger=self.adapter.job.logger,
                create_statuses=self.adapter.may_create("statuses"),
            ):
                return None
            if status == DEFAULT_CABLE_STATUS:
                cable.tags.remove(self.adapter.safe_delete_tag)
        return super().update(attrs)

    def delete(self) -> Optional["DiffSyncModel"]:
        """Delete a Cable in Nautobot."""
        link = self.describe(self.get_identifiers())
        cable = self.retrieve_cable()
        if cable is None:
            self.adapter.job.logger.info(f"No Cable for {link} remains in Nautobot, so there is nothing to delete")
            return super().delete()
        if self.adapter.safe_delete_mode:
            self.safe_delete(cable, SAFE_DELETE_CABLE_STATUS, self.adapter.safe_delete_tag)
        else:
            # Removed here rather than queued for the adapter's `sync_complete()` like the other
            # models: nothing depends on a Cable, and a queued one would still be holding an
            # Interface that a relocated link needs earlier in the same sync.
            try:
                with tonb_nbutils.change_logging_not_deferred():
                    cable.delete()
            except (ProtectedError, DjangoBaseDBError) as err:
                self.adapter.job.logger.error(f"Unable to delete the Cable for {link}. Error: {err}")
                return None
        return super().delete()


Location.model_rebuild()
Device.model_rebuild()
Interface.model_rebuild()
Vlan.model_rebuild()
Cable.model_rebuild()
