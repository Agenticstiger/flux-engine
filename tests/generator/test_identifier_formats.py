# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The layout of a formatted identifier: unique by construction, by shares, on either path."""

from __future__ import annotations

import pickle
from collections import Counter
from fractions import Fraction
from types import SimpleNamespace
from typing import Any, Sequence, Tuple

import numpy as np
import pytest

from flux_engine.core.errors import FluxError
from flux_engine.generator.identifier_formats import (
    ColumnFormat,
    FormattedKey,
    formatted_layout,
    pattern_counts,
)
from flux_engine.seam.identifiers import IdentifierEntry, patterns_of
from flux_engine.seam.resolve import FLX_3105

pytestmark = pytest.mark.unit


def _layout(
    shares: Sequence[Tuple[str, str]], rows: int, *, column: str = "tag", h: str = "ab"
) -> FormattedKey:
    patterns = patterns_of([{"mask": label} for label, _ in shares], where="f", code=FLX_3105)
    entry = IdentifierEntry(column, patterns, tuple(Fraction(share) for _, share in shares))
    plan: Any = SimpleNamespace(
        sim_id="s", seam_digest="sha256:" + h * 32, expose=SimpleNamespace(expose_id="beds")
    )
    return formatted_layout(plan, column, ColumnFormat(entry), rows)


def _all(layout: FormattedKey) -> Any:
    return layout.values_at(np.arange(layout.rows, dtype=np.int64))


@pytest.mark.parametrize("rows", [1, 2, 7, 100, 1000])
def test_every_row_has_its_own_value_and_each_pattern_its_share(rows: int) -> None:
    layout = _layout([("P999", "0.5"), ("QA9", "0.25"), ("X-9999", "0.25")], rows)
    values = _all(layout)
    assert len(set(values)) == rows
    assert Counter(v[0] if v[0] in "PQ" and "-" not in v else "-" for v in values) == Counter(
        dict(
            zip(
                "PQ-",
                pattern_counts(rows, (Fraction(1, 2), Fraction(1, 4), Fraction(1, 4))),
                strict=True,
            )
        )
    )


@pytest.mark.parametrize(
    "shares",
    [
        [("99", "1")],
        [("K9", "0.1"), ("L9A", "0.2"), ("M\\9X9", "0.7")],
        [("X" * 13, "0.5"), ("-" + "X" * 13, "0.5")],
        [("X" * 20, "0.5"), ("9" * 40, "0.5")],
    ],
    ids=["small", "mixed", "past 2^63", "past 2^128"],
)
def test_the_array_path_writes_what_the_per_row_path_writes(shares: Any) -> None:
    layout = _layout(shares, 60)
    rows = np.array([59, 0, 7, 7, 31], dtype=np.int64)
    assert layout.values_at(rows) == [layout.value_at(int(row)) for row in rows]
    assert layout.values_at(np.array([], dtype=np.int64)) == []


def test_a_pattern_at_its_capacity_holds_every_value_once() -> None:
    layout = _layout([("B9", "0.5"), ("C9", "0.5")], 20)
    assert sorted(_all(layout)) == [f"{p}{d}" for p in "BC" for d in range(10)]


def test_a_row_past_its_patterns_capacity_is_refused_by_its_own_code_on_either_path() -> None:
    """The layout itself is made: a projected emit is laid out at a guess of its rows first."""
    layout = _layout([("B9", "0.5"), ("C9", "0.5")], 21)
    for read in (lambda: _all(layout), lambda: [layout.value_at(row) for row in range(21)]):
        with pytest.raises(FluxError, match="takes 11 of the 21 rows .* holds 10 values") as said:
            read()
        assert said.value.code.code == "FLX-3422"


def test_a_pattern_the_permutation_cannot_cover_is_refused() -> None:
    assert _layout([("X" * 49, "1")], 3).runs[0].space < 2**256
    with pytest.raises(FluxError, match="more than 2\\^256") as refused:
        _layout([("X" * 50, "1")], 3)
    assert refused.value.code.code == "FLX-3422"


@pytest.mark.parametrize("place", [0, 1, 2])
def test_a_pattern_with_no_share_takes_no_row_wherever_it_stands(place: int) -> None:
    shares = [("B99", "0.5"), ("C99", "0.5")]
    shares.insert(place, ("Z99", "0"))
    layout = _layout(shares, 50)
    values = _all(layout)
    assert len(set(values)) == 50 and not any(value.startswith("Z") for value in values)
    assert [layout.value_at(row) for row in range(50)] == values


def test_the_counts_round_by_the_largest_remainder_and_a_tie_goes_first() -> None:
    third = Fraction(1, 3)
    assert pattern_counts(10, (third, third, third)) == (4, 3, 3)
    assert pattern_counts(3, (Fraction(1, 2), Fraction(1, 2))) == (2, 1)
    assert pattern_counts(0, (Fraction(1, 2), Fraction(1, 2))) == (0, 0)
    assert pattern_counts(7, (Fraction(1, 10), Fraction(9, 10))) == (1, 6)


def test_the_values_follow_h_and_the_column() -> None:
    base = _all(_layout([("99999", "1")], 30))
    assert base == _all(_layout([("99999", "1")], 30))
    assert base != _all(_layout([("99999", "1")], 30, h="cd"))
    assert base != _all(_layout([("99999", "1")], 30, column="other"))


def test_a_layout_a_worker_receives_is_the_layout_that_was_sent() -> None:
    layout = _layout([("B99", "0.5"), ("C99", "0.5")], 50)
    sent = pickle.loads(pickle.dumps(layout))
    assert sent == layout and hash(sent) == hash(layout) and _all(sent) == _all(layout)
