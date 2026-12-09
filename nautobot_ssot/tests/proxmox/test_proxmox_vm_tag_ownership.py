"""Tests for which VM tags the Proxmox VE sync adds, removes, and leaves alone."""

from django.contrib.contenttypes.models import ContentType
from nautobot.apps.testing import TestCase
from nautobot.extras.models import Tag
from nautobot.virtualization.models import VirtualMachine

from nautobot_ssot.integrations.proxmox.constants import SSOT_TAG_NAME
from nautobot_ssot.integrations.proxmox.diffsync.models.base import proxmox_tags

from .proxmox_fixtures import ProxmoxSyncTestMixin, _get_virtual_machine_dict


class TestProxmoxVMTagOwnership(ProxmoxSyncTestMixin, TestCase):
    """The sync only manages tags marked as coming from Proxmox VE."""

    def _sync_vm_with_proxmox_tags(self, tag_names):
        """Sync VM `web01` with the given Proxmox VE tags.

        Args:
            tag_names (list[str]): The tags Proxmox VE reports for the VM.
        """
        source = self._source()
        self._seed_cluster(source)
        for name in tag_names:
            source.add(source.tag(name=name, description="", proxmox_tag=True))
        tags = sorted(({"name": name} for name in [*tag_names, SSOT_TAG_NAME]), key=lambda item: item["name"].lower())
        source.add(source.virtual_machine(**_get_virtual_machine_dict({"name": "web01", "tags": tags})))
        source.sync_to(self._nb_adapter())

    @staticmethod
    def _vm_tag_names():
        """Return the names of the tags on VM `web01`.

        Returns:
            set[str]: The tag names.
        """
        return set(VirtualMachine.objects.get(name="web01").tags.values_list("name", flat=True))

    def test_tag_added_in_nautobot_is_kept(self):
        """A tag added to a VM in Nautobot stays when the sync changes the VM's Proxmox VE tags."""
        self._sync_vm_with_proxmox_tags(["prod"])
        manual_tag = Tag.objects.create(name="owner-team")
        manual_tag.content_types.add(ContentType.objects.get_for_model(VirtualMachine))
        VirtualMachine.objects.get(name="web01").tags.add(manual_tag)

        self._sync_vm_with_proxmox_tags(["prod", "web"])

        self.assertEqual(self._vm_tag_names(), {"owner-team", "prod", "web", SSOT_TAG_NAME})

    def test_tag_removed_in_proxmox_is_removed(self):
        """A Proxmox VE tag that is no longer reported is removed from the VM."""
        self._sync_vm_with_proxmox_tags(["prod", "web"])

        self._sync_vm_with_proxmox_tags(["web"])

        self.assertEqual(self._vm_tag_names(), {"web", SSOT_TAG_NAME})

    def test_existing_tag_reported_by_proxmox_is_marked(self):
        """A Tag that already exists in Nautobot is marked once Proxmox VE reports it."""
        existing = Tag.objects.create(name="prod")
        existing.content_types.add(ContentType.objects.get_for_model(VirtualMachine))

        self._sync_vm_with_proxmox_tags(["prod"])

        self.assertIn(existing, proxmox_tags())
        self.assertNotIn(SSOT_TAG_NAME, proxmox_tags().values_list("name", flat=True))

    def test_proxmox_tags_kept_when_tag_sync_is_off(self):
        """Turning off `sync_proxmox_tags` leaves Proxmox VE tags already on VMs in place."""
        self._sync_vm_with_proxmox_tags(["prod"])
        self.config.sync_proxmox_tags = False

        self._sync_vm_with_proxmox_tags([])

        self.assertEqual(self._vm_tag_names(), {"prod", SSOT_TAG_NAME})
