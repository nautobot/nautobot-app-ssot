"""Tests for keeping a Prefix's VLANs in line with Infoblox on update (GitHub issue #425)."""

from unittest.mock import Mock

from django.contrib.contenttypes.models import ContentType
from nautobot.apps.testing import TestCase
from nautobot.dcim.models import Location, LocationType
from nautobot.extras.models import Relationship, RelationshipAssociation, Status
from nautobot.ipam.models import VLAN, Namespace, Prefix, VLANGroup

from nautobot_ssot.integrations.infoblox.diffsync.adapters.infoblox import InfobloxAdapter
from nautobot_ssot.integrations.infoblox.diffsync.adapters.nautobot import NautobotAdapter
from nautobot_ssot.tests.infoblox.fixtures_infoblox import create_default_infoblox_config, create_prefix_relationship


class TestNautobotNetworkVlanUpdate(TestCase):
    """Verify updating a Prefix adds, replaces and removes its VLANs to match Infoblox."""

    def setUp(self):
        """Create a Prefix assigned to VLAN 10 in Nautobot, and VLANs 10 and 20 on both sides."""
        create_prefix_relationship()
        self.relationship = Relationship.objects.get(label="Prefix -> VLAN")
        self.config = create_default_infoblox_config()
        self.config.infoblox_sync_filters = [{"network_view": "dev"}]
        status = Status.objects.get_or_create(name="Active")[0]
        location_type = LocationType.objects.get_or_create(name="Test LocationType 1")[0]
        location_type.content_types.add(ContentType.objects.get_for_model(Prefix))
        location = Location.objects.get_or_create(name="Test Location 1", location_type=location_type, status=status)[0]
        group = VLANGroup.objects.get_or_create(name="Test Group", location=location)[0]
        other_group = VLANGroup.objects.get_or_create(name="Other Group", location=location)[0]
        self.vlan10 = VLAN.objects.create(vid=10, name="VLAN 10", vlan_group=group, status=status)
        self.vlan20 = VLAN.objects.create(vid=20, name="VLAN 20", vlan_group=group, status=status)
        self.other_vlan10 = VLAN.objects.create(vid=10, name="VLAN 10", vlan_group=other_group, status=status)
        namespace = Namespace.objects.get_or_create(name="dev")[0]
        self.prefix = Prefix.objects.create(
            prefix="10.0.0.0/8", status=status, type="network", namespace=namespace, vlan=self.vlan10
        )
        self._associate(self.vlan10)

        self.infoblox_adapter = InfobloxAdapter(conn=Mock(), config=self.config)
        self.infoblox_adapter.add(self.infoblox_adapter.namespace(name="dev", ext_attrs={}))
        for group_name in ("Test Group", "Other Group"):
            self.infoblox_adapter.add(self.infoblox_adapter.vlangroup(name=group_name, description="", ext_attrs={}))
        for vlan in (self.vlan10, self.vlan20, self.other_vlan10):
            self.infoblox_adapter.add(
                self.infoblox_adapter.vlan(
                    vid=vlan.vid,
                    name=vlan.name,
                    vlangroup=vlan.vlan_group.name,
                    status="ASSIGNED",
                    description="",
                    ext_attrs={},
                )
            )

    def _associate(self, vlan):
        RelationshipAssociation.objects.create(
            relationship=self.relationship,
            source_type=ContentType.objects.get_for_model(Prefix),
            source_id=self.prefix.id,
            destination_type=ContentType.objects.get_for_model(VLAN),
            destination_id=vlan.id,
        )

    def _sync(self, vlans):
        self.infoblox_adapter.add(
            self.infoblox_adapter.prefix(
                network="10.0.0.0/8",
                description="",
                namespace="dev",
                status="Active",
                network_type="network",
                ext_attrs={},
                vlans=vlans,
            )
        )
        nb_adapter = NautobotAdapter(config=self.config)
        nb_adapter.job = Mock(debug=True, logger=Mock())
        nb_adapter.load()
        self.infoblox_adapter.sync_to(nb_adapter)
        self.prefix.refresh_from_db()

    def _associated_vlans(self):
        return set(
            RelationshipAssociation.objects.filter(
                relationship=self.relationship, source_id=self.prefix.id
            ).values_list("destination_id", flat=True)
        )

    def test_vlan_replaced(self):
        """Moving the Prefix to another VLAN replaces the association and the Prefix's VLAN."""
        self._sync({20: {"vid": 20, "name": "VLAN 20", "group": "Test Group"}})
        self.assertEqual(self._associated_vlans(), {self.vlan20.id})
        self.assertEqual(self.prefix.vlan, self.vlan20)

    def test_vlan_removed(self):
        """Removing the VLAN in Infoblox removes the association and clears the Prefix's VLAN."""
        self._sync({})
        self.assertEqual(self._associated_vlans(), set())
        self.assertIsNone(self.prefix.vlan)

    def test_vlan_missing_from_nautobot_is_not_removed(self):
        """A VLAN assigned in Infoblox that is missing from Nautobot does not remove existing associations."""
        self._sync(
            {
                10: {"vid": 10, "name": "VLAN 10", "group": "Test Group"},
                30: {"vid": 30, "name": "VLAN 30", "group": "Test Group"},
            }
        )
        self.assertEqual(self._associated_vlans(), {self.vlan10.id})
        self.assertEqual(self.prefix.vlan, self.vlan10)

    def test_vlan_replaced_by_vlan_missing_from_nautobot(self):
        """Moving the Prefix to a VLAN that is missing from Nautobot removes the old VLAN and clears the Prefix's VLAN."""
        self._sync({30: {"vid": 30, "name": "VLAN 30", "group": "Test Group"}})
        self.assertEqual(self._associated_vlans(), set())
        self.assertIsNone(self.prefix.vlan)

    def test_vlan_added(self):
        """Assigning a second VLAN adds it and keeps the existing VLAN as the Prefix's VLAN."""
        self._sync(
            {
                20: {"vid": 20, "name": "VLAN 20", "group": "Test Group"},
                10: {"vid": 10, "name": "VLAN 10", "group": "Test Group"},
            }
        )
        self.assertEqual(self._associated_vlans(), {self.vlan10.id, self.vlan20.id})
        self.assertEqual(self.prefix.vlan, self.vlan10)

    def test_vlan_moved_to_another_group(self):
        """Moving the Prefix to the same VLAN ID in another VLAN Group replaces the association and the Prefix's VLAN."""
        self._sync({10: {"vid": 10, "name": "VLAN 10", "group": "Other Group"}})
        self.assertEqual(self._associated_vlans(), {self.other_vlan10.id})
        self.assertEqual(self.prefix.vlan, self.other_vlan10)

    def test_vlan_renamed_in_infoblox_is_kept(self):
        """A VLAN still assigned by ID and group but renamed in Infoblox keeps its association and the Prefix's VLAN."""
        self._sync({10: {"vid": 10, "name": "Renamed VLAN 10", "group": "Test Group"}})
        self.assertEqual(self._associated_vlans(), {self.vlan10.id})
        self.assertEqual(self.prefix.vlan, self.vlan10)
