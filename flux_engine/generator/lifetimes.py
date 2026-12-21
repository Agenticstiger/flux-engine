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

Nothing is kept where the parent emit is not made whole in this process: a worker of a pool makes
slices of it and a ``--shard`` run makes a range. Their children make the parent rows as before,
and the bytes are the same either way.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from threading import local
from typing import TYPE_CHECKING, Any, Dict, Iterable, Optional, Sequence, Tuple

import numpy as np

from flux_engine.generator import memo_check

if TYPE_CHECKING:
    from flux_engine.core.seedtree import SeedTreeRoot
    from flux_engine.generator.rows import GeneratorPlan

__all__ = ["MOST_BYTES", "Lifetimes", "clear", "found", "offer", "wanted"]

#: The most bytes of tables one run keeps: 64 MiB, about 3.7 million parent rows at 18 bytes each.
MOST_BYTES = 64 * 1024 * 1024

#: What a child reads of a parent: its start column, its end column (or none) and their grain.
Need = Tuple[str, Optional[str], str]

_MEMO = "emit lifetimes"


@dataclass(frozen=True)
class Lifetimes:
    """The start and end of every row of a parent emit, as epoch days or milliseconds."""

    starts: "np.ndarray"
    has_start: "np.ndarray"
    #: ``None`` for an entry whose parent declares no end column.
    ends: Optional["np.ndarray"]
    has_end: Optional["np.ndarray"]

    @property
    def nbytes(self) -> int:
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


def wanted(plans: Iterable["GeneratorPlan"]) -> Dict[str, Tuple[Need, ...]]:
    """The columns each parent expose's children read through a date set a slice at a time.

    By the parent's ``exposeId``: what :func:`offer` keeps of that emit's rows. A plan whose steps
    cannot be read here asks for nothing, and its children make the rows as before.
    """
    from flux_engine.generator.datearrays import takes
    from flux_engine.generator.relations import _reached_plan
    from flux_engine.generator.rules import _Step

    needs: Dict[str, Dict[Need, None]] = {}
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
                    need = (level.start, level.end, level.parent_kind)
                    needs.setdefault(parent.expose.expose_id, {})[need] = None
        except Exception:  # noqa: BLE001 - a plan read here only to ask; its rows refuse later
            continue
    return {expose_id: tuple(found) for expose_id, found in needs.items()}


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
