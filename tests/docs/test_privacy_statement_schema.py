# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The privacy statement's schema and its reader in flux_stats agree, so the two cannot drift.

Every statement the builder writes validates against ``docs/spec/privacy-statement-1-0.schema.json``.
Each structural mutation of a valid statement is refused by the schema and by the hand-written reader
(one finding that names the shape), and each semantic mutation, which the schema cannot express, is valid
under the schema and refused by the reader by its rule's name.

The subject rule of the specification is that a release statement holds the profile always and the release
record exactly when the release is formal; a statement without a guarantee holds the profile alone. The
schema file still says two subjects, so these tests read an amended copy of it in memory and the schema
file is brought up to the rule beside the specification.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from flux_stats.privacy_statement import (
    NonDp,
    build_release_statement,
    check,
    jcs_bytes,
    statement_bytes,
)

pytestmark = pytest.mark.unit

SPEC = Path(__file__).resolve().parents[2] / "docs" / "spec"
SCHEMA: Dict[str, Any] = json.loads((SPEC / "privacy-statement-1-0.schema.json").read_text("utf-8"))
EXAMPLE: Dict[str, Any] = json.loads(
    (SPEC / "privacy-statement-1-0-example.json").read_text("utf-8")
)
URL = "https://agenticstiger.github.io/flux/engine/spec/profile/{}/FluxProfile.json"
RECORD = b"the owner's record"


def _amended() -> Dict[str, Any]:
    # This in-memory amendment goes when the spec's subject amendment lands in the schema file.
    """The schema with the amended subject rule: the record is held exactly when the release is formal."""
    schema = copy.deepcopy(SCHEMA)
    schema["properties"]["subject"]["minItems"] = 1
    release_rule = schema["allOf"][0]
    release_rule["if"]["required"] = ["predicate"]
    release_rule["if"]["properties"]["predicate"]["required"] = ["statementOf", "formalDp"]
    release_rule["if"]["properties"]["predicate"]["properties"]["formalDp"] = {"const": True}
    release_rule["then"]["properties"]["subject"]["allOf"] = [
        {"contains": {"properties": {"name": {"const": "profile"}}, "required": ["name"]}},
        {"contains": {"properties": {"name": {"const": "releaseRecord"}}, "required": ["name"]}},
    ]
    schema["allOf"].append(
        {
            "if": {
                "required": ["predicate"],
                "properties": {
                    "predicate": {
                        "required": ["statementOf", "formalDp"],
                        "properties": {
                            "statementOf": {"const": "release"},
                            "formalDp": {"const": False},
                        },
                    }
                },
            },
            "then": {
                "properties": {
                    "subject": {
                        "maxItems": 1,
                        "contains": {
                            "properties": {"name": {"const": "profile"}},
                            "required": ["name"],
                        },
                    }
                }
            },
        }
    )
    return schema


AMENDED = _amended()
VALIDATOR = Draft202012Validator(AMENDED, format_checker=FormatChecker())


def _profile(covers: str = "full") -> bytes:
    document = json.loads((SPEC / "profile-1-5-history-example.json").read_text("utf-8"))
    document["_schemaURL"] = URL.format("1-6-0")
    document["privacy"]["covers"] = covers
    if covers == "partial":
        document["privacy"]["leavesOut"] = ["an exact one-way count"]
    return json.dumps(document).encode("utf-8")


def _formal(profile: bytes) -> Dict[str, Any]:
    return build_release_statement(
        profile=profile,
        release_record=RECORD,
        producer=("fluid profile", "0.45.0"),
        issued_at="2026-12-02T09:30:00Z",
        formal_dp=True,
    )


def _non_dp() -> Dict[str, Any]:
    return build_release_statement(
        profile=(SPEC / "profile-example.json").read_bytes(),
        release_record=None,
        producer=("fluid profile", "0.45.0"),
        issued_at="2026-12-02T09:30:00Z",
        formal_dp=False,
        non_dp=NonDp("--allow-non-dp-release", ["exact-match scan"]),
    )


def _with_ledger() -> Dict[str, Any]:
    statement = _formal(_profile())
    predicate = statement["predicate"]
    unit = {"expose": "member", "relationships": ["card_version"]}
    predicate["ledger"] = {
        "version": "flux-ledger/1",
        "accountant": {"name": "flux-engine", "version": "0.46.0"},
        "unit": unit,
        "entries": [
            {
                "release": predicate["release"]["digest"],
                "event": {"class_name": "ZCDpEvent", "rho": "1.5"},
                "covers": "full",
                "unit": unit,
            }
        ],
        "total": {"epsilon": "10.605", "delta": "0.000001", "deltaConverted": "0.000001"},
        "complete": True,
    }
    predicate["conversion"] = {"epsilon": "10.605", "delta": "0.000001", "method": "flux-ledger/1"}
    return statement


def _errors(statement: Dict[str, Any]) -> List[str]:
    return [error.message for error in VALIDATOR.iter_errors(statement)]


def _names(statement: Dict[str, Any]) -> List[str]:
    """The reader's findings for a statement, given the profile and the record it was built from."""
    predicate = statement.get("predicate", {})
    formal = isinstance(predicate, dict) and predicate.get("formalDp") is True
    release = statement["predicate"]["release"] if formal else {}
    partial = (
        isinstance(release.get("privacy"), dict) and release["privacy"].get("covers") == "partial"
    )
    findings = check(
        json.dumps(statement).encode("utf-8"),
        profile=(
            _profile("partial" if partial else "full")
            if formal
            else (SPEC / "profile-example.json").read_bytes()
        ),
        release_record=RECORD if formal and predicate.get("statementOf") == "release" else None,
        bundle_digest="11" * 32 if predicate.get("statementOf") == "bundle" else None,
        pinned_profile_digest=(
            predicate["release"]["digest"] if predicate.get("statementOf") == "bundle" else None
        ),
        plan_digest="22" * 32 if predicate.get("statementOf") == "bundle" else None,
    )
    return sorted({finding.name for finding in findings})


def test_the_schema_file_and_the_amended_copy_are_schemas() -> None:
    Draft202012Validator.check_schema(SCHEMA)
    Draft202012Validator.check_schema(AMENDED)


def test_the_example_validates_and_its_reader_passes_it_but_for_the_policy() -> None:
    assert not list(
        Draft202012Validator(SCHEMA, format_checker=FormatChecker()).iter_errors(EXAMPLE)
    )
    assert not _errors(EXAMPLE)
    assert sorted(finding.name for finding in check(json.dumps(EXAMPLE).encode("utf-8"))) == [
        "policy-unchecked",
        "profile-unchecked",
        "release-record-unchecked",
    ]


@pytest.mark.parametrize(
    "label, make",
    [
        ("full cover", lambda: _formal(_profile())),
        ("partial cover", lambda: _formal(_profile("partial"))),
        ("without a guarantee", _non_dp),
        ("with a ledger", _with_ledger),
    ],
)
def test_every_statement_the_builder_writes_validates_against_the_schema(
    label: str, make: Callable[[], Dict[str, Any]]
) -> None:
    statement = make()
    assert not _errors(statement), label
    assert not [name for name in _names(statement) if name != "ledger-unchecked"], label
    # The bytes written are the JSON that was validated.
    assert json.loads(statement_bytes(statement)) == statement
    assert jcs_bytes(statement) == statement_bytes(statement)


def _set(path: List[Any], value: Any) -> Callable[[Dict[str, Any]], None]:
    def change(statement: Dict[str, Any]) -> None:
        node: Any = statement
        for step in path[:-1]:
            node = node[step]
        node[path[-1]] = value

    return change


def _drop(path: List[Any]) -> Callable[[Dict[str, Any]], None]:
    def change(statement: Dict[str, Any]) -> None:
        node: Any = statement
        for step in path[:-1]:
            node = node[step]
        del node[path[-1]]

    return change


P = "predicate"
R = [P, "release"]
L = [P, "ledger"]
ENTRY = L + ["entries", 0]
Row = Tuple[str, Callable[[], Dict[str, Any]], Callable[[Dict[str, Any]], None], bool, str]
DIGEST = "sha256:" + "0" * 64

#: label, base, mutation, whether the schema refuses it, and the reader's finding for it.
ROWS: List[Row] = [
    # Structure: the schema and the reader both refuse.
    ("unknown key", lambda: _formal(_profile()), _set([P, "extra"], 1), True, "schema"),
    ("missing producer", lambda: _formal(_profile()), _drop([P, "producer"]), True, "schema"),
    (
        "type",
        lambda: _formal(_profile()),
        _set(["_type"], "https://in-toto.io/Statement/v0.1"),
        True,
        "predicate-type",
    ),
    (
        "predicateType",
        lambda: _formal(_profile()),
        _set(["predicateType"], "https://example.test/x"),
        True,
        "predicate-type",
    ),
    (
        "formalDp as text",
        lambda: _formal(_profile()),
        _set([P, "formalDp"], "true"),
        True,
        "schema",
    ),
    ("statementOf", lambda: _formal(_profile()), _set([P, "statementOf"], "other"), True, "schema"),
    (
        "issuedAt offset",
        lambda: _formal(_profile()),
        _set([P, "issuedAt"], "2026-12-02T09:30:00+00:00"),
        True,
        "schema",
    ),
    (
        "issuedAt fraction",
        lambda: _formal(_profile()),
        _set([P, "issuedAt"], "2026-12-02T09:30:00.5Z"),
        True,
        "schema",
    ),
    (
        "issuedAt hour 24",
        lambda: _formal(_profile()),
        _set([P, "issuedAt"], "2026-12-02T24:00:00Z"),
        True,
        "schema",
    ),
    (
        "digest upper case",
        lambda: _formal(_profile()),
        _set(R + ["digest"], "sha256:" + "A" * 64),
        True,
        "schema",
    ),
    (
        "digest too short",
        lambda: _formal(_profile()),
        _set(R + ["digest"], "sha256:" + "a" * 63),
        True,
        "schema",
    ),
    (
        "profileFormat",
        lambda: _formal(_profile()),
        _set(R + ["profileFormat"], "1.6.0"),
        True,
        "schema",
    ),
    (
        "exponent in a conversion",
        lambda: _formal(_profile()),
        _set([P, "conversion", "epsilon"], "1e1"),
        True,
        "schema",
    ),
    (
        "zero epsilon",
        lambda: _formal(_profile()),
        _set([P, "conversion", "epsilon"], "0.0"),
        True,
        "schema",
    ),
    (
        "delta of one",
        lambda: _formal(_profile()),
        _set([P, "conversion", "delta"], "1"),
        True,
        "schema",
    ),
    (
        "delta 0 under a closed form",
        lambda: _formal(_profile()),
        _set([P, "conversion", "delta"], "0"),
        True,
        "schema",
    ),
    (
        "method name",
        lambda: _formal(_profile()),
        _set([P, "conversion", "method"], "other"),
        True,
        "schema",
    ),
    (
        "method stated under zcdp",
        lambda: _formal(_profile()),
        _set([P, "conversion", "method"], "stated"),
        True,
        "method",
    ),
    (
        "method ledger without a ledger",
        lambda: _formal(_profile()),
        _set([P, "conversion", "method"], "flux-ledger/1"),
        True,
        "method",
    ),
    ("no mechanisms", lambda: _formal(_profile()), _set([P, "mechanisms"], []), True, "schema"),
    (
        "mechanism name",
        lambda: _formal(_profile()),
        _set([P, "mechanisms"], ["uniform"]),
        True,
        "schema",
    ),
    ("empty text", lambda: _formal(_profile()), _set([P, "producer", "name"], ""), True, "schema"),
    (
        "control character",
        lambda: _formal(_profile()),
        _set([P, "producer", "name"], "a\u0085b"),
        True,
        "schema",
    ),
    (
        "text of 257",
        lambda: _formal(_profile()),
        _set([P, "producer", "version"], "v" * 257),
        True,
        "bound",
    ),
    ("subject uri", lambda: _formal(_profile()), _set(["subject", 0, "uri"], "x"), True, "schema"),
    (
        "subject digest algorithm",
        lambda: _formal(_profile()),
        _set(["subject", 0, "digest"], {"sha512": "a" * 64}),
        True,
        "schema",
    ),
    (
        "subject role",
        lambda: _formal(_profile()),
        _set(["subject", 0, "name"], "other"),
        True,
        "schema",
    ),
    (
        "record missing from a formal release",
        lambda: _formal(_profile()),
        _drop(["subject", 1]),
        True,
        "subjects",
    ),
    (
        "record on a release without a guarantee",
        _non_dp,
        _set(["subject"], _formal(_profile())["subject"]),
        True,
        "subjects",
    ),
    (
        "bundle subjects on a release statement",
        lambda: _formal(_profile()),
        _set(["subject", 1, "name"], "bundle"),
        True,
        "subjects",
    ),
    (
        "covers value",
        lambda: _formal(_profile()),
        _set(R + ["privacy", "covers"], "most"),
        True,
        "schema",
    ),
    (
        "covers missing",
        lambda: _formal(_profile()),
        _drop(R + ["privacy", "covers"]),
        True,
        "cover",
    ),
    (
        "partial without leavesOut",
        lambda: _formal(_profile()),
        _set(R + ["privacy", "covers"], "partial"),
        True,
        "schema",
    ),
    (
        "full with leavesOut",
        lambda: _formal(_profile()),
        _set(R + ["privacy", "leavesOut"], ["x"]),
        True,
        "schema",
    ),
    (
        "records with a space",
        lambda: _formal(_profile()),
        _set(R + ["privacy", "records"], "a b"),
        True,
        "schema",
    ),
    (
        "maxChildren 0",
        lambda: _formal(_profile()),
        _set(R + ["privacy", "privacyUnit", "follows", 0, "maxChildren"], 0),
        True,
        "bound",
    ),
    (
        "maxChildren past 2^53-1",
        lambda: _formal(_profile()),
        _set(R + ["privacy", "privacyUnit", "follows", 0, "maxChildren"], 2**53),
        True,
        "bound",
    ),
    (
        "loss of two forms",
        lambda: _formal(_profile()),
        _set(R + ["privacy", "privacyLoss"], {"rho": "1", "epsilon": "1"}),
        True,
        "schema",
    ),
    (
        "measure name",
        lambda: _formal(_profile()),
        _set(R + ["privacy", "measure"], "pureDP"),
        True,
        "schema",
    ),
    ("formal without privacy", lambda: _formal(_profile()), _drop(R + ["privacy"]), True, "schema"),
    (
        "formal without conversion",
        lambda: _formal(_profile()),
        _drop([P, "conversion"]),
        True,
        "schema",
    ),
    (
        "formal with nonDp",
        lambda: _formal(_profile()),
        _set([P, "nonDp"], {"optIn": "x", "checks": ["c"]}),
        True,
        "non-dp",
    ),
    (
        "audit passesWhen",
        lambda: _formal(_profile()),
        _set(
            [P, "audits"],
            [
                {
                    "name": "a",
                    "tool": {"name": "t", "version": "1"},
                    "metric": "m",
                    "value": "0",
                    "threshold": "0",
                    "passesWhen": "equal",
                    "result": "passed",
                }
            ],
        ),
        True,
        "schema",
    ),
    (
        "policy result",
        lambda: _formal(_profile()),
        _set([P, "policy"], {"contract": DIGEST, "block": DIGEST, "result": "unmet"}),
        True,
        "schema",
    ),
    ("non-dp without nonDp", _non_dp, _drop([P, "nonDp"]), True, "non-dp"),
    (
        "non-dp with a conversion",
        _non_dp,
        _set([P, "conversion"], {"epsilon": "1", "delta": "0", "method": "stated"}),
        True,
        "non-dp",
    ),
    ("non-dp with mechanisms", _non_dp, _set([P, "mechanisms"], ["gaussian"]), True, "non-dp"),
    ("non-dp with no checks", _non_dp, _set([P, "nonDp", "checks"], []), True, "schema"),
    (
        "non-dp with a repeated check",
        _non_dp,
        _set([P, "nonDp", "checks"], ["a", "a"]),
        True,
        "order",
    ),
    (
        "repeated mechanism",
        lambda: _formal(_profile()),
        _set([P, "mechanisms"], ["gaussian", "gaussian"]),
        True,
        "order",
    ),
    ("bundle without a ledger", lambda: _bundle(), _drop(L), True, "schema"),
    (
        "ledger event class",
        _with_ledger,
        _set(ENTRY + ["event", "class_name"], "Other"),
        True,
        "schema",
    ),
    (
        "ledger event extra field",
        _with_ledger,
        _set(ENTRY + ["event", "sigma"], "1"),
        True,
        "schema",
    ),
    (
        "ledger count as a number",
        _with_ledger,
        _set(
            ENTRY + ["event"],
            {
                "class_name": "SelfComposedDpEvent",
                "event": {"class_name": "ZCDpEvent", "rho": "1"},
                "count": 2,
            },
        ),
        True,
        "schema",
    ),
    (
        "ledger decimal with a sign",
        _with_ledger,
        _set(ENTRY + ["event", "rho"], "-1"),
        True,
        "schema",
    ),
    ("ledger version", _with_ledger, _set(L + ["version"], "flux-ledger/2"), True, "schema"),
    (
        "ledger total delta above the bound",
        _with_ledger,
        _set(L + ["total", "delta"], "0.00001"),
        True,
        "schema",
    ),
    ("ledger total without epsilon", _with_ledger, _drop(L + ["total", "epsilon"]), True, "schema"),
    ("ledger entry without a unit", _with_ledger, _drop(ENTRY + ["unit"]), True, "schema"),
    (
        "ledger partial entry without leavesOut",
        _with_ledger,
        _set(ENTRY + ["covers"], "partial"),
        True,
        "schema",
    ),
    ("ledger groupSize 0", _with_ledger, _set(ENTRY + ["groupSize"], 0), True, "bound"),
    # Semantics: the schema cannot say it, and the reader names the rule.
    (
        "digest of another profile",
        lambda: _formal(_profile()),
        _set(R + ["digest"], DIGEST),
        False,
        "release-digest",
    ),
    (
        "conversion below the closed form",
        lambda: _formal(_profile()),
        _set([P, "conversion", "epsilon"], "10.6"),
        False,
        "conversion-epsilon",
    ),
    (
        "conversion delta above the bound",
        lambda: _formal(_profile()),
        _set([P, "conversion", "delta"], "0.00001"),
        False,
        "conversion-delta",
    ),
    (
        "loss of zero",
        lambda: _formal(_profile()),
        _set(R + ["privacy", "privacyLoss", "rho"], "0"),
        False,
        "measure",
    ),
    (
        "loss in the other measure",
        lambda: _formal(_profile()),
        _set(R + ["privacy", "privacyLoss"], {"epsilon": "1", "delta": "0.1"}),
        False,
        "measure",
    ),
    (
        "mechanisms out of order",
        lambda: _formal(_profile()),
        _set([P, "mechanisms"], ["laplace", "gaussian"]),
        False,
        "order",
    ),
    (
        "audit result disagrees",
        lambda: _formal(_profile()),
        _set(
            [P, "audits"],
            [
                {
                    "name": "a",
                    "tool": {"name": "t", "version": "1"},
                    "metric": "m",
                    "value": "3",
                    "threshold": "1",
                    "passesWhen": "atMost",
                    "result": "passed",
                }
            ],
        ),
        False,
        "audit-result",
    ),
    (
        "ledger entry of another release",
        _with_ledger,
        _set(ENTRY + ["release"], DIGEST),
        False,
        "ledger-release",
    ),
    (
        "ledger complete is wrong",
        _with_ledger,
        _set(L + ["complete"], False),
        True,
        "ledger-complete",
    ),
    (
        "ledger unit is not the privacy unit's",
        _with_ledger,
        _set(L + ["unit", "expose"], "other"),
        False,
        "ledger-unit",
    ),
    (
        "ledger event of another rho",
        _with_ledger,
        _set(ENTRY + ["event", "rho"], "1.4"),
        False,
        "ledger-event",
    ),
    (
        "ledger groupSize on the release's entry",
        _with_ledger,
        _set(ENTRY + ["groupSize"], 2),
        False,
        "ledger-group-size",
    ),
    (
        "conversion not the ledger's total",
        _with_ledger,
        _set([P, "conversion", "epsilon"], "11"),
        False,
        "method",
    ),
]


def _bundle() -> Dict[str, Any]:
    statement = _with_ledger()
    statement["predicate"]["statementOf"] = "bundle"
    statement["subject"] = [
        {"name": "bundle", "digest": {"sha256": "11" * 32}},
        {"name": "plan", "digest": {"sha256": "22" * 32}},
    ]
    return statement


@pytest.mark.parametrize("row", ROWS, ids=[row[0] for row in ROWS])
def test_the_schema_and_the_reader_refuse_the_same_structure(row: Row) -> None:
    label, base, change, schema_refuses, finding = row
    statement = base()
    change(statement)
    assert bool(_errors(statement)) is schema_refuses, (label, _errors(statement)[:2])
    assert finding in _names(statement), (label, _names(statement))


def test_a_statement_the_schema_refuses_is_never_passed_by_the_reader() -> None:
    refused = [row for row in ROWS if row[3]]
    assert len(refused) > 50
    for label, base, change, _schema_refuses, _finding in refused:
        statement = base()
        change(statement)
        assert _names(statement), label


def test_the_reader_is_stricter_where_json_schema_reads_a_float_as_an_integer() -> None:
    statement = _formal(_profile())
    text = json.dumps(statement).replace('"maxChildren": 4', '"maxChildren": 4.0')
    assert not _errors(json.loads(text))
    assert [finding.name for finding in check(text.encode("utf-8"))] == ["schema"]


def test_every_check_of_a_row_holds_for_a_statement_with_a_valid_base() -> None:
    for make in (lambda: _formal(_profile()), _non_dp, _with_ledger, _bundle):
        statement = make()
        assert not _errors(statement)
        assert not [name for name in _names(statement) if name != "ledger-unchecked"]


def test_the_reader_is_stricter_where_a_python_pattern_ends_before_a_newline() -> None:
    """A pattern with ``$`` matches before a trailing newline in Python, so jsonschema accepts what the
    specification's anchored-at-both-ends rule refuses; the reader refuses it, and so must any other.
    """
    for path, value in (
        (R + ["digest"], "sha256:" + "0" * 64 + "\n"),
        (R + ["profileFormat"], "1-6-0\n"),
        ([P, "issuedAt"], "2026-12-02T09:30:00Z\n"),
    ):
        statement = _formal(_profile())
        _set(path, value)(statement)
        assert not _errors(statement)
        assert "schema" in _names(statement)
