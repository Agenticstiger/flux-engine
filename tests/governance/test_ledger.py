# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The privacy ledger's computation (ADR 0041): vectors, the reference library's figures, refusals."""

from __future__ import annotations

import copy
import time
from decimal import Context, Decimal
from fractions import Fraction
from typing import Any, Dict, List

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.governance import ledger as L
from flux_stats.noise import _epsilon_at_delta
from tests.governance._ledger_support import (
    FINER_UNIT,
    LEDGER_UNIT,
    ORACLE,
    ORACLE_BY_NAME,
    VECTORS,
    code_of,
    entries_of,
    entry,
    gaussian,
    rel,
    repeated,
    zc,
)

# The Laplace comparison alone allows a slack: the reference library evaluates the Laplace curve in
# binary64, and a float result can sit a few units of its last place above the exact value. Every
# other comparison with the library meets "never below" strictly.
FLOAT_SLACK = Decimal("1e-12")


def _total(case: Dict[str, Any]) -> L.Total:
    unit = L.Unit(case["ledgerUnit"]["expose"], tuple(case["ledgerUnit"]["relationships"]))
    entries = [
        L.Entry(
            rel(e["release"]),
            L.parse_event(e["event"]),
            e["covers"],
            L.Unit(e["unit"]["expose"], tuple(e["unit"]["relationships"])),
            group_size=e.get("groupSize"),
        )
        for e in case["entries"]
    ]
    return L.compose(entries, case["delta"], unit)


def _oracle_total(name: str) -> L.Total:
    case = ORACLE_BY_NAME[name]
    return L.compose(entries_of(case["document"]), case["delta"], LEDGER_UNIT)


# ---------------------------------------------------------------------------------------------
# The orders and the vectors
# ---------------------------------------------------------------------------------------------


def test_the_module_orders_equal_the_vectors_file() -> None:
    assert len(L.ORDERS) == 156
    assert [str(order) for order in L.ORDERS] == VECTORS["orders"]
    assert VECTORS["version"] == L.LEDGER_VERSION == "flux-ledger/1"
    assert VECTORS["ordersCommit"] == "32f113c7"


def test_the_orders_are_the_libraries_default_orders() -> None:
    expected = (
        [Decimal(1) + Decimal(x) / 10 for x in range(1, 100)]
        + [Decimal(x) for x in range(11, 64)]
        + [Decimal(128), Decimal(256), Decimal(512), Decimal(1024)]
    )
    assert list(L.ORDERS) == expected


@pytest.mark.parametrize("case", VECTORS["cases"], ids=lambda c: c["name"])
def test_the_ledger_gives_the_stored_digits(case: Dict[str, Any]) -> None:
    total = _total(case)
    assert abs(total.epsilon - Decimal(case["epsilon"])) < Decimal("1e-25")
    assert str(total.best_order) == case["bestOrder"]
    assert str(total.delta_c) == case["deltaC"]


@pytest.mark.parametrize(
    "case", [c for c in VECTORS["cases"] if "adrEpsilon" in c], ids=lambda c: c["name"]
)
def test_the_stored_digits_match_the_figures_the_decision_prints(case: Dict[str, Any]) -> None:
    printed = case["adrEpsilon"]
    places = len(printed.split(".")[1])
    tolerance = Decimal(10) ** -places if places < 15 else Decimal("1e-15")
    assert abs(Decimal(case["epsilon"]) - Decimal(printed)) <= tolerance


def test_the_mixed_ledger_splits_its_delta_as_the_decision_says() -> None:
    case = next(c for c in VECTORS["cases"] if c["name"].startswith("mixed_"))
    total = _total(case)
    assert total.delta_c == Decimal("9.9E-6")
    assert total.approx_delta == Decimal("1E-7")
    assert total.approx_epsilon == Decimal("0.5")
    assert abs(total.conversion_epsilon + total.approx_epsilon - total.epsilon) < Decimal("1e-20")
    assert [a.release for a in total.applied] == sorted([rel("release-1"), rel("release-2")])


def test_the_group_privacy_row_equals_rho_one() -> None:
    by_name = {c["name"]: c for c in VECTORS["cases"]}
    group = _total(by_name["group_privacy_rho_0.01_at_finer_unit_k_10"])
    one = _total(by_name["zcdp_rho_1_at_1e-5"])
    assert group.epsilon == one.epsilon
    assert group.best_order == one.best_order
    (applied,) = group.applied
    assert applied.group_size == 10
    assert applied.converted == L.ZCDpEvent(Decimal("1.00"))
    assert applied.event == L.ZCDpEvent(Decimal("0.01"))


# ---------------------------------------------------------------------------------------------
# Against the reference library (the oracle file)
# ---------------------------------------------------------------------------------------------

_TIGHT = ("zcdp_", "gaussian_", "discrete_gaussian_", "poisson_q_1_")
_LAPLACE = ("laplace_",)
_SAMPLED = ("poisson_q_0",)


def _oracle_names(prefixes: tuple) -> List[str]:
    return [c["name"] for c in ORACLE["cases"] if c["name"].startswith(prefixes)]


def test_the_oracle_names_its_library_and_command() -> None:
    assert ORACLE["library"] == "dp-accounting"
    assert ORACLE["library_version"] == "0.7.0"
    assert "--isolated" in ORACLE["command"]
    assert all(case["rdp"]["epsilon"] for case in ORACLE["cases"])


@pytest.mark.parametrize("name", _oracle_names(_TIGHT))
def test_zcdp_and_gaussian_cases_equal_the_libraries_within_a_billionth(name: str) -> None:
    total = _oracle_total(name)
    reference = Decimal(ORACLE_BY_NAME[name]["rdp"]["epsilon"])
    assert abs(total.epsilon - reference) < Decimal("1e-9")
    assert total.best_order == Decimal(ORACLE_BY_NAME[name]["rdp"]["order"])


@pytest.mark.parametrize("name", _oracle_names(_LAPLACE))
def test_laplace_cases_are_never_below_and_within_a_thousandth(name: str) -> None:
    total = _oracle_total(name)
    reference = Decimal(ORACLE_BY_NAME[name]["rdp"]["epsilon"])
    assert total.epsilon >= reference - FLOAT_SLACK
    assert total.epsilon - reference < Decimal("1e-3")


@pytest.mark.parametrize("name", _oracle_names(_SAMPLED))
def test_sampled_cases_are_never_below_and_within_a_thousandth(name: str) -> None:
    total = _oracle_total(name)
    reference = Decimal(ORACLE_BY_NAME[name]["rdp"]["epsilon"])
    assert total.epsilon >= reference
    assert total.epsilon - reference < Decimal("1e-3")


def test_the_mixed_ledger_is_never_below_the_libraries() -> None:
    name = "mixed_zcdp_0.25_epsilon_delta_0.5_1e-7_at_1e-5"
    reference = Decimal(ORACLE_BY_NAME[name]["rdp"]["epsilon"])
    total = _oracle_total(name)
    assert total.epsilon >= reference
    assert total.epsilon - reference < Decimal("0.1")


@pytest.mark.parametrize("name", [c["name"] for c in ORACLE["cases"] if c["pld"] is not None])
def test_every_ledger_is_never_below_the_tighter_accountant(name: str) -> None:
    total = _oracle_total(name)
    assert total.epsilon >= Decimal(ORACLE_BY_NAME[name]["pld"]["epsilon"])


def test_the_oracle_holds_every_vector_that_names_one() -> None:
    named = {c["oracle"] for c in VECTORS["cases"]}
    assert named <= set(ORACLE_BY_NAME)


# ---------------------------------------------------------------------------------------------
# The closed form
# ---------------------------------------------------------------------------------------------


def test_against_the_closed_form_for_rho_one_and_for_rho_1e_minus_7() -> None:
    one = L.compose([entry(zc("1"))], "1e-5", LEDGER_UNIT).epsilon
    closed_one = _epsilon_at_delta(Fraction(1), Fraction(1, 10**5))
    assert str(one).startswith("7.0773915781")
    assert str(Decimal(closed_one.numerator) / Decimal(closed_one.denominator)).startswith(
        "7.78614"
    )
    assert one < Decimal(closed_one.numerator) / Decimal(closed_one.denominator)
    tiny = L.compose([entry(zc("1e-7"))], "1e-5", LEDGER_UNIT).epsilon
    closed_tiny = _epsilon_at_delta(Fraction(1, 10**7), Fraction(1, 10**5))
    assert tiny > Decimal(closed_tiny.numerator) / Decimal(closed_tiny.denominator)


def test_a_release_checked_by_the_closed_form_stays_accepted_below_rho_1e_minus_6() -> None:
    closed = _epsilon_at_delta(Fraction(1, 10**7), Fraction(1, 10**5))
    stated = Context(prec=100).divide(Decimal(closed.numerator), Decimal(closed.denominator))
    kept = entry(zc("1e-7"), stated=L.Stated(stated, Decimal("1e-5")))
    L.check_stated(kept)
    L.compose([kept], "1e-5", LEDGER_UNIT)


def test_every_printed_epsilon_is_an_upper_bound_of_the_exact_formula() -> None:
    from decimal import ROUND_HALF_EVEN, Context

    exact = Context(prec=200, rounding=ROUND_HALF_EVEN, Emin=-(10**6), Emax=10**6)
    for rho, delta in [("1", "1e-5"), ("0.25", "1e-6"), ("2", "1e-9"), ("1e-7", "1e-5")]:
        total = L.compose([entry(zc(rho))], delta, LEDGER_UNIT)
        assert total.best_order is not None
        alpha = Fraction(total.best_order)
        r = Fraction(Decimal(rho)) * alpha
        d = Decimal(delta)
        value = exact.add(
            exact.add(
                exact.divide(Decimal(r.numerator), Decimal(r.denominator)),
                exact.ln(
                    exact.subtract(
                        1, exact.divide(1, Decimal(alpha.numerator) / Decimal(alpha.denominator))
                    )
                ),
            ),
            exact.minus(
                exact.divide(
                    exact.ln(
                        exact.multiply(d, Decimal(alpha.numerator) / Decimal(alpha.denominator))
                    ),
                    exact.subtract(Decimal(alpha.numerator) / Decimal(alpha.denominator), 1),
                )
            ),
        )
        assert total.epsilon >= value
        assert total.epsilon - value < Decimal("1e-50")


# ---------------------------------------------------------------------------------------------
# Time and cost
# ---------------------------------------------------------------------------------------------


def test_a_sampled_curve_is_cached_after_its_first_computation() -> None:
    event = L.parse_event(
        {
            "class_name": "PoissonSampledDpEvent",
            "sampling_probability": "0.2",
            "event": gaussian("1.5"),
        }
    )
    first = time.perf_counter()
    curve = L.rdp_curve(event)
    cold = time.perf_counter() - first
    second = time.perf_counter()
    assert L.rdp_curve(event) == curve
    warm = time.perf_counter() - second
    assert len(curve) == 156
    assert warm < cold / 5
    assert cold < 30


def test_a_ledger_of_many_leaves_returns() -> None:
    leaves = {"class_name": "ComposedDpEvent", "events": [zc("0.001")] * 5000}
    started = time.perf_counter()
    total = L.compose([entry(leaves)], "1e-5", LEDGER_UNIT)
    assert total.epsilon > 0
    assert time.perf_counter() - started < 30


# ---------------------------------------------------------------------------------------------
# Refusals
# ---------------------------------------------------------------------------------------------


def _refused(document: Any, code: str = "FLX-4006") -> FluxError:
    with pytest.raises(FluxError) as caught:
        L.parse_event(document)
    assert code_of(caught.value) == code
    return caught.value


def test_an_unknown_class_or_shape_is_refused() -> None:
    _refused({"class_name": "ExponentialMechanismDpEvent", "epsilon": "1"})
    _refused({"class_name": 3})
    _refused({"rho": "1"})
    _refused([])
    _refused("ZCDpEvent")


def test_an_unknown_or_missing_field_is_refused() -> None:
    _refused({"class_name": "ZCDpEvent", "rho": "1", "tau": "1"})
    _refused({"class_name": "ZCDpEvent"})
    _refused({"class_name": "GaussianDpEvent", "sigma": "1"})
    _refused({"class_name": "LaplaceDpEvent", "parameter": "1"})
    _refused({"class_name": "DiscreteGaussianDpEvent", "sigma": "1", "dimension": "2"})
    _refused({"class_name": "EpsilonDeltaDpEvent", "epsilon": "1"})


def test_xi_must_be_zero() -> None:
    assert L.parse_event({"class_name": "ZCDpEvent", "rho": "1", "xi": "0"}) == L.ZCDpEvent(
        Decimal(1)
    )
    _refused({"class_name": "ZCDpEvent", "rho": "1", "xi": "0.001"})


@pytest.mark.parametrize(
    "bad", [1, 1.5, True, None, "-1", "NaN", "Infinity", "1_0", " 1", "1e", ""]
)
def test_a_number_that_is_not_a_decimal_string_is_refused(bad: Any) -> None:
    _refused({"class_name": "ZCDpEvent", "rho": bad})


def test_a_parameter_at_zero_where_it_must_be_positive_is_refused() -> None:
    _refused({"class_name": "GaussianDpEvent", "noise_multiplier": "0"})
    _refused({"class_name": "LaplaceDpEvent", "noise_multiplier": "0.0"})
    _refused({"class_name": "DiscreteGaussianDpEvent", "sigma": "0"})
    _refused({"class_name": "DiscreteGaussianDpEvent", "sigma": "1", "sensitivity": "0"})
    assert L.parse_event(zc("0")) == L.ZCDpEvent(Decimal(0))


def test_a_number_the_arithmetic_cannot_hold_is_refused() -> None:
    _refused(zc("1e1000000000"))
    _refused(zc("1e-1000000000"))
    _refused(zc("0." + "0" * 60 + "1" * 10))
    _refused(zc("1" * 65))


def test_a_sampling_probability_outside_zero_one_is_refused() -> None:
    def poisson(q: Any) -> Dict[str, Any]:
        return {
            "class_name": "PoissonSampledDpEvent",
            "sampling_probability": q,
            "event": gaussian("1"),
        }

    _refused(poisson("0"))
    _refused(poisson("1.0000001"))
    _refused(poisson(0.5))
    assert L.parse_event(poisson("1")).sampling_probability == 1  # type: ignore[union-attr]


def test_a_sampled_event_must_wrap_a_gaussian_one() -> None:
    _refused(
        {"class_name": "PoissonSampledDpEvent", "sampling_probability": "0.5", "event": zc("1")}
    )
    _refused(
        {
            "class_name": "PoissonSampledDpEvent",
            "sampling_probability": "0.5",
            "event": {"class_name": "LaplaceDpEvent", "noise_multiplier": "1"},
        }
    )


@pytest.mark.parametrize("bad", ["0", "01", "1.5", "-1", "1e3", 3, 1.0, None, "", "9" * 65])
def test_a_count_must_be_a_whole_number_of_at_least_one(bad: Any) -> None:
    _refused(repeated(zc("1"), bad))
    assert L.parse_event(repeated(zc("1"), "7")) == L.SelfComposedDpEvent(
        L.ZCDpEvent(Decimal(1)), 7
    )


def test_an_empty_or_malformed_composition_is_refused() -> None:
    _refused({"class_name": "ComposedDpEvent", "events": []})
    _refused({"class_name": "ComposedDpEvent", "events": "x"})
    _refused({"class_name": "ComposedDpEvent", "events": {"a": zc("1")}})


def test_more_than_65536_events_are_refused_before_any_arithmetic() -> None:
    at_limit = {"class_name": "ComposedDpEvent", "events": [zc("1")] * (L.MAX_EVENTS - 1)}
    assert len(L.parse_event(at_limit).events) == L.MAX_EVENTS - 1  # type: ignore[union-attr]
    over = {"class_name": "ComposedDpEvent", "events": [zc("1")] * L.MAX_EVENTS}
    _refused(over)


def test_nesting_deeper_than_eight_is_refused() -> None:
    def nested(levels: int) -> Dict[str, Any]:
        event: Dict[str, Any] = zc("1")
        for _ in range(levels - 1):
            event = repeated(event, "1")
        return event

    assert L.parse_event(nested(8))
    _refused(nested(9))
    _refused(nested(5000))


def test_a_decimal_overflow_is_refused_never_raised_raw() -> None:
    for text in ("1e999999999", "9.9e999999998"):
        event = L.parse_event(zc(text))
        with pytest.raises(FluxError) as caught:
            L.rdp_curve(event)
        assert code_of(caught.value) == "FLX-4006"
        with pytest.raises(FluxError) as composed:
            L.compose([entry(event)], "1e-5", LEDGER_UNIT)
        assert code_of(composed.value) == "FLX-4006"
    tiny = L.parse_event(gaussian("1e-999999990"))
    with pytest.raises(FluxError) as caught:
        L.rdp_curve(tiny)
    assert code_of(caught.value) == "FLX-4006"
    huge_count = L.parse_event(repeated(zc("1e999999990"), "9" * 60))
    with pytest.raises(FluxError) as caught:
        L.rdp_curve(huge_count)
    assert code_of(caught.value) == "FLX-4006"


def test_a_message_names_the_field_and_never_its_value() -> None:
    marker = "0.123456789"
    error = _refused({"class_name": "GaussianDpEvent", "noise_multiplier": marker + "x"})
    assert marker not in str(error)
    assert "noise_multiplier" in str(error)


def test_an_approximate_part_inside_another_event_is_refused() -> None:
    inner = {"class_name": "EpsilonDeltaDpEvent", "epsilon": "1", "delta": "1e-6"}
    event = L.parse_event({"class_name": "ComposedDpEvent", "events": [zc("1"), inner]})
    with pytest.raises(FluxError) as caught:
        L.rdp_curve(event)
    assert code_of(caught.value) == "FLX-4006"
    with pytest.raises(FluxError):
        L.rdp_curve(L.parse_event(repeated(inner, "2")))


def test_an_epsilon_delta_event_needs_a_delta_below_one() -> None:
    _refused({"class_name": "EpsilonDeltaDpEvent", "epsilon": "1", "delta": "1"})
    assert L.parse_event({"class_name": "EpsilonDeltaDpEvent", "epsilon": "0", "delta": "0"})


# ---------------------------------------------------------------------------------------------
# Units, covers, deduplication
# ---------------------------------------------------------------------------------------------


def _refused_compose(entries: List[L.Entry], code: str, delta: str = "1e-5") -> None:
    with pytest.raises(FluxError) as caught:
        L.compose(entries, delta, LEDGER_UNIT)
    assert code_of(caught.value) == code


def test_a_finer_unit_converts_a_zcdp_entry_and_nothing_else() -> None:
    converted = L.compose([entry(zc("0.04"), unit=FINER_UNIT, group_size=5)], "1e-5", LEDGER_UNIT)
    plain = L.compose([entry(zc("1"))], "1e-5", LEDGER_UNIT)
    assert converted.epsilon == plain.epsilon
    _refused_compose([entry(gaussian("3"), unit=FINER_UNIT, group_size=5)], "FLX-4007")
    _refused_compose(
        [
            entry(
                {"class_name": "EpsilonDeltaDpEvent", "epsilon": "1", "delta": "1e-7"},
                unit=FINER_UNIT,
                group_size=2,
            )
        ],
        "FLX-4007",
    )


def test_a_unit_that_is_not_finer_is_refused() -> None:
    other = L.Unit("accounts", ())
    coarser = L.Unit("customers", ("orders", "items"))
    for unit in (other, coarser):
        _refused_compose([entry(zc("1"), unit=unit, group_size=3)], "FLX-4007")


def test_a_finer_unit_needs_its_bound_and_the_ledger_unit_needs_none() -> None:
    _refused_compose([entry(zc("1"), unit=FINER_UNIT)], "FLX-4007")
    _refused_compose([entry(zc("1"), group_size=2)], "FLX-4007")


def test_a_partial_entry_is_returned_apart_and_never_adds() -> None:
    full = entry(zc("1"), "release-1")
    partial = entry(zc("5"), "release-2", covers="partial", leaves_out=("exact one-way counts",))
    alone = L.compose([full], "1e-5", LEDGER_UNIT)
    both = L.compose([partial, full], "1e-5", LEDGER_UNIT)
    assert both.epsilon == alone.epsilon
    assert both.curve == alone.curve
    assert [p.release for p in both.partial] == [rel("release-2")]
    assert both.partial[0].leaves_out == ("exact one-way counts",)
    assert [a.release for a in both.applied] == [rel("release-1")]


def test_an_entry_names_what_it_covers() -> None:
    with pytest.raises(ValueError):
        entry(zc("1"), covers="partial")
    with pytest.raises(ValueError):
        entry(zc("1"), covers="full", leaves_out=("x",))
    with pytest.raises(ValueError):
        entry(zc("1"), covers="some")
    with pytest.raises(ValueError):
        entry(zc("1"), group_size=0)


def test_one_release_digest_counts_once() -> None:
    once = L.compose([entry(zc("1"), "same")], "1e-5", LEDGER_UNIT)
    twice = L.compose([entry(zc("1"), "same"), entry(zc("1"), "same")], "1e-5", LEDGER_UNIT)
    assert twice.epsilon == once.epsilon
    assert len(twice.applied) == 1
    other = L.compose([entry(zc("1"), "a"), entry(zc("1"), "b")], "1e-5", LEDGER_UNIT)
    assert other.epsilon > once.epsilon


def test_one_digest_with_two_different_accounts_is_refused_as_an_unrecomputable_event() -> None:
    _refused_compose([entry(zc("1"), "same"), entry(zc("2"), "same")], "FLX-4006")


def test_no_entries_is_a_total_of_zero() -> None:
    total = L.compose([], "1e-5", LEDGER_UNIT)
    assert total.epsilon == 0
    assert total.best_order is None


# ---------------------------------------------------------------------------------------------
# The delta split
# ---------------------------------------------------------------------------------------------


def _approx(epsilon: str, delta: str, release: str) -> L.Entry:
    event = {"class_name": "EpsilonDeltaDpEvent", "epsilon": epsilon, "delta": delta}
    return entry(event, release)


def test_a_split_that_leaves_nothing_is_refused() -> None:
    _refused_compose([entry(zc("1")), _approx("1", "1e-5", "b")], "FLX-4009")
    _refused_compose(
        [entry(zc("1")), _approx("1", "6e-6", "b"), _approx("1", "6e-6", "c")], "FLX-4009"
    )
    ok = L.compose([entry(zc("1")), _approx("1", "5e-6", "b")], "1e-5", LEDGER_UNIT)
    assert ok.delta_c == Decimal("5E-6")


@pytest.mark.parametrize("delta", ["0", "1", "1.5", "-1e-5", "abc", "NaN", ""])
def test_a_ledger_delta_outside_zero_one_is_refused(delta: str) -> None:
    _refused_compose([entry(zc("1"))], "FLX-4009", delta)


def test_a_delta_that_is_not_a_decimal_is_refused() -> None:
    with pytest.raises(FluxError) as caught:
        L.compose([entry(zc("1"))], Decimal("NaN"), LEDGER_UNIT)
    assert code_of(caught.value) == "FLX-4009"
    with pytest.raises(FluxError) as caught:
        L.epsilon_at(tuple(Decimal(0) for _ in L.ORDERS), Decimal(0))
    assert code_of(caught.value) == "FLX-4009"


# ---------------------------------------------------------------------------------------------
# What a release states
# ---------------------------------------------------------------------------------------------


def test_a_stated_epsilon_below_every_bound_is_refused() -> None:
    low = entry(zc("1"), stated=L.Stated(Decimal("7.0"), Decimal("1e-5")))
    with pytest.raises(FluxError) as caught:
        L.check_stated(low)
    assert code_of(caught.value) == "FLX-4008"
    _refused_compose([low], "FLX-4008")
    assert "7.0" not in str(caught.value)


def test_a_stated_epsilon_at_either_bound_is_accepted() -> None:
    at_ledger = entry(zc("1"), stated=L.Stated(Decimal("7.0773915781666414"), Decimal("1e-5")))
    L.check_stated(at_ledger)
    at_closed = entry(zc("1"), stated=L.Stated(Decimal("7.78614"), Decimal("1e-5")))
    L.check_stated(at_closed)
    L.check_stated(entry(zc("1")))


def test_a_stated_epsilon_is_checked_for_a_gaussian_and_a_sampled_event() -> None:
    low = L.Stated(Decimal("0.001"), Decimal("1e-5"))
    for event in (gaussian("1"), repeated(gaussian("2"), "3")):
        with pytest.raises(FluxError) as caught:
            L.check_stated(entry(event, stated=low))
        assert code_of(caught.value) == "FLX-4008"
    sampled = {
        "class_name": "PoissonSampledDpEvent",
        "sampling_probability": "0.5",
        "event": gaussian("2"),
    }
    with pytest.raises(FluxError):
        L.check_stated(entry(sampled, stated=low))


def test_a_stated_total_below_the_engines_composition_is_refused() -> None:
    entries = [entry(zc("0.5"), "a"), entry(zc("0.5"), "b")]
    own = L.compose(entries, "1e-5", LEDGER_UNIT).epsilon
    with pytest.raises(FluxError) as caught:
        L.check_stated_total(entries, LEDGER_UNIT, own - Decimal("0.01"), "1e-5")
    assert code_of(caught.value) == "FLX-4008"
    assert L.check_stated_total(entries, LEDGER_UNIT, own, "1e-5").epsilon == own
    assert L.check_stated_total(entries, LEDGER_UNIT, own + 1, "1e-5").epsilon == own


# ---------------------------------------------------------------------------------------------
# Sampled and Laplace curves
# ---------------------------------------------------------------------------------------------


def test_a_sampled_gaussian_at_q_one_is_the_gaussian_curve() -> None:
    sampled = L.parse_event(
        {"class_name": "PoissonSampledDpEvent", "sampling_probability": "1", "event": gaussian("2")}
    )
    assert L.rdp_curve(sampled) == L.rdp_curve(L.parse_event(gaussian("2")))


def test_a_sampled_curve_sits_below_the_unsampled_one() -> None:
    sampled = L.parse_event(
        {
            "class_name": "PoissonSampledDpEvent",
            "sampling_probability": "0.2",
            "event": gaussian("1.5"),
        }
    )
    full = L.rdp_curve(L.parse_event(gaussian("1.5")))
    curve = L.rdp_curve(sampled)
    finite = [(low, high) for low, high in zip(curve, full, strict=True) if low.is_finite()]
    assert len(finite) > 100
    assert all(low < high for low, high in finite)


def test_the_laplace_curve_stays_below_epsilon_and_above_zero() -> None:
    curve = L.rdp_curve(L.parse_event({"class_name": "LaplaceDpEvent", "noise_multiplier": "2"}))
    assert all(0 < value <= Decimal("0.5000000000000001") for value in curve)
    assert curve[-1] > Decimal("0.49")
    assert list(curve) == sorted(curve)


def test_a_curve_value_of_infinity_converts_to_infinity_at_that_order() -> None:
    curve = [Decimal("Infinity")] * 155 + [Decimal("2")]
    epsilon, order = L.epsilon_at(curve, Decimal("1e-5"))
    assert order == L.ORDERS[-1]
    assert epsilon.is_finite()
    epsilon, _ = L.epsilon_at([Decimal("Infinity")] * 156, Decimal("1e-5"))
    assert epsilon.is_infinite()


def test_the_conversion_is_zero_for_a_curve_of_zero() -> None:
    epsilon, order = L.epsilon_at([Decimal(0)] * 156, Decimal("1e-5"))
    assert epsilon == 0
    assert order == L.ORDERS[0]


def test_the_arithmetic_does_not_read_the_threads_context() -> None:
    import decimal

    baseline = L.compose([entry(zc("0.7"))], "1e-5", LEDGER_UNIT).epsilon
    with decimal.localcontext() as ctx:
        ctx.prec = 5
        ctx.rounding = decimal.ROUND_FLOOR
        assert L.compose([entry(zc("0.7"))], "1e-5", LEDGER_UNIT).epsilon == baseline


def test_documents_are_not_modified() -> None:
    document = repeated(zc("1"), "3")
    before = copy.deepcopy(document)
    L.parse_event(document)
    assert document == before
