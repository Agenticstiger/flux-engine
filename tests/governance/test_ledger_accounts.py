# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The privacy ledger's entries (ADR 0041 sections 5, 6, 8): what is stated, what is deduplicated."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, List

import pytest

from flux_engine.governance import ledger as L
from tests.governance._ledger_support import (
    FINER_UNIT,
    LEDGER_UNIT,
    entry,
    gaussian,
    parse_refused,
    refused,
    rel,
    repeated,
    zc,
)

D = Decimal


def _stated(epsilon: str, delta: str = "1e-5") -> L.Stated:
    return L.Stated(D(epsilon), D(delta))


def _laplace(scale: str) -> dict:
    return {"class_name": "LaplaceDpEvent", "noise_multiplier": scale}


# ---------------------------------------------------------------------------------------------
# Every bound the engine knows for an entry alone
# ---------------------------------------------------------------------------------------------


def test_a_laplace_entry_stating_the_pure_dp_epsilon_is_accepted() -> None:
    plain = entry(_laplace("4"), stated=_stated("0.25"))
    own = L.compose([entry(_laplace("4"))], "1e-5", LEDGER_UNIT).epsilon
    assert own > D("0.25")  # the ledger's conversion alone would refuse it
    L.check_stated(plain)
    L.compose([plain], "1e-5", LEDGER_UNIT)
    # Self-composed: count / b. Composed: the sum of the parts' 1 / b.
    L.check_stated(entry(repeated(_laplace("4"), "5"), stated=_stated("1.25")))
    both = {"class_name": "ComposedDpEvent", "events": [_laplace("2"), _laplace("4")]}
    L.check_stated(entry(both, stated=_stated("0.75")))
    # The pure-DP sum holds at any delta.
    L.check_stated(entry(_laplace("4"), stated=_stated("0.25", "0.5")))


def test_a_laplace_entry_stating_less_than_the_pure_dp_epsilon_is_refused() -> None:
    low = entry(_laplace("4"), stated=_stated("0.2"))
    error = refused(lambda: L.check_stated(low), "FLX-4008")
    assert "pure-DP" in str(error)
    both = {"class_name": "ComposedDpEvent", "events": [_laplace("2"), _laplace("4")]}
    refused(lambda: L.check_stated(entry(both, stated=_stated("0.5"))), "FLX-4008")


def test_the_pure_dp_bound_needs_every_part_to_be_laplace() -> None:
    mixed = {"class_name": "ComposedDpEvent", "events": [_laplace("4"), zc("0.001")]}
    own = L.compose([entry(mixed)], "1e-5", LEDGER_UNIT).epsilon
    refused(lambda: L.check_stated(entry(mixed, stated=_stated("0.25"))), "FLX-4008")
    assert own > D("0.25")


def test_the_closed_form_holds_for_a_composition_of_zcdp_shaped_parts() -> None:
    both = {"class_name": "ComposedDpEvent", "events": [zc("5e-8"), zc("5e-8")]}
    # 0.0022 is above the closed form for rho 1e-7 (0.002146) and below the ledger's conversion.
    L.check_stated(entry(both, stated=_stated("0.0022")))
    L.check_stated(entry(zc("1e-7"), stated=_stated("0.0022")))
    L.compose([entry(both, stated=_stated("0.0022"))], "1e-5", LEDGER_UNIT)
    refused(lambda: L.check_stated(entry(both, stated=_stated("0.0021"))), "FLX-4008")


def test_the_closed_form_holds_for_gaussian_and_discrete_gaussian_parts_and_their_repeats() -> None:
    # Gaussian sigma 3000 has rho 1 / (2 sigma^2), about 5.6e-8: two of them are rho 1.1e-7, where the
    # closed form (about 0.00226 at delta 1e-5) is below the ledger's conversion (about 0.0037).
    rho = 2 / (2 * D(3000) ** 2)
    closed = rho + 2 * (rho * D("1e5").ln()).sqrt()
    stated = _stated(str(closed + D("1e-6")))
    twice = repeated(gaussian("3000"), "2")
    assert L.compose([entry(twice)], "1e-5", LEDGER_UNIT).epsilon > stated.epsilon
    L.check_stated(entry(twice, stated=stated))
    mixed = {
        "class_name": "ComposedDpEvent",
        "events": [
            gaussian("3000"),
            {"class_name": "DiscreteGaussianDpEvent", "sigma": "3000"},
            zc("0"),
        ],
    }
    L.check_stated(entry(mixed, stated=stated))
    refused(lambda: L.check_stated(entry(mixed, stated=_stated("0.002"))), "FLX-4008")


def test_the_closed_form_does_not_apply_to_a_sampled_part() -> None:
    sampled = {
        "class_name": "ComposedDpEvent",
        "events": [
            {
                "class_name": "PoissonSampledDpEvent",
                "sampling_probability": "0.5",
                "event": gaussian("2"),
            },
            zc("1e-7"),
        ],
    }
    refused(lambda: L.check_stated(entry(sampled, stated=_stated("0.0022"))), "FLX-4008")


# ---------------------------------------------------------------------------------------------
# What a stated figure may be
# ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("delta", ["0", "1", "1.5", "-1e-5", "NaN", "Infinity"])
def test_a_stated_delta_outside_zero_one_is_refused_as_a_stated_figure(delta: str) -> None:
    bad = entry(zc("1"), stated=L.Stated(D("9"), D(delta)))
    error = refused(lambda: L.check_stated(bad), "FLX-4008")
    assert "the stated delta is not strictly between 0 and 1" in str(error)
    refused(lambda: L.compose([bad], "1e-5", LEDGER_UNIT), "FLX-4008")


@pytest.mark.parametrize("epsilon", ["NaN", "Infinity", "-Infinity", "-1", "-1e-30"])
def test_a_stated_epsilon_that_is_not_a_finite_number_at_or_above_zero_is_refused(
    epsilon: str,
) -> None:
    bad = entry(zc("1"), stated=L.Stated(D(epsilon), D("1e-5")))
    error = refused(lambda: L.check_stated(bad), "FLX-4008")
    assert "the stated epsilon is not a finite number" in str(error)
    refused(lambda: L.compose([bad], "1e-5", LEDGER_UNIT), "FLX-4008")


def _approximate(epsilon: str, delta: str) -> L.EpsilonDeltaDpEvent:
    return L.EpsilonDeltaDpEvent(D(epsilon), D(delta))


def test_an_epsilon_delta_entry_stating_its_own_figures_or_more_is_accepted() -> None:
    event = _approximate("2", "1e-7")
    L.check_stated(entry(event, "own", stated=_stated("2", "1e-7")))
    L.check_stated(entry(event, "more", stated=_stated("2.5", "1e-6")))


@pytest.mark.parametrize(("epsilon", "delta"), [("0.1", "1e-6"), ("2", "1e-8"), ("1.9", "1e-7")])
def test_an_epsilon_delta_entry_stating_less_than_its_own_figures_is_refused(
    epsilon: str, delta: str
) -> None:
    event = _approximate("2", "1e-7")
    error = refused(
        lambda: L.check_stated(entry(event, "less", stated=_stated(epsilon, delta))), "FLX-4008"
    )
    assert "its own epsilon and delta" in str(error)


def test_a_stated_figure_that_is_not_a_decimal_is_refused_not_raised_raw() -> None:
    for stated in (L.Stated(9, D("1e-5")), L.Stated(D(9), "1e-5"), L.Stated(None, None)):  # type: ignore[arg-type]
        refused(lambda stated=stated: L.check_stated(entry(zc("1"), stated=stated)), "FLX-4008")


def test_a_refusal_names_the_bounds_that_were_missed_and_the_entry() -> None:
    low = entry(zc("1"), "named", stated=_stated("7.0"))
    error = refused(lambda: L.check_stated(low), "FLX-4008")
    text = str(error)
    assert rel("named")[:24] in text
    assert "the ledger's conversion" in text
    assert "closed form" in text
    assert "pure-DP" not in text
    laplace = refused(
        lambda: L.check_stated(entry(_laplace("2"), stated=_stated("0.01"))), "FLX-4008"
    )
    assert "the ledger's conversion" in str(laplace)
    assert "pure-DP" in str(laplace)
    assert "closed form" not in str(laplace)
    assert "7.0" not in text


def test_the_error_catalog_describes_what_the_message_does() -> None:
    from flux_engine.governance.ledger_errors import FLX_4008

    for words in ("names the release digest", "says it is the total", "names the bounds"):
        assert words in FLX_4008.explanation


# ---------------------------------------------------------------------------------------------
# A stated total
# ---------------------------------------------------------------------------------------------


def test_a_stated_total_is_a_decimal_or_a_decimal_string() -> None:
    entries = [entry(zc("0.5"), "a"), entry(zc("0.5"), "b")]
    own = L.compose(entries, "1e-5", LEDGER_UNIT).epsilon
    assert L.check_stated_total(entries, LEDGER_UNIT, own, "1e-5").epsilon == own
    assert L.check_stated_total(entries, LEDGER_UNIT, str(own), D("1e-5")).epsilon == own
    assert L.check_stated_total(entries, LEDGER_UNIT, "100", "1e-5").epsilon == own


@pytest.mark.parametrize(
    "bad",
    [7, 7.5, True, None, [1], {"a": 1}, "abc", "", "-1", "NaN", "Infinity", D("NaN"), D("-1")],
)
def test_a_stated_total_of_any_other_kind_is_refused_as_a_stated_figure(bad: Any) -> None:
    entries = [entry(zc("0.5"), "a")]
    error = refused(lambda: L.check_stated_total(entries, LEDGER_UNIT, bad, "1e-5"), "FLX-4008")
    assert "stated total" in str(error)


def test_a_stated_total_below_the_composition_names_the_total() -> None:
    entries = [entry(zc("0.5"), "a")]
    error = refused(lambda: L.check_stated_total(entries, LEDGER_UNIT, "0.01", "1e-5"), "FLX-4008")
    assert "stated total" in str(error)
    assert "conversion" in str(error)


# ---------------------------------------------------------------------------------------------
# Partial entries are checked like any other, and still never add
# ---------------------------------------------------------------------------------------------


def _partial(event: Any, release: str = "partial", **kwargs: Any) -> L.Entry:
    return entry(event, release, covers="partial", leaves_out=("exact counts",), **kwargs)


def test_a_partial_entry_is_held_to_the_unit_rule() -> None:
    other = L.Unit("accounts", ())
    refused(
        lambda: L.compose([_partial(zc("1"), unit=other, group_size=2)], "1e-5", LEDGER_UNIT),
        "FLX-4007",
    )
    refused(
        lambda: L.compose(
            [_partial(gaussian("3"), unit=FINER_UNIT, group_size=2)], "1e-5", LEDGER_UNIT
        ),
        "FLX-4007",
    )
    refused(
        lambda: L.compose([_partial(zc("1"), unit=FINER_UNIT)], "1e-5", LEDGER_UNIT), "FLX-4007"
    )
    refused(lambda: L.compose([_partial(zc("1"), group_size=2)], "1e-5", LEDGER_UNIT), "FLX-4007")
    ok = L.compose([_partial(zc("1"), unit=FINER_UNIT, group_size=2)], "1e-5", LEDGER_UNIT)
    assert ok.epsilon == 0
    assert len(ok.partial) == 1


def test_a_partial_entry_has_its_stated_epsilon_checked() -> None:
    low = _partial(zc("1"), stated=_stated("1.0"))
    refused(lambda: L.compose([low], "1e-5", LEDGER_UNIT), "FLX-4008")
    fine = _partial(zc("1"), stated=_stated("9.0"))
    total = L.compose([fine], "1e-5", LEDGER_UNIT)
    assert total.epsilon == 0
    assert total.applied == ()


def test_a_partial_entry_never_adds_to_the_total() -> None:
    full = entry(zc("1"), "full")
    alone = L.compose([full], "1e-5", LEDGER_UNIT)
    both = L.compose([_partial(zc("5"), stated=_stated("90")), full], "1e-5", LEDGER_UNIT)
    assert both.epsilon == alone.epsilon
    assert both.curve == alone.curve


def test_the_total_says_whether_every_release_is_in_it() -> None:
    full = entry(zc("1"), "full")
    assert L.compose([full], "1e-5", LEDGER_UNIT).complete is True
    assert L.compose([], "1e-5", LEDGER_UNIT).complete is True
    assert L.compose([full, _partial(zc("1"))], "1e-5", LEDGER_UNIT).complete is False
    assert L.compose([_partial(zc("1"))], "1e-5", LEDGER_UNIT).complete is False


# ---------------------------------------------------------------------------------------------
# One release digest, one account
# ---------------------------------------------------------------------------------------------


def test_the_same_account_listed_twice_counts_once_whatever_it_states() -> None:
    plain = entry(zc("1"), "same")
    stated = entry(zc("1"), "same", stated=_stated("9"))
    once = L.compose([plain], "1e-5", LEDGER_UNIT)
    twice = L.compose([plain, stated], "1e-5", LEDGER_UNIT)
    assert twice.epsilon == once.epsilon
    assert len(twice.applied) == 1
    assert L.compose([stated, plain], "1e-5", LEDGER_UNIT).epsilon == once.epsilon


def test_every_stated_epsilon_of_a_duplicated_release_is_still_checked() -> None:
    good = entry(zc("1"), "same", stated=_stated("9"))
    low = entry(zc("1"), "same", stated=_stated("1"))
    refused(lambda: L.compose([good, low], "1e-5", LEDGER_UNIT), "FLX-4008")
    refused(lambda: L.compose([low, good], "1e-5", LEDGER_UNIT), "FLX-4008")


def test_what_a_partial_entry_leaves_out_is_the_sorted_union_of_its_duplicates() -> None:
    first = entry(zc("1"), "same", covers="partial", leaves_out=("zebra counts", "exact counts"))
    second = entry(zc("1"), "same", covers="partial", leaves_out=("apple counts", "exact counts"))
    for order in ([first, second], [second, first]):
        total = L.compose(order, "1e-5", LEDGER_UNIT)
        (kept,) = total.partial
        assert kept.leaves_out == ("apple counts", "exact counts", "zebra counts")


@pytest.mark.parametrize(
    "other",
    [
        lambda: entry(zc("2"), "same"),
        lambda: entry(zc("1"), "same", unit=FINER_UNIT, group_size=1),
        lambda: entry(zc("1"), "same", covers="partial", leaves_out=("x",)),
        lambda: entry(zc("1"), "same", unit=FINER_UNIT, group_size=2),
        lambda: entry(gaussian("1"), "same"),
    ],
)
def test_one_digest_with_a_different_event_unit_cover_or_group_size_is_refused(other: Any) -> None:
    base = entry(zc("1"), "same")
    error = refused(lambda: L.compose([base, other()], "1e-5", LEDGER_UNIT), "FLX-4006")
    assert "different accounts" in str(error)


def test_one_digest_at_a_finer_unit_with_two_group_sizes_is_refused() -> None:
    one = entry(zc("1"), "same", unit=FINER_UNIT, group_size=2)
    two = entry(zc("1"), "same", unit=FINER_UNIT, group_size=3)
    refused(lambda: L.compose([one, two], "1e-5", LEDGER_UNIT), "FLX-4006")


# ---------------------------------------------------------------------------------------------
# What an error does not echo
# ---------------------------------------------------------------------------------------------


def _parse_message(document: Any) -> str:
    return str(parse_refused(document))


def test_an_unknown_key_is_printed_only_when_it_is_a_plain_name() -> None:
    plain = _parse_message({"class_name": "ZCDpEvent", "rho": "1", "tau": "1"})
    assert "tau" in plain
    for key in (
        "api_key=hunter2 and more",
        "a" * 33,
        "1starts_with_digit",
        "has space",
        "naïve",
        "new\nline",
        "",
        "x-y",
    ):
        message = _parse_message({"class_name": "ZCDpEvent", "rho": "1", key: "1"})
        assert "an unrecognised field" in message
        assert key not in message or key == ""
    named_32 = "a" * 32
    assert named_32 in _parse_message({"class_name": "ZCDpEvent", "rho": "1", named_32: "1"})
    assert "an unrecognised field" in _parse_message(
        {"class_name": "ZCDpEvent", "rho": "1", 7: "1"}
    )


def test_a_plain_unknown_key_is_named_beside_odd_ones() -> None:
    message = _parse_message({"class_name": "ZCDpEvent", "rho": "1", "tau": "1", "x y": "1"})
    assert "tau" in message
    assert "x y" not in message


def test_an_entry_message_prints_only_a_matched_digest() -> None:
    low = entry(zc("1"), "digest", stated=_stated("1"))
    error = refused(lambda: L.check_stated(low), "FLX-4008")
    assert rel("digest")[:24] in str(error)
    assert rel("digest") not in str(error)


def test_class_names_and_values_of_a_document_do_not_reach_the_message() -> None:
    secret = "token-0123456789"
    message = _parse_message({"class_name": secret, "rho": "1"})
    assert secret not in message
    message = _parse_message({"class_name": "ZCDpEvent", "rho": secret})
    assert secret not in message
    members: List[Any] = [zc("1"), {"class_name": "ZCDpEvent", "rho": secret}]
    message = _parse_message({"class_name": "ComposedDpEvent", "events": members})
    assert secret not in message
