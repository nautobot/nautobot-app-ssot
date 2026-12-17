#  pylint: disable=keyword-arg-before-vararg
#  pylint: disable=too-few-public-methods
#  pylint: disable=too-many-locals
#  pylint: disable=abstract-method

"""Job for vSphere integration with SSoT app."""

from diffsync.enum import DiffSyncFlags
from django.templatetags.static import static
from django.urls import reverse
from nautobot.apps.jobs import MultiObjectVar, ObjectVar, StringVar
from nautobot.extras.choices import (
    SecretsGroupAccessTypeChoices,
    SecretsGroupSecretTypeChoices,
)
from nautobot.extras.jobs import BooleanVar
from nautobot.ipam.models import Namespace, get_default_namespace
from nautobot.tenancy.models import Tenant
from nautobot.virtualization.models import Cluster

from nautobot_ssot.integrations.vsphere.diffsync.adapters import (
    NBAdapter,
    VsphereDiffSync,
)
from nautobot_ssot.integrations.vsphere.models import SSOTvSphereConfig
from nautobot_ssot.integrations.vsphere.utilities import VsphereClient, VsphereConfig
from nautobot_ssot.jobs.base import DataMapping, DataSource
from nautobot_ssot.utils.name_filter import NameFilter

name = "SSoT - Virtualization"  # pylint: disable=invalid-name


def _get_vsphere_client_config(app_config, debug):
    """Get Infoblox client config from the Infoblox config instance."""
    username = app_config.vsphere_instance.secrets_group.get_secret_value(
        access_type=SecretsGroupAccessTypeChoices.TYPE_REST,
        secret_type=SecretsGroupSecretTypeChoices.TYPE_USERNAME,
    )
    password = app_config.vsphere_instance.secrets_group.get_secret_value(
        access_type=SecretsGroupAccessTypeChoices.TYPE_REST,
        secret_type=SecretsGroupSecretTypeChoices.TYPE_PASSWORD,
    )
    vsphere_client_config = VsphereConfig(
        vsphere_uri=app_config.vsphere_instance.remote_url,
        username=username,
        password=password,
        verify_ssl=app_config.vsphere_instance.verify_ssl,
        vm_status_map=app_config.default_vm_status_map,
        ip_status_map=app_config.default_ip_status_map,
        vm_interface_map=app_config.default_vm_interface_map,
        primary_ip_sort_by=app_config.primary_ip_sort_by,
        ignore_link_local=app_config.default_ignore_link_local,
        use_clusters=app_config.use_clusters,
        sync_tagged_only=app_config.sync_tagged_only,
        debug=debug,
    )

    return vsphere_client_config


# pylint:disable=too-few-public-methods
class VsphereDataSource(DataSource):  # pylint: disable=too-many-instance-attributes
    """vSphere SSoT Data Source."""

    debug = BooleanVar(description="Enable for more verbose debug logging")
    config = ObjectVar(
        model=SSOTvSphereConfig,
        required=True,
        query_params={"enable_sync_to_nautobot": True, "job_enabled": True},
    )
    cluster_filters = MultiObjectVar(
        label="Cluster Filters",
        model=Cluster,
        required=False,
        description="Only sync Virtual Machines from the selected Clusters.",
    )
    namespace = ObjectVar(
        model=Namespace,
        required=False,
        description="Namespace to sync Prefixes and IP Addresses into. Global when none is chosen.",
    )
    tenant = ObjectVar(
        model=Tenant,
        required=False,
        description=(
            "Tenant to assign to the Prefixes and IP Addresses the sync writes. When none is chosen, their Tenant "
            "is left as Nautobot has it."
        ),
    )
    vm_include_pattern = StringVar(
        label="Include Virtual Machines",
        required=False,
        description="Regular expression. Only sync Virtual Machines whose name matches it.",
    )
    vm_exclude_pattern = StringVar(
        label="Exclude Virtual Machines",
        required=False,
        description="Regular expression. Don't sync Virtual Machines whose name matches it.",
    )

    def __init__(self):
        """Initialize vSphereDataSource."""
        super().__init__()
        self.diffsync_flags = DiffSyncFlags.CONTINUE_ON_FAILURE
        self.vm_name_filter = NameFilter()
        self.namespace = None
        self.tenant = None

    class Meta:
        """Metadata about this Job."""

        name = "VMWare vSphere ⟹ Nautobot"
        data_source = "VMWare vSphere"
        data_source_icon = static("nautobot_ssot_vsphere/vmware.png")
        description = "Sync data from VMWare vSphere into Nautobot."

    @classmethod
    def config_information(cls):
        """Dictionary describing the configuration of this DataSource."""
        return {"Instances": "Found in Extensibility -> External Integrations menu."}

    @classmethod
    def data_mappings(cls):
        """List describing the data mappings involved in this DataSource."""
        return (
            DataMapping(
                "Data Center",
                None,
                "ClusterGroup",
                reverse("virtualization:clustergroup_list"),
            ),
            DataMapping("Cluster", None, "Cluster", reverse("virtualization:cluster_list")),
            DataMapping(
                "Virtual Machine",
                None,
                "Virtual Machine",
                reverse("virtualization:virtualmachine_list"),
            ),
            DataMapping(
                "VM Interface",
                None,
                "VMInterface",
                reverse("virtualization:vminterface_list"),
            ),
            DataMapping("IP Addresses", None, "IP Addresses", reverse("ipam:ipaddress_list")),
        )

    def log_debug(self, message):
        """Conditionally log a debug message."""
        if self.debug:
            self.logger.debug(message)

    def load_source_adapter(self):
        """Load vSphere adapter."""
        self.logger.info("Connecting to vSphere.")
        client_config = _get_vsphere_client_config(self.config, self.debug)
        client = VsphereClient(client_config)  # pylint: disable=unexpected-keyword-arg
        if not client.is_authenticated:
            self.logger.debug("Failed to authenticate with vSphere. Check your credentials and configuration.")
            raise ValueError("vSphere authentication failed.")
        self.source_adapter = VsphereDiffSync(
            job=self,
            sync=self.sync,
            client=client,
            config=self.config,
            cluster_filters=self.cluster_filters,
            vm_name_filter=self.vm_name_filter,
            namespace=self.namespace,
            tenant=self.tenant,
        )
        self.logger.debug("Loading data from vSphere...")
        self.source_adapter.load()

    def load_target_adapter(self):
        """Load Nautobot Adapter."""
        self.logger.info("Connecting to Nautobot...")
        self.target_adapter = NBAdapter(
            job=self,
            sync=self.sync,
            config=self.config,
            cluster_filters=self.cluster_filters,
            vm_name_filter=self.vm_name_filter,
            namespace=self.namespace,
            tenant=self.tenant,
        )

        self.logger.info("Loading current data from Nautobot...")
        self.target_adapter.load()

    def run(self, *args, **kwargs):
        """Run sync."""
        self.dryrun = kwargs.get("dryrun")
        self.debug = kwargs.get("debug")
        self.memory_profiling = kwargs.get("memory_profiling")
        self.cluster_filters = kwargs.get("cluster_filters")
        self.vm_name_filter = NameFilter(kwargs.get("vm_include_pattern"), kwargs.get("vm_exclude_pattern"))
        self.config = kwargs.get("config")
        self.namespace = kwargs.get("namespace") or get_default_namespace()
        self.tenant = kwargs.get("tenant")
        self.parallel_loading = kwargs.get("parallel_loading")
        if not self.config.enable_sync_to_nautobot:
            self.logger.error("Can't run sync to Nautobot, provided config does not have it enabled.")
            raise ValueError("Config not enabled for sync to Nautobot.")
        options = f"`Debug`: {self.debug}, `Dry Run`: {self.dryrun}, `Sync Tagged Only`: {self.config.sync_tagged_only}, `Cluster Filter`: {','.join([cluster.name for cluster in self.cluster_filters])}, `VM Name Filter`: {self.vm_name_filter}, `Namespace`: {self.namespace}, `Tenant`: {self.tenant}"  # NOQA
        self.logger.info(f"Starting job with the following options: {options}")
        super().run(*args, **kwargs)


jobs = [VsphereDataSource]
