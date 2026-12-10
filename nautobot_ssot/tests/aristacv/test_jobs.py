"""Test CloudVision Jobs."""

from unittest.mock import Mock, patch

from django.test import override_settings
from django.urls import reverse
from nautobot.apps.testing import TestCase
from nautobot.extras.models import JobResult

from nautobot_ssot.integrations.aristacv import jobs
from nautobot_ssot.utils.name_filter import NameFilter


class CloudVisionDataSourceJobTest(TestCase):
    """Test the CloudVision DataSource Job."""

    def test_metadata(self):
        """Verify correctness of the Job Meta attributes."""
        self.assertEqual("CloudVision ⟹ Nautobot", jobs.CloudVisionDataSource.name)
        self.assertEqual("CloudVision ⟹ Nautobot", jobs.CloudVisionDataSource.Meta.name)
        self.assertEqual("CloudVision", jobs.CloudVisionDataSource.data_source)
        self.assertEqual("Sync system tag data from CloudVision to Nautobot", jobs.CloudVisionDataSource.description)

    def test_data_mapping(self):  # pylint: disable=too-many-statements
        """Verify correctness of the data_mappings() API."""
        mappings = jobs.CloudVisionDataSource.data_mappings()

        self.assertEqual("topology_network_type", mappings[0].source_name)
        self.assertIsNone(mappings[0].source_url)
        self.assertEqual("Topology Network Type", mappings[0].target_name)
        self.assertIsNone(mappings[0].target_url)

        self.assertEqual("mlag", mappings[1].source_name)
        self.assertIsNone(mappings[1].source_url)
        self.assertEqual("MLAG", mappings[1].target_name)
        self.assertIsNone(mappings[1].target_url)

        self.assertEqual("mpls", mappings[2].source_name)
        self.assertIsNone(mappings[2].source_url)
        self.assertEqual("mpls", mappings[2].target_name)
        self.assertIsNone(mappings[2].target_url)

        self.assertEqual("model", mappings[3].source_name)
        self.assertIsNone(mappings[3].source_url)
        self.assertEqual("Device Type", mappings[3].target_name)
        self.assertEqual(reverse("dcim:devicetype_list"), mappings[3].target_url)

        self.assertEqual("systype", mappings[4].source_name)
        self.assertIsNone(mappings[4].source_url)
        self.assertEqual("systype", mappings[4].target_name)
        self.assertIsNone(mappings[4].target_url)

        self.assertEqual("serialnumber", mappings[5].source_name)
        self.assertIsNone(mappings[5].source_url)
        self.assertEqual("Device Serial Number", mappings[5].target_name)
        self.assertIsNone(mappings[5].target_url)

        self.assertEqual("pimbidir", mappings[6].source_name)
        self.assertIsNone(mappings[6].source_url)
        self.assertEqual("pimbidir", mappings[6].target_name)
        self.assertIsNone(mappings[6].target_url)

        self.assertEqual("sflow", mappings[7].source_name)
        self.assertIsNone(mappings[7].source_url)
        self.assertEqual("sFlow", mappings[7].target_name)
        self.assertIsNone(mappings[7].target_url)

        self.assertEqual("eostrain", mappings[8].source_name)
        self.assertIsNone(mappings[8].source_url)
        self.assertEqual("eostrain", mappings[8].target_name)
        self.assertIsNone(mappings[8].target_url)

        self.assertEqual("tapagg", mappings[9].source_name)
        self.assertIsNone(mappings[9].source_url)
        self.assertEqual("tapagg", mappings[9].target_name)
        self.assertIsNone(mappings[9].target_url)

        self.assertEqual("pim", mappings[10].source_name)
        self.assertIsNone(mappings[10].source_url)
        self.assertEqual("pim", mappings[10].target_name)
        self.assertIsNone(mappings[10].target_url)

        self.assertEqual("bgp", mappings[11].source_name)
        self.assertIsNone(mappings[11].source_url)
        self.assertEqual("bgp", mappings[11].target_name)
        self.assertIsNone(mappings[11].target_url)

        self.assertEqual("terminattr", mappings[12].source_name)
        self.assertIsNone(mappings[12].source_url)
        self.assertEqual("TerminAttr Version", mappings[12].target_name)
        self.assertIsNone(mappings[12].target_url)

        self.assertEqual("ztp", mappings[13].source_name)
        self.assertIsNone(mappings[13].source_url)
        self.assertEqual("ztp", mappings[13].target_name)
        self.assertIsNone(mappings[13].target_url)

        self.assertEqual("eos", mappings[14].source_name)
        self.assertIsNone(mappings[14].source_url)
        self.assertEqual("EOS Version", mappings[14].target_name)
        self.assertIsNone(mappings[14].target_url)

        self.assertEqual("topology_type", mappings[15].source_name)
        self.assertIsNone(mappings[15].source_url)
        self.assertEqual("Topology Type", mappings[15].target_name)
        self.assertIsNone(mappings[15].target_url)

    @override_settings(
        PLUGINS_CONFIG={
            "nautobot_ssot": {
                "aristacv_cvp_host": "https://localhost",
                "aristacv_cvp_user": "admin",
                "aristacv_verify": True,
                "aristacv_delete_devices_on_sync": True,
                "aristacv_delete_ipaddresses_on_sync": True,
                "aristacv_delete_namespaces_on_sync": True,
                "aristacv_delete_prefixes_on_sync": True,
                "aristacv_from_cloudvision_default_site": "HQ",
                "aristacv_from_cloudvision_default_device_role": "Router",
                "aristacv_from_cloudvision_default_device_role_color": "ff0000",
                "aristacv_apply_import_tag": True,
                "aristacv_import_active": True,
            },
        },
    )
    def test_config_information_on_prem(self):
        """Verify the config_information() API for on-prem."""
        config_information = jobs.CloudVisionDataSource.config_information()

        self.assertEqual(config_information["Server Type"], "On prem")
        self.assertEqual(config_information["CloudVision URL"], "https://localhost:443")
        self.assertEqual(config_information["Verify SSL"], "True")
        self.assertEqual(config_information["User Name"], "admin")
        self.assertEqual(config_information["Delete Devices On Sync"], True)
        self.assertEqual(config_information["Delete IP Addresses On Sync"], True)
        self.assertEqual(config_information["Delete Namespaces On Sync"], True)
        self.assertEqual(config_information["Delete Prefixes On Sync"], True)
        self.assertEqual(config_information["New Device Default Site"], "HQ")
        self.assertEqual(config_information["New Device Default Role"], "Router")
        self.assertEqual(config_information["New Device Default Role Color"], "ff0000")
        self.assertEqual(config_information["Apply Import Tag"], "True")
        self.assertEqual(config_information["Import Active"], "True")
        self.assertEqual(config_information["Arista Platform"], "arista.eos.eos")

    @override_settings(
        PLUGINS_CONFIG={
            "nautobot_ssot": {
                "aristacv_cvaas_url": "https://www.arista.io",
                "aristacv_cvp_user": "admin",
                "aristacv_platform_name": "Arista EOS",
            },
        },
    )
    def test_config_information_platform_name_override(self):
        config_information = jobs.CloudVisionDataSource.config_information()
        self.assertEqual(config_information["Arista Platform"], "Arista EOS")

    @override_settings(
        PLUGINS_CONFIG={
            "nautobot_ssot": {
                "aristacv_cvaas_url": "https://www.arista.io",
                "aristacv_cvp_user": "admin",
            },
        },
    )
    def test_config_information_cvaas(self):
        """Verify the config_information() API for CVaaS."""
        config_information = jobs.CloudVisionDataSource.config_information()

        self.assertEqual(config_information["Server Type"], "CVaaS")
        self.assertEqual(config_information["CloudVision URL"], "https://www.arista.io:443")
        self.assertEqual(config_information["User Name"], "admin")


class CloudVisionDataTargetJobTest(TestCase):
    """Test the CloudVision DataTarget Job."""

    def test_metadata(self):
        """Verify correctness of the Job Meta attributes."""
        self.assertEqual("Nautobot ⟹ CloudVision", jobs.CloudVisionDataTarget.name)
        self.assertEqual("Nautobot ⟹ CloudVision", jobs.CloudVisionDataTarget.Meta.name)
        self.assertEqual("Nautobot", jobs.CloudVisionDataTarget.data_source)
        self.assertEqual("Sync tag data from Nautobot to CloudVision", jobs.CloudVisionDataTarget.description)

    def test_data_mapping(self):  # pylint: disable=too-many-statements
        """Verify correctness of the data_mappings() API."""
        mappings = jobs.CloudVisionDataTarget.data_mappings()

        self.assertEqual("Tags", mappings[0].source_name)
        self.assertEqual(reverse("extras:tag_list"), mappings[0].source_url)
        self.assertEqual("Device Tags", mappings[0].target_name)
        self.assertIsNone(mappings[0].target_url)


class CloudVisionAdapterLoadingTest(TestCase):
    """Test the debug logging emitted while loading the CloudVision adapters."""

    databases = ("default", "job_logs")

    IP_WARNING = "IP Addresses not present in CloudVision but present in Nautobot%s will be deleted from Nautobot."

    @override_settings(
        PLUGINS_CONFIG={
            "nautobot_ssot": {
                "aristacv_cvaas_url": "https://www.arista.io",
                "aristacv_cvp_user": "admin",
                "aristacv_from_cloudvision_default_site": "HQ",
                "aristacv_from_cloudvision_default_device_role": "Router",
                "aristacv_delete_ipaddresses_on_sync": True,
            },
        },
    )
    @patch("nautobot_ssot.integrations.aristacv.jobs.CloudvisionAdapter")
    @patch("nautobot_ssot.integrations.aristacv.jobs.CloudvisionApi")
    def test_load_source_adapter_logs_ipaddress_deletion_warning(self, _mock_api, _mock_adapter):
        """DataSource.load_source_adapter() warns about IP address deletion when debug is enabled."""
        job = jobs.CloudVisionDataSource()
        job.job_result = JobResult.objects.create(name="fake job", task_name="fake job", worker="default")
        job.debug = True
        job.logger.warning = Mock()
        job.load_source_adapter()
        job.logger.warning.assert_any_call(self.IP_WARNING, "")

    @override_settings(
        PLUGINS_CONFIG={
            "nautobot_ssot": {
                "aristacv_cvaas_url": "https://www.arista.io",
                "aristacv_cvp_user": "admin",
                "aristacv_delete_ipaddresses_on_sync": True,
            },
        },
    )
    @patch("nautobot_ssot.integrations.aristacv.jobs.CloudvisionAdapter")
    @patch("nautobot_ssot.integrations.aristacv.jobs.CloudvisionApi")
    def test_load_target_adapter_logs_ipaddress_deletion_warning(self, _mock_api, _mock_adapter):
        """DataTarget.load_target_adapter() warns about IP address deletion when debug is enabled."""
        job = jobs.CloudVisionDataTarget()
        job.job_result = JobResult.objects.create(name="fake job", task_name="fake job", worker="default")
        job.debug = True
        job.logger.warning = Mock()
        job.load_target_adapter()
        job.logger.warning.assert_any_call(self.IP_WARNING, "")


@override_settings(
    PLUGINS_CONFIG={
        "nautobot_ssot": {
            "aristacv_cvaas_url": "https://www.arista.io",
            "aristacv_cvp_user": "admin",
            "aristacv_from_cloudvision_default_site": "HQ",
            "aristacv_from_cloudvision_default_device_role": "Router",
        },
    },
)
class CloudVisionJobDeviceFilterTest(TestCase):
    """Test that both Jobs build the device filter and pass it to both adapters."""

    databases = ("default", "job_logs")

    def _make_job(self, job_class):
        """Return a Job instance with a JobResult and a mocked info logger."""
        job = job_class()
        job.job_result = JobResult.objects.create(name="fake job", task_name="fake job", worker="default")
        job.debug = False
        job.logger.info = Mock()
        return job

    def test_device_filter_is_empty_by_default(self):
        for job_class in (jobs.CloudVisionDataSource, jobs.CloudVisionDataTarget):
            with self.subTest(job_class=job_class.__name__):
                self.assertFalse(job_class().device_filter)

    @patch("nautobot_ssot.integrations.aristacv.jobs.DataTarget.run")
    @patch("nautobot_ssot.integrations.aristacv.jobs.DataSource.run")
    def test_run_builds_device_filter_from_patterns(self, mock_source_run, mock_target_run):
        for job_class, mock_run in (
            (jobs.CloudVisionDataSource, mock_source_run),
            (jobs.CloudVisionDataTarget, mock_target_run),
        ):
            with self.subTest(job_class=job_class.__name__):
                job = self._make_job(job_class)
                job.run(device_include_pattern="^leaf", device_exclude_pattern="-test$", dryrun=True, debug=False)
                self.assertTrue(mock_run.called)
                self.assertTrue(job.device_filter.matches("leaf1"))
                self.assertFalse(job.device_filter.matches("leaf1-test"))
                self.assertFalse(job.device_filter.matches("spine1"))
                job.logger.info.assert_called_once_with(
                    "Only syncing devices that pass the hostname filter: %s", job.device_filter
                )

    @patch("nautobot_ssot.integrations.aristacv.jobs.DataSource.run")
    def test_run_without_patterns_does_not_filter(self, mock_run):
        job = self._make_job(jobs.CloudVisionDataSource)
        job.run(dryrun=True, debug=False)
        self.assertTrue(mock_run.called)
        self.assertFalse(job.device_filter)
        job.logger.info.assert_not_called()

    @patch("nautobot_ssot.integrations.aristacv.jobs.DataTarget.run")
    @patch("nautobot_ssot.integrations.aristacv.jobs.DataSource.run")
    def test_run_rejects_invalid_pattern(self, mock_source_run, mock_target_run):
        for job_class, mock_run in (
            (jobs.CloudVisionDataSource, mock_source_run),
            (jobs.CloudVisionDataTarget, mock_target_run),
        ):
            with self.subTest(job_class=job_class.__name__):
                job = self._make_job(job_class)
                job.logger.error = Mock()
                with self.assertRaisesRegex(ValueError, "Invalid exclude pattern"):
                    job.run(device_exclude_pattern="leaf(")
                mock_run.assert_not_called()
                job.logger.error.assert_called_once()
                self.assertIn("Invalid exclude pattern 'leaf('", job.logger.error.call_args.args[0])

    @patch("nautobot_ssot.integrations.aristacv.jobs.NautobotAdapter")
    @patch("nautobot_ssot.integrations.aristacv.jobs.CloudvisionAdapter")
    @patch("nautobot_ssot.integrations.aristacv.jobs.CloudvisionApi")
    def test_adapters_receive_device_filter(self, _mock_api, mock_cv_adapter, mock_nb_adapter):
        for job_class in (jobs.CloudVisionDataSource, jobs.CloudVisionDataTarget):
            with self.subTest(job_class=job_class.__name__):
                job = self._make_job(job_class)
                job.device_filter = NameFilter(include="^leaf")
                job.load_source_adapter()
                job.load_target_adapter()
                self.assertIs(mock_cv_adapter.call_args.kwargs["device_filter"], job.device_filter)
                self.assertIs(mock_nb_adapter.call_args.kwargs["device_filter"], job.device_filter)
