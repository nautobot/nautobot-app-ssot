# pylint: disable=duplicate-code
"""Signal handlers for IPFabric integration."""

from typing import List, Optional

from nautobot.core.choices import ColorChoices
from nautobot.core.signals import nautobot_database_ready
from nautobot.extras.choices import CustomFieldTypeChoices

from nautobot_ssot.integrations.ipfabric.constants import (
    CONSOLE_SERVER_PORT_FLOW_CONTROL_CF_NAME,
    CONSOLE_SERVER_PORT_LABEL_CF_NAME,
    CONSOLE_SERVER_PORT_LOGGING_LEVEL_CF_NAME,
    CONSOLE_SERVER_PORT_PINOUT_CF_NAME,
    INTERFACE_L1_CF_NAME,
    INTERFACE_L2_CF_NAME,
    INTERFACE_REASON_CF_NAME,
    INVENTORY_ITEM_DESCRIPTION_CF_NAME,
    INVENTORY_ITEM_VERSION_ID_CF_NAME,
    SAFE_DELETE_TAG_NAME,
    SYNCED_TAG_NAME,
)


def register_signals(sender):
    """Register signals for IPFabric integration."""
    nautobot_database_ready.connect(nautobot_database_ready_callback, sender=sender)


def create_custom_field(key: str, label: str, models: List, apps, cf_type: Optional[str] = "type_date"):
    """Create custom field on a given model instance type.

    Args:
        key (str): Natural key
        label (str): Label description
        models (List): List of Django Models
        apps: Django Apps
        cf_type: (str, optional): Type of Field. Supports 'type_text' or 'type_date'. Defaults to 'type_date'.
    """
    ContentType = apps.get_model("contenttypes", "ContentType")  # pylint:disable=invalid-name
    CustomField = apps.get_model("extras", "CustomField")  # pylint:disable=invalid-name
    if cf_type == "type_date":
        custom_field, _ = CustomField.objects.get_or_create(
            key=key,
            type=CustomFieldTypeChoices.TYPE_DATE,
            label=label,
        )
    else:
        custom_field, _ = CustomField.objects.get_or_create(
            key=key,
            type=CustomFieldTypeChoices.TYPE_TEXT,
            label=label,
        )
    for model in models:
        custom_field.content_types.add(ContentType.objects.get_for_model(model))
    custom_field.save()


def nautobot_database_ready_callback(sender, *, apps, **kwargs):  # pylint: disable=unused-argument
    """Callback function triggered by the nautobot_database_ready signal when the Nautobot database is fully ready."""
    # pylint: disable=invalid-name, too-many-locals
    Cable = apps.get_model("dcim", "Cable")
    Device = apps.get_model("dcim", "Device")
    DeviceType = apps.get_model("dcim", "DeviceType")
    Role = apps.get_model("extras", "Role")
    Interface = apps.get_model("dcim", "Interface")
    ConsoleServerPort = apps.get_model("dcim", "ConsoleServerPort")
    InventoryItem = apps.get_model("dcim", "InventoryItem")
    IPAddress = apps.get_model("ipam", "IPAddress")
    Manufacturer = apps.get_model("dcim", "Manufacturer")
    Location = apps.get_model("dcim", "Location")
    VLAN = apps.get_model("ipam", "VLAN")
    VLANGroup = apps.get_model("ipam", "VLANGroup")
    VRF = apps.get_model("ipam", "VRF")
    RouteTarget = apps.get_model("ipam", "RouteTarget")
    Prefix = apps.get_model("ipam", "Prefix")
    SoftwareVersion = apps.get_model("dcim", "SoftwareVersion")
    SoftwareImageFile = apps.get_model("dcim", "SoftwareImageFile")
    Tag = apps.get_model("extras", "Tag")
    ContentType = apps.get_model("contenttypes", "ContentType")
    location_type = apps.get_model("dcim", "LocationType")

    Tag.objects.get_or_create(
        name=SYNCED_TAG_NAME,
        defaults={
            "description": "Object synced at some point from IPFabric to Nautobot",
            "color": ColorChoices.COLOR_LIGHT_GREEN,
        },
    )
    Tag.objects.get_or_create(
        name=SAFE_DELETE_TAG_NAME,
        defaults={
            "description": "Safe Delete Mode tag to flag an object, but not delete from Nautobot.",
            "color": ColorChoices.COLOR_RED,
        },
    )
    loc_type, _ = location_type.objects.update_or_create(name="Site")
    loc_type.content_types.add(ContentType.objects.get_for_model(Device))
    loc_type.content_types.add(ContentType.objects.get_for_model(Prefix))
    loc_type.content_types.add(ContentType.objects.get_for_model(VLAN))
    synced_from_models = [
        Device,
        DeviceType,
        Interface,
        ConsoleServerPort,
        InventoryItem,
        Manufacturer,
        Location,
        VLAN,
        VLANGroup,
        Role,
        IPAddress,
        Cable,
        VRF,
        RouteTarget,
        Prefix,
        SoftwareVersion,
        SoftwareImageFile,
    ]
    create_custom_field("system_of_record", "System of Record", synced_from_models, apps=apps, cf_type="type_text")
    create_custom_field("last_synced_from_sor", "Last sync from System of Record", synced_from_models, apps=apps)
    create_custom_field("ipfabric_site_id", "IPFabric Location ID", [Location], apps=apps, cf_type="type_text")
    create_custom_field("ipfabric_type", "IPFabric Type", [Role], apps=apps, cf_type="type_text")
    create_custom_field(
        "ipfabric_unique_serial",
        "IPFabric Unique Serial Number",
        [Device],
        apps=apps,
        cf_type="type_text",
    )
    create_custom_field(INTERFACE_L1_CF_NAME, "IPFabric L1 State", [Interface], apps=apps, cf_type="type_text")
    create_custom_field(INTERFACE_L2_CF_NAME, "IPFabric L2 State", [Interface], apps=apps, cf_type="type_text")
    create_custom_field(INTERFACE_REASON_CF_NAME, "IPFabric State Reason", [Interface], apps=apps, cf_type="type_text")
    for key, label in (
        (CONSOLE_SERVER_PORT_LABEL_CF_NAME, "IPFabric Port Label"),
        (CONSOLE_SERVER_PORT_PINOUT_CF_NAME, "IPFabric Port Pinout"),
        (CONSOLE_SERVER_PORT_FLOW_CONTROL_CF_NAME, "IPFabric Port Flow Control"),
        (CONSOLE_SERVER_PORT_LOGGING_LEVEL_CF_NAME, "IPFabric Port Logging Level"),
    ):
        create_custom_field(key, label, [ConsoleServerPort], apps=apps, cf_type="type_text")
    create_custom_field(
        INVENTORY_ITEM_DESCRIPTION_CF_NAME, "IPFabric Part Description", [InventoryItem], apps=apps, cf_type="type_text"
    )
    create_custom_field(
        INVENTORY_ITEM_VERSION_ID_CF_NAME, "IPFabric Part Version ID", [InventoryItem], apps=apps, cf_type="type_text"
    )
    # What IP Fabric reported for a VRF but could not be applied, rather than nothing at all: a VRF
    # with no route distinguisher is otherwise indistinguishable from one whose devices disagreed
    # about what it should be.
    create_custom_field("ipfabric_vrf_conflict", "IPFabric VRF Conflict", [VRF], apps=apps, cf_type="type_text")
    create_custom_field("ipfabric_host_mac", "IPFabric Host MAC", [IPAddress], apps=apps, cf_type="type_text")
    # Likewise for a Prefix IP Fabric reports in more than one VLAN.
    create_custom_field(
        "ipfabric_prefix_vlan_conflict", "IPFabric Prefix VLAN Conflict", [Prefix], apps=apps, cf_type="type_text"
    )
