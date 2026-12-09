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
        self.assertEqual(client.session.auto_refresh_url, TOKEN_URL)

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
