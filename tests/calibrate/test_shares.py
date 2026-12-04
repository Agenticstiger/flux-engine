# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A fit that moves one share of a list of shares keeps the list summing to 1.

The kernel refuses a list of weights that does not sum to 1 and never renormalises it, so a candidate that set
one element of ``binWeights`` and left the rest would stop the fit. The candidate bundle scales the other
elements of that list by one factor, in exact arithmetic, and leaves every other list as it was.

* **The rule.** A moved share takes its value, the others keep their proportions and the list sums to
  exactly 1; a list no candidate moved keeps its bytes; shares that leave nothing for the others are
  refused (``FLX-7101``) with the list named.
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any, Dict, List, Optional

import pytest
import yaml

from flux_engine.calibrate.patch import locate_items, splice
from flux_engine.calibrate.shares import (
    DIGITS,
    is_share_pointer,
    locate_share_lists,
    rescaled,
)
from flux_engine.core.errors import FluxError
from flux_stats.spelling import render_exact

LIST = """\
columns:
  plan:
    levelWeights:
    - '0.5'
    - "0.3"
    - 0.2
  other:
    levelWeights:
    - '1'
"""
TOKENS = ("columns", "plan", "levelWeights")


def _written(text: str, moved: Dict[int, Fraction]) -> str:
    (share_list,) = locate_share_lists(text, "doc.yml", [(*TOKENS, str(next(iter(moved))))])
    own = [(share_list.items[index][0], render_exact(value)) for index, value in moved.items()]
    return splice(text, [*own, *rescaled(share_list, moved)])


def _weights(text: str) -> List[Any]:
    return yaml.safe_load(text)["columns"]["plan"]["levelWeights"]


def test_a_share_is_recognised_by_the_list_it_is_in() -> None:
    assert is_share_pointer(("a", "levelWeights", "0"))
    assert is_share_pointer(("a", "binWeights", "12"))
    assert is_share_pointer(("a", "weights", "1"))
    assert not is_share_pointer(("a", "levelWeights"))
    assert not is_share_pointer(("a", "levels", "0"))
    assert not is_share_pointer(("a", "binWeights", "x"))


def test_the_other_shares_keep_their_proportions_and_the_list_sums_to_one() -> None:
    text = _written(LIST, {0: Fraction(1, 5)})
    weights = [Fraction(str(item)) for item in _weights(text)]
    assert weights == [Fraction(1, 5), Fraction(48, 100), Fraction(32, 100)]
    assert sum(weights) == 1


def test_a_factor_that_does_not_terminate_still_sums_exactly_to_one() -> None:
    text = _written(LIST, {2: Fraction(1, 3)})
    weights = [Fraction(str(item)) for item in _weights(text)]
    assert weights[2] == Fraction(1, 3)
    assert sum(weights) == 1
    # 0.5 : 0.3 are kept to the last place written.
    assert abs(weights[0] / weights[1] - Fraction(5, 3)) < Fraction(1, 10 ** (DIGITS - 2))


def test_two_moved_shares_leave_the_rest_what_they_do_not_take() -> None:
    text = _written(LIST, {0: Fraction(1, 2), 1: Fraction(1, 4)})
    weights = [Fraction(str(item)) for item in _weights(text)]
    assert weights == [Fraction(1, 2), Fraction(1, 4), Fraction(1, 4)]


def test_an_element_keeps_its_quote_and_every_other_list_keeps_its_bytes() -> None:
    text = _written(LIST, {0: Fraction(1, 5)})
    assert "- '0.2'" in text and '- "0.48"' in text and "- 0.32" in text
    assert text.endswith("  other:\n    levelWeights:\n    - '1'\n")


def test_a_list_whose_others_already_fit_is_not_rewritten() -> None:
    (share_list,) = locate_share_lists(LIST, "doc.yml", [(*TOKENS, "0")])
    assert rescaled(share_list, {0: Fraction(1, 2)}) == []


@pytest.mark.parametrize(
    ("moved", "why"),
    [
        ({0: Fraction(1)}, "leave nothing for the others"),
        ({0: Fraction(7, 5)}, "leave nothing for the others"),
        ({0: Fraction(1, 2), 1: Fraction(1, 2)}, "leave nothing for the others"),
        ({0: Fraction(1, 2), 1: Fraction(1, 4), 2: Fraction(1, 4)}, None),
        ({0: Fraction(1, 2), 1: Fraction(1, 4), 2: Fraction(1, 2)}, "no other element"),
    ],
)
def test_shares_that_cannot_sum_to_one_again_are_refused_naming_the_list(
    moved: Dict[int, Fraction], why: Optional[str]
) -> None:
    (share_list,) = locate_share_lists(LIST, "doc.yml", [(*TOKENS, "0")])
    if why is None:
        assert rescaled(share_list, moved) == []
        return
    with pytest.raises(FluxError) as error:
        rescaled(share_list, moved)
    assert error.value.code.code == "FLX-7101"
    assert why in str(error.value) and "/columns/plan/levelWeights" in str(error.value)
    assert "nothing was written" in str(error.value)


def test_others_that_are_all_zero_are_refused() -> None:
    text = LIST.replace("'0.5'", "'1'").replace('"0.3"', "'0'").replace("- 0.2\n", "- '0'\n")
    (share_list,) = locate_share_lists(text, "doc.yml", [(*TOKENS, "0")])
    with pytest.raises(FluxError) as error:
        rescaled(share_list, {0: Fraction(1, 2)})
    assert error.value.code.code == "FLX-7101" and "the others are 0" in str(error.value)


def test_items_of_a_list_are_located_in_order() -> None:
    found = locate_items(LIST, "doc.yml", TOKENS)
    assert [LIST[where.start : where.end] for where in found] == ["'0.5'", '"0.3"', "0.2"]


RELATIVE = """\
columns:
  plan:
    levelWeights:
    - '3'
    - '5'
    - '2'
"""


def test_relative_weights_keep_the_total_they_had() -> None:
    (share_list,) = locate_share_lists(RELATIVE, "doc.yml", [(*TOKENS, "0")])
    own = [(share_list.items[0][0], "4")]
    text = splice(RELATIVE, [*own, *rescaled(share_list, {0: Fraction(4)})])
    weights = [Fraction(str(item)) for item in _weights(text)]
    assert weights[0] == 4
    assert sum(weights) == 10
    assert abs(weights[1] / weights[2] - Fraction(5, 2)) < Fraction(1, 10**12)


def test_a_row_of_a_given_weight_table_is_a_list_of_shares() -> None:
    assert is_share_pointer(
        ("emits", "t", "fidelity", "columns", "c", "binWeightsGiven", "low", "1")
    )
    assert is_share_pointer(("c", "levelWeightsGiven", "a", "b", "2"))
    # A level that happens to be called weights, under a Given table, is a key, not a list's name.
    assert is_share_pointer(("c", "binWeightsGiven", "weights", "1"))
    (share_list,) = locate_share_lists(
        "c:\n  binWeightsGiven:\n    weights:\n    - '0.5'\n    - '0.5'\n",
        "doc.yml",
        [("c", "binWeightsGiven", "weights", "1")],
    )
    assert share_list.tokens == ("c", "binWeightsGiven", "weights")


def test_a_list_that_is_not_plain_numbers_is_left_as_it_was() -> None:
    text = "a:\n  levelWeights:\n  - &x '0.5'\n  - *x\nb:\n  levelWeights:\n  - '0.5'\n  - high\n"
    assert locate_share_lists(text, "doc.yml", [("a", "levelWeights", "0")]) == ()
    assert locate_share_lists(text, "doc.yml", [("b", "levelWeights", "0")]) == ()
    mapping = "c:\n  levelWeightsGiven:\n    a:\n      x: '0.5'\n      y: '0.5'\n"
    assert locate_share_lists(mapping, "doc.yml", [("c", "levelWeightsGiven", "a", "x")]) == ()


def test_a_rescale_that_would_write_a_negative_share_is_refused() -> None:
    tiny = "w:\n  weights:\n  - '0.9999999999999994'\n"
    tiny += "".join("  - '0.0000000000000000006'\n" for _ in range(1000))
    (share_list,) = locate_share_lists(tiny, "doc.yml", [("w", "weights", "0")])
    with pytest.raises(FluxError) as error:
        rescaled(share_list, {0: Fraction(1) - Fraction(55, 10**17)})
    assert error.value.code.code == "FLX-7101"
    assert "below 0" in str(error.value) and "/w/weights" in str(error.value)
    items = "w:\n  weights:\n  - '0.505'\n" + "".join("  - '0.005'\n" for _ in range(99))
    (share_list,) = locate_share_lists(items, "doc.yml", [("w", "weights", "0")])
    with pytest.raises(FluxError) as again:
        rescaled(share_list, {0: Fraction(1) - Fraction(16, 10**17)})
    assert again.value.code.code == "FLX-7101"
