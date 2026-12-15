"""Tests for the CloudVision panel on the Device detail view."""

from django.contrib.contenttypes.models import ContentType
from django.template import Context
from django.test import RequestFactory
from nautobot.apps.testing import TestCase
from nautobot.dcim.models import Device, DeviceType, Location, LocationType, Manufacturer, Platform
from nautobot.extras.choices import CustomFieldTypeChoices
from nautobot.extras.models import CustomField, Role, Status

from nautobot_ssot.integrations.aristacv import template_content
from nautobot_ssot.integrations.aristacv.signals import post_migrate_create_custom_fields
from nautobot_ssot.integrations.aristacv.utils.nautobot import get_config


class TestCloudVisionDevicePanel(TestCase):
    """Test when the CloudVision panel is shown and what it contains."""

    @classmethod
    def setUpTestData(cls):
        post_migrate_create_custom_fields()
        device_ct = ContentType.objects.get_for_model(Device)
        other_cf = CustomField.objects.create(key="owner", label="Owner", type=CustomFieldTypeChoices.TYPE_TEXT)
        other_cf.content_types.add(device_ct)

        manufacturer = Manufacturer.objects.get_or_create(name="Arista")[0]
        cls.cv_platform = Platform.objects.get_or_create(name=get_config().platform_name)[0]
        cls.other_platform = Platform.objects.create(name="cisco_ios")
        location_type = LocationType.objects.create(name="Site")
        location_type.content_types.add(device_ct)
        status = Status.objects.get(name="Active")
        role = Role.objects.create(name="leaf")
        role.content_types.add(device_ct)
        cls.device = Device.objects.create(
            name="leaf1",
            device_type=DeviceType.objects.create(manufacturer=manufacturer, model="DCS-7050"),
            location=Location.objects.create(name="HQ", location_type=location_type, status=status),
            role=role,
            status=status,
            platform=cls.cv_platform,
        )
        cls.device.cf["arista_eos"] = "4.30.1F"
        cls.device.cf["arista_ztp"] = True
        cls.device.cf["arista_mlag"] = ""
        cls.device.cf["owner"] = "network team"
        cls.device.validated_save()

    def setUp(self):
        super().setUp()
        self.panel = template_content.CloudVisionDeviceExtension.object_detail_panels[0]
        request = RequestFactory().get("/")
        request.user = self.user
        self.context = Context({"object": self.device, "request": request})

    def test_renders_for_cloudvision_platform(self):
        self.assertTrue(self.panel.should_render(self.context))

    def test_hidden_for_other_platform(self):
        self.device.platform = self.other_platform
        self.assertFalse(self.panel.should_render(self.context))

    def test_hidden_without_platform(self):
        self.device.platform = None
        self.assertFalse(self.panel.should_render(self.context))

    def test_data_contains_cloudvision_fields_only(self):
        data = self.panel.get_data(self.context)
        self.assertEqual(data["EOS Version"], "4.30.1F")
        self.assertIs(data["ztp"], True)
        self.assertNotIn("Owner", data)
        self.assertEqual(len(data), CustomField.objects.filter(key__startswith="arista_").count())

    def test_empty_value_shown_as_unset(self):
        self.assertIsNone(self.panel.get_data(self.context)["mlag"])

    def test_render_shows_labels_and_values(self):
        html = self.panel.render(self.context)
        self.assertIn("CLOUDVISION", html)
        self.assertIn("EOS Version", html)
        self.assertIn("4.30.1F", html)
        self.assertNotIn("network team", html)

    def test_extension_registered_for_device(self):
        self.assertEqual(template_content.CloudVisionDeviceExtension.model, "dcim.device")
        self.assertIn(template_content.CloudVisionDeviceExtension, template_content.template_extensions)
