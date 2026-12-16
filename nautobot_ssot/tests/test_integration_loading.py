"""Tests for the per-module `_add_integrations()` hooks and example-job hiding."""

import importlib
from unittest.mock import MagicMock, patch

from django.conf import settings
from nautobot.apps.testing import TestCase

import nautobot_ssot.api.urls as api_urls
import nautobot_ssot.jobs as ssot_jobs
import nautobot_ssot.urls as ssot_urls
from nautobot_ssot import navigation, template_content
from nautobot_ssot.exceptions import JobException
from nautobot_ssot.integrations.utils import each_enabled_integration_module


class TestJobsAddIntegrations(TestCase):
    """Tests for nautobot_ssot.jobs._add_integrations and example-job hiding."""

    def test_add_integrations_appends_module_jobs(self):
        """Jobs exposed by an enabled integration module are appended to the jobs list."""
        sentinel_job = type("SentinelJob", (), {})
        fake_module = MagicMock()
        fake_module.jobs = [sentinel_job]
        fake_module.__file__ = "fake_integration/jobs.py"

        original_len = len(ssot_jobs.jobs)
        try:
            with patch("nautobot_ssot.jobs.each_enabled_integration_module", return_value=[fake_module]):
                ssot_jobs._add_integrations()  # pylint: disable=protected-access
            self.assertIn(sentinel_job, ssot_jobs.jobs)
            self.assertEqual(len(ssot_jobs.jobs), original_len + 1)
        finally:
            del ssot_jobs.jobs[original_len:]

    def test_add_integrations_duplicate_job_raises(self):
        """A job already present in the jobs list raises JobException."""
        existing_job = ssot_jobs.jobs[0]
        fake_module = MagicMock()
        fake_module.jobs = [existing_job]
        fake_module.__file__ = "fake_integration/jobs.py"

        with patch("nautobot_ssot.jobs.each_enabled_integration_module", return_value=[fake_module]):
            with self.assertRaises(JobException):
                ssot_jobs._add_integrations()  # pylint: disable=protected-access

    def test_jobs_empty_when_example_jobs_hidden(self):
        """When `hide_example_jobs` is truthy, the example jobs are not registered."""
        self.addCleanup(importlib.reload, ssot_jobs)
        # No integration jobs are registered, so the result does not depend on which integrations are enabled.
        with (
            patch.dict(settings.PLUGINS_CONFIG["nautobot_ssot"], {"hide_example_jobs": True}),
            patch("nautobot_ssot.integrations.utils.each_enabled_integration_module", return_value=[]),
        ):
            importlib.reload(ssot_jobs)
            self.assertEqual(ssot_jobs.jobs, [])


class TestModuleAddIntegrations(TestCase):
    """Tests for the navigation/urls/api-urls/template-content `_add_integrations()` hooks."""

    def test_module_add_integrations(self):
        """Each module appends the items/urlpatterns exposed by an enabled integration module."""
        cases = [
            ("navigation", navigation, "items", "nav_items"),
            ("urls", ssot_urls, "urlpatterns", "urlpatterns"),
            ("api.urls", api_urls, "urlpatterns", "urlpatterns"),
            ("template_content", template_content, "template_extensions", "template_extensions"),
        ]
        for label, module, list_attr, fake_attr in cases:
            with self.subTest(module=label):
                fake_module = MagicMock()
                setattr(fake_module, fake_attr, [MagicMock()])
                original_len = len(getattr(module, list_attr))
                try:
                    with patch(f"nautobot_ssot.{label}.each_enabled_integration_module", return_value=[fake_module]):
                        module._add_integrations()  # pylint: disable=protected-access
                    self.assertEqual(len(getattr(module, list_attr)), original_len + 1)
                finally:
                    del getattr(module, list_attr)[original_len:]


class TestEachEnabledIntegrationModule(TestCase):
    """Tests for telling a missing integration module apart from a missing dependency."""

    def _load(self, side_effect):
        with (
            patch("nautobot_ssot.integrations.utils.each_enabled_integration", return_value=["fake"]),
            patch("nautobot_ssot.integrations.utils.import_module", side_effect=side_effect),
            self.assertLogs("nautobot.ssot", level="DEBUG") as logs,
        ):
            modules = list(each_enabled_integration_module("jobs"))
        return modules, logs

    def test_missing_module_is_skipped_quietly(self):
        """An integration without the requested module is skipped with a debug message."""
        error = ModuleNotFoundError("No module named 'nautobot_ssot.integrations.fake.jobs'")
        error.name = "nautobot_ssot.integrations.fake.jobs"
        modules, logs = self._load(error)
        self.assertEqual(modules, [])
        self.assertEqual([record.levelname for record in logs.records], ["DEBUG"])

    def test_missing_dependency_is_reported(self):
        """An integration whose module imports a package that is not installed is skipped with a warning."""
        error = ModuleNotFoundError("No module named 'fakesdk'")
        error.name = "fakesdk"
        modules, logs = self._load(error)
        self.assertEqual(modules, [])
        self.assertEqual([record.levelname for record in logs.records], ["WARNING"])
        self.assertIn("`fakesdk` package is not installed", logs.output[0])

    def test_missing_integration_package_is_skipped_quietly(self):
        """An integration whose package cannot be found is skipped with a debug message."""
        error = ModuleNotFoundError("No module named 'nautobot_ssot.integrations.fake'")
        error.name = "nautobot_ssot.integrations.fake"
        modules, logs = self._load(error)
        self.assertEqual(modules, [])
        self.assertEqual([record.levelname for record in logs.records], ["DEBUG"])

    def test_missing_dependency_without_a_name_is_reported(self):
        """A missing dependency whose name is unknown is reported with the error message."""
        modules, logs = self._load(ModuleNotFoundError("No module named 'fakesdk'"))
        self.assertEqual(modules, [])
        self.assertEqual([record.levelname for record in logs.records], ["WARNING"])
        self.assertIn("module could not be loaded: No module named 'fakesdk'.", logs.output[0])

    def test_module_is_yielded(self):
        """A module that imports is yielded."""
        module = MagicMock()
        with (
            patch("nautobot_ssot.integrations.utils.each_enabled_integration", return_value=["fake"]),
            patch("nautobot_ssot.integrations.utils.import_module", return_value=module),
        ):
            self.assertEqual(list(each_enabled_integration_module("jobs")), [module])
