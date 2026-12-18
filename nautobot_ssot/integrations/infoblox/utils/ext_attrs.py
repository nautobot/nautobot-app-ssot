"""Map Infoblox Extensibility Attribute types to Nautobot custom field types, and convert values between the two.

Only single-value Integer, Date, URL and List (ENUM) EAs get a typed custom field. Every other EA (String, Email,
any multi-value EA) keeps the Text custom field earlier versions created, and its value is compared as a string.
"""

import datetime

from django.utils.text import slugify
from nautobot.extras.choices import CustomFieldTypeChoices

_TYPED = {
    "INTEGER": CustomFieldTypeChoices.TYPE_INTEGER,
    "DATE": CustomFieldTypeChoices.TYPE_DATE,
    "URL": CustomFieldTypeChoices.TYPE_URL,
    "ENUM": CustomFieldTypeChoices.TYPE_SELECT,
}
_CONVERSION_ERRORS = (TypeError, ValueError, OverflowError, OSError)

# Custom field keys `process_ext_attrs` maps to Nautobot relationships instead of plain custom fields.
DEFAULT_LOCATION_EXT_ATTRS = ("site", "facility", "location")
TENANT_EXT_ATTRS = ("tenant", "dept", "department")


def custom_field_key(ext_attr_name: str) -> str:
    """Return the Nautobot custom field key the sync uses for an Infoblox EA name."""
    return slugify(ext_attr_name).replace("-", "_")


def index_definitions(definitions: list) -> tuple:
    """Index WAPI `extensibleattributedef` records by custom field key.

    Args:
        definitions (list): `extensibleattributedef` records with `name`, `type` and `flags`.

    Returns:
        tuple: (dict of key to `{"name", "type", "multi"}`, sorted list of keys that two EA names share). Shared keys
            are left out, so those EAs stay Text. WAPI flag `V` marks an EA that allows multiple values.
    """
    index, shared = {}, set()
    for definition in definitions:
        key = custom_field_key(definition["name"])
        if key in index:
            shared.add(key)
        index[key] = {
            "name": definition["name"],
            "type": definition["type"],
            "multi": "V" in (definition.get("flags") or ""),
        }
    for key in shared:
        del index[key]
    return index, sorted(shared)


def custom_field_type(definition) -> str:
    """Return the custom field type the sync creates for an EA definition: typed only for a single-value EA."""
    if not definition or definition["multi"]:
        return CustomFieldTypeChoices.TYPE_TEXT
    return _TYPED.get(definition["type"], CustomFieldTypeChoices.TYPE_TEXT)


def _to_iso_date(value) -> str:
    """WAPI returns a DATE EA as epoch seconds or an ISO 8601 string; keep the UTC date."""
    # Epoch seconds as text (9+ digits) is what an earlier version stored; a short digit string isn't a timestamp.
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit() and len(value) >= 9):
        return datetime.datetime.fromtimestamp(int(value), tz=datetime.timezone.utc).date().isoformat()
    moment = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if moment.tzinfo:
        moment = moment.astimezone(datetime.timezone.utc)
    return moment.date().isoformat()


def _convert(value, cf_type: str):
    """Convert a value to the form a custom field of `cf_type` stores; raises when it doesn't fit."""
    # A Multi-select or JSON field an admin made for a multi-value EA holds the list itself.
    if cf_type in (CustomFieldTypeChoices.TYPE_MULTISELECT, CustomFieldTypeChoices.TYPE_JSON):
        return value
    if cf_type == CustomFieldTypeChoices.TYPE_INTEGER:
        return int(value)
    if cf_type == CustomFieldTypeChoices.TYPE_DATE:
        return _to_iso_date(value)
    return str(value)


def to_custom_field_value(value, cf_type: str):
    """Convert an EA value read from Infoblox to the form a custom field of `cf_type` stores.

    Integer and Date fields get an int and a `YYYY-MM-DD` string. Every other field gets `str(value)`, which is what
    earlier versions stored, so existing fields compare equal.
    """
    if value is None:
        return None
    try:
        return _convert(value, cf_type)
    except _CONVERSION_ERRORS:
        # A field whose type doesn't fit the EA (e.g. made by hand): Nautobot's validation reports it.
        return str(value)


def is_relationship_ext_attr(key: str, location_ext_attr: str) -> bool:
    """Return True for an EA key that `process_ext_attrs` maps to a Location, VRF, Role or Tenant.

    Uses the same comparison as `process_ext_attrs`, so the two always agree.
    """
    key = key.lower()
    location_key = custom_field_key(location_ext_attr)
    location_keys = (location_key,) if location_key else DEFAULT_LOCATION_EXT_ATTRS
    return key in location_keys or key in TENANT_EXT_ATTRS or key == "vrf" or "role" in key


def ext_attrs_update(  # pylint: disable=too-many-arguments
    desired: dict, current: dict, definitions: dict, location_ext_attr: str, excluded: list, logger, name: str
):
    """Return the WAPI `{"extattrs+": ...}` update that sets the EAs whose Nautobot value differs, or `{}`.

    Only single-value EAs defined in Infoblox are written. Relationship EAs, excluded EAs (`cf_fields_ignore`, by
    name or key) and empty values are skipped: the sync never removes an EA.

    Args:
        desired (dict): Nautobot custom field values, by custom field key.
        current (dict): Infoblox EA values, by custom field key.
        definitions (dict): EA definitions from `index_definitions`.
        location_ext_attr (str): The configured Location EA name, or `""` for the defaults.
        excluded (list): EA names or custom field keys to skip.
        logger: Logger for values that can't be converted to the EA's type.
        name (str): Identifies the object in log messages.

    Returns:
        dict: The `{"extattrs+": ...}` payload, or `{}` when nothing differs.
    """
    to_set = {}
    for key, value in desired.items():
        definition = definitions.get(key)
        # Only a single value for a single-value EA; the sync never removes an EA.
        if not definition or definition["multi"] or value in (None, "") or isinstance(value, list):
            continue
        if key in excluded or definition["name"] in excluded or is_relationship_ext_attr(key, location_ext_attr):
            continue
        if value == current.get(key):
            continue
        ea_cf_type = custom_field_type(definition)
        try:
            new_value = _convert(value, ea_cf_type)
        except _CONVERSION_ERRORS:
            logger.warning(
                "Skipped Extensibility Attribute %s on %s: the value %r can't be written as Infoblox type %s.",
                definition["name"],
                name,
                value,
                definition["type"],
            )
            continue
        # A Text field from an earlier version may hold the same value in another form ("07", epoch seconds).
        if new_value == _convert_or_none(current.get(key), ea_cf_type):
            continue
        to_set[definition["name"]] = {"value": new_value}
    return {"extattrs+": to_set} if to_set else {}


def _convert_or_none(value, cf_type: str):
    try:
        return None if value is None else _convert(value, cf_type)
    except _CONVERSION_ERRORS:
        return None
