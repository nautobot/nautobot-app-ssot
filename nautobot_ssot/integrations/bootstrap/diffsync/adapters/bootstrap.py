"""Nautobot Ssot Bootstrap Adapter for bootstrap SSoT plugin."""

import datetime
import json
import os

import yaml
from diffsync import Adapter
from diffsync.exceptions import ObjectAlreadyExists, ObjectNotFound
from django.conf import settings
from django.core.exceptions import NON_FIELD_ERRORS
from nautobot.extras.choices import CustomFieldFilterLogicChoices, JobExecutionType
from nautobot.extras.datasources.git import ensure_git_repository
from nautobot.extras.models import GitRepository
from nautobot.extras.registry import registry

from nautobot_ssot.integrations.bootstrap.constants import DEFAULT_COLOR
from nautobot_ssot.integrations.bootstrap.diffsync.models.bootstrap import (  # noqa: F401
    BootstrapCircuit,
    BootstrapCircuitTermination,
    BootstrapCircuitType,
    BootstrapComputedField,
    BootstrapContact,
    BootstrapCustomField,
    BootstrapDynamicGroup,
    BootstrapExternalIntegration,
    BootstrapGitRepository,
    BootstrapGraphQLQuery,
    BootstrapLocation,
    BootstrapLocationType,
    BootstrapManufacturer,
    BootstrapNamespace,
    BootstrapPlatform,
    BootstrapPrefix,
    BootstrapProvider,
    BootstrapProviderNetwork,
    BootstrapRiR,
    BootstrapRole,
    BootstrapScheduledJob,
    BootstrapSecret,
    BootstrapSecretsGroup,
    BootstrapSoftware,
    BootstrapSoftwareImage,
    BootstrapTag,
    BootstrapTeam,
    BootstrapTenant,
    BootstrapTenantGroup,
    BootstrapVLAN,
    BootstrapVLANGroup,
    BootstrapVRF,
)
from nautobot_ssot.integrations.bootstrap.split_yaml import YAML_EXTENSIONS
from nautobot_ssot.integrations.bootstrap.utils import (
    get_scheduled_start_time,
    is_running_tests,
    lookup_content_type,
    validate_hashing_algorithm,
    validate_software_image_status,
    validate_software_version_status,
)
from nautobot_ssot.utils import validate_dlm_installed

if validate_dlm_installed():
    import nautobot_device_lifecycle_mgmt  # noqa: F401

    from nautobot_ssot.integrations.bootstrap.diffsync.models.bootstrap import (  # noqa: F401
        BootstrapValidatedSoftware,
    )


FIXTURES_PATH = "nautobot_ssot/integrations/bootstrap/fixtures"


class BootstrapFileError(Exception):
    """Raised when the Bootstrap YAML files are laid out in a way the loader can't use."""


def read_bootstrap_files(directory_path, split_names):
    """Read the Bootstrap YAML files in a directory into a dict keyed by file name.

    Every top-level .yml or .yaml file is loaded under its name without the extension. Each name in
    `split_names` may instead be a subdirectory holding one file per top-level key, which is merged
    into a single dict. Having both the file and the subdirectory for a name is an error.
    """
    data = {}
    sources = {}
    for filename in os.listdir(directory_path):
        if filename.endswith(YAML_EXTENSIONS):
            path = os.path.join(directory_path, filename)
            with open(path, "r") as file:
                yaml_data = yaml.safe_load(file)
            variable_name = os.path.splitext(filename)[0]
            data[variable_name] = yaml_data
            sources[variable_name] = path

    for name in split_names:
        subdirectory = os.path.join(directory_path, name)
        if not os.path.isdir(subdirectory):
            continue
        if name in sources:
            raise BootstrapFileError(f"Found both {sources[name]} and {subdirectory}/. Use one or the other, not both.")
        data[name] = read_split_directory(subdirectory)
    return data


def read_split_directory(directory_path):
    """Read a directory of per-key YAML files into one dict, using each file name as the key."""
    data = {}
    sources = {}
    for filename in sorted(os.listdir(directory_path)):
        key, extension = os.path.splitext(filename)
        path = os.path.join(directory_path, filename)
        if extension not in YAML_EXTENSIONS or not os.path.isfile(path):
            continue
        if key in sources:
            raise BootstrapFileError(f"Found both {sources[key]} and {path} for `{key}`. Keep only one.")
        with open(path, "r") as file:
            data[key] = yaml.safe_load(file)
        sources[key] = path
    return data


class LabelMixin:
    """Add labels onto Nautobot objects to provide information on sync status with Bootstrap."""

    def label_imported_objects(self, target):
        """Add CustomFields to all objects that were successfully synced to the target."""
        _model_list = [
            "tag",
            "tenant_group",
            "tenant",
            "role",
            "manufacturer",
            "platform",
            "location_type",
            "location",
            "team",
            "contact",
            "provider",
            "provider_network",
            "circuit_type",
            "circuit",
            "namespace",
            "rir",
            "vlan_group",
            "vlan",
            "vrf",
            "prefix",
            "secret",
            "secrets_group",
            "git_repository",
            "dynamic_group",
            "computed_field",
            "graph_ql_query",
        ]

        _model_list.append("software_version")
        _model_list.append("software_image_file")
        if validate_dlm_installed():
            _model_list.append("validated_software")

        for modelname in _model_list:
            for local_instance in self.get_all(modelname):
                unique_id = local_instance.get_unique_id()
                # Verify that the object now has a counterpart in the target DiffSync
                try:
                    target.get(modelname, unique_id)
                except ObjectNotFound:
                    continue

                self.label_object(modelname, unique_id)

    def label_object(self, modelname, unique_id):
        """Apply the given CustomField to the identified object."""

        def _label_object(nautobot_object):
            """Apply custom field to object, if applicable."""
            nautobot_object.custom_field_data["last_synced_from_sor"] = today
            nautobot_object.custom_field_data["system_of_record"] = os.getenv("SYSTEM_OF_RECORD", "Bootstrap")
            nautobot_object.validated_save()

        today = datetime.today().date().isoformat()


class BootstrapAdapter(Adapter, LabelMixin):
    """DiffSync adapter for Bootstrap."""

    tenant_group = BootstrapTenantGroup
    tenant = BootstrapTenant
    role = BootstrapRole
    manufacturer = BootstrapManufacturer
    platform = BootstrapPlatform
    location_type = BootstrapLocationType
    location = BootstrapLocation
    team = BootstrapTeam
    contact = BootstrapContact
    provider = BootstrapProvider
    provider_network = BootstrapProviderNetwork
    circuit_type = BootstrapCircuitType
    circuit = BootstrapCircuit
    circuit_termination = BootstrapCircuitTermination
    namespace = BootstrapNamespace
    rir = BootstrapRiR
    vlan_group = BootstrapVLANGroup
    vlan = BootstrapVLAN
    vrf = BootstrapVRF
    prefix = BootstrapPrefix
    scheduled_job = BootstrapScheduledJob
    secret = BootstrapSecret
    secrets_group = BootstrapSecretsGroup
    git_repository = BootstrapGitRepository
    dynamic_group = BootstrapDynamicGroup
    computed_field = BootstrapComputedField
    custom_field = BootstrapCustomField
    tag = BootstrapTag
    graph_ql_query = BootstrapGraphQLQuery
    external_integration = BootstrapExternalIntegration

    software_version = BootstrapSoftware
    software_image_file = BootstrapSoftwareImage
    if validate_dlm_installed():
        validated_software = BootstrapValidatedSoftware

    top_level = [
        "tenant_group",
        "tenant",
        "role",
        "manufacturer",
        "platform",
        "location_type",
        "location",
        "team",
        "contact",
        "provider",
        "provider_network",
        "circuit_type",
        "circuit",
        "namespace",
        "rir",
        "vlan_group",
        "vlan",
        "vrf",
        "prefix",
        "scheduled_job",
        "secret",
        "secrets_group",
        "git_repository",
        "dynamic_group",
        "computed_field",
        "custom_field",
        "tag",
        "graph_ql_query",
        "external_integration",
        "software_version",
        "software_image_file",
    ]
    if validate_dlm_installed():
        top_level.append("validated_software")

    def __init__(self, *args, job=None, sync=None, client=None, **kwargs):  # noqa: D417
        """Initialize bootstrap.

        Args:
            job (object, optional): bootstrap job. Defaults to None.
            sync (object, optional): bootstrap DiffSync. Defaults to None.
            client (object): bootstrap API client connection object.
        """
        super().__init__(*args, **kwargs)
        self.job = job
        self.sync = sync
        self.conn = client

    def load_branch_values(self, item_type, original_item, keys=None):
        """Load any extra values from branch override files, supporting single or list keys."""
        if not keys:
            keys = ["name"]
        elif not isinstance(keys, list):
            keys = [keys]

        def check_all_keys_match(branch_item, original_item, keys):
            """Returns True if all values defined by lookup_key match between the two items."""
            for k in keys:
                original_value = original_item.get(k)
                branch_value = branch_item.get(k)

                # Not a match
                if branch_value is None or branch_value != original_value:
                    return False

            # Match, same object
            return True

        if branch_items := self.branch_vars.get(item_type):
            for branch_item in branch_items:
                if branch_item.get("name") == "default":
                    continue

                if check_all_keys_match(branch_item, original_item, keys):
                    if self.job.debug:
                        self.job.logger.debug(f"Loading branch values to {original_item}, values: {branch_item}")

                    original_item = original_item | branch_item  # branch/specific value always 'wins'
                    break

            default_values = [obj for obj in branch_items if obj.get("name") == "default"]
            if default_values:
                default_values_filtered = {
                    k: v for k, v in default_values[0].items() if k not in keys
                }  # don't override name/keys to 'default'
                if self.job.debug:
                    self.job.logger.debug(
                        f"Loading only missing default values to {original_item}, possible values: {default_values_filtered}"
                    )
                original_item = default_values_filtered | original_item  # original value always 'wins'

        return original_item

    def load_tenant_group(self, bs_tenant_group):
        """Load TenantGroup objects from Bootstrap into DiffSync models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Bootstrap TenantGroup: {bs_tenant_group}")

        bs_tenant_group = self.load_branch_values(item_type="tenant_group", original_item=bs_tenant_group)
        try:
            self.get(self.tenant_group, bs_tenant_group["name"])
        except ObjectNotFound:
            new_tenant_group = self.tenant_group(
                name=bs_tenant_group["name"],
                parent=bs_tenant_group.get("parent") or None,
                description=bs_tenant_group["description"],
                system_of_record=os.getenv("SYSTEM_OF_RECORD", "Bootstrap"),
            )
            self.add(new_tenant_group)

    def load_tenant(self, bs_tenant):
        """Load Tenant objects from Bootstrap into DiffSync models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Bootstrap Tenant: {bs_tenant}")

        bs_tenant = self.load_branch_values(item_type="tenant", original_item=bs_tenant)
        try:
            self.get(self.tenant, bs_tenant["name"])
        except ObjectNotFound:
            new_tenant = self.tenant(
                name=bs_tenant["name"],
                tenant_group=bs_tenant.get("tenant_group") or None,
                description=bs_tenant["description"],
                tags=bs_tenant["tags"],
                system_of_record=os.getenv("SYSTEM_OF_RECORD", "Bootstrap"),
            )
            self.add(new_tenant)

    def load_role(self, bs_role):
        """Load Role objects from Bootstrap into DiffSync models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Bootstrap Role {bs_role}")

        bs_role = self.load_branch_values(item_type="role", original_item=bs_role)
        if len(bs_role["content_types"]) > 1:
            _content_types = bs_role["content_types"]
            _content_types.sort()
        else:
            _content_types = bs_role["content_types"]
        try:
            self.get(self.role, bs_role["name"])
        except ObjectNotFound:
            new_role = self.role(
                name=bs_role["name"],
                weight=bs_role["weight"],
                description=bs_role["description"],
                color=bs_role.get("color") or DEFAULT_COLOR,
                content_types=_content_types,
                system_of_record=os.getenv("SYSTEM_OF_RECORD", "Bootstrap"),
            )
            self.add(new_role)

    def load_manufacturer(self, bs_manufacturer):
        """Load Manufacturer objects from Bootstrap into DiffSync models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Boostrap Manufacturer {bs_manufacturer}")

        bs_manufacturer = self.load_branch_values(item_type="manufacturer", original_item=bs_manufacturer)
        try:
            self.get(self.manufacturer, bs_manufacturer["name"])
        except ObjectNotFound:
            new_manufacturer = self.manufacturer(
                name=bs_manufacturer["name"],
                description=bs_manufacturer["description"],
                system_of_record=os.getenv("SYSTEM_OF_RECORD", "Bootstrap"),
            )
            self.add(new_manufacturer)

    def load_platform(self, bs_platform):
        """Load Platform objects from Bootstrap into DiffSync models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Bootstrap Platform {bs_platform}")

        bs_platform = self.load_branch_values(item_type="platform", original_item=bs_platform)
        try:
            self.get(self.platform, bs_platform["name"])
        except ObjectNotFound:
            new_platform = self.platform(
                name=bs_platform["name"],
                manufacturer=bs_platform["manufacturer"],
                network_driver=bs_platform["network_driver"],
                napalm_driver=bs_platform["napalm_driver"],
                napalm_arguments=bs_platform["napalm_arguments"],
                description=bs_platform["description"],
                system_of_record=os.getenv("SYSTEM_OF_RECORD", "Bootstrap"),
            )
            self.add(new_platform)

    def load_location_type(self, bs_location_type):
        """Load LocationType objects from Bootstrap into DiffSync models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Bootstrap LocationType {bs_location_type}")

        bs_location_type = self.load_branch_values(item_type="location_type", original_item=bs_location_type)
        try:
            self.get(self.location_type, bs_location_type["name"])
        except ObjectNotFound:
            _content_types = []
            if bs_location_type.get("parent"):
                _parent = bs_location_type["parent"]
            else:
                _parent = None
            if len(bs_location_type["content_types"]) > 1:
                _content_types = bs_location_type["content_types"]
                _content_types.sort()
            new_location_type = self.location_type(
                name=bs_location_type["name"],
                parent=_parent,
                nestable=bs_location_type.get("nestable") or False,
                description=bs_location_type["description"],
                content_types=_content_types,
                system_of_record=os.getenv("SYSTEM_OF_RECORD", "Bootstrap"),
            )
            self.add(new_location_type)

    def load_location(self, bs_location):
        """Load Location objects from Bootstrap into DiffSync models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Bootstrap Location {bs_location}")

        bs_location = self.load_branch_values(item_type="location", original_item=bs_location)
        try:
            self.get(self.location, bs_location["name"])
        except ObjectNotFound:
            if bs_location.get("parent"):
                _parent = bs_location["parent"]
            else:
                _parent = None
            if bs_location.get("tenant"):
                _tenant = bs_location["tenant"]
            else:
                _tenant = None
            new_location = self.location(
                name=bs_location["name"],
                location_type=bs_location["location_type"],
                parent=_parent,
                status=bs_location["status"],
                facility=bs_location.get("facility") or "",
                asn=bs_location.get("asn"),
                time_zone=bs_location.get("time_zone") or "",
                description=bs_location.get("description") or "",
                tenant=_tenant,
                physical_address=bs_location.get("physical_address") or "",
                shipping_address=bs_location.get("shipping_address") or "",
                latitude=bs_location.get("latitude"),
                longitude=bs_location.get("longitude"),
                contact_name=bs_location.get("contact_name") or "",
                contact_phone=bs_location.get("contact_phone") or "",
                contact_email=bs_location.get("contact_email") or "",
                tags=bs_location.get("tags") or [],
                system_of_record=os.getenv("SYSTEM_OF_RECORD", "Bootstrap"),
            )
            self.add(new_location)

    def load_team(self, bs_team):
        """Load Team objects from Bootstrap into DiffSync models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Bootstrap Team {bs_team}")

        bs_team = self.load_branch_values(item_type="team", original_item=bs_team)
        if "contacts" in bs_team:
            _contacts = []
            for _contact in bs_team["contacts"]:
                _contacts.append(_contact)
                _contacts.sort()
        try:
            self.get(self.team, bs_team["name"])
        except ObjectNotFound:
            new_team = self.team(
                name=bs_team["name"],
                phone=bs_team["phone"],
                email=bs_team["email"],
                address=bs_team["address"],
                # TODO: Need to consider how to allow loading from teams or contacts models.
                # contacts=_contacts,
                system_of_record=os.getenv("SYSTEM_OF_RECORD", "Bootstrap"),
            )
            self.add(new_team)

    def load_contact(self, bs_contact):
        """Load Contact objects from Bootstrap into DiffSync models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Boostrap Contact {bs_contact}")

        bs_contact = self.load_branch_values(item_type="contact", original_item=bs_contact)
        if "teams" in bs_contact:
            _teams = []
            for _team in bs_contact["teams"]:
                _teams.append(_team)
                _teams.sort()
        try:
            self.get(self.contact, bs_contact["name"])
        except ObjectNotFound:
            new_contact = self.contact(
                name=bs_contact["name"],
                phone=bs_contact["phone"],
                email=bs_contact["email"],
                address=bs_contact["address"],
                teams=_teams,
                system_of_record=os.getenv("SYSTEM_OF_RECORD", "Bootstrap"),
            )
            self.add(new_contact)

    def load_provider(self, bs_provider):
        """Load Provider objects from Bootstrap into DiffSync models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Bootstrap Provider {bs_provider}")

        bs_provider = self.load_branch_values(item_type="provider", original_item=bs_provider)
        try:
            self.get(self.provider, bs_provider["name"])
        except ObjectNotFound:
            new_provider = self.provider(
                name=bs_provider["name"],
                asn=bs_provider["asn"],
                account_number=bs_provider["account_number"],
                portal_url=bs_provider["portal_url"],
                noc_contact=bs_provider["noc_contact"],
                admin_contact=bs_provider["admin_contact"],
                tags=bs_provider["tags"],
                system_of_record=os.getenv("SYSTEM_OF_RECORD", "Bootstrap"),
            )
            self.add(new_provider)

    def load_provider_network(self, bs_provider_network):
        """Load ProviderNetwork objects from Bootstrap into DiffSync models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Bootstrap ProviderNetwork {bs_provider_network}")

        bs_provider_network = self.load_branch_values(item_type="provider_network", original_item=bs_provider_network)
        try:
            self.get(self.provider_network, bs_provider_network["name"])
        except ObjectNotFound:
            new_provider_network = self.provider_network(
                name=bs_provider_network["name"],
                provider=bs_provider_network["provider"],
                description=bs_provider_network["description"],
                comments=bs_provider_network["comments"],
                tags=bs_provider_network["tags"],
                system_of_record=os.getenv("SYSTEM_OF_RECORD", "Bootstrap"),
            )
            self.add(new_provider_network)

    def load_circuit_type(self, bs_circuit_type):
        """Load CircuitType objects from Bootstrap into DiffSync models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Bootstrap CircuitType {bs_circuit_type} into DiffSync models.")

        bs_circuit_type = self.load_branch_values(item_type="circuit_type", original_item=bs_circuit_type)
        try:
            self.get(self.circuit_type, bs_circuit_type["name"])
        except ObjectNotFound:
            new_circuit_type = self.circuit_type(
                name=bs_circuit_type["name"],
                description=bs_circuit_type["description"],
                system_of_record=os.getenv("SYSTEM_OF_RECORD", "Bootstrap"),
            )
            self.add(new_circuit_type)

    def load_circuit(self, bs_circuit):
        """Load Circuit objects from Bootstrap into DiffSync models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Bootstrap Circuit {bs_circuit} into DiffSync models.")

        bs_circuit = self.load_branch_values(item_type="circuit", original_item=bs_circuit, keys="circuit_id")
        try:
            self.get(self.circuit, bs_circuit["circuit_id"])
        except ObjectNotFound:
            new_circuit = self.circuit(
                circuit_id=bs_circuit["circuit_id"],
                provider=bs_circuit["provider"],
                circuit_type=bs_circuit["circuit_type"],
                status=bs_circuit["status"],
                date_installed=bs_circuit["date_installed"],
                commit_rate_kbps=bs_circuit["commit_rate_kbps"],
                description=bs_circuit["description"],
                tags=bs_circuit["tags"],
                system_of_record=os.getenv("SYSTEM_OF_RECORD", "Bootstrap"),
            )
            self.add(new_circuit)

    def load_circuit_termination(self, bs_circuit_termination):
        """Load CircuitTermination objects from Bootstrap into DiffSync models."""
        if self.job.debug:
            self.job.logger.debug(
                f"Loading Bootstrap CircuitTermination {bs_circuit_termination} into DiffSync models."
            )
        bs_circuit_termination = self.load_branch_values(
            item_type="circuit_termination", original_item=bs_circuit_termination
        )
        _parts = bs_circuit_termination["name"].split("__")
        _circuit_id = _parts[0]
        _provider = _parts[1]
        _term_side = _parts[2]
        try:
            self.get(self.circuit_termination, bs_circuit_termination["name"])
        except ObjectNotFound:
            new_circuit_termination = self.circuit_termination(
                name=bs_circuit_termination["name"],
                termination_type=bs_circuit_termination["termination_type"],
                termination_side=_term_side,
                circuit_id=_circuit_id,
                location=(bs_circuit_termination["location"] if bs_circuit_termination["location"] != "" else None),
                provider_network=(
                    bs_circuit_termination["provider_network"]
                    if bs_circuit_termination["provider_network"] != ""
                    else None
                ),
                port_speed_kbps=bs_circuit_termination["port_speed_kbps"],
                upstream_speed_kbps=bs_circuit_termination["upstream_speed_kbps"],
                cross_connect_id=bs_circuit_termination["cross_connect_id"],
                patch_panel_or_ports=bs_circuit_termination["patch_panel_or_ports"],
                description=bs_circuit_termination["description"],
                tags=bs_circuit_termination["tags"],
                system_of_record=os.getenv("SYSTEM_OF_RECORD", "Bootstrap"),
            )
            self.add(new_circuit_termination)
            try:
                _circuit = self.get(self.circuit, {"circuit_id": _circuit_id, "provider": _provider})
                _circuit.add_child(new_circuit_termination)
            except ObjectAlreadyExists as err:
                self.job.logger.warning(f"CircuitTermination for {_circuit} already exists. {err}")
            except ObjectNotFound as err:
                self.job.logger.warning(f"Circuit {_circuit_id} not found. {err}")

    def load_namespace(self, bs_namespace):
        """Load Namespace objects from Bootstrap into DiffSync models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Bootstrap Namespace {bs_namespace}.")

        bs_namespace = self.load_branch_values(item_type="namespace", original_item=bs_namespace)
        try:
            self.get(self.namespace, bs_namespace["name"])
        except ObjectNotFound:
            new_namespace = self.namespace(
                name=bs_namespace["name"],
                description=bs_namespace["description"],
                location=bs_namespace["location"],
                system_of_record=os.getenv("SYSTEM_OF_RECORD", "Bootstrap"),
            )
            self.add(new_namespace)

    def load_rir(self, bs_rir):
        """Load RiR objects from Bootstrap into DiffSync models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Bootstrap RiR {bs_rir}.")

        bs_rir = self.load_branch_values(item_type="rir", original_item=bs_rir)
        try:
            self.get(self.rir, bs_rir["name"])
        except ObjectNotFound:
            new_rir = self.rir(
                name=bs_rir["name"],
                private=bs_rir["private"] if bs_rir["private"] else False,
                description=bs_rir["description"],
                system_of_record=os.getenv("SYSTEM_OF_RECORD", "Bootstrap"),
            )
            self.add(new_rir)

    def load_vlan_group(self, bs_vlan_group):
        """Load VLANGroup objects from Bootstrap into DiffSync models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Bootstrap VLANGroup {bs_vlan_group}.")

        bs_vlan_group = self.load_branch_values(item_type="vlan_group", original_item=bs_vlan_group)
        try:
            self.get(self.vlan_group, bs_vlan_group["name"])
        except ObjectNotFound:
            new_vlan_group = self.vlan_group(
                name=bs_vlan_group["name"],
                location=bs_vlan_group["location"],
                description=bs_vlan_group["description"],
                system_of_record=os.getenv("SYSTEM_OF_RECORD", "Bootstrap"),
            )
            self.add(new_vlan_group)

    def load_vlan(self, bs_vlan):
        """Load VLAN objects from Bootstrap into DiffSync models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Bootstrap VLAN {bs_vlan}.")

        bs_vlan = self.load_branch_values(item_type="vlan", original_item=bs_vlan, keys=["name", "vlan_group"])
        try:
            self.get(
                self.vlan,
                {
                    "name": bs_vlan["name"],
                    "vid": bs_vlan["vid"],
                    "vlan_group": (bs_vlan["vlan_group"] if bs_vlan["vlan_group"] else None),
                },
            )
        except ObjectNotFound:
            new_vlan = self.vlan(
                name=bs_vlan["name"],
                vid=bs_vlan["vid"],
                description=bs_vlan["description"],
                status=bs_vlan["status"] if bs_vlan["status"] else "Active",
                role=bs_vlan["role"] if bs_vlan["role"] else None,
                locations=bs_vlan["locations"],
                vlan_group=bs_vlan["vlan_group"] if bs_vlan["vlan_group"] else None,
                tenant=bs_vlan["tenant"] if bs_vlan["tenant"] else None,
                tags=bs_vlan["tags"],
                system_of_record=os.getenv("SYSTEM_OF_RECORD", "Bootstrap"),
            )
            self.add(new_vlan)

    def load_vrf(self, bs_vrf):
        """Load VRF objects from Bootstrap into DiffSync models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Bootstrap VRF {bs_vrf}.")

        bs_vrf = self.load_branch_values(item_type="vrf", original_item=bs_vrf)
        try:
            self.get(
                self.vrf,
                {
                    "name": bs_vrf["name"],
                    "namespace": (bs_vrf["namespace"] if bs_vrf["namespace"] else "Global"),
                },
            )
        except ObjectNotFound:
            new_vrf = self.vrf(
                name=bs_vrf["name"],
                namespace=bs_vrf["namespace"] if bs_vrf["namespace"] else "Global",
                route_distinguisher=bs_vrf["route_distinguisher"],
                description=bs_vrf["description"],
                tenant=bs_vrf["tenant"] if bs_vrf["tenant"] else None,
                tags=bs_vrf["tags"],
                system_of_record=os.getenv("SYSTEM_OF_RECORD", "Bootstrap"),
            )
            self.add(new_vrf)

    def load_prefix(self, bs_prefix):
        """Load Prefix objects from Bootstrap into DiffSync models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Bootstrap Prefix {bs_prefix}.")

        bs_prefix = self.load_branch_values(item_type="prefix", original_item=bs_prefix, keys=["network", "namespace"])
        try:
            self.get(
                self.prefix,
                {
                    "network": {bs_prefix["network"]},
                    "namespace": {bs_prefix["namespace"] if bs_prefix["namespace"] else "Global"},
                },
            )
        except ObjectNotFound:
            _date_allocated = None
            if "date_allocated" in bs_prefix and bs_prefix["date_allocated"]:
                if isinstance(bs_prefix["date_allocated"], (datetime.date, datetime.datetime)):
                    _date_allocated = bs_prefix["date_allocated"]
                    if isinstance(_date_allocated, datetime.date) and not isinstance(
                        _date_allocated, datetime.datetime
                    ):
                        _date_allocated = datetime.datetime.combine(_date_allocated, datetime.time.min)
                else:
                    try:
                        _date_allocated = datetime.datetime.strptime(bs_prefix["date_allocated"], "%Y-%m-%d %H:%M:%S")
                    except (TypeError, ValueError):
                        try:
                            _date_allocated = datetime.datetime.strptime(bs_prefix["date_allocated"], "%Y-%m-%d")
                            _date_allocated = _date_allocated.replace(hour=0, minute=0, second=0)
                        except (TypeError, ValueError):
                            _date_allocated = None
                            self.job.logger.warning(
                                f"Invalid date format for date_allocated: {bs_prefix['date_allocated']}"
                            )
            new_prefix = self.prefix(
                network=bs_prefix["network"],
                namespace=(bs_prefix["namespace"] if bs_prefix["namespace"] else "Global"),
                prefix_type=(bs_prefix["prefix_type"] if bs_prefix["prefix_type"] else "Network"),
                status=bs_prefix["status"] if bs_prefix["status"] else "Active",
                role=bs_prefix["role"] if bs_prefix["role"] else None,
                rir=bs_prefix["rir"] if bs_prefix["rir"] else None,
                date_allocated=_date_allocated,
                description=bs_prefix["description"],
                vrfs=bs_prefix["vrfs"] if bs_prefix["vrfs"] else None,
                locations=bs_prefix["locations"] if bs_prefix["locations"] else None,
                vlan=bs_prefix["vlan"] if bs_prefix["vlan"] else None,
                tenant=bs_prefix["tenant"] if bs_prefix["tenant"] else None,
                tags=bs_prefix["tags"],
                system_of_record=os.getenv("SYSTEM_OF_RECORD", "Bootstrap"),
            )
            self.add(new_prefix)

    def load_secret(self, bs_secret):
        """Load Secret objects from Bootstrap into DiffSync models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Bootstrap Secret: {bs_secret}")

        bs_secret = self.load_branch_values(item_type="secret", original_item=bs_secret)
        provider = registry["secrets_providers"].get(bs_secret.get("provider"))
        if provider is None:
            self.job.logger.warning(
                f"Secret {bs_secret.get('name')} uses secrets provider {bs_secret.get('provider')}, "
                "which is not installed in Nautobot; skipping it."
            )
            return
        # Blank parameters are dropped, so `path:` left empty for an environment-variable secret is not stored.
        params = {key: value for key, value in (bs_secret.get("parameters") or {}).items() if value not in (None, "")}
        parameters_form = provider.ParametersForm(params)
        if not parameters_form.is_valid():
            errors = "; ".join(
                " ".join(messages) if field == NON_FIELD_ERRORS else f"{field}: {' '.join(messages)}"
                for field, messages in parameters_form.errors.items()
            )
            self.job.logger.warning(
                f"Secret {bs_secret.get('name')} has invalid parameters for secrets provider "
                f"{bs_secret.get('provider')} ({errors}); skipping it."
            )
            return

        try:
            self.get(self.secret, bs_secret["name"])
        except ObjectNotFound:
            new_secret = self.secret(
                name=bs_secret["name"],
                provider=bs_secret["provider"],
                parameters=params,
                system_of_record=os.getenv("SYSTEM_OF_RECORD", "Bootstrap"),
            )
            self.add(new_secret)

    def load_secrets_group(self, bs_sg):
        """Load SecretsGroup objects from Bootstrap into DiffSync models."""
        _secrets = []
        if self.job.debug:
            self.job.logger.debug(f"Loading Bootstrap SecretsGroup: {bs_sg}")

        bs_sg = self.load_branch_values(item_type="secrets_group", original_item=bs_sg)
        try:
            self.get(self.secrets_group, bs_sg["name"])
        except ObjectNotFound:
            for _sec in bs_sg["secrets"]:
                _secrets.append(_sec)
            _secrets = sorted(_secrets, key=lambda x: x["name"])
            new_secrets_group = self.secrets_group(
                name=bs_sg["name"],
                secrets=_secrets,
                system_of_record=os.getenv("SYSTEM_OF_RECORD", "Bootstrap"),
            )
            self.add(new_secrets_group)

    def load_git_repository(self, git_repo):
        """Load GitRepository objects from Bootstrap into DiffSync models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Bootstrap GitRepository: {git_repo}")
        git_repo = self.load_branch_values(item_type="git_repository", original_item=git_repo)
        try:
            self.get(self.git_repository, git_repo["name"])
        except ObjectNotFound:
            _data_types = []
            for con_type in git_repo["provided_data_type"]:
                _content_type = lookup_content_type(content_model_path="extras.gitrepository", content_type=con_type)
                _data_types.append(_content_type)

            if not git_repo.get("branch"):
                git_repo["branch"] = self.branch_vars.get(
                    "git_branch"
                )  # temporary backwards compatibility -- remove in v4

            new_git_repository = self.git_repository(
                name=git_repo["name"],
                url=git_repo["url"],
                branch=git_repo.get("branch"),
                provided_contents=_data_types,
                secrets_group=git_repo["secrets_group_name"],
                system_of_record=os.getenv("SYSTEM_OF_RECORD", "Bootstrap"),
            )
            self.add(new_git_repository)
            _data_types.clear()

    def load_dynamic_group(self, dyn_group):
        """Load DynamicGroup objects from Bootstrap into DiffSync models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Bootstrap DynamicGroup: {dyn_group}")

        dyn_group = self.load_branch_values(item_type="dynamic_group", original_item=dyn_group)
        try:
            self.get(self.dynamic_group, dyn_group["name"])
        except ObjectNotFound:
            new_dynamic_group = self.dynamic_group(
                name=dyn_group["name"],
                content_type=dyn_group["content_type"],
                dynamic_filter=json.loads(dyn_group["filter"]),
                description=dyn_group["description"],
                system_of_record=os.getenv("SYSTEM_OF_RECORD", "Bootstrap"),
            )
            self.add(new_dynamic_group)

    def load_computed_field(self, comp_field):
        """Load ComputedField objects from Bootstrap into DiffSync Models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Bootstrap ComputedField: {comp_field}")

        comp_field = self.load_branch_values(item_type="computed_field", original_item=comp_field, keys=["label"])
        try:
            self.get(self.computed_field, comp_field["label"])
        except ObjectNotFound:
            _new_comp_field = self.computed_field(
                label=comp_field["label"],
                content_type=comp_field["content_type"],
                template=comp_field["template"],
            )
            self.add(_new_comp_field)

    def load_custom_field(self, custom_field):
        """Load CustomField objects from Bootstrap into DiffSync Models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Bootstrap CustomField: {custom_field}")

        custom_field = self.load_branch_values(item_type="custom_field", original_item=custom_field, keys=["label"])
        for key in ["label", "type", "content_types"]:
            if key not in custom_field:
                self.job.logger.error(
                    f"Missing required field: {key}, unable to import custom field {custom_field.get('label')}"
                )
                return
        try:
            self.get(self.custom_field, custom_field["label"])
        except ObjectNotFound:
            content_types = custom_field["content_types"]

            _new_custom_field = self.custom_field(
                label=custom_field["label"],
                description=custom_field.get("description") or "",
                required=custom_field.get("required") or False,
                content_types=content_types,
                type=custom_field["type"].lower(),
                grouping=custom_field.get("grouping") or "",
                weight=custom_field.get("weight") or 100,
                default=custom_field.get("default"),
                filter_logic=custom_field.get("filter_logic") or CustomFieldFilterLogicChoices.FILTER_LOOSE,
                advanced_ui=custom_field.get("advanced_ui", False),
                validation_minimum=custom_field.get("validation_minimum"),
                validation_maximum=custom_field.get("validation_maximum"),
                validation_regex=custom_field.get("validation_regex") or "",
                custom_field_choices=custom_field.get("custom_field_choices") or [],
            )

            self.add(_new_custom_field)

    def load_tag(self, tag):
        """Load Tag objects from Bootstrap into DiffSync Models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Bootstrap Tag: {tag}")

        tag = self.load_branch_values(item_type="tag", original_item=tag)
        if len(tag["content_types"]) > 1:
            _content_types = tag["content_types"]
            _content_types.sort()
        else:
            _content_types = tag["content_types"]
        try:
            self.get(self.tag, tag["name"])
        except ObjectNotFound:
            _new_tag = self.tag(
                name=tag["name"],
                color=tag.get("color") or DEFAULT_COLOR,
                content_types=_content_types,
                description=tag["description"],
                system_of_record=os.getenv("SYSTEM_OF_RECORD", "Bootstrap"),
            )
            self.add(_new_tag)

    def load_graph_ql_query(self, query):
        """Load GraphQLQuery objects from Bootstrap into DiffSync Models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Bootstrap GraphQLQuery {query}")

        query = self.load_branch_values(item_type="graph_ql_query", original_item=query)
        try:
            self.get(self.graph_ql_query, query["name"])
        except ObjectNotFound:
            _new_graphqlq = self.graph_ql_query(name=query["name"], query=query["query"])
            self.add(_new_graphqlq)

    def load_scheduled_job(self, scheduled_job):
        """Load ScheduledJob objects from Bootstrap into DiffSync Models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Bootstrap ScheduledJob {scheduled_job}")
        scheduled_job = self.load_branch_values(item_type="scheduled_job", original_item=scheduled_job)
        try:
            self.get(self.scheduled_job, scheduled_job["name"])
        except ObjectNotFound:
            job_vars = scheduled_job["job_vars"] if scheduled_job.get("job_vars") else {}
            interval = scheduled_job.get("interval")

            if interval not in JobExecutionType.SCHEDULE_CHOICES:
                self.job.logger.error(
                    f"Invalid interval: ({interval}), unable to load scheduled job ({scheduled_job.get('name')})"
                )
                return

            start_time = get_scheduled_start_time(start_time=scheduled_job.get("start_time"))

            crontab = ""
            if interval == JobExecutionType.TYPE_CUSTOM:
                crontab = scheduled_job.get("crontab")
            elif not start_time:
                self.job.logger.error(
                    f"Invalid start_time: ({start_time}), unable to load scheduled job ({scheduled_job.get('name')})."
                )
                return

            for key in ["name", "job_model", "user"]:
                if key not in scheduled_job:
                    self.job.logger.error(
                        f"Missing key ({key}) in scheduled job ({scheduled_job.get('name')}), unable to load."
                    )
                    return

            _scheduled_job = self.scheduled_job(
                name=scheduled_job["name"],
                job_model=scheduled_job["job_model"],
                user=scheduled_job["user"],
                interval=interval,
                start_time=start_time,
                crontab=crontab,
                job_vars=job_vars,
                profile=scheduled_job.get("profile", False),
                task_queue=scheduled_job.get("task_queue"),
                enabled=scheduled_job.get("enabled", True),
            )
            self.add(_scheduled_job)

    def load_software(self, software):
        """Load Software objects from Bootstrap into DiffSync Models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Bootstrap Software {software}")

        software = self.load_branch_values(item_type="software", original_item=software, keys=["platform", "version"])
        if not software.get("version") or not software.get("platform"):
            self.job.logger.warning(
                f"Software: {software} is not formatted correctly in the yaml file. Version and platform are required."
            )
            return

        try:
            self.get(
                self.software_version,
                {
                    "version": software["version"],
                    "platform": software.get("platform"),
                },
            )
        except ObjectNotFound:
            try:
                _release_date = datetime.datetime.strptime(software["release_date"], "%Y-%m-%d")
            except (TypeError, KeyError):
                _release_date = None
            try:
                _eos_date = datetime.datetime.strptime(software["eos_date"], "%Y-%m-%d")
            except (TypeError, KeyError):
                _eos_date = None
            _documentation_url = software.get("documentation_url", "")
            _alias = software.get("alias", "")
            _lts = software.get("lts", False)
            _pre_release = software.get("pre_release", False)
            _tags = software.get("tags", [])

            _status = validate_software_version_status(
                software.get("status", "Active"), software["version"], self.job.logger
            )

            _new_software = self.software_version(
                version=software["version"],
                platform=software.get("platform"),
                status=_status,
                alias=_alias,
                release_date=_release_date,
                eos_date=_eos_date,
                documentation_url=_documentation_url,
                long_term_support=_lts,
                pre_release=_pre_release,
                tags=_tags,
                system_of_record=os.getenv("SYSTEM_OF_RECORD", "Bootstrap"),
            )
            self.add(_new_software)
            if self.job.debug:
                self.job.logger.debug(f"Loaded Bootstrap Software: {_new_software}")

    def load_software_image(self, software_image):
        """Load SoftwareImage objects from Bootstrap into DiffSync Models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Bootstrap SoftwareImage {software_image}")

        software_image = self.load_branch_values(
            item_type="software_image", original_item=software_image, keys=["software"]
        )
        try:
            self.get(
                self.software_image_file,
                {
                    "image_file_name": software_image["file_name"],
                    "software_version": f"{software_image['platform']} - {software_image['software_version']}",
                },
            )
        except ObjectNotFound:
            _status = validate_software_image_status(
                software_image["status"], software_image["file_name"], self.job.logger
            )
            _hashing_algorithm = validate_hashing_algorithm(
                software_image.get("hashing_algorithm"), software_image["file_name"], self.job.logger
            )

            _new_software_image = self.software_image_file(
                platform=software_image["platform"],
                software_version=f"{software_image['platform']} - {software_image['software_version']}",
                image_file_name=software_image["file_name"],
                file_size=software_image["file_size"],
                status=_status,
                device_types=sorted(software_image["device_types"]),
                download_url=software_image["download_url"],
                image_file_checksum=software_image["image_file_checksum"],
                hashing_algorithm=_hashing_algorithm,
                default_image=software_image.get("default_image") or False,
                tags=software_image["tags"],
                system_of_record=os.getenv("SYSTEM_OF_RECORD", "Bootstrap"),
            )
            self.add(_new_software_image)
            if self.job.debug:
                self.job.logger.debug(f"Loaded Bootstrap SoftwareImage: {_new_software_image}")

    def load_validated_software(self, validated_software):
        """Load ValidatedSoftware objects from Bootstrap into DiffSync Models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Bootstrap ValidatedSoftware {validated_software}")

        validated_software = self.load_branch_values(
            item_type="validated_software", original_item=validated_software, keys=["software"]
        )
        try:
            self.get(
                self.validated_software,
                {
                    "software": validated_software["software"],
                    "valid_since": validated_software["valid_since"],
                    "valid_until": validated_software["valid_until"],
                },
            )
        except ObjectNotFound:
            _new_validated_software = self.validated_software(
                software=validated_software["software"],
                software_version=validated_software["software"].split(" - ", 1)[1],
                platform=validated_software["software"].split(" - ", 1)[0],
                valid_since=validated_software["valid_since"],
                valid_until=validated_software["valid_until"],
                preferred_version=validated_software["preferred_version"],
                devices=sorted(validated_software["devices"]),
                device_types=sorted(validated_software["device_types"]),
                device_roles=sorted(validated_software["device_roles"]),
                inventory_items=sorted(validated_software["inventory_items"]),
                object_tags=sorted(validated_software["object_tags"]),
                tags=sorted(validated_software["tags"]),
                system_of_record=os.getenv("SYSTEM_OF_RECORD", "Bootstrap"),
            )
            self.add(_new_validated_software)

    def load_external_integration(self, ext_int):
        """Load ExternalIntegration objects from Bootstrap into DiffSync models."""
        if self.job.debug:
            self.job.logger.debug(f"Loading Bootstrap ExternalIntegration: {ext_int}")

        ext_int = self.load_branch_values(item_type="external_integration", original_item=ext_int)
        try:
            self.get(self.external_integration, ext_int["name"])
        except ObjectNotFound:
            new_external_integration = self.external_integration(
                name=ext_int["name"],
                remote_url=ext_int["remote_url"],
                timeout=ext_int["timeout"],
                verify_ssl=ext_int.get("verify_ssl", True),
                secrets_group=ext_int.get("secrets_group", None),
                headers=ext_int.get("headers", {}),
                http_method=ext_int.get("http_method", ""),
                ca_file_path=ext_int.get("ca_file_path", ""),
                extra_config=ext_int.get("extra_config", {}),
                tags=ext_int.get("tags", []),
                system_of_record=os.getenv("SYSTEM_OF_RECORD", "Bootstrap"),
            )
            self.add(new_external_integration)

    def load_model(self, global_settings: dict, model_name: str):
        """Load model by model name."""
        if not global_settings.get(model_name):
            self.job.logger.warning(f"`{model_name}` not found in global_settings. Check if the key exists.")
            return
        method_name = f"load_{model_name}"
        for bs_entry in global_settings[model_name]:
            # TODO: Add debug message here instead of individual `load_` methods (DRY)
            getattr(self, method_name)(bs_entry)

    def load(self):
        """Load data from Bootstrap into DiffSync models."""
        environment_label = settings.PLUGINS_CONFIG.get("nautobot_ssot", {}).get(
            "bootstrap_nautobot_environment_branch", "develop"
        )

        if is_running_tests():
            load_type = "file"
        elif self.job.load_source == "env_var":
            load_type = os.getenv("NAUTOBOT_BOOTSTRAP_SSOT_LOAD_SOURCE", "file")
        else:
            load_type = self.job.load_source

        global global_settings
        global_settings = None

        directory_path = None
        if load_type == "file":
            directory_path = FIXTURES_PATH
        elif load_type == "git":
            repo = GitRepository.objects.filter(
                name__icontains="Bootstrap",
                provided_contents__icontains="extras.configcontext",
            )
            if len(repo) == 0:
                self.job.logger.warning(
                    "Unable to find Bootstrap SSoT Repository configured in Nautobot, please ensure a git repository with a name containing 'Bootstrap' is present and provides 'configcontext' type."
                )
            else:
                repo = repo[0]
                if self.job.debug:
                    self.job.logger.debug(f"Sync the {repo.name} GitRepository.")
                ensure_git_repository(repository_record=repo)
                self.job.logger.info(f"Parsing the {repo.name} GitRepository.")
                os.chdir(f"{repo.filesystem_path}")
                directory_path = "./"

        if directory_path is not None:
            try:
                bootstrap_data = read_bootstrap_files(directory_path, ["global_settings", environment_label])
            except BootstrapFileError as err:
                self.job.logger.error(str(err))
                raise
            # generates a variable for each file named the same as the file name less .yaml
            globals().update(bootstrap_data)
            self.branch_vars = globals()[environment_label]
            global_settings = globals().get("global_settings")

        # Ensure global_settings is loaded
        if global_settings is None:
            self.job.logger.error("global_settings not loaded. Check if the file exists in the correct directory.")
            return
        for model, is_synced in (
            settings.PLUGINS_CONFIG.get("nautobot_ssot", {}).get("bootstrap_models_to_sync", {}).items()
        ):
            if not is_synced or (model == "validated_software" and not validate_dlm_installed()):
                continue
            self.load_model(global_settings, model)
