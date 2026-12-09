"""User-facing forms for nautobot-ssot-servicenow."""

from django import forms
from nautobot.core.forms import DynamicModelChoiceField
from nautobot.extras.models import SecretsGroup

from .models import SSOTServiceNowConfig


class SSOTServiceNowConfigForm(forms.ModelForm):
    """App configuration form for nautobot-ssot-servicenow."""

    servicenow_instance = forms.CharField(
        required=True,
        help_text=SSOTServiceNowConfig._meta.get_field("servicenow_instance").help_text,
    )
    servicenow_secrets = DynamicModelChoiceField(
        queryset=SecretsGroup.objects.all(),
        required=True,
        null_option="None",
        help_text=(
            "Secrets group for authentication to ServiceNow. Should contain the REST secrets for one "
            "authentication method: a Username and Password, a Token (API key), or a Key (client ID) and "
            "Secret (client secret) for OAuth, optionally with a Username and Password."
        ),
    )

    class Meta:
        """Meta class properties."""

        model = SSOTServiceNowConfig
        fields = ["servicenow_instance", "servicenow_secrets"]
