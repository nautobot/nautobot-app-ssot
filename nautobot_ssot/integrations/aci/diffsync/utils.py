"""ACI Utilities."""

# pylint: disable=invalid-name
import logging
import re

import yaml

from nautobot_ssot.integrations.aci.constant import PLUGIN_CFG

logger = logging.getLogger(__name__)


def get_site_tag_name(site: str) -> str:
    """Return the name of the Tag that marks objects synced for a site.

    Args:
        site (str): Name of the site.

    Returns:
        str: The site name with the `aci_site_tag_prefix` setting prepended, if set.
    """
    return f"{PLUGIN_CFG.get('site_tag_prefix') or ''}{site}"


def pod_from_dn(dn):
    """Match an ACI pod_id in the Distiguished Name (DN)."""
    pattern = r"/pod-(?P<pod>\d+)"
    return (re.search(pattern, dn)).group("pod")


def node_from_dn(dn):
    """Match an ACI node_id in the Distiguished Name (DN)."""
    pattern = r"/node-(?P<node>\d+)"
    return (re.search(pattern, dn)).group("node")


def interface_from_dn(dn):
    """Match an ACI port in the Distiguished Name (DN)."""
    pattern = r"phys-.(?P<int>.*)."
    return (re.search(pattern, dn)).group("int")


def fex_id_from_dn(dn):
    """Match an ACI fex_id from port in the Distiguished Name (DN)."""
    pattern = r"phys-.eth(?P<fex>\d*)/.+"
    return (re.search(pattern, dn)).group("fex")


def tenant_from_dn(dn):
    """Match an ACI tenant in the Distiguished Name (DN)."""
    pattern = r"tn-(.+?)\/"
    return re.search(pattern, dn).group().replace("tn-", "", 1).rstrip("/")


def ap_from_dn(dn):
    """Match an ACI Application Profile in the Distinguished Name (DN)."""
    pattern = r"ap-[A-Za-z0-9\-\_]+"
    return re.search(pattern, dn).group().replace("ap-", "", 1).rstrip("/")


def bd_from_dn(dn):
    """Match an ACI Bridge Domain in the Distinguished Name (DN)."""
    pattern = r"BD-[A-Za-z0-9\-\_]+"
    return re.search(pattern, dn).group().replace("BD-", "", 1).rstrip("/")


def epg_from_dn(dn):
    """Match an ACI Endpoint Group in the Distinguished Name (DN)."""
    pattern = r"epg-[A-Za-z0-9\-\_]+"
    return re.search(pattern, dn).group().replace("epg-", "", 1).rstrip("/")


def load_yamlfile(filename):
    """Load a YAML file to a Dict."""
    with open(filename, "r", encoding="utf-8") as fn:
        yaml_file = yaml.safe_load(fn)
    return yaml_file
