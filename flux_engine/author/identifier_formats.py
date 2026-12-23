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
projection copies from its history, not one column of a several-column key, and not a history's
marked column that is no key, whose value every version of an entity repeats.

**A format never stops ``init``.** A contract that declared one gave a bundle before the engine
read formats, so a column whose format the engine cannot use is left out, and generates as an
identifier without one: a format the reader refuses, one with a pattern past the permutation's
domain, and one whose patterns together hold fewer values than the rows. ``init`` names each
column it does not list, and why, among what it assumed, and ``--strict`` counts none as a gap of
the profile. A foreign key or a copied column that declares the format of the column it reads needs
no such line: it holds that format when the column it reads is listed.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import (
    AbstractSet,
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


def _elsewhere(
    expose: Any,
    keys: Optional[ExposeKeys],
    history: str,
    formats: Mapping[str, Mapping[str, Any]],
) -> Dict[str, Any]:
    """The columns of *expose* whose values come from another row, a rule or a several-column key.

    Each is given with the format of the column it reads, or ``None`` when it reads no one column:
    a foreign key reads its parent's, and a projected emit's column its *history*'s of that name.
    """
    ruled = {
        *expose.derives,
        *expose.copies,
        *expose.dependents,
        *expose.aggregated,
        *expose.guarded,
    }
    found: Dict[str, Any] = dict.fromkeys(ruled)
    if keys is not None:
        wide = [key for key in (*keys.keys, *keys.instant_keys) if len(key) > 1]
        found.update(dict.fromkeys({n for key in wide for n in key} - keys.one_column_keys))
        for link in keys.relationships:
            parent = formats.get(link.target, {})
            for name, read in zip(link.from_columns, link.to_columns, strict=True):
                found[name] = parent.get(read)
    return {**found, **formats.get(history, {})}


def _entry_of(
    column: Mapping[str, Any],
    kind: Any,
    no_key: Optional[str],
    rows: Optional[int],
    code: ErrorCode,
) -> Union[Dict[str, Any], str]:
    """The entry of a *column* that declares a format, or why the engine cannot use the format.

    *no_key* says why the column's own values are no identifier's, when they are not.
    """
    if kind is not LogicalKind.STRING:
        return "the column is no string"
    if str(column.get("type")).strip().lower() in _UUIDS:
        return "the column is a UUID, whose form its type gives"
    if no_key is not None:
        return no_key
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


_NO_IDENTIFIER = (
    "the column is no identifier: it is no key of its own, and no semanticType, tag or `unique` "
    "says it is one"
)
_REPEATED = (
    "every version of an entity repeats the column's value, and in a history a format is for the "
    "natural key and for a key of the versions"
)
_CONTINUED = (
    "--clone goes on with this table past the rows of this run, and a format's values are dealt "
    "over those rows, so a later row would have none"
)
_ELSEWHERE = "the column takes its values from another row, a rule or a several-column key"


def _leave_out(expose: Any, title: str, reason: str) -> None:
    """Say in the report that *title*'s format is not generated, and why: a choice, not a gap."""
    sentence = (
        f"The contract declares an {FORMAT_KEY} that is not generated: {reason}. The column's "
        "values are made as they are when it declares none."
    )
    if (title, sentence) not in expose.assumptions:
        expose.assumptions.append((title, sentence))
    for plan in expose.columns:
        if plan.name == title and sentence not in plan.choices:
            plan.choices.append(sentence)


@dataclass(frozen=True)
class _Table:
    """One authored expose as its formats are read: its rows, its keys and what sets its columns."""

    expose: Any
    fidelity: Mapping[str, Any]
    rows: Optional[int]
    #: The entities of the emit's history, when it has one that says them.
    entities: Optional[int]
    versioned: bool
    natural: FrozenSet[str]
    #: The columns that are a key of their own, the natural key of a history among them.
    alone: FrozenSet[str]
    elsewhere: Mapping[str, Any]
    #: Whether a clone is to add rows to the table, for which no format has a value.
    continued: bool

    def no_key(self, title: str, column: Mapping[str, Any]) -> Optional[str]:
        """Why *column* is no identifier a format can lay out, or ``None`` when it is one."""
        if title not in self.alone:
            if not _is_marked(column, (self.fidelity.get("columns") or {}).get(title) or {}):
                return _NO_IDENTIFIER
            if self.versioned:
                return _REPEATED
        return _CONTINUED if self.continued and title not in self.natural else None

    def listed(self, columns: Sequence[Mapping[str, Any]], code: ErrorCode) -> Dict[str, Any]:
        """The entry of each of *columns* to be listed; the report names the others that say a format."""
        found: Dict[str, Any] = {}
        for column in columns:
            title, declared = nfc(str(column.get("name"))), column.get(FORMAT_KEY)
            if declared is None or (title in self.elsewhere and self.elsewhere[title] == declared):
                continue
            entry: Union[Dict[str, Any], str] = _ELSEWHERE
            if title not in self.elsewhere:
                rows = self.entities if title in self.natural else self.rows
                kind = self.expose.kinds.get(title)
                entry = _entry_of(column, kind, self.no_key(title, column), rows, code)
            if isinstance(entry, str):
                _leave_out(self.expose, title, entry)
            else:
                found[title] = entry
        return found


def _projected_rows(
    profile: Mapping[str, Any], name: str, history: Mapping[str, Any], entities: Optional[int]
) -> Optional[int]:
    """Room for a projected emit: twice the rows *profile* publishes, or its history's events when more.

    A history gives at most one event for each version and one for each entity's end.
    """
    published = 2 * (_published_rows(profile, name) or 0)
    return max(published, (history.get("rows") or 0) + (entities or 0)) or None


def _added_to(namespace: Mapping[str, Any], continued: AbstractSet[str]) -> Set[str]:
    """The emits a clone of the *continued* histories adds rows to: those histories and their events.

    An entity keeps the key it has, so a natural key may follow its format there. Every other
    identifier may not, since each new row would need a new value.
    """
    histories = {nfc(emit) for emit in continued}
    events = namespace.get(EVENTS_KEY) or ()
    return histories | {nfc(str(e["emit"])) for e in events if nfc(str(e["of"])) in histories}


def identifiers_block(
    contract: Mapping[str, Any],
    keys: Optional[ContractKeys],
    namespace: Mapping[str, Any],
    authored: Sequence[Any],
    profile: Mapping[str, Any],
    *,
    continued: AbstractSet[str] = frozenset(),
    code: ErrorCode,
) -> Dict[str, Any]:
    """The ``identifiers`` key of the *authored* exposes, or ``{}`` when no column is to be listed.

    A column whose format is not generated is named with the reason among its expose's assumptions.
    An emit a history's projection makes has no ``rows`` of its own, and need not derive the count
    its table publishes, so its columns are given room for more (:func:`_projected_rows`).
    *continued* names the histories a clone is to go on with (:func:`_added_to`).
    """
    columns = _columns_of(contract)
    formats = {
        name: {nfc(str(column.get("name"))): column.get(FORMAT_KEY) for column in held}
        for name, held in columns.items()
    }
    copied = _copied_from(namespace)
    histories = _histories(namespace)
    blocks = {nfc(str(expose_id)): block for expose_id, block in namespace["emits"].items()}
    goes_on = _added_to(namespace, continued)
    found: Dict[str, Any] = {}
    for expose in authored:
        name = nfc(str(expose.expose_id))
        block = blocks[name]
        if block.get("fidelity") is None:
            continue
        held = keys.expose(name) if keys is not None else None
        entities = held.entities if held is not None and name in histories else ()
        natural = frozenset(entity.column for entity in entities if entity.kind == "natural")
        source = copied.get(name, "")
        table = _Table(
            expose=expose,
            fidelity=block["fidelity"],
            rows=(
                block["rows"]
                if "rows" in block
                else _projected_rows(profile, name, blocks.get(source, {}), histories.get(source))
            ),
            entities=histories.get(name),
            versioned=name in histories,
            natural=natural,
            alone=natural | (held.one_column_keys if held is not None else frozenset()),
            elsewhere=_elsewhere(expose, held, source, formats),
            continued=name in goes_on,
        )
        listed = table.listed(columns.get(name, ()), code)
        if listed:
            found[name] = listed
    return {IDENTIFIERS_KEY: found} if found else {}


def identifier_labels(namespace: Mapping[str, Any]) -> Iterator[Tuple[Tuple[str, ...], Basis]]:
    """The source of each written share, at its place below the namespace: a default."""
    for emit, listed in (namespace.get(IDENTIFIERS_KEY) or {}).items():
        for column in listed:
            yield (IDENTIFIERS_KEY, emit, column, "shares"), default(_REASON)
