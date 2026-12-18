"""Unit tests for helpers and base-class stubs in nautobot_ssot.jobs.base."""

import json
import logging
import threading
from decimal import Decimal
from unittest.mock import MagicMock, patch

import structlog
from nautobot.apps.testing import TestCase
from nautobot.extras.models import JobResult

from nautobot_ssot.jobs.base import (
    ThreadedAdapterLoader,
    ThreadLogHandler,
    _maybe_suppress_auto_component_creation,
)
from nautobot_ssot.tests.jobs import DataSyncBaseJob


def _make_record(name, level, msg="message"):
    """Build a bare LogRecord for ThreadLogHandler tests."""
    return logging.LogRecord(name=name, level=level, pathname="p", lineno=1, msg=msg, args=None, exc_info=None)


class TestMaybeSuppressAutoComponentCreation(TestCase):
    """Tests for the `_maybe_suppress_auto_component_creation` decorator."""

    def test_suppress_enabled_via_instance_attribute(self):
        """With the opt-in set, the wrapped method runs inside the suppression context and logs once."""

        @_maybe_suppress_auto_component_creation
        def fake_sync(_self, value):
            """Return double the value; stands in for a real sync_data method."""
            return value * 2

        fake_self = MagicMock()
        fake_self.skip_auto_component_creation = True
        result = fake_sync(fake_self, 21)
        self.assertEqual(result, 42)
        fake_self.logger.info.assert_called_once()

    def test_suppress_disabled_runs_unchanged(self):
        """Without the opt-in, the wrapped method runs unchanged and does not log."""

        @_maybe_suppress_auto_component_creation
        def fake_sync(_self, value):
            """Return the value unchanged; stands in for a real sync_data method."""
            return value

        fake_self = MagicMock()
        fake_self.skip_auto_component_creation = False
        result = fake_sync(fake_self, "ok")
        self.assertEqual(result, "ok")
        fake_self.logger.info.assert_not_called()


class TestThreadLogHandler(TestCase):
    """Tests for the ThreadLogHandler used during parallel adapter loading."""

    def test_emit_ignores_records_from_other_threads(self):
        """A record emitted from a different thread than the handler's owner is dropped."""
        handler = ThreadLogHandler("job.logger", thread_id=-1)
        handler.emit(_make_record("nautobot_ssot.adapter", logging.INFO))
        self.assertEqual(handler.records, [])

    def test_emit_skips_debug_from_excluded_loggers(self):
        """DEBUG records from noisy excluded loggers are dropped."""
        handler = ThreadLogHandler("job.logger", thread_id=threading.get_ident())
        handler.emit(_make_record("urllib3.connectionpool", logging.DEBUG))
        self.assertEqual(handler.records, [])

    def test_emit_captures_relevant_record(self):
        """A record from the owning thread on the job logger is captured."""
        handler = ThreadLogHandler("job.logger", thread_id=threading.get_ident())
        handler.emit(_make_record("job.logger", logging.INFO))
        self.assertEqual(len(handler.records), 1)


class TestDataSyncBaseJobStubs(TestCase):
    """Tests for the overridable stub methods on DataSyncBaseJob."""

    def setUp(self):
        """Instantiate a base sync job."""
        self.job = DataSyncBaseJob()

    def test_load_source_adapter_not_implemented(self):
        """The base load_source_adapter must be overridden by subclasses."""
        with self.assertRaises(NotImplementedError):
            self.job.load_source_adapter()

    def test_load_target_adapter_not_implemented(self):
        """The base load_target_adapter must be overridden by subclasses."""
        with self.assertRaises(NotImplementedError):
            self.job.load_target_adapter()

    def test_execute_sync_calls_sync_to(self):
        """execute_sync delegates to the source adapter's sync_to when both adapters are set."""
        self.job.source_adapter = MagicMock()
        self.job.target_adapter = MagicMock()
        self.job.execute_sync()
        self.job.source_adapter.sync_to.assert_called_once()

    def test_execute_sync_reuses_calculated_diff(self):
        """execute_sync passes the diff computed by calculate_diff to sync_to instead of recomputing it."""
        self.job.source_adapter = MagicMock()
        self.job.target_adapter = MagicMock()
        self.job.diff = MagicMock()
        self.job.execute_sync()
        self.job.source_adapter.sync_to.assert_called_once_with(
            self.job.target_adapter, flags=self.job.diffsync_flags, diff=self.job.diff
        )

    def test_calculate_diff_logs_summary_as_json(self):
        """The diff summary is logged as JSON so that log tooling can parse it."""
        summary = {"create": 2, "update": 1, "delete": 0, "no-change": 5, "skip": 0}
        self.job.source_adapter = MagicMock()
        self.job.source_adapter.diff_to.return_value.summary.return_value = summary
        self.job.target_adapter = MagicMock()
        self.job.sync = MagicMock()
        self.job.logger = MagicMock()
        self.job.calculate_diff()
        self.assertEqual(json.loads(self.job.logger.info.call_args.args[0]), summary)

    def test_calculate_diff_logs_values_json_cannot_encode_as_strings(self):
        """A summary value that JSON cannot encode is logged as a string instead of failing the sync."""
        self.job.source_adapter = MagicMock()
        self.job.source_adapter.diff_to.return_value.summary.return_value = {"create": Decimal("2")}
        self.job.target_adapter = MagicMock()
        self.job.sync = MagicMock()
        self.job.logger = MagicMock()
        self.job.calculate_diff()
        self.assertEqual(json.loads(self.job.logger.info.call_args.args[0]), {"create": "2"})
        self.job.source_adapter.diff_to.return_value.summary.assert_called_once_with()

    def test_run_restores_the_structlog_configuration(self):
        """structlog is process-wide, so once `run()` ends DiffSync logs are no longer recorded against that job's Sync."""
        self.job.job_result = JobResult.objects.create(name="structlog", task_name="structlog", worker="default")
        first_processor_during_sync = []
        for sync_fails in (False, True):
            with self.subTest(sync_fails=sync_fails):
                before = structlog.get_config()
                first_processor_during_sync.clear()

                def sync_data(_memory_profiling, sync_fails=sync_fails):
                    first_processor_during_sync.append(structlog.get_config()["processors"][0])
                    if sync_fails:
                        raise RuntimeError("sync failed")

                with patch.object(self.job, "sync_data", side_effect=sync_data):
                    if sync_fails:
                        with self.assertRaises(RuntimeError):
                            self.job.run(dryrun=True, memory_profiling=False)
                    else:
                        self.job.run(dryrun=True, memory_profiling=False)
                # While syncing, DiffSync's log lines go to this job.
                self.assertIs(first_processor_during_sync[0].__self__, self.job)
                self.assertEqual(structlog.get_config(), before)

    def test_lookup_object_returns_none(self):
        """The base lookup_object helper returns None."""
        self.assertIsNone(self.job.lookup_object("device", "dev1"))

    def test_data_mappings_empty(self):
        """The base data_mappings classmethod returns an empty list."""
        self.assertEqual(DataSyncBaseJob.data_mappings(), [])


class TestThreadedAdapterLoader(TestCase):
    """Tests for the ThreadedAdapterLoader dataclass."""

    def test_invalid_adapter_type_raises(self):
        """Constructing the loader with an invalid adapter type raises ValueError."""
        with self.assertRaises(ValueError):
            ThreadedAdapterLoader(adapter="bogus", job=MagicMock(), job_result=MagicMock())
