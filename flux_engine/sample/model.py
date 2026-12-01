# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Read a FLUID contract's ports and columns for a sample: untrusted text in, a closed model out.

The text is read by :func:`flux_stats.exact_yaml.load_documents`, the bounded read every bundle
file gets (no float, no datetime, aliases and nesting bounded before anything is built), after
its size is checked. A ``$ref`` anywhere is refused (``FLX-3416``): nothing is fetched.

**Ports.** An output port is an ``exposes[]`` entry whose ``contract.schema`` (or ``schema``)
lists columns; its id is its ``exposeId``. An input stream is a ``builds[]`` entry whose
``properties.stream`` carries a ``schema``; its id is ``<build id>/stream``, so it never shares
an id with an output port.

**Columns.** A column is read in FLUID 0.7.7's column-object notation (``fields``, ``element``,
``key``, ``value``) or as a type string (``ARRAY<STRUCT<a INT, b STRING>>``), and the two mix
at any level. A nested column that declares nothing inside is :class:`Empty`: its values are
empty containers and it is flagged undeclared, so no field is invented. Every type, rule and
bound is decided here, so the value engine reads a :class:`Field` and never the YAML.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from flux_engine.core.canonical import nfc
from flux_engine.core.errors import FluxError
from flux_engine.sample.bounds import BOUNDS, FLUID_VERSIONS
from flux_engine.sample.errors import (
    FLX_3410,
    FLX_3412,
    FLX_3413,
    FLX_3414,
    FLX_3416,
)
from flux_engine.sample.pattern import Pattern, compile_pattern
from flux_engine.seam.contract import TYPE_ALIASES, LogicalKind, integer_bits
from flux_engine.seam.range_rules import and_parts, declared_range_bounds
from flux_stats.fidelity import declared_enum_values, split_type_params

__all__ = [
    "FLUID_VERSIONS",
    "Array",
    "Contract",
    "Empty",
    "Field",
    "MapOf",
    "Node",
    "Port",
    "Rules",
    "Scalar",
    "Struct",
    "read_contract",
]


_FLOAT_TYPES = frozenset(
    {"float", "float4", "float8", "float32", "float64", "double", "double precision", "real"}
)
_UUID_TYPES = frozenset({"uuid", "uniqueidentifier", "guid"})
_ZONED_TYPES = frozenset(
    {"timestamptz", "timestamp_tz", "timestamp_ltz", "timestamp with time zone"}
)
_REFUSED_TYPES: Mapping[str, str] = {
    "time": "a time of day",
    "interval": "a duration",
    "geography": "a geospatial value",
    "geometry": "a geospatial value",
    "geom": "a geospatial value",
    "point": "a geospatial value",
    "hll": "a sketch",
}
_STRUCT_HEADS = frozenset({"struct", "row", "record"})
_ARRAY_HEADS = frozenset({"array", "list"})
_OBJECT_HEADS = frozenset({"json", "jsonb", "super", "variant", "object"})
_TEXT_LIMITED = frozenset({"varchar", "varchar2", "nvarchar", "char", "nchar", "character"})
_FIXED_LENGTH = frozenset({"char", "nchar", "character"})
_ANGLE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*<(.*)>\s*", re.DOTALL)
_SEPARATORS = ("\x1e", "\x1f")
#: The largest integer a JSON number carries exactly (RFC 8785 refuses one past it).
_SAFE_INTEGER = 2**53 - 1


@dataclass(frozen=True)
class Rules:
    """What a scalar's declaration allows: every value a sample makes keeps all of it."""

    #: The allowed values, as the contract spells them (NFC), in declared order.
    allowed: Tuple[str, ...] = ()
    #: The low and high end: a ``Decimal`` for a number, epoch milliseconds for a date or a
    #: timestamp. ``None`` is an end the contract leaves open.
    low: Optional[Union[Decimal, int]] = None
    high: Optional[Union[Decimal, int]] = None
    low_strict: bool = False
    high_strict: bool = False
    pattern: Optional[Pattern] = None
    #: The longest and the exact length of a text value (``varchar(n)``, ``char(n)``).
    max_length: Optional[int] = None
    fixed_length: Optional[int] = None


@dataclass(frozen=True)
class Scalar:
    """One scalar type: ``kind`` is one of string, int, decimal, float, bool, date, timestamp,
    uuid, bytes."""

    kind: str
    declared: str
    #: Integers: the type's own range. Decimals: precision and scale. Timestamps: fraction digits.
    int_low: int = -_SAFE_INTEGER
    int_high: int = _SAFE_INTEGER
    precision: int = 0
    scale: int = 0
    digits: int = 3
    zoned: bool = False


@dataclass(frozen=True)
class Struct:
    fields: Tuple["Field", ...]


@dataclass(frozen=True)
class Array:
    element: "Field"


@dataclass(frozen=True)
class MapOf:
    key: "Field"
    value: "Field"


@dataclass(frozen=True)
class Empty:
    """A nested column that declares nothing inside: an empty ``object`` or ``array``."""

    container: str


Node = Union[Scalar, Struct, Array, MapOf, Empty]


@dataclass(frozen=True)
class Field:
    """A column, a struct member, or an array's element, a map's key or value."""

    name: str
    #: Names from the port down to this field: a column's name, then ``[]``, ``{key}`` or
    #: ``{value}`` for a collection's parts and a member's name for a struct's.
    path: Tuple[str, ...]
    declared: str
    node: Node
    nullable: bool
    rules: Rules = field(default_factory=Rules)
    semantic: Optional[str] = None
    unique: bool = False
    #: Declarations a sample does not evaluate, by key, such as ``quality``.
    unchecked: Tuple[str, ...] = ()

    @property
    def where(self) -> str:
        return ".".join(self.path)


@dataclass(frozen=True)
class Port:
    id: str
    kind: str  # "output" or "input-stream"
    columns: Tuple[Field, ...]
    key_columns: Tuple[Field, ...] = ()
    #: An input stream's metadata columns that read the record's headers.
    headers: bool = False
    #: The value column a stream's timestamps come from, if the build names one.
    event_time: Optional[str] = None
    #: An input stream's key: the prefix its columns carry, and its format.
    key_prefix: str = ""
    key_format: str = "json"


@dataclass(frozen=True)
class Contract:
    fluid_version: str
    ports: Tuple[Port, ...]


# ---------------------------------------------------------------------------
# The text
# ---------------------------------------------------------------------------


def _load(text: Union[str, bytes]) -> Mapping[str, Any]:
    from flux_stats.exact_yaml import ReadBudget, ReadLimits, load_documents

    raw = text.encode("utf-8") if isinstance(text, str) else bytes(text)
    if len(raw) > BOUNDS.max_text_bytes:
        raise FluxError(
            FLX_3414,
            f"the contract text is {len(raw)} bytes, above the {BOUNDS.max_text_bytes} bytes "
            "a sample reads",
        )
    try:
        decoded = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise FluxError(FLX_3410, "the contract text is not UTF-8") from None
    limits = ReadLimits(values=BOUNDS.max_document_values, depth=BOUNDS.max_document_depth)
    try:
        documents = load_documents(decoded, name="contract", budget=ReadBudget(limits))
    except FluxError as error:
        raise FluxError(FLX_3410, error.detail) from None
    if len(documents) != 1:
        raise FluxError(
            FLX_3410, f"the contract text holds {len(documents)} mapping documents, not one"
        )
    return documents[0]


def _refuse_references(value: Any, where: str) -> None:
    """Refuse a ``$ref`` anywhere in *value*. The document's depth is already bounded."""
    stack: List[Tuple[Any, str]] = [(value, where)]
    while stack:
        item, at = stack.pop()
        if isinstance(item, Mapping):
            if "$ref" in item:
                raise FluxError(FLX_3416, f"{at or '(top)'} holds a $ref")
            stack.extend((v, f"{at}.{k}" if at else str(k)) for k, v in item.items())
        elif isinstance(item, list):
            stack.extend((v, f"{at}[{i}]") for i, v in enumerate(item))


def _text(value: Any) -> Optional[str]:
    return value if isinstance(value, str) and value.strip() else None


def _list(value: Any, where: str) -> List[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise FluxError(FLX_3410, f"{where} is not a list")
    return value


def _mapping(value: Any, where: str) -> Mapping[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise FluxError(FLX_3410, f"{where} is not a mapping")
    return value


# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------


def _type_name(declared: str) -> Tuple[str, Optional[str]]:
    name, params = split_type_params(" ".join(nfc(declared).strip().split()))
    return name.lower(), params


def _scalar(declared: str, where: str) -> Scalar:
    """The scalar *declared* names, or ``FLX-3412`` naming *where* and the type."""
    name, params = _type_name(declared)
    if name in _FLOAT_TYPES:
        return Scalar(kind="float", declared=declared)
    if name in _UUID_TYPES:
        return Scalar(kind="uuid", declared=declared)
    if name in _REFUSED_TYPES:
        raise FluxError(
            FLX_3412,
            f"{where}: type {declared!r} is {_REFUSED_TYPES[name]}, which a sample makes no values for",
        )
    kind = TYPE_ALIASES.get(name)
    if kind is None:
        raise FluxError(FLX_3412, f"{where}: type {declared!r} is not a type a sample reads")
    if kind is LogicalKind.STRING:
        return Scalar(kind="string", declared=declared)
    if kind is LogicalKind.INT:
        if name == "year":
            return Scalar(kind="int", declared=declared, int_low=1, int_high=9999)
        bits = integer_bits(declared)
        if bits is None:
            return Scalar(kind="int", declared=declared)
        return Scalar(
            kind="int",
            declared=declared,
            int_low=max(-(2 ** (bits - 1)), -_SAFE_INTEGER),
            int_high=min(2 ** (bits - 1) - 1, _SAFE_INTEGER),
        )
    if kind is LogicalKind.DECIMAL:
        parts = [p.strip() for p in (params or "").split(",")]
        if len(parts) != 2 or not all(p.isdigit() for p in parts):
            raise FluxError(
                FLX_3412,
                f"{where}: type {declared!r} needs a precision and a scale, as in decimal(18,2)",
            )
        precision, scale = int(parts[0]), int(parts[1])
        if precision < 1 or not 0 <= scale <= precision or precision > 76:
            raise FluxError(
                FLX_3412,
                f"{where}: type {declared!r} needs 1 <= precision <= 76 and 0 <= scale <= precision",
            )
        return Scalar(kind="decimal", declared=declared, precision=precision, scale=scale)
    if kind is LogicalKind.BOOL:
        return Scalar(kind="bool", declared=declared)
    if kind is LogicalKind.DATE:
        return Scalar(kind="date", declared=declared)
    if kind is LogicalKind.TIMESTAMP:
        digits = 3
        if params is not None and params.strip().isdigit() and int(params) <= 9:
            digits = int(params)
        return Scalar(
            kind="timestamp", declared=declared, digits=digits, zoned=name in _ZONED_TYPES
        )
    if kind is LogicalKind.BYTES:
        return Scalar(kind="bytes", declared=declared)
    raise FluxError(FLX_3412, f"{where}: type {declared!r} is not a type a sample reads")


def _split_top(text: str, where: str, declared: str) -> List[str]:
    """Split a comma list at the top level only: ``a INT, b MAP<STRING, INT>`` is two parts.

    Adapted from the column reader of the engine's earlier sample work; a bracket that closes
    what it never opened is refused instead of read.
    """
    parts: List[str] = []
    depth = 0
    current: List[str] = []
    for ch in text:
        if ch in "<(":
            depth += 1
        elif ch in ">)":
            depth -= 1
            if depth < 0:
                raise FluxError(FLX_3412, f"{where}: type {declared!r} cannot be read")
        if ch == "," and depth == 0:
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(ch)
    parts.append("".join(current).strip())
    if depth != 0 or any(not p for p in parts):
        raise FluxError(FLX_3412, f"{where}: type {declared!r} cannot be read")
    return parts


def _depth_bound(path: Tuple[str, ...], depth: int) -> None:
    if depth > BOUNDS.max_type_depth:
        raise FluxError(
            FLX_3414,
            f"{'.'.join(path)}: nests {depth} levels, above the {BOUNDS.max_type_depth} a type may nest",
        )


def _type_string(
    text: str, path: Tuple[str, ...], depth: int, declared: str, nullable: bool, name: str
) -> Field:
    """A field from a type string such as ``array<struct<id:int,tags:array<string>>>``."""
    _depth_bound(path, depth)
    where = ".".join(path)
    stripped = text.strip()
    match = _ANGLE.fullmatch(stripped)
    if match is None:
        head, _ = _type_name(stripped)
        if head in _STRUCT_HEADS or head in _OBJECT_HEADS or head == "map":
            node: Node = Empty("object")
        elif head in _ARRAY_HEADS:
            node = Empty("array")
        else:
            return _scalar_field(stripped, path, nullable, name, {})
        return Field(name=name, path=path, declared=stripped, node=node, nullable=nullable)
    head = match.group(1).lower()
    inner = match.group(2)
    if head in _ARRAY_HEADS:
        element = _type_string(inner, path + ("[]",), depth + 1, declared, True, "[]")
        return Field(name, path, stripped, Array(element), nullable)
    if head == "map":
        parts = _split_top(inner, where, declared)
        if len(parts) != 2:
            raise FluxError(FLX_3412, f"{where}: type {declared!r} cannot be read")
        key = _type_string(parts[0], path + ("{key}",), depth + 1, declared, False, "{key}")
        value = _type_string(parts[1], path + ("{value}",), depth + 1, declared, True, "{value}")
        _require_scalar_key(key)
        return Field(name, path, stripped, MapOf(key, value), nullable)
    if head in _STRUCT_HEADS:
        members: List[Field] = []
        for part in _split_top(inner, where, declared):
            cut = re.search(r"[:\s]", part)
            if cut is None or cut.start() == 0:
                raise FluxError(FLX_3412, f"{where}: type {declared!r} cannot be read")
            member = part[: cut.start()]
            _require_name(member, where)
            rest = part[cut.start() :].lstrip(": \t\n")
            members.append(_type_string(rest, path + (member,), depth + 1, declared, True, member))
        _require_distinct(members, where)
        return Field(name, path, stripped, Struct(tuple(members)), nullable)
    raise FluxError(FLX_3412, f"{where}: type {declared!r} cannot be read")


def _require_scalar_key(key: Field) -> None:
    if not isinstance(key.node, Scalar):
        raise FluxError(FLX_3412, f"{key.where}: a map key is a scalar type, not {key.declared!r}")


def _require_name(name: Any, where: str) -> str:
    if not isinstance(name, str) or not name.strip():
        raise FluxError(FLX_3410, f"{where}: a column has no name")
    if any(sep in name for sep in _SEPARATORS):
        raise FluxError(FLX_3412, f"{where}: a column name holds a control separator")
    return nfc(name)


def _require_distinct(fields: Sequence[Field], where: str) -> None:
    seen = set()
    for item in fields:
        if item.name in seen:
            raise FluxError(
                FLX_3410, f"{where or 'the port'}: column {item.name!r} is declared twice"
            )
        seen.add(item.name)


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------


def _decimal(text: str) -> Optional[Decimal]:
    try:
        value = Decimal(text.strip().strip("'\""))
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


_NUMERIC_BOUND = re.compile(r"^\s*(>=|<=|>|<)\s*(\S+)\s*$")
_NUMERIC_BETWEEN = re.compile(r"^\s*between\s+(\S+)\s+and\s+(\S+)\s*$", re.IGNORECASE)


def _numeric_range(
    constraint: str, where: str
) -> Tuple[Optional[Decimal], Optional[Decimal], bool, bool]:
    """``between A and B`` or ``>= A and <= B`` (``>``, ``<`` too), as the date grammar spells it."""
    between = _NUMERIC_BETWEEN.match(constraint)
    if between is not None:
        low, high = _decimal(between.group(1)), _decimal(between.group(2))
        if low is None or high is None:
            raise FluxError(FLX_3413, f"{where}: range {constraint!r} cannot be read")
        return low, high, False, False
    low_v: Optional[Decimal] = None
    high_v: Optional[Decimal] = None
    low_strict = high_strict = False
    for part in and_parts(constraint):
        match = _NUMERIC_BOUND.match(part)
        value = _decimal(match.group(2)) if match else None
        if match is None or value is None:
            raise FluxError(FLX_3413, f"{where}: range {constraint!r} cannot be read")
        operator = match.group(1)
        if operator.startswith(">"):
            if low_v is None or value > low_v or (value == low_v and operator == ">"):
                low_v, low_strict = value, operator == ">"
        elif high_v is None or value < high_v or (value == high_v and operator == "<"):
            high_v, high_strict = value, operator == "<"
    return low_v, high_v, low_strict, high_strict


def _allowed_from_rule(constraint: str, where: str) -> Tuple[str, ...]:
    text = constraint.strip()
    if text.lower().startswith("in ") or text.lower().startswith("in("):
        text = text[2:].strip()
    if text.startswith("(") and text.endswith(")"):
        text = text[1:-1]
    try:
        values = declared_enum_values(f"enum({text})")
    except FluxError:
        values = ()
    if not values:
        raise FluxError(FLX_3413, f"{where}: allowed values {constraint!r} cannot be read")
    return tuple(nfc(v) for v in values)


def _rules(column: Mapping[str, Any], scalar: Scalar, where: str) -> Rules:
    name, params = _type_name(scalar.declared)
    allowed: Tuple[str, ...] = ()
    if name == "enum":
        try:
            allowed = tuple(nfc(v) for v in declared_enum_values(scalar.declared))
        except FluxError:
            raise FluxError(
                FLX_3413, f"{where}: allowed values {scalar.declared!r} cannot be read"
            ) from None
    max_length = fixed_length = None
    if name in _TEXT_LIMITED and params is not None:
        if not params.strip().isdigit() or int(params) < 1:
            raise FluxError(FLX_3412, f"{where}: type {scalar.declared!r} cannot be read")
        max_length = int(params)
        if name in _FIXED_LENGTH:
            fixed_length = max_length
    low: Optional[Union[Decimal, int]] = None
    high: Optional[Union[Decimal, int]] = None
    low_strict = high_strict = False
    pattern: Optional[Pattern] = None
    rules = _list(column.get("validationRules"), f"{where}.validationRules")
    if column.get("identifierFormat") is not None:
        raise FluxError(
            FLX_3413, f"{where}: identifierFormat is a constraint a sample does not honour"
        )
    for index, rule in enumerate(rules):
        rule = _mapping(rule, f"{where}.validationRules[{index}]")
        kind = str(rule.get("type") or "").lower()
        constraint = rule.get("constraint")
        if kind == "custom":
            raise FluxError(FLX_3413, f"{where}: a custom validation rule cannot be honoured")
        if not isinstance(constraint, str):
            raise FluxError(
                FLX_3413, f"{where}: a {kind or 'validation'} rule has no constraint text"
            )
        if kind == "regex":
            if scalar.kind != "string":
                raise FluxError(
                    FLX_3413, f"{where}: a regex rule on a {scalar.kind} column cannot be honoured"
                )
            if pattern is not None:
                raise FluxError(
                    FLX_3413, f"{where}: a column with two regex rules cannot be honoured"
                )
            pattern = compile_pattern(constraint, where)
        elif kind == "enum":
            values = _allowed_from_rule(constraint, where)
            allowed = tuple(v for v in allowed if v in values) if allowed else values
            if not allowed:
                raise FluxError(FLX_3413, f"{where}: the allowed values leave no value")
        elif kind == "range":
            if scalar.kind in ("int", "decimal", "float"):
                lo, hi, ls, hs = _numeric_range(constraint, where)
                if lo is not None and (low is None or lo > low):
                    low, low_strict = lo, ls
                if hi is not None and (high is None or hi < high):
                    high, high_strict = hi, hs
            elif scalar.kind not in ("date", "timestamp"):
                raise FluxError(
                    FLX_3413, f"{where}: a range on a {scalar.kind} column cannot be honoured"
                )
        else:
            raise FluxError(
                FLX_3413, f"{where}: a validation rule of type {kind!r} cannot be honoured"
            )
    if scalar.kind in ("date", "timestamp") and any(
        isinstance(r, Mapping) and str(r.get("type") or "").lower() == "range" for r in rules
    ):
        bounds = declared_range_bounds(column)
        if bounds is None:
            raise FluxError(FLX_3413, f"{where}: its range cannot be read")
        low, high, low_strict, high_strict = bounds
    if allowed and scalar.kind not in ("string", "uuid"):
        allowed = _typed_allowed(allowed, scalar, where)
    return Rules(
        allowed=allowed,
        low=low,
        high=high,
        low_strict=low_strict,
        high_strict=high_strict,
        pattern=pattern,
        max_length=max_length,
        fixed_length=fixed_length,
    )


def _typed_allowed(values: Tuple[str, ...], scalar: Scalar, where: str) -> Tuple[str, ...]:
    """Allowed values of a non-text column, refused unless each one is a value of its type."""
    for value in values:
        ok = False
        if scalar.kind == "int":
            ok = re.fullmatch(r"-?[0-9]{1,16}", value) is not None
        elif scalar.kind in ("decimal", "float"):
            ok = _decimal(value) is not None
        elif scalar.kind == "bool":
            ok = value.lower() in ("true", "false")
        elif scalar.kind == "date":
            ok = re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value) is not None
        if not ok:
            raise FluxError(FLX_3413, f"{where}: allowed value {value!r} is not a {scalar.kind}")
    return values


# ---------------------------------------------------------------------------
# Columns
# ---------------------------------------------------------------------------


def _scalar_field(
    declared: str,
    path: Tuple[str, ...],
    nullable: bool,
    name: str,
    column: Mapping[str, Any],
    *,
    unique: bool = False,
) -> Field:
    where = ".".join(path)
    scalar = _scalar(declared, where)
    rules = _rules(column, scalar, where)
    semantic = _text(column.get("semanticType"))
    unchecked = ("quality",) if column.get("quality") else ()
    return Field(
        name=name,
        path=path,
        declared=declared,
        node=scalar,
        nullable=nullable,
        rules=rules,
        semantic=semantic.lower() if semantic else None,
        unique=unique,
        unchecked=unchecked,
    )


def _column(
    raw: Any,
    path: Tuple[str, ...],
    depth: int,
    *,
    name: Optional[str] = None,
    nullable_default: bool = True,
    unique: bool = False,
) -> Field:
    """One column, or a nested type (``element``, ``key``, ``value``), from its object."""
    where = ".".join(path)
    _depth_bound(path, depth)
    column = _mapping(raw, where)
    if name is None:
        name = _require_name(column.get("name"), where)
        path = path[:-1] + (name,)
        where = ".".join(path)
    declared = column.get("type")
    if not isinstance(declared, str) or not declared.strip():
        raise FluxError(FLX_3410, f"{where}: a column has no type")
    required = column.get("required")
    nullable = not required if isinstance(required, bool) else nullable_default
    head, _ = _type_name(declared)
    unchecked = ("quality",) if column.get("quality") else ()
    has_children = any(column.get(k) is not None for k in ("fields", "element", "key", "value"))
    if head in _STRUCT_HEADS and column.get("fields") is not None:
        members = [
            _column(f, path + (f"[{i}]",), depth + 1)
            for i, f in enumerate(_list(column.get("fields"), f"{where}.fields"))
        ]
        if not members:
            raise FluxError(FLX_3410, f"{where}.fields lists no column")
        _require_distinct(members, where)
        return Field(name, path, declared, Struct(tuple(members)), nullable, unchecked=unchecked)
    if head in _ARRAY_HEADS and column.get("element") is not None:
        element = _column(column["element"], path + ("[]",), depth + 1, name="[]")
        return Field(name, path, declared, Array(element), nullable, unchecked=unchecked)
    if head == "map" and column.get("value") is not None:
        key = (
            _column(
                column["key"], path + ("{key}",), depth + 1, name="{key}", nullable_default=False
            )
            if column.get("key") is not None
            else Field("{key}", path + ("{key}",), "string", Scalar("string", "string"), False)
        )
        key = Field(
            key.name, key.path, key.declared, key.node, False, key.rules, key.semantic, key.unique
        )
        _require_scalar_key(key)
        value = _column(column["value"], path + ("{value}",), depth + 1, name="{value}")
        return Field(name, path, declared, MapOf(key, value), nullable, unchecked=unchecked)
    if has_children:
        raise FluxError(
            FLX_3410,
            f"{where}: type {declared!r} does not take the fields, element, key or value it declares",
        )
    if "<" in declared or head in _STRUCT_HEADS | _ARRAY_HEADS | _OBJECT_HEADS | {"map"}:
        parsed = _type_string(declared, path, depth, declared, nullable, name)
        return Field(
            parsed.name, parsed.path, parsed.declared, parsed.node, nullable, unchecked=unchecked
        )
    return _scalar_field(declared, path, nullable, name, column, unique=unique)


def _columns(
    raw: Sequence[Any], where: str, prefix: str = "", unique: Sequence[str] = ()
) -> Tuple[Field, ...]:
    fields: List[Field] = []
    for index, entry in enumerate(raw):
        column = _mapping(entry, f"{where}[{index}]")
        name = _require_name(column.get("name"), f"{where}[{index}]")
        fields.append(
            _column(column, (prefix + name,), 1, name=prefix + name, unique=name in unique)
        )
    _require_distinct(fields, where)
    return tuple(fields)


# ---------------------------------------------------------------------------
# Ports
# ---------------------------------------------------------------------------


def _unique_columns(contract: Mapping[str, Any]) -> Dict[str, Tuple[str, ...]]:
    from flux_engine.seam.keys import compile_keys

    try:
        keys = compile_keys(contract)
    except FluxError as error:
        raise FluxError(FLX_3410, error.detail) from None
    if keys is None:
        return {}
    return {
        expose_id: tuple(
            sorted({column for key in entry.keys + entry.instant_keys for column in key})
        )
        for expose_id, entry in keys.exposes.items()
    }


def _output_ports(contract: Mapping[str, Any]) -> List[Port]:
    unique = _unique_columns(contract)
    ports: List[Port] = []
    for index, raw in enumerate(_list(contract.get("exposes"), "exposes")):
        where = f"exposes[{index}]"
        expose = _mapping(raw, where)
        schema = _mapping(expose.get("contract"), f"{where}.contract").get("schema")
        if schema is None:
            schema = expose.get("schema")
        columns = _list(schema, f"{where}.contract.schema")
        if not columns:
            continue
        expose_id = _text(expose.get("exposeId")) or _text(expose.get("id"))
        if expose_id is None:
            raise FluxError(FLX_3410, f"{where} has no exposeId")
        expose_id = _require_name(expose_id, where)
        ports.append(
            Port(
                id=expose_id,
                kind="output",
                columns=_columns(columns, expose_id, unique=unique.get(expose_id, ())),
            )
        )
    return ports


def _event_time(build: Mapping[str, Any]) -> Optional[str]:
    """The event-time column a build's engine parameters name, if any."""
    parameters = (
        build.get("properties", {}).get("parameters")
        if isinstance(build.get("properties"), Mapping)
        else None
    )
    if not isinstance(parameters, Mapping):
        return None
    for engine in parameters.values():
        source = engine.get("source") if isinstance(engine, Mapping) else None
        event = source.get("eventTime") if isinstance(source, Mapping) else None
        column = event.get("column") if isinstance(event, Mapping) else None
        if isinstance(column, str):
            return nfc(column)
    return None


def _input_ports(contract: Mapping[str, Any]) -> List[Port]:
    ports: List[Port] = []
    for index, raw in enumerate(_list(contract.get("builds"), "builds")):
        where = f"builds[{index}]"
        build = _mapping(raw, where)
        properties = _mapping(build.get("properties"), f"{where}.properties")
        stream = _mapping(properties.get("stream"), f"{where}.properties.stream")
        schema = _list(stream.get("schema"), f"{where}.properties.stream.schema")
        if not schema:
            continue
        build_id = _require_name(_text(build.get("id")) or f"builds[{index}]", where)
        port_id = f"{build_id}/stream"
        columns = _columns(schema, port_id)
        key = _mapping(stream.get("key"), f"{where}.properties.stream.key")
        key_columns: Tuple[Field, ...] = ()
        prefix = ""
        key_format = str(key.get("format") or "json")
        if key:
            prefix = _text(key.get("prefix")) or ""
            key_columns = _columns(
                _list(key.get("schema"), f"{where}.properties.stream.key.schema"), port_id, prefix
            )
            _require_distinct(columns + key_columns, port_id)
        headers = any(
            isinstance(entry, Mapping) and entry.get("from") == "headers"
            for entry in _list(stream.get("metadata"), f"{where}.properties.stream.metadata")
        )
        event_time = _event_time(build)
        if event_time is not None and not any(
            c.name == event_time and isinstance(c.node, Scalar) and c.node.kind == "timestamp"
            for c in columns
        ):
            event_time = None
        ports.append(
            Port(
                id=port_id,
                kind="input-stream",
                columns=columns,
                key_columns=key_columns,
                headers=headers,
                event_time=event_time,
                key_prefix=prefix,
                key_format=key_format,
            )
        )
    return ports


def read_contract(text: Union[str, bytes], *, input_streams: bool = True) -> Contract:
    """The ports of the FLUID contract in *text*, every type and rule read and checked.

    Raises ``FLX-3410`` (not a contract it reads), ``FLX-3412`` (a type), ``FLX-3413`` (a
    constraint), ``FLX-3414`` (a bound) or ``FLX-3416`` (a ``$ref``).
    """
    document = _load(text)
    _refuse_references(document, "")
    version = document.get("fluidVersion")
    if not isinstance(version, str) or version not in FLUID_VERSIONS:
        shown = version if isinstance(version, str) and len(version) <= 16 else "missing"
        raise FluxError(
            FLX_3410,
            f"fluidVersion {shown!r} is not one a sample reads ({', '.join(FLUID_VERSIONS)})",
        )
    ports = _output_ports(document)
    if input_streams:
        ports += _input_ports(document)
    return Contract(fluid_version=version, ports=tuple(ports))


def as_of_ms(as_of: date) -> int:
    """Epoch milliseconds of the start of *as_of*, UTC."""
    moment = datetime(as_of.year, as_of.month, as_of.day, tzinfo=timezone.utc)
    return (moment - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(milliseconds=1)
