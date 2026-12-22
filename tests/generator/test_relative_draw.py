# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The one-uniform draw over a distribution relative to a parent value (EXPR-SPEC-2 section 6).

Three things are held here. The engine's module equals the slow reference on small random
cases (with the draw monotone in ``u`` and every value inside the interval and in a bin). Every
refusal of reading a ``distribution`` setting carries its code and names the rule and the key.
And the module stays exact and cheap where the reference cannot go: units near ``2**62`` and
bins far wider than the interval.
"""

from __future__ import annotations

import ast
import inspect
from datetime import date
from decimal import Decimal
from fractions import Fraction
from typing import Any, Dict, List, Optional, Tuple

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from flux_engine.core.errors import FluxError
from flux_engine.expr2.errors import Expr2Error
from flux_engine.expr2.functions import days_between
from flux_engine.generator import relative_draw
from flux_engine.generator.relative_draw import (
    DATE_DOMAIN,
    FORM_DAYS,
    FORM_DIFFERENCE,
    FORM_RATIO,
    TWO53,
    RelativeDistribution,
    Space,
    draw_relative,
    plan_relative,
    read_distribution,
)
from tests.generator import relative_draw_reference as ref
from tests.generator.test_relative_draw_vectors import CASES, engine_draw, engine_plan

pytestmark = pytest.mark.unit

# ---------------------------------------------------------------------------
# The engine against the reference, on small random cases
# ---------------------------------------------------------------------------


def _decimal_text(units: int, places: int) -> str:
    return format(Decimal(units).scaleb(-places), "f")


@st.composite
def _distribution(draw: Any) -> Dict[str, Any]:
    places = draw(st.integers(0, 2))
    count = draw(st.integers(2, 5))
    edges = sorted(draw(st.sets(st.integers(-40, 40), min_size=count, max_size=count)))
    weights = [_decimal_text(draw(st.integers(0, 12)), draw(st.integers(0, 1))) for _ in edges[1:]]
    assume(any(Decimal(w) > 0 for w in weights))
    out: Dict[str, Any] = {
        "of": "c - p",
        "bins": [_decimal_text(e, places) for e in edges],
        "binWeights": weights,
    }
    closed = draw(st.sampled_from([None, "lower", "upper"]))
    if closed is not None:
        out["closed"] = closed
    return out


@st.composite
def _cases(draw: Any) -> Dict[str, Any]:
    shape = draw(st.sampled_from(["difference", "ratio", "date", "keys", "date-keys"]))
    dist = draw(_distribution())
    keys: Optional[List[int]] = None
    if shape == "ratio":
        form, kind, exponent = FORM_RATIO, "number", draw(st.integers(-2, 2))
        base = draw(st.integers(-3, 8))
        p: Optional[Fraction] = Fraction(base, draw(st.sampled_from([1, 1, 2, 3])))
        centre = int(p * 10) if p is not None else 0
    elif shape in ("date", "date-keys"):
        form, kind, exponent = FORM_DAYS, "date", 0
        anchor = draw(
            st.sampled_from([date(2024, 2, 25).toordinal(), DATE_DOMAIN[0] + 3, DATE_DOMAIN[1] - 3])
        )
        p = Fraction(min(max(anchor + draw(st.integers(-5, 5)), DATE_DOMAIN[0]), DATE_DOMAIN[1]))
        centre = int(p)
    else:
        form, kind, exponent = FORM_DIFFERENCE, "number", draw(st.integers(-2, 2))
        p = Fraction(draw(st.integers(-30, 30)), draw(st.sampled_from([1, 1, 2, 4])))
        centre = int(p)
    if draw(st.integers(0, 14)) == 0:
        p = None
    if shape in ("keys", "date-keys"):
        spread = st.integers(centre - 60, centre + 60)
        keys = sorted(draw(st.sets(spread, max_size=14)))
        if kind == "date":
            keys = [k for k in keys if DATE_DOMAIN[0] <= k <= DATE_DOMAIN[1]]
        if shape == "keys" and form == FORM_DIFFERENCE and draw(st.booleans()):
            form = FORM_RATIO
            p = None if p is None else abs(p) + Fraction(1, 2)
    domain: Optional[Tuple[int, int]] = None
    if keys is None and kind == "number" and draw(st.booleans()):
        low = draw(st.integers(centre - 40, centre + 10))
        domain = (low, low + draw(st.integers(0, 80)))
    lo = centre + draw(st.integers(-60, 40))
    hi = lo + draw(st.integers(-2, 90))
    dist = {**dist, "of": form}
    space: Dict[str, Any] = {"kind": kind}
    if kind == "number":
        space["exponent"] = exponent
    if keys is not None:
        space["keys"] = [str(k) for k in keys]
    if domain is not None:
        space["domain"] = [str(domain[0]), str(domain[1])]
    return {
        "distribution": dist,
        "form": form,
        "space": space,
        "p": None if p is None else str(p),
        "interval": [str(lo), str(hi)],
    }


def _us(made: Optional[ref.Plan], extra: List[int]) -> List[int]:
    chosen = {0, TWO53 - 1, *extra}
    if made is not None:
        chosen.update(ref.edge_us(made))
    return sorted(chosen)


@given(one=_cases(), extra=st.lists(st.integers(0, TWO53 - 1), max_size=4))
@settings(max_examples=250)
def test_the_engine_equals_the_reference(one: Dict[str, Any], extra: List[int]) -> None:
    made = ref.plan(one)
    got = engine_plan(one)
    if made is None:
        assert got is None
    else:
        assert got is not None
        assert list(got.thresholds) == list(made.thresholds)
        assert list(got.counts) == [len(inside) for inside in made.inside]
    for u in _us(made, extra):
        want = None if made is None else ref.pick(made, u)
        assert engine_draw(one, u) == want, (u, one)


@given(one=_cases(), extra=st.lists(st.integers(0, TWO53 - 1), min_size=2, max_size=8))
@settings(max_examples=250)
def test_the_draw_is_monotone_inside_the_interval_and_in_a_bin(
    one: Dict[str, Any], extra: List[int]
) -> None:
    lo, hi = int(one["interval"][0]), int(one["interval"][1])
    made = ref.plan(one)
    values = []
    for u in _us(made, extra):
        got = engine_draw(one, u)
        if made is None:
            assert got is None
            continue
        assert got is not None
        assert lo <= got <= hi
        assert ref.lies_in_a_bin(one, got)
        values.append(got)
    assert values == sorted(values)


# ---------------------------------------------------------------------------
# The cases of the vector file, read through the same properties
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", [name for name, _, _ in CASES])
def test_every_vector_case_is_monotone_and_inside(name: str) -> None:
    one = next(c for n, _, c in CASES if n == name)
    lo, hi = int(one["interval"][0]), int(one["interval"][1])
    made = ref.plan(one)
    previous: Optional[int] = None
    for u in _us(made, [TWO53 // 3, TWO53 // 2, TWO53 // 5 * 4]):
        got = engine_draw(one, u)
        if got is None:
            assert made is None
            continue
        assert lo <= got <= hi
        assert previous is None or previous <= got
        previous = got


# ---------------------------------------------------------------------------
# Reading the setting
# ---------------------------------------------------------------------------


def _setting(**changes: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "of": "c - p",
        "bins": ["0", "5", "10"],
        "binWeights": ["1", "3"],
    }
    out.update(changes)
    return {k: v for k, v in out.items() if v is not None or k == "of"}


def test_a_good_setting_is_read_exactly() -> None:
    dist = read_distribution(
        _setting(bins=["-1.5", "0", "2.25"], binWeights=["0.1", "2"]), where="rule r"
    )
    assert dist == RelativeDistribution(
        (Fraction(-3, 2), Fraction(0), Fraction(9, 4)), (Fraction(1, 10), Fraction(2)), "lower"
    )
    assert read_distribution(_setting(closed="upper"), where="rule r").closed == "upper"
    spelled = read_distribution(
        _setting(bins=[0, "5.0", "1E+1"], binWeights=[1, "3.00"]), where="rule r"
    )
    assert spelled == read_distribution(_setting(), where="rule r")
    padded = read_distribution(_setting(bins=["0", " 5. ", "10"]), where="rule r")
    assert padded.bins == spelled.bins
    assert read_distribution(_setting(binWeights=["0", "1"]), where="rule r").weights[0] == 0


@pytest.mark.parametrize(
    "setting",
    [
        _setting(bins=["0"], binWeights=[]),
        _setting(bins=[]),
        _setting(bins=["5", "5", "10"]),
        _setting(bins=["10", "5", "0"]),
        _setting(bins=["0", "x", "10"]),
        _setting(bins=["0", "NaN", "10"]),
        _setting(bins=["0", 5.0, "10"]),
        _setting(bins=[0.0, 5.5, 10.0]),
        _setting(bins=[0, True, 10]),
        _setting(bins=["0", "Infinity", "10"]),
        _setting(bins=["0", "5", "5.0"]),
        _setting(bins=["0", "1E+1", "10.0"]),
        _setting(binWeights=[1.0, 3]),
        _setting(binWeights=[True, 3]),
        _setting(binWeights=["1", "NaN"]),
        _setting(binWeights=["1", "1E+99999999"]),
        _setting(bins=["0", "5", None]),
        _setting(bins="0 5 10"),
        _setting(bins=7),
        _setting(binWeights=["1"]),
        _setting(binWeights=["1", "1", "1"]),
        _setting(binWeights=["1", "-1"]),
        _setting(binWeights=["0", "0"]),
        _setting(binWeights=["0", "0.000"]),
        _setting(binWeights=["1", "inf"]),
        _setting(binWeights="13"),
        _setting(closed="both"),
        _setting(closed="Lower"),
        _setting(closed=True),
        _setting(closed=1),
        {"bins": ["0", "5", "10"], "binWeights": ["1", "3"]},
        {"of": "c - p", "binWeights": ["1", "3"]},
        {"of": "c - p", "bins": ["0", "5", "10"]},
        ["of", "bins"],
        "c - p",
        None,
    ],
    ids=repr,
)
def test_a_bad_value_is_FLX_6202(setting: Any) -> None:
    with pytest.raises(Expr2Error) as raised:
        read_distribution(setting, where="rule return_after_sale")
    assert raised.value.code.code == "FLX-6202"
    assert "rule return_after_sale" in str(raised.value)


@pytest.mark.parametrize("key", ["share", "Bins", "of ", "weights", "", 7, ("of",)])
def test_a_key_the_setting_does_not_take_is_FLX_3105(key: Any) -> None:
    setting = _setting()
    setting[key] = "x"
    with pytest.raises(FluxError) as raised:
        read_distribution(setting, where="rule return_after_sale")
    assert raised.value.code.code == "FLX-3105"
    assert "rule return_after_sale" in str(raised.value)
    assert repr(key) in str(raised.value)


def test_a_key_is_refused_before_a_value() -> None:
    setting = _setting(closed="both", extra="x")
    with pytest.raises(FluxError) as raised:
        read_distribution(setting, where="rule r")
    assert raised.value.code.code == "FLX-3105"


def test_the_message_names_the_key_of_a_bad_value() -> None:
    with pytest.raises(Expr2Error) as raised:
        read_distribution(_setting(binWeights=["1", "-1"]), where="rule r")
    assert "binWeights" in str(raised.value)
    with pytest.raises(Expr2Error) as raised:
        read_distribution(_setting(closed="both"), where="rule r")
    assert "closed" in str(raised.value)


# ---------------------------------------------------------------------------
# What the module does not accept
# ---------------------------------------------------------------------------

_DIST = read_distribution(_setting(), where="rule r")
_NUMBER = Space("number")


def test_u_is_a_uniform53() -> None:
    for u in (-1, TWO53, TWO53 + 5):
        with pytest.raises(ValueError):
            draw_relative(_DIST, FORM_DIFFERENCE, 0, _NUMBER, 0, 10, u)
    assert draw_relative(_DIST, FORM_DIFFERENCE, 0, _NUMBER, 0, 10, TWO53 - 1) == 10


def test_a_form_and_a_space_must_agree() -> None:
    with pytest.raises(ValueError):
        draw_relative(_DIST, FORM_DAYS, 0, _NUMBER, 0, 10, 0)
    with pytest.raises(ValueError):
        draw_relative(_DIST, FORM_DIFFERENCE, 0, Space("date"), 0, 10, 0)
    with pytest.raises(ValueError):
        draw_relative(_DIST, FORM_RATIO, 1, Space("date"), 0, 10, 0)
    with pytest.raises(ValueError):
        draw_relative(_DIST, "c * p", 0, _NUMBER, 0, 10, 0)


def test_p_is_whole_units_or_a_fraction() -> None:
    for bad in (1.5, "3", True):
        with pytest.raises(ValueError):
            draw_relative(_DIST, FORM_DIFFERENCE, bad, _NUMBER, 0, 10, 0)
    for bad_day in (Fraction(1, 2), 0, DATE_DOMAIN[1] + 1):
        with pytest.raises(ValueError):
            draw_relative(_DIST, FORM_DAYS, bad_day, Space("date"), 0, 10, 0)


def test_a_space_is_checked() -> None:
    with pytest.raises(ValueError):
        Space("timestamp")
    with pytest.raises(ValueError):
        Space("date", exponent=-2)
    with pytest.raises(ValueError):
        Space("number", keys=(1, 1, 2))
    with pytest.raises(ValueError):
        Space("number", keys=(3, 2))
    with pytest.raises(ValueError):
        Space("number", keys=(1, 2), domain=(0, 5))
    assert Space("date").domain == DATE_DOMAIN


def test_a_row_that_cannot_hold_has_no_plan() -> None:
    assert plan_relative(_DIST, FORM_DIFFERENCE, None, _NUMBER, 0, 10) is None
    assert plan_relative(_DIST, FORM_RATIO, 0, _NUMBER, 0, 10) is None
    assert plan_relative(_DIST, FORM_RATIO, Fraction(-1, 2), _NUMBER, -10, 10) is None
    assert plan_relative(_DIST, FORM_DIFFERENCE, 0, _NUMBER, 100, 200) is None
    assert plan_relative(_DIST, FORM_DIFFERENCE, 0, Space("number", keys=()), 0, 10) is None
    assert draw_relative(_DIST, FORM_DIFFERENCE, None, _NUMBER, 0, 10, 0) is None


# ---------------------------------------------------------------------------
# DAYS_BETWEEN is the engine's own
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "start", [date(2024, 2, 25), date(2023, 12, 31), date(1, 1, 1), date(9999, 12, 1)]
)
def test_days_between_is_the_difference_of_ordinal_days(start: date) -> None:
    dist = read_distribution(
        _setting(bins=["-40", "0", "40"], binWeights=["1", "1"]), where="rule r"
    )
    space = Space("date")
    p = start.toordinal()
    lo, hi = DATE_DOMAIN
    for u in (0, TWO53 // 7, TWO53 // 2, TWO53 - 1):
        got = draw_relative(dist, FORM_DAYS, p, space, lo, hi, u)
        assert got is not None
        landed = date.fromordinal(got)
        assert -40 <= days_between(start, landed) <= 40


def test_the_module_has_no_floating_point() -> None:
    tree = ast.parse(inspect.getsource(relative_draw))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant):
            assert not isinstance(node.value, float)
        if isinstance(node, ast.Name):
            assert node.id not in ("float", "Decimal")
        if isinstance(node, ast.Attribute):
            assert node.attr != "__truediv__"


# ---------------------------------------------------------------------------
# Exact and cheap where the reference cannot go
# ---------------------------------------------------------------------------


def test_a_bin_far_wider_than_the_interval_is_counted_not_walked() -> None:
    huge = 10**30
    dist = read_distribution(
        _setting(bins=[str(-huge), "0", str(huge)], binWeights=["1", "1"]), where="rule r"
    )
    p = 2**62
    lo, hi = p - 10, p + 10
    plan = plan_relative(dist, FORM_DIFFERENCE, p, _NUMBER, lo, hi)
    assert plan is not None
    # Each bin holds 10**30 + 1 or 10**30 values; the interval holds 10 and 11 of them, so the
    # shares are 10/10**30 and 11/(10**30 + 1) of one, and the thresholds follow from those.
    assert plan.counts == (10, 11)
    first = Fraction(10, huge)
    second = Fraction(11, huge + 1)
    assert plan.thresholds[0] == (TWO53 * first) // (first + second)
    assert plan.thresholds[-1] == TWO53
    low = draw_relative(dist, FORM_DIFFERENCE, p, _NUMBER, lo, hi, 0)
    high = draw_relative(dist, FORM_DIFFERENCE, p, _NUMBER, lo, hi, TWO53 - 1)
    assert low == lo
    assert high == hi


def test_one_bin_over_a_wide_interval_is_the_interval() -> None:
    dist = read_distribution(_setting(bins=["0", str(10**40)], binWeights=["1"]), where="rule r")
    p, lo, hi = 2**62 - 7, 2**62, 2**62 + 2**40
    n = hi - lo + 1
    for u in (0, 1, 12345, TWO53 // 3, TWO53 - 1):
        assert draw_relative(dist, FORM_DIFFERENCE, p, _NUMBER, lo, hi, u) == lo + u * n // TWO53


def test_a_ratio_over_units_near_two_to_the_sixty_two_is_exact() -> None:
    p = 2**62 + 1
    dist = read_distribution(
        _setting(bins=["1", "1.000000000000000001"], binWeights=["1"]), where="rule r"
    )
    plan = plan_relative(dist, FORM_RATIO, p, _NUMBER, 0, 2**63)
    assert plan is not None
    # c / p lies in [1, 1 + 10**-18] when p <= c <= p + p / 10**18, a little over 4 units.
    first, last = p, p + (p // 10**18)
    assert plan.starts == (first,)
    assert plan.counts == (last - first + 1,)
    assert plan.thresholds == (TWO53,)


def test_a_key_space_of_a_million_keys_is_searched_not_walked() -> None:
    keys = tuple(range(0, 3_000_000, 3))
    dist = read_distribution(
        _setting(bins=["0", "1000", "2000000"], binWeights=["1", "1"]), where="rule r"
    )
    space = Space("number", keys=keys)
    plan = plan_relative(dist, FORM_DIFFERENCE, 0, space, 10, 1_500_000)
    assert plan is not None
    # Keys 12, 15, ..., 999 lie in the first bin; 1002, ..., 1_500_000 in the second.
    assert plan.counts == ((999 - 12) // 3 + 1, (1_500_000 - 1002) // 3 + 1)
    assert draw_relative(dist, FORM_DIFFERENCE, 0, space, 10, 1_500_000, 0) == 12
    assert draw_relative(dist, FORM_DIFFERENCE, 0, space, 10, 1_500_000, TWO53 - 1) == 1_500_000


def test_a_threshold_is_floored_not_rounded() -> None:
    dist = read_distribution(
        _setting(bins=["0", "1", "2", "3"], binWeights=["1", "1", "1"]), where="rule r"
    )
    plan = plan_relative(dist, FORM_DIFFERENCE, 0, _NUMBER, 0, 3)
    assert plan is not None
    assert plan.thresholds == (TWO53 // 3, 2 * TWO53 // 3, TWO53)
    assert TWO53 % 3 == 2  # 2**53 / 3 rounds up, so a rounding threshold would differ


def test_a_bin_cut_to_part_of_its_values_keeps_that_part_of_its_weight() -> None:
    dist = read_distribution(
        _setting(bins=["0", "10", "20"], binWeights=["1", "1"]), where="rule r"
    )
    plan = plan_relative(dist, FORM_DIFFERENCE, 0, _NUMBER, 5, 14)
    assert plan is not None
    # The first bin holds 10 values (5 inside) and the second, closed at the top, 11 (5 inside):
    # shares 1/2 and 5/11, so the first bin ends at 11/21 of 2**53.
    assert plan.thresholds == (TWO53 * 11 // 21, TWO53)
    plan = plan_relative(dist, FORM_DIFFERENCE, 0, _NUMBER, 8, 14)
    assert plan is not None
    # 2 of 10, then 5 of 11: shares 1/5 and 5/11, so the first bin ends at 11/36 of 2**53.
    assert plan.thresholds == (TWO53 * 11 // 36, TWO53)
