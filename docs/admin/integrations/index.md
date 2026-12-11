# Integrations

This Nautobot app supports the following integrations:

- [Cisco ACI](./aci_setup.md)
- [Bootstrap](./bootstrap_setup.md)
- [Cisco SD-WAN](./cisco_sdwan_setup.md)
- [Citrix ADM](./citrix_adm_setup.md)
- [Arista CloudVision](./aristacv_setup.md)
- [Device42](./device42_setup.md)
- [Cisco DNA Center](./dna_center_setup.md)
- [Infoblox](./infoblox_setup.md)
- [IPFabric](./ipfabric_setup.md)
- [Itential](./itential_setup.md)
- [LibreNMS](./librenms_setup.md)
- [Cisco Meraki](./meraki_setup.md)
- [Proxmox VE](./proxmox_setup.md)
- [ServiceNow](./servicenow_setup.md)
- [Slurpit](./slurpit_setup.md)
- [SolarWinds](./solarwinds_setup.md)
- [vSphere](./vsphere_setup.md)

## Client Libraries and API Versions

The table below lists the Python package extra that installs each integration's dependencies, the client library it uses with the version range it is pinned to, and the remote API it calls. The pins come from `pyproject.toml` and the API paths from the integration code, so they describe what the code expects. This page does not list which versions of the remote systems have been tested.

| Integration        | Extra          | Client library                                                                      | Remote API                                                                                   |
| ------------------ | -------------- | ----------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------- |
| Cisco ACI          | `aci`          | `requests`                                                                          | APIC REST API (`/api/node/...`)                                                              |
| Arista CloudVision | `aristacv`     | `cloudvision` `^1.9.0`, `cvprac` `^1.2.2`                                           | CloudVision gRPC resource APIs through `cloudvision`, and the CloudVision REST API through `cvprac` |
| Bootstrap          | `bootstrap`    | None                                                                                | None. Data is read from YAML files in a Git repository or the app's fixtures directory       |
| Cisco SD-WAN       | `cisco_sdwan`  | `cisco-sdwan` `^1.26`                                                               | SD-WAN Manager (vManage) REST API through the `cisco-sdwan` client                           |
| Citrix ADM         | `citrix-adm`   | `requests`                                                                          | NITRO API v1 (`/nitro/v1/`)                                                                  |
| Device42           | `device42`     | `requests`                                                                          | REST API v1.0 (`/api/1.0/`) and DOQL queries                                                 |
| Cisco DNA Center   | `dna_center`   | `dnacentersdk` `^2.5.6`                                                             | Catalyst Center REST API, using the SDK's default API version                                |
| Infoblox           | `infoblox`     | `requests`                                                                          | WAPI (`/wapi/<version>/`). The version is set per instance with `infoblox_wapi_version` and defaults to `v2.12` |
| IPFabric           | `ipfabric`     | `ipfabric` `>=7.3.1,<9.0.0`                                                         | IP Fabric REST API through the SDK. The SDK refuses to connect when its major version differs from the server's, so this range covers IP Fabric 7.x and 8.x |
| Itential           | None           | `requests`                                                                          | Automation Gateway REST API v2.0 (`/api/v2.0`)                                               |
| LibreNMS           | None           | `requests`                                                                          | REST API v0 (`/api/v0/`)                                                                     |
| Cisco Meraki       | `meraki`       | `meraki` `>=1.37.2,<1.46.0` on Python 3.10, `>=3.0.2,<4` on Python 3.11 and later  | Dashboard API v1                                                                             |
| Proxmox VE         | `proxmox`      | `proxmoxer` `^2.0.1`                                                                | Proxmox VE REST API (`/api2/json/`) through `proxmoxer`, authenticated with an API token     |
| ServiceNow         | `servicenow`   | A bundled copy of `pysnow`                                                          | Table API (`/api/now/table/`)                                                                |
| Slurpit            | `slurpit`      | `slurpit-sdk` `0.9.107`                                                             | Slurpit REST API through the SDK                                                             |
| SolarWinds         | None           | `requests`                                                                          | SolarWinds Information Service (SWIS) v3 JSON API, on port 17774 by default                  |
| vSphere            | None           | `requests`                                                                          | vSphere Automation REST API (`/rest/vcenter/...`)                                            |

Integrations marked with no extra only need packages that Nautobot already installs. To install the dependencies for every integration, use the `all` extra.
