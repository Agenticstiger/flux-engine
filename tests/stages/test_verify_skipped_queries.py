# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``verify`` skips a consumer question that may name a figure a release moved (PROFILE-SPEC 5c).

The profile holds a ``confidentiality`` block: the dues amounts were scaled, the clubs permuted and
the dates shifted, and two statistics are marked perturbed. The rule is fail-closed: a question that
reads a transformed column is not run against that profile, and ``verify`` names it as skipped,
unless it is one of the provably relative forms (a count or share of rows, a ratio inside one scale
family that says its factor is shared, an order comparison inside one shift family). A question whose target is an exact count that a
perturbed statistic publishes is skipped too, unless it carries a tolerance. The report names the
column or the pointer and no value.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

import pytest
import yaml
from jsonschema import Draft202012Validator

from tests.pyarrow_gate import pyarrow_or_skip

pytest.importorskip("sqlglot")
pytest.importorskip("duckdb")
pyarrow_or_skip()

from flux_engine.cli._init import run_init  # noqa: E402
from flux_engine.concordance.scorecard import SCHEMA_URL_1_8_0  # noqa: E402
from flux_engine.stages.run import run  # noqa: E402
from flux_engine.stages.verify import verify  # noqa: E402
from tests.sinks._confidential import CONTRACT, PROFILE, profile_document  # noqa: E402

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[2]
NAMESPACE = "com.agentics.flux/1"
EXACT = "/queries/1/statistics/0"
TOLERANT = "/queries/2/statistics/0"


def _rate(count: int, rows: int) -> Dict[str, Any]:
    return {
        "definition": "levelHistogram/1",
        "levels": ["false", "true"],
        "sampleSize": {"min": 100, "max": 999},
        "disclosure": "base",
        "groups": [{"group": "", "k": rows, "status": "F", "levelCounts": [rows - count, count]}],
    }


def _profile() -> Dict[str, Any]:
    """The example profile with three queries' rates, two of them marked perturbed."""
    document = profile_document(block=True)
    document["queries"] = [
        {"name": "above-average", "statistics": [_rate(80, 200)]},
        {"name": "accounts-exact", "statistics": [_rate(150, 200)]},
        {"name": "accounts-tolerant", "statistics": [_rate(150, 200)]},
    ]
    marked = [
        {
            "at": at,
            "columns": [{"table": "dues", "column": "club"}],
            "perturbed": True,
        }
        for at in (EXACT, TOLERANT)
    ]
    block = document["confidentiality"]
    block["sensitiveStatistics"] = marked + block["sensitiveStatistics"]
    for item in block["transforms"]:
        if item["kind"] == "scale":
            item["sharedFactor"] = True
    return document


QUERIES = [
    {"id": "club-level", "sql": "SELECT * FROM dues WHERE club = 'uptown'", "unit": "dues"},
    {"id": "big-amount", "sql": "SELECT * FROM dues WHERE amount > 100", "unit": "dues"},
    {
        "id": "late-date",
        "sql": "SELECT * FROM dues WHERE paid_on >= DATE '2025-03-01'",
        "unit": "dues",
    },
    {"id": "club-ne", "sql": "SELECT * FROM dues WHERE club <> 'uptown'", "unit": "dues"},
    {"id": "club-not-in", "sql": "SELECT * FROM dues WHERE club NOT IN ('uptown')", "unit": "dues"},
    {"id": "paid-year", "sql": "SELECT * FROM dues WHERE year(paid_on) = 2025", "unit": "dues"},
    {"id": "amount-twice", "sql": "SELECT * FROM dues WHERE amount * 2 > 100", "unit": "dues"},
    {
        "id": "case-form",
        "sql": "SELECT * FROM dues WHERE CASE WHEN amount > 1 THEN TRUE ELSE FALSE END",
        "unit": "dues",
    },
    {
        "id": "above-average",
        "sql": "SELECT * FROM dues WHERE amount > (SELECT AVG(amount) FROM dues)",
        "unit": "dues",
        "tolerance": "0.5",
    },
    {"id": "all-rows", "sql": "SELECT * FROM dues", "unit": "dues"},
    {"id": "no-amount", "sql": "SELECT * FROM dues WHERE amount IS NULL", "unit": "dues"},
    {"id": "same-family", "sql": "SELECT SUM(amount) / AVG(amount) FROM dues"},
    {"id": "own-key", "sql": "SELECT * FROM dues WHERE dues_id > 3", "unit": "dues"},
    {"id": "plain", "sql": "SELECT * FROM account WHERE plan = 'basic'", "unit": "account"},
    {
        "id": "held-club",
        "sql": "SELECT * FROM dues WHERE club <> 'uptown'",
        "unit": "dues",
        "heldOut": True,
    },
    {"id": "held-all", "sql": "SELECT * FROM dues", "unit": "dues", "heldOut": True},
    {"id": "accounts-exact", "sql": "SELECT * FROM account", "unit": "account"},
    {
        "id": "accounts-tolerant",
        "sql": "SELECT * FROM account",
        "unit": "account",
        "tolerance": "0.5",
    },
]


def _held_out_profile() -> Dict[str, Any]:
    """The example profile, with its block, naming only the held-out questions."""
    document = profile_document(block=True)
    document["queries"] = [
        {"name": "held-club", "statistics": [_rate(80, 200)]},
        {"name": "held-all", "statistics": [_rate(80, 200)]},
    ]
    return document


@pytest.fixture(scope="module")
def verified(tmp_path_factory: pytest.TempPathFactory) -> Any:
    root = tmp_path_factory.mktemp("skips")
    (root / "gym.fluid.yml").write_text(CONTRACT.read_text(encoding="utf-8"), encoding="utf-8")
    (root / PROFILE).write_text(json.dumps(_profile()), encoding="utf-8")
    (root / "held-out.json").write_text(json.dumps(_held_out_profile()), encoding="utf-8")
    run_init(
        str(root / "bundle"), contract=str(root / "gym.fluid.yml"), profile=str(root / PROFILE)
    )
    path = root / "bundle" / "simulation.flux.yml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    document["extensions"][NAMESPACE]["consumers"] = {
        "tables": {"dues": "dues", "account": "account"},
        "queries": QUERIES,
    }
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    done = run(root / "bundle", state_dir=root / "state", profile=root / PROFILE)
    assert done.success, done.stderr
    result = verify(
        root / "bundle",
        run_id=str(done.artifacts["plan"]["run_id"]),
        state_dir=root / "state",
        profile=root / PROFILE,
        held_out=root / "held-out.json",
    )
    assert result.success, result.stderr
    return result


def _rows(result: Any) -> Dict[str, Dict[str, Any]]:
    return {row["name"]: row for row in result.artifacts["queries"]["queries"]}


COLUMN_NOTE = "names an absolute value of a transformed column "
SKIPPED_BY_COLUMN = {
    "club-level": "dues.club",
    "club-ne": "dues.club",
    "club-not-in": "dues.club",
    "big-amount": "dues.amount",
    "amount-twice": "dues.amount",
    "case-form": "dues.amount",
    "late-date": "dues.paid_on",
    "paid-year": "dues.paid_on",
    "held-club": "dues.club",
}


@pytest.mark.parametrize(("name", "named"), sorted(SKIPPED_BY_COLUMN.items()))
def test_a_question_that_reads_a_transformed_column_in_an_absolute_way_is_skipped(
    verified: Any, name: str, named: str
) -> None:
    row = _rows(verified)[name]
    assert row["status"] == "skipped"
    assert row["reason"] == COLUMN_NOTE + named
    assert row["met"] is None and row["rate"] is None and row["target"] is None


def test_an_exact_figure_of_a_perturbed_statistic_is_skipped_naming_the_pointer(
    verified: Any,
) -> None:
    row = _rows(verified)["accounts-exact"]
    assert row["status"] == "skipped"
    assert row["reason"] == f"names an exact figure of a perturbed statistic {EXACT}"


@pytest.mark.parametrize(
    "name",
    ["all-rows", "no-amount", "same-family", "own-key", "plain", "held-all", "above-average"],
)
def test_a_relative_question_or_one_on_an_untransformed_column_runs(
    verified: Any, name: str
) -> None:
    row = _rows(verified)[name]
    assert row["status"] != "skipped" and row["rows"] is not None


def test_a_question_with_a_tolerance_runs_for_the_perturbed_rule_only(verified: Any) -> None:
    row = _rows(verified)["accounts-tolerant"]
    assert row["status"] == "measured" and row["target"] is not None
    # A tolerance does not lift the rule on a transformed column: this question is relative by form.
    assert _rows(verified)["above-average"]["status"] == "measured"


def test_the_scorecard_holding_a_skipped_row_names_1_8_0_and_validates(verified: Any) -> None:
    """The row alone is format 1-6-0; the profile that causes it is distorted, which is format 1-8-0."""
    schema = REPO_ROOT / "docs" / "spec" / "scorecard-1-8.schema.json"
    document = verified.artifacts["scorecard"]["document"]
    assert document["_schemaURL"] == SCHEMA_URL_1_8_0
    Draft202012Validator(json.loads(schema.read_text(encoding="utf-8"))).validate(document)
    rows = document["dimensions"]
    queries = next(item for item in rows if item["dimension"] == "queries")["queries"]["queries"]
    skipped = [row for row in queries if row["status"] == "skipped"]
    assert sorted(row["name"] for row in skipped) == sorted([*SKIPPED_BY_COLUMN, "accounts-exact"])
    assert all(row["reason"] and row["met"] is None for row in skipped)


def test_a_skipped_question_is_in_no_share(verified: Any) -> None:
    member = verified.artifacts["queries"]
    assert member["shares"]["calibration"]["of"] == 2
    assert member["shares"]["heldOut"]["of"] == 0
    skipped = [row for row in member["queries"] if row["status"] == "skipped"]
    assert [row["met"] for row in skipped] == [None] * len(skipped)


def test_the_text_names_each_skip_and_no_value(verified: Any) -> None:
    text = verified.stdout
    assert "query club-level (calibration): skipped (names an absolute value" in text
    assert f"perturbed statistic {EXACT}" in text
    # The requirements the copy must meet quote a question's own literals, as they did before; the
    # rows and the lines of the skipped questions hold no value, the question's or the profile's.
    rows = json.dumps(verified.artifacts["queries"]["queries"])
    lines = "\n".join(line for line in text.splitlines() if line.lstrip().startswith("query "))
    for value in ("uptown", "eastside", "2025-03-01", "> 100", ">100"):
        assert value not in rows and value not in lines


def test_the_queries_headline_states_how_many_questions_were_skipped(verified: Any) -> None:
    [headline] = [
        line for line in verified.stdout.splitlines() if line.lstrip().startswith("queries: ")
    ]
    assert f"{len(SKIPPED_BY_COLUMN) + 1} skipped" in headline
