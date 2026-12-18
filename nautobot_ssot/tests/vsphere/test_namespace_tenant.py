"""Tests for syncing vSphere Prefixes and IP Addresses into a chosen Namespace, with a chosen Tenant."""

from unittest.mock import MagicMock, patch

from nautobot.apps.testing import TestCase
from nautobot.extras.management import populate_status_choices
from nautobot.extras.models.statuses import Status
from nautobot.extras.models.tags import Tag
from nautobot.ipam.models import IPAddress, Namespace, Prefix
from nautobot.tenancy.models import Tenant
from nautobot.virtualization.models import Cluster, ClusterGroup, ClusterType, VirtualMachine, VMInterface

from nautobot_ssot.integrations.vsphere import jobs
from nautobot_ssot.integrations.vsphere.diffsync.adapters.adapter_nautobot import NBAdapter
from nautobot_ssot.integrations.vsphere.diffsync.adapters.adapter_vsphere import VsphereDiffSync

from .vsphere_fixtures import create_default_vsphere_config

SYNCED_TAG = "SSoT Synced from vSphere"


class TestTheJobOptions(TestCase):
    """The Namespace and Tenant options on the job form."""

    def setUp(self):
        self.job = jobs.VsphereDataSource()
        self.config = create_default_vsphere_config()
        self.namespace = Namespace.objects.create(name="Tenant-A")
        self.tenant = Tenant.objects.create(name="Customer A")

    @patch("nautobot_ssot.integrations.vsphere.jobs.DataSource.run")
    def test_global_and_no_tenant_unless_chosen(self, _):
        self.job.run(config=self.config, cluster_filters=Cluster.objects.none(), dryrun=True, debug=False)

        self.assertEqual(self.job.namespace.name, "Global")
        self.assertIsNone(self.job.tenant)

    @patch("nautobot_ssot.integrations.vsphere.jobs.DataSource.run")
    def test_the_chosen_namespace_and_tenant_are_used(self, _):
        self.job.run(
            config=self.config,
            cluster_filters=Cluster.objects.none(),
            namespace=self.namespace,
            tenant=self.tenant,
            dryrun=True,
            debug=False,
        )

        self.assertEqual(self.job.namespace, self.namespace)
        self.assertEqual(self.job.tenant, self.tenant)

    @patch("nautobot_ssot.integrations.vsphere.jobs.NBAdapter")
    @patch("nautobot_ssot.integrations.vsphere.jobs.VsphereDiffSync")
    @patch("nautobot_ssot.integrations.vsphere.jobs.VsphereClient")
    @patch("nautobot_ssot.integrations.vsphere.jobs._get_vsphere_client_config", MagicMock())
    def test_both_adapters_are_given_them(self, mock_client, mock_vsphere, mock_nautobot):
        mock_client.return_value.is_authenticated = True
        self.job.config = self.config
        self.job.cluster_filters = None
        self.job.debug = False
        self.job.namespace, self.job.tenant = self.namespace, self.tenant

        self.job.load_source_adapter()
        self.job.load_target_adapter()

        for adapter in (mock_vsphere, mock_nautobot):
            with self.subTest(adapter=adapter):
                self.assertEqual(adapter.call_args.kwargs["namespace"], self.namespace)
                self.assertEqual(adapter.call_args.kwargs["tenant"], self.tenant)


class TestLoadingFromVsphere(TestCase):
    """What the vSphere adapter reports for each address."""

    INTERFACES = [
        {
            "mac_address": "00:50:56:b5:e5:5f",
            "ip": {"ip_addresses": [{"ip_address": "10.0.0.5", "prefix_length": 24, "state": "PREFERRED"}]},
        }
    ]

    def loaded(self, **kwargs):
        """Return a vSphere adapter that has loaded the address in INTERFACES."""
        adapter = VsphereDiffSync(
            job=MagicMock(), client=MagicMock(), config=create_default_vsphere_config(), cluster_filters=None, **kwargs
        )
        interface, virtual_machine = MagicMock(), MagicMock()
        interface.name, virtual_machine.name = "Network adapter 1", "web-01"
        adapter.load_ip_addresses(self.INTERFACES, "00:50:56:b5:e5:5f", interface, virtual_machine)
        adapter.load_ip_map()
        return adapter

    def test_global_and_no_tenant_by_default(self):
        adapter = self.loaded()

        prefix = adapter.get_all("prefix")[0]
        self.assertEqual(prefix.namespace__name, "Global")
        self.assertIsNone(prefix.tenant__name)
        self.assertIsNone(adapter.get_all("ip_address")[0].tenant__name)

    def test_the_chosen_namespace_and_tenant(self):
        adapter = self.loaded(namespace=Namespace(name="Tenant-A"), tenant=Tenant(name="Customer A"))

        prefix = adapter.get_all("prefix")[0]
        self.assertEqual(prefix.namespace__name, "Tenant-A")
        self.assertEqual(prefix.tenant__name, "Customer A")
        self.assertEqual(adapter.get_all("ip_address")[0].tenant__name, "Customer A")


class _NautobotTestCase(TestCase):
    """A VM in Nautobot, and the same subnet already in the Global Namespace."""

    def setUp(self):
        populate_status_choices()
        self.config = create_default_vsphere_config()
        self.config.sync_tagged_only = False
        self.config.sync_vsphere_tags = False
        active = Status.objects.get(name="Active")
        synced_tag, _ = Tag.objects.get_or_create(name=SYNCED_TAG)
        self.namespace = Namespace.objects.create(name="Tenant-A")
        self.tenant = Tenant.objects.create(name="Customer A")
        cluster = Cluster.objects.create(
            name="TestCluster",
            cluster_group=ClusterGroup.objects.get_or_create(name="TestClusterGroup")[0],
            cluster_type=ClusterType.objects.get_or_create(name="VMWare vSphere")[0],
        )
        self.vm = VirtualMachine.objects.create(name="web-01", status=active, cluster=cluster)
        self.vm.tags.add(synced_tag)
        VMInterface.objects.create(
            virtual_machine=self.vm, name="Network adapter 1", status=active, mac_address="00:50:56:B5:E5:5F"
        )
        self.global_prefix = Prefix.objects.create(
            prefix="10.0.0.0/24", namespace=Namespace.objects.get(name="Global"), status=active
        )
        self.global_ip = IPAddress.objects.create(address="10.0.0.5/24", status=active)
        self.global_ip.tags.add(synced_tag)

    def nautobot(self, **kwargs):
        """Return a loaded Nautobot adapter."""
        adapter = NBAdapter(job=MagicMock(), config=self.config, cluster_filters=None, **kwargs)
        adapter.load()
        return adapter

    def sync(self, **kwargs):
        """Sync a vSphere side reporting 10.0.0.5/24 as web-01's primary address into Nautobot."""
        vsphere = VsphereDiffSync(
            job=MagicMock(), client=MagicMock(), config=self.config, cluster_filters=None, **kwargs
        )
        vsphere.add(vsphere.tag(name=SYNCED_TAG))
        vm = vsphere.virtual_machine(
            name="web-01",
            cluster__name="TestCluster",
            status__name="Active",
            primary_ip4__host="10.0.0.5",
            tags=[{"name": SYNCED_TAG}],
        )
        vsphere.add(vm)
        interface = vsphere.interface(
            name="Network adapter 1",
            virtual_machine__name="web-01",
            enabled=True,
            status__name="Active",
            mac_address="00:50:56:B5:E5:5F",
        )
        vsphere.add(interface)
        vm.add_child(interface)
        vsphere.add(
            vsphere.prefix(
                network="10.0.0.0",
                prefix_length=24,
                namespace__name=vsphere.namespace_name,
                status__name="Active",
                type="network",
                tenant__name=vsphere.tenant_name,
            )
        )
        vsphere.add(
            vsphere.ip_address(
                host="10.0.0.5",
                mask_length=24,
                status__name="Active",
                vm_interfaces=[{"name": "Network adapter 1", "virtual_machine__name": "web-01"}],
                tenant__name=vsphere.tenant_name,
            )
        )
        nautobot = self.nautobot(**kwargs)
        vsphere.sync_to(nautobot)
        return nautobot


class TestSyncingIntoANamespace(_NautobotTestCase):
    """What reaches Nautobot."""

    def test_an_overlapping_subnet_is_created_in_the_chosen_namespace(self):
        self.sync(namespace=self.namespace, tenant=self.tenant)

        prefix = Prefix.objects.get(namespace=self.namespace, network="10.0.0.0", prefix_length=24)
        address = IPAddress.objects.get(host="10.0.0.5", parent__namespace=self.namespace)
        self.assertEqual(prefix.tenant, self.tenant)
        self.assertEqual(address.tenant, self.tenant)
        self.assertEqual(address.parent, prefix)
        self.assertIn("Network adapter 1", [interface.name for interface in address.vm_interfaces.all()])

    def test_the_global_records_are_left_alone(self):
        self.sync(namespace=self.namespace, tenant=self.tenant)

        self.global_prefix.refresh_from_db()
        self.global_ip.refresh_from_db()
        self.assertIsNone(self.global_prefix.tenant)
        self.assertIsNone(self.global_ip.tenant)
        self.assertEqual(self.global_ip.vm_interfaces.count(), 0)

    def test_the_primary_ip_is_the_address_in_the_chosen_namespace(self):
        self.sync(namespace=self.namespace, tenant=self.tenant)

        self.vm.refresh_from_db()
        self.assertEqual(self.vm.primary_ip4.parent.namespace, self.namespace)

    def test_without_a_tenant_one_set_in_nautobot_is_kept(self):
        self.global_prefix.tenant = self.tenant
        self.global_prefix.validated_save()

        self.sync()

        self.global_prefix.refresh_from_db()
        self.assertEqual(self.global_prefix.tenant, self.tenant)


class TestLoadingFromNautobot(_NautobotTestCase):
    """What the Nautobot adapter reads back."""

    def test_only_the_chosen_namespace_is_loaded(self):
        adapter = self.nautobot(namespace=self.namespace)

        self.assertEqual(adapter.get_all("prefix"), [])
        self.assertEqual(adapter.get_all("ip_address"), [])

    def test_global_is_loaded_by_default(self):
        adapter = self.nautobot()

        self.assertEqual([prefix.namespace__name for prefix in adapter.get_all("prefix")], ["Global"])
        self.assertEqual([address.host for address in adapter.get_all("ip_address")], ["10.0.0.5"])

    def test_the_tenant_is_loaded_when_the_job_assigns_one(self):
        self.global_prefix.tenant = self.tenant
        self.global_prefix.validated_save()

        adapter = self.nautobot(tenant=self.tenant)

        self.assertEqual(adapter.get_all("prefix")[0].tenant__name, "Customer A")

    def test_the_tenant_is_read_as_none_when_the_job_assigns_none(self):
        self.global_prefix.tenant = self.tenant
        self.global_prefix.validated_save()

        self.assertIsNone(self.nautobot().get_all("prefix")[0].tenant__name)
