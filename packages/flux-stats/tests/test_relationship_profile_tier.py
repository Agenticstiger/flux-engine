# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Joined-row statistics are read only from a profile of the full tier; a 1-8-0 profile has a cap.

The limits of a coarse or distorted release (the bins a sensitive column may show, its transforms,
the coverage of its sensitive statistics) are checked against a table's own statistics, never against
a relationship's rules and expressions. The reader therefore refuses those beside a tier that is not
``full``. A 1-8-0 profile also holds at most ``MAX_RELATIONSHIPS`` relationships.
"""

from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional

import pytest

from flux_stats import profile as reader
from flux_stats.errors import FluxError
from flux_stats.profile import (
    SCHEMA_URL_1_7_0,
    SCHEMA_URL_1_8_0,
    parse_profile,
)

pytestmark = pytest.mark.unit

SAMPLE = {"min": 1000, "max": 9999}


def _statistic(counts: List[int], levels: bool, **extra: Any) -> Dict[str, Any]:
    group: Dict[str, Any] = {"group": "", "status": "F", "k": sum(counts)}
    group["levelCounts" if levels else "binCounts"] = counts
    return {
        "definition": "levelHistogram/1" if levels else "marginalHistogram/1",
        **({"levels": ["false", "true"]} if levels else {}),
        **extra,
        "sampleSize": SAMPLE,
        "disclosure": "acro-default",
        "groups": [group],
    }


def _relationship(with_statistics: bool = True) -> Dict[str, Any]:
    """A garden's harvests joined to the plots they come from, with a rule and an expression."""
    entry: Dict[str, Any] = {
        "parent": {"table": "plot", "columns": ["plot_id"]},
        "child": {"table": "harvest", "columns": ["plot_id"]},
        "name": "plot",
        "statistics": [],
    }
    if with_statistics:
        entry["rules"] = [
            {"rule": "weight_within_yield", "statistics": [_statistic([60, 1140], True)]}
        ]
        entry["expressions"] = [
            {
                "expression": {"difference": {"column": "weight_kg", "parent": "yield_kg"}},
                "statistics": [_statistic([300, 500, 400], False, bins=["-20", "-5", "0", "10"])],
            }
        ]
    return entry


def _profile(url: str = SCHEMA_URL_1_8_0, with_statistics: bool = True) -> Dict[str, Any]:
    document: Dict[str, Any] = {
        "_producer": "https://example.invalid/profiler",
        "_schemaURL": url,
        "encoding": {"fractionalBits": 16, "rounding": "floor"},
        "disclosureRules": {
            "acro-default": {
                "minimumCell": 10,
                "zerosDisclosive": True,
                "roundingBase": 5,
                "dominance": {"n": 2, "k": "0.90"},
                "pRatio": "0.10",
            }
        },
        "tables": {
            "plot": {
                "columns": {
                    "plot_id": {"domain": "number"},
                    "yield_kg": {"domain": "number"},
                }
            },
            "harvest": {
                "rowCount": 1200,
                "columns": {
                    "plot_id": {"domain": "number"},
                    "weight_kg": {"domain": "number"},
                },
            },
        },
        "relationships": [_relationship(with_statistics)],
    }
    if with_statistics:
        document["withoutNoise"] = ["joinedRows"]
    return document


def _with_block(
    document: Dict[str, Any],
    tier: List[str],
    transforms: Optional[List[Dict[str, str]]] = None,
    column: str = "weight_kg",
) -> Dict[str, Any]:
    """*document* with a confidentiality block that holds *column* of the harvests sensitive."""
    block: Dict[str, Any] = {
        "classification": "confidential",
        "tier": tier,
        "tables": {"harvest": {"columns": {column: "confidential"}}},
    }
    if "coarse" in tier:
        block["coarsening"] = {"maxBins": 2, "maxLevels": 3, "shareStep": "0.05"}
    if transforms:
        block["transforms"] = transforms
    document["confidentiality"] = block
    return document


def _refused(document: Dict[str, Any]) -> FluxError:
    with pytest.raises(FluxError) as caught:
        parse_profile(document)
    assert caught.value.code.code == "FLX-5036"
    return caught.value


SCALE = [{"table": "harvest", "column": "weight_kg", "kind": "scale", "family": "weights"}]


def test_a_coarse_profile_with_a_joined_row_histogram_of_a_sensitive_column_is_refused() -> None:
    # The column's own 3-bin histogram would be refused at 2 bins; the joined-row one is
    # not checked by the block, so the reader refuses the statistics beside the tier.
    document = _with_block(_profile(), ["coarse"])
    document["relationships"][0].pop("rules")
    error = _refused(document)
    assert "profile.relationships[0].expressions" in str(error)
    assert "'full' tier" in error.detail
    _with_block(document, ["full"])
    assert parse_profile(document).relationships[0].expressions


def test_a_scaled_column_minus_an_unmoved_parent_column_is_refused_under_the_distorted_tier() -> (
    None
):
    document = _with_block(_profile(), ["distorted"], SCALE)
    document["relationships"][0].pop("rules")
    assert "profile.relationships[0].expressions" in str(_refused(document))


def test_a_rule_beside_a_coarse_and_distorted_tier_is_refused_at_its_rules() -> None:
    document = _with_block(_profile(), ["coarse", "distorted"], SCALE)
    assert "profile.relationships[0].rules" in str(_refused(document))


def test_a_rule_beside_a_distorted_tier_is_refused() -> None:
    document = _with_block(_profile(), ["distorted"], SCALE)
    document["relationships"][0].pop("expressions")
    assert "profile.relationships[0].rules" in str(_refused(document))


def test_the_full_tier_reads_joined_row_statistics() -> None:
    profile = parse_profile(_with_block(_profile(), ["full"]))
    assert profile.relationships[0].rules and profile.relationships[0].expressions


def test_a_document_without_a_block_reads_joined_row_statistics() -> None:
    assert "confidentiality" not in _profile()
    assert parse_profile(_profile()).relationships[0].rules


def test_a_coarse_profile_without_joined_row_statistics_reads() -> None:
    document = _with_block(_profile(with_statistics=False), ["coarse"])
    assert parse_profile(document).relationships


def _with_relationships(url: str, count: int) -> Dict[str, Any]:
    document = _profile(url, with_statistics=False)
    entry = _relationship(False)
    if url != SCHEMA_URL_1_8_0:
        del entry["name"]
    document["relationships"] = [copy.deepcopy(entry) for _ in range(count)]
    return document


def test_a_1_8_0_profile_holds_at_most_1024_relationships() -> None:
    assert reader.MAX_RELATIONSHIPS == 1024
    assert len(parse_profile(_with_relationships(SCHEMA_URL_1_8_0, 1024)).relationships) == 1024
    error = _refused(_with_relationships(SCHEMA_URL_1_8_0, 1025))
    assert "profile.relationships" in str(error)
    assert "holds at most 1024 entries" in error.detail


def test_a_1_7_0_profile_is_not_held_to_the_cap() -> None:
    assert len(parse_profile(_with_relationships(SCHEMA_URL_1_7_0, 1025)).relationships) == 1025
