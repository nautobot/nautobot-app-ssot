# Cisco ACI Integration Setup

This guide will walk you through steps to set up Cisco ACI integration with the `nautobot_ssot` app.

## Prerequisites

Before configuring the integration, please ensure, that `nautobot-ssot` app was [installed with the ACI integration extra dependencies](../install.md#install-guide).

```shell
pip install nautobot-ssot[aci]
```

## Configuration

!!! note
    Legacy configuration settings defined in `nautobot_config.py` for `aci_apics` is now deprecated. All information related to communicating to an APIC has been updated to use the Controller and its related ExternalIntegration objects.

Integration behavior can be controlled with the following settings:

| Setting Name<br>(* required) | Type | Description |
|---|:---:|---|
| aci_tag* | _String_ | Tag which is created and applied to all <br>synchronized objects. |
| aci_tag_color* | _String_ | Hex color code used for the tag. |
| aci_tag_up* | _String_ | Tag indicating the state applied to synchronized <br>interfaces. |
| aci_tag_up_color* | _String_ | Tag color applied to the "UP" tag on interface <br>status. |
| aci_tag_down* | _String_ | Tag indicating the state applied to synchronized <br>interfaces. |
| aci_tag_down_color* | _String_ | Tag color applied to the "DOWN" tag on interface <br>status. |
| aci_manufacturer_name* | _String_ | Manufacturer name. Specifically existing, or a new <br>one with this name will be created. |
| aci_ignore_tenants* | _List[String]_ | List of ACI Tenants that should not be synchronized<br>from APIC. |
| aci_comments* | _String_ | Comment added to synchronized objects. |
| aci_site_tag_prefix | _String_ | Prefix added to the name of the site Tag. Defaults to <br>no prefix. See [Site Tag](#site-tag). |

Below is an example snippet from `nautobot_config.py` that demonstrates how to enable and configure Cisco ACI integration:

```python
PLUGINS_CONFIG = {
    "nautobot_ssot": {
        "enable_aci": True,
        # Tag which will be created and applied to all synchronized objects.
        "aci_tag": "ACI",
        "aci_tag_color": "0047AB",
        # Tags indicating state applied to synchronized interfaces.
        "aci_tag_up": "UP",
        "aci_tag_up_color": "008000",
        "aci_tag_down": "DOWN",
        "aci_tag_down_color": "FF3333",
        # Manufacturer name. Specify existing, or a new one with this name will be created.
        "aci_manufacturer_name": "Cisco",
        # Exclude any tenants you would not like to bring over from ACI.
        "aci_ignore_tenants": ["common", "mgmt", "infra"],
        # The below value will appear in the Comments field on objects created in Nautobot
        "aci_comments": "Created by ACI SSoT Integration",
        # Optional prefix for the site Tag. "ACI-" gives a Tag named "ACI-Site1".
        "aci_site_tag_prefix": "ACI-",
    }
}
```

### Site Tag

The sync tags the Tenants, VRFs, Devices, Interfaces, Prefixes and IP Addresses it creates with a Tag named after the Location the job runs against, called the site Tag. The sync uses this Tag to find the objects it manages, so it can update or delete any of these objects that carries the Tag, even if the sync did not create it.

If you already use the Location name as a Tag for your own objects, set `aci_site_tag_prefix` so the sync uses a separate Tag. For example, with `"aci_site_tag_prefix": "ACI-"` and a Location named `Site1`, the sync uses the Tag `ACI-Site1`. When the setting is empty or not set, the Tag name is the Location name.

!!! warning
    Objects already synced keep the Tag they were created with. After you set or change `aci_site_tag_prefix`, the next sync only looks for objects with the new Tag name, so it does not find the existing ones. It does not update or delete them, and it tries to create them again, which fails with errors for objects that already exist. Before the next sync, rename the existing site Tag in Nautobot to the new name, for example `Site1` to `ACI-Site1`. If your own objects also use the old Tag, create the new Tag instead. Add it to the synced objects that carry the old Tag: the Tenants, VRFs, Devices, Prefixes and IP Addresses that also carry the `aci_tag` Tag, and the Interfaces of those Devices. Then remove the old Tag from them.

### Per-APIC settings

All APIC specific settings have been updated to use the Controller and related ExternalIntegration objects. The ExternalIntegration object that is assigned to the Controller will define the APIC base URL, user credentials, and SSL verification. It will also have a `tenant_prefix` key in the `extra_config` section of the ExternalIntegration to define the Tenant prefix.

The `aci_apics` setting from the `nautobot_config.py` file is no longer used. Any configuration found for the APICs that were defined in `aci_apics` will need to be manually input into the Nautobot UI to create the required ExternalIntegration and Controller objects.

### Connecting to an APIC

Each APIC cluster is described by a Nautobot [Controller](https://docs.nautobot.com/projects/core/en/stable/development/core/controllers/), which points at an [External Integration](https://docs.nautobot.com/projects/core/en/stable/user-guide/platform-functionality/externalintegration/) holding the connection details. Create the objects below in this order.

1. Create two [Secrets](https://docs.nautobot.com/projects/core/en/stable/user-guide/platform-functionality/secret/), one for the APIC username and one for the password, using any secrets provider you have installed.
2. Create a Secrets Group and add both Secrets to it:

    | Access Type | Secret Type | Secret              |
    | ----------- | ----------- | ------------------- |
    | HTTP(S)     | Username    | The username Secret |
    | HTTP(S)     | Password    | The password Secret |

3. Create an External Integration:

    | Field         | Value                                                                                                      |
    | ------------- | ---------------------------------------------------------------------------------------------------------- |
    | Remote URL    | Base URL of the APIC, for example `https://apic1.example.com`.                                             |
    | Verify SSL    | Whether to verify the APIC's certificate.                                                                  |
    | Secrets Group | The Secrets Group from step 2.                                                                             |
    | Extra Config  | `{"tenant_prefix": "DC1"}`. The prefix is added to the names of Tenants imported from this APIC. If it is left out, `ACI` is used. |

4. Create a Controller with a name, a Status, the Location where the fabric lives, and the External Integration from step 3. The Location is used for imported Devices when the job is run without a Location.

When the job runs, it finds or creates a Controller Managed Device Group named "<Controller name\> Managed Devices" for the Controller.

To run a sync, open the **Cisco ACI Data Source** job, select the Controller as the **ACI APIC**, and optionally select a **Device(s) Location** to place the imported Devices somewhere other than the Controller's Location.

## Nautobot Objects Affected by Settings

The Job form has been updated to allow specifying a Location for the imported objects. If that is left unspecified then the Location associated to the specified Controller will be used.

Tenants imported from ACI will be prefixed with the unique name specified by the corresponding `tenant_prefix` key in the Controller's associated ExternalIntegration `extra_config`. This uniquely identifies tenants which might have the same name, but belong to two different APIC clusters.

## Configuring Device Templates

To create a new Nautobot Device Type mapping to a specific ACI leaf or spine switch model you need to provide YAML file describing that model.  This model definition includes interface template with the ports and transceiver types (ex. 10GE SFP+) specification.

The YAML files need to be placed in the `nautobot_ssot/integrations/aci/diffsync/device-types` directory. Their names need to match the model name as it appears in the ACI Fabric Membership area of the APIC dashboard.

For example, given a Model name of `N9K-C9396PX` as shown below, the YAML file should be named `N9K-C9396PX.yaml`.

![APIC Fabric Dashboard](../../images/aci-apic-fabric-dashboard.png)

There are example YAML files for a few common switch models in `nautobot_ssot/integrations/aci/diffsync/device-types`, and additional ones can be downloaded [here](https://github.com/netbox-community/devicetype-library/tree/master/device-types/Cisco).

## Upgrading from `nautobot-plugin-ssot-aci` App

!!! warning
    When upgrading from `nautobot-plugin-ssot-aci` app, it's necessary to [avoid conflicts](../upgrade.md#potential-apps-conflicts).

- Uninstall the old app:

    ```shell
    pip uninstall nautobot-plugin-ssot-aci
    ```

- Upgrade the app with required extras:

    ```shell
    pip install --upgrade nautobot-ssot[aci]
    ```

- Fix `nautobot_config.py` by removing `nautobot_ssot_aci` from `PLUGINS` and merging app configuration into `nautobot_ssot`:

    ```python
    PLUGINS = [
        "nautobot_ssot",
        # "nautobot_ssot_aci"  # REMOVE THIS LINE
    ]

    PLUGINS_CONFIG = {
        # "nautobot_ssot_aci": {  REMOVE THIS APP CONFIGURATION
        #     MOVE CONFIGURATION TO `nautobot_ssot` SECTION
        #     "tag": "ACI",
        #     ...
        # }
        "nautobot_ssot": {
            # Enable Cisco ACI integration
            "enable_aci": True,
            # Following lines are moved from `nautobot_ssot_aci` and prefixed with `aci_`
            "aci_tag": "ACI",
            ...
        }
    }
    ```

!!! note
    Configuration keys are prefixed with `aci_`.

!!! note
    Other environment variables for this integration are prefixed with `NAUTOBOT_SSOT_ACI_`.
