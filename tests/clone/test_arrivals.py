# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""New entities of a continued history: the declaration, the candidates and their rate.

The engine is held to ``tests/clone/_reference.py``, and the rate to the Poisson law it declares.

**The rate test.** Each case expects 10,000 arrivals and allows 4 standard deviations of a Poisson
count, 400 or 4 percent. A correct law fails one case with probability 6e-5. A rate that is wrong by
8 percent is caught more than 99.9 percent of the time and one wrong by 5 percent about 84 percent.
The seed is a date, fixed before the first run and never searched for: a failure is a defect of the
law or of the test, not a reason for another seed.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
from functools import lru_cache
from types import SimpleNamespace
from typing import Any, Dict, List, Tuple

import pytest

from flux_engine.clone import (
    IDENTIFIER,
    ArrivalRate,
    Arrivals,
    ContinuationBlock,
    ContinuedHistory,
    EntityCursor,
    KeyRule,
    advance,
    plan_lines,
    read_continuation_block,
)
from flux_engine.clone import arrivals as arrivals_mod
from flux_engine.clone.arrivals import ArrivalRows
from flux_engine.clone.deltas import INSERT, version_deltas
from flux_engine.core import kernel2
from flux_engine.core.errors import FluxError
from flux_engine.core.seedtree import derive_root
from flux_engine.generator import relations as relations_mod
from flux_engine.generator.rates import weekday_of
from flux_engine.generator.relations import IdentifierKey
from flux_engine.seam.history import HistoryParent
from tests.clone import _reference as ref
from tests.clone import _world as w

pytestmark = pytest.mark.unit

#: The digest of a block that names the history and nothing else, worked out at e95d6e8d.
PINNED_BLOCK = "sha256:78bc67b7aa9fa81566e86462effa1740ecd10bd8c10c6222fd458f018eaeaef2"

RATE_SEED = 20261222
EXPECTED = 10_000
SIGMAS = 4

WEEK = ("1", "0.8", "0.6", "0.6", "0.9", "0.3", "0.1")
YEAR = ("0.5", "0.6", "0.7", "0.8", "0.9", "1", "1.25", "1", "0.9", "0.8", "0.7", "0.6")
HOURS = tuple("1" if d < 5 and 8 <= h < 18 else "0.1" for d in range(7) for h in range(24))

RATES: Dict[str, Any] = {
    "one rate, DATE": ("DATE", ArrivalRate("8"), "1"),
    "a season and a week, DATE": ("DATE", ArrivalRate("8", month=YEAR, day_of_week=WEEK), "1"),
    "a week and its hours, TIMESTAMP": (
        "TIMESTAMP",
        ArrivalRate("90", day_of_week=WEEK, hour_of_week=HOURS),
        "1",
    ),
    "an envelope 4 times the rate, TIMESTAMP": ("TIMESTAMP", ArrivalRate("25"), "4"),
}


def _arrivals(kind: str, rate: ArrivalRate, multiplier: str = "1", seed: int = w.SEED) -> Arrivals:
    held = w.world(kind)
    root = derive_root(w.SEAM, seed, seed_tree_version=kernel2.SEED_TREE_VERSION)
    rule = ContinuedHistory(emit=w.EXPOSE, arrivals=rate)
    cont = replace(held, root=root).continuation(rule)
    return Arrivals(cont, rate, entities=held.plan.entities, multiplier=Fraction(multiplier))


def _reference(kind: str, rate: ArrivalRate, held: Arrivals) -> ref.Reference:
    spec = w.spec_of(w.world(kind))
    return ref.Reference(
        held.cont.root.digest, w.SIM, w.EXPOSE, spec, {"arrivals": rate.as_member()}
    )


def _starts(held: Arrivals, through: int) -> List[int]:
    held.draw_through(through)
    return [arrival.start for arrival in held.accepted if arrival.start <= through]


# -- the declaration --------------------------------------------------------------------------------


def _read(arrivals: Any) -> ContinuationBlock:
    entry = w.entry_of()
    return read_continuation_block(
        {"histories": [{"emit": w.EXPOSE, "arrivals": arrivals}]}, histories=[entry]
    )


def test_a_rate_is_read_and_written_as_declared() -> None:
    member = {"perDay": "12.5", "month": list(YEAR), "dayOfWeek": list(WEEK)}
    block = _read(member)
    assert block.as_document() == {"histories": [{"emit": w.EXPOSE, "arrivals": member}]}
    assert block.digest() != _read({"perDay": "12.5"}).digest()


def test_a_block_with_no_arrivals_has_the_digest_it_had_before_the_member_existed() -> None:
    block = ContinuationBlock(histories=(ContinuedHistory(emit=w.EXPOSE),))
    assert block.as_document() == {"histories": [{"emit": w.EXPOSE}]}
    assert block.digest() == PINNED_BLOCK


@pytest.mark.parametrize(
    ("member", "said"),
    [
        ("12", "arrivals is a mapping of perDay"),
        ({}, "arrivals names perDay"),
        ({"month": list(YEAR)}, "arrivals names perDay"),
        ({"perDay": 12}, "a decimal string of 0 or more"),
        ({"perDay": "-1"}, "a decimal string of 0 or more"),
        ({"perDay": "1e3"}, "a decimal string of 0 or more"),
        ({"perDay": "1" * 1001}, "more than 1000 digits"),
        ({"perDay": "1", "perWeek": "7"}, "declares ['perWeek']"),
        ({"perDay": "1", "month": ["1"] * 11}, "a list of 12 weights"),
        ({"perDay": "1", "dayOfWeek": ["0"] * 7}, "every entry is zero"),
        ({"perDay": "1", "dayOfWeek": [1] * 7}, "arrivals.dayOfWeek[0]"),
    ],
)
def test_a_rate_that_does_not_read_is_refused_naming_the_member(member: Any, said: str) -> None:
    with pytest.raises(FluxError) as refused:
        _read(member)
    assert refused.value.code.code == "FLX-3403"
    assert said in refused.value.detail and w.EXPOSE in refused.value.detail


@pytest.mark.parametrize(
    ("per_day", "code", "said"),
    [
        ("500000", None, ""),
        ("500000.1", "FLX-3403", "above the most, 1000000"),
        ("9" * 1000, "FLX-3403", "above the most, 1000000"),
        ("0." + "0" * 12 + "1", "FLX-5021", f"({w.EXPOSE}).arrivals: perDay"),
        ("0." + "0" * 300 + "1", "FLX-5021", f"({w.EXPOSE}).arrivals: perDay"),
    ],
)
def test_the_envelope_is_held_to_the_most_and_to_the_kernels_bounds(
    per_day: str, code: Any, said: str
) -> None:
    """The multiplier is 2, so the most a day is half of what an envelope may be."""
    try:
        _arrivals("DATE", ArrivalRate(per_day), "2")
    except FluxError as refused:
        assert refused.code.code == code and said in refused.detail
    else:
        assert code is None


def _multiplier(opened: Any) -> Fraction:
    cont = _arrivals("DATE", ArrivalRate("1")).cont
    return arrivals_mod.largest_multiplier({"spec": {"clone": {"open": opened}}}, cont)


OPEN_KEY = f"{w.EXPOSE}.arrivals.perDay"


@pytest.mark.parametrize(
    ("opened", "largest"),
    [
        (None, "1"),
        ({}, "1"),
        ({f"{w.EXPOSE}.end.hazardPerYear": {"times": ["0.5", "9"]}}, "1"),
        ({OPEN_KEY: {"times": ["0.5", "2.5"]}}, "2.5"),
        ({OPEN_KEY: {"times": ["0.5", "1"]}}, "1"),
        ({OPEN_KEY: {"times": ["0", "3"], "klPerWindow": "2"}}, "3"),
    ],
)
def test_the_largest_multiplier_is_the_high_end_of_times(opened: Any, largest: str) -> None:
    assert _multiplier(opened) == Fraction(largest)


@pytest.mark.parametrize(
    ("bound", "said"),
    [
        ({"times": ["0.5", "2"], "by": []}, "has a by"),
        ({"klPerWindow": "2"}, "has no times"),
        ({}, "has no times"),
        ("2", "is not a mapping"),
        ({"times": ["0.5"]}, "cannot be read"),
        ({"times": ["0.5", "x"]}, "cannot be read"),
        ({"times": ["2", "3"]}, "cannot be read"),
        ({"times": ["0.5", "2"], "klPerWindow": "x"}, "cannot be read"),
        ({"times": ["0.5", "2"], "by": ["plan"]}, "has a by"),
    ],
)
def test_an_open_bound_that_states_no_largest_multiplier_is_refused(bound: Any, said: str) -> None:
    with pytest.raises(FluxError) as refused:
        _multiplier({OPEN_KEY: bound})
    assert refused.value.code.code == "FLX-3403"
    for part in (f"({w.EXPOSE}).arrivals", OPEN_KEY, said, "sets the envelope"):
        assert part in refused.value.detail


@pytest.mark.parametrize(
    "path", ["arrivals", "arrivals.month", "arrivals.perday", "arrivals.perDay.x"]
)
def test_another_key_under_arrivals_is_refused_beside_the_one_there_is(path: str) -> None:
    bound = {"times": ["0.5", "2"]}
    for opened in ({f"{w.EXPOSE}.{path}": bound}, {OPEN_KEY: bound, f"{w.EXPOSE}.{path}": bound}):
        with pytest.raises(FluxError, match="no parameter of new entities") as refused:
            _multiplier(opened)
        assert f"[{w.EXPOSE}.{path}]" in refused.value.detail and OPEN_KEY in refused.value.detail
    assert _multiplier({f"{w.EXPOSE}.arrivalsx": bound, f"other.{path}": bound}) == 1


def test_a_refused_key_is_written_without_its_control_characters_and_cut() -> None:
    with pytest.raises(FluxError, match="no parameter of new entities") as refused:
        _multiplier({f"{w.EXPOSE}.arrivals.\x1b[2J\n" + "x" * 5000: {"times": ["0.5", "2"]}})
    detail = refused.value.detail
    assert detail.isprintable() and "\\x1b[2J\\n" in detail and len(detail) < 500


def test_the_open_key_is_found_in_any_spelling_of_its_name_and_refused_in_two() -> None:
    held = _arrivals("DATE", ArrivalRate("1")).cont
    cont = replace(held, expose_id="caf\u00e9")
    bound = {"times": ["0.5", "2"]}
    spelled = {"cafe\u0301.arrivals.perDay": bound}
    read = arrivals_mod.largest_multiplier
    assert read({"spec": {"clone": {"open": spelled}}}, cont) == 2
    with pytest.raises(FluxError, match="twice"):
        read({"spec": {"clone": {"open": {**spelled, "caf\u00e9.arrivals.perDay": bound}}}}, cont)


def test_an_hour_of_the_week_is_for_a_timestamp_chain() -> None:
    rate = ArrivalRate("1", hour_of_week=HOURS)
    _arrivals("TIMESTAMP", rate)
    with pytest.raises(FluxError, match="hourOfWeek: .* have no hour") as refused:
        _arrivals("DATE", rate)
    assert refused.value.code.code == "FLX-3403"


def test_a_tick_that_expects_too_many_candidates_is_refused() -> None:
    held = _arrivals("DATE", ArrivalRate("1000"))
    arrivals_mod.check_arrival_rate(held, 1000)
    with pytest.raises(FluxError, match="more than 1000000 in a tick") as refused:
        arrivals_mod.check_arrival_rate(held, 1001)
    assert refused.value.code.code == "FLX-3406"


class _Rule(SimpleNamespace):
    """A planned rule that reads only its own row, with the fields a test names changed."""

    def __init__(self, **changes: Any) -> None:
        held: Dict[str, Any] = dict.fromkeys(("summary", "within", "duration", "period"))
        held.update(dict.fromkeys(("windowed", "previous", "foreign", "by_layout"), False))
        held.update(dict.fromkeys(("paths", "foreign_columns", "reads", "from_columns"), ()))
        super().__init__(**{**held, "id": "r", "column": "price", **changes})


def _planned(columns: Dict[str, Any] = {}, givens: Any = (), **changes: Any) -> Any:  # noqa: B006
    """What :func:`check_arrival_rows` reads of a history's plan: a natural key, a surrogate, a price and a grade."""
    drivers = {
        "member": object.__new__(relations_mod.EntityColumn),
        "sk": object.__new__(relations_mod.KeyGrid),
        "branch": _foreign("history"),
        **{name: driver for name, driver in columns.items() if driver is not None},
    }
    names = ("member", "sk", "branch", "price", "grade", *columns)
    held = {
        "plugin": None,
        "conditions": None,
        "copula": None,
        "rules": None,
        "relations": SimpleNamespace(drivers=tuple(drivers.items()), givens=givens),
        "columns": [
            SimpleNamespace(
                column=SimpleNamespace(name=name),
                statistics=SimpleNamespace(parents=changes.pop(f"{name}_given", ())),
            )
            for name in dict.fromkeys(names)
        ],
    }
    return SimpleNamespace(**{**held, **changes})


def _foreign(pick: str, null: Any = None) -> Any:
    view: Any = SimpleNamespace(rows=5)
    return relations_mod.ForeignKey(
        relationship=pick,
        from_columns=("x",),
        to_columns=("x",),
        pick=pick,
        parent=view,
        first_null=null,
    )


def _rules(*rules: Any, links: Any = (), asof: Any = ()) -> Any:
    only_dates = bool(asof) and not (rules or links)
    return SimpleNamespace(rules=rules, links=links, asof=asof, only_dates=only_dates)


ROWS_REFUSED: Dict[str, Any] = {
    "a plugin": ({"plugin": object()}, "arrivals", "plugin or a condition"),
    "a condition": ({"conditions": object()}, "arrivals", "plugin or a condition"),
    "a second key": (
        {"columns": {"card": object.__new__(relations_mod.IdentifierKey)}},
        "card",
        "laid out over the history's own rows",
    ),
    "a counted foreign key": ({"columns": {"tutor": _foreign("counted")}}, "tutor", "laid out"),
    "a distinct foreign key": ({"columns": {"tutor": _foreign("distinct")}}, "tutor", "laid out"),
    "a copied foreign key": ({"columns": {"tutor": _foreign("copied")}}, "tutor", "laid out"),
    "a parent that may be NULL": (
        {"columns": {"branch": _foreign("history", Decimal("0.1"))}},
        "branch",
        "nullFraction",
    ),
    "a column given one of the parent's": (
        {"givens": (SimpleNamespace(relationship="history", column="price"),)},
        "price",
        "given a column of the history's parent",
    ),
    "a column given one the history sets": (
        {"price_given": ("branch",)},
        "price",
        "given 'branch'",
    ),
    "a copula over a key": (
        {"copula": SimpleNamespace(columns=("price", "branch"))},
        "arrivals",
        "copula",
    ),
    "a link": ({"rules": _rules(links=(object(),))}, "arrivals", "conditional or an as-of link"),
    "an as-of link": ({"rules": _rules(_Rule(), asof=(object(),))}, "arrivals", "as-of link"),
    "a path": ({"rules": _rules(_Rule(paths=(("branch",),)))}, "price", "reads another row"),
    "the version before": ({"rules": _rules(_Rule(previous=True))}, "price", "reads another row"),
    "a window over siblings": ({"rules": _rules(_Rule(windowed=True))}, "price", "another row"),
    "a sum of children": ({"rules": _rules(_Rule(summary=("a", "b")))}, "price", "another row"),
    "a lifetime": ({"rules": _rules(_Rule(duration=object()))}, "price", "timeBounds.end"),
    "a date in a lifetime": ({"rules": _rules(_Rule(within=object()))}, "price", "timeBounds.end"),
    "the surrogate key": ({"rules": _rules(_Rule(reads=("sk",)))}, "price", "surrogate key"),
}


@pytest.mark.parametrize("name", list(ROWS_REFUSED))
def test_a_history_whose_new_row_cannot_be_drawn_alone_is_refused(name: str) -> None:
    changes, column, said = ROWS_REFUSED[name]
    with pytest.raises(FluxError) as refused:
        arrivals_mod.check_arrival_rows(w.EXPOSE, _planned(**changes), ("sk",))
    assert refused.value.code.code == "FLX-3403"
    assert f"({w.EXPOSE}).{column}: " in refused.value.detail and said in refused.value.detail


@pytest.mark.parametrize(
    "changes",
    [{"previous": True}, {"within": object()}, {"reads": ("sk",)}],
    ids=["previous", "within", "reads"],
)
def test_a_refused_rule_is_named_without_its_control_characters_and_cut(changes: Any) -> None:
    rule = _Rule(column=None, id="\x1b[2J\n" + "x" * 5000, **changes)
    with pytest.raises(FluxError, match="the rule reads") as refused:
        arrivals_mod.check_arrival_rows(w.EXPOSE, _planned(rules=_rules(rule)), ("sk",))
    detail = refused.value.detail
    assert detail.isprintable() and "\\x1b[2J\\n" in detail and len(detail) < 500


def test_a_history_whose_columns_read_their_own_row_is_taken() -> None:
    columns = {pick: _foreign(pick) for pick in ("uniform", "declared", "weighted")}
    rules = _rules(_Rule(reads=("grade",)), _Rule(paths=(("branch",),), by_layout=True))
    plan = _planned(columns, rules=rules, price_given=("grade",))
    arrivals_mod.check_arrival_rows(w.EXPOSE, plan, ("sk",))


def test_an_as_of_entry_beside_no_rule_is_taken() -> None:
    """It dates what the rules of other emits read, so no cell of the new entity's row follows it."""
    plan = _planned(rules=_rules(asof=(object(),)))
    arrivals_mod.check_arrival_rows(w.EXPOSE, plan, ("sk",))


def test_a_parent_that_takes_one_entity_is_refused() -> None:
    cont = _arrivals("DATE", ArrivalRate("1")).cont
    entry = replace(cont.entry, parent=HistoryParent(relationship="card"))
    outcome = SimpleNamespace(
        resolved=SimpleNamespace(
            keys=SimpleNamespace(
                relationships=[SimpleNamespace(name="card", cardinality="one_to_one")]
            )
        )
    )
    rule = ContinuedHistory(emit=w.EXPOSE, arrivals=ArrivalRate("1"))
    pick: Any = SimpleNamespace(entry=entry)
    with pytest.raises(FluxError, match="one_to_one") as refused:
        plan_lines._check_arrivals(rule, outcome, pick, cont, {})  # type: ignore[arg-type]
    assert refused.value.code.code == "FLX-3403"


# -- the candidates ---------------------------------------------------------------------------------


@pytest.mark.parametrize("name", list(RATES))
def test_the_candidates_are_the_second_evaluators(name: str) -> None:
    kind, rate, multiplier = RATES[name]
    held = _arrivals(kind, rate, multiplier)
    through = held.cont.horizon + 40 * held.cont.day
    wanted = _reference(kind, rate, held).candidates(through, Fraction(multiplier))
    assert len(wanted) > 100
    _starts(held, through)
    kept = [(item["candidate"], item["start"]) for item in wanted if item["kept"]]
    assert [(a.candidate, a.start) for a in held.accepted if a.start <= through] == kept
    unit = ref.DAY_MS // held.cont.day
    assert held.count_through(through * unit) == len(wanted)


def test_no_entity_comes_on_or_before_the_horizon() -> None:
    for kind, rate in (("DATE", ArrivalRate("900")), ("TIMESTAMP", ArrivalRate("90000"))):
        held = _arrivals(kind, rate)
        starts = _starts(held, held.cont.horizon + held.cont.day)
        assert starts and min(starts) > held.cont.horizon


def test_a_rate_of_zero_draws_nothing() -> None:
    held = _arrivals("DATE", ArrivalRate("0"))
    assert _starts(held, held.cont.horizon + 10_000) == []
    assert held.count_through(1 << 60) == 0
    assert held.expected_between(held.cont.horizon, held.cont.horizon + 365) == 0


@pytest.mark.parametrize("size", [1, 7, 4096])
def test_the_size_of_a_chunk_moves_no_candidate(size: int, monkeypatch: pytest.MonkeyPatch) -> None:
    kind, rate, multiplier = RATES["a week and its hours, TIMESTAMP"]
    whole = _arrivals(kind, rate, multiplier)
    through = whole.cont.horizon + 9 * whole.cont.day
    wanted = _starts(whole, through)
    monkeypatch.setattr(arrivals_mod, "_FIRST_CHUNK", size)
    monkeypatch.setattr(arrivals_mod, "_LARGEST_CHUNK", max(size, 64))
    cut = _arrivals(kind, rate, multiplier)
    assert _starts(cut, through) == wanted
    assert cut.count_through(through) == whole.count_through(through)


def test_any_split_of_the_time_gives_the_same_entities_and_counts() -> None:
    kind, rate, multiplier = RATES["an envelope 4 times the rate, TIMESTAMP"]
    whole, split = _arrivals(kind, rate, multiplier), _arrivals(kind, rate, multiplier)
    horizon, day = whole.cont.horizon, whole.cont.day
    counts = {}
    for step in range(1, 61):
        split.draw_through(horizon + step * day // 3)
        counts[step] = split.count_through(horizon + step * day // 3)
    assert _starts(whole, horizon + 20 * day) == _starts(split, horizon + 20 * day)
    # An earlier instant is counted from the seed again, and leaves the place that was reached.
    for step in (60, 7, 31, 1):
        assert whole.count_through(horizon + step * day // 3) == counts[step]
    assert whole.count_through(horizon) == whole.count_through(0) == 0


def test_only_the_candidates_not_yet_counted_are_held(monkeypatch: pytest.MonkeyPatch) -> None:
    held, most = _arrivals("TIMESTAMP", ArrivalRate("1"), "900000"), 0
    keep = held._keep

    def watched(first: int, offsets: Any) -> None:
        nonlocal most
        most = max(most, len(held._held))
        keep(first, offsets)

    monkeypatch.setattr(held, "_keep", watched)
    found = held.count_through(held.cont.horizon + 2 * held.cont.day)
    assert 1_700_000 < found < 1_900_000 and most <= 1 and len(held._held) == 1


def test_a_larger_multiplier_draws_other_candidates_and_one_of_1_the_bundles() -> None:
    rate = ArrivalRate("5")
    through = _arrivals("DATE", rate).cont.horizon + 60
    one, same, two = (_starts(_arrivals("DATE", rate, m), through) for m in ("1", "1", "2"))
    assert one == same != two


# -- a new entity -----------------------------------------------------------------------------------


def test_a_new_entity_arrives_first_and_then_lives_as_every_other() -> None:
    held = _arrivals("DATE", ArrivalRate("1"))
    held.draw_through(held.cont.horizon + 30)
    reference = _reference("DATE", ArrivalRate("1"), held)
    initial = [w.OWN_PLAN, w.OWN_BILLING]
    for arrival in held.accepted[:12]:
        cursor = held.cursor(arrival)
        assert cursor.entity == held.entities + arrival.candidate and cursor.arriving
        state = {
            "entity": cursor.entity,
            "version": 0,
            "start": arrival.start,
            "levels": reference.first_levels(arrival.candidate, initial),
            "arrives": True,
        }
        for wanted in reference.steps(state, 5):
            step, cursor = advance(held.cont, cursor)
            assert step is not None
            assert (step.start, step.kind, list(step.levels), step.version) == (
                wanted["start"],
                wanted["kind"],
                wanted["levels"],
                wanted["version"],
            )
            assert not cursor.arriving


def test_under_day_before_an_arrival_inserts_its_version_on_the_day_it_starts() -> None:
    """The day before is the end of the version a step closes, and an arrival closes none."""
    held = w.world("DATE", chain="dayBefore")
    rate = ArrivalRate("8")
    cont = held.continuation(ContinuedHistory(emit=w.EXPOSE, arrivals=rate))
    arrivals = Arrivals(cont, rate, entities=held.plan.entities)
    arrivals.draw_through(cont.horizon + 10)
    step, _ = advance(cont, arrivals.cursor(arrivals.accepted[0]))
    assert step is not None
    (delta,) = version_deltas(held.entry, step)
    assert (delta.action, delta.version, delta.at) == (INSERT, 0, arrivals.accepted[0].start)


def test_an_entity_past_the_room_of_the_natural_key_is_refused_when_it_comes() -> None:
    held = _arrivals("DATE", ArrivalRate("8"))
    key = IdentifierKey(bytes(32), 1, False, 10, True)
    rows = object.__new__(ArrivalRows)
    rows.key = KeyRule(w.EXPOSE, IDENTIFIER, ("member",), 10, key)
    held.draw_through(held.cont.horizon + 30)
    assert key.space == 16
    rows.hold_key(replace(held.accepted[0], candidate=5))
    with pytest.raises(FluxError, match="holds 16 values and row 16 is past them") as refused:
        rows.hold_key(replace(held.accepted[0], candidate=6))
    assert refused.value.code.code == "FLX-3403"


def test_an_arriving_cursor_is_written_and_read_back_and_no_other_names_it() -> None:
    held = _arrivals("DATE", ArrivalRate("1"))
    held.draw_through(held.cont.horizon + 30)
    cursor = held.cursor(held.accepted[0])
    document = cursor.as_document(continuation=held.cont)
    assert document["arriving"] is True
    assert EntityCursor.from_document(document, continuation=held.cont) == cursor
    _step, after = advance(held.cont, cursor)
    assert "arriving" not in after.as_document(continuation=held.cont)


@pytest.mark.parametrize(
    "change",
    [{"arriving": False}, {"arriving": 1}, {"version": 1}, {"ended": True}, {"changeAt": "99999"}],
)
def test_a_cursor_that_says_it_arrives_and_cannot_is_refused(change: Dict[str, Any]) -> None:
    held = _arrivals("DATE", ArrivalRate("1"))
    held.draw_through(held.cont.horizon + 30)
    document = held.cursor(held.accepted[0]).as_document(continuation=held.cont)
    with pytest.raises(ValueError, match="arriving"):
        EntityCursor.from_document({**document, **change}, continuation=held.cont)


# -- the rate ---------------------------------------------------------------------------------------


def _through_expected(held: Arrivals, wanted: int) -> int:
    """The first whole number of weeks after ``G`` by which *wanted* arrivals are expected."""
    week, through, expected = 7 * held.cont.day, held.cont.horizon, Fraction(0)
    while expected < wanted:
        expected += held.expected_between(through, through + week)
        through += week
    return through


@lru_cache(maxsize=None)
def _sample(name: str) -> Tuple[Arrivals, int, Tuple[int, ...]]:
    """One case under the rate seed: its arrivals, the end of its last week and the starts by it."""
    kind, rate, multiplier = RATES[name]
    held = _arrivals(kind, rate, multiplier, seed=RATE_SEED)
    through = _through_expected(held, EXPECTED)
    return held, through, tuple(_starts(held, through))


def _chi_square_z(score: float, degrees: int) -> float:
    """A chi-square *score* as a standard normal one: Wilson and Hilferty's cube root (1931)."""
    spread = 2 / (9 * degrees)
    return float(((score / degrees) ** (1 / 3) - (1 - spread)) / spread**0.5)


@pytest.mark.parametrize("name", list(RATES))
def test_arrivals_follow_their_declared_rate(name: str) -> None:
    held, through, starts = _sample(name)
    expected = float(held.expected_between(held.cont.horizon, through))
    found = len(starts)
    assert abs(found - expected) <= SIGMAS * expected**0.5, f"{found} where {expected:.1f} expected"


@pytest.mark.parametrize("name", list(RATES))
def test_the_weeks_spread_as_a_poisson_count_does(name: str) -> None:
    held, through, starts = _sample(name)
    horizon, week = held.cont.horizon, 7 * held.cont.day
    weeks = (through - horizon) // week
    counts = [0] * weeks
    for start in starts:
        counts[(start - horizon - 1) // week] += 1
    means = [
        float(held.expected_between(horizon + i * week, horizon + (i + 1) * week))
        for i in range(weeks)
    ]
    score = sum((n - m) ** 2 / m for n, m in zip(counts, means, strict=True))
    assert abs(_chi_square_z(score, weeks)) < SIGMAS


@pytest.mark.parametrize("name", ["a season and a week, DATE", "a week and its hours, TIMESTAMP"])
def test_the_days_of_the_week_take_the_shares_their_factors_give(name: str) -> None:
    held, through, starts = _sample(name)
    horizon, day = held.cont.horizon, held.cont.day
    counts, means = [0] * 7, [0.0] * 7
    for start in starts:
        counts[weekday_of(start // day)] += 1
    for first in range(horizon // day, through // day + 1):
        low, high = max(first * day - 1, horizon), min(first * day + day - 1, through)
        means[weekday_of(first)] += float(held.expected_between(low, high))
    assert sum(means) == pytest.approx(float(held.expected_between(horizon, through)))
    score = sum((n - m) ** 2 / m for n, m in zip(counts, means, strict=True))
    assert abs(_chi_square_z(score, 7)) < SIGMAS


@pytest.mark.parametrize("name", list(RATES))
def test_what_is_expected_is_the_sum_of_the_rate_over_the_units(name: str) -> None:
    kind, rate, multiplier = RATES[name]
    held = _arrivals(kind, rate, multiplier)
    reference = _reference(kind, rate, held)
    first = held.cont.horizon + 5
    step = 1 if kind == "DATE" else 60_000  # a minute, over which no factor changes
    units = range(first + 1, first + 1 + 900 * step, step)
    offset = 0 if kind == "DATE" else -first % step  # so each step lies inside one hour
    total = sum(
        Fraction(rate.per_day) * reference.seasonal(value + offset) * step / held.cont.day
        for value in units
    )
    low = first + offset - (0 if kind == "DATE" else 1)
    assert held.expected_between(low, low + 900 * step) == total
    middle = low + 333
    assert held.expected_between(low, middle) + held.expected_between(
        middle, low + 900 * step
    ) == held.expected_between(low, low + 900 * step)
    assert held.expected_between(low, low) == 0


def test_whole_milliseconds_lower_the_largest_rate_by_less_than_one_in_ten_thousand() -> None:
    """The mean gap at the largest envelope, worked out from the draw's own law, not sampled.

    A gap is ``max(1, round(x))`` for an exponential ``x`` of rate ``r`` a millisecond, so its mean is
    the sum over ``k`` of ``P(gap >= k)``: 1 for ``k = 1`` and ``exp(-r (k - 1/2))`` from there.
    """
    per_ms = Decimal(arrivals_mod.MOST_PER_DAY) / ref.DAY_MS
    r = float(per_ms)
    decay = float((-per_ms).exp())
    mean = 1 + float((-per_ms * Decimal("1.5")).exp()) / (1 - decay)
    low = 1 - (1 / r) / mean
    assert 0 < low < 1e-4
    assert low == pytest.approx(11 / 24 * r * r, rel=0.02)
