"""Per object type controls over what an IP Fabric sync covers.

Every object type the integration can synchronize is registered here once, in `REGISTRY`. The job
form, the resolved scope a run works from, and the administrative deny list come from the framework's
`nautobot_ssot.utils.sync_scope`. Adding a new object type means adding a `SyncableObject` and gating
both adapters on it.
"""

from typing import Tuple

from diffsync.enum import DiffSyncModelFlags

from nautobot_ssot.integrations.ipfabric.constants import CONFIG
from nautobot_ssot.utils.sync_scope import SyncableObject, SyncScopeRegistry

# Settings key holding the object types that may not be selected on the job form at all.
DISABLED_OBJECTS_SETTING = "ipfabric_disabled_sync_objects"


# Object types that can be turned on and off, in the order they appear on the job form.
#
# Devices are deliberately absent. Every other object type is either a Device or hangs off one, so
# a run with Devices disabled has nothing left to do.
#
# Locations are present but special: they are the root of the object tree, so they keep being read
# even when out of scope. Deselecting them withholds only the writing of them; see
# `UNSYNCED_LOCATION_ATTRS` and `DiffSyncModelAdapters.location_model`.
SYNCABLE_OBJECTS: Tuple[SyncableObject, ...] = (
    SyncableObject(
        key="locations",
        label="Sync Locations",
        description=(
            "Create, update and delete Nautobot Locations from IP Fabric sites. Deselect where "
            "another system owns the site list; Devices at Locations that already exist in Nautobot "
            "are still synced, but a site IP Fabric has discovered will not be created, and neither "
            "will the Devices at it."
        ),
        default=True,
    ),
    SyncableObject(
        key="manufacturers",
        label="Sync Manufacturers",
        description=(
            "Create Nautobot Manufacturers for the vendors IP Fabric reports. Deselect where another "
            "system owns the vendor list; a Device whose vendor is not already in Nautobot is then "
            "skipped rather than introducing one."
        ),
        default=True,
    ),
    SyncableObject(
        key="device_types",
        label="Sync Device Types",
        description=(
            "Create Nautobot Device Types for the models IP Fabric reports. Deselect where a hardware "
            "catalogue owns them; a Device whose model is not already in Nautobot is then skipped, "
            "since Nautobot requires one."
        ),
        default=True,
    ),
    SyncableObject(
        key="roles",
        label="Sync Roles",
        description=(
            "Create Nautobot Roles from the device types IP Fabric reports, and record the IP Fabric "
            "type on them. Deselect where roles are assigned by another process; a Device whose role "
            "is not already in Nautobot is then skipped, since Nautobot requires one."
        ),
        default=True,
    ),
    SyncableObject(
        key="platforms",
        label="Sync Platforms",
        description=(
            "Create Nautobot Platforms from the families IP Fabric reports. Deselect where another "
            "system owns them; a Device whose platform is not already in Nautobot is then synced "
            "without one, rather than being skipped, as Platform is optional."
        ),
        default=True,
    ),
    SyncableObject(
        key="software_versions",
        label="Sync Software Versions",
        description=(
            "Record the OS version IP Fabric reports for each Device, creating the Software Version "
            "under the Device's Platform. Off by default, for deployments where another system owns "
            "software versions. A Device with no Platform, or no version reported, is left alone."
        ),
        default=False,
    ),
    SyncableObject(
        key="software_images",
        label="Sync Software Images",
        description=(
            "Record the image file IP Fabric reports each Device booted from, creating the Software "
            "Image File under the Device's Software Version and mapping it to the Device Type. Off "
            "by default. A Device with no image reported is left alone."
        ),
        default=False,
        requires=("software_versions",),
    ),
    SyncableObject(
        key="interfaces",
        label="Sync Interfaces",
        description="Sync each Device's Interfaces.",
        default=True,
    ),
    SyncableObject(
        key="ip_addresses",
        label="Sync IP Addresses",
        description="Sync the IP Address on each Interface.",
        default=True,
        requires=("interfaces",),
    ),
    SyncableObject(
        key="primary_ip",
        label="Sync Primary IP",
        description=(
            "Assign a Device's primary IP from IP Fabric. IP Fabric reports the address it logged in "
            "with, which is not necessarily the address a CMDB considers the management one."
        ),
        default=True,
        requires=("ip_addresses",),
    ),
    SyncableObject(
        key="console_server_ports",
        label="Sync Console Server Ports",
        description=(
            "Sync the serial ports IP Fabric reports on console servers, such as Opengear devices, to "
            "Nautobot Console Server Ports, with the label, pinout, flow control and logging level "
            "each is configured with recorded in custom fields. Off by default. Only Devices IP "
            "Fabric reports serial ports for are covered, so the Console Server Ports of every other "
            "Device are left alone."
        ),
        default=False,
    ),
    SyncableObject(
        key="inventory_items",
        label="Sync Inventory Items",
        description=(
            "Sync the parts IP Fabric's part number inventory reports, such as line cards, power "
            "supplies and optics, to Nautobot Inventory Items, with each part's description and "
            "version ID recorded in custom fields. Off by default. Only Devices IP Fabric reports "
            "parts for are covered, and only their top-level Inventory Items, so items nested under "
            "another item are left alone."
        ),
        default=False,
    ),
    SyncableObject(
        key="prefixes",
        label="Sync Prefixes",
        description=(
            "Create Nautobot Prefixes from the networks IP Fabric's managed IP summary reports, in "
            "the job's Namespace (Global unless one is chosen), and record the Locations each is "
            "seen at. Off by default: select only where nothing else owns IPAM. With Prefixes among "
            "the Strict Objects, only Prefixes Nautobot already holds are adopted and none is created."
        ),
        default=False,
    ),
    SyncableObject(
        key="host_addresses",
        label="Sync Host Addresses",
        description=(
            "Create an IP Address for each host IP Fabric discovers, such as a server or virtual machine "
            "seen in ARP, with its DNS name and MAC address, under the synced Prefix that covers it. Off "
            "by default: in an estate of routers, switches and firewalls these are addresses nobody manages."
        ),
        default=False,
        requires=("prefixes", "ip_addresses"),
    ),
    SyncableObject(
        key="vlans",
        label="Sync VLANs",
        description="Sync each Location's VLANs.",
        default=True,
    ),
    SyncableObject(
        key="vrfs",
        label="Sync VRFs",
        description=(
            "Create Nautobot VRFs from the routing instances IP Fabric reports, in the job's "
            "Namespace (Global unless one is chosen). Deselect where another system owns the VRF list. Off by default, as a "
            "network whose VRFs are modelled elsewhere should not have them introduced by a sync."
        ),
        default=False,
    ),
    SyncableObject(
        key="route_targets",
        label="Sync Route Targets",
        description=(
            "Record each VRF's import and export Route Targets, creating the Route Targets "
            "themselves. Deselect to sync VRFs without their targets, which is what a deployment "
            "whose route targets are governed elsewhere wants."
        ),
        default=False,
        requires=("vrfs",),
    ),
    SyncableObject(
        key="device_vrfs",
        label="Sync Device VRFs",
        description=(
            "Record which Devices carry each VRF, from the routing instances IP Fabric reports on "
            "each device. Only Devices this run covers are assigned, so a narrowed sync does not "
            "remove the assignments of the Devices it cannot see."
        ),
        default=False,
        requires=("vrfs",),
    ),
    SyncableObject(
        key="interface_vrfs",
        label="Sync Interface VRFs",
        description=(
            "Put each Interface in the VRF IP Fabric reports for it. Needs the Device VRF "
            "assignments, since Nautobot refuses an Interface a VRF its Device does not carry."
        ),
        default=False,
        requires=("interfaces", "device_vrfs"),
    ),
    SyncableObject(
        key="interface_vlans",
        label="Sync Interface VLANs",
        description=(
            "Record each switchport's 802.1Q mode and the VLANs it carries, from the switchport "
            "table IP Fabric reports. Needs the VLANs themselves, since Nautobot refuses an "
            "Interface a VLAN that is not available at its Device's Location."
        ),
        default=False,
        requires=("interfaces", "vlans"),
    ),
    SyncableObject(
        key="cables",
        label="Sync Cables",
        description=(
            "Sync the connections in IP Fabric's connectivity matrix to Nautobot Cables. Only links "
            "whose Devices and Interfaces are both in scope are synced."
        ),
        default=False,
        requires=("interfaces",),
    ),
)


# Attribute values both adapters report for a Location that is out of scope.
#
# A Location cannot simply be left unloaded when out of scope, because every Device and VLAN is a
# child of one; drop the Location and its children go with it. So it is still loaded, as a tree node
# rather than as synced data. Reporting the same placeholder attributes from both adapters is what
# makes it a node: the Location matches on its name and diffs as unchanged, so no attribute of it is
# ever written, while its children diff normally.
UNSYNCED_LOCATION_ATTRS = {"site_id": None, "status": "Not synced"}


# Model flags that stop an out of scope Location being deleted.
#
# Matching attributes prevent updates, and `Location.create` declines to create the Nautobot record
# while still returning its model, so creates need no flag: the Location is not written, but DiffSync
# keeps descending and the Devices at it are still attempted.
#
# Deletes do need one. Without `SKIP_UNMATCHED_DST` a Location that IP Fabric does not report would
# be deleted along with every Device at it, which a sync holding no opinion on which sites exist has
# no business doing. `SKIP_UNMATCHED_DST` applies only to a Location missing from the source, so a
# Location both sides know still carries its children into the diff.
UNSYNCED_LOCATION_FLAGS = DiffSyncModelFlags.SKIP_UNMATCHED_DST


# Statuses and Virtual Chassis are created on demand but have no toggle, so `SyncScope.covers` always
# covers them and nothing here decides whether they are in scope.
REGISTRY = SyncScopeRegistry(
    SYNCABLE_OBJECTS,
    settings=lambda: CONFIG,
    setting_prefix="ipfabric_sync_",
    disabled_setting=DISABLED_OBJECTS_SETTING,
)
