# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""What a profile of the contract would publish in place of each number ``init`` assumes (ADR 0030 section 8).

``fluxsim init`` writes a number it has no statistic for as an assumption, with its reason. Most of
those numbers are the answer to a question a profiler can measure: how many rows, which levels,
which histogram, which range, how many nulls. :func:`replacements_for` names, for each assumed
number, the statistic of a profile of the contract that would replace it, as the register's
``replacedBy`` (format 1-3-0), and :func:`replacement_request` writes a profile request (the
format main reads today, docs/spec/PROFILE-REQUEST-SPEC.md) for exactly those statistics. Running
``init`` again with a profile that answers the request turns each of those assumptions into a
profile citation, because the rules that read a statistic cite it as the profile's.

A number that is a setting and no statistic has none: a tolerance, the bounds of a committed
state, a check's budget, the time window and the template defaults. They are decisions of the
bundle's author, so nothing a profiler measures would replace them.

**Where the statistic sits.** A metric is at ``/tables/<table>/columns/<column>/metrics/<name>`` and
a table's row count at ``/tables/<table>/rowCount``. A statistic is in its column's ``statistics``
list, and its index is its place in the request's list for that column, which is in identifier
order: a profiler that writes the profile from the request lists the statistics in the order the
request does.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Sequence, Set, Tuple

from flux_engine.seam.contract import compile_expose
from flux_engine.seam.keys import ValidityWindow, compile_keys, declared_exposes, validity_window
from flux_engine.seam.parameters import Citation, parse_pointer, render_pointer
from flux_engine.seam.profile_request import init_weights
from flux_stats import definition_for_kind, metrics
from flux_stats.column_metrics import CATEGORY, NUMBER, TIMESTAMP
from flux_stats.request import (
    NULL_COUNT,
    ProfileRequest,
    RequestColumn,
    RequestHistory,
    RequestTable,
    check_request,
)

__all__ = [
    "ASSUMPTIONS_REQUEST_PATH",
    "Replacement",
    "ask_for_history",
    "ask_for_private_release",
    "replacement_request",
    "replacements_for",
]

#: Where the request goes inside the bundle directory. A subdirectory, because the loader refuses
#: any other file at the top of a bundle directory (ADR 0006) and reads no deeper.
ASSUMPTIONS_REQUEST_PATH = "requests/assumptions.profile-request.yml"

_ORDERED = frozenset({NUMBER, TIMESTAMP})
_EVERY = frozenset({CATEGORY, NUMBER, TIMESTAMP})

_LEVELS = definition_for_kind("levelHistogram").identifier
_HISTOGRAM = definition_for_kind("marginalHistogram").identifier
_MEAN = definition_for_kind("mean").identifier

#: A statistic asked for: the key under a column of the fidelity block that holds the assumed number,
#: and the registered statistic or metric a profile would publish for it, with the domains it reads.
_STATISTIC_FOR_KEY: Mapping[str, Tuple[str, frozenset]] = {
    "levels": (_LEVELS, frozenset({CATEGORY})),
    "levelWeightsGiven": (_LEVELS, frozenset({CATEGORY})),
    "rate": (_LEVELS, frozenset({CATEGORY})),
    "bins": (_HISTOGRAM, _ORDERED),
    "binWeights": (_HISTOGRAM, _ORDERED),
    "binWeightsGiven": (_HISTOGRAM, _ORDERED),
    "mean": (_MEAN, _ORDERED),
}
#: The metric for a key, by the metric's name.
_METRIC_FOR_KEY: Mapping[str, Tuple[str, frozenset]] = {
    "nullFraction": ("nullCount", _EVERY),
    "maxCardinality": ("distinctCount", _EVERY),
    "range": ("min", _ORDERED),
}


@dataclass(frozen=True)
class Replacement:
    """A statistic of a profile of the contract: a table's row count, or a column's metric or statistic."""

    table: str
    column: Optional[str]
    #: ``rowCount`` for a table's row count, otherwise the identifier of a metric or a statistic.
    identifier: Optional[str]
    #: Whether *identifier* names a column metric (``True``) or a statistic (``False``).
    metric: bool = False

    @property
    def sort_key(self) -> Tuple[str, str, int, str]:
        return (self.table, self.column or "", int(not self.metric), self.identifier or "")


def _metric_identifier(name: str) -> str:
    return next(entry.identifier for entry in metrics() if entry.name == name)


def _for_column(
    table: str, column: str, rest: Tuple[str, ...], domain: str
) -> Optional[Replacement]:
    """The statistic that would replace the number at *rest*, under a column of the fidelity block."""
    key = rest[0]
    if key in _STATISTIC_FOR_KEY:
        identifier, read = _STATISTIC_FOR_KEY[key]
        return Replacement(table, column, identifier) if domain in read else None
    if key == "range" and rest[1:2] == ("max",):
        name, read = "max", _ORDERED
    elif key in _METRIC_FOR_KEY:
        name, read = _METRIC_FOR_KEY[key]
    else:
        return None
    return Replacement(table, column, _metric_identifier(name), True) if domain in read else None


def _replacement(
    tokens: Tuple[str, ...], domains: Mapping[Tuple[str, str], str]
) -> Optional[Replacement]:
    """The statistic that would replace the number at *tokens*, under the namespace, or ``None``."""
    if len(tokens) < 3 or tokens[0] != "emits":
        return None
    table, rest = tokens[1], tokens[2:]
    if rest == ("rows",):
        return Replacement(table, None, None)
    if len(rest) < 4 or rest[:2] != ("fidelity", "columns"):
        return None
    domain = domains.get((table, rest[2]))
    return _for_column(table, rest[2], rest[3:], domain) if domain is not None else None


def _pointer(replacement: Replacement, request: ProfileRequest) -> Tuple[str, Optional[str]]:
    """The pointer a profile answering *request* publishes *replacement* at, and its definition."""
    base: Tuple[str, ...] = ("tables", replacement.table)
    if replacement.column is None:
        return render_pointer(base + ("rowCount",)), None
    column = ("columns", replacement.column)
    if replacement.metric:
        name = next(entry.name for entry in metrics() if entry.identifier == replacement.identifier)
        return render_pointer(base + column + ("metrics", name)), replacement.identifier
    entry = next(
        item
        for table in request.tables
        if table.expose_id == replacement.table
        for item in table.columns
        if item.name == replacement.column
    )
    index = entry.statistics.index(str(replacement.identifier))
    return render_pointer(base + column + ("statistics", str(index))), replacement.identifier


def replacement_request(
    replacements: Sequence[Replacement],
    domains: Mapping[Tuple[str, str], str],
    *,
    contract_digest: str,
    fractional_bits: int = 16,
) -> ProfileRequest:
    """The profile request for exactly *replacements*: the format main reads today.

    Tables and columns in name order, a column's metrics in name order and its statistics in
    identifier order, as the request writer lists them. *domains* are the contract's columns.
    """
    tables: Dict[str, Dict[str, Tuple[Set[str], Set[str]]]] = {}
    rows: Set[str] = set()
    for item in replacements:
        in_table = tables.setdefault(item.table, {})
        if item.column is None:
            rows.add(item.table)
            continue
        found = in_table.setdefault(item.column, (set(), set()))
        if item.metric:
            found[0].add(next(e.name for e in metrics() if e.identifier == item.identifier))
        else:
            found[1].add(str(item.identifier))
    request = ProfileRequest(
        contract_digest=contract_digest,
        fractional_bits=fractional_bits,
        tables=tuple(
            RequestTable(
                expose_id=table,
                row_count=table in rows,
                columns=tuple(
                    RequestColumn(
                        name=column,
                        domain=domains[(table, column)],
                        metrics=tuple(sorted(tables[table][column][0])),
                        statistics=tuple(sorted(tables[table][column][1])),
                    )
                    for column in sorted(tables[table])
                ),
            )
            for table in sorted(tables)
        ),
    )
    check_request(request)
    return request


def _windowed(contract: Mapping[str, Any]) -> FrozenSet[str]:
    """The exposes of *contract* whose contract declares a validity window (section 8 of the
    request specification): the tables ``init`` reads a history of and asks one of."""
    exposes = declared_exposes(contract)
    keys = compile_keys(contract)
    return frozenset(
        expose_id
        for expose_id, expose in exposes.items()
        if isinstance(
            validity_window(
                expose.get("semantics"),
                keys.expose(expose_id) if keys is not None else None,
                {
                    column.name: column.logical_type.kind
                    for column in compile_expose(expose).columns
                },
            ),
            ValidityWindow,
        )
    )


def ask_for_history(
    request: ProfileRequest, contract: Mapping[str, Any], profile: Mapping[str, Any]
) -> ProfileRequest:
    """*request* beside a bundle from an exact release: the histories its profile does not publish.

    ``history: {}`` is asked of each table the request already holds whose contract declares a
    validity window and for which *profile* publishes no ``history``, so a profiler that can
    measure one is asked for it. The request holds no weights, which mean nothing to an exact
    release, so one that asks a history names format 1-3-0 and one that asks none keeps its format
    and bytes.
    """
    windowed = _windowed(contract)
    tables = profile.get("tables")
    published = tables if isinstance(tables, Mapping) else {}
    asked = replace(
        request,
        tables=tuple(
            (
                replace(table, history=RequestHistory())
                if table.expose_id in windowed
                and table.history is None
                and not (
                    isinstance(published.get(table.expose_id), Mapping)
                    and "history" in published[table.expose_id]
                )
                else table
            )
            for table in request.tables
        ),
    )
    check_request(asked)
    return asked


def ask_for_private_release(
    request: ProfileRequest,
    contract: Mapping[str, Any],
    domains: Mapping[Tuple[str, str], str],
) -> ProfileRequest:
    """*request* for a private release: the history and the null counts its tables can have asked too.

    A profile released under differential privacy cannot state a table's history or a column's
    null count exactly, so the request for it asks for the noisy forms (profile format 1-5-0,
    request format 1-3-0): ``history: {}`` for a table whose contract declares a validity window,
    and ``nullCount/2`` for each column of the table the contract allows to be NULL. Only the tables
    the request already holds are asked, and a statistic already asked keeps its place in its
    column's list, so no pointer of ``replacedBy`` moves: the new one is last. A request that asks a
    history also holds ``init``'s default weights (format 1-4-0), which give the history members at
    least half of the owner's total. A request for a release that is not private never goes
    through here.
    """
    exposes = declared_exposes(contract)
    windowed = _windowed(contract)
    tables = []
    for table in request.tables:
        expose = exposes.get(table.expose_id)
        if expose is None:
            tables.append(table)
            continue
        nullable = {column.name for column in compile_expose(expose).columns if not column.required}
        held = {column.name: column for column in table.columns}
        columns = []
        for name in sorted(held.keys() | nullable):
            column = held.get(name) or RequestColumn(name, domains[(table.expose_id, name)], (), ())
            if name in nullable and NULL_COUNT not in column.statistics:
                column = replace(column, statistics=column.statistics + (NULL_COUNT,))
            columns.append(column)
        history = RequestHistory() if table.expose_id in windowed else table.history
        tables.append(replace(table, columns=tuple(columns), history=history))
    asked = replace(request, tables=tuple(tables))
    asked = replace(asked, weights=init_weights(asked))
    check_request(asked)
    return asked


def replacements_for(
    entries: Sequence[Mapping[str, Any]],
    domains: Mapping[Tuple[str, str], str],
    namespace: str,
    simulation_id: str,
    *,
    contract_digest: str,
    fractional_bits: int = 16,
) -> Tuple[List[Dict[str, Any]], Optional[ProfileRequest], List[Tuple[str, Optional[str], int]]]:
    """Give each assumption of *entries* its ``replacedBy``, and the request that asks for them.

    Returns the entries (each ``assumption`` of the Simulation whose number a profile statistic would
    replace gaining ``replacedBy``, a mapping of ``pointer`` and ``definition``), the profile request
    for exactly those statistics (``None`` when there are none), and each statistic, as its pointer and
    definition, with the number of entries it would replace. An entry that is not an assumption, or sits in another document,
    or is a setting, is returned as it was.
    """
    found: List[Optional[Replacement]] = []
    for entry in entries:
        replacement: Optional[Replacement] = None
        if entry.get("source") == "assumption" and entry.get("document") == simulation_id:
            tokens = parse_pointer(str(entry["pointer"]))
            if tokens[:2] == ("extensions", namespace):
                replacement = _replacement(tokens[2:], domains)
        found.append(replacement)
    wanted = sorted({item for item in found if item is not None}, key=lambda item: item.sort_key)
    if not wanted:
        return [dict(entry) for entry in entries], None, []
    request = replacement_request(
        wanted, domains, contract_digest=contract_digest, fractional_bits=fractional_bits
    )
    pointers = {item: _pointer(item, request) for item in wanted}
    result: List[Dict[str, Any]] = []
    counts: Dict[Replacement, int] = {}
    for entry, replacement in zip(entries, found, strict=True):
        document = dict(entry)
        if replacement is not None:
            pointer, definition = pointers[replacement]
            citation = Citation(
                pointer=pointer, tokens=parse_pointer(pointer), definition=definition
            )
            document["replacedBy"] = citation.as_document()
            counts[replacement] = counts.get(replacement, 0) + 1
        result.append(document)
    return (
        result,
        request,
        [(*pointers[item], counts[item]) for item in wanted],
    )
