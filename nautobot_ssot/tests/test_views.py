"""View test cases for nautobot_ssot."""

import re
from datetime import datetime
from unittest import skip
from unittest.mock import MagicMock, patch

from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.http import Http404
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from nautobot.apps.testing import TestCase, ViewTestCases
from nautobot.apps.ui import ObjectTextPanel, SectionChoices
from nautobot.core.testing.utils import disable_warnings
from nautobot.extras.choices import JobResultStatusChoices
from nautobot.extras.models import Job, JobResult
from nautobot.users.models import ObjectPermission

from nautobot_ssot.choices import SyncLogEntryActionChoices, SyncLogEntryStatusChoices
from nautobot_ssot.jobs.examples import ExampleDataSource
from nautobot_ssot.models import Sync, SyncLogEntry
from nautobot_ssot.tests.utils.job_helpers import create_example_sync, get_test_job_model
from nautobot_ssot.views import (
    DataSourceTargetView,
    DiffPanel,
    StatisticsObjectPanel,
    SyncLogEntryUIViewSet,
    job_skips_diff,
)


class SyncViewsTestCase(  # pylint: disable=too-many-ancestors
    ViewTestCases.ListObjectsViewTestCase,
    ViewTestCases.GetObjectViewTestCase,
    ViewTestCases.DeleteObjectViewTestCase,
    ViewTestCases.BulkDeleteObjectsViewTestCase,
):
    """Test various views associated with the Sync model."""

    model = Sync

    @classmethod
    def setUpTestData(cls):
        """One-time setup of test data for this class."""
        source_job_model = get_test_job_model(ExampleDataSource)
        for i in range(0, 3):
            job_result = JobResult.objects.create(
                name="ExampleDataSource",
                job_model=source_job_model,
                task_name="nautobot_ssot.jobs.examples.ExampleDataSource",
                worker="default",
            )
            cls.sync = Sync.objects.create(
                source="Example Data Source",
                target="Nautobot",
                start_time=datetime.now(),
                dry_run=bool(i % 2),
                diff={},
                job_result=job_result,
            )

    def test_dashboard_without_permission(self):
        """Test that the dashboard view enforces permissions correctly."""
        with disable_warnings("django.request"):
            self.assertHttpStatus(self.client.get(reverse("plugins:nautobot_ssot:dashboard")), 403)

    def test_dashboard_with_permission(self):
        """Test the dashboard view."""
        obj_perm = ObjectPermission(name="Test permission", actions=["view"])
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))

        self.assertHttpStatus(self.client.get(reverse("plugins:nautobot_ssot:dashboard")), 200)

    def test_data_source_target_view_without_permission(self):
        """Test that the DataSourceTargetView enforces permissions correctly."""
        with disable_warnings("django.request"):
            self.assertHttpStatus(
                self.client.get(
                    reverse(
                        "plugins:nautobot_ssot:data_source",
                        kwargs={"class_path": "plugins/nautobot_ssot.jobs.examples/ExampleDataSource"},
                    )
                ),
                403,
            )

        # Just access to Sync isn't sufficient - also need view_job permissions
        obj_perm = ObjectPermission(name="Test permission", actions=["view"])
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))

        with disable_warnings("django.request"):
            self.assertHttpStatus(
                self.client.get(
                    reverse(
                        "plugins:nautobot_ssot:data_source",
                        kwargs={"class_path": "nautobot_ssot.jobs.examples.ExampleDataSource"},
                    )
                ),
                403,
            )

    def test_data_source_target_view_with_permission(self):
        """Test the DataSourceTargetView."""
        obj_perm = ObjectPermission(name="Test permission", actions=["view"])
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))
        obj_perm.object_types.add(ContentType.objects.get_for_model(Job))
        self.assertHttpStatus(
            self.client.get(
                reverse(
                    "plugins:nautobot_ssot:data_source",
                    kwargs={"class_path": "nautobot_ssot.jobs.examples.ExampleDataSource"},
                )
            ),
            200,
        )

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_sync_diff_tab(self):
        self.add_permissions("nautobot_ssot.view_sync")

        url = reverse("plugins:nautobot_ssot:sync_diff", kwargs={"pk": self.sync.pk})
        response = self.client.get(url)
        self.assertHttpStatus(response, 200)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_sync_diff_tab_collapsible_tree(self):
        self.add_permissions("nautobot_ssot.view_sync")
        self.sync.diff = {"region": {"ams": {"+": {"name": "Amsterdam"}}}}
        self.sync.save()

        url = reverse("plugins:nautobot_ssot:sync_diff", kwargs={"pk": self.sync.pk})
        content = self.client.get(url).content.decode()
        self.assertIn("<details open><summary>region</summary>", content)
        self.assertIn('data-diff-toggle="expand"', content)
        self.assertIn('data-diff-toggle="collapse"', content)
        # The click handler for the buttons is in the sync detail template.
        self.assertIn('closest("[data-diff-toggle]")', content)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_sync_diff_tab_collapse_targets_panel_body(self):
        self.add_permissions("nautobot_ssot.view_sync")

        url = reverse("plugins:nautobot_ssot:sync_diff", kwargs={"pk": self.sync.pk})
        content = self.client.get(url).content.decode()
        targets = re.findall(r'data-bs-toggle="collapse" panel-id="([^"]+)"', content)
        self.assertTrue(targets)
        for target in targets:
            with self.subTest(target=target):
                self.assertEqual(len(re.findall(rf'\sid="{re.escape(target)}"', content)), 1)
                self.assertIn(f'<div class="collapse show" id="{target}">', content)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_sync_diff_tab_job_does_not_save_diff(self):
        """The diff tab explains that the diff is not stored when the job sets save_diff to False."""
        self.add_permissions("nautobot_ssot.view_sync")

        url = reverse("plugins:nautobot_ssot:sync_diff", kwargs={"pk": self.sync.pk})
        with patch.object(ExampleDataSource, "save_diff", False):
            response = self.client.get(url)
        self.assertHttpStatus(response, 200)
        self.assertIn(DiffPanel.NOT_SAVED_MESSAGE, response.content.decode())

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_sync_diff_tab_dry_run_without_changes(self):
        """A dry run with no changes shows the usual empty state even when the job sets save_diff to False."""
        self.add_permissions("nautobot_ssot.view_sync")
        dry_run_sync = Sync.objects.filter(dry_run=True).first()

        url = reverse("plugins:nautobot_ssot:sync_diff", kwargs={"pk": dry_run_sync.pk})
        with patch.object(ExampleDataSource, "save_diff", False):
            content = self.client.get(url).content.decode()
        self.assertNotIn(DiffPanel.NOT_SAVED_MESSAGE, content)
        self.assertIn("No diff data available.", content)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_sync_diff_tab_job_saves_diff(self):
        """The diff tab shows the usual empty state when the job saves its diff."""
        self.add_permissions("nautobot_ssot.view_sync")

        url = reverse("plugins:nautobot_ssot:sync_diff", kwargs={"pk": self.sync.pk})
        content = self.client.get(url).content.decode()
        self.assertNotIn(DiffPanel.NOT_SAVED_MESSAGE, content)
        self.assertIn("No diff data available.", content)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_sync_logentries_tab(self):
        self.add_permissions("nautobot_ssot.view_synclogentry")

        url = reverse("plugins:nautobot_ssot:sync_logentries", kwargs={"pk": self.sync.pk})
        response = self.client.get(url)
        self.assertHttpStatus(response, 200)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
    def test_sync_jobresult_tab(self):
        self.add_permissions("extras.view_jobresult")

        url = reverse("plugins:nautobot_ssot:sync_jobresult", kwargs={"pk": self.sync.pk})
        response = self.client.get(url)
        self.assertHttpStatus(response, 200)

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_sync_logentries_tab_shows_only_permitted_log_entries(self):
        sync = create_example_sync()
        permitted, hidden = (
            SyncLogEntry.objects.create(
                sync=sync,
                action=SyncLogEntryActionChoices.ACTION_NO_CHANGE,
                status=SyncLogEntryStatusChoices.STATUS_SUCCESS,
                message=message,
            )
            for message in ("Permitted log message", "Hidden log message")
        )
        self.add_permissions("nautobot_ssot.view_sync")
        self.add_permissions("nautobot_ssot.view_synclogentry", constraints={"id": str(permitted.id)})

        response = self.client.get(reverse("plugins:nautobot_ssot:sync_logentries", kwargs={"pk": sync.pk}))
        self.assertHttpStatus(response, 200)
        self.assertIn(permitted.message, response.content.decode())
        self.assertNotIn(hidden.message, response.content.decode())

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_sync_jobresult_tab_requires_jobresult_permission(self):
        job_result = JobResult.objects.create(
            name="ExampleDataSource",
            task_name="example",
            worker="default",
            status=JobResultStatusChoices.STATUS_SUCCESS,
            date_done=datetime.now(),
            result="Job result marker",
        )
        sync = create_example_sync(job_result=job_result)
        self.add_permissions("nautobot_ssot.view_sync")
        url = reverse("plugins:nautobot_ssot:sync_jobresult", kwargs={"pk": sync.pk})

        response = self.client.get(url)
        self.assertHttpStatus(response, 200)
        self.assertNotIn("Job result marker", response.content.decode())

        self.add_permissions("extras.view_jobresult")
        response = self.client.get(url)
        self.assertHttpStatus(response, 200)
        self.assertIn("Job result marker", response.content.decode())

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_data_source_target_view_lists_only_permitted_syncs(self):
        permitted, hidden = (
            create_example_sync(source=ExampleDataSource.data_source, target=ExampleDataSource.data_target)
            for _ in range(2)
        )
        self.add_permissions("extras.view_job")
        self.add_permissions("nautobot_ssot.view_sync", constraints={"id": str(permitted.id)})

        response = self.client.get(
            reverse(
                "plugins:nautobot_ssot:data_source",
                kwargs={"class_path": "nautobot_ssot.jobs.examples.ExampleDataSource"},
            )
        )
        self.assertHttpStatus(response, 200)
        self.assertIn(str(permitted.pk), response.content.decode())
        self.assertNotIn(str(hidden.pk), response.content.decode())

    def test_config_view_without_permission(self):
        """The SSOT config view enforces permissions."""
        with disable_warnings("django.request"):
            self.assertHttpStatus(self.client.get(reverse("plugins:nautobot_ssot:config")), 403)

    def test_config_view_with_permission(self):
        """The SSOT config view renders for a permitted user."""
        self.add_permissions("nautobot_ssot.view_ssotconfig")
        self.assertHttpStatus(self.client.get(reverse("plugins:nautobot_ssot:config")), 200)


class SyncLogEntryViewsTestCase(ViewTestCases.ListObjectsViewTestCase):  # pylint: disable=too-many-ancestors
    """Test views related to the SyncLogEntry model."""

    model = SyncLogEntry

    @classmethod
    def setUpTestData(cls):
        """One-time setup of test data for this class."""
        job_result = JobResult.objects.create(
            name="ExampleDataSource",
            task_name="nautobot_ssot.jobs.examples.ExampleDataSource",
            worker="default",
        )
        sync = Sync.objects.create(
            source="Example Data Source",
            target="Nautobot",
            start_time=datetime.now(),
            dry_run=False,
            diff={"foo": "bar"},
            job_result=job_result,
        )

        for i in range(0, 3):
            SyncLogEntry.objects.create(
                sync=sync,
                action=SyncLogEntryActionChoices.ACTION_NO_CHANGE,
                status=SyncLogEntryStatusChoices.STATUS_SUCCESS,
                diff={"+": {"i": i}},
                synced_object=None,
                object_repr="Placeholder",
                message="Log message",
            )

    # This test is skipped because their is no object detail view for the SyncLogEntry model to get a url for.
    @skip("Not implemented")
    def test_list_objects_with_constrained_permission(self):
        pass

    def test_queryset_optimization(self):
        """Test that the SyncLogEntry queryset uses select_related and only() correctly."""
        # Get the queryset from the viewset
        queryset = SyncLogEntryUIViewSet.queryset

        # Evaluate the queryset to get all log entries
        # This should trigger a single query with select_related
        with CaptureQueriesContext(connection) as ctx:
            log_entries = list(queryset.all())

        # Should have exactly 1 query (the main query with select_related)
        self.assertEqual(len(ctx.captured_queries), 1, "Queryset should use select_related to fetch in one query")

        # Verify we have log entries
        self.assertGreater(len(log_entries), 0)

        # Test that accessing sync-related fields doesn't trigger additional queries
        with CaptureQueriesContext(connection) as ctx:
            for entry in log_entries:
                # Access all the sync fields that are specified in the only() clause
                _ = entry.sync.id
                _ = entry.sync.source
                _ = entry.sync.target
                _ = entry.sync.start_time
                # Also test accessing the sync object itself (for __str__)
                _ = str(entry.sync)

        # Should have 0 additional queries since select_related was used
        self.assertEqual(len(ctx.captured_queries), 0, "Accessing sync fields should not trigger additional queries")

        # Verify that sync.diff was NOT loaded (it's not in the only() clause)
        # Accessing it should trigger an additional query
        with CaptureQueriesContext(connection) as ctx:
            _ = log_entries[0].sync.diff

        # Should have 1 additional query to fetch the deferred diff field
        self.assertEqual(
            len(ctx.captured_queries),
            1,
            "Accessing sync.diff should trigger an additional query since it wasn't loaded in the original queryset",
        )


class SSoTViewHelpersTestCase(TestCase):
    """Unit tests for view panels and helper methods."""

    def setUp(self):
        """Create a Sync with a diff for panel rendering."""
        self.sync = create_example_sync(diff={"region": {"ams": {"+": {"name": "Amsterdam"}}}})

    def test_diff_panel_get_value_without_request(self):
        """DiffPanel falls back to the non-paginated renderer when no request is in context."""
        panel = DiffPanel(
            weight=300,
            section=SectionChoices.FULL_WIDTH,
            label="Diff",
            object_field="diff",
            render_as=ObjectTextPanel.RenderOptions.PLAINTEXT,
        )
        result = panel.get_value({"object": self.sync})
        self.assertIn("region", str(result))

    def test_diff_panel_get_value_job_does_not_save_diff(self):
        """DiffPanel shows a note instead of an empty diff when the job does not save it."""
        self.sync.diff = {}
        panel = DiffPanel(weight=300, section=SectionChoices.FULL_WIDTH, label="Diff", object_field="diff")
        with patch("nautobot_ssot.views.job_skips_diff", return_value=True):
            result = panel.get_value({"object": self.sync})
        self.assertIn(DiffPanel.NOT_SAVED_MESSAGE, result)

    def test_job_skips_diff(self):
        """job_skips_diff() is True only when the job class is found and has save_diff set to False."""
        no_job_result = MagicMock(job_result=None, dry_run=False)
        no_job_model = MagicMock(dry_run=False)
        no_job_model.job_result.job_model = None
        no_job_class = MagicMock(dry_run=False)
        no_job_class.job_result.job_model.job_class = None
        saves_diff = MagicMock(dry_run=False)
        saves_diff.job_result.job_model.job_class = type("SavesDiff", (), {"save_diff": True})
        skips_diff = MagicMock(dry_run=False)
        skips_diff.job_result.job_model.job_class = type("SkipsDiff", (), {"save_diff": False})
        dry_run = MagicMock(dry_run=True)
        dry_run.job_result.job_model.job_class = type("SkipsDiff", (), {"save_diff": False})
        cases = [
            ("no job result", no_job_result, False),
            ("no job model", no_job_model, False),
            ("no job class", no_job_class, False),
            ("job saves diff", saves_diff, False),
            ("job skips diff", skips_diff, True),
            ("dry run of a job that skips diff", dry_run, False),
        ]
        for label, sync, expected in cases:
            with self.subTest(label):
                self.assertEqual(job_skips_diff(sync), expected)

    def test_statistics_panel_render_value_fallthrough(self):
        """StatisticsObjectPanel delegates unknown keys to the parent renderer."""
        panel = StatisticsObjectPanel(
            weight=200,
            section=SectionChoices.RIGHT_HALF,
            label="Statistics",
            fields=["num_created"],
        )
        # A key that is not one of the specially handled statistics keys falls through to super().
        result = panel.render_value("some_other_field", 7, {"object": self.sync})
        self.assertIsNotNone(result)

    def test_data_source_target_view_extra_context_raises_404(self):
        """DataSourceTargetView raises Http404 when the job is not a Data Source/Target."""
        view = DataSourceTargetView()
        instance = MagicMock()
        instance.job_class = object  # not a DataSource/DataTarget subclass
        with self.assertRaises(Http404):
            view.get_extra_context(request=MagicMock(), instance=instance)
