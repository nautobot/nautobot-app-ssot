"""Arista CloudVision additions to Nautobot detail views."""

from django.contrib.contenttypes.models import ContentType
from django.utils.html import format_html
from nautobot.apps.ui import KeyValueTablePanel, SectionChoices, TemplateExtension
from nautobot.dcim.models import Device
from nautobot.extras.models import CustomField

from nautobot_ssot.integrations.aristacv.constants import CUSTOM_FIELD_PREFIX
from nautobot_ssot.integrations.aristacv.utils.nautobot import get_config


class CloudVisionDevicePanel(KeyValueTablePanel):
    """Show the CloudVision custom fields of a Device that uses the CloudVision Platform."""

    def should_render(self, context):
        """Render the panel only for a Device whose Platform is the one set in `aristacv_platform_name`."""
        device = context.get("object")
        if not device or not device.platform or device.platform.name != get_config().platform_name:
            return False
        return super().should_render(context)

    def get_data(self, context):
        """Return the label and value of each CloudVision custom field on the Device, in label order."""
        device = context["object"]
        custom_fields = CustomField.objects.filter(
            key__startswith=CUSTOM_FIELD_PREFIX,
            content_types=ContentType.objects.get_for_model(Device),
        ).order_by("label")
        data = {}
        for custom_field in custom_fields:
            value = device.cf.get(custom_field.key)
            # The sync stores an empty string when CloudVision has no value, so show it as unset.
            data[custom_field.label] = None if value == "" else value
        return data

    def render_key(self, key, value, context):  # pylint: disable=unused-argument
        """Show the custom field label as it is, without changing its case."""
        return format_html("{}", key)


class CloudVisionDeviceExtension(TemplateExtension):  # pylint: disable=abstract-method
    """Add the CloudVision panel to the Device detail view."""

    model = "dcim.device"
    object_detail_panels = [
        CloudVisionDevicePanel(label="CloudVision", section=SectionChoices.RIGHT_HALF, weight=100),
    ]


template_extensions = [CloudVisionDeviceExtension]
