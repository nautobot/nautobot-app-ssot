"""Test vSphere Jobs."""

from copy import deepcopy
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.urls import reverse
from nautobot.apps.testing import TestCase
from nautobot.virtualization.models import Cluster

from nautobot_ssot.integrations.vsphere import jobs
from nautobot_ssot.utils.name_filter import NameFilter

from .vsphere_fixtures import create_default_vsphere_config

CONFIG = settings.PLUGINS_CONFIG.get("nautobot_ssot", {})
BACKUP_CONFIG = deepcopy(CONFIG)


class VsphereJobTest(TestCase):
    """Test the vSphere job."""

    def test_metadata(self):
        """Verify correctness of the Job Meta attributes."""
        self.assertEqual("VMWare vSphere ⟹ Nautobot", jobs.VsphereDataSource.name)
        self.assertEqual("VMWare vSphere ⟹ Nautobot", jobs.VsphereDataSource.Meta.name)
        self.assertEqual("VMWare vSphere", jobs.VsphereDataSource.Meta.data_source)
        self.assertEqual(
            "Sync data from VMWare vSphere into Nautobot.",
            jobs.VsphereDataSource.Meta.description,
        )

    def test_data_mapping(self):
        """Verify correctness of the data_mappings() API."""
        mappings = jobs.VsphereDataSource.data_mappings()

        self.assertEqual("Data Center", mappings[0].source_name)
        self.assertIsNone(mappings[0].source_url)
        self.assertEqual("ClusterGroup", mappings[0].target_name)
        self.assertEqual(reverse("virtualization:clustergroup_list"), mappings[0].target_url)

        self.assertEqual("Cluster", mappings[1].source_name)
        self.assertIsNone(mappings[1].source_url)
        self.assertEqual("Cluster", mappings[1].target_name)
        self.assertEqual(reverse("virtualization:cluster_list"), mappings[1].target_url)

        self.assertEqual("Virtual Machine", mappings[2].source_name)
        self.assertIsNone(mappings[2].source_url)
        self.assertEqual("Virtual Machine", mappings[2].target_name)
        self.assertEqual(reverse("virtualization:virtualmachine_list"), mappings[2].target_url)

        self.assertEqual("VM Interface", mappings[3].source_name)
        self.assertIsNone(mappings[3].source_url)
        self.assertEqual("VMInterface", mappings[3].target_name)
        self.assertEqual(reverse("virtualization:vminterface_list"), mappings[3].target_url)

        self.assertEqual("IP Addresses", mappings[4].source_name)
        self.assertIsNone(mappings[4].source_url)
        self.assertEqual("IP Addresses", mappings[4].target_name)
        self.assertEqual(reverse("ipam:ipaddress_list"), mappings[4].target_url)


class VsphereJobNameFilterTest(TestCase):
    """Test that the Job passes the VM name filter to both adapters."""

    def setUp(self):
        self.job = jobs.VsphereDataSource()
        self.job.config = create_default_vsphere_config()
        self.job.cluster_filters = None
        self.job.debug = False

    def test_name_filter_is_empty_by_default(self):
        self.assertFalse(self.job.vm_name_filter)

    @patch("nautobot_ssot.integrations.vsphere.jobs.DataSource.run")
    def test_run_builds_name_filter_from_patterns(self, mock_run):
        self.job.run(
            config=self.job.config,
            cluster_filters=Cluster.objects.none(),
            vm_include_pattern=r"^web-",
            vm_exclude_pattern=r"-test$",
            dryrun=True,
            debug=False,
        )
        self.assertTrue(mock_run.called)
        self.assertTrue(self.job.vm_name_filter.matches("web-01"))
        self.assertFalse(self.job.vm_name_filter.matches("web-01-test"))
        self.assertFalse(self.job.vm_name_filter.matches("db-01"))

    @patch("nautobot_ssot.integrations.vsphere.jobs.DataSource.run")
    def test_run_rejects_invalid_pattern(self, mock_run):
        with self.assertRaisesRegex(ValueError, "Invalid include pattern"):
            self.job.run(config=self.job.config, cluster_filters=Cluster.objects.none(), vm_include_pattern="web-(")
        mock_run.assert_not_called()

    @patch("nautobot_ssot.integrations.vsphere.jobs.VsphereDiffSync")
    @patch("nautobot_ssot.integrations.vsphere.jobs.VsphereClient")
    @patch("nautobot_ssot.integrations.vsphere.jobs._get_vsphere_client_config", MagicMock())
    def test_load_source_adapter_passes_name_filter(self, mock_client, mock_adapter):
        mock_client.return_value.is_authenticated = True
        self.job.vm_name_filter = NameFilter(include="web")
        self.job.load_source_adapter()
        self.assertIs(mock_adapter.call_args.kwargs["vm_name_filter"], self.job.vm_name_filter)

    @patch("nautobot_ssot.integrations.vsphere.jobs.NBAdapter")
    def test_load_target_adapter_passes_name_filter(self, mock_adapter):
        self.job.vm_name_filter = NameFilter(include="web")
        self.job.load_target_adapter()
        self.assertIs(mock_adapter.call_args.kwargs["vm_name_filter"], self.job.vm_name_filter)


class VsphereJobRunTest(TestCase):
    """Test the checks the Job runs before it starts the sync."""

    def setUp(self):
        self.job = jobs.VsphereDataSource()
        self.config = create_default_vsphere_config()

    @patch("nautobot_ssot.integrations.vsphere.jobs.DataSource.run")
    def test_run_syncs_once(self, mock_run):
        self.job.run(config=self.config, cluster_filters=Cluster.objects.none(), dryrun=True, debug=False)
        mock_run.assert_called_once()

    @patch("nautobot_ssot.integrations.vsphere.jobs.DataSource.run")
    def test_run_stops_when_sync_to_nautobot_disabled(self, mock_run):
        self.config.enable_sync_to_nautobot = False
        with self.assertRaisesRegex(ValueError, "Config not enabled for sync to Nautobot."):
            self.job.run(config=self.config, cluster_filters=Cluster.objects.none(), dryrun=True, debug=False)
        mock_run.assert_not_called()
