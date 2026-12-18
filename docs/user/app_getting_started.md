# Getting Started with the App

This document provides a step-by-step tutorial on how to get the App going and how to use it.

## Install the App

To install the App, please follow the instructions detailed in the [Installation Guide](../admin/install.md).

## First steps with the App

By default this Nautobot app provides an example Data Source Job and example Data Target Job. You can run this example job to get a feel for the capabilities of the Nautobot app.

---
![Example Jobs](../images/example_jobs_light.png#only-light){ .on-glb }
![Example Jobs](../images/example_jobs_dark.png#only-dark){ .on-glb }
[//]: # "`/plugins/ssot/`"


However, to get the most out of this Nautobot app you will want to find other existing Jobs and/or [create your own Jobs](../dev/jobs.md). Such Jobs can be installed like any other Nautobot Job:

* by [packaging into a Nautobot Nautobot app](https://nautobot.readthedocs.io/en/stable/plugins/development/#including-jobs) which can then be installed into Nautobot's virtual environment
* by [inclusion in a Git repository](https://nautobot.readthedocs.io/en/stable/models/extras/gitrepository/#jobs) which can be configured in Nautobot and refreshed on demand
* by [manual installation of individual Job source files](https://nautobot.readthedocs.io/en/stable/additional-features/jobs/#writing-jobs) to Nautobot's `JOBS_ROOT` directory


Example screenshots of possible Data Sources and Data Targets are shown below.

---

![Example data source - Arista CloudVision](../images/example_cloudvision_light.png#only-light){ .on-glb }
![Example data source - Arista CloudVision](../images/example_cloudvision_dark.png#only-dark){ .on-glb }
[//]: # "`/plugins/ssot/data-sources/nautobot_ssot.integrations.aristacv.jobs.CloudVisionDataSource/`"

---

![Example data target - ServiceNow](../images/example_servicenow_light.png#only-light){ .on-glb }
![Example data target - ServiceNow](../images/example_servicenow_dark.png#only-dark){ .on-glb }
[//]: # "`/plugins/ssot/data-targets/nautobot_ssot.integrations.servicenow.jobs.ServiceNowDataTarget/`"

Once you have other, more useful Jobs installed, these example Jobs can be disabled and removed from the UI by configuring `"hide_example_jobs"` to `True` in your `nautobot_config.py`:

```python
PLUGINS_CONFIG = {
    "nautobot_ssot": {
        "hide_example_jobs": True,
    }
}
```

### Custom branding

If your Nautobot uses [custom branding](https://docs.nautobot.com/projects/core/en/stable/user-guide/administration/configuration/settings/#branding_title), the App shows Nautobot under the name `BRANDING_TITLE` sets, and with the logo `BRANDING_FILEPATHS` sets for `logo`. This covers the source or target of every Data Source and Data Target Job, on the job's page and in the Sync history.

Syncs run before the branding was set still show the name `Nautobot`. Job names, such as `IPFabric ⟹ Nautobot`, are not changed.

## What are the next steps?

You can check out the [Use Cases](app_use_cases.md) section for more examples.
