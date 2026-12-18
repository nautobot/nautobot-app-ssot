"""Delete-path tests for the Proxmox VE DiffSync models (DB-backed)."""

from nautobot.apps.testing import TestCase
from nautobot.extras.models import Tag
from nautobot.virtualization.models import Cluster, VirtualMachine, VMInterface

from .proxmox_fixtures import (
    ProxmoxSyncTestMixin,
    _get_virtual_machine_dict,
    _get_vm_interface_dict,
    create_default_proxmox_config,
)


class TestProxmoxDiffSyncModelsDelete(ProxmoxSyncTestMixin, TestCase):
    """Delete-path tests: objects absent from the source are removed from Nautobot."""

    def test_virtual_machine_delete(self):
        """A VM no longer present in the source is deleted; the cluster is preserved."""
        source = self._source()
        self._seed_cluster(source)
        vm = source.virtual_machine(**_get_virtual_machine_dict({"name": "web01"}))
        interface = source.interface(**_get_vm_interface_dict({"name": "net0", "virtual_machine__name": "web01"}))
        source.add(vm)
        source.add(interface)
        vm.add_child(interface)
        source.sync_to(self._nb_adapter())
        self.assertTrue(VirtualMachine.objects.filter(name="web01").exists())

        # Re-sync without the VM.
        empty_source = self._source()
        self._seed_cluster(empty_source)
        empty_source.sync_to(self._nb_adapter())

        self.assertFalse(VirtualMachine.objects.filter(name="web01").exists())
        self.assertFalse(VMInterface.objects.filter(name="net0").exists())
        # Clusters use SKIP_UNMATCHED_DST, so they are preserved.
        self.assertTrue(Cluster.objects.filter(name="TestCluster").exists())

    def test_tag_model_not_deleted(self):
        """A Tag no longer present in the source is kept, since tags are shared."""
        source = self._source()
        self._seed_cluster(source)
        tag = source.tag(name="custom-tag")
        source.add(tag)
        source.sync_to(self._nb_adapter())
        self.assertTrue(Tag.objects.filter(name="custom-tag").exists())

        empty_source = self._source()
        self._seed_cluster(empty_source)
        empty_source.sync_to(self._nb_adapter())
        self.assertTrue(Tag.objects.filter(name="custom-tag").exists())

    def test_virtual_machine_from_other_config_not_deleted(self):
        """A VM that another config synced is kept, even when both configs use the same Cluster name."""
        source = self._source()
        self._seed_cluster(source)
        source.add(source.virtual_machine(**_get_virtual_machine_dict({"name": "web01"})))
        source.sync_to(self._nb_adapter())
        self.assertTrue(VirtualMachine.objects.filter(name="web01").exists())

        other_config = create_default_proxmox_config(name="OtherConfig")
        empty_source = self._source()
        self._seed_cluster(empty_source)
        empty_source.sync_to(self._nb_adapter(config=other_config))
        self.assertTrue(VirtualMachine.objects.filter(name="web01").exists())

    def test_skipped_virtual_machine_not_deleted(self):
        """A VM the source adapter skipped is kept, matched on its VMID even after a rename in Proxmox VE."""
        source = self._source()
        self._seed_cluster(source)
        source.add(source.virtual_machine(**_get_virtual_machine_dict({"name": "web01", "vmid": 100})))
        source.sync_to(self._nb_adapter())

        # The VM was renamed in Proxmox VE and then skipped, so the source has neither name.
        empty_source = self._source()
        self._seed_cluster(empty_source)
        empty_source.sync_to(self._nb_adapter(skipped_vmids={100}))
        self.assertTrue(VirtualMachine.objects.filter(name="web01").exists())
