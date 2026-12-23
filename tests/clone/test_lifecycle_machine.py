# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A living clone through any run of starts, pauses, crashes and resumes (ADR 0043 sections 1 and 4).

One clone is started, then Hypothesis chooses what happens to it, step after step: it is run on, it
is paused at a tick boundary, or a child process resumes it and is killed with ``SIGKILL`` at one
write point (the child and its points are those of ``test_checkpoint_crash``). After every step the
clone must be the clone of a run that was never interrupted, stopped at the tick it has reached: the
same head, the same tree on disk and, once a run has finished, nothing in the checkpoints' store but
the blobs the kept checkpoints cite. A crash may cost the tick in hand and never an earlier one.

The shape, a rule-based state machine that checks an invariant against a model after each rule, is
Hypothesis's (``hypothesis.stateful``); the crash and reopen against a record of what was committed
follows the crash test of RocksDB's stress test. The fixed write points and the seed are this
repository's.
"""

from __future__ import annotations

import itertools
import json
import os
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, List

import pytest
from hypothesis import HealthCheck, settings
from hypothesis import strategies as st
from hypothesis.stateful import (
    RuleBasedStateMachine,
    initialize,
    invariant,
    precondition,
    rule,
    run_state_machine_as_test,
)

from flux_engine.clone import clone_status, resume_clone, start_clone
from flux_engine.clone.directory import CloneDirectory
from tests.clone._recorded import Recorded, build
from tests.clone.test_checkpoint_crash import _CHILD, FSYNCS, START, _cited
from tests.clone.test_run import FakeClock

pytestmark = [
    pytest.mark.integration,
    pytest.mark.slow,
    pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="needs SIGKILL"),
]

#: The last tick any clone of this module reaches, and the ticks the crash child asks for.
LAST = 12
CHILD_TICKS = 4

#: Where the child can be killed, each with the nth time it gets there (ten places, as the crash test).
POINTS = [
    ("body", 1),
    ("body", 2),
    ("header", 1),
    ("header", 2),
    ("receipt-staged", 1),
    ("receipt", 1),
    ("receipt", 2),
    ("prune", 1),
    ("tick", 2),
    ("leaf", 3),
]


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Recorded:
    return build(tmp_path_factory.mktemp("recorded"))


@pytest.fixture(scope="module")
def heads(recorded: Recorded, tmp_path_factory: pytest.TempPathFactory) -> List[str]:
    """``heads[k]`` is the head of a clone of this bundle that was never interrupted, at tick *k*."""
    clone = tmp_path_factory.mktemp("honest") / "c"
    found = [
        "",
        str(
            start_clone(
                recorded.bundle,
                run_id=recorded.run_id,
                state_dir=recorded.state,
                clone_dir=clone,
                ticks=1,
            ).head
        ),
    ]
    for _ in range(LAST - 1):
        found.append(str(resume_clone(clone, ticks=1).head))
    return found


class Lifecycle(RuleBasedStateMachine):
    """The model is the tick the clone has committed; the heads are an uninterrupted run's."""

    def __init__(self, recorded: Recorded, heads: List[str], clone: Path) -> None:
        super().__init__()
        self.recorded = recorded
        self.heads = heads
        self.clone = clone
        self.tick = 0
        #: A kill has happened and no run has finished since: the store may hold an orphaned blob.
        self.killed = False

    @initialize(ticks=st.integers(1, 3))
    def start(self, ticks: int) -> None:
        report = start_clone(
            self.recorded.bundle,
            run_id=self.recorded.run_id,
            state_dir=self.recorded.state,
            clone_dir=self.clone,
            ticks=ticks,
        )
        assert report.tick == ticks and report.stopped == "ticks"
        self.tick = ticks

    @precondition(lambda self: self.tick < LAST)
    @rule(ticks=st.integers(1, 3))
    def run_on(self, ticks: int) -> None:
        ticks = min(ticks, LAST - self.tick)
        report = resume_clone(self.clone, ticks=ticks)
        assert report.tick == self.tick + ticks and report.stopped == "ticks"
        self.tick += ticks
        self.killed = False

    @precondition(lambda self: self.tick + 2 <= LAST)
    @rule(ticks=st.integers(2, 3))
    def pause(self, ticks: int) -> None:
        # A pause is a stop at a tick boundary: the clock sets the stop flag at its first sleep, and
        # the run commits the tick in hand and ends, having been asked for more.
        stop = threading.Event()
        report = resume_clone(
            self.clone,
            ticks=min(ticks, LAST - self.tick),
            pace="x1",
            clock=FakeClock(on_sleep=stop.set).clock(),
            stop=stop,
        )
        assert report.stopped == "signal" and report.tick == self.tick + 1
        self.tick += 1
        self.killed = False

    @rule()
    def look(self) -> None:
        # Always applicable, so an example that reaches the last tick has a step to take: Hypothesis
        # refuses a machine none of whose rules can run. A read leaves the clone as it is.
        before = clone_status(self.clone)
        assert before.tick == self.tick and str(before.head) == self.heads[self.tick]

    @precondition(lambda self: self.tick + CHILD_TICKS <= LAST)
    @rule(where=st.sampled_from(POINTS))
    def kill_at_a_write_point(self, where: Any) -> None:
        self._kill(*where)

    @precondition(lambda self: self.tick + CHILD_TICKS <= LAST)
    @rule(nth=st.integers(START + 1, FSYNCS))
    def kill_at_an_fsync(self, nth: int) -> None:
        # In a tick or its checkpoint: past the child's start, where the crash test kills too. That
        # test also holds the two bounds to where the child's ticks are.
        self._kill("fsync", nth)

    def _kill(self, point: str, nth: int) -> None:
        done = subprocess.run(
            [
                sys.executable,
                "-c",
                _CHILD,
                json.dumps({"clone": str(self.clone), "point": point, "nth": nth}),
            ],
            capture_output=True,
            timeout=600,
            env={**os.environ, "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"},
        )
        assert done.returncode in (0, -signal.SIGKILL), done.stderr.decode(errors="replace")[-2000:]
        reached = clone_status(self.clone).tick
        # The tick in hand can be lost; a tick the clone had committed before the run cannot.
        assert self.tick <= reached <= self.tick + CHILD_TICKS, (point, nth)
        if done.returncode == 0:
            assert reached == self.tick + CHILD_TICKS, (point, nth)
        self.tick = reached
        self.killed = done.returncode != 0

    @invariant()
    def the_clone_is_the_uninterrupted_clone_at_its_tick(self) -> None:
        status = clone_status(self.clone)
        assert status.tick == self.tick
        assert str(status.head) == self.heads[self.tick]
        if self.killed:
            return
        with CloneDirectory.open(self.clone) as reader:
            assert reader.check() == self.heads[self.tick]
        blobs = self.clone / "checkpoints" / "blobs" / "sha256"
        assert set(os.listdir(blobs)) == _cited(self.clone)


def test_a_clone_lives_through_any_run_of_pauses_crashes_and_resumes(
    recorded: Recorded, heads: List[str], tmp_path: Path
) -> None:
    made = itertools.count()

    def machine() -> Lifecycle:
        return Lifecycle(recorded, heads, tmp_path / f"m{next(made)}")

    # Seeded, as the crash test is: the same runs on every machine, and no example database to keep.
    run_state_machine_as_test(
        machine,
        settings=settings(
            max_examples=8,
            stateful_step_count=8,
            deadline=None,
            derandomize=True,
            database=None,
            suppress_health_check=list(HealthCheck),
        ),
    )
