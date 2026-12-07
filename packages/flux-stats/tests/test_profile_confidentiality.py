# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Format 1-7-0's ``confidentiality`` block (PROFILE-SPEC.md section 5c), read by ``parse_profile``.

The example must read and give the block's helpers. A broken copy is refused with ``FLX-5036`` naming
where, and the refusal never quotes a value of the document. A document without the block reads as it
did. The broken copies built from the specification tests' mutators are tried in the engine's own
tests (``tests/stats/test_profile_confidentiality_mutators.py``).
"""

from __future__ import annotations

import copy
import json
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List

import pytest

from flux_stats.errors import FluxError
from flux_stats.profile import (
    SCHEMA_URL_1_6_0,
    SCHEMA_URL_1_7_0,
    Coarsening,
    Confidentiality,
    SensitiveStatistic,
    TableConfidentiality,
    Transform,
    parse_profile,
)

pytestmark = pytest.mark.unit


def _repository_root() -> Path:
    """The flux-engine checkout these tests sit in, found by its specification folder.

    Walked up to rather than counted, because mutmut runs these tests from a
    copy of the package under ``packages/flux-stats/mutants``.
    """
    for parent in Path(__file__).resolve().parents:
        if (parent / "docs" / "spec" / "PROFILE-SPEC.md").is_file():
            return parent
    raise RuntimeError("these tests read docs/spec from the flux-engine checkout around them")


SPEC = _repository_root() / "docs" / "spec"
EXAMPLE: Dict[str, Any] = json.loads(
    (SPEC / "profile-1-7-confidentiality-example.json").read_text("utf-8")
)


def _fresh() -> Dict[str, Any]:
    return copy.deepcopy(EXAMPLE)


def _refused(document: Dict[str, Any]) -> str:
    with pytest.raises(FluxError) as caught:
        parse_profile(document)
    assert caught.value.code.code == "FLX-5036"
    return str(caught.value)


def _block(document: Dict[str, Any]) -> Dict[str, Any]:
    block: Dict[str, Any] = document["confidentiality"]
    return block


def test_the_format_names_its_own_url() -> None:
    assert SCHEMA_URL_1_7_0.endswith("/profile/1-7-0/FluxProfile.json")
    assert EXAMPLE["_schemaURL"] == SCHEMA_URL_1_7_0


def test_the_example_reads_and_holds_its_block() -> None:
    block = parse_profile(_fresh()).confidentiality
    assert isinstance(block, Confidentiality)
    assert block.classification == "confidential"
    assert block.tier == ("coarse", "distorted")
    assert block.tables["account"] == TableConfidentiality(classification="internal", columns={})
    assert block.tables["dues"].columns["amount"] == "confidential"
    assert block.transforms[0] == Transform(
        table="dues", column="amount", kind="scale", family="dues-amounts"
    )
    assert block.coarsening == Coarsening(max_bins=4, max_levels=3, share_step=Decimal("0.05"))
    assert len(block.sensitive_statistics) == 10
    assert isinstance(block.sensitive_statistics[0], SensitiveStatistic)


def test_the_helpers_follow_the_spec() -> None:
    block = parse_profile(_fresh()).confidentiality
    assert block is not None
    assert block.table_classification("account") == "internal"
    assert block.table_classification("dues") == "confidential"
    assert block.sensitivity("dues", "amount") == "confidential"
    assert block.sensitivity("dues", "ghost") is None
    assert block.is_sensitive("dues", "amount")
    assert block.is_sensitive("dues", "paid_on")  # internal, in a table that inherits confidential
    assert not block.is_sensitive("account", "plan")
    assert block.transform_of("dues", "club") == Transform("dues", "club", "permute", "clubs")
    assert block.transform_of("account", "plan") is None
    assert block.perturbed_at() == frozenset({"/tables/dues/columns/club/statistics/0"})


@pytest.mark.parametrize("level", ["pii", "phi", "pseudonymized", "none", "treated"])
def test_a_column_of_these_sensitivities_is_not_sensitive_in_a_public_table(level: str) -> None:
    document = _fresh()
    block = _block(document)
    block["classification"] = "internal"
    block["tables"]["dues"] = {"classification": "internal", "columns": {"amount": level}}
    block["tier"] = ["full"]
    for key in ("transforms", "coarsening", "sensitiveStatistics"):
        del block[key]
    parsed = parse_profile(document).confidentiality
    assert parsed is not None and not parsed.is_sensitive("dues", "amount")


def test_a_document_without_the_block_has_none() -> None:
    document = _fresh()
    del document["confidentiality"]
    assert parse_profile(document).confidentiality is None


def test_an_earlier_document_reads_as_before() -> None:
    document = json.loads((SPEC / "profile-1-6-history-example.json").read_text("utf-8"))
    assert document["_schemaURL"] == SCHEMA_URL_1_6_0
    assert parse_profile(document).confidentiality is None


def test_1_7_0_reads_what_1_6_0_reads() -> None:
    document = json.loads((SPEC / "profile-1-6-history-example.json").read_text("utf-8"))
    document["_schemaURL"] = SCHEMA_URL_1_7_0
    assert parse_profile(document).tables


def test_the_full_tier_alone_reads() -> None:
    document = _fresh()
    block = _block(document)
    block["tier"] = ["full"]
    for key in ("transforms", "coarsening"):
        del block[key]
    block["sensitiveStatistics"] = [
        entry for entry in block["sensitiveStatistics"] if "perturbed" not in entry
    ]
    for entry in block["sensitiveStatistics"]:
        entry.pop("distortion", None)
    # the club statistic needs its entry back, as an unmarked one
    block["sensitiveStatistics"].append(
        {
            "at": "/tables/dues/columns/club/statistics/0",
            "columns": [{"table": "dues", "column": "club"}],
        }
    )
    block["sensitiveStatistics"].sort(key=lambda entry: entry["at"])
    assert parse_profile(document).confidentiality is not None


def test_a_block_in_a_document_of_an_earlier_format_is_refused() -> None:
    document = _fresh()
    document["_schemaURL"] = SCHEMA_URL_1_6_0
    message = _refused(document)
    assert "confidentiality" in message and "1-7-0" in message


@pytest.mark.parametrize("key", ["classification", "tier"])
def test_a_missing_required_key_is_refused(key: str) -> None:
    document = _fresh()
    del _block(document)[key]
    assert "profile.confidentiality" in _refused(document)


def test_an_unknown_key_is_refused_without_quoting_it() -> None:
    document = _fresh()
    _block(document)["marker-zq9"] = 1
    message = _refused(document)
    assert "profile.confidentiality" in message and "marker-zq9" not in message


def test_a_float_share_step_is_refused() -> None:
    document = _fresh()
    _block(document)["coarsening"]["shareStep"] = 0.05
    assert "shareStep" in _refused(document)


@pytest.mark.parametrize("flag", [False, "true", 1])
def test_a_perturbed_that_is_not_true_is_refused(flag: Any) -> None:
    document = _fresh()
    _block(document)["sensitiveStatistics"][7]["perturbed"] = flag
    assert "perturbed" in _refused(document)


def test_a_refusal_never_quotes_a_value_of_the_document() -> None:
    document = _fresh()
    _block(document)["tables"]["ghost-hq7"] = {}
    _block(document)["transforms"][0]["family"] = "bad family zx8"
    message = _refused(document)
    assert "ghost-hq7" not in message and "zx8" not in message


# These cases keep the coarse rules that need a well-formed statistic honest, over the specification's
# own profile example.

PLAIN: Dict[str, Any] = json.loads((SPEC / "profile-example.json").read_text("utf-8"))


def _pointers(document: Dict[str, Any], table: str, column: str) -> List[str]:
    body = document["tables"][table]["columns"][column]
    own = f"/tables/{table}/columns/{column}"
    found = [f"{own}/metrics/{key}" for key in body.get("metrics", {})]
    return found + [f"{own}/statistics/{index}" for index in range(len(body.get("statistics", [])))]


def _with_block(restricted: List[str], tier: List[str]) -> Dict[str, Any]:
    """The plain example in format 1-7-0, each named table restricted and each statistic listed."""
    document = copy.deepcopy(PLAIN)
    document["_schemaURL"] = SCHEMA_URL_1_7_0
    entries = []
    for table in restricted:
        for column in document["tables"][table]["columns"]:
            for at in _pointers(document, table, column):
                entries.append(
                    {"at": at, "columns": [{"table": table, "column": column}]},
                )
    entries.sort(key=lambda entry: str(entry["at"]))
    block: Dict[str, Any] = {
        "classification": "restricted",
        "tier": tier,
        "tables": {
            "subscriber": {"classification": "internal"},
            "payment": {"classification": "internal"},
        },
        "sensitiveStatistics": entries,
    }
    for table in restricted:
        block["tables"][table] = {"classification": "restricted"}
    if "coarse" in tier:
        block["coarsening"] = {"maxBins": 10, "maxLevels": 10, "shareStep": "0.1"}
    document["confidentiality"] = block
    return document


def test_a_full_tier_block_over_the_plain_example_reads() -> None:
    parsed = parse_profile(_with_block(["subscriber"], ["full"])).confidentiality
    assert parsed is not None and parsed.is_sensitive("subscriber", "market")


def test_a_coarse_profile_with_an_unbinned_statistic_of_a_sensitive_column_is_refused() -> None:
    message = _refused(_with_block(["subscriber"], ["coarse"]))
    assert "unbinned" in message and "profile.tables.subscriber" in message


def test_a_coarse_profile_with_a_pair_of_sensitive_columns_is_refused() -> None:
    message = _refused(_with_block(["payment"], ["coarse"]))
    assert "two sensitive columns" in message and "columnPairs" in message


def test_a_pair_of_sensitive_columns_is_allowed_outside_the_coarse_tier() -> None:
    assert parse_profile(_with_block(["payment"], ["full"])).confidentiality is not None


def test_a_pointer_index_longer_than_python_converts_is_a_refusal() -> None:
    document = _fresh()
    statistics = _block(document)["sensitiveStatistics"]
    index = next(
        i for i, item in enumerate(statistics) if item["at"].endswith("/amount/statistics/1")
    )
    statistics[index]["at"] += "0" * 5000
    message = _refused(document)
    assert "0" * 40 not in message


# The coarse limits and the entry rules below, each tried on a copy of the example with one change.


def _dues(document: Dict[str, Any], column: str) -> Dict[str, Any]:
    body: Dict[str, Any] = document["tables"]["dues"]["columns"][column]
    return body


def _entry(at: str, *columns: str) -> Dict[str, Any]:
    return {"at": at, "columns": [{"table": "dues", "column": name} for name in columns]}


def _with_entry(document: Dict[str, Any], entry: Dict[str, Any]) -> Dict[str, Any]:
    entries = _block(document)["sensitiveStatistics"]
    entries.append(entry)
    entries.sort(key=lambda item: str(item["at"]))
    return document


def test_a_binned_statistic_of_a_sensitive_column_with_too_many_bins_is_refused() -> None:
    document = _fresh()
    histogram = _dues(document, "amount")["statistics"][1]
    histogram["bins"] = ["20", "40", "60", "80", "100", "120"]
    histogram["groups"][0]["binCounts"] = [40, 40, 40, 40, 40]
    assert "more bins than the coarsening allows" in _refused(document)


def test_a_level_histogram_with_more_levels_than_the_coarsening_allows_is_refused() -> None:
    document = _fresh()
    histogram = _dues(document, "club")["statistics"][0]
    histogram["levels"] = ["a", "b", "c", "d", "e"]
    histogram["groups"][0]["levelCounts"] = [40, 40, 40, 40, 40]
    assert "more levels than the coarsening allows" in _refused(document)


def test_a_statistic_grouped_by_too_many_bins_of_a_sensitive_column_is_refused() -> None:
    document = _fresh()
    edges = ["10", "20", "30", "40", "50", "60"]
    _dues(document, "paid_on")["statistics"] = [
        {
            "definition": "marginalHistogram/1",
            "sampleSize": {"min": 100, "max": 999},
            "disclosure": "base",
            "bins": ["1751328000000", "1755000000000", "1759276799000"],
            "groupByBins": {"column": "amount", "bins": edges},
            "groups": [
                {"group": edge, "k": 40, "status": "F", "binCounts": [20, 20]}
                for edge in edges[:-1]
            ],
        }
    ]
    message = _refused(document)
    assert "groupByBins" in message and "more bins than the coarsening allows" in message


def test_a_pointer_that_reaches_no_statistic_or_metric_is_refused() -> None:
    document = _with_entry(_fresh(), _entry("/tables/dues/columns/amount/metrics", "amount"))
    assert "reaches no statistic or metric" in _refused(document)


def _distorted_only() -> Dict[str, Any]:
    """The example under the distorted tier alone, where an entry may name several columns."""
    document = _fresh()
    _block(document)["tier"] = ["distorted"]
    del _block(document)["coarsening"]
    return document


def test_the_columns_of_an_entry_are_sorted_and_listed_once() -> None:
    unsorted = _distorted_only()
    for entry in _block(unsorted)["sensitiveStatistics"]:
        if entry["at"].endswith("/amount/metrics/max"):
            entry["columns"] = [
                {"table": "dues", "column": "club"},
                {"table": "dues", "column": "amount"},
            ]
    assert "is sorted by table and then column" in _refused(unsorted)
    repeated = _distorted_only()
    for entry in _block(repeated)["sensitiveStatistics"]:
        if entry["at"].endswith("/amount/metrics/max"):
            entry["columns"] = [
                {"table": "dues", "column": "amount"},
                {"table": "dues", "column": "amount"},
            ]
    assert "lists a column once" in _refused(repeated)


def _scale_entry(document: Dict[str, Any]) -> Dict[str, Any]:
    entry: Dict[str, Any] = next(
        item for item in _block(document)["transforms"] if item["kind"] == "scale"
    )
    return entry


def test_a_scale_entry_may_say_its_factor_is_shared() -> None:
    document = _fresh()
    _scale_entry(document)["sharedFactor"] = True
    block = parse_profile(document).confidentiality
    assert block is not None
    assert block.transform_of("dues", "amount") == Transform(
        "dues", "amount", "scale", "dues-amounts", shared_factor=True
    )
    assert block.shares_factor("dues-amounts") is True
    assert block.shares_factor("clubs") is False
    unstated = parse_profile(_fresh()).confidentiality
    assert unstated is not None and unstated.shares_factor("dues-amounts") is False


def test_a_shared_factor_that_is_false_is_read_as_not_stated() -> None:
    document = _fresh()
    _scale_entry(document)["sharedFactor"] = False
    block = parse_profile(document).confidentiality
    assert block is not None and block.shares_factor("dues-amounts") is False


@pytest.mark.parametrize("flag", ["true", 1, None, "yes", [True]])
def test_a_shared_factor_that_is_not_a_boolean_is_refused_without_quoting_it(flag: Any) -> None:
    document = _fresh()
    _scale_entry(document)["sharedFactor"] = flag
    message = _refused(document)
    assert "sharedFactor" in message and "yes" not in message


@pytest.mark.parametrize("kind", ["shift", "permute"])
@pytest.mark.parametrize("flag", [True, False])
def test_a_shared_factor_on_an_entry_that_is_not_a_scale_is_refused(kind: str, flag: bool) -> None:
    document = _fresh()
    entry = next(item for item in _block(document)["transforms"] if item["kind"] == kind)
    entry["sharedFactor"] = flag
    assert "sharedFactor" in _refused(document)
