# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The privacy statement reader and builder: docs/spec/PRIVACY-STATEMENT-SPEC.md, format 1-0-0.

Four kinds of assertion. The RFC 8785 serialiser writes the bytes the engine's ``rfc8785`` writes. A
statement built from a profile passes the reader that checks it, for a release under each measure and for
one without a guarantee. Each refusal of the builder carries its event. And each rule of section 5, broken
once in a valid statement, gives its named finding, while the valid statement gives none.
"""

from __future__ import annotations

import copy
import json
import unicodedata
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import pytest

from flux_stats import privacy_statement
from flux_stats.privacy_statement import (
    MAX_STATEMENT_BYTES,
    PREDICATE_TYPE,
    Finding,
    LedgerHooks,
    NonDp,
    StatementRefused,
    _profile_digest,
    _sha256,
    build_release_statement,
    check,
    jcs_bytes,
    notes,
    statement_bytes,
)

pytestmark = pytest.mark.unit


def _repository() -> Path:
    for parent in Path(__file__).resolve().parents:
        if (parent / "docs" / "spec" / "PRIVACY-STATEMENT-SPEC.md").is_file():
            return parent
    raise RuntimeError("these tests read docs/spec from the flux-engine checkout around them")


ROOT = _repository()
SPEC = ROOT / "docs" / "spec"
EXAMPLE = (SPEC / "privacy-statement-1-0-example.json").read_bytes()

PROFILE_URL = "https://agenticstiger.github.io/flux/engine/spec/profile/{}/FluxProfile.json"
ISSUED = "2026-12-02T09:30:00Z"
PRODUCER = ("fluid profile", "0.45.0")
RECORD = b"the owner's record of the release, as written"
POLICY = ("sha256:" + "ab" * 32, "sha256:" + "cd" * 32)  # contract digest, policy block digest


def _profile_1_6(covers: str = "full", *, leaves_out: Sequence[str] = ()) -> Dict[str, Any]:
    """A 1-6-0 profile: the 1-5-0 history example with the 1-6-0 URL and a stated cover."""
    document: Dict[str, Any] = json.loads(
        (SPEC / "profile-1-5-history-example.json").read_text("utf-8")
    )
    document["_schemaURL"] = PROFILE_URL.format("1-6-0")
    document["privacy"]["records"] = "cards/2026"
    document["privacy"]["covers"] = covers
    if covers == "partial":
        document["privacy"]["leavesOut"] = list(leaves_out) or ["an exact one-way count"]
    return document


def _bytes(document: Dict[str, Any]) -> bytes:
    return json.dumps(document, indent=2).encode("utf-8")


FORMAL = _bytes(_profile_1_6())
PARTIAL = _bytes(_profile_1_6("partial", leaves_out=["an exact one-way count", "a first date"]))
OUTPUT_CHECKED = (SPEC / "profile-example.json").read_bytes()
AUDIT = {
    "name": "exactMatch",
    "tool": {"name": "fluid profile audit", "version": "0.45.0"},
    "metric": "share of generated rows equal to a record",
    "value": "0",
    "threshold": "0",
    "passesWhen": "atMost",
}


def _formal(profile: bytes = FORMAL, **extra: Any) -> Dict[str, Any]:
    return build_release_statement(
        profile=profile,
        release_record=RECORD,
        producer=PRODUCER,
        issued_at=ISSUED,
        formal_dp=True,
        **extra,
    )


def _non_dp(**extra: Any) -> Dict[str, Any]:
    arguments: Dict[str, Any] = {
        "non_dp": NonDp(
            "--allow-non-dp-release", ["distance to nearest record", "exact-match scan"]
        )
    }
    arguments.update(extra)
    return build_release_statement(
        profile=OUTPUT_CHECKED,
        release_record=None,
        producer=PRODUCER,
        issued_at=ISSUED,
        formal_dp=False,
        **arguments,
    )


def _names(findings: Sequence[Finding]) -> List[str]:
    return sorted({finding.name for finding in findings})


def _check(statement: Dict[str, Any], **given: Any) -> Tuple[Finding, ...]:
    """Check with every artefact the statement names supplied, unless the test says otherwise."""
    predicate = statement["predicate"]
    supplied: Dict[str, Any] = {}
    if predicate.get("statementOf") == "release":
        supplied["profile"] = FORMAL if predicate.get("formalDp") else OUTPUT_CHECKED
        supplied["release_record"] = RECORD if predicate.get("formalDp") else None
    else:
        supplied["profile"] = FORMAL
        supplied["bundle_digest"] = "11" * 32
        supplied["plan_digest"] = "22" * 32
        supplied["pinned_profile_digest"] = predicate["release"]["digest"]
    supplied.update(given)
    return check(statement_bytes(statement), **supplied)


# ---------------------------------------------------------------------------
# RFC 8785
# ---------------------------------------------------------------------------


def test_the_serialiser_sorts_keys_by_utf16_code_units_and_escapes_as_rfc8785_says() -> None:
    # U+1F600 is the surrogate pair D83D DE00 in UTF-16, which sorts before U+FFFF, though not by code point.
    document = {"￿": 1, "\U0001f600": 2, "b": [True, False, None, -7], "a": "x"}
    assert jcs_bytes(document) == (
        '{"a":"x","b":[true,false,null,-7],"\U0001f600":2,"￿":1}'.encode("utf-8")
    )
    text = 'q"\\\b\f\n\r\t\x01\x1f\x7f é'
    assert jcs_bytes(text) == ('"q\\"\\\\\\b\\f\\n\\r\\t\\u0001\\u001f\x7f é"').encode("utf-8")


@pytest.mark.parametrize(
    "value", [1.5, 2**53, -(2**53), "\ud800", {1: 2}, b"x", {"k": {1, 2}}], ids=repr
)
def test_the_serialiser_refuses_what_has_no_canonical_spelling(value: Any) -> None:
    with pytest.raises(ValueError):
        jcs_bytes(value)


def test_the_serialiser_keeps_the_edges_of_the_integer_range() -> None:
    assert jcs_bytes([2**53 - 1, -(2**53 - 1), 0]) == b"[9007199254740991,-9007199254740991,0]"


def _corpus() -> List[Any]:
    return [
        {"\U0001f600": 1, "￿": 2, "": 3, "\U00010000": 4, "z": 5, "": 6},
        ["  ", "\x00\x08\x0b\x0c\x1f", "\x7f\x80\x9f", 'a"b\\c/d'],
        {"nested": {"b": [{"y": 1, "x": [[], {}]}], "a": None}},
        [0, -1, 9007199254740991, -9007199254740991, True, False],
        "é and é stay as written",
    ]


def test_the_serialiser_writes_the_bytes_rfc8785_writes() -> None:
    rfc8785 = pytest.importorskip("rfc8785")
    cases: List[Any] = [json.loads(EXAMPLE)] + _corpus()
    cases.extend(
        json.loads(path.read_bytes()) for path in sorted(ROOT.glob("docs/spec/*example*.json"))
    )
    cases.extend(
        json.loads(path.read_bytes())
        for path in sorted((ROOT / "tests" / "fixtures").rglob("*profile*.json"))
    )
    assert len(cases) > 20
    for document in cases:
        assert jcs_bytes(document) == rfc8785.dumps(document)


def test_a_statement_is_written_in_canonical_bytes_and_read_back() -> None:
    statement = _formal()
    written = statement_bytes(statement)
    assert written == jcs_bytes(json.loads(written))
    assert statement_bytes(statement) == written


# ---------------------------------------------------------------------------
# The example, and what a builder writes
# ---------------------------------------------------------------------------


def test_the_example_statement_passes_but_for_the_policy_nobody_gave() -> None:
    # The example's profile and record are not in the checkout, so they are unverifiable, and refused.
    assert _names(check(EXAMPLE)) == [
        "policy-unchecked",
        "profile-unchecked",
        "release-record-unchecked",
    ]
    assert notes(EXAMPLE) == ()


def test_a_release_under_zero_concentrated_dp_passes_its_reader() -> None:
    statement = _formal(policy=POLICY, audits=[AUDIT])
    assert statement["predicateType"] == PREDICATE_TYPE
    assert [subject["name"] for subject in statement["subject"]] == ["profile", "releaseRecord"]
    predicate = statement["predicate"]
    assert predicate["release"]["profileFormat"] == "1-6-0"
    assert predicate["release"]["privacy"] == json.loads(FORMAL)["privacy"]
    assert predicate["mechanisms"] == ["gaussian"]
    # rho 1.5: 1.5 + 2 sqrt(1.5 ln 1e6) = 10.6...
    assert predicate["conversion"] == {
        "epsilon": "10.605",
        "delta": "0.000001",
        "method": "zcdpClosedForm",
    }
    assert predicate["audits"][0]["result"] == "passed"
    written = statement_bytes(statement)
    # A named policy is never checked yet, so it is refused.
    assert _names(check(written, profile=FORMAL, release_record=RECORD)) == ["policy-unchecked"]


def test_a_partial_cover_is_copied_and_reported_as_partial() -> None:
    statement = _formal(PARTIAL)
    privacy = statement["predicate"]["release"]["privacy"]
    assert privacy["covers"] == "partial"
    assert privacy["leavesOut"] == ["an exact one-way count", "a first date"]
    assert check(statement_bytes(statement), profile=PARTIAL, release_record=RECORD) == ()
    reported = notes(statement_bytes(statement))
    assert [note.name for note in reported] == ["partial-cover"]
    assert "an exact one-way count" in reported[0].detail


def test_a_release_without_public_structure_is_reported_so() -> None:
    document = _profile_1_6()
    del document["privacy"]["publicStructure"]
    statement = _formal(_bytes(document))
    assert [note.name for note in notes(statement_bytes(statement))] == ["structure-not-public"]


def test_the_mechanisms_are_the_set_the_noise_blocks_name_in_name_order() -> None:
    document = _profile_1_6()
    document["tables"]["member"]["columns"]["segment"]["statistics"][0]["noise"][
        "mechanism"
    ] = "laplace"
    document["queries"][2]["statistics"][0]["noise"]["mechanism"] = "discreteGaussian"
    statement = _formal(_bytes(document))
    assert statement["predicate"]["mechanisms"] == ["discreteGaussian", "gaussian", "laplace"]
    assert check(statement_bytes(statement), profile=_bytes(document), release_record=RECORD) == ()


def test_a_release_under_approximate_dp_states_its_own_loss() -> None:
    document = _profile_1_6()
    document["privacy"]["measure"] = "approximateDP"
    document["privacy"]["privacyLoss"] = {"epsilon": "2.5", "delta": "0.00001"}
    statement = _formal(_bytes(document))
    assert statement["predicate"]["conversion"] == {
        "epsilon": "2.5",
        "delta": "0.00001",
        "method": "stated",
    }
    written = statement_bytes(statement)
    assert check(written, profile=_bytes(document), release_record=RECORD) == ()
    assert [note.name for note in notes(written)] == ["stated-delta-above-bound"]
    document["privacy"]["privacyLoss"] = {"epsilon": "2.5", "delta": "0.0"}
    pure = _formal(_bytes(document))
    assert pure["predicate"]["conversion"]["delta"] == "0"
    assert check(statement_bytes(pure), profile=_bytes(document), release_record=RECORD) == ()


def test_an_output_checked_release_passes_and_is_reported_as_having_no_guarantee() -> None:
    statement = _non_dp(audits=[AUDIT])
    predicate = statement["predicate"]
    assert [subject["name"] for subject in statement["subject"]] == ["profile"]
    assert predicate["formalDp"] is False
    assert predicate["nonDp"] == {
        "optIn": "--allow-non-dp-release",
        "checks": ["distance to nearest record", "exact-match scan"],
    }
    assert (
        "conversion" not in predicate
        and "mechanisms" not in predicate
        and "ledger" not in predicate
    )
    assert "privacy" not in predicate["release"]
    assert predicate["release"]["profileFormat"] == "1-0-0"
    written = statement_bytes(statement)
    assert check(written, profile=OUTPUT_CHECKED) == ()
    reported = notes(written)
    assert [note.name for note in reported] == ["no-formal-guarantee"]
    assert "--allow-non-dp-release" in reported[0].detail


def test_the_audits_are_written_in_name_order_with_the_result_recomputed() -> None:
    failing = dict(AUDIT, name="aSecond", value="3", threshold="2")
    statement = _formal(audits=[AUDIT, failing])
    assert [audit["name"] for audit in statement["predicate"]["audits"]] == [
        "aSecond",
        "exactMatch",
    ]
    assert [audit["result"] for audit in statement["predicate"]["audits"]] == ["failed", "passed"]
    assert check(statement_bytes(statement), profile=FORMAL, release_record=RECORD) == ()


def test_nothing_in_a_statement_depends_on_the_records() -> None:
    first = _profile_1_6()
    second = copy.deepcopy(first)

    def shift(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "noisyCounts":
                    node[key] = [str(Decimal(count) + Decimal("1.5")) for count in value]
                else:
                    shift(value)
        elif isinstance(node, list):
            for member in node:
                shift(member)

    shift(second["tables"])
    shift(second["queries"])
    assert first != second
    one = _formal(_bytes(first))
    other = _formal(_bytes(second))

    def keys(node: Any, path: str = "") -> List[str]:
        if isinstance(node, dict):
            return [
                name
                for key, value in sorted(node.items())
                for name in [path + "/" + key] + keys(value, path + "/" + key)
            ]
        if isinstance(node, list):
            return [name for index, value in enumerate(node) for name in keys(value, path + "[]")]
        return []

    assert keys(one) == keys(other)
    # Only the profile's own digests differ: the statement holds no count, row, unit or noisy value.
    assert one["predicate"]["release"]["privacy"] == other["predicate"]["release"]["privacy"]
    assert one["predicate"]["conversion"] == other["predicate"]["conversion"]
    text = json.dumps(one)
    for count in ("4412.6", "587.9", "3718.4", "850"):
        assert count not in text


# ---------------------------------------------------------------------------
# Every refusal of the builder, by its event
# ---------------------------------------------------------------------------


def _refused(**changes: Any) -> StatementRefused:
    arguments: Dict[str, Any] = {
        "profile": FORMAL,
        "release_record": RECORD,
        "producer": PRODUCER,
        "issued_at": ISSUED,
        "formal_dp": True,
    }
    arguments.update(changes)
    with pytest.raises(StatementRefused) as refused:
        build_release_statement(**arguments)
    return refused.value


def test_formal_dp_from_a_profile_with_no_cover_is_refused() -> None:
    document = json.loads(FORMAL)
    del document["privacy"]["covers"]
    document["_schemaURL"] = PROFILE_URL.format("1-5-0")
    assert _refused(profile=_bytes(document)).event == "privacy_statement_no_cover"
    assert _refused(profile=OUTPUT_CHECKED).event == "privacy_statement_no_cover"


def test_formal_dp_without_a_release_record_is_refused() -> None:
    assert _refused(release_record=None).event == "privacy_statement_no_release_record"


def test_no_formal_dp_without_an_opt_in_is_refused() -> None:
    base = {"profile": OUTPUT_CHECKED, "release_record": None, "formal_dp": False}
    assert _refused(**base).event == "privacy_statement_no_opt_in"
    assert _refused(non_dp=NonDp("", ["a check"]), **base).event == "privacy_statement_no_opt_in"


def test_no_formal_dp_with_a_release_record_is_refused() -> None:
    event = _refused(
        profile=OUTPUT_CHECKED, formal_dp=False, non_dp=NonDp("--allow-non-dp-release", ["a check"])
    ).event
    assert event == "privacy_statement_record_on_non_dp"


def test_no_formal_dp_from_a_profile_that_states_a_privacy_block_is_refused() -> None:
    event = _refused(
        release_record=None, formal_dp=False, non_dp=NonDp("--allow-non-dp-release", ["a check"])
    ).event
    assert event == "privacy_statement_non_dp_has_privacy"


def test_the_other_refusals_name_their_event() -> None:
    no_checks = {"profile": OUTPUT_CHECKED, "release_record": None, "formal_dp": False}
    assert _refused(non_dp=NonDp("--flag", []), **no_checks).event == "privacy_statement_no_checks"
    assert _refused(profile=b"{").event == "privacy_statement_profile_unreadable"
    assert _refused(profile=b'{"a": 1, "a": 2}').event == "privacy_statement_profile_unreadable"
    assert _refused(profile=b'{"a": 1.5}').event == "privacy_statement_profile_unreadable"
    assert (
        _refused(profile='{"a": "é"}'.encode("utf-8")).event
        == "privacy_statement_profile_unreadable"
    )
    assert _refused(issued_at="2026-02-30T09:30:00Z").event == "privacy_statement_invalid"
    assert _refused(audits=[{"name": "x"}]).event == "privacy_statement_bad_audit"
    quiet = _profile_1_6()
    quiet["tables"] = {}
    quiet["queries"] = []
    assert _refused(profile=_bytes(quiet)).event == "privacy_statement_no_mechanism"
    flat = _profile_1_6()
    flat["privacy"]["privacyLoss"] = {"rho": "0"}
    assert _refused(profile=_bytes(flat)).event == "privacy_statement_bad_loss"


def test_a_refusal_quotes_no_value_of_the_profile() -> None:
    refused = _refused(profile=b'{"secret": 12345, "secret": 1}')
    assert "12345" not in str(refused) and "secret" not in str(refused)


# ---------------------------------------------------------------------------
# Section 5: one mutation of a valid statement for each rule, and the negative controls
# ---------------------------------------------------------------------------


def _ledger_statement(
    *,
    covers: str = "full",
    profile: Optional[bytes] = None,
    relationships: Sequence[str] = ("card_version",),
) -> Dict[str, Any]:
    """The formal statement of a 1-6-0 profile with a ledger of its own release."""
    if profile is None:
        profile = FORMAL if covers == "full" else PARTIAL
    statement = _formal(profile)
    predicate = statement["predicate"]
    release = predicate["release"]
    privacy = release["privacy"]
    entry: Dict[str, Any] = {
        "release": release["digest"],
        "event": {"class_name": "ZCDpEvent", "rho": privacy["privacyLoss"]["rho"]},
        "covers": covers,
        "unit": {"expose": "member", "relationships": list(relationships)},
    }
    if covers == "partial":
        entry["leavesOut"] = list(privacy["leavesOut"])
    predicate["ledger"] = {
        "version": "flux-ledger/1",
        "accountant": {"name": "flux-engine", "version": "0.46.0"},
        "unit": {"expose": "member", "relationships": list(relationships)},
        "entries": [entry],
        "total": {"epsilon": "10.605", "delta": "0.000001", "deltaConverted": "0.000001"},
        "complete": covers == "full",
    }
    predicate["conversion"] = {"epsilon": "10.605", "delta": "0.000001", "method": "flux-ledger/1"}
    return statement


def _bundle_statement() -> Dict[str, Any]:
    statement = _ledger_statement()
    statement["predicate"]["statementOf"] = "bundle"
    statement["subject"] = [
        {"name": "bundle", "digest": {"sha256": "11" * 32}},
        {"name": "plan", "digest": {"sha256": "22" * 32}},
    ]
    return statement


class _Composition:
    """The two hooks the engine gives, as a fake that records what it was asked."""

    def __init__(self, epsilon: str = "10.6046", delta_c: str = "0.000001") -> None:
        self.epsilon = epsilon
        self.delta_c = delta_c
        self.parsed: List[Any] = []
        self.composed: List[Any] = []

    def parse_event(self, event: Any) -> None:
        self.parsed.append(event)
        if event.get("class_name") not in {"ZCDpEvent", "GaussianDpEvent", "EpsilonDeltaDpEvent"}:
            raise ValueError("unknown class")

    def compose(self, entries: Any, delta: str, unit: Any) -> Tuple[str, str]:
        self.composed.append((list(entries), delta, dict(unit)))
        return self.epsilon, self.delta_c

    def hooks(self) -> LedgerHooks:
        return LedgerHooks(self.parse_event, self.compose)


def _mutated(
    base: Callable[[], Dict[str, Any]], change: Callable[[Dict[str, Any]], None]
) -> Dict[str, Any]:
    statement = base()
    change(statement)
    return statement


def _predicate(statement: Dict[str, Any]) -> Dict[str, Any]:
    predicate: Dict[str, Any] = statement["predicate"]
    return predicate


def test_the_valid_statements_give_no_finding() -> None:
    plain = statement_bytes(_formal())
    assert check(plain, profile=FORMAL, release_record=RECORD) == ()
    assert check(statement_bytes(_non_dp()), profile=OUTPUT_CHECKED) == ()
    composition = _Composition()
    ledgered = statement_bytes(_ledger_statement())
    assert check(ledgered, profile=FORMAL, release_record=RECORD, ledger=composition.hooks()) == ()
    entries, delta, unit = composition.composed[0]
    assert (len(entries), delta) == (1, "0.000001")
    assert unit == {"expose": "member", "relationships": ["card_version"]}
    assert len(composition.parsed) == 1
    partial = statement_bytes(_ledger_statement(covers="partial"))
    assert (
        check(partial, profile=PARTIAL, release_record=RECORD, ledger=_Composition().hooks()) == ()
    )
    bundle = statement_bytes(_bundle_statement())
    assert (
        check(
            bundle,
            profile=FORMAL,
            bundle_digest="11" * 32,
            plan_digest="sha256:" + "22" * 32,
            pinned_profile_digest=json.loads(bundle)["predicate"]["release"]["digest"],
            ledger=_Composition().hooks(),
        )
        == ()
    )


Mutation = Tuple[str, Callable[[Dict[str, Any]], None], str]


def _set(path: Sequence[Any], value: Any) -> Callable[[Dict[str, Any]], None]:
    def change(statement: Dict[str, Any]) -> None:
        node: Any = statement
        for step in path[:-1]:
            node = node[step]
        node[path[-1]] = value

    return change


def _drop(path: Sequence[Any]) -> Callable[[Dict[str, Any]], None]:
    def change(statement: Dict[str, Any]) -> None:
        node: Any = statement
        for step in path[:-1]:
            node = node[step]
        del node[path[-1]]

    return change


P = "predicate"
FORMAL_MUTATIONS: List[Mutation] = [
    # Rule 2: the types and the shape.
    (
        "predicate-type",
        _set(["predicateType"], PREDICATE_TYPE.replace("1-0-0", "1-1-0")),
        "predicate-type",
    ),
    ("type", _set(["_type"], "https://in-toto.io/Statement/v0.1"), "predicate-type"),
    ("unknown key", _set([P, "extra"], "x"), "schema"),
    ("unknown key in release", _set([P, "release", "extra"], 1), "schema"),
    ("missing key", _drop([P, "producer"]), "schema"),
    ("formalDp not a boolean", _set([P, "formalDp"], "true"), "schema"),
    ("issuedAt not UTC", _set([P, "issuedAt"], "2026-12-02T09:30:00+00:00"), "schema"),
    ("issuedAt with a fraction", _set([P, "issuedAt"], "2026-12-02T09:30:00.5Z"), "schema"),
    (
        "issuedAt a date that does not exist",
        _set([P, "issuedAt"], "2026-02-30T09:30:00Z"),
        "schema",
    ),
    ("issuedAt past the day", _set([P, "issuedAt"], "2026-12-02T24:00:00Z"), "schema"),
    (
        "digest with an upper case digit",
        _set([P, "release", "digest"], "sha256:" + "A" * 64),
        "schema",
    ),
    ("profileFormat not a format", _set([P, "release", "profileFormat"], "1.6.0"), "schema"),
    ("an exponent in a decimal", _set([P, "conversion", "epsilon"], "1e1"), "schema"),
    ("a leading zero", _set([P, "conversion", "epsilon"], "03.967"), "schema"),
    ("epsilon zero", _set([P, "conversion", "epsilon"], "0.000"), "schema"),
    ("delta of one", _set([P, "conversion", "delta"], "1"), "schema"),
    ("zcdp with a stated delta of 0", _set([P, "conversion", "delta"], "0"), "schema"),
    ("a mechanism that does not exist", _set([P, "mechanisms"], ["uniform"]), "schema"),
    ("no mechanisms", _set([P, "mechanisms"], []), "schema"),
    ("an empty text", _set([P, "producer", "name"], ""), "schema"),
    ("a control character in a text", _set([P, "producer", "name"], "a\nb"), "schema"),
    ("a subject with a uri", _set(["subject", 0, "uri"], "file:///x"), "schema"),
    (
        "a subject digest with another algorithm",
        _set(["subject", 0, "digest"], {"sha512": "a" * 64}),
        "schema",
    ),
    ("a subject name outside the roles", _set(["subject", 0, "name"], "other"), "schema"),
    ("covers not full or partial", _set([P, "release", "privacy", "covers"], "most"), "schema"),
    (
        "a partial cover with nothing left out",
        _set([P, "release", "privacy", "covers"], "partial"),
        "schema",
    ),
    (
        "leavesOut beside a full cover",
        _set([P, "release", "privacy", "leavesOut"], ["x"]),
        "schema",
    ),
    ("records with a space", _set([P, "release", "privacy", "records"], "a b"), "schema"),
    (
        "maxChildren zero",
        _set([P, "release", "privacy", "privacyUnit", "follows", 0, "maxChildren"], 0),
        "bound",
    ),
    (
        "a loss with both forms",
        _set([P, "release", "privacy", "privacyLoss"], {"rho": "1", "epsilon": "1"}),
        "schema",
    ),
    (
        "a bound: 257 audits",
        _set(
            [P, "audits"],
            [dict(AUDIT, name=f"a{index:03d}", result="passed") for index in range(257)],
        ),
        "bound",
    ),
    ("a bound: a 257 character text", _set([P, "producer", "version"], "v" * 257), "bound"),
    # Rule 3: the subjects.
    (
        "subjects: the record's role missing",
        _set(["subject"], [_formal()["subject"][0]]),
        "subjects",
    ),
    (
        "subjects: a role twice",
        _set(["subject"], [_formal()["subject"][0], _formal()["subject"][0]]),
        "subjects",
    ),
    (
        "subjects: a bundle subject in a release statement",
        _set(["subject", 1, "name"], "bundle"),
        "subjects",
    ),
    # Rule 4: needs the profile.
    ("release-digest", _set([P, "release", "digest"], "sha256:" + "0" * 64), "release-digest"),
    ("privacy-block", _set([P, "release", "privacy", "records"], "cards/2027"), "privacy-block"),
    ("mechanisms", _set([P, "mechanisms"], ["gaussian", "laplace"]), "mechanisms"),
    ("profile-format", _set([P, "release", "profileFormat"], "1-5-0"), "profile-format"),
    # Rule 5: the conversion.
    ("conversion-epsilon", _set([P, "conversion", "epsilon"], "10.604"), "conversion-epsilon"),
    (
        "conversion-epsilon under rounding",
        _set([P, "conversion", "epsilon"], "10.6"),
        "conversion-epsilon",
    ),
    # Rule 11 and 13.
    ("conversion-delta", _set([P, "conversion", "delta"], "0.00001"), "conversion-delta"),
    ("method: stated under zcdp", _set([P, "conversion", "method"], "stated"), "method"),
    (
        "method: flux-ledger/1 without a ledger",
        _set([P, "conversion", "method"], "flux-ledger/1"),
        "method",
    ),
    ("measure: rho zero", _set([P, "release", "privacy", "privacyLoss", "rho"], "0"), "measure"),
    (
        "measure: an epsilon under zcdp",
        _set([P, "release", "privacy", "privacyLoss"], {"epsilon": "1", "delta": "0.1"}),
        "measure",
    ),
    # Rule 12: order.
    ("order: mechanisms", _set([P, "mechanisms"], ["laplace", "gaussian"]), "order"),
    ("order: a mechanism twice", _set([P, "mechanisms"], ["gaussian", "gaussian"]), "order"),
    (
        "order: audits",
        _set(
            [P, "audits"],
            [dict(AUDIT, name="b", result="passed"), dict(AUDIT, name="a", result="passed")],
        ),
        "order",
    ),
    (
        "order: an audit name twice",
        _set(
            [P, "audits"],
            [dict(AUDIT, name="a", result="passed"), dict(AUDIT, name="a", result="passed")],
        ),
        "order",
    ),
    # Rule 5: an audit's result.
    (
        "audit-result",
        _set([P, "audits"], [dict(AUDIT, value="3", result="passed")]),
        "audit-result",
    ),
    (
        "audit-result: atLeast",
        _set([P, "audits"], [dict(AUDIT, passesWhen="atLeast", threshold="1", result="passed")]),
        "audit-result",
    ),
    # Section 3.3: what a formal statement holds.
    (
        "non-dp: a nonDp block in a formal release",
        _set([P, "nonDp"], {"optIn": "x", "checks": ["c"]}),
        "non-dp",
    ),
    ("cover: the cover missing", _drop([P, "release", "privacy", "covers"]), "cover"),
    ("a formal release without privacy", _drop([P, "release", "privacy"]), "schema"),
    ("a formal release without a conversion", _drop([P, "conversion"]), "schema"),
    ("a formal release without mechanisms", _drop([P, "mechanisms"]), "schema"),
]


@pytest.mark.parametrize(
    "label, change, expected", FORMAL_MUTATIONS, ids=[row[0] for row in FORMAL_MUTATIONS]
)
def test_each_rule_broken_once_gives_its_finding(
    label: str, change: Callable[[Dict[str, Any]], None], expected: str
) -> None:
    statement = _mutated(lambda: _formal(audits=[AUDIT]), change)
    findings = _check(statement, profile=FORMAL, release_record=RECORD)
    assert expected in _names(findings), (label, findings)
    # The valid statement it came from gives none.
    assert _check(_formal(audits=[AUDIT]), profile=FORMAL, release_record=RECORD) == ()


def test_a_subject_digest_that_is_not_the_artefact_held_is_found() -> None:
    statement = _formal()
    assert "subject-digest" in _names(_check(statement, profile=FORMAL + b" "))
    assert "subject-digest" in _names(_check(statement, release_record=RECORD + b"x"))
    # The bytes as written, not the document: a re-indented profile is another subject.
    reindented = json.dumps(json.loads(FORMAL)).encode("utf-8")
    findings = _names(_check(statement, profile=reindented))
    assert "subject-digest" in findings and "release-digest" not in findings
    for role, key in (("bundle", "bundle_digest"), ("plan", "plan_digest")):
        bundle = _bundle_statement()
        assert "subject-digest" in _names(
            _check(bundle, ledger=_Composition().hooks(), **{key: "33" * 32})
        ), role
    assert "subject-digest" in _names(_check(statement, bundle_digest="11" * 32))


def test_a_profile_that_is_not_read_is_a_finding() -> None:
    statement = statement_bytes(_formal())
    assert _names(check(statement, profile=b"{", release_record=RECORD)) == [
        "profile-unreadable",
        "subject-digest",
    ]
    assert "profile-unreadable" in _names(check(statement, profile='{"a": "é"}'.encode("utf-8")))


def test_the_profile_that_has_a_privacy_block_cannot_stand_behind_a_statement_without_one() -> None:
    non_dp = statement_bytes(_non_dp())
    assert "non-dp" in _names(check(non_dp, profile=FORMAL))


def test_a_statement_that_names_a_policy_is_refused_as_unchecked() -> None:
    found = _check(_formal(policy=POLICY))
    assert _names(found) == ["policy-unchecked"]
    assert "not part of this format's checks yet" in found[0].detail
    assert _check(_formal()) == ()


# --- the ledger ---------------------------------------------------------------------------------

LEDGER_MUTATIONS: List[Mutation] = [
    (
        "ledger-release: none for the release",
        _set([P, "ledger", "entries", 0, "release"], "sha256:" + "1" * 64),
        "ledger-release",
    ),
    (
        "ledger-release: two for the release",
        lambda statement: _predicate(statement)["ledger"]["entries"].append(
            dict(_predicate(statement)["ledger"]["entries"][0])
        ),
        "ledger-release",
    ),
    (
        "cover: the entry's covers differ",
        lambda s: _predicate(s)["ledger"]["entries"][0].update(covers="partial", leavesOut=["x"]),
        "cover",
    ),
    (
        "ledger-event: not a ZCDpEvent",
        _set(
            [P, "ledger", "entries", 0, "event"],
            {"class_name": "GaussianDpEvent", "noise_multiplier": "2"},
        ),
        "ledger-event",
    ),
    (
        "ledger-event: another rho",
        _set([P, "ledger", "entries", 0, "event", "rho"], "1.4"),
        "ledger-event",
    ),
    (
        "ledger-event: xi above zero",
        _set([P, "ledger", "entries", 0, "event", "xi"], "0.1"),
        "ledger-event",
    ),
    (
        "ledger-unit: the entry's unit differs",
        _set([P, "ledger", "entries", 0, "unit", "expose"], "other"),
        "ledger-unit",
    ),
    (
        "ledger-unit: expose not the privacy unit's",
        lambda s: (
            _set([P, "ledger", "unit", "expose"], "other")(s),
            _set([P, "ledger", "entries", 0, "unit", "expose"], "other")(s),
        ),
        "ledger-unit",
    ),
    (
        "ledger-unit: relationships not the child tables",
        lambda s: (
            _set([P, "ledger", "unit", "relationships"], [])(s),
            _set([P, "ledger", "entries", 0, "unit", "relationships"], [])(s),
        ),
        "ledger-unit",
    ),
    ("ledger-group-size", _set([P, "ledger", "entries", 0, "groupSize"], 2), "ledger-group-size"),
    (
        "ledger-complete: complete but for a partial entry",
        _set([P, "ledger", "complete"], False),
        "ledger-complete",
    ),
    (
        "method: conversion not the ledger's total",
        _set([P, "conversion", "epsilon"], "11"),
        "method",
    ),
    (
        "method: conversion delta not the ledger's",
        _set([P, "ledger", "total", "delta"], "0.0000005"),
        "method",
    ),
    (
        "conversion-delta above the bound",
        _set([P, "ledger", "total", "delta"], "0.00001"),
        "schema",
    ),
    ("a ledger total epsilon of zero", _set([P, "ledger", "total", "epsilon"], "0"), "schema"),
    (
        "a ledger event with a field it has not",
        _set([P, "ledger", "entries", 0, "event", "sigma"], "1"),
        "schema",
    ),
    (
        "a ledger event of an unknown class",
        _set([P, "ledger", "entries", 0, "event", "class_name"], "Other"),
        "schema",
    ),
    (
        "a ledger count that is a number",
        _set(
            [P, "ledger", "entries", 0, "event"],
            {
                "class_name": "SelfComposedDpEvent",
                "event": {"class_name": "ZCDpEvent", "rho": "1"},
                "count": 2,
            },
        ),
        "schema",
    ),
    ("a ledger without its total", _drop([P, "ledger", "total"]), "schema"),
    ("a ledger version", _set([P, "ledger", "version"], "flux-ledger/2"), "schema"),
]


@pytest.mark.parametrize(
    "label, change, expected", LEDGER_MUTATIONS, ids=[row[0] for row in LEDGER_MUTATIONS]
)
def test_each_ledger_rule_broken_once_gives_its_finding(
    label: str, change: Callable[[Dict[str, Any]], None], expected: str
) -> None:
    statement = _mutated(_ledger_statement, change)
    findings = _check(
        statement, profile=FORMAL, release_record=RECORD, ledger=_Composition().hooks()
    )
    assert expected in _names(findings), (label, findings)


def test_a_ledger_nobody_can_read_is_refused_never_passed() -> None:
    statement = _ledger_statement()
    assert _names(_check(statement, profile=FORMAL, release_record=RECORD)) == ["ledger-unchecked"]


def test_the_ledgers_own_reader_refuses_an_event() -> None:
    statement = _ledger_statement()
    statement["predicate"]["ledger"]["entries"].append(
        {
            "release": "sha256:" + "5" * 64,
            "event": {"class_name": "LaplaceDpEvent", "noise_multiplier": "2"},
            "covers": "full",
            "unit": {"expose": "member", "relationships": ["card_version"]},
        }
    )
    found = _check(statement, profile=FORMAL, release_record=RECORD, ledger=_Composition().hooks())
    assert _names(found) == ["ledger-event"]
    assert "entries[1]" in found[0].detail and "ValueError" in found[0].detail


def test_the_composition_is_recomputed_and_rounded_up_to_the_places_written() -> None:
    statement = _ledger_statement()
    assert _check(statement, ledger=_Composition("10.6050").hooks()) == ()
    assert _names(_check(statement, ledger=_Composition("10.6051").hooks())) == ["ledger-total"]
    assert _names(_check(statement, ledger=_Composition(delta_c="0.0000009").hooks())) == [
        "ledger-total"
    ]

    def refuses(*_arguments: Any) -> Any:
        raise ArithmeticError("no")

    found = _check(statement, ledger=LedgerHooks(lambda event: None, refuses))
    assert _names(found) == ["ledger-total"] and "ArithmeticError" in found[0].detail
    assert _names(
        _check(statement, ledger=LedgerHooks(lambda event: None, lambda *a: ("x", "y")))
    ) == ["ledger-total"]


def test_every_entry_is_passed_to_the_composition() -> None:
    statement = _ledger_statement()
    statement["predicate"]["ledger"]["entries"].append(
        {
            "release": "sha256:" + "6" * 64,
            "event": {"class_name": "ZCDpEvent", "rho": "2"},
            "covers": "partial",
            "leavesOut": ["a thing"],
            "unit": {"expose": "member", "relationships": ["card_version"]},
        }
    )
    statement["predicate"]["ledger"]["complete"] = False
    composition = _Composition()
    assert _check(statement, ledger=composition.hooks()) == ()
    # The engine sets partial entries apart itself, so every entry is passed.
    assert [entry["covers"] for entry in composition.composed[0][0]] == ["full", "partial"]
    assert [note.name for note in notes(statement_bytes(statement))] == ["ledger-incomplete"]


def test_a_bundle_statement_needs_a_ledger_and_holds_bundle_and_plan() -> None:
    statement = _bundle_statement()
    assert _check(statement, ledger=_Composition().hooks()) == ()
    no_ledger = _bundle_statement()
    del no_ledger["predicate"]["ledger"]
    no_ledger["predicate"]["conversion"] = {
        "epsilon": "10.605",
        "delta": "0.000001",
        "method": "zcdpClosedForm",
    }
    assert "schema" in _names(_check(no_ledger))
    wrong = _bundle_statement()
    wrong["subject"] = _formal()["subject"]
    assert "subjects" in _names(_check(wrong, ledger=_Composition().hooks()))


def test_under_approximate_dp_the_ledger_total_is_reported_apart() -> None:
    document = _profile_1_6()
    document["privacy"]["measure"] = "approximateDP"
    document["privacy"]["privacyLoss"] = {"epsilon": "2.5", "delta": "0.00001"}
    profile = _bytes(document)
    statement = _formal(profile)
    release = statement["predicate"]["release"]
    unit = {"expose": "member", "relationships": ["card_version"]}
    statement["predicate"]["ledger"] = {
        "version": "flux-ledger/1",
        "accountant": {"name": "flux-engine", "version": "0.46.0"},
        "unit": unit,
        "entries": [
            {
                "release": release["digest"],
                "event": {
                    "class_name": "EpsilonDeltaDpEvent",
                    "epsilon": "2.5",
                    "delta": "0.00001",
                },
                "covers": "full",
                "unit": unit,
            }
        ],
        "total": {"epsilon": "2.6", "delta": "0.000001", "deltaConverted": "0.0000009"},
        "complete": True,
    }
    assert statement["predicate"]["conversion"]["method"] == "stated"
    composition = _Composition("2.5999", "0.0000009")
    assert (
        _check(statement, profile=profile, release_record=RECORD, ledger=composition.hooks()) == ()
    )
    statement["predicate"]["ledger"]["entries"][0]["event"]["delta"] = "0.00002"
    assert "ledger-event" in _names(_check(statement, ledger=composition.hooks()))


# --- a statement without a guarantee ------------------------------------------------------------

NON_DP_MUTATIONS: List[Mutation] = [
    (
        "non-dp: a conversion",
        _set([P, "conversion"], {"epsilon": "1", "delta": "0", "method": "stated"}),
        "non-dp",
    ),
    ("non-dp: mechanisms", _set([P, "mechanisms"], ["gaussian"]), "non-dp"),
    (
        "non-dp: a privacy block",
        _set([P, "release", "privacy"], json.loads(FORMAL)["privacy"]),
        "non-dp",
    ),
    ("non-dp: no opt-in block", _drop([P, "nonDp"]), "non-dp"),
    ("an empty opt-in", _set([P, "nonDp", "optIn"], ""), "schema"),
    ("no checks", _set([P, "nonDp", "checks"], []), "schema"),
    ("order: checks", _set([P, "nonDp", "checks"], ["b", "a"]), "order"),
    ("order: a check twice", _set([P, "nonDp", "checks"], ["a", "a"]), "order"),
    (
        "subjects: a record on a release with no guarantee",
        _set(["subject"], _formal()["subject"]),
        "subjects",
    ),
    ("a flag in the opt-in", _set([P, "nonDp", "extra"], 1), "schema"),
]


@pytest.mark.parametrize(
    "label, change, expected", NON_DP_MUTATIONS, ids=[row[0] for row in NON_DP_MUTATIONS]
)
def test_a_statement_without_a_guarantee_breaks_its_rules_by_name(
    label: str, change: Callable[[Dict[str, Any]], None], expected: str
) -> None:
    statement = _mutated(_non_dp, change)
    assert expected in _names(_check(statement)), label


# --- the bytes ----------------------------------------------------------------------------------


def _raw(statement: Dict[str, Any], edit: Callable[[str], str]) -> bytes:
    return edit(statement_bytes(statement).decode("utf-8")).encode("utf-8")


def test_a_document_that_is_not_the_shape_is_refused_by_name() -> None:
    written = statement_bytes(_formal())
    text = written.decode("utf-8")
    cases: List[Tuple[bytes, str]] = [
        (b"", "schema"),
        (b"[]", "schema"),
        (b"\xff\xfe", "schema"),
        (b"\xef\xbb\xbf" + written, "schema"),
        (text.replace('"formalDp":true', '"formalDp":true,"formalDp":true').encode(), "schema"),
        (text.replace('"maxChildren":4', '"maxChildren":4.0').encode(), "schema"),
        (text.replace('"maxChildren":4', '"maxChildren":NaN').encode(), "schema"),
        (text.replace('"maxChildren":4', '"maxChildren":4e0').encode(), "schema"),
        (
            text.replace(
                '"maxChildren":4', '"maxChildren":123456789012345678901234567890'
            ).encode(),
            "bound",
        ),
        (text.replace('"maxChildren":4', '"maxChildren":9007199254740992').encode(), "bound"),
        (text.replace('"maxChildren":4', '"maxChildren":true').encode(), "schema"),
        (text.replace('"maxChildren":4', '"maxChildren":"4"').encode(), "schema"),
        (text.replace('"member"', '"mem\\ud800ber"').encode(), "schema"),
        (b"[" * 200 + b"]" * 200, "bound"),
        (b" " * MAX_STATEMENT_BYTES + written, "bound"),
    ]
    for data, name in cases:
        assert _names(check(data)) == [name], data[:60]
    assert check(written + b"\n" * 3, profile=FORMAL, release_record=RECORD) == ()


def test_a_statement_of_a_hostile_shape_is_bounded_and_quotes_nothing() -> None:
    hostile = json.loads(statement_bytes(_formal()))
    hostile["predicate"]["secret-key-name"] = "secret-value"
    hostile["predicate"]["audits"] = [{"name": "x" * 300, "value": "secret-number"}] * 100
    found = _check(hostile)
    assert 0 < len(found) <= 64
    assert all("secret" not in finding.detail and "xxxx" not in finding.detail for finding in found)


def test_the_check_is_given_bytes_and_refuses_anything_else() -> None:
    with pytest.raises(TypeError, match="statement"):
        check("{}")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="statement"):
        check(None)  # type: ignore[arg-type]


def test_notes_refuses_a_statement_it_cannot_read() -> None:
    with pytest.raises(StatementRefused) as refused:
        notes(b"{}")
    assert refused.value.event == "privacy_statement_unreadable"
    with pytest.raises(StatementRefused):
        notes(statement_bytes(_mutated(_formal, _set([P, "producer", "name"], ""))))


# ---------------------------------------------------------------------------
# Unverifiable is refused, never passed
# ---------------------------------------------------------------------------


def test_a_release_statement_checked_without_its_profile_is_refused() -> None:
    written = statement_bytes(_formal())
    assert _names(check(written, release_record=RECORD)) == ["profile-unchecked"]
    assert _names(check(statement_bytes(_non_dp()))) == ["profile-unchecked"]


def test_a_formal_release_checked_without_its_record_is_refused() -> None:
    written = statement_bytes(_formal())
    assert _names(check(written, profile=FORMAL)) == ["release-record-unchecked"]
    # A release with no guarantee holds no record, so none is missing.
    assert check(statement_bytes(_non_dp()), profile=OUTPUT_CHECKED) == ()


def test_a_bundle_statement_checked_without_its_bundle_or_plan_is_refused() -> None:
    statement = _bundle_statement()
    written = statement_bytes(statement)
    base: Dict[str, Any] = {
        "profile": FORMAL,
        "pinned_profile_digest": statement["predicate"]["release"]["digest"],
        "ledger": _Composition().hooks(),
    }
    assert _names(check(written, plan_digest="22" * 32, **base)) == ["bundle-unchecked"]
    assert _names(check(written, bundle_digest="11" * 32, **base)) == ["plan-unchecked"]
    assert _names(check(written, **base)) == ["bundle-unchecked", "plan-unchecked"]


def test_a_fully_supplied_valid_statement_still_gives_no_finding() -> None:
    hooks = _Composition().hooks()
    assert check(statement_bytes(_non_dp()), profile=OUTPUT_CHECKED) == ()
    assert _check(_ledger_statement(), ledger=hooks) == ()
    assert _check(_bundle_statement(), ledger=hooks) == ()


# ---------------------------------------------------------------------------
# Review fixes
# ---------------------------------------------------------------------------


def test_a_bundle_statement_needs_the_profile_and_its_pin() -> None:
    statement = _bundle_statement()
    digest = statement["predicate"]["release"]["digest"]
    hooks = _Composition().hooks()
    given: Dict[str, Any] = {"bundle_digest": "11" * 32, "plan_digest": "22" * 32, "ledger": hooks}
    written = statement_bytes(statement)
    assert _names(check(written, pinned_profile_digest=digest, **given)) == ["profile-unchecked"]
    assert _names(check(written, profile=FORMAL, **given)) == ["bundle-pin-unchecked"]
    other = "sha256:" + "0" * 64
    found = check(written, profile=FORMAL, pinned_profile_digest=other, **given)
    assert _names(found) == ["bundle-pin"]
    assert check(written, profile=FORMAL, pinned_profile_digest=digest, **given) == ()
    # A release statement has no bundle to pin it.
    assert check(statement_bytes(_formal()), profile=FORMAL, release_record=RECORD) == ()


@pytest.mark.parametrize(
    "answer",
    [
        ("1E+5000", "0.000001"),
        ("NaN", "0.000001"),
        ("-1", "0.000001"),
        (None, "0.000001"),
        (5, "0.000001"),
        ([1], "0.000001"),
        ("10.605", "1E+5000"),
        ("10.605", "NaN"),
        ("10.605", None),
        ("Infinity", "0.000001"),
        ("10.605", "-0.5"),
    ],
    ids=repr,
)
def test_a_composition_that_is_not_a_number_is_a_finding_and_never_a_crash(answer: Any) -> None:
    statement = _ledger_statement()
    hooks = LedgerHooks(lambda event: None, lambda *given: answer)
    found = _check(statement, ledger=hooks)
    assert "ledger-total" in _names(found), found


def test_a_hook_that_raises_anything_is_a_finding() -> None:
    statement = _ledger_statement()

    def crash(*_given: Any) -> Any:
        raise BaseException_like()

    class BaseException_like(Exception):
        pass

    assert _names(_check(statement, ledger=LedgerHooks(lambda e: None, crash))) == ["ledger-total"]
    assert _names(_check(statement, ledger=LedgerHooks(crash, lambda *g: ("1", "1")))) == [
        "ledger-event"
    ]


def test_the_composition_is_compared_exactly() -> None:
    statement = _ledger_statement()
    assert _check(statement, ledger=_Composition("10.605").hooks()) == ()
    assert _names(_check(statement, ledger=_Composition("10.6050000001").hooks())) == [
        "ledger-total"
    ]


def test_the_closed_form_is_compared_exactly() -> None:
    statement = _formal()
    statement["predicate"]["conversion"]["epsilon"] = "10.60"
    assert "conversion-epsilon" in _names(_check(statement))


@pytest.mark.parametrize(
    "path",
    [["producer", "name"], ["release", "privacy", "records"], ["nonDp", "optIn"]],
)
def test_a_text_that_is_not_nfc_is_a_schema_finding(path: List[str]) -> None:
    statement = _non_dp() if path[0] == "nonDp" else _formal()
    node: Any = statement["predicate"]
    for step in path[:-1]:
        node = node[step]
    node[path[-1]] = "e\u0301"
    assert "schema" in _names(_check(statement))


def test_a_name_that_is_not_nfc_is_a_schema_finding() -> None:
    statement = _formal()
    statement["predicate"]["release"]["privacy"]["privacyUnit"]["expose"] = "e\u0301"
    assert "schema" in _names(_check(statement))
    statement = _ledger_statement()
    statement["predicate"]["ledger"]["unit"]["expose"] = "e\u0301"
    assert "schema" in _names(_check(statement, ledger=_Composition().hooks()))


def test_notes_escape_what_is_not_printable() -> None:
    document = _profile_1_6("partial", leaves_out=["a\u202eb", "c\u2028d"])
    reported = notes(statement_bytes(_formal(_bytes(document))))
    detail = next(note.detail for note in reported if note.name == "partial-cover")
    assert "\u202e" not in detail and "\u2028" not in detail
    assert "\\u202e" in detail and "\\u2028" in detail
    opted = notes(
        statement_bytes(
            build_release_statement(
                profile=OUTPUT_CHECKED,
                release_record=None,
                producer=PRODUCER,
                issued_at=ISSUED,
                formal_dp=False,
                non_dp=NonDp("--x\u202e", ["a"]),
            )
        )
    )
    assert "\u202e" not in opted[0].detail and "\\u202e" in opted[0].detail


def test_leaves_out_is_unique_in_the_block_and_in_a_ledger_entry() -> None:
    statement = _formal(PARTIAL)
    statement["predicate"]["release"]["privacy"]["leavesOut"] = ["x", "x"]
    assert "schema" in _names(_check(statement, profile=PARTIAL))
    ledger = _ledger_statement(covers="partial")
    ledger["predicate"]["ledger"]["entries"][0]["leavesOut"] = ["x", "x"]
    assert "schema" in _names(_check(ledger, profile=PARTIAL, ledger=_Composition().hooks()))


# ---------------------------------------------------------------------------
# Round 2: the format floor, the rule parts that were not pinned, the arguments, the notes
# ---------------------------------------------------------------------------


def _relabelled(version: str) -> bytes:
    """The 1-6-0 profile, with its cover, named as another format."""
    document = _profile_1_6()
    document["_schemaURL"] = PROFILE_URL.format(version)
    return _bytes(document)


def _statement_of(profile: bytes, version: str) -> Dict[str, Any]:
    """A statement of a formal release that names *version* as its profile's format, consistent with *profile*."""
    statement = _formal()
    release = statement["predicate"]["release"]
    release["profileFormat"] = version
    release["digest"] = _profile_digest(json.loads(profile))
    statement["subject"][0]["digest"]["sha256"] = _sha256(profile)
    return statement


BELOW_THE_FLOOR = ["1-5-0", "1-5-9", "1-4-0", "0-0-1", "0-10-0", "1-0-0"]
AT_OR_ABOVE_THE_FLOOR = ["1-6-0", "1-6-1", "1-7-0", "1-10-0", "2-0-0", "10-0-0"]


@pytest.mark.parametrize("version", BELOW_THE_FLOOR)
def test_formal_dp_from_a_profile_below_format_1_6_0_is_refused_though_it_carries_covers(
    version: str,
) -> None:
    assert _refused(profile=_relabelled(version)).event == "privacy_statement_no_cover"


def test_formal_dp_from_a_profile_that_names_no_format_is_refused() -> None:
    document = _profile_1_6()
    del document["_schemaURL"]
    assert _refused(profile=_bytes(document)).event == "privacy_statement_no_cover"


@pytest.mark.parametrize("version", AT_OR_ABOVE_THE_FLOOR)
def test_formal_dp_from_a_profile_at_or_above_format_1_6_0_is_built_and_passes(
    version: str,
) -> None:
    profile = _relabelled(version)
    statement = _formal(profile)
    assert statement["predicate"]["release"]["profileFormat"] == version
    assert check(statement_bytes(statement), profile=profile, release_record=RECORD) == ()


@pytest.mark.parametrize("version", BELOW_THE_FLOOR)
def test_a_formal_statement_of_a_profile_below_format_1_6_0_gives_cover(version: str) -> None:
    profile = _relabelled(version)
    statement = _statement_of(profile, version)
    found = _check(statement, profile=profile)
    assert _names(found) == ["cover"], found
    assert "1-6-0" in found[0].detail
    # It does not need the profile: the format is the statement's own.
    assert _names(_check(statement, profile=None)) == ["cover", "profile-unchecked"]


@pytest.mark.parametrize("version", AT_OR_ABOVE_THE_FLOOR)
def test_a_formal_statement_of_a_profile_at_or_above_format_1_6_0_gives_no_cover(
    version: str,
) -> None:
    profile = _relabelled(version)
    assert _check(_statement_of(profile, version), profile=profile) == ()


def test_the_format_floor_compares_each_part_as_a_number_and_survives_a_huge_one() -> None:
    profile = _relabelled("1-10-0")
    assert _check(_statement_of(profile, "1-10-0"), profile=profile) == ()
    huge = "1-" + "9" * 6000 + "-0"
    assert "cover" not in _names(_check(_statement_of(profile, huge), profile=profile))
    below = "0-" + "9" * 6000 + "-0"
    assert "cover" in _names(_check(_statement_of(profile, below), profile=profile))
    # Leading zeros do not change the number.
    assert "cover" in _names(_check(_statement_of(profile, "001-005-000"), profile=profile))
    assert "cover" not in _names(_check(_statement_of(profile, "001-006-000"), profile=profile))


@pytest.mark.parametrize("version", ["1.6.0", "1-6", "1-6-x", "-1-6-0", "", "1-6-0 "])
def test_a_profile_format_that_is_malformed_is_a_schema_finding(version: str) -> None:
    statement = _formal()
    statement["predicate"]["release"]["profileFormat"] = version
    assert _names(_check(statement)) == ["schema"]


# --- the rule parts that were not pinned, by their exact findings --------------------------------


def _approximate() -> Tuple[Dict[str, Any], bytes]:
    document = _profile_1_6()
    document["privacy"]["measure"] = "approximateDP"
    document["privacy"]["privacyLoss"] = {"epsilon": "2.5", "delta": "0.00001"}
    profile = _bytes(document)
    return _formal(profile), profile


def test_a_ledger_entry_that_leaves_out_other_than_the_release_does_gives_cover_alone() -> None:
    hooks = _Composition().hooks()
    statement = _ledger_statement(covers="partial")
    assert _check(statement, profile=PARTIAL, ledger=hooks) == ()
    entry = statement["predicate"]["ledger"]["entries"][0]
    entry["leavesOut"] = ["something else entirely"]
    found = _check(statement, profile=PARTIAL, ledger=hooks)
    assert _names(found) == ["cover"], found
    entry["leavesOut"] = entry["leavesOut"] + ["an extra part"]
    assert _names(_check(statement, profile=PARTIAL, ledger=hooks)) == ["cover"]
    # The same parts in another order are the same parts.
    entry["leavesOut"] = list(reversed(statement["predicate"]["release"]["privacy"]["leavesOut"]))
    assert _check(statement, profile=PARTIAL, ledger=hooks) == ()


def test_ledger_unit_relationships_are_the_child_tables_in_order() -> None:
    document = _profile_1_6()
    follows = document["privacy"]["privacyUnit"]["follows"]
    second = copy.deepcopy(follows[0])
    second["child"] = {"table": "card_event", "columns": ["member_id"]}
    follows.append(second)
    profile = _bytes(document)
    hooks = _Composition().hooks()
    ordered = _ledger_statement(profile=profile, relationships=["card_version", "card_event"])
    assert _check(ordered, profile=profile, ledger=hooks) == ()
    reversed_ = _ledger_statement(profile=profile, relationships=["card_event", "card_version"])
    found = _check(reversed_, profile=profile, ledger=hooks)
    assert _names(found) == ["ledger-unit"], found
    # Both the ledger's unit and the entry's unit are out of order together, so the entry's own
    # comparison with ledger.unit cannot be what is found: the comparison with the privacy unit is.
    assert (
        reversed_["predicate"]["ledger"]["unit"]
        == reversed_["predicate"]["ledger"]["entries"][0]["unit"]
    )
    missing = _ledger_statement(profile=profile, relationships=["card_version"])
    assert _names(_check(missing, profile=profile, ledger=hooks)) == ["ledger-unit"]


def test_a_stated_conversion_that_is_not_the_stated_loss_gives_method_alone() -> None:
    statement, profile = _approximate()
    assert _check(statement, profile=profile) == ()
    for key, other in (("epsilon", "2.6"), ("delta", "0.00002"), ("delta", "0")):
        changed = copy.deepcopy(statement)
        changed["predicate"]["conversion"][key] = other
        found = _check(changed, profile=profile)
        assert _names(found) == ["method"], (key, other, found)
    # The same number written another way is the same number.
    same = copy.deepcopy(statement)
    same["predicate"]["conversion"]["epsilon"] = "2.50"
    assert _check(same, profile=profile) == ()


def test_an_approximate_dp_statement_with_a_rho_loss_gives_measure() -> None:
    statement, profile = _approximate()
    statement["predicate"]["release"]["privacy"]["privacyLoss"] = {"rho": "1"}
    found = _check(statement, profile=profile)
    # The statement's block is no longer the profile's, which is found beside it.
    assert _names(found) == ["measure", "privacy-block"], found
    assert _names(_check(statement, profile=None)) == ["measure", "profile-unchecked"]


@pytest.mark.parametrize("delta", ["1", "1.5", "2", "10"])
def test_an_approximate_dp_statement_with_a_delta_of_one_or_more_gives_measure(delta: str) -> None:
    statement, profile = _approximate()
    statement["predicate"]["release"]["privacy"]["privacyLoss"]["delta"] = delta
    found = _check(statement, profile=profile)
    assert _names(found) == ["measure", "privacy-block"], found
    assert _names(_check(statement, profile=None)) == ["measure", "profile-unchecked"]


def test_a_statement_without_a_guarantee_with_two_profile_subjects_gives_subjects() -> None:
    statement = _non_dp()
    profile_subject = statement["subject"][0]
    statement["subject"] = [profile_subject, copy.deepcopy(profile_subject)]
    found = _check(statement)
    assert _names(found) == ["subjects"], found


EXACT_FORMAL: List[Tuple[str, Callable[[Dict[str, Any]], None], List[str]]] = [
    (
        "order: mechanisms",
        _set([P, "mechanisms"], ["laplace", "gaussian"]),
        ["mechanisms", "order"],
    ),
    (
        "order: a mechanism twice",
        _set([P, "mechanisms"], ["gaussian", "gaussian"]),
        ["mechanisms", "order"],
    ),
    (
        "order: audits",
        _set(
            [P, "audits"],
            [dict(AUDIT, name="b", result="passed"), dict(AUDIT, name="a", result="passed")],
        ),
        ["order"],
    ),
    (
        "order: an audit name twice",
        _set(
            [P, "audits"],
            [dict(AUDIT, name="a", result="passed"), dict(AUDIT, name="a", result="passed")],
        ),
        ["order"],
    ),
    (
        "measure: rho zero",
        _set([P, "release", "privacy", "privacyLoss", "rho"], "0"),
        ["measure", "privacy-block"],
    ),
    (
        "measure: an epsilon under zcdp",
        _set([P, "release", "privacy", "privacyLoss"], {"epsilon": "1", "delta": "0.1"}),
        ["measure", "privacy-block"],
    ),
    ("cover: the cover missing", _drop([P, "release", "privacy", "covers"]), ["cover"]),
]


@pytest.mark.parametrize(
    "label, change, expected", EXACT_FORMAL, ids=[row[0] for row in EXACT_FORMAL]
)
def test_these_rules_broken_once_give_exactly_their_findings(
    label: str, change: Callable[[Dict[str, Any]], None], expected: List[str]
) -> None:
    statement = _mutated(lambda: _formal(audits=[AUDIT]), change)
    found = _check(statement, profile=FORMAL, release_record=RECORD)
    assert _names(found) == expected, (label, found)


def test_a_non_dp_statement_with_unordered_checks_gives_order_alone() -> None:
    statement = _mutated(_non_dp, _set([P, "nonDp", "checks"], ["b", "a"]))
    assert _names(_check(statement)) == ["order"]


def test_a_ledger_entry_with_another_cover_gives_cover_and_the_complete_it_breaks() -> None:
    statement = _mutated(
        _ledger_statement,
        lambda s: _predicate(s)["ledger"]["entries"][0].update(covers="partial", leavesOut=["x"]),
    )
    found = _check(statement, ledger=_Composition().hooks())
    assert _names(found) == ["cover", "ledger-complete"], found


# --- the arguments of the builder ----------------------------------------------------------------

NON_DP_BASE: Dict[str, Any] = {
    "profile": OUTPUT_CHECKED,
    "release_record": None,
    "formal_dp": False,
}
GOOD_NON_DP = NonDp("--allow-non-dp-release", ["a check"])


def _refused_argument(base: Dict[str, Any], **changes: Any) -> StatementRefused:
    arguments: Dict[str, Any] = dict(base)
    arguments.update(changes)
    return _refused(**arguments)


FORMAL_ARGUMENTS: List[Tuple[str, Dict[str, Any]]] = [
    ("producer", {"producer": "ab"}),
    ("producer", {"producer": ("a",)}),
    ("producer", {"producer": ("a", "b", "c")}),
    ("producer", {"producer": ("a", "")}),
    ("producer", {"producer": ("", "1")}),
    ("producer", {"producer": (1, 2)}),
    ("producer", {"producer": ("a", None)}),
    ("producer", {"producer": None}),
    ("producer", {"producer": {"name": "a", "version": "1"}}),
    ("formal_dp", {"formal_dp": "false"}),
    ("formal_dp", {"formal_dp": 1}),
    ("formal_dp", {"formal_dp": None}),
    ("non_dp", {"non_dp": GOOD_NON_DP}),
    ("release_record", {"release_record": "the record"}),
    ("release_record", {"release_record": bytearray(RECORD)}),
    ("audits", {"audits": None}),
    ("audits", {"audits": "abc"}),
    ("audits", {"audits": b"abc"}),
    ("audits", {"audits": {"name": "x"}}),
    ("audits", {"audits": [3]}),
    ("audits", {"audits": [AUDIT, "x"]}),
    ("policy", {"policy": "ab"}),
    ("policy", {"policy": ("a",)}),
    ("policy", {"policy": (1, 2)}),
    ("policy", {"policy": POLICY + ("c",)}),
    ("profile", {"profile": FORMAL.decode("utf-8")}),
    ("profile", {"profile": None}),
    ("profile", {"profile": bytearray(FORMAL)}),
    ("issued_at", {"issued_at": None}),
    ("issued_at", {"issued_at": b"2026-12-02T09:30:00Z"}),
]


@pytest.mark.parametrize(
    "name, changes", FORMAL_ARGUMENTS, ids=[f"{n}-{i}" for i, (n, _) in enumerate(FORMAL_ARGUMENTS)]
)
def test_a_builder_argument_of_the_wrong_kind_is_refused_by_name(
    name: str, changes: Dict[str, Any]
) -> None:
    refused = _refused(**changes)
    assert refused.event == "privacy_statement_argument"
    assert name in refused.message


NON_DP_ARGUMENTS: List[Tuple[str, Dict[str, Any]]] = [
    ("non_dp", {"non_dp": ("--x", ["a"])}),
    ("non_dp", {"non_dp": "--x"}),
    ("non_dp", {"non_dp": NonDp(5, ["a"])}),  # type: ignore[arg-type]
    ("non_dp", {"non_dp": NonDp("--x", "abc")}),
    ("non_dp", {"non_dp": NonDp("--x", ["a", "a"])}),
    ("non_dp", {"non_dp": NonDp("--x", [1])}),  # type: ignore[list-item]
    ("non_dp", {"non_dp": NonDp("--x", None)}),  # type: ignore[arg-type]
    ("non_dp", {"non_dp": NonDp("--x", {"a": 1})}),  # type: ignore[arg-type]
    ("non_dp", {"non_dp": NonDp("--x", b"abc")}),  # type: ignore[arg-type]
]


@pytest.mark.parametrize(
    "name, changes",
    NON_DP_ARGUMENTS,
    ids=[f"{n}-{i}" for i, (n, _) in enumerate(NON_DP_ARGUMENTS)],
)
def test_a_non_dp_argument_of_the_wrong_kind_is_refused_by_name(
    name: str, changes: Dict[str, Any]
) -> None:
    refused = _refused_argument(NON_DP_BASE, **changes)
    assert refused.event == "privacy_statement_argument"
    assert name in refused.message


def test_a_refused_argument_never_quotes_its_value() -> None:
    for changes in (
        {"producer": ("secret-1234", "")},
        {"release_record": "secret-1234"},
        {"policy": ("secret-1234",)},
        {"issued_at": ["secret-1234"]},
        {"audits": ["secret-1234"]},
    ):
        assert "secret-1234" not in str(_refused(**changes))
    bad = NonDp("secret-1234", "secret-1234")
    assert "secret-1234" not in str(_refused_argument(NON_DP_BASE, non_dp=bad))


def test_the_documented_argument_kinds_are_accepted() -> None:
    assert _formal(audits=(AUDIT,))["predicate"]["audits"][0]["name"] == "exactMatch"
    assert _formal(audits=(entry for entry in [AUDIT]))["predicate"]["audits"]
    listed = build_release_statement(
        profile=FORMAL,
        release_record=RECORD,
        producer=["fluid profile", "0.45.0"],
        issued_at=ISSUED,
        formal_dp=True,
        policy=list(POLICY),  # type: ignore[arg-type]
    )
    assert listed["predicate"]["producer"] == {"name": "fluid profile", "version": "0.45.0"}
    assert _non_dp(non_dp=NonDp("--x", ("a", "b")))["predicate"]["nonDp"]["checks"] == ["a", "b"]
    assert _formal(audits=[])["predicate"].get("audits") is None


# --- the arguments of check ----------------------------------------------------------------------

CHECK_TYPES: List[Tuple[str, Any]] = [
    ("profile", FORMAL.decode("utf-8")),
    ("profile", bytearray(FORMAL)),
    ("profile", 5),
    ("release_record", RECORD.decode("utf-8")),
    ("release_record", bytearray(RECORD)),
    ("bundle_digest", b"11" * 32),
    ("bundle_digest", 11),
    ("plan_digest", b"22" * 32),
    ("plan_digest", ["22" * 32]),
    ("pinned_profile_digest", b"00" * 32),
    ("pinned_profile_digest", 0),
]


@pytest.mark.parametrize(
    "name, value", CHECK_TYPES, ids=[f"{n}-{i}" for i, (n, _) in enumerate(CHECK_TYPES)]
)
def test_check_raises_a_type_error_naming_the_argument_of_the_wrong_type(
    name: str, value: Any
) -> None:
    written = statement_bytes(_formal())
    arguments: Dict[str, Any] = {name: value}
    with pytest.raises(TypeError, match=name):
        check(written, **arguments)
    # Before any reading: a statement that is not even JSON is not read first.
    with pytest.raises(TypeError, match=name):
        check(b"\xff", **arguments)


@pytest.mark.parametrize("statement", ["{}", None, bytearray(b"{}"), 5, memoryview(b"{}")])
def test_check_raises_a_type_error_for_a_statement_that_is_not_bytes(statement: Any) -> None:
    with pytest.raises(TypeError, match="statement"):
        check(statement)


def test_the_pinned_profile_digest_may_be_bare_hexadecimal_like_the_others() -> None:
    statement = _bundle_statement()
    digest = statement["predicate"]["release"]["digest"]
    hooks = _Composition().hooks()
    assert _check(statement, ledger=hooks, pinned_profile_digest=digest) == ()
    assert _check(statement, ledger=hooks, pinned_profile_digest=digest[len("sha256:") :]) == ()
    assert _names(_check(statement, ledger=hooks, pinned_profile_digest="0" * 64)) == ["bundle-pin"]
    assert _names(_check(statement, ledger=hooks, pinned_profile_digest="sha256:" + "0" * 64)) == [
        "bundle-pin"
    ]


# --- what a refusal says --------------------------------------------------------------------------


def test_a_refusal_for_a_statement_that_would_not_pass_names_each_finding_and_where() -> None:
    document = _profile_1_6()
    document["privacy"]["privacyLoss"]["rho"] = "00.5"
    refused = _refused(profile=_bytes(document))
    assert refused.event == "privacy_statement_invalid"
    assert "schema: " in refused.message
    assert "privacyLoss.rho" in refused.message
    assert "00.5" not in refused.message


def test_a_refusal_lists_every_finding_with_its_detail() -> None:
    refused = _refused(issued_at="2026-02-30T09:30:00Z")
    assert "schema: " in refused.message and "issuedAt" in refused.message
    assert "2026-02-30" not in refused.message


# --- a null privacy block -------------------------------------------------------------------------


def test_a_profile_with_a_null_privacy_is_not_a_profile_without_one() -> None:
    document = json.loads(OUTPUT_CHECKED)
    document["privacy"] = None
    profile = _bytes(document)
    event = _refused(
        profile=profile, release_record=None, formal_dp=False, non_dp=GOOD_NON_DP
    ).event
    assert event == "privacy_statement_non_dp_has_privacy"
    # check reads it the same way: the key being present is what counts.
    found = check(statement_bytes(_non_dp()), profile=profile)
    assert "non-dp" in _names(found), found
    # And a formal release from it has no cover.
    assert _refused(profile=profile).event == "privacy_statement_no_cover"


# --- notes ---------------------------------------------------------------------------------------


def test_notes_lists_each_audit_that_failed_by_its_name() -> None:
    failing = dict(AUDIT, name="aSecond", value="3", threshold="2")
    again = dict(AUDIT, name="zThird", value="0", threshold="1", passesWhen="atLeast")
    statement = _formal(audits=[AUDIT, failing, again])
    reported = notes(statement_bytes(statement))
    failed = [note for note in reported if note.name == "audit-failed"]
    assert [note.detail for note in failed] == ["audit failed: aSecond", "audit failed: zThird"]
    assert "structure-not-public" not in [note.name for note in reported]
    # A passed audit is not listed, and a statement with no audit has none.
    assert [n.name for n in notes(statement_bytes(_formal(audits=[AUDIT])))] == []
    assert [n.name for n in notes(statement_bytes(_formal()))] == []


def test_notes_lists_a_failed_audit_beside_a_release_with_no_guarantee_too() -> None:
    failing = dict(AUDIT, name="aSecond", value="3", threshold="2")
    reported = notes(statement_bytes(_non_dp(audits=[AUDIT, failing])))
    assert [note.name for note in reported] == ["no-formal-guarantee", "audit-failed"]
    assert reported[1].detail == "audit failed: aSecond"


def test_notes_escape_an_audit_name_too() -> None:
    failing = dict(AUDIT, name="a‮bㅤ", value="3", threshold="2")
    reported = notes(statement_bytes(_formal(audits=[failing])))
    assert [note.detail for note in reported] == ["audit failed: a\\u202eb\\u3164"]


def test_notes_escape_invisible_and_blank_characters_with_the_width_their_code_point_needs() -> (
    None
):
    parts = [
        "a\U000e0041b",  # a tag character: Cf, above U+FFFF
        "cㅤd",  # hangul filler: Lo, but blank
        "e⠀f",  # braille blank: So, but blank
        "g️h",  # a variation selector: Mn
        "i͏j",  # combining grapheme joiner: Mn
        "m n",  # a no-break space: Zs
        "o p",  # an em space: Zs
        "qᅟrᅠsﾠt",  # the other fillers
        "u\U0010ffffv",  # unassigned, above U+FFFF
        "plain text, kept",
    ]
    document = _profile_1_6("partial", leaves_out=parts)
    detail = next(
        note.detail
        for note in notes(statement_bytes(_formal(_bytes(document))))
        if note.name == "partial-cover"
    )
    shown = detail[len("leaves out: ") :].split("; ")
    assert shown == [
        "a\\U000e0041b",
        "c\\u3164d",
        "e\\u2800f",
        "g\\ufe0fh",
        "i\\u034fj",
        "m\\u00a0n",
        "o\\u2003p",
        "q\\u115fr\\u1160s\\uffa0t",
        "u\\U0010ffffv",
        "plain text, kept",
    ]


def test_notes_keep_the_marks_a_script_is_written_with() -> None:
    parts = [
        "\u0939\u093f\u0928\u094d\u0926\u0940",  # Devanagari: a vowel sign and a virama, Mn
        "\u05e9\u05b8\u05c1\u05dc\u05d5\u05b9\u05dd",  # Hebrew with points, Mn
        "e\u0301t\u00e9",  # a combining acute after e, then the composed letter
        "k\u20ddl",  # an enclosing circle, Me, draws round its letter
    ]
    written = [unicodedata.normalize("NFC", part) for part in parts]
    document = _profile_1_6("partial", leaves_out=written)
    detail = next(
        note.detail
        for note in notes(statement_bytes(_formal(_bytes(document))))
        if note.name == "partial-cover"
    )
    assert sorted(detail[len("leaves out: ") :].split("; ")) == sorted(written)
    assert "\\u" not in detail


# --- the size of a profile ------------------------------------------------------------------------


def test_a_profile_over_the_bound_is_refused_by_name_without_being_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    written = statement_bytes(_formal())
    monkeypatch.setattr(privacy_statement, "_MAX_PROFILE_BYTES", len(FORMAL) - 1)
    found = check(written, profile=FORMAL, release_record=RECORD)
    assert _names(found) == ["profile-unreadable"], found
    assert "64 MiB" in found[0].detail
    refused = _refused(profile=FORMAL)
    assert refused.event == "privacy_statement_profile_unreadable"
    assert "64 MiB" in refused.message
    # It is the size that is read, never the content: bytes that are not JSON say the size.
    monkeypatch.setattr(privacy_statement, "_MAX_PROFILE_BYTES", 10)
    assert "64 MiB" in _refused(profile=b"{" * 11).message
    assert "JSON" in _refused(profile=b"{" * 10).message


def test_a_profile_at_the_bound_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(privacy_statement, "_MAX_PROFILE_BYTES", len(FORMAL))
    written = statement_bytes(_formal())
    assert check(written, profile=FORMAL, release_record=RECORD) == ()
