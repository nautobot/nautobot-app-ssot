# ServiceNow SSoT Integration

This integration provides the ability to synchronize basic data from Nautobot into ServiceNow. Currently, the following data is mapped and synchronized:

- Nautobot Manufacturer table to ServiceNow Company table
- Nautobot DeviceType table to ServiceNow Hardware Product Model table
- Nautobot Locations tables to ServiceNow Location table
- Nautobot Device table to ServiceNow IP Switch table
- Nautobot Interface table to ServiceNow Interface table

## Usage

Once the integration is installed and configured, from the Nautobot SSoT dashboard view (`/plugins/ssot/`), ServiceNow will be shown as a Data Target. You can click the **Sync** button to access a form view from which you can run the Nautobot-to-ServiceNow synchronization Job. Running the job will redirect you to a Nautobot **Job Result** view, from which you can access the **SSoT Sync Details** view to see detailed information about the outcome of the sync Job.

Records to delete from ServiceNow are deleted at the end of the run, after the other changes. The **SSoT Sync Details** view counts them as deleted when they are queued, so if ServiceNow refuses any of them, the Job log has one error that lists the records ServiceNow refused to delete. The Job itself does not fail.

## Reference resolution and duplicate ServiceNow records

Several of the synchronized fields are ServiceNow reference (foreign key) columns: a Device's `model_id` points at a record in `cmdb_hardware_product_model`, its `location` at a record in `cmn_location`, and so on. To write one, the sync has to identify exactly one record in the referenced table.

Where a single column cannot do that on its own, the mapping narrows the lookup by additional columns. A model name, for example, is only unique within its manufacturer, so `model_id` is resolved by name *and* manufacturer.

When a lookup still matches more than one record, or matches none, the sync no longer writes the record with that field left unset. Instead it:

- logs an error naming the record, the field, the value, the ServiceNow table, and the `sys_id` of every record that collided;
- marks that object as failed in the **SSoT Sync Details** view, while the rest of the sync continues;
- attaches an `unresolved_references.txt` report to the Job Result and logs a summary error, so a run with skipped fields is not mistaken for a clean one.

The usual cause is duplicate records in the referenced ServiceNow table; the stock developer instance ships with duplicate `cmn_location` entries, for instance. De-duplicating them in ServiceNow resolves it. Duplicates that a reference cannot tell apart are also reported as warnings while data is loaded, so a **Dry run** surfaces them before any write is attempted.

## The `mappings.yaml` File

How each Nautobot model maps to a ServiceNow table is described in `nautobot_ssot/integrations/servicenow/data/mappings.yaml`. The file ships with the app and is read at the start of every sync. It is not a setting, so changing it means changing the installed file.

Each top-level key is the name of a model in the integration (`company`, `product_model`, `location`, `device` or `interface`). Entries are loaded in the order they appear in the file, so a parent entry has to come before the entries that refer to it.

```yaml
device:
  table: "cmdb_ci_ip_switch"
  parent:
    modelname: "location"
    field: "location_name"
    column: "location"
  mappings:
    - field: "name"
      column: "name"
    - field: "location_name"
      reference:
        key: "location"
        table: "cmn_location"
        column: "name"
```

An entry can have these keys:

| Key           | Required | Description                                                                                                                                                                                                   |
| ------------- | :------: | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `table`       |   Yes    | The ServiceNow table, such as `cmdb_ci_ip_switch`.                                                                                                                                                            |
| `mappings`    |   Yes    | The list of fields to sync. See below.                                                                                                                                                                        |
| `table_query` |    No    | Column values used to filter the records loaded from the table. The same filter is used when looking up references to this table. The stock file uses `manufacturer: true` so that only manufacturer Companies are loaded. A Company that exists in ServiceNow but is not loaded, for example because it is not flagged as a manufacturer, is reported in the Job log instead of being created again. |
| `parent`      |    No    | Loads the table one parent at a time instead of all at once. `modelname` is the parent entry, `column` is the column in this table that holds the parent's `sys_id`, and `field` is the field on this model that names the parent. |
| `fields`      |    No    | The columns to request from ServiceNow. By default these are worked out from `mappings`.                                                                                                                      |
| `limit`       |    No    | Page size for requests to ServiceNow. Defaults to 10000.                                                                                                                                                      |

Each item in `mappings` sets one field on the model, in one of two ways:

- `field` and `column` copy a plain column. `field` is the name on the model and `column` is the ServiceNow column.
- `field` and `reference` follow a reference column to another table. `key` is the reference column in this table, `table` is the table it points at, and `column` is the column in that table whose value is used. In the example above, a Device's `location_name` is the `name` of the `cmn_location` record its `location` column points at.

A `reference` can also have a `match` list, for lookups where `column` alone is not unique. Each item adds another column that the referenced record has to match. `column` is the column in the referenced table. The value comes from `key`, a reference this record has already resolved, when there is one. Otherwise it comes from the model's `field`. If that field is itself a name rather than a `sys_id`, add a nested `reference` with the `table` and `column` used to look it up. The stock file uses this to resolve a Device's `model_id` by model name and manufacturer.

Adding a mapping for a field that the model does not have, or an entry for a new model, also needs code changes in the integration.

## Screenshots

![Detail View](../../images/servicenow-detail-view_light.png#only-light){ .on-glb }
![Detail View](../../images/servicenow-detail-view_dark.png#only-dark){ .on-glb }
[//]: # "`/plugins/ssot/data-targets/nautobot_ssot.integrations.servicenow.jobs.ServiceNowDataTarget/`"

---

![Results View](../../images/servicenow-result-view_light.png#only-light){ .on-glb }
![Results View](../../images/servicenow-result-view_dark.png#only-dark){ .on-glb }
[//]: # "`/plugins/ssot/history/<id>/`"
