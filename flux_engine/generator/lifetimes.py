# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The lifetimes a parent emit's own rows hold, kept for the children that read them.

A date within a linked row's lifetime (:mod:`flux_engine.generator.datearrays`) reads, for each row
of a slice, the start and end of the parent row its link picks, and makes those parent rows for
itself. When a run makes the parent emit whole in the process that then makes its children (one
job, or an emit too small to be worth workers), the parent's rows were made a moment before. The
two columns each child reads are then kept here as arrays, under the key of the plan that made
them, and a child's slice reads them instead of making the rows again.

A row is a function of the plan, the run root and its number, so the rows of the whole emit are the
rows a child would make for itself, and so are their two columns. The key holds the plan's digest,
what the run sets beside it (:func:`~flux_engine.generator.relations.run_set_key`), the root and the
two columns with their grain. With ``FLUX_CHECK_MEMOS`` set, a table found is built again the
child's way and compared (:mod:`flux_engine.generator.memo_check`).

A table holds 18 bytes a parent row (two int64 values and two flags; an entry with no end column
holds no end). What one run keeps is bounded by :data:`MOST_BYTES`: the oldest tables are dropped to
make room, and a table larger than the bound on its own is not kept. The tables are forgotten when
the run ends (:func:`clear`).

A parent emit that a run's pool makes in slices has no whole set of rows in any one process. Each
worker then hands back, with the framed lines of its slice, the columns the children read
(:func:`columns_of`), this process puts the slices' columns together in slice order
(:func:`assemble`), and the workers of the children map the table from a private directory
(:mod:`flux_engine.generator.lifetime_files`) instead of reading it from a copy of their own. A mapped table is
shared between the workers by the file system, so it takes no memory of a worker's own and counts
nothing against :data:`MOST_BYTES` there. A ``--shard`` run makes a range of every emit and keeps
nothing; a table that cannot be made or mapped is one a child makes the parent rows for, as before,
and the bytes are the same either way.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from threading import local
from typing import (
    TYPE_CHECKING,
    Any,
    Dict,
    Iterable,
    Iterator,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
)

import numpy as np

from flux_engine.generator import memo_check

if TYPE_CHECKING:
    from flux_engine.core.seedtree import SeedTreeRoot
    from flux_engine.generator.rows import GeneratorPlan

__all__ = [
    "MOST_BYTES",
    "Columns",
    "Lifetimes",
    "adopt",
    "assemble",
    "clear",
    "columns_of",
    "edges",
    "found",
    "offer",
    "wanted",
]

#: The most bytes of tables one run keeps: 64 MiB, about 3.7 million parent rows at 18 bytes each.
MOST_BYTES = 64 * 1024 * 1024

#: What a child reads of a parent: its start column, its end column (or none) and their grain.
Need = Tuple[str, Optional[str], str]

#: The columns of one need over some rows: the start and whether it is set, then the same for the end
#: (both ``None`` for a need with no end column).
Columns = Tuple["np.ndarray", "np.ndarray", Optional["np.ndarray"], Optional["np.ndarray"]]


_MEMO = "emit lifetimes"


@dataclass(frozen=True)
class Lifetimes:
    """The start and end of every row of a parent emit, as epoch days or milliseconds."""

    starts: "np.ndarray"
    has_start: "np.ndarray"
    #: ``None`` for an entry whose parent declares no end column.
    ends: Optional["np.ndarray"]
    has_end: Optional["np.ndarray"]
    #: Whether the arrays are views of files another process wrote (:func:`adopt`). They are not a
    #: copy this process holds, so they cost it no bytes, and they do not tell a table from the one
    #: the child would make.
    mapped: bool = field(default=False, compare=False)

    @property
    def nbytes(self) -> int:
        if self.mapped:
            return 0
        held = (self.starts, self.has_start, self.ends, self.has_end)
        return sum(array.nbytes for array in held if array is not None)

    def at(
        self, rows: "np.ndarray"
    ) -> Tuple["np.ndarray", "np.ndarray", "np.ndarray", "np.ndarray"]:
        """The start, whether it is set, the end and whether it is set, of the parent *rows*."""
        if self.ends is None or self.has_end is None:
            return (
                self.starts[rows],
                self.has_start[rows],
                np.zeros(len(rows), dtype=np.int64),
                np.zeros(len(rows), dtype=bool),
            )
        return self.starts[rows], self.has_start[rows], self.ends[rows], self.has_end[rows]


class _Held:
    """One kept table, with the plan it was made for: a lookup by that plan needs no digest."""

    __slots__ = ("plan", "table")

    def __init__(self, plan: "GeneratorPlan", table: Lifetimes) -> None:
        self.plan = plan
        self.table = table


# The tables of the runs on this thread, oldest first. A run offers and reads on the thread that
# makes its emits, and each thread keeps its own, so no lock is needed.
_HERE = local()


def _store() -> "OrderedDict[Tuple[Any, ...], _Held]":
    found: Optional["OrderedDict[Tuple[Any, ...], _Held]"] = getattr(_HERE, "store", None)
    if found is None:
        found = OrderedDict()
        _HERE.store = found
    return found


def clear() -> None:
    """Forget every table this thread keeps; a run calls it when it ends."""
    _store().clear()


def _key(
    plan: "GeneratorPlan", root: "SeedTreeRoot", start: str, end: Optional[str], kind: str
) -> Tuple[Any, ...]:
    """What a table is a function of: the run root, the plan and the two columns with their grain."""
    from flux_engine.generator.relations import run_set_key

    return (
        root.digest,
        root.seed_tree_version,
        plan.expose.expose_id,
        plan.digest().value,
        run_set_key(plan),
        start,
        end,
        kind,
    )


def _served(plan: "GeneratorPlan") -> bool:
    """Whether a child makes the rows of *plan* together, so that a table can stand for them.

    The same plans :func:`~flux_engine.generator.rows.generate_rows_at` makes: a child reading any
    other takes the rows' path, which reads no table.
    """
    return bool(
        plan.counter_based
        and plan.projection is None
        and plan.plugin is None
        and not (plan.rules is not None and plan.rules.windowed)
    )


def _reads(
    plans: Iterable["GeneratorPlan"],
) -> Iterator[Tuple["GeneratorPlan", "GeneratorPlan", Need]]:
    """What each plan's children read of a parent: ``(plan, its parent's plan, the columns it reads)``.

    The plans whose steps set a date within a parent's lifetime a slice at a time
    (:mod:`flux_engine.generator.datearrays`). A plan whose steps cannot be read here reads nothing,
    and its rows refuse later if they are going to.
    """
    from flux_engine.generator.datearrays import takes
    from flux_engine.generator.relations import _reached_plan
    from flux_engine.generator.rules import _Step

    for plan in plans:
        rules = plan.rules
        if rules is None or not rules.order:
            continue
        try:
            steps = rules._compiled(plan).steps
            for step in steps:
                if not isinstance(step, _Step) or step.within is None or not takes(step, plan):
                    continue
                for level in step.within.levels:
                    parent = _reached_plan(plan, level.relationship[0])
                    yield plan, parent, (level.start, level.end, level.parent_kind)
        except Exception:  # noqa: BLE001 - a plan read here only to ask; its rows refuse later
            continue


def wanted(plans: Iterable["GeneratorPlan"]) -> Dict[str, Tuple[Need, ...]]:
    """The columns each parent expose's children read through a date set a slice at a time.

    By the parent's ``exposeId``: what :func:`offer` keeps of that emit's rows. A plan whose steps
    cannot be read here asks for nothing, and its children make the rows as before.
    """
    needs: Dict[str, Dict[Need, None]] = {}
    for _, parent, need in _reads(plans):
        needs.setdefault(parent.expose.expose_id, {})[need] = None
    return {expose_id: tuple(found) for expose_id, found in needs.items()}


def edges(plans: Iterable["GeneratorPlan"]) -> Dict[str, Dict[str, Tuple[Need, ...]]]:
    """For each child expose, the columns it reads of each parent whose table a pool can hand it.

    By the child's ``exposeId``, then the parent's: the needs among :func:`wanted`'s of a parent
    that a table can stand for (the parent's rows are made together as :func:`offer` needs, and it
    holds the two columns). A child is never its own parent.
    """
    found: Dict[str, Dict[str, Dict[Need, None]]] = {}
    for plan, parent, need in _reads(plans):
        if plan.expose.expose_id == parent.expose.expose_id or not _holds(parent, need):
            continue
        found.setdefault(plan.expose.expose_id, {}).setdefault(parent.expose.expose_id, {})[
            need
        ] = None
    return {
        child: {parent: tuple(needs) for parent, needs in parents.items()}
        for child, parents in found.items()
    }


def _holds(plan: "GeneratorPlan", need: Need) -> bool:
    """Whether a table can stand for the rows of *plan* as far as *need* reads them."""
    start, end, _ = need
    names = [column_plan.column.name for column_plan in plan.columns]
    return _served(plan) and start in names and (end is None or end in names)


def offer(
    plan: "GeneratorPlan",
    rows: Sequence[Sequence[Any]],
    root: "SeedTreeRoot",
    needs: Sequence[Need],
) -> None:
    """Keep, of the whole emit's *rows* of *plan*, the columns its children read (*needs*).

    *rows* are every row of the emit, as :func:`~flux_engine.generator.rows.generate_rows` made them
    under *root*, before any column is dropped for writing. Nothing is kept for a plan a child does
    not make rows of together, nor for rows that are not the whole emit.
    """
    if not needs or not _served(plan) or len(rows) != plan.rows:
        return
    from flux_engine.generator.datearrays import _epochs

    names = [column_plan.column.name for column_plan in plan.columns]
    for start, end, kind in needs:
        if start not in names or (end is not None and end not in names):
            continue
        if len(rows) * (9 if end is None else 18) > MOST_BYTES:
            continue  # no room for it whatever it holds: the arrays are not made to be dropped
        starts, has_start = _epochs(rows, names.index(start), kind)
        ends, has_end = (None, None) if end is None else _epochs(rows, names.index(end), kind)
        _keep(
            _key(plan, root, start, end, kind),
            _Held(plan, Lifetimes(starts, has_start, ends, has_end)),
        )


def _keep(key: Tuple[Any, ...], held: _Held) -> None:
    """Keep *held* under *key*, dropping the oldest tables until what is kept fits :data:`MOST_BYTES`."""
    size = held.table.nbytes
    if size > MOST_BYTES:
        return
    store = _store()
    store.pop(key, None)
    spent = sum(kept.table.nbytes for kept in store.values())
    while store and spent + size > MOST_BYTES:
        _, dropped = store.popitem(last=False)
        spent -= dropped.table.nbytes
    store[key] = held


def found(
    plan: "GeneratorPlan",
    root: "SeedTreeRoot",
    start: str,
    end: Optional[str],
    kind: str,
) -> Optional[Lifetimes]:
    """The table kept for the rows of *plan* under *root*, or ``None``: it never builds one."""
    store = _store()
    if not store:
        return None
    hit: Optional[_Held] = None
    for key, held in store.items():
        if (
            held.plan is plan
            and key[:2] == (root.digest, root.seed_tree_version)
            and key[5:]
            == (
                start,
                end,
                kind,
            )
        ):
            hit = held
            break
    if hit is None:
        hit = store.get(_key(plan, root, start, end, kind))
        if hit is None:
            return None
    table = hit.table
    memo_check.check_hit(
        _MEMO,
        table,
        lambda: _built(plan, root, start, end, kind),
        once_for=(table, plan, root),
    )
    return table


def _built(
    plan: "GeneratorPlan", root: "SeedTreeRoot", start: str, end: Optional[str], kind: str
) -> Optional[Lifetimes]:
    """The table the whole emit's rows give, made again as :func:`generate_row_slice` makes them.

    Those are the rows a run's emit is, and the rows a child reads of its parent whichever of its
    paths makes them, so a parent the column path refuses (and the child would then set by rows)
    has the table its rows give all the same.
    """
    from flux_engine.generator import rows as _rows
    from flux_engine.generator.datearrays import _epochs

    names = [column_plan.column.name for column_plan in plan.columns]
    made = _rows.generate_row_slice(plan, 0, plan.rows, root=root)
    starts, has_start = _epochs(made, names.index(start), kind)
    if end is None:
        return Lifetimes(starts, has_start, None, None)
    ends, has_end = _epochs(made, names.index(end), kind)
    return Lifetimes(starts, has_start, ends, has_end)


def columns_of(
    plan: "GeneratorPlan", made: Sequence[Sequence[Any]], needs: Sequence[Need]
) -> Tuple[Optional[Columns], ...]:
    """The columns of *needs* over the rows *made* of *plan*: one entry a need, in order.

    *made* are rows of the emit as :func:`~flux_engine.generator.rows.generate_row_slice` made them,
    before any column is dropped for writing, and their number is whatever slice a worker made. An
    entry is ``None`` where no table can stand for the need (:func:`edges` leaves those out).
    """
    from flux_engine.generator.datearrays import _epochs

    names = [column_plan.column.name for column_plan in plan.columns]
    found: List[Optional[Columns]] = []
    for need in needs:
        start, end, kind = need
        if not _holds(plan, need):
            found.append(None)
            continue
        starts, has_start = _epochs(made, names.index(start), kind)
        ends, has_end = (None, None) if end is None else _epochs(made, names.index(end), kind)
        found.append((starts, has_start, ends, has_end))
    return tuple(found)


def assemble(
    plan: "GeneratorPlan",
    root: "SeedTreeRoot",
    need: Need,
    parts: Sequence[Optional[Columns]],
) -> Optional[Lifetimes]:
    """The table of *need* over every row of *plan*, from *parts* in slice order; ``None`` if there is none.

    The slices of the emit are consecutive and cover every row, so their columns put together in
    order are the columns of the rows the whole emit makes. Nothing is made, and nothing kept, unless
    every slice gave its columns, they add up to the emit's rows and the table fits :data:`MOST_BYTES`.
    A table made is kept as :func:`offer` keeps one, so that a child this process makes finds it too.
    """
    start, end, kind = need
    if not parts or any(part is None for part in parts) or not _holds(plan, need):
        return None
    given = [part for part in parts if part is not None]
    if sum(len(part[0]) for part in given) != plan.rows:
        return None
    for part in given:
        if end is not None and (
            part[2] is None
            or part[3] is None
            or not len(part[0]) == len(part[1]) == len(part[2]) == len(part[3])
        ):
            return None  # an end column's arrays that are not as long as the starts: no table
    if plan.rows * (9 if end is None else 18) > MOST_BYTES:
        return None
    starts = np.concatenate([part[0] for part in given])
    has_start = np.concatenate([part[1] for part in given])
    ends: Optional["np.ndarray"] = None
    has_end: Optional["np.ndarray"] = None
    if end is not None:
        ends = np.concatenate([part[2] for part in given if part[2] is not None])
        has_end = np.concatenate([part[3] for part in given if part[3] is not None])
        if len(ends) != plan.rows or len(has_end) != plan.rows:
            return None
    table = Lifetimes(starts, has_start, ends, has_end)
    _keep(_key(plan, root, start, end, kind), _Held(plan, table))
    return table


def adopt(
    plan: "GeneratorPlan",
    root: "SeedTreeRoot",
    need: Need,
    arrays: Mapping[str, "np.ndarray"],
) -> bool:
    """Keep *arrays*, read from the files of a table another process wrote, as the table of *need* over *plan*.

    :func:`flux_engine.generator.lifetime_files.adopt` reads the files; *arrays* are what they hold
    (``starts``, ``has_start`` and, for a need with an end column, ``ends`` and ``has_end``),
    mapped. They are checked before they are used: each must hold ``int64`` or ``bool`` values (never
    objects) and one for each row of *plan*. A table that fails the check is not kept, and the child
    then makes the parent rows for itself. The table costs this process no bytes
    (:attr:`Lifetimes.mapped`).
    """
    start, end, kind = need
    if not _holds(plan, need):
        return False
    wanted = ("starts", "has_start") + (("ends", "has_end") if end is not None else ())
    if set(arrays) != set(wanted):
        return False
    for name in wanted:
        array = arrays[name]
        flags = name.startswith("has")
        if (
            not isinstance(array, np.ndarray)
            or array.dtype != (np.dtype(bool) if flags else np.dtype(np.int64))
            or array.shape != (plan.rows,)
        ):
            return False
    table = Lifetimes(
        np.asarray(arrays["starts"]),
        np.asarray(arrays["has_start"]),
        np.asarray(arrays["ends"]) if end is not None else None,
        np.asarray(arrays["has_end"]) if end is not None else None,
        mapped=True,
    )
    _keep(_key(plan, root, start, end, kind), _Held(plan, table))
    return True
