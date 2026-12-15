# Creating a New SSoT App

An integration for a new system does not have to live in this repository. It can be its own Nautobot app that depends on `nautobot-ssot` and registers its own Jobs. The [cookiecutter-nautobot-app](https://github.com/nautobot/cookiecutter-nautobot-app) repository has a `nautobot-app-ssot` template that generates such an app, with a Data Source Job, a Data Target Job, adapters, models, tests and a Docker based development environment already wired up.

## Generating the App

Install [Cookiecutter](https://github.com/cookiecutter/cookiecutter) and point it at the `nautobot-app-ssot` directory of the template repository:

```shell
pip install cookiecutter
cookiecutter --output-dir=./outputs --directory=nautobot-app-ssot https://github.com/nautobot/cookiecutter-nautobot-app
```

Cookiecutter uses the repository's default branch. To generate the app from a specific release of the template, add `--checkout` with a tag or commit. The template's [Compatibility Matrix](https://docs.nautobot.com/projects/cookiecutter-nautobot-app/en/latest/admin/compatibility_matrix/) lists which template release goes with which Nautobot version.

Most of the prompts have sensible defaults that are worked out from the name of the system. The ones worth paying attention to are:

| Prompt                 | What it sets                                                                                                                                                  |
| ---------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `system_of_record`     | The name of the system you are integrating with, for example `My IPAM`. The app name (`nautobot_ssot_my_ipam`), project name and class names are built from it. |
| `direction_of_sync`    | `To Nautobot` or `From Nautobot`. This decides how the example model and Nautobot adapter are generated. See below.                                           |
| `model_class_name`     | Leave as `None` unless the app needs its own Django models. Any other value also generates `models.py`, views, filters, forms, tables and API code for it.      |
| `open_source_license`  | `Apache-2.0` or `Not open source`. The second option removes the `LICENSE` file.                                                                              |

The template README lists every prompt.

After generating the app, follow the steps it prints: lock and install the Poetry environment, run `invoke makemigrations`, and run `invoke ruff --fix` to format the generated code.

## What the Template Gives You

The generated package, named after `app_name`, contains:

- `jobs.py` with a `DataSource` and a `DataTarget` Job for the system. Delete the one you don't need.
- `diffsync/models.py` with an example `DeviceSSoTModel`.
- `diffsync/adapters.py` with a remote adapter that takes the API client as `client` and a `NautobotAdapter` subclass.
- `utils/` with a module for the API client and one for Nautobot helpers.
- `diff.py` with a `CustomOrderingDiff` class.
- `tests/` with a JSON fixture and adapter tests that use a mocked client.

When `direction_of_sync` is `To Nautobot`, the example model subclasses `NautobotModel`, so creating, updating and deleting objects in Nautobot is handled for you. When it is `From Nautobot`, the model subclasses `DiffSyncModel` and has `create`, `update` and `delete` methods that raise `NotImplementedError` until you write them for the remote system.

The template also includes the usual Network to Code app tooling: `tasks.py` for `invoke`, the `development/` Docker Compose files and an MkDocs site under `docs/`. Search for `Developer Note - Remove Me!` to find the placeholders to replace before publishing.

## Next Steps

- [Developing Data Source and Data Target Jobs](jobs.md) explains the Job, adapter and model pieces the template generates.
- [Best Practices](best_practices.md) covers scoping, ownership of shared objects and other decisions to make early.
- [Testing Integrations](testing.md) shows how to test the adapters and models without a live system.
