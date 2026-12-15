"""Test the ServiceNow configuration view."""

from unittest import mock

from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.backends.db import SessionStore
from django.http import Http404
from django.test import RequestFactory
from nautobot.apps.testing import TestCase
from nautobot.extras.models import SecretsGroup

from nautobot_ssot.integrations.servicenow.models import SSOTServiceNowConfig
from nautobot_ssot.integrations.servicenow.views import SSOTServiceNowConfigView


class SSOTServiceNowConfigViewTestCase(TestCase):
    """Test that the ServiceNow configuration view enforces object permissions.

    The ServiceNow URLs are only registered when the integration is enabled, so the view is called directly and
    the success redirect is patched.
    """

    def setUp(self):
        """Create the configuration and the Secrets Groups a user may choose from."""
        super().setUp()
        patcher = mock.patch.object(SSOTServiceNowConfig, "get_absolute_url", return_value="/")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.visible_group = SecretsGroup.objects.create(name="Visible ServiceNow Secrets")
        self.hidden_group = SecretsGroup.objects.create(name="Hidden ServiceNow Secrets")
        self.config = SSOTServiceNowConfig.objects.create(
            servicenow_instance="original-instance", servicenow_secrets=self.visible_group
        )

    def _get(self):
        request = RequestFactory().get("/")
        request.user = self.user
        return SSOTServiceNowConfigView.as_view()(request)

    def _post(self, secrets_group):
        request = RequestFactory().post(
            "/", {"servicenow_instance": "new-instance", "servicenow_secrets": secrets_group.pk}
        )
        request.user = self.user
        request.session = SessionStore()
        request._messages = FallbackStorage(request)  # pylint: disable=protected-access
        return SSOTServiceNowConfigView.as_view()(request)

    def assertConfigUnchanged(self):  # pylint: disable=invalid-name
        """Assert the configuration still holds its original values."""
        self.config.refresh_from_db()
        self.assertEqual(self.config.servicenow_instance, "original-instance")
        self.assertEqual(self.config.servicenow_secrets, self.visible_group)

    def test_change_permission_constrained_away_from_config_is_not_found(self):
        self.add_permissions(
            "nautobot_ssot.change_ssotservicenowconfig", constraints={"servicenow_instance": "other-instance"}
        )
        self.add_permissions("extras.view_secretsgroup")

        with self.assertRaises(Http404):
            self._get()
        with self.assertRaises(Http404):
            self._post(self.visible_group)
        self.assertConfigUnchanged()

    def test_secrets_group_the_user_cannot_view_is_rejected(self):
        self.add_permissions("nautobot_ssot.change_ssotservicenowconfig")
        self.add_permissions("extras.view_secretsgroup", constraints={"pk": str(self.visible_group.pk)})

        response = self._post(self.hidden_group)

        self.assertEqual(response.status_code, 200)
        self.assertIn("servicenow_secrets", response.context_data["form"].errors)
        self.assertConfigUnchanged()

    def test_permitted_user_can_update_config(self):
        self.add_permissions("nautobot_ssot.change_ssotservicenowconfig")
        self.add_permissions("extras.view_secretsgroup", constraints={"pk": str(self.visible_group.pk)})
        self.config.servicenow_secrets = None
        self.config.save()

        response = self._post(self.visible_group)

        self.assertEqual(response.status_code, 302)
        self.config.refresh_from_db()
        self.assertEqual(self.config.servicenow_instance, "new-instance")
        self.assertEqual(self.config.servicenow_secrets, self.visible_group)
