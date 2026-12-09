"""Tests for the aci_site_tag_prefix setting (GitHub issue #544)."""

from unittest.mock import MagicMock, patch

from django.apps import apps as django_apps
from django.contrib.contenttypes.models import ContentType
from django.test import SimpleTestCase
from nautobot.apps.testing import TestCase
from nautobot.dcim.models import (
    Device,
    DeviceType,
    Interface,
    Location,
    LocationType,
    Manufacturer,
)
from nautobot.extras.models import Role, Status, Tag
from nautobot.ipam.models import VRF, IPAddress, Namespace, Prefix
from nautobot.tenancy.models import Tenant

from nautobot_ssot.integrations.aci.constant import PLUGIN_CFG
from nautobot_ssot.integrations.aci.diffsync.adapters.aci import AciAdapter
from nautobot_ssot.integrations.aci.diffsync.adapters.nautobot import NautobotAdapter
from nautobot_ssot.integrations.aci.diffsync.utils import get_site_tag_name
from nautobot_ssot.integrations.aci.signals import aci_create_tag

SITE = "Site1"
PREFIXED = "ACI-Site1"
MODEL_NAMES = ("tenant", "vrf", "device", "interface", "prefix", "ip_address")


class TestGetSiteTagName(SimpleTestCase):
    """Test building the site Tag name from the prefix setting."""

    def test_returns_site_name_when_prefix_unset(self):
        with patch.dict(PLUGIN_CFG, {"site_tag_prefix": ""}):
            self.assertEqual(get_site_tag_name(SITE), SITE)

    def test_returns_site_name_when_prefix_none(self):
        with patch.dict(PLUGIN_CFG, {"site_tag_prefix": None}):
            self.assertEqual(get_site_tag_name(SITE), SITE)

    def test_returns_site_name_when_setting_missing(self):
        with patch.dict(PLUGIN_CFG):
            PLUGIN_CFG.pop("site_tag_prefix", None)
            self.assertEqual(get_site_tag_name(SITE), SITE)

    def test_prepends_prefix_when_set(self):
        with patch.dict(PLUGIN_CFG, {"site_tag_prefix": "ACI-"}):
            self.assertEqual(get_site_tag_name(SITE), PREFIXED)


@patch.dict(PLUGIN_CFG, {"ignore_tenants": [], "comments": "", "manufacturer_name": "Cisco"})
class TestAciAdapterSiteTag(SimpleTestCase):
    """Test the site Tag name used by the ACI adapter."""

    def _load(self):
        client = MagicMock(site=SITE)
        client.get_tenants.return_value = [{"name": "t1", "description": "", "annotation": ""}]
        client.get_vrfs.return_value = [{"name": "v1", "tenant": "t1", "description": ""}]
        # The adapter merges controllers into the returned nodes dict, so hand out a fresh one per call.
        client.get_nodes.side_effect = lambda: {
            "101": {
                "name": "leaf101",
                "model": "N9K-C93180YC-EX",
                "role": "leaf",
                "serial": "SN101",
                "pod_id": "1",
                "oob_ip": "10.0.0.11/24",
                "subnet": "10.0.0.0/24",
            }
        }
        client.get_controllers.return_value = {
            "1": {
                "name": "apic1",
                "model": "APIC-SIM",
                "role": "controller",
                "serial": "SN1",
                "pod_id": "1",
                "oob_ip": "10.0.0.1/24",
                "subnet": "10.0.0.0/24",
            }
        }
        client.get_interfaces.return_value = {
            "101": {
                "eth1/1": {
                    "descr": "",
                    "gbic_vendor": "",
                    "gbic_type": "",
                    "gbic_sn": "",
                    "gbic_model": "",
                    "state": "up",
                }
            },
            "1": {},
        }
        client.get_bds.return_value = {
            "bd1": {"tenant": "t1", "vrf": "v1", "vrf_tenant": "t1", "subnets": [("192.168.1.1/24", "public")]}
        }
        job = MagicMock()
        job.apic.controller_managed_device_groups.count.return_value = 0
        adapter = AciAdapter(job=job, client=client, tenant_prefix="DC1")
        adapter.load()
        adapter.load_interfacetemplates()
        return adapter

    def _assert_site_tags(self, adapter, expected):
        for model_name in (*MODEL_NAMES, "interface_template"):
            objects = adapter.get_all(model_name)
            self.assertTrue(objects, model_name)
            for obj in objects:
                self.assertEqual(obj.site_tag, expected, model_name)
                if hasattr(obj, "site"):
                    self.assertEqual(obj.site, SITE)

    def test_site_tag_is_site_name_when_prefix_unset(self):
        with patch.dict(PLUGIN_CFG, {"site_tag_prefix": ""}):
            self._assert_site_tags(self._load(), SITE)

    def test_site_tag_is_prefixed_when_prefix_set(self):
        with patch.dict(PLUGIN_CFG, {"site_tag_prefix": "ACI-"}):
            self._assert_site_tags(self._load(), PREFIXED)


@patch.dict(PLUGIN_CFG, {"tag": "ACI", "tag_up": "UP", "tag_down": "DOWN"})
class TestNautobotAdapterSiteTag(TestCase):
    """Test the site Tag name used by the Nautobot adapter."""

    def setUp(self):
        super().setUp()
        self.site_tag = Tag.objects.create(name=SITE)
        self.prefixed_tag = Tag.objects.create(name=PREFIXED)
        Tag.objects.get_or_create(name="ACI")
        models = (Tenant, VRF, Device, Interface, Prefix, IPAddress, DeviceType)
        content_types = [ContentType.objects.get_for_model(model) for model in models]
        for tag in (self.site_tag, self.prefixed_tag):
            tag.content_types.add(*content_types)

        self.status = Status.objects.get_or_create(name="Active")[0]
        self.status.content_types.add(*content_types)
        location_type = LocationType.objects.get_or_create(name="Site")[0]
        location_type.content_types.add(ContentType.objects.get_for_model(Device))
        self.location = Location.objects.create(name=SITE, location_type=location_type, status=self.status)
        self.role = Role.objects.create(name="leaf")
        self.role.content_types.add(ContentType.objects.get_for_model(Device))
        self.device_type = DeviceType.objects.create(
            model="N9K-C93180YC-EX", manufacturer=Manufacturer.objects.get_or_create(name="Cisco")[0]
        )
        self.namespace = Namespace.objects.create(name="ns1")
        self._create_tagged_objects(self.site_tag, third_octet=1)
        self._create_tagged_objects(self.prefixed_tag, third_octet=2)

    def _create_tagged_objects(self, tag, third_octet):
        name = tag.name
        tenant = Tenant.objects.create(name=f"tenant-{name}")
        vrf = VRF.objects.create(name=f"vrf-{name}", namespace=self.namespace, tenant=tenant)
        device = Device.objects.create(
            name=f"leaf-{name}",
            device_type=self.device_type,
            role=self.role,
            location=self.location,
            status=self.status,
        )
        device.custom_field_data.update({"aci_node_id": 101, "aci_pod_id": 1})
        device.save()
        interface = Interface.objects.create(
            device=device, name="Ethernet1/1", type="10gbase-x-sfpp", status=self.status
        )
        prefix = Prefix.objects.create(prefix=f"10.0.{third_octet}.0/24", namespace=self.namespace, status=self.status)
        ip_address = IPAddress.objects.create(
            address=f"10.0.{third_octet}.1/24", namespace=self.namespace, status=self.status
        )
        for obj in (tenant, vrf, device, interface, prefix, ip_address):
            obj.tags.add(tag)

    def _load(self):
        adapter = NautobotAdapter(job=MagicMock(), sync=None, site_name=SITE)
        adapter.load()
        return adapter

    def _assert_loaded_only(self, adapter, tag_name):
        self.assertEqual(adapter.site_tag.name, tag_name)
        for model_name in MODEL_NAMES:
            objects = adapter.get_all(model_name)
            self.assertEqual(len(objects), 1, model_name)
            self.assertEqual(objects[0].site_tag, tag_name, model_name)
        self.assertEqual(adapter.get_all("device")[0].name, f"leaf-{tag_name}")

    def test_loads_objects_with_site_name_tag_when_prefix_unset(self):
        with patch.dict(PLUGIN_CFG, {"site_tag_prefix": ""}):
            self._assert_loaded_only(self._load(), SITE)

    def test_loads_only_objects_with_prefixed_tag_when_prefix_set(self):
        with patch.dict(PLUGIN_CFG, {"site_tag_prefix": "ACI-"}):
            self._assert_loaded_only(self._load(), PREFIXED)

    def test_creates_prefixed_tag_when_missing(self):
        with patch.dict(PLUGIN_CFG, {"site_tag_prefix": "NEW-"}):
            adapter = NautobotAdapter(job=MagicMock(), sync=None, site_name=SITE)
        self.assertEqual(adapter.site_tag.name, "NEW-Site1")
        self.assertTrue(Tag.objects.filter(name="NEW-Site1").exists())


class TestAciCreateTagSignal(TestCase):
    """Test the site Tags created by the aci_create_tag signal."""

    def _run(self, prefix):
        settings = {
            "tag": "ACI",
            "tag_color": "0047ab",
            "tag_up": "UP",
            "tag_up_color": "008000",
            "tag_down": "DOWN",
            "tag_down_color": "ff3333",
            "site_tag_prefix": prefix,
            "apics": {"NTC_SITE": "Site9", "NTC_STAGE": "Stage9", "NTC_URI": "https://apic"},
        }
        with patch.dict(PLUGIN_CFG, settings):
            aci_create_tag(apps=django_apps)

    def test_creates_site_name_tag_when_prefix_unset(self):
        self._run("")
        self.assertTrue(Tag.objects.filter(name="Site9").exists())
        self.assertTrue(Tag.objects.filter(name="Stage9").exists())
        self.assertFalse(Tag.objects.filter(name="https://apic").exists())

    def test_creates_prefixed_site_tag_when_prefix_set(self):
        self._run("ACI-")
        self.assertTrue(Tag.objects.filter(name="ACI-Site9").exists())
        self.assertFalse(Tag.objects.filter(name="Site9").exists())
        self.assertTrue(Tag.objects.filter(name="Stage9").exists())
