# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The ``identifiers`` key ``fluxsim init`` writes (ADR 0030 sections 1 and 4).

``init`` lists every identifier column whose contract declares an ``identifierFormat``, so a new
bundle generates it in its format. No statistic of a profile says how often each pattern occurs, so
the patterns take equal shares, registered as a ``default``. A pattern that cannot hold an equal
share of the rows takes what it has room for, and the others share the rest. A column whose
patterns together hold fewer values than its rows is left out and generates as an identifier
without a format, since a plan would refuse it.

Which columns are listed is what the generator lays out as an identifier: not a foreign key or a
copied column, whose values are another row's, not a column a rule sets or a projection copies
from its history, and not one column of a several-column key.
"""

from __future__ import annotations

from typing import (
    Any,
    Dict,
    FrozenSet,
    Iterator,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
)

from flux_engine.author.basis import Basis, default
from flux_engine.core.canonical import nfc
from flux_engine.core.errors import ErrorCode
from flux_engine.seam.identifiers import (
    FORMAT_KEY,
    IDENTIFIERS_KEY,
    Pattern,
    patterns_of,
)
from flux_engine.seam.keys import ContractKeys, ExposeKeys
from flux_engine.seam.projections import EVENTS_KEY, PERIODS_KEY, SNAPSHOTS_KEY

__all__ = ["identifier_labels", "identifiers_block"]

#: The places of a written share.
_PLACES = 6
_WHOLE = 10**_PLACES

_REASON = (
    "The profile publishes no count of the column's identifier patterns, so each takes an equal "
    "share of the rows, or what its mask has room for when that is less."
)


def _columns_of(contract: Mapping[str, Any]) -> Dict[str, List[Mapping[str, Any]]]:
    """Each expose of *contract*, in NFC, with its declared columns."""
    found: Dict[str, List[Mapping[str, Any]]] = {}
    for expose in contract.get("exposes") or ():
        schema = (expose.get("contract") or {}).get("schema") or ()
        found[nfc(str(expose.get("exposeId")))] = [c for c in schema if isinstance(c, Mapping)]
    return found


def _copied_from(namespace: Mapping[str, Any]) -> Dict[str, str]:
    """Each emit a history's projection makes, with the history's emit."""
    return {
        nfc(str(entry["emit"])): nfc(str(entry["of"]))
        for key in (SNAPSHOTS_KEY, EVENTS_KEY, PERIODS_KEY)
        for entry in namespace.get(key) or ()
    }


def _keyed(keys: Optional[ExposeKeys]) -> Tuple[FrozenSet[str], FrozenSet[str]]:
    """The columns that are a key or a natural entity alone, and those a relationship or a wider key sets."""
    if keys is None:
        return frozenset(), frozenset()
    natural = {entity.column for entity in keys.entities if entity.kind == "natural"}
    alone = keys.one_column_keys | natural
    foreign = {name for link in keys.relationships for name in link.from_columns}
    shared = {name for key in (*keys.keys, *keys.instant_keys) if len(key) > 1 for name in key}
    return frozenset(alone - foreign), frozenset(foreign | (shared - alone))


def _is_marked(column: Mapping[str, Any], declared: Mapping[str, Any]) -> bool:
    """Whether the column says it is an identifier though it is no key (``generator/families.py``)."""
    markers = ("identifier", "primary-key", "primary_key")
    said = [column.get("semanticType"), *(column.get("tags") or ())]
    return declared.get("unique") is True or any(str(item).lower() in markers for item in said)


def _rows_of(namespace: Mapping[str, Any], emit: str, natural: bool) -> Optional[int]:
    """The rows a column of *emit* is laid out over, or ``None`` when they follow from a history."""
    if natural:
        for entry in namespace.get("history") or ():
            if nfc(str(entry["emit"])) == emit and isinstance(entry.get("entities"), int):
                return int(entry["entities"])
    rows = namespace["emits"][emit].get("rows")
    return rows if isinstance(rows, int) else None


def equal_shares(patterns: Sequence[Pattern], rows: Optional[int]) -> Optional[Dict[str, str]]:
    """Each pattern's share, equal where every pattern has the room; ``None`` when they hold too few.

    The shares are whole millionths that add up to one, the earlier patterns taking what is left
    over. A pattern's share of *rows* is at most its values, whichever way it is rounded.
    """
    room = [
        _WHOLE if not rows else min(_WHOLE, pattern.capacity * _WHOLE // rows)
        for pattern in patterns
    ]
    if sum(room) < _WHOLE:
        return None
    units = [0] * len(patterns)
    left = _WHOLE
    while left:
        open_to = [index for index, held in enumerate(units) if held < room[index]]
        each, over = divmod(left, len(open_to))
        for place, index in enumerate(open_to):
            taken = min(each + (place < over), room[index] - units[index])
            units[index] += taken
            left -= taken
    return {pattern.label: _share_text(unit) for pattern, unit in zip(patterns, units, strict=True)}


def _share_text(units: int) -> str:
    whole, places = divmod(units, _WHOLE)
    return f"{whole}.{places:0{_PLACES}d}".rstrip("0").rstrip(".")


def _set_by_rules(expose: Any) -> Set[str]:
    """The columns of an authored *expose* that a contract rule sets."""
    return {
        *expose.derives,
        *expose.copies,
        *expose.dependents,
        *expose.aggregated,
        *expose.guarded,
    }


def _shares_of(
    column: Mapping[str, Any], rows: Optional[int], where: str, code: ErrorCode
) -> Optional[Dict[str, Any]]:
    """The entry of a *column* that declares a format, or ``None`` when its patterns hold too few."""
    shares = equal_shares(patterns_of(column[FORMAT_KEY], where=where, code=code), rows)
    return None if shares is None else {"shares": shares}


def identifiers_block(
    contract: Mapping[str, Any],
    keys: Optional[ContractKeys],
    namespace: Mapping[str, Any],
    authored: Sequence[Any],
    *,
    code: ErrorCode,
) -> Dict[str, Any]:
    """The ``identifiers`` key of the *authored* exposes, or ``{}`` when no column is to be listed.

    A format that cannot be read is refused with *code*, as a plan of the bundle would refuse it.
    """
    columns = _columns_of(contract)
    copied = _copied_from(namespace)
    found: Dict[str, Any] = {}
    for expose in authored:
        name = nfc(str(expose.expose_id))
        fidelity = namespace["emits"][expose.expose_id].get("fidelity")
        if fidelity is None:
            continue
        held = keys.expose(name) if keys is not None else None
        alone, elsewhere = _keyed(held)
        natural = {e.column for e in held.entities if e.kind == "natural"} if held else set()
        history = {nfc(str(c.get("name"))) for c in columns.get(copied.get(name, ""), ())}
        skipped = elsewhere | history | _set_by_rules(expose)
        listed = {}
        for column in columns.get(name, ()):
            title = nfc(str(column.get("name")))
            declared = (fidelity.get("columns") or {}).get(title) or {}
            if column.get(FORMAT_KEY) is None or title in skipped or "identifierLength" in declared:
                continue
            if title in alone or _is_marked(column, declared):
                rows = _rows_of(namespace, expose.expose_id, title in natural)
                listed[title] = _shares_of(column, rows, f"{name}.{title}.{FORMAT_KEY}", code)
        kept = {title: entry for title, entry in listed.items() if entry is not None}
        if kept:
            found[name] = kept
    return {IDENTIFIERS_KEY: found} if found else {}


def identifier_labels(namespace: Mapping[str, Any]) -> Iterator[Tuple[Tuple[str, ...], Basis]]:
    """The source of each written share, at its place below the namespace: a default."""
    for emit, listed in (namespace.get(IDENTIFIERS_KEY) or {}).items():
        for column in listed:
            yield (IDENTIFIERS_KEY, emit, column, "shares"), default(_REASON)
