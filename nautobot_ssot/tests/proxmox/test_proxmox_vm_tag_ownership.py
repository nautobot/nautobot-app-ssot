"""Tests for which VM tags the Proxmox VE sync adds, removes, and leaves alone."""

from diffsync.enum import DiffSyncFlags
from django.apps import apps as django_apps
from django.contrib.contenttypes.models import ContentType
from nautobot.apps.testing import TestCase
from nautobot.extras.models import MetadataType, Tag
from nautobot.virtualization.models import VirtualMachine

from nautobot_ssot.integrations.proxmox.constants import PROXMOX_TAG_METADATA_TYPE, SSOT_TAG_NAME
from nautobot_ssot.integrations.proxmox.diffsync.models.base import proxmox_tags
from nautobot_ssot.integrations.proxmox.signals import nautobot_database_ready_callback

from .proxmox_fixtures import ProxmoxSyncTestMixin, _get_virtual_machine_dict


class TestProxmoxVMTagOwnership(ProxmoxSyncTestMixin, TestCase):
    """The sync only manages tags marked as coming from Proxmox VE."""

    def _sync_vm_with_proxmox_tags(self, tag_names, flags=DiffSyncFlags.NONE):
        """Sync VM `web01` with the given Proxmox VE tags.

        Args:
            tag_names (list[str]): The tags Proxmox VE reports for the VM.
            flags (DiffSyncFlags): Flags for the sync.
        """
        source = self._source()
        self._seed_cluster(source)
        for name in tag_names:
            source.add(source.tag(name=name))
        tags = sorted(({"name": name} for name in [*tag_names, SSOT_TAG_NAME]), key=lambda item: item["name"].lower())
        source.add(source.virtual_machine(**_get_virtual_machine_dict({"name": "web01", "tags": tags})))
        source.sync_to(self._nb_adapter(), flags=flags)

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

    def test_tag_created_by_sync_is_marked(self):
        """A Tag the sync creates from Proxmox VE is marked; the SSoT tag is not."""
        self._sync_vm_with_proxmox_tags(["prod"])

        self.assertEqual(set(proxmox_tags().values_list("name", flat=True)), {"prod"})

    def test_existing_tag_is_not_marked_or_removed(self):
        """A Tag that already exists in Nautobot is added from Proxmox VE but never marked or removed from VMs."""
        existing = Tag.objects.create(name="prod")
        existing.content_types.add(ContentType.objects.get_for_model(VirtualMachine))

        self._sync_vm_with_proxmox_tags(["prod"])
        self.assertIn("prod", self._vm_tag_names())

        self._sync_vm_with_proxmox_tags([])

        self.assertNotIn(existing, proxmox_tags())
        self.assertIn("prod", self._vm_tag_names())

    def test_missing_metadata_type_fails_only_the_tag(self):
        """Without the "Proxmox VE Tag" MetadataType only the Tag fails; a later run creates and marks it."""
        MetadataType.objects.filter(name=PROXMOX_TAG_METADATA_TYPE).delete()

        self._sync_vm_with_proxmox_tags(["prod"], flags=DiffSyncFlags.CONTINUE_ON_FAILURE)

        self.assertFalse(Tag.objects.filter(name="prod").exists())
        self.assertEqual(self._vm_tag_names(), {SSOT_TAG_NAME})

        nautobot_database_ready_callback(sender=None, apps=django_apps)
        self._sync_vm_with_proxmox_tags(["prod"])

        self.assertIn("prod", proxmox_tags().values_list("name", flat=True))
        self.assertEqual(self._vm_tag_names(), {"prod", SSOT_TAG_NAME})

    def test_proxmox_tags_kept_when_tag_sync_is_off(self):
        """Turning off `sync_proxmox_tags` leaves Proxmox VE tags already on VMs in place."""
        self._sync_vm_with_proxmox_tags(["prod"])
        self.config.sync_proxmox_tags = False

        self._sync_vm_with_proxmox_tags([])

        self.assertEqual(self._vm_tag_names(), {"prod", SSOT_TAG_NAME})
