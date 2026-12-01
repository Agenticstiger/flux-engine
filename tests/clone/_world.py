# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A small memberships history to continue: the entry, its layout and its tracked columns' draws.

``world`` builds a :class:`World` the way ``tests/kernel2/test_history_vectors.py`` builds a layout:
a hand-made :class:`~flux_engine.seam.history.HistoryEntry`, laid out by
:func:`~flux_engine.generator.history.plan_history`. No contract and no bundle are read, so the
tests of the continuation run in milliseconds.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any, Dict, Optional, Tuple

from flux_engine.clone import (
    Continuation,
    ContinuationBlock,
    ContinuedHistory,
    EntityAtHorizon,
    continuation_for,
)
from flux_engine.core import kernel2
from flux_engine.core.seedtree import SeedTreeRoot, derive_root
from flux_engine.generator import history
from flux_engine.generator.history import HistoryPlan, TrackedSpec, plan_history, tracked_spec
from flux_engine.seam.contract import LogicalKind
from flux_engine.seam.counts import ChildShape
from flux_engine.seam.history import Histogram, HistoryEnd, HistoryEntry, HistoryTracked

SIM = "s"
EXPOSE = "membership_version"
EVENTS = "membership_change"
SEAM = hashlib.sha256(b"clone continuation tests: H").digest()
SEED = 20261130
DAY_MS = 86_400_000

#: Three plans a membership moves between, and two ways it is billed.
PLAN = HistoryTracked(
    "plan",
    (
        ("basic", (("pro", "0.6"), ("team", "0.4"))),
        ("pro", (("basic", "0.5"), ("team", "0.5"))),
        ("team", (("basic", "0.5"), ("pro", "0.5"))),
    ),
)
BILLING = HistoryTracked(
    "billing",
    (
        ("annual", (("monthly", "0.5"), ("quarterly", "0.5"))),
        ("monthly", (("quarterly", "0.7"), ("annual", "0.3"))),
        ("quarterly", (("monthly", "0.5"), ("annual", "0.5"))),
    ),
)
OWN_PLAN = {"basic": Decimal("0.5"), "pro": Decimal("0.3"), "team": Decimal("0.2")}
OWN_BILLING = {"monthly": Decimal("0.5"), "quarterly": Decimal("0.3"), "annual": Decimal("0.2")}
LENGTH = Histogram(("30", "90", "365"), ("0.4", "0.6"))
REASONS = ChildShape("levels", ("plan", "billing"), ("0.7", "0.3"))
CANCEL = HistoryEnd("finalVersion", "0.2", "status", "cancelled")
CLOSE = HistoryEnd("closeLast", "0.2")


def root() -> SeedTreeRoot:
    return derive_root(SEAM, SEED, seed_tree_version=kernel2.SEED_TREE_VERSION)


@dataclass(frozen=True)
class World:
    """One planned history and what a continuation of it reads."""

    root: SeedTreeRoot
    entry: HistoryEntry
    kind: LogicalKind
    plan: HistoryPlan
    specs: Tuple[TrackedSpec, ...]

    def continuation(
        self, rule: Optional[ContinuedHistory] = None, block: Optional[ContinuationBlock] = None
    ) -> Continuation:
        """The continuation under *rule*, bound to *block*'s digest, or to a block holding just *rule*."""
        held = (
            block
            if block is not None
            else ContinuationBlock(histories=() if rule is None else (rule,))
        )
        return continuation_for(
            self.root,
            SIM,
            EXPOSE,
            self.entry,
            kind=self.kind,
            specs=self.specs,
            rule=rule,
            block=held.digest(),
        )


def entry_of(kind: str = "DATE", **changes: Any) -> HistoryEntry:
    """The memberships history over 2023 to 2024, with the declared pieces in *changes* replaced."""
    until = "2024-12-31" if kind == "DATE" else "2024-12-31T00:00:00Z"
    base = HistoryEntry(
        emit=EXPOSE,
        entities=40,
        length=LENGTH,
        until=until,
        tracked=(PLAN, BILLING),
        reasons=REASONS,
        untracked="0.25",
        end=CANCEL,
        versions=ChildShape("levels", ("1", "2", "4"), ("0.3", "0.4", "0.3")),
    )
    return replace(base, **changes)


def world(kind: str = "DATE", rows: int = 120, entities: int = 40, **changes: Any) -> World:
    """A planned history of *entities* memberships over *rows* versions, under the shared root."""
    history.clear_chains()
    entry = replace(entry_of(kind, **changes), entities=entities)
    logical = LogicalKind.DATE if kind == "DATE" else LogicalKind.TIMESTAMP
    laid = plan_history(
        root(),
        SIM,
        EXPOSE,
        entry,
        kind=logical,
        rows=rows,
        entities=entities,
        time_bounds={"start": "2023-01-01T00:00:00Z", "end": "2099-01-01T00:00:00Z"},
    )
    specs = tuple(
        tracked_spec(held, own)
        for held, own in zip(entry.tracked, (OWN_PLAN, OWN_BILLING), strict=False)
    )
    specs = specs[: len(entry.tracked)]
    return World(root(), entry, logical, laid, specs)


def spec_of(held: World) -> Dict[str, Any]:
    """The declared history as the plain dictionary ``tests/clone/_reference.py`` reads."""
    entry = held.entry
    length: Dict[str, Any] = {
        "bins": list(entry.length.edges),
        "binWeights": list(entry.length.weights),
    }
    if entry.length.closed is not None:
        length["closed"] = entry.length.closed
    return {
        "kind": held.kind.value,
        "until": held.plan.until,
        "length": length,
        "tracked": [
            {
                "column": tracked.column,
                "transitions": {level: dict(row) for level, row in tracked.transitions},
            }
            for tracked in entry.tracked
        ],
        "reasons": (
            None
            if entry.reasons is None
            else {"levels": list(entry.reasons.values), "levelWeights": list(entry.reasons.weights)}
        ),
        "untracked": entry.untracked,
        "end": (
            None
            if entry.end is None
            else {"mode": entry.end.mode, "column": entry.end.column, "value": entry.end.value}
        ),
        "chain": entry.chain,
    }


def state_of(found: EntityAtHorizon) -> Dict[str, Any]:
    return {
        "entity": found.entity,
        "version": found.version,
        "start": found.start,
        "levels": list(found.levels),
    }
