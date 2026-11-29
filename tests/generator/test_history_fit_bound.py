# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The capacities of the fit read only the lengths a room can fit (ADR 0017, the amendment of 2026-11-28).

An entity's capacity is the most versions its own drawn lengths fit before its limit, up to ``c``.
The pass that works the capacities out:

* **reads what can count.** No length is below the shortest the table gives, so an entity fits at
  most its room over that length, and it stops at the first length that takes it past its room.
  What the pass reads grows with what the rooms fit, not with every entity times ``c``.
* **holds one piece at a time.** The lengths are drawn in pieces of at most ``1 << 13``, whatever
  ``c`` is.
* **sums exactly.** A sum past the int64 range never wraps into a capacity.
* **keeps to a budget.** What the pass can read is known from declared values before any length
  is drawn. A history whose work passes its budget, the larger of ``2**24`` and 512 lengths for
  each version row but never more than ``2**30``, has its counts dealt by rank, says so, and records it; one within it keeps
  the fit's bytes. The budget is lowered to test both sides: the real one is never reached here.

Each capacity is the one the rule gives, checked against a plain sum over Python integers.
"""

from __future__ import annotations

from dataclasses import replace
from fractions import Fraction
from typing import Any, List, Sequence

import numpy as np
import pytest

from flux_engine.generator import history, history_fit
from flux_engine.seam.contract import LogicalKind
from flux_engine.seam.counts import ChildShape
from flux_engine.seam.history import (
    VERSION_COUNTS_FIT,
    VERSION_COUNTS_RANK,
    Histogram,
    HistoryEntry,
)

from .test_history_fit import _key, _lengths  # noqa: F401  (the key fixture, and the lengths drawn)
from .test_history_layout import (  # noqa: F401  (the autouse fixture: fresh layouts per test)
    EMIT,
    SIM_ID,
    entry,
    fresh_layouts,
    root_for,
)

#: The most lengths the pass may draw at once.
PIECE = 1 << 13
DAY_MS = 86_400_000


class _Counted:
    """A length table that counts the lengths drawn through it, and the most drawn at once."""

    def __init__(self, table: Any) -> None:
        self.table = table
        self.firsts = getattr(table, "firsts", (1,))
        self.drawn = 0
        self.most = 0

    def values(self, draws: Any) -> Any:
        self.drawn += int(draws.shape[0])
        self.most = max(self.most, int(draws.shape[0]))
        return self.table.values(draws)


class _Fives:
    """Lengths of one to five units, read from the draw itself."""

    firsts = (1,)

    def values(self, draws: Any) -> Any:
        return (draws.astype(np.int64) % 5) + 1


class _Constant:
    """Every length the same."""

    def __init__(self, length: int) -> None:
        self.length = length
        self.firsts = (length,)

    def values(self, draws: Any) -> Any:
        return np.full(draws.shape[0], self.length, dtype=np.int64)


def _exact(key: Any, table: Any, rooms: Sequence[int], closing: int, largest: int) -> List[int]:
    """Each capacity as the rule says it, summed in Python integers until a length passes the room."""
    found = []
    drawn = _lengths(key, len(rooms), max(0, largest - 1), table).tolist()
    for room, lengths in zip(rooms, drawn, strict=True):
        bound, total, fitted = room - 1 - closing, 0, 0
        for length in lengths:
            total += length
            if total > bound:
                break
            fitted += 1
        found.append(1 + fitted)
    return found


def _reach(rooms: Sequence[int], closing: int, largest: int, shortest: int) -> List[int]:
    """The most lengths each entity can fit: its room over the shortest length, and ``c - 1`` at most."""
    return [min(largest - 1, max(room - 1 - closing, 0) // shortest) for room in rooms]


#: One entity in a hundred at 5,000 versions, so ``c`` is 4,901, against lengths of 30 to 120 days.
LONG_TAIL = entry(
    entities=100,
    parent=None,
    versions=ChildShape("levels", ("1", "5000"), ("0.99", "0.01")),
    length=Histogram(("30", "120"), ("1",)),
    until="2021-12-31",
)


#: ``timeBounds.start`` of the long-tail plans, in milliseconds.
_WINDOW = history.window_start({"start": "2000-01-01T00:00:00Z"})


def _planned(held: HistoryEntry = LONG_TAIL) -> Any:
    """The long-tail history, or *held*, planned afresh."""
    history._PLANS.clear()
    return history.plan_history(
        root_for(),
        SIM_ID,
        EMIT,
        held,
        kind=LogicalKind.DATE,
        rows=5000,
        entities=100,
        time_bounds={"start": "2000-01-01T00:00:00Z", "end": "2099-01-01T00:00:00Z"},
    )


def test_an_entity_reads_only_the_lengths_its_room_can_fit(key: Any) -> None:
    # Rooms of 10 to 16 units and lengths of one to five: no entity fits more than 15 lengths,
    # though c is 20,001. Reading every entity to c - 1 would draw 64 * 20,000 lengths.
    entities, largest = 64, 20_001
    rooms = 10 + np.arange(entities, dtype=np.int64) % 7
    table = _Counted(_Fives())
    found = history_fit.capacities(key, table, rooms, 0, largest)
    assert found.tolist() == _exact(key, _Fives(), rooms.tolist(), 0, largest)
    fitted = int(found.sum()) - entities
    assert table.drawn <= 2 * fitted + entities
    assert table.drawn <= sum(2 * reach + 1 for reach in _reach(rooms.tolist(), 0, largest, 1))


def test_the_pass_holds_one_piece_of_lengths_at_a_time(key: Any) -> None:
    # One entity whose room fits every one of its c - 1 = 100,000 lengths.
    largest = 100_001
    table = _Counted(_Fives())
    found = history_fit.capacities(key, table, np.array([1_000_000], dtype=np.int64), 0, largest)
    assert found.tolist() == [largest]
    assert table.most <= PIECE
    assert table.drawn == largest - 1


def test_a_sum_past_the_int64_range_does_not_overstate_a_capacity(key: Any) -> None:
    # A TIMESTAMP room from the year 1 to the year 9999 and lengths of 2,700 to 8,200 years: two
    # lengths at most fit. Summing 60,000 of them held at the room passes 2**63, and a sum that
    # wrapped below the room would count as fitting.
    kind = LogicalKind.TIMESTAMP
    held = HistoryEntry(
        emit=EMIT,
        entities=2,
        length=Histogram(("1000000", "3000000"), ("1",)),
        until="9999-12-31T23:59:59.999Z",
    )
    table = history.length_table(held, kind)
    room = history.unit_of(held.until, kind) - history.unit_of("0001-01-01T00:00:00Z", kind)
    rooms = [room, room - 5]
    largest = 60_001
    assert sum(min(length, room) for length in _lengths(key, 1, largest - 1, table)[0].tolist()) > (
        1 << 63
    )
    found = history_fit.capacities(key, table, np.array(rooms, dtype=np.int64), 0, largest)
    assert found.tolist() == _exact(key, table, rooms, 0, largest) == [2, 2]
    shortest = min(table.firsts)
    found = history_fit.capacities(
        key, table, np.array(rooms, dtype=np.int64), 0, largest, shortest
    )
    assert found.tolist() == [2, 2]


class _TinyOrHuge:
    """Lengths of one unit, or of ``2**62`` units, as the draw falls."""

    firsts = (1,)

    def values(self, draws: Any) -> Any:
        return np.where(draws % 2 == 0, 1, 1 << 62).astype(np.int64)


def test_a_block_is_never_longer_than_its_held_lengths_can_be_summed(key: Any) -> None:
    # Rooms of 1.5 * 2**62 units: one length of 2**62 fits and a second does not, and two of them
    # held at the room left already sum past 2**63, so a block may hold only one of them.
    rooms = np.full(64, (1 << 62) + (1 << 61), dtype=np.int64)
    found = history_fit.capacities(key, _TinyOrHuge(), rooms, 0, 200)
    assert found.tolist() == _exact(key, _TinyOrHuge(), rooms.tolist(), 0, 200)
    assert max(found.tolist()) > 2


def test_a_long_tail_of_versions_reads_lengths_in_proportion_to_the_rooms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # One entity in a hundred takes 4,901 versions, so c is 4,901, while lengths of 30 to 120 days
    # fit at most a few hundred in any room. The capacities read what the rooms fit.
    real = history.length_table
    seen: List[_Counted] = []

    def counted(held: HistoryEntry, kind: LogicalKind) -> Any:
        table = _Counted(real(held, kind))
        seen.append(table)
        return table

    monkeypatch.setattr(history, "length_table", counted)
    planned = _planned()
    entities, largest = planned.entities, planned.c
    assert largest == 4901 and int(planned.versions.counts.sum()) == 5000
    drawn = sum(table.drawn for table in seen)
    rooms = planned.rooms.tolist()
    assert drawn <= sum(2 * reach + 1 for reach in _reach(rooms, 0, largest, 30))
    assert drawn * 10 < entities * (largest - 1)
    assert max(table.most for table in seen) <= PIECE


def test_the_reach_keeps_every_length_that_fits(key: Any) -> None:
    # Lengths of exactly 3: a room whose bound is 3 * k fits k of them, and one unit less fits k - 1.
    rooms = np.array([3 * 7 + 1, 3 * 7, 3 * 1 + 1, 3, 1, 0], dtype=np.int64)
    found = history_fit.capacities(key, _Constant(3), rooms, 0, 50, 3)
    assert found.tolist() == [8, 7, 2, 1, 1, 1]
    # closeLast takes one more unit of each room.
    found = history_fit.capacities(key, _Constant(3), rooms + 1, 1, 50, 3)
    assert found.tolist() == [8, 7, 2, 1, 1, 1]
    # c - 1 bounds the reach as well.
    found = history_fit.capacities(key, _Constant(3), rooms, 0, 4, 3)
    assert found.tolist() == [4, 4, 2, 1, 1, 1]


def _random_table(draw: Any, kind: LogicalKind) -> Any:
    edges = sorted({int(edge) for edge in draw.integers(1, 400, size=int(draw.integers(2, 6)))})
    if len(edges) < 2:
        edges = [edges[0], edges[0] + 1]
    weights = [str(Fraction(int(weight), 7)) for weight in draw.integers(0, 8, size=len(edges) - 1)]
    if all(weight == "0" for weight in weights):
        weights[0] = "1"
    held = HistoryEntry(
        emit=EMIT,
        entities=1,
        length=Histogram(
            tuple(str(edge) for edge in edges),
            tuple(str(float(Fraction(weight))) for weight in weights),
            "upper" if draw.integers(0, 2) else "lower",
        ),
        until="2030-01-01",
    )
    return history.length_table(held, kind)


@pytest.mark.parametrize("seed", range(120))
def test_the_pass_is_the_rule_on_random_rooms_and_tables(key: Any, seed: int) -> None:
    draw = np.random.default_rng(seed)
    kind = LogicalKind.TIMESTAMP if seed % 3 == 0 else LogicalKind.DATE
    table = _random_table(draw, kind)
    entities = int(draw.integers(1, 40))
    largest = int(draw.choice([1, 2, 3, int(draw.integers(1, 60)), int(draw.integers(60, 2500))]))
    unit = DAY_MS if kind is LogicalKind.TIMESTAMP else 1
    rooms = draw.integers(-3, 4000, size=entities) * unit + draw.integers(0, unit, size=entities)
    closing = int(draw.integers(0, 2))
    counted = _Counted(table)
    found = history_fit.capacities(
        key, counted, rooms.astype(np.int64), closing, largest, min(table.firsts)
    )
    assert found.tolist() == _exact(key, table, rooms.tolist(), closing, largest)
    assert counted.drawn <= 2 * (int(found.sum()) - entities) + entities
    widest = max(0, int(rooms.max()))
    work = history_fit.fit_work(entities, largest, widest, closing, min(table.firsts))
    assert counted.drawn <= 2 * work + entities
    assert counted.most <= PIECE


def test_the_budget_is_the_larger_of_a_floor_and_a_share_of_the_rows_and_never_above_the_ceiling() -> (
    None
):
    assert history_fit.fit_budget(0) == history_fit.fit_budget(1 << 15) == 1 << 24
    assert history_fit.fit_budget(1 << 16) == 1 << 25
    assert history_fit.fit_budget(1_000_000) == 512_000_000
    assert history_fit.fit_budget(1 << 21) == 1 << 30
    assert history_fit.fit_budget(10**7) == 1 << 30


def test_the_work_is_every_entity_at_the_widest_room_and_known_before_any_draw() -> None:
    assert history_fit.fit_work(100, 4901, 8036, 0, 30) == 100 * (8035 // 30)
    assert history_fit.fit_work(100, 11, 8036, 0, 30) == 100 * 10
    assert history_fit.fit_work(100, 4901, 8036, 1, 30) == 100 * (8034 // 30)
    assert history_fit.fit_work(0, 4901, 8036, 0, 30) == history_fit.fit_work(5, 1, 99, 0, 1) == 0
    assert history_fit.fit_work(3, 50, 0, 0, 1) == 0
    work = history.fit_work_of(LONG_TAIL, LogicalKind.DATE, 5000, 100, _WINDOW)
    span = history.unit_of("2021-12-31", LogicalKind.DATE) - history.unit_of(
        "2000-01-01", LogicalKind.DATE
    )
    assert work == history.FitWork(100 * min(4900, (span - 1) // 30), history_fit.fit_budget(5000))
    assert not work.over
    ranked = replace(LONG_TAIL, version_counts=VERSION_COUNTS_RANK)
    assert history.fit_work_of(ranked, LogicalKind.DATE, 5000, 100, _WINDOW) is None
    unshaped = replace(LONG_TAIL, versions=None)
    assert history.fit_work_of(unshaped, LogicalKind.DATE, 5000, 100, _WINDOW) is None


def _pick(held: HistoryEntry) -> Any:
    return history.HistoryPick(held, LogicalKind.DATE, 5000, 100, _WINDOW)


def test_a_history_within_its_budget_keeps_the_fit_and_one_past_it_is_dealt_by_rank(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fitted = _planned()
    ranked = _planned(replace(LONG_TAIL, version_counts=VERSION_COUNTS_RANK))
    assert fitted.versions.counts.tolist() != ranked.versions.counts.tolist()
    work = _pick(LONG_TAIL).fit_work
    assert work is not None and work.lengths > 1000
    monkeypatch.setattr(history_fit, "FIT_WORK_PER_ROW", 0)
    # A budget of exactly the work: the fit, count for count, and the pick says so.
    monkeypatch.setattr(history_fit, "LEAST_FIT_WORK", work.lengths)
    at = _planned()
    assert at.versions.counts.tolist() == fitted.versions.counts.tolist()
    assert at.versions.offsets.tolist() == fitted.versions.offsets.tolist()
    assert _pick(LONG_TAIL).as_document()["versionCounts"] == VERSION_COUNTS_FIT
    assert history.fit_fallback_note(EMIT, _pick(LONG_TAIL).fit_work) is None
    # One length less: the counts the rank coupling deals, and a note that says why.
    monkeypatch.setattr(history_fit, "LEAST_FIT_WORK", work.lengths - 1)
    over = _planned()
    assert over.versions.counts.tolist() == ranked.versions.counts.tolist()
    assert over.versions.offsets.tolist() == ranked.versions.offsets.tolist()
    assert (
        over.first_starts.tolist() == ranked.first_starts.tolist() == fitted.first_starts.tolist()
    )
    document = _pick(LONG_TAIL).as_document()
    assert document["versionCounts"] == VERSION_COUNTS_RANK
    assert document != _pick(replace(LONG_TAIL, version_counts=VERSION_COUNTS_RANK)).as_document()
    note = history.fit_fallback_note(EMIT, _pick(LONG_TAIL).fit_work)
    assert note == (
        f"note: history ({EMIT}): fitting the version counts to the rooms could read "
        f"{work.lengths} lengths, past the history's budget of {work.lengths - 1}, so its counts "
        "are dealt by rank, as a plan without the fit deals them"
    )


def test_a_history_past_the_ceiling_is_dealt_by_rank_whatever_its_floor_and_share(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fitted = _planned()
    ranked = _planned(replace(LONG_TAIL, version_counts=VERSION_COUNTS_RANK))
    work = _pick(LONG_TAIL).fit_work
    assert work is not None and work.lengths > 1000
    # The floor and the per-row share are both far above the work: only the ceiling can move it.
    monkeypatch.setattr(history_fit, "LEAST_FIT_WORK", 1 << 40)
    monkeypatch.setattr(history_fit, "FIT_WORK_PER_ROW", 1 << 40)
    monkeypatch.setattr(history_fit, "MOST_FIT_WORK", work.lengths)
    at = _planned()
    assert at.versions.counts.tolist() == fitted.versions.counts.tolist()
    assert _pick(LONG_TAIL).fit_work == history.FitWork(work.lengths, work.lengths)
    assert _pick(LONG_TAIL).as_document()["versionCounts"] == VERSION_COUNTS_FIT
    assert history.fit_fallback_note(EMIT, _pick(LONG_TAIL).fit_work) is None
    monkeypatch.setattr(history_fit, "MOST_FIT_WORK", work.lengths - 1)
    over = _planned()
    assert over.versions.counts.tolist() == ranked.versions.counts.tolist()
    assert over.versions.offsets.tolist() == ranked.versions.offsets.tolist()
    assert _pick(LONG_TAIL).as_document()["versionCounts"] == VERSION_COUNTS_RANK
    note = history.fit_fallback_note(EMIT, _pick(LONG_TAIL).fit_work)
    assert note == (
        f"note: history ({EMIT}): fitting the version counts to the rooms could read "
        f"{work.lengths} lengths, past the history's budget of {work.lengths - 1}, so its counts "
        "are dealt by rank, as a plan without the fit deals them"
    )
