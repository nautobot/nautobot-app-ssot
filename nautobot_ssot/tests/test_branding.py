"""Tests for honoring the custom branding of the Nautobot this App runs in."""

from unittest import mock

from django.conf import settings
from django.test import override_settings
from django.utils.timezone import now
from nautobot.apps.testing import TestCase
from nautobot.extras.models import JobResult

from nautobot_ssot.integrations.librenms.jobs import LibrenmsPlatformConsolidation
from nautobot_ssot.jobs.base import DataSource, DataTarget
from nautobot_ssot.jobs.examples import ExampleDataSource, ExampleDataTarget
from nautobot_ssot.models import Sync
from nautobot_ssot.tests.utils.job_helpers import get_test_job_model
from nautobot_ssot.utils.branding import is_nautobot, nautobot_logo, nautobot_name

# The stock logo's file type depends on the Nautobot release, `.png` before 3.3 and `.svg` from 3.3 on.
STOCK_LOGO = "img/nautobot_logo."

BRANDED = override_settings(BRANDING_TITLE="Acme NSoT", BRANDING_FILEPATHS={"logo": "branding/acme_logo.png"})


class TestWithoutBranding(TestCase):
    """A Nautobot with no custom branding."""

    def test_nautobot_keeps_its_name_and_logo(self):
        self.assertEqual(nautobot_name(), "Nautobot")
        self.assertIn(STOCK_LOGO, nautobot_logo())

    def test_jobs_name_nautobot(self):
        for name, icon in (
            (DataSource.data_target, DataSource.data_target_icon),
            (DataTarget.data_source, DataTarget.data_source_icon),
        ):
            with self.subTest(name=name):
                self.assertEqual(name, "Nautobot")
                self.assertIn(STOCK_LOGO, icon)


@BRANDED
class TestWithBranding(TestCase):
    """A Nautobot that `BRANDING_TITLE` and `BRANDING_FILEPATHS` rename and give a logo of its own."""

    def test_the_branded_name_and_logo_are_used(self):
        self.assertEqual(nautobot_name(), "Acme NSoT")
        self.assertTrue(nautobot_logo().startswith(f"{settings.MEDIA_URL}branding/acme_logo.png"))

    def test_jobs_name_the_branded_nautobot(self):
        for job_class, name, icon in (
            (ExampleDataSource, "data_target", "data_target_icon"),
            (ExampleDataTarget, "data_source", "data_source_icon"),
        ):
            with self.subTest(job=job_class.__name__):
                self.assertEqual(getattr(job_class, name), "Acme NSoT")
                self.assertIn("branding/acme_logo.png", getattr(job_class, icon))

    def test_the_other_system_keeps_its_own_name(self):
        self.assertEqual(ExampleDataSource.data_source, "Nautobot (remote)")
        self.assertEqual(ExampleDataTarget.data_target, "Nautobot (remote)")

    def test_both_names_count_as_this_nautobot(self):
        self.assertTrue(is_nautobot("Acme NSoT"))
        # Syncs recorded before the branding was set.
        self.assertTrue(is_nautobot("Nautobot"))
        self.assertFalse(is_nautobot("Nautobot (remote)"))
        self.assertFalse(is_nautobot("IPFabric"))

    def test_sync_links_only_to_the_other_system(self):
        for job_class, source, target in (
            (ExampleDataSource, "Remote", "Acme NSoT"),
            (ExampleDataTarget, "Acme NSoT", "Remote"),
            # Recorded before the branding was set.
            (ExampleDataTarget, "Nautobot", "Remote"),
        ):
            with self.subTest(source=source, target=target):
                sync = Sync(
                    source=source,
                    target=target,
                    dry_run=False,
                    diff={},
                    job_result=JobResult(
                        name=job_class.__name__,
                        job_model=get_test_job_model(job_class),
                        task_name=f"nautobot_ssot.jobs.examples.{job_class.__name__}",
                        worker="default",
                    ),
                )
                if source == "Remote":
                    self.assertIsNotNone(sync.get_source_url())
                    self.assertIsNone(sync.get_target_url())
                else:
                    self.assertIsNone(sync.get_source_url())
                    self.assertIsNotNone(sync.get_target_url())

    def test_librenms_platform_consolidation_records_the_branded_nautobot(self):
        consolidator = mock.MagicMock()
        consolidator.as_diff.return_value = {}
        consolidator.diff_summary.return_value = {}
        job = LibrenmsPlatformConsolidation()
        job.logger = mock.MagicMock()
        with mock.patch.object(LibrenmsPlatformConsolidation, "job_result", None):
            sync = job._record_sync(consolidator, dry_run=True, started=now())  # pylint: disable=protected-access
        self.assertEqual((sync.source, sync.target), ("Acme NSoT", "Acme NSoT"))
