# Testing Integrations

Integration tests must not need a live instance of the remote system. CI has no access to one, and tests that depend on one can't be run by other contributors. Instead, the tests replay saved API responses (fixtures) through a mocked API client and check what the adapters and models do with them.

New integrations, and changes to existing ones, are expected to include:

- A fixture for every API call the integration makes.
- Tests for the remote adapter's `load()`, using those fixtures.
- Tests for the Nautobot adapter's `load()` and, where the integration writes to Nautobot, the `create`, `update` and `delete` methods of its models.
- Tests for the API client itself where it does more than pass calls through to an SDK.

Tests for the integrations in this repository live under `nautobot_ssot/tests/<integration>/`. The Meraki, DNA Center and vSphere tests are good examples to copy from.

## Fixtures

A fixture is the JSON body of a real API response, saved to a file in a `fixtures` directory next to the tests. Strip or replace anything sensitive, such as serial numbers, addresses or names that identify a customer, before committing it.

Load the fixtures once in a module that the tests import, so every test works from the same data:

```python
"""Fixtures for the My IPAM tests."""

import json
from pathlib import Path

FIXTURES_DIR = Path(__file__).parent


def load_json(name):
    """Load a fixture file."""
    with open(FIXTURES_DIR / name, encoding="utf-8") as file:
        return json.load(file)


GET_DEVICES_FIXTURE = load_json("get_devices.json")
GET_SITES_FIXTURE = load_json("get_sites.json")
```

Keep a fixture's file name close to the client method that returns it (`get_devices.json` for `get_devices()`), so it's clear which call each one stands in for. When the client changes the data before returning it, save both forms, as the Meraki tests do with their `_sent` and `_recv` fixtures.

## Testing the Remote Adapter

Pass the adapter a `MagicMock` in place of the API client and set the return value of each method it calls to a fixture. Then call `load()` and check what ended up in the adapter's store:

```python
from unittest.mock import MagicMock

from nautobot.apps.testing import TestCase
from nautobot.extras.models import JobResult

from my_app.diffsync.adapters import MyIPAMAdapter
from my_app.jobs import MyIPAMDataSource
from my_app.tests.fixtures import fixtures


class TestMyIPAMAdapter(TestCase):
    """Test the My IPAM adapter."""

    databases = ("default", "job_logs")

    def setUp(self):
        self.client = MagicMock()
        self.client.get_devices.return_value = fixtures.GET_DEVICES_FIXTURE
        self.client.get_sites.return_value = fixtures.GET_SITES_FIXTURE

        self.job = MyIPAMDataSource()
        self.job.job_result = JobResult.objects.create(name=self.job.class_path, task_name="test", worker="default")
        self.adapter = MyIPAMAdapter(job=self.job, sync=None, client=self.client)

    def test_load_devices(self):
        self.adapter.load()
        self.assertEqual(
            {device["name"] for device in fixtures.GET_DEVICES_FIXTURE},
            {device.get_unique_id() for device in self.adapter.get_all("device")},
        )
```

Add `databases = ("default", "job_logs")` to any test case where the Job writes log entries, since Nautobot stores those in a separate database.

Besides the happy path, cover what the adapter does with records it can't use, such as a device with no site or a duplicate name, and check that it logs a warning instead of failing. `self.job.logger` can be replaced with a `MagicMock` to assert on the messages.

## Testing the Nautobot Side

Create the Nautobot objects the test needs in `setUpTestData()` or `setUp()`, then load the Nautobot adapter and check its store the same way. `populate_status_choices()` from `nautobot.extras.management` creates the default Statuses that most models need.

To test the models' `create`, `update` and `delete`, either call them directly with a lightweight adapter, or build both adapters in the test and call `sync_to()` so the whole diff and sync path runs:

```python
source = MyIPAMAdapter(job=self.job, sync=None, client=self.client)
source.load()
target = MyNautobotAdapter(job=self.job, sync=None)
target.load()
source.sync_to(target)

self.assertTrue(Device.objects.filter(name="router01").exists())
```

Running the sync twice and checking that the second run changes nothing is a quick way to catch fields that never match, such as lists in a different order or values that are normalized differently on each side.

Integrations in this repository are only loaded when enabled in `PLUGINS_CONFIG`. Tests that go through code which checks the setting can enable it with `@override_settings(PLUGINS_CONFIG={"nautobot_ssot": {"enable_my_ipam": True}})`.

## Testing the API Client

When the client builds requests itself, test it against mocked HTTP responses rather than mocking its methods. The [responses](https://github.com/getsentry/responses) and [requests-mock](https://requests-mock.readthedocs.io/) libraries are both used in this repository: see the vSphere and Device42 client tests for `responses`, and the Infoblox client tests for `requests_mock`. Cover pagination, error responses and authentication failures, since those are the paths a live system exercises and a fixture-driven adapter test does not.

## Testing the Job

At minimum, check the Job's metadata and its `data_mappings()`, as `nautobot_ssot/tests/aristacv/test_jobs.py` does. Where the Job builds the API client or reads settings in `load_source_adapter()` or `load_target_adapter()`, patch the client class and check that it was called with the expected arguments.

## Running the Tests

Run the tests for one integration with:

```shell
invoke unittest --label nautobot_ssot.tests.my_ipam
```

CI runs the full test suite on each pull request and reports how many of the lines the pull request adds are covered by tests.
