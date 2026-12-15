# Developing Data Source and Data Target Jobs

A goal of this Nautobot app is to make it relatively quick and straightforward to develop and integrate your own system-specific Data Sources and Data Targets into Nautobot with a common UI and user experience.

Familiarity with [DiffSync](https://diffsync.readthedocs.io/en/latest/) and with developing [Nautobot Jobs](https://nautobot.readthedocs.io/en/latest/additional-features/jobs/) is recommended.

## Quickstart Example

The following code presents a minimum viable example for syncing VLANs from a remote system into Nautobot. You will have to adapt the following things to make this work for your use case:

- Swap out any mention of a "remote system" for your actual remote system, such as your IPAM tool
- Implement any models that you need, unless you are actually only interested in VLAN data
- Your `load` function in the remote adapter will probably be a little harder to implement, check the example integrations in this repository (under `nautobot_ssot/integrations`)

It contains 3 steps:

- Data modeling
- Adapters
    - Nautobot
    - Remote
- Nautobot Job

```python
# example_ssot_app/jobs.py
from typing import Optional

from diffsync import Adapter
from nautobot.ipam.models import VLAN
from nautobot.extras.jobs import Job
from nautobot_ssot.contrib import NautobotModel, NautobotAdapter
from nautobot_ssot.jobs import DataSource
from remote_system import APIClient  # This is only an example


# Step 1 - data modeling
class VLANModel(NautobotModel):
    """DiffSync model for VLANs."""
    _model = VLAN
    _modelname = "vlan"
    _identifiers = ("vid", "group__name")
    _attributes = ("description",)

    vid: int
    group__name: Optional[str] = None
    description: Optional[str] = None

# Step 2.1 - the Nautobot adapter
class MySSoTNautobotAdapter(NautobotAdapter):
    """DiffSync adapter for Nautobot."""
    vlan = VLANModel
    top_level = ("vlan",)

# Step 2.2 - the remote adapter
class MySSoTRemoteAdapter(Adapter):
    """DiffSync adapter for remote system."""
    vlan = VLANModel
    top_level = ("vlan",)

    def __init__(self, *args, api_client, job=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.api_client = api_client
        self.job = job

    def load(self):
        for vlan in self.api_client.get_vlans():
            loaded_vlan = self.vlan(vid=vlan["vlan_id"], group__name=vlan["grouping"], description=vlan["description"])
            self.add(loaded_vlan)

# Step 3 - the job
class ExampleDataSource(DataSource, Job):
    """SSoT Job class."""
    class Meta:
        name = "Example Data Source"

    def load_source_adapter(self):
        self.source_adapter = MySSoTRemoteAdapter(api_client=APIClient(), job=self)
        self.source_adapter.load()

    def load_target_adapter(self):
        self.target_adapter = MySSoTNautobotAdapter(job=self)
        self.target_adapter.load()

jobs = [ExampleDataSource]
```

!!! note
    This example is able to be so brief because usage of the `NautobotModel` class provides `create`, `update` and `delete` out of the box for the `VLANModel`. If you want to sync data _from_ Nautobot to another remote system, you will need to implement those yourself using whatever client or SDK provides the ability to write to that system. For examples, check out the existing integrations under `nautobot_ssot/integrations`

The following sections describe the individual steps in more detail.

### Step 1 - Defining the Models

The models use DiffSync, which in turn uses [Pydantic](https://docs.pydantic.dev/latest/) for its data modeling. Nautobot SSoT comes with a set of classes in `nautobot_ssot.contrib` that implement a lot of functionality for you automatically, provided you adhere to a set of rules.

The first rule is to define your models tightly after the Nautobot models themselves. Example:

```python
from nautobot.tenancy.models import Tenant
from nautobot_ssot.contrib import NautobotModel

class DiffSyncTenant(NautobotModel):
    """An example model of a tenant."""
    _model = Tenant
    _modelname = "tenant"
    _identifiers = ("name",)
    _attributes = ("description",)

    name: str
    description: str
```

As you can see when looking at the [source code](https://github.com/nautobot/nautobot/blob/develop/nautobot/tenancy/models.py#L81) of the `nautobot.tenancy.models.Tenant` model, the fields on this model (`name` and `description`) match the names of the fields on the Nautobot model exactly. This enables the base class `NautobotModel` to dynamically load, create, update and delete your tenants without you needing to implement this functionality yourself.

The above example shows the simplest field type (an attribute on the model), however, to build a production implementation you will need to understand how to identify different variants of fields by following the [modeling docs](../user/modeling.md).

!!! warning
    Currently, only normal fields, forwards foreign key fields and custom fields may be used in identifiers. Anything else is unsupported and will likely fail in unintuitive ways.

### Step 2.1 - Creating the Nautobot Adapter

Having created all your models, creating the Nautobot side adapter is very straight-forward:

```python
from nautobot_ssot.contrib import NautobotAdapter

from your_ssot_app.models import DiffSyncDevice, DiffSyncPrefix, DiffSyncIPAddress


class YourSSoTNautobotAdapter(NautobotAdapter):
    top_level = ("device", "prefix")

    device = DiffSyncDevice
    prefix = DiffSyncPrefix
    ip_address = DiffSyncIPAddress  # Not in the `top_level` tuple, since it's a child of the prefix model
```

The `load` function is already implemented on this adapter and will automatically and recursively traverse any children relationships for you, provided the models are [defined correctly](../user/modeling.md).

Developers are able to override the default loading of basic parameters to control how that parameter is loaded from Nautobot.

This only works with basic parameters belonging to the model and does not override more complex parameters (foreign keys, custom fields, custom relationships, etc.).

To override a parameter, simply add a method with the name `load_param_{param_key}` to your adapter class inheriting from `NautobotAdapter`:

```python
from nautobot_ssot.contrib import NautobotAdapter

class YourSSoTNautobotAdapter(NautobotAdapter):
    ...
    def load_param_time_zone(self, parameter_name, database_object):
        """Custom loader for `time_zone` parameter."""
        return str(getattr(database_object, parameter_name))
```

### Step 2.2 - Creating the Remote Adapter

Regardless of which direction you are synchronizing data in, you need to write the `load` method for the remote adapter yourself. You can find many examples of how this can be done in the `nautobot_ssot.integrations` module, which contains pre-existing integrations with remote systems.

!!! note
    As the features in `nautobot_ssot.contrib` are still very new, most existing integrations do not use them. The example job in `nautobot_ssot/jobs/examples.py` can serve as a fully working example.

### Step 3 - The Job

Develop a Job class, derived from either the `nautobot_ssot.jobs.base.DataSource` or `nautobot_ssot.jobs.base.DataTarget` classes provided by this Nautobot app, and implement the methods to populate the `self.source_adapter` and `self.target_adapter` attributes that are used by the built-in implementation of `sync_data`. This `sync_data` method is an opinionated way of running the process including some performance data (more about this in the next section), but you could overwrite it completely or any of the key hooks that it calls.

**The `run()` method:** The base `DataSyncBaseJob.run()` method uses `*args` and `**kwargs` in its signature. This design minimizes impact when additional Job variables are added to the base class in future releases, as has been occurring (e.g., `dryrun`, `memory_profiling`, `parallel_loading`). You should **not** override `run()` unless your Job defines additional job variables. If you must override it (e.g., to capture custom variables before delegating), pull any needed arguments from the `kwargs` dictionary, then pass `*args` and `**kwargs` through to `super().run()`:

```python
def run(self, *args, **kwargs):
    """Override to capture custom job variables before delegating to base."""
    self.my_custom_var = kwargs.get("my_custom_var", "default_value")
    super().run(*args, **kwargs)
```

The methods [`calculate_diff`][nautobot_ssot.jobs.base.DataSyncBaseJob.calculate_diff] and [`execute_sync`][nautobot_ssot.jobs.base.DataSyncBaseJob.execute_sync] are both implemented by default, using the data that is loaded into the adapters through the respective methods. Note that `execute_sync` will _only_ execute when dry-run is set to false.

Optionally, on your Job class, also implement the [`lookup_object`][nautobot_ssot.jobs.base.DataSyncBaseJob.lookup_object], [`data_mapping`][nautobot_ssot.jobs.base.DataSyncBaseJob.data_mappings], and/or [`config_information`][nautobot_ssot.jobs.base.DataSyncBaseJob.config_information] APIs (to provide more information to the end user about the details of this Job), as well as the various metadata properties on your Job's Meta inner class. Refer to the example Jobs provided in this Nautobot app for examples and further details.
Install your Job via any of the supported Nautobot methods (installation into the `JOBS_ROOT` directory, inclusion in a Git repository, or packaging as part of an app) and it should automatically become available!

#### Not Saving the Diff

By default, `calculate_diff` stores the whole diff on the Sync record so it can be viewed in the Diff tab. For very large syncs this diff can take up a lot of database space and is slow to render. Set `save_diff = False` on your Job class to skip storing it for real syncs:

```python
class MySSoTJob(DataSource):
    save_diff = False
```

The diff is still calculated and used to run the sync, and the summary is still saved. The changes to each object are recorded in the Sync Logs, and the Diff tab shows a note that the job does not store the diff.

A dry run still stores the diff. A dry run doesn't make changes, so it doesn't write Sync Logs, and the diff is the only record of what it would change.

The note depends on the current value of `save_diff`. After you set it to False, older Syncs of that job with an empty diff also show the note. If you set it back to True, Syncs that skipped the diff show "No diff data available." instead.

`save_diff` only applies to the default `calculate_diff`. If your Job overrides `calculate_diff` or sets `self.sync.diff` itself, check `self.save_diff` there too.

### Extra Step 1: Implementing `create`, `update` and `delete`

If you are synchronizing data _to_ Nautobot and not _from_ Nautobot, you can entirely skip this step. The `nautobot_ssot.contrib.NautobotModel` class provides this functionality automatically.

If you need to perform the `create`, `update` and `delete` operations on the remote system however, it will be up to you to implement those on your model.

!!! note
    You still want your models to adhere to the [modeling guide](../user/modeling.md), since it provides you the auto-generated `load` function for the diffsync adapter on the Nautobot side.

!!! warning
    Special care should be taken when synchronizing new Devices with children Interfaces into a Nautobot instance that also defines Device Types with Interface components of the same name. When the new Device is created in Nautobot, its Interfaces will also be created as defined in the respective Device Type. As a result, when SSoT will attempt to create the children Interfaces loaded by the remote adapter, these will already exist in the target Nautobot system. In this scenario, if not properly handled, the sync will fail! Possible remediation steps may vary depending on the specific use-case, therefore this is left as an exercise to the reader/developer to solve for their specific context.

### Extra Step 2: Sorting Many-to-Many and Many-to-One Relationships

Many-to-many (M2M) and many-to-one (N:1) relationships from the one side are stored in the diffsync models as a list of dictionaries. One common issue is when the order of the source list doesn't match the order of the destination list leading to a false update during synchronization. Since lists of dictionaries are often sorted by one of the available keys, we need a way to identify which key to sort by.

The `contrib` module offers a built solution to this issue and automatically sorts them before calculating the diff. Identifying the key to sort lists of dictionaries by is done by adding Python annotations in the `TypedDict` definitions used in relationships and adding some metadata. Example:

```python
from nautobot_ssot.contrib import NautobotModel
from nautobot_ssot.contrib.typeddicts import SortKey
from typing_extensions import Annotated, TypedDict


class LocationModel(NautobotModel):


class TagDict(TypedDict):
    """Many-to-many relationship typed dict explaining which fields are interesting."""

    name: Annotated[str, SortKey]
    description: Optional[str] = ""
```

The SSoT process will look through the `TypedDict`, find the metadata containing the `SortKey` class, and then sort by that key on both the source and target adapters. It currently only supports 

### Extra Step 3: Letting Users Choose What to Sync

A job that syncs many object types can offer a checkbox per type on its form. Register the types once in a `SyncScopeRegistry` from `nautobot_ssot.utils.sync_scope`:

```python
from django.conf import settings

from nautobot_ssot.utils.sync_scope import SyncableObject, SyncScopeRegistry

SYNC_SCOPE = SyncScopeRegistry(
    (
        SyncableObject(key="prefixes", label="Sync Prefixes", description="Sync Prefixes.", default=True),
        SyncableObject(
            key="ip_addresses",
            label="Sync IP Addresses",
            description="Sync IP Addresses.",
            default=False,
            requires=("prefixes",),
        ),
    ),
    settings=lambda: settings.PLUGINS_CONFIG.get("example_ssot_app", {}),
    setting_prefix="example_sync_",
    disabled_setting="example_disabled_sync_objects",
)
```

Then, in the job:

1. Override the `_get_vars()` classmethod, call `super()._get_vars()`, and add `SYNC_SCOPE.form_fields()` to the result. Building the fields there, not declaring them on the class, is what keeps a denied type off the form. Add `SYNC_SCOPE.field_order()` to `Meta.field_order`.
2. In `run()`, build the run's scope with `SYNC_SCOPE.scope_from_job_kwargs(kwargs)`, and log `scope.describe()` and each of `scope.explanations()`.
3. Pass the scope to both adapters, and have each skip a type that is out of scope, for example `if scope.prefixes:` or `if scope.is_enabled("prefixes"):`.

A type whose `requires` are not all in scope is dropped with them. The app settings can change a type's default with `<setting_prefix><key>`, and deny types for the whole Nautobot instance with the list in `disabled_setting`.

!!! warning
    Gate **both** adapters on the same scope. If the source adapter skips a type that the target adapter loads, every record of that type looks absent from the source, and the sync deletes it from the target. If only the target adapter skips it, the sync tries to create every record of it again.

The IP Fabric job is the reference implementation: see `nautobot_ssot/integrations/ipfabric/sync_scope.py` and its `jobs.py`.
