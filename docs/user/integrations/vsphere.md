# vSphere SSoT Integration

SSoT vSphere Integration allows for synchronizing of Cluster Groups, Clusters, Virtual Machines, Virtual Machine Interfaces and IP Addresses between [VM vSphere](https://www.vmware.com/products/cloud-infrastructure/vsphere) and [Nautobot](https://github.com/nautobot/nautobot)

| vSphere         | Nautobot        |
| :-------------- | :-------------- |
| Data Center     | ClusterGroup    |
| Cluster         | Cluster         |
| Virtual Machine | Virtual Machine |
| VM Interface    | VMInterface     |
| IP Addresses    | IP Addresses    |

## Usage

Once the integration is installed and configured, the vSphere sync will show up under the Data Source section of the Nautobot SSoT dashboard view. 

![Dashboard View](../../images/vsphere_dashboard_light.png#only-light){ .on-glb }
![Dashboard View](../../images/vsphere_dashboard_dark.png#only-dark){ .on-glb }
[//]: # "`/plugins/ssot/`"

From the dashboard, you can view more detail about the vSphere sync by clicking the `VMWare vSphere ⟹ Nautobot` link. This view shows the mapping of vSphere objects to Nautobot objects so you know exactly what will get created in Nautobot when this sync is ran. It will also show you a table view of all the times this sync has been ran.

![Detail View](../../images/vsphere_detail_light.png#only-light){ .on-glb }
![Detail View](../../images/vsphere_detail_dark.png#only-dark){ .on-glb }
[//]: # "`/plugins/ssot/data-sources/nautobot_ssot.integrations.vsphere.jobs.VsphereDataSource/`"

From the vSphere sync detail page, you can click the `Sync Now` button which will forward you to the sync job form. The job has fields that you can change to change the behavior of the job.

- `Dryrun` - When this is checked, the sync will run as normal and provide the diff between Nautobot and vSphere. However, it won't make any changes to Nautobot's database.
- `Memory Profiling` - Checking this will provide information about how much memory Nautobot is using during the sync.
- `Debug` - When this is checked, you will be provided with more verbose log messages in the job output.
- `Config` - The appropriate config instance created for the vSphere sync. Instructions for creating a config instance can be found [here](../../admin/integrations/vsphere_setup.md#prerequisites)
- `Cluster Filters` - This allows you to choose to sync only specific clusters when running the job. All child objects are loaded under each cluster, such as virtual machines, VM interfaces, and IP addresses.
- `Include Virtual Machines` - A regular expression. Only Virtual Machines whose name matches it are synced. It can match anywhere in the name, so use `^` and `$` to match the whole name.
- `Namespace` - The Namespace Prefixes and IP Addresses are synced into. Global when none is chosen. See [Namespace and Tenant](#namespace-and-tenant).
- `Tenant` - The Tenant assigned to the Prefixes and IP Addresses the sync writes. See [Namespace and Tenant](#namespace-and-tenant).
- `Exclude Virtual Machines` - A regular expression. Virtual Machines whose name matches it are not synced, even if they match `Include Virtual Machines`. For example, `^vCLS-` skips the vSphere Cluster Services VMs.
- `Job queue` - If you are running multiple queues in your environment, you can choose which queue to assign this sync job to.

![Job View](../../images/vsphere_job_light.png#only-light){ .on-glb }
![Job View](../../images/vsphere_job_dark.png#only-dark){ .on-glb }
[//]: # "`/extras/jobs/<id>/run/`"

Both name filters are applied to the Virtual Machines loaded from vSphere and to the ones loaded from Nautobot. A Virtual Machine that is filtered out is left as it is in Nautobot. It is not updated, and it is not deleted because it is missing from the sync. Its interfaces are left alone as well. IP Addresses are not deleted by this integration, so the filter doesn't change how they are handled.

### Namespace and Tenant

By default, Prefixes and IP Addresses are synced into the Global Namespace. Choose a `Namespace` to sync them into another one instead, for example when clusters use private subnets that overlap with other networks in Nautobot. Run the job once per Namespace, using `Cluster Filters` to pick the clusters that belong in each.

The sync only reads and writes Prefixes and IP Addresses in the chosen Namespace. Matching records in other Namespaces, including Global, are left alone, and each Virtual Machine's primary IP is set to its address in the chosen Namespace.

When a `Tenant` is chosen, it is assigned to every Prefix and IP Address the sync creates or updates. When none is chosen, their Tenant is left as Nautobot has it, so a Tenant set by hand is kept. Virtual Machines are not given the Tenant.

Running the job will redirect you to the `Nautobot Job Result` view where you'll get real time logs while the job runs.

![Job Result](../../images/vsphere_jobresult_light.png#only-light){ .on-glb }
![Job Result](../../images/vsphere_jobresult_dark.png#only-dark){ .on-glb }
[//]: # "`/extras/job-results/<id>/`"

Once the job has finished, you can click on the SSoT Sync Details button on the top right of the Job Result page to see detailed information about the data that was synced from vSphere and the outcome of the sync job.

