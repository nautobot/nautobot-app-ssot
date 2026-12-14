"""UI view classes and methods for nautobot-ssot-servicenow."""

from django.contrib import messages
from django.shortcuts import get_object_or_404
from django.views.generic import UpdateView
from nautobot.apps.utils import get_permission_for_model
from nautobot.apps.views import ObjectPermissionRequiredMixin
from nautobot.core.forms import restrict_form_fields

from .forms import SSOTServiceNowConfigForm
from .models import SSOTServiceNowConfig


class SSOTServiceNowConfigView(ObjectPermissionRequiredMixin, UpdateView):
    """App configuration view for nautobot-ssot-servicenow."""

    form_class = SSOTServiceNowConfigForm
    template_name = "nautobot_ssot/ssotservicenowconfig.html"
    queryset = SSOTServiceNowConfig.objects.all()

    def get_object(self, queryset=None):  # pylint: disable=unused-argument
        """Retrieve the SSOTServiceNowConfig singleton instance, if the user is permitted to change it."""
        config = SSOTServiceNowConfig.load()
        return get_object_or_404(self.queryset, pk=config.pk)

    def get_form(self, form_class=None):
        """Limit the form's related-object choices to those the user is permitted to view."""
        form = super().get_form(form_class)
        restrict_form_fields(form, self.request.user)
        return form

    def get_context_data(self, **kwargs):
        """Get all necessary context for the view."""
        context = super().get_context_data(**kwargs)
        context["editing"] = True
        context["obj"] = self.object
        return context

    def form_valid(self, form):
        """Callback when the form is submitted successfully."""
        messages.success(self.request, "Successfully updated configuration")
        return super().form_valid(form)

    def get_required_permission(self):
        """Return the required permission to access this view."""
        return get_permission_for_model(self.queryset.model, "change")
