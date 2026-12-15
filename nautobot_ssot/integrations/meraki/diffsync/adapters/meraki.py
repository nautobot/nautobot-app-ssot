"""Nautobot SSoT for Meraki Adapter for Meraki SSoT plugin."""

from diffsync import Adapter, DiffSyncModel
from diffsync.exceptions import ObjectNotFound
from django.conf import settings
from netutils.ip import ipaddress_interface, ipaddress_network, is_ip_within, netmask_to_cidr

from nautobot_ssot.exceptions import JobException
from nautobot_ssot.integrations.meraki.diffsync.models.meraki import (
    MerakiDevice,
    MerakiHardware,
    MerakiIPAddress,
    MerakiIPAssignment,
    MerakiNetwork,
    MerakiOSVersion,
    MerakiPort,
    MerakiPrefix,
    MerakiPrefixLocation,
)
from nautobot_ssot.integrations.meraki.utils.meraki import get_mgmt_port_from_uplinks, get_role_from_devicetype
from nautobot_ssot.utils import parse_hostname_for_role


class MerakiAdapter(Adapter):  # pylint: disable=too-many-instance-attributes
    """DiffSync adapter for Meraki."""

    network = MerakiNetwork
    hardware = MerakiHardware
    osversion = MerakiOSVersion
    device = MerakiDevice
    port = MerakiPort
    prefix = MerakiPrefix
    prefixlocation = MerakiPrefixLocation
    ipaddress = MerakiIPAddress
    ipassignment = MerakiIPAssignment

    top_level = ["network", "hardware", "osversion", "device", "prefix", "prefixlocation", "ipaddress", "ipassignment"]

    def __init__(self, job, sync, client, tenant=None):
        """Initialize Meraki.

        Args:
            job (object): Meraki SSoT job.
            sync (object): Meraki DiffSync.
            client (object): Meraki API client connection object.
            tenant (object): Tenant specified in Job form to attach to imported Devices.
        """
        super().__init__()
        self.job = job
        self.sync = sync
        self.conn = client
        self.tenant = tenant
        self.device_map = {}
        self.org_uplink_statuses = self.conn.get_org_uplink_statuses()
        # By default, the API call will retrieve all objects.
        self.api_total_pages = settings.PLUGINS_CONFIG["nautobot_ssot"].get("api_total_pages", "all")
        # The page size will default to 1000 objects, which is the meraki SDK default.
        self.api_page_size = settings.PLUGINS_CONFIG["nautobot_ssot"].get("api_page_size", 1000)

    def resolve_location_name(self, network_id):
        """
        Resolve the Nautobot Location name for Meraki SSoT object creation.

        If the user has selected a Location in the Job input, that Location
        is used for all objects created by the job. Otherwise, the Location
        is derived from the Meraki network mapping, using the provided
        network ID from the Meraki Dashboard.
        Parameters
        ----------
        network_id : str
            The Meraki network ID used to look up the corresponding location
            in the Meraki network map.

        Returns
        -------
        str
            The resolved Nautobot Location name.
        """
        if self.job.location:
            return self.job.location.name

        return self.conn.network_map[network_id]["name"]

    def get_org_devices(self) -> list:
        """Retrieve all devices in the Organization using the Job's API paging settings."""
        return self.conn.get_org_devices(total_pages=self.api_total_pages, page_size=self.api_page_size)

    def load_networks(self, devices: list[dict] | None = None):
        """Load networks that contain Devices from the Meraki dashboard into DiffSync models.

        Networks without any named Devices are skipped so that no empty Locations are created. Devices without a
        name are not loaded, so they do not count.

        Args:
            devices (list[dict], optional): Devices in the Organization. Retrieved from Meraki when not given.
        """
        if devices is None:
            devices = self.get_org_devices()
        networks_with_devices = {dev.get("networkId") for dev in devices if dev.get("name")}
        for net in self.conn.get_org_networks():
            if net["id"] not in networks_with_devices:
                self.job.logger.debug(f"Network {net['name']} has no named Devices, skipping.")
                continue
            network_name = net["name"]
            parent_name = None
            if self.job.network_loctype.parent and self.job.parent_location:
                parent_name = self.job.parent_location.name
            if self.job.location_map and network_name in self.job.location_map:
                if "parent" in self.job.location_map[network_name]:
                    parent_name = self.job.location_map[network_name]["parent"]
                if "name" in self.job.location_map[network_name]:
                    network_name = self.job.location_map[network_name]["name"]
            if self.job.network_loctype.parent and not parent_name:
                self.job.logger.warning(
                    f"Network {network_name} has no parent Location defined in the Parent Location or Location Mapping fields but {self.job.network_loctype.name} requires one."
                )
            self.get_or_instantiate(
                self.network,
                ids={"name": network_name, "parent": parent_name},
                attrs={
                    "timezone": net["timeZone"],
                    "notes": net["notes"].rstrip() if net.get("notes") else "",
                    "tags": net["tags"],
                    "tenant": self.tenant.name if self.tenant else None,
                    "uuid": None,
                },
            )

    def load_devices(self, devices: list[dict] | None = None):  # pylint: disable=too-many-branches
        """Load devices from Meraki dashboard into DiffSync models.

        Args:
            devices (list[dict], optional): Devices in the Organization. Retrieved from Meraki when not given.
        """
        if devices is None:
            devices = self.get_org_devices()
        self.device_map = {dev["name"]: dev for dev in devices}
        statuses = self.conn.get_org_device_statuses(total_pages=self.api_total_pages, page_size=self.api_page_size)
        status = "Offline"
        org_switchports = self.conn.get_org_switchports(total_pages=self.api_total_pages)
        for dev in self.device_map.values():
            if dev.get("name"):
                if dev["name"] in statuses:
                    if statuses[dev["name"]] == "online":
                        status = self.job.device_status.name if self.job.device_status else "Active"
                try:
                    self.get(self.device, dev["name"])
                    self.job.logger.warning(f"Duplicate device {dev['name']} found and being skipped.")
                except ObjectNotFound:
                    if self.job.hostname_mapping and len(self.job.hostname_mapping) > 0:
                        if self.job.debug:
                            self.job.logger.debug(f"Parsing hostname for device {dev['name']} to determine role.")
                        role = parse_hostname_for_role(
                            device_hostname=dev["name"], hostname_map=self.job.hostname_mapping, default_role="Unknown"
                        )
                    elif self.job.devicetype_mapping and len(self.job.devicetype_mapping) > 0:
                        if self.job.debug:
                            self.job.logger.debug(f"Parsing device model for device {dev['name']} to determine role.")
                        role = get_role_from_devicetype(
                            dev_model=dev["model"], devicetype_map=self.job.devicetype_mapping
                        )
                    else:
                        role = "Unknown"
                    self.load_hardware_model(device_info=dev)
                    self.get_or_instantiate(self.osversion, ids={"version": dev["firmware"]})
                    new_dev, loaded = self.get_or_instantiate(
                        self.device,
                        ids={"name": dev["name"]},
                        attrs={
                            "controller_group": self.job.instance.controller_managed_device_groups.first().name
                            if self.job.instance.controller_managed_device_groups.count() != 0
                            else "",
                            "notes": dev["notes"].rstrip() if dev.get("notes") else "",
                            "serial": dev["serial"],
                            "status": status,
                            "role": role,
                            "model": dev["model"],
                            "network": self.resolve_location_name(dev["networkId"]),
                            "tenant": self.tenant.name if self.tenant else None,
                            "uuid": None,
                            "version": dev["firmware"],
                        },
                    )
                    if loaded:
                        if dev["model"].startswith(("MX", "MG", "Z")):
                            self.load_firewall_ports(
                                device=new_dev,
                                serial=dev["serial"],
                                network_id=dev["networkId"],
                                lan_ip=dev.get("lanIp"),
                            )
                        elif dev["model"].startswith(("MR", "CW")):
                            self.load_ap_ports(device=new_dev, serial=dev["serial"])
                        elif dev["model"].startswith(("MS", "C9300")):
                            self.load_switch_ports(
                                device=new_dev,
                                org_switchports=org_switchports,
                                serial=dev["serial"],
                                lan_ip=dev.get("lanIp"),
                            )
            else:
                self.job.logger.warning(f"Device serial {dev['serial']} is missing hostname so will be skipped.")

    def load_hardware_model(self, device_info: dict):
        """Load hardware model from device information."""
        try:
            self.get(self.hardware, device_info["model"])
        except ObjectNotFound:
            new_hardware = self.hardware(
                model=device_info["model"],
                uuid=None,
            )
            self.add(new_hardware)

    def load_firewall_ports(self, device: DiffSyncModel, serial: str, network_id: str, lan_ip: str):  # pylint: disable=too-many-locals,too-many-statements,too-many-branches
        """Load ports of a firewall, cellular, or teleworker device from Meraki dashboard into DiffSync models."""
        mgmt_ports = self.conn.get_management_ports(serial=serial)
        uplink_settings = self.conn.get_uplink_settings(serial=serial)
        lan_ports = self.conn.get_appliance_switchports(network_id=network_id)

        # keep track of whether a primary IP has already been found since we can only assign one
        primary_found = False
        mgmt_ip = None
        for port in mgmt_ports.keys():
            uplink_status = "Planned"
            if serial in self.org_uplink_statuses:
                uplinks = self.org_uplink_statuses[serial]["uplinks"]
                for link in uplinks:
                    if link["interface"] == port and link["status"] == "active":
                        uplink_status = "Active"
            if uplink_settings.get(port):
                port_uplink_settings = uplink_settings[port]
                new_port, loaded = self.get_or_instantiate(
                    self.port,
                    ids={"name": port, "device": device.name},
                    attrs={
                        "description": "",
                        "management": True,
                        "enabled": port_uplink_settings["enabled"],
                        "port_type": "1000base-t",
                        "port_status": uplink_status,
                        "tagging": port_uplink_settings["vlanTagging"]["enabled"],
                        "uuid": None,
                    },
                )
                if loaded:
                    self.add(new_port)
                    device.add_child(new_port)
                    port_svis = port_uplink_settings["svis"]["ipv4"]
                    if port_svis["assignmentMode"] == "static":
                        prefix = ipaddress_interface(ip=port_svis["address"], attr="network.with_prefixlen")
                        self.load_prefix(prefix=prefix)
                        self.load_prefix_location(
                            prefix=prefix,
                            location=self.resolve_location_name(network_id),
                        )
                        if port_uplink_settings["pppoe"]["enabled"]:
                            host_addr = port_svis["address"]
                            mask_length = "32"
                        else:
                            host_addr, mask_length = port_svis["address"].split("/")
                        if uplink_status == "Active":
                            mgmt_ip = port_svis["address"]
                        self.load_ipaddress(
                            host_addr=host_addr,
                            mask_length=mask_length,
                            prefix=prefix,
                        )
                        self.load_ipassignment(
                            host_address=host_addr,
                            dev_name=device.name,
                            port=port,
                            primary=bool(uplink_status == "Active" and not primary_found),
                        )
                if uplink_status == "Active":
                    primary_found = True
        if not mgmt_ip and settings.PLUGINS_CONFIG["nautobot_ssot"].get("meraki_allow_dhcp_mgmt_ips"):
            uplink_ports = self.conn.get_org_uplink_addresses_by_device(serial=serial)
            if uplink_ports:  # Find the mgmt interface from the uplink interfaces
                mgmt_ip, mgmt_port_name = get_mgmt_port_from_uplinks(mgmt_ip=lan_ip, uplink_ports=uplink_ports)
                mgmt_ip_mask_length = 32  # In this case the subnet mask will be set to 32 since we can't get it from the device configuration
                net_prefix = ipaddress_interface(ip=mgmt_ip, attr="network.with_prefixlen")
                try:
                    self.get(self.port, {"name": mgmt_port_name, "device": device.name})
                except ObjectNotFound:
                    mgmt_port = self.port(
                        name=mgmt_port_name,
                        device=device.name,
                        description="",
                        management=True,
                        enabled=True,
                        port_type="1000base-t",
                        port_status="Active",
                        tagging=False,
                        uuid=None,
                    )
                    self.add(mgmt_port)
                    device.add_child(mgmt_port)
                if mgmt_ip:
                    self.load_prefix(prefix=net_prefix)
                    self.load_prefix_location(
                        prefix=net_prefix,
                        location=self.resolve_location_name(network_id),
                    )
                    self.load_ipaddress(
                        host_addr=mgmt_ip,
                        mask_length=mgmt_ip_mask_length,
                        prefix=net_prefix,
                    )
                    self.load_ipassignment(
                        host_address=mgmt_ip,
                        dev_name=device.name,
                        port=mgmt_port_name,
                        primary=True,
                    )

        if lan_ports:
            self.process_lan_ports(device, lan_ports)
        if getattr(self.job, "sync_firewall_lan_ips", False):
            self.load_lan_svis(device=device, network_id=network_id)

    def process_lan_ports(self, device: DiffSyncModel, lan_ports: dict):
        """Load the switchports for a Device into DiffSync models.

        Args:
            device (DiffSyncModel): Loaded Device DiffSyncModel to associate with Port to be loaded.
            lan_ports (dict): Dictionary of switchport data.
        """
        for port in lan_ports:
            new_port, loaded = self.get_or_instantiate(
                self.port,
                ids={"name": str(port["number"]), "device": device.name},
                attrs={
                    "description": "",
                    "management": False,
                    "enabled": port["enabled"],
                    "port_type": "1000base-t",
                    "port_status": "Active",
                    "tagging": bool(port["type"] == "trunk"),
                    "uuid": None,
                },
            )
            if loaded:
                self.add(new_port)
                device.add_child(new_port)

    def load_switch_ports(self, org_switchports: dict, device: DiffSyncModel, serial: str, lan_ip: str):  # pylint: disable=too-many-statements,too-many-branches
        """Load ports of a switch device from Meraki dashboard into DiffSync models."""
        mgmt_ports = self.conn.get_management_ports(serial=serial)

        net_prefix = None
        for port in mgmt_ports.keys():
            try:
                self.get(self.port, {"name": port, "device": device.name})
            except ObjectNotFound:
                mgmt_port = self.port(
                    name=port,
                    device=device.name,
                    description="",
                    management=True,
                    enabled=True,
                    port_type="1000base-t",
                    port_status="Active",
                    tagging=False,
                    uuid=None,
                )
                self.add(mgmt_port)
                device.add_child(mgmt_port)
                if mgmt_ports[port].get("usingStaticIp"):
                    net_prefix = ipaddress_interface(
                        ip=f"{mgmt_ports[port]['staticIp']}/{netmask_to_cidr(netmask=mgmt_ports[port]['staticSubnetMask'])}",
                        attr="network.with_prefixlen",
                    )
                    self.load_prefix(prefix=net_prefix)
                    self.load_prefix_location(
                        prefix=net_prefix,
                        location=self.resolve_location_name(self.device_map[device.name]["networkId"]),
                    )
                    self.load_ipaddress(
                        host_addr=mgmt_ports[port]["staticIp"],
                        mask_length=netmask_to_cidr(mgmt_ports[port]["staticSubnetMask"]),
                        prefix=net_prefix,
                    )
                    self.load_ipassignment(
                        host_address=mgmt_ports[port]["staticIp"],
                        dev_name=device.name,
                        port=port,
                        primary=True,
                    )
        # If mgmt IP is obtained through DHCP we should get it through uplink ports (if allowed by meraki_allow_dhcp_mgmt_ips setting).
        if (not net_prefix) and settings.PLUGINS_CONFIG["nautobot_ssot"].get("meraki_allow_dhcp_mgmt_ips"):
            uplink_ports = self.conn.get_org_uplink_addresses_by_device(serial=serial)
            if uplink_ports:  # Find the mgmt interface from the uplink interfaces
                mgmt_ip, mgmt_port_name = get_mgmt_port_from_uplinks(mgmt_ip=lan_ip, uplink_ports=uplink_ports)
                net_prefix = ipaddress_interface(ip=mgmt_ip, attr="network.with_prefixlen")
                mgmt_ip_mask_length = 32  # In this case the subnet mask will be set to 32 since we can't get it from the device configuration
                try:
                    self.get(self.port, {"name": mgmt_port_name, "device": device.name})
                except ObjectNotFound:
                    mgmt_port = self.port(
                        name=mgmt_port_name,
                        device=device.name,
                        description="",
                        management=True,
                        enabled=True,
                        port_type="1000base-t",
                        port_status="Active",
                        tagging=False,
                        uuid=None,
                    )
                    self.add(mgmt_port)
                    device.add_child(mgmt_port)
                if mgmt_ip:
                    self.load_prefix(prefix=net_prefix)
                    self.load_prefix_location(
                        prefix=net_prefix,
                        location=self.resolve_location_name(self.device_map[device.name]["networkId"]),
                    )
                    self.load_ipaddress(
                        host_addr=mgmt_ip,
                        mask_length=mgmt_ip_mask_length,
                        prefix=net_prefix,
                    )
                    self.load_ipassignment(
                        host_address=mgmt_ip,
                        dev_name=device.name,
                        port=mgmt_port_name,
                        primary=True,
                    )
        # If mgmt IP is obtained through DHCP we should get it through uplink ports (if allowed by meraki_allow_dhcp_mgmt_ips setting).
        if (not net_prefix) and settings.PLUGINS_CONFIG["nautobot_ssot"].get("meraki_allow_dhcp_mgmt_ips"):
            uplink_ports = self.conn.get_org_uplink_addresses_by_device(serial=serial)
            if uplink_ports:  # Find the mgmt interface from the uplink interfaces
                mgmt_ip, mgmt_port_name = get_mgmt_port_from_uplinks(mgmt_ip=lan_ip, uplink_ports=uplink_ports)
                net_prefix = ipaddress_interface(ip=mgmt_ip, attr="network.with_prefixlen")
                mgmt_ip_mask_length = 32  # In this case the subnet mask will be set to 32 since we can't get it from the device configuration
                try:
                    self.get(self.port, {"name": mgmt_port_name, "device": device.name})
                except ObjectNotFound:
                    mgmt_port = self.port(
                        name=mgmt_port_name,
                        device=device.name,
                        description="",
                        management=True,
                        enabled=True,
                        port_type="1000base-t",
                        port_status="Active",
                        tagging=False,
                        uuid=None,
                    )
                    self.add(mgmt_port)
                    device.add_child(mgmt_port)
                if mgmt_ip:
                    self.load_prefix(prefix=net_prefix)
                    self.load_prefix_location(
                        prefix=net_prefix,
                        location=self.resolve_location_name(self.device_map[device.name]["networkId"]),
                    )
                    self.load_ipaddress(
                        host_addr=mgmt_ip,
                        mask_length=mgmt_ip_mask_length,
                        prefix=net_prefix,
                    )
                    self.load_ipassignment(
                        host_address=mgmt_ip,
                        dev_name=device.name,
                        port=mgmt_port_name,
                        primary=True,
                    )
        # If mgmt IP is obtained through DHCP we should get it through uplink ports (if allowed by meraki_allow_dhcp_mgmt_ips setting).
        if (not net_prefix) and settings.PLUGINS_CONFIG["nautobot_ssot"].get("meraki_allow_dhcp_mgmt_ips"):
            uplink_ports = self.conn.get_org_uplink_addresses_by_device(serial=serial)
            if uplink_ports:  # Find the mgmt interface from the uplink interfaces
                mgmt_ip, mgmt_port_name = get_mgmt_port_from_uplinks(mgmt_ip=lan_ip, uplink_ports=uplink_ports)
                net_prefix = ipaddress_interface(ip=mgmt_ip, attr="network.with_prefixlen")
                mgmt_ip_mask_length = 32  # In this case the subnet mask will be set to 32 since we can't get it from the device configuration
                try:
                    self.get(self.port, {"name": mgmt_port_name, "device": device.name})
                except ObjectNotFound:
                    mgmt_port = self.port(
                        name=mgmt_port_name,
                        device=device.name,
                        description="",
                        management=True,
                        enabled=True,
                        port_type="1000base-t",
                        port_status="Active",
                        tagging=False,
                        uuid=None,
                    )
                    self.add(mgmt_port)
                    device.add_child(mgmt_port)
                if mgmt_ip:
                    self.load_prefix(prefix=net_prefix)
                    self.load_prefix_location(
                        prefix=net_prefix,
                        location=self.resolve_location_name(self.device_map[device.name]["networkId"]),
                    )
                    self.load_ipaddress(
                        host_addr=mgmt_ip,
                        mask_length=mgmt_ip_mask_length,
                        prefix=net_prefix,
                    )
                    self.load_ipassignment(
                        host_address=mgmt_ip,
                        dev_name=device.name,
                        port=mgmt_port_name,
                        primary=True,
                    )
        # If mgmt IP is obtained through DHCP we should get it through uplink ports (if allowed by meraki_allow_dhcp_mgmt_ips setting).
        if (not net_prefix) and settings.PLUGINS_CONFIG["nautobot_ssot"].get("meraki_allow_dhcp_mgmt_ips"):
            uplink_ports = self.conn.get_org_uplink_addresses_by_device(serial=serial)
            if uplink_ports:  # Find the mgmt interface from the uplink interfaces
                mgmt_ip, mgmt_port_name = get_mgmt_port_from_uplinks(mgmt_ip=lan_ip, uplink_ports=uplink_ports)
                net_prefix = ipaddress_interface(ip=mgmt_ip, attr="network.with_prefixlen")
                mgmt_ip_mask_length = 32  # In this case the subnet mask will be set to 32 since we can't get it from the device configuration
                try:
                    self.get(self.port, {"name": mgmt_port_name, "device": device.name})
                except ObjectNotFound:
                    mgmt_port = self.port(
                        name=mgmt_port_name,
                        device=device.name,
                        description="",
                        management=True,
                        enabled=True,
                        port_type="1000base-t",
                        port_status="Active",
                        tagging=False,
                        uuid=None,
                    )
                    self.add(mgmt_port)
                    device.add_child(mgmt_port)
                if mgmt_ip:
                    self.load_prefix(prefix=net_prefix)
                    self.load_prefix_location(
                        prefix=net_prefix,
                        location=self.resolve_location_name(self.device_map[device.name]["networkId"]),
                    )
                    self.load_ipaddress(
                        host_addr=mgmt_ip,
                        mask_length=mgmt_ip_mask_length,
                        prefix=net_prefix,
                    )
                    self.load_ipassignment(
                        host_address=mgmt_ip,
                        dev_name=device.name,
                        port=mgmt_port_name,
                        primary=True,
                    )
        # If mgmt IP is obtained through DHCP we should get it through uplink ports (if allowed by meraki_allow_dhcp_mgmt_ips setting).
        if (not net_prefix) and settings.PLUGINS_CONFIG["nautobot_ssot"].get("meraki_allow_dhcp_mgmt_ips"):
            uplink_ports = self.conn.get_org_uplink_addresses_by_device(serial=serial)
            if uplink_ports:  # Find the mgmt interface from the uplink interfaces
                mgmt_ip, mgmt_port_name = get_mgmt_port_from_uplinks(mgmt_ip=lan_ip, uplink_ports=uplink_ports)
                net_prefix = ipaddress_interface(ip=mgmt_ip, attr="network.with_prefixlen")
                mgmt_ip_mask_length = 32  # In this case the subnet mask will be set to 32 since we can't get it from the device configuration
                try:
                    self.get(self.port, {"name": mgmt_port_name, "device": device.name})
                except ObjectNotFound:
                    mgmt_port = self.port(
                        name=mgmt_port_name,
                        device=device.name,
                        description="",
                        management=True,
                        enabled=True,
                        port_type="1000base-t",
                        port_status="Active",
                        tagging=False,
                        uuid=None,
                    )
                    self.add(mgmt_port)
                    device.add_child(mgmt_port)
                if mgmt_ip:
                    self.load_prefix(prefix=net_prefix)
                    self.load_prefix_location(
                        prefix=net_prefix,
                        location=self.resolve_location_name(self.device_map[device.name]["networkId"]),
                    )
                    self.load_ipaddress(
                        host_addr=mgmt_ip,
                        mask_length=mgmt_ip_mask_length,
                        prefix=net_prefix,
                    )
                    self.load_ipassignment(
                        host_address=mgmt_ip,
                        dev_name=device.name,
                        port=mgmt_port_name,
                        primary=True,
                    )
        # If mgmt IP is obtained through DHCP we should get it through uplink ports (if allowed by meraki_allow_dhcp_mgmt_ips setting).
        if (not net_prefix) and settings.PLUGINS_CONFIG["nautobot_ssot"].get("meraki_allow_dhcp_mgmt_ips"):
            uplink_ports = self.conn.get_org_uplink_addresses_by_device(serial=serial)
            if uplink_ports:  # Find the mgmt interface from the uplink interfaces
                mgmt_ip, mgmt_port_name = get_mgmt_port_from_uplinks(mgmt_ip=lan_ip, uplink_ports=uplink_ports)
                net_prefix = ipaddress_interface(ip=mgmt_ip, attr="network.with_prefixlen")
                mgmt_ip_mask_length = 32  # In this case the subnet mask will be set to 32 since we can't get it from the device configuration
                try:
                    self.get(self.port, {"name": mgmt_port_name, "device": device.name})
                except ObjectNotFound:
                    mgmt_port = self.port(
                        name=mgmt_port_name,
                        device=device.name,
                        description="",
                        management=True,
                        enabled=True,
                        port_type="1000base-t",
                        port_status="Active",
                        tagging=False,
                        uuid=None,
                    )
                    self.add(mgmt_port)
                    device.add_child(mgmt_port)
                if mgmt_ip:
                    self.load_prefix(prefix=net_prefix)
                    self.load_prefix_location(
                        prefix=net_prefix,
                        location=self.resolve_location_name(self.device_map[device.name]["networkId"]),
                    )
                    self.load_ipaddress(
                        host_addr=mgmt_ip,
                        mask_length=mgmt_ip_mask_length,
                        prefix=net_prefix,
                    )
                    self.load_ipassignment(
                        host_address=mgmt_ip,
                        dev_name=device.name,
                        port=mgmt_port_name,
                        primary=True,
                    )

        if serial in org_switchports:
            for port in org_switchports[serial]["ports"]:
                new_port = self.port(
                    name=port["portId"],
                    device=device.name,
                    description=port.get("name") or "",
                    management=False,
                    enabled=port["enabled"],
                    port_type="1000base-t",
                    port_status="Active",
                    tagging=bool(port["type"] == "trunk"),
                    uuid=None,
                )
                self.add(new_port)
                device.add_child(new_port)

    def load_ap_ports(self, device: DiffSyncModel, serial: str):
        """Load ports of a MR device from Meraki dashboard into DiffSync models."""
        mgmt_ports = self.conn.get_management_ports(serial=serial)
        net_prefix = None
        for port in mgmt_ports.keys():
            try:
                self.get(self.port, {"name": port, "device": device.name})
            except ObjectNotFound:
                new_port = self.port(
                    name=port,
                    device=device.name,
                    description="",
                    management=True,
                    enabled=True,
                    port_type="1000base-t",
                    port_status="Active",
                    tagging=False,
                    uuid=None,
                )
                self.add(new_port)
                device.add_child(new_port)
                if mgmt_ports[port].get("usingStaticIp"):
                    net_prefix = ipaddress_interface(
                        ip=f"{mgmt_ports[port]['staticIp']}/{netmask_to_cidr(netmask=mgmt_ports[port]['staticSubnetMask'])}",
                        attr="network.with_prefixlen",
                    )
                    self.load_prefix(prefix=net_prefix)
                    self.load_prefix_location(
                        prefix=net_prefix,
                        location=self.resolve_location_name(self.device_map[device.name]["networkId"]),
                    )
                    self.load_ipaddress(
                        host_addr=mgmt_ports[port]["staticIp"],
                        mask_length=netmask_to_cidr(mgmt_ports[port]["staticSubnetMask"]),
                        prefix=net_prefix,
                    )
                    self.load_ipassignment(
                        host_address=mgmt_ports[port]["staticIp"],
                        dev_name=device.name,
                        port=port,
                        primary=True,
                    )

        uplink_ports = self.conn.get_org_uplink_addresses_by_device(serial=serial)

        if uplink_ports:
            for port in uplink_ports[0]["uplinks"]:
                self.load_ap_uplink_ports(device=device, port=port, prefix=net_prefix)

    def load_ap_uplink_ports(self, device: MerakiDevice, port: dict, prefix: str = ""):
        """Load uplink ports of an AP device.

        Args:
            device (MerakiDevice): The device DiffSync model
            port (dict): Port dictionary containing interface and address information
        """
        if self.job.debug:
            self.job.logger.debug(f"Processing uplink port {port['interface']} for device {device.name}")
        ap_port, loaded = self.get_or_instantiate(
            self.port,
            ids={"name": port["interface"], "device": device.name},
            attrs={
                "description": "",
                "management": True,
                "enabled": True,
                "port_type": "1000base-t",
                "port_status": "Active",
                "tagging": False,
                "uuid": None,
            },
        )
        if loaded:
            device.add_child(ap_port)
        if port.get("addresses"):
            for addr in port["addresses"]:
                if self.job.debug:
                    self.job.logger.debug(f"Processing uplink address {addr['address']} for device {device.name}")
                if addr["protocol"] == "ipv4":
                    prefix_length = 32
                    if prefix and is_ip_within(ip=addr["address"], ip_compare=prefix):
                        prefix_length = ipaddress_network(ip=prefix, attr="prefixlen")
                    else:
                        prefix = ipaddress_interface(ip=addr["address"], attr="network.with_prefixlen")
                else:
                    prefix_length = 128
                    prefix = ipaddress_interface(ip=addr["address"], attr="network.with_prefixlen")
                self.load_prefix(prefix=prefix)
                self.load_prefix_location(
                    prefix=prefix,
                    location=self.resolve_location_name(self.device_map[device.name]["networkId"]),
                )
                self.load_ipaddress(host_addr=addr["address"], mask_length=prefix_length, prefix=prefix)
                self.load_ipassignment(
                    host_address=addr["address"],
                    dev_name=device.name,
                    port=port["interface"],
                    primary=True,
                )

    def load_prefix(self, prefix: str):
        """Load Prefixes of devices into DiffSync models."""
        if self.tenant:
            namespace = self.tenant.name
        else:
            namespace = "Global"
        self.get_or_instantiate(
            self.prefix,
            ids={"prefix": prefix, "namespace": namespace},
            attrs={"tenant": self.tenant.name if self.tenant else None, "uuid": None},
        )

    def load_prefix_location(self, prefix: str, location: str):
        """Load Prefix Locations of devices into DiffSync models."""
        self.get_or_instantiate(
            self.prefixlocation,
            ids={"prefix": prefix, "location": location},
            attrs={"uuid": None},
        )

    def load_ipaddress(self, host_addr: str, mask_length: int, prefix: str):
        """Load IPAddresses of devices into DiffSync models."""
        try:
            found_ip = self.get(
                self.ipaddress, {"host": host_addr, "tenant": self.tenant.name if self.tenant else None}
            )
            if found_ip.mask_length != mask_length or found_ip.prefix != prefix:
                self.job.logger.error(
                    f"IPAddress {host_addr}/{mask_length} already loaded. Loaded object using {found_ip.mask_length} mask in {found_ip.prefix}."
                )
        except ObjectNotFound:
            # If the IPAddress does not exist, load it
            if self.job.debug:
                self.job.logger.debug(f"Loading IPAddress {host_addr}/{mask_length} in {prefix}.")
            new_ip = self.ipaddress(
                host=host_addr,
                mask_length=mask_length,
                prefix=prefix,
                tenant=self.tenant.name if self.tenant else None,
            )
            self.add(new_ip)

    def load_ipassignment(self, host_address: str, dev_name: str, port: str, primary: bool):
        """Load IPAddressesToInterface of devices into DiffSync models."""
        namespace = self.tenant.name if self.tenant else "Global"
        try:
            self.get(
                self.ipassignment, {"address": host_address, "device": dev_name, "namespace": namespace, "port": port}
            )
        except ObjectNotFound:
            new_map = self.ipassignment(
                address=host_address,
                namespace=namespace,
                device=dev_name,
                port=port,
                primary=primary,
                uuid=None,
            )
            self.add(new_map)

    def load_lan_svis(self, device: DiffSyncModel, network_id: str):
        """Load LAN SVI interfaces, gateway IPs, and prefixes for MX/MG/Z devices."""
        appliance_vlans_settings = self.conn.get_appliance_vlans_settings(network_id=network_id)
        if appliance_vlans_settings.get("vlansEnabled") is True:
            vlans = self.conn.get_appliance_vlans(network_id=network_id)
            for vlan in vlans:
                vlan_id = vlan.get("id")
                subnet = vlan.get("subnet")
                appliance_ip = vlan.get("applianceIp")
                if not vlan_id or not subnet or not appliance_ip:
                    if self.job.debug:
                        self.job.logger.debug(
                            f"Skipping VLAN SVI for {device.name}: missing id, subnet, or appliance IP."
                        )
                    continue
                svi = {
                    "vlan_id": vlan_id,
                    "subnet": subnet,
                    "appliance_ip": appliance_ip,
                    # The getNetworkApplianceVlans endpoint has no description field, so use the VLAN name instead.
                    "description": vlan.get("name") or "",
                }
                self.load_lan_svi_record(device=device, network_id=network_id, svi=svi)
        elif appliance_vlans_settings.get("vlansEnabled") is False:
            lan = self.conn.get_appliance_single_lan(network_id=network_id)
            subnet = lan.get("subnet")
            appliance_ip = lan.get("applianceIp")
            if not subnet or not appliance_ip:
                if self.job.debug:
                    self.job.logger.debug(f"Skipping single-LAN SVI for {device.name}: missing subnet or appliance IP.")
                return
            svi = {
                "vlan_id": "1",
                "subnet": subnet,
                "appliance_ip": appliance_ip,
                "description": "Single LAN (VLANs disabled in Meraki)",
            }
            self.load_lan_svi_record(device=device, network_id=network_id, svi=svi)
        else:
            if self.job.debug:
                self.job.logger.debug(f"Unable to determine VLAN mode for network {network_id}; skipping LAN SVI load.")

    def load_lan_svi_record(
        self,
        device: DiffSyncModel,
        network_id: str,
        svi: dict,
    ):
        """Create/update Interface, Prefix, IPAddress, and IPAssignment for one MX/MG/Z SVI."""
        vlan_id = svi["vlan_id"]
        subnet = svi["subnet"]
        appliance_ip = svi["appliance_ip"]
        description = svi.get("description") or ""

        port_name = f"Vlan{vlan_id}"
        new_port, loaded = self.get_or_instantiate(
            self.port,
            ids={"name": port_name, "device": device.name},
            attrs={
                "description": description,
                "management": False,
                "enabled": True,
                "port_type": "virtual",
                "port_status": "Active",
                "tagging": False,
                "uuid": None,
            },
        )
        if loaded:
            self.add(new_port)
            device.add_child(new_port)

        prefix = ipaddress_network(ip=subnet, attr="with_prefixlen")
        self.load_prefix(prefix=prefix)
        self.load_prefix_location(
            prefix=prefix,
            location=self.conn.network_map[network_id]["name"],
        )

        mask_length = ipaddress_network(ip=subnet, attr="prefixlen")
        self.load_ipaddress(
            host_addr=appliance_ip,
            mask_length=mask_length,
            prefix=prefix,
        )
        self.load_ipassignment(
            host_address=appliance_ip,
            dev_name=device.name,
            port=port_name,
            primary=False,
        )

    def load(self):
        """Load data from Meraki into DiffSync models."""
        if self.conn.validate_organization_exists():
            # Check If has been defined default location to use for imported objects.
            devices = self.get_org_devices()
            if not self.job.location:
                self.load_networks(devices=devices)
            self.load_devices(devices=devices)
        else:
            self.job.logger.error("Specified organization ID not found in Meraki dashboard.")
            raise JobException("Incorrect Organization ID specified.")
