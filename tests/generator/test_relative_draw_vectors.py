# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The vector file of the draw over a distribution relative to a parent value.

``tests/vectors/relative-draw-vectors.json`` pins EXPR-SPEC-2 section 6's one-uniform draw:
each case gives a ``distribution`` setting, a form, the values of ``c``, the parent value, the
rule's interval and a set of draws, and the file keeps the thresholds, the count of values
inside each bin left and the value each draw chooses. Every answer is computed by
``tests/generator/relative_draw_reference.py``, never typed, and the first test fails until the
file matches it. Regenerate it with::

    python -m tests.generator.test_relative_draw_vectors

The second test holds the engine's module to every vector.
"""

from __future__ import annotations

import json
import sys
from datetime import date
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

from flux_engine.generator.relative_draw import (
    DrawPlan,
    Space,
    draw_relative,
    plan_relative,
    read_distribution,
)
from tests.generator import relative_draw_reference as ref

pytestmark = pytest.mark.unit

VECTORS = Path(__file__).resolve().parents[1] / "vectors" / "relative-draw-vectors.json"
REGENERATE = "python -m tests.generator.test_relative_draw_vectors"

DIFF, RATIO, DAYS = "c - p", "c / p", "DAYS_BETWEEN(p, c)"
TWO62 = 2**62


def day(year: int, month: int, number: int) -> int:
    return date(year, month, number).toordinal()


def case(
    form: str,
    bins: List[Any],
    weights: List[Any],
    p: Optional[object],
    interval: Tuple[object, object],
    *,
    closed: Optional[str] = None,
    kind: str = "number",
    exponent: int = 0,
    keys: Optional[List[int]] = None,
    domain: Optional[Tuple[int, int]] = None,
) -> Dict[str, Any]:
    """One case in the vector file's shape: every integer a decimal string."""
    distribution: Dict[str, Any] = {"of": form, "bins": bins, "binWeights": weights}
    if closed is not None:
        distribution["closed"] = closed
    space: Dict[str, Any] = {"kind": kind}
    if kind == "number":
        space["exponent"] = exponent
    if keys is not None:
        space["keys"] = [str(key) for key in keys]
    if domain is not None:
        space["domain"] = [str(domain[0]), str(domain[1])]
    return {
        "distribution": distribution,
        "form": form,
        "space": space,
        "p": None if p is None else str(p),
        "interval": [str(interval[0]), str(interval[1])],
    }


#: Every case: a name, what it covers (tags the coverage test reads), and the case itself.
CASES: List[Tuple[str, Tuple[str, ...], Dict[str, Any]]] = [
    (
        "difference, bins closed below, every edge holds a value",
        ("difference", "lower", "edges-lower"),
        case(DIFF, ["0", "5", "10", "15"], ["1", "2", "3"], 100, (90, 130)),
    ),
    (
        "difference, bins closed above, every edge holds a value",
        ("difference", "upper", "edges-upper"),
        case(DIFF, ["0", "5", "10", "15"], ["1", "2", "3"], 100, (90, 130), closed="upper"),
    ),
    (
        "difference, an explicit lower closure equals the default",
        ("difference", "lower"),
        case(DIFF, ["0", "5", "10", "15"], ["1", "2", "3"], 100, (90, 130), closed="lower"),
    ),
    (
        "a bin of weight zero drops out",
        ("zero-weight",),
        case(DIFF, ["0", "5", "10", "15"], ["1", "0", "3"], 100, (90, 130)),
    ),
    (
        "a bin with no value inside the interval drops out",
        ("no-value-inside",),
        case(DIFF, ["0", "5", "10", "15"], ["1", "2", "3"], 100, (100, 104)),
    ),
    (
        "bins partly inside the interval keep a scaled weight",
        ("partly-inside",),
        case(DIFF, ["0", "5", "10", "15"], ["1", "2", "3"], 100, (102, 107)),
    ),
    (
        "an interval inside one bin",
        ("inside-one-bin",),
        case(DIFF, ["0", "5", "10", "15"], ["1", "2", "3"], 100, (106, 108)),
    ),
    (
        "an interval of one value",
        ("inside-one-bin",),
        case(DIFF, ["0", "5", "10", "15"], ["1", "2", "3"], 100, (110, 110)),
    ),
    (
        "no bin left: the interval is past every bin",
        ("no-bin-left",),
        case(DIFF, ["0", "5", "10", "15"], ["1", "2", "3"], 100, (200, 300)),
    ),
    (
        "no bin left: the interval is empty",
        ("no-bin-left",),
        case(DIFF, ["0", "5", "10", "15"], ["1", "2", "3"], 100, (130, 90)),
    ),
    (
        "no bin left: the only bin with a value inside has weight zero",
        ("no-bin-left", "zero-weight"),
        case(DIFF, ["0", "5", "10", "15"], ["0", "0", "3"], 100, (100, 109)),
    ),
    (
        "a NULL parent value",
        ("null-p",),
        case(DIFF, ["0", "5", "10", "15"], ["1", "2", "3"], None, (90, 130)),
    ),
    (
        "negative edges, bins closed below",
        ("difference", "lower", "edges-lower"),
        case(DIFF, ["-10", "-5", "0", "5"], ["3", "1", "1"], 20, (5, 30)),
    ),
    (
        "a bin that is one value wide",
        ("difference", "lower"),
        case(DIFF, ["0", "1", "2"], ["1", "1"], 7, (0, 20)),
    ),
    (
        "edges and weights written as integers, with trailing zeros and an exponent",
        ("difference", "lower", "decimal-grammar"),
        case(DIFF, ["0", 5, "1E+1", "1.50E+1"], [1, "2.0", "3E0"], 100, (90, 130)),
    ),
    (
        "ratio, bins closed below, every edge holds a value",
        ("ratio", "lower", "edges-lower"),
        case(RATIO, ["0.5", "1", "2", "4"], ["1", "2", "1"], 10, (1, 60)),
    ),
    (
        "ratio, bins closed above, every edge holds a value",
        ("ratio", "upper", "edges-upper"),
        case(RATIO, ["0.5", "1", "2", "4"], ["1", "2", "1"], 10, (1, 60), closed="upper"),
    ),
    (
        "ratio with a parent value off the grid",
        ("ratio",),
        case(RATIO, ["0.5", "1", "2", "4"], ["1", "2", "1"], "7/2", (0, 30)),
    ),
    (
        "ratio with negative edges",
        ("ratio",),
        case(RATIO, ["-2", "0", "2"], ["1", "3"], 4, (-20, 20)),
    ),
    (
        "ratio with a parent value of zero",
        ("ratio-p-zero",),
        case(RATIO, ["0.5", "1", "2", "4"], ["1", "2", "1"], 0, (1, 60)),
    ),
    (
        "ratio with a negative parent value",
        ("ratio-p-negative",),
        case(RATIO, ["0.5", "1", "2", "4"], ["1", "2", "1"], -10, (-60, 60)),
    ),
    (
        "difference with a parent value of zero holds",
        ("difference",),
        case(DIFF, ["-2", "0", "2"], ["1", "1"], 0, (-5, 5)),
    ),
    (
        "decimal at exponent -2, a parent value off the grid",
        ("decimal", "off-grid"),
        case(DIFF, ["-0.05", "0.05", "0.1"], ["2", "5"], "5/2", (-10, 20), exponent=-2),
    ),
    (
        "decimal at exponent -2, edges on the grid, both closures",
        ("decimal", "edges-lower"),
        case(DIFF, ["-0.02", "0.02", "0.05"], ["1", "1"], 3, (-10, 20), exponent=-2),
    ),
    (
        "decimal at exponent -2, bins closed above",
        ("decimal", "edges-upper"),
        case(
            DIFF, ["-0.02", "0.02", "0.05"], ["1", "1"], 3, (-10, 20), exponent=-2, closed="upper"
        ),
    ),
    (
        "decimal at a positive exponent",
        ("decimal",),
        case(DIFF, ["0", "100", "1000"], ["1", "1"], 5, (0, 50), exponent=2),
    ),
    (
        "a column's domain counts in the values a bin holds",
        ("partly-inside", "domain"),
        case(DIFF, ["-10", "0", "10"], ["1", "1"], 5, (2, 100), domain=(0, 1000)),
    ),
    (
        "date across 29 February, bins closed below",
        ("date", "lower", "leap-day", "edges-lower"),
        case(
            DAYS,
            ["0", "4", "5", "12"],
            ["2", "1", "3"],
            day(2024, 2, 25),
            (day(2024, 2, 20), day(2024, 3, 10)),
            kind="date",
        ),
    ),
    (
        "date across 29 February, bins closed above",
        ("date", "upper", "leap-day", "edges-upper"),
        case(
            DAYS,
            ["0", "4", "5", "12"],
            ["2", "1", "3"],
            day(2024, 2, 25),
            (day(2024, 2, 20), day(2024, 3, 10)),
            kind="date",
            closed="upper",
        ),
    ),
    (
        "date, an interval cutting the leap day's bins",
        ("date", "leap-day", "partly-inside"),
        case(
            DAYS,
            ["0", "4", "5", "12"],
            ["2", "1", "3"],
            day(2024, 2, 25),
            (day(2024, 2, 27), day(2024, 3, 2)),
            kind="date",
        ),
    ),
    (
        "date in a year without a leap day",
        ("date",),
        case(
            DAYS,
            ["0", "4", "5", "12"],
            ["2", "1", "3"],
            day(2023, 2, 25),
            (day(2023, 2, 20), day(2023, 3, 10)),
            kind="date",
        ),
    ),
    (
        "date at the first day a date holds",
        ("date", "domain"),
        case(DAYS, ["-10", "10"], ["1"], 3, (1, 20), kind="date"),
    ),
    (
        "date at the last day a date holds",
        ("date", "domain"),
        case(
            DAYS,
            ["-10", "0", "10"],
            ["1", "1"],
            day(9999, 12, 29),
            (day(9999, 12, 25), day(9999, 12, 31)),
            kind="date",
        ),
    ),
    (
        "date with a NULL parent value",
        ("date", "null-p"),
        case(DAYS, ["0", "4"], ["1"], None, (1, 100), kind="date"),
    ),
    (
        "a sparse key space, difference, bins closed below",
        ("keys", "sparse", "edges-lower"),
        case(
            DIFF,
            ["0", "7", "8", "37", "98"],
            ["1", "2", "3", "4"],
            3,
            (4, 100),
            keys=[3, 4, 10, 11, 12, 40, 41, 100],
        ),
    ),
    (
        "a sparse key space, difference, bins closed above",
        ("keys", "sparse", "edges-upper"),
        case(
            DIFF,
            ["0", "7", "8", "37", "98"],
            ["1", "2", "3", "4"],
            3,
            (4, 100),
            keys=[3, 4, 10, 11, 12, 40, 41, 100],
            closed="upper",
        ),
    ),
    (
        "a sparse key space, the interval inside a gap",
        ("keys", "sparse", "no-bin-left"),
        case(
            DIFF,
            ["0", "7", "8", "37", "98"],
            ["1", "2", "3", "4"],
            3,
            (13, 39),
            keys=[3, 4, 10, 11, 12, 40, 41, 100],
        ),
    ),
    (
        "a sparse key space, ratio",
        ("keys", "sparse", "ratio"),
        case(
            RATIO,
            ["1", "2", "5", "20"],
            ["1", "1", "2"],
            "5/2",
            (0, 1000),
            keys=[2, 3, 5, 6, 12, 13, 50, 51, 400],
        ),
    ),
    (
        "date keys",
        ("keys", "date"),
        case(
            DAYS,
            ["0", "10", "40"],
            ["1", "2"],
            day(2024, 2, 1),
            (day(2024, 2, 5), day(2024, 3, 20)),
            kind="date",
            keys=[day(2024, 2, d) for d in (1, 3, 10, 11, 21)]
            + [day(2024, 3, d) for d in (1, 12, 13, 14)],
        ),
    ),
    (
        "a key space with a NULL parent value",
        ("keys", "null-p"),
        case(DIFF, ["0", "10"], ["1"], None, (0, 100), keys=[1, 2, 3]),
    ),
    (
        "units near 2**62, difference, bins closed below",
        ("near-2-62", "difference", "edges-lower"),
        case(DIFF, ["-3", "0", "3"], ["1", "3"], TWO62, (TWO62 - 3, TWO62 + 2)),
    ),
    (
        "units near 2**62, difference, bins closed above",
        ("near-2-62", "difference", "edges-upper"),
        case(DIFF, ["-3", "0", "3"], ["1", "3"], TWO62, (TWO62 - 3, TWO62 + 2), closed="upper"),
    ),
    (
        "units near 2**62, ratio",
        ("near-2-62", "ratio"),
        case(
            RATIO,
            ["0.999999999999999998", "1", "1.000000000000000002"],
            ["1", "1"],
            TWO62,
            (TWO62 - 6, TWO62 + 6),
        ),
    ),
    (
        "units near 2**62, a sparse key space",
        ("near-2-62", "keys", "sparse"),
        case(
            DIFF,
            ["-10", "0", "10"],
            ["1", "2"],
            TWO62,
            (TWO62 - 9, TWO62 + 9),
            keys=[TWO62 - 12, TWO62 - 9, TWO62 - 1, TWO62, TWO62 + 5, TWO62 + 9, TWO62 + 40],
        ),
    ),
    (
        "a bin far wider than the interval",
        ("wide-bin", "partly-inside"),
        case(DIFF, ["-50000", "0", "50000"], ["1", "1"], 1000, (997, 1003)),
    ),
    (
        "a bin with too little share to hold a draw of its own",
        ("tiny-share",),
        case(DIFF, ["0", "1", "2", "3"], ["0.00000000000000000001", "1", "1"], 10, (0, 20)),
    ),
    (
        "weights of one in three",
        ("difference", "lower"),
        case(DIFF, ["0", "1", "2", "3"], ["1", "1", "1"], 0, (0, 2)),
    ),
]

#: What the cases must cover, one tag each (the spec's list for this file).
REQUIRED_TAGS = {
    "difference",
    "ratio",
    "date",
    "lower",
    "upper",
    "edges-lower",
    "edges-upper",
    "zero-weight",
    "no-value-inside",
    "partly-inside",
    "inside-one-bin",
    "no-bin-left",
    "ratio-p-zero",
    "ratio-p-negative",
    "null-p",
    "off-grid",
    "decimal",
    "leap-day",
    "sparse",
    "near-2-62",
    "decimal-grammar",
}


def draws_for(made: Optional[ref.Plan]) -> List[int]:
    """The draws a vector holds: 0, 2**53 - 1, a mid-range one, and each threshold's two sides."""
    chosen = {0, 1, ref.TWO53 // 2, ref.TWO53 - 1}
    if made is not None:
        chosen.update(ref.edge_us(made))
    return sorted(chosen)


def build_vectors() -> Dict[str, Any]:
    vectors = []
    for name, tags, one in CASES:
        made = ref.plan(one)
        vectors.append(
            {
                "name": name,
                "covers": list(tags),
                "case": one,
                "thresholds": [] if made is None else [str(t) for t in made.thresholds],
                "counts": [] if made is None else [str(len(v)) for v in made.inside],
                "draws": [
                    {"u": str(u), "value": None if (v := ref.draw(one, u)) is None else str(v)}
                    for u in draws_for(made)
                ],
            }
        )
    return {
        "description": (
            "Pinned draws for EXPR-SPEC-2 section 6's one-uniform draw over a distribution "
            "relative to a parent value. Every threshold, count and value below is computed "
            "by tests/generator/relative_draw_reference.py, never typed. Every integer is a "
            "decimal string: units are ordinal days for a date and the value divided by "
            "10**exponent for a number; 'p' is a fraction of units; a null value is a row "
            "that cannot hold."
        ),
        "regenerate": REGENERATE,
        "vectors": vectors,
    }


def _render(vectors: Dict[str, Any]) -> str:
    return json.dumps(vectors, indent=2) + "\n"


# ---------------------------------------------------------------------------
# The engine, driven from a case
# ---------------------------------------------------------------------------


def engine_space(raw: Dict[str, Any]) -> Space:
    keys = None if raw.get("keys") is None else tuple(int(key) for key in raw["keys"])
    domain = None if raw.get("domain") is None else (int(raw["domain"][0]), int(raw["domain"][1]))
    return Space(raw["kind"], int(raw.get("exponent", 0)), keys, domain)


def engine_args(one: Dict[str, Any]) -> Tuple[Any, str, Any, Space, int, int]:
    """A case as the engine's arguments: distribution, form, p, space, lo and hi."""
    dist = read_distribution(one["distribution"], where="the rule")
    p: Any = None
    if one["p"] is not None:
        p = Fraction(one["p"])
        p = int(p) if p.denominator == 1 else p
    lo, hi = int(one["interval"][0]), int(one["interval"][1])
    return dist, one["form"], p, engine_space(one["space"]), lo, hi


def engine_plan(one: Dict[str, Any]) -> Optional[DrawPlan]:
    return plan_relative(*engine_args(one))


def engine_draw(one: Dict[str, Any], u: int) -> Optional[int]:
    return draw_relative(*engine_args(one), u)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.golden
def test_the_vector_file_is_current() -> None:
    assert VECTORS.read_text(encoding="utf-8") == _render(build_vectors()), f"run {REGENERATE}"


def test_the_cases_cover_what_the_file_must_pin() -> None:
    covered = {tag for _, tags, _ in CASES for tag in tags}
    assert REQUIRED_TAGS <= covered, sorted(REQUIRED_TAGS - covered)
    names = [name for name, _, _ in CASES]
    assert len(names) == len(set(names))


def _loaded() -> List[Dict[str, Any]]:
    return list(json.loads(VECTORS.read_text(encoding="utf-8"))["vectors"])


@pytest.mark.golden
@pytest.mark.parametrize("name", [name for name, _, _ in CASES])
def test_the_engine_equals_every_vector(name: str) -> None:
    vector = next(v for v in _loaded() if v["name"] == name)
    one = vector["case"]
    made = engine_plan(one)
    assert ([] if made is None else [str(t) for t in made.thresholds]) == vector["thresholds"]
    assert ([] if made is None else [str(n) for n in made.counts]) == vector["counts"]
    for entry in vector["draws"]:
        got = engine_draw(one, int(entry["u"]))
        assert (None if got is None else str(got)) == entry["value"], entry


def test_every_threshold_has_both_its_sides_in_the_file() -> None:
    for vector in _loaded():
        us = {int(entry["u"]) for entry in vector["draws"]}
        for threshold in map(int, vector["thresholds"]):
            assert threshold == 0 or threshold - 1 in us
            assert threshold in us or threshold == ref.TWO53
        assert {0, ref.TWO53 - 1} <= us


if __name__ == "__main__":  # pragma: no cover - regenerates the vector file
    VECTORS.write_text(_render(build_vectors()), encoding="utf-8")
    sys.stdout.write(f"wrote {VECTORS}\n")
