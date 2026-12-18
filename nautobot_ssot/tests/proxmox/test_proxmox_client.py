"""Unit tests for the Proxmox VE API client."""

import unittest
from unittest.mock import MagicMock, patch

from requests.exceptions import SSLError

from nautobot_ssot.exceptions import InvalidUrlScheme
from nautobot_ssot.integrations.proxmox.utilities.proxmox_client import (
    ProxmoxClient,
    ProxmoxClientConfig,
    url_without_credentials,
)


def _config(token_id="svc@pve!nautobot", proxmox_uri="https://pve.local:8006"):
    """Build a ProxmoxClientConfig for client tests.

    Args:
        token_id (str): API Token ID in `user@realm!token` form.
        proxmox_uri (str): The Proxmox VE URL.

    Returns:
        ProxmoxClientConfig: Client configuration.
    """
    return ProxmoxClientConfig(  # nosec
        proxmox_uri=proxmox_uri,
        token_id=token_id,
        token_secret="00000000-0000-0000-0000-000000000000",
        verify_ssl=False,
        vm_status_map={"running": "Active", "stopped": "Offline"},
        ip_status_map={"PREFERRED": "Active", "REMOVED": "Deprecated"},
        primary_ip_sort_by="Lowest",
        ignore_link_local=True,
        use_clusters=True,
        sync_lxc=True,
        sync_nodes_as_devices=True,
        sync_proxmox_tags=True,
        debug=False,
        timeout=60,
    )


@patch("nautobot_ssot.integrations.proxmox.utilities.proxmox_client.ProxmoxAPI")
class TestProxmoxClient(unittest.TestCase):
    """Test cases for ProxmoxClient."""

    def test_token_id_parsing(self, mock_api):
        """The API Token ID is split into user and token name for proxmoxer."""
        client = ProxmoxClient(_config(token_id="svc@pve!nautobot"))
        self.assertEqual(client.user, "svc@pve")
        self.assertEqual(client.token_name, "nautobot")
        _, kwargs = mock_api.call_args
        self.assertEqual(kwargs["user"], "svc@pve")
        self.assertEqual(kwargs["token_name"], "nautobot")
        self.assertEqual(kwargs["token_value"], "00000000-0000-0000-0000-000000000000")

    def test_authentication_success(self, mock_api):
        """is_authenticated is True when the version probe succeeds."""
        client = ProxmoxClient(_config())
        self.assertTrue(client.is_authenticated)
        mock_api.return_value.version.get.assert_called_once()

    def test_authentication_failure(self, mock_api):
        """is_authenticated is False when the version probe raises."""
        mock_api.return_value.version.get.side_effect = OSError("connection refused")
        client = ProxmoxClient(_config())
        self.assertFalse(client.is_authenticated)
        self.assertIsNone(client.ssl_error)

    def test_authentication_certificate_failure(self, mock_api):
        """A certificate verification failure is kept in ssl_error."""
        mock_api.return_value.version.get.side_effect = SSLError("certificate verify failed")
        client = ProxmoxClient(_config())
        self.assertFalse(client.is_authenticated)
        self.assertEqual(client.ssl_error, "certificate verify failed")

    def test_get_qemu_agent_interfaces_returns_result(self, mock_api):
        """The guest-agent result list is unwrapped from the response dict."""
        client = ProxmoxClient(_config())
        agent_chain = mock_api.return_value.nodes.return_value.qemu.return_value.agent.return_value
        agent_chain.get.return_value = {"result": [{"name": "eth0"}]}
        self.assertEqual(client.get_qemu_agent_interfaces("pve1", 100), [{"name": "eth0"}])

    def test_get_qemu_agent_interfaces_unexpected_reply_is_unread(self, mock_api):
        """A guest-agent reply without a list of interfaces returns `None`, so the VM's IPs are treated as unread."""
        client = ProxmoxClient(_config())
        agent_chain = mock_api.return_value.nodes.return_value.qemu.return_value.agent.return_value
        for reply in ({"error": "agent error"}, {"result": None}, "unexpected"):
            with self.subTest(reply=reply):
                agent_chain.get.return_value = reply
                self.assertIsNone(client.get_qemu_agent_interfaces("pve1", 100))

    def test_get_qemu_agent_interfaces_swallows_errors(self, mock_api):
        """Guest-agent failures return `None` instead of raising."""
        client = ProxmoxClient(_config())
        agent_chain = mock_api.return_value.nodes.return_value.qemu.return_value.agent.return_value
        agent_chain.get.side_effect = OSError("agent not running")
        self.assertIsNone(client.get_qemu_agent_interfaces("pve1", 100))

    def test_timeout_passed_to_proxmoxer(self, mock_api):
        """The configured timeout is passed to ProxmoxAPI."""
        ProxmoxClient(_config())
        _, kwargs = mock_api.call_args
        self.assertEqual(kwargs["timeout"], 60)

    def test_passthrough_calls(self, mock_api):
        """Cluster/resource/node reads delegate to the proxmoxer client."""
        client = ProxmoxClient(_config())
        mock_api.return_value.cluster.resources.get.return_value = [{"vmid": 100}]
        self.assertEqual(client.get_resources(resource_type="vm"), [{"vmid": 100}])
        mock_api.return_value.cluster.resources.get.assert_called_with(type="vm")
        self.assertIsInstance(client.api, MagicMock)

    def test_get_cluster_status_propagates_exception(self, mock_api):
        """get_cluster_status() propagates API errors."""
        client = ProxmoxClient(_config())
        mock_api.return_value.cluster.status.get.side_effect = OSError("boom")
        with self.assertRaises(OSError):
            client.get_cluster_status()

    def test_get_nodes_propagates_exception(self, mock_api):
        """get_nodes() propagates API errors."""
        client = ProxmoxClient(_config())
        mock_api.return_value.nodes.get.side_effect = OSError("boom")
        with self.assertRaises(OSError):
            client.get_nodes()

    def test_read_errors_return_none_and_keep_the_error(self, mock_api):
        """A failed node or VM read returns None and keeps the error for the job log."""
        nodes = mock_api.return_value.nodes.return_value
        cases = (
            ("get_node_network", ("pve1",), nodes.network.get),
            ("get_node_status", ("pve1",), nodes.status.get),
            ("get_qemu_config", ("pve1", 100), nodes.qemu.return_value.config.get),
            ("get_lxc_config", ("pve1", 100), nodes.lxc.return_value.config.get),
        )
        for method, args, endpoint in cases:
            with self.subTest(method=method):
                client = ProxmoxClient(_config())
                endpoint.side_effect = OSError("403 Forbidden")
                self.assertIsNone(getattr(client, method)(*args))
                self.assertEqual(client.last_error, "403 Forbidden")

    def test_only_https_urls_are_accepted(self, mock_api):
        """A URL without the https scheme raises InvalidUrlScheme."""
        for url in ("http://pve.local:8006", "pve.local:8006"):
            with self.subTest(url=url):
                with self.assertRaises(InvalidUrlScheme):
                    ProxmoxClient(_config(proxmox_uri=url))
        mock_api.assert_not_called()

    def test_credentials_in_url_are_not_passed_as_host(self, mock_api):
        """A `user:password@` part of the URL is left out of the host given to proxmoxer."""
        ProxmoxClient(_config(proxmox_uri="https://user:pass@pve.local:8006"))
        self.assertEqual(mock_api.call_args.args[0], "pve.local:8006")


class TestUrlWithoutCredentials(unittest.TestCase):
    """Test cases for `url_without_credentials`."""

    def test_credentials_are_removed(self):
        """The `user:password@` part is removed and the rest of the URL is kept."""
        cases = (
            ("https://user:pass@pve.local:8006/api", "https://pve.local:8006/api"),
            ("https://pve.local:8006", "https://pve.local:8006"),
        )
        for url, expected in cases:
            with self.subTest(url=url):
                self.assertEqual(url_without_credentials(url), expected)
