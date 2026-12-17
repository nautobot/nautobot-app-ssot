"""Tests for syncing a Virtual Machine's guest OS from vSphere to its Platform in Nautobot."""

from unittest.mock import MagicMock, patch

import responses
from nautobot.apps.testing import TestCase
from nautobot.dcim.models import Platform
from nautobot.extras.management import populate_status_choices
from nautobot.extras.models.statuses import Status
from nautobot.extras.models.tags import Tag
from nautobot.virtualization.models import Cluster, ClusterGroup, ClusterType, VirtualMachine
from requests import Session

from nautobot_ssot.integrations.vsphere.diffsync.adapters.adapter_nautobot import NBAdapter
from nautobot_ssot.integrations.vsphere.diffsync.adapters.adapter_vsphere import VsphereDiffSync
from nautobot_ssot.integrations.vsphere.utilities.vsphere_client import VsphereClient, VsphereConfig
from nautobot_ssot.tests.vsphere.utilities import _get_virtual_machine_dict

from .vsphere_fixtures import create_default_vsphere_config

DETAILS = {"power_state": "POWERED_ON", "guest_OS": "UBUNTU_64", "nics": [], "disks": []}


def identity_response(ok=True, status_code=200, value=None):
    """Return a mocked response from the guest identity endpoint."""
    response = MagicMock(ok=ok, status_code=status_code)
    response.json.return_value = {"value": value}
    return response


class TestTheSetting(TestCase):
    """The Sync Guest OS setting on the vSphere config."""

    def test_off_by_default(self):
        self.assertFalse(create_default_vsphere_config().sync_guest_os)


class TestTheGuestIdentityCall(TestCase):
    """The client call for the guest OS VMware Tools reports."""

    @patch.object(Session, "post")
    def setUp(self, mock_post):  # pylint: disable=arguments-differ
        mock_post.return_value.status_code = 200
        mock_post.return_value.json.return_value = {"value": "fake-session-id"}
        self.client = VsphereClient(
            VsphereConfig(
                vsphere_uri="https://vcenter.local",
                username="user",
                password="pass",  # noqa: S106
                verify_ssl=False,
                vm_status_map={},
                ip_status_map={},
                vm_interface_map={},
                primary_ip_sort_by="Lowest",
                ignore_link_local=True,
                use_clusters=True,
                sync_tagged_only=False,
                debug=False,
            )
        )

    @responses.activate
    def test_asks_for_the_guest_identity_of_the_vm(self):
        responses.add(
            responses.GET,
            "https://vcenter.local/rest/vcenter/vm/vm-1012/guest/identity",
            json={"value": {"full_name": {"default_message": "Ubuntu Linux (64-bit)"}}},
        )

        response = self.client.get_vm_guest_identity("vm-1012")

        self.assertEqual(response.json()["value"]["full_name"]["default_message"], "Ubuntu Linux (64-bit)")


class TestReadingTheGuestOS(TestCase):
    """What the vSphere adapter reports as a Virtual Machine's guest OS."""

    def setUp(self):
        self.config = create_default_vsphere_config()
        self.config.sync_guest_os = True
        self.adapter = VsphereDiffSync(job=MagicMock(), client=MagicMock(), config=self.config, cluster_filters=None)

    def test_the_name_vmware_tools_reports_is_preferred(self):
        self.adapter.client.get_vm_guest_identity.return_value = identity_response(
            value={"full_name": {"default_message": "Ubuntu Linux (64-bit)"}}
        )

        self.assertEqual(self.adapter.get_guest_os("vm-1", DETAILS), "Ubuntu Linux (64-bit)")
        self.adapter.client.get_vm_guest_identity.assert_called_once_with("vm-1")

    def test_the_configured_guest_os_is_used_when_tools_reports_no_name(self):
        self.adapter.client.get_vm_guest_identity.return_value = identity_response(value={"full_name": {}})

        self.assertEqual(self.adapter.get_guest_os("vm-1", DETAILS), "UBUNTU_64")

    def test_the_configured_guest_os_is_used_when_tools_is_not_running(self):
        self.adapter.client.get_vm_guest_identity.return_value = identity_response(ok=False, status_code=503)

        self.assertEqual(self.adapter.get_guest_os("vm-1", DETAILS), "UBUNTU_64")
        self.assertIn("503", self.adapter.job.log_debug.call_args.kwargs["message"])

    def test_tools_is_not_asked_about_a_vm_that_is_off(self):
        details = {**DETAILS, "power_state": "POWERED_OFF"}

        self.assertEqual(self.adapter.get_guest_os("vm-1", details), "UBUNTU_64")
        self.adapter.client.get_vm_guest_identity.assert_not_called()

    def test_none_when_vsphere_reports_no_guest_os(self):
        details = {**DETAILS, "power_state": "POWERED_OFF", "guest_OS": ""}

        self.assertIsNone(self.adapter.get_guest_os("vm-1", details))

    def test_the_guest_os_is_the_vm_platform(self):
        self.adapter.client.get_vm_guest_identity.return_value = identity_response(ok=False, status_code=503)
        self.adapter._add_diffsync_virtualmachine(  # pylint: disable=protected-access
            {"vm": "vm-1", "name": "web-01", "cpu_count": 2, "memory_size_MiB": 1024, "power_state": "POWERED_ON"},
            DETAILS,
            "TestCluster",
            [],
        )

        vm = self.adapter.get("virtual_machine", {"name": "web-01", "cluster__name": "TestCluster"})
        self.assertEqual(vm.platform__name, "UBUNTU_64")

    def test_with_the_setting_off_no_platform_is_reported_or_asked_for(self):
        self.config.sync_guest_os = False
        self.adapter._add_diffsync_virtualmachine(  # pylint: disable=protected-access
            {"vm": "vm-1", "name": "web-01", "cpu_count": 2, "memory_size_MiB": 1024, "power_state": "POWERED_ON"},
            DETAILS,
            "TestCluster",
            [],
        )

        vm = self.adapter.get("virtual_machine", {"name": "web-01", "cluster__name": "TestCluster"})
        self.assertIsNone(vm.platform__name)
        self.adapter.client.get_vm_guest_identity.assert_not_called()


class TestWritingThePlatform(TestCase):
    """What reaches Nautobot."""

    def setUp(self):
        populate_status_choices()
        self.config = create_default_vsphere_config()
        self.config.sync_tagged_only = False
        self.config.sync_vsphere_tags = False
        Tag.objects.get_or_create(name="SSoT Synced from vSphere")
        cluster = Cluster.objects.create(
            name="TestCluster",
            cluster_group=ClusterGroup.objects.get_or_create(name="TestClusterGroup")[0],
            cluster_type=ClusterType.objects.get_or_create(name="VMWare vSphere")[0],
        )
        self.hand_set = Platform.objects.create(name="Set by hand")
        self.vm = VirtualMachine.objects.create(
            name="TestVM",
            status=Status.objects.get(name="Active"),
            vcpus=3,
            memory=4096,
            disk=50,
            cluster=cluster,
            platform=self.hand_set,
        )

    def sync(self, platform_name):
        """Sync a vSphere side reporting `platform_name` for the test VM into Nautobot, returning the Nautobot adapter."""
        vsphere = VsphereDiffSync(job=MagicMock(), client=MagicMock(), config=self.config, cluster_filters=None)
        vsphere.add(vsphere.tag(name="SSoT Synced from vSphere"))
        vsphere.add(
            vsphere.virtual_machine(
                **_get_virtual_machine_dict(
                    {
                        "name": "TestVM",
                        "tags": [{"name": "SSoT Synced from vSphere"}],
                        "platform__name": platform_name,
                    }
                )
            )
        )
        nautobot = NBAdapter(job=MagicMock(), config=self.config, cluster_filters=None)
        nautobot.load()
        vsphere.sync_to(nautobot)
        self.vm.refresh_from_db()
        return nautobot

    def test_a_missing_platform_is_created_and_set(self):
        self.config.sync_guest_os = True

        nautobot = self.sync("Ubuntu Linux (64-bit)")

        self.assertEqual(self.vm.platform.name, "Ubuntu Linux (64-bit)")
        self.assertIn("Created Platform Ubuntu Linux (64-bit)", nautobot.job.logger.info.call_args.args[0])

    def test_an_existing_platform_is_reused(self):
        self.config.sync_guest_os = True
        existing = Platform.objects.create(name="UBUNTU_64")

        self.sync("UBUNTU_64")

        self.assertEqual(self.vm.platform, existing)
        self.assertEqual(Platform.objects.filter(name="UBUNTU_64").count(), 1)

    def test_with_the_setting_off_a_platform_set_in_nautobot_is_kept(self):
        self.sync(None)

        self.assertEqual(self.vm.platform, self.hand_set)


class TestLoadingThePlatformFromNautobot(TestCase):
    """What the Nautobot adapter reads back for a Virtual Machine's Platform."""

    def setUp(self):
        populate_status_choices()
        self.config = create_default_vsphere_config()
        self.config.sync_tagged_only = False
        cluster = Cluster.objects.create(
            name="TestCluster",
            cluster_group=ClusterGroup.objects.get_or_create(name="TestClusterGroup")[0],
            cluster_type=ClusterType.objects.get_or_create(name="VMWare vSphere")[0],
        )
        self.vm = VirtualMachine.objects.create(
            name="TestVM", status=Status.objects.get(name="Active"), cluster=cluster
        )

    def loaded_platform(self):
        """Return the Platform name the Nautobot adapter loads for the test VM."""
        adapter = NBAdapter(job=MagicMock(), config=self.config, cluster_filters=None)
        adapter.load()
        return adapter.get("virtual_machine", {"name": "TestVM", "cluster__name": "TestCluster"}).platform__name

    def test_the_platform_name_when_the_setting_is_on(self):
        self.config.sync_guest_os = True
        self.vm.platform = Platform.objects.create(name="UBUNTU_64")
        self.vm.validated_save()

        self.assertEqual(self.loaded_platform(), "UBUNTU_64")

    def test_none_for_a_vm_without_a_platform(self):
        self.config.sync_guest_os = True

        self.assertIsNone(self.loaded_platform())

    def test_none_when_the_setting_is_off(self):
        self.vm.platform = Platform.objects.create(name="UBUNTU_64")
        self.vm.validated_save()

        self.assertIsNone(self.loaded_platform())
