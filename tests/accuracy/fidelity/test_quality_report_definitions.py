# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The report properties of ``s_metrics`` hold the values their definitions give, by hand.

Every world here is a handful of rows, small enough that the expected score is
worked out on paper and written next to the case. The definitions are
SDMetrics 0.33.1's (MIT): Column Shapes, Column Pair Trends, Cardinality and
Intertable Trends for quality, and Data Validity, Data Structure and
Relationship Validity for diagnostics.
"""

from __future__ import annotations

import pytest

from tests.accuracy.fidelity.s_metrics import (
    CATEGORICAL,
    ID,
    NUMERICAL,
    Relationship,
    TableMeta,
    WorldMeta,
    _bin_numbers,
    cardinality,
    column_pair_trends,
    column_shapes,
    contingency_similarity_records,
    correlation_similarity_records,
    diagnostic_report,
    intertable_trends,
    ks_complement_records,
    quality_report,
    tv_complement_records,
)

APPROX = pytest.approx


def _pair_meta() -> WorldMeta:
    """A parent ``kind`` table and a child ``color`` table, one foreign key between them."""
    return WorldMeta(
        tables=(
            TableMeta("parent", "pid", {"pid": ID, "kind": CATEGORICAL}),
            TableMeta(
                "child", "cid", {"cid": ID, "pid": ID, "color": CATEGORICAL, "size": NUMERICAL}
            ),
        ),
        relationships=(Relationship("parent", "pid", "child", "pid"),),
    )


def test_ks_complement_is_one_minus_the_largest_cdf_gap() -> None:
    assert ks_complement_records([1, 2, 3, 4], [1, 2, 3, 4]) == 1.0
    # F_real at 1..6 is .25 .5 .75 1 1 1 and F_synthetic is 0 0 .25 .5 .75 1: the gap peaks at .5.
    assert ks_complement_records([1, 2, 3, 4], [3, 4, 5, 6]) == APPROX(0.5)
    assert ks_complement_records([1, 2, 3, 4], [10, 11]) == APPROX(0.0)


def test_tv_complement_is_one_minus_half_the_frequency_gap() -> None:
    # a: .5 against .75 and b: .5 against .25, so TVD = (.25 + .25) / 2 = .25.
    assert tv_complement_records(["a", "a", "b", "b"], ["a", "a", "a", "b"]) == APPROX(0.75)
    # A category only the synthetic side holds takes its whole mass: TVD = .5 and 1 - TVD = .5.
    assert tv_complement_records(["a", "a"], ["a", "b"]) == APPROX(0.5)


def test_correlation_similarity_is_one_minus_half_the_gap_between_two_r() -> None:
    real = ([1, 2, 3, 4], [1, 2, 3, 4])
    assert correlation_similarity_records(*real, [1, 2, 3, 4], [1, 2, 3, 4]) == APPROX(1.0)
    # r = 1 against r = -1: |1 - (-1)| / 2 = 1, so the similarity is 0.
    assert correlation_similarity_records(*real, [1, 2, 3, 4], [4, 3, 2, 1]) == APPROX(0.0)
    # A constant column has no correlation, so the pair has no score.
    assert correlation_similarity_records(*real, [1, 2, 3, 4], [5, 5, 5, 5]) is None


def test_contingency_similarity_is_one_minus_half_the_joint_frequency_gap() -> None:
    real_x, real_y = ["a", "a", "b", "b"], ["x", "y", "x", "y"]
    # Real holds each of the four cells at .25; the synthetic rows hold (a, x) and (b, y) at .5.
    # Gap: .25 + .25 + .25 + .25 = 1, half is .5, so the similarity is .5.
    assert contingency_similarity_records(
        real_x, real_y, ["a", "a", "b", "b"], ["x", "x", "y", "y"]
    ) == APPROX(0.5)
    assert contingency_similarity_records(real_x, real_y, real_x, real_y) == APPROX(1.0)


def test_column_shapes_takes_ks_of_numbers_and_tv_of_categories_and_skips_ids() -> None:
    meta = _pair_meta()
    real = {
        "parent": {"pid": [1, 2], "kind": ["x", "y"]},
        "child": {
            "cid": [1, 2, 3, 4],
            "pid": [1, 1, 2, 2],
            "color": ["r", "r", "g", "g"],
            "size": [1, 2, 3, 4],
        },
    }
    synthetic = {
        "parent": {"pid": [1, 2], "kind": ["x", "x"]},
        "child": {
            "cid": [1, 2, 3, 4],
            "pid": [1, 1, 2, 2],
            "color": ["r", "r", "r", "g"],
            "size": [3, 4, 5, 6],
        },
    }
    shapes = column_shapes(real, synthetic, meta)
    # kind: TV of (x .5, y .5) against (x 1): .5 -> .5. color: (r .5, g .5) against (r .75, g .25): .75.
    # size: KS gap .5 -> .5. No id column is scored.
    assert shapes.parts == {
        ("parent", "kind"): APPROX(0.5),
        ("child", "color"): APPROX(0.75),
        ("child", "size"): APPROX(0.5),
    }
    assert shapes.score == APPROX((0.5 + 0.75 + 0.5) / 3)


def test_column_pair_trends_scores_each_pair_of_a_table_by_its_types() -> None:
    meta = WorldMeta(
        tables=(
            TableMeta("t", "tid", {"tid": ID, "a": NUMERICAL, "b": NUMERICAL, "c": CATEGORICAL}),
        ),
        relationships=(),
    )
    real = {
        "t": {"tid": [1, 2, 3, 4], "a": [1, 2, 3, 4], "b": [1, 2, 3, 4], "c": ["u", "u", "v", "v"]}
    }
    synthetic = {
        "t": {"tid": [1, 2, 3, 4], "a": [1, 2, 3, 4], "b": [4, 3, 2, 1], "c": ["u", "u", "v", "v"]}
    }
    pairs = column_pair_trends(real, synthetic, meta)
    # (a, b): r = 1 against r = -1 scores 0.
    assert pairs.parts[("t", "a", "b")] == APPROX(0.0)
    # (a, c): a is cut into ten equal-width bins of the real range, and the same rows fall in the
    # same bins on both sides, so the contingency table is unchanged and scores 1.
    assert pairs.parts[("t", "a", "c")] == APPROX(1.0)
    # (b, c): real b = 1 2 3 4 against c = u u v v; synthetic b = 4 3 2 1 puts the large values
    # with u. Real cells (bin 0,u) (bin 3,u)... each row is its own bin here, so the four real
    # cells (b=1,u) (b=2,u) (b=3,v) (b=4,v) sit at .25 and the synthetic four (4,u) (3,u) (2,v)
    # (1,v) share none of them: the gap is 2, half is 1, the similarity 0.
    assert pairs.parts[("t", "b", "c")] == APPROX(0.0)
    assert pairs.score == APPROX((0.0 + 1.0 + 0.0) / 3)


def test_a_pair_with_a_constant_column_is_left_out_not_scored_as_zero() -> None:
    meta = WorldMeta(
        tables=(TableMeta("t", None, {"a": NUMERICAL, "b": NUMERICAL}),),
        relationships=(),
    )
    real = {"t": {"a": [1, 2, 3], "b": [1, 2, 3]}}
    synthetic = {"t": {"a": [1, 2, 3], "b": [7, 7, 7]}}
    pairs = column_pair_trends(real, synthetic, meta)
    assert pairs.parts == {}
    assert pairs.skipped == (("t", "a", "b"),)
    assert pairs.score is None


def test_cardinality_compares_the_children_per_parent_with_ks() -> None:
    meta = _pair_meta()
    real = {
        "parent": {"pid": [1, 2, 3], "kind": ["x", "y", "x"]},
        "child": {"cid": [1, 2, 3, 4], "pid": [1, 1, 2, 3], "color": ["r"] * 4, "size": [1] * 4},
    }
    synthetic = {
        "parent": {"pid": [1, 2, 3], "kind": ["x", "y", "x"]},
        "child": {"cid": [1, 2, 3, 4], "pid": [1, 1, 1, 1], "color": ["r"] * 4, "size": [1] * 4},
    }
    # Real children per parent are 2 1 1; synthetic are 4 0 0. F_real at 0 1 2 4 is 0 2/3 1 1 and
    # F_synthetic is 2/3 2/3 2/3 1: the largest gap is 2/3 at 0, so the score is 1/3.
    result = cardinality(real, synthetic, meta)
    assert result.parts == {("parent", "child"): APPROX(1 / 3)}
    assert result.score == APPROX(1 / 3)
    assert cardinality(real, real, meta).score == APPROX(1.0)


def test_intertable_trends_scores_a_parent_column_against_a_child_column_on_the_join() -> None:
    meta = WorldMeta(
        tables=(
            TableMeta("parent", "pid", {"pid": ID, "kind": CATEGORICAL}),
            TableMeta("child", "cid", {"cid": ID, "pid": ID, "color": CATEGORICAL}),
        ),
        relationships=(Relationship("parent", "pid", "child", "pid"),),
    )
    real = {
        "parent": {"pid": [1, 2], "kind": ["x", "y"]},
        "child": {"cid": [1, 2, 3, 4], "pid": [1, 1, 2, 2], "color": ["r", "r", "g", "g"]},
    }
    synthetic = {
        "parent": {"pid": [1, 2], "kind": ["x", "y"]},
        "child": {"cid": [1, 2, 3, 4], "pid": [1, 1, 2, 2], "color": ["r", "g", "r", "g"]},
    }
    # Joined real rows are (x, r) (x, r) (y, g) (y, g): two cells at .5. Joined synthetic rows
    # are the four cells at .25. Gap: .25 + .25 + .25 + .25 = 1, half is .5, so .5.
    result = intertable_trends(real, synthetic, meta)
    assert result.parts == {("parent", "child", "kind", "color"): APPROX(0.5)}
    assert intertable_trends(real, real, meta).score == APPROX(1.0)


def test_diagnostics_each_score_the_share_of_rows_that_hold_the_rule() -> None:
    meta = _pair_meta()
    real = {
        "parent": {"pid": [1, 2], "kind": ["x", "y"]},
        "child": {"cid": [1, 2], "pid": [1, 2], "color": ["r", "g"], "size": [1, 4]},
    }
    clean = diagnostic_report(real, real, meta)
    assert (clean.data_validity, clean.data_structure, clean.relationship_validity) == (
        1.0,
        1.0,
        1.0,
    )

    broken = {
        "parent": {"pid": [1, 1], "kind": ["x", "z"]},
        "child": {"cid": [1, 2], "pid": [1, 9], "color": ["r", "g"], "size": [0, 4]},
    }
    scores = diagnostic_report(real, broken, meta)
    # Validity scores: parent key 1 distinct of 2 rows = .5; kind in real set 1 of 2 = .5; child key
    # 1; color 1; size within [1, 4] is 1 of 2 = .5. Their mean is (.5 + .5 + 1 + 1 + .5) / 5.
    assert scores.data_validity == APPROX(3.5 / 5)
    # One of two child keys reaches a parent.
    assert scores.relationship_validity == APPROX(0.5)
    assert scores.data_structure == 1.0


def test_data_structure_is_the_share_of_column_names_both_sides_hold() -> None:
    meta = WorldMeta(
        tables=(TableMeta("t", None, {"a": NUMERICAL, "b": NUMERICAL}),), relationships=()
    )
    real = {"t": {"a": [1], "b": [2]}}
    # Real holds a and b, the synthetic table holds a and c: 1 shared of 3 named.
    assert diagnostic_report(real, {"t": {"a": [1], "c": [2]}}, meta).data_structure == APPROX(
        1 / 3
    )
    assert diagnostic_report(real, {}, meta).data_structure == APPROX(0.0)


def test_quality_report_collects_the_four_properties() -> None:
    meta = _pair_meta()
    world = {
        "parent": {"pid": [1, 2, 3, 4], "kind": ["x", "x", "y", "y"]},
        "child": {
            "cid": list(range(1, 9)),
            "pid": [1, 1, 2, 2, 3, 3, 4, 4],
            "color": ["r", "g", "r", "g", "r", "g", "r", "g"],
            "size": [1, 2, 3, 4, 5, 6, 7, 8],
        },
    }
    report = quality_report(world, world, meta)
    assert report.properties() == {
        "Column Shapes": APPROX(1.0),
        "Column Pair Trends": APPROX(1.0),
        "Cardinality": APPROX(1.0),
        "Intertable Trends": APPROX(1.0),
    }
    assert report.diagnostic.properties() == {
        "Data Validity": 1.0,
        "Data Structure": 1.0,
        "Relationship Validity": 1.0,
    }


def test_a_missing_value_is_refused_rather_than_scored() -> None:
    with pytest.raises(ValueError, match="missing"):
        ks_complement_records([1, None, 3], [1, 2, 3])


def test_number_bins_follow_the_real_range_and_the_end_bins_take_what_falls_outside() -> None:
    # Real 0..10 cut at 1, 2, ..., 9: 0 is bin 0, 5 is bin 5, 10 is bin 9.
    real_bins, synthetic_bins = _bin_numbers([0, 5, 10], [-5, 5, 20, 9.5, 0.5])
    assert real_bins == [0, 5, 9]
    # -5 sits below the real minimum (bin 0), 20 above the real maximum (bin 9). Binning over
    # the combined range -5..20 would instead put 5 in bin 4 and 20 in bin 9 with 0.5 in bin 2.
    assert synthetic_bins == [0, 5, 9, 9, 0]
