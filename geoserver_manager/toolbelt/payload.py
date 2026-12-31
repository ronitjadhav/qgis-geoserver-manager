#! python3  # noqa: E265

"""
GeoServer's JSON payload shapes, tolerated in one place.

A collection comes back as `{"layers": {"layer": [...]}}`, but an empty one
is `{"layers": ""}`, a one-entry one may wrap a bare object, or, for the
`list=available` and GeoWebCache answers, a bare string, instead of a
one-item list. Every tab used to carry its own copy of these rules.

No QGIS import: the unit suite runs this on a plain Python.
"""

import math
import re
from datetime import datetime


def unwrap(payload, list_key, item_key):
    """Entries of a collection payload, always as a list."""
    container = payload.get(list_key) if isinstance(payload, dict) else None
    if not isinstance(container, dict):
        return []
    items = container.get(item_key) or []
    if isinstance(items, (dict, str)):
        return [items]
    return list(items)


def as_list(value):
    """A GeoWebCache collection: "" when empty, bare when it has one entry."""
    if value in (None, ""):
        return []
    # Any scalar is one entry: a single SRS comes back as the number 4326.
    return list(value) if isinstance(value, (list, tuple)) else [value]


def as_int(value, default=0):
    """An integer as GeoServer wrote it, or the default when it is not one."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def keyword_list(value):
    """A resource's keywords as a list of strings.

    The library normalises them to a list, raw REST wraps them as
    {"string": [...]}, and a single keyword comes back bare: a live server
    showed all three.
    """
    if isinstance(value, dict):
        value = value.get("string")
    return [str(keyword) for keyword in as_list(value)]


def words(value):
    """A form's list field (keywords, an SRS list) as clean strings: each
    trimmed, blanks dropped. None or "" is no word at all."""
    return [str(item).strip() for item in (value or ()) if str(item).strip()]


def text_of(value):
    """A title or an abstract as one line: a string, or {language: text}."""
    if isinstance(value, dict):
        return "; ".join(f"{lang}: {text}" for lang, text in sorted(value.items()))
    return "" if value is None else str(value)


def name_of(item):
    """Name of a list entry: geoservercloud returns dicts, tolerate strings."""
    return item.get("name", str(item)) if isinstance(item, dict) else str(item)


def crs_text(value):
    """A CRS, which GeoServer gives either as a string or as {"$": …}."""
    if isinstance(value, dict):
        return str(value.get("$", ""))
    return "" if value is None else str(value)


def bbox_text(box):
    """One line for a bounding box, or "" when it is not one.

    `minx, miny → maxx, maxy  (crs)`, the same words on every tab.
    """
    if not isinstance(box, dict) or not {"minx", "miny", "maxx", "maxy"} <= set(box):
        return ""
    text = "{minx}, {miny} → {maxx}, {maxy}".format(
        **{key: box[key] for key in ("minx", "miny", "maxx", "maxy")}
    )
    crs = crs_text(box.get("crs"))
    return f"{text}  ({crs})" if crs else text


def changed(before, after, mapping):
    """{REST key: new value} for the form fields that differ, else {}.

    `mapping` is (form key, REST key) pairs. An edit sends only these, as a
    partial PUT that GeoServer merges, so nothing the form does not show is
    touched.
    """
    return {
        rest_key: after.get(key)
        for key, rest_key in mapping
        if after.get(key) != before.get(key)
    }


# -- SQL views ----------------------------------------------------------------
# A SQL view is a feature type whose metadata holds this entry.
VIRTUAL_TABLE = "JDBC_VIRTUAL_TABLE"
# What GeoServer's web interface fills in for a new parameter. A parameter
# saved without a validator is not checked at all, which lets a client inject
# SQL through `viewparams`.
DEFAULT_VALIDATOR = r"^[\w\d\s]+$"
# The form fields of a SQL view, beside the layer's own.
VIEW_FIELDS = ("sql", "geometry_column", "geometry_type", "key_columns", "parameters")
GEOMETRY_TYPES = (
    "Geometry",
    "Point",
    "LineString",
    "Polygon",
    "MultiPoint",
    "MultiLineString",
    "MultiPolygon",
    "GeometryCollection",
)


def metadata_entries(resource):
    """A resource's metadata entries, always as a list."""
    entries = ((resource or {}).get("metadata") or {}).get("entry") or []
    return [entries] if isinstance(entries, dict) else list(entries)


def virtual_table(resource):
    """The SQL view of a feature type, or None for a table."""
    for entry in metadata_entries(resource):
        if isinstance(entry, dict) and entry.get("@key") == VIRTUAL_TABLE:
            return entry.get("virtualTable") or {}
    return None


def view_geometries(view):
    """A SQL view's geometry columns, always as a list: a view made in the web
    interface can have several, and GeoServer then writes a list."""
    return [g for g in as_list((view or {}).get("geometry")) if isinstance(g, dict)]


def view_form_values(view):
    """A SQL view as the form shows it: its first geometry column. GeoServer
    adds a newline to the SQL and writes a numeric default as a number. Its
    web interface stores Windows line ends, which an editor keeps."""
    geometry = (view_geometries(view) or [{}])[0]
    return {
        "sql": str(view.get("sql") or "").replace("\r\n", "\n").strip(),
        "geometry_column": str(geometry.get("name") or ""),
        "geometry_type": str(geometry.get("type") or "Geometry"),
        "key_columns": [str(key) for key in as_list(view.get("keyColumn"))],
        "parameters": [
            [
                str(p.get("name") or ""),
                "" if p.get("defaultValue") is None else str(p["defaultValue"]),
                str(p.get("regexpValidator") or ""),
            ]
            for p in as_list(view.get("parameter"))
            if isinstance(p, dict)
        ],
    }


def view_of(name, values, srid, escape_sql=False, old=None):
    """The virtualTable GeoServer stores, from the form's values and the view
    stored before (`old`, None for a new one).

    The form shows one geometry column: the others of `old` are kept. A new
    parameter without a validator gets DEFAULT_VALIDATOR; one stored without
    keeps none, as a date or a decimal needs (an SQL edit added it, and
    clients sending "2026-01-01" were refused).
    """
    view = {"name": name, "sql": values["sql"].strip(), "escapeSql": escape_sql}
    keys = [key.strip() for key in values.get("key_columns") or [] if key.strip()]
    if keys:
        view["keyColumn"] = keys if len(keys) > 1 else keys[0]
    geometries = view_geometries(old)[1:]
    column = (values.get("geometry_column") or "").strip()
    if column:
        geometries.insert(
            0,
            {
                "name": column,
                "type": values.get("geometry_type") or "Geometry",
                "srid": srid,
            },
        )
    if geometries:
        view["geometry"] = geometries if len(geometries) > 1 else geometries[0]
    unvalidated = {
        str(p.get("name") or "")
        for p in as_list((old or {}).get("parameter"))
        if isinstance(p, dict) and not p.get("regexpValidator")
    }
    parameters = []
    for name, default, validator in values.get("parameters") or []:
        if not name.strip():
            continue
        parameter = {"name": name.strip(), "defaultValue": default or ""}
        validator = validator or (
            "" if name.strip() in unvalidated else DEFAULT_VALIDATOR
        )
        if validator:
            parameter["regexpValidator"] = validator
        parameters.append(parameter)
    if parameters:
        view["parameter"] = parameters
    return view


def with_view(entries, view):
    """The metadata entries with the SQL view's replaced, the others kept: a
    metadata PUT replaces the whole map."""
    kept = [
        e
        for e in entries
        if not (isinstance(e, dict) and e.get("@key") == VIRTUAL_TABLE)
    ]
    return kept + [{"@key": VIRTUAL_TABLE, "virtualTable": view}]


# -- Dimensions ---------------------------------------------------------------
# A layer's time and elevation, as metadata entries holding a dimensionInfo.
DIMENSIONS = ("time", "elevation")
# A time resolution is stored in milliseconds; the units the form offers.
TIME_UNITS = (
    ("weeks", 604_800_000),
    ("days", 86_400_000),
    ("hours", 3_600_000),
    ("minutes", 60_000),
    ("seconds", 1000),
    ("milliseconds", 1),
)
# The attribute bindings each dimension can use. Another one is stored and
# then breaks the layer (measured on 2.28.5), so the form offers only these.
_TIME_BINDINGS = ("Date", "Timestamp", "Time")
_ELEVATION_BINDINGS = ("Short", "Integer", "Long", "Float", "Double", "BigDecimal")
# The times GeoServer reads as a reference value (measured on 2.28.5 and 3.0.2).
_NEAREST_TIME = re.compile(
    r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d:\d\d)?|(?i:current)"
)
_DATE, _PERIOD = r"(\d{4}(-\d\d){0,2}|\d{4}-\d\d-\d\dT[\d:.]+Z)", r"P[\dT][\w.]*"
_FIXED_TIME = re.compile(
    rf"{_DATE}(/({_DATE}|{_PERIOD}|(?i:current|now)))?"
    rf"|{_PERIOD}/({_DATE}|(?i:present))|(?i:current|now|present)"
)


def attribute_bindings(resource):
    """A feature type's attributes as (name, binding's short name) pairs."""
    attributes = (resource or {}).get("attributes") or []
    if isinstance(attributes, dict):
        attributes = attributes.get("attribute") or []
    if isinstance(attributes, dict):
        attributes = [attributes]
    return [
        (str(a.get("name")), str(a.get("binding") or "").rsplit(".", 1)[-1])
        for a in attributes
        if isinstance(a, dict) and a.get("name")
    ]


def dimension_attributes(resource, dimension):
    """The attributes a dimension can use: dates for time, numbers for elevation."""
    kinds = _TIME_BINDINGS if dimension == "time" else _ELEVATION_BINDINGS
    return [name for name, binding in attribute_bindings(resource) if binding in kinds]


def reads_reference(dimension, strategy, text):
    """Whether GeoServer reads this reference value of a dimension's default.
    It stores any text, and one it cannot read breaks every map of the layer."""
    nearest = strategy == "NEAREST"
    try:
        if dimension == "elevation":  # a number; a fixed one can be a range
            numbers = text.split("/", 0 if nearest else 1)
            return all(math.isfinite(float(number)) for number in numbers)
        if nearest and text[:1].isdigit():
            datetime.fromisoformat(text[:19])  # refuses a 30 February
    except ValueError:
        return False
    return bool((_NEAREST_TIME if nearest else _FIXED_TIME).fullmatch(text))


def dimension_form_values(resource):
    """Each dimension's settings as the form shows them, prefixed time_ or
    elevation_. A resolution is split into a number and, for time, a unit."""
    stored = {
        entry.get("@key"): entry.get("dimensionInfo") or {}
        for entry in metadata_entries(resource)
        if isinstance(entry, dict) and entry.get("@key") in DIMENSIONS
    }
    values = {}
    for dimension in DIMENSIONS:
        info = stored.get(dimension, {})
        default = info.get("defaultValue") or {}
        reference = default.get("referenceValue")
        values.update(
            {
                f"{dimension}_enabled": bool(info.get("enabled")),
                f"{dimension}_attribute": str(info.get("attribute") or ""),
                f"{dimension}_end_attribute": str(info.get("endAttribute") or ""),
                f"{dimension}_presentation": info.get("presentation") or "LIST",
                f"{dimension}_default": default.get("strategy") or "BUILTIN",
                f"{dimension}_reference": "" if reference is None else str(reference),
            }
        )
        resolution = info.get("resolution")
        if dimension == "time":
            count, unit = time_resolution(resolution)
            values.update(time_resolution=count, time_resolution_unit=unit)
        else:
            values.update(
                elevation_resolution="" if resolution is None else str(resolution),
                elevation_units=str(info.get("units") or "EPSG:5030"),
                elevation_unit_symbol=str(info.get("unitSymbol") or "m"),
            )
    return values


def time_resolution(milliseconds):
    """(count, unit) for a stored time resolution: the largest unit it fills
    exactly, down to milliseconds, so a saved value comes back as it was;
    (1, "days") when there is none."""
    try:
        milliseconds = int(milliseconds)
    except (TypeError, ValueError):
        return 1, "days"
    if milliseconds <= 0:
        return 1, "days"
    for unit, size in TIME_UNITS:  # the last unit, milliseconds, always fits
        if milliseconds % size == 0:
            return milliseconds // size, unit


def dimension_info(dimension, values, stored=None):
    """The dimensionInfo GeoServer stores, from the form's values, over what
    was stored (a field the form does not show is kept)."""
    info = dict(stored or {})
    info.update(
        enabled=True,
        attribute=values[f"{dimension}_attribute"],
        presentation=values[f"{dimension}_presentation"],
    )
    end = values.get(f"{dimension}_end_attribute") or ""
    if end:
        info["endAttribute"] = end
    else:
        info.pop("endAttribute", None)
    info.pop("resolution", None)
    if values[f"{dimension}_presentation"] == "DISCRETE_INTERVAL":
        if dimension == "time":
            size = dict(TIME_UNITS)[values["time_resolution_unit"]]
            info["resolution"] = int(values["time_resolution"]) * size
        else:
            info["resolution"] = float(values["elevation_resolution"])
    if dimension == "time":
        info.setdefault("units", "ISO8601")
    else:
        info["units"] = values["elevation_units"]
        info["unitSymbol"] = values["elevation_unit_symbol"]
    default = {"strategy": values[f"{dimension}_default"]}
    if default["strategy"] in ("NEAREST", "FIXED"):
        default["referenceValue"] = values[f"{dimension}_reference"]
    info["defaultValue"] = default
    return info


def with_dimensions(entries, values, changed=DIMENSIONS):
    """The metadata entries with each changed dimension as the form left it, the
    others kept: a metadata PUT replaces the whole map. A dimension turned
    off keeps its settings, with enabled false."""
    by_key = {e.get("@key"): e for e in entries if isinstance(e, dict)}
    kept = [
        e for e in entries if not (isinstance(e, dict) and e.get("@key") in changed)
    ]
    for dimension in changed:
        stored = (by_key.get(dimension) or {}).get("dimensionInfo")
        if values.get(f"{dimension}_enabled"):
            info = dimension_info(dimension, values, stored)
        elif stored is not None:
            info = dict(stored, enabled=False)
        else:
            continue
        kept.append({"@key": dimension, "dimensionInfo": info})
    return kept
