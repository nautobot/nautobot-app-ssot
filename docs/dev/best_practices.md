# Best Practices for SSoT Integrations

These are lessons from the integrations in this repository. Most of them are decisions that are cheap to make at the start and expensive to change once users depend on the integration.

## Expect Users to Tune the Integration

No integration fits every environment as it ships. Sites are named differently, roles are assigned differently, and some objects exist in Nautobot for reasons the remote system knows nothing about. Make the parts that vary into settings or Job variables instead of hard-coding them, describe them in the integration's setup docs, and show the active settings in the Job's `config_information()` so users can see what a run used. Say plainly in the docs what the integration does not handle yet.

## Load the Same Scope on Both Sides

The diff compares everything the source adapter loaded with everything the target adapter loaded. An object that the source loaded but the target did not is created, and an object that the target loaded but the source did not is deleted. For example, take a sync from a remote system into Nautobot where the remote adapter only loads the devices at Site A. If the Nautobot adapter loads every device in Nautobot, the devices at Site B and Site C are only on the Nautobot side of the diff, so the sync deletes them from Nautobot. The Nautobot adapter needs to load only the devices at Site A as well.

So whatever narrows the data on one side has to narrow it the same way on the other:

- On the Nautobot side, override `get_queryset()` on the model to filter what is loaded. See [Custom Querysets](../user/contrib/models.md#custom-querysets).
- On the remote side, apply the same filter in `load()`, or in the API calls it makes.

The vSphere cluster filter, the Infoblox sync filters and the IP Fabric **Sync Tagged Only** option all work this way.

Where an integration should never delete a kind of object, for example because other systems or users also create it, set `model_flags = DiffSyncModelFlags.SKIP_UNMATCHED_DST` on the model. Objects that only exist in the target are then left alone. To change this for a whole run instead, add to `self.diffsync_flags` on the Job. It defaults to `DiffSyncFlags.CONTINUE_ON_FAILURE | DiffSyncFlags.LOG_UNCHANGED_RECORDS`.

## Choosing Which Models to Sync

Letting users turn models on and off is useful, but models depend on each other. Syncing Interfaces without their Devices doesn't make sense, while syncing Devices without their Interfaces can. When a model is turned off:

- Leave it out of both adapters, so it is neither created nor deleted.
- Turn off the models that depend on it as well, or refuse the combination with a clear error.
- Decide what happens to references to it. A Device whose Location isn't synced still needs a Location, so the integration has to look up an existing one or skip the Device.

## Limiting Which Objects Are Synced

The same rule applies to subsets of a model. A filter is only safe when both adapters apply it. Good options are filters the remote system can apply itself, such as a site, cluster or device group, and filters on the Nautobot side that the user can see, such as a Tag, a Location or the members of a Dynamic Group.

## Mark the Objects the Sync Owns

Nautobot objects such as Tags, Device Types and Manufacturers are shared with users, other apps and other integrations. Before an integration updates or deletes one, it needs a way to tell that it created or manages it. The integrations in this repository use:

- A Tag such as `SSoT Synced from vSphere` on every object the sync writes. The Nautobot adapter can then load only tagged objects.
- [Object metadata](https://docs.nautobot.com/projects/core/en/stable/user-guide/platform-functionality/objectmetadata/). When a Job is listed in the `enable_metadata_for` setting, the contrib `NautobotAdapter` records a "Last sync from" value on each object it writes. The Cisco SD-WAN integration uses this to limit Device Types and Software Versions to the ones it synced.
- For Tags assigned to objects, the helpers in `nautobot_ssot.integrations.metadata_utils`. `set_managed_tags()` adds the source's Tags to an object and only removes Tags that carry the integration's "Managed by" metadata, so Tags added by users are kept. The vSphere integration uses it for Virtual Machine Tags.

## Naming

- Give the Job a `Meta.name` that shows the direction, for example `My IPAM ⟹ Nautobot` or `Nautobot ⟹ My IPAM`.
- Set `Meta.data_source` (on a Data Source) or `Meta.data_target` (on a Data Target) to the name of the system. It is shown in the UI and stored on each Sync record. On a Data Source, the contrib `NautobotAdapter` also uses `Meta.data_source` to name the "Last sync from" MetadataType, so changing it later creates a new MetadataType instead of renaming the old one. Pick a name that will last.
- Name settings after the integration, for example `my_ipam_url`, so they don't clash with other integrations in the same `PLUGINS_CONFIG` block.

## Passing Data from the Job to the Adapters

Don't override `run()` unless the Job defines its own variables. When it does, read them from `kwargs`, store them on the Job under a different name from the variable, and then call `super().run()`. The base `run()` calls `load_source_adapter()` and `load_target_adapter()`, which can then read the stored values or pass them to the adapters:

```python
class MyIPAMDataSource(DataSource):
    site_filter = StringVar(required=False)

    def run(self, *args, **kwargs):
        self.site_filter_value = kwargs.get("site_filter")
        super().run(*args, **kwargs)

    def load_source_adapter(self):
        self.source_adapter = MyIPAMAdapter(job=self, sync=self.sync, site_filter=self.site_filter_value)
        self.source_adapter.load()
```

The class attribute `site_filter` is a `StringVar`, while the value passed to `run()` is a plain string. Storing the string back on `self.site_filter` would replace the `StringVar` with a `str`, and type checkers reject that. A separate name such as `site_filter_value` avoids it.

Use `self.job.logger` in adapters so messages appear in the Job's log. Models don't have a `job` attribute, so use `self.adapter.job.logger` in `update()` and `delete()`, and `adapter.job.logger` in the `create()` classmethod.

### Type Hints for the Job in an Adapter

Adapters usually live in a different module from the Job, and the Job module imports the adapters. Importing the Job class into the adapter module for a type hint would then be a circular import. Import it only for type checkers instead, and quote the annotation:

```python
from typing import TYPE_CHECKING

from diffsync import Adapter

if TYPE_CHECKING:
    from my_app.jobs import MyIPAMDataSource


class MyIPAMAdapter(Adapter):
    def __init__(self, *args, job: "MyIPAMDataSource", sync=None, client=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.job = job
        self.sync = sync
        self.client = client
```

`TYPE_CHECKING` is `False` at runtime, so the import never runs, but type checkers and editors still see the Job's attributes.

## Dependencies

Each integration in this repository installs its client libraries through its own extra in `pyproject.toml`, for example `pip install nautobot-ssot[infoblox]`. A new integration that needs a library should add it as an optional dependency, list it under a new extra and under `all`, and avoid importing it from modules that are loaded when the integration is disabled. When an enabled integration can't be loaded because a dependency is missing, the app logs a warning that names the missing module.

Pin client libraries to a range that has been tested, and note in the pin why an upper bound exists. SDKs for network systems often change their API between minor versions.

## Further Reading

- [Performance](../user/performance.md) for loading data efficiently and profiling a Job.
- [Testing Integrations](testing.md) for testing adapters and models without a live system.
- [Debugging Jobs](debugging.md) for running adapters and diffs from `nautobot-server shell_plus`.
