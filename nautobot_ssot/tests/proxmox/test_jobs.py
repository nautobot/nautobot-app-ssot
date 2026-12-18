"""Test Proxmox VE Jobs."""

from unittest.mock import MagicMock, patch

from django.urls import reverse
from nautobot.apps.testing import TestCase
from nautobot.extras.models import JobResult, SecretsGroupAssociation
from nautobot.extras.secrets.exceptions import SecretValueNotFoundError

from nautobot_ssot.integrations.proxmox import jobs


def _mock_app_config(**overrides):
    """Build a mock SSOTProxmoxConfig for job tests.

    Args:
        **overrides: Attribute values to set on the mock.

    Returns:
        MagicMock: Mock with the attributes _get_proxmox_client_config() and run() read.
    """
    app_config = MagicMock()
    app_config.proxmox_instance.remote_url = "https://pve.local:8006"
    app_config.proxmox_instance.verify_ssl = False
    app_config.proxmox_instance.secrets_group.get_secret_value.side_effect = ["token-id", "token-secret"]
    app_config.default_vm_status_map = {"running": "Active"}
    app_config.default_ip_status_map = {"PREFERRED": "Active"}
    app_config.primary_ip_sort_by = "Lowest"
    app_config.default_ignore_link_local = True
    app_config.use_clusters = True
    app_config.sync_lxc = True
    app_config.sync_nodes_as_devices = True
    app_config.sync_proxmox_tags = True
    app_config.enable_sync_to_nautobot = True
    app_config.job_enabled = True
    for key, value in overrides.items():
        setattr(app_config, key, value)
    return app_config


class TestProxmoxDataSourceJob(TestCase):
    """Test the Proxmox VE job."""

    def test_metadata(self):
        """Job Meta attributes have the expected values."""
        self.assertEqual("Proxmox VE ⟹ Nautobot", jobs.ProxmoxDataSource.name)
        self.assertEqual("Proxmox VE ⟹ Nautobot", jobs.ProxmoxDataSource.Meta.name)
        self.assertEqual("Proxmox VE", jobs.ProxmoxDataSource.Meta.data_source)
        self.assertEqual(
            "Sync data from Proxmox VE into Nautobot.",
            jobs.ProxmoxDataSource.Meta.description,
        )

    def test_data_mappings(self):
        """data_mappings() returns the expected source/target mappings."""
        mappings = jobs.ProxmoxDataSource.data_mappings()

        expected = [
            ("Cluster", "ClusterGroup", reverse("virtualization:clustergroup_list")),
            ("Cluster", "Cluster", reverse("virtualization:cluster_list")),
            ("Node", "Device", reverse("dcim:device_list")),
            ("Node Interface", "Interface", reverse("dcim:interface_list")),
            ("Virtual Machine", "Virtual Machine", reverse("virtualization:virtualmachine_list")),
            ("VM Interface", "VMInterface", reverse("virtualization:vminterface_list")),
            ("IP Addresses", "IP Addresses", reverse("ipam:ipaddress_list")),
        ]
        self.assertEqual(len(mappings), len(expected))
        for mapping, (source_name, target_name, target_url) in zip(mappings, expected):
            self.assertEqual(mapping.source_name, source_name)
            self.assertIsNone(mapping.source_url)
            self.assertEqual(mapping.target_name, target_name)
            self.assertEqual(mapping.target_url, target_url)

    def test_get_proxmox_client_config(self):
        """_get_proxmox_client_config() builds a ProxmoxConfig from the SSOTProxmoxConfig instance."""
        app_config = _mock_app_config()
        client_config = jobs._get_proxmox_client_config(app_config, debug=True)  # pylint: disable=protected-access

        self.assertEqual(client_config.proxmox_uri, "https://pve.local:8006")
        self.assertEqual(client_config.token_id, "token-id")
        self.assertEqual(client_config.token_secret, "token-secret")
        self.assertFalse(client_config.verify_ssl)
        self.assertEqual(client_config.vm_status_map, {"running": "Active"})
        self.assertEqual(client_config.ip_status_map, {"PREFERRED": "Active"})
        self.assertEqual(client_config.primary_ip_sort_by, "Lowest")
        self.assertTrue(client_config.ignore_link_local)
        self.assertTrue(client_config.use_clusters)
        self.assertTrue(client_config.sync_lxc)
        self.assertTrue(client_config.sync_nodes_as_devices)
        self.assertTrue(client_config.sync_proxmox_tags)
        self.assertTrue(client_config.debug)

    def test_load_source_adapter_raises_on_auth_failure(self):
        """load_source_adapter() raises ValueError when the Proxmox client fails to authenticate."""
        job = jobs.ProxmoxDataSource()
        job.job_result = JobResult.objects.create(name="fake job", task_name="fake job", worker="default")
        job.config = _mock_app_config()
        job.debug = False
        job.cluster_filters = []

        with patch.object(jobs, "ProxmoxClient") as mock_client_cls:
            mock_client_cls.return_value.is_authenticated = False
            with self.assertRaises(ValueError) as ctx:
                job.load_source_adapter()
        self.assertEqual(str(ctx.exception), "Proxmox VE authentication failed.")

    def test_load_source_adapter_raises_on_unreadable_token(self):
        """load_source_adapter() logs the Secrets group and raises ValueError when the API token cannot be read."""
        job = jobs.ProxmoxDataSource()
        job.logger = MagicMock()
        job.config = _mock_app_config()
        job.config.proxmox_instance.secrets_group.get_secret_value.side_effect = SecretValueNotFoundError(
            "Proxmox Token ID", "EnvironmentVariableSecretsProvider", 'Undefined environment variable "TOKEN_ID"!'
        )
        job.debug = False
        job.cluster_filters = []

        with patch.object(jobs, "ProxmoxClient") as mock_client_cls:
            with self.assertRaises(ValueError) as ctx:
                job.load_source_adapter()
        self.assertEqual(str(ctx.exception), "Proxmox VE API token could not be read.")
        self.assertIn('Undefined environment variable "TOKEN_ID"!', job.logger.error.call_args.args)
        mock_client_cls.assert_not_called()

    def test_load_source_adapter_reports_broken_integration(self):
        """A missing Secrets Group or REST association stops the job with a clear error instead of a traceback."""
        cases = (
            ("secrets_group", None, "has no Secrets Group"),
            ("association", SecretsGroupAssociation.DoesNotExist(), "has no REST Username (Token ID) or REST Token"),
        )
        for name, problem, message in cases:
            with self.subTest(name):
                job = jobs.ProxmoxDataSource()
                job.logger = MagicMock()
                job.config = _mock_app_config()
                if name == "secrets_group":
                    job.config.proxmox_instance.secrets_group = problem
                else:
                    job.config.proxmox_instance.secrets_group.get_secret_value.side_effect = problem
                job.debug = False
                job.cluster_filters = []

                with patch.object(jobs, "ProxmoxClient") as mock_client_cls:
                    with self.assertRaises(ValueError) as ctx:
                        job.load_source_adapter()
                self.assertEqual(str(ctx.exception), "Proxmox VE API token could not be read.")
                self.assertIn(message, job.logger.error.call_args.args[0])
                mock_client_cls.assert_not_called()

    def test_load_source_adapter_warns_about_certificate(self):
        """The job log warns when certificate verification is off and when the certificate fails verification."""
        job = jobs.ProxmoxDataSource()
        job.logger = MagicMock()
        job.config = _mock_app_config()
        job.debug = False
        job.cluster_filters = []

        with patch.object(jobs, "ProxmoxClient") as mock_client_cls:
            mock_client_cls.return_value.is_authenticated = False
            mock_client_cls.return_value.ssl_error = "certificate verify failed"
            with self.assertRaises(ValueError):
                job.load_source_adapter()

        warnings = [call.args[0] for call in job.logger.warning.call_args_list]
        self.assertIn("SSL certificate verification is off", warnings[0])
        self.assertIn("could not be verified", warnings[1])

    def test_run_raises_when_config_switch_is_off(self):
        """A config with *Sync to Nautobot* or *Enabled for Sync Job* turned off stops the job before it connects."""
        cases = (
            ("enable_sync_to_nautobot", "Config not enabled for sync to Nautobot.", "has Sync to Nautobot turned off"),
            ("job_enabled", "Config not enabled for the sync job.", "is not enabled for the sync job"),
        )
        for field_name, error, message in cases:
            with self.subTest(field_name):
                job = jobs.ProxmoxDataSource()
                job.logger = MagicMock()
                config = _mock_app_config(**{field_name: False})

                with patch.object(jobs.ProxmoxDataSource, "load_source_adapter") as load_source_adapter:
                    with self.assertRaises(ValueError) as ctx:
                        job.run(debug=False, config=config, cluster_filters=[], dryrun=True)
                self.assertEqual(str(ctx.exception), error)
                self.assertIn(message, job.logger.error.call_args.args[0])
                load_source_adapter.assert_not_called()
