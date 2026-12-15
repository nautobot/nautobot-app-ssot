"""Per object type controls over what a sync covers.

A job registers each object type it can synchronize once, as a `SyncableObject`, in a
`SyncScopeRegistry`. The job form, the resolved scope a run works from, and the administrative deny
list are all derived from that single registration. The IP Fabric integration
(`nautobot_ssot.integrations.ipfabric.sync_scope`) is the reference user.

Two rules make the toggles safe to act on:

* A toggle must gate **both** adapters. Loading an object type from Nautobot but not from the other
  system makes every existing record look absent from the source, which a sync would then delete.
* A type whose parent is disabled is disabled with it, because it has nothing to attach to. The
  `requires` field records those edges and `SyncScope` closes over them.
"""

from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, Iterator, List, Mapping, Tuple

from nautobot.apps.jobs import BooleanVar


@dataclass(frozen=True)
class SyncableObject:
    """An object type whose synchronization can be turned on and off independently."""

    # Each field is assigned so that its line runs on every Python. CI runs the tests on Python 3.14, where a
    # bare annotation runs no code, but builds the coverage report on an older Python, which counts it as a
    # statement, so a bare annotation shows as never run. `field()` with no default keeps the field required.
    key: str = field()
    label: str = field()
    description: str = field()
    default: bool = field()
    requires: Tuple[str, ...] = field(default=())

    @property
    def field_name(self) -> str:
        """Name of the job form field and of the job keyword argument."""
        return f"sync_{self.key}"


def validate_registry(syncables: Iterable[SyncableObject]) -> Dict[str, SyncableObject]:
    """Index the registry by key, rejecting a registration that could never work.

    A duplicate key would collapse two object types into one form field, and a `requires` entry
    naming an unregistered type would never be satisfied, silently disabling whatever declared it.
    Both are mistakes worth failing at import rather than at sync time.
    """
    by_key: Dict[str, SyncableObject] = {}
    for syncable in syncables:
        if syncable.key in by_key:
            raise ValueError(f"Duplicate object type {syncable.key!r}")
        by_key[syncable.key] = syncable
    for syncable in by_key.values():
        for required in syncable.requires:
            if required not in by_key:
                raise ValueError(f"{syncable.key!r} requires unknown object type {required!r}")
    return by_key


class SyncScopeRegistry:
    """The object types one job can turn on and off, and the settings that tune them."""

    def __init__(
        self,
        syncables: Iterable[SyncableObject],
        *,
        settings: Callable[[], Mapping],
        setting_prefix: str,
        disabled_setting: str,
    ):
        """Validate and hold the registrations.

        Args:
            syncables: The object types, in the order they appear on the job form.
            settings: Returns the app settings; called on every read, so a settings change applies.
            setting_prefix: `<setting_prefix><key>` overrides an object type's default selection.
            disabled_setting: Settings key listing the object types that may not be selected at all.
        """
        self.syncables: Tuple[SyncableObject, ...] = tuple(syncables)
        self._by_key = validate_registry(self.syncables)
        self._settings = settings
        self.setting_prefix = setting_prefix
        self.disabled_setting = disabled_setting

    def setting_name(self, syncable: SyncableObject) -> str:
        """Settings key that overrides this object type's default selection."""
        return f"{self.setting_prefix}{syncable.key}"

    def default_selection(self, syncable: SyncableObject) -> bool:
        """Return the default form selection, which the app settings may override."""
        return bool(self._settings().get(self.setting_name(syncable), syncable.default))

    def form_field(self, syncable: SyncableObject) -> BooleanVar:
        """Return the job form field for this object type."""
        description = syncable.description
        if syncable.requires:
            required = " and ".join(f"'{key}'" for key in syncable.requires)
            verb = "is" if len(syncable.requires) == 1 else "are"
            description = f"{description} Skipped unless {required} {verb} also selected."
        return BooleanVar(default=self.default_selection(syncable), label=syncable.label, description=description)

    def is_registered(self, key: str) -> bool:
        """Return whether the named object type has a scope toggle at all."""
        return key in self._by_key

    def disabled_keys(self) -> Tuple[str, ...]:
        """Return the object types an administrator has denied for this Nautobot instance."""
        configured = self._settings().get(self.disabled_setting) or ()
        if isinstance(configured, str):
            # A single name given as a string would otherwise be read one character at a time and deny nothing.
            configured = (configured,)
        return tuple(key for key in configured if key in self._by_key)

    def selectable_objects(self) -> Tuple[SyncableObject, ...]:
        """Return the object types that may appear on the job form."""
        denied = self.disabled_keys()
        return tuple(syncable for syncable in self.syncables if syncable.key not in denied)

    def form_fields(self) -> Dict[str, BooleanVar]:
        """Return the job form fields for every selectable object type."""
        return {syncable.field_name: self.form_field(syncable) for syncable in self.selectable_objects()}

    def field_order(self) -> Tuple[str, ...]:
        """Return the job form field names, for `Meta.field_order`.

        Names every registered object type rather than only the selectable ones, so that ordering does
        not depend on settings. Django's `order_fields` ignores names it does not find.
        """
        return tuple(syncable.field_name for syncable in self.syncables)

    def scope(self, enabled: Iterable[str]) -> "SyncScope":
        """Build a scope from the object types selected."""
        return SyncScope(self, enabled)

    def scope_from_job_kwargs(self, kwargs: Mapping) -> "SyncScope":
        """Build a scope from a job's keyword arguments.

        An object type missing from `kwargs`, or passed as `None`, falls back to its default, so that a
        job run through the API or a scheduled run created before a new object type existed still
        behaves as the form would have.
        """
        enabled = []
        for syncable in self.syncables:
            selected = kwargs.get(syncable.field_name)
            if self.default_selection(syncable) if selected is None else selected:
                enabled.append(syncable.key)
        return self.scope(enabled)


class SyncScope:
    """The object types one run of the sync covers.

    Resolved once from the submitted job form, then read by both adapters so that they cannot
    disagree about what is in scope. Attribute access mirrors the registry, so `scope.cables` reads
    the same as the form field it came from.
    """

    def __init__(self, registry: SyncScopeRegistry, enabled: Iterable[str]):
        """Build a scope from the object types selected, closing over `requires` and the deny list."""
        self._registry = registry
        self._enabled = {key for key in enabled if registry.is_registered(key)}
        self._denied_by_settings = set(registry.disabled_keys()) & self._enabled
        self._enabled -= self._denied_by_settings
        self._disabled_by_parent = self._close_over_requirements()

    def _close_over_requirements(self) -> Dict[str, Tuple[str, ...]]:
        """Drop every object type whose requirements are not met, repeating until nothing changes.

        Iterates rather than walking the graph once so that a chain collapses in full: turning a
        parent off has to take its children with it, and their children with those.
        """
        dropped: Dict[str, Tuple[str, ...]] = {}
        while True:
            newly_dropped = {
                syncable.key: unmet
                for syncable in self._registry.syncables
                if syncable.key in self._enabled
                and (unmet := tuple(key for key in syncable.requires if key not in self._enabled))
            }
            if not newly_dropped:
                return dropped
            self._enabled -= set(newly_dropped)
            dropped.update(newly_dropped)

    def is_enabled(self, key: str) -> bool:
        """Return whether the named object type is in scope."""
        return key in self._enabled

    def covers(self, key: str) -> bool:
        """Return whether this run syncs the named object type at all; a type with no toggle always is."""
        return not self._registry.is_registered(key) or key in self._enabled

    def __getattr__(self, name: str) -> bool:
        """Expose each registered object type as an attribute, for a key known at author time."""
        # Read through `__dict__`: `self._registry` would call back in here before `__init__` sets it.
        registry = self.__dict__.get("_registry")
        if registry is not None and registry.is_registered(name):
            return self.is_enabled(name)
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")

    def __iter__(self) -> Iterator[str]:
        """Iterate the object types in scope, in registration order."""
        return (syncable.key for syncable in self._registry.syncables if syncable.key in self._enabled)

    def __repr__(self) -> str:
        """Return a representation naming the object types in scope."""
        return f"{type(self).__name__}({', '.join(self) or 'nothing'})"

    def describe(self) -> str:
        """Return a one line summary of what is in scope, for the job log."""
        return ", ".join(f"{syncable.key}: {self.is_enabled(syncable.key)}" for syncable in self._registry.syncables)

    def explanations(self) -> List[str]:
        """Return a message for each object type dropped for a reason the operator did not choose.

        A selection silently doing nothing is the failure worth reporting: an operator who ticked a
        type and got nothing should be told which other type decided that.
        """
        messages = []
        for key in sorted(self._denied_by_settings):
            messages.append(
                f"Not syncing '{key}' as it is disabled for this Nautobot instance by the "
                f"'{self._registry.disabled_setting}' setting."
            )
        for key, unmet in sorted(self._disabled_by_parent.items()):
            required = ", ".join(f"'{name}'" for name in unmet)
            messages.append(f"Not syncing '{key}' as it requires {required}, which is not in scope.")
        return messages
