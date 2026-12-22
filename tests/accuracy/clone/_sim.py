# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Lawful simulated histories for the limits of the statistical window lines of ``clone verify``.

A history is planned and continued exactly as a clone does it (the continuation of
``tests/clone/_world.py``'s memberships), under a root made from the seed, and its steps are
fed to a :class:`~flux_engine.clone.stat_lines.StatBook` window by window, without a clone
directory: the lines see what a verify shows them, so the scores are the scores of a lawful clone.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, replace
from typing import Any, Dict, List, Tuple

from flux_engine.clone import (
    ContinuationBlock,
    ContinuedHistory,
    continuation_for,
    continue_entity,
    horizon_states,
)
from flux_engine.clone.block import Hazard
from flux_engine.clone.continuation import Continuation
from flux_engine.clone.stat_lines import Geometry, StatBook, StatLine
from flux_engine.clone.stat_lines import lines_of as names_of
from flux_engine.core import kernel2
from flux_engine.core.seedtree import derive_root
from flux_engine.generator import history
from flux_engine.generator.history import plan_history, tracked_spec
from flux_engine.seam.contract import LogicalKind
from flux_engine.seam.dates import ExponentialDeclaration
from tests.clone import _world as world_module

DAY_MS = 86_400_000
WEEK_MS = 7 * DAY_MS


@dataclass(frozen=True)
class Case:
    """One lawful world: how many entities, the mean dwell in days and the hazard of ending per year."""

    name: str
    entities: int
    dwell_days: str
    hazard_per_year: str
    windows: int
    #: The most days an event waits for its record time; each waits a whole number of days drawn up to it.
    lag_days: int = 0


#: A world where every window can be tested for five years: many entities that seldom end.
DENSE = Case("many entities for five years", 3500, "90", "0.2", 260)

#: The worlds the scores of real continuations are read over.
CASES: Tuple[Case, ...] = (
    Case("a rare end", 400, "40", "1.5", 52),
    Case("fewer entities, a frequent end", 150, "15", "4", 26),
    Case("a rare end, events recorded up to 20 days late", 400, "40", "1.5", 52, lag_days=20),
    DENSE,
)


def build(seed: int, case: Case) -> Tuple[Continuation, Any]:
    root = derive_root(world_module.SEAM, seed, seed_tree_version=kernel2.SEED_TREE_VERSION)
    history.clear_chains()
    entry = replace(world_module.entry_of("DATE"), entities=case.entities)
    plan = plan_history(
        root,
        world_module.SIM,
        world_module.EXPOSE,
        entry,
        kind=LogicalKind.DATE,
        rows=case.entities * 3,
        entities=case.entities,
        time_bounds={"start": "2023-01-01T00:00:00Z", "end": "2099-01-01T00:00:00Z"},
    )
    specs = tuple(
        tracked_spec(held, own)
        for held, own in zip(
            entry.tracked, (world_module.OWN_PLAN, world_module.OWN_BILLING), strict=False
        )
    )
    rule = ContinuedHistory(
        emit=world_module.EXPOSE,
        dwell=ExponentialDeclaration(case.dwell_days, "0"),
        end=Hazard(per_year=case.hazard_per_year),
    )
    block = ContinuationBlock(histories=(rule,))
    cont = continuation_for(
        root,
        world_module.SIM,
        world_module.EXPOSE,
        entry,
        kind=LogicalKind.DATE,
        specs=specs,
        rule=rule,
        block=block.digest(),
    )
    return cont, plan


def lines_of(seed: int, case: Case) -> List[Tuple[StatLine, ...]]:
    """The statistical lines of each window of the lawful history of *seed*."""
    cont, plan = build(seed, case)
    return lines_from(cont, plan, case.windows, lag_days=case.lag_days, seed=seed)


def lines_from(
    cont: Continuation,
    plan: Any,
    windows: int,
    *,
    lag_days: int = 0,
    tick_days: int = 1,
    seed: int = 0,
) -> List[Tuple[StatLine, ...]]:
    """The lines of *windows* windows, each step seen when a verify sees it.

    An entity whose event waits for its record time is not advanced (``run._Stream.events_through``), so a step
    is seen on its own day or on the day the event before it is recorded, whichever is later. With a tick of
    *tick_days* the windows that hold no tick are not closed, as a verify does not close them.
    """
    states = {state.entity: state for state in horizon_states(cont, plan)}
    geometry = Geometry(
        LogicalKind.DATE,
        cont.horizon * DAY_MS,
        tick_days * DAY_MS,
        WEEK_MS,
        windows * 7 // tick_days,
    )
    book = StatBook("simulated", cont, states, geometry, len(names_of(cont)))
    lags = random.Random(seed)
    seen: List[Tuple[int, int, int, Any, Tuple[str, ...]]] = []
    for state in states.values():
        recorded, levels = 0, state.levels
        for order, step in enumerate(continue_entity(cont, state)):
            looked = max(step.start, recorded)
            if looked > geometry.last_instant:
                break
            recorded = max(recorded, step.start + (lags.randint(0, lag_days) if lag_days else 0))
            seen.append((looked, step.entity, order, (step, recorded), levels))
            levels = step.levels
    seen.sort(key=lambda item: item[:3])
    found: List[Tuple[StatLine, ...]] = []
    waits: Dict[int, int] = {}
    place = 0
    for window in range(1, windows + 1):
        bounds = geometry.bounds(window)
        if bounds is None:
            continue
        while place < len(seen) and seen[place][0] <= bounds[1]:
            _, entity, _, (step, recorded), before = seen[place]
            book.observe(step, before)
            waits[entity] = recorded
            place += 1
        waiting = {entity for entity, recorded in waits.items() if recorded > bounds[1]}
        found.append(book.close(window, waiting=waiting))
    return found
