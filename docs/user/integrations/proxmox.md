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
| LXC container | `VirtualMachine` — when *Sync LXC Containers* is enabled |
| vCPU / RAM / disk | VirtualMachine `vcpus` / `memory` (MB) / `disk` (GB) |
| Power state | VirtualMachine `status` (mapped via the VM status map) |
| Proxmox VE tags | Nautobot `Tag`s on the VirtualMachine — when *Sync Proxmox VE Tags* is enabled; see [VM tag ownership](#vm-tag-ownership) |
| NICs | `VMInterface` |
| IP addresses | `IPAddress` + the containing `Prefix`, in the config's node or VM namespace; see [IP namespaces](#ip-namespaces) |

Nautobot's `VirtualMachine` has no host Device field, so each VM is linked to its Proxmox node
through the "Proxmox VM Host" relationship (Device → VirtualMachine).

Every synced object has the `last_synced_from_proxmox_on` custom field set to the date of the last
sync. The integration uses this field to identify the objects it manages. Synced objects are also
tagged "SSoT Synced from Proxmox" (configurable) for visibility in the UI; the tag does not affect
what is synced or deleted.

![Detail View](../../images/proxmox_detail.png)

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
key rather than on their name. Renaming a VM in Proxmox VE, or moving it to another cluster, updates
the existing Nautobot VM and keeps its interfaces, history, and anything attached to it.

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

## Re-run / idempotency behavior

The sync is idempotent. Each run brings Nautobot in line with Proxmox:

- Unchanged objects are left untouched, changed attributes are updated, and new objects are created.
- Devices, Virtual Machines, VM interfaces, node interfaces, and IP addresses are only updated or
  deleted if they have the `last_synced_from_proxmox_on` custom field.
- Prefixes, Clusters, Cluster Groups, and Tags are matched by network or name, whether or not the
  sync created them. The sync updates a matching Prefix's type and status, a matching Cluster's type
  and group, and marks a matching Tag as a Proxmox VE tag. These objects are never deleted.
- **Deleted when they disappear from Proxmox:** `VirtualMachine`, `VMInterface`, and node
  `Interface` objects.
- **Not deleted by a sync:** `Prefix`, `IPAddress`, `Device` (nodes), `Cluster`, `ClusterGroup`,
  and `Tag`. A cluster-filtered run does not see every object, and these records may be shared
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

- Each Tag read from Proxmox VE gets a "Proxmox VE Tag" metadata entry. This includes a Tag that
  already existed in Nautobot with the same name.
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
  synced without IPs. LXC container IPs come from the container config and do not need an agent.
- **Some objects are not deleted.** `Prefix`, `IPAddress`, `Device` (nodes), `Cluster`,
  `ClusterGroup`, and `Tag` remain in Nautobot after they are removed from Proxmox and must be
  cleaned up manually.
- **Some existing objects are matched by name.** Devices, Virtual Machines, interfaces, and IP
  addresses are only changed if they have the `last_synced_from_proxmox_on` custom field. Virtual
  Machines are matched by their key; see
  [How Virtual Machines are matched](#how-virtual-machines-are-matched). Prefixes,
  Clusters, Cluster Groups, and Tags with a matching network or name are updated even if they were
  created outside the sync. The SSoT tag (set by the config's **SSoT Tag** field) does not affect
  either case.
- **Cluster Filters apply to Virtual Machines only.** Nodes, interfaces, prefixes, and IPs are not
  filtered.
- **Link-local addresses are skipped by default.** Link-local and APIPA addresses on VM interfaces
  are ignored unless *Ignore Link Local* is disabled in the config.
- **Status maps must reference existing statuses.** Values in the VM and IP status maps must name
  existing Nautobot `Status` objects.
- **Resource values are rounded down.** Memory is stored in whole MB and disk in whole GB, so very
  small values may display as `0`.
- **Token authentication only.** Username/password login is not supported.
