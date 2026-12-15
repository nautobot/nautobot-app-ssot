# Arista CloudVision SSoT Integration

The Arista CloudVision SSoT integration is built as part of the [Nautobot Single Source of Truth (SSoT)](https://github.com/nautobot/nautobot-app-ssot) app. The SSoT app enables Nautobot to be the aggregation point for data coming from multiple systems of record (SoR).

From Nautobot into CloudVision, it synchronizes user device tags. From CloudVision into Nautobot, it synchronizes devices, their interfaces, associated IP addresses, and their system tags. Here is a table showing the data mappings when syncing from CloudVision.

| CloudVision System Tags | Nautobot Device Custom Field |
| ----------------------- | ---------------------------- |
| topology_network_type   | Topology Network Type        |
| mlag                    | mlag                         |
| mpls                    | mpls                         |
| model                   | Device Type `*`              |
| systype                 | systype                      |
| serialnumber            | Device Serial Number         |
| pimbidir                | pimbidir                     |
| sflow                   | sFlow                        |
| eostrain                | EOS Train                    |
| tapagg                  | TAP Aggregation              |
| pim                     | pim                          |
| bgp                     | bgp                          |
| terminattr              | TerminAttr Version           |
| ztp                     | ztp                          |
| eos                     | EOS Version `**`             |
| topology_type           | Topology Type                |

`*` The model system tag is mapped to the device type model in Nautobot.

`**` If the [Device Lifecycle Nautobot app](https://github.com/nautobot/nautobot-app-device-lifecycle-mgmt) is found to be installed, a matching Version will be created with a RelationshipAssociation connecting the device and that Version.

When syncing User tags from Nautobot to CloudVision the data mappings are as follows:

| Nautobot   | CloudVision   |
| ---------- | ------------- |
| Interface  | Interface     |
| ---------- | ------------- |
| Tags       | Device Tags   |

## Usage

This integration can sync data both `to` and `from` Nautobot. Once the integration has been installed successfully two new options are available under the [Nautobot Single Source of Truth (SSoT)](https://github.com/nautobot/nautobot-app-ssot) app.

![Arista Integration](../../images/aristacv-integration_light.png#only-light){ .on-glb }
![Arista Integration](../../images/aristacv-integration_dark.png#only-dark){ .on-glb }
[//]: # "`/plugins/ssot/`"

Please be aware that interfaces that are part of a breakout bundle, ie a 40G port broken out into 4x10G ports, will show the base interface SFP transceiver as the interface type. This is due to the way interfaces and transceivers are returned from CloudVision.

### Syncing From CloudVision

> When loading Nautobot data, this tool only loads devices with a device type that has a manufacturer of "Arista"

When syncing data from CloudVision to Nautobot, devices along with their interfaces and tags are synchronized. When a device exists in CloudVision that doesn't exist in Nautobot, this tool creates the device in Nautobot with the default values specified in the configuration file. When a device exists in Nautobot that does not exist in CloudVision, this tool can be configured to either delete or skip that device.
You can watch the below video for an example.

![fromcv_sync](../../images/aristacv-fromcv-sync.gif)

#### Syncing a Subset of Devices

Both jobs have two optional inputs to limit the sync to some devices by hostname. This is useful to quickly sync a few devices after a change and leave the full sync for a scheduled run.

- `Include Devices` - A regular expression. Only devices whose hostname matches it are synced. It can match anywhere in the hostname, so use `^` and `$` to match the whole name.
- `Exclude Devices` - A regular expression. Devices whose hostname matches it are not synced, even if they match `Include Devices`.

The filter is applied to the CloudVision inventory before the interfaces, IP addresses and tags of each device are requested, so devices that are filtered out don't slow the sync down. The same filter is applied to the devices loaded from Nautobot, along with their interfaces, IP address assignments and custom fields. A device that is filtered out is left as it is in Nautobot. It is not updated, and it is not deleted because it is missing from the sync.

When a filter is set, Namespaces and Prefixes are never deleted, and an IP address is only deleted when every device it is assigned to passes the filter. An IP address that is not assigned to an interface on an Arista device is never deleted. The `CloudVision` controller device is always included when `aristacv_create_controller` is enabled.

When syncing data from Nautobot to CloudVision, the tag data in Nautobot is copied into User Tags in CloudVision. You can watch the video below for an example.

![tocv_sync](../../images/aristacv-tocv-sync.gif)

## Screenshots

This screenshot shows the CloudVision to Nautobot home page. This contains a list of all the system tags from CloudVision and how they map to custom fields in Nautobot. This also displays your integration configuration and the sync history.

![cv_to_naut](../../images/aristacv-cv-to-naut_light.png#only-light){ .on-glb }
![cv_to_naut](../../images/aristacv-cv-to-naut_dark.png#only-dark){ .on-glb }
[//]: # "`/plugins/ssot/data-sources/nautobot_ssot.integrations.aristacv.jobs.CloudVisionDataSource/`"

This screenshot shows the Nautobot to CloudVision home page. It also contains data mappings, integration configuration and sync history.

![naut_to_cv](../../images/aristacv-naut-to-cv_light.png#only-light){ .on-glb }
![naut_to_cv](../../images/aristacv-naut-to-cv_dark.png#only-dark){ .on-glb }
[//]: # "`/plugins/ssot/data-targets/nautobot_ssot.integrations.aristacv.jobs.CloudVisionDataTarget/`"
