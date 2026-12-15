"""Tests for deleting Prefixes that are no longer in Infoblox (GitHub issue #1424)."""

import ipaddress
from unittest.mock import Mock, patch

from diffsync.enum import DiffSyncStatus
from django.db.models import ProtectedError
from nautobot.apps.testing import TestCase
from nautobot.extras.models import Status
from nautobot.ipam.models import IPAddress, Namespace, Prefix

from nautobot_ssot.integrations.infoblox.choices import DNSRecordTypeChoices, NautobotDeletableModelChoices
from nautobot_ssot.integrations.infoblox.diffsync.adapters.infoblox import InfobloxAdapter
from nautobot_ssot.integrations.infoblox.diffsync.adapters.nautobot import NautobotAdapter
from nautobot_ssot.integrations.infoblox.diffsync.models.nautobot import KEPT_UNDER_EMPTY_FILTER
from nautobot_ssot.tests.infoblox.fixtures_infoblox import create_default_infoblox_config, create_prefix_relationship


class TestNautobotNetworkDelete(TestCase):
    """Verify Prefixes missing from Infoblox are deleted only when Prefix is a Nautobot deletable model."""

    def setUp(self):
        """Create a config that syncs the dev network view and an Infoblox adapter holding that namespace."""
        create_prefix_relationship()
        self.config = create_default_infoblox_config()
        self.config.infoblox_sync_filters = [{"network_view": "dev"}]
        self.config.import_subnets = True
        self.config.import_ip_addresses = False
        self.status = Status.objects.get_or_create(name="Active")[0]
        self.namespace = Namespace.objects.get_or_create(name="dev")[0]
        self.infoblox_adapter = InfobloxAdapter(conn=Mock(), config=self.config)
        self.infoblox_adapter.add(self.infoblox_adapter.namespace(name="dev", ext_attrs={}))

    def _infoblox_network(self, network):
        self.infoblox_adapter.add(
            self.infoblox_adapter.prefix(
                network=network,
                description="",
                namespace="dev",
                status="Active",
                network_type="network",
                ext_attrs={},
                vlans={},
            )
        )

    def _nautobot_prefix(self, prefix):
        return Prefix.objects.create(prefix=prefix, status=self.status, type="network", namespace=self.namespace)

    def _sync(self, deletable_models, source_adapter="infoblox"):
        self.config.nautobot_deletable_models = deletable_models
        nb_adapter = NautobotAdapter(config=self.config)
        if source_adapter == "infoblox":
            source_adapter = self.infoblox_adapter
        nb_adapter.job = Mock(debug=False, logger=Mock(), source_adapter=source_adapter)
        nb_adapter.load()
        self.infoblox_adapter.sync_to(nb_adapter)
        return nb_adapter

    def _prefixes(self):
        return {str(prefix.prefix) for prefix in Prefix.objects.filter(namespace=self.namespace)}

    def test_resubnetted_prefix_is_deleted(self):
        self._nautobot_prefix("10.10.10.0/24")
        self._infoblox_network("10.10.10.0/25")
        self._infoblox_network("10.10.10.128/25")
        nb_adapter = self._sync([NautobotDeletableModelChoices.PREFIX])
        self.assertEqual(self._prefixes(), {"10.10.10.0/25", "10.10.10.128/25"})
        self.assertNotIn(("dev", "10.10.10.0/24"), nb_adapter.prefix_map)

    def test_prefix_is_kept_when_prefix_is_not_deletable(self):
        self._nautobot_prefix("10.10.10.0/24")
        self._infoblox_network("10.10.10.0/25")
        self._sync([NautobotDeletableModelChoices.IP_ADDRESS])
        self.assertEqual(self._prefixes(), {"10.10.10.0/24", "10.10.10.0/25"})

    def test_ip_addresses_move_to_the_parent_prefix(self):
        parent = self._nautobot_prefix("10.0.0.0/8")
        self._nautobot_prefix("10.1.0.0/16")
        ip_address = IPAddress.objects.create(address="10.1.0.5/16", status=self.status, namespace=self.namespace)
        self._infoblox_network("10.0.0.0/8")
        self._sync([NautobotDeletableModelChoices.PREFIX])
        self.assertEqual(self._prefixes(), {"10.0.0.0/8"})
        ip_address.refresh_from_db()
        self.assertEqual(ip_address.parent, parent)

    def test_prefix_without_parent_holding_ip_addresses_is_kept(self):
        self._nautobot_prefix("10.1.0.0/16")
        IPAddress.objects.create(address="10.1.0.5/16", status=self.status, namespace=self.namespace)
        nb_adapter = self._sync([NautobotDeletableModelChoices.PREFIX])
        self.assertEqual(self._prefixes(), {"10.1.0.0/16"})
        self.assertTrue(IPAddress.objects.filter(host="10.1.0.5").exists())
        (warning,) = self._delete_warnings(nb_adapter, "10.1.0.0/16")
        self.assertIn("Cannot delete Prefix 10.1.0.0/16", warning)
        self.assertIn(("dev", "10.1.0.0/16"), nb_adapter.prefix_map)

    def test_prefix_referenced_by_another_object_is_kept(self):
        self._nautobot_prefix("10.1.0.0/16")
        reason = (
            "Cannot delete some instances of model 'Prefix' because they are referenced through protected foreign "
            "keys: 'VirtualServer.source_nat_pool'."
        )
        with patch.object(Prefix, "delete", side_effect=ProtectedError(reason, set())):
            nb_adapter = self._sync([NautobotDeletableModelChoices.PREFIX])
        self.assertEqual(self._prefixes(), {"10.1.0.0/16"})
        self.assertEqual(
            self._delete_warnings(nb_adapter, "10.1.0.0/16"), [f"Unable to delete Prefix 10.1.0.0/16 in dev. {reason}"]
        )

    def test_prefix_under_empty_filter_entry_is_kept(self):
        self._nautobot_prefix("10.1.0.0/16")
        self._nautobot_prefix("192.168.0.0/24")
        self.infoblox_adapter.empty_prefix_filters = [("dev", ipaddress.ip_network("10.0.0.0/8"))]
        self._sync([NautobotDeletableModelChoices.PREFIX])
        self.assertEqual(self._prefixes(), {"10.1.0.0/16"})

    def test_empty_network_view_keeps_only_prefixes_of_that_ip_version(self):
        self._nautobot_prefix("10.1.0.0/16")
        self._nautobot_prefix("2001:db8::/32")
        self.infoblox_adapter.empty_prefix_filters = [("dev", ipaddress.ip_network("0.0.0.0/0"))]
        self._sync([NautobotDeletableModelChoices.PREFIX])
        self.assertEqual(self._prefixes(), {"10.1.0.0/16"})

    def test_prefix_under_empty_filter_entry_is_reported_as_kept(self):
        self._nautobot_prefix("10.1.0.0/16")
        self.infoblox_adapter.empty_prefix_filters = [("dev", ipaddress.ip_network("10.0.0.0/8"))]
        self.config.nautobot_deletable_models = [NautobotDeletableModelChoices.PREFIX]
        nb_adapter = NautobotAdapter(config=self.config)
        nb_adapter.job = Mock(debug=False, logger=Mock(), source_adapter=self.infoblox_adapter)
        nb_adapter.load()
        prefix = nb_adapter.get("prefix", {"network": "10.1.0.0/16", "namespace": "dev"})
        prefix.delete()
        self.assertEqual(prefix.get_status(), (DiffSyncStatus.SUCCESS, KEPT_UNDER_EMPTY_FILTER))

    def test_ip_address_under_empty_filter_entry_is_kept(self):
        self.config.import_ip_addresses = True
        self._nautobot_prefix("10.1.0.0/16")
        self._nautobot_prefix("192.168.0.0/24")
        IPAddress.objects.create(address="10.1.0.5/16", status=self.status, namespace=self.namespace)
        IPAddress.objects.create(address="192.168.0.5/24", status=self.status, namespace=self.namespace)
        self.infoblox_adapter.empty_prefix_filters = [("dev", ipaddress.ip_network("10.0.0.0/8"))]
        self._sync([NautobotDeletableModelChoices.IP_ADDRESS])
        self.assertEqual(
            {str(ip.address) for ip in IPAddress.objects.filter(parent__namespace=self.namespace)}, {"10.1.0.5/16"}
        )

    def _assert_dns_name_kept_under_empty_filter(self, dns_record_type, deletable_models):
        self.config.import_ip_addresses = True
        self.config.dns_record_type = dns_record_type
        self._nautobot_prefix("10.1.0.0/16")
        IPAddress.objects.create(
            address="10.1.0.5/16", status=self.status, namespace=self.namespace, dns_name="host1.example.com"
        )
        self.infoblox_adapter.empty_prefix_filters = [("dev", ipaddress.ip_network("10.0.0.0/8"))]
        self._sync([NautobotDeletableModelChoices.IP_ADDRESS, *deletable_models])
        self.assertEqual(IPAddress.objects.get(host="10.1.0.5").dns_name, "host1.example.com")

    def test_a_and_ptr_records_under_empty_filter_entry_are_kept(self):
        self._assert_dns_name_kept_under_empty_filter(
            DNSRecordTypeChoices.A_AND_PTR_RECORD,
            [NautobotDeletableModelChoices.DNS_A_RECORD, NautobotDeletableModelChoices.DNS_PTR_RECORD],
        )

    def test_host_record_under_empty_filter_entry_is_kept(self):
        self._assert_dns_name_kept_under_empty_filter(
            DNSRecordTypeChoices.HOST_RECORD, [NautobotDeletableModelChoices.DNS_HOST_RECORD]
        )

    def test_prefix_is_kept_when_infoblox_adapter_is_missing(self):
        self._nautobot_prefix("10.1.0.0/16")
        with self.assertRaises(AttributeError):
            self._sync([NautobotDeletableModelChoices.PREFIX], source_adapter=None)
        self.assertEqual(self._prefixes(), {"10.1.0.0/16"})

    @staticmethod
    def _delete_warnings(nb_adapter, network):
        warnings = [call.args[0] for call in nb_adapter.job.logger.warning.call_args_list]
        return [message for message in warnings if message.startswith(f"Unable to delete Prefix {network}")]
