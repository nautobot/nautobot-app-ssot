"""Tests for the Infoblox SSoT jobs."""

import unittest
from unittest.mock import Mock, patch

from requests.exceptions import ConnectionError as RequestsConnectionError
from requests.exceptions import HTTPError

from nautobot_ssot.integrations.infoblox import jobs


@patch.object(jobs, "_get_infoblox_client_config", Mock(return_value={}))
@patch.object(jobs, "InfobloxApi")
class TestConnectToInfoblox(unittest.TestCase):
    """The job reads the EA definitions once, before either adapter loads."""

    def test_reads_ext_attr_definitions(self, mock_api):
        mock_api.return_value.get_ext_attr_definitions.return_value = [{"name": "Owner", "type": "STRING"}]
        client, ext_attr_defs = jobs._connect_to_infoblox(Mock(debug=False))  # pylint: disable=protected-access
        self.assertIs(client, mock_api.return_value)
        self.assertEqual(ext_attr_defs, {"owner": {"name": "Owner", "type": "STRING", "multi": False}})

    def test_unreadable_definitions_fall_back_to_text(self, mock_api):
        for error in (HTTPError("403 Client Error"), RequestsConnectionError("unreachable"), ValueError("not JSON")):
            with self.subTest(error=type(error).__name__):
                mock_api.return_value.get_ext_attr_definitions.side_effect = error
                job = Mock(debug=False)
                _, ext_attr_defs = jobs._connect_to_infoblox(job)  # pylint: disable=protected-access
                self.assertEqual(ext_attr_defs, {})
                job.logger.warning.assert_called_once()

    def test_shared_custom_field_keys_are_reported(self, mock_api):
        mock_api.return_value.get_ext_attr_definitions.return_value = [
            {"name": "Cost Center", "type": "INTEGER"},
            {"name": "cost-center", "type": "STRING"},
        ]
        job = Mock(debug=False)
        _, ext_attr_defs = jobs._connect_to_infoblox(job)  # pylint: disable=protected-access
        self.assertEqual(ext_attr_defs, {})
        job.logger.warning.assert_called_once()


@patch.object(jobs.nautobot, "NautobotAdapter")
@patch.object(jobs.infoblox, "InfobloxAdapter")
class TestJobsLoadAdapters(unittest.TestCase):
    """Both jobs hand the client and the EA definitions read in `sync_data` to their adapters."""

    def test_adapters_get_the_client_and_definitions(self, mock_infoblox_adapter, mock_nautobot_adapter):
        for job_class in (jobs.InfobloxDataSource, jobs.InfobloxDataTarget):
            with self.subTest(job=job_class.__name__):
                job = job_class()
                job.client, job.ext_attr_defs, job.config, job.sync = "client", {"owner": {}}, "config", "sync"
                job.load_source_adapter()
                job.load_target_adapter()
                infoblox_kwargs = mock_infoblox_adapter.call_args.kwargs
                self.assertEqual((infoblox_kwargs["conn"], infoblox_kwargs["ext_attr_defs"]), ("client", {"owner": {}}))
        self.assertEqual(mock_nautobot_adapter.call_args_list[0].kwargs["ext_attr_defs"], {"owner": {}})


class TestJobsConnectInSyncData(unittest.TestCase):
    """Both jobs connect in `sync_data`, after the Sync record exists and before either adapter loads."""

    @patch("nautobot_ssot.jobs.base.DataSyncBaseJob.sync_data")
    @patch.object(jobs, "_connect_to_infoblox", return_value=("client", {"owner": {}}))
    def test_sync_data_sets_client_and_definitions(self, mock_connect, mock_base_sync_data):
        for job_class in (jobs.InfobloxDataSource, jobs.InfobloxDataTarget):
            with self.subTest(job=job_class.__name__):
                job = job_class()
                job.sync_data(memory_profiling=False)
                self.assertEqual((job.client, job.ext_attr_defs), ("client", {"owner": {}}))
        self.assertEqual(mock_connect.call_count, 2)
        self.assertEqual(mock_base_sync_data.call_count, 2)
