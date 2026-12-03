# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A published schema keeps its file: the profile format 1-0-0 stays beside 1-1-0, as published."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SPEC = Path(__file__).resolve().parents[2] / "docs" / "spec"

#: The sha256 of the profile schema of format 1-0-0 as release 0.6.2 published it. A profile written
#: before 0.7.0 names its ``$id``, so the file is kept and never edited.
PROFILE_1_0_0_SHA256 = "fde1dfedd35a20556643ca9102c6886de3982b8761e8730d70d46fdc7c360674"


def test_the_profile_1_0_0_schema_is_kept_as_published() -> None:
    raw = (SPEC / "profile-1-0.schema.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == PROFILE_1_0_0_SHA256
    assert json.loads(raw)["$id"].endswith("/profile/1-0-0/FluxProfile.json")


#: The sha256 of the scorecard schema of formats 1-0-0 and 1-1-0 as release 0.7.0 published it. A
#: scorecard written before the coverage names one of its ``$id`` values, so the file is kept.
SCORECARD_1_1_0_SHA256 = "0100d3e931088d46634c99e84a725e67c7c31f7d43dcfe226fc53bbf4f944881"


def test_the_scorecard_1_1_0_schema_is_kept_beside_1_2_0() -> None:
    raw = (SPEC / "scorecard-1.schema.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == SCORECARD_1_1_0_SHA256
    assert json.loads(raw)["$id"].endswith("/scorecard/1-1-0/FluxScorecard.json")
    current = json.loads((SPEC / "scorecard-1-2.schema.json").read_text(encoding="utf-8"))
    assert current["$id"].endswith("/scorecard/1-2-0/FluxScorecard.json")
    assert current["properties"]["_schemaURL"]["const"] == current["$id"]


#: The sha256 of the profile schema of format 1-1-0 as release 0.8.0 published it. Format 1-2-0 has a
#: schema file of its own, so a profile that names 1-1-0 keeps the schema it names.
PROFILE_1_1_0_SHA256 = "61d8f860a36b3e3cf878355fe5872c1145537e301e0e7bf4c89bec5924a8863a"


def test_the_profile_1_1_0_schema_is_kept_beside_1_2_0() -> None:
    raw = (SPEC / "profile-1.schema.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == PROFILE_1_1_0_SHA256
    assert json.loads(raw)["$id"].endswith("/profile/1-1-0/FluxProfile.json")
    current = json.loads((SPEC / "profile-1-2.schema.json").read_text(encoding="utf-8"))
    assert current["$id"].endswith("/profile/1-2-0/FluxProfile.json")
    assert current["properties"]["_schemaURL"]["enum"][-1] == current["$id"]


#: The sha256 of the scorecard schema of format 1-2-0 as release 0.8.0 published it. Format 1-3-0 has a
#: schema file of its own, so a scorecard that names 1-2-0 keeps the schema it names.
SCORECARD_1_2_0_SHA256 = "6159bbccd0ec15410e6b5c2cfa193c0b6837e82294416c3e7975ab281b37cce4"


def test_the_scorecard_1_2_0_schema_is_kept_beside_1_3_0() -> None:
    raw = (SPEC / "scorecard-1-2.schema.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == SCORECARD_1_2_0_SHA256
    current = json.loads((SPEC / "scorecard-1-3.schema.json").read_text(encoding="utf-8"))
    assert current["$id"].endswith("/scorecard/1-3-0/FluxScorecard.json")
    assert current["properties"]["_schemaURL"]["const"] == current["$id"]


def test_the_1_3_0_example_validates_against_its_schema_and_the_1_2_0_example_against_its() -> None:
    from jsonschema import Draft202012Validator

    schema = json.loads((SPEC / "scorecard-1-3.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    example = json.loads((SPEC / "scorecard-1-3-example.json").read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(example)
    assert example["_schemaURL"] == schema["$id"]
    kinds = {row["property"] for table in example["tables"] for row in table["properties"]}
    assert {"fact", "referentialIntegrity"} <= kinds
    previous = json.loads((SPEC / "scorecard-1-2.schema.json").read_text(encoding="utf-8"))
    old = json.loads((SPEC / "scorecard-example.json").read_text(encoding="utf-8"))
    Draft202012Validator(previous).validate(old)
    assert list(
        Draft202012Validator(previous).iter_errors(example)
    ), "a 1-3-0 scorecard names its own $id and holds rows 1-2-0 does not define"


def test_the_1_4_0_schema_adds_the_children_per_parent_and_calendar_rows_to_1_3_0() -> None:
    from jsonschema import Draft202012Validator

    current = json.loads((SPEC / "scorecard-1-4.schema.json").read_text(encoding="utf-8"))
    previous = json.loads((SPEC / "scorecard-1-3.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(current)
    assert current["$id"].endswith("/scorecard/1-4-0/FluxScorecard.json")
    assert current["properties"]["_schemaURL"]["const"] == current["$id"]
    assert previous["$id"].endswith("/scorecard/1-3-0/FluxScorecard.json")
    # The queries dimension's own block of definitions (SCORECARD-SPEC.md section 3a) sits beside them.
    queries_block = {
        "Queries",
        "QueriesCounted",
        "QueriesNotCounted",
        "QueriesVersions",
        "QueryGroup",
        "QueryRequirement",
        "QueryRow",
    }
    assert current["$defs"]["Calendar"]["properties"]["property"]["const"] == "calendar"
    assert current["$defs"]["Calendar"]["properties"]["dimension"]["const"] == "temporal"
    assert (
        set(current["$defs"]) - set(previous["$defs"])
        == {
            "Calendar",
            "ChildrenPerParent",
            "ParentsByBin",
        }
        | queries_block
    )
    assert current["$defs"]["ChildrenPerParent"]["properties"]["property"]["const"] == (
        "childrenPerParent"
    )


def test_the_1_5_0_schema_adds_the_rank_correlation_and_grouped_rows_to_1_4_0() -> None:
    from jsonschema import Draft202012Validator

    current = json.loads((SPEC / "scorecard-1-5.schema.json").read_text(encoding="utf-8"))
    previous = json.loads((SPEC / "scorecard-1-4.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(current)
    assert current["$id"].endswith("/scorecard/1-5-0/FluxScorecard.json")
    assert current["properties"]["_schemaURL"]["const"] == current["$id"]
    assert set(current["$defs"]) - set(previous["$defs"]) == {
        "ChildrenPerParentGrouped",
        "ChildrenPerParentGroup",
        "GroupByBins",
        "NoiseWidening",
        "RankComparison",
    }
    assert "rankCorrelation" in current["$defs"]["Property"]["properties"]["property"]["enum"]
    example = json.loads((SPEC / "scorecard-1-5-example.json").read_text(encoding="utf-8"))
    Draft202012Validator(current).validate(example)
    assert example["_schemaURL"] == current["$id"]
    kinds = {row["property"] for table in example["tables"] for row in table["properties"]}
    assert {"rankCorrelation", "childrenPerParent"} <= kinds
    assert list(
        Draft202012Validator(previous).iter_errors(example)
    ), "a 1-5-0 scorecard names its own $id and holds rows 1-4-0 does not define"


#: The sha256 of the profile schema of format 1-2-0 as release 0.9.0 published it. Format 1-3-0 has a
#: schema file of its own, so a profile that names 1-2-0 keeps the schema it names.
PROFILE_1_2_0_SHA256 = "9fed77263e2708f6f969fa08e7844d0c9c1406a7d1a66478482141a0ce7cebd7"


def test_the_profile_1_2_0_schema_is_kept_beside_1_3_0() -> None:
    raw = (SPEC / "profile-1-2.schema.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == PROFILE_1_2_0_SHA256
    current = json.loads((SPEC / "profile-1-3.schema.json").read_text(encoding="utf-8"))
    assert current["$id"].endswith("/profile/1-3-0/FluxProfile.json")
    assert current["properties"]["_schemaURL"]["enum"][-1] == current["$id"]


def test_the_profile_1_3_0_example_validates_against_its_schema_and_not_the_1_2_0_one() -> None:
    from jsonschema import Draft202012Validator

    schema = json.loads((SPEC / "profile-1-3.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    example = json.loads((SPEC / "profile-1-3-example.json").read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(example)
    assert example["_schemaURL"] == schema["$id"]
    for name in ("profile-example.json", "profile-1-2-example.json"):
        old = json.loads((SPEC / name).read_text(encoding="utf-8"))
        Draft202012Validator(schema).validate(old)
    previous = json.loads((SPEC / "profile-1-2.schema.json").read_text(encoding="utf-8"))
    assert list(Draft202012Validator(previous).iter_errors(example))


def test_the_profile_1_5_0_schema_and_example_validate_and_1_4_0_documents_still_do() -> None:
    from jsonschema import Draft202012Validator

    schema = json.loads((SPEC / "profile-1-5.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    assert schema["$id"].endswith("/profile/1-5-0/FluxProfile.json")
    assert schema["properties"]["_schemaURL"]["enum"][-1] == schema["$id"]
    example = json.loads((SPEC / "profile-1-5-history-example.json").read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(example)
    assert example["_schemaURL"] == schema["$id"]
    for name in (
        "profile-example.json",
        "profile-1-2-example.json",
        "profile-1-2-private-example.json",
        "profile-1-3-example.json",
        "profile-1-4-example.json",
        "profile-1-4-cliques-example.json",
        "profile-1-4-follows-example.json",
    ):
        old = json.loads((SPEC / name).read_text(encoding="utf-8"))
        Draft202012Validator(schema).validate(old)
    previous = json.loads((SPEC / "profile-1-4.schema.json").read_text(encoding="utf-8"))
    assert list(Draft202012Validator(previous).iter_errors(example))


def test_a_null_count_is_noisy_ungrouped_and_has_two_cells() -> None:
    import copy

    from jsonschema import Draft202012Validator

    schema = json.loads((SPEC / "profile-1-5.schema.json").read_text(encoding="utf-8"))
    example = json.loads((SPEC / "profile-1-5-history-example.json").read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema)

    def stat(doc: dict) -> dict:
        return doc["tables"]["member"]["columns"]["segment"]["statistics"][0]

    assert stat(example)["definition"] == "nullCount/2"
    without_noise = copy.deepcopy(example)
    del stat(without_noise)["noise"]
    assert list(validator.iter_errors(without_noise))
    grouped = copy.deepcopy(example)
    stat(grouped)["groupBy"] = "id"
    assert list(validator.iter_errors(grouped))
    three_cells = copy.deepcopy(example)
    stat(three_cells)["groups"][0]["noisyCounts"].append("1")
    assert list(validator.iter_errors(three_cells))


PROFILE_1_6_0_EARLIER_EXAMPLES = (
    "profile-example.json",
    "profile-1-2-example.json",
    "profile-1-2-private-example.json",
    "profile-1-3-example.json",
    "profile-1-4-example.json",
    "profile-1-4-cliques-example.json",
    "profile-1-4-follows-example.json",
    "profile-1-5-history-example.json",
)


def test_the_profile_1_6_0_schema_and_example_validate_and_earlier_documents_still_do() -> None:
    from jsonschema import Draft202012Validator

    schema = json.loads((SPEC / "profile-1-6.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    assert schema["$id"].endswith("/profile/1-6-0/FluxProfile.json")
    assert schema["properties"]["_schemaURL"]["enum"][-1] == schema["$id"]
    example = json.loads((SPEC / "profile-1-6-history-example.json").read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(example)
    assert example["_schemaURL"] == schema["$id"]
    for name in PROFILE_1_6_0_EARLIER_EXAMPLES:
        old = json.loads((SPEC / name).read_text(encoding="utf-8"))
        Draft202012Validator(schema).validate(old)
    previous = json.loads((SPEC / "profile-1-5.schema.json").read_text(encoding="utf-8"))
    assert list(Draft202012Validator(previous).iter_errors(example))


def test_the_cover_of_a_release_is_full_or_partial_and_partial_names_what_it_leaves_out() -> None:
    import copy

    from jsonschema import Draft202012Validator

    schema = json.loads((SPEC / "profile-1-6.schema.json").read_text(encoding="utf-8"))
    example = json.loads((SPEC / "profile-1-6-history-example.json").read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema)
    assert example["privacy"]["covers"] == "full"

    partial = copy.deepcopy(example)
    partial["privacy"]["covers"] = "partial"
    assert list(validator.iter_errors(partial)), "partial holds leavesOut"
    partial["privacy"]["leavesOut"] = ["an exact one-way count of leases"]
    validator.validate(partial)

    full_with_list = copy.deepcopy(example)
    full_with_list["privacy"]["leavesOut"] = ["an exact count"]
    assert list(validator.iter_errors(full_with_list))

    without_covers = copy.deepcopy(example)
    del without_covers["privacy"]["covers"]
    without_covers["privacy"]["leavesOut"] = ["an exact count"]
    assert list(validator.iter_errors(without_covers))

    empty = copy.deepcopy(partial)
    empty["privacy"]["leavesOut"] = []
    assert list(validator.iter_errors(empty))
    repeated = copy.deepcopy(partial)
    repeated["privacy"]["leavesOut"] = ["an exact count", "an exact count"]
    assert list(validator.iter_errors(repeated))
    control = copy.deepcopy(partial)
    control["privacy"]["leavesOut"] = ["an exact\ncount"]
    assert list(validator.iter_errors(control))


def test_a_1_6_0_document_with_a_privacy_block_holds_covers_and_an_earlier_one_need_not() -> None:
    import copy

    from jsonschema import Draft202012Validator

    schema = json.loads((SPEC / "profile-1-6.schema.json").read_text(encoding="utf-8"))
    example = json.loads((SPEC / "profile-1-6-history-example.json").read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema)

    without_covers = copy.deepcopy(example)
    del without_covers["privacy"]["covers"]
    assert list(validator.iter_errors(without_covers))

    relabelled = copy.deepcopy(without_covers)
    del relabelled["privacy"]["records"]
    relabelled["_schemaURL"] = schema["properties"]["_schemaURL"]["enum"][-2]
    for column in relabelled["tables"]["lease"]["history"]["columns"].values():
        column.pop("structural", None)
    assert relabelled["_schemaURL"].endswith("/profile/1-5-0/FluxProfile.json")
    validator.validate(relabelled)


def test_records_is_an_identifier_without_spaces_and_a_structural_pair_is_a_distinct_from_to() -> (
    None
):
    import copy

    from jsonschema import Draft202012Validator

    schema = json.loads((SPEC / "profile-1-6.schema.json").read_text(encoding="utf-8"))
    example = json.loads((SPEC / "profile-1-6-history-example.json").read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema)

    def status(doc: dict) -> dict:
        return doc["tables"]["lease"]["history"]["columns"]["status"]

    spaced = copy.deepcopy(example)
    spaced["privacy"]["records"] = "allotments 2026"
    assert list(validator.iter_errors(spaced))
    leading = copy.deepcopy(example)
    leading["privacy"]["records"] = "/allotments"
    assert list(validator.iter_errors(leading))

    extra_key = copy.deepcopy(example)
    status(extra_key)["structural"][0]["why"] = "closed for good"
    assert list(validator.iter_errors(extra_key))
    missing_key = copy.deepcopy(example)
    del status(missing_key)["structural"][0]["to"]
    assert list(validator.iter_errors(missing_key))
    repeated = copy.deepcopy(example)
    status(repeated)["structural"].append(dict(status(repeated)["structural"][0]))
    assert list(validator.iter_errors(repeated))
    empty = copy.deepcopy(example)
    status(empty)["structural"] = []
    assert list(validator.iter_errors(empty))


def _statement_schema() -> tuple[dict, dict]:
    schema = json.loads((SPEC / "privacy-statement-1-0.schema.json").read_text(encoding="utf-8"))
    example = json.loads((SPEC / "privacy-statement-1-0-example.json").read_text(encoding="utf-8"))
    return schema, example


def test_the_privacy_statement_schema_and_its_example_validate() -> None:
    from jsonschema import Draft202012Validator

    schema, example = _statement_schema()
    Draft202012Validator.check_schema(schema)
    assert schema["$id"].endswith("/privacy-statement/1-0-0/FluxPrivacyStatement.json")
    assert schema["properties"]["predicateType"]["const"] == example["predicateType"]
    assert example["predicateType"].endswith("/privacy-statement/1-0-0")
    Draft202012Validator(schema).validate(example)
    checked = json.loads(
        (SPEC / "privacy-statement-1-0-output-checked-example.json").read_text(encoding="utf-8")
    )
    Draft202012Validator(schema).validate(checked)
    assert checked["predicate"]["formalDp"] is False
    assert [subject["name"] for subject in checked["subject"]] == ["profile"]


def test_a_statement_copies_the_privacy_block_of_profile_format_1_6_0() -> None:
    schema, _ = _statement_schema()
    profile = json.loads((SPEC / "profile-1-6.schema.json").read_text(encoding="utf-8"))
    mine = dict(schema["$defs"]["Privacy"], description="")
    theirs = dict(profile["$defs"]["Privacy"], description="")
    assert mine == theirs


def test_a_statement_without_formal_dp_states_its_opt_in_and_no_guarantee() -> None:
    import copy

    from jsonschema import Draft202012Validator

    schema, example = _statement_schema()
    validator = Draft202012Validator(schema)
    plain = copy.deepcopy(example)
    plain["subject"] = [example["subject"][0]]
    predicate = plain["predicate"]
    predicate["formalDp"] = False
    for key in ("conversion", "mechanisms"):
        del predicate[key]
    del predicate["release"]["privacy"]
    assert list(validator.iter_errors(plain))
    predicate["nonDp"] = {"optIn": "--allow-non-dp-release", "checks": ["minimum cell size"]}
    validator.validate(plain)
    for key, value in (
        ("conversion", example["predicate"]["conversion"]),
        ("mechanisms", ["gaussian"]),
    ):
        broken = copy.deepcopy(plain)
        broken["predicate"][key] = value
        assert list(validator.iter_errors(broken)), key
    broken = copy.deepcopy(plain)
    broken["predicate"]["release"]["privacy"] = example["predicate"]["release"]["privacy"]
    assert list(validator.iter_errors(broken))
    missing = copy.deepcopy(example)
    missing["predicate"]["nonDp"] = predicate["nonDp"]
    assert list(validator.iter_errors(missing))


def test_an_output_checked_release_names_its_profile_alone() -> None:
    import copy

    from jsonschema import Draft202012Validator

    schema, example = _statement_schema()
    validator = Draft202012Validator(schema)
    profile, record = example["subject"]
    assert (profile["name"], record["name"]) == ("profile", "releaseRecord")
    plain = copy.deepcopy(example)
    predicate = plain["predicate"]
    predicate["formalDp"] = False
    for key in ("conversion", "mechanisms"):
        del predicate[key]
    del predicate["release"]["privacy"]
    predicate["nonDp"] = {"optIn": "--allow-non-dp-release", "checks": ["minimum cell size"]}
    plain["subject"] = [profile]
    validator.validate(plain)
    for subjects in ([profile, record], [record], []):
        broken = copy.deepcopy(plain)
        broken["subject"] = subjects
        assert list(validator.iter_errors(broken)), [s["name"] for s in subjects]
    no_opt_in = copy.deepcopy(plain)
    del no_opt_in["predicate"]["nonDp"]["optIn"]
    assert list(validator.iter_errors(no_opt_in))
    no_non_dp = copy.deepcopy(plain)
    del no_non_dp["predicate"]["nonDp"]
    assert list(validator.iter_errors(no_non_dp))
    formal = copy.deepcopy(example)
    for subjects in ([profile], [record], [profile, profile]):
        formal["subject"] = subjects
        assert list(validator.iter_errors(formal)), [s["name"] for s in subjects]


def test_a_bundle_statement_names_its_bundle_and_plan_and_states_its_ledger() -> None:
    import copy

    from jsonschema import Draft202012Validator

    schema, example = _statement_schema()
    validator = Draft202012Validator(schema)
    bundle = copy.deepcopy(example)
    bundle["predicate"]["statementOf"] = "bundle"
    assert list(validator.iter_errors(bundle))
    bundle["subject"] = [
        {"name": "bundle", "digest": {"sha256": "a" * 64}},
        {"name": "plan", "digest": {"sha256": "b" * 64}},
    ]
    assert list(validator.iter_errors(bundle))
    release = bundle["predicate"]["release"]["digest"]
    bundle["predicate"]["ledger"] = {
        "version": "flux-ledger/1",
        "accountant": {"name": "flux_engine.governance.ledger", "version": "0.15.0"},
        "unit": {"expose": "gardener", "relationships": ["lease"]},
        "entries": [
            {
                "release": release,
                "event": {"class_name": "ZCDpEvent", "rho": "0.25"},
                "covers": "full",
                "unit": {"expose": "gardener", "relationships": ["lease"]},
            }
        ],
        "total": {"epsilon": "3.542362", "delta": "0.000001", "deltaConverted": "0.000001"},
        "complete": True,
    }
    bundle["predicate"]["conversion"] = {
        "epsilon": "3.542362",
        "delta": "0.000001",
        "method": "flux-ledger/1",
    }
    validator.validate(bundle)
    mixed = copy.deepcopy(bundle)
    mixed["subject"][1] = example["subject"][0]
    assert list(validator.iter_errors(mixed))
    partial = copy.deepcopy(bundle)
    partial["predicate"]["ledger"]["entries"][0]["covers"] = "partial"
    assert list(validator.iter_errors(partial))
    partial["predicate"]["ledger"]["entries"][0]["leavesOut"] = ["exact one-way counts"]
    assert list(validator.iter_errors(partial))
    partial["predicate"]["ledger"]["complete"] = False
    validator.validate(partial)


def test_an_audit_states_its_threshold_and_which_side_passes() -> None:
    import copy

    from jsonschema import Draft202012Validator

    schema, example = _statement_schema()
    validator = Draft202012Validator(schema)
    for key in ("threshold", "passesWhen", "result"):
        broken = copy.deepcopy(example)
        del broken["predicate"]["audits"][0][key]
        assert list(validator.iter_errors(broken)), key


def _bundle_statement(example: dict) -> dict:
    import copy

    bundle = copy.deepcopy(example)
    predicate = bundle["predicate"]
    predicate["statementOf"] = "bundle"
    bundle["subject"] = [
        {"name": "bundle", "digest": {"sha256": "a" * 64}},
        {"name": "plan", "digest": {"sha256": "b" * 64}},
    ]
    unit = {"expose": "gardener", "relationships": ["lease"]}
    predicate["ledger"] = {
        "version": "flux-ledger/1",
        "accountant": {"name": "flux_engine.governance.ledger", "version": "0.15.0"},
        "unit": unit,
        "entries": [
            {
                "release": predicate["release"]["digest"],
                "event": {"class_name": "ZCDpEvent", "rho": "0.25"},
                "covers": "full",
                "unit": unit,
            }
        ],
        "total": {"epsilon": "3.542362", "delta": "0.000001", "deltaConverted": "0.000001"},
        "complete": True,
    }
    predicate["conversion"] = {
        "epsilon": "3.542362",
        "delta": "0.000001",
        "method": "flux-ledger/1",
    }
    return bundle


def test_complete_says_exactly_whether_an_entry_covers_only_part() -> None:
    import copy

    from jsonschema import Draft202012Validator

    schema, example = _statement_schema()
    validator = Draft202012Validator(schema)
    bundle = _bundle_statement(example)
    validator.validate(bundle)
    partial_but_complete = copy.deepcopy(bundle)
    entry = partial_but_complete["predicate"]["ledger"]["entries"][0]
    entry["covers"] = "partial"
    entry["leavesOut"] = ["exact one-way counts"]
    assert list(validator.iter_errors(partial_but_complete))
    partial_but_complete["predicate"]["ledger"]["complete"] = False
    validator.validate(partial_but_complete)
    full_but_incomplete = copy.deepcopy(bundle)
    full_but_incomplete["predicate"]["ledger"]["complete"] = False
    assert list(validator.iter_errors(full_but_incomplete))


def test_a_ledger_needs_formal_dp_and_a_full_cover_has_nothing_left_out() -> None:
    import copy

    from jsonschema import Draft202012Validator

    schema, example = _statement_schema()
    validator = Draft202012Validator(schema)
    bundle = _bundle_statement(example)
    plain = copy.deepcopy(bundle)
    predicate = plain["predicate"]
    predicate["formalDp"] = False
    for key in ("conversion", "mechanisms"):
        del predicate[key]
    del predicate["release"]["privacy"]
    predicate["nonDp"] = {"optIn": "--allow-non-dp-release", "checks": ["minimum cell size"]}
    assert list(validator.iter_errors(plain))
    del predicate["ledger"]
    validator.validate(plain)
    full_with_leaves_out = copy.deepcopy(bundle)
    full_with_leaves_out["predicate"]["ledger"]["entries"][0]["leavesOut"] = ["exact counts"]
    assert list(validator.iter_errors(full_with_leaves_out))
    covered = copy.deepcopy(example)
    covered["predicate"]["release"]["privacy"]["leavesOut"] = ["exact counts"]
    assert list(validator.iter_errors(covered))


def test_a_release_statement_does_not_take_the_bundle_roles() -> None:
    from jsonschema import Draft202012Validator

    schema, example = _statement_schema()
    validator = Draft202012Validator(schema)
    wrong = dict(example)
    wrong["subject"] = [
        {"name": "bundle", "digest": {"sha256": "a" * 64}},
        {"name": "plan", "digest": {"sha256": "b" * 64}},
    ]
    assert example["predicate"]["statementOf"] == "release"
    assert list(validator.iter_errors(wrong))


def test_a_ledger_event_has_the_fields_of_its_class_and_no_others() -> None:
    import copy

    from jsonschema import Draft202012Validator

    schema, example = _statement_schema()
    validator = Draft202012Validator(schema)

    def with_event(event: dict) -> dict:
        bundle = _bundle_statement(example)
        bundle["predicate"]["ledger"]["entries"][0]["event"] = event
        return bundle

    zcdp = {"class_name": "ZCDpEvent", "rho": "0.25"}
    validator.validate(with_event(zcdp))
    assert list(validator.iter_errors(with_event({"class_name": "ZCDpEvent"})))
    assert list(validator.iter_errors(with_event(dict(zcdp, sigma="1"))))
    assert list(validator.iter_errors(with_event({"class_name": "SomethingElse", "rho": "1"})))
    validator.validate(with_event(dict(zcdp, xi="0")))
    composed = {"class_name": "ComposedDpEvent", "events": [zcdp, copy.deepcopy(zcdp)]}
    validator.validate(with_event(composed))
    assert list(validator.iter_errors(with_event({"class_name": "ComposedDpEvent", "events": []})))
    repeated = {"class_name": "SelfComposedDpEvent", "event": composed, "count": "3"}
    validator.validate(with_event(repeated))
    assert list(validator.iter_errors(with_event(dict(repeated, count=3))))
    assert list(validator.iter_errors(with_event(dict(repeated, count="0"))))
    sampled = {
        "class_name": "PoissonSampledDpEvent",
        "sampling_probability": "0.01",
        "event": {"class_name": "GaussianDpEvent", "noise_multiplier": "1.1"},
    }
    validator.validate(with_event(sampled))
    assert list(validator.iter_errors(with_event(dict(sampled, event=zcdp))))
    assert list(validator.iter_errors(with_event(dict(zcdp, rho=0.25))))


def test_a_formal_statement_states_its_cover_and_its_measure_fixes_the_method() -> None:
    import copy

    from jsonschema import Draft202012Validator

    schema, example = _statement_schema()
    validator = Draft202012Validator(schema)
    uncovered = copy.deepcopy(example)
    del uncovered["predicate"]["release"]["privacy"]["covers"]
    assert list(validator.iter_errors(uncovered))

    approximate = copy.deepcopy(example)
    approximate["predicate"]["release"]["privacy"]["measure"] = "approximateDP"
    approximate["predicate"]["release"]["privacy"]["privacyLoss"] = {
        "epsilon": "1",
        "delta": "0",
    }
    approximate["predicate"]["conversion"] = {"epsilon": "1", "delta": "0", "method": "stated"}
    approximate["predicate"]["mechanisms"] = ["laplace"]
    validator.validate(approximate)
    approximate["predicate"]["conversion"]["method"] = "zcdpClosedForm"
    assert list(validator.iter_errors(approximate))

    zero_delta = copy.deepcopy(example)
    zero_delta["predicate"]["conversion"]["delta"] = "0"
    assert list(validator.iter_errors(zero_delta))
    stated_under_zcdp = copy.deepcopy(example)
    stated_under_zcdp["predicate"]["conversion"]["method"] = "stated"
    assert list(validator.iter_errors(stated_under_zcdp))


def test_the_examples_epsilon_is_the_closed_form_rounded_up_to_its_places() -> None:
    from decimal import ROUND_CEILING, Decimal, localcontext

    _, example = _statement_schema()
    conversion = example["predicate"]["conversion"]
    rho = Decimal(example["predicate"]["release"]["privacy"]["privacyLoss"]["rho"])
    delta = Decimal(conversion["delta"])
    with localcontext() as context:
        context.prec = 60
        figure = rho + 2 * (rho * (1 / delta).ln()).sqrt()
        places = len(conversion["epsilon"].split(".")[1])
        rounded = figure.quantize(Decimal(1).scaleb(-places), rounding=ROUND_CEILING)
    assert places == 3
    assert format(rounded, "f") == conversion["epsilon"] == "3.967"


def test_the_bundle_totals_epsilon_is_what_the_ledger_composes() -> None:
    from decimal import ROUND_CEILING, Decimal

    from flux_engine.governance.ledger import Entry, Unit, ZCDpEvent, compose

    unit = Unit("gardener", ("lease",))
    digest = "sha256:" + "c" * 64
    entry = Entry(digest, ZCDpEvent(Decimal("0.25")), "full", unit)
    total = compose([entry], "1e-6", unit)
    assert total.complete is True
    rounded = total.epsilon.quantize(Decimal("0.000001"), rounding=ROUND_CEILING)
    assert format(rounded, "f") == "3.542362"


def _approximate_bundle(example: dict) -> dict:
    bundle = _bundle_statement(example)
    privacy = bundle["predicate"]["release"]["privacy"]
    privacy["measure"] = "approximateDP"
    privacy["privacyLoss"] = {"epsilon": "1", "delta": "0"}
    bundle["predicate"]["conversion"] = {"epsilon": "1", "delta": "0", "method": "stated"}
    bundle["predicate"]["mechanisms"] = ["laplace"]
    return bundle


def test_the_method_follows_the_ledger_and_the_measure() -> None:
    import copy

    from jsonschema import Draft202012Validator

    schema, example = _statement_schema()
    validator = Draft202012Validator(schema)

    def with_method(statement: dict, method: str) -> dict:
        changed = copy.deepcopy(statement)
        changed["predicate"]["conversion"]["method"] = method
        return changed

    bundle = _bundle_statement(example)
    validator.validate(bundle)
    assert list(validator.iter_errors(with_method(bundle, "zcdpClosedForm")))
    assert list(validator.iter_errors(with_method(bundle, "stated")))
    # A release statement that holds a ledger is read the same way.
    release = copy.deepcopy(example)
    release["predicate"]["ledger"] = copy.deepcopy(bundle["predicate"]["ledger"])
    assert list(validator.iter_errors(release))
    release["predicate"]["conversion"] = copy.deepcopy(bundle["predicate"]["conversion"])
    validator.validate(release)
    # Without a ledger the closed form is the only zeroConcentratedDP method.
    validator.validate(example)
    assert list(validator.iter_errors(with_method(example, "flux-ledger/1")))
    # An approximateDP statement is stated, with or without a ledger kept apart.
    approximate = _approximate_bundle(example)
    validator.validate(approximate)
    assert list(validator.iter_errors(with_method(approximate, "flux-ledger/1")))
    assert list(validator.iter_errors(with_method(approximate, "zcdpClosedForm")))


def test_a_ledger_total_delta_is_at_most_one_in_a_million() -> None:
    import copy

    from jsonschema import Draft202012Validator

    schema, example = _statement_schema()
    validator = Draft202012Validator(schema)
    bundle = _bundle_statement(example)

    def with_delta(delta: str) -> dict:
        changed = copy.deepcopy(bundle)
        changed["predicate"]["ledger"]["total"]["delta"] = delta
        return changed

    for allowed in ("0.000001", "0.0000010", "0.0000005", "0.00000000001"):
        validator.validate(with_delta(allowed))
    for refused in ("0.0000011", "0.00001", "0.9", "0.000002"):
        assert list(validator.iter_errors(with_delta(refused))), refused
    approximate = _approximate_bundle(example)
    approximate["predicate"]["ledger"]["total"]["delta"] = "0.9"
    assert list(validator.iter_errors(approximate))


def test_a_loss_epsilon_is_above_zero_and_a_zero_delta_is_written_zero() -> None:
    import copy

    from jsonschema import Draft202012Validator

    schema, example = _statement_schema()
    validator = Draft202012Validator(schema)
    for bad in ("-3", "0", "0.000", "-0.5"):
        changed = copy.deepcopy(example)
        changed["predicate"]["conversion"]["epsilon"] = bad
        assert list(validator.iter_errors(changed)), bad
        bundle = _bundle_statement(example)
        bundle["predicate"]["ledger"]["total"]["epsilon"] = bad
        assert list(validator.iter_errors(bundle)), bad
    for good in ("0.001", "3.967", "10"):
        changed = copy.deepcopy(example)
        changed["predicate"]["conversion"]["epsilon"] = good
        validator.validate(changed)
    approximate = _approximate_bundle(example)
    validator.validate(approximate)
    for bad in ("0.0", "0.00", "00"):
        approximate["predicate"]["conversion"]["delta"] = bad
        assert list(validator.iter_errors(approximate)), bad


def test_a_ledger_name_is_bounded_and_has_no_control_character() -> None:
    import copy

    from jsonschema import Draft202012Validator

    schema, example = _statement_schema()
    validator = Draft202012Validator(schema)
    assert schema["$defs"]["LedgerName"]["maxLength"] == 512
    bundle = _bundle_statement(example)

    def with_name(where: str, field: str, name: str) -> dict:
        changed = copy.deepcopy(bundle)
        ledger = changed["predicate"]["ledger"]
        unit = ledger["unit"] if where == "ledger" else ledger["entries"][0]["unit"]
        if field == "expose":
            unit["expose"] = name
        else:
            unit["relationships"] = [name]
        return changed

    for where in ("ledger", "entry"):
        for field in ("expose", "relationships"):
            validator.validate(with_name(where, field, "x" * 512))
            for bad in ("x" * 513, "", "a\nb", "a\x7fb"):
                assert list(validator.iter_errors(with_name(where, field, bad))), (
                    where,
                    field,
                    bad,
                )


def test_the_statement_copies_the_shared_definitions_of_the_profile_schema() -> None:
    schema, _ = _statement_schema()
    profile = json.loads((SPEC / "profile-1-6.schema.json").read_text(encoding="utf-8"))
    for name in ("Privacy", "PrivacyLoss", "Key", "Name", "Decimal"):
        mine = dict(schema["$defs"][name], description="")
        theirs = dict(profile["$defs"][name], description="")
        assert mine == theirs, name


def test_the_schemas_event_classes_are_the_ledgers() -> None:
    from flux_engine.governance import ledger

    schema, _ = _statement_schema()
    classes = {}
    for branch in schema["$defs"]["Event"]["oneOf"]:
        name = branch["properties"]["class_name"]["const"]
        required = frozenset(branch["required"]) - {"class_name"}
        fields = frozenset(branch["properties"]) - {"class_name"}
        classes[name] = (required, fields - required)
    assert classes == dict(ledger._FIELDS)


def test_the_events_of_the_tests_pass_the_ledgers_reader() -> None:
    from flux_engine.governance.ledger import parse_event

    zcdp = {"class_name": "ZCDpEvent", "rho": "0.25"}
    composed = {"class_name": "ComposedDpEvent", "events": [zcdp, dict(zcdp, xi="0")]}
    for event in (
        zcdp,
        composed,
        {"class_name": "SelfComposedDpEvent", "event": composed, "count": "3"},
        {
            "class_name": "PoissonSampledDpEvent",
            "sampling_probability": "0.01",
            "event": {"class_name": "GaussianDpEvent", "noise_multiplier": "1.1"},
        },
        {"class_name": "EpsilonDeltaDpEvent", "epsilon": "1", "delta": "1e-6"},
    ):
        parse_event(event)
