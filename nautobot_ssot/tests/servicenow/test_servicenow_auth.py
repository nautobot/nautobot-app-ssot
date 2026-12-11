"""Tests for how the ServiceNow client authenticates, and where its credentials come from."""

import os
import time
from unittest import mock
from urllib.parse import parse_qs

import requests_mock
from django.test import override_settings
from nautobot.apps.testing import TestCase
from nautobot.extras.choices import SecretsGroupAccessTypeChoices, SecretsGroupSecretTypeChoices
from nautobot.extras.models import ExternalIntegration, Secret, SecretsGroup, SecretsGroupAssociation
from requests.auth import HTTPBasicAuth

from nautobot_ssot.integrations.servicenow import servicenow
from nautobot_ssot.integrations.servicenow.exceptions import ServiceNowAuthenticationError
from nautobot_ssot.integrations.servicenow.jobs import ServiceNowDataTarget
from nautobot_ssot.integrations.servicenow.models import SSOTServiceNowConfig
from nautobot_ssot.integrations.servicenow.servicenow import ServiceNowClient, select_auth_method
from nautobot_ssot.integrations.servicenow.utils import get_servicenow_parameters

BASE_URL = "https://dev12345.service-now.com"
TOKEN_URL = f"{BASE_URL}/oauth_token.do"
TABLE_URL = f"{BASE_URL}/api/now/table/core_company"


def token(access_token, refresh_token=None, expires_in=1800):
    """Build a ServiceNow token response."""
    body = {"access_token": access_token, "token_type": "Bearer", "expires_in": expires_in, "scope": "useraccount"}
    if refresh_token:
        body["refresh_token"] = refresh_token
    return body


class SelectAuthMethodTestCase(TestCase):
    """Test that the authentication method follows from the credentials provided."""

    def test_method_is_chosen_from_the_credentials_present(self):
        cases = (
            ({"username": "u", "password": "p"}, servicenow.AUTH_BASIC),
            (
                {"client_id": "c", "client_secret": "s", "username": "u", "password": "p"},
                servicenow.AUTH_OAUTH_PASSWORD,
            ),
            ({"client_id": "c", "client_secret": "s"}, servicenow.AUTH_OAUTH_CLIENT_CREDENTIALS),
            (
                {"api_key": "k", "client_id": "c", "client_secret": "s", "username": "u", "password": "p"},
                servicenow.AUTH_API_KEY,
            ),
        )
        for credentials, expected in cases:
            with self.subTest(credentials=sorted(credentials)):
                self.assertEqual(select_auth_method(**credentials), expected)

    def test_credentials_the_chosen_method_does_not_use_are_reported(self):
        self.assertEqual(
            servicenow.unused_credentials(
                servicenow.AUTH_API_KEY, api_key="k", username="u", password="p", client_id="", client_secret=None
            ),
            ["password", "username"],
        )
        self.assertEqual(
            servicenow.unused_credentials(
                servicenow.AUTH_OAUTH_PASSWORD, client_id="c", client_secret="s", username="u", password="p"
            ),
            [],
        )

    def test_incomplete_credentials_are_rejected(self):
        for credentials in (
            {},
            {"username": "u"},
            {"client_id": "c"},
            {"client_secret": "s", "username": "u", "password": "p"},
        ):
            with self.subTest(credentials=sorted(credentials)):
                with self.assertRaises(ServiceNowAuthenticationError):
                    select_auth_method(**credentials)


class ServiceNowClientAuthTestCase(TestCase):
    """Test the session each authentication method gives the client."""

    def test_basic_auth(self):
        client = ServiceNowClient(instance="dev12345", username="user", password="pass")
        self.assertEqual(client.session.auth, HTTPBasicAuth("user", "pass"))
        self.assertNotIn(servicenow.API_KEY_HEADER, client.session.headers)

    def test_api_key_is_sent_in_its_header_without_basic_auth(self):
        client = ServiceNowClient(instance="dev12345", api_key="secret-key", verify="/etc/ssl/servicenow-ca.pem")
        self.assertEqual(client.session.headers[servicenow.API_KEY_HEADER], "secret-key")
        self.assertIsNone(client.session.auth)
        self.assertEqual(client.session.verify, "/etc/ssl/servicenow-ca.pem")

    def test_oauth_password_grant_fetches_a_token_and_uses_it(self):
        with requests_mock.Mocker() as mocker:
            mocker.post(TOKEN_URL, json=token("access-1", refresh_token="refresh-1"))
            mocker.get(TABLE_URL, json={"result": []})
            client = ServiceNowClient(
                instance="dev12345", username="user", password="pass", client_id="cid", client_secret="csecret"
            )
            client.session.get(TABLE_URL)

        sent = parse_qs(mocker.request_history[0].text)
        self.assertEqual(sent["grant_type"], ["password"])
        self.assertEqual(sent["username"], ["user"])
        self.assertEqual(sent["client_id"], ["cid"])
        self.assertEqual(mocker.request_history[1].headers["Authorization"], "Bearer access-1")

    def test_oauth_client_credentials_grant_fetches_a_token_without_a_user(self):
        with requests_mock.Mocker() as mocker:
            mocker.post(TOKEN_URL, json=token("access-1"))
            ServiceNowClient(instance="dev12345", client_id="cid", client_secret="csecret")

        sent = parse_qs(mocker.request_history[0].text)
        self.assertEqual(sent["grant_type"], ["client_credentials"])
        self.assertEqual(sent["client_secret"], ["csecret"])
        self.assertNotIn("username", sent)

    def test_client_credentials_token_is_fetched_again_once_expired(self):
        """There is no refresh token, so a sync that outlives the token must fetch a new one rather than fail."""
        with requests_mock.Mocker() as mocker:
            mocker.post(TOKEN_URL, [{"json": token("access-1")}, {"json": token("access-2")}])
            mocker.get(TABLE_URL, json={"result": []})
            client = ServiceNowClient(instance="dev12345", client_id="cid", client_secret="csecret")
            client.session.token = {**client.session.token, "expires_at": time.time() - 60}
            client.session.get(TABLE_URL)

        self.assertEqual([request.method for request in mocker.request_history], ["POST", "POST", "GET"])
        self.assertEqual(mocker.request_history[-1].headers["Authorization"], "Bearer access-2")

    def test_oauth_password_grant_renews_an_expired_token_with_the_refresh_token(self):
        with requests_mock.Mocker() as mocker:
            mocker.post(
                TOKEN_URL,
                [{"json": token("access-1", refresh_token="refresh-1")}, {"json": token("access-2", "refresh-2")}],
            )
            mocker.get(TABLE_URL, json={"result": []})
            client = ServiceNowClient(
                instance="dev12345", username="user", password="pass", client_id="cid", client_secret="csecret"
            )
            client.session.token = {**client.session.token, "expires_at": time.time() - 60}
            client.resource(api_path="/table/core_company").get(query={"name": "Aruba"}).all()

        refresh = mocker.request_history[1]
        self.assertEqual(
            parse_qs(refresh.text),
            {
                "grant_type": ["refresh_token"],
                "refresh_token": ["refresh-1"],
                "client_id": ["cid"],
                "client_secret": ["csecret"],
            },
        )
        self.assertEqual(refresh.timeout, servicenow.TOKEN_REQUEST_TIMEOUT)
        self.assertEqual(mocker.request_history[-1].headers["Authorization"], "Bearer access-2")

    @mock.patch.dict(os.environ, {"REQUESTS_CA_BUNDLE": "/etc/ssl/environment-ca.pem"})
    def test_tls_setting_applies_even_when_a_ca_bundle_is_set_in_the_environment(self):
        for verify in (False, "/etc/ssl/servicenow-ca.pem"):
            with self.subTest(verify=verify), requests_mock.Mocker() as mocker:
                mocker.post(TOKEN_URL, json=token("access-1"))
                mocker.get(TABLE_URL, json={"result": []})
                client = ServiceNowClient(instance="dev12345", client_id="cid", client_secret="csecret", verify=verify)
                client.session.get(TABLE_URL)
                self.assertEqual([request.verify for request in mocker.request_history], [verify, verify])

    @mock.patch.dict(os.environ, {"REQUESTS_CA_BUNDLE": "/etc/ssl/environment-ca.pem"})
    def test_default_tls_verification_still_uses_the_environment_ca_bundle(self):
        with requests_mock.Mocker() as mocker:
            mocker.get(TABLE_URL, json={"result": []})
            ServiceNowClient(instance="dev12345", api_key="secret-key").session.get(TABLE_URL)
        self.assertEqual(mocker.request_history[0].verify, "/etc/ssl/environment-ca.pem")

    def test_refused_token_fails_before_anything_is_loaded(self):
        with requests_mock.Mocker() as mocker:
            mocker.post(TOKEN_URL, status_code=401, json={"error": "access_denied", "error_description": "bad secret"})
            with self.assertRaises(ServiceNowAuthenticationError) as context:
                ServiceNowClient(instance="dev12345", client_id="cid", client_secret="wrong")
        self.assertIn("oauth_token.do", str(context.exception))


@mock.patch.dict(os.environ, {"SNOW_CLIENT_ID": "cid", "SNOW_CLIENT_SECRET": "csecret"})
class GetServiceNowParametersTestCase(TestCase):
    """Test where the instance, credentials and TLS settings come from."""

    def _secrets_group(self, name, **secrets):
        group = SecretsGroup.objects.create(name=name)
        for secret_type, variable in secrets.items():
            secret = Secret.objects.create(
                name=f"{name} {secret_type}", provider="environment-variable", parameters={"variable": variable}
            )
            SecretsGroupAssociation.objects.create(
                secrets_group=group,
                secret=secret,
                access_type=SecretsGroupAccessTypeChoices.TYPE_REST,
                secret_type=secret_type,
            )
        return group

    def test_external_integration_supplies_instance_credentials_and_tls(self):
        integration = ExternalIntegration.objects.create(
            name="ServiceNow prod",
            remote_url="https://example.servicenowservices.com",
            verify_ssl=True,
            ca_file_path="/etc/ssl/servicenow-ca.pem",
            secrets_group=self._secrets_group(
                "ServiceNow OAuth",
                **{
                    SecretsGroupSecretTypeChoices.TYPE_KEY: "SNOW_CLIENT_ID",
                    SecretsGroupSecretTypeChoices.TYPE_SECRET: "SNOW_CLIENT_SECRET",
                },
            ),
        )
        params = get_servicenow_parameters(integration)
        self.assertEqual(params["instance"], "https://example.servicenowservices.com")
        self.assertEqual((params["client_id"], params["client_secret"]), ("cid", "csecret"))
        self.assertEqual((params["username"], params["password"], params["api_key"]), ("", "", ""))
        self.assertEqual(params["verify"], "/etc/ssl/servicenow-ca.pem")

    def test_external_integration_can_turn_tls_verification_off(self):
        integration = ExternalIntegration.objects.create(
            name="ServiceNow lab", remote_url="https://lab.servicenowservices.com", verify_ssl=False
        )
        self.assertIs(get_servicenow_parameters(integration)["verify"], False)

    def test_secret_that_cannot_be_read_fails_instead_of_changing_the_method(self):
        integration = ExternalIntegration.objects.create(
            name="ServiceNow broken key",
            remote_url="https://example.servicenowservices.com",
            secrets_group=self._secrets_group(
                "ServiceNow broken", **{SecretsGroupSecretTypeChoices.TYPE_TOKEN: "SNOW_VARIABLE_THAT_IS_NOT_SET"}
            ),
        )
        with self.assertRaises(ServiceNowAuthenticationError) as context:
            get_servicenow_parameters(integration)
        self.assertIn("token secret", str(context.exception))

    @mock.patch("nautobot_ssot.integrations.servicenow.jobs.ServiceNowDiffSync")
    @mock.patch("nautobot_ssot.integrations.servicenow.jobs.ServiceNowClient")
    def test_job_connects_with_the_selected_external_integration(self, client_class, _adapter_class):
        integration = ExternalIntegration.objects.create(
            name="ServiceNow prod",
            remote_url="https://example.servicenowservices.com",
            verify_ssl=False,
            secrets_group=self._secrets_group(
                "ServiceNow OAuth",
                **{
                    SecretsGroupSecretTypeChoices.TYPE_KEY: "SNOW_CLIENT_ID",
                    SecretsGroupSecretTypeChoices.TYPE_SECRET: "SNOW_CLIENT_SECRET",
                },
            ),
        )
        client_class.return_value.auth_method = servicenow.AUTH_OAUTH_CLIENT_CREDENTIALS
        job = ServiceNowDataTarget()
        job.external_integration, job.sync, job.site_filter = integration, None, None
        job.logger = mock.MagicMock()
        job.load_target_adapter()

        kwargs = client_class.call_args.kwargs
        self.assertEqual(kwargs["instance"], "https://example.servicenowservices.com")
        self.assertEqual((kwargs["client_id"], kwargs["client_secret"]), ("cid", "csecret"))
        self.assertIs(kwargs["verify"], False)

    @override_settings(
        PLUGINS_CONFIG={
            "nautobot_ssot": {
                "servicenow_instance": "dev12345",
                "servicenow_client_id": "settings-cid",
                "servicenow_client_secret": "settings-secret",
            }
        }
    )
    def test_without_an_external_integration_the_app_settings_are_used(self):
        params = get_servicenow_parameters()
        self.assertEqual(params["instance"], "dev12345")
        self.assertEqual((params["client_id"], params["client_secret"]), ("settings-cid", "settings-secret"))
        self.assertIs(params["verify"], True)

    def _use_app_configuration_secrets(self, **secrets):
        config = SSOTServiceNowConfig.load()
        config.servicenow_secrets = self._secrets_group("ServiceNow app configuration", **secrets)
        config.save()

    @override_settings(
        PLUGINS_CONFIG={
            "nautobot_ssot": {
                "servicenow_instance": "dev12345",
                "servicenow_username": "settings-user",
                "servicenow_password": "settings-pass",
            }
        }
    )
    def test_app_settings_credentials_are_not_overridden_by_other_secrets_in_the_app_configuration(self):
        self._use_app_configuration_secrets(**{SecretsGroupSecretTypeChoices.TYPE_TOKEN: "SNOW_CLIENT_ID"})
        params = get_servicenow_parameters()
        self.assertEqual(params["api_key"], "")
        self.assertEqual(
            select_auth_method(params["username"], params["password"], api_key=params["api_key"]),
            servicenow.AUTH_BASIC,
        )

    @override_settings(PLUGINS_CONFIG={"nautobot_ssot": {"servicenow_instance": "dev12345"}})
    def test_configuration_panel_keeps_the_instance_when_a_secret_cannot_be_read(self):
        self._use_app_configuration_secrets(
            **{SecretsGroupSecretTypeChoices.TYPE_TOKEN: "SNOW_VARIABLE_THAT_IS_NOT_SET"}
        )
        info = ServiceNowDataTarget.config_information()
        self.assertEqual(info["ServiceNow instance"], "dev12345")
        self.assertIn("Unable to read the REST token secret", info["Authentication (app configuration)"])
