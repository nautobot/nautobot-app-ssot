"""Proxmox VE integration form tests."""

from django.contrib.contenttypes.models import ContentType
from nautobot.apps.testing import TestCase
from nautobot.dcim.models import Device, DeviceType, Location, LocationType, Manufacturer
from nautobot.extras.choices import (
    SecretsGroupAccessTypeChoices,
    SecretsGroupSecretTypeChoices,
)
from nautobot.extras.models import (
    ExternalIntegration,
    Role,
    Secret,
    SecretsGroup,
    SecretsGroupAssociation,
    Status,
    Tag,
)
from nautobot.ipam.models import get_default_namespace_pk
from nautobot.tenancy.models import Tenant
from nautobot.virtualization.models import ClusterType, VirtualMachine

from nautobot_ssot.integrations.proxmox.forms import SSOTProxmoxConfigForm


class TestSSOTProxmoxConfigForm(TestCase):
    """Tests for the SSOTProxmoxConfigForm pass-through fields."""

    @classmethod
    def setUpTestData(cls):
        """Set up data shared across tests."""
        cls.good_secrets_group = cls._build_secrets_group("ProxmoxFormGoodSG", with_token=True)
        cls.bad_secrets_group = cls._build_secrets_group("ProxmoxFormBadSG", with_token=False)
        cls.integration = ExternalIntegration.objects.create(
            name="ProxmoxFormUnitTestInstance",
            remote_url="https://placeholder.local:8006",
            secrets_group=cls.good_secrets_group,
            verify_ssl=True,
            timeout=30,
        )
        cls.ssot_tag = Tag.objects.get_or_create(name="ProxmoxFormUnitTestTag")[0]
        # These statuses are not built into Nautobot. `nautobot_database_ready_callback` normally creates them, but
        # this test does not run it.
        Status.objects.get_or_create(name="Suspended")[0].content_types.add(
            ContentType.objects.get_for_model(VirtualMachine)
        )
        cls.cluster_type = ClusterType.objects.get_or_create(name="ProxmoxFormUnitTestClusterType")[0]
        location_type, _ = LocationType.objects.get_or_create(name="ProxmoxFormUnitTestLocationType")
        location_type.content_types.add(ContentType.objects.get_for_model(Device))
        cls.location = Location.objects.get_or_create(
            name="ProxmoxFormUnitTestLocation",
            defaults={"location_type": location_type, "status": Status.objects.get_or_create(name="Active")[0]},
        )[0]
        manufacturer, _ = Manufacturer.objects.get_or_create(name="ProxmoxFormUnitTestManufacturer")
        cls.device_type = DeviceType.objects.get_or_create(
            manufacturer=manufacturer, model="ProxmoxFormUnitTestDeviceType"
        )[0]
        cls.device_role = Role.objects.get_or_create(name="ProxmoxFormUnitTestRole")[0]
        cls.base_form_data = {
            "name": "ProxmoxFormUnitTestConfig",
            "description": "",
            "proxmox_instance": cls.integration.pk,
            "enable_sync_to_nautobot": True,
            "use_clusters": True,
            "sync_lxc": True,
            "sync_nodes_as_devices": True,
            "sync_proxmox_tags": True,
            "default_ssot_tag": cls.ssot_tag.pk,
            "default_vm_status_map": '{"running": "Active", "stopped": "Offline", "paused": "Suspended"}',
            "default_ip_status_map": '{"PREFERRED": "Active", "REMOVED": "Deprecated"}',
            "default_node_interface_type_map": "{}",
            "primary_ip_sort_by": "Lowest",
            "default_ignore_link_local": True,
            "job_enabled": False,
            "default_clustergroup_name": "Proxmox VE Default Cluster Group",
            "default_cluster_name": "Proxmox VE Default Cluster",
            "default_cluster_type": cls.cluster_type.pk,
            "default_location": cls.location.pk,
            "default_device_type": cls.device_type.pk,
            "default_device_role": cls.device_role.pk,
            "node_namespace": get_default_namespace_pk(),
            "vm_namespace": get_default_namespace_pk(),
            "proxmox_remote_url": "https://new-remote.local:8006",
            # Verify SSL is unticked. The Add form ignores these values and leaves the integration unchanged.
            "proxmox_verify_ssl": False,
            "proxmox_timeout": 45,
        }

    @staticmethod
    def _build_secrets_group(name, with_token):
        """Create a Secrets Group with a REST Username secret and, optionally, a REST Token secret.

        Args:
            name (str): Secrets Group name, also used as the Secret name prefix.
            with_token (bool): Whether to add the REST Token secret.

        Returns:
            SecretsGroup: The created or existing group.
        """
        secrets_group, _ = SecretsGroup.objects.get_or_create(name=name)
        token_id, _ = Secret.objects.get_or_create(
            name=f"{name}-id",
            defaults={"provider": "environment-variable", "parameters": {"variable": "NAUTOBOT_SSOT_PROXMOX_TOKEN_ID"}},
        )
        SecretsGroupAssociation.objects.get_or_create(
            secrets_group=secrets_group,
            access_type=SecretsGroupAccessTypeChoices.TYPE_REST,
            secret_type=SecretsGroupSecretTypeChoices.TYPE_USERNAME,
            defaults={"secret": token_id},
        )
        if with_token:
            token_secret, _ = Secret.objects.get_or_create(
                name=f"{name}-secret",
                defaults={
                    "provider": "environment-variable",
                    "parameters": {"variable": "NAUTOBOT_SSOT_PROXMOX_TOKEN_SECRET"},
                },
            )
            SecretsGroupAssociation.objects.get_or_create(
                secrets_group=secrets_group,
                access_type=SecretsGroupAccessTypeChoices.TYPE_REST,
                secret_type=SecretsGroupSecretTypeChoices.TYPE_TOKEN,
                defaults={"secret": token_secret},
            )
        return secrets_group

    def _create_config(self, name):
        """Create a config through the Add form, which leaves its ExternalIntegration unchanged.

        Args:
            name (str): The config name.

        Returns:
            SSOTProxmoxConfig: The saved config.
        """
        form = SSOTProxmoxConfigForm(data={**self.base_form_data, "name": name}, user=self.user)
        self.assertTrue(form.is_valid(), form.errors)
        return form.save()

    def _edit_form(self, user=None, **changes):
        """Build the Edit form of a new config, with the pass-through fields matching its ExternalIntegration.

        Args:
            user (Optional[User]): The requesting user.
            **changes: Form values to change.

        Returns:
            SSOTProxmoxConfigForm: The bound Edit form.
        """
        config = self._create_config(changes.get("name", self.base_form_data["name"]))
        form_data = {
            **self.base_form_data,
            "proxmox_secrets_group": self.integration.secrets_group.pk,
            "proxmox_remote_url": self.integration.remote_url,
            "proxmox_verify_ssl": self.integration.verify_ssl,
            "proxmox_timeout": self.integration.timeout,
            **changes,
        }
        return SSOTProxmoxConfigForm(data=form_data, instance=config, user=user)

    def test_add_form_prefills_proxmox_device_type(self):
        """The Add form pre-fills the Proxmox node Device Type, not a same-named one from another manufacturer."""
        for manufacturer_name in ("Another vendor", "Proxmox"):
            DeviceType.objects.get_or_create(
                manufacturer=Manufacturer.objects.get_or_create(name=manufacturer_name)[0], model="Proxmox Node"
            )

        form = SSOTProxmoxConfigForm(user=self.user)

        self.assertEqual(form.fields["default_device_type"].initial.manufacturer.name, "Proxmox")

    def test_add_form_leaves_integration_unchanged(self):
        """The Add form has no integration fields, needs no permission on the integration, and doesn't change it."""
        form = SSOTProxmoxConfigForm(data=self.base_form_data, user=self.user)
        for field_name in SSOTProxmoxConfigForm.integration_fields:
            self.assertNotIn(field_name, form.fields)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()

        self.integration.refresh_from_db()
        self.assertEqual(
            (
                self.integration.secrets_group,
                self.integration.remote_url,
                self.integration.verify_ssl,
                self.integration.timeout,
            ),
            (self.good_secrets_group, "https://placeholder.local:8006", True, 30),
        )

    def test_add_with_integration_missing_token_is_rejected(self):
        """Adding a config on an integration whose Secrets Group has no REST Token association fails validation."""
        self.integration.secrets_group = self.bad_secrets_group
        self.integration.save()
        form = SSOTProxmoxConfigForm(data=self.base_form_data, user=self.user)
        self.assertFalse(form.is_valid())
        self.assertIn("Token", form.errors["proxmox_instance"][0])

    def test_selecting_secrets_group_missing_token_is_rejected(self):
        """Picking a Secrets Group without a REST Token association on the Edit form fails model validation."""
        self.add_permissions("extras.change_externalintegration")
        form = self._edit_form(user=self.user, proxmox_secrets_group=self.bad_secrets_group.pk)
        self.assertFalse(form.is_valid())
        self.assertIn("proxmox_instance", form.errors)
        self.assertIn("Token", form.errors["proxmox_instance"][0])

    def test_edit_form_writes_through_to_integration(self):
        """On the Edit form, URL, Verify SSL and Timeout are saved to the ExternalIntegration."""
        self.add_permissions("extras.change_externalintegration")
        form = self._edit_form(
            user=self.user,
            proxmox_remote_url="https://new-remote.local:8006",
            proxmox_verify_ssl=False,
            proxmox_timeout=45,
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()

        self.integration.refresh_from_db()
        self.assertEqual(self.integration.remote_url, "https://new-remote.local:8006")
        self.assertFalse(self.integration.verify_ssl)
        self.assertEqual(self.integration.timeout, 45)

    def test_default_tenant_saved(self):
        """A Default Tenant selected in the form is saved on the config."""
        tenant = Tenant.objects.create(name="Proxmox Form Team")
        form = SSOTProxmoxConfigForm(data={**self.base_form_data, "default_tenant": tenant.pk}, user=self.user)
        self.assertTrue(form.is_valid(), form.errors)

        self.assertEqual(form.save().default_tenant, tenant)

    def test_remote_url_must_use_https(self):
        """A remote URL without the https scheme is rejected."""
        self.add_permissions("extras.change_externalintegration")
        for url in ("http://pve.local:8006", "pve.local:8006"):
            with self.subTest(url=url):
                form = self._edit_form(user=self.user, name=f"ProxmoxHttps {url}", proxmox_remote_url=url)
                self.assertFalse(form.is_valid())
                self.assertIn("proxmox_remote_url", form.errors)

    def test_secrets_and_secrets_group_are_never_created_by_the_form(self):
        """Saving the form creates no Secret or SecretsGroup objects."""
        secret_count_before = Secret.objects.count()
        secrets_group_count_before = SecretsGroup.objects.count()

        self.add_permissions("extras.change_externalintegration")
        form = self._edit_form(user=self.user, proxmox_remote_url="https://new-remote.local:8006")
        self.assertTrue(form.is_valid(), form.errors)
        form.save()

        self.assertEqual(Secret.objects.count(), secret_count_before)
        self.assertEqual(SecretsGroup.objects.count(), secrets_group_count_before)

    def test_changing_integration_needs_permission(self):
        """Changing the External Integration's fields without permission to change it is rejected."""
        for user in (None, self.user):
            with self.subTest(user=user):
                form = self._edit_form(
                    user=user, name=f"ProxmoxPerm {user}", proxmox_remote_url="https://new-remote.local:8006"
                )
                self.assertFalse(form.is_valid())
                self.assertIn("permission", str(form.non_field_errors()))
        self.integration.refresh_from_db()
        self.assertEqual(self.integration.remote_url, "https://placeholder.local:8006")

    def test_unchanged_integration_needs_no_permission(self):
        """A config can be saved without permission on its External Integration when its fields are unchanged."""
        form = self._edit_form(user=self.user)
        self.assertTrue(form.is_valid(), form.errors)
