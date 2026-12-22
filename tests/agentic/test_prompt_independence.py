# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Prompts say nothing of a bundle's rows and rates, whatever is answered (ADR 0044 section 8, threat row M2).

A canary finds a number written into a prompt. It does not find one that can be worked out: the kernel's
verdict on an answer depends on the bundle, so a prompt that states what an earlier answer changed
lets whoever answers read the bundle one proposal at a time. Here two bundles that differ in one
statistic get the same hostile answers and the same counts over several cadences. The kernel must
decide them differently, or the test shows nothing, and every prompt must be the same bytes.
"""

from __future__ import annotations

import dataclasses
import os
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Tuple

import pytest

if not os.environ.get("FLUX_AGENTIC_INSTALLED"):
    pytest.importorskip("flux_engine_agentic")

from flux_engine.clone import ContinuedHistory, Hazard  # noqa: E402
from flux_engine.clone import entries as entries_mod  # noqa: E402
from flux_engine.clone.entries import EntryBook  # noqa: E402
from flux_engine.clone.proposals import JudgingBook, TickKernel  # noqa: E402
from flux_engine.seam.dates import ExponentialDeclaration  # noqa: E402
from flux_engine_agentic.driver import SkillDriver  # noqa: E402
from flux_engine_agentic.runner import Runner  # noqa: E402
from flux_engine_agentic.skills import archetype_skill, scenario_skill  # noqa: E402
from tests.agentic._scenario import Scripted  # noqa: E402
from tests.agentic._skills import MODEL, PIN  # noqa: E402
from tests.clone._world import EXPOSE, world  # noqa: E402
from tests.clone.test_law import OPEN, _book  # noqa: E402

ROW = f"{EXPOSE}.transitions.plan"
HAZARD = f"{EXPOSE}.end.hazardPerYear"
CADENCES = 8

Answer = Callable[[str, Dict[str, Any], int, int], Any]


def _with(row: Dict[str, str], per_year: str = "0.5") -> EntryBook:
    """The memberships on a millisecond chain, *row* the row ``basic`` leaves by, *per_year* its hazard."""
    rule = ContinuedHistory(
        emit=EXPOSE, dwell=ExponentialDeclaration("60", "0.1"), end=Hazard(per_year=per_year)
    )
    cont = world("TIMESTAMP", rows=200, entities=60).continuation(rule)
    book = _book(cont, {key: OPEN[key] for key in (ROW, HAZARD)})
    held = book.parameters[ROW]
    rows = {**held.rows, "basic": {state: Fraction(weight) for state, weight in row.items()}}
    book.parameters[ROW] = dataclasses.replace(held, rows=rows)
    return book


class _Client(Scripted):
    """Keeps the bytes of each request, and says in *events* when it was asked."""

    def __init__(self, answer: Answer, events: List[str]) -> None:
        super().__init__(answer)
        self.bodies: List[bytes] = []
        self.events = events

    def call(self, request: Any, **options: Any) -> Any:
        self.events.append("asked")
        self.bodies.append(request.body)
        return super().call(request, **options)


def _stream(cont: Any) -> Any:
    """A stream with 60 entities at the levels of the two tracked columns, the same for every bundle."""
    levels = [
        (plan, billing)
        for plan in ("basic", "pro", "team")
        for billing in ("annual", "monthly", "quarterly", "annual")
    ]
    cursors = {
        entity: SimpleNamespace(
            steps=SimpleNamespace(ended=entity % 7 == 0, levels=levels[entity % len(levels)])
        )
        for entity in range(60)
    }
    return SimpleNamespace(
        expose_id="events", tracked=["plan", "billing"], cont=cont, cursors=cursors
    )


def _asked(
    book: EntryBook, answer: Answer, where: Path, monkeypatch: pytest.MonkeyPatch
) -> Tuple[List[bytes], List[bytes], List[str]]:
    """The bytes of every request two skills send over the cadences, the log they leave, and what happened in order.

    The driver, the runner and the outcome store are the real ones, and so is the kernel.
    """
    events: List[str] = []
    append = entries_mod.append_line

    def appended(path: Any, line: bytes) -> None:
        if Path(path).name == entries_mod.ENTRIES_FILE:
            events.append("entry")
        append(path, line)

    monkeypatch.setattr(entries_mod, "append_line", appended)
    where.mkdir()
    client = _Client(answer, events)
    driver = SkillDriver(
        runner=Runner(
            policy={"allowedModels": [PIN], "tokenBudget": 100_000},
            use_case="clone",
            purpose="propose entries",
            client=client,
        ),
        skills=[
            scenario_skill(every=1, token_budget=200, notes="a cold winter"),
            archetype_skill(every=1, token_budget=200, parameters=[ROW]),
        ],
        sim_id="s",
        model_pin=PIN,
        model=MODEL,
        window_ticks=CADENCES,
    )
    driver.bind(where)
    judging = JudgingBook(book)
    stream = _stream(book.parameters[ROW].cont)
    for tick in range(1, CADENCES + 1):
        events.append("tick")
        kernel = TickKernel(book, judging, [stream], tick, entries_mod.log_path(where))
        driver.before_tick(tick, kernel)
        kernel.finish()
    monkeypatch.undo()
    return client.bodies, book.lines(), events


def _one_target(name: str, node: Dict[str, Any], index: int, cadence: int) -> Any:
    """All the weight on one target, another at each cadence; every rate as it is."""
    if node["type"] == "integer":
        return 1000
    states = sorted(node["properties"])
    return {state: 1000 * (place == cadence % len(states)) for place, state in enumerate(states)}


def _halving(name: str, node: Dict[str, Any], index: int, cadence: int) -> Any:
    """A multiplier halved at each cadence, down to where the kernel can draw no more; every row even."""
    if node["type"] == "integer":
        return max(1, 128 >> cadence)
    return dict.fromkeys(node["properties"], 500)


@pytest.mark.parametrize(
    ("answer", "one", "other"),
    [
        (_one_target, ({"pro": "0.6", "team": "0.4"},), ({"pro": "0", "team": "1"},)),
        (_one_target, ({"pro": "0.6", "team": "0.4"},), ({"pro": "0.01", "team": "0.99"},)),
        (
            _halving,
            ({"pro": "0.6", "team": "0.4"}, "0.5"),
            ({"pro": "0.6", "team": "0.4"}, "0.0137"),
        ),
    ],
    ids=["the levels a row leaves to", "a row's weights", "a rate"],
)
def test_bundles_that_differ_in_a_statistic_are_asked_the_same_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: Answer, one: Any, other: Any
) -> None:
    left, left_log, events = _asked(_with(*one), answer, tmp_path / "left", monkeypatch)
    right, right_log, others = _asked(_with(*other), answer, tmp_path / "right", monkeypatch)
    assert left_log != right_log, "the kernel decided both alike: the answers tell nothing apart"
    assert len(left) == 2 * CADENCES and left == right
    # Both requests of a tick go out before an entry of the tick is written, in either bundle, so
    # when the second one comes says nothing of what was made of the first answer.
    for happened in (events, others):
        assert "entry" in happened
        for tick in " ".join(happened).split("tick")[1:]:
            assert tick.split()[:2] == ["asked"] * 2 and "asked" not in tick.split()[2:]
