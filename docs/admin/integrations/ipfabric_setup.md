# IPFabric Integration Setup

This guide will walk you through steps to set up IPFabric integration with the `nautobot_ssot` app.

## Prerequisites

Before configuring the integration, please ensure, that `nautobot-ssot` app was [installed with the IPFabric integration extra dependencies](../install.md#install-guide).

```shell
pip install nautobot-ssot[ipfabric]
```

### IP Fabric version

The integration supports IP Fabric 7 and 8. The `ipfabric` Python SDK only connects to a server with the same major version as itself, so the SDK installed has to match your IP Fabric server:

| IP Fabric server | `ipfabric` SDK | Install |
| ---------------- | -------------- | ------- |
| 8.x | 8.x | `pip install nautobot-ssot[ipfabric]` |
| 7.x | 7.x | `pip install nautobot-ssot[ipfabric] "ipfabric<8"` |

Without a pin, pip installs the newest SDK the app allows, which is 8. For an IP Fabric 7 server, also add `ipfabric<8` to `local_requirements.txt` next to `nautobot-ssot[ipfabric]`, so a later upgrade doesn't replace the SDK with one that can't connect.

If the SDK and the server don't match, the Job log reports `IP Fabric client is not ready` followed by the SDK's message naming both versions, for example ``OS Major Version `8` does not match SDK Major Version `7`.`` Install the SDK that matches the server and restart Nautobot and its workers.

## Configuration

Integration behavior can be controlled with the following settings:

!!! warning
    The setting names have been updated to help avoid any potential conflicts, please update the settings in `PLUGINS_CONFIG` accordingly.

### Required Settings

| `Setting`             | `Description`                                                                                 |
|-----------------------|-----------------------------------------------------------------------------------------------|
| `ipfabric_host`       | Hostname/IP address of the IPFabric instance.                                                 |
| `ipfabric_api_token`  | API token for IPFabric authentication.                                                        |
| `ipfabric_ssl_verify` | Verify the SSL certificate of the IPFabric instance.                                          |
| `nautobot_host`       | FQDN of your Nautobot instance. This is used to provide a URL to the job results via ChatOps. |

Below is an example snippet from `nautobot_config.py` that demonstrates how to enable and configure IPFabric integration:

```python
import os
from nautobot.core.settings_funcs import is_truthy

PLUGINS_CONFIG = {
    "nautobot_ssot": {
        "enable_ipfabric": True,
        "ipfabric_api_token": os.getenv("NAUTOBOT_SSOT_IPFABRIC_API_TOKEN"),
        "ipfabric_host": os.getenv("NAUTOBOT_SSOT_IPFABRIC_HOST"),
        "ipfabric_ssl_verify": is_truthy(os.getenv("NAUTOBOT_SSOT_IPFABRIC_SSL_VERIFY", "true")),
        "nautobot_host": os.getenv("NAUTOBOT_HOST"),
    }
}
```

### Optional Settings

| `Setting`                               | `Description`                                                                                                                                                                                 | `Default`           |
|-----------------------------------------|-----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|---------------------|
| `ipfabric_timeout`                      | Timeout (in seconds) for API requests to IPFabric.                                                                                                                                            | `15`                |
| `ipfabric_default_device_role`          | The device role used if a matching role is not found.                                                                                                                                         | `Network Device`    |
| `ipfabric_default_device_role_color`    | The color used for the default device role.                                                                                                                                                   | `ff0000`            |
| `ipfabric_sync_ipf_dev_type_to_role`    | Whether to use the IP Fabric Device Type to sync to the Nautobot Device Role field; if disabled new devices will use `ipfabric_default_device_role` and updates to the field will be skipped. | `True`              |
| `ipfabric_default_device_status`        | The status of the synced device used if a matching status is not found.                                                                                                                       | `Active`            |
| `ipfabric_default_device_status_color`  | The color used for the default status.                                                                                                                                                        | `ff0000`            |
| `ipfabric_default_interface_mac`        | The MAC used for an interface when no MAC is found in IPFabric.                                                                                                                               | `00:00:00:00:00:01` |
| `ipfabric_default_interface_mtu`        | The MTU used for an interface when no MTU is found in IPFabric.                                                                                                                               | `1500`              |
| `ipfabric_default_interface_type`       | The Interface type given to an Interface the sync creates when neither the reported media type nor the Interface's name resolves one. Not applied to an Interface Nautobot already holds.      | `1000base-t`        |
| `ipfabric_default_cable_status`         | The status used for Cables synced from the connectivity matrix.                                                                                                                               | `Connected`         |
| `ipfabric_safe_delete_device_status`    | The status that is set for a Device when the `Safe Delete Mode` flag is set in the Job.                                                                                                       | `Offline`           |
| `ipfabric_safe_delete_location_status`  | The status that is set for a Location when the `Safe Delete Mode` flag is set in the Job.                                                                                                     | `Decommissioning`   |
| `ipfabric_safe_delete_vlan_status`      | The status that is set for a VLAN when the `Safe Delete Mode` flag is set in the Job.                                                                                                         | `Deprecated`        |
| `ipfabric_safe_delete_ipaddress_status` | The status that is set for an IP Address when the `Safe Delete Mode` flag is set in the Job.                                                                                                  | `Deprecated`        |
| `ipfabric_safe_delete_cable_status`     | The status that is set for a Cable when the `Safe Delete Mode` flag is set in the Job.                                                                                                        | `Decommissioning`   |
| `ipfabric_safe_delete_prefix_status`    | The status that is set for a Prefix when the `Safe Delete Mode` flag is set in the Job.                                                                                                       | `Deprecated`        |
| `ipfabric_synced_tag`                   | The Tag the sync marks the objects it writes with, and that **Sync Tagged Only** scopes to. See [Tags the sync applies](../../user/integrations/ipfabric.md#tags-the-sync-applies).                                       | `SSoT Synced from IPFabric` |
| `ipfabric_safe_delete_tag`              | The Tag `Safe Delete Mode` marks objects with instead of deleting them.                                                                                                                       | `SSoT Safe Delete`  |
| `ipfabric_stack_member_name`            | How each member of a stack other than the master is named. See [Stack members](../../user/integrations/ipfabric.md#stack-members).                                                            | `{hostname}-member{member}`|
| `ipfabric_stack_master_name`            | How the master of a stack is named.                                                                                                                                                           | `{hostname}`        |
| `ipfabric_use_canonical_interface_name` | Whether to attempt to elongate interface names as found in IP Fabric.                                                                                                                         | `False`             |
| `ipfabric_sync_<object type>`           | Pre-selects an object type on the Job form. See [Choosing what to sync](#choosing-what-to-sync).                                                                                              | Varies by type      |
| `ipfabric_disabled_sync_objects`        | Object types that may not be selected on the Job form at all. See [Choosing what to sync](#choosing-what-to-sync).                                                                            | `[]`                |
| `ipfabric_bulk_write_batch_size`        | How many rows `Bulk Write Mode` inserts per statement. See [Bulk Write Mode](../../user/integrations/ipfabric.md#bulk-write-mode).                                                             | `1000`              |


Below is an example snippet from `nautobot_config.py` that demonstrates how to enable and configure the IPFabric SSoT integration along with the optional settings:

```python
import os
from nautobot.core.settings_funcs import is_truthy

PLUGINS_CONFIG = {
    "nautobot_ssot": {
        "enable_ipfabric": is_truthy(os.getenv("NAUTOBOT_SSOT_ENABLE_IPFABRIC", "true")),
        "ipfabric_api_token": os.getenv("NAUTOBOT_SSOT_IPFABRIC_API_TOKEN"),
        "ipfabric_host": os.getenv("NAUTOBOT_SSOT_IPFABRIC_HOST"),
        "ipfabric_ssl_verify": is_truthy(os.getenv("NAUTOBOT_SSOT_IPFABRIC_SSL_VERIFY", "true")),
        "nautobot_host": os.getenv("NAUTOBOT_HOST"),
        "ipfabric_timeout": os.getenv("NAUTOBOT_SSOT_IPFABRIC_TIMEOUT"),
        "ipfabric_default_device_role": os.getenv("NAUTOBOT_SSOT_IPFABRIC_DEVICE_ROLE"),
        "ipfabric_sync_ipf_dev_type_to_role": is_truthy(
            os.getenv("NAUTOBOT_SSOT_IPFABRIC_SYNC_IPF_DEV_TYPE_TO_ROLE", "true")
        ),
        "ipfabric_default_device_status": os.getenv("NAUTOBOT_SSOT_IPFABRIC_DEVICE_STATUS"),
        "ipfabric_default_interface_mac": os.getenv("NAUTOBOT_SSOT_IPFABRIC_INTERFACE_MAC"),
        "ipfabric_default_interface_mtu": os.getenv("NAUTOBOT_SSOT_IPFABRIC_INTERFACE_MTU"),
        "ipfabric_default_interface_type": os.getenv("NAUTOBOT_SSOT_IPFABRIC_INTERFACE_TYPE"),
        "ipfabric_default_cable_status": os.getenv("NAUTOBOT_SSOT_IPFABRIC_CABLE_STATUS"),
        "ipfabric_safe_delete_device_status": os.getenv("NAUTOBOT_SSOT_IPFABRIC_DEVICE_DELETE_STATUS"),
        "ipfabric_safe_delete_location_status": os.getenv("NAUTOBOT_SSOT_IPFABRIC_LOCATION_DELETE_STATUS"),
        "ipfabric_safe_delete_vlan_status": os.getenv("NAUTOBOT_SSOT_IPFABRIC_VLAN_DELETE_STATUS"),
        "ipfabric_safe_delete_ipaddress_status": os.getenv("NAUTOBOT_SSOT_IPFABRIC_IPADDRESS_DELETE_STATUS"),
        "ipfabric_safe_delete_cable_status": os.getenv("NAUTOBOT_SSOT_IPFABRIC_CABLE_DELETE_STATUS"),
        "ipfabric_safe_delete_prefix_status": os.getenv("NAUTOBOT_SSOT_IPFABRIC_PREFIX_DELETE_STATUS"),
        "ipfabric_synced_tag": os.getenv("NAUTOBOT_SSOT_IPFABRIC_SYNCED_TAG", "SSoT Synced from IPFabric"),
        "ipfabric_safe_delete_tag": os.getenv("NAUTOBOT_SSOT_IPFABRIC_SAFE_DELETE_TAG", "SSoT Safe Delete"),
        "ipfabric_stack_member_name": os.getenv("NAUTOBOT_SSOT_IPFABRIC_STACK_MEMBER_NAME", "{hostname}-member{member}"),
        "ipfabric_stack_master_name": os.getenv("NAUTOBOT_SSOT_IPFABRIC_STACK_MASTER_NAME", "{hostname}"),
        "ipfabric_use_canonical_interface_name": is_truthy(
            os.getenv("NAUTOBOT_SSOT_USE_CANONICAL_INTERFACE_NAME", "true")
        ),
        "ipfabric_sync_cables": is_truthy(os.getenv("NAUTOBOT_SSOT_IPFABRIC_SYNC_CABLES", "false")),
        # For example, ["primary_ip"] to remove it from the Job form entirely.
        "ipfabric_disabled_sync_objects": [],
        "ipfabric_bulk_write_batch_size": int(os.getenv("NAUTOBOT_SSOT_IPFABRIC_BULK_WRITE_BATCH_SIZE", 1000)),
    }
}
```

!!! note
    All integration settings are defined in the block above as an example. Only some will be needed as described below.

## Upgrading from `nautobot-plugin-ssot-ipfabric` App

!!! warning
    When upgrading from `nautobot-plugin-ssot-ipfabric` app, it's necessary to [avoid conflicts](../upgrade.md#potential-apps-conflicts).

- Uninstall the old app:
    ```shell
    pip uninstall nautobot-plugin-ssot-ipfabric
    ```
- Upgrade the app with required extras:
    ```shell
    pip install --upgrade nautobot-ssot[ipfabric]
    ```
- Fix `nautobot_config.py` by removing `nautobot_ssot_ipfabric` from `PLUGINS` and merging app configuration into `nautobot_ssot`:
    ```python
    import os
    from nautobot.core.settings_funcs import is_truthy

    PLUGINS = [
        "nautobot_ssot",
        # "nautobot_ssot_ipfabric"  # REMOVE THIS LINE
    ]

    PLUGINS_CONFIG = {
        # "nautobot_ssot_ipfabric": {  REMOVE THIS APP CONFIGURATION
        #      MOVE CONFIGURATION TO `nautobot_ssot` SECTION
        #     "ipfabric_api_token": os.environ.get("IPFABRIC_API_TOKEN"),
        #     "ipfabric_host": os.environ.get("IPFABRIC_HOST"),
        #     "ipfabric_ssl_verify": os.environ.get("IPFABRIC_SSL_VERIFY"),
        #     "ipfabric_timeout": os.environ.get("IPFABRIC_TIMEOUT"),
        #     "nautobot_host": os.environ.get("NAUTOBOT_HOST"),
        # }
        "nautobot_ssot": {
            # Enable IPFabric integration
            "enable_ipfabric": True,
            # Following lines are moved from `nautobot_ssot_ipfabric`
            "ipfabric_api_token": os.getenv("NAUTOBOT_SSOT_IPFABRIC_API_TOKEN"),
            "ipfabric_host": os.getenv("NAUTOBOT_SSOT_IPFABRIC_HOST"),
            "ipfabric_ssl_verify": is_truthy(os.getenv("NAUTOBOT_SSOT_IPFABRIC_SSL_VERIFY", "true")),
            "nautobot_host": os.getenv("NAUTOBOT_HOST"),
        }
    }
    ```

!!! warning
    The setting names have been updated to help avoid any potential conflicts, please update the settings in `PLUGINS_CONFIG` accordingly.

## Choosing what to sync

The Job form carries a checkbox per object type, so a run can be narrowed to the data an
installation actually wants IP Fabric to own. Deselecting a type keeps it out of the sync in both
directions: it is neither read from IP Fabric nor read from Nautobot, so existing Nautobot records
of that type are left untouched rather than treated as absent from the source and removed.

| Object type     | Job field             | Default | Requires       |
|-----------------|-----------------------|---------|----------------|
| `locations`     | `Sync Locations`      | On      |                |
| `manufacturers` | `Sync Manufacturers`  | On      |                |
| `device_types`  | `Sync Device Types`   | On      |                |
| `roles`         | `Sync Roles`          | On      |                |
| `platforms`     | `Sync Platforms`      | On      |                |
| `software_versions` | `Sync Software Versions` | Off  |                |
| `software_images` | `Sync Software Images` | Off      | `software_versions` |
| `interfaces`    | `Sync Interfaces`     | On      |                |
| `ip_addresses`  | `Sync IP Addresses`   | On      | `interfaces`   |
| `primary_ip`    | `Sync Primary IP`     | On      | `ip_addresses` |
| `console_server_ports` | `Sync Console Server Ports` | Off |          |
| `inventory_items` | `Sync Inventory Items` | Off |              |
| `prefixes`      | `Sync Prefixes`       | Off     |                |
| `vlans`         | `Sync VLANs`          | On      |                |
| `cables`        | `Sync Cables`         | Off     | `interfaces`   |

Devices are always synced. Every other object type is either a Device or hangs off one, so a run with
Devices excluded would have nothing left to do.

### Manufacturers, Device Types, Roles and Platforms

Manufacturers, Device Types, Roles and Platforms are not part of the object tree. Nothing is a child
of them; they are created as a side effect of syncing a Device that needs one. Deselecting them
therefore does not stop Devices syncing; it turns a get-or-create into a lookup, so this sync uses
what Nautobot already holds and never adds to the catalogue.

What happens when the supporting object is absent depends on whether Nautobot requires it:

| Deselected      | A Device needing one Nautobot does not hold                                     |
|-----------------|---------------------------------------------------------------------------------|
| `manufacturers` | Skipped, if a Device Type would have had to be created under the missing vendor |
| `device_types`  | Skipped: Nautobot requires a Device Type                                        |
| `roles`         | Skipped: Nautobot requires a Role                                               |
| `platforms`     | Synced without a Platform: Nautobot treats it as optional                       |

Each skipped Device is named in the Job log, so a run against a catalogue that has not caught up
reads as work to retry rather than as data that vanished.

Two further consequences:

- Deselecting `manufacturers` restricts *adding* vendors, not using them. A Device Type can still be
  created under a Manufacturer that already exists; only one that would require inventing a vendor is
  refused.
- Deselecting `roles` also stops the `ipfabric_type` custom field being written. In scope, that field
  records what IP Fabric called the role and is how a Role this integration created is matched again.
  Out of scope, Roles are matched on that field first and then on their name, so a Role another system
  owns is found without this sync stamping anything on it.

### Locations

Locations are the root of the object tree: every Device and VLAN belongs to one. Deselecting them
therefore does not stop Locations being *read*; it stops them being *written*. No Location is
created, updated or deleted, and the `ipfabric_site_id` custom field is left alone, but Devices at
Locations that already exist in Nautobot still sync normally.

These consequences follow, all of them intended:

- **A site IP Fabric reports that Nautobot does not hold is not created**, but the Devices at it are
  still attempted. The Location is looked up by name, so a Location that another SSoT App has already
  created is found and the Devices land at it.
- **`Sync Tagged Only` does not require a Location to carry the IP Fabric tag.** A Location owned by
  another App never carries it. The sync reads a Location only if it holds a Device or VLAN this sync
  tagged, and syncs those Devices in full, including their Interfaces, addresses and Cables. At those
  Locations it reads only the VLANs it tagged; one it reports and did not tag is adopted rather than
  duplicated.
- **A Device whose Location does not exist yet is reported, not skipped silently.** The Job log names
  the Location that could not be found and each Device that could not be placed, so a sync run before
  the App that owns Locations shows up as work to retry rather than as missing data.
- **A Nautobot Location that IP Fabric does not report is left completely alone**, including the
  Devices at it and their Interfaces, addresses, Cables, VRF assignments, and the VRFs and VLANs set
  on their Interfaces. A Cable is kept when either end is at such a site. With Locations out of scope
  the sync holds no opinion about which sites exist, so it cannot treat a missing site as evidence
  that its Devices, Cables and assignments were deleted in IP Fabric. With Locations in scope, that
  same site and its Devices are deleted, subject to Safe Delete Mode.

Whether Locations are in scope or not, the sync identifies a site by name alone, while Nautobot allows
two Locations with the same name under different parents. When the sync reads two such Locations, it
loads the Devices and VLANs at both under whichever it read first, and the Job log warns that the name
is not unique.

The `ipfabric_site_id` custom field is only ever written while Locations are in scope; out of scope it
belongs to whichever system owns the Location.

Deselect Locations where another system owns the site list. Leave it selected (the default) to keep
the existing behaviour.

An object type is skipped when a type it requires is not selected, and the Job log says which
requirement was unmet. Selecting `Sync Cables` without `Sync Interfaces`, for example, syncs no
Cables, because a Cable can only be matched through the Interfaces it terminates on.

### Pre-selecting a type

`ipfabric_sync_<object type>` sets the initial state of a checkbox, for installations that want a
different starting point from the shipped default. It changes what the form offers, not what it
permits, so an operator can still override it for one run:

```python
"ipfabric_sync_cables": True,
```

### Disabling a type outright

`ipfabric_disabled_sync_objects` removes object types from the form altogether, for cases where
another system is authoritative and the answer must not vary run to run. A disabled type cannot be
re-enabled by an operator, by the REST API, or by a scheduled Job saved before it was disabled:

```python
"ipfabric_disabled_sync_objects": ["locations", "primary_ip"],
```

Disabling a type also disables everything that requires it, since those have nothing to attach to.
Every exclusion is reported in the Job log, so a run whose selections were overruled says so rather
than quietly doing less than asked.
