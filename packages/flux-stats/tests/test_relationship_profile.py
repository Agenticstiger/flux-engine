# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Profile format 1-8-0: a relationship's rules and expressions (ADR 0011, step 3).

The document is the 1-0-0 example with the four new keys added to its one
relationship, and named as 1-8-0. It must read, and it must validate against the
published schema. Each broken copy is refused by the reader with ``FLX-5036``
naming where; the ones a JSON Schema can express are refused by the schema too.
Nothing here imports the engine.
"""

from __future__ import annotations

import copy
import json
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable, Dict

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from flux_stats.errors import FluxError
from flux_stats.profile import (
    SCHEMA_URL,
    SCHEMA_URL_1_1_0,
    SCHEMA_URL_1_2_0,
    SCHEMA_URL_1_3_0,
    SCHEMA_URL_1_4_0,
    SCHEMA_URL_1_5_0,
    SCHEMA_URL_1_6_0,
    SCHEMA_URL_1_7_0,
    SCHEMA_URL_1_8_0,
    QueryEntry,
    RelationshipExpressionEntry,
    RelationshipRuleEntry,
    load_profile_text,
    parse_profile,
)

pytestmark = pytest.mark.unit


def _repository_root() -> Path:
    for parent in Path(__file__).resolve().parents:
        if (parent / "docs" / "spec" / "PROFILE-SPEC.md").is_file():
            return parent
    raise RuntimeError("these tests read docs/spec from the flux-engine checkout around them")


SPEC = _repository_root() / "docs" / "spec"
EXAMPLE_TEXT = (SPEC / "profile-example.json").read_text(encoding="utf-8")
EXAMPLE: Dict[str, Any] = json.loads(EXAMPLE_TEXT)
SCHEMA: Dict[str, Any] = json.loads((SPEC / "profile-1-8.schema.json").read_text(encoding="utf-8"))

#: Every format before 1-8-0, which holds none of its keys.
EARLIER = (
    SCHEMA_URL,
    SCHEMA_URL_1_1_0,
    SCHEMA_URL_1_2_0,
    SCHEMA_URL_1_3_0,
    SCHEMA_URL_1_4_0,
    SCHEMA_URL_1_5_0,
    SCHEMA_URL_1_6_0,
    SCHEMA_URL_1_7_0,
)
VALIDATOR = Draft202012Validator(SCHEMA, format_checker=FormatChecker())

DISCLOSURE = "acro-default"
SAMPLE = {"min": 1000, "max": 9999}


def _rate(true_count: int) -> Dict[str, Any]:
    return {
        "definition": "levelHistogram/1",
        "levels": ["false", "true"],
        "sampleSize": SAMPLE,
        "disclosure": DISCLOSURE,
        "groups": [
            {"group": "", "k": 1200, "levelCounts": [1200 - true_count, true_count], "status": "F"}
        ],
    }


def _histogram(bins: list, counts: list) -> Dict[str, Any]:
    return {
        "definition": "marginalHistogram/1",
        "bins": bins,
        "sampleSize": SAMPLE,
        "disclosure": DISCLOSURE,
        "groups": [{"group": "", "k": sum(counts), "binCounts": counts, "status": "F"}],
    }


RULES = [
    {"rule": "return_follows_loan", "statistics": [_rate(60)]},
    {"rule": "amount_within_plan", "statistics": [_rate(15)]},
]

EXPRESSIONS = [
    {
        "expression": {"ratio": {"column": "amount", "parent": "tenure_months"}},
        "statistics": [_histogram(["0", "0.5", "1", "2.5"], [300, 500, 400])],
    },
    {
        "expression": {"difference": {"column": "attempts", "parent": "tenure_months"}},
        "statistics": [_histogram(["-10", "0", "10"], [700, 500])],
    },
]


def _document(url: str = SCHEMA_URL_1_8_0) -> Dict[str, Any]:
    document = copy.deepcopy(EXAMPLE)
    document["_schemaURL"] = url
    entry = document["relationships"][0]
    entry["name"] = "loan"
    entry["rules"] = copy.deepcopy(RULES)
    entry["expressions"] = copy.deepcopy(EXPRESSIONS)
    # A profile holds query rates or joined-row statistics, never both.
    document.pop("queries", None)
    # Released without noise, so only by the owner's explicit choice.
    document["withoutNoise"] = ["joinedRows"]
    return document


def _entry(document: Dict[str, Any]) -> Dict[str, Any]:
    entry: Dict[str, Any] = document["relationships"][0]
    return entry


def _refused(document: Dict[str, Any]) -> FluxError:
    with pytest.raises(FluxError) as caught:
        parse_profile(document)
    assert caught.value.code.code == "FLX-5036"
    return caught.value


# ---------------------------------------------------------------------------
# A 1-8-0 document
# ---------------------------------------------------------------------------


def test_the_schema_s_id_is_format_1_8_0_and_it_still_names_the_earlier_formats() -> None:
    assert SCHEMA["$id"] == SCHEMA_URL_1_8_0
    assert SCHEMA_URL_1_8_0.endswith("/profile/1-8-0/FluxProfile.json")
    assert set(SCHEMA["properties"]["_schemaURL"]["enum"]) == {*EARLIER, SCHEMA_URL_1_8_0}


def test_a_1_8_0_document_with_rules_and_expressions_reads() -> None:
    profile = parse_profile(_document())
    (relationship,) = profile.relationships
    assert (relationship.parent_table, relationship.child_table) == ("subscriber", "payment")
    assert relationship.name == "loan"
    assert [rule.rule for rule in relationship.rules] == [
        "return_follows_loan",
        "amount_within_plan",
    ]
    assert all(isinstance(rule, RelationshipRuleEntry) for rule in relationship.rules)
    rate = relationship.rules[0].statistics[0]
    assert rate.identifier == "levelHistogram/1" and rate.levels == ("false", "true")
    group = rate.groups[0].statistic
    assert group is not None and group.level_counts == (1140, 60)
    ratio, difference = relationship.expressions
    assert isinstance(ratio, RelationshipExpressionEntry)
    assert (ratio.form, ratio.column, ratio.parent) == ("ratio", "amount", "tenure_months")
    assert (difference.form, difference.column, difference.parent) == (
        "difference",
        "attempts",
        "tenure_months",
    )
    histogram = ratio.statistics[0]
    assert histogram.identifier == "marginalHistogram/1"
    assert histogram.bins == (Fraction(0), Fraction(1, 2), Fraction(1), Fraction(5, 2))
    assert histogram.groups[0].statistic is not None
    assert histogram.groups[0].statistic.bin_counts == (300, 500, 400)
    assert relationship.statistics, "the children-per-parent statistics are read as before"


def test_a_1_8_0_document_validates_against_the_published_schema() -> None:
    assert not list(VALIDATOR.iter_errors(_document()))


def test_the_schema_refuses_joined_row_statistics_without_the_owner_s_choice() -> None:
    document = _document()
    del document["withoutNoise"]
    assert list(VALIDATOR.iter_errors(document))
    _refused(document)
    # Empty lists hold no statistic, so neither the schema nor the reader asks for the choice.
    _entry(document)["rules"] = []
    _entry(document)["expressions"] = []
    assert not list(VALIDATOR.iter_errors(document))
    parse_profile(document)


def test_the_schema_holds_covers_in_a_1_8_0_privacy_block_as_the_reader_does() -> None:
    document = json.loads((SPEC / "profile-1-6-history-example.json").read_text("utf-8"))
    document["_schemaURL"] = SCHEMA_URL_1_8_0
    assert not list(VALIDATOR.iter_errors(document))
    parse_profile(document)
    del document["privacy"]["covers"]
    assert list(VALIDATOR.iter_errors(document))
    assert "covers" in _refused(document).detail


def test_the_text_reader_reads_a_1_8_0_document() -> None:
    document = _document()
    profile, parsed = load_profile_text(json.dumps(document))
    assert parsed == document
    assert profile.relationships[0].rules[0].rule == "return_follows_loan"


def test_a_relationship_may_hold_a_name_and_nothing_else_new() -> None:
    document = _document()
    del _entry(document)["rules"], _entry(document)["expressions"]
    assert not list(VALIDATOR.iter_errors(document))
    relationship = parse_profile(document).relationships[0]
    assert relationship.name == "loan"
    assert relationship.rules == () and relationship.expressions == ()


def test_a_relationship_may_hold_rules_only_or_expressions_only() -> None:
    rules_only = _document()
    del _entry(rules_only)["expressions"]
    assert not list(VALIDATOR.iter_errors(rules_only))
    assert parse_profile(rules_only).relationships[0].expressions == ()
    expressions_only = _document()
    del _entry(expressions_only)["rules"]
    assert not list(VALIDATOR.iter_errors(expressions_only))
    assert parse_profile(expressions_only).relationships[0].rules == ()


def test_a_1_8_0_document_may_still_hold_a_quantile_2_statistic() -> None:
    document = _document()
    document["relationships"][0]["statistics"].append(
        {
            "definition": "quantile/2",
            "level": "0.5",
            "bins": ["0", "1", "3", "6", "60"],
            "sampleSize": SAMPLE,
            "disclosure": DISCLOSURE,
            "groups": [
                {
                    "group": "",
                    "k": 1195,
                    "quantileBin": 2,
                    "binBelow": 565,
                    "binThrough": 1030,
                    "status": "F",
                }
            ],
        }
    )
    assert not list(VALIDATOR.iter_errors(document))
    assert parse_profile(document).relationships[0].statistics[-1].identifier == "quantile/2"


def _withhold_every_joined_row_statistic(document: Dict[str, Any]) -> None:
    for key in ("rules", "expressions"):
        for item in _entry(document)[key]:
            for statistic in item["statistics"]:
                statistic["groups"] = [{"group": "", "status": "C"}]


def test_withheld_rule_and_expression_groups_read_as_withheld() -> None:
    document = _document()
    _withhold_every_joined_row_statistic(document)
    assert not list(VALIDATOR.iter_errors(document))
    relationship = parse_profile(document).relationships[0]
    assert not relationship.rules[0].statistics[0].groups[0].published
    assert relationship.expressions[0].statistics[0].groups[0].status == "C"


def test_a_child_s_joined_row_statistics_are_published_or_withheld_together() -> None:
    # One check covers every joined-row table of the child, so a profile that
    # withholds one and publishes another was not written by it.
    document = _document()
    _entry(document)["rules"][0]["statistics"][0]["groups"] = [{"group": "", "status": "C"}]
    error = _refused(document)
    assert "relationships[0].rules[0].statistics[0]" in error.detail
    assert "published together or withheld together" in error.detail


def test_a_published_joined_row_group_withholds_no_cell_of_its_own() -> None:
    document = _document()
    group = _entry(document)["rules"][1]["statistics"][0]["groups"][0]
    group["cellStatus"] = ["F", "C"]
    group["levelCounts"] = [1185, None]
    assert "withholds no cell on its own" in _refused(document).detail


def test_a_joined_row_group_s_k_is_the_sum_of_its_cells() -> None:
    document = _document()
    _entry(document)["expressions"][0]["statistics"][0]["groups"][0]["k"] = 1203
    assert "k is the sum of its cells" in _refused(document).detail


def test_a_joined_row_cell_below_what_the_rule_lets_out_is_refused() -> None:
    # Under acro-default (a threshold of 10, rounding to 5) no cell of 10 or more
    # rows is written below 10.
    document = _document()
    _entry(document)["rules"][1]["statistics"][0] = _rate(5)
    assert "no count below what its disclosure rule lets out" in _refused(document).detail
    _entry(document)["rules"][1]["statistics"][0] = _rate(10)
    assert parse_profile(document).relationships[0].rules[1].statistics[0].groups[0].published


# ---------------------------------------------------------------------------
# What an older document says is unchanged
# ---------------------------------------------------------------------------


def test_an_older_document_reads_as_it_did_with_nothing_of_the_new_keys() -> None:
    profile = parse_profile(copy.deepcopy(EXAMPLE))
    (relationship,) = profile.relationships
    assert relationship.name is None
    assert relationship.rules == () and relationship.expressions == ()
    assert len(relationship.statistics) == 2


@pytest.mark.parametrize("url", [*EARLIER, SCHEMA_URL_1_8_0])
def test_every_format_reads_the_example_to_the_same_profile(url: str) -> None:
    document = copy.deepcopy(EXAMPLE)
    document["_schemaURL"] = url
    assert parse_profile(document) == parse_profile(copy.deepcopy(EXAMPLE))
    assert not list(VALIDATOR.iter_errors(document))


def test_the_example_is_the_document_it_was_and_still_names_format_1_0_0() -> None:
    assert EXAMPLE["_schemaURL"] == SCHEMA_URL
    for key in ("name", "rules", "expressions"):
        assert key not in EXAMPLE["relationships"][0]
    assert all("unit" not in table for table in EXAMPLE["tables"].values())
    assert load_profile_text(EXAMPLE_TEXT)[1] == EXAMPLE


# ---------------------------------------------------------------------------
# The new keys are format 1-8-0's
# ---------------------------------------------------------------------------

NEW_KEYS = {
    "name": "loan",
    "rules": [],
    "expressions": [],
}


@pytest.mark.parametrize("url", EARLIER)
@pytest.mark.parametrize("key", sorted(NEW_KEYS))
def test_an_earlier_document_that_holds_a_new_key_is_refused(url: str, key: str) -> None:
    document = copy.deepcopy(EXAMPLE)
    document["_schemaURL"] = url
    _entry(document)[key] = copy.deepcopy(NEW_KEYS[key])
    refusal = _refused(document)
    assert refusal.detail.startswith(f"profile.relationships[0].{key}"), refusal.detail
    assert "format 1-8-0" in refusal.detail and "an earlier format" in refusal.detail


@pytest.mark.parametrize("url", EARLIER)
def test_a_whole_1_8_0_relationship_under_an_earlier_format_is_refused_at_its_first_new_key(
    url: str,
) -> None:
    refusal = _refused(_document(url))
    assert refusal.detail.startswith("profile.relationships[0].name")


# ---------------------------------------------------------------------------
# What the reader refuses of a 1-8-0 document
# ---------------------------------------------------------------------------


def _set(*path: Any, value: Any) -> Callable[[Dict[str, Any]], None]:
    def change(document: Dict[str, Any]) -> None:
        found: Any = _entry(document)
        for step in path[:-1]:
            found = found[step]
        found[path[-1]] = value

    return change


def _drop(*path: Any) -> Callable[[Dict[str, Any]], None]:
    def change(document: Dict[str, Any]) -> None:
        found: Any = _entry(document)
        for step in path[:-1]:
            found = found[step]
        del found[path[-1]]

    return change


def _repeat(*path: Any) -> Callable[[Dict[str, Any]], None]:
    def change(document: Dict[str, Any]) -> None:
        found: Any = _entry(document)
        for step in path:
            found = found[step]
        found.append(copy.deepcopy(found[0]))

    return change


RATIO = ("expressions", 0, "expression", "ratio")

#: (the change, where the reader says the problem is, whether the schema refuses it too)
BROKEN = [
    (_drop("name"), "relationships[0].name", True),
    # the person is a table's `unit` now, and no longer a relationship's
    (_set("person", value="subscriber_id"), "relationships[0]", True),
    (_set("name", value=""), "relationships[0].name", True),
    (_set("surplus", value=1), "relationships[0]", True),
    (_set("rules", 0, "surplus", value=1), "relationships[0].rules[0]", True),
    (_drop("rules", 0, "rule"), "relationships[0].rules[0]", True),
    (_drop("rules", 0, "statistics"), "relationships[0].rules[0]", True),
    (_set("rules", value={}), "relationships[0].rules", True),
    (_repeat("rules"), "relationships[0].rules", False),
    (
        _set("rules", 0, "statistics", 0, value=_histogram(["0", "1"], [3])),
        "relationships[0].rules[0].statistics[0].definition",
        True,
    ),
    (
        _set("rules", 0, "statistics", 0, "levels", value=["no", "yes"]),
        "relationships[0].rules[0].statistics",
        True,
    ),
    (
        _set("rules", 0, "statistics", 0, "groupBy", value="market"),
        "relationships[0].rules[0].statistics[0]",
        True,
    ),
    (_drop("expressions", 0, "expression"), "relationships[0].expressions[0]", True),
    (_drop("expressions", 0, "statistics"), "relationships[0].expressions[0]", True),
    (_set("expressions", 0, "surplus", value=1), "relationships[0].expressions[0]", True),
    (
        _set(
            "expressions",
            0,
            "expression",
            "difference",
            value=copy.deepcopy(EXPRESSIONS[0]["expression"]["ratio"]),
        ),
        "relationships[0].expressions[0].expression",
        True,
    ),
    (
        _set("expressions", 0, "expression", value={}),
        "relationships[0].expressions[0].expression",
        True,
    ),
    (
        _set(
            "expressions",
            0,
            "expression",
            value={"sum": {"column": "amount", "parent": "tenure_months"}},
        ),
        "relationships[0].expressions[0].expression",
        True,
    ),
    (_drop(*RATIO, "parent"), "relationships[0].expressions[0].expression.ratio", True),
    (_drop(*RATIO, "column"), "relationships[0].expressions[0].expression.ratio", True),
    (_set(*RATIO, "surplus", value="x"), "relationships[0].expressions[0].expression.ratio", True),
    (
        _set(*RATIO, "column", value="paid_at_not_here"),
        "relationships[0].expressions[0].expression.ratio.column",
        False,
    ),
    (
        _set(*RATIO, "column", value="market"),
        "relationships[0].expressions[0].expression.ratio.column",
        False,
    ),
    (
        _set(*RATIO, "parent", value="amount"),
        "relationships[0].expressions[0].expression.ratio.parent",
        False,
    ),
    (
        _set(*RATIO, "parent", value="nowhere"),
        "relationships[0].expressions[0].expression.ratio.parent",
        False,
    ),
    (_repeat("expressions"), "relationships[0].expressions", False),
    (
        _set("expressions", 0, "statistics", 0, value=_rate(5)),
        "relationships[0].expressions[0].statistics[0].definition",
        True,
    ),
    (
        _set(
            "expressions",
            0,
            "statistics",
            0,
            value={
                "definition": "mean/1",
                "sampleSize": SAMPLE,
                "disclosure": DISCLOSURE,
                "groups": [{"group": "", "k": 3, "Sx": "6", "status": "F"}],
            },
        ),
        "relationships[0].expressions[0].statistics[0].definition",
        True,
    ),
    (
        _set("expressions", 0, "statistics", 0, "bins", value=["0", "1", "1", "2"]),
        "relationships[0].expressions[0].statistics[0].bins",
        False,
    ),
    (
        _set("expressions", 0, "statistics", 0, "bins", value=["0"]),
        "relationships[0].expressions[0].statistics[0].bins",
        True,
    ),
    (
        _set("expressions", 0, "statistics", 0, "groups", 0, "binCounts", value=[1, 2]),
        "relationships[0].expressions[0].statistics[0].groups[0].binCounts",
        False,
    ),
    (
        _set("expressions", 0, "statistics", 0, "groups", 0, "binCounts", value=[1, 2, 3.5]),
        "profile",
        True,
    ),
]


@pytest.mark.parametrize("change, where, schema_refuses", BROKEN)
def test_a_broken_1_8_0_relationship_is_refused_where_it_breaks(
    change: Callable[[Dict[str, Any]], None], where: str, schema_refuses: bool
) -> None:
    document = _document()
    change(document)
    with pytest.raises(FluxError) as raised:
        text = json.dumps(document)
        load_profile_text(text)
    assert raised.value.code.code == "FLX-5036"
    assert where in raised.value.detail, raised.value.detail
    if schema_refuses:
        assert list(VALIDATOR.iter_errors(document)), "the schema accepts what the reader refuses"


def test_rules_or_expressions_without_a_name_are_refused() -> None:
    for key in ("rules", "expressions"):
        document = _document()
        entry = _entry(document)
        del entry["name"]
        for other in {"rules", "expressions"} - {key}:
            del entry[other]
        refusal = _refused(document)
        assert refusal.detail.startswith("profile.relationships[0].name")
        assert "required when the relationship holds rules or expressions" in refusal.detail
        assert list(VALIDATOR.iter_errors(document))


# ---------------------------------------------------------------------------
# A table's unit
# ---------------------------------------------------------------------------


def _with_unit(unit: Any, url: str = SCHEMA_URL_1_8_0) -> Dict[str, Any]:
    document = copy.deepcopy(EXAMPLE)
    document["_schemaURL"] = url
    document["tables"]["payment"]["unit"] = unit
    return document


def test_a_table_may_name_its_unit() -> None:
    document = _with_unit("subscriber_id")
    assert not list(VALIDATOR.iter_errors(document))
    profile = parse_profile(document)
    assert profile.tables["payment"].unit == "subscriber_id"
    assert profile.tables["subscriber"].unit is None


def test_a_table_without_a_unit_has_none_in_every_format() -> None:
    for url in (*EARLIER, SCHEMA_URL_1_8_0):
        document = copy.deepcopy(EXAMPLE)
        document["_schemaURL"] = url
        assert all(table.unit is None for table in parse_profile(document).tables.values())


@pytest.mark.parametrize("unit", ["nobody", "payment", "Subscriber_id"])
def test_a_unit_that_names_no_column_of_its_table_is_refused(unit: str) -> None:
    refusal = _refused(_with_unit(unit))
    assert refusal.detail.startswith("profile.tables.payment.unit"), refusal.detail
    assert "names no column of this table" in refusal.detail


@pytest.mark.parametrize("unit", ["", 7, None, ["subscriber_id"]])
def test_a_unit_is_a_name(unit: Any) -> None:
    document = _with_unit(unit)
    assert _refused(document).detail.startswith("profile.tables.payment.unit")
    assert list(VALIDATOR.iter_errors(document))


@pytest.mark.parametrize("url", EARLIER)
def test_an_earlier_document_that_holds_a_unit_is_refused(url: str) -> None:
    refusal = _refused(_with_unit("subscriber_id", url))
    assert refusal.detail.startswith("profile.tables.payment.unit"), refusal.detail
    assert "format 1-8-0" in refusal.detail and "an earlier format" in refusal.detail


def test_a_query_is_still_read_as_a_query() -> None:
    document = copy.deepcopy(EXAMPLE)
    document["_schemaURL"] = SCHEMA_URL_1_8_0
    profile = parse_profile(document)
    assert isinstance(profile.queries[0], QueryEntry)
    assert profile.queries[0].name == "late_payment_rate"


def test_a_joined_row_cell_of_no_rows_is_refused_where_zeros_are_disclosive() -> None:
    # acro-default holds zeros disclosive, so the check fails a cell of no rows.
    document = _document()
    _entry(document)["rules"][1]["statistics"][0] = _rate(0)
    assert "no count below what its disclosure rule lets out" in _refused(document).detail


def test_a_joined_row_cell_is_a_multiple_of_the_rounding_base() -> None:
    document = _document()
    _entry(document)["rules"][1]["statistics"][0] = _rate(13)
    assert "multiples of its roundingBase" in _refused(document).detail


def test_a_withheld_joined_row_group_is_written_c() -> None:
    # Any other code would name why the group was withheld (ADR 0012).
    document = _document()
    for key in ("rules", "expressions"):
        for item in _entry(document)[key]:
            for statistic in item["statistics"]:
                statistic["groups"] = [{"group": "", "status": "A"}]
    assert "is written 'C'" in _refused(document).detail


def test_a_profile_holds_query_rates_or_joined_row_statistics_never_both() -> None:
    # A query's rate counts the child's records outside the joint check.
    document = _document()
    document["queries"] = [{"name": "returns_late", "statistics": [_rate(60)]}]
    assert "query rates or joined-row statistics, never both" in _refused(document).detail


def test_a_relationship_whose_keys_hold_another_s_to_the_same_parent_is_refused() -> None:
    # Wherever the larger join joins, it reaches the smaller one's parent row: a
    # profiler leaves it out, so a profile holding both was not written by one.
    document = _document()
    nested = copy.deepcopy(_entry(document))
    nested["name"] = "loan_by_branch"
    nested["parent"]["columns"] = ["subscriber_id", "market"]
    nested["child"]["columns"] = ["subscriber_id", "amount"]
    document["relationships"].append(nested)
    assert "hold those of relationships[0] to the same parent" in _refused(document).detail
    nested["parent"]["columns"] = ["market"]
    nested["child"]["columns"] = ["amount"]
    parse_profile(document)  # another key of the same parent is no nesting


def test_a_nested_relationship_with_only_children_per_parent_statistics_is_refused() -> None:
    # A profiler leaves a nested relationship out whole, its statistics over the
    # children of each parent included.
    document = _document()
    nested = copy.deepcopy(_entry(document))
    for key in ("name", "rules", "expressions"):
        nested.pop(key)
    nested["parent"]["columns"] = ["subscriber_id", "market"]
    nested["child"]["columns"] = ["subscriber_id", "amount"]
    document["relationships"].append(nested)
    assert "hold those of relationships[0] to the same parent" in _refused(document).detail


def _with_nested(document: Dict[str, Any], child: str = "payment") -> Dict[str, Any]:
    """*document* with two relationships from the subscriber to *child*, one nested in the other."""
    outer = copy.deepcopy(EXAMPLE["relationships"][0])
    outer["child"]["table"] = child
    inner = copy.deepcopy(outer)
    inner["parent"]["columns"] = ["subscriber_id", "market"]
    inner["child"]["columns"] = ["subscriber_id", "amount"]
    if child != "payment":
        document["tables"][child] = copy.deepcopy(document["tables"]["payment"])
        document["relationships"].append(outer)
    document["relationships"].append(inner)
    return document


@pytest.mark.parametrize("url", [*EARLIER, SCHEMA_URL_1_8_0])
def test_a_nested_relationship_reads_as_before_without_joined_row_statistics(url: str) -> None:
    # A profiler leaves a nested relationship out only from a child's joined-row
    # statistics, so a document without them holds it as every earlier format does.
    document = _with_nested(copy.deepcopy(EXAMPLE))
    document["_schemaURL"] = url
    assert len(parse_profile(document).relationships) == 2
    assert not list(VALIDATOR.iter_errors(document))


def test_a_nested_relationship_of_another_child_reads_beside_joined_row_statistics() -> None:
    document = _with_nested(_document(), child="refund")
    assert len(parse_profile(document).relationships) == 3


# ---------------------------------------------------------------------------
# Released without noise only by the owner's explicit choice
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("key", ["rules", "expressions"])
def test_joined_row_statistics_without_the_owner_s_choice_are_refused(key: str) -> None:
    document = _document()
    del document["withoutNoise"]
    other = "expressions" if key == "rules" else "rules"
    _entry(document)[other] = []
    refusal = _refused(document)
    assert refusal.detail.startswith(f"profile.relationships[0].{key}"), refusal.detail
    assert "withoutNoise" in refusal.detail


def test_the_choice_is_read_into_the_profile() -> None:
    assert parse_profile(_document()).without_noise == frozenset({"joinedRows"})
    assert parse_profile(copy.deepcopy(EXAMPLE)).without_noise == frozenset()


@pytest.mark.parametrize("url", EARLIER)
def test_an_earlier_document_that_states_a_choice_is_refused(url: str) -> None:
    document = copy.deepcopy(EXAMPLE)
    document["_schemaURL"] = url
    document["withoutNoise"] = ["joinedRows"]
    refusal = _refused(document)
    assert refusal.detail.startswith("profile.withoutNoise"), refusal.detail


@pytest.mark.parametrize(
    "value", [[], ["joinedRows", "joinedRows"], ["everything"], "joinedRows", [7]]
)
def test_a_choice_names_known_parts_once_each(value: Any) -> None:
    document = _document()
    document["withoutNoise"] = value
    assert _refused(document).detail.startswith("profile.withoutNoise")
    assert list(VALIDATOR.iter_errors(document))


def test_a_choice_needs_no_joined_row_statistics() -> None:
    document = copy.deepcopy(EXAMPLE)
    document["_schemaURL"] = SCHEMA_URL_1_8_0
    document["withoutNoise"] = ["joinedRows"]
    assert parse_profile(document).without_noise == frozenset({"joinedRows"})
    assert not list(VALIDATOR.iter_errors(document))
