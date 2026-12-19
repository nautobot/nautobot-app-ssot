"""Job for the Proxmox VE integration with the SSoT app."""

from diffsync.enum import DiffSyncFlags
from django.templatetags.static import static
from django.urls import reverse
from nautobot.apps.jobs import MultiObjectVar, ObjectVar
from nautobot.extras.choices import (
    SecretsGroupAccessTypeChoices,
    SecretsGroupSecretTypeChoices,
)
from nautobot.extras.jobs import BooleanVar
from nautobot.extras.models import SecretsGroupAssociation
from nautobot.extras.secrets.exceptions import SecretError
from nautobot.virtualization.models import Cluster

from nautobot_ssot.exceptions import InvalidUrlScheme
from nautobot_ssot.integrations.proxmox.diffsync.adapters import (
    NBAdapter,
    ProxmoxDiffSync,
)
from nautobot_ssot.integrations.proxmox.models import SSOTProxmoxConfig
from nautobot_ssot.integrations.proxmox.utilities import ProxmoxClient, ProxmoxClientConfig
from nautobot_ssot.integrations.proxmox.utilities.proxmox_client import url_without_credentials
from nautobot_ssot.jobs.base import DataMapping, DataSource

name = "SSoT - Virtualization"  # pylint: disable=invalid-name


def _get_proxmox_client_config(app_config, debug):
    """Build the Proxmox client config from an SSOTProxmoxConfig.

    Args:
        app_config (SSOTProxmoxConfig): The integration config.
        debug (bool): Whether debug logging is enabled.

    Returns:
        ProxmoxClientConfig: The client config.
    """
    token_id = app_config.proxmox_instance.secrets_group.get_secret_value(
        access_type=SecretsGroupAccessTypeChoices.TYPE_REST,
        secret_type=SecretsGroupSecretTypeChoices.TYPE_USERNAME,
    )
    token_secret = app_config.proxmox_instance.secrets_group.get_secret_value(
        access_type=SecretsGroupAccessTypeChoices.TYPE_REST,
        secret_type=SecretsGroupSecretTypeChoices.TYPE_TOKEN,
    )
    proxmox_client_config = ProxmoxClientConfig(
        proxmox_uri=app_config.proxmox_instance.remote_url,
        token_id=token_id,
        token_secret=token_secret,
        verify_ssl=app_config.proxmox_instance.verify_ssl,
        vm_status_map=app_config.default_vm_status_map,
        ip_status_map=app_config.default_ip_status_map,
        primary_ip_sort_by=app_config.primary_ip_sort_by,
        ignore_link_local=app_config.default_ignore_link_local,
        use_clusters=app_config.use_clusters,
        sync_lxc=app_config.sync_lxc,
        sync_nodes_as_devices=app_config.sync_nodes_as_devices,
        sync_proxmox_tags=app_config.sync_proxmox_tags,
        debug=debug,
        timeout=app_config.proxmox_instance.timeout,
    )
    return proxmox_client_config


class ProxmoxDataSource(DataSource):  # pylint: disable=too-many-instance-attributes
    """Proxmox VE SSoT Data Source."""

    # Same job variables as the vSphere job.
    # pylint: disable=duplicate-code
    debug = BooleanVar(description="Enable for more verbose debug logging")
    config = ObjectVar(
        model=SSOTProxmoxConfig,
        required=True,
        query_params={"enable_sync_to_nautobot": True, "job_enabled": True},
    )
    cluster_filters = MultiObjectVar(
        label="Cluster Filters",
        model=Cluster,
        required=False,
        description="Only sync Virtual Machines from the selected Clusters.",
    )

    def __init__(self):
        """Initialize ProxmoxDataSource."""
        super().__init__()
        self.diffsync_flags = DiffSyncFlags.CONTINUE_ON_FAILURE

    # pylint: enable=duplicate-code

    class Meta:
        """Metadata about this Job."""

        name = "Proxmox VE ⟹ Nautobot"
        data_source = "Proxmox VE"
        data_source_icon = static("nautobot_ssot_proxmox/proxmox.png")
        description = "Sync data from Proxmox VE into Nautobot."

    @classmethod
    def config_information(cls):
        """Describe the configuration of this DataSource.

        Returns:
            dict: Configuration details.
        """
        return {"Instances": "Found in Extensibility -> External Integrations menu."}

    @classmethod
    def data_mappings(cls):
        """Describe the data mappings involved in this DataSource.

        Returns:
            tuple: The DataMapping entries.
        """
        return (
            DataMapping("Cluster", None, "ClusterGroup", reverse("virtualization:clustergroup_list")),
            DataMapping("Cluster", None, "Cluster", reverse("virtualization:cluster_list")),
            DataMapping("Node", None, "Device", reverse("dcim:device_list")),
            DataMapping("Node Interface", None, "Interface", reverse("dcim:interface_list")),
            DataMapping("Virtual Machine", None, "Virtual Machine", reverse("virtualization:virtualmachine_list")),
            DataMapping("VM Interface", None, "VMInterface", reverse("virtualization:vminterface_list")),
            DataMapping("IP Addresses", None, "IP Addresses", reverse("ipam:ipaddress_list")),
        )

    def log_debug(self, message):
        """Log a debug message if debug is enabled.

        Args:
            message (str): The message to log.
        """
        if self.debug:
            self.logger.debug(message)

    def load_source_adapter(self):
        """Load the Proxmox VE adapter.

        Raises:
            ValueError: If the API token cannot be read, the Remote URL does not use `https`, or the client fails to
                authenticate.
        """
        self.logger.info("Connecting to Proxmox VE.")
        integration = self.config.proxmox_instance
        if integration.secrets_group is None:
            self.logger.error(
                "The External Integration %s has no Secrets Group. Select one on the config's Edit page.", integration
            )
            raise ValueError("Proxmox VE API token could not be read.")
        try:
            client_config = _get_proxmox_client_config(self.config, self.debug)
        except SecretsGroupAssociation.DoesNotExist as err:
            self.logger.error(
                "Secrets group %s has no REST Username (Token ID) or REST Token (Token Secret) association. Add both, "
                "as described in the setup guide.",
                integration.secrets_group,
            )
            raise ValueError("Proxmox VE API token could not be read.") from err
        except SecretError as err:
            self.logger.error(
                "Could not read the Proxmox VE API token from Secrets group %s: %s. Check that the secret is available "
                "to the Nautobot worker.",
                self.config.proxmox_instance.secrets_group,
                err.message,
            )
            raise ValueError("Proxmox VE API token could not be read.") from err
        display_url = url_without_credentials(client_config.proxmox_uri)
        if not client_config.verify_ssl:
            self.logger.warning(
                "SSL certificate verification is off for %s, so the certificate is not checked.", display_url
            )
        try:
            client = ProxmoxClient(client_config)
        except InvalidUrlScheme as err:
            self.logger.error(
                "The Remote URL %s of the Proxmox VE instance must start with https://. Change it on the External "
                "Integration.",
                display_url,
            )
            raise ValueError("Proxmox VE Remote URL must use https.") from err
        if not client.is_authenticated:
            if client.ssl_error:
                self.logger.warning(
                    "The SSL certificate for %s could not be verified: %s. Turn off Verify SSL to sync anyway.",
                    display_url,
                    client.ssl_error,
                )
            self.logger.error("Failed to authenticate with Proxmox VE. Check your credentials and configuration.")
            raise ValueError("Proxmox VE authentication failed.")
        self.source_adapter = ProxmoxDiffSync(
            job=self,
            sync=self.sync,
            client=client,
            config=self.config,
            cluster_filters=self.cluster_filters,
        )
        self.logger.info("Loading data from Proxmox VE...")
        self.source_adapter.load()

    # pylint: disable=duplicate-code
    def load_target_adapter(self):
        """Load the Nautobot adapter."""
        self.logger.info("Connecting to Nautobot...")
        self.target_adapter = NBAdapter(
            job=self,
            sync=self.sync,
            config=self.config,
            cluster_filters=self.cluster_filters,
            # The source adapter is loaded first. These arguments exclude the VMs that it skipped, and the IP
            # addresses that it could not read, from the diff.
            skipped_vmids=self.source_adapter.skipped_vmids,
            unread_ip_vmids=self.source_adapter.unread_ip_vmids,
            synced_node_names=self.source_adapter.node_device_map.keys(),
            vms_in_scope=self.source_adapter.vms_in_scope,
            node_cluster_name=self.source_adapter.cluster_name,
        )
        self.logger.info("Loading current data from Nautobot...")
        self.target_adapter.load()

    # pylint: enable=duplicate-code

    def run(self, *args, **kwargs):
        """Run the sync.

        Raises:
            ValueError: If the config has *Sync to Nautobot* or *Enabled for Sync Job* turned off. A scheduled or REST
                API run can use such a config, because only the job form hides it.
        """
        self.dryrun = kwargs.get("dryrun")
        self.debug = kwargs.get("debug")
        self.cluster_filters = kwargs.get("cluster_filters")
        self.config = kwargs.get("config")
        if not self.config.enable_sync_to_nautobot:
            self.logger.error("Config %s has Sync to Nautobot turned off. Turn it on to run the sync.", self.config)
            raise ValueError("Config not enabled for sync to Nautobot.")
        if not self.config.job_enabled:
            self.logger.error(
                "Config %s is not enabled for the sync job. Turn on Enabled for Sync Job on the config to run it.",
                self.config,
            )
            raise ValueError("Config not enabled for the sync job.")
        options = (
            f"`Debug`: {self.debug}, `Dry Run`: {self.dryrun}, `Sync LXC`: {self.config.sync_lxc}, "
            f"`Sync Nodes as Devices`: {self.config.sync_nodes_as_devices}, "
            f"`Cluster Filter`: {','.join([cluster.name for cluster in self.cluster_filters])}"
        )
        self.logger.info(f"Starting job with the following options: {options}")
        super().run(*args, **kwargs)


jobs = [ProxmoxDataSource]
