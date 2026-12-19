"""Signal handlers for the nautobot_ssot Proxmox VE integration."""

from django.conf import settings
from nautobot.core.choices import ColorChoices
from nautobot.core.signals import nautobot_database_ready
from nautobot.extras.choices import (
    CustomFieldTypeChoices,
    MetadataTypeDataTypeChoices,
    RelationshipTypeChoices,
    SecretsGroupAccessTypeChoices,
    SecretsGroupSecretTypeChoices,
)

from nautobot_ssot.integrations.proxmox.constants import (
    CLUSTER_TYPE_NAME,
    CONFIG_NODES_RELATIONSHIP_KEY,
    CONFIG_NODES_RELATIONSHIP_LABEL,
    CONFIG_RELATIONSHIP_DESTINATION_LABEL,
    CONFIG_VMS_RELATIONSHIP_KEY,
    CONFIG_VMS_RELATIONSHIP_LABEL,
    GLOBAL_NAMESPACE_NAME,
    HOST_RELATIONSHIP_KEY,
    HOST_RELATIONSHIP_LABEL,
    NODE_CPU_COUNT_CF,
    NODE_DEVICE_ROLE_NAME,
    NODE_DEVICE_TYPE_NAME,
    NODE_MANUFACTURER_NAME,
    NODE_MEMORY_GB_CF,
    NODE_PVE_VERSION_CF,
    PROXMOX_TAG_METADATA_DESCRIPTION,
    PROXMOX_TAG_METADATA_TYPE,
    SSOT_CUSTOM_FIELD_KEY,
    SSOT_CUSTOM_FIELD_LABEL,
    SSOT_TAG_DESCRIPTION,
    SSOT_TAG_NAME,
    VM_KEY_CF,
    VM_KEY_CF_LABEL,
    VMID_CF,
    VMID_CF_LABEL,
)

config = settings.PLUGINS_CONFIG["nautobot_ssot"]


def register_signals(sender):
    """Register signals for the Proxmox VE integration.

    Args:
        sender (NautobotAppConfig): The app config the signals are connected for.
    """
    nautobot_database_ready.connect(nautobot_database_ready_callback, sender=sender)
    nautobot_database_ready.connect(create_default_proxmox_config, sender=sender)


def nautobot_database_ready_callback(  # pylint: disable=unused-argument,too-many-locals,too-many-statements
    sender, *, apps, **kwargs
):
    """Create the Tag, CustomFields, Relationship, ClusterType, Statuses, and node-Device prerequisites.

    Args:
        sender (NautobotAppConfig): The app config sending the signal.
        apps (Apps): The app registry used to load historical models.
    """
    # The `apps.get_model()` results are model classes, so they use class-style names. The function needs one local
    # variable for each model that it creates objects for.
    # pylint: disable=invalid-name
    Tag = apps.get_model("extras", "Tag")
    Role = apps.get_model("extras", "Role")
    Status = apps.get_model("extras", "Status")
    CustomField = apps.get_model("extras", "CustomField")
    MetadataType = apps.get_model("extras", "MetadataType")
    ContentType = apps.get_model("contenttypes", "ContentType")
    ClusterType = apps.get_model("virtualization", "ClusterType")
    VirtualMachine = apps.get_model("virtualization", "VirtualMachine")
    VMInterface = apps.get_model("virtualization", "VMInterface")
    IPAddress = apps.get_model("ipam", "IPAddress")
    Device = apps.get_model("dcim", "Device")
    Interface = apps.get_model("dcim", "Interface")
    Manufacturer = apps.get_model("dcim", "Manufacturer")
    DeviceType = apps.get_model("dcim", "DeviceType")

    device_ct = ContentType.objects.get_for_model(Device)
    interface_ct = ContentType.objects.get_for_model(Interface)
    vm_ct = ContentType.objects.get_for_model(VirtualMachine)
    vminterface_ct = ContentType.objects.get_for_model(VMInterface)
    ipaddress_ct = ContentType.objects.get_for_model(IPAddress)

    # Statuses used by the default VM status map and node Devices.
    active_status, _ = Status.objects.get_or_create(name="Active")
    offline_status, _ = Status.objects.get_or_create(name="Offline")
    suspended_status, _ = Status.objects.get_or_create(
        name="Suspended", defaults={"description": "Machine is in a suspended/paused state"}
    )
    for status in (active_status, offline_status, suspended_status):
        for content_type in (vm_ct, vminterface_ct):
            status.content_types.add(content_type)
    # Node Devices and their DCIM Interfaces use the Active status.
    active_status.content_types.add(interface_ct)

    # SSoT tag applied to every synced object.
    tag_sync_from_proxmox, _ = Tag.objects.get_or_create(
        name=SSOT_TAG_NAME,
        defaults={
            "description": SSOT_TAG_DESCRIPTION,
            "color": ColorChoices.COLOR_GREEN,
        },
    )
    for content_type in (device_ct, interface_ct, vm_ct, vminterface_ct, ipaddress_ct):
        tag_sync_from_proxmox.content_types.add(content_type)

    custom_field, _ = CustomField.objects.get_or_create(
        key=SSOT_CUSTOM_FIELD_KEY,
        defaults={"type": CustomFieldTypeChoices.TYPE_DATE, "label": SSOT_CUSTOM_FIELD_LABEL},
    )
    for content_type in (device_ct, interface_ct, vm_ct, vminterface_ct, ipaddress_ct):
        custom_field.content_types.add(content_type)
    custom_field.type = CustomFieldTypeChoices.TYPE_DATE
    custom_field.save()

    # Create the custom fields that identify a VM across renames (`proxmox_vm_key`) and display its VMID (`proxmox_vmid`).
    for cf_type, cf_key, cf_label in (
        (CustomFieldTypeChoices.TYPE_TEXT, VM_KEY_CF, VM_KEY_CF_LABEL),
        (CustomFieldTypeChoices.TYPE_INTEGER, VMID_CF, VMID_CF_LABEL),
    ):
        vm_cf, _ = CustomField.objects.get_or_create(key=cf_key, defaults={"type": cf_type, "label": cf_label})
        vm_cf.content_types.add(vm_ct)

    proxmox_tag_metadata_type, _ = MetadataType.objects.get_or_create(
        name=PROXMOX_TAG_METADATA_TYPE,
        defaults={
            "data_type": MetadataTypeDataTypeChoices.TYPE_BOOLEAN,
            "description": PROXMOX_TAG_METADATA_DESCRIPTION,
        },
    )
    proxmox_tag_metadata_type.content_types.add(ContentType.objects.get_for_model(Tag))

    # Links each VM to its host node Device (Nautobot's VirtualMachine has no host-Device FK).
    Relationship = apps.get_model("extras", "Relationship")
    # Relationships are looked up by key, because users can rename the label.
    Relationship.objects.get_or_create(
        key=HOST_RELATIONSHIP_KEY,
        defaults={
            "label": HOST_RELATIONSHIP_LABEL,
            "type": RelationshipTypeChoices.TYPE_ONE_TO_MANY,
            "source_type": device_ct,
            "destination_type": vm_ct,
        },
    )

    # Link each VM and node Device to the config that syncs it, so a config loads, updates, and deletes only the VMs
    # and nodes linked to it.
    config_ct = ContentType.objects.get_for_model(apps.get_model("nautobot_ssot", "SSOTProxmoxConfig"))
    for label, key, destination_ct, source_label in (
        (CONFIG_VMS_RELATIONSHIP_LABEL, CONFIG_VMS_RELATIONSHIP_KEY, vm_ct, "Virtual Machines"),
        (CONFIG_NODES_RELATIONSHIP_LABEL, CONFIG_NODES_RELATIONSHIP_KEY, device_ct, "Nodes"),
    ):
        Relationship.objects.get_or_create(
            key=key,
            defaults={
                "label": label,
                "type": RelationshipTypeChoices.TYPE_ONE_TO_MANY,
                "source_type": config_ct,
                "destination_type": destination_ct,
                "source_label": source_label,
                "destination_label": CONFIG_RELATIONSHIP_DESTINATION_LABEL,
            },
        )

    # Create the custom fields that store node hardware and version details on the node Device.
    node_hardware_fields = (
        (CustomFieldTypeChoices.TYPE_TEXT, NODE_PVE_VERSION_CF, "Proxmox VE Version"),
        (CustomFieldTypeChoices.TYPE_INTEGER, NODE_CPU_COUNT_CF, "Proxmox CPU Count"),
        (CustomFieldTypeChoices.TYPE_INTEGER, NODE_MEMORY_GB_CF, "Proxmox Memory (GB)"),
    )
    for cf_type, cf_key, cf_label in node_hardware_fields:
        hardware_cf, _ = CustomField.objects.get_or_create(
            key=cf_key,
            defaults={"type": cf_type, "label": cf_label},
        )
        hardware_cf.content_types.add(device_ct)
        hardware_cf.type = cf_type
        hardware_cf.save()

    ClusterType.objects.get_or_create(name=CLUSTER_TYPE_NAME)

    # Node-as-Device prerequisites: Manufacturer, DeviceType, Role.
    manufacturer, _ = Manufacturer.objects.get_or_create(name=NODE_MANUFACTURER_NAME)
    DeviceType.objects.get_or_create(manufacturer=manufacturer, model=NODE_DEVICE_TYPE_NAME)

    node_role, _ = Role.objects.get_or_create(name=NODE_DEVICE_ROLE_NAME)
    node_role.content_types.add(device_ct)

    active_status.content_types.add(device_ct)


def create_default_proxmox_config(sender, *, apps, **kwargs):  # pylint: disable=unused-argument,too-many-locals
    """Create the default Proxmox VE config, SecretsGroup, and ExternalIntegration.

    Skipped when `proxmox_create_default_secrets` is disabled, since there would be no secrets to reference, and when
    a Proxmox VE config already exists.

    Args:
        sender (NautobotAppConfig): The app config sending the signal.
        apps (Apps): The app registry used to load historical models.
    """
    # The `apps.get_model()` results are model classes, so they use class-style names.
    # pylint: disable=invalid-name
    if not config.get("proxmox_create_default_secrets", True):
        return

    SSOTProxmoxConfig = apps.get_model("nautobot_ssot", "SSOTProxmoxConfig")
    # The default objects are created only on a fresh install, so objects that an admin deleted or renamed later are
    # not looked up or created again.
    if SSOTProxmoxConfig.objects.exists():
        return
    ExternalIntegration = apps.get_model("extras", "ExternalIntegration")
    Secret = apps.get_model("extras", "Secret")
    SecretsGroup = apps.get_model("extras", "SecretsGroup")
    SecretsGroupAssociation = apps.get_model("extras", "SecretsGroupAssociation")
    Tag = apps.get_model("extras", "Tag")
    Role = apps.get_model("extras", "Role")
    ClusterType = apps.get_model("virtualization", "ClusterType")
    DeviceType = apps.get_model("dcim", "DeviceType")
    Namespace = apps.get_model("ipam", "Namespace")

    # `nautobot_database_ready_callback` creates these objects and is connected first, so it runs before this handler.
    # If it did not run, these `.get()` calls raise `DoesNotExist`.
    default_ssot_tag = Tag.objects.get(name=SSOT_TAG_NAME)
    default_cluster_type = ClusterType.objects.get(name=CLUSTER_TYPE_NAME)
    default_device_role = Role.objects.get(name=NODE_DEVICE_ROLE_NAME)
    default_device_type = DeviceType.objects.get(manufacturer__name=NODE_MANUFACTURER_NAME, model=NODE_DEVICE_TYPE_NAME)
    # Look up the namespace here rather than relying on the field default: `get_default_namespace_pk()` caches the pk
    # in memory, and the cached pk is invalid after a database flush recreates the Global namespace.
    global_namespace, _ = Namespace.objects.get_or_create(name=GLOBAL_NAMESPACE_NAME)

    secrets_group, _ = SecretsGroup.objects.get_or_create(name="ProxmoxSSOTDefaultSecretGroup")
    proxmox_token_id, _ = Secret.objects.get_or_create(
        name="Proxmox Token ID - Default",
        defaults={
            "provider": "environment-variable",
            "parameters": {"variable": "NAUTOBOT_SSOT_PROXMOX_TOKEN_ID"},
        },
    )
    proxmox_token_secret, _ = Secret.objects.get_or_create(
        name="Proxmox Token Secret - Default",
        defaults={
            "provider": "environment-variable",
            "parameters": {"variable": "NAUTOBOT_SSOT_PROXMOX_TOKEN_SECRET"},
        },
    )
    SecretsGroupAssociation.objects.get_or_create(
        secrets_group=secrets_group,
        access_type=SecretsGroupAccessTypeChoices.TYPE_REST,
        secret_type=SecretsGroupSecretTypeChoices.TYPE_USERNAME,
        defaults={"secret": proxmox_token_id},
    )
    SecretsGroupAssociation.objects.get_or_create(
        secrets_group=secrets_group,
        access_type=SecretsGroupAccessTypeChoices.TYPE_REST,
        secret_type=SecretsGroupSecretTypeChoices.TYPE_TOKEN,
        defaults={"secret": proxmox_token_secret},
    )

    external_integration, _ = ExternalIntegration.objects.get_or_create(
        name="DefaultProxmoxInstance",
        defaults={
            "remote_url": "https://replace.me.local:8006",
            "secrets_group": secrets_group,
            "verify_ssl": True,
            "timeout": 30,
        },
    )

    SSOTProxmoxConfig.objects.create(
        name="ProxmoxConfigDefault",
        description="Auto-generated default configuration.",
        proxmox_instance=external_integration,
        enable_sync_to_nautobot=True,
        job_enabled=True,
        default_ssot_tag=default_ssot_tag,
        default_cluster_type=default_cluster_type,
        default_device_role=default_device_role,
        default_device_type=default_device_type,
        # Nautobot has no Location to assign to node Devices yet, so the default config syncs only VMs.
        sync_nodes_as_devices=False,
        node_namespace=global_namespace,
        vm_namespace=global_namespace,
    )
