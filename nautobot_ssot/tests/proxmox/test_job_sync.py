"""End-to-end tests that run the Proxmox VE sync job against a mocked Proxmox VE client."""

import os
from unittest.mock import MagicMock, patch

import structlog
from nautobot.apps.testing import TransactionTestCase, run_job_for_testing
from nautobot.dcim.models import Device
from nautobot.extras.choices import JobResultStatusChoices
from nautobot.ipam.models import IPAddress
from nautobot.virtualization.models import Cluster, ClusterType, VirtualMachine

from nautobot_ssot.integrations.proxmox import jobs
from nautobot_ssot.integrations.proxmox.constants import SSOT_CUSTOM_FIELD_KEY
from nautobot_ssot.models import Sync
from nautobot_ssot.tests.utils.job_helpers import get_test_job_model

from .proxmox_fixtures import ProxmoxSyncTestMixin, json_fixture, real_path


def _mock_client():
    """Build a mocked `ProxmoxClient` that returns the JSON fixtures.

    Returns:
        MagicMock: An authenticated client.
    """
    client = MagicMock()
    client.is_authenticated = True
    client.ssl_error = None
    client.last_error = None
    client.get_cluster_status.return_value = json_fixture(f"{real_path}/cluster_status.json")
    client.get_nodes.return_value = json_fixture(f"{real_path}/nodes.json")
    client.get_resources.return_value = json_fixture(f"{real_path}/resources_vm.json")
    client.get_qemu_config.return_value = json_fixture(f"{real_path}/qemu_config.json")
    client.get_qemu_agent_interfaces.return_value = json_fixture(f"{real_path}/qemu_agent_interfaces.json")
    client.get_lxc_config.return_value = json_fixture(f"{real_path}/lxc_config.json")
    client.get_node_network.return_value = json_fixture(f"{real_path}/node_network.json")
    client.get_node_status.return_value = json_fixture(f"{real_path}/node_status.json")
    return client


class TestProxmoxDataSourceRun(ProxmoxSyncTestMixin, TransactionTestCase):
    """Run `ProxmoxDataSource` end to end with a mocked Proxmox VE client."""

    databases = ("default", "job_logs")

    def setUp(self):
        """Mock the Proxmox VE client and the token environment variables."""
        # The job reconfigures structlog for the whole process; restore it after each test.
        structlog_config = structlog.get_config()
        self.addCleanup(lambda: (structlog.reset_defaults(), structlog.configure(**structlog_config)))
        super().setUp()
        self.job = get_test_job_model(jobs.ProxmoxDataSource)
        self.client = _mock_client()
        client_patcher = patch.object(jobs, "ProxmoxClient", return_value=self.client)
        client_patcher.start()
        self.addCleanup(client_patcher.stop)
        env_patcher = patch.dict(
            os.environ,
            {"NAUTOBOT_SSOT_PROXMOX_TOKEN_ID": "svc@pve!nautobot", "NAUTOBOT_SSOT_PROXMOX_TOKEN_SECRET": "secret"},
        )
        env_patcher.start()
        self.addCleanup(env_patcher.stop)

    def _run(self, dryrun=False, cluster_filters=()):
        """Run the job and return its result.

        Args:
            dryrun (bool): Whether to run without writing to Nautobot.
            cluster_filters (Iterable[Cluster]): Clusters to limit the sync to.

        Returns:
            JobResult: The finished job result.
        """
        job_result = run_job_for_testing(
            self.job,
            dryrun=dryrun,
            memory_profiling=False,
            debug=False,
            config=self.config.pk,
            cluster_filters=[cluster.pk for cluster in cluster_filters],
        )
        self.assertEqual(job_result.status, JobResultStatusChoices.STATUS_SUCCESS, job_result.traceback)
        return job_result

    def test_run_creates_nodes_vms_and_ips(self):
        """A run creates the node Devices, Virtual Machines and IP addresses read from Proxmox VE."""
        self._run()

        self.assertTrue(Device.objects.filter(name="pve1").exists())
        self.assertEqual(
            set(VirtualMachine.objects.filter(cluster__name="pve-cluster").values_list("name", flat=True)),
            {"web01", "ct-dns"},
        )
        self.assertTrue(IPAddress.objects.filter(host="10.0.10.50").exists())

    def test_dry_run_writes_nothing(self):
        """A dry run leaves Nautobot without synced objects."""
        self._run(dryrun=True)

        self.assertFalse(VirtualMachine.objects.filter(_custom_field_data__has_key=SSOT_CUSTOM_FIELD_KEY).exists())
        self.assertFalse(Device.objects.filter(name="pve1").exists())

    def test_second_run_changes_nothing(self):
        """Running the job again with unchanged Proxmox VE data creates, updates and deletes nothing."""
        self._run()
        job_result = self._run()

        summary = Sync.objects.get(job_result=job_result).summary
        self.assertEqual((summary["create"], summary["update"], summary["delete"]), (0, 0, 0), summary)

    def test_cluster_filter_leaves_other_clusters_unchanged(self):
        """A run filtered to another cluster neither creates nor deletes VMs of the Proxmox VE cluster."""
        other_cluster = Cluster.objects.create(
            name="Other Cluster", cluster_type=ClusterType.objects.get_or_create(name="Other")[0]
        )
        self._run(cluster_filters=[other_cluster])
        self.assertFalse(VirtualMachine.objects.filter(cluster__name="pve-cluster").exists())

        self._run()
        self._run(cluster_filters=[other_cluster])
        self.assertEqual(VirtualMachine.objects.filter(cluster__name="pve-cluster").count(), 2)

    def test_turning_off_sync_lxc_keeps_containers(self):
        """Containers that are already synced stay in Nautobot when *Sync LXC* is turned off."""
        self._run()
        self.config.sync_lxc = False
        self.config.validated_save()

        self._run()

        self.assertTrue(VirtualMachine.objects.filter(name="ct-dns").exists())

    def test_empty_vm_list_keeps_vms(self):
        """When Proxmox VE returns no VMs, for example to a token without VM permissions, the VMs are kept."""
        self._run()
        self.client.get_resources.return_value = []

        job_result = self._run()

        self.assertEqual(VirtualMachine.objects.filter(cluster__name="pve-cluster").count(), 2)
        self.assertTrue(job_result.job_log_entries.filter(message__contains="returned no Virtual Machines").exists())

    def test_vm_renamed_to_existing_name_keeps_both(self):
        """A VM renamed to the name of a synced VM leaves the synced VM in Nautobot, and the job logs a warning."""
        self._run()
        renamed_vm = {**self.client.get_resources.return_value[0], "vmid": 101}
        self.client.get_resources.return_value = [renamed_vm, *self.client.get_resources.return_value]

        job_result = self._run()

        self.assertEqual(VirtualMachine.objects.filter(name="web01").count(), 1)
        self.assertTrue(job_result.job_log_entries.filter(message__contains="have the same name 'web01'").exists())

    def _move_vms_to_old_cluster(self):
        """Sync the VMs, then put them in another Nautobot cluster, as after a cluster rename in Proxmox VE.

        Returns:
            Cluster: The cluster the VMs are in now.
        """
        self._run()
        old_cluster = Cluster.objects.create(
            name="Old Cluster", cluster_type=ClusterType.objects.get_or_create(name="Other")[0]
        )
        VirtualMachine.objects.filter(cluster__name="pve-cluster").update(cluster=old_cluster)
        return old_cluster

    def test_cluster_filter_on_old_cluster_keeps_vms(self):
        """A filter on the VMs' Nautobot cluster, which Proxmox VE no longer reports, leaves the VMs unchanged."""
        old_cluster = self._move_vms_to_old_cluster()

        self._run(cluster_filters=[old_cluster])

        self.assertEqual(VirtualMachine.objects.filter(cluster=old_cluster).count(), 2)
        self.assertFalse(VirtualMachine.objects.filter(cluster__name="pve-cluster").exists())

    def test_cluster_filter_on_reported_cluster_moves_vms(self):
        """A filter on the cluster Proxmox VE reports moves the VMs to it, without creating duplicates."""
        old_cluster = self._move_vms_to_old_cluster()

        self._run(cluster_filters=[Cluster.objects.get(name="pve-cluster")])

        self.assertEqual(VirtualMachine.objects.filter(cluster__name="pve-cluster").count(), 2)
        self.assertFalse(VirtualMachine.objects.filter(cluster=old_cluster).exists())
