# pylint: disable=too-many-lines
"""Tests for IPFabric diffsync models.

Focused on the model-specific branching logic: early returns, conditional
calls, regression guards for fixed bugs. Nautobot ORM calls and the
`nbutils` helpers are mocked; the heavy lifting is covered by their own
test suites.
"""

import contextlib
from collections import Counter
from types import SimpleNamespace
from typing import List
from unittest import mock
from uuid import UUID, uuid4

from diffsync import Adapter, DiffSyncModel
from django.test import SimpleTestCase

from nautobot_ssot.integrations.ipfabric.bulk_writes import PendingWrites
from nautobot_ssot.integrations.ipfabric.diffsync import diffsync_models
from nautobot_ssot.integrations.ipfabric.diffsync.adapters_shared import DiffSyncModelAdapters
from nautobot_ssot.integrations.ipfabric.diffsync.diffsync_models import (
    WRITE_OPERATIONS,
    Cable,
    Device,
    DiffSyncExtras,
    Interface,
    Location,
    Vlan,
)
from nautobot_ssot.integrations.ipfabric.strict_mode import StrictObjects
from nautobot_ssot.integrations.ipfabric.sync_scope import REGISTRY, SYNCABLE_OBJECTS
from nautobot_ssot.integrations.ipfabric.writers import BatchedWriter, ImmediateWriter

# ============================================================
# Shared helpers
# ============================================================

_UNSET = object()
_NBUTILS = "nautobot_ssot.integrations.ipfabric.diffsync.diffsync_models.tonb_nbutils"
_CABLES = "nautobot_ssot.integrations.ipfabric.diffsync.diffsync_models.tonb_cables"


def _nb_patch(name, **kwargs):
    """Patch a helper attribute on `tonb_nbutils` referenced from the model module."""
    return mock.patch(f"{_NBUTILS}.{name}", **kwargs)


def _cable_patch(name, **kwargs):
    """Patch a helper attribute on `tonb_cables` referenced from the model module."""
    return mock.patch(f"{_CABLES}.{name}", **kwargs)


def _make_adapter(scope=None, strict=None, bulk_write_mode=False):
    """Minimal mock adapter sufficient for invoking model methods directly.

    Carries a real `SyncScope` and `StrictObjects` rather than mocks, since the resolvers branch on
    them and a mock reads as every object type being in scope whether or not that is what the test
    meant. `pending` is set for the same reason: left as a mock it reads as a collector, and every
    test here would silently take the batched write path. `may_create` reads both, so it is bound to
    the real implementation rather than left as a mock, which would be truthy for every type.
    """
    adapter = mock.MagicMock()
    adapter.scope = scope if scope is not None else REGISTRY.scope(syncable.key for syncable in SYNCABLE_OBJECTS)
    adapter.strict = strict if strict is not None else StrictObjects(())
    adapter.may_create = lambda key: DiffSyncModelAdapters.may_create(adapter, key)
    # Set explicitly because, left as a mock, it is truthy and every model here would queue its
    # writes instead of making them.
    adapter.pending = PendingWrites(mock.MagicMock()) if bulk_write_mode else None
    adapter.writer = BatchedWriter(adapter.pending) if bulk_write_mode else ImmediateWriter()
    # None rather than a mock, which would read as a Tenant every lookup has to be narrowed to.
    adapter.tenant = None
    adapter.job = mock.MagicMock()
    adapter.job.debug = False
    adapter.ssot_tag = mock.MagicMock(name="ssot_tag")
    adapter.safe_delete_tag = mock.MagicMock(name="safe_delete_tag")
    adapter.safe_delete_tag.id = "tag-uuid"
    # Real, because a mock absorbs the increments and then reports nothing was counted.
    adapter.safe_delete_tally = Counter()
    return adapter


def _active_device_mock():
    """Return a Nautobot Device mock whose status reads 'Active'."""
    nb_device = mock.MagicMock()
    nb_device.status.name = "Active"
    return nb_device


# Maps the kwargs `_patch_device_create_helpers` accepts to the helpers they stand for.
_CREATE_HELPERS = {
    "device_type": "get_or_create_device_type_object",
    "role": "get_or_create_device_role_object",
    "status": "get_or_create_status_object",
    "location": "get_or_create_location_object",
    "platform": "get_or_create_platform_object",
    "manufacturer": "get_or_create_manufacturer_object",
}

# Lookup-only helpers, which run first in the resolvers. Patched to return None so that the
# get-or-create path is the one each test exercises.
_CREATE_LOOKUPS = (
    "get_device_type_object",
    "get_device_role_object",
    "get_location_object",
    "get_platform_object",
    "get_manufacturer_object",
)


@contextlib.contextmanager
def _patch_device_create_helpers(**overrides):
    """Patch the `Device.create` collaborator helpers in one shot.

    Each kwarg names an entry in `_CREATE_HELPERS` and overrides that helper's `return_value`. An
    unnamed helper returns a fresh `MagicMock()`; pass `None` to trigger its failure branch. The
    yielded namespace exposes every patch under its full helper name.
    """
    unknown = set(overrides) - set(_CREATE_HELPERS)
    assert not unknown, f"Unknown helper override(s): {sorted(unknown)}"

    with contextlib.ExitStack() as stack:
        ns = SimpleNamespace()
        for kwarg, helper_name in _CREATE_HELPERS.items():
            return_value = overrides.get(kwarg, _UNSET)
            if return_value is _UNSET:
                return_value = mock.MagicMock()
            setattr(ns, helper_name, stack.enter_context(_nb_patch(helper_name, return_value=return_value)))
        for helper_name in _CREATE_LOOKUPS:
            setattr(ns, helper_name, stack.enter_context(_nb_patch(helper_name, return_value=None)))
        yield ns


class _ModelTestBase(SimpleTestCase):
    """Shared scaffolding for diffsync model tests."""

    def setUp(self):
        self.adapter = _make_adapter()

    def _assert_log_contains(self, logger_method, fragment):
        """Assert at least one call to `logger_method` contains the substring `fragment`."""
        self.assertTrue(
            any(fragment in str(c.args[0]) for c in logger_method.call_args_list),
            f"Expected log containing {fragment!r}; got {logger_method.call_args_list!r}",
        )


# ============================================================
# DiffSyncExtras.safe_delete
# ============================================================


class TestSafeDelete(_ModelTestBase):
    """Test `DiffSyncExtras.safe_delete` branching logic."""

    def setUp(self):
        super().setUp()
        # Vlan is the smallest model; safe_delete is defined on the shared base.
        self.diff_model = Vlan(name="v", vid=10, status="Active", location="loc")
        self.diff_model.adapter = self.adapter

    @_nb_patch("get_tagged_pks", return_value=frozenset())
    @_nb_patch("tag_object")
    @_nb_patch("get_or_create_status_object")
    def test_safe_delete_counts_an_object_that_has_no_status(self, mock_status, _mock_tag, _mock_pks):
        """Not every Nautobot model carries one, and the object is still worth tagging."""
        mock_status.return_value = mock.MagicMock()
        no_status = mock.MagicMock(spec=["pk", "tags", "__class__"])
        no_status.pk = uuid4()

        self.diff_model.safe_delete(no_status, safe_delete_status="Deprecated", safe_delete_tag=None)

        self.assertIn(
            (type(no_status).__name__, "left unmarked, having no Status"),
            self.adapter.safe_delete_tally,
            dict(self.adapter.safe_delete_tally),
        )

    @_nb_patch("get_tagged_pks", return_value=frozenset())
    @_nb_patch("tag_object")
    @_nb_patch("get_or_create_status_object")
    def test_safe_delete_changes_status_and_tags_when_status_differs(
        self, mock_status, mock_tag_object, _mock_tagged_pks
    ):
        """Status differs -> status updated, safe delete tag passed to tag_object, called once."""
        mock_status.return_value = "safe-deleted-status"
        nb_obj = mock.MagicMock()
        nb_obj.status = "active-status"

        self.diff_model.safe_delete(nb_obj, "Decommissioning", self.adapter.safe_delete_tag)

        self.assertEqual(nb_obj.status, "safe-deleted-status")
        # The tag is applied by `tag_object`, alongside the synced from tag, in one call.
        mock_tag_object.assert_called_once()
        self.assertEqual(mock_tag_object.call_args.kwargs["extra_tags"], (self.adapter.safe_delete_tag,))

    @_nb_patch("tag_object")
    @_nb_patch("get_or_create_status_object")
    def test_safe_delete_skips_when_tag_already_present_and_status_unchanged(self, mock_status, mock_tag_object):
        """Tag already on object and status already correct -> no save, no tag_object."""
        mock_status.return_value = "safe-deleted-status"
        nb_obj = mock.MagicMock()
        nb_obj.status = "safe-deleted-status"  # already matches

        with _nb_patch("get_tagged_pks", return_value=frozenset({nb_obj.pk})):
            self.diff_model.safe_delete(nb_obj, "Decommissioning", self.adapter.safe_delete_tag)

        nb_obj.tags.add.assert_not_called()
        mock_tag_object.assert_not_called()

    @_nb_patch("tag_object")
    def test_safe_delete_no_tag_arg_is_a_noop_for_tagging(self, mock_tag_object):
        """Defensive guard: when safe_delete_tag is None, tags.add is never called."""
        nb_obj = mock.MagicMock(spec=["tags"])  # has tags but no status attr

        self.diff_model.safe_delete(nb_obj, safe_delete_status=None, safe_delete_tag=None)

        nb_obj.tags.add.assert_not_called()
        mock_tag_object.assert_not_called()


# ============================================================
# Location lifecycle
# ============================================================


class TestLocationModel(_ModelTestBase):
    """Test `Location.create/update/delete` branching logic."""

    @_nb_patch("get_or_create_location_object", return_value=None)
    def test_create_returns_none_when_helper_fails(self, _mock_helper):
        """If `get_or_create_location_object` returns None, `create` returns None and skips super()."""
        with mock.patch.object(diffsync_models.DiffSyncModel, "create") as mock_super:
            result = Location.create(
                adapter=self.adapter,
                ids={"name": "X"},
                attrs={"site_id": "Y", "status": "Active"},
            )
        self.assertIsNone(result)
        mock_super.assert_not_called()

    @_nb_patch("get_or_create_location_object")
    def test_create_calls_super_when_helper_succeeds(self, mock_helper):
        """Successful helper call leads to super().create() being invoked."""
        mock_helper.return_value = mock.MagicMock()
        with mock.patch.object(diffsync_models.DiffSyncModel, "create", return_value="created") as mock_super:
            result = Location.create(
                adapter=self.adapter,
                ids={"name": "X"},
                attrs={"site_id": "Y", "status": "Active"},
            )
        self.assertEqual(result, "created")
        mock_super.assert_called_once()

    def test_delete_returns_none_when_location_does_not_exist(self):
        """DoesNotExist lookup -> logged and super().delete() not invoked."""
        diff_model = Location(name="missing", site_id=None, status="Active")
        diff_model.adapter = self.adapter

        with (
            mock.patch.object(
                diffsync_models.NautobotLocation.objects,
                "get",
                side_effect=diffsync_models.NautobotLocation.DoesNotExist,
            ),
            mock.patch.object(diffsync_models.DiffSyncModel, "delete") as mock_super_delete,
        ):
            result = diff_model.delete()

        self.assertIsNone(result)
        mock_super_delete.assert_not_called()
        self.adapter.job.logger.error.assert_called_once()

    def test_update_status_active_sets_status_and_removes_safe_tag(self):
        """Status flip to Active rewrites status and removes the safe-delete tag."""
        diff_model = Location(name="X", site_id=None, status="Decommissioning")
        diff_model.adapter = self.adapter

        nb_loc = mock.MagicMock()
        nb_loc.status = "Decommissioning"  # differs from "Active"

        with (
            mock.patch.object(diffsync_models.NautobotLocation.objects, "get", return_value=nb_loc),
            _nb_patch("get_or_create_status_object", return_value="active-status-obj") as mock_status,
            _nb_patch("tag_object"),
            mock.patch.object(diffsync_models.DiffSyncModel, "update", return_value="ok"),
        ):
            result = diff_model.update({"status": "Active"})

        mock_status.assert_called_once()
        self.assertEqual(nb_loc.status, "active-status-obj")
        nb_loc.tags.remove.assert_called_once_with(self.adapter.safe_delete_tag)
        self.assertEqual(result, "ok")


# ============================================================
# Device lifecycle
# ============================================================


class TestSupportingObjectResolvers(_ModelTestBase):
    """Unit tests for the resolvers that turn a get-or-create into a lookup."""

    def test_resolve_platform_needs_a_manufacturer_to_create_under(self):
        """In scope but with no Manufacturer resolved, there is nothing to file a new Platform under."""
        self.assertIsNone(diffsync_models.resolve_platform(self.adapter, "ios", None))

    def test_resolve_platform_out_of_scope_ignores_the_manufacturer(self):
        """Out of scope the Platform is matched on its name, so a missing Manufacturer is no obstacle."""
        self.adapter.scope = REGISTRY.scope(
            syncable.key for syncable in SYNCABLE_OBJECTS if syncable.key != "platforms"
        )
        with _nb_patch("get_platform_object", return_value="found") as mock_lookup:
            self.assertEqual(diffsync_models.resolve_platform(self.adapter, "ios", None), "found")
        mock_lookup.assert_called_once_with("ios", logger=self.adapter.job.logger)


class TestDeviceModel(_ModelTestBase):  # pylint: disable=too-many-public-methods
    """Test `Device.create/update` branching and regression guards."""

    _BASE_CREATE_ATTRS = {"model": "m", "vendor": "v", "location_name": "loc"}

    def _call_device_create(self, **attr_overrides):
        """Invoke `Device.create` with the standard ids and attrs (with overrides merged in)."""
        attrs = {**self._BASE_CREATE_ATTRS, **attr_overrides}
        return Device.create(adapter=self.adapter, ids={"name": "d1"}, attrs=attrs)

    def test_create_short_circuits_when_location_missing(self):
        """Any required helper returning None means Device.create returns None without saving."""
        with (
            _patch_device_create_helpers(location=None),
            mock.patch.object(diffsync_models.NautobotDevice.objects, "get_or_create") as mock_get_or_create,
        ):
            result = self._call_device_create()

        self.assertIsNone(result)
        mock_get_or_create.assert_not_called()

    def test_create_skips_role_cf_save_when_value_already_matches(self):
        """Regression: Role.validated_save() must not run when cf['ipfabric_type'] already matches role_name."""
        role_obj = mock.MagicMock()
        role_obj.cf.get.return_value = "DesiredRole"  # already matches

        # Force bail before super() by making location lookup fail
        with (
            _patch_device_create_helpers(role=role_obj, location=None),
        ):
            self._call_device_create(role="DesiredRole")

        role_obj.validated_save.assert_not_called()
        role_obj.cf.__setitem__.assert_not_called()

    def test_create_writes_and_saves_role_cf_when_value_differs(self):
        """When cf['ipfabric_type'] does not match, set it and run validated_save() exactly once."""
        role_obj = mock.MagicMock()
        role_obj.cf.get.return_value = "OldRole"  # differs from DesiredRole

        with (
            _patch_device_create_helpers(role=role_obj, location=None),
        ):
            self._call_device_create(role="DesiredRole")

        role_obj.cf.__setitem__.assert_called_once_with("ipfabric_type", "DesiredRole")
        role_obj.validated_save.assert_called_once()

    def test_create_uses_helper_when_no_devicetype_exists(self):
        """No existing DeviceType -> calls `get_or_create_device_type_object` helper."""
        manufacturer = mock.MagicMock()
        # location=None bails early, after the DeviceType has been resolved
        with _patch_device_create_helpers(location=None, manufacturer=manufacturer) as helpers:
            self._call_device_create()

        helpers.get_or_create_device_type_object.assert_called_once_with(
            device_type="m", vendor_name="v", logger=self.adapter.job.logger, manufacturer_obj=manufacturer
        )

    def test_create_reuses_an_existing_devicetype(self):
        """An existing DeviceType is used whatever the scope, without a create being attempted."""
        existing = mock.MagicMock()
        with _patch_device_create_helpers(location=None) as helpers:
            helpers.get_device_type_object.return_value = existing
            self._call_device_create()

        helpers.get_or_create_device_type_object.assert_not_called()

    def test_create_does_not_create_a_devicetype_out_of_scope(self):
        """Deselecting Device Types stops one being created for a model Nautobot does not have."""
        self.adapter.scope = REGISTRY.scope(
            syncable.key for syncable in SYNCABLE_OBJECTS if syncable.key != "device_types"
        )
        with _patch_device_create_helpers(location=None) as helpers:
            result = self._call_device_create()

        helpers.get_or_create_device_type_object.assert_not_called()
        self.assertIsNone(result)
        self._assert_log_contains(self.adapter.job.logger.warning, "DeviceType")

    def test_create_does_not_create_a_manufacturer_out_of_scope(self):
        """A sync told not to add vendors must not add one in order to add a Device Type."""
        self.adapter.scope = REGISTRY.scope(
            syncable.key for syncable in SYNCABLE_OBJECTS if syncable.key != "manufacturers"
        )
        with _patch_device_create_helpers(location=None) as helpers:
            self._call_device_create()

        helpers.get_or_create_manufacturer_object.assert_not_called()
        helpers.get_or_create_device_type_object.assert_not_called()
        self._assert_log_contains(self.adapter.job.logger.warning, "no Manufacturer named v could be resolved")

    def test_create_warns_when_devicetype_helper_returns_none(self):
        """DeviceType helper also fails -> warning logged."""
        with _patch_device_create_helpers(device_type=None):
            result = self._call_device_create()

        self.assertIsNone(result)
        self._assert_log_contains(self.adapter.job.logger.warning, "DeviceType")

    def test_create_warns_when_platform_helper_returns_none(self):
        """Platform + device_type_object both set -> helper called; None return warns."""
        device_type_obj = mock.MagicMock()
        with _patch_device_create_helpers(platform=None, location=None) as helpers:
            helpers.get_device_type_object.return_value = device_type_obj
            self._call_device_create(platform="ios")

        helpers.get_or_create_platform_object.assert_called_once()
        self._assert_log_contains(self.adapter.job.logger.warning, "will not have a Platform assigned")

    def test_create_warns_when_platform_set_but_devicetype_missing(self):
        """No device_type_object but platform supplied -> warning."""
        with _patch_device_create_helpers(device_type=None):
            self._call_device_create(platform="ios")

        self._assert_log_contains(self.adapter.job.logger.warning, "since the DeviceType could not be retrieved")

    def test_create_logs_error_when_role_validated_save_fails(self):
        """Role validated_save raises -> error logged, create continues."""
        role_obj = mock.MagicMock()
        role_obj.cf.get.return_value = "OldRole"  # mismatch triggers the save path
        role_obj.validated_save.side_effect = diffsync_models.ValidationError("boom")

        with (
            _patch_device_create_helpers(role=role_obj, location=None),
        ):
            self._call_device_create(role="DesiredRole")

        role_obj.validated_save.assert_called_once()
        self._assert_log_contains(self.adapter.job.logger.error, "Unable to perform a validated_save() on Role")

    def test_create_warns_when_role_helper_returns_none(self):
        """Role helper returns None -> warning, no cf write."""
        with (
            _patch_device_create_helpers(role=None, location=None),
        ):
            result = self._call_device_create()

        self.assertIsNone(result)
        self._assert_log_contains(self.adapter.job.logger.warning, "to get or create a Role")

    def test_create_warns_when_status_helper_returns_none(self):
        """Status helper returns None -> warning."""
        with _patch_device_create_helpers(status=None):
            result = self._call_device_create()

        self.assertIsNone(result)
        self._assert_log_contains(self.adapter.job.logger.warning, "to get or create a Status")

    def test_create_with_vc_assigns_to_virtual_chassis(self):
        """With vc_name set -> VC helpers called and super().create() runs."""
        new_device = mock.MagicMock()
        vc_obj = mock.MagicMock()
        with (
            _patch_device_create_helpers(),
            mock.patch.object(diffsync_models.NautobotDevice.objects, "get_or_create", return_value=(new_device, True)),
            _nb_patch("tag_object"),
            _nb_patch("get_or_create_virtual_chassis_object", return_value=vc_obj) as mock_vc_helper,
            _nb_patch("assign_device_to_virtual_chassis") as mock_assign,
            mock.patch.object(diffsync_models.DiffSyncModel, "create", return_value="ok"),
        ):
            result = self._call_device_create(vc_name="stack-A", vc_position=1, vc_priority=5, vc_master=True)

        mock_vc_helper.assert_called_once_with("stack-A", logger=self.adapter.job.logger)
        mock_assign.assert_called_once()
        self.assertEqual(result, "ok")

    def test_create_handles_vc_helper_exception(self):
        """VC helper raises -> error logged, super().create() still runs."""
        new_device = mock.MagicMock()
        with (
            _patch_device_create_helpers(),
            mock.patch.object(diffsync_models.NautobotDevice.objects, "get_or_create", return_value=(new_device, True)),
            _nb_patch("tag_object"),
            _nb_patch(
                "get_or_create_virtual_chassis_object",
                side_effect=diffsync_models.ValidationError("vc boom"),
            ),
            mock.patch.object(diffsync_models.DiffSyncModel, "create", return_value="ok"),
        ):
            self._call_device_create(vc_name="stack-A")

        self._assert_log_contains(self.adapter.job.logger.error, "VirtualChassis data")

    # --- Device.update -----------------------------------------------------

    def _setup_update(self, **device_kwargs):
        """Build a Device diffsync model and its 'Active' Nautobot stand-in."""
        diff_model = Device(name="d", location_name="loc", **device_kwargs)
        diff_model.adapter = self.adapter
        return diff_model, _active_device_mock()

    def test_update_detects_vc_attrs_present_for_non_name_keys(self):
        """Regression: vc_attrs_present must be True if any VC-prefixed key is in attrs.

        Previous impl used `vc_name or vc_master or vc_position or vc_priority` and could
        miss legitimate `vc_master=False` or zero-valued updates. Membership check now used.
        """
        diff_model, nb_device = self._setup_update(vc_name="stack-A")

        with (
            mock.patch.object(diffsync_models.NautobotDevice.objects, "get", return_value=nb_device),
            _nb_patch("tag_object"),
            _nb_patch("get_or_create_virtual_chassis_object") as mock_get_vc,
            _nb_patch("assign_device_to_virtual_chassis") as mock_assign,
            mock.patch.object(diffsync_models.DiffSyncModel, "update"),
        ):
            mock_get_vc.return_value = mock.MagicMock()
            # vc_position alone in attrs (no vc_name) must still trigger the VC code path.
            diff_model.update({"vc_position": 3})

        mock_get_vc.assert_called_once_with("stack-A", logger=self.adapter.job.logger)
        mock_assign.assert_called_once()

    def test_update_status_active_sets_status_and_removes_safe_tag(self):
        """Status flip to Active rewrites status and removes safe-delete tag."""
        diff_model, nb_device = self._setup_update()
        nb_device.status.name = "Decommissioning"  # differs from "Active"

        with (
            mock.patch.object(diffsync_models.NautobotDevice.objects, "get", return_value=nb_device),
            _nb_patch("get_or_create_status_object", return_value="active-status-obj") as mock_status,
            _nb_patch("tag_object"),
            mock.patch.object(diffsync_models.DiffSyncModel, "update", return_value="ok"),
        ):
            diff_model.update({"status": "Active"})

        mock_status.assert_called_once()
        self.assertEqual(nb_device.status, "active-status-obj")
        nb_device.tags.remove.assert_called_once_with(self.adapter.safe_delete_tag)

    def test_update_calls_device_type_helper_when_model_in_attrs(self):
        """`model` in attrs -> `get_or_create_device_type_object` is called."""
        diff_model, nb_device = self._setup_update(vendor="cisco")

        with (
            mock.patch.object(diffsync_models.NautobotDevice.objects, "get", return_value=nb_device),
            _nb_patch("get_device_type_object", return_value=None),
            _nb_patch("get_or_create_manufacturer_object", return_value="mfg"),
            _nb_patch("get_or_create_device_type_object", return_value=mock.MagicMock()) as mock_dt_helper,
            _nb_patch("tag_object"),
            mock.patch.object(diffsync_models.DiffSyncModel, "update", return_value="ok"),
        ):
            diff_model.update({"model": "new-model"})

        mock_dt_helper.assert_called_once_with(
            device_type="new-model",
            vendor_name="cisco",
            logger=self.adapter.job.logger,
            manufacturer_obj="mfg",
        )

    def test_update_calls_platform_helper_when_platform_in_attrs(self):
        """`platform` in attrs + Manufacturer found -> `get_or_create_platform_object` called."""
        diff_model, nb_device = self._setup_update(vendor="cisco")

        with (
            mock.patch.object(diffsync_models.NautobotDevice.objects, "get", return_value=nb_device),
            _nb_patch("get_or_create_manufacturer_object", return_value="mfg"),
            _nb_patch("get_or_create_platform_object", return_value=mock.MagicMock()) as mock_plat_helper,
            _nb_patch("tag_object"),
            mock.patch.object(diffsync_models.DiffSyncModel, "update", return_value="ok"),
        ):
            diff_model.update({"platform": "ios"})

        mock_plat_helper.assert_called_once_with(platform="ios", manufacturer_obj="mfg", logger=self.adapter.job.logger)

    def test_update_warns_when_the_platform_cannot_be_resolved(self):
        """A Platform that cannot be resolved is reported rather than silently dropped."""
        diff_model, nb_device = self._setup_update(vendor="cisco")

        with (
            mock.patch.object(diffsync_models.NautobotDevice.objects, "get", return_value=nb_device),
            _nb_patch("get_or_create_manufacturer_object", return_value=None),
            _nb_patch("get_platform_object", return_value=None),
            _nb_patch("tag_object"),
            mock.patch.object(diffsync_models.DiffSyncModel, "update", return_value="ok"),
        ):
            diff_model.update({"platform": "ios"})

        self._assert_log_contains(self.adapter.job.logger.warning, "with a Platform of ios")

    def test_update_resolves_the_role_through_the_scope(self):
        """`role` in attrs goes through the resolver, so a Role is not created out of scope."""
        diff_model, nb_device = self._setup_update()
        new_role = mock.MagicMock(name="new_role")

        with (
            mock.patch.object(diffsync_models.NautobotDevice.objects, "get", return_value=nb_device),
            _nb_patch("get_or_create_device_role_object", return_value=new_role) as mock_role_helper,
            _nb_patch("tag_object"),
            mock.patch.object(diffsync_models.DiffSyncModel, "update", return_value="ok"),
        ):
            diff_model.update({"role": "new-role"})

        mock_role_helper.assert_called_once()
        self.assertIs(nb_device.role, new_role)

    def test_update_calls_location_helper_when_location_name_in_attrs(self):
        """`location_name` in attrs -> `get_or_create_location_object` called and assigned."""
        diff_model, nb_device = self._setup_update()
        new_location = mock.MagicMock(name="new_location")

        with (
            mock.patch.object(diffsync_models.NautobotDevice.objects, "get", return_value=nb_device),
            _nb_patch("get_or_create_location_object", return_value=new_location) as mock_loc_helper,
            _nb_patch("tag_object"),
            mock.patch.object(diffsync_models.DiffSyncModel, "update", return_value="ok"),
        ):
            diff_model.update({"location_name": "new-loc"})

        mock_loc_helper.assert_called_once_with(
            location_name="new-loc",
            location_id=None,
            logger=self.adapter.job.logger,
            writer=self.adapter.writer,
            tenant=None,
        )
        self.assertIs(nb_device.location, new_location)


class TestResolveLocation(_ModelTestBase):
    """Test the single place that decides whether a sync may create a Location."""

    def test_creates_when_locations_are_in_scope(self):
        # A real scope rather than an attribute set on one: `may_create` asks `is_enabled`, which
        # reads the resolved set, so assigning the attribute would shadow the read and decide nothing.
        self.adapter.scope = REGISTRY.scope(syncable.key for syncable in SYNCABLE_OBJECTS)

        with _nb_patch("get_or_create_location_object", return_value="created") as mock_helper:
            resolved = diffsync_models.resolve_location(self.adapter, "loc", "site-id")

        self.assertEqual(resolved, "created")
        mock_helper.assert_called_once_with(
            location_name="loc",
            location_id="site-id",
            logger=self.adapter.job.logger,
            writer=self.adapter.writer,
            tenant=None,
        )

    def test_only_looks_up_when_locations_are_out_of_scope(self):
        """Another system owns Locations, so a missing one is theirs to create, not this sync's."""
        self.adapter.scope = REGISTRY.scope(
            syncable.key for syncable in SYNCABLE_OBJECTS if syncable.key != "locations"
        )

        with (
            _nb_patch("get_location_object", return_value="found") as mock_lookup,
            _nb_patch("get_or_create_location_object") as mock_create,
        ):
            resolved = diffsync_models.resolve_location(self.adapter, "loc", "site-id")

        self.assertEqual(resolved, "found")
        mock_lookup.assert_called_once_with("loc", logger=self.adapter.job.logger)
        mock_create.assert_not_called()

    def test_only_looks_up_when_strict_about_locations(self):
        """Selected under Strict Objects, a Location in scope is still matched rather than created."""
        self.adapter.strict = StrictObjects(("locations",))

        with (
            _nb_patch("get_location_object", return_value="found") as mock_lookup,
            _nb_patch("get_or_create_location_object") as mock_create,
        ):
            resolved = diffsync_models.resolve_location(self.adapter, "loc", "site-id")

        self.assertEqual(resolved, "found")
        mock_lookup.assert_called_once_with("loc", logger=self.adapter.job.logger)
        mock_create.assert_not_called()


# ============================================================
# Interface lifecycle
# ============================================================


class TestInterfaceModel(_ModelTestBase):
    """Test `Interface.create/update/delete` branching and regression guards."""

    _BASE_CREATE_IDS = {"name": "eth0", "device_name": "d1"}

    def _call_interface_create(self):
        return Interface.create(adapter=self.adapter, ids=self._BASE_CREATE_IDS, attrs={"status": "Active"})

    @_nb_patch("get_syncable_device", return_value=None)
    def test_create_warns_when_tagged_device_not_found(self, _mock_get_device):
        """Missing parent device -> warning logged, no super().create()."""
        with mock.patch.object(diffsync_models.DiffSyncModel, "create") as mock_super:
            result = self._call_interface_create()
        self.assertIsNone(result)
        mock_super.assert_not_called()
        self.adapter.job.logger.warning.assert_called_once()

    def test_delete_leaves_the_addresses_to_their_own_model(self):
        """Each address is a child of this Interface, so DiffSync deletes it in its own right.

        Doing it here as well would run every address twice, and the second pass would re-tag it:
        the tagged set is cached and not updated for objects tagged during the run, so it reads as
        untagged and takes a full save. `InterfaceAddress.delete` is also the only one of the two
        that knows to leave an address a second Interface still holds.
        """
        interface_obj = mock.MagicMock()
        address = mock.MagicMock(name="address")
        interface_obj.ip_addresses.all.return_value = [address]
        diff_model = Interface(name="eth0", device_name="d1", status="Active")
        diff_model.adapter = self.adapter

        with (
            _nb_patch("get_syncable_device", return_value=mock.MagicMock()),
            _nb_patch("get_device_interfaces_by_name", return_value={"eth0": interface_obj}),
            mock.patch.object(DiffSyncExtras, "safe_delete") as mock_safe_delete,
            mock.patch.object(diffsync_models.DiffSyncModel, "delete"),
        ):
            diff_model.delete()

        targets = [call.args[0] for call in mock_safe_delete.call_args_list]
        self.assertEqual(targets, [interface_obj], "Only the Interface itself should be safe-deleted.")


# ============================================================
# InterfaceAddress lifecycle
# ============================================================


class TestInterfaceAddressModel(_ModelTestBase):
    """Test `InterfaceAddress.create/update/delete`, which own the addresses on an Interface."""

    IDS = {"device_name": "dev1", "interface_name": "eth0", "host": "10.0.0.5"}

    def _address_diff(self):
        """Return an InterfaceAddress bound to this test's adapter."""
        diff_model = diffsync_models.InterfaceAddress(**self.IDS, mask_length=24, is_primary=False, status="Active")
        diff_model.adapter = self.adapter
        return diff_model

    def _exercise_create_primary(self, ip_version, host):
        """Run `create` for a primary address, returning the Device and address it resolved."""
        device = mock.MagicMock()
        interface = mock.MagicMock()
        interface.device = device
        address_object = mock.MagicMock()
        address_object.ip_version = ip_version

        with (
            _nb_patch("get_tagged_interface", return_value=interface),
            _nb_patch("create_ip", return_value=address_object),
            mock.patch.object(diffsync_models.DiffSyncModel, "create"),
        ):
            diffsync_models.InterfaceAddress.create(
                adapter=self.adapter,
                ids={**self.IDS, "host": host},
                attrs={"mask_length": 24, "is_primary": True, "status": "Active"},
            )
        return device, address_object

    def test_create_records_an_ipv4_primary_once(self):
        device, address_object = self._exercise_create_primary(ip_version=4, host="10.0.0.5")

        self.assertIs(device.primary_ip4, address_object)
        device.validated_save.assert_called_once()

    def test_create_records_an_ipv6_primary_once(self):
        """An IPv6 address is the Device's primary_ip6, which is what makes dual stack work."""
        device, address_object = self._exercise_create_primary(ip_version=6, host="2001:db8::1")

        self.assertIs(device.primary_ip6, address_object)
        device.validated_save.assert_called_once()

    def test_create_passes_the_length_through_rather_than_a_netmask(self):
        """A length serves either version; a netmask could not describe an IPv6 address."""
        interface = mock.MagicMock()
        with (
            _nb_patch("get_tagged_interface", return_value=interface),
            _nb_patch("create_ip", return_value=mock.MagicMock()) as create_ip,
            mock.patch.object(diffsync_models.DiffSyncModel, "create"),
        ):
            diffsync_models.InterfaceAddress.create(
                adapter=self.adapter,
                ids={**self.IDS, "host": "2001:db8::1"},
                attrs={"mask_length": 64, "is_primary": False, "status": "Active"},
            )

        self.assertEqual(create_ip.call_args.kwargs["mask_length"], 64)
        self.assertEqual(create_ip.call_args.kwargs["object_pk"], interface)

    def test_create_reports_an_interface_it_cannot_find(self):
        with (
            _nb_patch("get_tagged_interface", return_value=None),
            _nb_patch("create_ip") as create_ip,
        ):
            result = diffsync_models.InterfaceAddress.create(
                adapter=self.adapter, ids=self.IDS, attrs={"mask_length": 24}
            )

        self.assertIsNone(result)
        create_ip.assert_not_called()

    def test_update_corrects_only_the_mask(self):
        """The mask is the attribute IP Fabric can change for an address it keeps reporting."""
        diff_model = self._address_diff()
        interface = mock.MagicMock()
        address_object = mock.MagicMock()
        interface.ip_addresses.get.return_value = address_object

        with (
            _nb_patch("get_tagged_interface", return_value=interface),
            mock.patch.object(diffsync_models.DiffSyncModel, "update", return_value="ok"),
        ):
            result = diff_model.update({"mask_length": 25})

        self.assertEqual(address_object.mask_length, 25)
        address_object.validated_save.assert_called_once()
        self.assertEqual(result, "ok")

    def test_update_records_a_primary_it_was_not_before(self):
        diff_model = self._address_diff()
        device = mock.MagicMock()
        interface = mock.MagicMock()
        interface.device = device
        address_object = mock.MagicMock()
        address_object.ip_version = 6
        interface.ip_addresses.get.return_value = address_object

        with (
            _nb_patch("get_tagged_interface", return_value=interface),
            mock.patch.object(diffsync_models.DiffSyncModel, "update", return_value="ok"),
        ):
            diff_model.update({"is_primary": True})

        self.assertIs(device.primary_ip6, address_object)
        device.validated_save.assert_called_once()

    def test_create_reports_a_primary_assignment_the_database_refuses(self):
        """The address is still written; only recording it as the Device's primary failed."""
        device = mock.MagicMock()
        device.validated_save.side_effect = diffsync_models.ValidationError("refused")
        interface = mock.MagicMock()
        interface.device = device
        address_object = mock.MagicMock()
        address_object.ip_version = 4

        with (
            _nb_patch("get_tagged_interface", return_value=interface),
            _nb_patch("create_ip", return_value=address_object),
            mock.patch.object(diffsync_models.DiffSyncModel, "create", return_value="ok"),
        ):
            result = diffsync_models.InterfaceAddress.create(
                adapter=self.adapter,
                ids=self.IDS,
                attrs={"mask_length": 24, "is_primary": True, "status": "Active"},
            )

        self.assertEqual(result, "ok", "The address itself was written, so the model stands.")
        self.assertIn("primary_ip4", str(self.adapter.job.logger.error.call_args))

    def test_create_reports_an_address_it_could_not_write(self):
        interface = mock.MagicMock()

        with (
            _nb_patch("get_tagged_interface", return_value=interface),
            _nb_patch("create_ip", return_value=None),
            mock.patch.object(diffsync_models.DiffSyncModel, "create") as mock_super,
        ):
            result = diffsync_models.InterfaceAddress.create(
                adapter=self.adapter, ids=self.IDS, attrs={"mask_length": 24, "status": "Active"}
            )

        self.assertIsNone(result)
        mock_super.assert_not_called()
        self.adapter.job.logger.warning.assert_called_once()

    def test_update_reports_an_interface_it_cannot_find(self):
        diff_model = self._address_diff()

        with (
            _nb_patch("get_tagged_interface", return_value=None),
            mock.patch.object(diffsync_models.DiffSyncModel, "update") as mock_super,
        ):
            self.assertIsNone(diff_model.update({"mask_length": 25}))

        mock_super.assert_not_called()

    def test_update_reports_a_mask_the_database_refuses(self):
        """The address keeps the mask Nautobot holds, since the new one could not be written."""
        diff_model = self._address_diff()
        interface = mock.MagicMock()
        address_object = mock.MagicMock()
        address_object.validated_save.side_effect = diffsync_models.ValidationError("refused")
        interface.ip_addresses.get.return_value = address_object

        with (
            _nb_patch("get_tagged_interface", return_value=interface),
            mock.patch.object(diffsync_models.DiffSyncModel, "update") as mock_super,
        ):
            result = diff_model.update({"mask_length": 25})

        self.assertIsNone(result)
        mock_super.assert_not_called()
        self.assertIn("Unable to change the mask", str(self.adapter.job.logger.error.call_args))

    def test_update_reports_an_address_it_cannot_resolve(self):
        """Neither a missing address nor an ambiguous one is written, and each is reported."""
        for error in (diffsync_models.IPAddress.DoesNotExist, diffsync_models.IPAddress.MultipleObjectsReturned):
            with self.subTest(error=error.__name__):
                self.adapter.job.logger.error.reset_mock()
                diff_model = self._address_diff()
                interface = mock.MagicMock()
                interface.ip_addresses.get.side_effect = error

                with (
                    _nb_patch("get_tagged_interface", return_value=interface),
                    mock.patch.object(diffsync_models.DiffSyncModel, "update") as mock_super,
                ):
                    self.assertIsNone(diff_model.update({"mask_length": 25}))

                mock_super.assert_not_called()
                self.adapter.job.logger.error.assert_called_once()

    def test_delete_reports_an_interface_it_cannot_find(self):
        diff_model = self._address_diff()

        with (
            _nb_patch("get_tagged_interface", return_value=None),
            mock.patch.object(diffsync_models.DiffSyncModel, "delete") as mock_super,
        ):
            self.assertIsNone(diff_model.delete())

        mock_super.assert_not_called()

    def test_delete_reports_an_address_that_is_already_gone(self):
        """Nothing to remove, so the model is left in place rather than reported as deleted."""
        diff_model = self._address_diff()
        interface = mock.MagicMock()
        interface.ip_addresses.filter.return_value.first.return_value = None

        with (
            _nb_patch("get_tagged_interface", return_value=interface),
            mock.patch.object(diffsync_models.DiffSyncModel, "delete") as mock_super,
        ):
            self.assertIsNone(diff_model.delete())

        mock_super.assert_not_called()
        self.adapter.job.logger.warning.assert_called_once()

    def _exercise_demotion(self, primary_id, pending=None):
        """Run `update` demoting this test's address, with the Device pointing at `primary_id`."""
        diff_model = self._address_diff()
        device = mock.MagicMock()
        device.primary_ip4_id = primary_id
        interface = mock.MagicMock()
        interface.device = device
        address_object = mock.MagicMock()
        address_object.ip_version = 4
        address_object.pk = "this-address"
        interface.ip_addresses.get.return_value = address_object
        self.adapter.pending = pending
        self.adapter.writer = BatchedWriter(pending) if pending is not None else ImmediateWriter()

        with (
            _nb_patch("get_tagged_interface", return_value=interface),
            # Resolved without the database, for the bulk-mode path that looks the Device up first.
            _nb_patch("get_syncable_device", return_value=device),
            mock.patch.object(diffsync_models.DiffSyncModel, "update", return_value="ok"),
        ):
            diff_model.update({"is_primary": False})
        return device

    def test_an_address_that_stops_being_primary_is_cleared(self):
        """`False` is a value to act on: unhandled, the Device would keep pointing at the address."""
        device = self._exercise_demotion(primary_id="this-address")

        self.assertIsNone(device.primary_ip4)
        device.validated_save.assert_called_once()

    def test_a_demotion_leaves_a_primary_that_has_already_moved_alone(self):
        """The promotion is a different model and DiffSync does not order the two.

        Cleared outright, a demotion applied after the promotion would undo it and leave the
        Device with no primary at all.
        """
        device = self._exercise_demotion(primary_id="some-other-address")

        self.assertNotIsInstance(device.primary_ip4, type(None))
        device.validated_save.assert_not_called()

    def test_a_demotion_in_bulk_mode_is_deferred(self):
        """The Device may itself be queued, so the clear rides the batched update as a promotion does."""
        pending = mock.MagicMock()
        # Nothing queued under either key, so the Interface is resolved from the database as usual.
        pending.find.return_value = None
        self._exercise_demotion(primary_id="this-address", pending=pending)

        pending.defer_update.assert_called_once()
        _instance, values = pending.defer_update.call_args.args
        self.assertEqual(values, {"primary_ip4": None})

    def test_a_demoted_ipv6_address_clears_the_ipv6_field(self):
        diff_model = self._address_diff()
        device = mock.MagicMock()
        device.primary_ip6_id = "this-address"
        interface = mock.MagicMock()
        interface.device = device
        address_object = mock.MagicMock()
        address_object.ip_version = 6
        address_object.pk = "this-address"
        interface.ip_addresses.get.return_value = address_object

        with (
            _nb_patch("get_tagged_interface", return_value=interface),
            mock.patch.object(diffsync_models.DiffSyncModel, "update", return_value="ok"),
        ):
            diff_model.update({"is_primary": False})

        self.assertIsNone(device.primary_ip6)

    def test_a_demotion_the_database_refuses_is_reported(self):
        diff_model = self._address_diff()
        device = mock.MagicMock()
        device.primary_ip4_id = "this-address"
        device.validated_save.side_effect = diffsync_models.ValidationError("refused")
        interface = mock.MagicMock()
        interface.device = device
        address_object = mock.MagicMock()
        address_object.ip_version = 4
        address_object.pk = "this-address"
        interface.ip_addresses.get.return_value = address_object

        with (
            _nb_patch("get_tagged_interface", return_value=interface),
            mock.patch.object(diffsync_models.DiffSyncModel, "update", return_value="ok"),
        ):
            diff_model.update({"is_primary": False})

        self.assertIn("stop recording", str(self.adapter.job.logger.error.call_args))

    def test_delete_safe_deletes_an_address_no_other_interface_holds(self):
        diff_model = self._address_diff()
        interface = mock.MagicMock()
        interface.id = "iface-uuid"
        address_object = mock.MagicMock()
        address_object.interfaces.all.return_value = [interface]
        interface.ip_addresses.filter.return_value.first.return_value = address_object

        with (
            _nb_patch("get_tagged_interface", return_value=interface),
            mock.patch.object(diffsync_models.DiffSyncExtras, "safe_delete") as safe_delete,
            mock.patch.object(diffsync_models.DiffSyncModel, "delete", return_value="ok"),
        ):
            diff_model.delete()

        safe_delete.assert_called_once()
        interface.ip_addresses.remove.assert_not_called()

    def test_delete_only_unassigns_an_address_another_interface_holds(self):
        """One row serves both Interfaces, so deleting it would take the address from both."""
        diff_model = self._address_diff()
        interface = mock.MagicMock()
        interface.id = "iface-uuid"
        other = mock.MagicMock()
        other.id = "other-uuid"
        address_object = mock.MagicMock()
        address_object.interfaces.all.return_value = [interface, other]
        interface.ip_addresses.filter.return_value.first.return_value = address_object

        with (
            _nb_patch("get_tagged_interface", return_value=interface),
            mock.patch.object(diffsync_models.DiffSyncExtras, "safe_delete") as safe_delete,
            mock.patch.object(diffsync_models.DiffSyncModel, "delete", return_value="ok"),
        ):
            diff_model.delete()

        interface.ip_addresses.remove.assert_called_once_with(address_object)
        safe_delete.assert_not_called()


# ============================================================
# Vlan lifecycle
# ============================================================


class TestVlanModel(_ModelTestBase):
    """Test `Vlan.create/update/delete` branching and regression guards."""

    def _make_vlan_diff(self, location="loc", name="v"):
        diff_model = Vlan(name=name, vid=10, status="Active", location=location, vlan_pk=uuid4())
        diff_model.adapter = self.adapter
        return diff_model

    def test_update_writes_attrs_description_to_vlan(self):
        """Regression: `vlan.description = attrs['description']` (was `vlan.description = vlan.description`).

        Without this fix, VLAN description changes would silently no-op.
        """
        diff_model = self._make_vlan_diff()
        nb_vlan = mock.MagicMock()
        nb_vlan.status = "Active"
        nb_vlan.description = "old"

        with (
            mock.patch.object(diffsync_models.VLAN.objects, "get", return_value=nb_vlan),
            _nb_patch("tag_object"),
            mock.patch.object(diffsync_models.DiffSyncModel, "update", return_value="ok"),
        ):
            result = diff_model.update({"description": "new"})

        self.assertEqual(nb_vlan.description, "new")
        self.assertEqual(result, "ok")

    def test_update_writes_a_new_name_to_the_vlan(self):
        """A VLAN renamed on the network is an update, so the new name has to be written."""
        diff_model = self._make_vlan_diff(name="old-name")
        nb_vlan = mock.MagicMock()
        nb_vlan.status = "Active"
        nb_vlan.name = "old-name"

        with (
            mock.patch.object(diffsync_models.VLAN.objects, "get", return_value=nb_vlan) as mock_get,
            _nb_patch("tag_object"),
            mock.patch.object(diffsync_models.DiffSyncModel, "update", return_value="ok"),
        ):
            result = diff_model.update({"name": "new-name"})

        self.assertEqual(nb_vlan.name, "new-name")
        self.assertEqual(result, "ok")
        self.assertEqual(mock_get.call_args.kwargs, {"pk": diff_model.vlan_pk})

    def test_update_returns_none_when_the_vlan_is_gone(self):
        """A key that no longer resolves is reported, and super().update() is not reached."""
        diff_model = self._make_vlan_diff()

        with (
            mock.patch.object(diffsync_models.VLAN.objects, "get", side_effect=diffsync_models.VLAN.DoesNotExist),
            mock.patch.object(diffsync_models.DiffSyncModel, "update") as mock_super,
        ):
            result = diff_model.update({"description": "new"})

        self.assertIsNone(result)
        mock_super.assert_not_called()
        self.adapter.job.logger.error.assert_called_once()

    @_nb_patch("create_vlan", return_value=None)
    def test_create_returns_none_when_helper_fails(self, _mock_create_vlan):
        """When `create_vlan` returns None, `Vlan.create` short-circuits without calling super()."""
        with (
            mock.patch.object(diffsync_models.NautobotLocation.objects, "get", return_value=mock.MagicMock()),
            _nb_patch("get_vlan_group_for_location", return_value=None),
            mock.patch.object(diffsync_models.DiffSyncModel, "create") as mock_super,
        ):
            result = Vlan.create(
                adapter=self.adapter,
                ids={"vid": 10, "location": "loc"},
                attrs={"name": "v", "status": "Active", "description": "d"},
            )

        self.assertIsNone(result)
        mock_super.assert_not_called()

    def test_update_status_active_sets_status_and_removes_safe_tag(self):
        """Status flip to Active rewrites VLAN status and removes safe-delete tag."""
        diff_model = self._make_vlan_diff()
        nb_vlan = mock.MagicMock()
        nb_vlan.status = "Decommissioning"  # differs from "Active"

        with (
            mock.patch.object(diffsync_models.NautobotLocation.objects, "get", return_value=mock.MagicMock()),
            mock.patch.object(diffsync_models.VLAN.objects, "get", return_value=nb_vlan),
            _nb_patch("get_or_create_status_object", return_value="active-status-obj") as mock_status,
            _nb_patch("tag_object"),
            mock.patch.object(diffsync_models.DiffSyncModel, "update", return_value="ok"),
        ):
            diff_model.update({"status": "Active"})

        mock_status.assert_called_once()
        self.assertEqual(nb_vlan.status, "active-status-obj")
        nb_vlan.tags.remove.assert_called_once_with(self.adapter.safe_delete_tag)

    def test_update_returns_none_when_tag_object_fails(self):
        """`tag_object` raises -> warning log + return None (no super().update())."""
        diff_model = self._make_vlan_diff()
        nb_vlan = mock.MagicMock()
        nb_vlan.status = "Active"

        with (
            mock.patch.object(diffsync_models.NautobotLocation.objects, "get", return_value=mock.MagicMock()),
            mock.patch.object(diffsync_models.VLAN.objects, "get", return_value=nb_vlan),
            _nb_patch("tag_object", side_effect=diffsync_models.ValidationError("tag boom")),
            mock.patch.object(diffsync_models.DiffSyncModel, "update") as mock_super,
        ):
            result = diff_model.update({"description": "new"})

        self.assertIsNone(result)
        mock_super.assert_not_called()
        self.adapter.job.logger.warning.assert_called_once()


# ============================================================
# Cable lifecycle
# ============================================================


class TestCableModel(_ModelTestBase):  # pylint: disable=too-many-public-methods
    """Test `Cable.create/update/delete` branching logic."""

    IDS = {
        "termination_a_device": "dev1",
        "termination_a_name": "eth0",
        "termination_b_device": "dev2",
        "termination_b_name": "eth0",
    }
    ATTRS = {"status": "Connected"}

    def _make_cable_diff(self):
        """Return a Cable diffsync model bound to the mock adapter."""
        diff_model = Cable(**self.IDS, **self.ATTRS)
        diff_model.adapter = self.adapter
        return diff_model

    @staticmethod
    def _uncabled_interface():
        """Return an Interface mock that is not currently cabled."""
        interface = mock.MagicMock()
        interface.cable = None
        return interface

    def test_create_returns_none_when_an_interface_is_missing(self):
        """A link cannot be created unless both of its Interfaces resolve."""
        with (
            _nb_patch("get_tagged_interface", side_effect=[self._uncabled_interface(), None]),
            _cable_patch("create_cable") as mock_create_cable,
            mock.patch.object(diffsync_models.DiffSyncModel, "create") as mock_super,
        ):
            result = Cable.create(adapter=self.adapter, ids=self.IDS, attrs=self.ATTRS)

        self.assertIsNone(result)
        mock_create_cable.assert_not_called()
        mock_super.assert_not_called()
        self._assert_log_contains(self.adapter.job.logger.warning, "dev1:eth0 <-> dev2:eth0")

    def test_create_adopts_an_existing_matching_cable(self):
        """A Cable already recording this link is updated in place, not replaced."""
        existing = mock.MagicMock()
        interface_a = mock.MagicMock()
        interface_a.cable = existing

        with (
            _nb_patch("get_tagged_interface", side_effect=[interface_a, mock.MagicMock()]),
            _cable_patch("cable_connects", return_value=True),
            _cable_patch("update_cable_status", return_value=True) as mock_update_status,
            _cable_patch("create_cable") as mock_create_cable,
            mock.patch.object(diffsync_models.DiffSyncModel, "create", return_value="ok"),
        ):
            result = Cable.create(adapter=self.adapter, ids=self.IDS, attrs=self.ATTRS)

        self.assertEqual(result, "ok")
        mock_update_status.assert_called_once()
        mock_create_cable.assert_not_called()
        existing.delete.assert_not_called()

    def test_create_refuses_to_displace_a_cable_in_safe_delete_mode(self):
        """Safe delete mode never removes the Cable occupying an Interface, so the link is skipped."""
        occupied = mock.MagicMock()

        with (
            mock.patch.object(self.adapter, "safe_delete_mode", True),
            _nb_patch("get_tagged_interface", side_effect=[occupied, self._uncabled_interface()]),
            _cable_patch("cable_connects", return_value=False),
            _cable_patch("create_cable") as mock_create_cable,
            mock.patch.object(diffsync_models.DiffSyncModel, "create") as mock_super,
        ):
            result = Cable.create(adapter=self.adapter, ids=self.IDS, attrs=self.ATTRS)

        self.assertIsNone(result)
        occupied.cable.delete.assert_not_called()
        mock_create_cable.assert_not_called()
        mock_super.assert_not_called()
        self._assert_log_contains(self.adapter.job.logger.warning, "Safe Delete Mode")

    def test_create_under_tagged_only_leaves_a_cable_this_sync_did_not_tag(self):
        """Sync Tagged Only protects a Cable another process made, so the link is reported instead."""
        occupied = mock.MagicMock()
        occupied.cable.tags.filter.return_value.exists.return_value = False
        self.adapter.sync_ipfabric_tagged_only = True

        with (
            mock.patch.object(self.adapter, "safe_delete_mode", False),
            _nb_patch("get_tagged_interface", side_effect=[occupied, self._uncabled_interface()]),
            _cable_patch("cable_connects", return_value=False),
            _cable_patch("create_cable") as mock_create_cable,
            mock.patch.object(diffsync_models.DiffSyncModel, "create") as mock_super,
        ):
            result = Cable.create(adapter=self.adapter, ids=self.IDS, attrs=self.ATTRS)

        self.assertIsNone(result)
        occupied.cable.delete.assert_not_called()
        mock_create_cable.assert_not_called()
        mock_super.assert_not_called()
        self._assert_log_contains(self.adapter.job.logger.warning, "Sync Tagged Only will not remove it")

    def test_create_under_tagged_only_displaces_a_cable_this_sync_tagged(self):
        occupied = mock.MagicMock()
        occupied.cable.tags.filter.return_value.exists.return_value = True
        self.adapter.sync_ipfabric_tagged_only = True

        with (
            mock.patch.object(self.adapter, "safe_delete_mode", False),
            _nb_patch("get_tagged_interface", side_effect=[occupied, self._uncabled_interface()]),
            _cable_patch("cable_connects", return_value=False),
            _cable_patch("create_cable", return_value=mock.MagicMock()),
            mock.patch.object(diffsync_models.DiffSyncModel, "create", return_value="ok"),
        ):
            result = Cable.create(adapter=self.adapter, ids=self.IDS, attrs=self.ATTRS)

        self.assertEqual(result, "ok")
        occupied.cable.delete.assert_called_once()

    def test_create_displaces_a_stale_cable_when_safe_delete_is_off(self):
        """With safe delete off, the Cable holding the Interface is removed so the link can move."""
        occupied = mock.MagicMock()
        stale_cable = occupied.cable

        with (
            mock.patch.object(self.adapter, "safe_delete_mode", False),
            _nb_patch("get_tagged_interface", side_effect=[occupied, self._uncabled_interface()]),
            _cable_patch("cable_connects", return_value=False),
            _cable_patch("create_cable", return_value=mock.MagicMock()) as mock_create_cable,
            mock.patch.object(diffsync_models.DiffSyncModel, "create", return_value="ok"),
        ):
            result = Cable.create(adapter=self.adapter, ids=self.IDS, attrs=self.ATTRS)

        self.assertEqual(result, "ok")
        stale_cable.delete.assert_called_once()
        mock_create_cable.assert_called_once()

    def test_create_returns_none_when_displacing_the_stale_cable_fails(self):
        """If the occupying Cable cannot be removed, the new link is not created."""
        occupied = mock.MagicMock()
        occupied.cable.delete.side_effect = diffsync_models.ProtectedError("protected", set())

        with (
            mock.patch.object(self.adapter, "safe_delete_mode", False),
            _nb_patch("get_tagged_interface", side_effect=[occupied, self._uncabled_interface()]),
            _cable_patch("cable_connects", return_value=False),
            _cable_patch("create_cable") as mock_create_cable,
            mock.patch.object(diffsync_models.DiffSyncModel, "create") as mock_super,
        ):
            result = Cable.create(adapter=self.adapter, ids=self.IDS, attrs=self.ATTRS)

        self.assertIsNone(result)
        mock_create_cable.assert_not_called()
        mock_super.assert_not_called()

    def test_delete_safe_mode_changes_status_instead_of_removing(self):
        """Safe delete mode tags the Cable and moves it to the safe delete Status."""
        diff_model = self._make_cable_diff()
        nb_cable = mock.MagicMock()

        with (
            mock.patch.object(self.adapter, "safe_delete_mode", True),
            mock.patch.object(Cable, "retrieve_cable", return_value=nb_cable),
            mock.patch.object(Cable, "safe_delete") as mock_safe_delete,
            mock.patch.object(diffsync_models.DiffSyncModel, "delete", return_value="ok"),
        ):
            result = diff_model.delete()

        self.assertEqual(result, "ok")
        nb_cable.delete.assert_not_called()
        mock_safe_delete.assert_called_once_with(
            nb_cable, diffsync_models.SAFE_DELETE_CABLE_STATUS, self.adapter.safe_delete_tag
        )

    def test_delete_removes_the_cable_immediately_when_safe_delete_is_off(self):
        """Cables are deleted inline rather than queued, so a relocated link can claim the Interface."""
        diff_model = self._make_cable_diff()
        nb_cable = mock.MagicMock()

        with (
            mock.patch.object(self.adapter, "safe_delete_mode", False),
            mock.patch.object(Cable, "retrieve_cable", return_value=nb_cable),
            mock.patch.object(Cable, "safe_delete") as mock_safe_delete,
            mock.patch.object(diffsync_models.DiffSyncModel, "delete", return_value="ok"),
        ):
            result = diff_model.delete()

        self.assertEqual(result, "ok")
        nb_cable.delete.assert_called_once()
        # safe_delete is what would have queued it for `sync_complete()` instead.
        mock_safe_delete.assert_not_called()

    def test_delete_is_a_noop_when_the_cable_is_already_gone(self):
        """A Cable removed earlier in the same sync still completes its diffsync bookkeeping."""
        diff_model = self._make_cable_diff()

        with (
            mock.patch.object(Cable, "retrieve_cable", return_value=None),
            mock.patch.object(diffsync_models.DiffSyncModel, "delete", return_value="ok") as mock_super,
        ):
            result = diff_model.delete()

        self.assertEqual(result, "ok")
        mock_super.assert_called_once()
        self.adapter.job.logger.error.assert_not_called()

    def test_update_returns_none_when_the_cable_is_missing(self):
        """An absent Cable is an error on update, since the diff expected it to be there."""
        diff_model = self._make_cable_diff()

        with (
            mock.patch.object(Cable, "retrieve_cable", return_value=None),
            mock.patch.object(diffsync_models.DiffSyncModel, "update") as mock_super,
        ):
            result = diff_model.update({"status": "Planned"})

        self.assertIsNone(result)
        mock_super.assert_not_called()
        self._assert_log_contains(self.adapter.job.logger.error, "dev1:eth0 <-> dev2:eth0")

    def test_update_removes_safe_delete_tag_when_status_returns_to_default(self):
        """A link seen again by IP Fabric loses the safe delete tag it picked up while absent."""
        diff_model = self._make_cable_diff()
        nb_cable = mock.MagicMock()

        with (
            mock.patch.object(Cable, "retrieve_cable", return_value=nb_cable),
            _cable_patch("update_cable_status", return_value=True),
            mock.patch.object(diffsync_models.DiffSyncModel, "update", return_value="ok"),
        ):
            result = diff_model.update({"status": diffsync_models.DEFAULT_CABLE_STATUS})

        self.assertEqual(result, "ok")
        nb_cable.tags.remove.assert_called_once_with(self.adapter.safe_delete_tag)

    def test_update_keeps_safe_delete_tag_for_a_non_default_status(self):
        """Any other Status leaves the tag in place."""
        diff_model = self._make_cable_diff()
        nb_cable = mock.MagicMock()

        with (
            mock.patch.object(Cable, "retrieve_cable", return_value=nb_cable),
            _cable_patch("update_cable_status", return_value=True),
            mock.patch.object(diffsync_models.DiffSyncModel, "update", return_value="ok"),
        ):
            diff_model.update({"status": "Planned"})

        nb_cable.tags.remove.assert_not_called()

    def test_retrieve_cable_rejects_a_cable_to_a_different_peer(self):
        """An Interface cabled somewhere else is not this link, so nothing is returned."""
        diff_model = self._make_cable_diff()
        interface_a = mock.MagicMock()
        interface_a.cable = mock.MagicMock()

        with (
            _nb_patch("get_tagged_interface", side_effect=[interface_a, mock.MagicMock()]),
            _cable_patch("cable_connects", return_value=False),
        ):
            self.assertIsNone(diff_model.retrieve_cable())

    def test_create_returns_none_when_adopting_an_existing_cable_fails(self):
        """If the existing Cable's Status cannot be corrected, the link is not recorded."""
        interface_a = mock.MagicMock()

        with (
            _nb_patch("get_tagged_interface", side_effect=[interface_a, mock.MagicMock()]),
            _cable_patch("cable_connects", return_value=True),
            _cable_patch("update_cable_status", return_value=False),
            mock.patch.object(diffsync_models.DiffSyncModel, "create") as mock_super,
        ):
            result = Cable.create(adapter=self.adapter, ids=self.IDS, attrs=self.ATTRS)

        self.assertIsNone(result)
        mock_super.assert_not_called()

    def test_create_returns_none_when_cable_creation_fails(self):
        """A failed `create_cable` short-circuits without calling super()."""
        with (
            _nb_patch("get_tagged_interface", side_effect=[self._uncabled_interface(), self._uncabled_interface()]),
            _cable_patch("cable_connects", return_value=False),
            _cable_patch("create_cable", return_value=None),
            mock.patch.object(diffsync_models.DiffSyncModel, "create") as mock_super,
        ):
            result = Cable.create(adapter=self.adapter, ids=self.IDS, attrs=self.ATTRS)

        self.assertIsNone(result)
        mock_super.assert_not_called()

    def test_retrieve_cable_by_pk_skips_the_endpoint_walk(self):
        """A model carrying `cable_pk` looks the Cable up directly."""
        diff_model = Cable(**self.IDS, **self.ATTRS, cable_pk=UUID("00000000-0000-0000-0000-00000000abcd"))
        diff_model.adapter = self.adapter
        nb_cable = mock.MagicMock()

        with (
            mock.patch.object(diffsync_models.NautobotCable.objects, "filter") as mock_filter,
            _nb_patch("get_tagged_interface") as mock_get_interface,
        ):
            mock_filter.return_value.select_related.return_value.first.return_value = nb_cable
            result = diff_model.retrieve_cable()

        self.assertIs(result, nb_cable)
        mock_get_interface.assert_not_called()

    def test_retrieve_cable_returns_none_when_an_interface_is_missing(self):
        """Without `cable_pk`, an unresolvable Interface means the Cable cannot be found."""
        diff_model = self._make_cable_diff()

        with _nb_patch("get_tagged_interface", side_effect=[None, None]):
            self.assertIsNone(diff_model.retrieve_cable())

    def test_retrieve_cable_returns_the_matching_cable(self):
        """Without `cable_pk`, the Cable on the A side is returned when it connects both ends."""
        diff_model = self._make_cable_diff()
        interface_a = mock.MagicMock()

        with (
            _nb_patch("get_tagged_interface", side_effect=[interface_a, mock.MagicMock()]),
            _cable_patch("cable_connects", return_value=True),
        ):
            self.assertIs(diff_model.retrieve_cable(), interface_a.cable)

    def test_update_returns_none_when_the_status_update_fails(self):
        """A failed Status update leaves the diffsync model untouched."""
        diff_model = self._make_cable_diff()

        with (
            mock.patch.object(Cable, "retrieve_cable", return_value=mock.MagicMock()),
            _cable_patch("update_cable_status", return_value=False),
            mock.patch.object(diffsync_models.DiffSyncModel, "update") as mock_super,
        ):
            result = diff_model.update({"status": "Planned"})

        self.assertIsNone(result)
        mock_super.assert_not_called()

    def test_delete_returns_none_when_removal_fails(self):
        """A Cable that cannot be removed is reported and the model is not marked deleted."""
        diff_model = self._make_cable_diff()
        nb_cable = mock.MagicMock()
        nb_cable.delete.side_effect = diffsync_models.ProtectedError("protected", set())

        with (
            mock.patch.object(self.adapter, "safe_delete_mode", False),
            mock.patch.object(Cable, "retrieve_cable", return_value=nb_cable),
            mock.patch.object(diffsync_models.DiffSyncModel, "delete") as mock_super,
        ):
            result = diff_model.delete()

        self.assertIsNone(result)
        mock_super.assert_not_called()
        self.adapter.job.logger.error.assert_called_once()


class TestDeferredChangeLoggingCoverage(SimpleTestCase):
    """Every model operation that writes defers its change log, which `DiffSyncExtras` applies."""

    def test_every_write_operation_of_every_model_defers_its_change_log(self):
        models = DiffSyncExtras.__subclasses__()
        self.assertTrue(models, "No DiffSyncExtras subclasses found, so this test proves nothing.")
        for model in models:
            for name in WRITE_OPERATIONS:
                if name in model.__dict__:
                    with self.subTest(model=model.__name__, operation=name):
                        self.assertTrue(getattr(getattr(model, name), "defers_change_logging", False))

    def test_a_new_model_is_covered_and_keeps_its_fields(self):
        class Widget(DiffSyncExtras):
            """A model defined after the integration's own, as a new one would be."""

            _modelname = "widget"
            _identifiers = ("name",)
            _attributes = ("colour",)

            name: str
            colour: str = "red"

            @classmethod
            def create(cls, adapter, ids, attrs):
                return "created"

            def update(self, attrs):
                return "updated"

        self.assertTrue(getattr(Widget.create, "defers_change_logging", False))
        self.assertTrue(getattr(Widget.update, "defers_change_logging", False))
        self.assertTrue({"name", "colour"} <= set(Widget.model_fields))
        self.assertEqual(Widget(name="a").colour, "red")

        entered = []

        @contextlib.contextmanager
        def recording_deferral():
            entered.append(True)
            yield

        with mock.patch.object(diffsync_models.tonb_nbutils, "deferred_change_logging", recording_deferral):
            self.assertEqual(Widget.create(None, {"name": "a"}, {}), "created")
            self.assertEqual(Widget(name="a").update({}), "updated")
        self.assertEqual(entered, [True, True])

    def test_a_model_that_is_not_batched_writes_the_queue_before_each_operation(self):
        class Gadget(DiffSyncExtras):
            """A model written object by object."""

            _modelname = "gadget"
            _identifiers = ("name",)
            batched = False

            name: str

            @classmethod
            def create(cls, adapter, ids, attrs):
                return adapter.flush_pending_writes.call_count

            def delete(self):
                return self.adapter.flush_pending_writes.call_count

        adapter = DiffSyncModelAdapters()
        adapter.pending = mock.MagicMock()
        adapter.flush_pending_writes = mock.MagicMock()
        self.assertEqual(Gadget.create(adapter=adapter, ids={"name": "a"}, attrs={}), 1)
        self.assertEqual(Gadget(name="a", adapter=adapter).delete(), 2)
        adapter.pending = None
        self.assertEqual(Gadget.create(adapter, {"name": "b"}, {}), 2)

    def test_cables_console_server_ports_inventory_items_prefix_vlans_and_host_addresses_are_written_object_by_object(
        self,
    ):
        self.assertEqual(
            sorted(
                model.__name__
                for model in DiffSyncExtras.__subclasses__()
                if not model.batched and model.__module__ == diffsync_models.__name__
            ),
            ["Cable", "ConsoleServerPort", "HostAddress", "InventoryItem", "PrefixVlan"],
        )


class _Site(DiffSyncModel):
    """Stands in for the Location a VLAN hangs under, which is all the diff needs of one."""

    _modelname = "site"
    _identifiers = ("name",)
    _children = {"vlan": "vlans"}

    name: str
    vlans: List[str] = []


class _VlanAdapter(Adapter):
    """A Location with its VLANs beneath it, which is the shape both real adapters build.

    The nesting matters: DiffSync keys the diff tree by shortname, so a VLAN ID only has to be
    unique within its Location rather than across the whole run.
    """

    site = _Site
    vlan = Vlan
    top_level = ["site"]


class TestVlanIdentity(SimpleTestCase):
    """What a VLAN is identified by, which is what decides whether a change reads as an update."""

    @staticmethod
    def _adapter(sites, vlans):
        adapter = _VlanAdapter()
        by_name = {}
        for name in sites:
            site = _Site(name=name)
            adapter.add(site)
            by_name[name] = site
        for kwargs in vlans:
            vlan = Vlan(**kwargs)
            adapter.add(vlan)
            by_name[kwargs["location"]].add_child(vlan)
        return adapter

    def _diff(self, before, after, sites=("site1",)):
        """Return the summary of syncing `before` towards `after`, both given as Vlan kwargs."""
        target = self._adapter(sites, before)
        source = self._adapter(sites, after)
        return target.diff_from(source).summary()

    def test_a_rename_is_an_update(self):
        """The VLAN ID persists across a rename, so the name changing is a change to one VLAN."""
        summary = self._diff(
            [{"name": "old-name", "vid": 10, "status": "Active", "location": "site1"}],
            [{"name": "new-name", "vid": 10, "status": "Active", "location": "site1"}],
        )

        self.assertEqual(summary["update"], 1)
        self.assertEqual((summary["create"], summary["delete"]), (0, 0))

    def test_a_different_vlan_id_is_its_own_vlan(self):
        """Identity still has to separate two VLANs, or a second one would read as a rename."""
        summary = self._diff(
            [{"name": "same-name", "vid": 10, "status": "Active", "location": "site1"}],
            [{"name": "same-name", "vid": 20, "status": "Active", "location": "site1"}],
        )

        self.assertEqual((summary["create"], summary["delete"]), (1, 1))

    def test_the_same_vlan_id_at_another_location_is_its_own_vlan(self):
        """IP Fabric reports VLANs per site, and Nautobot assigns them per Location."""
        summary = self._diff(
            [{"name": "users", "vid": 10, "status": "Active", "location": "site1"}],
            [{"name": "users", "vid": 10, "status": "Active", "location": "site2"}],
            sites=("site1", "site2"),
        )

        self.assertEqual((summary["create"], summary["delete"]), (1, 1))
        self.assertEqual(summary["update"], 0)
