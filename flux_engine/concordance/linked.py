# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A property grouped by a link: ``groupBy: <relationship>.<column>`` (SEAM-FIDELITY-SPEC §2).

The group key of a child row is the value of ``<column>`` at the row of the relationship's
target that the child's link names, found in the target's emitted rows by the key the
relationship pairs: ``fromColumns`` of the child with ``toColumns`` of the target. A row whose
link reaches no row, because a key column is null or no target row holds its key, has no
group, as a null grouping column has none (the group that is never compared). The grouping
column is declared in ``fidelity.columns`` under the same ``<relationship>.<column>`` name,
with its ``support``, and the profile publishes the expected statistic as a ``groupByLink``
(PROFILE-SPEC.md section 3).

A target with a history holds one row for each version of an entity, all with one key. A column that
is the same on every version of each entity is read by the key alone, whatever the date. One that
differs is read in the version valid on the child row's date, where the link has an ``asOf`` entry, by
the join the rules are checked with (ADR 0017 section 8), and a row that reaches no version has no
group. Without an entry nothing says which version is meant, and such a column is refused.

Nothing here is random and nothing keeps state: the joined column is a function of the two
emits' rows.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple

from flux_engine.concordance.decoded import DecodedRows
from flux_engine.concordance.errors import FLX_5031, FLX_8001
from flux_engine.concordance.predicate import FidelityBlock
from flux_engine.core.canonical import nfc
from flux_engine.core.errors import FluxError
from flux_engine.seam.asof import AsOfEntry
from flux_engine.seam.history import HistoryEntry
from flux_engine.seam.keys import compile_keys
from flux_stats.fidelity import is_link_key
from flux_stats.profile import LinkGrouping

__all__ = ["LinkVersions", "join_linked_columns", "link_groupings", "linked_parents"]

#: The rows of one expose of the run, or ``(code, reason)`` of a refusal to read them.
ParentRows = Callable[[str], Tuple[Any, Optional[Tuple[str, str]]]]


@dataclass(frozen=True)
class LinkVersions:
    """What says which version of a linked row the links of one emit read.

    *asof* are the emit's as-of entries by relationship, *history_of* reads the history the run
    recorded for a target, asked only where a version is needed, and *versioned* is the targets whose
    contract declares a validity window.
    """

    contract: Mapping[str, Any]
    expose_id: str
    asof: Mapping[str, AsOfEntry] = field(default_factory=dict)
    history_of: Callable[[str], Sequence[HistoryEntry]] = lambda _parent: ()
    versioned: FrozenSet[str] = frozenset()


def link_groupings(
    contract: Mapping[str, Any], expose_id: str, block: FidelityBlock, columns: Sequence[str]
) -> Dict[str, LinkGrouping]:
    """The grouping each ``<relationship>.<column>`` key of *block* stands for, by that key.

    *columns* are the expose's own column names: a key that is one of them is a column, not a
    link. Refuses (``FLX-5031``) a key whose relationship the contract does not declare.
    """
    own = {nfc(name) for name in columns}
    named = sorted(name for name in block.columns if name not in own)
    if not named:
        return {}
    keys = compile_keys(contract)
    relationships = {
        nfc(link.name): link
        for link in (keys.expose(expose_id).relationships if keys is not None else ())
    }
    found: Dict[str, LinkGrouping] = {}
    for name in named:
        relationship, _, column = name.partition(".")
        link = relationships.get(relationship)
        if link is None or not is_link_key(name, tuple(relationships)):
            raise FluxError(
                FLX_5031, f"column {name!r} is not a member of the expose, nor of a linked row"
            )
        found[name] = LinkGrouping(
            parent_table=nfc(link.target),
            parent_columns=tuple(nfc(item) for item in link.to_columns),
            child_columns=tuple(nfc(item) for item in link.from_columns),
            column=column,
        )
    return found


def linked_parents(groupings: Mapping[str, LinkGrouping]) -> Tuple[str, ...]:
    """The exposes whose rows the groupings read, sorted."""
    return tuple(sorted({grouping.parent_table for grouping in groupings.values()}))


def _cells(rows: Any, names: Sequence[str]) -> List[Tuple[Any, ...]]:
    if isinstance(rows, DecodedRows):
        columns = [rows.cells(name) for name in names]
        return list(zip(*columns, strict=True))
    return [tuple(row[name] for name in names) for row in rows]


def _versions_read(
    name: str, grouping: LinkGrouping, versions: LinkVersions, rows: Any, found: Any
) -> List[Optional[int]]:
    """For each row of *rows*, the index in *found* of the version the link of *name* reads."""
    from flux_engine.concordance.history_checks import versions_read
    from flux_engine.concordance.rule_shares import stored_rows_of
    from flux_engine.generator.rules import model_from_contract

    parent = grouping.parent_table
    entry = versions.asof.get(name.partition(".")[0])
    if entry is None:
        raise FluxError(
            FLX_8001,
            f"{parent!r} holds versions, and {grouping.column!r} differs between those of one "
            f"entity; declare an asOf entry for the link of {name!r}, which says the version a row "
            "reads",
        )
    histories = versions.history_of(parent)
    if not histories:
        raise FluxError(
            FLX_8001,
            f"the link {name!r} reads {parent!r} as of a date, and the run records no history of it",
        )
    model = model_from_contract(
        versions.contract, open_to=frozenset({parent}) - {versions.expose_id}
    )
    try:
        tables = {
            versions.expose_id: stored_rows_of(model, versions.expose_id, rows),
            parent: stored_rows_of(model, parent, found),
        }
    except (KeyError, TypeError, ValueError) as error:
        raise FluxError(
            FLX_8001,
            f"the rows the link {name!r} joins cannot be read as the contract types them "
            f"({type(error).__name__})",
        ) from error
    return versions_read(model, entry, tables, histories)


def _by_key(
    keys: Sequence[Tuple[Any, ...]], values: Sequence[Tuple[Any, ...]]
) -> Tuple[Dict[Tuple[Any, ...], Any], bool]:
    """The first value of each key of the target, and whether some key holds more than one."""
    index: Dict[Tuple[Any, ...], Any] = {}
    differs = False
    for key, (value,) in zip(keys, values, strict=True):
        if None not in key and index.setdefault(key, value) != value:
            differs = True
    return index, differs


def _link_cells(
    name: str, grouping: LinkGrouping, parents: ParentRows, rows: Any
) -> Tuple[Any, List[Tuple[Any, ...]], List[Tuple[Any, ...]], List[Tuple[Any, ...]]]:
    """The target's rows, their keys and their values of the grouping's column, and the keys *rows* hold."""
    found, problem = parents(grouping.parent_table)
    if problem is not None:
        raise FluxError(
            FLX_8001, f"the rows of {grouping.parent_table!r} cannot be read: {problem[1]}"
        )
    try:
        return (
            found,
            _cells(found, grouping.parent_columns),
            _cells(found, (grouping.column,)),
            _cells(rows, grouping.child_columns),
        )
    except (KeyError, ValueError) as error:
        raise FluxError(
            FLX_8001, f"a column of the link {name!r} is not among the emitted columns"
        ) from error


def join_linked_columns(
    rows: Any,
    groupings: Mapping[str, LinkGrouping],
    parents: ParentRows,
    versions: Optional[LinkVersions] = None,
) -> Any:
    """*rows* with one more column per grouping: the linked row's value, or ``None``.

    *versions* says which version a link into a history reads. Refuses (``FLX-8001``) when the rows
    of a linked expose cannot be read or lack a column the link names, and when the column differs
    between the versions of an entity and no as-of entry says which one the link reads.
    """
    if not groupings:
        return rows
    names = sorted(groupings)
    added: List[List[Any]] = []
    read: Dict[str, List[Optional[int]]] = {}
    for name in names:
        grouping = groupings[name]
        found, keys, values, own = _link_cells(name, grouping, parents, rows)
        index, versions_differ = _by_key(keys, values)
        if versions_differ and versions is not None and grouping.parent_table in versions.versioned:
            link = name.partition(".")[0]
            if link not in read:
                read[link] = _versions_read(name, grouping, versions, rows, found)
            added.append([None if at is None else values[at][0] for at in read[link]])
            continue
        added.append([None if None in key else index.get(key) for key in own])
    extras = list(zip(*added, strict=True))
    if isinstance(rows, DecodedRows):
        return DecodedRows(
            [*rows.names, *names],
            [[*row, *extra] for row, extra in zip(rows.rows, extras, strict=True)],
        )
    return [
        {**row, **dict(zip(names, extra, strict=True))}
        for row, extra in zip(rows, extras, strict=True)
    ]
