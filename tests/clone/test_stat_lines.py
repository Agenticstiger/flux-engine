# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The statistical window lines of ``clone verify``: transitions and ends (``flux_engine.clone.stat_lines``).

Four kinds of test. The counting is checked on its own: the geometry of windows, the exact hazard of
an instant, the exact probabilities of a row, what waits for the next window and how a limit rises. Lawful simulated histories (``tests/accuracy/clone/_sim.py``)
check that a history drawn from the law scores as the law says, under every kind of entry. And a
clone is verified end to end with the expected side changed alone: the stored rows are the bundle's,
the record and the order pass, and the line that reads the law no longer matches it.
"""

from __future__ import annotations

import json
import math
import random
import shutil
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Container, Dict, List, Tuple

import pytest

from flux_engine.clone import export_clone, fork_clone, start_clone, verify_clone
from flux_engine.clone import stat_lines as lines_module
from flux_engine.clone.block import Hazard
from flux_engine.clone.continuation import END_CLOSE, END_FINAL
from flux_engine.clone.law import DWELL, HAZARD, TRANSITIONS, Law, Schedule
from flux_engine.clone.run import add_entry, resume_clone
from flux_engine.clone.stat_lines import (
    PLACES,
    Geometry,
    StatBook,
    _Cusum,
    _Ends,
    _Hazard,
    _levels_of,
    _Transitions,
    limit_at,
)
from flux_engine.core.errors import FluxError
from flux_engine.generator.history import level_table
from flux_engine.seam.contract import LogicalKind
from tests.accuracy.clone import _sim
from tests.clone._recorded import (
    EVENTS,
    HISTORY,
    NAMESPACE,
    Recorded,
    build,
    timestamp_chain,
    tracked_model,
)
from tests.clone._stamp import restamp, stream_file

DAY = 86_400_000
WEEK = 7 * DAY


# -- the windows ------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", [LogicalKind.DATE, LogicalKind.TIMESTAMP])
@pytest.mark.parametrize("tick_days", [1, 3, 7, 10])
def test_every_instant_of_a_tick_is_in_the_window_of_that_tick(
    kind: LogicalKind, tick_days: int
) -> None:
    g_ms = (
        1_700_000_000_000
        - (1_700_000_000_000 % DAY)
        + (3 * DAY if kind is LogicalKind.DATE else 5_000)
    )
    geometry = Geometry(kind, g_ms, tick_days * DAY, WEEK, 40)
    seen = []
    for window in range(1, 40 * tick_days // 7 + 3):
        bounds = geometry.bounds(window)
        if bounds is None:
            continue
        first, last = bounds
        assert first <= last
        assert geometry.window_of_instant(first) == window == geometry.window_of_instant(last)
        assert geometry.window_of_instant(first - 1) < window or not seen
        assert geometry.window_of_instant(last + 1) > window or last == geometry.last_instant
        seen.append(bounds)
    assert seen[0][0] == (g_ms // DAY + 1 if kind is LogicalKind.DATE else g_ms + 1)
    assert all(later[0] == earlier[1] + 1 for earlier, later in zip(seen, seen[1:], strict=False))
    assert seen[-1][1] == geometry.last_instant


# -- the hazard of an instant -------------------------------------------------------------------


def _by_hand(
    rate: float, origin: int, first: int, last: int, pieces: Tuple[Tuple[float, float], ...]
) -> Tuple[float, float]:
    """The sums of ``q`` and ``q (1 - q)`` one instant at a time, each hazard integrated piece by piece."""
    mean, spread = [], []
    for instant in range(first, last + 1):
        low = float(origin) if instant == origin + 1 else instant - 0.5
        cuts = [low, *(start for start, _ in pieces if low < start < instant + 0.5), instant + 0.5]
        total = 0.0
        for left, right in zip(cuts, cuts[1:], strict=False):
            held = [value for start, value in pieces if start <= left]
            total += rate * (held[-1] if held else 1.0) * (right - left)
        q = -math.expm1(-total)
        mean.append(q)
        spread.append(q * (1.0 - q))
    return math.fsum(mean), math.fsum(spread)


PIECES = ((105.0, 2.0), (106.0, 0.5), (120.0, 0.0), (150.0, 3.5))


@pytest.mark.parametrize("rate", [1e-5, 3e-3, 0.2, 1.7])
@pytest.mark.parametrize("pieces", [(), PIECES])
@pytest.mark.parametrize("origin", [100, 104, 105, 119, 149, 160])
def test_the_hazard_of_an_interval_is_the_sum_over_its_instants(
    rate: float, pieces: Tuple[Tuple[float, float], ...], origin: int
) -> None:
    hazard = _Hazard(rate, 100)
    hazard.follow(pieces)
    for first in (origin + 1, origin + 2, origin + 9):
        for last in (first - 1, first, first + 1, first + 60):
            wanted = _by_hand(rate, origin, first, last, pieces)
            assert hazard.over(origin, first, last) == pytest.approx(wanted, rel=1e-9, abs=1e-12)


def test_a_hazard_that_gains_its_pieces_one_by_one_is_the_one_that_had_them_all() -> None:
    grown, whole = _Hazard(0.01, 100), _Hazard(0.01, 100)
    for count in range(len(PIECES) + 1):
        grown.follow(PIECES[:count])
    whole.follow(PIECES)
    assert grown.over(101, 102, 400) == whole.over(101, 102, 400)
    changed = ((105.0, 9.0), *PIECES[1:])
    grown.follow(changed)
    whole = _Hazard(0.01, 100)
    whole.follow(changed)
    assert grown.over(101, 102, 400) == whole.over(101, 102, 400)


def test_a_rate_of_zero_has_no_hazard() -> None:
    assert _Hazard(0.0, 10).over(10, 11, 50) == (0.0, 0.0)


class _Counted(List[int]):
    """A list that counts the items read from it one by one."""

    reads = 0

    def __getitem__(self, place: Any) -> Any:
        type(self).reads += 1
        return super().__getitem__(place)


@pytest.mark.parametrize("entries", [256, 1024, 4096])
def test_a_booking_reads_as_many_pieces_as_a_bisection_does_however_many_entries_there_are(
    entries: int,
) -> None:
    hazard = _Hazard(1e-3, 0)
    hazard.follow(tuple((float(day), 1.0 + day % 3) for day in range(1, entries + 1)))
    hazard.starts = _Counted(hazard.starts)
    _Counted.reads = 0
    bookings = 200
    for turn in range(bookings):
        origin = turn * entries // bookings
        hazard.over(origin, origin + 1, entries + 7)
    # Four lookups a booking (two for the first instant), each a bisection and the piece it finds.
    assert _Counted.reads <= bookings * 4 * (math.log2(entries) + 3)


def test_a_change_expands_no_row_until_its_window_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    expanded = {"rows": 0}
    original = lines_module._levels_of

    def counted(table: Any) -> Any:
        expanded["rows"] += 1
        return original(table)

    monkeypatch.setattr(lines_module, "_levels_of", counted)
    held = _moves(400, 400)
    assert expanded["rows"] == 0
    assert held.score()[0] is not None and expanded["rows"] == 1


# -- the probabilities of a row -----------------------------------------------------------------


def test_the_probabilities_of_a_row_are_exact_and_total_one() -> None:
    table = level_table([("a", Fraction(1, 3)), ("b", Fraction(1, 3)), ("c", Fraction(1, 3))])
    row = _levels_of(table)
    assert list(row) == ["a", "b", "c"]
    assert sum(row.values()) == 1 << 53 and all(row.values())


def test_two_names_of_a_row_that_are_one_level_keep_the_probability_of_both() -> None:
    table = level_table([("a", Fraction(1, 4)), ("b", Fraction(1, 2)), ("a", Fraction(1, 4))])
    assert _levels_of(table) == {"a": 1 << 52, "b": 1 << 52}


def test_a_row_is_expanded_once_however_many_tests_of_it_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expanded = []
    original = lines_module._levels_of
    monkeypatch.setattr(
        lines_module, "_levels_of", lambda table: expanded.append(table) or original(table)
    )
    held = _Transitions()
    for _ in range(50):
        held.add(0, LEFT, "a", EVEN)
    assert held.score()[0] is None and held.waiting == 50 == len(held.groups)
    assert expanded == [EVEN]


# -- what waits for the next window ---------------------------------------------------------------

EVEN = level_table([("a", Fraction(1, 2)), ("b", Fraction(1, 2))])


LEFT = (0, "c", ())


def _moves(into_a: int, into_b: int, held: Any = None, first: int = 0) -> _Transitions:
    """Changes out of one level, each of an entity of its own, numbered from *first*."""
    held = _Transitions() if held is None else held
    for place, entering in enumerate("a" * into_a + "b" * into_b):
        held.add(first + place, LEFT, entering, EVEN)
    return held


@pytest.mark.parametrize("entities", [1, 9, 10, 14])
def test_how_many_entities_left_a_level_decides_a_test_and_where_they_went_never_does(
    entities: int,
) -> None:
    tested = {
        _moves(into_a, entities - into_a).score()[0] is not None for into_a in range(entities + 1)
    }
    assert tested == {entities >= 10}  # two cells that expect five


def test_changes_too_few_to_test_wait_and_are_tested_once() -> None:
    held = _moves(3, 4)
    score, _, counts = held.score()
    assert score is None and counts["waiting"] == 7 and counts["changes"] == 0
    _moves(5, 2, held, first=7)
    score, _, counts = held.score()
    assert score is not None and counts["changes"] == 14 and counts["waiting"] == 0
    assert held.score()[0] is None


def test_an_entity_that_leaves_a_level_again_waits_for_the_next_test_of_it() -> None:
    held = _Transitions()
    for turn in range(3):
        for entity in range(10 if turn < 2 else 9):
            held.add(entity, LEFT, "a" if (entity + turn) % 2 else "b", EVEN)
    score, _, counts = held.score()
    assert (
        score is not None
    )  # the first and the second change of ten entities, each a test of its own
    assert counts["changes"] == 20 and counts["df"] == 2 and counts["waiting"] == 9
    held.add(9, LEFT, "a", EVEN)
    assert held.score()[2]["changes"] == 10


def test_one_entity_that_keeps_coming_back_is_never_a_test() -> None:
    held = _Transitions()
    for _ in range(500):
        held.add(0, LEFT, "a", EVEN)
        assert held.score()[0] is None
    assert held.waiting == 500


def test_levels_are_not_tested_for_having_sent_their_entities_where_they_come_back_from() -> None:
    """From each level an entity goes to one it returns from at once or to one it never returns from.

    Were a level tested once ten changes left it, only the levels that mostly sent their few entities to the
    first kind would ever be: G three times what the law gives. With 12 entities a level each is tested.
    """
    draws = random.Random(20261222)
    for entities, wanted in ((2, 0), (12, 300)):
        held, total = _Transitions(), 0.0
        degrees = 0.0
        alive = {(level, entity) for level in range(300) for entity in range(entities)}
        for _ in range(12):
            for level, entity in sorted(alive):
                entering = draws.choice("ab")
                held.add(level * entities + entity, (0, str(level), ()), entering, EVEN)
                if entering == "b":
                    alive.discard((level, entity))
            _, _, counts = held.score()
            total, degrees = total + counts["g"], degrees + counts["df"]
        assert degrees >= wanted and (degrees > 0) == (wanted > 0)
        if degrees:
            assert abs(total / degrees - 1.0) < 4 * math.sqrt(2.1 / degrees)


# -- the rows an entry gives ----------------------------------------------------------------------

BUNDLE = {
    level: level_table(
        [(other, Fraction(1, 2)) for other in ("basic", "free", "pro") if other != level]
    )
    for level in ("basic", "free", "pro")
}
TILTED = level_table([("free", Fraction(1, 5)), ("pro", Fraction(4, 5))])
TURNED = level_table([("free", Fraction(3, 4)), ("pro", Fraction(1, 4))])
PLAN = TRANSITIONS + "plan"


class _Book(StatBook):
    """The counting of one tracked column, ``plan``, in clones of two columns, ``(plan, region)``."""

    def __init__(self) -> None:
        spec = SimpleNamespace(column="plan", table_of=BUNDLE.__getitem__)
        self.cont: Any = SimpleNamespace(specs=(spec,), law=Law())
        self.held = _Transitions()

    def give(self, *pieces: Tuple[int, Any], group: Tuple[str, ...] = ("basic", "r0")) -> None:
        by = tuple(range(len(group)))
        self.cont.law.set({PLAN: Schedule(by=by, groups={group: pieces})})

    def move(self, entity: int, before: Tuple[str, str], instant: int, draws: random.Random) -> str:
        given, table = self._row(0, before, instant)
        entered: str = table.pick(draws.getrandbits(53))
        self.held.add(entity, (0, before[0], given), entered, table)
        return entered


def test_an_entry_on_one_group_leaves_the_levels_it_does_not_name_as_they_were_tested() -> None:
    """300 entities leave ``pro`` over 40 regions; the entry is on ``basic`` in one region."""
    found = []
    for entry in (False, True):
        book, draws = _Book(), random.Random(20261222)
        if entry:
            book.give((1, TILTED))
        for entity in range(300):
            book.move(entity, ("pro", f"r{entity % 40}"), 5, draws)
        found.append(book.held.score())
    assert found[0] == found[1] and found[0][2]["changes"] == 300


def test_the_changes_of_a_row_that_replaces_another_never_join_those_of_the_row_before() -> None:
    """Nine changes under each of two entries' rows and nine under the bundle's: no two of them are one test."""
    book, draws = _Book(), random.Random(20261222)
    basic = ("basic", "r0")
    book.give((10, TILTED), (20, TURNED), (30, None))
    for first, instant in ((0, 5), (100, 10), (200, 20)):
        for entity in range(first, first + 9):
            book.move(entity, basic, instant, draws)
    score, detail, counts = book.held.score()
    assert score is None and counts["waiting"] == 27 and "27 waiting" in detail
    assert {left[2] for left, _ in book.held.groups} == {(), (10, basic), (20, basic)}
    book.move(300, basic, 30, draws)  # the entry gave the group back to the bundle's row
    _, detail, counts = book.held.score()
    assert counts["changes"] == 10 and counts["waiting"] == 18 and "10 of 28 changes" in detail


def test_a_lawful_history_under_entries_that_name_two_columns_is_tested_and_does_not_drift() -> (
    None
):
    """Entities come and go between the levels under two rows for one group of forty, for a year of windows."""
    changes = waiting = total = degrees = 0.0
    for seed in range(12):
        book, draws = _Book(), random.Random(seed)
        at = [(("basic", "free", "pro")[place % 3], f"r{place % 40}") for place in range(200)]
        book.give((3, TILTED), (20, TURNED))
        for week in range(52):
            for entity, before in enumerate(at):
                if draws.random() < 0.3:
                    at[entity] = (book.move(entity, before, week, draws), before[1])
            counts = book.held.score()[2]
            changes, total = changes + counts["changes"], total + counts["g"]
            degrees += counts["df"]
        waiting += counts["waiting"]
    assert changes > 20 * waiting
    assert abs(total / degrees - 1.0) < 4 * math.sqrt(2.1 / degrees)


def test_a_group_that_can_be_tested_does_not_take_one_that_cannot() -> None:
    held = _moves(8, 8)
    held.add(0, (1, "x", ()), "a", EVEN)
    _, _, counts = held.score()
    assert counts["changes"] == 16 and counts["waiting"] == 1


def test_hundreds_of_small_groups_do_not_add_up_to_a_drift() -> None:
    """The G of ten changes has a mean of 1.06 on one degree of freedom: over 300 groups that alone would alarm."""
    draws = random.Random(20261222)
    scores = []
    for _ in range(40):
        held = _Transitions()
        for level in range(300):
            for entity in range(10):
                held.add(entity, (0, str(level), ()), draws.choice("ab"), EVEN)
        score, _, counts = held.score()
        assert score is not None and counts["df"] == 300
        scores.append(score)
    assert abs(math.fsum(scores)) / math.sqrt(len(scores)) < 3


def test_a_change_the_law_cannot_make_is_proof_whatever_the_number_of_changes() -> None:
    held = _moves(1, 0)
    held.add(1, LEFT, "nowhere", EVEN)
    score, detail, _ = held.score()
    assert score is not None and score > 30 and "cannot make" in detail


def test_counts_that_match_exactly_score_no_lower_than_the_floor() -> None:
    score, _, counts = _moves(5, 5).score()
    assert counts["g"] == 0.0 and score == lines_module._LOWEST_SCORE == -3.0


@pytest.mark.parametrize("seen", [0, 3, 50])
def test_the_exposure_decides_a_test_of_the_ends_and_how_many_ended_never_does(seen: int) -> None:
    cont, plan = _sim.build(0, SMALL)
    ends = _Ends(cont, Geometry(LogicalKind.DATE, cont.horizon * DAY, DAY, WEEK, 7), {})
    ends.held.seen, ends.held.mean, ends.held.spread = seen, 5.1, 4.99
    assert ends.score()[0] is None and ends.held.seen == seen
    ends.held.spread = 5.0
    assert ends.score()[0] is not None and ends.held.seen == 0


# -- the limit ------------------------------------------------------------------------------------


def test_a_limit_is_flat_for_twelve_tests_and_then_rises_by_twice_the_logarithm() -> None:
    assert [limit_at(9.0, 1, tests) for tests in (0, 1, 12)] == [9.0, 9.0, 9.0]
    assert limit_at(9.0, 1, 24) == pytest.approx(9.0 + 2 * math.log(2))
    assert limit_at(9.0, 1, 1200) == pytest.approx(9.0 + 2 * math.log(100))
    assert limit_at(9.0, 4, 12) == pytest.approx(9.0 + math.log(4))


def test_a_window_that_is_not_tested_does_not_raise_the_limit() -> None:
    lines = _checked(_sim.lines_of(2, _sim.Case("thin", 150, "40", "1", 60)))
    for name in ("transitions", "ends"):
        tests = 0
        made = [line.score is not None for line in lines if line.name == name]
        assert (
            made.count(False) > 10 and made.count(True) > 12
        ), "windows of both kinds, past the flat part"
        for line in (line for line in lines if line.name == name):
            tests += line.score is not None
            assert line.tests == tests
            assert line.limit == limit_at(lines_module.LIMITS[name].start, 2, tests)


def test_a_cusum_alarms_above_its_limit_and_not_at_it() -> None:
    cusum = _Cusum(lines_module.LIMITS["ends"], 1)
    cusum.add(cusum.limit + cusum.rule.k)
    assert cusum.height == cusum.limit and not cusum.alarm
    cusum.add(cusum.rule.k + 1e-9)
    assert cusum.alarm


# -- lawful histories ---------------------------------------------------------------------------

SMALL = _sim.Case("test world", 250, "30", "3", 8)


def _checked(lines: List[Tuple[Any, ...]]) -> List[Any]:
    return [line for window in lines for line in window]


#: Lawful histories taken together: enough that a hazard a fifth off stands about six standard deviations out.
SEEDS = 20


def _drift(lines: List[Any]) -> Tuple[float, float]:
    """How far the ends of all *lines* together stand from the law, and their transitions, in standard deviations.

    A few clones that each stay under their limits can still all lean one way. Taken together they show a
    departure of the draws from the law that is far too small for one clone to alarm.
    """
    ends = [line for line in lines if line.name == "ends" and line.score is not None]
    gap = math.fsum(line.counts["ends"] - line.counts["expected"] for line in ends)
    spread = math.fsum(line.counts["variance"] for line in ends)
    moves = [line.score for line in lines if line.name == "transitions" and line.score is not None]
    return (
        gap / math.sqrt(spread) if ends else 0.0,
        math.fsum(moves) / math.sqrt(len(moves)) if moves else 0.0,
    )


def test_lawful_histories_never_alarm_and_together_do_not_drift_from_the_law() -> None:
    found = [line for seed in range(SEEDS) for line in _checked(_sim.lines_of(seed, SMALL))]
    for line in found:
        assert line.status in ("pass", "not-checked")
        assert line.score is None or math.isfinite(line.score)
        assert (line.status == "not-checked") == (line.score is None)
    ends, transitions = _drift(found)
    assert abs(ends) < 4 and transitions < 4


def test_a_hazard_a_fifth_off_shows_as_drift_long_before_one_clone_alarms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = lines_module._Ends._rate
    monkeypatch.setattr(
        lines_module._Ends, "_rate", lambda self, levels: original(self, levels) / 1.2
    )
    found = [line for seed in range(SEEDS) for line in _checked(_sim.lines_of(seed, SMALL))]
    assert all(line.status != "fail" for line in found)
    assert _drift(found)[0] > 4


def test_the_lines_of_the_same_history_are_the_same_bytes_every_time() -> None:
    def dump() -> str:
        return json.dumps(
            [[line.as_document() for line in window] for window in _sim.lines_of(3, SMALL)],
            sort_keys=True,
        )

    assert dump() == dump()


def test_reported_numbers_are_rounded_and_the_status_does_not_read_the_rounding() -> None:
    for line in _checked(_sim.lines_of(1, SMALL)):
        document = line.as_document()
        if line.score is not None:
            assert document["score"] == round(line.score, PLACES)
        assert document["cusum"] == round(line.cusum, PLACES)


# -- events that wait for their record time ---------------------------------------------------------


#: The hazard of a version at these levels, summed over the instants from the first to the last given: ``(levels, origin, last)``.
_Sum = Callable[[Tuple[str, ...], int, int], float]


def _keep_count(monkeypatch: pytest.MonkeyPatch, summed: _Sum) -> List[int]:
    """Hold every window any book closes to a count by hand; the entities found waiting at each close.

    By a window's end the ends counted are the ends of the steps seen, and the exposure counted is that of
    every instant looked at: up to an entity's next step, or to the window's end if it does not wait.
    """
    waited: List[int] = []
    init, close, observe = (
        lines_module.StatBook.__init__,
        lines_module.StatBook.close,
        lines_module.StatBook.observe,
    )

    def made(self: Any, stream: str, cont: Any, states: Any, *rest: Any) -> None:
        init(self, stream, cont, states, *rest)
        self.begun = {entity: (cont.horizon, state.levels) for entity, state in states.items()}
        self.looked, self.ends_counted, self.exposure_counted = {}, 0.0, 0.0

    def observed(self: Any, step: Any, before: Tuple[str, ...]) -> None:
        ended = step.kind in (END_CLOSE, END_FINAL)
        self.looked.setdefault(step.entity, []).append((step.start, ended, step.levels))
        observe(self, step, before)

    def closed(self: Any, window: int, *, waiting: Container[int] = (), **more: Any) -> Any:
        lines = close(self, window, waiting=waiting, **more)
        for line in lines:
            if line.name == "ends" and line.score is not None:
                self.ends_counted += line.counts["ends"]
                self.exposure_counted += line.counts["expected"]
        through = self.geometry.bounds(window)[1]
        seen, hazards = 0, []
        for entity, (origin, levels) in self.begun.items():
            live = entity not in waiting
            for start, ended, after in self.looked.get(entity, []):
                hazards.append(summed(levels, origin, min(start, through)))
                if start > through:
                    live = False
                    break
                seen, origin, levels, live = seen + ended, start, after, live and not ended
            if live:
                hazards.append(summed(levels, origin, through))
        if not more.get("partial"):  # a partial window takes its counts and gives no score
            assert self.ends_counted + self.ends.held.seen == seen, window
            assert self.exposure_counted + self.ends.held.mean == pytest.approx(
                math.fsum(hazards), rel=1e-9
            ), window
        waited.append(sum(entity in waiting for entity in self.ends.versions))
        return lines

    monkeypatch.setattr(lines_module.StatBook, "__init__", made)
    monkeypatch.setattr(lines_module.StatBook, "observe", observed)
    monkeypatch.setattr(lines_module.StatBook, "close", closed)
    return waited


@pytest.mark.parametrize(
    ("lag_days", "tick_days"), [(0, 1), (5, 1), (60, 1), (0, 14), (20, 14), (20, 10)]
)
def test_ends_and_the_exposure_they_fell_in_are_counted_in_the_same_window_however_late_a_step_is_seen(
    lag_days: int, tick_days: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Under ticks of 10 and 14 days some windows hold no tick, and a late step may fall to one of them."""
    cont, plan = _sim.build(5, SMALL)
    rate = 3 / 365.2425
    waited = _keep_count(
        monkeypatch, lambda _, origin, last: _by_hand(rate, origin, origin + 1, last, ())[0]
    )
    _sim.lines_from(cont, plan, 8, lag_days=lag_days, tick_days=tick_days, seed=5)
    assert len(waited) == {1: 8, 10: 5, 14: 4}[tick_days] and (max(waited) > 0) == (lag_days > 0)


def test_a_hazard_by_level_under_an_entry_by_level_is_counted_at_the_level_of_each_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cont, plan = _sim.build(5, SMALL)
    declared = {"basic": 1.0, "pro": 6.0, "team": 0.5}
    hazard = Hazard(given="plan", states=(("basic", "1"), ("pro", "6")), otherwise="0.5")
    cont = replace(cont, hazard=hazard, hazard_place=0)
    raised, lowered = cont.horizon + 10, cont.horizon + 31
    groups = {
        ("annual",): ((raised, Fraction(3)),),
        ("monthly",): ((raised, Fraction(2)), (lowered, Fraction(1, 4))),
    }
    _law(cont, {HAZARD: Schedule(by=(1,), groups=groups)})

    def summed(levels: Tuple[str, ...], origin: int, last: int) -> float:
        pieces = tuple((float(at), float(value)) for at, value in groups.get((levels[1],), ()))
        return _by_hand(declared[levels[0]] / 365.2425, origin, origin + 1, last, pieces)[0]

    waited = _keep_count(monkeypatch, summed)
    lines = _checked(_sim.lines_from(cont, plan, 8))
    assert len(waited) == 8 and all(line.status != "fail" for line in lines)


@pytest.mark.parametrize("lag", [False, True])
def test_a_timestamp_chain_under_a_date_column_is_counted_in_a_real_verify(
    lag: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """There a tick looks ahead to the end of its day, so a window's steps include some of the next one's."""
    chain, model = timestamp_chain(), tracked_model()

    def simulation(document: Dict[str, Any]) -> None:
        chain["simulation"](document)
        if lag:
            _late(document)

    held = build(
        tmp_path / "recorded",
        block=BUSY,
        end={"mode": "closeLast", "share": "0.3"},
        contract=chain["contract"],
        simulation=simulation,
        **model,
    )
    where = _cloned(held, tmp_path / "clone")
    unit = 6 / (365.2425 * DAY)

    def summed(_: Tuple[str, ...], origin: int, last: int) -> float:
        """No entry stands, so past the first instant every one has the same hazard."""
        if last <= origin:
            return 0.0
        return -math.expm1(-1.5 * unit) - (last - origin - 1) * math.expm1(-unit)

    waited = _keep_count(monkeypatch, summed)
    report = verify_clone(where, state_dir=held.state)
    assert report.ok and len(waited) == len(report.windows) >= 8 and (max(waited) > 0) == lag


@pytest.mark.parametrize("lag_days", [20, 60])
def test_a_lawful_history_whose_events_are_recorded_late_does_not_alarm(lag_days: int) -> None:
    case = _sim.Case("late", 400, "40", "1.5", 26, lag_days)
    found = [line for seed in range(4) for line in _checked(_sim.lines_of(seed, case))]
    assert all(line.status != "fail" for line in found)
    ends, transitions = _drift(found)
    assert abs(ends) < 4 and transitions < 4


# -- entries in force: no false alarm -------------------------------------------------------------


def _law(cont: Any, schedules: Dict[str, Schedule]) -> None:
    law = Law()
    law.set(schedules)
    object.__setattr__(cont, "law", law)


def _ratios(start: int, value: Fraction) -> Schedule:
    return Schedule(by=(), groups={(): ((start, value),)})


def _row(cont: Any) -> Dict[str, Schedule]:
    table = level_table([("pro", Fraction(95, 100)), ("team", Fraction(5, 100))])
    return {
        TRANSITIONS + "plan": Schedule(by=(0,), groups={("basic",): ((cont.horizon + 21, table),)})
    }


ENTRIES = {
    "a hazard multiplier": lambda cont: {HAZARD: _ratios(cont.horizon + 14, Fraction(3))},
    "a hazard multiplier of zero": lambda cont: {HAZARD: _ratios(cont.horizon + 14, Fraction(0))},
    "a dwell multiplier": lambda cont: {DWELL: _ratios(cont.horizon + 14, Fraction(5, 2))},
    "a replaced row": _row,
    "all of them": lambda cont: {
        **{HAZARD: _ratios(cont.horizon + 14, Fraction(2))},
        **{DWELL: _ratios(cont.horizon + 28, Fraction(1, 2))},
        **_row(cont),
    },
}


@pytest.mark.parametrize("name", sorted(ENTRIES))
def test_a_history_under_an_entry_in_force_scores_by_the_law_the_entry_makes(name: str) -> None:
    found = _under(name)
    assert all(line.status != "fail" for line in found)
    assert sum(line.score is not None for line in found) > 40
    ends, transitions = _drift(found)
    assert abs(ends) < 4 and transitions < 4


def _under(name: str) -> List[Any]:
    """The lines of ten lawful histories under the entry *name*."""
    found: List[Any] = []
    for seed in range(10):
        cont, plan = _sim.build(seed, SMALL)
        _law(cont, ENTRIES[name](cont))
        found.extend(_checked(_sim.lines_from(cont, plan, 8)))
    return found


@pytest.mark.parametrize("name", ["a hazard multiplier", "a replaced row"])
def test_lines_that_ignored_the_entry_would_drift_or_alarm(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The test above can fail: the same histories, scored as if the log held no entry."""
    monkeypatch.setattr(_Hazard, "follow", lambda self, pieces: None)
    monkeypatch.setattr(
        lines_module.StatBook,
        "_row",
        lambda self, place, before, instant: ((), self.cont.specs[place].table_of(before[place])),
    )
    ends, transitions = _drift(_under(name))
    assert abs(ends) > 4 or transitions > 4


# -- an expected side that is not the law: the line fails -----------------------------------------


BUSY = {
    "histories": [
        {"emit": HISTORY, "dwell": {"mean": "6", "open": "0"}, "end": {"hazardPerYear": "6"}}
    ]
}


def _late(document: Dict[str, Any]) -> None:
    document["extensions"][NAMESPACE]["events"][0]["lag"] = {
        "bins": ["0", "10", "30"],
        "binWeights": ["0.5", "0.5"],
    }


@pytest.fixture(scope="module")
def tracked(tmp_path_factory: pytest.TempPathFactory) -> Recorded:
    return build(
        tmp_path_factory.mktemp("tracked"),
        block=BUSY,
        end={"mode": "closeLast", "share": "0.3"},
        **tracked_model(),
    )


@pytest.fixture(scope="module")
def late(tmp_path_factory: pytest.TempPathFactory) -> Recorded:
    return build(
        tmp_path_factory.mktemp("late"),
        block=BUSY,
        end={"mode": "closeLast", "share": "0.3"},
        simulation=_late,
        **tracked_model(),
    )


def _cloned(held: Recorded, where: Path) -> Path:
    start_clone(held.bundle, run_id=held.run_id, state_dir=held.state, clone_dir=where, ticks=56)
    return where


@pytest.fixture(scope="module")
def clone(tracked: Recorded, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _cloned(tracked, tmp_path_factory.mktemp("clones") / "clone")


@pytest.fixture(scope="module")
def late_clone(late: Recorded, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _cloned(late, tmp_path_factory.mktemp("clones") / "late")


def test_a_clone_that_follows_the_law_does_not_alarm(tracked: Recorded, clone: Path) -> None:
    report = verify_clone(clone, state_dir=tracked.state)
    assert report.ok
    held = [line for window in report.windows for line in window.statistics]
    assert {line.name for line in held} == {"transitions", "ends"}
    assert all(line.status != "fail" for line in held)
    assert any(line.status == "pass" for line in held if line.name == "transitions")


@pytest.mark.parametrize("which", ["on time", "late"])
def test_a_full_window_scores_the_same_at_every_length_of_a_verify(
    which: str, tracked: Recorded, clone: Path, late: Recorded, late_clone: Path
) -> None:
    held, where = (tracked, clone) if which == "on time" else (late, late_clone)
    whole = verify_clone(where, state_dir=held.state).as_document()["windows"]
    assert any(line["tests"] for window in whole for line in window["statistics"])
    for through in (7, 13, 28, 30, 48, 55):
        cut = verify_clone(where, state_dir=held.state, through=through).as_document()["windows"]
        full = through // 7
        assert [window["statistics"] for window in cut[:full]] == [
            window["statistics"] for window in whole[:full]
        ]
        for window in cut[full:]:
            assert window["partial"]
            before = cut[full - 1]["statistics"] if full else None
            for place, line in enumerate(window["statistics"]):
                assert line["status"] == "not-checked" and line["score"] is None
                assert line["detail"] == "the window is not complete"
                if before is not None:
                    assert (line["cusum"], line["tests"], line["limit"]) == (
                        before[place]["cusum"],
                        before[place]["tests"],
                        before[place]["limit"],
                    )


def test_a_verify_tells_the_lines_which_entities_wait_for_a_record_time(
    late: Recorded, late_clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    waited = []
    original = lines_module.StatBook.close

    def close(self: Any, window: int, *, partial: bool, waiting: Container[int]) -> Any:
        waited.append(sum(entity in waiting for entity in self.ends.versions))
        return original(self, window, partial=partial, waiting=waiting)

    monkeypatch.setattr(lines_module.StatBook, "close", close)
    report = verify_clone(late_clone, state_dir=late.state)
    assert report.ok and max(waited) > 0


def test_two_verifies_of_a_clone_give_the_same_bytes(tracked: Recorded, clone: Path) -> None:
    first, second = (
        json.dumps(verify_clone(clone, state_dir=tracked.state).as_document()) for _ in range(2)
    )
    assert first == second


def _failing(report: Any, name: str) -> List[Any]:
    return [
        line
        for window in report.windows
        for line in window.statistics
        if line.name == name and line.status == "fail"
    ]


def test_ends_that_the_expected_hazard_does_not_explain_fail_with_every_stored_row_the_bundles(
    tracked: Recorded, clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forty_times(monkeypatch)
    report = verify_clone(clone, state_dir=tracked.state)
    assert report.record.status == "pass" and report.order.status == "pass"
    assert _failing(report, "ends") and not report.ok
    assert not _failing(report, "transitions")


def _forty_times(monkeypatch: pytest.MonkeyPatch) -> None:
    """The law's hazard read as forty times what it is: a planted departure, with every stored row untouched."""
    original = lines_module._Ends._rate
    monkeypatch.setattr(
        lines_module._Ends, "_rate", lambda self, levels: original(self, levels) * 40
    )


def test_an_export_and_a_fork_of_a_clone_whose_statistics_alone_fail_are_made_and_name_the_line(
    tracked: Recorded, clone: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forty_times(monkeypatch)
    report = verify_clone(clone, state_dir=tracked.state)
    assert report.holds and not report.ok and report.badge.text != "verified"
    failing = [
        (window.window, line)
        for window in report.windows
        for line in window.statistics
        if line.status == "fail"
    ]
    window, line = failing[0]
    alarm = {"line": "ends", "stream": EVENTS, "window": window, "detail": line.detail}
    assert len(failing) > 1, "a line that fails in several windows is named once"
    exported = export_clone(clone, to=tmp_path / "out", state_dir=tracked.state)
    assert exported.as_document()["statisticalAlarms"] == [alarm]
    assert Path(exported.run_dir).is_dir()
    forked = fork_clone(clone, clone_dir_new=tmp_path / "fork", state_dir=tracked.state)
    assert forked.as_document()["statisticalAlarms"] == [alarm]
    assert (tmp_path / "fork" / "clone.json").is_file()


def test_an_export_and_a_fork_of_a_clone_with_no_alarm_say_so_with_an_empty_list(
    tracked: Recorded, clone: Path, tmp_path: Path
) -> None:
    exported = export_clone(clone, to=tmp_path / "out", state_dir=tracked.state)
    forked = fork_clone(clone, clone_dir_new=tmp_path / "fork", state_dir=tracked.state)
    assert exported.as_document()["statisticalAlarms"] == []
    assert forked.as_document()["statisticalAlarms"] == []


@pytest.mark.parametrize("alarm", [False, True])
def test_a_changed_row_is_refused_whether_or_not_a_statistical_line_fails_with_it(
    alarm: bool, tracked: Recorded, clone: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = tmp_path / "held"
    shutil.copytree(clone, held)
    tick = max(k for k in range(1, 57) if stream_file(held, k).read_bytes())
    original = stream_file(held, tick).read_bytes()
    level = next(name for name in (b'"truck"]', b'"van"]', b'"sedan"]') if name in original)
    restamp(held, tick, original.replace(level, b'"zzzz"]', 1))
    if alarm:
        _forty_times(monkeypatch)
    report = verify_clone(held, state_dir=tracked.state)
    assert not report.holds and bool(report.statistical_alarms) == alarm
    with pytest.raises(FluxError) as exported:
        export_clone(held, to=tmp_path / "out", state_dir=tracked.state)
    with pytest.raises(FluxError) as forked:
        fork_clone(held, clone_dir_new=tmp_path / "fork", state_dir=tracked.state)
    assert {error.value.code.code for error in (exported, forked)} == {"FLX-3407"}
    assert not (tmp_path / "out").exists() and not (tmp_path / "fork").exists()


def test_changes_that_the_expected_row_does_not_explain_fail_with_every_stored_row_the_bundles(
    tracked: Recorded, clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = lines_module._levels_of

    def lopsided(table: Any) -> Any:
        row = original(table)
        return {next(iter(row)): sum(row.values())}

    monkeypatch.setattr(lines_module, "_levels_of", lopsided)
    report = verify_clone(clone, state_dir=tracked.state)
    assert report.record.status == "pass" and report.order.status == "pass"
    assert _failing(report, "transitions") and not report.ok
    assert not _failing(report, "ends")


def test_the_report_and_its_document_carry_the_statistics_of_each_window(
    tracked: Recorded, clone: Path
) -> None:
    document = verify_clone(clone, state_dir=tracked.state).as_document()
    for window in document["windows"]:
        assert [item["line"] for item in window["statistics"]] == ["transitions", "ends"]
        assert set(window["statistics"][0]) == {
            "line",
            "stream",
            "status",
            "detail",
            "score",
            "cusum",
            "limit",
            "tests",
            "counts",
        }
        assert not set(window["lines"]) & {"transitions", "ends"}
    json.dumps(document)


def test_a_verify_from_a_checkpoint_runs_no_statistics(tracked: Recorded, tmp_path: Path) -> None:
    where = tmp_path / "clone"
    start_clone(
        tracked.bundle, run_id=tracked.run_id, state_dir=tracked.state, clone_dir=where, ticks=5
    )
    resume_clone(where, ticks=4)
    report = verify_clone(where, state_dir=tracked.state, from_checkpoint=True)
    assert report.from_checkpoint is not None
    assert all(window["statistics"] == [] for window in report.as_document()["windows"])


# -- a clone with entries -------------------------------------------------------------------------


def test_a_clone_with_an_entry_of_each_kind_in_force_does_not_alarm(tmp_path: Path) -> None:
    dwell, hazard = f"{HISTORY}.dwell.rate", f"{HISTORY}.end.hazardPerYear"
    row = f"{HISTORY}.transitions.model"

    def open_it(document: Dict[str, Any]) -> None:
        document["fluxVersion"] = "0.6.1"
        document["spec"]["clone"] = {
            "streams": [EVENTS],
            "open": {
                dwell: {"times": ["0.5", "3"], "klPerWindow": "2", "by": ["model"]},
                hazard: {"times": ["0.5", "3"], "klPerWindow": "2"},
                row: {"klPerDecision": "0.2", "klPerWindow": "1", "by": ["model"]},
            },
        }

    block = {
        "histories": [
            {"emit": HISTORY, "dwell": {"mean": "6", "open": "0"}, "end": {"hazardPerYear": "6"}}
        ]
    }
    held = build(
        tmp_path / "rec",
        block=block,
        end={"mode": "closeLast", "share": "0.3"},
        simulation=open_it,
        **tracked_model(),
    )
    where = tmp_path / "clone"
    start_clone(held.bundle, run_id=held.run_id, state_dir=held.state, clone_dir=where, ticks=5)
    for parameter, group, value in (
        (dwell, {"model": "van"}, 2500),
        (hazard, {}, 2000),
        (row, {"model": "van"}, {"sedan": 990_000, "truck": 10_000}),
    ):
        verdict = add_entry(where, parameter, group, value).verdict
        assert verdict.status in ("accepted", "pulledBack"), verdict.reason
    resume_clone(where, ticks=45)
    report = verify_clone(where, state_dir=held.state)
    assert report.ok and report.entries["status"] == "pass"
    held_lines = [line for window in report.windows for line in window.statistics]
    assert held_lines and all(line.status != "fail" for line in held_lines)
