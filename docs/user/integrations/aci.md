# Cisco ACI SSoT Integration

The Cisco ACI SSoT integration is built as part of the [Nautobot Single Source of Truth (SSoT)](https://github.com/nautobot/nautobot-app-ssot) app. The SSoT app enables Nautobot to be the aggregation point for data coming from multiple systems of record (SoR).

To accomplish the synchronization of data, the SSoT ACI integrations communicates with the Cisco ACI controller, the Application Policy Infrastructure Controller (APIC). The APIC provides a central point of administration for the ACI fabric via a web dashboard or REST API.

The SSoT ACI integration eliminates the need for manually adding objects to Nautobot that have been automatically discovered by the Cisco APIC controller. This includes information such as device model/serial numbers, node management IP addressing, and more.

In addition, any changes to the ACI fabric are reflected in Nautobot when the synchronization process is executed.

Examples of ACI changes synchronized into Nautobot:

- New devices that were registered to the fabric are added to Nautobot.
- Devices decommissioned from the fabric, are removed from Nautobot.
- Management IP addresses of devices added to the ACI fabric are created in Nautobot.
- Subnets and gateway addresses of bridge domains created in ACI are added to Nautobot as prefixes and IP addresses.
- Prefixes and IP addresses associated with removed ACI bridge domains are deleted from Nautobot.
- ACI interface description additions and updates are carried over to interface descriptions in Nautobot.

The below list shows object types that are currently synchronized and how they map between systems.

| **ACI** | **Nautobot** |
| ------- | ------------ |
| Tenant | Tenant |
| Node (Leaf/Spine/Controller) | Device |
| Model | Device Type |
| Management IP address (Leaf/Spine/Controller) | IP Address |
| Bridge Domain Subnet | Prefix, IP Address |
| Interfaces | Interface |
| VRFs | VRFs |

## Usage

You use the Nautobot app by navigating to **Apps > Single Source of Truth > Dashboard** in Nautobot.  Then click on **Cisco ACI Data Source**.

![Nautobot SSoT Dashboard](../../images/aci-nautobot-ssot-dashboard_light.png#only-light){ .on-glb }
![Nautobot SSoT Dashboard](../../images/aci-nautobot-ssot-dashboard_dark.png#only-dark){ .on-glb }
[//]: # "`/plugins/ssot/`"
 
From the **Cisco ACI Data Source** page you can click **Sync Now** to begin a synchronization job and view the history of synchronization jobs.

![SSoT ACI Dashboard](../../images/aci-dashboard_light.png#only-light){ .on-glb }
![SSoT ACI Dashboard](../../images/aci-dashboard_dark.png#only-dark){ .on-glb }
[//]: # "`/plugins/ssot/data-sources/nautobot_ssot.integrations.aci.jobs.AciDataSource/`"

After clicking **Sync Now**, select the **ACI APIC** Controller and whether you would like to do a dry-run. **Dryrun** is selected by default. With a dry-run, you can see what information will be brought from ACI into Nautobot without actually performing the synchronization. The job can only be run immediately: as the form's **Job Schedule Type** section explains, Nautobot does not schedule jobs that may have sensitive input variables.

![SSoT ACI Job Options](../../images/aci-job-options_light.png#only-light){ .on-glb }
![SSoT ACI Job Options](../../images/aci-job-options_dark.png#only-dark){ .on-glb }
[//]: # "`/extras/jobs/<id>/run/`"

Once you click **Run Job Now**, you will see the logs as the job progresses. When synchronization completes, you can click the **SSoT Sync Details** button and open its **Diff** tab to view the changes, or proposed changes, to Nautobot records.   

![SSoT ACI Job Post-Run](../../images/aci-job-post-run_light.png#only-light){ .on-glb }
![SSoT ACI Job Post-Run](../../images/aci-job-post-run_dark.png#only-dark){ .on-glb }
[//]: # "`/extras/job-results/<id>/ (--top-selector and --bottom-selector Logs card)`"

![SSoT ACI Job Sync Details](../../images/aci-job-sync-details_light.png#only-light){ .on-glb }
![SSoT ACI Job Sync Details](../../images/aci-job-sync-details_dark.png#only-dark){ .on-glb }
[//]: # "`/plugins/ssot/history/<id>/diff/`"

## Screenshots

![ACI Job Landing Page](../../images/aci-job-landing-page_light.png#only-light){ .on-glb }
![ACI Job Landing Page](../../images/aci-job-landing-page_dark.png#only-dark){ .on-glb }
[//]: # "`/plugins/ssot/data-sources/nautobot_ssot.integrations.aci.jobs.AciDataSource/`"

![ACI Job Options Page](../../images/aci-job-options-page_light.png#only-light){ .on-glb }
![ACI Job Options Page](../../images/aci-job-options-page_dark.png#only-dark){ .on-glb }
[//]: # "`/extras/jobs/<id>/run/`"

![ACI Job Post-Run Page](../../images/aci-job-post-run-page_light.png#only-light){ .on-glb }
![ACI Job Post-Run Page](../../images/aci-job-post-run-page_dark.png#only-dark){ .on-glb }
[//]: # "`/extras/job-results/<id>/`"

![ACI Synchronization Details](../../images/aci-synchronization-details_light.png#only-light){ .on-glb }
![ACI Synchronization Details](../../images/aci-synchronization-details_dark.png#only-dark){ .on-glb }
[//]: # "`/plugins/ssot/history/<id>/`"

![Imported Device with ACI Attributes](../../images/aci-imported-device-with-aci-attributes_light.png#only-light){ .on-glb }
![Imported Device with ACI Attributes](../../images/aci-imported-device-with-aci-attributes_dark.png#only-dark){ .on-glb }
[//]: # "`/dcim/devices/<id>/ (--top-selector Management card, --bottom-selector Tags card)`"

![Imported IPs with ACI Attributes](../../images/aci-imported-ips-with-aci-attributes_light.png#only-light){ .on-glb }
![Imported IPs with ACI Attributes](../../images/aci-imported-ips-with-aci-attributes_dark.png#only-dark){ .on-glb }
[//]: # "`/ipam/ip-addresses/`"

![Imported Prefixes with ACI Attributes](../../images/aci-imported-prefixes-with-aci-attributes_light.png#only-light){ .on-glb }
![Imported Prefixes with ACI Attributes](../../images/aci-imported-prefixes-with-aci-attributes_dark.png#only-dark){ .on-glb }
[//]: # "`/ipam/prefixes/<id>/`"
