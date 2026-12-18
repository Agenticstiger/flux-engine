# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The divergences an entry is held to, and the pull-back of a transition row (ADR 0043 section 6).

The vectors are the results of the pinned decimal context, written out so that a change to the
arithmetic moves them on purpose. Each is also checked against binary64 arithmetic written
separately in this file, to a tolerance a rounding of the row to the grid allows.
"""

from __future__ import annotations

import math
from decimal import Decimal
from fractions import Fraction
from typing import Dict, List

import pytest

from flux_engine.clone import tilt

BUNDLE = {"basic": Fraction(6, 10), "pro": Fraction(3, 10), "team": Fraction(1, 10)}
ROW = {"basic": 200_000, "pro": 300_000, "team": 500_000}


def _float_kl(row: Dict[str, int], bundle: Dict[str, Fraction]) -> float:
    total = float(sum(bundle.values()))
    return sum(
        (w / 1e6) * math.log((w / 1e6) / (float(bundle[name]) / total))
        for name, w in row.items()
        if w
    )


@pytest.mark.parametrize(
    ("thousandths", "expected"),
    [
        (0, "1"),
        (500, "0.1534264097200273452913839392"),
        (1000, "0"),
        (1500, "0.1081976621622465729670196732"),
        (2000, "0.386294361119890618834464243"),
        (3000, "1.295836866004329074185735711"),
    ],
)
def test_a_multiplier_diverges_as_a_poisson_rate_does(thousandths: int, expected: str) -> None:
    held = tilt.multiplier_divergence(thousandths)
    assert format(held, "f") == expected
    m = thousandths / 1000
    assert (
        float(held) == pytest.approx(0.0 if m == 0 else m * math.log(m) - m + 1, abs=1e-12)
        or m == 0
    )


def test_a_multiplier_of_zero_diverges_by_its_limit() -> None:
    assert tilt.multiplier_divergence(0) == 1


@pytest.mark.parametrize("bad", [-1, 1.5, True, "1000"])
def test_a_multiplier_is_a_whole_number_of_thousandths(bad: object) -> None:
    with pytest.raises(ValueError, match="thousandths"):
        tilt.multiplier_divergence(bad)  # type: ignore[arg-type]


def test_a_row_diverges_by_its_relative_entropy() -> None:
    held = tilt.row_divergence(ROW, BUNDLE)
    assert format(held, "f") == "0.5849964984834282490213306191"
    assert float(held) == pytest.approx(_float_kl(ROW, BUNDLE), abs=1e-12)


def test_the_bundle_row_diverges_by_nothing_and_unnormalised_weights_are_read_against_their_total() -> (
    None
):
    same = {"basic": 600_000, "pro": 300_000, "team": 100_000}
    assert tilt.row_divergence(same, BUNDLE) == 0
    scaled = {name: weight * 7 for name, weight in BUNDLE.items()}
    assert tilt.row_divergence(same, scaled) == 0


def test_a_row_may_not_weight_a_state_the_bundle_forbids() -> None:
    with pytest.raises(ValueError, match="forbids"):
        tilt.row_divergence(
            {"basic": 500_000, "gold": 500_000}, {"basic": Fraction(1), "gold": Fraction(0)}
        )


@pytest.mark.parametrize(
    ("cap", "expected", "held"),
    [
        ("5", ROW, "0.5849964984834282490213306191"),
        (
            "0.3",
            {"basic": 300_334, "pro": 335_792, "team": 363_874},
            "0.2999987428086952752257825493",
        ),
        (
            "0.1",
            {"basic": 419_998, "pro": 343_894, "team": 236_108},
            "0.0999992072706092213280068646",
        ),
        (
            "0.01",
            {"basic": 541_303, "pro": 321_153, "team": 137_544},
            "0.00999982899768927507490561048",
        ),
        (
            "0.0001",
            {"basic": 594_065, "pro": 302_430, "team": 103_505},
            "0.000099985615652341801722280006",
        ),
    ],
)
def test_a_row_over_its_cap_is_pulled_back_along_the_tilt_path(
    cap: str, expected: Dict[str, int], held: str
) -> None:
    row, divergence = tilt.pull_back(ROW, BUNDLE, Decimal(cap))
    assert row == expected
    assert format(divergence, "f") == held
    assert sum(expected.values()) == tilt.GRID
    assert divergence <= Decimal(cap)
    # The row sits on the tilt path through the bundle's row and the entry's, and uses most of the cap.
    if Decimal(cap) < tilt.row_divergence(ROW, BUNDLE):
        assert float(divergence) > 0.99 * float(cap)
        assert _float_kl(expected, BUNDLE) == pytest.approx(float(divergence), abs=1e-9)


def test_a_pull_back_moves_each_state_the_way_the_entry_does_and_no_further() -> None:
    row, _ = tilt.pull_back(ROW, BUNDLE, Decimal("0.1"))
    assert row is not None
    # The entry lowers basic and raises team; the pulled-back row does too, by less.
    assert ROW["basic"] < row["basic"] < int(BUNDLE["basic"] * tilt.GRID)
    assert int(BUNDLE["team"] * tilt.GRID) < row["team"] < ROW["team"]


def test_a_cap_nothing_fits_gives_the_bundle_row() -> None:
    assert tilt.pull_back(ROW, BUNDLE, Decimal(0)) == (None, Decimal(0))


def test_a_row_within_its_cap_is_kept_as_it_is() -> None:
    row, held = tilt.pull_back(ROW, BUNDLE, Decimal("0.6"))
    assert row == ROW
    assert held == tilt.row_divergence(ROW, BUNDLE)


def test_the_grid_gives_every_allowed_state_a_step_and_totals_a_million() -> None:
    bundle = {"a": Fraction(999_999, 1_000_000), "b": Fraction(1, 1_000_000)}
    row, _ = tilt.pull_back({"a": 1, "b": 999_999}, bundle, Decimal("1000"))
    assert row == {"a": 1, "b": 999_999}
    near, _ = tilt.pull_back({"a": 1, "b": 999_999}, bundle, Decimal("0.5"))
    assert near is not None
    assert sum(near.values()) == tilt.GRID
    assert min(near.values()) >= 1


def test_ties_in_the_remainder_go_by_the_name_in_nfc() -> None:
    # Three equal shares of a million leave one step over: the first name in NFC order takes it.
    third = Fraction(1, 3)
    bundle = {"a": third, "b": third, "c": third}
    row, _ = tilt.pull_back({"a": 333_334, "b": 333_333, "c": 333_333}, bundle, Decimal("1"))
    assert row == {"a": 333_334, "b": 333_333, "c": 333_333}
    flat = tilt._to_grid({name: Decimal(1) / Decimal(3) for name in bundle}, list(bundle))
    assert flat == {"a": 333_334, "b": 333_333, "c": 333_333}
    reordered = tilt._to_grid({name: Decimal(1) / Decimal(3) for name in bundle}, ["c", "b", "a"])
    assert reordered == flat


def test_the_states_run_in_canonical_order() -> None:
    composed = chr(0xE9)
    decomposed = "e" + chr(0x301)
    # Equal after NFC, the name as written breaks the tie.
    assert tilt.states_in_order(["b", composed, "a", decomposed]) == [
        "a",
        "b",
        decomposed,
        composed,
    ]


def test_the_context_is_pinned() -> None:
    assert tilt.CONTEXT.prec == 28
    assert tilt.CONTEXT.rounding == "ROUND_HALF_EVEN"


def test_a_negative_cap_is_refused() -> None:
    with pytest.raises(ValueError, match="cap"):
        tilt.pull_back(ROW, BUNDLE, Decimal(-1))


def _bisect_in_floats(row: Dict[str, int], bundle: Dict[str, Fraction], cap: float) -> List[float]:
    p = {name: float(w) for name, w in bundle.items()}
    q = {name: w / 1e6 for name, w in row.items()}

    def at(t: float) -> Dict[str, float]:
        raw = {n: math.exp((1 - t) * math.log(p[n]) + t * math.log(q[n])) for n in p}
        total = sum(raw.values())
        return {n: v / total for n, v in raw.items()}

    lo, hi = 0.0, 1.0
    for _ in range(tilt.BISECTION_STEPS):
        mid = (lo + hi) / 2
        r = at(mid)
        kl = sum(r[n] * math.log(r[n] / p[n]) for n in p)
        if kl <= cap:
            lo = mid
        else:
            hi = mid
    return [at(lo)[n] for n in sorted(p)]


def test_the_pulled_back_row_is_the_float_bisection_to_within_the_grid() -> None:
    row, _ = tilt.pull_back(ROW, BUNDLE, Decimal("0.1"))
    assert row is not None
    expected = _bisect_in_floats(ROW, BUNDLE, 0.1)
    for name, share in zip(sorted(row), expected, strict=True):
        assert row[name] / 1e6 == pytest.approx(share, abs=2e-6)
