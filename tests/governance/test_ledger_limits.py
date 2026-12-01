# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The privacy ledger's limits (ADR 0041 sections 3 and 8): work, construction, nesting, the tail."""

from __future__ import annotations

import time
from decimal import Decimal
from typing import Any, Callable, List

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.governance import ledger as L
from tests.governance._ledger_support import (
    LEDGER_UNIT,
    code_of,
    entry,
    refused,
    rel,
    zc,
)

ZEROS = tuple(Decimal(0) for _ in range(156))


def _poisson(q: str, sigma: str) -> L.PoissonSampledDpEvent:
    return L.PoissonSampledDpEvent(Decimal(q), L.GaussianDpEvent(Decimal(sigma)))


def _laplace(scale: Decimal) -> L.LaplaceDpEvent:
    return L.LaplaceDpEvent(scale)


def _refused_fast(call: Callable[[], Any], code: str = "FLX-4006") -> FluxError:
    """The call is refused with *code*, and returns in under a second (no curve was computed)."""
    started = time.perf_counter()
    error = refused(call, code)
    assert time.perf_counter() - started < 1.0
    return error


def _entries(events: List[L.Event], covers: str = "full") -> List[L.Entry]:
    leaves = ("exact counts",) if covers == "partial" else ()
    return [
        entry(event, f"limit-{index}", covers=covers, leaves_out=leaves)
        for index, event in enumerate(events)
    ]


# ---------------------------------------------------------------------------------------------
# Work limits, over the whole call
# ---------------------------------------------------------------------------------------------


def _node_heavy(nodes: int) -> L.Event:
    """One event of exactly *nodes* nodes: a composition of identical, cheap leaves."""
    return L.ComposedDpEvent((L.ZCDpEvent(Decimal("0.001")),) * (nodes - 1))


def test_event_nodes_are_summed_over_every_entry_of_the_call() -> None:
    half = L.MAX_EVENTS // 2
    at_limit = _entries([_node_heavy(half), _node_heavy(half)])
    assert L.compose(at_limit, "1e-5", LEDGER_UNIT).epsilon > 0
    over = _entries([_node_heavy(half), _node_heavy(half), L.ZCDpEvent(Decimal(1))])
    _refused_fast(lambda: L.compose(over, "1e-5", LEDGER_UNIT))


def test_partial_entries_count_toward_the_node_limit() -> None:
    half = L.MAX_EVENTS // 2
    full = _entries([_node_heavy(half)])
    partial = [
        entry(_node_heavy(half + 1), "partial-one", covers="partial", leaves_out=("exact counts",))
    ]
    _refused_fast(lambda: L.compose(full + partial, "1e-5", LEDGER_UNIT))


def test_one_event_past_the_node_limit_cannot_be_built() -> None:
    _node_heavy(L.MAX_EVENTS)
    with pytest.raises(FluxError) as caught:
        _node_heavy(L.MAX_EVENTS + 1)
    assert code_of(caught.value) == "FLX-4006"
    with pytest.raises(FluxError):
        L.ComposedDpEvent((_node_heavy(40_000), _node_heavy(40_000)))


def test_more_than_65536_entries_are_refused_before_anything_else() -> None:
    one = entry(zc("0.001"))
    ok = [one] * L.MAX_EVENTS
    assert L.compose(ok, "1e-5", LEDGER_UNIT).epsilon > 0
    error = _refused_fast(lambda: L.compose([one] * (L.MAX_EVENTS + 1), "1e-5", LEDGER_UNIT))
    assert "entries" in str(error)


def test_distinct_poisson_sampled_pairs_are_limited_to_four(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: List[Any] = []

    def stub(q: Decimal, sigma: Decimal) -> tuple:
        calls.append((q, sigma))
        return ZEROS

    monkeypatch.setattr(L, "_poisson_gaussian_curve", stub)
    pairs = [("0.1", "1"), ("0.1", "2"), ("0.2", "1"), ("0.3", "5")]
    assert L.MAX_SAMPLED_PAIRS == 4
    events = [_poisson(q, sigma) for q, sigma in pairs]
    L.compose(_entries(events), "1e-5", LEDGER_UNIT)
    assert len(calls) == 4
    # A pair that repeats a number written another way is the same pair.
    again = events + [_poisson("0.10", "1.0")]
    L.compose(_entries(again), "1e-5", LEDGER_UNIT)
    monkeypatch.undo()
    five = events + [_poisson("0.4", "1")]
    error = _refused_fast(lambda: L.compose(_entries(five), "1e-5", LEDGER_UNIT))
    assert "Poisson-sampled" in str(error)
    one_entry = L.ComposedDpEvent(tuple(five))
    _refused_fast(lambda: L.rdp_curve(one_entry))
    nested = L.SelfComposedDpEvent(L.ComposedDpEvent(tuple(five)), 3)
    _refused_fast(lambda: L.compose(_entries([nested]), "1e-5", LEDGER_UNIT))


def test_distinct_laplace_scales_are_limited_to_256(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: List[Decimal] = []

    def stub(scale: Decimal) -> List[Decimal]:
        calls.append(scale)
        return list(ZEROS)

    monkeypatch.setattr(L, "_laplace_curve", stub)
    assert L.MAX_LAPLACE_SCALES == 256
    scales = [Decimal(index + 1) for index in range(256)]
    at_limit = [_laplace(scale) for scale in scales]
    L.compose(_entries(at_limit), "1e-5", LEDGER_UNIT)
    assert sorted(calls) == scales
    monkeypatch.undo()
    over = at_limit + [_laplace(Decimal(257))]
    error = _refused_fast(lambda: L.compose(_entries(over), "1e-5", LEDGER_UNIT))
    assert "Laplace" in str(error)
    _refused_fast(lambda: L.rdp_curve(L.ComposedDpEvent(tuple(over))))
    # 128 + 129 across two entries (and a partial one) is over the limit as well.
    split = _entries(over[:128]) + [
        entry(
            L.ComposedDpEvent(tuple(over[128:])),
            "split-partial",
            covers="partial",
            leaves_out=("exact counts",),
        )
    ]
    _refused_fast(lambda: L.compose(split, "1e-5", LEDGER_UNIT))


def test_the_limits_are_named_in_the_refusal_text() -> None:
    from flux_engine.governance.ledger_errors import FLX_4006

    for limit in ("65,536", "4 distinct", "256 distinct"):
        assert limit in FLX_4006.explanation


def test_a_curve_is_computed_once_for_each_distinct_event_in_a_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: List[Decimal] = []
    real = L._laplace_curve

    def counting(scale: Decimal) -> List[Decimal]:
        calls.append(scale)
        return real(scale)

    monkeypatch.setattr(L, "_laplace_curve", counting)
    stated = L.Stated(Decimal("9"), Decimal("1e-5"))
    event = L.SelfComposedDpEvent(L.LaplaceDpEvent(Decimal(4)), 3)
    other = L.ComposedDpEvent((L.LaplaceDpEvent(Decimal(4)), L.LaplaceDpEvent(Decimal(8))))
    entries = [
        entry(event, "once-a", stated=stated),
        entry(event, "once-b", stated=stated),
        entry(other, "once-c", stated=stated),
    ]
    L.compose(entries, "1e-5", LEDGER_UNIT)
    assert sorted(calls) == [Decimal(4), Decimal(8)]


def test_one_delta_costs_one_logarithm_whatever_the_orders(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    curve = L.rdp_curve(L.ZCDpEvent(Decimal("0.5")))
    L._ln_orders_dn()
    calls: List[Decimal] = []
    real = L._ln_dn

    def counting(value: Decimal) -> Decimal:
        calls.append(value)
        return real(value)

    monkeypatch.setattr(L, "_ln_dn", counting)
    L.epsilon_at(curve, Decimal("3.17e-7"))
    assert calls == [Decimal("3.17e-7")]


def test_a_thousand_entries_each_stating_its_own_delta_return_quickly() -> None:
    entries = [
        entry(
            zc("0.01"),
            f"own-delta-{index}",
            stated=L.Stated(Decimal(9), Decimal(f"{index + 1}e-9")),
        )
        for index in range(1000)
    ]
    started = time.perf_counter()
    L.compose(entries, "1e-5", LEDGER_UNIT)
    assert time.perf_counter() - started < 10


def test_two_thousand_entries_that_state_an_epsilon_return_quickly() -> None:
    stated = L.Stated(Decimal("9"), Decimal("1e-5"))
    entries = [
        entry(zc(f"0.00{index + 1}"), f"stated-{index}", stated=stated) for index in range(2000)
    ]
    started = time.perf_counter()
    total = L.compose(entries, "1e-5", LEDGER_UNIT)
    assert total.epsilon > 0
    assert time.perf_counter() - started < 10


# ---------------------------------------------------------------------------------------------
# Events built in code are held to the parser's rules
# ---------------------------------------------------------------------------------------------

_ONE = Decimal(1)
D = Decimal


@pytest.mark.parametrize(
    "build",
    [
        lambda: L.ZCDpEvent(Decimal("-0.9")),
        lambda: L.ZCDpEvent(Decimal("-0")),
        lambda: L.ZCDpEvent(Decimal("NaN")),
        lambda: L.ZCDpEvent(Decimal("Infinity")),
        lambda: L.ZCDpEvent(1.5),  # type: ignore[arg-type]
        lambda: L.ZCDpEvent("1"),  # type: ignore[arg-type]
        lambda: L.ZCDpEvent(Decimal("1e1000000000")),
        lambda: L.ZCDpEvent(_ONE, Decimal("0.1")),
        lambda: L.GaussianDpEvent(Decimal(0)),
        lambda: L.GaussianDpEvent(Decimal(-1)),
        lambda: L.LaplaceDpEvent(Decimal(0)),
        lambda: L.DiscreteGaussianDpEvent(Decimal(0)),
        lambda: L.DiscreteGaussianDpEvent(_ONE, Decimal(0)),
        lambda: L.PoissonSampledDpEvent(Decimal(0), L.GaussianDpEvent(_ONE)),
        lambda: L.PoissonSampledDpEvent(Decimal("1.0000001"), L.GaussianDpEvent(_ONE)),
        lambda: L.PoissonSampledDpEvent(Decimal("0.5"), L.ZCDpEvent(_ONE)),  # type: ignore[arg-type]
        lambda: L.SelfComposedDpEvent(L.ZCDpEvent(_ONE), 0),
        lambda: L.SelfComposedDpEvent(L.ZCDpEvent(_ONE), -1),
        lambda: L.SelfComposedDpEvent(L.ZCDpEvent(_ONE), True),
        lambda: L.SelfComposedDpEvent(L.ZCDpEvent(_ONE), 1.0),  # type: ignore[arg-type]
        lambda: L.SelfComposedDpEvent(L.ZCDpEvent(_ONE), 10**64),
        lambda: L.SelfComposedDpEvent("event", 2),  # type: ignore[arg-type]
        lambda: L.ComposedDpEvent(()),
        lambda: L.ComposedDpEvent([L.ZCDpEvent(_ONE)]),  # type: ignore[arg-type]
        lambda: L.ComposedDpEvent((L.ZCDpEvent(_ONE), "x")),  # type: ignore[arg-type]
        lambda: L.EpsilonDeltaDpEvent(Decimal("-5"), Decimal("1e-5")),
        lambda: L.EpsilonDeltaDpEvent(_ONE, Decimal(1)),
        lambda: L.EpsilonDeltaDpEvent(_ONE, Decimal("-0.1")),
    ],
)
def test_an_event_built_in_code_is_refused_like_a_parsed_one(build: Callable[[], Any]) -> None:
    with pytest.raises(FluxError) as caught:
        build()
    assert code_of(caught.value) == "FLX-4006"


def test_valid_events_built_in_code_are_accepted() -> None:
    assert L.ZCDpEvent(Decimal(0)).rho == 0
    assert L.SelfComposedDpEvent(L.ZCDpEvent(_ONE), 10**64 - 1).count == 10**64 - 1
    assert L.PoissonSampledDpEvent(_ONE, L.GaussianDpEvent(_ONE)).nodes == 2
    assert L.EpsilonDeltaDpEvent(Decimal(0), Decimal(0)).delta == 0


def test_an_entry_is_checked_when_it_is_built() -> None:
    event = L.ZCDpEvent(_ONE)
    digest = rel("release-ok")
    L.Entry(digest, event, "full", LEDGER_UNIT)
    for bad_release in (
        "release-1",
        "",
        "sha256:" + "A" * 64,
        "sha256:" + "a" * 63,
        "sha256:" + "a" * 64 + "\n",
        digest.upper(),
        None,
        7,
    ):
        with pytest.raises(FluxError) as caught:
            L.Entry(bad_release, event, "full", LEDGER_UNIT)  # type: ignore[arg-type]
        assert code_of(caught.value) == "FLX-4006"
    for bad_event in ({"class_name": "ZCDpEvent", "rho": "1"}, "ZCDpEvent", None, 1):
        with pytest.raises(FluxError) as caught:
            L.Entry(digest, bad_event, "full", LEDGER_UNIT)  # type: ignore[arg-type]
        assert code_of(caught.value) == "FLX-4006"


def test_nothing_that_is_not_an_entry_composes() -> None:
    with pytest.raises(FluxError) as caught:
        L.compose([object()], "1e-5", LEDGER_UNIT)  # type: ignore[list-item]
    assert code_of(caught.value) == "FLX-4006"


# ---------------------------------------------------------------------------------------------
# Nesting and size, for events built in code
# ---------------------------------------------------------------------------------------------


def test_a_deeply_nested_event_built_in_code_is_refused_not_a_recursion_error() -> None:
    event: L.Event = L.ZCDpEvent(_ONE)
    built = 1
    with pytest.raises(FluxError) as caught:
        for _ in range(2000):
            event = L.SelfComposedDpEvent(event, 1)
            built += 1
    assert code_of(caught.value) == "FLX-4006"
    assert built == L.MAX_DEPTH
    ok: L.Event = L.ZCDpEvent(_ONE)
    for _ in range(L.MAX_DEPTH - 1):
        ok = L.SelfComposedDpEvent(ok, 1)
    assert ok.depth == L.MAX_DEPTH
    assert L.rdp_curve(ok)
    with pytest.raises(FluxError):
        L.ComposedDpEvent((ok,))


def test_depth_and_nodes_follow_the_children() -> None:
    inner = L.ComposedDpEvent((L.ZCDpEvent(_ONE), L.GaussianDpEvent(_ONE)))
    outer = L.SelfComposedDpEvent(inner, 4)
    assert (inner.depth, inner.nodes) == (2, 3)
    assert (outer.depth, outer.nodes) == (3, 4)
    assert L.parse_event(zc("1")).depth == 1


# ---------------------------------------------------------------------------------------------
# A curve does not depend on how its parts are nested
# ---------------------------------------------------------------------------------------------


def test_the_curve_of_a_composition_does_not_depend_on_its_nesting() -> None:
    a = L.GaussianDpEvent(Decimal("1.3"))
    b = L.ZCDpEvent(Decimal("0.07"))
    c = L.DiscreteGaussianDpEvent(Decimal(3), Decimal(2))
    left = L.ComposedDpEvent((L.ComposedDpEvent((a, b)), c))
    right = L.ComposedDpEvent((a, L.ComposedDpEvent((b, c))))
    flat = L.ComposedDpEvent((c, a, b))
    assert L.rdp_curve(left) == L.rdp_curve(right) == L.rdp_curve(flat)
    repeated_inside = L.SelfComposedDpEvent(L.ComposedDpEvent((a, b)), 3)
    repeated_outside = L.ComposedDpEvent((L.SelfComposedDpEvent(a, 3), L.SelfComposedDpEvent(b, 3)))
    assert L.rdp_curve(repeated_inside) == L.rdp_curve(repeated_outside)
    twice = L.SelfComposedDpEvent(L.SelfComposedDpEvent(a, 2), 5)
    assert L.rdp_curve(twice) == L.rdp_curve(L.SelfComposedDpEvent(a, 10))
    assert L.rdp_curve(L.ComposedDpEvent((a, a))) == L.rdp_curve(L.SelfComposedDpEvent(a, 2))


def test_the_nesting_of_laplace_parts_does_not_move_a_digit_either() -> None:
    a = L.LaplaceDpEvent(Decimal(2))
    b = L.LaplaceDpEvent(Decimal(5))
    c = L.LaplaceDpEvent(Decimal(7))
    left = L.ComposedDpEvent((L.ComposedDpEvent((a, b)), c))
    right = L.ComposedDpEvent((a, L.ComposedDpEvent((b, c))))
    assert L.rdp_curve(left) == L.rdp_curve(right)


# ---------------------------------------------------------------------------------------------
# A curve of zero
# ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("delta", ["1e-5", "1e-40", "1e-300"])
def test_an_empty_ledger_converts_to_epsilon_zero_at_any_delta(delta: str) -> None:
    total = L.compose([], delta, LEDGER_UNIT)
    assert total.epsilon == 0
    assert total.conversion_epsilon == 0


def test_a_ledger_of_only_approximate_entries_adds_nothing_to_its_epsilon() -> None:
    approx = {"class_name": "EpsilonDeltaDpEvent", "epsilon": "0.5", "delta": "1e-45"}
    total = L.compose([entry(approx)], "1e-40", LEDGER_UNIT)
    assert total.conversion_epsilon == 0
    assert total.epsilon == Decimal("0.5")


def test_an_event_of_rho_zero_costs_nothing_at_any_delta() -> None:
    assert L.compose([entry(zc("0"))], "1e-40", LEDGER_UNIT).epsilon == 0
    assert L.compose([entry(zc("1e-30"))], "1e-40", LEDGER_UNIT).epsilon > 0


# ---------------------------------------------------------------------------------------------
# The fractional-order tail
# ---------------------------------------------------------------------------------------------

TAIL_CASES = [
    ("1.1", "0.9", "0.5"),
    ("1.1", "0.9", "5"),
    ("1.1", "0.001", "0.5"),
    ("1.1", "0.001", "5"),
    ("10.9", "0.9", "0.5"),
    ("10.9", "0.9", "5"),
    ("10.9", "0.001", "0.5"),
    ("10.9", "0.001", "5"),
    ("5.5", "0.5", "1"),
    ("2.5", "0.1", "2"),
]


@pytest.mark.parametrize(("alpha", "q", "sigma"), TAIL_CASES)
def test_the_fractional_bound_is_never_below_a_3000_term_upward_sum(
    alpha: str, q: str, sigma: str
) -> None:
    sampling = L._sampling(Decimal(q), Decimal(sigma))
    order = Decimal(alpha)
    coefficient = Decimal(1)
    terms: List[Decimal] = []
    for i in range(3000):
        coefficient, log_s0, log_s1 = L._frac_terms(sampling, order, i, coefficient)
        terms.extend((log_s0, log_s1))
    reference = L._log_sum_up(terms)
    bound = L._log_a_frac(sampling, order)
    # Two upward roundings of one sum may differ in the last digits of the 60 held; a missing tail
    # differs by 1e-17 and more.
    assert bound.is_infinite() or reference - bound <= Decimal("1e-45")


@pytest.mark.parametrize(
    ("alpha", "q", "sigma"),
    [("5.5", "0.9", "0.3"), ("8.5", "0.5", "1"), ("10.9", "0.9", "2"), ("10.9", "0.01", "2")],
)
def test_the_series_does_not_stop_before_the_order_is_passed(
    alpha: str, q: str, sigma: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The tail bound rests on a coefficient ratio that holds from i > alpha on, so a stop at or
    # before alpha is not allowed. Each case here has terms that fall early, which a rule without
    # the condition would stop on.
    seen: List[int] = []
    real = L._frac_terms

    def spy(s: Any, order: Decimal, i: int, coefficient: Decimal) -> Any:
        seen.append(i)
        return real(s, order, i, coefficient)

    monkeypatch.setattr(L, "_frac_terms", spy)
    bound = L._log_a_frac(L._sampling(Decimal(q), Decimal(sigma)), Decimal(alpha))
    assert bound.is_finite()
    assert max(seen) > Decimal(alpha)


def test_ten_thousand_distinct_entries_peak_well_under_100_mb() -> None:
    import tracemalloc

    entries = [
        entry(zc(f"0.0000{index + 1}"), f"memory-{index}", stated=L.Stated(D(9), D("1e-5")))
        for index in range(10_000)
    ]
    tracemalloc.start()
    try:
        total = L.compose(entries, "1e-5", LEDGER_UNIT)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    print(f"peak_mb={peak / 1e6:.2f}")
    assert len(total.applied) == 10_000
    assert len(total.curve) == 156
    assert all(item.recomputed for item in total.applied)
    assert not hasattr(total.applied[0], "curve")
    assert peak < 30 * 1024 * 1024
