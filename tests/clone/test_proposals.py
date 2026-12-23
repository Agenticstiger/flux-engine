# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The kernel a clone lends its skills for one tick, over a log and no clone (ADR 0044 section 4).

Built on the hand-made memberships history of ``tests/clone/_world.py`` as ``test_law.py`` is, with no
bundle, no model and no stream: what is tested is which book each proposal is judged on when the log
holds entries already, and what a walk along a long log costs.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import pytest

from flux_engine.clone import entries as entries_mod
from flux_engine.clone import proposals
from flux_engine.clone.continuation import EXPECTED_STEPS_UNDER_ENTRY
from flux_engine.clone.directory import CloneDirectoryError
from flux_engine.clone.entries import EntryBook
from flux_engine.clone.proposals import JudgingBook, TickKernel
from flux_engine.core.errors import FluxError
from tests.clone._world import EXPOSE
from tests.clone.test_law import _book, _cont

RATE = f"{EXPOSE}.dwell.rate"
#: A rate at the top of its range diverges 1.0986 nats: with klPerWindow 2 one group fits and not two.
TOP = 3000

Proposal = Tuple[str, int]


def _run(
    book: EntryBook,
    judging: JudgingBook,
    tick: int,
    proposals_: Sequence[Proposal],
    log: Optional[Path] = None,
) -> List[str]:
    """Propose each ``(plan, value)`` at *tick* as a scenario does, and give the statuses."""
    kernel = TickKernel(book, judging, (), tick, log)
    kernel.parameters()
    found = [
        kernel.propose("scenario", RATE, {"plan": plan}, value).status for plan, value in proposals_
    ]
    kernel.finish()
    return found


def _again(book: EntryBook) -> EntryBook:
    """The log of *book* read into a new book, as a replay reads it."""
    fresh = _book(_cont())
    assert fresh.load(book.lines()) == []
    return fresh


def _person(book: EntryBook, plan: str, value: int, tick: int) -> None:
    verdict = book.propose(RATE, {"plan": plan}, value, tick=tick)
    assert verdict.entry is not None
    book.record(verdict.entry)


def _replays(book: EntryBook, ticks: Dict[int, Tuple[Sequence[Proposal], List[str]]]) -> None:
    fresh = _again(book)
    judging = JudgingBook(fresh)
    for tick, (given, statuses) in sorted(ticks.items()):
        assert _run(fresh, judging, tick, given) == statuses, tick
    assert fresh.lines() == book.lines()


def test_a_refused_proposal_is_judged_before_the_entries_of_later_ticks(tmp_path: Path) -> None:
    book, log = _book(_cont()), tmp_path / "entries.ndjson"
    judging = JudgingBook(book)
    ticks: Dict[int, Tuple[Sequence[Proposal], List[str]]] = {
        1: ([("basic", TOP), ("pro", TOP)], ["accepted", "refused"]),
        2: ([("pro", TOP), ("team", TOP)], ["refused", "refused"]),
        3: ([("basic", 1100), ("pro", TOP)], ["accepted", "accepted"]),
    }
    for tick, (given, statuses) in ticks.items():
        assert _run(book, judging, tick, given, log) == statuses
    # On the whole log the refusals of ticks 1 and 2 would have fitted: only the cut refuses them.
    assert log.read_bytes().splitlines() == book.lines() and len(book) == 3
    _replays(book, ticks)


def test_a_persons_entry_between_two_of_a_models_is_before_the_second(tmp_path: Path) -> None:
    book, log = _book(_cont()), tmp_path / "entries.ndjson"
    given = [("basic", TOP), ("pro", TOP), ("team", 1100)]
    # Cut off after the model's first entry; a person then gives the rate back.
    kernel = TickKernel(book, JudgingBook(book), (), 1, log)
    assert kernel.propose("scenario", RATE, {"plan": "basic"}, TOP).status == "accepted"
    _person(book, "basic", 1000, 1)
    # The resume judges the second with the person's entry in the log, and so does a replay.
    assert _run(book, JudgingBook(book), 1, given, log) == ["accepted"] * 3
    assert [entry.author for entry in book.entries] == ["scenario", "person"] + ["scenario"] * 2
    _replays(book, {1: (given, ["accepted"] * 3)})


def test_a_models_rate_past_the_step_cap_is_refused_and_replays_so(tmp_path: Path) -> None:
    window = EXPECTED_STEPS_UNDER_ENTRY * 60 // 2
    book, log = _book(_cont(), window=window), tmp_path / "entries.ndjson"
    given = [("basic", TOP), ("pro", 2000)]
    assert _run(book, JudgingBook(book), 1, given, log) == ["refused", "accepted"]
    assert entries_mod.read_lines(log) == book.lines() and len(book) == 1
    fresh = _book(_cont(), window=window)
    assert fresh.load(book.lines()) == []
    # The book as it stood before the entry judges it over the same window.
    assert _run(fresh, JudgingBook(fresh), 1, given) == ["refused", "accepted"]


def test_a_models_rate_an_earlier_version_took_is_made_again_as_it_was(tmp_path: Path) -> None:
    """The log holds the entry, so the tick that made it is made again and the clone still resumes."""
    book, log = _book(_cont()), tmp_path / "entries.ndjson"
    assert _run(book, JudgingBook(book), 1, [("basic", TOP)], log) == ["accepted"]
    fresh = _book(_cont(), window=EXPECTED_STEPS_UNDER_ENTRY * 60 // 2)
    assert fresh.load(book.lines()) == []
    assert _run(fresh, JudgingBook(fresh), 1, [("basic", TOP)]) == ["accepted"]
    assert _run(fresh, JudgingBook(fresh), 2, [("basic", TOP)]) == ["refused"]


def _bold(held: EntryBook, walk: JudgingBook, tick: int, path: Optional[Path]) -> Any:
    """What a model is told at *tick* of a row far past its caps, which is pulled back."""
    kernel = TickKernel(held, walk, (), tick, path)
    row = {"pro": 999_999, "team": 1}
    decision = kernel.propose("archetype", f"{EXPOSE}.transitions.plan", {"plan": "basic"}, row)
    kernel.finish()
    return decision


def test_a_models_row_an_earlier_version_took_is_made_again_as_it_was(tmp_path: Path) -> None:
    """A row the log holds, and the same answer of a later cadence, which wrote no line."""
    book, log = _book(_cont()), tmp_path / "entries.ndjson"

    judging = JudgingBook(book)
    made = [_bold(book, judging, tick, log) for tick in (1, 2, 3)]
    assert [item.entry is None for item in made] == [False, True, True]
    narrow = _book(_cont(), window=EXPECTED_STEPS_UNDER_ENTRY * 60 + 1)
    assert narrow.load(book.lines()) == []
    walk = JudgingBook(narrow)
    assert [_bold(narrow, walk, tick, None) for tick in (1, 2, 3)] == made
    # A new one is refused.
    fresh = _book(_cont(), window=EXPECTED_STEPS_UNDER_ENTRY * 60 + 1)
    assert _bold(fresh, JudgingBook(fresh), 1, tmp_path / "new.ndjson").status == "refused"
    assert not (tmp_path / "new.ndjson").exists()


def test_an_entry_the_log_lacks_is_refused_and_never_written(tmp_path: Path) -> None:
    book, log = _book(_cont()), tmp_path / "entries.ndjson"
    judging = JudgingBook(book)
    _run(book, judging, 1, [("basic", 1100)], log)
    _run(book, judging, 2, [("basic", 1200)], log)
    held = log.read_bytes()
    # The tick has a later one in the log: not even a writer gives it another entry.
    for writer in (None, log):
        for tick in (1, 2):
            fresh = _again(book)
            if writer is not None and tick == 2:
                continue
            with pytest.raises(FluxError) as caught:
                _run(
                    fresh,
                    JudgingBook(fresh),
                    tick,
                    [("basic", 1000 + 100 * tick), ("pro", 1300)],
                    writer,
                )
            assert caught.value.code.code == "FLX-4123"
            assert fresh.lines() == book.lines() and log.read_bytes() == held


def test_a_log_that_cannot_be_written_is_the_directorys_error(tmp_path: Path) -> None:
    book, log = _book(_cont()), tmp_path / "entries.ndjson"
    log.mkdir()
    with pytest.raises(CloneDirectoryError, match="entries log cannot be written"):
        _run(book, JudgingBook(book), 1, [("basic", 1100)], log)
    assert len(book) == 0


def test_a_row_that_comes_back_to_the_one_in_force_is_written_once(tmp_path: Path) -> None:
    book, log = _book(_cont()), tmp_path / "entries.ndjson"
    judging = JudgingBook(book)

    # Over its cap at every cadence, and pulled back to the same row: one line, not one a cadence.
    first, *later = [_bold(book, judging, tick, log) for tick in range(1, 6)]
    assert first.status == "pulledBack" and first.entry is not None
    assert {(item.status, item.entry) for item in later} == {("pulledBack", None)}
    assert "in force already" in later[0].reason and len(book) == 1
    fresh = _again(book)
    walk = JudgingBook(fresh)
    assert [_bold(fresh, walk, tick, None) for tick in range(1, 6)] == [first, *later]


def test_a_value_the_scenario_keeps_is_not_replaced_by_an_archetype_at_the_same_tick(
    tmp_path: Path,
) -> None:
    book, log = _book(_cont()), tmp_path / "entries.ndjson"
    group = {"plan": "basic"}
    for tick, keeper, other, status in (
        (1, "scenario", "archetype", "refused"),
        (2, "archetype", "scenario", "accepted"),
        (3, "scenario", "scenario", "accepted"),
    ):
        kernel = TickKernel(book, JudgingBook(book), (), tick, log)
        kernel.keep(keeper, RATE, group)
        decision = kernel.propose(other, RATE, group, 1100 + tick)
        assert decision.status == status, tick
        # Another group is not kept.
        assert kernel.propose(other, RATE, {"plan": "pro"}, 1100 + tick).status == "accepted"
    assert [(entry.from_tick, entry.author) for entry in book.entries] == [
        (1, "archetype"),
        (2, "scenario"),
        (2, "scenario"),
        (3, "scenario"),
        (3, "scenario"),
    ]


@pytest.mark.parametrize(("short", "status"), [(0, "accepted"), (1, "refused")])
def test_the_last_byte_the_log_may_hold_is_taken_and_no_more(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, short: int, status: str
) -> None:
    book, log = _book(_cont()), tmp_path / "entries.ndjson"
    judging = JudgingBook(book)
    _run(book, judging, 1, [("basic", 1100)], log)
    # The second line is as long as the first: its values, its seq and its tick have as many digits.
    whole = 2 * log.stat().st_size
    monkeypatch.setattr(entries_mod, "MAX_LOG_BYTES", whole - short)
    assert _run(book, judging, 2, [("basic", 1200)], log) == [status]
    assert log.stat().st_size == (whole if status == "accepted" else whole // 2)
    assert entries_mod.read_lines(log) == book.lines()


def test_a_log_at_its_most_bytes_takes_no_entry_and_still_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    book, log = _book(_cont()), tmp_path / "entries.ndjson"
    monkeypatch.setattr(entries_mod, "MAX_LOG_BYTES", 500)
    judging = JudgingBook(book)
    ticks: Dict[int, Tuple[Sequence[Proposal], List[str]]] = {}
    for tick in range(1, 8):
        given = [("basic", 1000 + tick)]
        ticks[tick] = (given, _run(book, judging, tick, given, log))
    statuses = [found for _, (found,) in ticks.values()]
    kept = statuses.count("accepted")
    assert 0 < kept < 7 and statuses == ["accepted"] * kept + ["refused"] * (7 - kept)
    # The log reads back whole, a person's entry is refused like a model's, and a replay agrees.
    assert entries_mod.read_lines(log) == book.lines() and log.stat().st_size <= 500
    verdict = book.propose(RATE, {"plan": "pro"}, 1500, tick=8)
    assert not verdict.accepted and "its most" in verdict.reason
    _replays(book, ticks)
    monkeypatch.setattr(entries_mod, "MAX_LINE_BYTES", 10)
    assert (
        "line is above"
        in _again(_book(_cont())).propose(RATE, {"plan": "pro"}, 1500, tick=1).reason
    )


# -- what a prompt counts ---------------------------------------------------------------------------------


def test_the_entities_are_counted_once_for_every_draft_of_a_tick() -> None:
    walks = []

    class Cursors(Dict[int, Any]):
        def values(self) -> Any:
            walks.append(1)
            return super().values()

    cont = _cont()
    steps = [("basic", "annual", False), ("pro", "annual", False), ("team", "monthly", True)]
    cursors = Cursors(
        (entity, SimpleNamespace(steps=SimpleNamespace(levels=(plan, billing), ended=ended)))
        for entity, (plan, billing, ended) in enumerate(steps)
    )
    stream = SimpleNamespace(
        expose_id="events", tracked=["plan", "billing"], cont=cont, cursors=cursors
    )
    book = _book(cont)
    kernel = TickKernel(book, JudgingBook(book), [stream], 1, None)
    # The level only an ended entity stands at is named, with none.
    expected = {
        "events": {
            "billing": {"annual": 2, "monthly": 0, "quarterly": 0},
            "plan": {"basic": 1, "pro": 1, "team": 0},
        }
    }
    assert kernel.counts() == expected and kernel.counts() == expected
    assert len(walks) == 1


# -- what a replay costs ------------------------------------------------------------------------------


def _steps(call: Callable[[], None]) -> int:
    """How many bytecode steps *call* takes in the two modules of the log and its kernel."""
    files = {entries_mod.__file__, proposals.__file__}
    count = 0

    def local(frame: Any, event: str, arg: Any) -> Any:
        nonlocal count
        count += event == "opcode"
        return local

    def trace(frame: Any, event: str, arg: Any) -> Any:
        if frame.f_code.co_filename not in files:
            return None
        frame.f_trace_opcodes = True
        return local

    # Python 3.12 sends no opcode event unless a frame asked for them before the trace was set.
    sys._getframe().f_trace_opcodes = True
    before = sys.gettrace()
    sys.settrace(trace)
    try:
        call()
    finally:
        sys.settrace(before)
    return count


def _replay_steps(cadences: int, monkeypatch: pytest.MonkeyPatch, log: Path) -> int:
    book = _book(_cont())
    judging = JudgingBook(book)
    monkeypatch.setattr(entries_mod, "append_line", lambda path, line: None)
    # Every cadence moves each rate and ends in a refusal, so every tick is cut before the next.
    ticks = {
        tick: [(plan, 1000 + tick % 50 + 1) for plan in ("basic", "pro", "team")]
        + [("basic", TOP + 1)]
        for tick in range(1, cadences + 1)
    }
    for tick, given in ticks.items():
        assert _run(book, judging, tick, given, log)[-1] == "refused"
    assert len(book) == 3 * cadences
    fresh = _again(book)
    walk = JudgingBook(fresh)

    def replay() -> None:
        for tick, given in ticks.items():
            _run(fresh, walk, tick, given)

    return _steps(replay)


def test_a_replay_of_twice_the_cadences_and_entries_takes_twice_the_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "entries.ndjson"
    once, twice = (_replay_steps(cadences, monkeypatch, log) for cadences in (100, 200))
    # A view made again at each cadence, or a pass over the log, would take close to four times.
    assert twice < 2.2 * once
