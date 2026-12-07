# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The ``confidentiality`` block of profile format 1-7-0 (``docs/spec/PROFILE-SPEC.md`` section 5c).

A profile may state how confidential its source is and what its owner did to the numbers before
releasing them. The block is the owner's statement: this reader checks that the document is
consistent with it, and cannot check that a transform was applied. Every rule the specification
gives the reader is checked here and refused with ``FLX-5036``, naming where in the document the
problem is. A refusal never quotes a value of the document, and a name that the profile does not
hold (a table or a column the block invents) is not spelled at all.

:func:`read_confidentiality` is called with the document's raw mapping once the tables are read, so
every pointer and every table and column it names is resolved against a document whose shape is
already checked.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
from types import MappingProxyType
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Sequence, Set, Tuple

from flux_stats.definitions import (
    LEVEL_HISTOGRAM,
    MARGINAL_HISTOGRAM,
    QUANTILE,
    QUANTILE_BINNED,
    SUPPORT,
)
from flux_stats.spelling import normal_text, object_with_keys, read_decimal, refuse

__all__ = [
    "Coarsening",
    "Confidentiality",
    "KIND_DOMAIN",
    "MOST_LIMIT",
    "SensitiveStatistic",
    "TableConfidentiality",
    "Transform",
    "read_confidentiality",
]

#: The classifications of a source, in rising order.
_CLASSIFICATIONS = ("public", "internal", "confidential", "restricted")
_RANK = {name: rank for rank, name in enumerate(_CLASSIFICATIONS)}

#: A value of FLUID's ``sensitivityLevel``.
_SENSITIVITIES = frozenset(
    (
        "none",
        "internal",
        "confidential",
        "restricted",
        "pii",
        "phi",
        "cleartext",
        "treated",
        "anonymized",
        "pseudonymized",
        "tokenized",
        "encrypted",
    )
)

#: The sensitivities that make a column sensitive in this block's sense (``pii``, ``phi`` and
#: ``pseudonymized`` are not: their floor is the grade's).
_HIGH = frozenset(("confidential", "restricted"))

_TIERS = frozenset((("full",), ("coarse",), ("distorted",), ("coarse", "distorted")))

#: The domain each transform kind applies to (a request names the same kinds).
KIND_DOMAIN: Mapping[str, str] = MappingProxyType(
    {"scale": "number", "shift": "timestamp", "permute": "category"}
)

_DISTORTIONS = frozenset(("under2", "2to5", "5andOver"))
_FAMILY = re.compile(r"[A-Za-z][A-Za-z0-9._-]{0,63}")
_POINTER = re.compile(r"(?:[^~]|~[01])*")
_INDEX = re.compile(r"0|[1-9][0-9]*")
_INDEX_DIGITS = 18

#: A statistic or metric that is not binned: it gives a finer curve, or the true count of levels,
#: than a coarse release's limits allow.
_UNBINNED = frozenset((QUANTILE.identifier, "quantiles/1", "distinctCount/1"))

#: The statistics that hold at most ``maxBins`` bins.
_BINNED = frozenset((MARGINAL_HISTOGRAM.identifier, QUANTILE_BINNED.identifier))

#: The most a ``maxBins`` or ``maxLevels`` may be, the least being 1.
MOST_LIMIT = 1000
_HERE = "profile.confidentiality"


@dataclass(frozen=True)
class Transform:
    """A column the owner transformed before the release; what was done, never how much.

    ``shared_factor`` is for a ``scale`` entry: ``True`` says the family's factor is one shared by
    the whole family, ``False`` that it may be drawn for each contributor.
    """

    table: str
    column: str
    kind: str
    family: str
    shared_factor: bool = False


@dataclass(frozen=True)
class Coarsening:
    """The limits a coarse release kept, with the share step exact."""

    max_bins: int
    max_levels: int
    share_step: Decimal


@dataclass(frozen=True)
class SensitiveStatistic:
    """A statistic or column metric that involves a sensitive column.

    ``at`` is its RFC 6901 pointer, ``columns`` the ``(table, column)`` pairs it involves.
    """

    at: str
    columns: Tuple[Tuple[str, str], ...]
    distortion: Optional[str] = None
    perturbed: bool = False


@dataclass(frozen=True)
class TableConfidentiality:
    """A table's own classification, if it states one, and the sensitivity of its columns."""

    classification: Optional[str] = None
    columns: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))


@dataclass(frozen=True)
class Confidentiality:
    """The block, read and checked."""

    classification: str
    tier: Tuple[str, ...]
    tables: Mapping[str, TableConfidentiality] = field(default_factory=lambda: MappingProxyType({}))
    transforms: Tuple[Transform, ...] = ()
    coarsening: Optional[Coarsening] = None
    sensitive_statistics: Tuple[SensitiveStatistic, ...] = ()

    def table_classification(self, table: str) -> str:
        """The table's own classification, or the block's when it states none."""
        entry = self.tables.get(table)
        if entry is not None and entry.classification is not None:
            return entry.classification
        return self.classification

    def sensitivity(self, table: str, column: str) -> Optional[str]:
        """The sensitivity the block gives a column, or ``None``."""
        entry = self.tables.get(table)
        return None if entry is None else entry.columns.get(column)

    def is_sensitive(self, table: str, column: str) -> bool:
        """Whether the column is ``confidential`` or ``restricted``, or its table is."""
        return self.sensitivity(table, column) in _HIGH or self.table_classification(table) in _HIGH

    def transform_of(self, table: str, column: str) -> Optional[Transform]:
        """The transform of a column, or ``None``."""
        return next((t for t in self.transforms if t.table == table and t.column == column), None)

    def shares_factor(self, family: str) -> bool:
        """Whether every entry of *family* says its scale factor is one shared by the family.

        ``False`` for a family that no entry names, and for one with an entry that says nothing of
        it, so a family counts as shared only when the profile states so throughout.
        """
        entries = [t for t in self.transforms if t.family == family]
        return bool(entries) and all(t.kind == "scale" and t.shared_factor for t in entries)

    def perturbed_at(self) -> FrozenSet[str]:
        """The pointers of the perturbed entries."""
        return frozenset(item.at for item in self.sensitive_statistics if item.perturbed)


# ---------------------------------------------------------------------------
# Shapes
# ---------------------------------------------------------------------------


def _exact(
    value: Any, where: str, required: Sequence[str] = (), optional: Sequence[str] = ()
) -> Mapping[str, Any]:
    """An object with exactly these keys; a refusal never spells a key the document invented."""
    return object_with_keys(value, where, required, optional, refuse, spell=False)


def _text(value: Any, where: str) -> str:
    if not isinstance(value, str):
        raise refuse(where, f"expected a string, got {type(value).__name__}")
    return value


def _choice(value: Any, where: str, allowed: Sequence[str]) -> str:
    text = _text(value, where)
    if text not in allowed:
        raise refuse(where, "is not one of the values the format allows")
    return text


def _items(value: Any, where: str) -> List[Any]:
    """A list that holds at least one entry."""
    if not isinstance(value, list):
        raise refuse(where, f"expected a list, got {type(value).__name__}")
    if not value:
        raise refuse(where, "holds at least one entry")
    return value


def _limit(value: Any, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MOST_LIMIT:
        raise refuse(where, f"is an integer from 1 to {MOST_LIMIT}")
    return value


def _escape(name: str) -> str:
    return name.replace("~", "~0").replace("/", "~1")


def _columns_of(document: Mapping[str, Any], table: str) -> Mapping[str, Any]:
    columns: Mapping[str, Any] = document["tables"][table]["columns"]
    return columns


def _knows(document: Mapping[str, Any], table: str, column: str) -> bool:
    return table in document["tables"] and column in _columns_of(document, table)


# ---------------------------------------------------------------------------
# Reading the parts
# ---------------------------------------------------------------------------


def _read_tier(value: Any, where: str) -> Tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise refuse(where, "expected a list of strings")
    if tuple(value) not in _TIERS:
        raise refuse(where, "is full, coarse, distorted, or coarse with distorted")
    return tuple(value)


def _read_table_entry(
    value: Any, where: str, columns: Mapping[str, Any], ceiling: str
) -> TableConfidentiality:
    raw = _exact(value, where, optional=("classification", "columns"))
    classification: Optional[str] = None
    if "classification" in raw:
        classification = _choice(raw["classification"], f"{where}.classification", _CLASSIFICATIONS)
        if _RANK[classification] > _RANK[ceiling]:
            raise refuse(f"{where}.classification", "is above the block's classification")
    sensitivities: Dict[str, str] = {}
    declared = raw.get("columns", {})
    if "columns" in raw and (not isinstance(declared, Mapping) or not declared):
        raise refuse(f"{where}.columns", "is an object that holds at least one entry")
    for name in sorted(declared):
        if name not in columns:
            raise refuse(f"{where}.columns", "a key names no column of the table")
        at = f"{where}.columns.{name}"
        sensitivities[name] = _choice(declared[name], at, sorted(_SENSITIVITIES))
    return TableConfidentiality(classification, MappingProxyType(sensitivities))


def _read_tables(
    value: Any, document: Mapping[str, Any], ceiling: str
) -> Mapping[str, TableConfidentiality]:
    where = f"{_HERE}.tables"
    if not isinstance(value, Mapping):
        raise refuse(where, f"expected an object, got {type(value).__name__}")
    entries: Dict[str, TableConfidentiality] = {}
    for name in sorted(value):
        if name not in document["tables"]:
            raise refuse(where, "a key names no table of the profile")
        normal_text(name, where)
        entries[name] = _read_table_entry(
            value[name], f"{where}.{name}", _columns_of(document, name), ceiling
        )
    return MappingProxyType(entries)


def _read_transform(value: Any, where: str) -> Transform:
    raw = _exact(
        value, where, required=("table", "column", "kind", "family"), optional=("sharedFactor",)
    )
    kind = _choice(raw["kind"], f"{where}.kind", sorted(KIND_DOMAIN))
    if "sharedFactor" in raw:
        if kind != "scale":
            raise refuse(f"{where}.sharedFactor", "is for a scale entry only")
        if not isinstance(raw["sharedFactor"], bool):
            raise refuse(f"{where}.sharedFactor", "is true or false")
    family = _text(raw["family"], f"{where}.family")
    if _FAMILY.fullmatch(family) is None:
        raise refuse(f"{where}.family", "is an id of 1 to 64 ASCII letters, digits, . _ or -")
    return Transform(
        table=normal_text(raw["table"], f"{where}.table"),
        column=normal_text(raw["column"], f"{where}.column"),
        kind=kind,
        family=family,
        shared_factor=raw.get("sharedFactor") is True,
    )


def _read_coarsening(value: Any) -> Coarsening:
    where = f"{_HERE}.coarsening"
    raw = _exact(value, where, required=("maxBins", "maxLevels", "shareStep"))
    step = read_decimal(raw["shareStep"], f"{where}.shareStep")
    if not 0 < step <= Fraction(1):
        raise refuse(f"{where}.shareStep", "is above 0 and at most 1")
    return Coarsening(
        max_bins=_limit(raw["maxBins"], f"{where}.maxBins"),
        max_levels=_limit(raw["maxLevels"], f"{where}.maxLevels"),
        share_step=Decimal(raw["shareStep"]),
    )


def _read_pair(value: Any, where: str) -> Tuple[str, str]:
    raw = _exact(value, where, required=("table", "column"))
    return normal_text(raw["table"], f"{where}.table"), normal_text(
        raw["column"], f"{where}.column"
    )


def _read_statistic(value: Any, where: str) -> SensitiveStatistic:
    raw = _exact(value, where, required=("at", "columns"), optional=("distortion", "perturbed"))
    if "perturbed" in raw and raw["perturbed"] is not True:
        raise refuse(f"{where}.perturbed", "is true, or absent")
    distortion = None
    if "distortion" in raw:
        distortion = _choice(raw["distortion"], f"{where}.distortion", sorted(_DISTORTIONS))
    pairs = tuple(
        _read_pair(item, f"{where}.columns[{index}]")
        for index, item in enumerate(_items(raw["columns"], f"{where}.columns"))
    )
    return SensitiveStatistic(
        at=_text(raw["at"], f"{where}.at"),
        columns=pairs,
        distortion=distortion,
        perturbed="perturbed" in raw,
    )


# ---------------------------------------------------------------------------
# The rules of the tier, the transforms and the coarse limits
# ---------------------------------------------------------------------------


def _check_tier(block: Confidentiality) -> None:
    named = block.tier
    if block.transforms and "distorted" not in named:
        raise refuse(f"{_HERE}.transforms", "is refused unless the tier names distorted")
    perturbed = [i for i, item in enumerate(block.sensitive_statistics) if item.perturbed]
    if perturbed and "distorted" not in named:
        raise refuse(
            f"{_HERE}.sensitiveStatistics[{perturbed[0]}].perturbed",
            "a perturbed entry needs a tier that names distorted",
        )
    if "distorted" in named and not block.transforms and not perturbed:
        raise refuse(f"{_HERE}.tier", "distorted needs a transform or a perturbed entry")
    if ("coarse" in named) != (block.coarsening is not None):
        raise refuse(f"{_HERE}.coarsening", "is required when the tier names coarse, else refused")


def _check_transform(
    block: Confidentiality, document: Mapping[str, Any], index: int, seen: Set[Tuple[str, str]]
) -> None:
    item = block.transforms[index]
    where = f"{_HERE}.transforms[{index}]"
    if not _knows(document, item.table, item.column):
        raise refuse(where, "names a table or column the profile does not hold")
    domain = _columns_of(document, item.table)[item.column].get("domain")
    if domain != KIND_DOMAIN[item.kind]:
        raise refuse(f"{where}.kind", "does not fit the domain of the column")
    if (item.table, item.column) in seen:
        raise refuse(where, "names a column that an earlier entry names")
    seen.add((item.table, item.column))
    if not block.is_sensitive(item.table, item.column):
        raise refuse(where, "a transformed column, and every column of a family, is sensitive")


def _check_transforms(block: Confidentiality, document: Mapping[str, Any]) -> None:
    seen: Set[Tuple[str, str]] = set()
    kinds: Dict[str, str] = {}
    for index, item in enumerate(block.transforms):
        _check_transform(block, document, index, seen)
        if kinds.setdefault(item.family, item.kind) != item.kind:
            raise refuse(f"{_HERE}.transforms[{index}].family", "a family holds one kind")
    keys = [(item.table, item.column) for item in block.transforms]
    if keys != sorted(keys):
        raise refuse(f"{_HERE}.transforms", "is sorted by table and then column")


def _check_levels(levels: Any, limit: int, where: str) -> None:
    if not isinstance(levels, list) or not all(isinstance(level, str) for level in levels):
        return
    if levels != sorted(set(levels)):
        raise refuse(where, "levels are distinct and sorted")
    if len(levels) > limit + 1 or (len(levels) > limit and "other" not in levels):
        raise refuse(where, "lists more levels than the coarsening allows")


def _check_own_limits(coarsening: Coarsening, stat: Any, where: str) -> None:
    """A statistic of a sensitive column: binned, and within the limits on bins and levels."""
    definition = stat.get("definition")
    if definition in _UNBINNED:
        raise refuse(where, "a coarse profile holds no unbinned statistic of a sensitive column")
    if definition in _BINNED and len(stat.get("bins", ())) - 1 > coarsening.max_bins:
        raise refuse(where, "holds more bins than the coarsening allows")
    if definition == LEVEL_HISTOGRAM.identifier:
        _check_levels(stat.get("levels"), coarsening.max_levels, where)
    if definition == SUPPORT.identifier:
        for group in stat.get("groups", ()):
            _check_levels(group.get("support", []), coarsening.max_levels, where)


def _check_grouping(
    block: Confidentiality, coarsening: Coarsening, table: str, stat: Any, where: str
) -> None:
    """A statistic grouped by the bins of a sensitive column holds at most ``maxBins`` of them."""
    grouping = stat.get("groupByBins")
    if grouping and block.is_sensitive(table, grouping["column"]):
        if len(grouping["bins"]) - 1 > coarsening.max_bins:
            raise refuse(f"{where}.groupByBins", "holds more bins than the coarsening allows")


def _check_column_limits(
    block: Confidentiality, coarsening: Coarsening, table: str, column: str, body: Any
) -> None:
    here = f"profile.tables.{table}.columns.{column}"
    sensitive = block.is_sensitive(table, column)
    for index, stat in enumerate(body.get("statistics", ())):
        where = f"{here}.statistics[{index}]"
        if sensitive:
            _check_own_limits(coarsening, stat, where)
        _check_grouping(block, coarsening, table, stat, where)
    if not sensitive:
        return
    for key, metric in body.get("metrics", {}).items():
        if metric.get("definition") in _UNBINNED:
            raise refuse(
                f"{here}.metrics.{key}",
                "a coarse profile holds no unbinned metric of a sensitive column",
            )


def _check_table_groups(block: Confidentiality, table: str, body: Any) -> None:
    for kind in ("columnPairs", "cliques"):
        for index, item in enumerate(body.get(kind, ())):
            members = item.get("columns") if isinstance(item, Mapping) else None
            if not isinstance(members, list) or len(members) < 2:
                continue
            if all(block.is_sensitive(table, name) for name in members):
                raise refuse(
                    f"profile.tables.{table}.{kind}[{index}].columns",
                    "a statistic involves two sensitive columns",
                )


def _check_coarse(block: Confidentiality, document: Mapping[str, Any]) -> None:
    coarsening = block.coarsening
    if coarsening is None or "coarse" not in block.tier:
        return
    for table in sorted(document["tables"]):
        body = document["tables"][table]
        for column in sorted(body["columns"]):
            _check_column_limits(block, coarsening, table, column, body["columns"][column])
        _check_table_groups(block, table, body)
    for index, item in enumerate(block.sensitive_statistics):
        if len(item.columns) > 1:
            raise refuse(
                f"{_HERE}.sensitiveStatistics[{index}].columns",
                "a coarse profile's statistic involves one sensitive column",
            )


# ---------------------------------------------------------------------------
# The sensitive statistics
# ---------------------------------------------------------------------------

_MISSING = object()


def _resolve(document: Any, pointer: str) -> Any:
    """The value an RFC 6901 pointer reaches, or ``_MISSING``."""
    if not pointer.startswith("/") or _POINTER.fullmatch(pointer) is None:
        return _MISSING
    current = document
    for raw in pointer[1:].split("/"):
        token = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(current, Mapping):
            if token not in current:
                return _MISSING
            current = current[token]
        elif isinstance(current, list):
            # No list holds a number of items that takes more digits than this, and a longer
            # run is refused before it reaches int, which would raise past its own limit.
            if (
                _INDEX.fullmatch(token) is None
                or len(token) > _INDEX_DIGITS
                or int(token) >= len(current)
            ):
                return _MISSING
            current = current[int(token)]
        else:
            return _MISSING
    return current


def _into_scaled(at: str, scaled: Set[Tuple[str, str]]) -> bool:
    names = [token.replace("~1", "/").replace("~0", "~") for token in at[1:].split("/")]
    return (
        len(names) >= 6
        and names[0] == "tables"
        and names[2] == "columns"
        and names[4] in ("statistics", "metrics")
        and (names[1], names[3]) in scaled
    )


def _check_distortion(item: SensitiveStatistic, where: str, scaled: Set[Tuple[str, str]]) -> None:
    banded = item.distortion is not None
    if item.perturbed and banded:
        raise refuse(f"{where}.distortion", "a perturbed entry holds no distortion")
    if _into_scaled(item.at, scaled):
        if not banded and not item.perturbed:
            raise refuse(where, "an entry into a scaled column holds a distortion")
    elif banded:
        raise refuse(f"{where}.distortion", "only an entry into a scaled column holds one")


def _check_entry(
    block: Confidentiality,
    document: Mapping[str, Any],
    index: int,
    scaled: Set[Tuple[str, str]],
) -> None:
    item = block.sensitive_statistics[index]
    where = f"{_HERE}.sensitiveStatistics[{index}]"
    target = _resolve(document, item.at)
    if target is _MISSING:
        raise refuse(f"{where}.at", "a pointer that reaches nothing")
    if not isinstance(target, Mapping) or "definition" not in target:
        raise refuse(f"{where}.at", "a pointer that reaches no statistic or metric")
    pairs = list(item.columns)
    if pairs != sorted(pairs):
        raise refuse(f"{where}.columns", "is sorted by table and then column")
    if len(set(pairs)) != len(pairs):
        raise refuse(f"{where}.columns", "lists a column once")
    for table, column in pairs:
        if not _knows(document, table, column) or not block.is_sensitive(table, column):
            raise refuse(f"{where}.columns", "lists a column that is not sensitive")
    _check_distortion(item, where, scaled)


def _check_entries(block: Confidentiality, document: Mapping[str, Any]) -> None:
    ats = [item.at for item in block.sensitive_statistics]
    if ats != sorted(ats):
        raise refuse(f"{_HERE}.sensitiveStatistics", "is sorted by at")
    if len(set(ats)) != len(ats):
        raise refuse(f"{_HERE}.sensitiveStatistics", "lists a pointer once")
    scaled = {(t.table, t.column) for t in block.transforms if t.kind == "scale"}
    for index in range(len(block.sensitive_statistics)):
        _check_entry(block, document, index, scaled)


def _own_pointers(table: str, column: str, body: Mapping[str, Any]) -> List[str]:
    own = f"/tables/{_escape(table)}/columns/{_escape(column)}"
    found = [f"{own}/statistics/{i}" for i in range(len(body.get("statistics", ())))]
    return found + [f"{own}/metrics/{_escape(key)}" for key in body.get("metrics", {})]


def _check_covered(block: Confidentiality, document: Mapping[str, Any]) -> None:
    covered: Dict[str, Set[Tuple[str, str]]] = {}
    for item in block.sensitive_statistics:
        covered.setdefault(item.at, set()).update(item.columns)
    for table in sorted(document["tables"]):
        for column, body in sorted(_columns_of(document, table).items()):
            if not block.is_sensitive(table, column):
                continue
            for at in _own_pointers(table, column, body):
                if (table, column) not in covered.get(at, set()):
                    raise refuse(
                        f"profile.tables.{table}.columns.{column}",
                        "a statistic or metric of a sensitive column has no entry in sensitiveStatistics",
                    )


# ---------------------------------------------------------------------------
# The block
# ---------------------------------------------------------------------------


def read_confidentiality(document: Mapping[str, Any]) -> Confidentiality:
    """Read the document's ``confidentiality`` block whole, or refuse it (``FLX-5036``).

    *document* is the raw profile mapping, whose ``tables`` the caller has already read: every
    pointer and every name in the block is resolved against it.
    """
    raw = _exact(
        document["confidentiality"],
        _HERE,
        required=("classification", "tier"),
        optional=("tables", "transforms", "coarsening", "sensitiveStatistics"),
    )
    classification = _choice(raw["classification"], f"{_HERE}.classification", _CLASSIFICATIONS)
    block = Confidentiality(
        classification=classification,
        tier=_read_tier(raw["tier"], f"{_HERE}.tier"),
        tables=_read_tables(raw.get("tables", {}), document, classification),
        transforms=(
            tuple(
                _read_transform(item, f"{_HERE}.transforms[{index}]")
                for index, item in enumerate(_items(raw["transforms"], f"{_HERE}.transforms"))
            )
            if "transforms" in raw
            else ()
        ),
        coarsening=_read_coarsening(raw["coarsening"]) if "coarsening" in raw else None,
        sensitive_statistics=(
            tuple(
                _read_statistic(item, f"{_HERE}.sensitiveStatistics[{index}]")
                for index, item in enumerate(
                    _items(raw["sensitiveStatistics"], f"{_HERE}.sensitiveStatistics")
                )
            )
            if "sensitiveStatistics" in raw
            else ()
        ),
    )
    _check_tier(block)
    _check_transforms(block, document)
    _check_coarse(block, document)
    _check_entries(block, document)
    _check_covered(block, document)
    return block
