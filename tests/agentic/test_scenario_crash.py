# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``kill -9`` between a model's outcome, the entries it yields and the leaf that binds them (ADR 0044 section 4).

The order is: the outcome of every call of the cadence is stored and synced, the entries they yield are
appended to the entries log and synced, then the tick is made and its leaf bound. A child process resumes a clone whose
model changes its answers each cadence, so every cadence after the first appends nine entries, and kills itself with
``SIGKILL`` at one point:

* after the nth outcome: between the two outcomes of a cadence for an odd n, and for an even one
  with both stored and no entry written;
* before the nth append: the outcomes are stored, the entry is not;
* half-way through the nth append: the log ends in a part of a line;
* after the nth append: the entry is written and synced, the tick is not made;
* before the leaf of tick n: every entry of the tick is written and the leaf does not bind them.

The parent resumes, by default and from genesis, and checks what each must give: the same head and
the same ``entries.ndjson`` bytes as a clone nothing interrupted, so no entry is appended twice and
none is lost, a replay with no model gives that head, and the model was asked only the calls that
had no stored outcome.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

if not os.environ.get("FLUX_AGENTIC_INSTALLED"):
    pytest.importorskip("flux_engine_agentic")

from flux_engine.clone import clone_status, replay_clone, resume_clone, start_clone  # noqa: E402
from flux_engine.clone.directory import CloneDirectory  # noqa: E402
from flux_engine.clone.entries import ENTRIES_FILE  # noqa: E402
from flux_engine.clone.run import add_entry  # noqa: E402
from flux_engine.core.errors import FluxError  # noqa: E402
from flux_engine_agentic.outcomes import OutcomeStore  # noqa: E402
from tests.agentic._scenario import ROW, Scripted, drift, opened, skills_driver  # noqa: E402
from tests.clone._recorded import Recorded  # noqa: E402

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="needs SIGKILL"),
]

#: Calls are due at ticks 1, 4, 7 and 10. The model's first cadence changes only the rates (three entries) and each later one nine
#: (three rates and three rows of the scenario's, three rows of the archetype's), so 30 entries in all.
THROUGH = 10
START = 3

_CHILD = r"""
import json, os, signal, sys

args = json.loads(sys.argv[1])
point, nth = args["point"], args["nth"]
seen = [0]


def die():
    os.kill(os.getpid(), signal.SIGKILL)


from flux_engine import safeio
from flux_engine.clone import entries as entries_mod
from flux_engine.clone import leaf as leaf_mod
from flux_engine.clone import resume_clone
from tests.agentic._scenario import Scripted, drift, skills_driver

real_append = entries_mod.append_line
real_leaf = leaf_mod.tick_leaf

if point == "after-outcome":
    from flux_engine_agentic.outcomes import OutcomeStore

    real_record = OutcomeStore.record

    def record(self, *arguments, **options):
        found = real_record(self, *arguments, **options)
        seen[0] += 1
        if seen[0] == nth:
            die()
        return found

    OutcomeStore.record = record
elif point == "before-append":

    def append(path, line):
        seen[0] += 1
        if seen[0] == nth:
            die()
        real_append(path, line)

    entries_mod.append_line = append
elif point == "torn-append":

    def append(path, line):
        seen[0] += 1
        if seen[0] == nth:
            with safeio.open_append(path) as stream:
                stream.write(line[: len(line) // 2])
                stream.flush()
                os.fsync(stream.fileno())
            die()
        real_append(path, line)

    entries_mod.append_line = append
elif point == "after-append":

    def append(path, line):
        real_append(path, line)
        seen[0] += 1
        if seen[0] == nth:
            die()

    entries_mod.append_line = append
elif point in ("cut-before-rename", "cut-after-rename"):
    real_atomic = safeio.write_bytes_atomic

    def atomic(path, data, **options):
        if os.fsdecode(path).endswith("entries.ndjson"):
            if point == "cut-before-rename":
                die()
            found = real_atomic(path, data, **options)
            die()
            return found
        return real_atomic(path, data, **options)

    safeio.write_bytes_atomic = atomic
elif point == "before-leaf":

    def tick_leaf(*arguments, **options):
        # nth is the tick: a resume regenerates the ticks after its checkpoint first.
        if arguments[0] == nth:
            die()
        return real_leaf(*arguments, **options)

    leaf_mod.tick_leaf = tick_leaf
else:
    raise SystemExit("unknown point " + point)

resume_clone(
    args["clone"],
    from_genesis=args.get("genesis", False),
    ticks=%(through)d - args["committed"],
    agentic=skills_driver(Scripted(drift)),
)
""" % {"through": THROUGH}


recorded = pytest.fixture(scope="module", name="recorded")(opened)


@pytest.fixture(scope="module")
def reference(recorded: Recorded, tmp_path_factory: pytest.TempPathFactory) -> Dict[str, Any]:
    """The clone nothing interrupts: its head, its entries log and how many calls its model was asked."""
    where = tmp_path_factory.mktemp("reference") / "c"
    client = Scripted(drift)
    start_clone(
        recorded.bundle,
        run_id=recorded.run_id,
        state_dir=recorded.state,
        clone_dir=where,
        ticks=START,
        agentic=skills_driver(client),
    )
    report = resume_clone(where, ticks=THROUGH - START, agentic=skills_driver(client))
    log = (where / ENTRIES_FILE).read_bytes()
    assert report.tick == THROUGH and log.count(b"\n") == 30
    return {"head": report.head, "log": log, "asked": len(client.asked)}


def _kill(clone: Path, point: str, nth: int, *, genesis: bool = False) -> None:
    """Resume *clone* in a child that kills itself at *point*, and check that it did."""
    arguments = {
        "clone": str(clone),
        "point": point,
        "nth": nth,
        "genesis": genesis,
        "committed": clone_status(clone).tick,
    }
    killed = subprocess.run(
        [sys.executable, "-c", _CHILD, json.dumps(arguments)],
        capture_output=True,
        timeout=600,
        env={**os.environ, "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"},
    )
    assert killed.returncode == -signal.SIGKILL, killed.stderr.decode(errors="replace")[-2000:]


def _crash(recorded: Recorded, where: Path, point: str, nth: int) -> Path:
    clone = where / "c"
    start_clone(
        recorded.bundle,
        run_id=recorded.run_id,
        state_dir=recorded.state,
        clone_dir=clone,
        ticks=START,
        agentic=skills_driver(Scripted(drift)),
    )
    _kill(clone, point, nth)
    return clone


def _replays(recorded: Recorded, clone: Path, head: str) -> bool:
    return (
        replay_clone(
            recorded.bundle,
            run_id=recorded.run_id,
            state_dir=recorded.state,
            through=THROUGH,
            assert_head=head,
            entries=clone / ENTRIES_FILE,
            agentic=skills_driver(None, store=OutcomeStore.open(clone, writer=False)),
        )
        == head
    )


@pytest.mark.parametrize(
    ("point", "nth"),
    [
        ("after-outcome", 1),
        ("after-outcome", 2),
        ("after-outcome", 3),
        ("before-append", 1),
        ("before-append", 5),
        ("before-append", 10),
        ("torn-append", 1),
        ("torn-append", 7),
        ("after-append", 4),
        ("after-append", 9),
        ("after-append", 18),
        ("before-leaf", 4),
        ("before-leaf", 7),
    ],
)
@pytest.mark.parametrize("from_genesis", [False, True])
def test_a_kill_between_an_outcome_its_entries_and_the_leaf_resumes_to_the_same_head_and_log(
    recorded: Recorded,
    reference: Dict[str, Any],
    tmp_path: Path,
    point: str,
    nth: int,
    from_genesis: bool,
) -> None:
    clone = _crash(recorded, tmp_path, point, nth)
    log = (clone / ENTRIES_FILE).read_bytes()
    if point == "torn-append":
        assert not log.endswith(b"\n"), "the child left a whole log: the point is not torn"
    committed = clone_status(clone).tick
    indexed = len(OutcomeStore.open(clone, writer=False).outcomes())
    if point == "after-outcome":
        # Tick 1 stored two outcomes and three entries; ticks 4 and 7 each add two and then nine.
        assert indexed == 2 + nth and log.count(b"\n") == (3 if nth <= 2 else 12)
    client = Scripted(drift)
    report = resume_clone(
        clone,
        from_genesis=from_genesis,
        ticks=THROUGH - committed,
        agentic=skills_driver(client),
    )
    assert report.tick == THROUGH, (point, nth)
    assert report.head == reference["head"], (point, nth)
    assert (clone / ENTRIES_FILE).read_bytes() == reference["log"], (point, nth)
    # Nothing was asked that the clone had stored, unless the resume came from genesis, which keeps
    # no outcome that a committed leaf does not bind.
    store = OutcomeStore.open(clone, writer=False)
    assert len(store.outcomes()) == 8
    if not from_genesis:
        assert len(client.asked) == 8 - indexed, (point, nth)
    assert _replays(recorded, clone, report.head)


def test_a_resume_that_finds_every_entry_written_and_no_tick_made_appends_nothing(
    recorded: Recorded, reference: Dict[str, Any], tmp_path: Path
) -> None:
    # Killed before the leaf of tick 4: its nine entries are in the log, synced, and its tick is not made.
    clone = _crash(recorded, tmp_path, "before-leaf", 4)
    before = (clone / ENTRIES_FILE).read_bytes()
    assert before.count(b"\n") == 12 and clone_status(clone).tick == 3
    report = resume_clone(clone, ticks=1, agentic=skills_driver(Scripted(drift)))
    assert report.tick == 4
    assert (clone / ENTRIES_FILE).read_bytes() == before


def test_a_person_entry_after_a_model_entry_no_leaf_binds_is_kept_by_a_resume_and_refuses_genesis(
    recorded: Recorded, tmp_path: Path
) -> None:
    clone = _crash(recorded, tmp_path, "before-leaf", 4)
    # The person adds an entry for tick 4, after the nine of a model that tick 4 does not bind yet.
    report = add_entry(clone, ROW, {"model": "van"}, {"sedan": 400_000, "truck": 600_000})
    assert report.verdict.accepted and report.from_tick == 4
    with CloneDirectory.open(clone) as directory:
        committed = directory.committed_tick()
    assert committed == 3
    with pytest.raises(FluxError) as caught:
        resume_clone(clone, from_genesis=True, ticks=1, agentic=skills_driver(Scripted(drift)))
    assert caught.value.code.code == "FLX-4123"
    assert "renumbering" in caught.value.detail
    # Nothing was cut or written: a resume that is not from genesis still takes the log as it is.
    assert (clone / ENTRIES_FILE).read_bytes().count(b"\n") == 13
    resumed = resume_clone(clone, ticks=2, agentic=skills_driver(Scripted(drift)))
    assert resumed.tick == 5
    assert (clone / ENTRIES_FILE).read_bytes().count(b"\n") == 13


@pytest.mark.parametrize("appended", [1, 5])
def test_a_person_entry_between_two_entries_of_a_model_is_kept_and_replays(
    recorded: Recorded, tmp_path: Path, appended: int
) -> None:
    # Killed after the model's first entries of tick 4; the person's entry takes the next place in the log.
    clone = _crash(recorded, tmp_path, "after-append", appended)
    report = add_entry(clone, ROW, {"model": "van"}, {"sedan": 400_000, "truck": 600_000})
    assert report.verdict.accepted and report.from_tick == 4
    resumed = resume_clone(clone, ticks=THROUGH - 3, agentic=skills_driver(Scripted(drift)))
    assert resumed.tick == THROUGH
    entries = [json.loads(line) for line in (clone / ENTRIES_FILE).read_bytes().splitlines()]
    authors = [entry["author"] for entry in entries if entry["from"] == 4]
    assert authors.index("person") == appended and len(authors) == 10
    assert _replays(recorded, clone, resumed.head)
    again = resume_clone(clone, from_genesis=True, ticks=0, agentic=skills_driver(Scripted(drift)))
    assert again.head == resumed.head


# -- the cut of resume --from genesis -------------------------------------------------------------------


@pytest.mark.parametrize("point", ["cut-before-rename", "cut-after-rename"])
def test_a_kill_during_the_cut_leaves_the_old_log_or_the_new_one_and_resumes_to_the_same_head(
    recorded: Recorded, reference: Dict[str, Any], tmp_path: Path, point: str
) -> None:
    # Killed before the leaf of tick 7: its nine entries are in the log and no leaf binds them.
    clone = _crash(recorded, tmp_path, "before-leaf", 7)
    committed = clone_status(clone).tick
    assert committed == 6
    old = (clone / ENTRIES_FILE).read_bytes()
    assert old.count(b"\n") == 21
    new = b"".join(line + b"\n" for line in old.splitlines()[:12])
    # The first resume, from genesis, is killed while it cuts the log: the log is whole, the old or the new.
    _kill(clone, point, 1, genesis=True)
    assert (clone / ENTRIES_FILE).read_bytes() == (old if point == "cut-before-rename" else new)
    report = resume_clone(
        clone, from_genesis=True, ticks=THROUGH - committed, agentic=skills_driver(Scripted(drift))
    )
    assert report.head == reference["head"]
    assert (clone / ENTRIES_FILE).read_bytes() == reference["log"]
    assert _replays(recorded, clone, report.head)


def test_a_resume_from_genesis_that_is_refused_for_its_outcomes_cuts_nothing(
    recorded: Recorded, tmp_path: Path
) -> None:
    # Tick 7's entries and outcomes are bound by no leaf, and the index has lost a bound outcome.
    clone = _crash(recorded, tmp_path, "before-leaf", 7)
    index = OutcomeStore.open(clone, writer=False).index_path
    lines = index.read_bytes().splitlines(keepends=True)
    assert len(lines) == 6
    index.write_bytes(b"".join(lines[1:]))
    before = ((clone / ENTRIES_FILE).read_bytes(), index.read_bytes())
    with pytest.raises(FluxError) as caught:
        resume_clone(clone, from_genesis=True, ticks=1, agentic=skills_driver(Scripted(drift)))
    assert caught.value.code.code == "FLX-4120"
    assert ((clone / ENTRIES_FILE).read_bytes(), index.read_bytes()) == before


class _Spy:
    """Records the lines of each ``write_lines`` of the entries log, which is what a cut writes."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from flux_engine.clone import entries as entries_mod

        self.written: List[List[bytes]] = []
        real = entries_mod.write_lines

        def spy(path: Any, lines: Any) -> None:
            self.written.append(list(lines))
            real(path, lines)

        monkeypatch.setattr(entries_mod, "write_lines", spy)


def test_the_cut_removes_only_the_lines_of_a_model_past_the_last_bound_tick_and_only_from_genesis(
    recorded: Recorded, reference: Dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone = _crash(recorded, tmp_path, "before-leaf", 7)
    lines = (clone / ENTRIES_FILE).read_bytes().splitlines()
    assert len(lines) == 21 and clone_status(clone).tick == 6
    bound = [line for line in lines if json.loads(line)["from"] <= 6]
    assert bound == lines[:12]
    spy = _Spy(monkeypatch)
    # A resume that is not from genesis, and a replay, never shorten the log.
    resume_clone(clone, ticks=0, agentic=skills_driver(Scripted(drift)))
    assert spy.written == [] and (clone / ENTRIES_FILE).read_bytes().splitlines() == lines
    # From genesis, exactly the nine lines of tick 7 go, and every bound line stays as it was.
    resume_clone(clone, from_genesis=True, ticks=0, agentic=skills_driver(Scripted(drift)))
    assert spy.written == [bound]
    assert (clone / ENTRIES_FILE).read_bytes().splitlines() == bound
    # Nothing past the last bound tick is left to cut: a later resume from genesis writes no log.
    report = resume_clone(
        clone, from_genesis=True, ticks=THROUGH - 6, agentic=skills_driver(Scripted(drift))
    )
    assert spy.written == [bound]
    assert report.head == reference["head"]
    assert (clone / ENTRIES_FILE).read_bytes() == reference["log"]
    assert _replays(recorded, clone, report.head)
    assert spy.written == [bound]


def test_a_person_entry_before_the_models_unbound_lines_stays(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The person's entry for tick 4 is added before tick 4 is asked, so it comes before the model's.
    clone = tmp_path / "c"
    start_clone(
        recorded.bundle,
        run_id=recorded.run_id,
        state_dir=recorded.state,
        clone_dir=clone,
        ticks=START,
        agentic=skills_driver(Scripted(drift)),
    )
    report = add_entry(clone, ROW, {"model": "van"}, {"sedan": 400_000, "truck": 600_000})
    assert report.verdict.accepted
    _kill(clone, "before-leaf", 4)
    lines = (clone / ENTRIES_FILE).read_bytes().splitlines()
    assert [json.loads(line)["author"] for line in lines[3:5]] == ["person", "scenario"]
    spy = _Spy(monkeypatch)
    resume_clone(clone, from_genesis=True, ticks=1, agentic=skills_driver(Scripted(drift)))
    assert spy.written == [lines[:4]]
    assert (clone / ENTRIES_FILE).read_bytes().splitlines()[:4] == lines[:4]
