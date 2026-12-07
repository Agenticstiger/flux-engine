# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Profile format 1-7-0: the schema of the confidentiality block, its example, and the reader's rules.

The schema checks the shape. ``check_confidentiality`` below is an executable reference of the rules
PROFILE-SPEC section 5c gives the reader, so that each rule has an example that breaks it.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.docs.test_spec_schemas import PROFILE_1_6_0_EARLIER_EXAMPLES

pytestmark = pytest.mark.unit

SPEC = Path(__file__).resolve().parents[2] / "docs" / "spec"
SCHEMA_PATH = SPEC / "profile-1-7.schema.json"
EXAMPLE_PATH = SPEC / "profile-1-7-confidentiality-example.json"

Doc = dict[str, Any]

CLASSIFICATION_ORDER = {"public": 0, "internal": 1, "confidential": 2, "restricted": 3}
HIGH_SENSITIVITY = {"confidential", "restricted"}
FAMILY_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9._-]{0,63}$")
UNBINNED = {"quantile/1", "quantiles/1", "distinctCount/1"}
KIND_DOMAIN = {"scale": "number", "shift": "timestamp", "permute": "category"}
_MISSING = object()


def load(path: Path) -> Doc:
    loaded: Doc = json.loads(path.read_text(encoding="utf-8"))
    return loaded


def schema() -> Doc:
    return load(SCHEMA_PATH)


def example() -> Doc:
    return load(EXAMPLE_PATH)


def errors(document: Doc) -> list[Any]:
    from jsonschema import Draft202012Validator

    return list(Draft202012Validator(schema()).iter_errors(document))


# ---------------------------------------------------------------- the reference checker


def escape_token(token: str) -> str:
    return token.replace("~", "~0").replace("/", "~1")


def resolve_pointer(document: Any, pointer: str) -> Any:
    """Resolve an RFC 6901 pointer, or return the sentinel ``_MISSING`` when it reaches nothing."""
    if not pointer.startswith("/") or re.fullmatch(r"(?:[^~]|~[01])*", pointer) is None:
        return _MISSING
    current = document
    for raw in pointer[1:].split("/"):
        token = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(current, dict):
            if token not in current:
                return _MISSING
            current = current[token]
        elif isinstance(current, list):
            if re.fullmatch(r"0|[1-9][0-9]*", token) is None or int(token) >= len(current):
                return _MISSING
            current = current[int(token)]
        else:
            return _MISSING
    return current


def check_confidentiality(doc: Doc) -> list[str]:
    """The reader rules of PROFILE-SPEC 5c. Each problem starts with a rule tag and a location."""
    block = doc.get("confidentiality")
    if block is None:
        return []
    problems: list[str] = []
    if doc.get("_schemaURL") != schema()["$id"]:
        problems.append("block-in-earlier-format: /_schemaURL")
    tables: Doc = doc.get("tables", {})
    block_class: str = block["classification"]
    tier: list[str] = block["tier"]
    entries: Doc = block.get("tables", {})

    def columns_of(table: str) -> Doc:
        found: Doc = tables[table]["columns"]
        return found

    # tables and columns of the block refer to the profile; a table never ranks above the block
    for table, entry in entries.items():
        where = f"/confidentiality/tables/{escape_token(table)}"
        if table not in tables:
            problems.append(f"table-unknown: {where}")
            continue
        own = entry.get("classification")
        if own is not None and CLASSIFICATION_ORDER[own] > CLASSIFICATION_ORDER[block_class]:
            problems.append(f"classification-above-block: {where}/classification")
        for column in entry.get("columns", {}):
            if column not in columns_of(table):
                problems.append(f"column-unknown: {where}/columns/{escape_token(column)}")

    def table_class(table: str) -> str:
        found: str = entries.get(table, {}).get("classification", block_class)
        return found

    def sensitive(table: str, column: str) -> bool:
        if table not in tables or column not in columns_of(table):
            return False
        level = entries.get(table, {}).get("columns", {}).get(column)
        return level in HIGH_SENSITIVITY or table_class(table) in HIGH_SENSITIVITY

    # the tier calls for transforms and coarsening
    perturbed_at = [
        i
        for i, item in enumerate(block.get("sensitiveStatistics", []))
        if item.get("perturbed") is True
    ]
    if "transforms" in block and "distorted" not in tier:
        problems.append("tier-transforms: /confidentiality/transforms")
    if perturbed_at and "distorted" not in tier:
        problems.append(
            f"perturbed-needs-distorted: /confidentiality/sensitiveStatistics/{perturbed_at[0]}/perturbed"
        )
    if "distorted" in tier and not block.get("transforms") and not perturbed_at:
        problems.append("distorted-empty: /confidentiality/tier")
    if ("coarse" in tier) != ("coarsening" in block):
        problems.append("tier-coarsening: /confidentiality/coarsening")

    # transforms
    transforms: list[Doc] = block.get("transforms", [])
    seen: set[tuple[str, str]] = set()
    family_kinds: dict[str, set[str]] = {}
    scaled: set[tuple[str, str]] = set()
    for index, transform in enumerate(transforms):
        where = f"/confidentiality/transforms/{index}"
        table, column, kind = transform["table"], transform["column"], transform["kind"]
        family_kinds.setdefault(transform["family"], set()).add(kind)
        if not FAMILY_PATTERN.fullmatch(transform["family"]):
            problems.append(f"family-name: {where}/family")
        if table not in tables or column not in columns_of(table):
            problems.append(f"transform-unknown-column: {where}")
            continue
        if columns_of(table)[column]["domain"] != KIND_DOMAIN[kind]:
            problems.append(f"transform-kind-domain: {where}/kind")
        if (table, column) in seen:
            problems.append(f"transform-duplicate: {where}")
        seen.add((table, column))
        if not sensitive(table, column):
            problems.append(
                f"transform-not-sensitive: {where} (every column of a family is sensitive)"
            )
        if kind == "scale":
            scaled.add((table, column))
    for family, kinds in family_kinds.items():
        if len(kinds) > 1:
            problems.append(f"family-kinds: /confidentiality/transforms family {family}")
    keys = [(t["table"], t["column"]) for t in transforms]
    if keys != sorted(keys):
        problems.append("transforms-order: /confidentiality/transforms")

    # coarse limits
    coarsening: Doc = block.get("coarsening", {})
    if "coarse" in tier and coarsening:
        max_bins, max_levels = coarsening["maxBins"], coarsening["maxLevels"]

        def check_levels(levels: list[str], where: str) -> None:
            if levels != sorted(set(levels)):
                problems.append(f"level-order: {where}")
            if len(levels) > max_levels + 1 or (len(levels) > max_levels and "other" not in levels):
                problems.append(f"limit-levels: {where}")

        for table, body in tables.items():
            for column, col in body["columns"].items():
                for index, stat in enumerate(col.get("statistics", [])):
                    where = f"/tables/{escape_token(table)}/columns/{escape_token(column)}"
                    where += f"/statistics/{index}"
                    definition = stat.get("definition")
                    if sensitive(table, column):
                        if definition in UNBINNED:
                            problems.append(f"coarse-unbinned: {where}")
                        if definition in ("marginalHistogram/1", "quantile/2"):
                            if len(stat["bins"]) - 1 > max_bins:
                                problems.append(f"limit-bins: {where}")
                        elif definition == "levelHistogram/1":
                            check_levels(stat["levels"], where)
                        elif definition == "support/1":
                            for group in stat["groups"]:
                                check_levels(group.get("support", []), where)
                    grouping = stat.get("groupByBins")
                    if grouping and sensitive(table, grouping["column"]):
                        if len(grouping["bins"]) - 1 > max_bins:
                            problems.append(f"limit-bins: {where}/groupByBins")

        for table, body in tables.items():
            for column, col in body["columns"].items():
                if not sensitive(table, column):
                    continue
                for key, metric in col.get("metrics", {}).items():
                    if metric.get("definition") in UNBINNED:
                        where = f"/tables/{escape_token(table)}/columns/{escape_token(column)}"
                        problems.append(f"coarse-unbinned: {where}/metrics/{escape_token(key)}")
            for kind in ("columnPairs", "cliques"):
                for index, item in enumerate(body.get(kind, [])):
                    members = item["columns"]
                    if len(members) > 1 and all(sensitive(table, name) for name in members):
                        where = f"/tables/{escape_token(table)}/{kind}/{index}"
                        problems.append(f"coarse-multi-column: {where}/columns")

    # sensitive statistics
    listed: list[Doc] = block.get("sensitiveStatistics", [])
    ats = [item["at"] for item in listed]
    if ats != sorted(ats):
        problems.append("statistics-order: /confidentiality/sensitiveStatistics")
    if len(set(ats)) != len(ats):
        problems.append("statistics-duplicate: /confidentiality/sensitiveStatistics")
    covered: dict[str, set[tuple[str, str]]] = {}
    for index, item in enumerate(listed):
        where = f"/confidentiality/sensitiveStatistics/{index}"
        target = resolve_pointer(doc, item["at"])
        if target is _MISSING:
            problems.append(f"at-unresolved: {where}/at")
        elif not isinstance(target, dict) or "definition" not in target:
            problems.append(f"at-not-statistic: {where}/at")
        pairs = [(c["table"], c["column"]) for c in item["columns"]]
        if pairs != sorted(pairs):
            problems.append(f"columns-order: {where}/columns")
        if len(set(pairs)) != len(pairs):
            problems.append(f"columns-duplicate: {where}/columns")
        for pair in pairs:
            if not sensitive(*pair):
                problems.append(f"column-not-sensitive: {where}/columns")
        covered.setdefault(item["at"], set()).update(pairs)
        if "coarse" in tier and len(pairs) > 1:
            problems.append(f"coarse-multi-column: {where}/columns")
        tokens = item["at"][1:].split("/")
        names = [token.replace("~1", "/").replace("~0", "~") for token in tokens]
        into_scaled = (
            len(names) >= 6
            and names[0] == "tables"
            and names[2] == "columns"
            and names[4] in ("statistics", "metrics")
            and (names[1], names[3]) in scaled
        )
        if item.get("perturbed") is True and "distortion" in item:
            problems.append(f"perturbed-with-distortion: {where}/distortion")
        elif into_scaled and "distortion" not in item and item.get("perturbed") is not True:
            problems.append(f"distortion-missing: {where}")
        elif not into_scaled and "distortion" in item:
            problems.append(f"distortion-unexpected: {where}/distortion")

    # every statistic and metric in the own list of a sensitive column has an entry
    for table, body in tables.items():
        for column, col in body["columns"].items():
            if not sensitive(table, column):
                continue
            own = f"/tables/{escape_token(table)}/columns/{escape_token(column)}"
            wanted = [f"{own}/statistics/{i}" for i in range(len(col.get("statistics", [])))]
            wanted += [f"{own}/metrics/{escape_token(key)}" for key in col.get("metrics", {})]
            for at in wanted:
                if (table, column) not in covered.get(at, set()):
                    problems.append(f"statistic-missing-entry: {at}")
    return problems


# ---------------------------------------------------------------- the schema


def test_the_1_7_0_schema_is_valid_and_names_its_own_id_last() -> None:
    from jsonschema import Draft202012Validator

    document = schema()
    Draft202012Validator.check_schema(document)
    assert document["$id"].endswith("/profile/1-7-0/FluxProfile.json")
    assert document["properties"]["_schemaURL"]["enum"][-1] == document["$id"]
    assert document["title"] == "FLUX profile document, format 1-7-0"
    assert "1-0-0 to 1-7-0" in document["description"]
    assert "1-0-0 to 1-7-0" in document["properties"]["_schemaURL"]["description"]


def test_the_confidentiality_example_validates_and_names_1_7_0() -> None:
    document = example()
    assert errors(document) == []
    assert document["_schemaURL"] == schema()["$id"]


def test_earlier_examples_and_the_1_6_0_history_example_still_validate() -> None:
    names = (*PROFILE_1_6_0_EARLIER_EXAMPLES, "profile-1-6-history-example.json")
    assert len(names) == len(set(names))
    for name in names:
        assert errors(load(SPEC / name)) == [], name


def test_the_1_6_0_schema_rejects_the_block() -> None:
    from jsonschema import Draft202012Validator

    previous = load(SPEC / "profile-1-6.schema.json")
    assert list(Draft202012Validator(previous).iter_errors(example()))
    named_1_6 = example()
    named_1_6["_schemaURL"] = previous["$id"]
    messages = [e.message for e in Draft202012Validator(previous).iter_errors(named_1_6)]
    assert any("confidentiality" in message for message in messages)


def test_a_document_without_the_block_is_unchanged_by_the_new_schema() -> None:
    document = example()
    del document["confidentiality"]
    assert errors(document) == []


def test_the_full_tier_alone_needs_neither_transforms_nor_coarsening() -> None:
    document = example()
    document["confidentiality"] = {"classification": "public", "tier": ["full"]}
    assert errors(document) == []
    assert check_confidentiality(document) == []


def test_each_single_tier_needs_only_its_own_key() -> None:
    coarse = example()
    block = coarse["confidentiality"]
    block["tier"] = ["coarse"]
    del block["transforms"]
    for item in block["sensitiveStatistics"]:
        item.pop("perturbed", None)
    assert errors(coarse) == []
    distorted = example()
    block = distorted["confidentiality"]
    block["tier"] = ["distorted"]
    del block["coarsening"]
    assert errors(distorted) == []


def test_the_example_returns_no_problem_from_the_reference_checker() -> None:
    assert check_confidentiality(example()) == []


def test_the_example_uses_all_three_distortion_bands_and_only_on_the_scaled_column() -> None:
    entries = example()["confidentiality"]["sensitiveStatistics"]
    bands = {e["distortion"] for e in entries if "distortion" in e}
    assert bands == {"under2", "2to5", "5andOver"}
    assert all("/columns/amount/" in e["at"] for e in entries if "distortion" in e)


def test_the_example_holds_a_perturbed_entry_with_no_band_on_a_column_that_is_not_scaled() -> None:
    entries = example()["confidentiality"]["sensitiveStatistics"]
    perturbed = [e for e in entries if "perturbed" in e]
    assert [e["at"] for e in perturbed] == [PERTURBED_AT]
    assert all(e["perturbed"] is True and "distortion" not in e for e in perturbed)


def test_the_schema_accepts_perturbed_true() -> None:
    assert errors(example()) == []


def test_a_distorted_tier_with_a_perturbed_entry_and_no_transforms_validates() -> None:
    document = example()
    block = block_of(document)
    block["tier"] = ["distorted"]
    del block["coarsening"]
    del block["transforms"]
    for item in block["sensitiveStatistics"]:
        item.pop("distortion", None)
    assert errors(document) == []
    assert check_confidentiality(document) == []


def test_a_distorted_tier_with_transforms_and_no_perturbed_entry_validates() -> None:
    document = example()
    for item in block_of(document)["sensitiveStatistics"]:
        item.pop("perturbed", None)
    assert errors(document) == []
    assert check_confidentiality(document) == []


def test_a_perturbed_entry_beside_a_scaled_column_needs_no_band() -> None:
    document = example()
    at = AMOUNT_AT_SUM
    entry = entry_for(document, at)
    del entry["distortion"]
    entry["perturbed"] = True
    assert errors(document) == []
    assert check_confidentiality(document) == []


Mutator = Callable[[Doc], None]
SCHEMA_CASES: dict[str, Mutator] = {}


def schema_case(name: str) -> Callable[[Mutator], Mutator]:
    def register(mutator: Mutator) -> Mutator:
        SCHEMA_CASES[name] = mutator
        return mutator

    return register


PERTURBED_AT = "/tables/dues/columns/club/statistics/0"


def block_of(document: Doc) -> Doc:
    block: Doc = document["confidentiality"]
    return block


@schema_case("unknown tier array")
def _unknown_tier(doc: Doc) -> None:
    block_of(doc)["tier"] = ["distorted", "coarse"]


@schema_case("tier with a stray full")
def _full_with_coarse(doc: Doc) -> None:
    block_of(doc)["tier"] = ["full", "coarse"]


@schema_case("empty tier")
def _empty_tier(doc: Doc) -> None:
    block_of(doc)["tier"] = []


@schema_case("tier is not a list")
def _scalar_tier(doc: Doc) -> None:
    block_of(doc)["tier"] = "coarse"


@schema_case("transforms with a tier that is not distorted")
def _transforms_without_distorted(doc: Doc) -> None:
    block_of(doc)["tier"] = ["coarse"]


@schema_case("transforms with the full tier")
def _transforms_with_full(doc: Doc) -> None:
    block_of(doc)["tier"] = ["full"]
    del block_of(doc)["coarsening"]


@schema_case("distorted with neither transforms nor a perturbed entry")
def _distorted_without_transforms(doc: Doc) -> None:
    del block_of(doc)["transforms"]
    for item in block_of(doc)["sensitiveStatistics"]:
        item.pop("perturbed", None)


@schema_case("perturbed false")
def _perturbed_false(doc: Doc) -> None:
    entry_for(doc, PERTURBED_AT)["perturbed"] = False


@schema_case("perturbed as a string")
def _perturbed_string(doc: Doc) -> None:
    entry_for(doc, PERTURBED_AT)["perturbed"] = "yes"


@schema_case("perturbed with a distortion")
def _perturbed_with_band(doc: Doc) -> None:
    entry_for(doc, PERTURBED_AT)["distortion"] = "under2"


@schema_case("perturbed entry in a tier that is not distorted")
def _perturbed_in_coarse(doc: Doc) -> None:
    block = block_of(doc)
    block["tier"] = ["coarse"]
    del block["transforms"]
    for item in block["sensitiveStatistics"]:
        item.pop("distortion", None)


@schema_case("coarsening with a tier that is not coarse")
def _coarsening_without_coarse(doc: Doc) -> None:
    block_of(doc)["tier"] = ["distorted"]


@schema_case("coarse without coarsening")
def _coarse_without_coarsening(doc: Doc) -> None:
    del block_of(doc)["coarsening"]


@schema_case("empty transforms")
def _empty_transforms(doc: Doc) -> None:
    block_of(doc)["transforms"] = []


@schema_case("bad transform kind")
def _bad_kind(doc: Doc) -> None:
    block_of(doc)["transforms"][0]["kind"] = "rotate"


@schema_case("transform without a family")
def _no_family(doc: Doc) -> None:
    del block_of(doc)["transforms"][0]["family"]


@schema_case("family of 65 characters")
def _family_too_long(doc: Doc) -> None:
    block_of(doc)["transforms"][0]["family"] = "a" * 65


@schema_case("family with a space")
def _family_with_space(doc: Doc) -> None:
    block_of(doc)["transforms"][0]["family"] = "dues amounts"


@schema_case("family with a newline")
def _family_with_newline(doc: Doc) -> None:
    block_of(doc)["transforms"][0]["family"] = "dues\namounts"


@schema_case("family starting with a digit")
def _family_digit_first(doc: Doc) -> None:
    block_of(doc)["transforms"][0]["family"] = "1dues"


@schema_case("bad sensitivity value")
def _bad_sensitivity(doc: Doc) -> None:
    block_of(doc)["tables"]["dues"]["columns"]["amount"] = "secret"


@schema_case("empty columns map")
def _empty_columns(doc: Doc) -> None:
    block_of(doc)["tables"]["dues"]["columns"] = {}


@schema_case("bad classification")
def _bad_classification(doc: Doc) -> None:
    block_of(doc)["classification"] = "secret"


@schema_case("bad table classification")
def _bad_table_classification(doc: Doc) -> None:
    block_of(doc)["tables"]["account"]["classification"] = "secret"


@schema_case("missing classification")
def _missing_classification(doc: Doc) -> None:
    del block_of(doc)["classification"]


@schema_case("missing tier")
def _missing_tier(doc: Doc) -> None:
    del block_of(doc)["tier"]


@schema_case("maxBins 0")
def _max_bins_zero(doc: Doc) -> None:
    block_of(doc)["coarsening"]["maxBins"] = 0


@schema_case("maxBins 1001")
def _max_bins_over(doc: Doc) -> None:
    block_of(doc)["coarsening"]["maxBins"] = 1001


@schema_case("maxLevels 0")
def _max_levels_zero(doc: Doc) -> None:
    block_of(doc)["coarsening"]["maxLevels"] = 0


@schema_case("maxLevels 1001")
def _max_levels_over(doc: Doc) -> None:
    block_of(doc)["coarsening"]["maxLevels"] = 1001


@schema_case("maxBins is a string")
def _max_bins_string(doc: Doc) -> None:
    block_of(doc)["coarsening"]["maxBins"] = "4"


@schema_case("missing shareStep")
def _no_share_step(doc: Doc) -> None:
    del block_of(doc)["coarsening"]["shareStep"]


@schema_case("shareStep 0")
def _share_zero(doc: Doc) -> None:
    block_of(doc)["coarsening"]["shareStep"] = "0"


@schema_case("shareStep 1.5")
def _share_over(doc: Doc) -> None:
    block_of(doc)["coarsening"]["shareStep"] = "1.5"


@schema_case("shareStep 0.0")
def _share_zero_point(doc: Doc) -> None:
    block_of(doc)["coarsening"]["shareStep"] = "0.0"


@schema_case("shareStep with a leading zero")
def _share_leading_zero(doc: Doc) -> None:
    block_of(doc)["coarsening"]["shareStep"] = "00.5"


@schema_case("shareStep with an exponent")
def _share_exponent(doc: Doc) -> None:
    block_of(doc)["coarsening"]["shareStep"] = "5e-2"


@schema_case("shareStep with a sign")
def _share_sign(doc: Doc) -> None:
    block_of(doc)["coarsening"]["shareStep"] = "-0.5"


@schema_case("shareStep is a number")
def _share_number(doc: Doc) -> None:
    block_of(doc)["coarsening"]["shareStep"] = 0.5


@schema_case("extra key in the block")
def _extra_block(doc: Doc) -> None:
    block_of(doc)["note"] = "x"


@schema_case("extra key in a table entry")
def _extra_table_entry(doc: Doc) -> None:
    block_of(doc)["tables"]["dues"]["note"] = "x"


@schema_case("extra key in a transform")
def _extra_transform(doc: Doc) -> None:
    block_of(doc)["transforms"][0]["factor"] = "2"


@schema_case("extra key in coarsening")
def _extra_coarsening(doc: Doc) -> None:
    block_of(doc)["coarsening"]["note"] = "x"


@schema_case("extra key in a statistics entry")
def _extra_entry(doc: Doc) -> None:
    block_of(doc)["sensitiveStatistics"][0]["note"] = "x"


@schema_case("extra key in a column reference")
def _extra_column_ref(doc: Doc) -> None:
    block_of(doc)["sensitiveStatistics"][0]["columns"][0]["note"] = "x"


@schema_case("pointer that does not start with a slash")
def _pointer_no_slash(doc: Doc) -> None:
    block_of(doc)["sensitiveStatistics"][0]["at"] = "tables/dues"


@schema_case("empty pointer")
def _pointer_empty(doc: Doc) -> None:
    block_of(doc)["sensitiveStatistics"][0]["at"] = ""


@schema_case("pointer with a bad escape")
def _pointer_bad_escape(doc: Doc) -> None:
    block_of(doc)["sensitiveStatistics"][0]["at"] = "/tables/dues~2"


@schema_case("pointer ending in a bare tilde")
def _pointer_bare_tilde(doc: Doc) -> None:
    block_of(doc)["sensitiveStatistics"][0]["at"] = "/tables/dues~"


@schema_case("entry with no columns")
def _no_columns(doc: Doc) -> None:
    block_of(doc)["sensitiveStatistics"][0]["columns"] = []


@schema_case("entry without columns key")
def _no_columns_key(doc: Doc) -> None:
    del block_of(doc)["sensitiveStatistics"][0]["columns"]


@schema_case("bad distortion")
def _bad_distortion(doc: Doc) -> None:
    block_of(doc)["sensitiveStatistics"][0]["distortion"] = "over5"


@schema_case("empty table name")
def _empty_table_name(doc: Doc) -> None:
    block_of(doc)["tables"][""] = {}


@schema_case("empty column name in a transform")
def _empty_column_name(doc: Doc) -> None:
    block_of(doc)["transforms"][0]["column"] = ""


def test_the_base_document_for_the_schema_cases_is_valid() -> None:
    assert errors(example()) == []


@pytest.mark.parametrize("name", sorted(SCHEMA_CASES))
def test_the_schema_refuses(name: str) -> None:
    document = copy.deepcopy(example())
    SCHEMA_CASES[name](document)
    assert errors(document), name


@pytest.mark.parametrize("step", ["0.05", "0.5", "1", "1.0", "0.001", "1.000"])
def test_the_schema_accepts_a_share_step_above_zero_and_at_most_one(step: str) -> None:
    document = example()
    block_of(document)["coarsening"]["shareStep"] = step
    assert errors(document) == []


@pytest.mark.parametrize("pointer", ["/", "/a~0~1", "/tables/dues/columns/amount/metrics/sum"])
def test_the_schema_accepts_a_pointer_with_valid_escapes(pointer: str) -> None:
    document = example()
    block_of(document)["sensitiveStatistics"][0]["at"] = pointer
    assert errors(document) == []


@pytest.mark.parametrize("classification", ["public", "internal", "confidential", "restricted"])
def test_the_schema_accepts_each_classification(classification: str) -> None:
    document = example()
    block_of(document)["classification"] = classification
    assert errors(document) == []


@pytest.mark.parametrize(
    "level",
    [
        "none",
        "internal",
        "confidential",
        "restricted",
        "pii",
        "phi",
        "cleartext",
        "treated",
        "anonymized",
        "pseudonymized",
        "tokenized",
        "encrypted",
    ],
)
def test_the_schema_accepts_each_sensitivity(level: str) -> None:
    document = example()
    block_of(document)["tables"]["dues"]["columns"]["paid_on"] = level
    assert errors(document) == []


# ---------------------------------------------------------------- the reference checker


def test_pointers_resolve_with_the_two_escapes() -> None:
    document = {
        "a/b": {"definition": "x"},
        "m~n": {"definition": "y"},
        "list": [{"definition": "z"}],
    }
    assert resolve_pointer(document, "/a~1b") == {"definition": "x"}
    assert resolve_pointer(document, "/m~0n") == {"definition": "y"}
    assert resolve_pointer(document, "/list/0") == {"definition": "z"}
    assert resolve_pointer(document, "/list/00") is _MISSING
    assert resolve_pointer(document, "/list/1") is _MISSING
    assert resolve_pointer(document, "/a/b") is _MISSING
    assert resolve_pointer(document, "/m~n") is _MISSING
    assert resolve_pointer(document, "a~1b") is _MISSING


def test_a_table_name_with_a_slash_is_reached_by_an_escaped_pointer() -> None:
    document = example()
    document["tables"]["dues/old"] = document["tables"].pop("dues")
    block = block_of(document)
    block["tables"]["dues/old"] = block["tables"].pop("dues")
    for item in [
        *block["transforms"],
        *[c for e in block["sensitiveStatistics"] for c in e["columns"]],
    ]:
        if "table" in item:
            item["table"] = "dues/old"
    for entry in block["sensitiveStatistics"]:
        entry["at"] = entry["at"].replace("/tables/dues/", "/tables/dues~1old/")
    block["sensitiveStatistics"].sort(key=lambda entry: entry["at"])
    assert errors(document) == []
    assert check_confidentiality(document) == []
    block["sensitiveStatistics"][0]["at"] = block["sensitiveStatistics"][0]["at"].replace("~1", "/")
    assert check_confidentiality(document)


CHECKER_CASES: dict[str, tuple[str, Mutator]] = {}


def checker_case(tag: str) -> Callable[[Mutator], Mutator]:
    def register(mutator: Mutator) -> Mutator:
        CHECKER_CASES[mutator.__name__] = (tag, mutator)
        return mutator

    return register


def dues(doc: Doc) -> Doc:
    found: Doc = doc["tables"]["dues"]["columns"]
    return found


def entry_for(doc: Doc, at: str) -> Doc:
    for item in block_of(doc)["sensitiveStatistics"]:
        if item["at"] == at:
            found: Doc = item
            return found
    raise AssertionError(at)


AMOUNT = "/tables/dues/columns/amount/"
AMOUNT_AT_SUM = AMOUNT + "metrics/sum"


@checker_case("table-unknown")
def table_key_not_in_profile(doc: Doc) -> None:
    block_of(doc)["tables"]["ghost"] = {}


@checker_case("column-unknown")
def column_not_in_table(doc: Doc) -> None:
    block_of(doc)["tables"]["dues"]["columns"]["ghost"] = "none"


@checker_case("classification-above-block")
def table_above_block(doc: Doc) -> None:
    block_of(doc)["tables"]["account"]["classification"] = "restricted"


@checker_case("transform-unknown-column")
def transform_on_missing_column(doc: Doc) -> None:
    block_of(doc)["transforms"][0]["column"] = "ghost"


@checker_case("transform-unknown-column")
def transform_on_missing_table(doc: Doc) -> None:
    block_of(doc)["transforms"][0]["table"] = "ghost"


@checker_case("transform-kind-domain")
def scale_on_a_category(doc: Doc) -> None:
    block_of(doc)["transforms"][0]["kind"] = "permute"


@checker_case("transform-kind-domain")
def shift_on_a_number(doc: Doc) -> None:
    block_of(doc)["transforms"][0]["kind"] = "shift"


@checker_case("transform-duplicate")
def two_transforms_on_one_column(doc: Doc) -> None:
    block_of(doc)["transforms"].insert(1, copy.deepcopy(block_of(doc)["transforms"][0]))


@checker_case("transform-not-sensitive")
def transform_on_a_plain_column(doc: Doc) -> None:
    extra = {"table": "account", "column": "plan", "kind": "permute", "family": "plans"}
    block_of(doc)["transforms"].insert(0, extra)


@checker_case("family-kinds")
def one_family_two_kinds(doc: Doc) -> None:
    block_of(doc)["transforms"][1]["family"] = "dues-amounts"


@checker_case("transforms-order")
def transforms_not_sorted(doc: Doc) -> None:
    block_of(doc)["transforms"].reverse()


@checker_case("tier-transforms")
def transforms_without_distorted(doc: Doc) -> None:
    block_of(doc)["tier"] = ["coarse"]


@checker_case("distorted-empty")
def distorted_without_transforms(doc: Doc) -> None:
    del block_of(doc)["transforms"]
    entry_for(doc, PERTURBED_AT).pop("perturbed")


@checker_case("distorted-empty")
def distorted_with_an_empty_transforms_list(doc: Doc) -> None:
    block_of(doc)["transforms"] = []
    entry_for(doc, PERTURBED_AT).pop("perturbed")


@checker_case("perturbed-needs-distorted")
def perturbed_in_a_coarse_tier(doc: Doc) -> None:
    block = block_of(doc)
    block["tier"] = ["coarse"]
    del block["transforms"]


@checker_case("perturbed-needs-distorted")
def perturbed_in_the_full_tier(doc: Doc) -> None:
    block = block_of(doc)
    block["tier"] = ["full"]
    del block["transforms"]
    del block["coarsening"]


@checker_case("perturbed-with-distortion")
def perturbed_with_a_band(doc: Doc) -> None:
    entry_for(doc, PERTURBED_AT)["distortion"] = "under2"


@checker_case("perturbed-with-distortion")
def perturbed_scaled_entry_with_a_band(doc: Doc) -> None:
    entry = entry_for(doc, AMOUNT + "metrics/sum")
    entry["perturbed"] = True


@checker_case("tier-coarsening")
def coarsening_without_coarse(doc: Doc) -> None:
    block_of(doc)["tier"] = ["distorted"]


@checker_case("tier-coarsening")
def coarse_without_coarsening(doc: Doc) -> None:
    del block_of(doc)["coarsening"]


@checker_case("limit-bins")
def histogram_with_too_many_bins(doc: Doc) -> None:
    dues(doc)["amount"]["statistics"][1]["bins"].append("120")


@checker_case("limit-bins")
def histogram_with_a_tighter_limit(doc: Doc) -> None:
    block_of(doc)["coarsening"]["maxBins"] = 3


@checker_case("limit-bins")
def binned_quantile_with_too_many_bins(doc: Doc) -> None:
    dues(doc)["amount"]["statistics"].append(
        {
            "definition": "quantile/2",
            "level": "0.5",
            "sampleSize": {"min": 100, "max": 999},
            "disclosure": "base",
            "bins": ["20", "30", "40", "60", "80", "100"],
            "groups": [
                {
                    "group": "",
                    "k": 200,
                    "status": "F",
                    "quantileBin": 1,
                    "binBelow": 60,
                    "binThrough": 130,
                }
            ],
        }
    )


@checker_case("limit-bins")
def grouping_by_bins_of_a_sensitive_column(doc: Doc) -> None:
    dues(doc)["club"]["statistics"][0]["groupByBins"] = {
        "column": "amount",
        "bins": ["20", "30", "40", "60", "80", "100"],
    }


@checker_case("limit-levels")
def levels_without_other(doc: Doc) -> None:
    levels = dues(doc)["club"]["statistics"][0]["levels"]
    levels[-1:] = ["west", "other-side", "x"]


@checker_case("limit-levels")
def levels_past_the_limit_with_other(doc: Doc) -> None:
    levels = dues(doc)["club"]["statistics"][0]["levels"]
    levels[-1:] = ["west", "south", "x", "other"]


@checker_case("limit-levels")
def a_tighter_level_limit(doc: Doc) -> None:
    block_of(doc)["coarsening"]["maxLevels"] = 2


@checker_case("limit-levels")
def support_past_the_limit(doc: Doc) -> None:
    dues(doc)["club"]["statistics"].append(
        {
            "definition": "support/1",
            "sampleSize": {"min": 100, "max": 999},
            "disclosure": "base",
            "groups": [{"group": "", "k": 200, "status": "F", "support": ["a", "b", "c", "d"]}],
        }
    )


@checker_case("level-order")
def levels_not_sorted(doc: Doc) -> None:
    levels = dues(doc)["club"]["statistics"][0]["levels"]
    levels[-2:] = [levels[-1], levels[-2]]


@checker_case("level-order")
def level_listed_twice(doc: Doc) -> None:
    levels = dues(doc)["club"]["statistics"][0]["levels"]
    levels.insert(1, levels[0])


@checker_case("block-in-earlier-format")
def block_in_a_document_of_1_6_0(doc: Doc) -> None:
    doc["_schemaURL"] = load(SPEC / "profile-1-6.schema.json")["$id"]


@checker_case("family-name")
def family_of_65_characters(doc: Doc) -> None:
    block_of(doc)["transforms"][0]["family"] = "a" * 65


@checker_case("family-name")
def family_with_a_newline(doc: Doc) -> None:
    block_of(doc)["transforms"][0]["family"] = "dues\namounts"


@checker_case("family-name")
def family_starting_with_a_digit(doc: Doc) -> None:
    block_of(doc)["transforms"][0]["family"] = "1dues"


@checker_case("coarse-unbinned")
def a_quantile_of_a_sensitive_column(doc: Doc) -> None:
    dues(doc)["amount"]["statistics"].append({"definition": "quantile/1", "level": "0.5"})


@checker_case("coarse-unbinned")
def a_quantiles_metric_of_a_sensitive_column(doc: Doc) -> None:
    dues(doc)["amount"].setdefault("metrics", {})["quantiles"] = {"definition": "quantiles/1"}


@checker_case("coarse-unbinned")
def a_distinct_count_of_a_sensitive_column(doc: Doc) -> None:
    dues(doc)["club"].setdefault("metrics", {})["distinctCount"] = {"definition": "distinctCount/1"}


@checker_case("coarse-multi-column")
def a_column_pair_of_two_sensitive_columns(doc: Doc) -> None:
    doc["tables"]["dues"].setdefault("columnPairs", []).append(
        {"columns": ["amount", "club"], "statistics": []}
    )


@checker_case("coarse-multi-column")
def a_clique_of_sensitive_columns(doc: Doc) -> None:
    doc["tables"]["dues"].setdefault("cliques", []).append({"columns": ["amount", "club"]})


@checker_case("classification-above-block")
def block_below_a_table(doc: Doc) -> None:
    block = block_of(doc)
    block["classification"] = "internal"
    block["tables"]["dues"]["classification"] = "confidential"


@checker_case("coarse-multi-column")
def coarse_entry_with_two_columns(doc: Doc) -> None:
    entry_for(doc, AMOUNT + "metrics/sum")["columns"].append({"table": "dues", "column": "club"})


@checker_case("at-unresolved")
def pointer_reaches_nothing(doc: Doc) -> None:
    entry_for(doc, AMOUNT + "metrics/sum")["at"] = AMOUNT + "metrics/total"


@checker_case("at-unresolved")
def pointer_index_out_of_range(doc: Doc) -> None:
    entry_for(doc, AMOUNT + "statistics/1")["at"] = AMOUNT + "statistics/9"


@checker_case("at-not-statistic")
def pointer_reaches_a_column(doc: Doc) -> None:
    entry_for(doc, AMOUNT + "metrics/sum")["at"] = "/tables/dues/columns/amount"


@checker_case("statistics-order")
def entries_not_sorted(doc: Doc) -> None:
    block_of(doc)["sensitiveStatistics"].reverse()


@checker_case("statistics-duplicate")
def entry_listed_twice(doc: Doc) -> None:
    entries = block_of(doc)["sensitiveStatistics"]
    entries.insert(1, copy.deepcopy(entries[0]))


@checker_case("columns-order")
def columns_not_sorted(doc: Doc) -> None:
    entry = entry_for(doc, AMOUNT + "metrics/sum")
    entry["columns"] = [
        {"table": "dues", "column": "club"},
        {"table": "dues", "column": "amount"},
    ]


@checker_case("columns-duplicate")
def column_listed_twice(doc: Doc) -> None:
    entry = entry_for(doc, AMOUNT + "metrics/sum")
    entry["columns"].append(copy.deepcopy(entry["columns"][0]))


@checker_case("column-not-sensitive")
def entry_lists_a_plain_column(doc: Doc) -> None:
    entry_for(doc, AMOUNT + "metrics/sum")["columns"] = [{"table": "account", "column": "plan"}]


@checker_case("column-not-sensitive")
def entry_lists_a_column_of_a_lower_table(doc: Doc) -> None:
    block_of(doc)["tables"]["dues"] = {"classification": "internal"}


@checker_case("distortion-missing")
def scaled_entry_without_a_band(doc: Doc) -> None:
    del entry_for(doc, AMOUNT + "metrics/sum")["distortion"]


@checker_case("distortion-unexpected")
def band_on_a_permuted_column(doc: Doc) -> None:
    entry = entry_for(doc, PERTURBED_AT)
    del entry["perturbed"]
    entry["distortion"] = "under2"


@checker_case("distortion-unexpected")
def band_on_a_shifted_column(doc: Doc) -> None:
    entry_for(doc, "/tables/dues/columns/paid_on/metrics/min")["distortion"] = "under2"


@checker_case("statistic-missing-entry")
def a_statistic_with_no_entry(doc: Doc) -> None:
    block = block_of(doc)
    at = "/tables/dues/columns/club/statistics/0"
    block["sensitiveStatistics"] = [e for e in block["sensitiveStatistics"] if e["at"] != at]


@checker_case("statistic-missing-entry")
def a_metric_with_no_entry(doc: Doc) -> None:
    block = block_of(doc)
    block["sensitiveStatistics"] = [
        e for e in block["sensitiveStatistics"] if e["at"] != AMOUNT + "metrics/nullCount"
    ]


@checker_case("statistic-missing-entry")
def an_entry_that_lists_another_column(doc: Doc) -> None:
    entry = entry_for(doc, "/tables/dues/columns/club/statistics/0")
    entry["columns"] = [{"table": "dues", "column": "amount"}]


@checker_case("statistic-missing-entry")
def a_new_metric_with_no_entry(doc: Doc) -> None:
    dues(doc)["club"]["metrics"] = {
        "count": {
            "definition": "count/1",
            "status": "F",
            "value": 200,
            "sampleSize": {"min": 100, "max": 999},
            "disclosure": "base",
        }
    }


@pytest.mark.parametrize("name", sorted(CHECKER_CASES))
def test_the_reader_refuses(name: str) -> None:
    tag, mutator = CHECKER_CASES[name]
    document = copy.deepcopy(example())
    mutator(document)
    problems = check_confidentiality(document)
    assert any(problem.startswith(f"{tag}:") for problem in problems), (name, problems)


def test_each_reader_rule_has_a_case() -> None:
    tags = {tag for tag, _ in CHECKER_CASES.values()}
    assert tags == {
        "table-unknown",
        "column-unknown",
        "classification-above-block",
        "transform-unknown-column",
        "transform-kind-domain",
        "transform-duplicate",
        "transform-not-sensitive",
        "family-kinds",
        "family-name",
        "coarse-unbinned",
        "transforms-order",
        "tier-transforms",
        "tier-coarsening",
        "limit-bins",
        "limit-levels",
        "level-order",
        "block-in-earlier-format",
        "coarse-multi-column",
        "at-unresolved",
        "at-not-statistic",
        "statistics-order",
        "statistics-duplicate",
        "columns-order",
        "columns-duplicate",
        "column-not-sensitive",
        "distortion-missing",
        "distortion-unexpected",
        "statistic-missing-entry",
        "perturbed-needs-distorted",
        "perturbed-with-distortion",
        "distorted-empty",
    }


def test_a_column_is_sensitive_by_its_own_level_or_by_its_table() -> None:
    document = example()
    # paid_on is internal, in a table that inherits confidential: it is sensitive through the table
    assert any("paid_on" in e["at"] for e in block_of(document)["sensitiveStatistics"])
    # account is internal, so plan is not sensitive and needs no entry
    assert not any("/account/" in e["at"] for e in block_of(document)["sensitiveStatistics"])
    # an own level of confidential makes a column sensitive in a table that is internal
    block_of(document)["tables"]["account"]["columns"] = {"plan": "confidential"}
    assert any(p.startswith("statistic-missing-entry:") for p in check_confidentiality(document))


def test_a_coarse_limit_is_not_checked_when_the_tier_is_not_coarse() -> None:
    document = example()
    block = block_of(document)
    block["tier"] = ["distorted"]
    del block["coarsening"]
    dues(document)["amount"]["statistics"][1]["bins"].extend(["120", "140"])
    assert check_confidentiality(document) == []
    entry_for(document, AMOUNT + "metrics/sum")["columns"].append(
        {"table": "dues", "column": "club"}
    )
    assert check_confidentiality(document) == []


def test_a_document_without_the_block_has_nothing_to_check() -> None:
    document = example()
    del document["confidentiality"]
    assert check_confidentiality(document) == []
