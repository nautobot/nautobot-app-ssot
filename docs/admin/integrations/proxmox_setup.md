# Proxmox VE Integration Setup

This guide describes how to enable and configure the Proxmox VE integration.

## Prerequisites

Install the SSoT app with the Proxmox VE extra (installs `proxmoxer`):

```shell
pip install nautobot-ssot[proxmox]
```

## Enabling the integration

Add the following keys to `PLUGINS_CONFIG` in `nautobot_config.py`:

```python
PLUGINS_CONFIG = {
    "nautobot_ssot": {
        "enable_proxmox": True,
        "proxmox_create_default_secrets": True,
    },
}
```

| Key | Default | Description |
| --- | ------- | ----------- |
| `enable_proxmox` | `False` | Enables the Proxmox VE integration. |
| `proxmox_create_default_secrets` | `True` | Creates default Secrets, a Secrets Group, an External Integration, and an `SSOTProxmoxConfig` on startup when no Proxmox VE config exists, including after every config was deleted. Set to `False` to create these objects manually. |

Restart Nautobot after changing these settings.

All other settings are stored on the `SSOTProxmoxConfig` object and edited in the UI under
**Apps → Single Source of Truth → Proxmox VE Config**. See the
[Configuration reference](#configuration-reference) for the full field list.

## Authentication

The integration authenticates to Proxmox VE with an API token. Password login is not supported.

Create a token in Proxmox under *Datacenter → Permissions → API Tokens* and assign it a read-only
role such as `PVEAuditor`. Proxmox displays two values when the token is created:

- **Token ID**, in the form `user@realm!tokenid` (for example `root@pam!nautobot`).
- **Token secret**, a UUID. Proxmox shows it only once, so copy it immediately.

Nautobot stores both values as [Secrets][nb-secret], grouped in a [Secrets Group][nb-secretsgroup]
that is attached to an [External Integration][nb-extint] for the Proxmox host.

### Secrets Group associations

The Secrets Group must contain the following two associations. Saving an `SSOTProxmoxConfig` fails
with a validation error if either one is missing.

| Access Type | Secret Type | Value                                         |
| :---------- | :---------- | :-------------------------------------------- |
| REST        | Username    | Token ID (`user@realm!tokenid`)               |
| REST        | Token       | Token secret (UUID shown at creation time)    |

### Creating the Secrets

Secret values are always entered on the Secret objects themselves. The Config page only selects an
existing Secrets Group.

**With `proxmox_create_default_secrets=True` (default):**

1. Edit the two default Secrets so they resolve to the Token ID and token secret.
2. Open the `ProxmoxConfigDefault` config under **Apps → Single Source of Truth → Proxmox VE
   Config** and click **Edit**.
3. Set **Secrets Group**, **Remote URL**, **Verify SSL**, and **Timeout**. These values are saved to
   the `DefaultProxmoxInstance` External Integration. **Verify SSL** starts turned on; for a
   self-signed certificate, see [Remote URL and certificates](#remote-url-and-certificates).

**With `proxmox_create_default_secrets=False`:**

1. Create two Secrets for the Token ID and token secret.
2. Create a Secrets Group with the associations listed above.
3. Create an External Integration with the Secrets Group and Remote URL, then add an
   `SSOTProxmoxConfig` that references it. The **Add** page doesn't change the External
   Integration's values; Remote URL, Verify SSL, Timeout, and Secrets Group can be changed later on the
   config's **Edit** page.

The SSoT tag, custom fields, relationships, statuses, the "Proxmox VE Tag" metadata type, and node
Manufacturer/DeviceType/Role are created in both cases. The integration never creates a Location,
because other integrations that sync Locations would report it as an extra object.

!!! note "Secret providers"
    The default Secrets use the environment-variable provider, but any Nautobot
    [secret provider][nb-secret] can be used, for example HashiCorp Vault or AWS Secrets Manager.
    The integration only requires the REST Username and REST Token associations listed above.

To use the default environment-variable Secrets, set these variables in the Nautobot and worker
environments:

```bash
export NAUTOBOT_SSOT_PROXMOX_TOKEN_ID="root@pam!nautobot"
export NAUTOBOT_SSOT_PROXMOX_TOKEN_SECRET="xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"
```

Both secrets must be readable by the Nautobot web server, which checks them when you save the
config, and by the Celery worker, which uses them to run the sync. If the web server can't read a
secret, saving the config shows which secret it couldn't read. If only the worker can't read it, the
sync fails with "Could not read the Proxmox VE API token from Secrets group …" in the job log.

### Remote URL and certificates

**Remote URL** must start with `https://`, for example `https://pve.example.com:8006`. Proxmox VE
serves its API only over HTTPS. Saving a config through the UI or the REST API fails if its External
Integration has any other URL. If the URL is changed on the External Integration afterwards, the
sync job fails with an error that names the URL.

If Proxmox VE uses a self-signed or otherwise untrusted certificate, turn off certificate
verification:

1. Go to **Apps → Single Source of Truth → Proxmox VE Config** and open the config.
2. Click **Edit**.
3. Clear the **Verify SSL** checkbox and click **Update**.

The setting is saved to the config's External Integration, so you can also clear **Verify SSL** on
the External Integration under **Extensibility → External Integrations**.

!!! note "Permissions"
    The config's **Edit** page writes Secrets Group, Remote URL, Verify SSL, and Timeout to the
    selected External Integration, which other configs may share. Changing any of them needs the
    `extras.change_externalintegration` permission on that External Integration, in addition to
    permission to change the config. The **Add** page doesn't show these fields. A new config uses
    the selected External Integration without changing it, so adding a config never changes an
    External Integration that other configs share.

With **Verify SSL** off, every sync logs a warning that the certificate is not checked. With
**Verify SSL** on, a certificate that fails verification stops the sync, and the job log shows a
warning with the certificate error.

[nb-secret]: https://docs.nautobot.com/projects/core/en/stable/user-guide/platform-functionality/secret/
[nb-secretsgroup]: https://docs.nautobot.com/projects/core/en/stable/user-guide/platform-functionality/secret/#secrets-groups
[nb-extint]: https://docs.nautobot.com/projects/core/en/stable/user-guide/platform-functionality/externalintegration/

## Configuration reference

The auto-created `ProxmoxConfigDefault` is filled in with the objects created on first migrate.
Only the credentials and the Remote URL must be set before running a sync. The default config has
**Sync Nodes as Devices** turned off, because it has no Default Location. To sync nodes as Devices,
select a Default Location and turn the option on.

The following fields are editable on the `SSOTProxmoxConfig` page. SSoT Tag, Default Cluster Type,
Default Location, Default Node Device Type, Default Node Device Role, and Default Tenant reference
existing objects. On the **Add** page, SSoT Tag, Default Cluster Type, Default Node Device Type, and
Default Node Device Role are pre-filled with the objects created on first migrate; through the REST
API or Python they must be set explicitly. Default Cluster Type, Default Node Device Type, and
Default Node Device Role are always required. Default Location is required when **Sync Nodes as
Devices** is on. SSoT Tag and Default Tenant are optional.

| Field | Default | Purpose |
| ----- | ------- | ------- |
| **Sync to Nautobot** (`enable_sync_to_nautobot`) | `True` | Allow syncing data from Proxmox VE into Nautobot. Required for the config to appear in the job. |
| **Enabled for Sync Job** (`job_enabled`) | `False` (`True` on `ProxmoxConfigDefault`) | Allow the sync job to use this config. When it's off, the config isn't listed in the job form, and a scheduled or REST API run with it stops with an error. |
| **Use Clusters** (`use_clusters`) | `True` | Place VMs in their Proxmox cluster. If `False`, all VMs go in the default cluster. |
| **Sync LXC Containers** (`sync_lxc`) | `True` | Include LXC containers as Virtual Machines (in addition to QEMU VMs). When turned off, containers already in Nautobot are kept but no longer updated; delete them in Nautobot if you don't want them. |
| **Sync Nodes as Devices** (`sync_nodes_as_devices`) | `True` (`False` on `ProxmoxConfigDefault`) | Model Proxmox nodes as Nautobot Devices and link VMs to their host node. Requires a Default Location. |
| **Sync Proxmox VE Tags** (`sync_proxmox_tags`) | `True` | Add and remove Proxmox VE tags on Nautobot Virtual Machines. Tags added in Nautobot are kept. When turned off, Proxmox VE tags already on VMs stay. See [VM tag ownership](../../user/integrations/proxmox.md#vm-tag-ownership). |
| **SSoT Tag** (`default_ssot_tag`) | Tag named "SSoT Synced from Proxmox" (pre-created) | Optional. Tag applied to every synced object for visibility in the UI. It does not affect which objects the sync manages; that is determined by the `last_synced_from_proxmox_on` custom field. If the tag is deleted, this field is cleared and the sync applies the built-in "SSoT Synced from Proxmox" tag, creating it if needed. Select the tag again to go back to a custom tag. See [Limitations](../../user/integrations/proxmox.md#limitations). |
| **VM status map** (`default_vm_status_map`) | see [The three JSON map fields](#the-three-json-map-fields) | Map Proxmox VM states to Nautobot Status names. |
| **IP status map** (`default_ip_status_map`) | see [The three JSON map fields](#the-three-json-map-fields) | Map IP states to Nautobot Status names. |
| **Node interface type map** (`default_node_interface_type_map`) | see [The three JSON map fields](#the-three-json-map-fields) | Map Proxmox node interface types to Nautobot DCIM interface types. |
| **Primary IP Sort Logic** (`primary_ip_sort_by`) | `Lowest` | How to choose a VM's primary IP when several are present. |
| **Ignore Link Local** (`default_ignore_link_local`) | `True` | Ignore link-local / APIPA addresses on VM and node interfaces. |
| **Default Cluster Group Name** (`default_clustergroup_name`) | `Proxmox VE Default Cluster Group` | Name of the ClusterGroup that contains synced clusters. Created by the sync if it does not exist. Only Clusters the sync creates are put in this group; changing the name doesn't move existing Clusters. |
| **Default Cluster Name** (`default_cluster_name`) | `Proxmox VE Default Cluster` | Name of the Cluster used when **Use Clusters** is disabled. Created by the sync if it does not exist. |
| **Default Cluster Type** (`default_cluster_type`) | ClusterType named "Proxmox VE" (pre-created) | ClusterType assigned to Clusters the sync creates. An existing Cluster with the same name keeps its type. |
| **Default Location** (`default_location`) | None | Location assigned to node Devices. Required when **Sync Nodes as Devices** is on. Select an existing Location whose Location Type allows Devices. While **Sync Nodes as Devices** is on, a config with any other Location can't be saved. |
| **Default Tenant** (`default_tenant`) | None | Tenant assigned to node Devices and Virtual Machines on every sync. When empty, the sync does not change their tenant. Give each config its own tenant to sync nodes with the same name into one Location. |
| **Default Node Device Type** (`default_device_type`) | DeviceType named "Proxmox Node" (pre-created) | DeviceType assigned to node Devices. |
| **Default Node Device Role** (`default_device_role`) | Role named "Proxmox Node" (pre-created) | Role assigned to node Devices. |
| **Node Namespace** (`node_namespace`) | Global | Namespace for the Prefixes and IP addresses of Proxmox VE nodes. See [IP namespaces](../../user/integrations/proxmox.md#ip-namespaces). |
| **VM Namespace** (`vm_namespace`) | Global | Namespace for the Prefixes and IP addresses of Virtual Machines and containers. See [IP namespaces](../../user/integrations/proxmox.md#ip-namespaces). |

### Example configuration

`name`, `proxmox_instance`, Default Cluster Type, Default Node Device Type, and Default Node Device
Role are required, and Default Location is required when nodes are synced as Devices. The following
`nbshell` example creates a config with the required fields and the default SSoT Tag, using the
objects created on first migrate and an existing Location:

```python
from nautobot.dcim.models import DeviceType, Location
from nautobot.extras.models import ExternalIntegration, Role, Tag
from nautobot.tenancy.models import Tenant
from nautobot.virtualization.models import ClusterType
from nautobot_ssot.integrations.proxmox.models import SSOTProxmoxConfig

config = SSOTProxmoxConfig(
    name="Production Proxmox",
    proxmox_instance=ExternalIntegration.objects.get(name="DefaultProxmoxInstance"),
    default_ssot_tag=Tag.objects.get(name="SSoT Synced from Proxmox"),
    default_cluster_type=ClusterType.objects.get(name="Proxmox VE"),
    default_location=Location.objects.get(name="Datacenter 1"),  # Replace with your Location.
    # default_tenant=Tenant.objects.get(name="Team A"),  # Optional.
    default_device_type=DeviceType.objects.get(manufacturer__name="Proxmox", model="Proxmox Node"),
    default_device_role=Role.objects.get(name="Proxmox Node"),
    # Other fields use the defaults listed above; pass them here to override, e.g. job_enabled=True.
)
config.validated_save()  # Runs the same checks as the Config page.
```

### The three JSON map fields

Three `SSOTProxmoxConfig` fields store JSON maps. They are edited as JSON on the Config page or set via
`nbshell`.

#### VM status map

`default_vm_status_map` maps Proxmox VM states (from `/cluster/resources`: `running`, `stopped`,
`paused`) to Nautobot `Status` names. The map must not be empty, and each value must match the name
of an existing Status that is enabled for Virtual Machines. The integration creates `Active`, `Offline`, and `Suspended` if they don't
exist and enables them for Virtual Machines and VM interfaces. Default:

```json
{
    "running": "Active",
    "stopped": "Offline",
    "paused": "Suspended"
}
```

#### IP status map

`default_ip_status_map` maps IP states to Nautobot `Status` names, for both VM and node IP
addresses. The keys must be exactly `PREFERRED` and `REMOVED`, and each value must match the name
of an existing Status that is enabled for IP addresses. The defaults use Nautobot's built-in `Active` and `Deprecated` statuses.

`PREFERRED` is the status of every IP address that Proxmox VE reports. Changing it updates the
status of IP addresses that were already synced.

`REMOVED` is the status the sync gives an IP address that Proxmox VE no longer reports but that has
data added in Nautobot, such as a DNS name or a description. See
[What happens to IP addresses Proxmox VE no longer reports](../../user/integrations/proxmox.md#what-happens-to-ip-addresses-proxmox-ve-no-longer-reports).
Default:

```json
{
    "PREFERRED": "Active",
    "REMOVED": "Deprecated"
}
```

#### Node interface type mapping

Proxmox's API does not report a node interface's link speed, so `default_node_interface_type_map`
maps each Proxmox interface type to a Nautobot DCIM interface type. Any Proxmox type not present in
the map uses `other`. Keys must be Proxmox interface types (`eth`, `bond`, `OVSBond`, `bridge`,
`OVSBridge`, `vlan`) and values must be valid Nautobot interface types. Default:

```json
{
    "eth": "1000base-t",
    "bond": "lag",
    "OVSBond": "lag",
    "bridge": "bridge",
    "OVSBridge": "bridge",
    "vlan": "virtual"
}
```

For example, to map physical NICs to 10GBASE-T instead of 1000BASE-T:

```json
{
    "eth": "10gbase-t",
    "bond": "lag",
    "OVSBond": "lag",
    "bridge": "bridge",
    "OVSBridge": "bridge",
    "vlan": "virtual"
}
```

## Reference: objects & naming

The integration creates the following objects with fixed names and keys. They can be used for
filtering, reporting, and automation. To find all objects managed by the integration, filter on the
`last_synced_from_proxmox_on` custom field rather than the tag.

| Purpose | Type | Name / key |
| :------ | :--- | :--------- |
| Identifies which objects the integration manages | Custom field (Date) | key `last_synced_from_proxmox_on` ("Last synced from Proxmox on") |
| Marks synced objects for visibility in the UI | Tag | **SSoT Synced from Proxmox** (configurable via `default_ssot_tag`) |
| Links a VM to its host node | Relationship (Device → VM, one-to-many) | label **Proxmox VM Host**, key `proxmox_vm_host` |
| Links a VM to the config that syncs it; a config only updates and deletes its own VMs | Relationship (Proxmox VE Config → VM, one-to-many) | label **Proxmox VE Config VMs**, key `proxmox_config_vms` |
| Links a node Device to the config that syncs it; a config only updates its own nodes | Relationship (Proxmox VE Config → Device, one-to-many) | label **Proxmox VE Config Nodes**, key `proxmox_config_nodes` |
| Node PVE version | Device custom field (Text) | key `proxmox_pve_version` |
| Node CPU count | Device custom field (Integer) | key `proxmox_cpu_count` |
| Node memory (GB) | Device custom field (Integer) | key `proxmox_memory_gb` |
| Identifies a VM across renames | VirtualMachine custom field (Text) | key `proxmox_vm_key` ("Proxmox VM Key"); see [How Virtual Machines are matched](../../user/integrations/proxmox.md#how-virtual-machines-are-matched) |
| Proxmox VE VMID | VirtualMachine custom field (Integer) | key `proxmox_vmid` ("Proxmox VMID") |
| Cluster type for Proxmox clusters | ClusterType | **Proxmox VE** |
| Marks Tags read from Proxmox VE, which the sync manages on VMs | Metadata type (Boolean, on Tags) | **Proxmox VE Tag** |
