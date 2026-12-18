"""Shared setup for DB-backed Proxmox VE sync tests."""

from unittest.mock import MagicMock

from django.apps import apps as django_apps

from nautobot_ssot.integrations.proxmox.constants import SSOT_TAG_NAME
from nautobot_ssot.integrations.proxmox.diffsync.adapters.adapter_nautobot import NBAdapter
from nautobot_ssot.integrations.proxmox.diffsync.adapters.adapter_proxmox import ProxmoxDiffSync
from nautobot_ssot.integrations.proxmox.signals import nautobot_database_ready_callback

from .nautobot_fixtures import create_default_proxmox_config


class ProxmoxSyncTestMixin:
    """Create the integration's default objects and build source/target adapters."""

    def setUp(self):  # pylint: disable=invalid-name
        """Run the database-ready signal and create a default config."""
        super().setUp()
        nautobot_database_ready_callback(sender=None, apps=django_apps)
        self.config = create_default_proxmox_config()

    def _source(self, config=None):
        """Build an empty Proxmox source adapter with a mocked client.

        Args:
            config (Optional[SSOTProxmoxConfig]): The config to sync. Defaults to the test config.

        Returns:
            ProxmoxDiffSync: Adapter with nothing loaded.
        """
        return ProxmoxDiffSync(
            job=MagicMock(), sync=MagicMock(), client=MagicMock(), config=config or self.config, cluster_filters=None
        )

    def _nb_adapter(self, **kwargs):
        """Build a Nautobot adapter loaded from the current database state.

        Args:
            **kwargs: Extra NBAdapter arguments, such as `config`, `cluster_filters` or `skipped_vmids`. `config`
                defaults to the test config, `cluster_filters` to `None`, and `node_cluster_name` to "TestCluster".

        Returns:
            NBAdapter: Loaded target adapter.
        """
        kwargs.setdefault("config", self.config)
        kwargs.setdefault("cluster_filters", None)
        kwargs.setdefault("node_cluster_name", "TestCluster")
        nb_adapter = NBAdapter(**kwargs)
        nb_adapter.job = MagicMock()
        nb_adapter.load()
        return nb_adapter

    @staticmethod
    def _seed_cluster(source):
        """Add the SSoT tag, the config's ClusterGroup and a Cluster named "TestCluster" to the source adapter.

        Args:
            source (ProxmoxDiffSync): Adapter to populate.
        """
        source.add(source.tag(name=SSOT_TAG_NAME))
        source.add(source.clustergroup(name=source.config.default_clustergroup_name))
        source.add(source.cluster(name="TestCluster"))
