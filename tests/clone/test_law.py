# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The law an entries log compiles to, and how it reaches a continuation's draws (ADR 0043 section 6).

Built on the hand-made memberships history of ``tests/clone/_world.py``, with no bundle, so the
tests run in milliseconds. The book's rules are checked here; ``test_entries.py`` runs them on a
clone.
"""

from __future__ import annotations

import random
from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
from typing import Any, Dict, List, Tuple

import pytest

from flux_engine.clone import ContinuedHistory, Hazard, tilt
from flux_engine.clone import law as law_mod
from flux_engine.clone.continuation import (
    EXPECTED_STEPS_UNDER_ENTRY,
    MAX_STEPS_PER_TICK,
    POSITION_END,
    POSITION_LENGTH,
    Continuation,
    EntityCursor,
    advance,
    horizon_states,
    retime,
    start_cursor,
)
from flux_engine.clone.entries import (
    ACCEPTED,
    PULLED_BACK,
    REFUSED,
    Entry,
    EntryBook,
    EntryError,
    digest_of,
    entry_from_line,
    parameter_for,
)
from flux_engine.clone.law import Schedule, boundary_unit, cumulative_hazard, time_changed
from flux_engine.core.canonical import sha256_hex
from flux_engine.core.kernel2 import exponential_units
from flux_engine.generator.dwell import _rate_of
from flux_engine.generator.history import level_table
from flux_engine.seam.contract import LogicalKind
from flux_engine.seam.dates import DwellFamilyDeclaration, ExponentialDeclaration
from tests.clone._world import EXPOSE, world

DAY_MS = 86_400_000
G_MS = 1_735_603_200_000  # 2024-12-31T00:00:00Z, the horizon of the memberships history
RULE = ContinuedHistory(
    emit=EXPOSE,
    dwell=ExponentialDeclaration("60", "0.1"),
    end=Hazard(per_year="0.5"),
)
OPEN: Dict[str, Dict[str, Any]] = {
    f"{EXPOSE}.dwell.rate": {"times": ["0.5", "3"], "klPerWindow": "2", "by": ["plan"]},
    f"{EXPOSE}.end.hazardPerYear": {"times": ["0", "4"], "by": ["plan", "billing"]},
    f"{EXPOSE}.transitions.plan": {"klPerDecision": "0.2", "klPerWindow": "0.3", "by": ["plan"]},
}


def _cont() -> Continuation:
    return world(rows=200, entities=60).continuation(RULE)


def _book(
    cont: Continuation,
    opened: Dict[str, Dict[str, Any]] = OPEN,
    window: int = 1,
    before: int = 0,
) -> EntryBook:
    """The book over *cont*, whose ticks read *before* units under the earlier law and *window* under an entry's."""
    return EntryBook.build(
        {"spec": {"clone": {"streams": ["x"], "open": opened}}},
        [cont],
        boundary=lambda held, tick: boundary_unit(held.kind, G_MS, DAY_MS, tick),
        spans=lambda held, tick: [(before, window)],
    )


# -- the time change ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "u53", [0, 1, 2**52, 2**53 - 1, 123_456_789_012_345, 7_000_000_000_000_001]
)
def test_with_no_piece_the_time_change_is_the_kernel_draw_bit_for_bit(u53: int) -> None:
    rate = _rate_of(Fraction(37), 1)
    held = time_changed(cumulative_hazard(u53), float(rate), 20_000, ())
    assert held is not None
    assert round(held) == exponential_units(u53, rate, 0)
    # A multiplier that starts at or before the origin scales the rate for the whole life.
    scaled = time_changed(cumulative_hazard(u53), float(rate), 20_000, ((19_000.0, 2.0),))
    assert scaled == cumulative_hazard(u53) / (float(rate) * 2.0)


def test_the_time_change_counts_each_piece_at_its_own_multiplier() -> None:
    # Rate 1 per unit, hazard 3: one unit at 1, then 2 per unit for the rest: 1 + 2 / 2.
    assert time_changed(3.0, 1.0, 10, ((11.0, 2.0),)) == 2.0
    # A piece that halts the hazard is skipped over.
    assert time_changed(3.0, 1.0, 10, ((11.0, 0.0), (15.0, 1.0))) == 7.0
    # A hazard reached before the first piece never reads it.
    assert time_changed(0.5, 1.0, 10, ((11.0, 9.0),)) == 0.5


def test_a_law_that_ends_at_zero_never_reaches_the_hazard() -> None:
    assert time_changed(3.0, 1.0, 10, ((11.0, 0.0),)) is None


def test_a_piece_starts_at_the_first_instant_its_tick_can_hold() -> None:
    assert boundary_unit(LogicalKind.TIMESTAMP, G_MS, DAY_MS, 1) == G_MS + 1
    assert boundary_unit(LogicalKind.TIMESTAMP, G_MS, DAY_MS, 3) == G_MS + 2 * DAY_MS + 1
    day = G_MS // DAY_MS
    assert boundary_unit(LogicalKind.DATE, G_MS, DAY_MS, 1) == day + 1
    assert boundary_unit(LogicalKind.DATE, G_MS, 6 * 3_600_000, 3) == day + 1
    assert boundary_unit(LogicalKind.DATE, G_MS, 6 * 3_600_000, 5) == day + 2


# -- the law in a continuation -------------------------------------------------------------------------


def test_an_empty_law_leaves_every_draw_and_cursor_as_the_kernel_makes_them() -> None:
    cont = _cont()
    assert not cont.law.active
    states = list(horizon_states(cont, world(rows=200, entities=60).plan))
    for state in states[:20]:
        cursor = start_cursor(cont, state)
        assert retime(cont, cursor) is cursor
        for _ in range(5):
            step, cursor = advance(cont, cursor)
            if step is None:
                break
            assert retime(cont, cursor) is cursor


def _steps(cont: Continuation, count: int = 30) -> List[Tuple[Any, ...]]:
    plan = world(rows=200, entities=60).plan
    found: List[Tuple[Any, ...]] = []
    for state in list(horizon_states(cont, plan))[:count]:
        cursor = start_cursor(cont, state)
        for _ in range(6):
            step, cursor = advance(cont, cursor)
            if step is None:
                break
            found.append((step.entity, step.version, step.start, step.levels, step.kind))
    return found


def test_a_multiplier_of_one_on_every_group_gives_the_kernel_steps() -> None:
    plain = _steps(_cont())
    cont = _cont()
    unit = boundary_unit(cont.kind, G_MS, DAY_MS, 1)
    groups = {(level,): ((unit, Fraction(1)),) for level in ("basic", "pro", "team")}
    cont.law.set(
        {
            law_mod.DWELL: Schedule((0,), groups),
            law_mod.HAZARD: Schedule((0,), groups),
        }
    )
    assert _steps(cont) == plain


def test_a_faster_dwell_shortens_versions_and_a_slower_one_lengthens_them() -> None:
    plain = _cont()
    fast, slow = _cont(), _cont()
    unit = boundary_unit(plain.kind, G_MS, DAY_MS, 1)
    for held, multiplier in ((fast, Fraction(3)), (slow, Fraction(1, 2))):
        groups = {(level,): ((unit, multiplier),) for level in ("basic", "pro", "team")}
        held.law.set({law_mod.DWELL: Schedule((0,), groups)})
    state = next(
        found
        for found in horizon_states(plain, world(rows=200, entities=60).plan)
        if start_cursor(plain, found).change_at is not None
    )
    base = start_cursor(plain, state)
    quick = retime(fast, base)
    late = retime(slow, base)
    assert base.change_at is not None and quick.change_at is not None and late.change_at is not None
    assert (
        quick.change_at - base.origin < base.change_at - base.origin < late.change_at - base.origin
    )
    # The quantile is the one recorded: the remaining life scales by the multiplier, as rounding allows.
    life = base.change_at - base.origin
    assert abs((quick.change_at - base.origin) - life / 3) <= 1
    assert abs((late.change_at - base.origin) - life * 2) <= 1


def test_a_hazard_multiplier_brings_an_end_forward() -> None:
    plain = _cont()
    held = _cont()
    unit = boundary_unit(plain.kind, G_MS, DAY_MS, 1)
    groups = {
        (plan, billing): ((unit, Fraction(4)),)
        for plan in ("basic", "pro", "team")
        for billing in ("annual", "monthly", "quarterly")
    }
    held.law.set({law_mod.HAZARD: Schedule((0, 1), groups)})
    levels = ("basic", "annual")
    ends = [plain.end_instant(entity, 3, levels, plain.horizon) for entity in range(40)]
    sooner = [held.end_instant(entity, 3, levels, held.horizon) for entity in range(40)]
    for before, after in zip(ends, sooner, strict=True):
        assert before is not None and after is not None
        # The piece starts one unit after G: that unit runs at the bundle's rate, the rest at four times it.
        assert abs((after - held.horizon) - (1 + (before - plain.horizon - 1) / 4)) <= 1
    # The draw is the kernel's own at position 3: the same quantile, read at four times the rate.
    rate = _rate_of(Fraction(3652425, 10000) / Fraction("0.5"), 1)
    u = plain.draw(0, 3, POSITION_END)
    assert ends[0] == plain.horizon + max(1, exponential_units(u, rate, 0))


def test_a_row_replaces_the_transitions_of_its_group_from_its_instant() -> None:
    cont = _cont()
    unit = boundary_unit(cont.kind, G_MS, DAY_MS, 3)
    table = level_table([("pro", Fraction(1, 10**6)), ("team", Fraction(999_999, 10**6))])
    cont.law.set({law_mod.TRANSITIONS + "plan": Schedule((0,), {("basic",): ((unit, table),)})})
    picked = [
        cont.change(entity, 2, ("basic", "annual"), unit)[1][0]
        for entity in range(200)
        if cont.change(entity, 2, ("basic", "annual"), unit)[0] == 0
    ]
    assert picked and set(picked) == {"team"}
    before = [cont.change(entity, 2, ("basic", "annual"), unit - 1) for entity in range(200)]
    assert before == [cont.change(entity, 2, ("basic", "annual")) for entity in range(200)]


# -- the book ---------------------------------------------------------------------------------------


def test_the_row_in_force_is_the_last_piece_a_walk_from_the_first_finds() -> None:
    """Over random pieces in rising order of start, equal starts included, and at every instant around them."""
    rng = random.Random(20261222)
    tables = [
        level_table([("a", Fraction(share, 10)), ("b", Fraction(10 - share, 10))])
        for share in range(1, 10)
    ]
    equal = 0
    for _ in range(300):
        starts = sorted(rng.randint(5, 25) for _ in range(rng.randint(0, 12)))
        equal += len(starts) != len(set(starts))
        pieces = tuple((start, rng.choice([None, *tables])) for start in starts)
        law = law_mod.Law()
        law.set({"transitions.plan": Schedule(by=(0,), groups={("basic",): pieces})})
        for instant in range(3, 28):
            walked = None
            for start, table in pieces:
                if start > instant:
                    break
                walked = table
            assert law.row_at("transitions.plan", ("basic", "monthly"), instant) is walked
        assert law.row_at("transitions.plan", ("pro", "monthly"), 15) is None
    assert equal > 100


def test_the_open_block_names_what_this_engine_changes_and_why_not() -> None:
    cont = _cont()
    book = _book(
        cont,
        {
            **OPEN,
            f"{EXPOSE}.length": {"times": ["0.5", "2"]},
            f"{EXPOSE}.dwell.rate.x": {"times": ["0.5", "2"]},
            f"{EXPOSE}.transitions.region": {"klPerDecision": "0.1", "by": ["region"]},
            "other_emit.end.hazardPerYear": {"times": ["0.5", "2"]},
            f"{EXPOSE}.transitions.billing": {"klPerDecision": "0.1", "by": ["plan"]},
        },
    )
    usable = sorted(key for key, held in book.parameters.items() if held.problem is None)
    assert usable == sorted(OPEN)
    reasons = {key: held.problem for key, held in book.parameters.items() if held.problem}
    assert "changes the paths" in reasons[f"{EXPOSE}.length"]
    assert "not a continued history" in reasons["other_emit.end.hazardPerYear"]
    assert "its own column" in reasons[f"{EXPOSE}.transitions.billing"]


def test_a_histogram_dwell_takes_no_rate_entry() -> None:
    held = world(rows=200, entities=60).continuation(replace(RULE, dwell=None))
    book = _book(held)
    assert "exponential" in (book.parameters[f"{EXPOSE}.dwell.rate"].problem or "")


def test_a_multiplier_is_accepted_in_its_range_and_refused_outside_it() -> None:
    book = _book(_cont())
    key = f"{EXPOSE}.dwell.rate"
    good = book.propose(key, {"plan": "basic"}, 2000, tick=4)
    assert good.status == ACCEPTED and good.entry is not None
    assert (good.entry.seq, good.entry.from_tick, good.entry.author) == (1, 4, "person")
    low = book.propose(key, {"plan": "basic"}, 499, tick=4)
    assert low.status == REFUSED and "outside the range" in low.reason
    assert book.propose(key, {"plan": "gold"}, 1000, tick=4).status == REFUSED
    assert book.propose(key, {"billing": "annual"}, 1000, tick=4).status == REFUSED
    assert book.propose(key, {"plan": "basic"}, 1.5, tick=4).status == REFUSED
    assert book.propose("nope", {}, 1000, tick=4).status == REFUSED


def test_the_window_cap_refuses_a_multiplier_that_would_pass_it_and_an_equal_entry_frees_a_share() -> (
    None
):
    book = _book(_cont())
    key = f"{EXPOSE}.dwell.rate"
    first = book.propose(key, {"plan": "basic"}, 3000, tick=2)
    assert first.entry is not None
    book.record(first.entry)
    over = book.propose(key, {"plan": "pro"}, 3000, tick=2)
    assert over.status == REFUSED and "klPerWindow" in over.reason
    back = book.propose(key, {"plan": "basic"}, 1000, tick=3)
    assert back.entry is not None
    book.record(back.entry)
    assert book.window_total(key, 3) == 0
    assert book.propose(key, {"plan": "pro"}, 3000, tick=3).status == ACCEPTED


def test_a_row_over_its_cap_is_pulled_back_and_the_window_leaves_less_for_the_next() -> None:
    book = _book(_cont())
    key = f"{EXPOSE}.transitions.plan"
    verdict = book.propose(key, {"plan": "basic"}, {"pro": 10_000, "team": 990_000}, tick=2)
    assert verdict.status == PULLED_BACK and verdict.entry is not None
    assert Decimal(verdict.divergence or "0") <= Decimal("0.2")
    book.record(verdict.entry)
    second = book.propose(key, {"plan": "pro"}, {"basic": 10_000, "team": 990_000}, tick=2)
    assert second.status == PULLED_BACK and second.entry is not None
    assert Decimal(second.divergence or "0") <= Decimal("0.3") - Decimal(verdict.divergence or "0")


def test_a_row_names_exactly_the_states_its_level_may_move_to() -> None:
    book = _book(_cont())
    key = f"{EXPOSE}.transitions.plan"
    for value in (
        {"pro": 500_000, "team": 500_001},
        {"pro": 1_000_000},
        {"pro": 0, "team": 1_000_000},
        {"pro": 500_000, "team": 400_000, "basic": 100_000},
    ):
        assert book.propose(key, {"plan": "basic"}, value, tick=2).status == REFUSED


def test_the_latest_entry_wins_and_a_person_outranks_a_skill_at_one_tick() -> None:
    cont = _cont()
    book = _book(cont)
    key = f"{EXPOSE}.dwell.rate"
    for value, author in ((2000, "archetype"), (1500, "person"), (2500, "scenario")):
        verdict = book.propose(key, {"plan": "basic"}, value, author=author, tick=5)
        assert verdict.entry is not None
        book.record(verdict.entry)
    winners = book.in_force(book.parameters[key], 5)
    assert winners[("basic",)].value == 1500
    later = book.propose(key, {"plan": "basic"}, 2500, author="archetype", tick=6)
    assert later.entry is not None
    book.record(later.entry)
    assert book.in_force(book.parameters[key], 6)[("basic",)].value == 2500
    book.compile(6)
    pieces = cont.law.multiplier_pieces(law_mod.DWELL, ("basic", "annual"))
    assert [multiplier for _, multiplier in pieces] == [1.5, 2.5]


def test_an_entry_has_one_canonical_line_and_a_tick_one_digest() -> None:
    book = _book(_cont())
    verdict = book.propose(f"{EXPOSE}.dwell.rate", {"plan": "pro"}, 1500, tick=7)
    assert verdict.entry is not None
    line = verdict.entry.line()
    assert line == (
        b'{"author":"person","from":7,"group":{"plan":"pro"},'
        b'"parameter":"membership_version.dwell.rate","seq":1,"value":1500}'
    )
    assert entry_from_line(line) == verdict.entry
    assert digest_of([line]) == "sha256:" + sha256_hex(line + b"\n")
    assert digest_of([]) is None
    with pytest.raises(EntryError):
        entry_from_line(b"[" * 50_000 + b"]" * 50_000)
    for bad in (
        line + b" ",
        line.replace(b'"seq":1', b'"seq":0'),
        b"[]",
        line.replace(b"person", b"model"),
    ):
        with pytest.raises(EntryError):
            entry_from_line(bad)


def test_a_stored_log_is_held_to_the_rules_again() -> None:
    book = _book(_cont())
    key = f"{EXPOSE}.dwell.rate"
    good = Entry(1, 2, "person", key, (("plan", "basic"),), 2000)
    out_of_range = Entry(2, 2, "person", key, (("plan", "pro"),), 9000)
    back_in_time = Entry(2, 1, "person", key, (("plan", "pro"),), 2000)
    assert book.load([good.line()]) == []
    assert "outside the range" in book.load([good.line(), out_of_range.line()])[0]
    assert "goes back" in book.load([good.line(), back_in_time.line()])[0]
    assert "seq" in book.load([out_of_range.line()])[0]


def test_parameter_for_reads_an_open_bound_strictly() -> None:
    cont = _cont()
    with pytest.raises(EntryError, match="holds 1"):
        parameter_for(f"{EXPOSE}.dwell.rate", {"times": ["2", "3"]}, [cont])
    with pytest.raises(EntryError, match="decimal"):
        parameter_for(f"{EXPOSE}.transitions.plan", {"klPerDecision": "-1", "by": ["plan"]}, [cont])


def test_a_book_compiles_only_the_groups_an_entry_names() -> None:
    cont = _cont()
    book = _book(cont)
    verdict = book.propose(
        f"{EXPOSE}.end.hazardPerYear", {"plan": "pro", "billing": "annual"}, 0, tick=3
    )
    assert verdict.entry is not None
    book.record(verdict.entry)
    book.compile(2)
    assert not cont.law.active
    book.compile(3)
    assert cont.law.multiplier_pieces(law_mod.HAZARD, ("pro", "annual")) == (
        (float(boundary_unit(cont.kind, G_MS, DAY_MS, 3)), 0.0),
    )
    assert cont.law.multiplier_pieces(law_mod.HAZARD, ("basic", "annual")) == ()
    # A hazard multiplied by zero never ends a version that is open after its piece.
    origin = boundary_unit(cont.kind, G_MS, DAY_MS, 3)
    assert cont.end_instant(5, 2, ("pro", "annual"), origin) is None


def test_retime_reads_the_recorded_quantile_at_the_version_s_own_position() -> None:
    cont = _cont()
    unit = boundary_unit(cont.kind, G_MS, DAY_MS, 1)
    cont.law.set({law_mod.DWELL: Schedule((0,), {("pro",): ((unit, Fraction(2)),)})})
    cursor = EntityCursor(
        entity=3,
        version=4,
        levels=("pro", "annual"),
        origin=cont.horizon + 10,
        change_at=cont.horizon + 500,
    )
    moved = retime(cont, cursor)
    u = cont.draw(3, 4, POSITION_LENGTH)
    assert moved.change_at == cont.horizon + 10 + max(1, cont._exponential_units(cont.family.otherwise, u, cont.horizon + 10, ("pro", "annual")))  # type: ignore[union-attr]
    assert retime(cont, replace(cursor, ended=True)).change_at == cursor.change_at


def test_a_bound_the_engine_cannot_read_takes_no_entry_and_stops_nothing() -> None:
    book = _book(_cont(), {**OPEN, f"{EXPOSE}.end.hazardPerYear": {"times": ["2", "3"]}})
    held = book.parameters[f"{EXPOSE}.end.hazardPerYear"]
    assert held.problem is not None and "holds 1" in held.problem
    refused = book.propose(f"{EXPOSE}.end.hazardPerYear", {}, 1000, tick=1)
    assert refused.status == REFUSED and "takes no entry" in refused.reason


def test_an_entry_never_takes_effect_before_the_last_one() -> None:
    book = _book(_cont())
    verdict = book.propose(f"{EXPOSE}.dwell.rate", {"plan": "pro"}, 1500, tick=5)
    assert verdict.entry is not None
    book.record(verdict.entry)
    with pytest.raises(EntryError, match="tick 5 or later"):
        book.propose(f"{EXPOSE}.dwell.rate", {"plan": "pro"}, 1500, tick=4)


def test_a_multiplier_that_takes_a_rate_out_of_the_kernel_s_range_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from flux_engine.clone import entries as entries_module

    opened = {f"{EXPOSE}.end.hazardPerYear": {"klPerWindow": "1000000", "by": ["plan"]}}
    book = _book(_cont(), opened)
    assert book.propose(f"{EXPOSE}.end.hazardPerYear", {"plan": "pro"}, 1, tick=1).accepted
    too_big = book.propose(f"{EXPOSE}.end.hazardPerYear", {"plan": "pro"}, 2**53, tick=1)
    assert too_big.status == REFUSED and "from 0 to" in too_big.reason
    # A rate at the kernel's least, scaled below it.
    monkeypatch.setattr(entries_module, "_base_rates", lambda _parameter: [Decimal(2.0**-899)])
    tiny = book.propose(f"{EXPOSE}.end.hazardPerYear", {"plan": "pro"}, 1, tick=1)
    assert tiny.status == REFUSED and "outside what the kernel's draws hold" in tiny.reason


def test_a_stored_entry_the_law_cannot_apply_stays_out_of_it_and_one_past_a_bound_stays_in() -> (
    None
):
    cont = _cont()
    book = _book(cont)
    key = f"{EXPOSE}.dwell.rate"
    good = Entry(1, 2, "person", key, (("plan", "basic"),), 2000)
    alien = Entry(2, 3, "person", key, (("plan", "gold"),), 1500)
    wide = Entry(3, 3, "person", key, (("plan", "pro"),), 9000)
    problems = book.load([good.line(), alien.line(), wide.line()])
    assert len(problems) == 2
    assert "'gold' is not a level" in problems[0] and "outside the range" in problems[1]
    assert book.digest_at(3) == digest_of([alien.line(), wide.line()])
    book.compile(3)
    assert [m for _, m in cont.law.multiplier_pieces(law_mod.DWELL, ("pro", "annual"))] == [9.0]
    assert [m for _, m in cont.law.multiplier_pieces(law_mod.DWELL, ("basic", "annual"))] == [2.0]


def test_a_version_a_multiplier_of_zero_stopped_is_ended_by_a_later_entry() -> None:
    cont = _cont()
    first = boundary_unit(cont.kind, G_MS, DAY_MS, 2)
    second = boundary_unit(cont.kind, G_MS, DAY_MS, 9)
    origin = cont.horizon + 10
    # An entity whose dwell draw is not the open share, so it changes under the bundle's law.
    entity = next(
        held
        for held in range(200)
        if cont._exponential_units(
            cont.family.otherwise,  # type: ignore[union-attr]
            cont.draw(held, 4, POSITION_LENGTH),
            origin,
            ("pro", "annual"),
        )
        is not None
    )
    cursor = EntityCursor(
        entity=entity, version=4, levels=("pro", "annual"), origin=origin, change_at=origin + 5
    )
    cont.law.set({law_mod.DWELL: Schedule((0,), {("pro",): ((first, Fraction(0)),)})})
    stopped = retime(cont, cursor)
    assert stopped.change_at is None
    cont.law.set(
        {law_mod.DWELL: Schedule((0,), {("pro",): ((first, Fraction(0)), (second, Fraction(1)))})}
    )
    revived = retime(cont, stopped)
    assert revived.change_at is not None and revived.change_at > second


def test_a_rate_s_klperdecision_caps_one_entry() -> None:
    opened = {
        f"{EXPOSE}.end.hazardPerYear": {"klPerDecision": "0.01", "klPerWindow": "5", "by": ["plan"]}
    }
    book = _book(_cont(), opened)
    over = book.propose(f"{EXPOSE}.end.hazardPerYear", {"plan": "pro"}, 3000, tick=1)
    assert over.status == REFUSED and "klPerDecision" in over.reason
    near = book.propose(f"{EXPOSE}.end.hazardPerYear", {"plan": "pro"}, 1100, tick=1)
    assert near.status == ACCEPTED


def test_a_stored_entry_past_the_window_cap_stays_in_the_law_so_the_window_shows_it() -> None:
    from types import SimpleNamespace

    from flux_engine.clone.verify import _divergence

    cont = _cont()
    book = _book(cont)
    key = f"{EXPOSE}.dwell.rate"
    lines = [
        Entry(1, 2, "person", key, (("plan", "basic"),), 3000).line(),
        Entry(2, 2, "person", key, (("plan", "pro"),), 3000).line(),
    ]
    problems = book.load(lines)
    assert problems and "klPerWindow" in problems[0]
    assert set(book.in_force(book.parameters[key], 2)) == {("basic",), ("pro",)}
    held = _divergence(SimpleNamespace(book=book), 2)  # type: ignore[arg-type]
    assert [item["over"] for item in held if item["parameter"] == key] == ["true"]


@pytest.mark.parametrize(
    "line",
    [
        b'{"author":"person","from":2,"group":{"plan":"pro"},"parameter":"p","seq":1,"value":99999999999999999999999}',
        b'{"author":"person","from":99999999999999999999,"group":{"plan":"pro"},"parameter":"p","seq":1,"value":1}',
        b'{"author":"person","from":2,"group":{"plan":"\\ud800"},"parameter":"p","seq":1,"value":1}',
    ],
)
def test_a_stored_line_outside_the_canonical_domain_is_an_entry_error(line: bytes) -> None:
    with pytest.raises(EntryError):
        entry_from_line(line)


def test_some_row_is_always_the_bundles_own_and_a_row_a_little_off_is_not() -> None:
    rare = {f"rare{place}": Fraction(1, 10**9) for place in range(6)}
    pro = Fraction(2, 10**6)
    bundle = {"team": 1 - pro - sum(rare.values()), "pro": pro, **rare}
    ones = dict.fromkeys(rare, 1)
    assert tilt.is_bundles_row({"team": 999_992, "pro": 2, **ones}, bundle)
    assert not tilt.is_bundles_row({"team": 999_980, "pro": 14, **ones}, bundle)
    thirds = dict.fromkeys(("a", "b", "c"), Fraction(1, 3))
    assert tilt.is_bundles_row({"a": 333_333, "b": 333_334, "c": 333_333}, thirds)
    assert not tilt.is_bundles_row({"a": 333_332, "b": 333_334, "c": 333_334}, thirds)


def test_a_row_that_empties_many_small_states_is_not_the_bundles_own() -> None:
    # Only the largest state gives up what the 150 rare ones are raised by, never the 150 small ones.
    small = {f"small{place}": Fraction(40, 10**6) for place in range(150)}
    rare = {f"rare{place}": Fraction(1, 10**9) for place in range(150)}
    kept = 1 - sum(small.values()) - sum(rare.values())
    bundle = {"top": kept, **small, **rare}
    ones = dict.fromkeys(rare, 1)
    own = {**dict.fromkeys(small, 40), **ones}
    assert tilt.is_bundles_row({"top": 10**6 - sum(own.values()), **own}, bundle)
    emptied = {**dict.fromkeys(small, 1), **dict.fromkeys(rare, 40)}
    assert not tilt.is_bundles_row({"top": 10**6 - sum(emptied.values()), **emptied}, bundle)


# -- the step cap ------------------------------------------------------------------------------------

RATE = f"{EXPOSE}.dwell.rate"
#: A window in which the rule's mean of 60 days gives half the steps an entry may be expected to give.
HALF = EXPECTED_STEPS_UNDER_ENTRY * 60 // 2


def test_the_expected_steps_leave_eight_deviations_below_the_cap() -> None:
    def fits(steps: int) -> bool:
        return (MAX_STEPS_PER_TICK - steps) ** 2 >= 64 * steps

    assert fits(EXPECTED_STEPS_UNDER_ENTRY) and not fits(EXPECTED_STEPS_UNDER_ENTRY + 1)


@pytest.mark.parametrize("author", ["person", "scenario", "archetype"])
def test_a_dwell_multiplier_past_the_step_cap_is_refused_for_every_author(author: str) -> None:
    book = _book(_cont(), window=HALF)
    verdict = book.propose(RATE, {"plan": "pro"}, 2001, author=author, tick=1)
    assert verdict.status == REFUSED and verdict.entry is None
    assert "4096 steps in one tick" in verdict.reason and "is 2000 thousandths" in verdict.reason
    assert book.propose(RATE, {"plan": "pro"}, 2000, author=author, tick=1).status == ACCEPTED


def test_a_window_no_wider_than_the_cap_takes_any_multiplier_in_range() -> None:
    # A step takes a unit at least, so 4096 units never hold more than 4096 steps.
    quick = world(rows=200, entities=60).continuation(
        replace(RULE, dwell=ExponentialDeclaration("1", None))
    )
    for window, status in ((MAX_STEPS_PER_TICK, ACCEPTED), (MAX_STEPS_PER_TICK + 1, REFUSED)):
        book = _book(quick, window=window)
        assert book.propose(RATE, {"plan": "pro"}, 3000, tick=1).status == status


def test_a_multiplier_of_one_or_less_is_taken_whatever_the_bundles_rate() -> None:
    # At 4,000 expected steps the bundle's own rate is under the cap and over an entry's room.
    book = _book(_cont(), window=4000 * 60)
    assert book.propose(RATE, {"plan": "pro"}, 1000, tick=1).status == ACCEPTED
    assert book.propose(RATE, {"plan": "pro"}, 500, tick=1).status == ACCEPTED
    assert book.propose(RATE, {"plan": "pro"}, 1001, tick=1).status == REFUSED


def test_the_steps_before_an_entry_count_at_the_bundles_rate() -> None:
    # Half the room is taken before the entry holds, at the bundle's rate.
    book = _book(_cont(), window=HALF // 2, before=HALF)
    first = book.propose(RATE, {"plan": "pro"}, 2000, tick=1)
    assert first.entry is not None
    book.record(first.entry)
    # The same value given again is as safe as it was.
    assert book.propose(RATE, {"plan": "pro"}, 2000, tick=2).status == ACCEPTED
    assert "is 2000 thousandths" in book.propose(RATE, {"plan": "pro"}, 2001, tick=2).reason


def _two_dwells(pro: str) -> Continuation:
    dwell = DwellFamilyDeclaration(
        "plan", (("basic", ExponentialDeclaration("60", None)),), ExponentialDeclaration(pro, None)
    )
    return world(rows=200, entities=60).continuation(replace(RULE, dwell=dwell))


def test_the_steps_before_an_entry_count_at_the_shortest_dwell_of_every_level() -> None:
    # Before the entry holds an entity may be in basic, whose dwell is half of pro's, and then move to pro.
    # Half the room goes to basic's steps, and at 120 days a step the rest gives pro twice its rate.
    book = _book(_two_dwells("120"), window=HALF, before=HALF)
    assert "is 2000 thousandths" in book.propose(RATE, {"plan": "pro"}, 2001, tick=1).reason
    assert book.propose(RATE, {"plan": "pro"}, 2000, tick=1).status == ACCEPTED


def test_no_level_is_sped_up_where_another_ones_dwell_can_fill_the_tick() -> None:
    # Pro is a hundred times slower than basic, whose own steps just fit the room, and then just do not.
    cont = _two_dwells("6000")
    fits = _book(cont, window=2 * HALF)
    assert fits.propose(RATE, {"plan": "pro"}, 3000, tick=1).status == ACCEPTED
    full = _book(cont, window=2 * HALF + 1)
    assert "is 1000 thousandths" in full.propose(RATE, {"plan": "pro"}, 1001, tick=1).reason
    assert full.propose(RATE, {"plan": "pro"}, 1000, tick=1).status == ACCEPTED
    assert full.propose(RATE, {"plan": "pro"}, 500, tick=1).status == ACCEPTED


def test_a_multiplier_past_a_cap_in_nats_is_refused_for_that_first() -> None:
    # The step cap names a largest value, and that value has to be one the other caps take.
    key = f"{EXPOSE}.dwell.rate"
    book = _book(_cont(), {key: {"klPerWindow": "0.2", "by": ["plan"]}}, window=HALF)
    assert "klPerWindow" in book.propose(key, {"plan": "pro"}, 2500, tick=1).reason


def test_a_group_is_judged_on_the_dwell_its_level_has() -> None:
    dwell = DwellFamilyDeclaration(
        "plan",
        (("basic", ExponentialDeclaration("60", None)),),
        ExponentialDeclaration("240", None),
    )
    cont = world(rows=200, entities=60).continuation(replace(RULE, dwell=dwell))
    book = _book(cont, window=HALF)
    assert book.propose(RATE, {"plan": "basic"}, 2001, tick=1).status == REFUSED
    assert book.propose(RATE, {"plan": "pro"}, 3000, tick=1).status == ACCEPTED
    # A parameter that groups by no level re-times every dwell, so the shortest decides.
    whole = _book(cont, {RATE: {"times": ["0.5", "3"]}}, window=HALF)
    assert whole.propose(RATE, {}, 2001, tick=1).status == REFUSED
    assert whole.propose(RATE, {}, 2000, tick=1).status == ACCEPTED


def test_a_stored_entry_past_the_step_cap_still_loads_and_a_slower_one_replaces_it() -> None:
    unbounded = _book(_cont())
    fast = unbounded.propose(RATE, {"plan": "pro"}, 3000, tick=4)
    assert fast.entry is not None
    book = _book(_cont(), window=HALF)
    assert book.load([fast.entry.line()]) == []
    assert book.propose(RATE, {"plan": "pro"}, 2500, tick=4).status == REFUSED
    slower = book.propose(RATE, {"plan": "pro"}, 1000, tick=4)
    assert slower.entry is not None
    book.record(slower.entry)
    assert list(book.in_force(book.parameters[RATE], 4).values()) == [slower.entry]
