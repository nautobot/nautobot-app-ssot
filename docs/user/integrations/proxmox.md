# Proxmox VE Integration

This integration syncs virtualization inventory from Proxmox VE into Nautobot using the Proxmox VE
REST API. It only reads from Proxmox and does not modify the Proxmox cluster.

![Dashboard View](../../images/proxmox_dashboard.png)

## What is read from Proxmox VE

The sync calls these read-only REST endpoints (plus the QEMU guest agent and LXC config):

| Endpoint / source | Used for |
| ----------------- | -------- |
| `/cluster/status` | Cluster name and membership |
| `/cluster/resources` | VM/container inventory and power state |
| `/nodes` | Node (hypervisor host) inventory |
| `/nodes/{node}/status` | Node PVE version, CPU count, memory |
| `/nodes/{node}/network` | Node network interfaces and their IPs |
| `/version` | Connection and token check at the start of the job |
| `/nodes/{node}/qemu/{vmid}/config` | QEMU VM NICs, MAC addresses, and SMBIOS UUID (used to match VMs) |
| QEMU guest agent | IP addresses of running QEMU VMs (agent must be installed and the VM powered on) |
| `/nodes/{node}/lxc/{vmid}/config` | LXC container NICs, MAC addresses, and IP addresses |

## What is created / updated in Nautobot

| Proxmox VE source | Nautobot object |
| ----------------- | --------------- |
| Cluster (`/cluster/status`) | `Cluster` (ClusterType "Proxmox VE"), grouped under a `ClusterGroup` |
| Node (`/nodes`) | DCIM `Device` (host) — when *Sync Nodes as Devices* is enabled |
| Node hardware/version (`/nodes/{node}/status`) | Device custom fields: `proxmox_pve_version`, `proxmox_cpu_count`, `proxmox_memory_gb` |
| Node network interface (`/nodes/{node}/network`) | DCIM `Interface` on the node Device (type mapped per the configurable [node interface type map](../../admin/integrations/proxmox_setup.md#node-interface-type-mapping); defaults: eth→1000base-t, bond→lag, bridge→bridge, vlan→virtual), with MTU |
| Node interface topology | bridge members → `bridge`, bond slaves → `lag`, VLAN raw device → `parent_interface` |
| Node interface IP (`cidr`/`address`) | `IPAddress` assigned to the DCIM Interface; the management IP becomes the Device `primary_ip4` |
| QEMU VM | `VirtualMachine` (linked to its host node Device via the "Proxmox VM Host" relationship); see [How Virtual Machines are matched](#how-virtual-machines-are-matched) |
| LXC container | `VirtualMachine` — when *Sync LXC Containers* is enabled. Turning it off keeps the containers already in Nautobot and stops updating them |
| vCPU / RAM / disk | VirtualMachine `vcpus` / `memory` (MB) / `disk` (GB) |
| Power state | VirtualMachine `status` (mapped via the VM status map) |
| Proxmox VE tags | Nautobot `Tag`s on the VirtualMachine — when *Sync Proxmox VE Tags* is enabled; see [VM tag ownership](#vm-tag-ownership) |
| NICs | `VMInterface` |
| IP addresses | `IPAddress` + the containing `Prefix`, in the config's node or VM namespace; see [IP namespaces](#ip-namespaces) |
| Config's **Default Tenant** | `tenant` of the node Devices and Virtual Machines; see [Tenant](#tenant) |

Nautobot's `VirtualMachine` has no host Device field, so each VM is linked to its Proxmox node
through the "Proxmox VM Host" relationship (Device → VirtualMachine). The host is looked up among
the config's own node Devices. The link is removed when the VM's node is not synced as a Device, for
example when *Sync Nodes as Devices* is disabled or the node could not be created. Each VM and node
Device is also linked to the config that syncs it, through the "Proxmox VE Config VMs" and "Proxmox
VE Config Nodes" relationships. A config only updates its own node Devices, and only updates and
deletes its own VMs, so configs that use the same Cluster name or the same node names do not change
each other's objects.

Every synced object has the `last_synced_from_proxmox_on` custom field set to the date of the last
sync. The integration uses this field to identify the objects it manages. Synced objects are also
tagged "SSoT Synced from Proxmox" (configurable) for visibility in the UI; the tag does not affect
what is synced or deleted.

![Detail View](../../images/proxmox_detail.png)

## Tenant

When a config has a **Default Tenant**, the sync sets that tenant on its node Devices and Virtual
Machines on every run. A tenant changed by hand is set back, and changing the config's tenant moves
its nodes and VMs to the new tenant. When a config has no Default Tenant, the sync does not change
their tenant, so tenants set by hand or by other apps stay. Clearing the Default Tenant keeps the
tenant the objects already have.

Nautobot's default Device uniqueness is Location + Tenant + Name. Give each config its own tenant to
sync two clusters whose nodes share a name into the same Location, for example two clusters in one
rack that both have a `pve1`.

## Running the job

1. Configure a Proxmox VE instance and credentials, and enable a config for the job (set both
   **Sync to Nautobot** and **Enabled for Sync Job**) — see the [admin setup guide](../../admin/integrations/proxmox_setup.md).
2. Go to **Jobs → SSoT - Virtualization → Proxmox VE ⟹ Nautobot**.
3. Set the job options:
    - **Config** (required) — the `SSOTProxmoxConfig` to use. Only configs that have both *Sync to
      Nautobot* and *Enabled for Sync Job* set appear here.
    - **Debug** — log more detail while the job runs.
    - **Cluster Filters** (optional) — restrict the sync to Virtual Machines in the selected clusters.
4. Run a **dry run** first to preview the diff, then run for real.

![Job View](../../images/proxmox_job.png)

![Job Result](../../images/proxmox_jobresult.gif)

## How Virtual Machines are matched

Each synced VM stores a key in the `proxmox_vm_key` custom field, and the sync matches VMs on that
key rather than on their name. If you rename a VM in Proxmox VE, the sync updates the same Nautobot
VM, so its interfaces, change history, and anything you attached to it stay in place.

The same applies when a VM's cluster changes but the config stays the same: for example, when you
add a standalone node to a cluster, rename the cluster, or turn *Use Clusters* on or off. The VM
moves to the new Cluster in Nautobot instead of being created again. Node Devices are added to the
new Cluster but stay in the old one, because the sync never removes a node from a Cluster. Remove
the old Cluster from each node by hand.

Each config only manages its own VMs. If you migrate a VM to a cluster that a different config
syncs, that config creates a new Nautobot VM for it, and the original config deletes its old VM the
next time it runs.

- **QEMU VMs** use the SMBIOS UUID from the VM config (`uuid:<uuid>`). Proxmox VE generates a new
  UUID when a VM is created or cloned and does not reuse it.
- **LXC containers, and QEMU VMs without an SMBIOS UUID,** use the VMID together with the config
  (`vmid:<config id>:<vmid>`). Proxmox VE can reuse a VMID after the VM is deleted, so a new VM that
  takes over a deleted VM's VMID updates the old Nautobot record.

The VMID is also stored in the `proxmox_vmid` custom field.

## IP namespaces

Each config has two namespace fields, both defaulting to **Global**:

- **Node Namespace** contains the Prefixes and IP addresses of Proxmox VE nodes.
- **VM Namespace** contains the Prefixes and IP addresses of Virtual Machines and containers.

Set them when Proxmox VE clusters use overlapping address space. For example, two configs whose VMs
both use `10.0.10.0/24` can each point their VM Namespace at a different Nautobot namespace. The
same address can then exist once in each namespace without a conflict.

A namespace used by a config cannot be deleted. If you change a namespace on a config that has
already synced, the Prefixes and IP addresses in the old namespace are left in place and are no
longer updated. Remove them manually.

## IP addresses on interfaces the sync doesn't manage

The sync only adds or removes links between an IP address and the interfaces it manages: the VM
interfaces and node interfaces of the config's own VMs and nodes that it created, or that it
updated after they were added by hand. Links to any other interface are kept.

Each config manages only its own links. An IP address that two configs report, for example the
same private address in two Proxmox VE instances that share a namespace, is linked to both
configs' interfaces. It is kept while either config still reports it: when one config stops
reporting it, that config only removes its own links.

This matters for virtual network appliances, such as a firewall VM that also runs the QEMU guest
agent and that Device Onboarding added to Nautobot as a network Device. Both apps then report the
same IP address. The IP address ends up on the Device's interface (from Device Onboarding) and on
the VM's interface (from Proxmox VE), and the Device keeps it as its primary IP. If the two apps
use different statuses or masks for that IP address, each sync overwrites the value that the other
sync set.

## What happens to IP addresses Proxmox VE no longer reports

When a VM or node stops reporting an IP address that the sync manages (for example, `web01` changes
from `10.0.10.50` to `10.0.10.60`), the next sync checks whether the old IP address contains data
that someone added in Nautobot:

- **No added data:** the sync deletes the IP address.
- **Added data:** the sync keeps the IP address so the data isn't lost. It removes the IP address
  from the interfaces the sync manages and sets its status to the `REMOVED` status of the [IP status
  map](../../admin/integrations/proxmox_setup.md#ip-status-map) (`Deprecated` by default). Filter IP
  addresses by that status to review and clean them up.

Added data is anything the sync doesn't set itself: a DNS name, description, tenant, role, NAT
inside address, or a type other than Host; tags other than the SSoT tag; custom field values;
relationships; notes; an assignment to an interface the sync doesn't manage; or being the primary IP
of a Device or VM the sync doesn't manage.

When a VM is removed from Proxmox VE, the next sync deletes the VM and its interfaces. The sync then
deletes or retires each of the VM's IP addresses by the same rule.

If Proxmox VE reports a retired address again, the sync updates that IP address again, assigns it
to the new interface, and sets its status from Proxmox VE.

The sync leaves an IP address unchanged when it can't tell whether the IP address is gone:

- the IP address belongs to a QEMU VM that is stopped or whose guest agent didn't answer
- the VM is outside the run's Cluster Filters, or the sync skipped it
- the node is offline or its network configuration couldn't be read
- another config manages the VM or node

In these cases the sync doesn't change the VM's primary IP either.

## Re-run / idempotency behavior

The sync is idempotent. Each run brings Nautobot in line with Proxmox:

- Unchanged objects are left untouched, changed attributes are updated, and new objects are created.
- Virtual Machines and node Devices, with their interfaces, are only updated or deleted by the
  config linked to them.
- IP addresses you add by hand are left alone, unless Proxmox VE reports the same address in the
  same namespace. Then the sync updates your IP address instead of creating a second one: it sets
  the mask and status from Proxmox VE, links it to the Proxmox VE interfaces, and keeps the other
  fields, such as the description and DNS name. For IP addresses that Proxmox VE no longer reports,
  see
  [What happens to IP addresses Proxmox VE no longer reports](#what-happens-to-ip-addresses-proxmox-ve-no-longer-reports).
- IP addresses are matched on their address and namespace. If an IP address's mask changes in
  Proxmox VE, the sync updates the existing Nautobot IP address and creates a Prefix for the new
  network. The old Prefix stays in Nautobot. Nautobot keeps the IP address under the most specific
  Prefix that contains it, so it stays under the old Prefix until you delete that Prefix.
- Prefixes, Clusters, Cluster Groups, and Tags are matched by network or name, whether or not the
  sync created them. The sync doesn't change a matching Prefix; it sets the type and status only on
  Prefixes it creates. It doesn't change a matching Cluster or Cluster Group either; it sets the
  type and group only on Clusters it creates. It doesn't change a matching Tag; see
  [VM tag ownership](#vm-tag-ownership). These objects are never deleted.
- **Deleted when they disappear from Proxmox:** `VirtualMachine`, `VMInterface`, and node
  `Interface` objects that the sync manages.
- **Interfaces you add by hand are kept.** If you add an interface to a synced VM or node in
  Nautobot, the sync leaves it alone. If Proxmox VE later reports an interface with the same name,
  the sync updates your interface instead of creating a second one. It sets the fields that the sync
  manages (such as type, MTU, and MAC address) and keeps the rest, such as the description. From
  then on, the sync manages it like any other synced interface and is deleted if it disappears from
  Proxmox VE.
- **Skipped VMs are left alone.** If a VM's status isn't in the VM status map, or the sync can't
  read its config, the sync skips it and leaves its Nautobot record as it was. For example, when a
  node goes offline, Proxmox reports its VMs as `unknown`, so they keep their last synced state
  instead of being deleted. They're updated again once the node is back.
- **Not deleted by a sync:** `Prefix`, `Device` (nodes), `Cluster`, `ClusterGroup`, and `Tag`. A
  cluster-filtered run does not see every object, and these records may be shared
  with other data.
- Primary IPs (VMs and nodes) and node interface links (bridge, bond, VLAN parent) are set after the
  main sync, once the referenced interfaces and IPs exist.
- Each run applies the SSoT tag again and sets the `last_synced_from_proxmox_on` custom field to
  the date of the run.
- The job runs with `CONTINUE_ON_FAILURE`, so an error on one object does not stop the sync. Check
  the job log for per-object warnings.

## VM tag ownership

The sync adds and removes only the VM tags that come from Proxmox VE. Tags added to a VM in
Nautobot, by hand or by another app, are kept.

- Each Tag that the sync creates from Proxmox VE gets a "Proxmox VE Tag" metadata entry.
- A Tag that already exists in Nautobot isn't changed and doesn't get the entry. The sync adds
  it to VMs where Proxmox VE reports it, but never removes it from a VM, even after Proxmox VE stops
  reporting it there. Remove it by hand if needed.
- On each run, the sync adds the tags Proxmox VE reports for a VM and removes marked tags that
  Proxmox VE no longer reports for it. Unmarked tags on the VM are not changed.
- The SSoT tag is always applied and is never marked.
- When *Sync Proxmox VE Tags* is turned off, the sync stops adding and removing Proxmox VE tags.
  Tags already on VMs stay until you remove them or turn the option back on.
- If you add a marked tag to a VM by hand, the sync treats it as a Proxmox VE tag and removes it on
  the next run unless Proxmox VE also reports it for that VM.

## Limitations

- **One-way sync.** Data flows from Proxmox VE to Nautobot only.
- **QEMU VM IPs require the guest agent.** QEMU VM IP addresses come from the QEMU guest agent, so
  they are only reported for running VMs with the agent installed. VMs without a reachable agent are
  synced without IPs, and the IP addresses they already have in Nautobot are left unchanged. LXC
  container IPs come from the container config and do not need an agent.
- **Some objects are not deleted.** `Prefix`, `Device` (nodes), `Cluster`, `ClusterGroup`, and
  `Tag` remain in Nautobot after they are removed from Proxmox and must be
  cleaned up manually.
- **Some objects are used even if the sync didn't create them.** The sync doesn't change Prefixes,
  Clusters, Cluster Groups, and Tags with a matching network or name, but it assigns synced objects
  to them. An IP address or interface you added
  by hand is updated by the sync when Proxmox VE reports the same address, or the same interface name
  on the same VM or node. Virtual Machines and node Devices are only changed by the config linked to them;
  Virtual Machines are matched by their key, see
  [How Virtual Machines are matched](#how-virtual-machines-are-matched). The SSoT tag (set by the
  config's **SSoT Tag** field) does not affect any of this.
- **Deleting a config leaves its Virtual Machines and node Devices in Nautobot.** Their link to the
  config is removed, so no config updates or deletes them afterwards. Delete them manually, or link
  them to another config.
- **Node names must be unique in Nautobot.** A node is not created if Nautobot's Device uniqueness
  setting (`DEVICE_UNIQUENESS`) rejects its name, for example when another Device with the same name
  is in the config's Location. Give each config its own Location or its own
  [Default Tenant](#tenant) to sync nodes with the same name.
- **A renamed node is synced as a new Device.** Proxmox identifies a node by its name, so after a
  rename the sync creates a Device with the new name and moves the node's VM host links and IP
  addresses to it. The Device with the old name stays in Nautobot: its `last_synced_from_proxmox_on`
  date stops changing and it has no VMs. Proxmox requires a node to be empty before it is renamed
  (see [Renaming a PVE node](https://pve.proxmox.com/wiki/Renaming_a_PVE_node)). Delete the old
  Device manually after the first sync that follows the rename.
- **An empty Virtual Machine list leaves VMs unchanged.** If Proxmox VE returns no Virtual Machines
  while Nautobot has VMs for the config, the job logs an error and doesn't change them. This
  usually means the API token lacks the `VM.Audit` permission. If the cluster really has no VMs
  any more, delete them in Nautobot.
- **Virtual Machines with the same name are not synced.** If two VMs in a cluster have the same
  name, the job logs a warning that lists their VMIDs, and neither VM is created, updated, or
  deleted until each has a unique name in Proxmox VE.
- **A node or VM isn't created if its name is already taken.** Nautobot allows only one Device
  with a given name in the same Location and Tenant, and only one VM with a given name in the same
  Cluster and Tenant. If a Device or VM that isn't linked to the config already uses the name, for
  example one added by hand or by another app, the sync can't create the node or VM. The job logs an
  error for it on every run, and its interfaces and IP addresses aren't synced. Rename one of them,
  or set a Default Tenant on the config.
- **A node that can't be read loses its VMs' host links for that run.** If a node is offline, or
  its status or network can't be read, the sync skips it and clears the *Proxmox VE Host* link of
  the VMs on it. The node Device, its interfaces, and its IP addresses are kept, and the links come
  back on the next run that can read the node.
- **Nodes are never removed from a Cluster.** The sync adds each node Device to the Cluster that
  Proxmox VE reports. It doesn't remove nodes from other Clusters, so Clusters you or another app
  added stay, and so does the old Cluster after a rename.
- **Cluster Filters apply to Virtual Machines only.** Nodes, interfaces, prefixes, and IPs are not
  filtered. A filter is compared with the cluster that the config currently reports from Proxmox VE.
  If that cluster is not selected, the sync leaves all of the config's VMs unchanged, whichever
  cluster they are in in Nautobot. If it is selected, the sync updates all of the config's VMs,
  including VMs that are still in a different cluster in Nautobot.
- **Link-local addresses are skipped by default.** Link-local and APIPA addresses on VM and node
  interfaces are ignored unless *Ignore Link Local* is disabled in the config.
- **Status maps must reference existing statuses.** Values in the VM and IP status maps must name
  existing Nautobot `Status` objects.
- **Resource values are rounded down.** Memory is stored in whole MB and disk in whole GB, so very
  small values may display as `0`.
- **Token authentication only.** Username/password login is not supported.
