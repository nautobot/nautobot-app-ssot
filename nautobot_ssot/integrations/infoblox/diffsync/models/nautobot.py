"""Nautobot Models for Infoblox integration with SSoT app."""

import functools
import ipaddress

from diffsync.enum import DiffSyncStatus
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import FieldDoesNotExist, ValidationError
from django.db import transaction
from django.db.models import ProtectedError
from nautobot.extras.choices import CustomFieldTypeChoices
from nautobot.extras.models import CustomField as OrmCF
from nautobot.extras.models import CustomFieldChoice as OrmCFChoice
from nautobot.extras.models import RelationshipAssociation as OrmRelationshipAssociation
from nautobot.ipam.choices import IPAddressRoleChoices, IPAddressTypeChoices
from nautobot.ipam.models import VLAN as OrmVlan
from nautobot.ipam.models import IPAddress as OrmIPAddress
from nautobot.ipam.models import Namespace as OrmNamespace
from nautobot.ipam.models import Prefix as OrmPrefix
from nautobot.ipam.models import VLANGroup as OrmVlanGroup

from nautobot_ssot.integrations.infoblox.choices import (
    DNSRecordTypeChoices,
    FixedAddressTypeChoices,
    NautobotDeletableModelChoices,
)
from nautobot_ssot.integrations.infoblox.diffsync.models.base import (
    DnsARecord,
    DnsHostRecord,
    DnsPTRRecord,
    IPAddress,
    Namespace,
    Network,
    Vlan,
    VlanView,
)
from nautobot_ssot.integrations.infoblox.utils.diffsync import (
    create_tag_sync_from_infoblox,
    map_network_view_to_namespace,
)
from nautobot_ssot.integrations.infoblox.utils.ext_attrs import (
    DEFAULT_LOCATION_EXT_ATTRS,
    TENANT_EXT_ATTRS,
    custom_field_key,
    custom_field_type,
    is_relationship_ext_attr,
    to_custom_field_value,
)
from nautobot_ssot.integrations.infoblox.utils.nautobot import get_prefix_vlans


def _is_many_to_many(obj: object, field_name: str) -> bool:
    """Return True if the model of `obj` has a many-to-many field named `field_name`."""
    try:
        return obj._meta.get_field(field_name).many_to_many
    except FieldDoesNotExist:
        return False


def _assign_vrf(adapter, obj: object, vrf_name: str, attr: str):
    """Queue the assignment of the VRF named `vrf_name` in the object's Namespace to run on transaction commit.

    Args:
        adapter (NautobotAdapter): Nautobot adapter whose `vrf_map` is keyed by `(namespace_id, vrf_name)`.
        obj (Prefix): Prefix to assign the VRF to.
        vrf_name (str): VRF name from the Extensibility Attribute.
        attr (str): Extensibility Attribute name, for log messages.
    """
    key = (obj.namespace_id, vrf_name)
    if key not in adapter.vrf_map:
        adapter.job.logger.warning(
            f"Unable to find VRF {vrf_name} in Namespace {obj.namespace} for {obj} found in Extensibility "
            f"Attributes '{attr}'."
        )
    elif adapter.vrf_map[key] is None:
        adapter.job.logger.warning(
            f"Multiple VRFs named {vrf_name} exist in Namespace {obj.namespace}; skipping VRF assignment for {obj} "
            f"found in Extensibility Attributes '{attr}'."
        )
    else:
        # The object may not be saved yet (Prefix create), so add the VRF once the transaction commits.
        transaction.on_commit(functools.partial(obj.vrfs.add, adapter.vrf_map[key]))


def process_ext_attrs(adapter, obj: object, extattrs: dict):  # pylint: disable=too-many-branches,too-many-statements
    """Process Extensibility Attributes into Custom Fields or link to found objects.

    Location and VRF many-to-many assignments are deferred with `transaction.on_commit`, so a caller creating a new
    object must call this inside the same `transaction.atomic()` block as the object's save.

    Args:
        adapter (object): DiffSync Adapter
        obj (object): The object that's being created or updated and needs processing.
        extattrs (dict): The Extensibility Attributes to be analyzed and applied to passed `prefix`.
    """
    location_ext_attr = (getattr(adapter.config, "infoblox_location_ext_attr", "") or "").lower()
    location_attr_names = [location_ext_attr] if location_ext_attr else DEFAULT_LOCATION_EXT_ATTRS

    for attr, attr_value in extattrs.items():  # pylint: disable=too-many-nested-blocks
        # Not a plain truthiness test: an Integer EA can be 0.
        if attr_value not in (None, "", []):
            if attr.lower() in location_attr_names:
                if isinstance(attr_value, list):
                    adapter.job.logger.warning(
                        f"Cannot set location values {attr_value} for {obj}. Multiple locations are assigned "
                        f"in Extensibility Attributes '{attr}', but multiple location assignments are not "
                        f"supported by Nautobot."
                    )
                else:
                    location_entry = adapter.location_map.get(str(attr_value).lower())
                    if not location_entry:
                        adapter.job.logger.warning(
                            f"Unable to find Location {attr_value} for {obj} found in Extensibility Attributes '{attr}'."
                        )
                    elif obj._meta.model_name not in location_entry["content_types"]:
                        adapter.job.logger.warning(
                            f"Location {attr_value} (LocationType '{location_entry['location_type']}') is not "
                            f"permitted to contain {obj._meta.verbose_name} objects; skipping location assignment "
                            f"for {obj} found in Extensibility Attributes '{attr}'."
                        )
                    elif _is_many_to_many(obj, "locations"):
                        transaction.on_commit(functools.partial(obj.locations.add, location_entry["id"]))
                    elif hasattr(obj, "location_id"):
                        obj.location_id = location_entry["id"]
                    else:
                        # Defensive: every model passed here today has a Location field, and the LocationType
                        # content-type check above already rejects models that can't have a Location.
                        adapter.job.logger.warning(
                            f"Cannot assign Location {attr_value} to {obj} found in Extensibility Attributes '{attr}'; "
                            f"{obj._meta.verbose_name} objects do not support Location assignment."
                        )
            if attr.lower() == "vrf":
                if not _is_many_to_many(obj, "vrfs"):
                    adapter.job.logger.warning(
                        f"Cannot assign VRF {attr_value} to {obj} found in Extensibility Attributes '{attr}'; "
                        f"{obj._meta.verbose_name} objects do not support VRF assignment."
                    )
                else:
                    for vrf_name in attr_value if isinstance(attr_value, list) else [attr_value]:
                        if isinstance(vrf_name, (dict, list)):
                            adapter.job.logger.warning(
                                f"Cannot use {vrf_name} as a VRF name for {obj} found in Extensibility Attributes "
                                f"'{attr}'; skipping it."
                            )
                            continue
                        _assign_vrf(adapter=adapter, obj=obj, vrf_name=str(vrf_name), attr=attr)
            if "role" in attr.lower():
                if (
                    isinstance(obj, OrmIPAddress)
                    and isinstance(attr_value, str)
                    and attr_value.lower() in IPAddressRoleChoices.as_dict()
                ):
                    obj.role = attr_value.lower()
                else:
                    try:
                        obj.role_id = adapter.role_map[attr_value]
                    except KeyError as err:
                        adapter.job.logger.warning(
                            f"Unable to find Role {attr_value} for {obj} found in Extensibility Attributes '{attr}'. {err}"
                        )
                    except TypeError as err:
                        adapter.job.logger.warning(
                            f"Cannot set role values {attr_value} for {obj}. Multiple roles are assigned "
                            f"in Extensibility Attributes '{attr}', but multiple role assignments are not "
                            f"supported by Nautobot. {err}"
                        )
            if attr.lower() in TENANT_EXT_ATTRS:
                try:
                    obj.tenant_id = adapter.tenant_map[attr_value]
                except KeyError as err:
                    adapter.job.logger.warning(
                        f"Unable to find Tenant {attr_value} for {obj} found in Extensibility Attributes '{attr}'. {err}"
                    )
                except TypeError as err:
                    adapter.job.logger.warning(
                        f"Cannot set tenant values {attr_value} for {obj}. Multiple tenants are assigned "
                        f"in Extensibility Attributes '{attr}', but multiple tenant assignments are not "
                        f"supported by Nautobot. {err}"
                    )
            # A relationship EA always gets a Text field, as before.
            definition = None if is_relationship_ext_attr(attr, location_ext_attr) else adapter.ext_attr_defs.get(attr)
            _cf_dict = {
                "key": custom_field_key(attr),
                "type": custom_field_type(definition),
                "label": attr,
                "description": f"Auto-created by the Infoblox SSoT integration to mirror Infoblox Extensibility Attribute '{attr}'.",
                "grouping": "Infoblox",
            }
            # An existing custom field keeps its type: Nautobot doesn't allow changing it.
            field, _ = OrmCF.objects.get_or_create(key=_cf_dict["key"], defaults=_cf_dict)
            field.content_types.add(ContentType.objects.get_for_model(type(obj)).id)
            value = to_custom_field_value(attr_value, field.type)
            # Only a field the sync owns gets new choices; a curated Select field rejects an unknown value.
            if field.type == CustomFieldTypeChoices.TYPE_SELECT and field.grouping == "Infoblox":
                if not OrmCFChoice.objects.filter(custom_field=field, value=value).exists():
                    OrmCFChoice(custom_field=field, value=value).validated_save()
            obj.custom_field_data.update({_cf_dict["key"]: value})


def _create_ip_address_common(adapter: object, ids: dict, attrs: dict) -> IPAddress:
    """Creates common IP Address atrributes.

    Args:
        adapter (object): diffsync adapter instance
        ids (dict): IP Address identifiers
        attrs (dict): IP Address attributes

    Returns:
        Partially instantiated IPAddress object
    """
    try:
        status = adapter.status_map[attrs["status"]]
    except KeyError:
        status = adapter.config.default_status.pk
    addr = f"{ids['address']}/{ids['prefix_length']}"
    if attrs.get("ip_addr_type"):
        if attrs["ip_addr_type"].lower() in IPAddressTypeChoices.as_dict():
            ip_addr_type = attrs["ip_addr_type"].lower()
        else:
            adapter.logger.warning(
                f"unable to determine IPAddress Type for {addr}, defaulting to 'Host'",
                extra={"grouping": "create"},
            )
            ip_addr_type = "host"
    else:
        ip_addr_type = "host"
    _ip = OrmIPAddress(
        address=addr,
        status_id=status,
        type=ip_addr_type,
        parent_id=adapter.prefix_map[(ids["namespace"], ids["prefix"])],
    )
    if attrs.get("ext_attrs"):
        process_ext_attrs(adapter=adapter, obj=_ip, extattrs=attrs["ext_attrs"])
    _ip.tags.add(create_tag_sync_from_infoblox())

    return _ip


def _get_ip_address_ds_key(address: object) -> tuple:
    """Get IP Address key used to find out PK of the IP Address objects.

    Args:
        address (object): Diffsync IPAddress object

    Returns:
        tuple containing key to the dict
    """
    ip_address_key = (f"{address.address}/{address.prefix_length}", address.namespace)

    return ip_address_key


KEPT_UNDER_EMPTY_FILTER = "Kept, because Infoblox returned no prefixes for the sync filter entry it falls under"


def _under_empty_prefix_filter(model) -> bool:
    """Return True if a Prefix or IP Address is under a sync filter entry that Infoblox returned no prefixes for.

    Infoblox returned nothing for such an entry, so the object being absent there doesn't mean it was removed.

    Args:
        model (NautobotNetwork | NautobotIPAddress): Diffsync model about to be deleted
    """
    # Read the attribute directly, so the delete fails rather than going ahead if the Infoblox adapter is missing.
    empty_prefix_filters = model.adapter.job.source_adapter.empty_prefix_filters
    network = ipaddress.ip_network(model.network if isinstance(model, Network) else model.address)
    return any(
        namespace == model.namespace and network.version == entry.version and network.subnet_of(entry)
        for namespace, entry in empty_prefix_filters
    )


class NautobotNetwork(Network):
    """Nautobot implementation of the Network Model."""

    @classmethod
    @transaction.atomic
    def create(cls, adapter, ids, attrs):
        """Create Prefix object in Nautobot."""
        namespace_name = map_network_view_to_namespace(
            value=ids["namespace"],
            network_view_to_namespace_map=adapter.config.infoblox_network_view_to_namespace_map,
            direction="nv_to_ns",
        )
        _prefix = OrmPrefix(
            prefix=ids["network"],
            status_id=adapter.status_map["Active"],
            type=attrs["network_type"],
            description=attrs.get("description", ""),
            namespace_id=adapter.namespace_map[namespace_name],
        )
        prefix_ranges = attrs.get("ranges")
        if prefix_ranges:
            _prefix.cf["dhcp_ranges"] = ",".join(prefix_ranges)
        # Only attempt associating to VLANs if they were actually loaded
        if attrs.get("vlans") and adapter.vlan_map:
            relation = adapter.relationship_map["Prefix -> VLAN"]
            index = 0
            for _, _vlan in attrs["vlans"].items():
                try:
                    found_vlan = adapter.vlan_map[_vlan["group"]][_vlan["vid"]]
                    if found_vlan:
                        if index == 0:
                            _prefix.vlan_id = found_vlan
                        OrmRelationshipAssociation.objects.get_or_create(
                            relationship_id=relation,
                            source_type=ContentType.objects.get_for_model(OrmPrefix),
                            source_id=_prefix.id,
                            destination_type=ContentType.objects.get_for_model(OrmVlan),
                            destination_id=found_vlan,
                        )
                    index += 1
                except KeyError as err:
                    adapter.job.logger.warning(
                        f"Unable to find VLAN {_vlan['vid']} {_vlan['name']} in {_vlan['group']}. {err}"
                    )

        if attrs.get("ext_attrs"):
            process_ext_attrs(adapter=adapter, obj=_prefix, extattrs=attrs["ext_attrs"])
        _prefix.tags.add(create_tag_sync_from_infoblox())
        _prefix.validated_save()
        adapter.prefix_map[(ids["namespace"], ids["network"])] = _prefix.id
        return super().create(ids=ids, adapter=adapter, attrs=attrs)

    def update(self, attrs):
        """Update Prefix object in Nautobot."""
        _pf = OrmPrefix.objects.get(id=self.pk)
        if self.adapter.job.debug:
            self.adapter.job.logger.debug(f"Attempting to update Prefix {_pf.prefix} with {attrs}.")
        if "description" in attrs:
            _pf.description = attrs["description"]
        if "network_type" in attrs:
            _pf.type = attrs["network_type"]
        if "ext_attrs" in attrs:
            process_ext_attrs(adapter=self.adapter, obj=_pf, extattrs=attrs["ext_attrs"])
        prefix_ranges = attrs.get("ranges")
        if prefix_ranges:
            _pf.cf["dhcp_ranges"] = ",".join(prefix_ranges)
        # Only attempt associating to VLANs if they were actually loaded
        if "vlans" in attrs and self.adapter.vlan_map:
            self._update_vlans(prefix=_pf, vlans=attrs["vlans"])
        _pf.validated_save()
        return super().update(attrs)

    def _update_vlans(self, prefix: OrmPrefix, vlans: dict):
        """Make the Prefix's VLAN associations match the VLANs assigned in Infoblox.

        Associations are added for assigned VLANs that the Prefix is missing, and removed for VLANs that
        Infoblox no longer assigns. VLANs that Infoblox assigns but that do not exist in Nautobot are skipped.

        The Prefix's VLAN field is kept if that VLAN is still associated. Otherwise it is set to the first
        assigned VLAN found in Nautobot, or cleared if there is none. This method changes `prefix.vlan` but
        does not save the Prefix; the caller saves it.
        """
        relationship_id = self.adapter.relationship_map["Prefix -> VLAN"]
        prefix_ct = ContentType.objects.get_for_model(OrmPrefix)
        vlan_ct = ContentType.objects.get_for_model(OrmVlan)
        current_vlans = get_prefix_vlans(prefix=prefix)
        wanted_vlans = []
        for item in vlans.values():
            try:
                wanted_vlans.append(
                    OrmVlan.objects.get(vid=item["vid"], name=item["name"], vlan_group__name=item["group"])
                )
            except OrmVlan.DoesNotExist:
                if self.adapter.job.debug:
                    self.adapter.job.logger.debug(
                        f"Unable to find VLAN {item['vid']} {item['name']} in {item['group']} "
                        f"to assign to prefix {prefix.prefix}."
                    )
        for vlan in wanted_vlans:
            if vlan not in current_vlans:
                if self.adapter.job.debug:
                    self.adapter.job.logger.debug(f"Adding VLAN {vlan.vid} to {prefix.prefix}.")
                OrmRelationshipAssociation.objects.get_or_create(
                    relationship_id=relationship_id,
                    source_type=prefix_ct,
                    source_id=prefix.id,
                    destination_type=vlan_ct,
                    destination_id=vlan.id,
                )
        assigned = {(item["vid"], item["group"]) for item in vlans.values()}
        remaining_vlans = list(wanted_vlans)
        for vlan in current_vlans:
            if (vlan.vid, vlan.vlan_group.name if vlan.vlan_group else None) in assigned:
                if vlan not in remaining_vlans:
                    remaining_vlans.append(vlan)
            else:
                if self.adapter.job.debug:
                    self.adapter.job.logger.debug(f"Removing VLAN {vlan.vid} from {prefix.prefix}.")
                OrmRelationshipAssociation.objects.filter(
                    relationship_id=relationship_id,
                    source_type=prefix_ct,
                    source_id=prefix.id,
                    destination_type=vlan_ct,
                    destination_id=vlan.id,
                ).delete()
        if prefix.vlan not in remaining_vlans:
            prefix.vlan = remaining_vlans[0] if remaining_vlans else None

    def delete(self):
        """Delete Prefix object in Nautobot."""
        if NautobotDeletableModelChoices.PREFIX not in self.adapter.config.nautobot_deletable_models:
            return super().delete()
        if _under_empty_prefix_filter(self):
            # Remove the Prefix from the diff only, and report it as kept rather than "Deleted successfully".
            super().delete()
            self.set_status(DiffSyncStatus.SUCCESS, KEPT_UNDER_EMPTY_FILTER)
            return self

        _prefix = OrmPrefix.objects.get(id=self.pk)
        try:
            _prefix.delete()
        except ProtectedError as err:
            # Nautobot raises this for a top-level Prefix that still holds IP Addresses or IP Address Ranges. Django
            # also raises it when another object references the Prefix through a protected foreign key.
            self.adapter.job.logger.warning(
                f"Unable to delete Prefix {self.network} in {self.namespace}. {err.args[0]}"
            )
            # Returning None tells diffsync the delete failed, so the Prefix stays in the adapter and in prefix_map.
            return None
        self.adapter.prefix_map.pop((self.namespace, self.network), None)
        return super().delete()


class NautobotIPAddress(IPAddress):
    """Nautobot implementation of the IPAddress Model."""

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create IPAddress object in Nautobot. Used for fixed address data only."""
        # Infoblox side doesn't have a fixed address record
        if not attrs.get("has_fixed_address", False):
            return super().create(ids=ids, adapter=adapter, attrs=attrs)

        addr_w_pfxl = f"{ids['address']}/{ids['prefix_length']}"
        if adapter.config.fixed_address_type == FixedAddressTypeChoices.DONT_CREATE_RECORD:
            adapter.job.logger.warning(
                f"Did not create Fixed Address {addr_w_pfxl}-{ids['namespace']}. It exists in Infoblox but Nautobot config has `fixed_address_type` set to `DONT_CREATE_RECORD`."
            )
            return super().create(ids=ids, adapter=adapter, attrs=attrs)

        if adapter.job.debug:
            adapter.job.logger.debug(f"Creating IP Address {addr_w_pfxl}")
        _ip = _create_ip_address_common(adapter, ids, attrs)
        _ip.description = attrs.get("description") or ""
        if "mac_address" in attrs:
            _ip.custom_field_data.update({"mac_address": attrs.get("mac_address", "")})
        if "fixed_address_comment" in attrs:
            _ip.custom_field_data.update({"fixed_address_comment": attrs.get("fixed_address_comment") or ""})

        try:
            _ip.validated_save()
            adapter.ipaddr_map[(f"{addr_w_pfxl}", ids["namespace"])] = _ip.id
            return super().create(ids=ids, adapter=adapter, attrs=attrs)
        except ValidationError as err:
            adapter.job.logger.warning(f"Error with validating IP Address {addr_w_pfxl}-{ids['namespace']}. {err}")
            return None

    def update(self, attrs):  # pylint: disable=too-many-branches
        """Update IPAddress object in Nautobot."""
        # Description field should only be used by Fixed Address.
        # If description is cleared in Infoblox diffsync record it either means fixed address is gone or name was removed.
        # Either way we clear the field in Nautobot even if DONT_CREATE_RECORD is set.
        if attrs.get("description") == "" and FixedAddressTypeChoices.DONT_CREATE_RECORD:
            _ipaddr = OrmIPAddress.objects.get(id=self.pk)
            _ipaddr.description = attrs["description"]
            _ipaddr.custom_field_data.update({"fixed_address_comment": attrs.get("fixed_address_comment") or ""})
            try:
                _ipaddr.validated_save()
                return super().update(attrs)
            except ValidationError as err:
                self.adapter.job.logger.warning(f"Error with updating IP Address {self.address}. {err}")
                return None

        if self.adapter.config.fixed_address_type == FixedAddressTypeChoices.DONT_CREATE_RECORD:
            self.adapter.job.logger.warning(
                f"Did not update Fixed Address {self.address}/{self.prefix_length}-{self.namespace}. "  # noqa: S608
                "It exists in Infoblox but Nautobot config has `fixed_address_type` set to `DONT_CREATE_RECORD`."
            )
            return super().update(attrs)

        _ipaddr = OrmIPAddress.objects.get(id=self.pk)
        if attrs.get("status"):
            try:
                status = self.adapter.status_map[attrs["status"]]
            except KeyError:
                status = self.adapter.config.default_status.pk
            _ipaddr.status_id = status
        if attrs.get("ip_addr_type"):
            if attrs["ip_addr_type"].lower() in IPAddressTypeChoices.as_dict():
                _ipaddr.type = attrs["ip_addr_type"].lower()
            else:
                _ipaddr.type = "host"
        if attrs.get("description"):
            _ipaddr.description = attrs["description"]
        if "ext_attrs" in attrs:
            process_ext_attrs(adapter=self.adapter, obj=_ipaddr, extattrs=attrs["ext_attrs"])
        if "mac_address" in attrs:
            _ipaddr.custom_field_data.update({"mac_address": attrs.get("mac_address", "")})
        if "fixed_address_comment" in attrs:
            _ipaddr.custom_field_data.update({"fixed_address_comment": attrs.get("fixed_address_comment") or ""})
        try:
            _ipaddr.validated_save()
            return super().update(attrs)
        except ValidationError as err:
            self.adapter.job.logger.warning(f"Error with updating IP Address {self.address}. {err}")
            return None

    def delete(self):
        """Delete IPAddress object in Nautobot."""
        if NautobotDeletableModelChoices.IP_ADDRESS not in self.adapter.config.nautobot_deletable_models:
            return super().delete()
        if _under_empty_prefix_filter(self):
            # Remove the IP Address from the diff only, and report it as kept rather than "Deleted successfully".
            super().delete()
            self.set_status(DiffSyncStatus.SUCCESS, KEPT_UNDER_EMPTY_FILTER)
            return self

        _ipaddr = OrmIPAddress.objects.get(id=self.pk)
        del self.adapter.ipaddr_map[_get_ip_address_ds_key(self)]
        _ipaddr.delete()
        return super().delete()


class NautobotVlanGroup(VlanView):
    """Nautobot implementation of the VLANView model."""

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create VLANGroup object in Nautobot."""
        _vg = OrmVlanGroup(
            name=ids["name"],
            description=attrs["description"],
        )
        if attrs.get("ext_attrs"):
            process_ext_attrs(adapter=adapter, obj=_vg, extattrs=attrs["ext_attrs"])
        _vg.validated_save()
        adapter.vlangroup_map[ids["name"]] = _vg.id
        return super().create(ids=ids, adapter=adapter, attrs=attrs)

    def update(self, attrs):
        """Update VLANGroup object in Nautobot."""
        _vg = OrmVlanGroup.objects.get(id=self.pk)
        if "description" in attrs:
            _vg.description = attrs["description"] or ""
        if "ext_attrs" in attrs:
            process_ext_attrs(adapter=self.adapter, obj=_vg, extattrs=attrs["ext_attrs"])
        try:
            _vg.validated_save()
            return super().update(attrs)
        except ValidationError as err:
            self.adapter.job.logger.warning(f"Unable to update VLAN Group {_vg.name}. {err}")
            return None

    def delete(self):
        """Delete VLANGroup object in Nautobot."""
        if NautobotDeletableModelChoices.VLAN_GROUP not in self.adapter.config.nautobot_deletable_models:
            return super().delete()

        _vg = OrmVlanGroup.objects.get(id=self.pk)
        if _vg.vlans.exists():
            self.adapter.job.logger.warning(
                f"VLAN Group {self.name} cannot be deleted because it still contains VLANs."
            )
            return super().delete()

        self.adapter.job.logger.warning(f"VLAN Group {self.name} will be deleted.")
        if self.name in self.adapter.vlangroup_map:
            del self.adapter.vlangroup_map[self.name]
        _vg.delete()
        return super().delete()


class NautobotVlan(Vlan):
    """Nautobot implementation of the Vlan model."""

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create VLAN object in Nautobot."""
        _vlan = OrmVlan(
            vid=ids["vid"],
            name=ids["name"],
            status_id=adapter.status_map[cls.get_vlan_status(attrs["status"])],
            vlan_group_id=adapter.vlangroup_map[ids["vlangroup"]],
            description=attrs["description"],
        )
        try:
            # One transaction, so deferred many-to-many writes from `process_ext_attrs` run after the VLAN row exists
            # and are discarded if the save fails. This can't be `@transaction.atomic` on the method (as on
            # `NautobotNetwork.create`): the `ValidationError` is caught below, so the method would return normally and
            # commit, running the deferred writes for a VLAN that was never saved.
            with transaction.atomic():
                if "ext_attrs" in attrs:
                    process_ext_attrs(adapter=adapter, obj=_vlan, extattrs=attrs["ext_attrs"])
                _vlan.tags.add(create_tag_sync_from_infoblox())
                _vlan.validated_save()
            if ids["vlangroup"] not in adapter.vlan_map:
                adapter.vlan_map[ids["vlangroup"]] = {}
            adapter.vlan_map[ids["vlangroup"]][_vlan.vid] = _vlan.id
            return super().create(ids=ids, adapter=adapter, attrs=attrs)
        except ValidationError as err:
            adapter.job.logger.warning(f"Unable to create VLAN {ids['name']} {ids['vid']}. {err}")
            return None

    @staticmethod
    def get_vlan_status(status: str) -> str:
        """Return VLAN Status from mapping."""
        statuses = {
            "ASSIGNED": "Active",
            "UNASSIGNED": "Deprecated",
            "RESERVED": "Reserved",
        }
        return statuses[status]

    def update(self, attrs):
        """Update VLAN object in Nautobot."""
        _vlan = OrmVlan.objects.get(id=self.pk)
        if attrs.get("status"):
            _vlan.status_id = self.adapter.status_map[self.get_vlan_status(attrs["status"])]
        if attrs.get("description"):
            _vlan.description = attrs["description"]
        if "ext_attrs" in attrs:
            process_ext_attrs(adapter=self.adapter, obj=_vlan, extattrs=attrs["ext_attrs"])
        if not _vlan.vlan_group.location and _vlan.location:
            _vlan.vlan_group.location = _vlan.location
            _vlan.vlan_group.validated_save()
        try:
            _vlan.validated_save()
        except ValidationError as err:
            self.adapter.job.logger.warning(f"Unable to update VLAN {_vlan.name} {_vlan.vid}. {err}")
            return None
        return super().update(attrs)

    def delete(self):
        """Delete VLAN object in Nautobot."""
        if NautobotDeletableModelChoices.VLAN not in self.adapter.config.nautobot_deletable_models:
            return super().delete()

        self.adapter.job.logger.warning(f"VLAN {self.vid} will be deleted.")
        _vlan = OrmVlan.objects.get(id=self.pk)
        if (
            self.vlangroup
            and self.vlangroup in self.adapter.vlan_map
            and self.vid in self.adapter.vlan_map[self.vlangroup]
        ):
            del self.adapter.vlan_map[self.vlangroup][self.vid]
        _vlan.delete()
        return super().delete()


class NautobotNamespace(Namespace):
    """Nautobot implementation of the Namespace model."""

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create Namespace object in Nautobot."""
        _ns = OrmNamespace(
            name=ids["name"],
        )
        if attrs.get("ext_attrs"):
            process_ext_attrs(adapter=adapter, obj=_ns, extattrs=attrs["ext_attrs"])
        try:
            _ns.tags.add(create_tag_sync_from_infoblox())
            _ns.validated_save()
            adapter.namespace_map[ids["name"]] = _ns.id
            return super().create(ids=ids, adapter=adapter, attrs=attrs)
        except ValidationError as err:
            adapter.job.logger.warning(f"Unable to create Namespace {_ns.name}. {err}")
            return None

    def update(self, attrs):
        """Update Namespace object in Nautobot."""
        _ns = OrmNamespace.objects.get(id=self.pk)
        if "ext_attrs" in attrs:
            process_ext_attrs(adapter=self.adapter, obj=_ns, extattrs=attrs["ext_attrs"])
        try:
            _ns.validated_save()
            return super().update(attrs)
        except ValidationError as err:
            self.adapter.job.logger.warning(f"Unable to update Namespace {_ns.name}. {err}")
            return None

    def delete(self):
        """Don't allow deleting Namespaces in Nautobot."""
        self.adapter.job.logger.error(
            f"Deleting Namespaces in Nautobot is not allowed. Infoblox Network View: {self.get_identifiers()['name']}"
        )
        raise NotImplementedError


class NautobotDnsARecord(DnsARecord):
    """Nautobot implementation of the DnsARecord Model."""

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create A Record data on IPAddress object in Nautobot."""
        addr_w_pfxl = f"{ids['address']}/{ids['prefix_length']}"

        if adapter.config.dns_record_type not in (
            DNSRecordTypeChoices.A_RECORD,
            DNSRecordTypeChoices.A_AND_PTR_RECORD,
        ):
            adapter.job.logger.warning(
                f"Can't create/update A record data for IP Address: {addr_w_pfxl}-{ids['namespace']}. Nautobot config is not set for A record operations."  # noqa: S608
            )
            return super().create(ids=ids, adapter=adapter, attrs=attrs)

        ip_pk = adapter.ipaddr_map.get((addr_w_pfxl, ids["namespace"]))
        if ip_pk:
            if adapter.job.debug:
                adapter.job.logger.debug(
                    f"Adding A record data to an existing IP Address: {addr_w_pfxl}-{ids['namespace']}."
                )
            _ipaddr = OrmIPAddress.objects.get(id=ip_pk)
            _ipaddr.dns_name = attrs.get("dns_name") or ""
            _ipaddr.custom_field_data.update({"dns_a_record_comment": attrs.get("description") or ""})
            try:
                _ipaddr.validated_save()
            except ValidationError as err:
                adapter.job.logger.warning(
                    f"Error with updating A record data for IP Address: {addr_w_pfxl}-{ids['namespace']}. {err}"
                )
                return None
        else:
            if adapter.job.debug:
                adapter.job.logger.debug(f"Creating IP Address from A record data: {addr_w_pfxl}-{ids['namespace']}.")
            try:
                _ipaddr = _create_ip_address_common(adapter, ids, attrs)
                _ipaddr.dns_name = attrs.get("dns_name") or ""
                _ipaddr.custom_field_data.update({"dns_a_record_comment": attrs.get("description") or ""})
                _ipaddr.validated_save()
                adapter.ipaddr_map[(addr_w_pfxl, ids["namespace"])] = _ipaddr.id
            except ValidationError as err:
                adapter.job.logger.warning(
                    f"Error with creating IP Address from A record data: {addr_w_pfxl}-{ids['namespace']}. {err}"
                )
                return None

        return super().create(ids=ids, adapter=adapter, attrs=attrs)

    def update(self, attrs):
        """Update A Record data on IPAddress object in Nautobot."""
        if self.adapter.config.dns_record_type not in (
            DNSRecordTypeChoices.A_RECORD,
            DNSRecordTypeChoices.A_AND_PTR_RECORD,
        ):
            self.adapter.job.logger.warning(
                f"Can't update A record data for IP Address: {self.address}/{self.prefix_length}-{self.namespace}. Nautobot config is not set for A record operations."  # noqa: S608
            )
            return super().update(attrs)

        _ipaddr = OrmIPAddress.objects.get(id=self.pk)
        if attrs.get("dns_name"):
            _ipaddr.dns_name = attrs["dns_name"]
        if "description" in attrs:
            _ipaddr.custom_field_data.update({"dns_a_record_comment": attrs.get("description") or ""})
        try:
            _ipaddr.validated_save()
            return super().update(attrs)
        except ValidationError as err:
            self.adapter.job.logger.warning(
                f"Error with updating A record data for IP Address: {self.address}/{self.prefix_length}-{self.namespace}. {err}"
            )
            return None

    def delete(self):
        """Delete A Record data on IPAddress object in Nautobot."""
        if NautobotDeletableModelChoices.DNS_A_RECORD not in self.adapter.config.nautobot_deletable_models:
            return super().delete()
        if _under_empty_prefix_filter(self):
            # Keep the DNS data on an IP Address kept for the same reason, and report it as kept.
            super().delete()
            self.set_status(DiffSyncStatus.SUCCESS, KEPT_UNDER_EMPTY_FILTER)
            return self

        if self.adapter.config.dns_record_type not in (
            DNSRecordTypeChoices.A_RECORD,
            DNSRecordTypeChoices.A_AND_PTR_RECORD,
        ):
            self.adapter.job.logger.warning(
                f"Can't delete A record data for IP Address: {self.address}/{self.prefix_length}-{self.namespace}. Nautobot config is not set for A record operations."
            )
            return super().delete()

        # Parent record has been already deleted
        if _get_ip_address_ds_key(self) not in self.adapter.ipaddr_map:
            return super().delete()

        _ipaddr = OrmIPAddress.objects.get(id=self.pk)
        _ipaddr.dns_name = ""
        _ipaddr.custom_field_data.update({"dns_a_record_comment": ""})
        try:
            _ipaddr.validated_save()
            return super().delete()
        except ValidationError as err:
            self.adapter.job.logger.warning(
                f"Error with deleting A record data for IP Address: {self.address}/{self.prefix_length}-{self.namespace}. {err}"
            )
            return None


class NautobotDnsHostRecord(DnsHostRecord):
    """Nautobot implementation of the DnsHostRecord Model."""

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create Host Record data on IPAddress object in Nautobot."""
        addr_w_pfxl = f"{ids['address']}/{ids['prefix_length']}"

        if adapter.config.dns_record_type != DNSRecordTypeChoices.HOST_RECORD:
            adapter.job.logger.warning(
                f"Can't create/update Host record data for IP Address: {addr_w_pfxl}-{ids['namespace']}. Nautobot config is not set for Host record operations."  # noqa: S608
            )
            return super().create(ids=ids, adapter=adapter, attrs=attrs)

        ip_pk = adapter.ipaddr_map.get((addr_w_pfxl, ids["namespace"]))
        if ip_pk:
            if adapter.job.debug:
                adapter.job.logger.debug(
                    f"Adding Host record data to an existing IP Address: {addr_w_pfxl}-{ids['namespace']}."
                )
            _ipaddr = OrmIPAddress.objects.get(id=ip_pk)
            _ipaddr.dns_name = attrs.get("dns_name") or ""
            _ipaddr.custom_field_data.update({"dns_host_record_comment": attrs.get("description") or ""})
            try:
                _ipaddr.validated_save()
            except ValidationError as err:
                adapter.job.logger.warning(
                    f"Error with updating Host record data for IP Address: {addr_w_pfxl}-{ids['namespace']}. {err}"
                )
                return None
        else:
            if adapter.job.debug:
                adapter.job.logger.debug(
                    f"Creating IP Address from Host record data: {addr_w_pfxl}-{ids['namespace']}."
                )
            try:
                _ipaddr = _create_ip_address_common(adapter, ids, attrs)
                _ipaddr.dns_name = attrs.get("dns_name") or ""
                _ipaddr.custom_field_data.update({"dns_host_record_comment": attrs.get("description") or ""})
                _ipaddr.validated_save()
                adapter.ipaddr_map[(addr_w_pfxl, ids["namespace"])] = _ipaddr.id
            except ValidationError as err:
                adapter.job.logger.warning(
                    f"Error with creating IP Address from Host record data: {addr_w_pfxl}-{ids['namespace']}. {err}"
                )
                return None

        return super().create(ids=ids, adapter=adapter, attrs=attrs)

    def update(self, attrs):
        """Update Host Record data on IPAddress object in Nautobot."""
        if self.adapter.config.dns_record_type != DNSRecordTypeChoices.HOST_RECORD:
            self.adapter.job.logger.warning(
                f"Can't update Host record data for IP Address: {self.address}/{self.prefix_length}-{self.namespace}. Nautobot config is not set for Host record operations."  # noqa: S608
            )
            return super().update(attrs)

        _ipaddr = OrmIPAddress.objects.get(id=self.pk)
        if "dns_name" in attrs:
            _ipaddr.dns_name = attrs["dns_name"]
        if "description" in attrs:
            _ipaddr.custom_field_data.update({"dns_host_record_comment": attrs.get("description") or ""})
        try:
            _ipaddr.validated_save()
            return super().update(attrs)
        except ValidationError as err:
            self.adapter.job.logger.warning(
                f"Error with updating Host record data for IP Address: {self.address}/{self.prefix_length}-{self.namespace}. {err}"
            )
            return None

    def delete(self):
        """Delete Host Record data on IPAddress object in Nautobot."""
        if NautobotDeletableModelChoices.DNS_HOST_RECORD not in self.adapter.config.nautobot_deletable_models:
            return super().delete()
        if _under_empty_prefix_filter(self):
            # Keep the DNS data on an IP Address kept for the same reason, and report it as kept.
            super().delete()
            self.set_status(DiffSyncStatus.SUCCESS, KEPT_UNDER_EMPTY_FILTER)
            return self

        if self.adapter.config.dns_record_type != DNSRecordTypeChoices.HOST_RECORD:
            self.adapter.job.logger.warning(
                f"Can't delete Host record data for IP Address: {self.address}/{self.prefix_length}-{self.namespace}. Nautobot config is not set for Host record operations."
            )
            return super().delete()

        # Parent record has been already deleted
        if _get_ip_address_ds_key(self) not in self.adapter.ipaddr_map:
            return super().delete()

        _ipaddr = OrmIPAddress.objects.get(id=self.pk)
        _ipaddr.dns_name = ""
        _ipaddr.custom_field_data.update({"dns_host_record_comment": ""})
        try:
            _ipaddr.validated_save()
            return super().delete()
        except ValidationError as err:
            self.adapter.job.logger.warning(
                f"Error with deleting Host record data for IP Address: {self.address}/{self.prefix_length}-{self.namespace}. {err}"
            )
            return None


class NautobotDnsPTRRecord(DnsPTRRecord):
    """Nautobot implementation of the DnsPTRRecord Model."""

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create PTR Record data on IPAddress object in Nautobot."""
        addr_w_pfxl = f"{ids['address']}/{ids['prefix_length']}"

        if adapter.config.dns_record_type != DNSRecordTypeChoices.A_AND_PTR_RECORD:
            adapter.job.logger.warning(
                f"Can't create/update PTR record data for IP Address: {addr_w_pfxl}-{ids['namespace']}. Nautobot config is not set for PTR record operations."  # noqa: S608
            )
            return super().create(ids=ids, adapter=adapter, attrs=attrs)

        ip_pk = adapter.ipaddr_map.get((addr_w_pfxl, ids["namespace"]))
        if ip_pk:
            if adapter.job.debug:
                adapter.job.logger.debug(
                    f"Adding PTR record data to an existing IP Address: {addr_w_pfxl}-{ids['namespace']}."
                )
            _ipaddr = OrmIPAddress.objects.get(id=ip_pk)
            _ipaddr.dns_name = attrs.get("dns_name") or ""
            _ipaddr.custom_field_data.update({"dns_ptr_record_comment": attrs.get("description") or ""})
            try:
                _ipaddr.validated_save()
            except ValidationError as err:
                adapter.job.logger.warning(
                    f"Error with updating PTR record data for IP Address: {addr_w_pfxl}-{ids['namespace']}. {err}"
                )
                return None
        else:
            # We don't allow creating IPs from PTR record only
            adapter.job.logger.warning(
                f"Can't create PTR record on its own. Associated A record must be created for IP Address: {addr_w_pfxl}-{ids['namespace']}."
            )
        return super().create(ids=ids, adapter=adapter, attrs=attrs)

    def update(self, attrs):
        """Update PTR Record data on IPAddress object in Nautobot."""
        if self.adapter.config.dns_record_type != DNSRecordTypeChoices.A_AND_PTR_RECORD:
            self.adapter.job.logger.warning(
                f"Can't update PTR record data for IP Address: {self.address}/{self.prefix_length}-{self.namespace}. Nautobot config is not set for PTR record operations."  # noqa: S608
            )
            return super().update(attrs)

        _ipaddr = OrmIPAddress.objects.get(id=self.pk)
        if "description" in attrs:
            _ipaddr.custom_field_data.update({"dns_ptr_record_comment": attrs.get("description") or ""})
        try:
            _ipaddr.validated_save()
            return super().update(attrs)
        except ValidationError as err:
            self.adapter.job.logger.warning(
                f"Error with updating PTR record data for IP Address: {self.address}/{self.prefix_length}-{self.namespace}. {err}"
            )
            return None

    def delete(self):
        """Delete PTR Record data on IPAddress object in Nautobot."""
        if NautobotDeletableModelChoices.DNS_PTR_RECORD not in self.adapter.config.nautobot_deletable_models:
            return super().delete()
        if _under_empty_prefix_filter(self):
            # Keep the DNS data on an IP Address kept for the same reason, and report it as kept.
            super().delete()
            self.set_status(DiffSyncStatus.SUCCESS, KEPT_UNDER_EMPTY_FILTER)
            return self

        if self.adapter.config.dns_record_type != DNSRecordTypeChoices.A_AND_PTR_RECORD:
            self.adapter.job.logger.warning(
                f"Can't delete PTR record data for IP Address: {self.address}/{self.prefix_length}-{self.namespace}. Nautobot config is not set for PTR record operations."
            )
            return super().delete()

        # Parent record has been already deleted
        if _get_ip_address_ds_key(self) not in self.adapter.ipaddr_map:
            return super().delete()

        _ipaddr = OrmIPAddress.objects.get(id=self.pk)
        _ipaddr.custom_field_data.update({"dns_ptr_record_comment": ""})
        try:
            _ipaddr.validated_save()
            return super().delete()
        except ValidationError as err:
            self.adapter.job.logger.warning(
                f"Error with deleting PTR record data for IP Address: {self.address}/{self.prefix_length}-{self.namespace}. {err}"
            )
            return None
