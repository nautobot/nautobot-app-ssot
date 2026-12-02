"""Tests for ACI Devices moved to another Location under the site, such as into a Rack (GitHub issue #1359)."""

from unittest.mock import MagicMock, patch

from diffsync import Adapter
from django.contrib.contenttypes.models import ContentType
from nautobot.apps.testing import TestCase
from nautobot.dcim.models import Device, DeviceType, Interface, Location, LocationType, Manufacturer, Rack
from nautobot.extras.models import Role, Status, Tag
from nautobot.ipam.models import IPAddress, Namespace, Prefix

from nautobot_ssot.integrations.aci.constant import PLUGIN_CFG
from nautobot_ssot.integrations.aci.diffsync.adapters.nautobot import NautobotAdapter
from nautobot_ssot.integrations.aci.diffsync.models.base import Device as BaseDevice
from nautobot_ssot.integrations.aci.diffsync.models.nautobot import NautobotInterface, NautobotIPAddress

SITE = "Site A"


class FabricAdapter(Adapter):
    """Source adapter holding the Devices the ACI fabric reports."""

    device = BaseDevice
    top_level = ["device"]


@patch.dict(PLUGIN_CFG, {"tag": "ACI", "tag_up": "ACI_UP", "tag_down": "ACI_DOWN"})
class TestNautobotDeviceMovedToRack(TestCase):
    """Verify a Device moved into a Rack in a child Location still matches the Device in the ACI fabric."""

    def setUp(self):
        """Create a Device in a Rack in a Room under the site, tagged for the site's fabric."""
        super().setUp()
        status = Status.objects.get_or_create(name="Active")[0]
        site_type = LocationType.objects.get_or_create(name="Site")[0]
        room_type = LocationType.objects.get_or_create(name="Room", defaults={"parent": site_type})[0]
        for model in (Device, Rack, IPAddress, Prefix):
            status.content_types.add(ContentType.objects.get_for_model(model))
            room_type.content_types.add(ContentType.objects.get_for_model(model))
        site_type.content_types.add(ContentType.objects.get_for_model(Device))
        site = Location.objects.create(name=SITE, location_type=site_type, status=status)
        self.room = Location.objects.create(name="Room 1", location_type=room_type, parent=site, status=status)
        rack = Rack.objects.create(name="Rack 1", location=self.room, status=status)
        role = Role.objects.create(name="leaf")
        role.content_types.add(ContentType.objects.get_for_model(Device))
        device_type = DeviceType.objects.create(
            model="N9K-C93180YC-EX", manufacturer=Manufacturer.objects.get_or_create(name="Cisco")[0]
        )
        self.site_tag = Tag.objects.get_or_create(name=SITE)[0]
        for name in (SITE, "ACI", "ACI_UP", "ACI_DOWN"):
            Tag.objects.get_or_create(name=name)[0].content_types.add(
                ContentType.objects.get_for_model(Device),
                ContentType.objects.get_for_model(Interface),
                ContentType.objects.get_for_model(IPAddress),
            )
        self.site_tag = Tag.objects.get(name=SITE)
        self.device = Device.objects.create(
            name="leaf-101",
            device_type=device_type,
            role=role,
            location=self.room,
            rack=rack,
            position=10,
            face="front",
            status=status,
            serial="FDO1",
            _custom_field_data={"aci_node_id": 101, "aci_pod_id": 1},
        )
        self.device.tags.add(self.site_tag)
        self.interface = Interface.objects.create(
            name="eth1/1", device=self.device, type="10gbase-x-sfpp", status=status
        )
        self.interface.tags.add(self.site_tag)
        self.adapter = NautobotAdapter(job=MagicMock(), sync=None, site_name=SITE)

    def test_device_is_keyed_by_the_fabric_site(self):
        self.adapter.load_devices()
        self.assertEqual(self.adapter.get("device", {"name": "leaf-101", "site": SITE}).serial, "FDO1")

    def test_interface_is_keyed_by_the_fabric_site(self):
        self.adapter.load_interfaces()
        self.assertEqual(
            self.adapter.get("interface", {"name": "eth1/1", "device": "leaf-101", "site": SITE}).type,
            "10gbase-x-sfpp",
        )

    def test_matching_fabric_device_is_not_recreated(self):
        self.adapter.load_devices()
        fabric = FabricAdapter()
        fabric.add(
            fabric.device(
                name="leaf-101",
                device_type="N9K-C93180YC-EX",
                device_role="leaf",
                serial="FDO1",
                site=SITE,
                comments="",
                node_id=101,
                pod_id=1,
                site_tag=SITE,
                controller_group="",
            )
        )
        summary = self.adapter.diff_from(fabric).summary()
        self.assertEqual((summary["create"], summary["delete"]), (0, 0))

    def test_device_update_keeps_its_rack_and_location(self):
        self.adapter.load_devices()
        self.adapter.get("device", {"name": "leaf-101", "site": SITE}).update({"serial": "FDO2"})
        self.device.refresh_from_db()
        self.assertEqual(
            (self.device.serial, self.device.location, self.device.rack.name), ("FDO2", self.room, "Rack 1")
        )

    def test_interface_update_finds_the_device(self):
        self.adapter.load_interfaces()
        self.adapter.get("interface", {"name": "eth1/1", "device": "leaf-101", "site": SITE}).update(
            {"description": "uplink", "state": "up"}
        )
        self.interface.refresh_from_db()
        self.assertEqual(self.interface.description, "uplink")

    def test_device_delete_finds_the_device(self):
        self.adapter.load_devices()
        self.adapter.get("device", {"name": "leaf-101", "site": SITE}).delete()
        self.assertEqual(self.adapter.objects_to_delete["device"], [self.device])

    def test_interface_create_finds_the_device(self):
        NautobotInterface.create(
            adapter=self.adapter,
            ids={"name": "eth1/2", "device": "leaf-101", "site": SITE},
            attrs={
                "description": "",
                "gbic_sn": "",
                "gbic_vendor": "",
                "gbic_type": "",
                "gbic_model": "",
                "state": "down",
                "type": "10gbase-x-sfpp",
                "site_tag": SITE,
            },
        )
        self.assertTrue(self.device.interfaces.filter(name="eth1/2").exists())

    def test_interface_delete_finds_the_device(self):
        self.adapter.load_interfaces()
        self.adapter.get("interface", {"name": "eth1/1", "device": "leaf-101", "site": SITE}).delete()
        self.assertFalse(self.device.interfaces.exists())

    def test_ip_address_create_finds_the_interface_and_device(self):
        Prefix.objects.create(prefix="10.0.0.0/24", status=Status.objects.get(name="Active"))
        NautobotIPAddress.create(
            adapter=self.adapter,
            ids={"address": "10.0.0.1/24", "site": SITE, "namespace": "Global", "tenant": None},
            attrs={
                "prefix": "10.0.0.0/24",
                "status": "Active",
                "description": "",
                "device": "leaf-101",
                "interface": "eth1/1",
                "site_tag": SITE,
            },
        )
        self.device.refresh_from_db()
        self.assertEqual(str(self.device.primary_ip4.address), "10.0.0.1/24")
        self.assertEqual(list(self.interface.ip_addresses.all()), [self.device.primary_ip4])

    def test_ip_address_update_finds_the_interface(self):
        status = Status.objects.get(name="Active")
        Prefix.objects.create(prefix="10.0.0.0/24", status=status)
        ip_address = IPAddress.objects.create(
            address="10.0.0.1/24", status=status, namespace=Namespace.objects.get(name="Global")
        )
        model = self.adapter.ip_address(
            address="10.0.0.1/24",
            prefix="10.0.0.0/24",
            status="Active",
            site=SITE,
            namespace="Global",
            site_tag=SITE,
        )
        self.adapter.add(model)
        model.update({"device": "leaf-101", "interface": "eth1/1"})
        self.assertEqual(list(self.interface.ip_addresses.all()), [ip_address])
