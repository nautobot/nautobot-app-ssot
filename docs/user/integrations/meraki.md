# Cisco Meraki SSoT Integration

The Cisco Meraki SSoT integration is built as part of the [Nautobot Single Source of Truth (SSoT)](https://github.com/nautobot/nautobot-app-ssot) app. The SSoT app enables Nautobot to be the aggregation point for data coming from multiple systems of record (SoR).

From Cisco Meraki into Nautobot, it synchronizes the following objects:

| Meraki              | Nautobot                     |
| ----------------------- | ---------------------------- |
| Networks                | Location*                    |
| Devices                 | Devices                      |
| Hardwares               | DeviceTypes                  |
| OSVersions              | SoftwareVersions             |
| Ports                   | Interfaces                   |
| Prefixes                | Prefixes                     |
| IP Addresses            | IP Addresses                 |

`*` As of SSoT 3.2.0 the LocationType for Networks can be defined in the Job form.

Networks that have no named Devices are not synchronized, so no empty Locations are created for them. Locations created for such networks by earlier syncs are kept.

## Usage

Once the app is installed and configured, you will be able to perform an inventory ingestion from Meraki into Nautobot. From the Nautobot SSoT Dashboard view (`/plugins/ssot/`), Meraki will show as a Data Source.

![Dashboard View](../../images/meraki_dashboard_light.png#only-light){ .on-glb }
![Dashboard View](../../images/meraki_dashboard_dark.png#only-dark){ .on-glb }
[//]: # "`/plugins/ssot/`"

From the Dashboard, you can also view more information about the App by clicking on the `Meraki => Nautobot` link and see the Detail view. This view will show the mappings of Meraki objects to Nautobot objects, the sync history, and other configuration details for the App:

![Detail View](../../images/meraki_detail-view_light.png#only-light){ .on-glb }
![Detail View](../../images/meraki_detail-view_dark.png#only-dark){ .on-glb }
[//]: # "`/plugins/ssot/data-sources/nautobot_ssot.integrations.meraki.jobs.MerakiDataSource/`"

In order to utilize this integration you must first enable the Job. You can find the available installed Jobs under **Jobs > Jobs**:

![Job List](../../images/meraki_job_list_light.png#only-light){ .on-glb }
![Job List](../../images/meraki_job_list_dark.png#only-dark){ .on-glb }
[//]: # "`/extras/jobs/?grouping=Meraki+SSoT`"

To enable the Job, hover over the Job row, open the actions dropdown (⋮) that appears at the right of the `Meraki => Nautobot` Job row and select `Edit job`. You will be presented with the settings for the Job as shown below:

![Job Settings](../../images/meraki_job_settings_light.png#only-light){ .on-glb }
![Job Settings](../../images/meraki_job_settings_dark.png#only-dark){ .on-glb }
[//]: # "`/extras/jobs/<id>/edit/`"

You'll need to check the `Enabled` checkbox and then the `Update` button at the bottom of the page. You will then see that the play button next to the Job changes to blue and becomes functional, linking to the Job form.

![Enabled Job](../../images/meraki_enabled_job_light.png#only-light){ .on-glb }
![Enabled Job](../../images/meraki_enabled_job_dark.png#only-dark){ .on-glb }
[//]: # "`/extras/jobs/?grouping=Meraki+SSoT`"

Once the Job is enabled, you'll need to manually create a few objects in Nautobot to use with the Job. First, you'll need to create a Secret that contains your organization ID and token for authenticating to your desired Meraki instance:

![Org ID Secret](../../images/meraki_org_id_secret_light.png#only-light){ .on-glb }
![Org ID Secret](../../images/meraki_org_id_secret_dark.png#only-dark){ .on-glb }
[//]: # "`/extras/secrets/<id>/edit/`"

![Token Secret](../../images/meraki_token_secret_light.png#only-light){ .on-glb }
![Token Secret](../../images/meraki_token_secret_dark.png#only-dark){ .on-glb }
[//]: # "`/extras/secrets/<id>/edit/`"

Once the required Secrets are created, you'll need to create a SecretsGroup that pairs them together and defines the Access Type of HTTP(S) like shown below:

![Meraki SecretsGroup](../../images/meraki_secretsgroup_light.png#only-light){ .on-glb }
![Meraki SecretsGroup](../../images/meraki_secretsgroup_dark.png#only-dark){ .on-glb }
[//]: # "`/extras/secrets-groups/<id>/edit/`"

With the SecretsGroup defined containing your instance credentials you'll then need to create an ExternalIntegration object to store the information about the Meraki instance you wish to synchronize with.

![Meraki ExternalIntegration](../../images/meraki_external_integration_light.png#only-light){ .on-glb }
![Meraki ExternalIntegration](../../images/meraki_external_integration_dark.png#only-dark){ .on-glb }
[//]: # "`/extras/external-integrations/<id>/edit/`"

> The only required portions are the Name, Remote URL, Verify SSL, and Secrets Group.

The final step before running the Job is to create a Controller that references the ExternalIntegration that you just created. You can attach a `Managed Device Group` to the Controller for all imported Devices to be placed in. If you don't create a Managed Device Group, one will be created automatically and associated to the specified Controller with the name of `<Controller name> Managed Devices`.

![Meraki Controller](../../images/meraki_controller_light.png#only-light){ .on-glb }
![Meraki Controller](../../images/meraki_controller_dark.png#only-dark){ .on-glb }
[//]: # "`/dcim/controllers/<id>/edit/`"

> You can utilize multiple Meraki Controllers with this integration as long as you specify a unique Tenant per Controller. The failure to use differing Tenants will have the Devices, Prefixes, and IPAddresses potentially removed if they are non-existent on the additional Controller. Locations should remain unaffected.

With those configured, you will then need to define a LocationType to use for the imported Networks, for example:

![Network LocationType](../../images/meraki_network_loctype_light.png#only-light){ .on-glb }
![Network LocationType](../../images/meraki_network_loctype_dark.png#only-dark){ .on-glb }
[//]: # "`/dcim/location-types/<id>/`"

With those created, you can run the Job to start the synchronization:

![Job Form](../../images/meraki_job_form_light.png#only-light){ .on-glb }
![Job Form](../../images/meraki_job_form_dark.png#only-dark){ .on-glb }
[//]: # "`/extras/jobs/<id>/run/`"

The `Dryrun` checkbox is selected by default, so the Job only reports the changes and creates no data in Nautobot; clear it to write the data. Clicking the `Debug` toggle will enable more verbose logging to inform you of what is occuring behind the scenes. The job will only sync IP Addresses/Prefixes from WAN interfaces by default. If you wish to sync LAN interfaces you'll want to select the `Sync Firewall LAN SVIs` toggle. After those toggles there are also dropdowns that allow you to specify the Meraki Controller to synchronize with and to define the LocationType to use for the imported Networks from Meraki. In addition, there are also some optional settings on the Job form:

- Should the LocationType that you specify for the imported Networks require a parent Location to be assigned, you can define this parent one of two ways:

1. The Parent Location field allows you to define a singular Location that will be assigned as the parent for all imported Network Locations.

2. The Location Mapping field allows you to define a dictionary of Location mappings. This feature is intended for specifying parent Locations for the Network Locations in Meraki. This is useful if this information is missing from Meraki but required for Nautobot or to allow you to change the information as it's imported to match information from another System of Record. The expected pattern for this field is `{"<Location Name>": {"parent": "<Parent location Name>"}}`. The parent Location must already exist in Nautobot with the parent LocationType of the Network LocationType.

These two fields can be used independently or together. When both are defined, a Network with a `parent` in the Location Mapping is assigned that parent, while every other Network, such as one newly created in the Meraki dashboard, falls back to the Parent Location. If only the Location Mapping is used, any Network missing from it is left without a parent, so a warning is logged and that Network fails to be created if its LocationType requires a parent. If a parent Location named in the Location Mapping can't be found in Nautobot, an error is logged and Networks assigned to it aren't created.

In addition, there are two methods provided to assign Roles to your imported Devices:

1. The Hostname Mapping field allows you to specify list of tuples containing a regular expression pattern to match against Device hostnames and the Role to assign if matched. Ex: [(".*FW.*", "Firewall")]

2. The DeviceType Mapping field allows you to specify a list of tuples containing a string to match against the Device model and the Role to assign when matched. The string to match can simply be the series letters, ie MX for firewalls, or explicit models like MX84. Ex: [("MS", "Switch")]

- Finally there is an option to specify a Tenant to be assigned to the imported Devices, Prefixes, and IPAddreses. This is handy for cases where you have multiple Meraki instances that are used by differing business units.

## Interface Descriptions

Imported Interfaces have their `description` field populated from the closest equivalent label in Meraki, as the Meraki Dashboard API has no dedicated interface description field:

| Nautobot Interface        | Meraki source                                             |
| ------------------------- | --------------------------------------------------------- |
| SVIs on MX/MG/Z devices   | The VLAN `name` from `getNetworkApplianceVlans`           |
| Switchports on MS devices | The port `name` from `getOrganizationSwitchPortsBySwitch` |

SVIs are only imported when the `Sync Firewall LAN SVIs` toggle is enabled. When VLANs are disabled on an MX/MG/Z device, the single LAN interface is described as `Single LAN (VLANs disabled in Meraki)`.

!!! warning
    Meraki is authoritative for the Interface `description` field. Interface types that have no corresponding label in Meraki - WAN uplinks, management interfaces, and MX LAN ports - are synchronized with an empty description, and any description entered manually in Nautobot on a Meraki-managed Interface will be overwritten on the next sync.

Running this Job will redirect you to a `Nautobot Job Result` view.

![JobResult View](../../images/meraki_jobresult_light.png#only-light){ .on-glb }
![JobResult View](../../images/meraki_jobresult_dark.png#only-dark){ .on-glb }
[//]: # "`/extras/job-results/<id>/`"

Once the Job has finished you can click on the `SSoT Sync Details` button at the top right of the Job Result page to see detailed information about the data that was synchronized from Meraki and the outcome of the sync Job.

By default, the Meraki SDK uses a page size of 1000 and retrieves only the first page when fetching devices from the configured Meraki Dashboard. You can override this behavior by using the `api_total_pages` and `api_page_size` settings in your PLUGINS_CONFIG.

The default values are:

* `api_total_pages = "all"` so that all available devices are retrieved
* `api_page_size = 1000` to align with the Meraki SDK default page size

You can customize these settings in your PLUGINS_CONFIG as shown below:

```python
PLUGINS_CONFIG = {
    "nautobot_ssot": {
        "api_total_pages": int(os.getenv("API_TOTAL_PAGES", 1)),
        "api_page_size": int(os.getenv("API_PAGE_SIZE", 500)),
    }
}
```