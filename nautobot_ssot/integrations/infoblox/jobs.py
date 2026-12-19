"""Jobs for Infoblox integration with SSoT app."""

import requests
from diffsync.enum import DiffSyncFlags
from django.templatetags.static import static
from django.urls import reverse
from nautobot.apps.jobs import ObjectVar
from nautobot.extras.choices import SecretsGroupAccessTypeChoices, SecretsGroupSecretTypeChoices
from nautobot.extras.jobs import BooleanVar

from nautobot_ssot.jobs.base import DataMapping, DataSource, DataTarget
from nautobot_ssot.models import SSOTInfobloxConfig

from .diffsync.adapters import infoblox, nautobot
from .utils.client import InfobloxApi
from .utils.ext_attrs import index_definitions

name = "SSoT - Infoblox DDI"  # pylint: disable=invalid-name


def _get_infoblox_client_config(app_config, debug):
    """Get Infoblox client config from the Infoblox config instance."""
    username = app_config.infoblox_instance.secrets_group.get_secret_value(
        access_type=SecretsGroupAccessTypeChoices.TYPE_REST,
        secret_type=SecretsGroupSecretTypeChoices.TYPE_USERNAME,
    )
    password = app_config.infoblox_instance.secrets_group.get_secret_value(
        access_type=SecretsGroupAccessTypeChoices.TYPE_REST,
        secret_type=SecretsGroupSecretTypeChoices.TYPE_PASSWORD,
    )
    infoblox_client_config = {
        "url": app_config.infoblox_instance.remote_url,
        "username": username,
        "password": password,
        "verify_ssl": app_config.infoblox_instance.verify_ssl,
        "wapi_version": app_config.infoblox_wapi_version,
        "timeout": app_config.infoblox_instance.timeout,
        "debug": debug,
        "network_view_to_dns_map": app_config.infoblox_dns_view_mapping,
    }

    return infoblox_client_config


def _connect_to_infoblox(job) -> tuple:
    """Create the Infoblox client and read the EA definitions that both adapters use.

    Returns:
        tuple: (`InfobloxApi` client, EA definitions keyed by custom field key).
    """
    job.logger.info("Connecting to Infoblox")
    client = InfobloxApi(**_get_infoblox_client_config(job.config, job.debug))
    try:
        ext_attr_defs, shared_keys = index_definitions(client.get_ext_attr_definitions())
    # An unreachable Infoblox then fails in the adapter load, with the error in the sync log. `ValueError` is a body
    # that isn't JSON on `requests` older than 2.27.
    except (requests.exceptions.RequestException, ValueError) as err:
        job.logger.warning(
            "Can't read Extensibility Attribute definitions from Infoblox, so new EA custom fields are created as "
            "Text and EAs aren't written to Infoblox: %s",
            err,
        )
        return client, {}
    if shared_keys:
        job.logger.warning(
            "These custom field keys match more than one Infoblox EA name, so those EAs are handled as Text: %s",
            ", ".join(shared_keys),
        )
    return client, ext_attr_defs


class InfobloxDataSource(DataSource):  # pylint: disable=too-many-instance-attributes
    """Infoblox SSoT Data Source."""

    debug = BooleanVar(description="Enable for verbose debug logging.")
    config = ObjectVar(
        model=SSOTInfobloxConfig,
        display_field="SSOT Infoblox config",
        required=True,
        query_params={
            "enable_sync_to_nautobot": True,
            "job_enabled": True,
        },
    )

    def __init__(self):
        """Initialize InfobloxDataSource."""
        super().__init__()
        self.diffsync_flags = DiffSyncFlags.CONTINUE_ON_FAILURE
        self.client = None
        self.ext_attr_defs = {}

    class Meta:  # pylint: disable=too-few-public-methods
        """Information about the Job."""

        name = "Infoblox ⟹ Nautobot"
        data_source = "Infoblox"
        data_source_icon = static("nautobot_ssot_infoblox/infoblox_logo.png")
        description = "Sync infomation from Infoblox to Nautobot"

    @classmethod
    def data_mappings(cls):
        """Show mapping of models between Infoblox and Nautobot."""
        return (
            DataMapping("network_view", None, "Namespace", reverse("ipam:namespace_list")),
            DataMapping("network", None, "Prefix", reverse("ipam:prefix_list")),
            DataMapping("ipaddress", None, "IP Address", reverse("ipam:ipaddress_list")),
            DataMapping("vlan", None, "VLAN", reverse("ipam:vlan_list")),
            DataMapping("vlanview", None, "VLANGroup", reverse("ipam:vlangroup_list")),
        )

    def load_source_adapter(self):
        """Load Infoblox data."""
        self.source_adapter = infoblox.InfobloxAdapter(
            job=self, sync=self.sync, conn=self.client, config=self.config, ext_attr_defs=self.ext_attr_defs
        )
        self.logger.info("Loading data from Infoblox...")
        self.source_adapter.load()

    def load_target_adapter(self):
        """Load Nautobot data."""
        self.logger.info("Connecting to Nautobot...")
        self.target_adapter = nautobot.NautobotAdapter(
            job=self, sync=self.sync, config=self.config, ext_attr_defs=self.ext_attr_defs
        )
        self.logger.info("Loading data from Nautobot...")
        self.target_adapter.load()

    def run(self, *args, **kwargs):  # pylint: disable=arguments-differ
        """Perform data synchronization."""
        self.debug = kwargs.get("debug")
        self.dryrun = kwargs.get("dryrun")
        self.config = kwargs.get("config")
        if not getattr(self.config, "enable_sync_to_nautobot", False):
            self.logger.error("Can't run sync to Nautobot, provided config doesn't have it enabled...")
            raise ValueError("Config not enabled for sync to Nautobot.")
        self.memory_profiling = kwargs.get("memory_profiling")
        self.parallel_loading = kwargs.get("parallel_loading")
        super().run(*args, **kwargs)

    def sync_data(self, memory_profiling):
        """Connect to Infoblox once the Sync record exists, then load and sync."""
        self.client, self.ext_attr_defs = _connect_to_infoblox(self)
        super().sync_data(memory_profiling)


class InfobloxDataTarget(DataTarget):  # pylint: disable=too-many-instance-attributes
    """Infoblox SSoT Data Target."""

    debug = BooleanVar(description="Enable for verbose debug logging.")
    config = ObjectVar(
        model=SSOTInfobloxConfig,
        display_field="SSOT Infoblox config",
        required=True,
        query_params={
            "enable_sync_to_infoblox": True,
            "job_enabled": True,
        },
    )

    def __init__(self):
        """Initialize InfobloxDataTarget."""
        super().__init__()
        self.diffsync_flags = DiffSyncFlags.CONTINUE_ON_FAILURE
        self.client = None
        self.ext_attr_defs = {}

    class Meta:  # pylint: disable=too-few-public-methods
        """Information about the Job."""

        name = "Nautobot ⟹ Infoblox"
        data_target = "Infoblox"
        data_target_icon = static("nautobot_ssot_infoblox/infoblox_logo.png")
        description = "Sync infomation from Nautobot to Infoblox"

    @classmethod
    def data_mappings(cls):
        """Show mapping of models between Nautobot and Infoblox."""
        return (
            DataMapping("Namespace", reverse("ipam:namespace_list"), "network_view", None),
            DataMapping("Prefix", reverse("ipam:prefix_list"), "network", None),
            DataMapping("IP Address", reverse("ipam:ipaddress_list"), "ipaddress", None),
            DataMapping("VLAN", reverse("ipam:vlan_list"), "vlan", None),
            DataMapping("VLANGroup", reverse("ipam:vlangroup_list"), "vlanview", None),
        )

    def load_source_adapter(self):
        """Load Nautobot data."""
        self.logger.info("Connecting to Nautobot...")
        self.source_adapter = nautobot.NautobotAdapter(job=self, sync=self.sync, config=self.config)
        self.logger.info("Loading data from Nautobot...")
        self.source_adapter.load()

    def load_target_adapter(self):
        """Load Infoblox data."""
        self.target_adapter = infoblox.InfobloxAdapter(
            job=self, sync=self.sync, conn=self.client, config=self.config, ext_attr_defs=self.ext_attr_defs
        )
        self.logger.info("Loading data from Infoblox...")
        self.target_adapter.load()

    def run(self, *args, **kwargs):  # pylint: disable=arguments-differ
        """Perform data synchronization."""
        self.debug = kwargs.get("debug")
        self.dryrun = kwargs.get("dryrun")
        self.config = kwargs.get("config")
        if not getattr(self.config, "enable_sync_to_infoblox", False):
            self.logger.error("Can't run sync to Infoblox, provided config doesn't have it enabled...")
            raise ValueError("Config not enabled for sync to Infoblox.")
        self.memory_profiling = kwargs.get("memory_profiling")
        self.parallel_loading = kwargs.get("parallel_loading")
        super().run(*args, **kwargs)

    def sync_data(self, memory_profiling):
        """Connect to Infoblox once the Sync record exists, then load and sync."""
        self.client, self.ext_attr_defs = _connect_to_infoblox(self)
        super().sync_data(memory_profiling)


jobs = [InfobloxDataSource, InfobloxDataTarget]
