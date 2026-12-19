"""Nautobot Ssot Librenms Adapter for LibreNMS SSoT app."""

import json
import os

from diffsync import Adapter
from diffsync.enum import DiffSyncModelFlags
from diffsync.exceptions import ObjectAlreadyExists, ObjectNotFound
from django.core.exceptions import ValidationError
from netutils.lib_mapper import ANSIBLE_LIB_MAPPER_REVERSE

from nautobot_ssot.exceptions import RequestConnectError
from nautobot_ssot.integrations.librenms.constants import (
    LIBRENMS_LIB_MAPPER,
    PLUGIN_CFG,
    librenms_status_map,
    os_manufacturer_map,
)
from nautobot_ssot.integrations.librenms.diffsync.models.base import Port
from nautobot_ssot.integrations.librenms.diffsync.models.librenms import (
    LibrenmsDevice,
    LibrenmsLocation,
)
from nautobot_ssot.integrations.librenms.utils import (
    has_required_values,
    normalize_device_hostname,
    normalize_gps_coordinates,
)
from nautobot_ssot.integrations.librenms.utils.librenms import LibreNMSApi
from nautobot_ssot.integrations.librenms.utils.nautobot import (
    clear_network_driver_caches,
    librenms_os_to_network_driver,
)
from nautobot_ssot.integrations.librenms.utils.ports import (
    INTERFACE_MODE_FULL,
    INTERFACE_MODE_PORT_ID,
    PORT_COLUMNS,
    librenms_interface_type,
    librenms_port_attributes,
)
from nautobot_ssot.utils import parse_hostname_for_location, parse_hostname_for_role


class LibrenmsAdapter(Adapter):
    """DiffSync adapter for LibreNMS."""

    location = LibrenmsLocation
    device = LibrenmsDevice
    # Ports are only loaded by the LibreNMS to Nautobot job, so nothing is ever written back to LibreNMS.
    port = Port

    top_level = ["location", "device"]

    def __init__(  # pylint: disable=too-many-arguments
        self,
        *args,
        job=None,
        sync=None,
        librenms_api: LibreNMSApi,
        device_group: str = None,
        interface_mode: str = None,
        interface_name_field: str = "ifName",
        **kwargs,
    ):
        """Initialize LibreNMS.

        Args:
            job (object, optional): LibreNMS job. Defaults to None.
            sync (object, optional): LibreNMS DiffSync. Defaults to None.
            librenms_api (LibreNMSApi): LibreNMS API client connection object.
            device_group (str, optional): Only load Devices in this LibreNMS device group. Defaults to None.
            interface_mode (str, optional): `port_id` or `full` to load ports, None to skip them. Defaults to None.
            interface_name_field (str, optional): Port field used as the Interface name, `ifName` or `ifDescr`.
                Defaults to "ifName".
        """
        super().__init__(*args, **kwargs)
        self.job = job
        self.sync = sync
        self.lnms_api = librenms_api
        self.device_group = device_group
        self.interface_mode = interface_mode
        self.interface_name_field = interface_name_field
        self.failed_import_devices = []
        # Read once per sync so both adapters and ensure_platform agree within a run.
        self.consolidated_platforms = bool(PLUGIN_CFG.get("librenms_consolidated_platforms", False))
        self.platform_resolutions = {}  # os -> platform, for the summary log

    def load_location(self, location: dict):
        """Load Location objects from LibreNMS into DiffSync models."""
        if self.job.debug:
            self.job.logger.debug(f'LibreNMS Adapter Loading LibreNMS Location {location["location"]}')

        try:
            self.get(self.location, location["location"])
        except ObjectNotFound:
            _latitude = None
            _longitude = None
            if location["lat"]:
                _latitude = normalize_gps_coordinates(location["lat"])
            if location["lng"]:
                _longitude = normalize_gps_coordinates(location["lng"])
            new_location = self.location(
                name=location["location"],
                status="Active",
                location_type=self.job.location_type.name,
                latitude=_latitude,
                longitude=_longitude,
                system_of_record=os.getenv("NAUTOBOT_SSOT_LIBRENMS_SYSTEM_OF_RECORD", "LibreNMS"),
            )
            self.add(new_location)

    def load_device(self, device: dict):
        """Load Device objects from LibreNMS into DiffSync models."""
        # Ensure device is a dictionary
        if not isinstance(device, dict):
            self.job.logger.warning(f"Device data is not a dictionary: {type(device)} - {device}")
            self.failed_import_devices.append(device)
            return

        # Get the hostname field to use
        hostname_field = (
            os.getenv("NAUTOBOT_SSOT_LIBRENMS_HOSTNAME_FIELD", "sysName")
            if self.job.hostname_field == "env_var"
            else self.job.hostname_field or "sysName"
        )

        if self.job.debug:
            self.job.logger.debug(f"LibreNMS Adapter Loading LibreNMS Device {device[hostname_field]}")

        if device["os"] != "ping":
            if device["type"] in PLUGIN_CFG.get("librenms_permitted_values", {}).get("role", []):
                normalized_name = normalize_device_hostname(device[hostname_field], self.job)
                if isinstance(normalized_name, str):
                    # Convert JSONVar to proper data type if needed
                    location_map = self.job.location_map
                    if location_map and hasattr(location_map, "__str__") and not isinstance(location_map, dict):
                        try:
                            location_map = json.loads(str(location_map))
                            # If the parsed JSON is empty or None, fall back to device location
                            if not location_map:
                                location_map = {"name": device["location"], "parent": device["location"]}
                        except (json.JSONDecodeError, TypeError):
                            location_map = {"name": device["location"], "parent": device["location"]}
                    elif not location_map or (hasattr(location_map, "__len__") and len(location_map) == 0):
                        # Handle empty job form variable or empty dict/list
                        location_map = {"name": device["location"], "parent": device["location"]}

                    hostname_map = self.job.hostname_map
                    if hostname_map and hasattr(hostname_map, "__str__") and not isinstance(hostname_map, list):
                        try:
                            hostname_map = json.loads(str(hostname_map))
                            # If the parsed JSON is empty or None, set to None
                            if not hostname_map:
                                hostname_map = None
                        except (json.JSONDecodeError, TypeError):
                            hostname_map = None
                    elif not hostname_map or (hasattr(hostname_map, "__len__") and len(hostname_map) == 0):
                        # Handle empty job form variable or empty list
                        hostname_map = None

                    location_data = parse_hostname_for_location(
                        location_map,
                        normalized_name,
                        device["location"],
                    )
                    role = parse_hostname_for_role(
                        hostname_map,
                        normalized_name,
                        self.job.default_role.name if self.job.default_role else None,
                    )

                    if self.consolidated_platforms:
                        # Driver-space identity, shared with device-onboarding. An OS with no
                        # known driver keeps its raw value rather than an invented one.
                        normalized_platform_name = librenms_os_to_network_driver(device["os"]) or device["os"]
                    else:
                        # FQCN naming via LIBRENMS_LIB_MAPPER (ie: "procera" -> "applogic_procera")
                        normalized_platform_network_driver = LIBRENMS_LIB_MAPPER.get(device["os"], device["os"])
                        normalized_platform_name = ANSIBLE_LIB_MAPPER_REVERSE.get(
                            normalized_platform_network_driver, normalized_platform_network_driver
                        )
                    self.platform_resolutions[device["os"]] = normalized_platform_name

                    ip_address = device.get("ip", None)
                    ip_info = None  # Initialize ip_info to None
                    if ip_address:
                        try:
                            ip_info = self.lnms_api.get_librenms_ipinfo_for_device_ip(device["device_id"], ip_address)
                        except RequestConnectError as e:
                            self.job.logger.warning(f"Error getting IP info for {ip_address}: {e}")
                            ip_info = None
                    device_type = device["hardware"]
                    if self.job.debug:
                        self.job.logger.debug(f"LibreNMS Adapter Role for {normalized_name}: {role}")
                        self.job.logger.debug(
                            f"LibreNMS Adapter Platform Original Value for {normalized_name}: {device['os']}"
                        )
                        self.job.logger.debug(
                            f"LibreNMS Adapter Platform for {normalized_name}: {normalized_platform_name}"
                        )
                        self.job.logger.debug(f"LibreNMS Adapter Device type for {normalized_name}: {device_type}")

                    device_validation_dict = {
                        self.job.hostname_field: normalized_name,
                        "location": location_data["name"],
                        "role": role,
                        "platform": device["os"],
                        "device_type": device_type,
                    }
                    if self.job.debug:
                        self.job.logger.debug(
                            f"Device validation dictionary for {device[hostname_field]}: {device_validation_dict}"
                        )
                    validation_result = has_required_values(device_validation_dict, self.job)
                    device["field_validation"] = validation_result

                    if self.job.debug:
                        self.job.logger.debug(f"Validation result for {device[hostname_field]}: {validation_result}")

                    if any(value["valid"] is False for value in validation_result.values()):
                        failed_device = device.copy()
                        self.failed_import_devices.append(failed_device)
                        return

                else:
                    device_validation_dict = {
                        self.job.hostname_field: normalized_name,
                        "location": {"valid": False, "reason": "Hostname validation failed"},
                        "role": {"valid": False, "reason": "Hostname validation failed"},
                        "platform": {"valid": False, "reason": "Hostname validation failed"},
                        "device_type": {"valid": False, "reason": "Hostname validation failed"},
                    }
                    validation_result = has_required_values(device_validation_dict, self.job)
                    device["field_validation"] = validation_result

                    if self.job.debug:
                        self.job.logger.debug(f"Validation result for {device[hostname_field]}: {validation_result}")

                    # Hostname validation failed, so this device should always fail
                    failed_device = device.copy()
                    self.failed_import_devices.append(failed_device)
                    return

                try:
                    self.get(self.device, {"name": normalized_name})
                except ObjectNotFound:
                    if device["disabled"] == 1:
                        _status = "Offline"
                    else:
                        _status = librenms_status_map.get(device["status"], "Active")
                        manufacturer = os_manufacturer_map.get(device["os"])
                        if self.job.debug:
                            self.job.logger.debug(
                                f"LibreNMS Adapter Manufacturer for {normalized_name}: {manufacturer}"
                            )

                        # Store the full location data in the device for the NautobotDevice to use
                        device["_location_data"] = location_data

                        try:
                            new_device = self.device(
                                name=normalized_name,
                                device_id=device["device_id"],
                                location=location_data["name"],
                                parent_location=location_data["parent"],
                                snmp_location=device["location"],
                                role=str(role) if role else None,
                                serial_no=device["serial"] if device["serial"] is not None else "",
                                status=_status,
                                manufacturer=manufacturer,
                                device_type=device["hardware"],
                                platform=normalized_platform_name,
                                os_version=device["version"] if device["version"] is not None else "Unknown",
                                tenant=str(self.job.tenant) if self.job.tenant else None,
                                ip_address=str(ip_info["address"]) if ip_info and ip_info.get("address") else None,
                                ip_prefix=str(ip_info["network"]) if ip_info and ip_info.get("network") else None,
                                system_of_record=os.getenv("NAUTOBOT_SSOT_LIBRENMS_SYSTEM_OF_RECORD", "LibreNMS"),
                            )
                        except ValidationError as err:
                            self.failed_import_devices.append(device)
                            self.job.logger.warning(f"LibreNMS Adapter Device {normalized_name} failed to load: {err}")
                            return
                    try:
                        self.add(new_device)
                    except ObjectAlreadyExists:
                        self.job.logger.warning(f"Device {normalized_name} already exists. Skipping.")
            else:
                self.job.logger.warning(
                    f'Device {device[hostname_field]} role "{device["type"]}" is not permitted by the configuration. Skipping.'
                )
        else:
            self.job.logger.warning(f'Device {device[hostname_field]} is "ping-only". Skipping.')

    def get_devices(self):
        """Get Devices from LibreNMS, limited to the device group when one is set.

        Returns:
            dict: Devices response with `count` and `devices` keys.
        """
        if not self.device_group:
            return self.lnms_api.get_librenms_devices()
        members = self.lnms_api.get_librenms_devices_by_device_group(self.device_group)
        devices = []
        for member in members["devices"]:
            devices.extend(self.lnms_api.get_librenms_device(member["device_id"])["devices"])
        self.job.logger.info(f'Limiting the sync to the {len(devices)} Devices in device group "{self.device_group}".')
        return {"count": len(devices), "devices": devices}

    def get_ports(self, device_ids):
        """Get the ports of the given LibreNMS Devices.

        Without a device group every port comes back in one request. With one, each Device is asked
        for its own ports, as the API account may only be able to see that group.
        """
        if not self.device_group:
            return self.lnms_api.get_librenms_ports(columns=PORT_COLUMNS)["ports"]
        ports = []
        for device_id in device_ids:
            for port in self.lnms_api.get_librenms_device_ports(device_id, columns=PORT_COLUMNS)["ports"]:
                ports.append({**port, "device_id": device_id})
        return ports

    def load_port(self, port: dict, device: LibrenmsDevice):
        """Load a LibreNMS port into a DiffSync model under its Device."""
        name = port.get(self.interface_name_field)
        if not name or port.get("deleted"):
            return
        attrs = {}
        if self.interface_mode == INTERFACE_MODE_FULL:
            attrs = librenms_port_attributes(port)
        new_port = self.port(
            device=device.name,
            name=name,
            port_id=port["port_id"],
            interface_type=librenms_interface_type(port.get("ifType")),
            **attrs,
        )
        if self.interface_mode == INTERFACE_MODE_PORT_ID:
            # Only set the Port ID on Interfaces that Nautobot already has.
            new_port.model_flags |= DiffSyncModelFlags.SKIP_UNMATCHED_SRC
        try:
            self.add(new_port)
        except ObjectAlreadyExists:
            self.job.logger.warning(
                f"LibreNMS has more than one port named {name} on {device.name}. Skipping port {port['port_id']}."
            )
            return
        device.add_child(new_port)

    def load_ports(self):
        """Load the ports of the loaded Devices from LibreNMS into DiffSync models."""
        devices = {device.device_id: device for device in self.get_all(self.device)}
        try:
            ports = self.get_ports(list(devices))
        except RequestConnectError as err:
            self.job.logger.warning(f"Unable to load ports from LibreNMS, so Interfaces are left unchanged. {err}")
            return
        for port in ports:
            device = devices.get(port.get("device_id"))
            if device is not None:
                self.load_port(port, device)
        self.job.logger.info(f"Loaded {len(self.get_all(self.port))} ports from LibreNMS.")

    def load(self):
        """Load data from LibreNMS into DiffSync models."""
        # Pick up NETWORK_DRIVERS / librenms_network_driver_map edits per sync.
        clear_network_driver_caches()
        self.platform_resolutions = {}
        if self.consolidated_platforms:
            self.job.logger.info(
                "Platform naming: consolidated. Platforms are named after the network driver and "
                "shared with device-onboarding."
            )
        else:
            self.job.logger.info(
                "Platform naming: legacy. Platforms are named after the Ansible collection FQCN. "
                "Set librenms_consolidated_platforms to share Platforms with device-onboarding."
            )

        all_devices = self.get_devices()

        self.job.logger.info(f'Loading {all_devices["count"]} Devices from LibreNMS.')

        # Debug: Check the structure of the devices array
        if self.job.debug:
            self.job.logger.debug(f"Devices array type: {type(all_devices['devices'])}")
            if all_devices["devices"]:
                self.job.logger.debug(f"First device type: {type(all_devices['devices'][0])}")
                self.job.logger.debug(f"First device content: {all_devices['devices'][0]}")

        for _device in all_devices["devices"]:
            self.load_device(device=_device)

        if self.interface_mode:
            self.load_ports()

        if self.platform_resolutions:
            _resolutions = ", ".join(
                f"{librenms_os} -> {platform}" for librenms_os, platform in sorted(self.platform_resolutions.items())
            )
            self.job.logger.info(f"LibreNMS OS to Platform resolutions seen this sync: {_resolutions}")

        if PLUGIN_CFG.get("librenms_show_failures"):
            if self.failed_import_devices:
                self.job.logger.warning(
                    f"List of {len(self.failed_import_devices)} devices that were unable to be loaded. {json.dumps(self.failed_import_devices, indent=2)}"
                )
            else:
                self.job.logger.info("There weren't any failed device loads. Congratulations!")

        if self.job.sync_locations:
            locations = self.lnms_api.get_librenms_locations()["locations"]
            if self.device_group:
                # Only the Locations used by the device group's Devices.
                group_locations = {
                    _device.get("location") for _device in all_devices["devices"] if isinstance(_device, dict)
                }
                locations = [_location for _location in locations if _location["location"] in group_locations]

            self.job.logger.info(f"Loading {len(locations)} Locations from LibreNMS.")

            for _location in locations:
                self.load_location(location=_location)
        else:
            self.job.logger.info("Location Sync Disabled. Skipping loading locations.")
