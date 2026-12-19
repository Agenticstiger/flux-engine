# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Property-based tests for the privacy ledger (ADR 0041, threat rows L3 and L7).

The properties that earn Hypothesis rather than a handful of examples: the order of the entries
changes nothing, an added entry never lowers the epsilon, a converted entry equals ``rho k^2``, a
partial entry never changes the total, and any parameters, however extreme, either return or are
refused with ``FLX-4006`` within the deadline.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal
from fractions import Fraction
from typing import Any, Dict, List

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from flux_engine.core.errors import FluxError
from flux_engine.governance import ledger as L
from tests.governance._ledger_support import (
    FINER_UNIT,
    LEDGER_UNIT,
    code_of,
    entry,
    gaussian,
    repeated,
    zc,
)

pytestmark = [pytest.mark.property]

CHEAP = settings(max_examples=30, deadline=timedelta(seconds=10))

rhos = st.builds(
    lambda mantissa, exponent: f"{mantissa}e{exponent}",
    st.integers(min_value=1, max_value=999),
    st.integers(min_value=-6, max_value=1),
)
deltas = st.sampled_from(["1e-5", "1e-6", "1e-9", "3e-4"])


def _zc_entries(values: List[str]) -> List[L.Entry]:
    return [entry(zc(value), f"release-{index}") for index, value in enumerate(values)]


@CHEAP
@given(values=st.lists(rhos, min_size=1, max_size=6), delta=deltas, data=st.data())
def test_the_order_of_the_entries_changes_nothing(
    values: List[str], delta: str, data: st.DataObject
) -> None:
    entries = _zc_entries(values)
    shuffled = data.draw(st.permutations(entries))
    first = L.compose(entries, delta, LEDGER_UNIT)
    second = L.compose(shuffled, delta, LEDGER_UNIT)
    assert first.epsilon == second.epsilon
    assert first.best_order == second.best_order
    assert first.curve == second.curve
    assert first.applied == second.applied


@CHEAP
@given(
    values=st.lists(rhos, min_size=1, max_size=5),
    extra=rhos,
    delta=deltas,
    approximate=st.booleans(),
)
def test_an_added_full_entry_never_lowers_epsilon(
    values: List[str], extra: str, delta: str, approximate: bool
) -> None:
    entries = _zc_entries(values)
    before = L.compose(entries, delta, LEDGER_UNIT)
    if approximate:
        added = entry(
            {"class_name": "EpsilonDeltaDpEvent", "epsilon": "0.25", "delta": "1e-12"},
            "added",
        )
    else:
        added = entry(zc(extra), "added")
    after = L.compose(entries + [added], delta, LEDGER_UNIT)
    assert after.epsilon >= before.epsilon


@CHEAP
@given(rho=rhos, k=st.integers(min_value=1, max_value=60), delta=deltas)
def test_a_converted_finer_unit_entry_equals_rho_k_squared(rho: str, k: int, delta: str) -> None:
    finer = L.compose([entry(zc(rho), unit=FINER_UNIT, group_size=k)], delta, LEDGER_UNIT)
    exact = Decimal(rho) * k * k
    plain = L.compose([entry(zc(format(exact, "f")))], delta, LEDGER_UNIT)
    assert finer.epsilon == plain.epsilon
    assert finer.best_order == plain.best_order
    (applied,) = finer.applied
    assert applied.converted is not None and applied.converted.rho == exact


@CHEAP
@given(values=st.lists(rhos, min_size=1, max_size=4), partial=rhos, delta=deltas)
def test_a_partial_entry_never_changes_the_total(
    values: List[str], partial: str, delta: str
) -> None:
    entries = _zc_entries(values)
    ignored = entry(zc(partial), "partial", covers="partial", leaves_out=("exact counts",))
    before = L.compose(entries, delta, LEDGER_UNIT)
    after = L.compose([ignored] + entries, delta, LEDGER_UNIT)
    assert (after.epsilon, after.best_order, after.curve, after.delta_c) == (
        before.epsilon,
        before.best_order,
        before.curve,
        before.delta_c,
    )
    assert len(after.partial) == 1


@CHEAP
@given(rho=rhos, delta=deltas)
def test_the_epsilon_is_an_upper_bound_of_the_exact_formula(rho: str, delta: str) -> None:
    total = L.compose([entry(zc(rho))], delta, LEDGER_UNIT)
    assert total.best_order is not None
    exact = Context(prec=200, rounding=ROUND_HALF_EVEN, Emin=-(10**6), Emax=10**6)
    alpha = exact.divide(Decimal(total.best_order), Decimal(1))
    r = exact.multiply(Decimal(rho), alpha)
    inside = exact.ln(exact.subtract(Decimal(1), exact.divide(Decimal(1), alpha)))
    outside = exact.divide(
        exact.ln(exact.multiply(Decimal(delta), alpha)), exact.subtract(alpha, Decimal(1))
    )
    value = exact.subtract(exact.add(r, inside), outside)
    if value > 0:
        assert total.epsilon >= value
    else:
        assert total.epsilon >= 0
    # The same figure by exact rational arithmetic on the curve, where the conversion is rational.
    assert Fraction(total.curve[L.ORDERS.index(total.best_order)]) >= Fraction(
        Decimal(rho)
    ) * Fraction(total.best_order)


@st.composite
def _extreme_number(draw: st.DrawFn) -> str:
    mantissa = draw(st.sampled_from(["1", "9.99", "0.5", "123456789012345678901234567890"]))
    exponent = draw(
        st.sampled_from([-999999999, -999999990, -1000, -1, 0, 1, 1000, 999999990, 999999999])
    )
    return f"{mantissa}e{exponent}"


@st.composite
def _extreme_event(draw: st.DrawFn) -> Dict[str, Any]:
    kind = draw(st.sampled_from(["zc", "gaussian", "laplace", "discrete", "repeat", "compose"]))
    number = draw(_extreme_number())
    if kind == "zc":
        return zc(number)
    if kind == "gaussian":
        return gaussian(number)
    if kind == "laplace":
        return {"class_name": "LaplaceDpEvent", "noise_multiplier": number}
    if kind == "discrete":
        return {
            "class_name": "DiscreteGaussianDpEvent",
            "sigma": number,
            "sensitivity": draw(_extreme_number()),
        }
    count = draw(st.sampled_from(["1", "7", "1000000", "9" * 60]))
    if kind == "repeat":
        return repeated(zc(number), count)
    return {
        "class_name": "ComposedDpEvent",
        "events": [zc(number), gaussian(draw(_extreme_number()))],
    }


@settings(max_examples=60, deadline=timedelta(seconds=20))
@given(document=_extreme_event(), delta=st.sampled_from(["1e-5", "1e-300", "0.999999"]))
def test_extreme_but_valid_parameters_return_or_are_refused_with_flx_4006(
    document: Dict[str, Any], delta: str
) -> None:
    try:
        event = L.parse_event(document)
        total = L.compose([entry(event)], delta, LEDGER_UNIT)
    except FluxError as error:
        assert code_of(error) == "FLX-4006"
    else:
        assert total.epsilon >= 0
        assert total.epsilon.is_finite() or total.epsilon.is_infinite()


@settings(max_examples=40, deadline=None)  # this test checks conversion, not speed
@given(
    q=st.sampled_from(["1e-9", "0.0001", "0.3", "0.999", "1"]),
    sigma=st.sampled_from(["0.9", "1", "4", "30"]),
    count=st.sampled_from(["1", "50"]),
)
def test_a_sampled_event_returns_a_curve_that_converts(q: str, sigma: str, count: str) -> None:
    document = repeated(
        {
            "class_name": "PoissonSampledDpEvent",
            "sampling_probability": q,
            "event": gaussian(sigma),
        },
        count,
    )
    try:
        total = L.compose([entry(document)], "1e-5", LEDGER_UNIT)
    except FluxError as error:
        assert code_of(error) == "FLX-4006"
    else:
        assert total.epsilon >= 0


@CHEAP
@given(values=st.lists(rhos, min_size=2, max_size=8), data=st.data())
def test_the_order_of_the_members_of_one_composed_event_changes_nothing(
    values: List[str], data: st.DataObject
) -> None:
    members = [gaussian(str(Decimal(value) + 1)) for value in values]
    shuffled = data.draw(st.permutations(members))
    first = L.rdp_curve(L.parse_event({"class_name": "ComposedDpEvent", "events": members}))
    second = L.rdp_curve(L.parse_event({"class_name": "ComposedDpEvent", "events": shuffled}))
    assert first == second
