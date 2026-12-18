"""Test IPFabric Jobs."""

from copy import deepcopy
from unittest import mock

from django.conf import settings
from django.urls import reverse
from nautobot.apps.testing import TestCase
from nautobot.ipam.models import Namespace
from nautobot.tenancy.models import Tenant

from nautobot_ssot.integrations.ipfabric import jobs, strict_mode, sync_scope
from nautobot_ssot.integrations.ipfabric.strict_mode import StrictObjects
from nautobot_ssot.integrations.ipfabric.sync_scope import REGISTRY, SYNCABLE_OBJECTS
from nautobot_ssot.integrations.ipfabric.utilities import nbutils

CONFIG = settings.PLUGINS_CONFIG.get("nautobot_ssot", {})
BACKUP_CONFIG = deepcopy(CONFIG)


class IPFabricJobTest(TestCase):
    """Test the IPFabric job."""

    def test_metadata(self):
        """Verify correctness of the Job Meta attributes."""
        self.assertEqual("IPFabric ⟹ Nautobot", jobs.IpFabricDataSource.name)
        self.assertEqual("IPFabric ⟹ Nautobot", jobs.IpFabricDataSource.Meta.name)
        self.assertEqual("IP Fabric", jobs.IpFabricDataSource.Meta.data_source)
        self.assertEqual("Sync data from IP Fabric into Nautobot.", jobs.IpFabricDataSource.Meta.description)

    def test_data_mapping(self):
        """Verify correctness of the data_mappings() API."""
        expected = [
            ("Device", "Device", reverse("dcim:device_list")),
            ("Device OS Version", "Software Version", reverse("dcim:softwareversion_list")),
            ("Device Image", "Software Image File", reverse("dcim:softwareimagefile_list")),
            ("Location", "Location", reverse("dcim:location_list")),
            ("Interfaces", "Interfaces", reverse("dcim:interface_list")),
            ("Serial Ports", "Console Server Ports", reverse("dcim:consoleserverport_list")),
            ("Part Numbers", "Inventory Items", reverse("dcim:inventoryitem_list")),
            ("IP Addresses", "IP Addresses", reverse("ipam:ipaddress_list")),
            ("Managed IP Summary", "Prefixes", reverse("ipam:prefix_list")),
            ("VLANs", "VLANs", reverse("ipam:vlan_list")),
            ("Stack Members", "Virtual Chassis", reverse("dcim:virtualchassis_list")),
            ("Connectivity Matrix", "Cables", reverse("dcim:cable_list")),
        ]

        mappings = jobs.IpFabricDataSource.data_mappings()

        self.assertEqual([(m.source_name, m.target_name, m.target_url) for m in mappings], expected)
        self.assertEqual([m.source_url for m in mappings], [None] * len(expected))

    # @override_settings(
    #     PLUGINS_CONFIG={
    #         "nautobot_ssot": {
    #             "IPFABRIC_HOST": "https://ipfabric.networktocode.com",
    #             "IPFABRIC_API_TOKEN": "1234",
    #         }
    #     }
    # )
    # def test_config_information(self):
    #     """Verify the config_information() API."""
    #     CONFIG["ipfabric_host"] = "https://ipfabric.networktocode.com"
    #     config_information = jobs.IpFabricDataSource.config_information()
    #     self.assertContains(
    #         config_information,
    #         {
    #             "IP Fabric host": "https://ipfabric.networktocode.com",
    #         },
    #     )
    #     # CLEANUP
    #     CONFIG["ipfabric_host"] = BACKUP_CONFIG["ipfabric_host"]


class IPFabricJobFormTestCase(TestCase):
    """Test that the job form is built from the object type registry."""

    def test_get_vars_includes_a_field_per_selectable_object_type(self):
        """The checkboxes are generated, so a missing one means the registry never reached the form."""
        with mock.patch.object(jobs.IpFabricDataSource, "_init_ipf_client", return_value=(None, None)):
            got_vars = jobs.IpFabricDataSource._get_vars()  # pylint: disable=protected-access

        for syncable in SYNCABLE_OBJECTS:
            self.assertIn(syncable.field_name, got_vars)

    def test_the_reason_the_form_has_no_client_is_logged(self):
        with (
            mock.patch.object(jobs.IpFabricDataSource, "client", None),
            mock.patch.object(jobs.IpFabricDataSource, "_init_ipf_client", return_value=(None, "major version")),
            self.assertLogs("nautobot.ssot.ipfabric", "ERROR") as logged,
        ):
            jobs.IpFabricDataSource._get_vars()  # pylint: disable=protected-access
        self.assertIn("lists no snapshots: major version", logged.output[0])

    def test_the_form_logs_nothing_when_the_client_builds_and_keeps_it(self):
        client = mock.MagicMock(loaded_snapshots={})
        with (
            mock.patch.object(jobs.IpFabricDataSource, "client", None),
            mock.patch.object(jobs.IpFabricDataSource, "_init_ipf_client", return_value=(client, None)),
            self.assertNoLogs("nautobot.ssot.ipfabric", "ERROR"),
        ):
            jobs.IpFabricDataSource._get_vars()  # pylint: disable=protected-access
            self.assertIs(jobs.IpFabricDataSource.client, client)

    def test_a_kept_client_is_refreshed_rather_than_rebuilt(self):
        client = mock.MagicMock(loaded_snapshots={})
        with (
            mock.patch.object(jobs.IpFabricDataSource, "client", client),
            mock.patch.object(jobs.IpFabricDataSource, "_init_ipf_client") as init,
            self.assertNoLogs("nautobot.ssot.ipfabric", "ERROR"),
        ):
            jobs.IpFabricDataSource._get_vars()  # pylint: disable=protected-access
            self.assertIs(jobs.IpFabricDataSource.client, client)
        client.update.assert_called_once_with()
        init.assert_not_called()

    def test_a_kept_client_that_fails_to_refresh_is_dropped_and_its_reason_logged(self):
        client = mock.MagicMock()
        client.update.side_effect = OSError("connection refused")
        with (
            mock.patch.object(jobs.IpFabricDataSource, "client", client),
            self.assertLogs("nautobot.ssot.ipfabric", "ERROR") as logged,
        ):
            got_vars = jobs.IpFabricDataSource._get_vars()  # pylint: disable=protected-access
            self.assertIsNone(jobs.IpFabricDataSource.client)
        self.assertIn("lists no snapshots: connection refused", logged.output[0])
        self.assertEqual(got_vars["snapshot"].field_attrs["choices"], [])

    def test_bulk_write_mode_is_offered_and_defaults_off(self):
        """Trading validation and change logging for speed has to be a deliberate act."""
        with mock.patch.object(jobs.IpFabricDataSource, "_init_ipf_client", return_value=(None, None)):
            got_vars = jobs.IpFabricDataSource._get_vars()  # pylint: disable=protected-access

        self.assertIn("bulk_write_mode", got_vars)
        self.assertFalse(got_vars["bulk_write_mode"].field_attrs["initial"])
        self.assertIn("bulk_write_mode", jobs.IpFabricDataSource.Meta.field_order)

    def test_bulk_write_mode_says_what_it_gives_up(self):
        """An operator cannot weigh the trade from the label alone."""
        description = jobs.IpFabricDataSource.bulk_write_mode.field_attrs["help_text"]
        for expected in ("change log", "validation"):
            self.assertIn(expected, description)

    def test_get_vars_omits_an_administratively_disabled_object_type(self):
        """A disabled object type must be absent from the form, not merely unticked."""
        with (
            mock.patch.object(jobs.IpFabricDataSource, "_init_ipf_client", return_value=(None, None)),
            mock.patch.dict(sync_scope.CONFIG, {"ipfabric_disabled_sync_objects": ["vlans"]}, clear=False),
        ):
            got_vars = jobs.IpFabricDataSource._get_vars()  # pylint: disable=protected-access

        self.assertNotIn("sync_vlans", got_vars)
        self.assertIn("sync_interfaces", got_vars)

    def test_the_deny_list_explanation_names_the_ipfabric_setting(self):
        """An operator told a type was refused needs the setting that refused it."""
        with mock.patch.dict(sync_scope.CONFIG, {"ipfabric_disabled_sync_objects": ["vlans"]}, clear=False):
            explanations = REGISTRY.scope(("vlans",)).explanations()
        self.assertEqual(
            explanations,
            [
                "Not syncing 'vlans' as it is disabled for this Nautobot instance by the "
                "'ipfabric_disabled_sync_objects' setting."
            ],
        )

    def test_ipfabric_sync_settings_change_a_default(self):
        """`ipfabric_sync_<key>` is the documented way to pre-select an object type the job ships off."""
        self.assertFalse(REGISTRY.scope_from_job_kwargs({}).cables)
        with mock.patch.dict(sync_scope.CONFIG, {"ipfabric_sync_cables": True}, clear=False):
            self.assertTrue(REGISTRY.scope_from_job_kwargs({}).cables)

    def test_field_order_names_every_object_type(self):
        """A generated field missing from `field_order` would be appended out of place."""
        for syncable in SYNCABLE_OBJECTS:
            self.assertIn(syncable.field_name, jobs.IpFabricDataSource.Meta.field_order)

    def test_the_tenant_is_offered_after_sync_tagged_only(self):
        order = jobs.IpFabricDataSource.Meta.field_order
        self.assertEqual(order.index("tenant"), order.index("sync_ipfabric_tagged_only") + 1)

    def test_the_namespace_is_offered_after_the_tenant(self):
        order = jobs.IpFabricDataSource.Meta.field_order
        self.assertEqual(order.index("namespace"), order.index("tenant") + 1)

    def test_the_namespace_is_cleared_when_a_run_ends_even_if_it_fails(self):
        def fail_after_choosing(*_args, **_kwargs):
            nbutils.use_namespace(Namespace.objects.create(name="customer-a"))
            raise RuntimeError("sync failed")

        job = jobs.IpFabricDataSource()
        job.logger = mock.MagicMock()
        with mock.patch("nautobot_ssot.jobs.base.DataSource.run", side_effect=fail_after_choosing):
            with self.assertRaises(RuntimeError):
                job.run(dryrun=True)
        self.assertFalse(nbutils.namespace_chosen())

    def test_run_resolves_the_submitted_selection_into_a_scope(self):
        """`run` is where the form's booleans become the one scope both adapters read."""
        job = jobs.IpFabricDataSource()
        job.logger = mock.MagicMock()

        with mock.patch("nautobot_ssot.jobs.base.DataSource.run"):
            job.run(sync_interfaces=True, sync_cables=True, sync_vlans=False, dryrun=True)

        scope = job.kwargs["scope"]
        self.assertTrue(scope.cables)
        self.assertFalse(scope.vlans)

    def test_bulk_mode_opts_into_suppressing_templated_components(self):
        """Bulk mode's batched insert creates none, so its per-object retry must not either.

        The suppression itself belongs to the base job, which wraps `sync_data` in it; what is
        asserted here is that this job asks for it, and only in the mode that needs it.
        """
        for bulk_write_mode in (True, False):
            with self.subTest(bulk_write_mode=bulk_write_mode):
                job = jobs.IpFabricDataSource()
                job.logger = mock.MagicMock()

                with mock.patch("nautobot_ssot.jobs.base.DataSource.run"):
                    job.run(bulk_write_mode=bulk_write_mode, dryrun=True)

                self.assertEqual(job.skip_auto_component_creation, bulk_write_mode)

    def test_the_component_suppression_is_off_when_the_form_omits_bulk_mode(self):
        """`skip_auto_component_creation` is a base class attribute, so it must not be left unset."""
        job = jobs.IpFabricDataSource()
        job.logger = mock.MagicMock()

        with mock.patch("nautobot_ssot.jobs.base.DataSource.run"):
            job.run(dryrun=True)

        self.assertFalse(job.skip_auto_component_creation)


class IPFabricSyncDataTest(TestCase):
    """Test that `sync_data` threads its job options through to both adapters."""

    def _job(self, scope=None, strict=None, **overrides):
        """Return a job instance with mocked client, sync and logger.

        `scope` names the object types selected on the form and `strict` those the run may not
        create; the default of each is what the form itself would submit with nothing changed.
        """
        job = jobs.IpFabricDataSource()
        job.client = mock.MagicMock()
        job.sync = mock.MagicMock()
        job.logger = mock.MagicMock()
        job.kwargs = {
            "snapshot": "$last",
            "dryrun": True,
            "safe_delete_mode": True,
            "sync_ipfabric_tagged_only": True,
            "bulk_write_mode": False,
            "strict": StrictObjects(strict if strict is not None else strict_mode.default_keys()),
            "location_filter": None,
            "tenant": None,
            "namespace": None,
            "debug": False,
            "scope": REGISTRY.scope(scope) if scope is not None else REGISTRY.scope_from_job_kwargs({}),
            **overrides,
        }
        return job

    def _run(self, job):
        """Run `sync_data` with both adapters mocked out, returning the mocks."""
        with (
            mock.patch("nautobot_ssot.integrations.ipfabric.jobs.IPFabricDiffSync") as mock_source,
            mock.patch("nautobot_ssot.integrations.ipfabric.jobs.NautobotDiffSync") as mock_dest,
        ):
            job.sync_data()
        return mock_source, mock_dest

    def test_sync_data_passes_bulk_write_mode_to_the_nautobot_adapter(self):
        """The Nautobot adapter is the one that writes, so it is the one that has to know."""
        job = self._job(bulk_write_mode=True)
        _source, dest = self._run(job)
        self.assertTrue(dest.call_args.kwargs["bulk_write_mode"])

    def test_sync_data_passes_the_tenant_to_both_adapters(self):
        tenant = Tenant.objects.create(name="customer-a")
        source, dest = self._run(self._job(tenant=tenant.pk))
        self.assertEqual(source.call_args.kwargs["tenant"], tenant)
        self.assertEqual(dest.call_args.kwargs["tenant"], tenant)

    def test_sync_data_sets_the_namespace_for_the_run(self):
        self.addCleanup(nbutils.use_namespace, None)
        namespace = Namespace.objects.create(name="customer-a")
        self._run(self._job(namespace=namespace.pk))
        self.assertEqual(nbutils.get_run_namespace(), namespace)

    def test_the_namespace_is_named_in_the_options_logged(self):
        self.addCleanup(nbutils.use_namespace, None)
        namespace = Namespace.objects.create(name="customer-a")
        job = self._job(namespace=namespace.pk)
        self._run(job)
        options = str(job.logger.info.call_args_list[0])
        self.assertIn("`Namespace`: customer-a", options)

    def test_a_run_with_no_namespace_does_not_inherit_the_last_ones(self):
        self.addCleanup(nbutils.use_namespace, None)
        nbutils.use_namespace(Namespace.objects.create(name="customer-a"))
        self._run(self._job())
        self.assertFalse(nbutils.namespace_chosen())
        self.assertEqual(nbutils.get_run_namespace().name, "Global")

    def test_sync_data_defaults_to_no_tenant(self):
        source, dest = self._run(self._job())
        self.assertIsNone(source.call_args.kwargs["tenant"])
        self.assertIsNone(dest.call_args.kwargs["tenant"])

    def test_sync_data_reuses_the_calculated_diff_when_syncing(self):
        """The sync is given the diff already calculated, rather than calculating it again."""
        _source, dest = self._run(self._job(dryrun=False))
        adapter = dest.return_value
        adapter.sync_from.assert_called_once()
        self.assertIs(adapter.sync_from.call_args.kwargs["diff"], adapter.diff_from.return_value)

    def test_sync_data_does_not_sync_on_a_dry_run(self):
        _source, dest = self._run(self._job())
        dest.return_value.sync_from.assert_not_called()

    def test_sync_data_defaults_bulk_write_mode_off(self):
        job = self._job()
        _source, dest = self._run(job)
        self.assertFalse(dest.call_args.kwargs["bulk_write_mode"])

    def test_sync_data_passes_the_same_strictness_to_both_adapters(self):
        """Both adapters must be given one strictness, or they can disagree about what may be created."""
        job = self._job(strict=("locations", "roles"))

        mock_source, mock_dest = self._run(job)

        strict = mock_source.call_args.kwargs["strict"]
        self.assertIs(strict, mock_dest.call_args.kwargs["strict"])
        self.assertTrue(strict.locations)
        self.assertTrue(strict.roles)
        self.assertFalse(strict.platforms)

    def test_sync_data_defaults_to_strict_ip_addresses_only(self):
        job = self._job()

        mock_source, _mock_dest = self._run(job)

        self.assertEqual(list(mock_source.call_args.kwargs["strict"]), ["ip_addresses"])

    def test_sync_data_passes_the_same_scope_to_both_adapters(self):
        """Both adapters must be given one scope object, or they can disagree about what is in scope."""
        job = self._job(scope=("interfaces", "cables"))

        mock_source, mock_dest = self._run(job)

        scope = mock_source.call_args.kwargs["scope"]
        self.assertIs(scope, mock_dest.call_args.kwargs["scope"])
        self.assertTrue(scope.cables)

    def test_sync_data_defaults_cables_off(self):
        """With the option unset, neither adapter loads Cables."""
        job = self._job()

        mock_source, mock_dest = self._run(job)

        self.assertFalse(mock_source.call_args.kwargs["scope"].cables)
        self.assertFalse(mock_dest.call_args.kwargs["scope"].cables)

    def test_sync_data_logs_the_resolved_scope(self):
        """The operator needs the log to say what was actually in scope, not what was submitted."""
        job = self._job(scope=("cables",))

        self._run(job)

        logged = " ".join(str(call) for call in job.logger.info.call_args_list)
        self.assertIn("cables: False", logged)
        self.assertTrue(
            any("requires 'interfaces'" in str(call) for call in job.logger.warning.call_args_list),
            f"Expected a warning naming the unmet requirement, got: {job.logger.warning.call_args_list}",
        )

    def test_sync_data_errors_without_a_client(self):
        """No client means the job reports and returns rather than proceeding."""
        job = self._job()
        job.client = None

        with mock.patch.object(jobs.IpFabricDataSource, "_init_ipf_client", return_value=(None, None)):
            job.sync_data()

        job.logger.error.assert_called_once()

    def test_the_reason_a_client_could_not_be_built_is_logged(self):
        """A major version mismatch and an unreachable server need different fixes."""
        job = self._job()
        job.client = None
        reason = "OS Major Version `8` does not match SDK Major Version `7`."
        with mock.patch.object(jobs.IpFabricDataSource, "_init_ipf_client", return_value=(None, reason)):
            job.sync_data()
        self.assertIn(reason, str(job.logger.error.call_args))

    def test_a_client_failure_is_returned_as_its_reason(self):
        for error in (
            RuntimeError("OS Major Version `8` does not match SDK Major Version `7`."),
            ConnectionError("refused"),
        ):
            with self.subTest(error=type(error).__name__):
                with mock.patch.object(jobs, "IPFClient", side_effect=error):
                    self.assertEqual(jobs.IpFabricDataSource._init_ipf_client(), (None, str(error)))  # pylint: disable=protected-access

    def test_a_client_that_builds_is_returned_with_no_reason(self):
        with mock.patch.object(jobs, "IPFClient") as client_class:
            self.assertEqual(
                jobs.IpFabricDataSource._init_ipf_client(),  # pylint: disable=protected-access
                (client_class.return_value, None),
            )
