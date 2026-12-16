"""Unit tests for the framework's per object type sync controls."""

from django.test import SimpleTestCase

from nautobot_ssot.utils.sync_scope import SyncableObject, SyncScope, SyncScopeRegistry, validate_registry

SITES = SyncableObject(key="sites", label="Sync Sites", description="Sites.", default=True)
RACKS = SyncableObject(key="racks", label="Sync Racks", description="Racks.", default=True, requires=("sites",))
DEVICES = SyncableObject(
    key="devices", label="Sync Devices", description="Devices.", default=True, requires=("sites", "racks")
)
CABLES = SyncableObject(key="cables", label="Sync Cables", description="Cables.", default=False, requires=("devices",))
TOY_OBJECTS = (SITES, RACKS, DEVICES, CABLES)

SETTINGS = {}
REGISTRY = SyncScopeRegistry(
    TOY_OBJECTS,
    settings=lambda: SETTINGS,
    setting_prefix="toy_sync_",
    disabled_setting="toy_disabled_sync_objects",
)


class TestSyncScopeRegistry(SimpleTestCase):
    """Test the registration and what the registry derives from it."""

    def tearDown(self):
        SETTINGS.clear()

    def test_names_are_derived_from_the_key(self):
        """The form field and the settings key both follow from the key, so they cannot drift apart."""
        self.assertEqual(SITES.field_name, "sync_sites")
        self.assertEqual(REGISTRY.setting_name(SITES), "toy_sync_sites")

    def test_validate_registry_rejects_an_unknown_requirement(self):
        """A requirement naming an unregistered object type would never be satisfied."""
        with self.assertRaises(ValueError) as caught:
            validate_registry([RACKS])
        self.assertIn("'racks' requires unknown object type 'sites'", str(caught.exception))

    def test_validate_registry_rejects_a_duplicate_key(self):
        """Two registrations sharing a key would collapse into one form field."""
        with self.assertRaises(ValueError) as caught:
            validate_registry([SITES, SITES])
        self.assertIn("Duplicate object type 'sites'", str(caught.exception))

    def test_default_selection_is_overridable_by_settings(self):
        """An installation can pre-select an object type the job ships as off."""
        self.assertFalse(REGISTRY.default_selection(CABLES))
        SETTINGS["toy_sync_cables"] = True
        self.assertTrue(REGISTRY.default_selection(CABLES))

    def test_form_field_carries_the_registration(self):
        field_attrs = REGISTRY.form_field(SITES).field_attrs
        self.assertEqual(field_attrs["label"], "Sync Sites")
        self.assertTrue(field_attrs["initial"])
        self.assertEqual(field_attrs["help_text"], "Sites.")

    def test_form_field_names_the_requirements(self):
        """An operator should be able to see from the form why a selection may not take effect."""
        self.assertIn("Skipped unless 'sites' is also selected", REGISTRY.form_field(RACKS).field_attrs["help_text"])
        self.assertIn(
            "Skipped unless 'sites' and 'racks' are also selected",
            REGISTRY.form_field(DEVICES).field_attrs["help_text"],
        )

    def test_disabled_object_types_are_absent_from_the_form(self):
        """A denied object type must not be selectable, rather than merely defaulted off."""
        SETTINGS["toy_disabled_sync_objects"] = ["racks"]
        self.assertNotIn("sync_racks", REGISTRY.form_fields())
        self.assertNotIn(RACKS, REGISTRY.selectable_objects())

    def test_a_single_disabled_object_type_may_be_given_as_a_string(self):
        """A string must deny that object type, not be read one character at a time and deny nothing."""
        SETTINGS["toy_disabled_sync_objects"] = "racks"
        self.assertEqual(REGISTRY.disabled_keys(), ("racks",))

    def test_unknown_disabled_object_types_are_ignored(self):
        """A typo in the deny list must not deny anything."""
        SETTINGS["toy_disabled_sync_objects"] = ["widgets"]
        self.assertEqual(REGISTRY.disabled_keys(), ())
        self.assertEqual(REGISTRY.selectable_objects(), TOY_OBJECTS)

    def test_field_order_names_every_object_type(self):
        """Ordering must not shift with settings, so it names denied object types as well."""
        SETTINGS["toy_disabled_sync_objects"] = ["racks"]
        self.assertEqual(REGISTRY.field_order(), ("sync_sites", "sync_racks", "sync_devices", "sync_cables"))


class TestSyncScope(SimpleTestCase):
    """Test resolving a selection into the scope a run works from."""

    def tearDown(self):
        SETTINGS.clear()

    def test_selected_object_types_are_in_scope(self):
        scope = REGISTRY.scope(("sites", "racks"))
        self.assertTrue(scope.sites)
        self.assertTrue(scope.is_enabled("racks"))
        self.assertFalse(scope.devices)

    def test_unknown_object_types_are_ignored(self):
        """A stale keyword argument naming a removed object type must not appear in scope."""
        self.assertEqual(list(REGISTRY.scope(("sites", "widgets"))), ["sites"])

    def test_unregistered_attribute_still_raises(self):
        """Attribute access must not answer for object types that were never registered."""
        with self.assertRaises(AttributeError):
            REGISTRY.scope(()).widgets  # pylint: disable=expression-not-assigned,pointless-statement

    def test_attribute_lookup_before_init_raises(self):
        """`copy` and `pickle` look up attributes on an uninitialised instance; that must not recurse."""
        with self.assertRaises(AttributeError):
            SyncScope.__new__(SyncScope).sites  # pylint: disable=expression-not-assigned,pointless-statement

    def test_requirement_not_met_drops_the_selection(self):
        scope = REGISTRY.scope(("racks",))
        self.assertFalse(scope.racks)
        self.assertEqual(scope.explanations(), ["Not syncing 'racks' as it requires 'sites', which is not in scope."])

    def test_requirement_chains_collapse_in_full(self):
        """Dropping Sites has to take Racks with it, Devices with those, and Cables with Devices."""
        scope = REGISTRY.scope(("racks", "devices", "cables"))
        self.assertEqual(list(scope), [])
        self.assertEqual(len(scope.explanations()), 3)

    def test_covers_answers_for_unregistered_types(self):
        """A type with no toggle is always synced; a registered one only when in scope."""
        scope = REGISTRY.scope(("sites",))
        self.assertTrue(scope.covers("statuses"))
        self.assertTrue(scope.covers("sites"))
        self.assertFalse(scope.covers("racks"))

    def test_iteration_follows_registration_order(self):
        self.assertEqual(list(REGISTRY.scope(("racks", "sites"))), ["sites", "racks"])

    def test_describe_reports_every_object_type(self):
        """The job log needs the types that are off as much as the ones that are on."""
        self.assertEqual(
            REGISTRY.scope(("sites",)).describe(), "sites: True, racks: False, devices: False, cables: False"
        )

    def test_repr_names_the_object_types_in_scope(self):
        self.assertEqual(repr(REGISTRY.scope(("sites",))), "SyncScope(sites)")
        self.assertEqual(repr(REGISTRY.scope(())), "SyncScope(nothing)")

    def test_scope_from_job_kwargs_reads_the_submitted_form(self):
        scope = REGISTRY.scope_from_job_kwargs({"sync_sites": True, "sync_racks": False})
        self.assertTrue(scope.sites)
        self.assertFalse(scope.racks)

    def test_scope_from_job_kwargs_falls_back_to_defaults(self):
        """A run created before an object type existed must behave as the form would now."""
        self.assertEqual(list(REGISTRY.scope_from_job_kwargs({})), ["sites", "racks", "devices"])

    def test_scope_from_job_kwargs_respects_configured_defaults(self):
        SETTINGS["toy_sync_cables"] = True
        self.assertTrue(REGISTRY.scope_from_job_kwargs({}).cables)

    def test_scope_from_job_kwargs_treats_none_as_missing(self):
        """An API call that sends `null` for an object type gets the default, not an unticked box."""
        self.assertEqual(
            list(REGISTRY.scope_from_job_kwargs({"sync_sites": None, "sync_racks": None})),
            ["sites", "racks", "devices"],
        )

    def test_disabled_object_types_are_dropped_from_a_submitted_scope(self):
        """A selection made through the API cannot get around the deny list."""
        SETTINGS["toy_disabled_sync_objects"] = ["racks"]
        scope = REGISTRY.scope(("sites", "racks", "devices"))
        self.assertEqual(list(scope), ["sites"])
        self.assertEqual(
            scope.explanations(),
            [
                "Not syncing 'racks' as it is disabled for this Nautobot instance by the "
                "'toy_disabled_sync_objects' setting.",
                "Not syncing 'devices' as it requires 'racks', which is not in scope.",
            ],
        )
