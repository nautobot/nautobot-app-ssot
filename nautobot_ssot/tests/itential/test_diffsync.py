"""Itential SSoT DiffSync tests."""

import json

from nautobot_ssot.integrations.itential.diffsync.adapters import itential
from nautobot_ssot.tests.itential.fixtures import base, gateways

IAG_URL = f"{gateways.responses['iag1'].get('hostname')}/api/v2.0"


class DiffSyncTestCases(base.ItentialSSoTBaseTestCase):
    """DiffSync test cases."""

    def test_diff_success(self):
        """Test diff exists."""
        diff = self.nautobot_adapter.diff_to(self.itential_adapter)
        self.assertTrue(diff.has_diffs())

    def test_sync_success(self):
        """Test successful sync."""
        self.nautobot_adapter.sync_to(self.itential_adapter)
        diff = self.nautobot_adapter.diff_to(self.itential_adapter)
        self.assertFalse(diff.has_diffs())

    def test_sync_sends_credentials_to_gateway(self):
        """Creating the `all` group sends the device credentials to the gateway."""
        self.nautobot_adapter.sync_to(self.itential_adapter)
        create_group = next(
            request
            for request in self.requests_mock.request_history
            if request.method == "POST" and request.url == f"{IAG_URL}/groups"
        )
        self.assertEqual(create_group.json()["variables"]["ansible_username"], "testDeviceUser")
        self.assertEqual(create_group.json()["variables"]["ansible_password"], "testDevicePass")

    def test_credential_change_updates_group_without_exposing_credentials(self):
        """A credential-only change updates the `all` group, and the diff contains neither credential."""
        self.requests_mock.register_uri(
            "GET",
            f"{IAG_URL}/groups",
            json={
                "data": [
                    {
                        "name": "all",
                        "variables": {"ansible_username": "oldDeviceUser", "ansible_password": "oldDevicePass"},
                    }
                ]
            },
        )
        self.requests_mock.register_uri("PUT", f"{IAG_URL}/devices/all", json={})
        itential_adapter = itential.ItentialAnsibleDeviceAdapter(api_client=self.client, job=self.job, sync=None)
        itential_adapter.load()

        diff = self.nautobot_adapter.diff_to(itential_adapter)
        self.assertEqual(set(diff.dict()["all_group"]["all"]), {"+", "-"})
        for credential in ("oldDeviceUser", "oldDevicePass", "testDeviceUser", "testDevicePass"):
            with self.subTest(credential=credential):
                self.assertNotIn(credential, json.dumps(diff.dict()))

        self.nautobot_adapter.sync_to(itential_adapter, diff=diff)
        update_group = next(
            request
            for request in self.requests_mock.request_history
            if request.method == "PUT" and request.url.endswith("/all")
        )
        self.assertEqual(update_group.json()["ansible_username"], "testDeviceUser")
        self.assertEqual(update_group.json()["ansible_password"], "testDevicePass")
