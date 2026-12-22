# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The ``identifiers`` key ``fluxsim init`` writes (ADR 0030 sections 1 and 4).

``init`` lists every identifier column whose contract declares an ``identifierFormat``, so a new
bundle generates it in its format. No statistic of a profile says how often each pattern occurs, so
the patterns take equal shares, registered as a ``default``. A pattern that cannot hold an equal
share of the rows takes what it has room for, and the others share the rest.

**Which columns are listed** is what a plan lays out as an identifier: a STRING that is no UUID and
is a key of its own, the natural key of a history ``init`` writes, or marked as an identifier. Not a
foreign key or a copied column, whose values are another row's, not a column a rule sets or a
projection copies from its history, and not one column of a several-column key.

**A format never stops ``init``.** A contract that declared one gave a bundle before the engine
read formats, so a column whose format the engine cannot use is left out, and generates as an
identifier without one: a format the reader refuses, one with a pattern past the permutation's
domain, and one whose patterns together hold fewer values than the rows. ``init`` names each such
column and why among what it assumed, and ``--strict`` counts none as a gap of the profile.
"""

from __future__ import annotations

from fractions import Fraction
from typing import (
    Any,
    Dict,
    Iterator,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
    Union,
)

from flux_engine.author.basis import Basis, default
from flux_engine.core.canonical import nfc
from flux_engine.core.errors import ErrorCode, FluxError
from flux_engine.core.permute import PERMUTE_MAX_DOMAIN
from flux_engine.seam.contract import LogicalKind
from flux_engine.seam.history import HISTORY_KEY
from flux_engine.seam.identifiers import (
    FORMAT_KEY,
    IDENTIFIERS_KEY,
    Pattern,
    patterns_of,
)
from flux_engine.seam.keys import ContractKeys, ExposeKeys
from flux_engine.seam.projections import EVENTS_KEY, PERIODS_KEY, SNAPSHOTS_KEY

__all__ = ["identifier_labels", "identifiers_block"]

#: The fewest places a share is worked out to.
_PLACES = 6
#: The declared types of a UUID, whose form is its type's and no format's.
_UUIDS = frozenset({"uuid", "uniqueidentifier", "guid"})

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


def _histories(namespace: Mapping[str, Any]) -> Dict[str, Optional[int]]:
    """Each emit a history is written for, with its entities when the entry gives them."""
    return {
        nfc(str(entry["emit"])): (
            entry["entities"] if isinstance(entry.get("entities"), int) else None
        )
        for entry in namespace.get(HISTORY_KEY) or ()
    }


def _published_rows(profile: Mapping[str, Any], emit: str) -> Optional[int]:
    rows = ((profile.get("tables") or {}).get(emit) or {}).get("rowCount")
    return rows if isinstance(rows, int) and not isinstance(rows, bool) else None


def _is_marked(column: Mapping[str, Any], declared: Mapping[str, Any]) -> bool:
    """Whether the column says it is an identifier though it is no key (``generator/families.py``)."""
    markers = ("identifier", "primary-key", "primary_key")
    said = [column.get("semanticType"), *(column.get("tags") or ())]
    return declared.get("unique") is True or any(str(item).lower() in markers for item in said)


def _even_split(room: Sequence[Fraction]) -> Tuple[List[Fraction], List[int]]:
    """One whole split evenly under each one's *room*, and the indexes that take all of theirs."""
    shares = [Fraction(0)] * len(room)
    open_to, left, full = list(range(len(room))), Fraction(1), []
    while open_to:
        each = left / len(open_to)
        held = [index for index in open_to if room[index] <= each]
        for index in held:
            shares[index] = room[index]
            left -= room[index]
        full += held
        if not held:
            for index in open_to:
                shares[index] = each
            break
        open_to = [index for index in open_to if index not in held]
    return shares, full


def equal_shares(patterns: Sequence[Pattern], rows: Optional[int]) -> Dict[str, str]:
    """Each pattern's share of *rows* the patterns have room for, equal where each one has it.

    With *rows*, a pattern that holds fewer values than an equal share of them takes what it holds.
    The shares are exact decimals that add up to one, with places enough that dealing *rows* by
    them gives no pattern more rows than it has values: a share cut to its room is rounded down
    while another can take what is left.
    """
    capacities = [pattern.capacity for pattern in patterns]
    room = [Fraction(held, rows) if rows else Fraction(1) for held in capacities]
    exact, full = _even_split(room)
    places = max(_PLACES, len(str(rows or 0)) + 1)
    whole = 10**places
    units = [int(share * whole) for share in exact]
    order = sorted(
        range(len(units)),
        key=lambda index: (index in full, units[index] - exact[index] * whole, index),
    )
    for index in order[: whole - sum(units)]:
        units[index] += 1
    return {
        pattern.label: _share_text(unit, places)
        for pattern, unit in zip(patterns, units, strict=True)
    }


def _share_text(units: int, places: int) -> str:
    whole, rest = divmod(units, 10**places)
    return f"{whole}.{rest:0{places}d}".rstrip("0").rstrip(".")


def _elsewhere(expose: Any, keys: Optional[ExposeKeys], history: Set[str]) -> Set[str]:
    """The columns of *expose* whose values come from another row, a rule or a several-column key."""
    found = {
        *history,
        *expose.derives,
        *expose.copies,
        *expose.dependents,
        *expose.aggregated,
        *expose.guarded,
    }
    if keys is not None:
        found |= {name for link in keys.relationships for name in link.from_columns}
        wide = [key for key in (*keys.keys, *keys.instant_keys) if len(key) > 1]
        found |= {name for key in wide for name in key} - keys.one_column_keys
    return found


def _entry_of(
    column: Mapping[str, Any], kind: Any, identifier: bool, rows: Optional[int], code: ErrorCode
) -> Union[Dict[str, Any], str]:
    """The entry of a *column* that declares a format, or why the engine cannot use the format."""
    if kind is not LogicalKind.STRING:
        return "the column is no string"
    if str(column.get("type")).strip().lower() in _UUIDS:
        return "the column is a UUID, whose form its type gives"
    if not identifier:
        return (
            "the column is no identifier: it is no key of its own, and no semanticType, tag or "
            "`unique` says it is one"
        )
    try:
        patterns = patterns_of(column[FORMAT_KEY], where=FORMAT_KEY, code=code)
    except FluxError as error:
        return error.detail
    capacities = [pattern.capacity for pattern in patterns]
    if max(capacities) > PERMUTE_MAX_DOMAIN:
        return "a pattern holds more than 2^256 values"
    if rows and sum(capacities) < rows:
        return (
            f"its patterns hold {sum(capacities)} values and the column may need {rows}; give a "
            "mask more room"
        )
    return {"shares": equal_shares(patterns, rows)}


def _leave_out(expose: Any, title: str, reason: str) -> None:
    """Say in the report that *title*'s format is not generated, and why: a choice, not a gap."""
    sentence = (
        f"The contract declares an {FORMAT_KEY} that is not generated: {reason}. The column's "
        "values are made as they are without a format."
    )
    if (title, sentence) not in expose.assumptions:
        expose.assumptions.append((title, sentence))
    for plan in expose.columns:
        if plan.name == title and sentence not in plan.choices:
            plan.choices.append(sentence)


def identifiers_block(
    contract: Mapping[str, Any],
    keys: Optional[ContractKeys],
    namespace: Mapping[str, Any],
    authored: Sequence[Any],
    profile: Mapping[str, Any],
    *,
    code: ErrorCode,
) -> Dict[str, Any]:
    """The ``identifiers`` key of the *authored* exposes, or ``{}`` when no column is to be listed.

    A column whose format is not generated is named with the reason among its expose's assumptions.
    An emit a history's projection makes has no ``rows`` of its own. Its columns are given room
    for twice the rows *profile* publishes, since the rows it derives are not that count.
    """
    columns = _columns_of(contract)
    copied = _copied_from(namespace)
    histories = _histories(namespace)
    found: Dict[str, Any] = {}
    for expose in authored:
        name = nfc(str(expose.expose_id))
        block = namespace["emits"][expose.expose_id]
        if block.get("fidelity") is None:
            continue
        held = keys.expose(name) if keys is not None else None
        natural = {e.column for e in held.entities if e.kind == "natural"} if held else set()
        natural = natural if name in histories else set()
        alone = natural | (held.one_column_keys if held is not None else frozenset())
        history = {nfc(str(c.get("name"))) for c in columns.get(copied.get(name, ""), ())}
        elsewhere = _elsewhere(expose, held, history)
        rows = block.get("rows", 2 * (_published_rows(profile, name) or 0) or None)
        listed: Dict[str, Any] = {}
        for column in columns.get(name, ()):
            title = nfc(str(column.get("name")))
            if column.get(FORMAT_KEY) is None or title in elsewhere:
                continue
            declared = (block["fidelity"].get("columns") or {}).get(title) or {}
            entry = _entry_of(
                column,
                expose.kinds.get(title),
                title in alone or _is_marked(column, declared),
                histories[name] if title in natural else rows,
                code,
            )
            if isinstance(entry, str):
                _leave_out(expose, title, entry)
            else:
                listed[title] = entry
        if listed:
            found[name] = listed
    return {IDENTIFIERS_KEY: found} if found else {}


def identifier_labels(namespace: Mapping[str, Any]) -> Iterator[Tuple[Tuple[str, ...], Basis]]:
    """The source of each written share, at its place below the namespace: a default."""
    for emit, listed in (namespace.get(IDENTIFIERS_KEY) or {}).items():
        for column in listed:
            yield (IDENTIFIERS_KEY, emit, column, "shares"), default(_REASON)
