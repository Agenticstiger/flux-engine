# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The consumer's side: a state document of format 1-1-0, checked before anything is compared.

The tests pin five things.

* **Format 1-1-0.** ``C1`` is the committed state's own, the slice is named by a digest keyed by
  the blinding value and never by its path, and a signed document covers every other member.
* **The checks against the consumer's own declarations.** A document of format 1-0-0, of another
  table, under another ``G``, with a count outside ``records``, or with an ``S`` or a ``C1`` that
  the block does not give, is refused before any comparison.
* **The owner's signature.** It is checked against the key the consumer holds, never one the
  document names.
* **The replay memory.** An older state of the same owner and table, and a second document for
  one state, are refused; only a document signed by a trusted key is remembered.
* **Record version 2.** A record formed from a document binds the document's digest, the slice
  digest and the owner attestation.
"""

from __future__ import annotations

import base64
import copy
import dataclasses
import errno
import json
import os
import stat
import sys
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence, Tuple

import pytest

from flux_engine.concordance.boundary import consumer as consumer_module
from flux_engine.concordance.boundary import merkle
from flux_engine.concordance.boundary import slice as slice_module
from flux_engine.concordance.boundary.consumer import (
    CLOCK_SKEW_ALLOWANCE_MS,
    CONSUMER_LEDGER_FILENAME,
    ConsumerLedger,
    DocumentState,
    OwnerAttestation,
    check_owner_signature,
    state_from_document,
)
from flux_engine.concordance.boundary.slice import (
    C2_PREFIX,
    SLICE_DIGEST_PREFIX,
    SLICE_SEAL_PREFIX,
    CommittedState,
    slice_content_digest,
    slice_seal,
)
from flux_engine.concordance.boundary.state_document import (
    SLICE_DIGEST_FUNCTION,
    STATE_DOCUMENT_SCHEMA_URL,
    STATE_DOCUMENT_SCHEMA_URL_1_0_0,
    STATE_SIGNATURE_PREFIX,
    StateDocument,
    form_state,
    load_state_document,
    owner_key_id,
    render_state_document,
    state_document,
)
from flux_engine.concordance.compiler import (
    EXTENSION_TRANSPORT_KEY,
    CompiledFidelity,
    compile_fidelity,
)
from flux_engine.concordance.gate import measured_age
from flux_engine.concordance.predicate import expose_from_contract
from flux_engine.concordance.record import (
    RECORD_VERSION_FROM_DOCUMENT,
    Ed25519Signer,
    load_record,
)
from flux_engine.core.errors import FluxError
from flux_engine.stages.verify import state_age_check
from tests.concordance.conftest import published_block

pytestmark = pytest.mark.unit

STAMPED = "2026-09-01T00:00:00.000Z"
OWNER_SEED = bytes(range(1, 33))
OTHER_SEED = bytes(range(33, 65))
WHERE = "the state document"


def _public(seed: bytes) -> bytes:
    return Ed25519Signer(private_key=seed, key_id="_").public_key


def _signer(seed: bytes = OWNER_SEED) -> Ed25519Signer:
    return Ed25519Signer(private_key=seed, key_id="owner")


def _emit_entry(block: Mapping[str, Any]) -> Dict[str, Any]:
    entry = dict(copy.deepcopy(block["emit"]))
    entry[EXTENSION_TRANSPORT_KEY] = copy.deepcopy(block["extension"])
    return entry


def _compiled(block: Mapping[str, Any]) -> CompiledFidelity:
    contract = copy.deepcopy(block["contract"])
    expose = expose_from_contract(contract, block["expose"]["exposeId"])
    return compile_fidelity(contract=contract, emit=_emit_entry(block), expose=expose)


def _form(
    block: Mapping[str, Any], rows: Sequence[Mapping[str, Any]], tmp_path: Path, name: str
) -> CommittedState:
    path = tmp_path / f"{name}.ndjson"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return form_state(
        contract_document=block["contract"],
        emit_entry=_emit_entry(block),
        expose_id=block["expose"]["exposeId"],
        slice_uri=f"file://{path}",
        state_dir=tmp_path / "owner",
        stamped_at=STAMPED,
    )


def _load(document: Mapping[str, Any]) -> StateDocument:
    return load_state_document(json.dumps(document, sort_keys=True).encode("ascii"), where=WHERE)


def _refused(action: Any, code: str = "FLX-5046") -> str:
    with pytest.raises(FluxError) as caught:
        action()
    assert caught.value.code.code == code, str(caught.value)
    return str(caught.value)


@pytest.fixture()
def block() -> Dict[str, Any]:
    return published_block()


@pytest.fixture()
def rows(block: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [dict(row) for row in block["committedSlice"]]


@pytest.fixture()
def compiled(block: Dict[str, Any]) -> CompiledFidelity:
    return _compiled(block)


@pytest.fixture()
def state(block: Dict[str, Any], rows: List[Dict[str, Any]], tmp_path: Path) -> CommittedState:
    return _form(block, rows, tmp_path, "slice")


@pytest.fixture()
def signed(state: CommittedState) -> Dict[str, Any]:
    return state_document(state, signer=_signer())


def _document_state(
    document: Mapping[str, Any], compiled: CompiledFidelity, *, key: bytes | None = None
) -> DocumentState:
    read = _load(document)
    attestation = (
        check_owner_signature(read, key, where=WHERE) if key is not None else OwnerAttestation()
    )
    return state_from_document(read, compiled, where=WHERE, attestation=attestation)


# ---------------------------------------------------------------------------
# Format 1-1-0
# ---------------------------------------------------------------------------


def test_the_document_is_of_format_1_1_0_and_carries_c1_as_the_state_formed_it(
    state: CommittedState,
) -> None:
    document = state_document(state)
    assert document["_schemaURL"] == STATE_DOCUMENT_SCHEMA_URL
    assert document["state"]["C1"] == [entry.to_document() for entry in state.c1]
    assert "signature" not in document


def test_the_slice_is_named_by_a_keyed_digest_and_never_by_its_path(
    state: CommittedState, tmp_path: Path
) -> None:
    text = render_state_document(state)
    listed = json.loads(text)["state"]["slice"]
    assert set(listed) == {"digest", "digestFunction", "firstLine", "lastLine"}
    assert listed["digest"] == state.slice_sealed
    assert listed["digestFunction"] == SLICE_DIGEST_FUNCTION
    assert str(tmp_path) not in text
    assert "file://" not in text


def test_the_slice_digest_is_keyed_so_the_records_alone_do_not_give_it(
    rows: List[Dict[str, Any]],
) -> None:
    """Nobody without the blinding value can recompute it: the unkeyed digest is another value,
    and another blinding value gives another digest over the same records."""
    one, two = bytes(range(100, 132)), bytes(range(140, 172))
    assert slice_seal(rows, one) != slice_seal(rows, two)
    assert slice_seal(rows, one).split(":", 1)[1] != slice_content_digest(rows).split(":", 1)[1]
    assert slice_seal(rows, one) == slice_seal([dict(row) for row in rows], one)


def test_a_signed_document_verifies_against_the_owners_key_and_reads_back_whole(
    signed: Dict[str, Any], compiled: CompiledFidelity, state: CommittedState
) -> None:
    found = _document_state(signed, compiled, key=_public(OWNER_SEED))
    assert found.attestation.key_id == owner_key_id(_public(OWNER_SEED))
    assert signed["signature"]["keyId"] == found.attestation.key_id
    assert (found.ordinal, found.g, found.c2, found.record_count) == (
        state.ordinal,
        state.g,
        state.c2,
        state.record_count,
    )
    assert found.statistic.to_document() == state.statistic.to_document()
    assert found.c1_documents() == [entry.to_document() for entry in state.c1]


@pytest.mark.parametrize(
    "path",
    [("state", "stateOrdinal"), ("state", "committedAt"), ("state", "C2"), ("_producer",)],
)
def test_the_signature_covers_every_other_member(
    signed: Dict[str, Any], path: tuple[str, ...]
) -> None:
    changed = copy.deepcopy(signed)
    node: Any = changed
    for key in path[:-1]:
        node = node[key]
    value = node[path[-1]]
    node[path[-1]] = (
        value + 1
        if isinstance(value, int)
        else (
            "2026-09-02T00:00:00.000Z"
            if path[-1] == "committedAt"
            else ("sha256:" + "1" * 64 if path[-1] == "C2" else "https://example.org/other")
        )
    )
    read = _load(changed)
    message = _refused(lambda: check_owner_signature(read, _public(OWNER_SEED), where=WHERE))
    assert "does not verify" in message


def test_the_signature_is_checked_against_the_key_given_never_the_one_the_document_names(
    state: CommittedState,
) -> None:
    forged = state_document(state, signer=_signer(OTHER_SEED))
    forged["signature"]["keyId"] = owner_key_id(_public(OWNER_SEED))
    read = _load(forged)
    _refused(lambda: check_owner_signature(read, _public(OWNER_SEED), where=WHERE))
    by_other = _load(state_document(state, signer=_signer(OTHER_SEED)))
    message = _refused(lambda: check_owner_signature(by_other, _public(OWNER_SEED), where=WHERE))
    assert "another key" in message


def test_an_unsigned_document_is_refused_when_an_owner_key_is_given(state: CommittedState) -> None:
    read = _load(state_document(state))
    message = _refused(lambda: check_owner_signature(read, _public(OWNER_SEED), where=WHERE))
    assert "carries no owner signature" in message


def test_a_signature_member_is_refused_in_a_document_of_format_1_0_0(
    signed: Dict[str, Any],
) -> None:
    old = copy.deepcopy(signed)
    old["_schemaURL"] = STATE_DOCUMENT_SCHEMA_URL_1_0_0
    del old["state"]["C1"]
    old["state"]["slice"] = {"uri": "file:///s.ndjson", "firstLine": 1, "lastLine": 999}
    _refused(lambda: _load(old), "FLX-5044")
    del old["signature"]
    assert _load(old).schema_url == STATE_DOCUMENT_SCHEMA_URL_1_0_0


def test_an_unknown_digest_function_is_refused(signed: Dict[str, Any]) -> None:
    changed = copy.deepcopy(signed)
    changed["state"]["slice"]["digestFunction"] = "sha256"
    _refused(lambda: _load(changed), "FLX-5044")


@pytest.mark.parametrize("change", ["order", "twice"])
def test_column_commitments_out_of_order_or_twice_are_refused(
    signed: Dict[str, Any], change: str
) -> None:
    changed = copy.deepcopy(signed)
    entries = changed["state"]["C1"]
    if change == "order":
        if len(entries) < 2:
            pytest.skip("one column")
        entries.reverse()
    else:
        entries.append(copy.deepcopy(entries[0]))
    _refused(lambda: _load(changed), "FLX-5044")


# ---------------------------------------------------------------------------
# Checked against the consumer's own declarations
# ---------------------------------------------------------------------------


def test_a_document_of_format_1_0_0_is_refused_with_a_message_to_write_it_again(
    signed: Dict[str, Any], compiled: CompiledFidelity
) -> None:
    old = copy.deepcopy(signed)
    del old["signature"]
    old["_schemaURL"] = STATE_DOCUMENT_SCHEMA_URL_1_0_0
    del old["state"]["C1"]
    old["state"]["slice"] = {"uri": "file:///s.ndjson", "firstLine": 1, "lastLine": 999}
    message = _refused(lambda: _document_state(old, compiled))
    assert "1-0-0" in message and "write it again" in message


def test_a_document_of_another_table_is_refused(
    signed: Dict[str, Any], compiled: CompiledFidelity
) -> None:
    changed = copy.deepcopy(signed)
    del changed["signature"]
    changed["state"]["exposeId"] = "another_table"
    changed["state"]["S"]["exposeId"] = "another_table"
    assert "another table" in _refused(lambda: _document_state(changed, compiled))


def test_a_document_formed_under_other_declarations_is_flx_5011(
    signed: Dict[str, Any], compiled: CompiledFidelity
) -> None:
    changed = copy.deepcopy(signed)
    del changed["signature"]
    changed["state"]["G"] = "sha256:" + "2" * 64
    _refused(lambda: _document_state(changed, compiled), "FLX-5011")


def test_a_count_outside_the_declared_records_is_refused(
    signed: Dict[str, Any], compiled: CompiledFidelity
) -> None:
    changed = copy.deepcopy(signed)
    del changed["signature"]
    count = compiled.block.records.maximum + 1
    changed["state"]["recordCount"] = count
    changed["state"]["S"]["recordCount"] = count
    changed["state"]["slice"]["lastLine"] = changed["state"]["slice"]["firstLine"] + count
    assert "outside the declared records" in _refused(lambda: _document_state(changed, compiled))


def test_a_statistic_missing_a_declared_property_is_refused(
    signed: Dict[str, Any], compiled: CompiledFidelity
) -> None:
    changed = copy.deepcopy(signed)
    del changed["signature"]
    changed["state"]["S"]["properties"].pop()
    _refused(lambda: _document_state(changed, compiled))


def test_a_statistic_with_a_property_the_block_does_not_declare_is_refused(
    signed: Dict[str, Any], compiled: CompiledFidelity
) -> None:
    changed = copy.deepcopy(signed)
    del changed["signature"]
    extra = copy.deepcopy(changed["state"]["S"]["properties"][0])
    extra["propertyId"] = "99:mean:nothing"
    changed["state"]["S"]["properties"].append(extra)
    assert "do not name" in _refused(lambda: _document_state(changed, compiled))


def test_a_property_of_another_kind_is_refused(
    signed: Dict[str, Any], compiled: CompiledFidelity
) -> None:
    changed = copy.deepcopy(signed)
    del changed["signature"]
    entry = changed["state"]["S"]["properties"][0]
    entry["property"] = "support" if entry["property"] != "support" else "mean"
    assert "another kind" in _refused(lambda: _document_state(changed, compiled))


def test_a_group_spelled_another_way_is_refused(
    signed: Dict[str, Any], compiled: CompiledFidelity
) -> None:
    changed = copy.deepcopy(signed)
    del changed["signature"]
    changed["state"]["S"]["properties"][0]["groups"][0]["extra"] = 1
    assert "not spelled" in _refused(lambda: _document_state(changed, compiled))


def test_a_group_with_no_record_is_refused(
    signed: Dict[str, Any], compiled: CompiledFidelity
) -> None:
    changed = copy.deepcopy(signed)
    del changed["signature"]
    changed["state"]["S"]["properties"][0]["groups"][0]["k"] = 0
    _refused(lambda: _document_state(changed, compiled))


def test_column_commitments_for_other_columns_are_refused(
    signed: Dict[str, Any], compiled: CompiledFidelity
) -> None:
    changed = copy.deepcopy(signed)
    del changed["signature"]
    changed["state"]["C1"] = changed["state"]["C1"][:-1] or [
        dict(changed["state"]["C1"][0], column="zz_other")
    ]
    if [entry["column"] for entry in changed["state"]["C1"]] == sorted(compiled.block.columns):
        changed["state"]["C1"][0]["column"] = "aa_other"
    assert "other columns" in _refused(lambda: _document_state(changed, compiled))


def test_column_commitments_over_another_leaf_count_are_refused(
    signed: Dict[str, Any], compiled: CompiledFidelity
) -> None:
    changed = copy.deepcopy(signed)
    del changed["signature"]
    changed["state"]["C1"][0]["leafCount"] += 1
    assert "leaf count" in _refused(lambda: _document_state(changed, compiled))


# ---------------------------------------------------------------------------
# What a consumer remembers
# ---------------------------------------------------------------------------


@pytest.fixture()
def later(block: Dict[str, Any], rows: List[Dict[str, Any]], tmp_path: Path) -> CommittedState:
    """The next state of the same table in the owner's directory: one amount changed."""
    changed = [dict(row) for row in rows]
    changed[0]["amount"] = "3" if changed[0]["amount"] != "3" else "5"
    return _form(block, changed, tmp_path, "later")


def test_an_older_state_of_the_same_owner_is_refused_once_a_later_one_was_remembered(
    state: CommittedState, later: CommittedState, compiled: CompiledFidelity, tmp_path: Path
) -> None:
    assert later.ordinal == state.ordinal + 1
    ledger = ConsumerLedger.for_state_dir(tmp_path / "consumer")
    key = _public(OWNER_SEED)
    newer = _document_state(state_document(later, signer=_signer()), compiled, key=key)
    older = _document_state(state_document(state, signer=_signer()), compiled, key=key)
    ledger.refuse_stale(older, where=WHERE)
    ledger.remember(newer, where=WHERE)
    message = _refused(lambda: ledger.refuse_stale(older, where=WHERE))
    assert f"state {state.ordinal}" in message and f"state {later.ordinal}" in message
    _refused(lambda: ledger.remember(older, where=WHERE))
    ledger.refuse_stale(newer, where=WHERE)
    ledger.remember(newer, where=WHERE)


def test_a_second_document_for_one_state_is_refused(
    signed: Dict[str, Any], compiled: CompiledFidelity, tmp_path: Path
) -> None:
    ledger = ConsumerLedger.for_state_dir(tmp_path / "consumer")
    key = _public(OWNER_SEED)
    first = _document_state(signed, compiled, key=key)
    ledger.remember(first, where=WHERE)
    redated = copy.deepcopy(signed)
    del redated["signature"]
    redated["_producer"] = "https://example.org/another-writer"
    second_unsigned = _load(redated)
    other = state_from_document(
        second_unsigned,
        compiled,
        where=WHERE,
        attestation=OwnerAttestation(key_id=first.attestation.key_id, public_key=key),
    )
    assert other.document_digest != first.document_digest
    assert "another document" in _refused(lambda: ledger.refuse_stale(other, where=WHERE))


def test_a_document_attributed_to_nobody_is_neither_refused_nor_remembered(
    signed: Dict[str, Any], compiled: CompiledFidelity, tmp_path: Path
) -> None:
    ledger = ConsumerLedger.for_state_dir(tmp_path / "consumer")
    unsigned = _document_state(signed, compiled)
    ledger.refuse_stale(unsigned, where=WHERE)
    ledger.remember(unsigned, where=WHERE)
    assert not ledger.path.exists()


def test_the_ledger_is_written_for_the_owner_only_and_holds_no_statistic(
    signed: Dict[str, Any], compiled: CompiledFidelity, tmp_path: Path
) -> None:
    ledger = ConsumerLedger.for_state_dir(tmp_path / "consumer")
    found = _document_state(signed, compiled, key=_public(OWNER_SEED))
    ledger.remember(found, where=WHERE)
    assert ledger.path.name == CONSUMER_LEDGER_FILENAME
    assert stat.S_IMODE(os.stat(ledger.path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(ledger.directory).st_mode) == 0o700
    held = json.loads(ledger.path.read_text(encoding="utf-8"))
    assert held == {
        "ledgerVersion": 1,
        "owners": [
            {
                "ownerKey": found.attestation.key_id,
                "exposeId": found.expose_id,
                "stateOrdinal": found.ordinal,
                "G": found.g,
                "documentDigest": found.document_digest,
            }
        ],
    }


@pytest.mark.parametrize("text", ["not json", "[]", '{"ledgerVersion": 2, "owners": []}'])
def test_a_ledger_that_is_not_one_is_refused_not_read_as_empty(
    signed: Dict[str, Any], compiled: CompiledFidelity, tmp_path: Path, text: str
) -> None:
    ledger = ConsumerLedger.for_state_dir(tmp_path / "consumer")
    ledger.directory.mkdir(parents=True)
    ledger.path.write_text(text, encoding="utf-8")
    found = _document_state(signed, compiled, key=_public(OWNER_SEED))
    _refused(lambda: ledger.refuse_stale(found, where=WHERE))


# ---------------------------------------------------------------------------
# Record version 2
# ---------------------------------------------------------------------------


def test_a_record_formed_from_a_document_is_version_2_and_binds_the_document(
    signed: Dict[str, Any], compiled: CompiledFidelity
) -> None:
    from flux_engine.concordance.record import SyntheticReference, build_record
    from flux_engine.concordance.verifier import ClearStatistic

    found = _document_state(signed, compiled, key=_public(OWNER_SEED))
    rows = [dict(row) for row in published_block()["committedSlice"]]
    evaluation = ClearStatistic(compiled=compiled, committed=found, synthetic_rows=rows).evaluate()
    record = build_record(
        compiled=compiled,
        committed=found,
        evaluation=evaluation,
        synthetic=SyntheticReference(
            output_digest="sha256:" + "3" * 64, rows=len(rows), generator_digest="g"
        ),
        product_ref="library",
        fluid_version="*",
        contract_digest="",
        check_ordinal=1,
        signer=_signer(OTHER_SEED),
    )
    document = record.to_document()
    assert document["recordVersion"] == RECORD_VERSION_FROM_DOCUMENT
    held = document["committedState"]
    assert held["documentDigest"] == found.document_digest
    assert held["sliceDigest"] == signed["state"]["slice"]["digest"]
    assert held["ownerAttestation"] == {
        "keyId": owner_key_id(_public(OWNER_SEED)),
        "publicKey": _public(OWNER_SEED).hex(),
    }
    assert held["C1"] == signed["state"]["C1"]
    assert held["checkOrdinal"] == 1
    assert load_record(document).document["recordVersion"] == 2
    broken = dict(document)
    broken["committedState"] = {k: v for k, v in held.items() if k != "documentDigest"}
    _refused(lambda: load_record(broken), "FLX-8002")


# ---------------------------------------------------------------------------
# The age rule and its clock skew
# ---------------------------------------------------------------------------

NOW_MS = 1_800_000_000_000


def _with_allowance(committed_at_ms: int, now_ms: int, max_age_ms: int | None) -> Any:
    return measured_age(
        committed_at_ms, now_ms, max_age_ms, future_allowance_ms=CLOCK_SKEW_ALLOWANCE_MS
    )


@pytest.mark.parametrize("decide", [_with_allowance, state_age_check], ids=["gate", "verify"])
def test_a_time_exactly_the_allowance_ahead_is_fresh_and_one_millisecond_more_is_refused(
    decide: Any,
) -> None:
    """Both stages draw the line at 300000 ms ahead: that is age zero, one more is refused."""
    assert CLOCK_SKEW_ALLOWANCE_MS == 300_000
    fresh, detail = decide(NOW_MS + 300_000, NOW_MS, 0)
    assert fresh is True
    assert "0 ms old" in detail
    fresh, detail = decide(NOW_MS + 300_001, NOW_MS, None)
    assert fresh is False
    assert detail.endswith("by more than the allowed 300000 ms (5 minutes) of clock skew")


def test_without_an_allowance_any_time_ahead_is_refused_with_no_skew_clause() -> None:
    """The one age rule allows no skew unless the caller names it."""
    fresh, detail = measured_age(NOW_MS + 1, NOW_MS, None)
    assert fresh is False
    assert "dated after the instant it is being checked at" in detail
    assert "clock skew" not in detail
    assert measured_age(NOW_MS, NOW_MS, 0)[0] is True
    assert measured_age(NOW_MS - 5, NOW_MS, 4)[0] is False


# ---------------------------------------------------------------------------
# The owner's signature, the format and the spelling of the document
# ---------------------------------------------------------------------------

_BASE64_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"


def _spelled_another_way(signature: str) -> str:
    """The same 64 bytes in base64, with the four unread low bits of the last character set."""
    body, last = signature[:-3], signature[-3]
    return body + _BASE64_ALPHABET[_BASE64_ALPHABET.index(last) + 1] + "=="


def test_a_document_of_format_1_0_0_is_refused_first_even_with_an_owner_key_given(
    signed: Dict[str, Any],
) -> None:
    """The format is judged before the signature, so an old document is told to be written again."""
    old = copy.deepcopy(signed)
    del old["signature"]
    old["_schemaURL"] = STATE_DOCUMENT_SCHEMA_URL_1_0_0
    del old["state"]["C1"]
    old["state"]["slice"] = {"uri": "file:///s.ndjson", "firstLine": 1, "lastLine": 999}
    read = _load(old)
    message = _refused(lambda: check_owner_signature(read, _public(OWNER_SEED), where=WHERE))
    assert "1-0-0" in message and "write it again" in message


def test_a_valid_signature_under_another_key_id_than_the_owners_is_refused(
    signed: Dict[str, Any],
) -> None:
    """The key id is no part of what is signed, so it must equal the owner key's name itself."""
    key = _public(OWNER_SEED)
    genuine = _load(signed)
    assert check_owner_signature(genuine, key, where=WHERE).key_id == owner_key_id(key)
    renamed = copy.deepcopy(signed)
    renamed["signature"]["keyId"] = owner_key_id(_public(OTHER_SEED))
    read = _load(renamed)
    assert read.document_digest != genuine.document_digest
    message = _refused(lambda: check_owner_signature(read, key, where=WHERE))
    assert "is signed by another key than the owner key given" in message


def test_a_signature_spelled_in_non_canonical_base64_is_refused_when_the_document_is_read(
    signed: Dict[str, Any],
) -> None:
    """A respelling decodes to the same bytes and so verifies, but it is another document."""
    changed = copy.deepcopy(signed)
    changed["signature"]["sig"] = _spelled_another_way(signed["signature"]["sig"])
    assert changed["signature"]["sig"] != signed["signature"]["sig"]
    assert base64.b64decode(changed["signature"]["sig"]) == base64.b64decode(
        signed["signature"]["sig"]
    )
    message = _refused(lambda: _load(changed), "FLX-5044")
    assert "has a signature that is not in canonical base64 at signature.sig" in message


def test_after_a_renamed_copy_and_a_respelled_copy_are_refused_the_genuine_one_is_remembered(
    signed: Dict[str, Any], compiled: CompiledFidelity, tmp_path: Path
) -> None:
    """Refusing the two copies leaves nothing behind that would refuse the genuine document."""
    key = _public(OWNER_SEED)
    ledger = ConsumerLedger.for_state_dir(tmp_path / "consumer")
    renamed = copy.deepcopy(signed)
    renamed["signature"]["keyId"] = owner_key_id(_public(OTHER_SEED))
    respelled = copy.deepcopy(signed)
    respelled["signature"]["sig"] = _spelled_another_way(signed["signature"]["sig"])
    _refused(lambda: _document_state(renamed, compiled, key=key))
    _refused(lambda: _load(respelled), "FLX-5044")
    assert not ledger.path.exists()
    found = _document_state(signed, compiled, key=key)
    ledger.refuse_stale(found, where=WHERE)
    ledger.remember(found, where=WHERE)
    held = json.loads(ledger.path.read_text(encoding="utf-8"))
    assert [entry["documentDigest"] for entry in held["owners"]] == [found.document_digest]
    ledger.refuse_stale(found, where=WHERE)


@pytest.mark.parametrize("place", [(), ("state",), ("state", "S")], ids=["top", "state", "S"])
def test_two_keys_that_are_one_in_normal_form_c_are_refused_and_neither_is_named(
    signed: Dict[str, Any], place: tuple[str, ...]
) -> None:
    """The digest and the signature are taken over normal form C, where the two keys are one."""
    changed = copy.deepcopy(signed)
    node: Any = changed
    for key in place:
        node = node[key]
    node["e\u0301"] = 1
    node["\u00e9"] = 2
    message = _refused(lambda: _load(changed), "FLX-5044")
    assert "two keys that are one in Unicode normal form C" in message
    for spelled in ("e\u0301", "\u00e9", "u0301", "u00e9"):
        assert spelled not in message


def test_one_extra_key_is_refused_for_what_it_is_and_not_as_a_twin(signed: Dict[str, Any]) -> None:
    """A single such key is an unknown member; only a pair is read as a twin."""
    changed = copy.deepcopy(signed)
    changed["e\u0301"] = 1
    changed["f"] = 2
    message = _refused(lambda: _load(changed), "FLX-5044")
    assert "normal form C" not in message


# ---------------------------------------------------------------------------
# Levels the declarations do not name
# ---------------------------------------------------------------------------


def _property_with(changed: Dict[str, Any], name: str, *, grouped: bool) -> Dict[str, Any]:
    found = [
        entry
        for entry in changed["state"]["S"]["properties"]
        if entry["property"] == name and (entry["groups"][0]["group"] != "") is grouped
    ]
    assert len(found) == 1
    return found[0]


def test_a_group_the_declarations_do_not_name_is_refused(
    signed: Dict[str, Any], compiled: CompiledFidelity
) -> None:
    """The market column declares ie and uk, so a group for any other market was not formed here."""
    changed = copy.deepcopy(signed)
    del changed["signature"]
    entry = _property_with(changed, "mean", grouped=True)
    assert {group["group"] for group in entry["groups"]} == {"ie", "uk"}
    entry["groups"][0]["group"] = "fr"
    message = _refused(lambda: _document_state(changed, compiled))
    assert "has a group the declarations do not name at state.S.properties[" in message
    assert "'fr'" not in message and '"fr"' not in message


def test_a_support_level_the_declarations_do_not_name_is_refused(
    signed: Dict[str, Any], compiled: CompiledFidelity
) -> None:
    """A support that lists a level outside the declared ones was not formed from the records."""
    changed = copy.deepcopy(signed)
    del changed["signature"]
    entry = _property_with(changed, "support", grouped=False)
    assert entry["groups"][0]["support"] == ["ie", "uk"]
    entry["groups"][0]["support"] = ["ie", "uk", "xx"]
    message = _refused(lambda: _document_state(changed, compiled))
    assert "has a level the declarations do not name at state.S.properties[" in message
    assert "xx" not in message


# ---------------------------------------------------------------------------
# The slice digest is read, never recomputed
# ---------------------------------------------------------------------------


def test_a_state_is_formed_from_a_document_without_recomputing_the_slice_digest(
    signed: Dict[str, Any], compiled: CompiledFidelity, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The consumer holds no records and no blinding value, so nothing here may seal a slice."""
    from flux_engine.concordance.record import SyntheticReference, build_record
    from flux_engine.concordance.verifier import ClearStatistic

    original = slice_module.slice_seal

    def forbidden(*_args: Any, **_kwargs: Any) -> str:
        raise AssertionError("the slice digest was recomputed")

    for name, module in list(sys.modules.items()):
        if name.startswith(("flux_engine", "tests")) and vars(module).get("slice_seal") is original:
            monkeypatch.setattr(module, "slice_seal", forbidden)
    other = "hmac-sha256:" + "5" * 64
    changed = copy.deepcopy(signed)
    del changed["signature"]
    changed["state"]["slice"]["digest"] = other
    found = _document_state(changed, compiled)
    assert found.slice_digest == other
    rows = [dict(row) for row in published_block()["committedSlice"]]
    record = build_record(
        compiled=compiled,
        committed=found,
        evaluation=ClearStatistic(
            compiled=compiled, committed=found, synthetic_rows=rows
        ).evaluate(),
        synthetic=SyntheticReference(
            output_digest="sha256:" + "3" * 64, rows=len(rows), generator_digest="g"
        ),
        product_ref="library",
        fluid_version="*",
        contract_digest="",
        check_ordinal=1,
        signer=_signer(OTHER_SEED),
    )
    assert record.to_document()["committedState"]["sliceDigest"] == other


def test_the_domain_tags_are_all_different_and_none_is_a_prefix_of_another() -> None:
    """A digest under one tag can never be read as a digest under another."""
    tags = {
        name: value
        for name, value in vars(merkle).items()
        if isinstance(value, bytes) and value.endswith(b"\x00")
    }
    assert len(tags) >= 3
    tags.update(
        C2_PREFIX=C2_PREFIX,
        SLICE_DIGEST_PREFIX=SLICE_DIGEST_PREFIX,
        SLICE_SEAL_PREFIX=SLICE_SEAL_PREFIX,
        STATE_SIGNATURE_PREFIX=STATE_SIGNATURE_PREFIX,
    )
    assert len(set(tags.values())) == len(tags)
    for one, tag in tags.items():
        for another, other in tags.items():
            if one != another:
                assert not other.startswith(tag), (one, another)


# ---------------------------------------------------------------------------
# The ledger: its entries, its lock and its file
# ---------------------------------------------------------------------------


def _remembered(
    signed: Dict[str, Any], compiled: CompiledFidelity, tmp_path: Path
) -> tuple[ConsumerLedger, DocumentState]:
    ledger = ConsumerLedger.for_state_dir(tmp_path / "consumer")
    found = _document_state(signed, compiled, key=_public(OWNER_SEED))
    ledger.remember(found, where=WHERE)
    return ledger, found


def _entries(ledger: ConsumerLedger) -> List[Dict[str, Any]]:
    owners: List[Dict[str, Any]] = json.loads(ledger.path.read_text(encoding="utf-8"))["owners"]
    return owners


def test_the_same_state_under_other_declarations_replaces_the_entry(
    signed: Dict[str, Any], compiled: CompiledFidelity, tmp_path: Path
) -> None:
    """The same records written again under changed declarations are a new statistic, not a second word."""
    ledger, first = _remembered(signed, compiled, tmp_path)
    again = dataclasses.replace(first, g="sha256:" + "2" * 64, document_digest="sha256:" + "4" * 64)
    ledger.refuse_stale(again, where=WHERE)
    ledger.remember(again, where=WHERE)
    assert _entries(ledger) == [
        {
            "ownerKey": first.attestation.key_id,
            "exposeId": first.expose_id,
            "stateOrdinal": first.ordinal,
            "G": again.g,
            "documentDigest": again.document_digest,
        }
    ]


def test_another_document_for_one_state_under_one_declaration_is_refused_and_changes_nothing(
    signed: Dict[str, Any], compiled: CompiledFidelity, tmp_path: Path
) -> None:
    """Under one ``G`` a state has one document."""
    ledger, first = _remembered(signed, compiled, tmp_path)
    before = ledger.path.read_bytes()
    second = dataclasses.replace(first, document_digest="sha256:" + "4" * 64)
    assert "is another document for state" in _refused(lambda: ledger.remember(second, where=WHERE))
    assert ledger.path.read_bytes() == before


def test_a_lower_state_is_refused_whatever_declarations_it_was_formed_under(
    signed: Dict[str, Any], compiled: CompiledFidelity, tmp_path: Path
) -> None:
    """Another ``G`` excuses a second document for one state, never an older state."""
    ledger, first = _remembered(signed, compiled, tmp_path)
    later = dataclasses.replace(first, ordinal=first.ordinal + 4)
    ledger.remember(later, where=WHERE)
    older = dataclasses.replace(first, ordinal=first.ordinal + 3, g="sha256:" + "2" * 64)
    before = ledger.path.read_bytes()
    assert "has already seen state" in _refused(lambda: ledger.remember(older, where=WHERE))
    assert ledger.path.read_bytes() == before


@pytest.mark.skipif(os.name != "posix", reason="needs flock")
def test_the_ledger_is_held_under_an_exclusive_lock_while_it_is_changed(
    signed: Dict[str, Any], compiled: CompiledFidelity, tmp_path: Path
) -> None:
    """A second holder of the lock file cannot take it inside ``_exclusive``, and can after."""
    import fcntl

    ledger, _ = _remembered(signed, compiled, tmp_path)
    lock = ledger.directory / consumer_module._LEDGER_LOCK_FILENAME
    descriptor = os.open(str(lock), os.O_RDWR)
    try:
        with ledger._exclusive():
            with pytest.raises(BlockingIOError):
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        os.close(descriptor)


def test_the_ledger_is_written_through_the_atomic_writer_for_the_owner_only(
    signed: Dict[str, Any],
    compiled: CompiledFidelity,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The write is flushed to the drive, and the file is ``0600`` whatever the umask."""
    seen: Dict[str, Any] = {}
    real = consumer_module.write_bytes_atomic

    def spy(path: Any, data: bytes, **kwargs: Any) -> Any:
        seen.update(kwargs)
        return real(path, data, **kwargs)

    monkeypatch.setattr(consumer_module, "write_bytes_atomic", spy)
    previous = os.umask(0)
    try:
        ledger, _ = _remembered(signed, compiled, tmp_path)
    finally:
        os.umask(previous)
    assert seen == {"to_drive": True, "mode": 0o600}
    assert stat.S_IMODE(os.stat(ledger.path).st_mode) == 0o600


def test_a_ledger_that_cannot_be_written_is_refused_and_leaves_the_file_and_no_staged_copy(
    signed: Dict[str, Any],
    compiled: CompiledFidelity,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A write that fails at the rename changes nothing the next check reads."""
    ledger, first = _remembered(signed, compiled, tmp_path)
    before = ledger.path.read_bytes()
    listing = sorted(entry.name for entry in ledger.directory.iterdir())
    real = os.replace

    def failing(source: Any, target: Any, *args: Any, **kwargs: Any) -> None:
        if Path(target) == ledger.path:
            raise OSError(errno.EIO, "Input/output error")
        real(source, target, *args, **kwargs)

    monkeypatch.setattr("flux_engine.safeio.os.replace", failing)
    later = dataclasses.replace(first, ordinal=first.ordinal + 1)
    message = _refused(lambda: ledger.remember(later, where=WHERE))
    assert "could not be written" in message
    assert ledger.path.read_bytes() == before
    assert sorted(entry.name for entry in ledger.directory.iterdir()) == listing


def _ledger_text(found: DocumentState, **changes: Any) -> str:
    entry = {
        "ownerKey": found.attestation.key_id,
        "exposeId": found.expose_id,
        "stateOrdinal": found.ordinal,
        "G": found.g,
        "documentDigest": found.document_digest,
    }
    entry.update(changes)
    return json.dumps({"ledgerVersion": 1, "owners": [entry]})


def _hostile(case: str, found: DocumentState) -> tuple[str, str]:
    if case == "deep":
        return "[" * 100_000, "is not JSON"
    if case == "digits":
        return '{"ledgerVersion": ' + "9" * 5_000 + ', "owners": []}', "is not JSON"
    shape = "is not a consumer ledger of the version this build reads"
    if case == "large ordinal":
        return _ledger_text(found, stateOrdinal=2**53), shape
    if case == "zero ordinal":
        return _ledger_text(found, stateOrdinal=0), shape
    if case == "negative ordinal":
        return _ledger_text(found, stateOrdinal=-1), shape
    return _ledger_text(found) + " " * 200, "is larger than 64 bytes"


@pytest.mark.parametrize(
    "case",
    ["deep", "digits", "large ordinal", "zero ordinal", "negative ordinal", "oversize"],
)
def test_a_hostile_ledger_is_refused_not_read_as_empty(
    signed: Dict[str, Any],
    compiled: CompiledFidelity,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    """A ledger too large, too deep, too long in a number or out of range is not a ledger."""
    monkeypatch.setattr(consumer_module, "_LEDGER_MAX_BYTES", 64 if case == "oversize" else 2**24)
    ledger = ConsumerLedger.for_state_dir(tmp_path / "consumer")
    found = _document_state(signed, compiled, key=_public(OWNER_SEED))
    text, expected = _hostile(case, found)
    ledger.directory.mkdir(parents=True)
    ledger.path.write_text(text, encoding="utf-8")
    assert expected in _refused(lambda: ledger.refuse_stale(found, where=WHERE))
    assert expected in _refused(lambda: ledger.remember(found, where=WHERE))


def test_the_largest_ordinal_a_document_holds_is_read(
    signed: Dict[str, Any], compiled: CompiledFidelity, tmp_path: Path
) -> None:
    """2**53 - 1 is in range: the ledger is read, and a lower state is refused against it."""
    ledger = ConsumerLedger.for_state_dir(tmp_path / "consumer")
    found = _document_state(signed, compiled, key=_public(OWNER_SEED))
    ledger.directory.mkdir(parents=True)
    ledger.path.write_text(_ledger_text(found, stateOrdinal=2**53 - 1), encoding="utf-8")
    assert "has already seen state" in _refused(lambda: ledger.refuse_stale(found, where=WHERE))


def test_a_path_in_a_ledger_refusal_is_printed_with_its_control_characters_written_out(
    signed: Dict[str, Any], compiled: CompiledFidelity, tmp_path: Path
) -> None:
    """A state directory named with a line break cannot break the line of a refusal."""
    state_dir = tmp_path / "con\nsumer"
    ledger = ConsumerLedger.for_state_dir(state_dir)
    found = _document_state(signed, compiled, key=_public(OWNER_SEED))
    ledger.directory.mkdir(parents=True)
    ledger.path.write_text("not json", encoding="utf-8")
    message = _refused(lambda: ledger.refuse_stale(found, where=WHERE))
    assert "con\\u000asumer" in message and "con\nsumer" not in message


# ---------------------------------------------------------------------------
# An owner key of small order
# ---------------------------------------------------------------------------

_P = 2**255 - 19
_D = -121665 * pow(121666, -1, _P) % _P


def _sum(one: Tuple[int, int], other: Tuple[int, int]) -> Tuple[int, int]:
    """The sum of two points of edwards25519, by the addition law of RFC 8032."""
    (x1, y1), (x2, y2) = one, other
    product = _D * x1 * x2 * y1 * y2 % _P
    return (
        (x1 * y2 + x2 * y1) * pow(1 + product, -1, _P) % _P,
        (y1 * y2 + x1 * x2) * pow(1 - product, -1, _P) % _P,
    )


def _xs(y: int) -> List[int]:
    """Every x with (x, y) on the curve."""
    square = (y * y - 1) * pow(_D * y * y + 1, -1, _P) % _P
    root = pow(square, (_P + 3) // 8, _P)
    if root * root % _P != square:
        root = root * pow(2, (_P - 1) // 4, _P) % _P
    return sorted({root, -root % _P}) if root * root % _P == square else []


def _small_order_encodings() -> List[bytes]:
    """Every 32-byte encoding of a y below 2**255 whose points have an order that divides 8."""
    found = []
    for encoded in consumer_module._SMALL_ORDER_KEYS:
        y = int.from_bytes(encoded, "little")
        xs = _xs(y % _P)
        assert xs, encoded.hex()
        for x in xs:
            point = (x, y % _P)
            for _ in range(3):
                point = _sum(point, point)
            assert point == (0, 1), encoded.hex()
        found.append(encoded)
    return found


def test_the_listed_keys_are_all_the_points_of_small_order_and_their_second_spellings() -> None:
    encodings = _small_order_encodings()
    ys = {int.from_bytes(encoded, "little") for encoded in encodings}
    # Eight points in all: the identity, one of order 2, two of order 4 and four of order 8.
    assert len({(x, y % _P) for y in ys for x in _xs(y % _P)}) == 8
    assert all(y + _P in ys for y in ys if y + _P < 2**255)


@pytest.mark.parametrize("sign", [0, 0x80])
def test_an_owner_key_of_small_order_is_refused_whatever_was_signed(
    signed: Dict[str, Any], sign: int
) -> None:
    for encoded in _small_order_encodings():
        key = encoded[:31] + bytes([encoded[31] | sign])
        document = copy.deepcopy(signed)
        document["signature"]["keyId"] = owner_key_id(key)
        read = _load(document)
        message = _refused(lambda read=read, key=key: check_owner_signature(read, key, where=WHERE))
        assert "small order" in message
