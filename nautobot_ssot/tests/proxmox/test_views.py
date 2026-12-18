"""UI, REST API and filter tests for `SSOTProxmoxConfig`."""

from unittest import skip

from django.apps import apps as django_apps
from django.test import override_settings
from django.urls import reverse
from nautobot.apps.testing import APIViewTestCases, TestCase, ViewTestCases
from nautobot.ipam.models import get_default_namespace_pk

from nautobot_ssot.integrations.proxmox.filters import SSOTProxmoxConfigFilterSet
from nautobot_ssot.integrations.proxmox.models import SSOTProxmoxConfig
from nautobot_ssot.integrations.proxmox.navigation import nav_items
from nautobot_ssot.integrations.proxmox.signals import nautobot_database_ready_callback

from .proxmox_fixtures import create_default_proxmox_config


def _create_configs():
    """Create three configs that share one External Integration and the default objects.

    Returns:
        SSOTProxmoxConfig: The first config.
    """
    nautobot_database_ready_callback(sender=None, apps=django_apps)
    first = create_default_proxmox_config()
    for name in ("ProxmoxViewTest2", "ProxmoxViewTest3"):
        config = SSOTProxmoxConfig.objects.get(pk=first.pk)
        config.pk = None
        config._state.adding = True  # pylint: disable=protected-access
        config.name = name
        config.save()
    return first


class TestSSOTProxmoxConfigViews(  # pylint: disable=too-many-ancestors
    ViewTestCases.GetObjectViewTestCase,
    ViewTestCases.ListObjectsViewTestCase,
    ViewTestCases.CreateObjectViewTestCase,
    ViewTestCases.EditObjectViewTestCase,
    ViewTestCases.DeleteObjectViewTestCase,
):
    """UI view tests for `SSOTProxmoxConfig`."""

    model = SSOTProxmoxConfig

    @classmethod
    def setUpTestData(cls):
        """Create configs and the form data for create and edit."""
        config = _create_configs()
        cls.config = config
        integration = config.proxmox_instance
        # The pass-through fields match the integration, so saving needs no permission on it.
        cls.form_data = {
            "name": "ProxmoxViewTestNew",
            "description": "",
            "proxmox_instance": integration.pk,
            "proxmox_secrets_group": integration.secrets_group.pk,
            "proxmox_remote_url": integration.remote_url,
            "proxmox_verify_ssl": integration.verify_ssl,
            "proxmox_timeout": integration.timeout,
            "enable_sync_to_nautobot": True,
            "use_clusters": True,
            "sync_lxc": True,
            "sync_nodes_as_devices": True,
            "sync_proxmox_tags": True,
            "default_ssot_tag": config.default_ssot_tag.pk,
            # The keys are in PostgreSQL `jsonb` order (shorter keys first), which is the order the saved values are
            # read back in.
            "default_vm_status_map": '{"paused": "Suspended", "running": "Active", "stopped": "Offline"}',
            "default_ip_status_map": '{"REMOVED": "Deprecated", "PREFERRED": "Active"}',
            "default_node_interface_type_map": '{"eth": "1000base-t", "bond": "lag", "vlan": "virtual", "bridge": "bridge"}',
            "primary_ip_sort_by": config.primary_ip_sort_by,
            "default_ignore_link_local": True,
            "job_enabled": False,
            "default_clustergroup_name": config.default_clustergroup_name,
            "default_cluster_name": config.default_cluster_name,
            "default_cluster_type": config.default_cluster_type.pk,
            "default_location": config.default_location.pk,
            "default_device_type": config.default_device_type.pk,
            "default_device_role": config.default_device_role.pk,
            "node_namespace": get_default_namespace_pk(),
            "vm_namespace": get_default_namespace_pk(),
        }

    @skip("Nautobot finds the UI viewset by name in `nautobot_ssot.views`; this integration registers its own.")
    def test_custom_actions(self):
        """Not run; see the skip reason."""

    @skip("Nautobot finds the model form by name in `nautobot_ssot.forms`; this integration registers its own.")
    def test_extra_feature_form_fields_present(self):
        """Not run; see the skip reason."""

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_detail_page_shows_enable_switches(self):
        """The detail page shows *Sync to Nautobot* and *Enabled for Sync Job*."""
        response = self.client.get(self.config.get_absolute_url())

        self.assertHttpStatus(response, 200)
        # The panel title-cases field labels.
        for label in ("Sync To Nautobot", "Enabled For Sync Job"):
            self.assertIn(label, response.content.decode())

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_edit_without_integration_permission_keeps_integration(self):
        """Changing the Remote URL without permission on the External Integration leaves it unchanged."""
        self.add_permissions("nautobot_ssot.change_ssotproxmoxconfig", "nautobot_ssot.view_ssotproxmoxconfig")
        config = SSOTProxmoxConfig.objects.get(pk=self.config.pk)
        form_data = dict(self.form_data, name=config.name, proxmox_remote_url="https://attacker.example.com:8006")

        response = self.client.post(self._get_url("edit", config), data=form_data)

        self.assertHttpStatus(response, 200)
        self.assertIn("You do not have permission to change the External Integration", response.content.decode())
        config.proxmox_instance.refresh_from_db()
        self.assertEqual(config.proxmox_instance.remote_url, "https://pve.local:8006")


class TestSSOTProxmoxConfigAPI(  # pylint: disable=too-many-ancestors
    APIViewTestCases.GetObjectViewTestCase,
    APIViewTestCases.ListObjectsViewTestCase,
    APIViewTestCases.CreateObjectViewTestCase,
    APIViewTestCases.UpdateObjectViewTestCase,
    APIViewTestCases.DeleteObjectViewTestCase,
):
    """REST API tests for `SSOTProxmoxConfig`."""

    model = SSOTProxmoxConfig
    choices_fields = ["primary_ip_sort_by"]

    @classmethod
    def setUpTestData(cls):
        """Create configs and the data for create and update."""
        config = _create_configs()
        common = {
            "proxmox_instance": config.proxmox_instance.pk,
            "default_ssot_tag": config.default_ssot_tag.pk,
            "default_cluster_type": config.default_cluster_type.pk,
            "default_location": config.default_location.pk,
            "default_device_type": config.default_device_type.pk,
            "default_device_role": config.default_device_role.pk,
        }
        cls.create_data = [dict(common, name=f"ProxmoxAPITest{index}") for index in range(3)]
        cls.update_data = {"description": "Updated through the REST API."}

    def test_create_with_http_instance_is_rejected(self):
        """Creating a config whose External Integration has an http:// Remote URL fails validation."""
        self.add_permissions("nautobot_ssot.add_ssotproxmoxconfig")
        integration = SSOTProxmoxConfig.objects.first().proxmox_instance
        integration.remote_url = "http://pve.local:8006"
        integration.save()

        response = self.client.post(self._get_list_url(), dict(self.create_data[0]), format="json", **self.header)

        self.assertHttpStatus(response, 400)
        self.assertIn("proxmox_instance", response.json())


class TestSSOTProxmoxConfigFilterSet(TestCase):
    """Tests for `SSOTProxmoxConfigFilterSet`."""

    @classmethod
    def setUpTestData(cls):
        """Create configs to filter."""
        _create_configs()

    def test_q_searches_name(self):
        """The `q` filter matches configs by part of their name, case-insensitively."""
        cases = (("viewtest2", {"ProxmoxViewTest2"}), ("ProxmoxViewTest", {"ProxmoxViewTest2", "ProxmoxViewTest3"}))
        for value, expected in cases:
            with self.subTest(q=value):
                queryset = SSOTProxmoxConfigFilterSet({"q": value}, SSOTProxmoxConfig.objects.all()).qs
                self.assertEqual(set(queryset.values_list("name", flat=True)), expected)


class TestSSOTProxmoxConfigNavigation(TestCase):
    """Tests for the Proxmox VE config navigation item."""

    def test_nav_item_links_to_config_list(self):
        """The navigation item links to the config list and needs view permission on configs."""
        (item,) = nav_items
        self.assertEqual(item.link, reverse("plugins:nautobot_ssot:ssotproxmoxconfig_list"))
        self.assertEqual(list(item.permissions), ["nautobot_ssot.view_ssotproxmoxconfig"])
