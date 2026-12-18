"""App declaration for nautobot_ssot."""

import logging
import os
from importlib import metadata

from django.conf import settings
from nautobot.core.settings_funcs import is_truthy
from nautobot.extras.plugins import NautobotAppConfig

from nautobot_ssot.integrations.utils import each_enabled_integration_module

logger = logging.getLogger("nautobot.ssot")
__version__ = metadata.version(__name__)


_CONFLICTING_APP_NAMES = [
    "nautobot_sdwan_ssot",
    "nautobot_ssot_aci",
    "nautobot_ssot_aristacv",
    "nautobot_ssot_bootstrap",
    "nautobot_ssot_citrix_adm",
    "nautobot_ssot_device42",
    "nautobot_ssot_dna_center",
    "nautobot_ssot_infoblox",
    "nautobot_ssot_ipfabric",
    "nautobot_ssot_itential",
    "nautobot_ssot_meraki",
    "nautobot_ssot_servicenow",
    "nautobot_ssot_solarwinds",
]


def _check_for_conflicting_apps():
    intersection = set(_CONFLICTING_APP_NAMES).intersection(set(settings.PLUGINS))
    if intersection:
        raise RuntimeError(
            f"The following apps are installed and conflict with `nautobot-ssot`: {', '.join(intersection)}."
            "See: https://docs.nautobot.com/projects/ssot/en/latest/admin/upgrade/#potential-apps-conflicts"
        )


class NautobotSSOTAppConfig(NautobotAppConfig):
    """App configuration for the nautobot_ssot app."""

    name = "nautobot_ssot"
    verbose_name = "Single Source of Truth"
    version = __version__
    author = "Network to Code, LLC"
    description = "Nautobot app that enables Single Source of Truth.  Allows users to aggregate distributed data sources and/or distribute Nautobot data to other data sources such as databases and SDN controllers."
    base_url = "ssot"
    required_settings = []
    default_settings = {
        "aci_tag": "",
        "aci_tag_color": "",
        "aci_tag_up": "",
        "aci_tag_up_color": "",
        "aci_tag_down": "",
        "aci_tag_down_color": "",
        "aci_manufacturer_name": "",
        "aci_ignore_tenants": [],
        "aci_comments": "",
        "aci_site": "",
        "aci_site_tag_prefix": "",
        "aristacv_apply_import_tag": False,
        "aristacv_controller_site": "",
        "aristacv_create_controller": False,
        "aristacv_cvaas_url": "www.arista.io:443",
        "aristacv_cvp_host": "",
        "aristacv_cvp_password": "",
        "aristacv_cvp_port": "443",
        "aristacv_cvp_token": "",
        "aristacv_cvp_user": "",
        "aristacv_delete_devices_on_sync": False,
        "aristacv_delete_ipaddresses_on_sync": False,
        "aristacv_delete_namespaces_on_sync": False,
        "aristacv_delete_prefixes_on_sync": False,
        "aristacv_from_cloudvision_default_device_role": "",
        "aristacv_from_cloudvision_default_device_role_color": "",
        "aristacv_from_cloudvision_default_site": "",
        "aristacv_hostname_patterns": [],
        "aristacv_import_active": False,
        "aristacv_platform_name": "arista.eos.eos",
        "aristacv_external_integration_name": "",
        "aristacv_role_mappings": {},
        "aristacv_site_mappings": {},
        "aristacv_verify": True,
        "cisco_sdwan_default_interface_status": "Active",
        "cisco_sdwan_default_interface_type": "other",
        "cisco_sdwan_default_ipaddress_status": "Active",
        "cisco_sdwan_device_retired_status": "Retired",
        "cisco_sdwan_excluded_interfaces": ["Loopback65528", "Loopback65529"],
        "cisco_sdwan_excluded_prefixes": ["169.254.0.0/16"],
        "cisco_sdwan_if_up_states": ["if-state-up", "up"],
        "cisco_sdwan_null_ip_addresses": ["-", "0.0.0.0"],  # noqa: S104
        "cisco_sdwan_null_mtu_values": ["0"],
        "cisco_sdwan_primary_ip_interfaces": ["sdwan-system-intf"],
        "cisco_sdwan_software_version_platform_name": None,
        "citrix_adm_update_sites": True,
        "device42_host": "",
        "device42_username": "",
        "device42_password": "",
        "device42_defaults": {},
        "device42_delete_on_sync": False,
        "device42_use_dns": True,
        "device42_customer_is_facility": True,
        "device42_facility_prepend": "",
        "device42_role_prepend": "",
        "device42_ignore_tag": "",
        "device42_hostname_mapping": [],
        "dna_center_import_global": True,
        "dna_center_import_merakis": False,
        "dna_center_update_locations": True,
        "dna_center_show_failures": True,
        "enable_aci": False,
        "enable_aristacv": False,
        "enable_bootstrap": False,
        "enable_cisco_sdwan": False,
        "enable_device42": False,
        "enable_dna_center": False,
        "enable_citrix_adm": False,
        "enable_infoblox": False,
        "enable_ipfabric": False,
        "enable_librenms": False,
        "enable_meraki": False,
        "enable_proxmox": False,
        "enable_servicenow": False,
        "enable_slurpit": False,
        "enable_solarwinds": False,
        "enable_itential": False,
        "hide_example_jobs": True,
        "ipfabric_api_token": "",
        "ipfabric_host": "",
        "ipfabric_ssl_verify": True,
        "ipfabric_timeout": 15,
        "ipfabric_nautobot_host": "",
        "ipfabric_sync_ipf_dev_type_to_role": True,
        "ipfabric_bulk_write_batch_size": 1000,
        "librenms_allow_ip_hostnames": False,
        "librenms_consolidated_platforms": False,
        "librenms_network_driver_map": {},
        "librenms_permitted_values": {},
        "librenms_show_failures": True,
        # When False, the Proxmox integration does not create its default Secrets, SecretsGroup,
        # ExternalIntegration, or SSOTProxmoxConfig, for operators who manage those objects themselves.
        "proxmox_create_default_secrets": True,
        "servicenow_instance": "",
        "servicenow_password": "",
        "servicenow_username": "",
        "servicenow_client_id": "",
        "servicenow_client_secret": "",
        "servicenow_api_key": "",
        "enable_global_search": True,
        "skip_auto_component_creation": False,
    }
    config_view_name = "plugins:nautobot_ssot:config"
    docs_view_name = "plugins:nautobot_ssot:docs"
    # `searchable_models` is intentionally not declared here; `ready()` assigns it from `enable_global_search`.

    def ready(self):
        """Trigger callback when database is ready."""
        super().ready()
        for module in each_enabled_integration_module("signals"):
            logger.debug("Registering signals for %s", module.__file__)
            module.register_signals(self)
        if not is_truthy(os.getenv("NAUTOBOT_SSOT_ALLOW_CONFLICTING_APPS", "False")):
            _check_for_conflicting_apps()

        # Assign in both branches so no class-level default can leak through when global search is disabled.
        # Nautobot expects lowercase model names and compares them as plain strings (`?model=nautobot_ssot.sync`).
        if settings.PLUGINS_CONFIG.get("nautobot_ssot", {}).get("enable_global_search", True):
            self.searchable_models = ["sync", "synclogentry"]
        else:
            self.searchable_models = []


config = NautobotSSOTAppConfig  # pylint:disable=invalid-name
