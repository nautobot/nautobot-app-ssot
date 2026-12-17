# vSphere Integration Setup

This guide will walk you through the steps to set up vSphere integration with the `nautobot_ssot` app.

## Prerequisites

The vSphere integration requires no additional dependencies. To get started, simply install `nautobot-ssot` as usual:

```shell
pip install nautobot-ssot
```

Next, enable the integration by adding the key `enable_vsphere` with the value `True` to the `nautobot_ssot` section of your `nautobot_config.py`:

```python
PLUGINS_CONFIG = {
    "nautobot_ssot": {
        "enable_vsphere": True,
    }
}
```

## Configuration

Configuration for the vSphere integration is defined in the instance of the `SSOTvSphereConfig` model. Multiple configuration instances are supported. Synchronization jobs take the `Config` parameter which specifies the configuration instance to use. 

To access integration configuration navigate to `Apps -> Installed Apps` and click on the cog icon in the `Single Source of Truth` entry. Then, in the table `SSOT Integration Configs` click on the `vSphere Configuration Instance` link. This will take you to the view where you can view/modify existing config insances or create new ones.

Configuration instances contain the below settings:

| Setting                       | Default                                                                        | Description                                                                                                   |
| :---------------------------- | :----------------------------------------------------------------------------- | :------------------------------------------------------------------------------------------------------------ |
| Name                          | N/A                                                                            | Unique name of the configuration instance.                                                                    |
| Description                   | N/A                                                                            | Description of the configuration instance.                                                                    |
| vSphere Instance Config       | N/A                                                                            | External Integration object describing remote vSphere instance.                                               |
| Enable for Sync Job           | False                                                                          | Allows this config to be used in the sync jobs.                                                               |
| Ignore Link Local             | True                                                                           | Ignore link local addresses when sycning from vSphere                                                         |
| Primary IP Sort Logic         | Lowest                                                                         | The logic used to assign the Primary IP to a Virtual Machine                                                  |
| Use Clusters                  | True                                                                           | Sync Cluster and ClusterGroups from vSphere. If set to False, a default Cluster and Clust Group will be used. |
| Sync to Nautobot              | True                                                                           | Allows this config to be used in the job syncing from vSphere to Nautobot                                     |
| Sync Tagged Only              | True                                                                           | Only take into consideration tagged VMs (on the Nautobot side) when performing the sync.                      |
| Sync vSphere VM Tags          | True                                                                           | Sync tags from vSphere that are assigned to Virtual Machines.
| Sync Guest OS                 | False                                                                          | Set each Virtual Machine's Platform to its guest OS. See [Syncing the Guest OS](#syncing-the-guest-os).        |
| Virtual Machine Status Map    | `{"POWERED_OFF": "Offline", "POWERED_ON": "Active", "SUSPENDED": "Suspended"}` | Maps vSphere Virtual Machine status to Nautobot status.                                                       |
| Virtual Machine IP Status Map | `{"PREFERRED": "Active", "UNKNOWN": "Reserved"}`                               | Maps vSphere IP status to Nautobot status                                                                     |
| Virtual Machine Interface Map | `{"CONNECTED": true, "NOT_CONNECTED": false}`                                  | Maps vSphere interface state to boolean values.                                                               |
| Default Cluster Group Name    | vSphere Default Cluster Group                                                  | Denotes the default Cluster Group name used in the sync if `Use Clusters` is set to False.                    |
| Default Cluster Name          | vSphere Default Cluster                                                        | Denotes the default Cluster name used in the sync if `Use Clusters` is set to Fals.e.                         |
| Default Cluster Type          | VMWare vSphere                                                                 | Denotes the default Cluster Type to set in the sync.                                                          |

Each vSphere configuration must be linked to an [External integration](https://docs.nautobot.com/projects/core/en/stable/user-guide/platform-functionality/externalintegration/?h=external+int) describing the vSphere instance. The following External Integration fields must be defined for integration to work correctly:

| Setting       | Description                                                                      |
| :------------ | :------------------------------------------------------------------------------- |
| Remote URL    | URL of the remote vSphere instance to sync with.                                 |
| Verify SSL    | Toggle SSL verification when sycning data with vSphere                           |
| Secrets Group | Secrets Group defining credentials used when connecting to the vSphere instance. |
| Timeout       | How long HTTP requests to vSphere should wait for a response before failing.     |

The Secrets Group linked to the vSphere External Integration must contain password and username secrets defined as per the below:

| Access Type | Secret Type |
| :---------- | :---------- |
| REST        | Password    |
| REST        | Username    |


### Configuring Virtual Machine Status Map

Virtual Machine Status Map is a mandatory setting used to map the status of a machine in vSphere to a Status in Nautobot.

```json
{
    "POWERED_OFF": "Offline",
    "POWERED_ON": "Active",
    "SUSPENDED": "Suspended"
}
```

The default value says that the status of `POWERED_OFF` translates to the `Offline` status in Nautobot, `POWERED_ON` to the `Active` status in Nautobot and `SUSPENDED` to the `Suspended` status in Nautobot.

> Note: Installation of the vSphere integration will ensure that the above 3 Statuses exist. If you change this setting, you will have to ensure that the Nautobot Status you are mapping to has already been created. It is highly recommended to leave the default settings here.

### Configuring Virtual Machine IP Status Map

Virtual Machine IP Status Map is a mandatory setting used to map the status of and IP address in vSphere to a Status in Nautobot.

```json
{
    "PREFERRED": "Active",
    "UNKNOWN": "Reserved"
}
```

The default maps the `PREFERRED` and `UNKNOWN` states from vSphere to the `Active` and `Reserved`, respectively. 

> Note: Installation of the vSphere integration will ensure that the above 2 Statuses exist. If you change this setting, you will have to ensure that the Nautobot Status you are mapping to has already been created. It is highly recommended to leave the default settings here.

### Configuring Virtual Machine Interface Status Map

Virtual Machine Interface Status Map is a mandatory setting used to map the status of an Interface in vSphere to a Status in Nautobot.

```json
{
    "CONNECTED": true,
    "NOT_CONNECTED": false
}
```
> Note: Installation of the vSphere integration will ensure that the above 2 Statuses exist. If you change this setting, you will have to ensure that the Nautobot Status you are mapping to has already been created. It is highly recommended to leave the default settings here.

## Syncing vSphere Tags

The tag structure in vSphere differs from that in Nautobot. In vSphere, each tag is defined by both its **category** and **name**, and the user interface displays them together. For example, if you have a category called Operating System with tags Windows and Linux, the tags assigned to virtual machines (VMs) appear as combinations of both—showing the tag name alongside its category.

To maintain parity between the two systems, this SSoT sync creates Nautobot tags using the following format: `{tag_name}__{tag_category}`. Using the example above, the resultings tags in Nautobot would be: `Linux__Operating_System` and `Windows__Operating_System`

> Note: In the event there are spaces in either the tag name or tag category, those spaces are replaced with underscores.

### Tag Deletion

The vSphere sync never deletes Nautobot tags. Tags that exist in Nautobot but not in vSphere, including tags created by other integrations or by users, are left in place. When **Sync vSphere VM Tags** is disabled, only the `SSoT Synced from vSphere` tag is considered during the sync.

A tag that was created from vSphere and later removed from vSphere is also left in Nautobot. Delete these tags manually if they are no longer needed.

### Virtual Machine Tags

When the sync assigns a tag to a Virtual Machine, it marks that tag with the `Managed by vSphere SSoT` metadata. On later syncs, only marked tags are removed from a Virtual Machine when vSphere no longer reports them. Tags added to a Virtual Machine in Nautobot by users or other apps are kept.

The marker belongs to the tag, not to a single Virtual Machine. If a tag that vSphere assigns to some Virtual Machines is also added by hand to another Virtual Machine, the sync removes it from that Virtual Machine.

After upgrading, the first sync updates each tagged Virtual Machine once so that its vSphere tags get marked. Tags that were removed in vSphere before the upgrade are not marked, so they stay on the Virtual Machine until removed by hand.

## Syncing the Guest OS

With **Sync Guest OS** enabled, each Virtual Machine's Platform is set to the guest OS vSphere reports for it:

- For a powered-on VM, the name VMware Tools reports, such as `Ubuntu Linux (64-bit)`.
- When VMware Tools isn't running or reports no name, including for every powered-off VM, the guest OS the VM is configured with, such as `UBUNTU_64`.

A Platform that doesn't exist yet is created with that name. The two names for the same OS differ, so a VM's Platform changes between them when VMware Tools starts or stops, or when the VM is powered on or off.

Checking VMware Tools costs one extra vSphere API call for each powered-on VM.

The setting is off by default. While it's off, the sync leaves each Virtual Machine's Platform as Nautobot has it, so Platforms set by hand are kept.

## Custom Fields, Statuses and Tags

The vSphere Integration requires the following Nautobot Custom Fields and Tags to function correctly. These are created automatically when Nautobot is started and care should be taken to ensure these are not deleted. 

### Custom Fields

`Last Synced From vSphere` - Records the last date an object was synced from vSphere.

### Statuses

`Suspended` - Created to align with the default `SUSPENDED` value in the Virtual Machine Status Map.

### Tags

`SSoT Synced from vSphere` - Tag to assign to objects if that Object was synced from vSphere at some point.