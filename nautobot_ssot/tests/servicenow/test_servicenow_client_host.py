"""Tests for pointing the ServiceNow client at an instance name or a full host name (GitHub issue #733)."""

from django.test import SimpleTestCase

from nautobot_ssot.integrations.servicenow.servicenow import ServiceNowClient
from nautobot_ssot.integrations.servicenow.third_party.pysnow.exceptions import InvalidUsage


class TestServiceNowClientHost(SimpleTestCase):
    """Test that the configured instance can be an instance name or a host on another domain."""

    def _base_url(self, instance):
        return ServiceNowClient(instance=instance, username="user", password="pass").base_url

    def test_instance_name_uses_service_now_domain(self):
        self.assertEqual(self._base_url("acme"), "https://acme.service-now.com")

    def test_host_name_is_used_as_is(self):
        self.assertEqual(self._base_url("acme.servicenowservices.com"), "https://acme.servicenowservices.com")

    def test_host_name_with_scheme_and_trailing_slash(self):
        self.assertEqual(self._base_url(" https://acme.example.com/ "), "https://acme.example.com")

    def test_upper_case_scheme_is_removed(self):
        self.assertEqual(self._base_url("HTTPS://acme.example.com"), "https://acme.example.com")

    def test_path_after_host_name_is_removed(self):
        self.assertEqual(self._base_url("https://acme.example.com/now/nav/ui"), "https://acme.example.com")

    def test_http_scheme_turns_ssl_off(self):
        self.assertEqual(self._base_url("http://snow.lab.example.com"), "http://snow.lab.example.com")

    def test_host_name_with_port(self):
        self.assertEqual(self._base_url("https://acme.example.com:8443/now"), "https://acme.example.com:8443")

    def test_host_without_dot_but_with_port(self):
        self.assertEqual(self._base_url("http://localhost:8080"), "http://localhost:8080")

    def test_empty_instance_is_rejected(self):
        for value in (None, "", "  "):
            with self.subTest(value=value), self.assertRaises(InvalidUsage):
                self._base_url(value)
