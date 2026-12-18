# pylint: disable=protected-access
"""Base Job classes for sync workers."""

import functools
import json
import logging
import threading
import traceback
import tracemalloc
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import timedelta
from time import perf_counter
from typing import Iterable, Optional

import structlog
from celery.utils.log import get_logger

# pylint-django doesn't understand classproperty, and complains unnecessarily. We disable this specific warning:
# pylint: disable=no-self-argument
from diffsync.enum import DiffSyncFlags
from django.conf import settings
from django.db import connections
from django.db.utils import OperationalError
from django.utils import timezone
from django.utils.functional import classproperty
from nautobot.extras.jobs import BooleanVar, DryRunVar, Job
from nautobot.extras.models import JobLogEntry, JobResult

from nautobot_ssot.choices import SyncLogEntryActionChoices
from nautobot_ssot.contrib.adapter import NautobotAdapter
from nautobot_ssot.contrib.component_creation import SkipAutoComponentCreation
from nautobot_ssot.models import BaseModel, Sync, SyncLogEntry
from nautobot_ssot.utils.branding import nautobot_logo, nautobot_name


def elapsed(start: float, end: float) -> timedelta:
    """Return the time between two `time.perf_counter()` readings.

    `perf_counter()` is used for durations instead of `datetime.now()` because it is not affected by changes to the
    system clock, and unlike `time.process_time()` it counts time spent waiting on remote systems and the database.

    Args:
        start (float): The earlier `perf_counter()` reading.
        end (float): The later `perf_counter()` reading.

    Returns:
        timedelta: The time between the two readings.
    """
    return timedelta(seconds=end - start)


def _maybe_suppress_auto_component_creation(func):
    """Wrap a ``sync_data``-style method to honour the ``skip_auto_component_creation`` opt-in.

    The wrapped method runs inside a :class:`SkipAutoComponentCreation` context when either:

    * the instance's ``skip_auto_component_creation`` class attribute is ``True``, or
    * ``PLUGINS_CONFIG["nautobot_ssot"]["skip_auto_component_creation"]`` is ``True``.

    Either source set to ``True`` opts in (OR semantics). When neither is set the wrapped method
    runs unchanged, preserving historical behaviour. When the upstream
    :class:`nautobot.apps.dcim.SkipAutoComponentCreation` extension point is unavailable in this
    Nautobot installation the context manager logs a one-shot warning and is a no-op.
    """

    @functools.wraps(func)
    def wrapper(self, *args, **kwargs):
        suppress = bool(getattr(self, "skip_auto_component_creation", False)) or settings.PLUGINS_CONFIG.get(
            "nautobot_ssot", {}
        ).get("skip_auto_component_creation", False)
        if suppress:
            self.logger.info(
                "skip_auto_component_creation=True: Nautobot Device/Module automatic component "
                "instantiation will be suppressed for the duration of this sync."
            )
            with SkipAutoComponentCreation():
                return func(self, *args, **kwargs)
        return func(self, *args, **kwargs)

    return wrapper


DataMapping = namedtuple("DataMapping", ["source_name", "source_url", "target_name", "target_url"])
"""Entry in the list returned by a job's data_mappings() API.

The idea here is to provide insight into how various classes of data are mapped between Nautobot
and the other system acting as data source/target.

* source_name: Name of a data class (device, location, vlan, etc.) provided by the data source.
* source_url: URL (if any) to hyperlink for this source_name in the UI.
              Can be used, for example, to link to the Nautobot list view for this data class.
* target_name: Name of a data class on the data target that corresponds to the source data.
* target_url: URL (if any) to hyperlink the target_name.
"""


class ThreadLogHandler(logging.Handler):
    """Handler that collects log records for later processing in parallel adapter loading."""

    def __init__(self, job_logger_name, thread_id):
        """Initialize the thread log handler.

        Args:
            job_logger_name: Name of the job logger to capture logs from.
            thread_id: ID of the thread that owns this handler.
        """
        super().__init__()
        self.records = []
        self.job_logger_name = job_logger_name
        self.thread_id = thread_id  # Store the thread ID that owns this handler
        # List of logger names to exclude (noisy third-party libraries)
        self.excluded_loggers = [
            "urllib3",
            "requests",
            "httpcore",
            "httpx",
            "asyncio",
            "django.db.backends",  # SQL query logs
        ]

    def emit(self, record):
        """Store the log record if it's relevant to the job and from this thread."""
        # Only capture logs from the thread that owns this handler
        current_thread_id = threading.get_ident()
        if current_thread_id != self.thread_id:
            return  # This log is from a different thread, ignore it

        # Skip DEBUG level logs from excluded loggers
        if record.levelno == logging.DEBUG:
            logger_name = record.name
            # Check if this logger is in our exclusion list
            for excluded in self.excluded_loggers:
                if logger_name.startswith(excluded):
                    return  # Skip this log record

        # Capture logs from:
        # 1. The job logger (exact match)
        # 2. Nautobot loggers (any level)
        # 3. Nautobot SSOT loggers (any level)
        # 4. Any INFO level or above logs (to catch important messages from other sources)
        if (
            record.name == self.job_logger_name
            or record.name.startswith("nautobot")
            or record.name.startswith("nautobot_ssot")
            or record.levelno >= logging.INFO
        ):
            self.records.append(record)


class DataSyncBaseJob(Job):  # pylint: disable=too-many-instance-attributes
    """Common base class for data synchronization jobs.

    Works mostly as per the BaseJob API, with the following changes:

    - Concrete subclasses are responsible for implementing `self.sync_data()` (or related hooks), **not** `self.run()`.
    - The `run()` method uses `*args` and `**kwargs` in its signature to minimize impact when additional Job
      variables are added to the base class in future releases. Subclasses that override `run()` to add their own
      job variables should pull any needed arguments from the `kwargs` dictionary, then pass `*args` and
      `**kwargs` through to `super().run()`.
    - Subclasses may optionally define any Meta field supported by Jobs, as well as the following:
      - `dryrun_default` - defaults to True if unspecified
      - `data_source` and `data_target` as labels (by default, will use the `name` and/or "Nautobot" as appropriate,
        or the name set by Nautobot's `BRANDING_TITLE`)
      - `data_source_icon` and `data_target_icon`
      - `skip_auto_component_creation` - if True, Nautobot's automatic Device/Module component
        instantiation is suppressed for the duration of `sync_data()`. Defaults to False. Can
        also be enabled globally via `PLUGINS_CONFIG["nautobot_ssot"]["skip_auto_component_creation"]`;
        either source set to True opts in. Requires a Nautobot version that ships
        `nautobot.apps.dcim.SkipAutoComponentCreation`; on older Nautobot versions the opt-in
        is a no-op and a one-shot warning is logged.
      - `save_diff` - if False, the consolidated diff is not stored on the Sync record of a real sync. The
        diff is still calculated and used for the sync, and the changes to each object are recorded in the
        sync logs. A dry run still stores the diff, because a dry run doesn't write sync logs.
        Defaults to True.
    """

    # Opt-in: suppress Nautobot's automatic Device/Module component instantiation during sync_data().
    # Resolved together with the PLUGINS_CONFIG setting of the same name (OR semantics) by the
    # _maybe_suppress_auto_component_creation decorator applied to sync_data().
    skip_auto_component_creation: bool = False

    # Set to False to skip storing the consolidated diff on the Sync record of a real sync, e.g. for very large syncs.
    save_diff: bool = True

    dryrun = DryRunVar(
        description="Perform a dry-run, making no actual changes to Nautobot data.",
        default=True,
    )
    memory_profiling = BooleanVar(description="Perform a memory profiling analysis.", default=False)
    parallel_loading = BooleanVar(
        description="Load source and target adapters in parallel for improved performance.",
        default=False,
    )

    def load_source_adapter(self):
        """Method to instantiate and load the SOURCE adapter into `self.source_adapter`.

        Relevant available instance attributes include:

        - self.job_result (as per Job API)
        """
        raise NotImplementedError

    def load_target_adapter(self):
        """Method to instantiate and load the TARGET adapter into `self.target_adapter`.

        Relevant available instance attributes include:

        - self.job_result (as per Job API)
        """
        raise NotImplementedError

    def calculate_diff(self):
        """Method to calculate the difference from SOURCE to TARGET adapter and store in `self.diff`.

        The diff is also stored on `self.sync.diff`, unless `save_diff` is False and this isn't a dry run.

        This is a generic implementation that you could overwrite completely in your custom logic.
        """
        if self.source_adapter is not None and self.target_adapter is not None:
            self.diff = self.source_adapter.diff_to(self.target_adapter, flags=self.diffsync_flags)
            self.sync.diff = {}
            summary = self.diff.summary()
            self.sync.summary = summary
            self.sync.save()
            # A dry run doesn't write sync logs, so the stored diff is its only record of the changes to each object.
            if self.save_diff or self.sync.dry_run:
                try:
                    self.sync.diff = self.diff.dict()
                    self.sync.save()
                except OperationalError:
                    self.logger.warning("Unable to save JSON diff to the database; likely the diff is too large.")
                    self.sync.refresh_from_db()
            else:
                self.logger.info("Not saving the diff to the database because save_diff is False on this job.")
            # Log the summary as JSON so that log tooling can parse it. `default=str` turns any value that JSON
            # cannot encode into a string, so a custom Diff class with such a value does not fail the sync.
            self.logger.info(json.dumps(summary, default=str))
        else:
            self.logger.warning("Not both adapters were properly initialized prior to diff calculation.")

    def execute_sync(self):
        """Method to synchronize the difference from `self.diff`, from SOURCE to TARGET adapter.

        This is a generic implementation that you could overwrite completely in your custom logic.
        """
        if self.source_adapter is not None and self.target_adapter is not None:
            # Reuse the diff from calculate_diff() rather than recomputing it. If self.diff is None
            # (e.g. a subclass overrode calculate_diff without setting it), diffsync recomputes it.
            self.source_adapter.sync_to(self.target_adapter, flags=self.diffsync_flags, diff=self.diff)
        else:
            self.logger.warning("Not both adapters were properly initialized prior to synchronization.")

    def _load_adapter_parallel(self, adapter_type):
        """Load an adapter in a separate thread using ThreadedAdapterLoader.

        Args:
            adapter_type: Either "source" or "target" to specify which adapter to load.

        Returns:
            tuple: (adapter_type, adapter, error, log_records, duration)
        """
        loader = ThreadedAdapterLoader(
            adapter=adapter_type,
            job=self,
            job_result=self.job_result,
            log_level=logging.DEBUG,
        )

        try:
            adapter = loader.load()
            return (adapter_type, adapter, None, loader.log_handler.records, loader.duration)
        except Exception as error:  # pylint: disable=broad-except
            return (adapter_type, None, error, loader.log_handler.records, loader.duration)

    def _load_source_adapter_parallel(self):
        """Load source adapter in a separate thread.

        Returns:
            tuple: (adapter_type, adapter, error, log_records, duration)
        """
        return self._load_adapter_parallel("source")

    def _load_target_adapter_parallel(self):
        """Load target adapter in a separate thread.

        Returns:
            tuple: (adapter_type, adapter, error, log_records, duration)
        """
        return self._load_adapter_parallel("target")

    def _load_adapters_parallel(self):  # pylint: disable=too-many-locals,too-many-branches,too-many-statements
        """Load source and target adapters in parallel using ThreadPoolExecutor.

        Returns:
            tuple: (source_adapter, target_adapter, source_duration, target_duration) after both have been loaded
        """
        source_adapter = None
        target_adapter = None
        source_error = None
        target_error = None

        # Store reference needed for logger setup in threads
        job_result = self.job_result

        source_log_records = []
        target_log_records = []
        source_duration = None
        target_duration = None

        with ThreadPoolExecutor(max_workers=2) as executor:
            # Submit both adapter loading tasks
            future_to_adapter = {
                executor.submit(self._load_source_adapter_parallel): "source",
                executor.submit(self._load_target_adapter_parallel): "target",
            }

            # Wait for both to complete
            for future in as_completed(future_to_adapter):
                adapter_type, adapter, error, log_records, duration = future.result()
                if error:
                    if adapter_type == "source":
                        source_error = error
                        source_log_records = log_records
                        source_duration = duration
                    else:
                        target_error = error
                        target_log_records = log_records
                        target_duration = duration
                else:
                    if adapter_type == "source":
                        source_adapter = adapter
                        self.source_adapter = adapter  # Ensure it's set on self
                        source_log_records = log_records
                        source_duration = duration
                    else:
                        target_adapter = adapter
                        self.target_adapter = adapter  # Ensure it's set on self
                        target_log_records = log_records
                        target_duration = duration

        # Create JobLogEntry objects for all captured log messages
        # This ensures logs from threads are visible in the Job Results
        # Merge source and target logs by timestamp to show interleaved execution

        def create_job_log_entry(record, adapter_type):
            """Create a single JobLogEntry object from a log record."""
            # Map logging levels to appropriate log levels for JobLogEntry
            if record.levelno >= logging.ERROR:
                log_level = "error"
            elif record.levelno >= logging.WARNING:
                log_level = "warning"
            elif record.levelno >= logging.INFO:
                log_level = "info"
            else:
                log_level = "debug"

            # Format the message
            message = record.getMessage()
            if record.exc_info:
                # Include exception information if present
                message += "\n" + "".join(traceback.format_exception(*record.exc_info))

            # Use the custom grouping from the log record's extra dict if present,
            # falling back to adapter_type ("source"/"target") when not set.
            custom_grouping = record.__dict__.get("grouping")
            if custom_grouping:
                grouping = f"{custom_grouping} ({adapter_type})"
            else:
                grouping = adapter_type

            # Note: JobLogEntry fields may vary by Nautobot version, using common fields
            JobLogEntry.objects.create(
                job_result=job_result,
                log_level=log_level,
                message=message,
                grouping=grouping,
            )

        # Merge source and target logs by timestamp to show interleaved execution
        # Tag each record with its adapter type before merging
        all_log_records = []
        for record in source_log_records:
            all_log_records.append((record.created, "source", record))
        for record in target_log_records:
            all_log_records.append((record.created, "target", record))

        # Remove duplicates based on message and timestamp
        seen_messages = set()
        unique_records = []
        for timestamp, adapter_type, record in all_log_records:
            # Create a unique key for the message
            message_key = (record.getMessage(), timestamp)
            if message_key not in seen_messages:
                seen_messages.add(message_key)
                unique_records.append((timestamp, adapter_type, record))

        # Sort by timestamp to show chronological order (interleaved execution)
        unique_records.sort(key=lambda x: x[0])

        # Create JobLogEntry objects in chronological order
        for timestamp, adapter_type, record in unique_records:
            create_job_log_entry(record, adapter_type)

        # Log timing messages for each adapter to match sequential loading format
        # Create JobLogEntry objects explicitly to ensure they're stored in the database
        if source_adapter is not None and source_duration is not None:
            # Log using logger to match sequential loading behavior
            message = f"Source Load Time from {source_adapter}: {source_duration}"
            self.logger.info(message)

        if target_adapter is not None and target_duration is not None:
            # Log using logger to match sequential loading behavior
            message = f"Target Load Time from {target_adapter}: {target_duration}"
            self.logger.info(message)

        # Raise errors if any occurred
        if source_error:
            raise source_error
        if target_error:
            raise target_error

        return source_adapter, target_adapter, source_duration, target_duration

    @_maybe_suppress_auto_component_creation
    def sync_data(self, memory_profiling):  # pylint: disable=too-many-statements,too-many-locals,too-many-branches
        """Method to load data from adapters, calculate diffs and sync (if not dry-run).

        It is composed by 4 methods:
        - self.load_source_adapter: instantiates the source adapter (self.source_adapter) and loads its data
        - self.load_target_adapter: instantiates the target adapter (self.target_adapter) and loads its data
        - self.calculate_diff: generates the diff from source to target adapter and stores it in self.diff
        - self.execute_sync: if not dry-run, uses the self.diff to synchronize from source to target

        This is a generic implementation that you could overwrite completely in you custom logic.
        Available instance attributes include:

        - self.sync       (Sync instance tracking this job execution)
        - self.job_result (as per Job API)
        """

        def format_size(size):  # pylint: disable=inconsistent-return-statements
            """Format a size in bytes to a human-readable string. Borrowed from stdlib tracemalloc."""
            for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
                if abs(size) < 100 and unit != "B":
                    # 3 digits (xx.x UNIT)
                    return "%.1f %s" % (  # pylint: disable=consider-using-f-string
                        size,
                        unit,
                    )
                if abs(size) < 10 * 1024 or unit == "TiB":
                    # 4 or 5 digits (xxxx UNIT)
                    return "%.0f %s" % (  # pylint: disable=consider-using-f-string
                        size,
                        unit,
                    )
                size /= 1024

        def record_memory_trace(step: str):
            """Helper function to record memory usage and reset tracemalloc stats."""
            memory_final, memory_peak = tracemalloc.get_traced_memory()
            setattr(self.sync, f"{step}_memory_final", memory_final)
            setattr(self.sync, f"{step}_memory_peak", memory_peak)
            self.sync.save()
            self.logger.info(
                "Traced memory for %s (Final, Peak): %s, %s",
                step,
                format_size(memory_final),
                format_size(memory_peak),
            )
            tracemalloc.clear_traces()

        if not self.sync:
            return

        if memory_profiling:
            tracemalloc.start()

        start_time = perf_counter()

        # Initialize variables for timing
        adapter_load_end_time = None
        load_target_adapter_time = None

        if self.parallel_loading:
            self.logger.info("Loading source and target adapters in parallel...")
            try:
                _, _, source_duration, target_duration = self._load_adapters_parallel()
                adapter_load_end_time = perf_counter()
                # In parallel mode, both adapters run concurrently, so the total time
                # is the maximum of the two individual durations
                # Store the same value (total parallel time) for both to match test expectations
                if source_duration is not None and target_duration is not None:
                    parallel_duration = max(source_duration, target_duration)
                    self.sync.source_load_time = parallel_duration
                    self.sync.target_load_time = parallel_duration
                elif source_duration is not None:
                    self.sync.source_load_time = source_duration
                    self.sync.target_load_time = source_duration
                elif target_duration is not None:
                    self.sync.source_load_time = target_duration
                    self.sync.target_load_time = target_duration
                self.sync.save()
                if memory_profiling:
                    # Record memory after both adapters are loaded
                    record_memory_trace("parallel_load")
            except Exception as error:
                self.logger.error("Error during parallel adapter loading: %s", error)
                raise
        else:
            # Sequential loading (original behavior)
            self.logger.info("Loading current data from source adapter...")
            self.load_source_adapter()
            load_source_adapter_time = perf_counter()
            self.sync.source_load_time = elapsed(start_time, load_source_adapter_time)
            self.sync.save()
            self.logger.info(
                "Source Load Time from %s: %s",
                self.source_adapter,
                self.sync.source_load_time,
            )
            if memory_profiling:
                record_memory_trace("source_load")

            self.logger.info("Loading current data from target adapter...")
            self.load_target_adapter()
            load_target_adapter_time = perf_counter()
            adapter_load_end_time = load_target_adapter_time
            self.sync.target_load_time = elapsed(load_source_adapter_time, load_target_adapter_time)
            self.sync.save()
            self.logger.info(
                "Target Load Time from %s: %s",
                self.target_adapter,
                self.sync.target_load_time,
            )
            if memory_profiling:
                record_memory_trace("target_load")

        # Check if the adapter is an instance of NautobotAdapter to determine if it's a contrib implementation,
        # in which case we should create the required MetadataType object.
        if self.__class__.__name__ in settings.PLUGINS_CONFIG.get("nautobot_ssot", {}).get(
            "enable_metadata_for", []
        ) and isinstance(self.target_adapter, NautobotAdapter):
            self.target_adapter.get_or_create_metadatatype()

        # Sorting relationships must be done before calculating diffs.
        # NOTE: Disabled for the time being due to ongoing issues.
        # sort_relationships(self.source_adapter, self.target_adapter)

        self.logger.info("Calculating diffs...")
        self.calculate_diff()
        calculate_diff_time = perf_counter()
        self.sync.diff_time = elapsed(adapter_load_end_time, calculate_diff_time)
        self.sync.save()
        self.logger.info("Diff Calculation Time: %s", self.sync.diff_time)
        if memory_profiling:
            record_memory_trace("diff")

        if self.sync.dry_run:
            self.logger.info("As `dryrun` is set, skipping the actual data sync.")
        else:
            self.logger.info("Syncing from %s to %s...", self.source_adapter, self.target_adapter)
            self.execute_sync()
            execute_sync_time = perf_counter()
            self.sync.sync_time = elapsed(calculate_diff_time, execute_sync_time)
            self.sync.save()
            self.logger.info("Sync complete")
            self.logger.info("Sync Time: %s", self.sync.sync_time)
            if memory_profiling:
                record_memory_trace("sync")

    def lookup_object(  # pylint: disable=unused-argument
        self,
        model_name,
        unique_id,
    ) -> Optional[BaseModel]:
        """Look up the Nautobot record, if any, identified by the args.

        Optional helper method used to build more detailed/accurate SyncLogEntry records from DiffSync logs.

        Args:
            model_name (str): DiffSyncModel class name or similar class/model label.
            unique_id (str): DiffSyncModel unique_id or similar unique identifier.

        Returns:
            Optional[BaseModel]: Nautobot model instance, or None
        """
        return None

    @classmethod
    def data_mappings(cls) -> Iterable[DataMapping]:
        """List the data mappings involved in this sync job."""
        return []

    @classmethod
    def config_information(cls):
        """Return a dict of user-facing configuration information {property: value}.

        Note that this will be rendered 'as-is' in the UI, so as a general practice this
        should NOT include sensitive information such as passwords!
        """
        return {}

    def sync_log(  # pylint: disable=too-many-arguments
        self,
        action,
        status,
        message="",
        diff=None,
        synced_object=None,
        object_repr="",
    ):
        """Log a action message as a SyncLogEntry."""
        if synced_object and not object_repr:
            object_repr = repr(synced_object)

        SyncLogEntry.objects.create(
            sync=self.sync,
            action=action,
            status=status,
            message=message,
            diff=diff,
            synced_object=synced_object,
            object_repr=object_repr,
        )

    def _structlog_to_sync_log_entry(self, _logger, _log_method, event_dict):
        """Capture certain structlog messages from DiffSync into the Nautobot database."""
        if all(key in event_dict for key in ("src", "dst", "action", "model", "unique_id", "diffs", "status")):
            # The DiffSync log gives us a model name (string) and unique_id (string).
            # Try to look up the actual Nautobot object that this describes.
            synced_object = self.lookup_object(  # pylint: disable=assignment-from-none
                event_dict["model"], event_dict["unique_id"]
            )
            object_repr = repr(synced_object) if synced_object else f"{event_dict['model']} {event_dict['unique_id']}"
            self.sync_log(
                action=event_dict["action"] or SyncLogEntryActionChoices.ACTION_NO_CHANGE,
                diff=event_dict["diffs"] if event_dict["action"] else None,
                status=event_dict["status"],
                message=event_dict["event"],
                synced_object=synced_object,
                object_repr=object_repr,
            )

        return event_dict

    @classmethod
    def _get_vars(cls):
        """Extend Job._get_vars to include `dryrun` variable.

        Workaround for https://github.com/netbox-community/netbox/issues/5529
        """
        got_vars = super()._get_vars()
        if hasattr(cls, "dryrun"):
            got_vars["dryrun"] = cls.dryrun

        if hasattr(cls, "memory_profiling"):
            got_vars["memory_profiling"] = cls.memory_profiling

        if hasattr(cls, "parallel_loading"):
            got_vars["parallel_loading"] = cls.parallel_loading
        return got_vars

    def __init__(self):
        """Initialize a Job."""
        super().__init__()
        self.sync = None
        self.diff = None
        self.source_adapter = None
        self.target_adapter = None
        # Default diffsync flags. You can overwrite them at any time.
        self.diffsync_flags = DiffSyncFlags.CONTINUE_ON_FAILURE | DiffSyncFlags.LOG_UNCHANGED_RECORDS

    @classmethod
    def as_form(cls, data=None, files=None, initial=None, approval_view=False):
        """Render this instance as a Django form for user inputs, including a "Dry run" field."""
        form = super().as_form(data=data, files=files, initial=initial, approval_view=approval_view)
        # Set the "dryrun" widget's initial value based on our Meta attribute, if any
        form.fields["dryrun"].initial = getattr(cls.Meta, "dryrun_default", True)
        return form

    @classproperty
    def data_source(cls):
        """The system or data source providing input data for this sync."""
        return getattr(cls.Meta, "data_source", cls.name)

    @classproperty
    def data_target(cls):
        """The system or data source being modified by this sync."""
        return getattr(cls.Meta, "data_target", cls.name)

    @classproperty
    def data_source_icon(cls):
        """Icon corresponding to the data_source."""
        return getattr(cls.Meta, "data_source_icon", None)

    @classproperty
    def data_target_icon(cls):
        """Icon corresponding to the data_target."""
        return getattr(cls.Meta, "data_target_icon", None)

    def run(self, *args, **kwargs):
        """Job entry point from Nautobot - do not override!

        Uses *args and **kwargs to accept all Job variables passed by Nautobot, including any that may be
        added to this base class in future releases. This minimizes breakage for subclasses when new
        variables (e.g., dryrun, memory_profiling, parallel_loading) are introduced.
        """
        self.dryrun = kwargs.get("dryrun", True)
        self.memory_profiling = kwargs.get("memory_profiling", False)
        self.parallel_loading = kwargs.get("parallel_loading", False)
        self.sync = Sync.objects.create(
            source=self.data_source,
            target=self.data_target,
            dry_run=self.dryrun,
            job_result=self.job_result,
            start_time=timezone.now(),
            diff={},
        )

        # Route DiffSync's structlog calls into this job's SyncLogEntry records by adding
        # _structlog_to_sync_log_entry as a processor. structlog's configuration is process-wide, so it is
        # restored in the finally block below. Without the restore, later DiffSync syncs in this process
        # would write their log lines against this job's Sync.
        previous_structlog_config = structlog.get_config()
        structlog.configure(
            processors=[
                self._structlog_to_sync_log_entry,
                structlog.stdlib.render_to_log_kwargs,
            ],
            context_class=dict,
            logger_factory=structlog.stdlib.LoggerFactory(),
            wrapper_class=structlog.stdlib.BoundLogger,
            cache_logger_on_first_use=True,
        )
        try:
            self.sync_data(self.memory_profiling)
        finally:
            structlog.configure(**previous_structlog_config)


# pylint: disable=abstract-method
class DataSource(DataSyncBaseJob):
    """Base class for Jobs that sync data **from** another data source **to** Nautobot."""

    @classproperty
    def data_target(cls):
        """For a DataSource this is always Nautobot, under the name its custom branding gives it."""
        return nautobot_name()

    @classproperty
    def data_target_icon(cls):
        """For a DataSource this is always the Nautobot logo, or the one its custom branding sets."""
        return nautobot_logo()


class DataTarget(DataSyncBaseJob):
    """Base class for Jobs that sync data **to** another data target **from** Nautobot."""

    @classproperty
    def data_source(cls):
        """For a DataTarget this is always Nautobot, under the name its custom branding gives it."""
        return nautobot_name()

    @classproperty
    def data_source_icon(cls):
        """For a DataTarget this is always the Nautobot logo, or the one its custom branding sets."""
        return nautobot_logo()


@dataclass
class ThreadedAdapterLoader:  # pylint: disable=too-many-instance-attributes
    """Threaded adapter loader class."""

    adapter: str
    job: Job = field(repr=False)
    job_result: JobResult = field(repr=False)

    # Defaults to None, but want it to show in repr
    duration: timedelta = None

    # Logging
    log_level: int = field(default=logging.DEBUG)
    log_handler: ThreadLogHandler = field(init=False, repr=False)
    job_logger: logging.Logger = field(init=False, repr=False)
    nautobot_logger: logging.Logger = field(init=False, repr=False)
    nautobot_ssot_logger: logging.Logger = field(init=False, repr=False)
    root_logger: logging.Logger = field(init=False, repr=False)

    def __post_init__(self):
        """Post-initialization setup."""
        if self.adapter not in ("source", "target"):
            raise ValueError(f"Invalid adapter type ({self.adapter}). Must be `source` or `target`.")

        # Initialize logger-related attributes (will be set up in load() method)
        self.log_handler = None
        self.job_logger = None
        self.nautobot_logger = None
        self.nautobot_ssot_logger = None
        self.root_logger = None
        self.thread_id = None

    def set_loggers(self):
        """Set up the loggers."""
        # Get the job's logger name
        # The job logger typically follows the pattern: nautobot.extras.jobs.run_job[job_result_id]

        logger_name = f"nautobot.extras.jobs.run_job[{self.job_result.id}]"

        # Set up a custom handler to capture log messages from the job logger
        self.log_handler = ThreadLogHandler(logger_name, self.thread_id)
        self.log_handler.setLevel(self.log_level)

        # Add handler to the job-specific logger
        self.job_logger = logging.getLogger(logger_name)
        self.job_logger.addHandler(self.log_handler)
        self.job_logger.setLevel(self.log_level)

        # Also capture from nautobot and nautobot_ssot loggers to catch adapter logs
        self.nautobot_logger = logging.getLogger("nautobot")
        self.nautobot_logger.addHandler(self.log_handler)
        self.nautobot_logger.setLevel(self.log_level)

        self.nautobot_ssot_logger = logging.getLogger("nautobot_ssot")
        self.nautobot_ssot_logger.addHandler(self.log_handler)
        self.nautobot_ssot_logger.setLevel(self.log_level)

        # Also attach to root logger to catch any logs that might bubble up
        # This ensures we don't miss any important messages
        self.root_logger = logging.getLogger()
        self.root_logger.addHandler(self.log_handler)
        self.root_logger.setLevel(self.log_level)

    def restore_job_logging(self):  # pylint: disable=too-many-branches
        """Restore original logger levels."""
        if self.log_handler and self.job_logger:
            self.job_logger.removeHandler(self.log_handler)
        if self.log_handler and self.nautobot_logger:
            self.nautobot_logger.removeHandler(self.log_handler)
        if self.log_handler and self.nautobot_ssot_logger:
            self.nautobot_ssot_logger.removeHandler(self.log_handler)
        if self.log_handler and self.root_logger:
            self.root_logger.removeHandler(self.log_handler)
        self.job.logger = get_logger("celery.redirected")

    def load(self):
        """Load the adapter and return the adapter instance.

        Returns:
            The loaded adapter instance.

        Raises:
            Exception: If adapter loading fails (preserves original exception type).
        """
        # Close any existing database connections for this thread
        # Django requires each thread to manage its own connections
        connections.close_all()

        # Get the current thread ID to ensure this handler only captures logs from this thread
        self.thread_id = threading.get_ident()
        # Set up loggers now (in the worker thread, not during initialization)
        self.set_loggers()

        # Track timing for adapter loading
        start_time = perf_counter()
        method_name = f"load_{self.adapter}_adapter"

        try:
            # Call the job's load method
            getattr(self.job, method_name)()
            # Get the adapter from the job instance
            adapter = getattr(self.job, f"{self.adapter}_adapter")
        finally:
            # Calculate duration (even if an error occurred)
            self.duration = elapsed(start_time, perf_counter())
            # Remove handlers and close connections
            self.restore_job_logging()
            connections.close_all()

        return adapter
