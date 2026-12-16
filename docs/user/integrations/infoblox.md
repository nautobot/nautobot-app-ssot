# Infoblox SSoT Integration

SSoT Infoblox integration allows synchronizing of IP network and VLAN data between [Infoblox](https://infoblox.com/) and [Nautobot](https://github.com/nautobot/nautobot).

## Usage

Below are the data mappings between objects within Infoblox and the corresponding objects within Nautobot:

| Infoblox                 | Nautobot      |
| ------------------------ | ------------- |
| Network                  | Prefix        |
| IP Address               | IP Address    |
| VLAN                     | VLAN          |
| VLAN view                | VLAN Group    |
| Network container        | Prefix        |
| Extensibility Attributes | Custom Fields |

## Extensibility Attributes

Extensibility Attributes in Infoblox are a method of adding additional contextual information to objects in Infoblox. The closest analog in Nautobot is a Custom Field so this information has been imported as such. There is also an effort to attempt to match the information in these fields where possible to available objects in Nautobot. These available links are noted below:

### Network (Prefixes)

- Site/Facility/Location
- VRF
- Role
- Tenant/Department

### IP Address

- Role
- Tenant/Department

### VLAN Group

- Site/Facility/Location

### VLAN

- Site/Facility/Location
- Role
- Tenant/Department

### Aggregate

- Tenant/Department

!!! note
    Extensibility Attribute name matching is **case-insensitive**. An attribute named `SITE`, `Site`, or `site` is all treated as a location link.

#### Location matching

By default, an Extensibility Attribute named `site`, `facility`, or `location` is matched (by value) to a Nautobot Location. Matching is case-insensitive on both the attribute name and its value, so an Infoblox value of `MEMPHIS` will match a Nautobot Location named `Memphis`. The referenced Location must already exist in Nautobot - it is not created by the sync.

If your Infoblox instance stores the Location under a different attribute name, set the **Infoblox Location Extensibility Attribute** (`infoblox_location_ext_attr`) option on the SSoT config. When set, **only** that attribute name is matched to a Location, and the built-in `site`/`facility`/`location` names become ordinary Custom Fields. Leave the option blank to keep the default `site`/`facility`/`location` behavior.

#### VRF matching

An Extensibility Attribute named `vrf` on a Network is matched (by value) to a Nautobot VRF and assigned to the Prefix. A list of values assigns each VRF in the list; a nested list or object inside it is skipped with a warning.

- The VRF is looked up in the Prefix's Namespace only, because VRF names are not unique across Namespaces.
- The VRF name must match exactly, including case. The referenced VRF must already exist in Nautobot - it is not created by the sync.
- If two VRFs in the Namespace share the name, the value is skipped with a warning.
- VRFs are only added to a Prefix. Removing the value in Infoblox does not remove the VRF from the Prefix.
- IP Addresses cannot be assigned a VRF in Nautobot, so a `vrf` Extensibility Attribute on an IP Address is skipped with a warning.

## Deleting Objects in Nautobot

A sync from Infoblox only deletes objects in Nautobot whose type is selected in **Nautobot - deletable models** (`nautobot_deletable_models`). It is empty by default, so nothing is deleted.

When **Prefix** is selected, any Prefix within the sync filters that is no longer in Infoblox is deleted.

!!! warning
    This includes Prefixes that were created in Nautobot rather than synced from Infoblox. Check the sync filters before selecting **Prefix**.

When a Prefix is deleted, its child Prefixes, IP Addresses and IP Address Ranges (Nautobot 3.2 and later) move to its parent Prefix. Nautobot blocks the delete if the Prefix has no parent and still holds IP Addresses or IP Address Ranges, or if another object refers to it. In that case the sync keeps the Prefix and logs a warning with the reason Nautobot gave.

If **IP Address** is also selected, a top-level Prefix whose IP Addresses were removed from Infoblox at the same time is deleted on the next sync. Prefixes are synced before IP Addresses, so on the first sync the Prefix still holds them.

The sync doesn't delete Prefixes, IP Addresses or their DNS records when it can't be sure they were removed from Infoblox:

- If Infoblox returns an error, a response that isn't JSON, or an empty response body while the Prefixes, IP Addresses or DNS and fixed address records are loading, the Job fails before anything is synced. When IP Addresses are imported, the Infoblox API user needs read access to `ipv4address`, `record:a`, `record:host`, `record:ptr` and `fixedaddress`.
- If Infoblox returns no Prefixes for an entry in `prefixes_ipv4` or `prefixes_ipv6`, Prefixes, IP Addresses and DNS records under that entry aren't deleted and the Job logs a warning. This happens when the entry doesn't exist in Infoblox as a network container or network.
- If a sync filter has no prefix lists and Infoblox returns no IPv4 or no IPv6 Prefixes for its network view, Prefixes, IP Addresses and DNS records of that IP version in the matching Nautobot namespace aren't deleted and the Job logs a warning.
- In the Job's sync log, a Prefix, IP Address or DNS record kept for one of these reasons is reported as kept, not deleted.

## Screenshots

![Infoblox SSoT Status](../../images/infoblox-ssot-status_light.png#only-light){ .on-glb }
![Infoblox SSoT Status](../../images/infoblox-ssot-status_dark.png#only-dark){ .on-glb }
[//]: # "`/plugins/ssot/`"

![Infoblox SSoT Logs](../../images/infoblox-ssot-logs_light.png#only-light){ .on-glb }
![Infoblox SSoT Logs](../../images/infoblox-ssot-logs_dark.png#only-dark){ .on-glb }
[//]: # "`/plugins/ssot/logs/?action=update`"

![DiffSync Model - Network](../../images/infoblox-diffsyncmodel-network.png)

![DiffSync Model - IPAddress](../../images/infoblox-diffsyncmodel-ipaddress.png)

![DiffSync Model - Aggregate](../../images/infoblox-diffsyncmodel-aggregate.png)
