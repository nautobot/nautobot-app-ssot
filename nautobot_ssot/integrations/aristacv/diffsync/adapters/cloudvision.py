"""DiffSync adapter for Arista CloudVision."""

import ipaddress
import re

import arista.tag.v2 as TAG
from diffsync import Adapter
from diffsync.exceptions import ObjectAlreadyExists, ObjectNotFound
from nautobot.core.settings_funcs import is_truthy
from pydantic import ValidationError

from nautobot_ssot.integrations.aristacv.constants import CUSTOM_FIELD_PREFIX
from nautobot_ssot.integrations.aristacv.diffsync.models.cloudvision import (
    CloudvisionCustomField,
    CloudvisionDevice,
    CloudvisionIPAddress,
    CloudvisionIPAssignment,
    CloudvisionNamespace,
    CloudvisionPort,
    CloudvisionPrefix,
)
from nautobot_ssot.integrations.aristacv.types import CloudVisionAppConfig
from nautobot_ssot.integrations.aristacv.utils import cloudvision
from nautobot_ssot.utils.name_filter import NameFilter


class CloudvisionAdapter(Adapter):
    """DiffSync adapter implementation for CloudVision user-defined device tags."""

    device = CloudvisionDevice
    port = CloudvisionPort
    namespace = CloudvisionNamespace
    prefix = CloudvisionPrefix
    ipaddr = CloudvisionIPAddress
    ipassignment = CloudvisionIPAssignment
    cf = CloudvisionCustomField

    top_level = ["device", "namespace", "prefix", "ipaddr", "ipassignment", "cf"]

    def __init__(self, *args, job=None, conn: cloudvision.CloudvisionApi, device_filter=None, **kwargs):
        """Initialize the CloudVision DiffSync adapter."""
        super().__init__(*args, **kwargs)
        self.job = job
        self.conn = conn
        self.device_filter = device_filter or NameFilter()

    def load_devices(self):
        """Load devices from CloudVision."""
        config: CloudVisionAppConfig = self.job.app_config
        if config.hostname_patterns and not (config.site_mappings and config.role_mappings):
            self.job.logger.warning(
                "Configuration found for aristacv_hostname_patterns but no aristacv_site_mappings or aristacv_role_mappings. Please ensure your mappings are defined."
            )
        if config.create_controller:
            cvp_version = self.conn.get_version()
            cvp_ver_cf = self.cf(name="arista_eos", value=cvp_version, device_name="CloudVision")
            try:
                self.add(cvp_ver_cf)
            except ObjectAlreadyExists as err:
                self.job.logger.warning(
                    f"Unable to add CustomField for EOS Version for CloudVision device as already exists. {err}"
                )
            new_cvp = self.device(
                name="CloudVision",
                serial="",
                status="Active",
                device_model="CloudVision",
                version=cvp_version,
                uuid=None,
            )
            try:
                self.add(new_cvp)
            except ObjectAlreadyExists as err:
                self.job.logger.warning(f"Error attempting to add CloudVision device. {err}")

        for index, dev in enumerate(self.conn.get_inventory()):
            dev_status = "Active" if dev["streamingStatus"] == "active" else "Offline"
            if config.import_active and dev_status != "Active":
                continue
            if self.job.debug:
                self.job.logger.info(f"Loading {index + 1}° device")
            if dev["hostname"] != "":
                if not self.device_filter.matches(dev["hostname"]):
                    if self.job.debug:
                        self.job.logger.debug(f"Skipping {dev['hostname']} due to the device name filter.")
                    continue
                new_device = self.device(
                    name=dev["hostname"],
                    serial=dev["serialNumber"],
                    status=dev_status,
                    device_model=dev["modelName"],
                    version=dev["version"],
                    uuid=None,
                )
                try:
                    self.add(new_device)
                except ObjectAlreadyExists as err:
                    self.job.logger.warning(
                        f"Duplicate device {dev['hostname']} {dev['serialNumber']} found and ignored. {err}"
                    )
                    continue
                self.load_interfaces(device=new_device)
                primary_ip = dev["ipAddress"]
                self.load_ip_addresses(dev=new_device, primary_ip=primary_ip)
                self.load_device_tags(device=new_device)
            else:
                self.job.logger.warning(f"Device {dev} is missing hostname so won't be imported.")
                continue

    def load_interfaces(self, device):
        """Load device interface from CloudVision."""
        chassis_type = cloudvision.get_device_type(client=self.conn, dId=device.serial)
        if self.job.debug:
            self.job.logger.debug(f"Chassis type for {device.name} is {chassis_type}.")
        port_info = []
        if chassis_type == "modular":
            port_info = cloudvision.get_interfaces_chassis(client=self.conn, dId=device.serial)
        elif chassis_type == "fixedSystem":
            port_info = cloudvision.get_interfaces_fixed(client=self.conn, dId=device.serial)
        elif chassis_type == "Unknown":
            self.job.logger.warning(
                f"Unable to determine chassis type for {device.name} so will be unable to retrieve interfaces."
            )
            return None

        # Port-Channels are prepended so they exist in the DiffSync store before their
        # members, which lets the Nautobot side resolve the lag FK on first sync.
        port_channels = cloudvision.get_interfaces_port_channel(client=self.conn, dId=device.serial)
        port_info = port_channels + port_info

        member_map = cloudvision.get_port_channel_members(client=self.conn, dId=device.serial)
        mode_map = cloudvision.get_all_interface_modes(client=self.conn, dId=device.serial)
        transceiver_map = cloudvision.get_all_interface_transceivers(client=self.conn, dId=device.serial)
        description_map = cloudvision.get_all_interface_descriptions(client=self.conn, dId=device.serial)

        if self.job.debug:
            self.job.logger.debug(f"Device being loaded: {device.name}. Port: {port_info}.")

        for port in port_info:
            if self.job.debug:
                self.job.logger.debug(f"Port {port['interface']} being loaded for {device.name}.")

            port_mode = mode_map.get(port["interface"], "Unknown")
            transceiver = transceiver_map.get(port["interface"], "Unknown")

            if transceiver == "Unknown":
                # Breakout transceivers, ie 40G -> 4x10G, shows up as 4 interfaces and requires looking at base interface to find transceiver, ie Ethernet1 if Ethernet1/1
                base_port_name = re.sub(r"/\d", "", port["interface"])
                transceiver = transceiver_map.get(base_port_name, "Unknown")
            port_description = description_map.get(port["interface"], "")
            port_status = cloudvision.get_interface_status(port_info=port)
            port_type = cloudvision.get_port_type(port_info=port, transceiver=transceiver)
            if port["interface"] != "":
                new_port = self.port(
                    name=port["interface"],
                    device=device.name,
                    description=port_description,
                    mac_addr=port["mac_addr"] if port.get("mac_addr") else "",
                    mode="tagged" if port_mode == "trunk" else "access",
                    mtu=port["mtu"] if port.get("mtu") else 1500,
                    enabled=port.get("enabled", False),
                    status=port_status,
                    port_type=port_type,
                    lag=member_map.get(port["interface"]),
                    uuid=None,
                )
                try:
                    self.add(new_port)
                    device.add_child(new_port)
                    if self.job.debug:
                        self.job.logger.debug(
                            f"""Added {port['interface']} for {device.name}. \n description: {port_description}\n enabled: {port['enabled']}\n status: {port_status}\n transceiver: {transceiver}\n port_type: {port_type}\n mode: {port_mode}"""
                        )
                except ObjectAlreadyExists as err:
                    self.job.logger.warning(
                        f"Duplicate port {port['interface']} found for {device.name} and ignored. {err}"
                    )

    def load_ip_addresses(self, dev: device, primary_ip: str):
        """Load IP addresses from CloudVision."""
        dev_ip_intfs = cloudvision.get_ip_interfaces(client=self.conn, dId=dev.serial)
        for intf in dev_ip_intfs:
            if self.job.debug:
                self.job.logger.info(f"Loading interface {intf['interface']} on {dev.name} for {intf['address']}.")
            try:
                _ = self.get(self.port, {"name": intf["interface"], "device": dev.name})
            except ObjectNotFound:
                new_port = self.port(
                    name=intf["interface"],
                    device=dev.name,
                    description=cloudvision.get_routed_interface_description(
                        client=self.conn, dId=dev.serial, interface=intf["interface"]
                    ),
                    mac_addr="",
                    enabled=True,
                    mode="access",
                    mtu=65535,
                    port_type=cloudvision.get_port_type(port_info={"interface": intf["interface"]}, transceiver=""),
                    status="Active",
                    uuid=None,
                )
                self.add(new_port)
                try:
                    device = self.get(self.device, dev.name)
                    device.add_child(new_port)
                except ObjectNotFound as err:
                    self.job.logger.warning(
                        f"Unable to find device {dev.name} to assign port {intf['interface']}. {err}"
                    )

            if self.job.debug:
                self.job.logger.info(
                    f"Attempting to load IP Address {intf['address']} for {intf['interface']} on {dev.name}."
                )
            intf_vrf = cloudvision.get_interface_vrf(client=self.conn, dId=dev.serial, interface=intf["interface"])
            if intf["address"] and intf["address"] not in ["none", "0.0.0.0/0"]:
                prefix = ipaddress.ip_interface(intf["address"]).network.with_prefixlen
                self.get_or_instantiate(self.namespace, ids={"name": intf_vrf})
                self.get_or_instantiate(
                    self.prefix,
                    ids={"prefix": prefix, "namespace": intf_vrf},
                )
                new_ip = self.ipaddr(
                    address=intf["address"],
                    prefix=prefix,
                    namespace=intf_vrf,
                    uuid=None,
                )
                try:
                    self.add(new_ip)
                except ObjectAlreadyExists as err:
                    if self.job.debug:
                        self.job.logger.info(
                            f"Unable to load {intf['address']}. IPAddress already in diffsync store. {err}"
                        )
                self.get_or_instantiate(
                    self.ipassignment,
                    ids={
                        "address": intf["address"],
                        "namespace": intf_vrf,
                        "device": dev.name,
                        "interface": intf["interface"],
                    },
                    attrs={"primary": str(ipaddress.ip_interface(intf["address"]).ip) == primary_ip},
                )

    def load_device_tags(self, device):
        """Load device tags from CloudVision."""
        system_tags = cloudvision.get_tags_by_type(
            client=self.conn.comm_channel, logger=self.job.logger, creator_type=TAG.models.CREATOR_TYPE_SYSTEM
        )
        dev_tags = [
            tag
            for tag in cloudvision.get_device_tags(client=self.conn.comm_channel, device_id=device.serial)
            if tag in system_tags
        ]

        # Check if topology_type tag exists
        list_of_tag_names = [value["label"] for value in dev_tags]
        if "topology_type" not in list_of_tag_names:
            dev_tags.append({"label": "topology_type", "value": "-"})

        for tag in dev_tags:
            if tag["label"] in ["hostname", "serialnumber", "Container", "vrf"]:
                continue
            if tag["label"] == "mpls" or tag["label"] == "ztp":
                tag["value"] = is_truthy(tag["value"])

            if tag["value"] in ["true", "false"]:
                tag["value"] = is_truthy(tag["value"])

            try:
                new_cf = self.cf(
                    name=f"{CUSTOM_FIELD_PREFIX}{tag['label']}",
                    value=tag["value"],
                    device_name=device.name,
                )
                self.add(new_cf)
            except ObjectAlreadyExists:
                if self.job.debug:
                    self.job.logger.info(f"Duplicate tag encountered for {tag['label']} on device {device.name}")
            except ValidationError as ve:
                self.job.logger.warning(f"Pydantic Validation Error for CustomField: {ve}")

    def load(self):
        """Load devices and associated data from CloudVision."""
        self.load_devices()
