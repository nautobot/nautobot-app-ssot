"""Tests for the example Data Source and Data Target Jobs."""

import os
from unittest import mock

import requests
import requests_mock
from django.contrib.contenttypes.models import ContentType
from nautobot.apps.testing import TestCase, TransactionTestCase, run_job_for_testing
from nautobot.dcim.models import Device, DeviceType, Location, LocationType, Manufacturer, Platform
from nautobot.extras.choices import (
    JobResultStatusChoices,
    SecretsGroupAccessTypeChoices,
    SecretsGroupSecretTypeChoices,
)
from nautobot.extras.models import ExternalIntegration, Role, Secret, SecretsGroup, SecretsGroupAssociation, Status
from nautobot.extras.secrets.exceptions import SecretError
from nautobot.ipam.models import IPAddress, Namespace, Prefix
from nautobot.tenancy.models import Tenant

from nautobot_ssot.exceptions import MissingSecretsGroupException
from nautobot_ssot.jobs import examples
from nautobot_ssot.jobs.base import DataSource, DataTarget
from nautobot_ssot.jobs.examples import (
    ExampleDataSource,
    ExampleDataTarget,
    LocationRemoteModel,
    NautobotRemote,
    PrefixRemoteModel,
    TenantRemoteModel,
    lookup_example_object,
)
from nautobot_ssot.models import Sync
from nautobot_ssot.tests.utils.job_helpers import get_test_job_model

REMOTE_URL = "https://remote.example.com"
TOKEN = "0123456789abcdef0123456789abcdef01234567"
# The IDs the remote Nautobot reports for its objects, by a short name used in these tests.
REMOTE_IDS = {
    "d1": "37809163-0b94-508c-8d37-7dc98664180d",
    "dt1": "4f434956-644c-5d0d-b02b-769221e38dab",
    "dt2": "545545aa-399c-55d8-b57a-e91bb50bd315",
    "i1": "efdc820a-e8f5-5467-a90c-7d20c9f69611",
    "if1": "79bbb46b-e033-5f93-9479-2700b4a5b7bd",
    "l1": "3d12e56e-e957-5155-819f-2651cf042744",
    "l2": "d4447d97-fd66-575d-af5a-658929eb99a0",
    "lt1": "9095e3b3-3ffd-5e75-a602-7c341d670d73",
    "lt2": "c45c0c59-72b7-544c-b2ac-55f4dbc99ade",
    "lt3": "21c437ae-f5ce-529d-8799-56fe633ddbaf",
    "m1": "9ede7cd5-bfb8-5eb5-bdc4-11e3cab2b22d",
    "n1": "eda55a8e-d9f3-5f58-8678-2793a5edb238",
    "p1": "d152b7b8-02fc-55c9-9b8b-31d87510fe10",
    "pl1": "69eb41f6-d89c-50ef-8512-2a70a76e0beb",
    "r1": "6e9ac1ec-e615-5838-b2cd-d7945b57d80b",
    "s1": "6e71e2a7-7b9a-525f-8964-f4f4927fcb31",
    "t1": "46dff21a-2ce7-5bce-b40d-cd576aec7ca8",
    "t2": "1f690714-be42-568a-b35e-bae00bac88cf",
}


def content_type_labels(obj):
    """Return an object's content types as the remote API reports them, such as `dcim.device`."""
    return [f"{ct.app_label}.{ct.model}" for ct in obj.content_types.all()]


def remote_data():
    """Return what a small remote Nautobot reports, keyed by API path.

    The Status and Namespace match the local ones, so a sync leaves them alone. Everything else
    is new to the local Nautobot.
    """
    active = Status.objects.get(name="Active")
    # A TransactionTestCase flushes the database between tests, taking the Global Namespace with it.
    namespace, _ = Namespace.objects.get_or_create(name="Global")
    region = {"name": "Region", "location_type": {"name": "Region"}}
    site = {"name": "Site-1", "location_type": {"name": "Site"}, "parent": region}
    return {
        "api/extras/statuses/": [
            {
                "id": REMOTE_IDS["s1"],
                "name": "Active",
                "color": active.color,
                "content_types": content_type_labels(active),
            },
        ],
        # The child is listed first, so loading it in order would fail to find its parent.
        "api/dcim/location-types/": [
            {
                "id": REMOTE_IDS["lt2"],
                "name": "Site",
                "description": "",
                "nestable": False,
                "parent": {"name": "Region"},
                "content_types": ["dcim.device", "ipam.prefix"],
            },
            {
                "id": REMOTE_IDS["lt1"],
                "name": "Region",
                "description": "",
                "nestable": True,
                "parent": None,
                "content_types": ["dcim.device", "no_such_app.no_such_model"],
            },
        ],
        "api/dcim/locations/": [
            {
                "id": REMOTE_IDS["l2"],
                "name": "Site-1",
                "status": {"name": "Active"},
                "location_type": {"name": "Site"},
                "tenant": {"name": "Tenant A"},
                "description": "First site",
                "tags": [],
                "parent": region,
            },
            {
                "id": REMOTE_IDS["l1"],
                "name": "Region",
                "status": {"name": "Active"},
                "location_type": {"name": "Region"},
                "tenant": None,
                "description": "",
                "tags": [],
                "parent": None,
            },
        ],
        "api/extras/roles/": [{"id": REMOTE_IDS["r1"], "name": "Leaf", "content_types": ["dcim.device"]}],
        "api/tenancy/tenants/": [{"id": REMOTE_IDS["t1"], "name": "Tenant A", "tags": []}],
        "api/ipam/namespaces/": [
            {"id": REMOTE_IDS["n1"], "name": "Global", "description": namespace.description, "tags": []},
        ],
        "api/ipam/prefixes/": [
            {
                "id": REMOTE_IDS["p1"],
                "network": "10.0.0.0",
                "prefix_length": 24,
                "namespace": {"name": "Global"},
                "description": "Site-1 servers",
                "locations": [{"name": "Site-1", "location_type": {"name": "Site"}}],
                "status": {"name": "Active"},
                "tenant": {"name": "Tenant A"},
                "tags": [],
            },
        ],
        "api/ipam/ip-addresses/": [
            {
                "id": REMOTE_IDS["i1"],
                "host": "10.0.0.1",
                "mask_length": 24,
                "parent": {"network": "10.0.0.0", "prefix_length": 24, "namespace": {"name": "Global"}},
                "status": {"name": "Active"},
                "ip_version": 4,
                "tenant": None,
                "tags": [],
            },
        ],
        "api/dcim/manufacturers/": [{"id": REMOTE_IDS["m1"], "name": "Cisco", "description": ""}],
        "api/dcim/device-types/": [
            {
                "id": REMOTE_IDS["dt1"],
                "model": "C9300-48P",
                "manufacturer": {"name": "Cisco"},
                "part_number": "C9300-48P",
                "u_height": 1,
                "is_full_depth": True,
                "tags": [],
            },
            {
                "id": REMOTE_IDS["dt2"],
                "model": "MX204",
                "manufacturer": {"name": "Juniper"},
                "part_number": "",
                "u_height": 1,
                "is_full_depth": True,
                "tags": [],
            },
        ],
        "api/dcim/platforms/": [
            {
                "id": REMOTE_IDS["pl1"],
                "name": "cisco_ios",
                "manufacturer": {"name": "Cisco"},
                "description": "",
                "network_driver": "cisco_ios",
                "napalm_driver": "ios",
            },
        ],
        "api/dcim/devices/": [
            {
                "id": REMOTE_IDS["d1"],
                "name": "switch-01",
                "location": site,
                "device_type": {"model": "C9300-48P", "manufacturer": {"name": "Cisco"}},
                "platform": {"name": "cisco_ios"},
                "role": {"name": "Leaf"},
                "asset_tag": None,
                "serial": "FOC1234X0AB",
                "status": {"name": "Active"},
                "tenant": {"name": "Tenant A"},
                "tags": [],
            },
        ],
    }


def serve(mocker, data):
    """Answer GET requests for each API path in `data` with a single page of its results."""
    for path, results in data.items():
        mocker.get(f"{REMOTE_URL}/{path}", json={"results": results, "next": None})


class TestNautobotRemoteSetup(TestCase):
    """Creating the remote adapter."""

    def test_url_and_token_are_required(self):
        for kwargs in ({"url": REMOTE_URL}, {"token": TOKEN}, {}):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(ValueError, "url and token"):
                NautobotRemote(job=mock.MagicMock(), **kwargs)

    def test_url_needs_a_schema(self):
        with self.assertRaisesRegex(ValueError, "schema"):
            NautobotRemote(url="remote.example.com", token=TOKEN, job=mock.MagicMock())

    def test_token_is_sent_with_every_request(self):
        adapter = NautobotRemote(url=REMOTE_URL, token=TOKEN, job=mock.MagicMock())
        self.assertEqual(adapter.headers["Authorization"], f"Token {TOKEN}")


class TestNautobotRemoteLoad(TestCase):
    """Loading a remote Nautobot through its REST API."""

    def setUp(self):
        self.adapter = NautobotRemote(url=REMOTE_URL, token=TOKEN, job=mock.MagicMock())

    def load(self, data=None):
        """Load the adapter from the remote Nautobot answering with `data`, and return the mocker."""
        with requests_mock.Mocker() as mocker:
            serve(mocker, data or remote_data())
            self.adapter.load()
        return mocker

    def test_every_page_is_read(self):
        with requests_mock.Mocker() as mocker:
            mocker.get(
                f"{REMOTE_URL}/api/tenancy/tenants/",
                [
                    {
                        "json": {
                            "results": [{"id": REMOTE_IDS["t1"], "name": "A"}],
                            "next": f"{REMOTE_URL}/api/tenancy/tenants/?offset=1",
                        }
                    },
                    {"json": {"results": [{"id": REMOTE_IDS["t2"], "name": "B"}], "next": None}},
                ],
            )
            self.adapter.load_tenants()
        self.assertEqual(sorted(tenant.name for tenant in self.adapter.get_all("tenant")), ["A", "B"])
        first = mocker.request_history[0]
        self.assertEqual(first.qs["limit"], ["200"])
        self.assertEqual(first.qs["exclude_m2m"], ["false"])
        self.assertEqual(first.qs["depth"], ["1"])
        self.assertEqual(first.headers["Authorization"], f"Token {TOKEN}")

    def test_location_types_are_loaded_parents_first(self):
        self.load()
        self.assertEqual([lt.name for lt in self.adapter.get_all("locationtype")], ["Region", "Site"])
        self.assertEqual(self.adapter.get("locationtype", "Site").parent__name, "Region")

    def test_locations_are_loaded_parents_first(self):
        self.load()
        self.assertEqual([loc.name for loc in self.adapter.get_all("location")], ["Region", "Site-1"])
        site = self.adapter.get("location", "Site-1")
        self.assertEqual(site.parent__name, "Region")
        self.assertEqual(site.parent__location_type__name, "Region")
        self.assertEqual(site.tenant__name, "Tenant A")

    def test_an_orphaned_location_type_is_still_loaded(self):
        data = remote_data()
        data["api/dcim/location-types/"] = [
            {
                "id": REMOTE_IDS["lt3"],
                "name": "Floor",
                "description": "",
                "nestable": False,
                "parent": {"name": "Building"},
                "content_types": [],
            },
        ]
        self.load(data)
        self.assertEqual([lt.name for lt in self.adapter.get_all("locationtype")], ["Floor"])

    def test_content_types_unknown_locally_are_dropped(self):
        self.load()
        self.assertEqual(
            self.adapter.get("locationtype", "Region").content_types, [{"app_label": "dcim", "model": "device"}]
        )

    def test_prefixes_and_ip_addresses_are_loaded(self):
        self.load()
        prefix = self.adapter.get("prefix", "10.0.0.0__24__Global")
        self.assertEqual(prefix.locations, [{"name": "Site-1", "location_type__name": "Site"}])
        self.assertEqual(prefix.tenant__name, "Tenant A")
        address = self.adapter.get_all("ipaddress")[0]
        self.assertEqual((address.host, address.parent__network, address.tenant__name), ("10.0.0.1", "10.0.0.0", None))

    def test_device_types_are_loaded_under_their_manufacturer(self):
        self.load()
        manufacturer = self.adapter.get("manufacturer", "Cisco")
        self.assertEqual(manufacturer.device_types, ["C9300-48P__Cisco"])

    def test_a_device_type_of_an_unknown_manufacturer_is_skipped(self):
        self.load()
        self.assertEqual([dt.model for dt in self.adapter.get_all("device_type")], ["C9300-48P"])
        self.adapter.job.logger.debug.assert_any_call("Unable to find Manufacturer Juniper")

    def test_devices_and_platforms_are_loaded(self):
        self.load()
        device = self.adapter.get_all("device")[0]
        self.assertEqual(device.get_unique_id(), "switch-01__Site-1__Region")
        self.assertEqual(device.platform__name, "cisco_ios")
        self.assertIsNone(device.asset_tag)
        self.assertEqual(self.adapter.get_all("platform")[0].napalm_driver, "ios")

    def test_interfaces_are_loaded_under_their_device(self):
        self.load()
        interface = {
            "id": REMOTE_IDS["if1"],
            "name": "Gi1/0/1",
            "device": {"name": "switch-01", "location": {"name": "Site-1", "parent": {"name": "Region"}}},
            "description": "",
            "enabled": True,
            "mac_address": None,
            "mgmt_only": False,
            "mtu": 1500,
            "type": {"value": "1000base-t"},
            "status": {"name": "Active"},
            "tags": [],
        }
        with requests_mock.Mocker() as mocker:
            mocker.get(
                f"{REMOTE_URL}/api/dcim/interfaces/",
                json={"results": [interface, {"name": "orphan", "device": None}], "next": None},
            )
            self.adapter.load_interfaces()
        self.assertEqual(mocker.request_history[0].qs["device"], [REMOTE_IDS["d1"]])
        self.assertEqual(self.adapter.get_all("device")[0].interfaces, ["Gi1/0/1__switch-01"])
        self.adapter.job.logger.warning.assert_called_once_with(
            "Skipping Interface orphan because it has no Device associated with it."
        )


class TestRemoteModelWrites(TestCase):
    """The REST calls the remote models make to change the remote Nautobot."""

    def setUp(self):
        self.adapter = NautobotRemote(url=REMOTE_URL, token=TOKEN, job=mock.MagicMock())

    def test_location_create(self):
        attrs = {
            "description": "First site",
            "status__name": "Active",
            "location_type__name": "Site",
            "parent__name": "Region",
            "tags": [],
        }
        with requests_mock.Mocker() as mocker:
            mocker.post(f"{REMOTE_URL}/api/dcim/locations/", status_code=201, json={})
            LocationRemoteModel.create(self.adapter, ids={"name": "Site-1"}, attrs=attrs)
        self.assertEqual(
            mocker.last_request.json(),
            {
                "name": "Site-1",
                "description": "First site",
                "status": "Active",
                "location_type": "Site",
                "parent": {"name": "Region"},
                "tags": [],
            },
        )

    def test_location_create_without_a_parent(self):
        attrs = {"description": "", "status__name": "Active", "location_type__name": "Region"}
        with requests_mock.Mocker() as mocker:
            mocker.post(f"{REMOTE_URL}/api/dcim/locations/", status_code=201, json={})
            LocationRemoteModel.create(self.adapter, ids={"name": "Region"}, attrs=attrs)
        self.assertIsNone(mocker.last_request.json()["parent"])

    def test_location_update_sends_only_what_changed(self):
        location = LocationRemoteModel(
            name="Site-1", location_type__name="Site", status__name="Active", description="", pk=REMOTE_IDS["l2"]
        )
        location.adapter = self.adapter
        with requests_mock.Mocker() as mocker:
            mocker.patch(f"{REMOTE_URL}/api/dcim/locations/{REMOTE_IDS['l2']}/", json={})
            location.update({"description": "Moved", "parent__name": None})
            self.assertEqual(mocker.last_request.json(), {"description": "Moved", "parent": None})
            location.update({"status__name": "Planned", "parent__name": "Region", "tags": [{"name": "a"}]})
            self.assertEqual(
                mocker.last_request.json(),
                {"status": "Planned", "parent": {"name": "Region"}, "tags": [{"name": "a"}]},
            )

    def test_location_delete(self):
        location = LocationRemoteModel(
            name="Site-1", location_type__name="Site", status__name="Active", description="", pk=REMOTE_IDS["l2"]
        )
        location.adapter = self.adapter
        with requests_mock.Mocker() as mocker:
            mocker.delete(f"{REMOTE_URL}/api/dcim/locations/{REMOTE_IDS['l2']}/", status_code=204)
            location.delete()
        self.assertEqual(mocker.last_request.method, "DELETE")

    def test_tenant_create_update_and_delete(self):
        with requests_mock.Mocker() as mocker:
            mocker.post(f"{REMOTE_URL}/api/tenancy/tenants/", status_code=201, json={})
            mocker.patch(f"{REMOTE_URL}/api/tenancy/tenants/{REMOTE_IDS['t1']}/", json={})
            mocker.delete(f"{REMOTE_URL}/api/tenancy/tenants/{REMOTE_IDS['t1']}/", status_code=204)
            TenantRemoteModel.create(self.adapter, ids={"name": "Tenant A"}, attrs={})
            self.assertEqual(mocker.last_request.json(), {"name": "Tenant A", "tags": []})
            tenant = TenantRemoteModel(name="Tenant A", pk=REMOTE_IDS["t1"])
            tenant.adapter = self.adapter
            tenant.update({"tags": [{"name": "gold"}]})
            self.assertEqual(mocker.last_request.json(), {"tags": [{"name": "gold"}]})
            tenant.delete()
            self.assertEqual(mocker.last_request.method, "DELETE")

    def test_prefix_create(self):
        ids = {"network": "10.0.0.0", "prefix_length": 24, "namespace__name": "Global"}
        attrs = {"tenant__name": "Tenant A", "description": "", "status__name": "Active"}
        with requests_mock.Mocker() as mocker:
            mocker.post(f"{REMOTE_URL}/api/ipam/prefixes/", status_code=201, json={})
            PrefixRemoteModel.create(self.adapter, ids=ids, attrs=attrs)
        self.assertEqual(
            mocker.last_request.json(),
            {
                "network": "10.0.0.0",
                "prefix_length": 24,
                "tenant": {"name": "Tenant A"},
                "namespace": {"name": "Global"},
                "description": "",
                "status": "Active",
                "tags": [],
            },
        )

    def test_prefix_update_and_delete_use_the_prefix_endpoint(self):
        prefix = PrefixRemoteModel(
            network="10.0.0.0",
            prefix_length=24,
            namespace__name="Global",
            status__name="Active",
            description="",
            pk=REMOTE_IDS["p1"],
        )
        prefix.adapter = self.adapter
        with requests_mock.Mocker() as mocker:
            mocker.patch(f"{REMOTE_URL}/api/ipam/prefixes/{REMOTE_IDS['p1']}/", json={})
            mocker.delete(f"{REMOTE_URL}/api/ipam/prefixes/{REMOTE_IDS['p1']}/", status_code=204)
            prefix.update({"description": "Servers", "status__name": "Reserved", "tags": []})
            self.assertEqual(mocker.last_request.json(), {"description": "Servers", "status": "Reserved", "tags": []})
            prefix.delete()
            self.assertEqual(mocker.last_request.method, "DELETE")

    def test_an_error_from_the_remote_is_raised(self):
        with requests_mock.Mocker() as mocker:
            mocker.post(f"{REMOTE_URL}/x/", status_code=400)
            mocker.patch(f"{REMOTE_URL}/x/", status_code=400)
            mocker.delete(f"{REMOTE_URL}/x/", status_code=404)
            for call in (
                lambda: self.adapter.post("/x/", {}),
                lambda: self.adapter.patch("/x/", {}),
                lambda: self.adapter.delete("/x/"),
            ):
                with self.subTest(call=call), self.assertRaises(requests.HTTPError):
                    call()


class TestLookupObject(TestCase):
    """Finding the local object a DiffSync log entry names."""

    def setUp(self):
        self.tenant = Tenant.objects.create(name="Tenant A")
        self.namespace = Namespace.objects.create(name="Lab")
        self.prefix = Prefix.objects.create(
            prefix="10.0.0.0/24", namespace=self.namespace, status=Status.objects.get(name="Active")
        )

    def test_a_prefix_is_found_by_network_length_and_namespace(self):
        self.assertEqual(lookup_example_object("prefix", "10.0.0.0__24__Lab"), self.prefix)
        self.assertIsNone(lookup_example_object("prefix", "10.0.0.0__24__Global"))
        self.assertIsNone(lookup_example_object("prefix", "10.0.0.0__25__Lab"))

    def test_a_tenant_is_found_by_name(self):
        self.assertEqual(lookup_example_object("tenant", "Tenant A"), self.tenant)
        self.assertIsNone(lookup_example_object("tenant", "Tenant B"))

    def test_other_models_are_not_looked_up(self):
        self.assertIsNone(lookup_example_object("location", "Site-1"))

    def test_both_jobs_look_objects_up(self):
        for job_class in (ExampleDataSource, ExampleDataTarget):
            with self.subTest(job=job_class.__name__):
                self.assertEqual(job_class().lookup_object("tenant", "Tenant A"), self.tenant)


class TestDataMappings(TestCase):
    """The object types each Job reports it syncs."""

    def test_each_local_object_type_links_to_its_own_list(self):
        source_links = {mapping.target_name: mapping.target_url for mapping in ExampleDataSource.data_mappings()}
        target_links = {mapping.source_name: mapping.source_url for mapping in ExampleDataTarget.data_mappings()}
        self.assertEqual(len(source_links), len(target_links))
        for name, url in source_links.items():
            with self.subTest(name=name):
                self.assertEqual(target_links[name], url)
        self.assertEqual(source_links["Namespace (local)"], "/ipam/namespaces/")


class TestJobCredentials(TestCase):
    """Where each Job takes the remote URL and token from."""

    def setUp(self):
        self.secret = Secret.objects.create(
            name="remote-token", provider="environment-variable", parameters={"variable": "SSOT_EXAMPLE_TOKEN"}
        )
        self.group = SecretsGroup.objects.create(name="remote")
        SecretsGroupAssociation.objects.create(
            secrets_group=self.group,
            secret=self.secret,
            access_type=SecretsGroupAccessTypeChoices.TYPE_HTTP,
            secret_type=SecretsGroupSecretTypeChoices.TYPE_TOKEN,
        )
        self.integration = ExternalIntegration.objects.create(
            name="Remote", remote_url=REMOTE_URL, secrets_group=self.group
        )

    def run_job(self, job_class, base_class, **kwargs):
        """Run a Job's own `run` with `kwargs`, without the sync its base class would start."""
        job = job_class()
        with mock.patch.object(base_class, "run") as base_run:
            job.run(dryrun=True, **kwargs)
        base_run.assert_called_once()
        return job

    def test_url_and_token_are_taken_from_the_external_integration(self):
        with mock.patch.dict(os.environ, {"SSOT_EXAMPLE_TOKEN": TOKEN}):
            source = self.run_job(ExampleDataSource, DataSource, source=self.integration)
            target = self.run_job(ExampleDataTarget, DataTarget, target=self.integration)
        self.assertEqual((source.source_url, source.source_token), (REMOTE_URL, TOKEN))
        self.assertEqual((target.target_url, target.target_token), (REMOTE_URL, TOKEN))

    def test_url_and_token_are_taken_from_the_form_without_an_integration(self):
        source = self.run_job(ExampleDataSource, DataSource, source_url=REMOTE_URL, source_token="t")
        target = self.run_job(ExampleDataTarget, DataTarget, target_url=REMOTE_URL, target_token="t")
        self.assertEqual((source.source_url, source.source_token), (REMOTE_URL, "t"))
        self.assertEqual((target.target_url, target.target_token), (REMOTE_URL, "t"))

    def test_an_integration_without_a_secrets_group_is_refused(self):
        self.integration.secrets_group = None
        self.integration.save()
        for job_class, base_class, field in (
            (ExampleDataSource, DataSource, "source"),
            (ExampleDataTarget, DataTarget, "target"),
        ):
            with self.subTest(job=job_class.__name__), self.assertRaises(MissingSecretsGroupException):
                with mock.patch.object(base_class, "run"):
                    job_class().run(dryrun=True, **{field: self.integration})

    def test_a_secret_that_cannot_be_read_is_raised(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            for job_class, base_class, field in (
                (ExampleDataSource, DataSource, "source"),
                (ExampleDataTarget, DataTarget, "target"),
            ):
                with self.subTest(job=job_class.__name__), self.assertRaises(SecretError):
                    with mock.patch.object(base_class, "run"):
                        job_class().run(dryrun=True, **{field: self.integration})

    def test_the_adapters_are_given_the_url_and_token(self):
        source, target = ExampleDataSource(), ExampleDataTarget()
        source.source_url, source.source_token = REMOTE_URL, TOKEN
        target.target_url, target.target_token = REMOTE_URL, TOKEN
        source.sync = target.sync = None
        with mock.patch.object(NautobotRemote, "load"), mock.patch.object(examples.NautobotLocal, "load"):
            source.load_source_adapter()
            source.load_target_adapter()
            target.load_source_adapter()
            target.load_target_adapter()
        self.assertEqual((source.source_adapter.url, source.source_adapter.token), (REMOTE_URL, TOKEN))
        self.assertEqual((target.target_adapter.url, target.target_adapter.token), (REMOTE_URL, TOKEN))
        self.assertIsInstance(source.target_adapter, examples.NautobotLocal)
        self.assertIsInstance(target.source_adapter, examples.NautobotLocal)


class TestExampleJobRuns(TransactionTestCase):
    """Running the Jobs end to end against a mocked remote Nautobot."""

    databases = ("default", "job_logs")

    def test_data_source_creates_what_the_remote_reports(self):
        job = get_test_job_model(ExampleDataSource)
        with requests_mock.Mocker() as mocker:
            serve(mocker, remote_data())
            result = run_job_for_testing(
                job, dryrun=False, memory_profiling=False, source_url=REMOTE_URL, source_token=TOKEN
            )
        self.assertEqual(result.status, JobResultStatusChoices.STATUS_SUCCESS, result.traceback)
        site = Location.objects.get(name="Site-1")
        self.assertEqual((site.parent.name, site.location_type.parent.name), ("Region", "Region"))
        self.assertEqual(site.tenant.name, "Tenant A")
        self.assertIn(
            ContentType.objects.get(app_label="ipam", model="prefix"),
            LocationType.objects.get(name="Site").content_types.all(),
        )
        prefix = Prefix.objects.get(network="10.0.0.0", prefix_length=24, namespace__name="Global")
        self.assertEqual(list(prefix.locations.all()), [site])
        self.assertTrue(IPAddress.objects.filter(host="10.0.0.1", parent=prefix).exists())
        self.assertTrue(DeviceType.objects.filter(model="C9300-48P", manufacturer__name="Cisco").exists())
        self.assertFalse(Manufacturer.objects.filter(name="Juniper").exists())
        self.assertTrue(Platform.objects.filter(name="cisco_ios", napalm_driver="ios").exists())
        self.assertTrue(Role.objects.filter(name="Leaf").exists())
        device = Device.objects.get(name="switch-01")
        self.assertEqual((device.location, device.serial, device.platform.name), (site, "FOC1234X0AB", "cisco_ios"))
        self.assertTrue(mocker.called)
        self.assertFalse([request for request in mocker.request_history if request.method != "GET"])

    def test_data_target_dry_run_reports_what_it_would_create(self):
        Tenant.objects.create(name="Local Tenant")
        job = get_test_job_model(ExampleDataTarget)
        data = {path: [] for path in remote_data()}
        with requests_mock.Mocker() as mocker:
            serve(mocker, data)
            result = run_job_for_testing(
                job, dryrun=True, memory_profiling=False, target_url=REMOTE_URL, target_token=TOKEN
            )
        self.assertEqual(result.status, JobResultStatusChoices.STATUS_SUCCESS, result.traceback)
        self.assertFalse([request for request in mocker.request_history if request.method != "GET"])
        sync = Sync.objects.get(job_result=result)
        self.assertIn("Local Tenant", sync.diff["tenant"])
        self.assertEqual(sync.diff["tenant"]["Local Tenant"]["+"], {"tags": []})
