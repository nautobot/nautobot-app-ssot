"""Proxmox VE integration model tests."""

import os
from copy import deepcopy
from unittest import mock

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db.models import ProtectedError
from nautobot.apps.testing import TestCase
from nautobot.dcim.models import Device, DeviceType, Location, LocationType, Manufacturer
from nautobot.extras.choices import (
    SecretsGroupAccessTypeChoices,
    SecretsGroupSecretTypeChoices,
)
from nautobot.extras.management import populate_status_choices
from nautobot.extras.models import (
    ExternalIntegration,
    Role,
    Secret,
    SecretsGroup,
    SecretsGroupAssociation,
    Status,
    Tag,
)
from nautobot.ipam.models import Namespace
from nautobot.tenancy.models import Tenant
from nautobot.virtualization.models import ClusterType, VirtualMachine

from nautobot_ssot.integrations.proxmox.choices import PrimaryIpSortByChoices
from nautobot_ssot.integrations.proxmox.constants import SSOT_TAG_NAME, get_ssot_tag_name
from nautobot_ssot.integrations.proxmox.models import SSOTProxmoxConfig


@mock.patch.dict(
    os.environ,
    {
        "NAUTOBOT_SSOT_PROXMOX_TOKEN_ID": "svc@pve!nautobot",
        "NAUTOBOT_SSOT_PROXMOX_TOKEN_SECRET": "00000000-0000-0000-0000-000000000000",
    },
)
class TestSSOTProxmoxConfig(TestCase):  # pylint: disable=too-many-public-methods
    """Tests for the SSOTProxmoxConfig model."""

    @classmethod
    def setUpTestData(cls):
        """Set up data shared across tests."""
        populate_status_choices()
        # The config checks that each mapped status is enabled for VMs or IP addresses.
        Status.objects.get_or_create(name="Suspended")[0].content_types.add(
            ContentType.objects.get_for_model(VirtualMachine)
        )

        secrets_group, _ = SecretsGroup.objects.get_or_create(name="ProxmoxSSOTModelUnitTest")
        token_id, _ = Secret.objects.get_or_create(
            name="Proxmox Token ID - ProxmoxSSOTModelUnitTest",
            defaults={
                "provider": "environment-variable",
                "parameters": {"variable": "NAUTOBOT_SSOT_PROXMOX_TOKEN_ID"},
            },
        )
        token_secret, _ = Secret.objects.get_or_create(
            name="Proxmox Token Secret - ProxmoxSSOTModelUnitTest",
            defaults={
                "provider": "environment-variable",
                "parameters": {"variable": "NAUTOBOT_SSOT_PROXMOX_TOKEN_SECRET"},
            },
        )
        cls.sg_token_id, _ = SecretsGroupAssociation.objects.get_or_create(
            secrets_group=secrets_group,
            access_type=SecretsGroupAccessTypeChoices.TYPE_REST,
            secret_type=SecretsGroupSecretTypeChoices.TYPE_USERNAME,
            defaults={"secret": token_id},
        )
        cls.sg_token_secret, _ = SecretsGroupAssociation.objects.get_or_create(
            secrets_group=secrets_group,
            access_type=SecretsGroupAccessTypeChoices.TYPE_REST,
            secret_type=SecretsGroupSecretTypeChoices.TYPE_TOKEN,
            defaults={"secret": token_secret},
        )
        cls.external_integration = ExternalIntegration.objects.create(
            name="ProxmoxModelUnitTestInstance",
            remote_url="https://pve.local:8006",
            secrets_group=secrets_group,
            verify_ssl=False,
            timeout=30,
        )

        cls.ssot_tag = Tag.objects.get_or_create(name="ProxmoxModelUnitTestTag")[0]
        cls.cluster_type = ClusterType.objects.get_or_create(name="ProxmoxModelUnitTestClusterType")[0]
        location_type, _ = LocationType.objects.get_or_create(name="ProxmoxModelUnitTestLocationType")
        location_type.content_types.add(ContentType.objects.get_for_model(Device))
        active_status, _ = Status.objects.get_or_create(name="Active")
        cls.location = Location.objects.get_or_create(
            name="ProxmoxModelUnitTestLocation",
            defaults={"location_type": location_type, "status": active_status},
        )[0]
        manufacturer, _ = Manufacturer.objects.get_or_create(name="ProxmoxModelUnitTestManufacturer")
        cls.device_type = DeviceType.objects.get_or_create(
            manufacturer=manufacturer, model="ProxmoxModelUnitTestDeviceType"
        )[0]
        cls.device_role = Role.objects.get_or_create(name="ProxmoxModelUnitTestRole")[0]

        cls.proxmox_config_dict = {
            "name": "ProxmoxModelUnitTestConfig",
            "description": "Unit Test Config",
            "proxmox_instance": cls.external_integration,
            "enable_sync_to_nautobot": True,
            "default_vm_status_map": {"running": "Active", "stopped": "Offline"},
            "default_ip_status_map": {"PREFERRED": "Active", "REMOVED": "Deprecated"},
            "primary_ip_sort_by": PrimaryIpSortByChoices.LOWEST,
            "default_ignore_link_local": True,
            "job_enabled": True,
            "default_ssot_tag": cls.ssot_tag,
            "default_cluster_type": cls.cluster_type,
            "default_location": cls.location,
            "default_device_type": cls.device_type,
            "default_device_role": cls.device_role,
        }

    def test_create_config_required_fields_only(self):
        """A config with only required fields saves and gets the expected defaults."""
        config = SSOTProxmoxConfig(
            name="ProxmoxReqOnly",
            proxmox_instance=self.external_integration,
            default_ssot_tag=self.ssot_tag,
            default_cluster_type=self.cluster_type,
            default_location=self.location,
            default_device_type=self.device_type,
            default_device_role=self.device_role,
        )
        config.validated_save()

        config_db = SSOTProxmoxConfig.objects.get(name="ProxmoxReqOnly")
        self.assertEqual(config_db.description, "")
        self.assertEqual(config_db.proxmox_instance, self.external_integration)
        self.assertTrue(config_db.enable_sync_to_nautobot)
        self.assertTrue(config_db.use_clusters)
        self.assertTrue(config_db.sync_lxc)
        self.assertTrue(config_db.sync_nodes_as_devices)
        self.assertEqual(
            config_db.default_vm_status_map,
            {"running": "Active", "stopped": "Offline", "paused": "Suspended"},
        )
        self.assertEqual(config_db.default_ip_status_map, {"PREFERRED": "Active", "REMOVED": "Deprecated"})
        self.assertEqual(config_db.primary_ip_sort_by, PrimaryIpSortByChoices.LOWEST)
        self.assertFalse(config_db.job_enabled)
        self.assertEqual(config_db.default_cluster_type, self.cluster_type)
        self.assertEqual(config_db.default_ssot_tag, self.ssot_tag)
        self.assertEqual(config_db.default_location, self.location)
        self.assertEqual(config_db.default_device_type, self.device_type)
        self.assertEqual(config_db.default_device_role, self.device_role)
        self.assertEqual(config_db.default_node_interface_type_map["eth"], "1000base-t")
        self.assertEqual(config_db.default_node_interface_type_map["bond"], "lag")
        self.assertEqual(config_db.default_node_interface_type_map["bridge"], "bridge")
        self.assertEqual(config_db.default_node_interface_type_map["vlan"], "virtual")
        self.assertEqual(config_db.node_namespace.name, "Global")
        self.assertEqual(config_db.vm_namespace.name, "Global")

    def test_namespace_in_use_cannot_be_deleted(self):
        """A namespace a config uses for node or VM IPs cannot be deleted."""
        for field in ("node_namespace", "vm_namespace"):
            with self.subTest(field=field):
                namespace = Namespace.objects.create(name=f"Proxmox {field}")
                config = SSOTProxmoxConfig(
                    name=f"Proxmox {field}",
                    proxmox_instance=self.external_integration,
                    default_ssot_tag=self.ssot_tag,
                    default_cluster_type=self.cluster_type,
                    default_location=self.location,
                    default_device_type=self.device_type,
                    default_device_role=self.device_role,
                    **{field: namespace},
                )
                config.validated_save()
                with self.assertRaises(ProtectedError):
                    namespace.delete()

    def test_default_tenant_in_use_cannot_be_deleted(self):
        """A Tenant that a config uses as its Default Tenant cannot be deleted."""
        tenant = Tenant.objects.create(name="Proxmox Team")
        config_dict = deepcopy(self.proxmox_config_dict)
        config_dict["name"] = "ProxmoxTenantConfig"
        config = SSOTProxmoxConfig(**config_dict, default_tenant=tenant)
        config.validated_save()

        with self.assertRaises(ProtectedError):
            tenant.delete()

    def test_status_not_enabled_for_model_rejected(self):
        """A mapped status that exists but is not enabled for VMs or IP addresses is rejected."""
        Status.objects.create(name="Proxmox unused status")
        for field_name, value in (
            (
                "default_vm_status_map",
                {"running": "Proxmox unused status", "stopped": "Offline", "paused": "Suspended"},
            ),
            ("default_ip_status_map", {"PREFERRED": "Proxmox unused status", "REMOVED": "Deprecated"}),
        ):
            with self.subTest(field_name=field_name):
                config = SSOTProxmoxConfig(**{**deepcopy(self.proxmox_config_dict), field_name: value})
                with self.assertRaises(ValidationError) as failure:
                    config.full_clean()
                self.assertIn("is not enabled for", failure.exception.message_dict[field_name][0])

    def test_location_type_must_allow_devices_when_nodes_synced(self):
        """A Default Location whose type doesn't allow Devices is rejected only while nodes are synced."""
        region_type = LocationType.objects.create(name="Proxmox Region Type")
        region = Location.objects.create(
            name="Proxmox Region", location_type=region_type, status=Status.objects.get(name="Active")
        )
        config = SSOTProxmoxConfig(**{**deepcopy(self.proxmox_config_dict), "default_location": region})
        with self.assertRaises(ValidationError) as failure:
            config.full_clean()
        self.assertIn("doesn't allow Devices", failure.exception.message_dict["default_location"][0])

        config.sync_nodes_as_devices = False
        config.full_clean()

    def test_default_node_interface_type_map_custom_value(self):
        """A custom node interface type map with valid keys/values is accepted and persisted."""
        config_dict = deepcopy(self.proxmox_config_dict)
        config_dict["name"] = "ProxmoxCustomIfaceMap"
        config_dict["default_node_interface_type_map"] = {"eth": "10gbase-t", "bridge": "bridge"}
        config = SSOTProxmoxConfig(**config_dict)
        config.validated_save()
        config_db = SSOTProxmoxConfig.objects.get(name="ProxmoxCustomIfaceMap")
        self.assertEqual(config_db.default_node_interface_type_map, {"eth": "10gbase-t", "bridge": "bridge"})

    def test_default_node_interface_type_map_empty_allowed(self):
        """An empty node interface type map is allowed (the sync falls back to the default)."""
        config_dict = deepcopy(self.proxmox_config_dict)
        config_dict["name"] = "ProxmoxEmptyIfaceMap"
        config_dict["default_node_interface_type_map"] = {}
        config = SSOTProxmoxConfig(**config_dict)
        config.full_clean()  # must not raise

    def test_default_node_interface_type_map_unknown_key(self):
        """An unknown Proxmox interface type key is rejected."""
        config_dict = deepcopy(self.proxmox_config_dict)
        config_dict["default_node_interface_type_map"] = {"wlan": "1000base-t"}
        config = SSOTProxmoxConfig(**config_dict)
        with self.assertRaises(ValidationError) as failure:
            config.full_clean()
        self.assertIn("default_node_interface_type_map", failure.exception.error_dict)
        self.assertIn("Unknown Proxmox interface type 'wlan'", failure.exception.messages[0])

    def test_default_node_interface_type_map_invalid_type(self):
        """An unknown type name, or a value that is not a string, is rejected with a validation error."""
        for value in ("not-a-real-type", ["bridge"], {"x": 1}, 1):
            with self.subTest(value=value):
                config_dict = deepcopy(self.proxmox_config_dict)
                config_dict["default_node_interface_type_map"] = {"eth": value}
                config = SSOTProxmoxConfig(**config_dict)
                with self.assertRaises(ValidationError) as failure:
                    config.full_clean()
                self.assertIn("default_node_interface_type_map", failure.exception.error_dict)
                self.assertIn("not a valid Nautobot interface type", failure.exception.messages[0])

    def test_default_location_required_only_for_node_sync(self):
        """A config without a Default Location is valid only when Sync Nodes as Devices is off."""
        config_dict = deepcopy(self.proxmox_config_dict)
        config_dict["default_location"] = None
        config = SSOTProxmoxConfig(**config_dict)
        with self.assertRaises(ValidationError) as failure:
            config.full_clean()
        self.assertIn("default_location", failure.exception.error_dict)

        config.sync_nodes_as_devices = False
        config.full_clean()

    def test_default_vm_status_map_must_be_dict(self):
        """A non-dict default_vm_status_map is rejected."""
        config_dict = deepcopy(self.proxmox_config_dict)
        config_dict["default_vm_status_map"] = "not a dict"
        config = SSOTProxmoxConfig(**config_dict)
        with self.assertRaises(ValidationError) as failure:
            config.full_clean()
        self.assertIn("default_vm_status_map", failure.exception.error_dict)
        self.assertEqual(failure.exception.messages[0], "Virtual Machine status map must be a dict.")

    def test_default_vm_status_map_not_empty(self):
        """An empty default_vm_status_map is rejected."""
        config_dict = deepcopy(self.proxmox_config_dict)
        config_dict["default_vm_status_map"] = {}
        config = SSOTProxmoxConfig(**config_dict)
        with self.assertRaises(ValidationError) as failure:
            config.full_clean()
        self.assertIn("default_vm_status_map", failure.exception.error_dict)

    def test_default_vm_status_map_value_must_be_string(self):
        """A non-string default_vm_status_map value is rejected."""
        config_dict = deepcopy(self.proxmox_config_dict)
        config_dict["default_vm_status_map"] = {"running": 1}
        config = SSOTProxmoxConfig(**config_dict)
        with self.assertRaises(ValidationError) as failure:
            config.full_clean()
        self.assertIn("default_vm_status_map", failure.exception.error_dict)
        self.assertEqual(failure.exception.messages[0], "Value of 'running' must be a string.")

    def test_default_vm_status_map_status_must_exist(self):
        """A default_vm_status_map value naming a missing Status is rejected."""
        config_dict = deepcopy(self.proxmox_config_dict)
        config_dict["default_vm_status_map"] = {"running": "DoesNotExist"}
        config = SSOTProxmoxConfig(**config_dict)
        with self.assertRaises(ValidationError) as failure:
            config.full_clean()
        self.assertIn("default_vm_status_map", failure.exception.error_dict)
        self.assertEqual(failure.exception.messages[0], "No existing status found for 'DoesNotExist'.")

    def test_default_ip_status_map_invalid_key(self):
        """A default_ip_status_map key other than PREFERRED or REMOVED is rejected."""
        config_dict = deepcopy(self.proxmox_config_dict)
        config_dict["default_ip_status_map"] = {"PREFERRED": "Active", "BOGUS": "Active"}
        config = SSOTProxmoxConfig(**config_dict)
        with self.assertRaises(ValidationError) as failure:
            config.full_clean()
        self.assertIn("default_ip_status_map", failure.exception.error_dict)
        self.assertEqual(failure.exception.messages[0], "IP status map keys must be exactly: PREFERRED, REMOVED.")

    def test_default_ip_status_map_missing_key(self):
        """A default_ip_status_map missing PREFERRED or REMOVED is rejected."""
        config_dict = deepcopy(self.proxmox_config_dict)
        config_dict["default_ip_status_map"] = {"PREFERRED": "Active"}
        config = SSOTProxmoxConfig(**config_dict)
        with self.assertRaises(ValidationError) as failure:
            config.full_clean()
        self.assertIn("default_ip_status_map", failure.exception.error_dict)
        self.assertEqual(failure.exception.messages[0], "IP status map keys must be exactly: PREFERRED, REMOVED.")

    def test_instance_must_have_secrets_group(self):
        """A proxmox_instance without a SecretsGroup is rejected."""
        config_dict = deepcopy(self.proxmox_config_dict)
        config_dict["proxmox_instance"].secrets_group = None
        config = SSOTProxmoxConfig(**config_dict)
        with self.assertRaises(ValidationError) as failure:
            config.full_clean()
        self.assertIn("proxmox_instance", failure.exception.error_dict)
        self.assertEqual(
            failure.exception.messages[0],
            "Proxmox VE instance must have Secrets group assigned.",
        )

    def test_instance_secrets_group_requires_rest_token(self):
        """A SecretsGroup without a REST Token secret is rejected."""
        config_dict = deepcopy(self.proxmox_config_dict)
        config = SSOTProxmoxConfig(**config_dict)
        self.sg_token_secret.secret_type = SecretsGroupSecretTypeChoices.TYPE_PASSWORD
        self.sg_token_secret.save()
        with self.assertRaises(ValidationError) as failure:
            config.full_clean()
        self.assertIn("proxmox_instance", failure.exception.error_dict)
        self.assertIn("Token", failure.exception.messages[0])
        self.sg_token_secret.secret_type = SecretsGroupSecretTypeChoices.TYPE_TOKEN
        self.sg_token_secret.save()

    def test_instance_secrets_group_requires_rest_username(self):
        """A SecretsGroup without a REST Username secret is rejected."""
        config = SSOTProxmoxConfig(**deepcopy(self.proxmox_config_dict))
        self.sg_token_id.secret_type = SecretsGroupSecretTypeChoices.TYPE_PASSWORD
        self.sg_token_id.save()
        with self.assertRaises(ValidationError) as failure:
            config.full_clean()
        self.assertIn("proxmox_instance", failure.exception.error_dict)
        self.assertIn("Username", failure.exception.messages[0])

    def test_unreadable_token_secret_is_validation_error(self):
        """A token secret whose environment variable is unset is a validation error on the instance field."""
        config = SSOTProxmoxConfig(**deepcopy(self.proxmox_config_dict))
        with mock.patch.dict(os.environ, {"NAUTOBOT_SSOT_PROXMOX_TOKEN_ID": "svc@pve!nautobot"}, clear=True):
            with self.assertRaises(ValidationError) as failure:
                config.full_clean()
        self.assertIn("proxmox_instance", failure.exception.error_dict)
        self.assertIn("NAUTOBOT_SSOT_PROXMOX_TOKEN_SECRET", failure.exception.messages[0])

    def test_missing_instance_is_a_field_error(self):
        """A config without a Proxmox VE instance reports the missing field instead of raising another error."""
        config_dict = deepcopy(self.proxmox_config_dict)
        del config_dict["proxmox_instance"]
        config = SSOTProxmoxConfig(**config_dict)
        with self.assertRaises(ValidationError) as failure:
            config.full_clean()
        self.assertIn("proxmox_instance", failure.exception.error_dict)

    def test_instance_remote_url_must_use_https(self):
        """A Proxmox VE instance whose Remote URL does not use https is rejected."""
        for url in ("http://pve.local:8006", "pve.local:8006"):
            with self.subTest(url=url):
                self.external_integration.remote_url = url
                config = SSOTProxmoxConfig(**deepcopy(self.proxmox_config_dict))
                config.proxmox_instance = self.external_integration
                with self.assertRaises(ValidationError) as failure:
                    config.full_clean()
                self.assertIn("https://", failure.exception.error_dict["proxmox_instance"][0].messages[0])
        self.external_integration.refresh_from_db()

    def test_default_ssot_tag_survives_tag_deletion(self):
        """Deleting the default SSoT Tag nulls the FK and the tag name falls back to the default."""
        config_dict = deepcopy(self.proxmox_config_dict)
        config = SSOTProxmoxConfig(**config_dict)
        config.validated_save()

        self.ssot_tag.delete()

        config.refresh_from_db()
        self.assertIsNone(config.default_ssot_tag)
        self.assertEqual(get_ssot_tag_name(config), SSOT_TAG_NAME)
