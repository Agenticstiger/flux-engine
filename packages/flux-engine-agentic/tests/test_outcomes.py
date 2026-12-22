# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The outcome store: keys, index lines, the write order, torn tails and what a reader refuses."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Callable, Dict, List

import pytest
from chat_stub import MODEL, honouring
from stub_server import Script, Stub

from flux_engine.core.errors import FluxError
from flux_engine_agentic import outcomes
from flux_engine_agentic.client import ModelClient
from flux_engine_agentic.endpoint import Endpoint
from flux_engine_agentic.outcomes import (
    INDEX_FILE,
    KIND_ANSWER,
    KIND_BUDGET_REFUSAL,
    MAX_LINE_BYTES,
    MAX_OUTCOME_BYTES,
    OUTCOMES_DIR,
    CallKey,
    OutcomeStore,
    StoredOutcome,
    budget_refusal_record,
)
from flux_engine_agentic.runner import Call, Judgement, Runner
from flux_stats.privacy_statement import jcs_bytes

pytestmark = pytest.mark.unit

Make = Callable[[Script], Stub]

PIN = "local/test-model@sha256:" + "ab" * 32
DIGEST_A = "sha256:" + "aa" * 32
DIGEST_B = "sha256:" + "bb" * 32
PATH = ("sim", "s", "agentic", "scenario", "subject", 0, 0)
ANSWER = b'{"model":"m","choices":[]}'


def _key(path: Any = PATH, pin: str = PIN, prompt: str = DIGEST_A, policy: str = DIGEST_B) -> Any:
    return CallKey(tuple(path), pin, prompt, policy)


def _numbered(number: int) -> CallKey:
    return _key(("sim", "s", "agentic", "scenario", "subject", number, 0))


def _writer(where: Path) -> OutcomeStore:
    return OutcomeStore.open(where, writer=True)


def _record(store: OutcomeStore, key: CallKey, body: bytes = ANSWER) -> StoredOutcome:
    return store.record(key, KIND_ANSWER, body, model="m", requested=64, used=3)


def _code(error: pytest.ExceptionInfo[FluxError]) -> str:
    return str(error.value.code.code)


def _refuses(code: str, action: Callable[[], Any]) -> None:
    with pytest.raises(FluxError) as caught:
        action()
    assert _code(caught) == code


def _store_with_lines(where: Path, count: int = 1) -> List[bytes]:
    store = _writer(where)
    for number in range(count):
        _record(store, _numbered(number), ANSWER + bytes([number]) if number else ANSWER)
    return (where / INDEX_FILE).read_bytes().split(b"\n")[:-1]


def _set_index(where: Path, data: bytes) -> None:
    (where / INDEX_FILE).write_bytes(data)


def _one_line(where: Path) -> Dict[str, Any]:
    document: Dict[str, Any] = json.loads(_store_with_lines(where)[0])
    return document


def _jcs_line(document: Dict[str, Any]) -> bytes:
    return jcs_bytes(document) + b"\n"


# -- the key ----------------------------------------------------------------------------------


def test_a_keys_digest_is_the_sha256_of_the_canonical_json_of_its_document() -> None:
    key = _key()
    expected = "sha256:" + hashlib.sha256(jcs_bytes(key.document())).hexdigest()
    assert key.digest() == expected
    assert key.document() == {
        "modelPin": PIN,
        "policyDigest": DIGEST_B,
        "promptDigest": DIGEST_A,
        "seedPath": list(PATH),
    }


def test_a_change_to_any_member_of_a_key_is_another_digest() -> None:
    base = _key().digest()
    assert _key(prompt=DIGEST_B).digest() != base
    assert _key(policy=DIGEST_A).digest() != base
    assert _key(pin=PIN + "x").digest() != base
    assert _key(path=PATH + (1,)).digest() != base


@pytest.mark.parametrize(
    "path",
    [
        (),
        tuple(range(17)),
        ("a", True),
        ("a", -1),
        ("a", 1.5),
        ("a", 2**53),
        ("a", None),
        ("",),
        ("x" * 257,),
        ("line\nfeed",),
        ("tab\there",),
        ("nul\x00",),
        ["a", "b"],
    ],
)
def test_a_key_refuses_a_seed_path_that_is_not_one_to_sixteen_printable_parts(path: Any) -> None:
    _refuses("FLX-4119", lambda: CallKey(path, PIN, DIGEST_A, DIGEST_B))


def test_a_key_takes_a_path_of_sixteen_parts_and_a_part_of_256_characters() -> None:
    assert _key(path=tuple(range(16))).digest().startswith("sha256:")
    assert _key(path=("x" * 256,)).digest().startswith("sha256:")


@pytest.mark.parametrize("pin", ["", "x" * 601, "caf\u00e9", "bad\npin"])
def test_a_key_refuses_a_model_pin_that_is_not_printable_ascii_of_1_to_600(pin: str) -> None:
    _refuses("FLX-4119", lambda: _key(pin=pin))


@pytest.mark.parametrize(
    "digest",
    [
        "",
        "sha256:" + "A" * 64,
        "sha256:" + "a" * 63,
        "sha256:" + "a" * 65,
        "sha512:" + "a" * 64,
        "a" * 64,
        "sha256:" + "a" * 64 + "\n",
    ],
)
def test_a_key_refuses_a_prompt_or_a_policy_digest_that_is_not_sha256_and_lowercase_hex(
    digest: str,
) -> None:
    _refuses("FLX-4119", lambda: _key(prompt=digest))
    _refuses("FLX-4119", lambda: _key(policy=digest))


def test_from_document_reads_back_the_document_of_a_key() -> None:
    key = _key()
    assert CallKey.from_document(key.document()) == key


@pytest.mark.parametrize("drop", ["modelPin", "policyDigest", "promptDigest", "seedPath"])
def test_from_document_refuses_a_missing_member(drop: str) -> None:
    document = _key().document()
    del document[drop]
    _refuses("FLX-4119", lambda: CallKey.from_document(document))


def test_from_document_refuses_an_extra_member_a_non_object_and_a_seed_path_that_is_no_list() -> (
    None
):
    document = _key().document()
    _refuses("FLX-4119", lambda: CallKey.from_document({**document, "extra": 1}))
    _refuses("FLX-4119", lambda: CallKey.from_document([document]))
    _refuses("FLX-4119", lambda: CallKey.from_document({**document, "seedPath": "abc"}))


# -- the stored outcome -----------------------------------------------------------------------


def _descriptor(tmp_path: Path, body: bytes = ANSWER) -> Any:
    return _writer(tmp_path).record(
        _numbered(99), KIND_ANSWER, body, model="m", requested=1, used=1
    )


def test_model_identity_is_present_exactly_for_an_answer(tmp_path: Path) -> None:
    descriptor = _descriptor(tmp_path).descriptor
    key = _key()
    StoredOutcome(key, KIND_ANSWER, descriptor, "m", 8, None)
    for kind in ("timeout", "transportError", KIND_BUDGET_REFUSAL):
        StoredOutcome(key, kind, descriptor, None, 8, None)
        _refuses("FLX-4119", lambda kind=kind: StoredOutcome(key, kind, descriptor, "m", 8, None))
    _refuses("FLX-4119", lambda: StoredOutcome(key, KIND_ANSWER, descriptor, None, 8, None))
    _refuses("FLX-4119", lambda: StoredOutcome(key, KIND_ANSWER, descriptor, "", 8, None))
    _refuses("FLX-4119", lambda: StoredOutcome(key, KIND_ANSWER, descriptor, "a\nb", 8, None))
    _refuses("FLX-4119", lambda: StoredOutcome(key, KIND_ANSWER, descriptor, "m" * 513, 8, None))


@pytest.mark.parametrize("requested", [0, -1, 65537, True, 1.5, None])
def test_tokens_requested_are_a_whole_number_from_1_to_65536(
    tmp_path: Path, requested: Any
) -> None:
    descriptor = _descriptor(tmp_path).descriptor
    _refuses(
        "FLX-4119",
        lambda: StoredOutcome(_key(), KIND_ANSWER, descriptor, "m", requested, None),
    )


def test_tokens_requested_take_both_ends_of_their_range(tmp_path: Path) -> None:
    descriptor = _descriptor(tmp_path).descriptor
    for requested in (1, 65536):
        assert StoredOutcome(_key(), KIND_ANSWER, descriptor, "m", requested, None).requested


@pytest.mark.parametrize("used", [-1, True, 1.5, "3", 2**53])
def test_tokens_used_are_a_whole_number_or_none(tmp_path: Path, used: Any) -> None:
    descriptor = _descriptor(tmp_path).descriptor
    _refuses("FLX-4119", lambda: StoredOutcome(_key(), KIND_ANSWER, descriptor, "m", 8, used))


def test_a_kind_outside_the_four_is_refused(tmp_path: Path) -> None:
    descriptor = _descriptor(tmp_path).descriptor
    _refuses("FLX-4119", lambda: StoredOutcome(_key(), "refusal", descriptor, None, 8, None))


def test_charged_is_what_was_requested_and_zero_for_a_budget_refusal(tmp_path: Path) -> None:
    descriptor = _descriptor(tmp_path).descriptor
    answered = StoredOutcome(_key(), KIND_ANSWER, descriptor, "m", 80, 3)
    timed_out = StoredOutcome(_key(), "timeout", descriptor, None, 80, None)
    refused = StoredOutcome(_key(), KIND_BUDGET_REFUSAL, descriptor, None, 80, None)
    assert (answered.charged, timed_out.charged, refused.charged) == (80, 80, 0)


def test_a_budget_refusal_record_takes_only_the_two_budget_codes() -> None:
    for reason in ("TOKEN_BUDGET_EXCEEDED", "WINDOW_BUDGET_EXCEEDED"):
        assert budget_refusal_record(reason) == jcs_bytes(
            {"kind": "budgetRefusal", "reason": reason}
        )
    for reason in ("MODEL_NOT_ALLOWED", "", "token_budget_exceeded", "ALLOWED"):
        _refuses("FLX-4119", lambda reason=reason: budget_refusal_record(reason))


# -- record, get, read ------------------------------------------------------------------------


def test_a_recorded_outcome_is_got_by_its_key_and_read_back_as_the_bytes_given(
    tmp_path: Path,
) -> None:
    store = _writer(tmp_path)
    key = _key()
    assert store.get(key) is None and len(store) == 0
    stored = store.record(key, KIND_ANSWER, ANSWER, model="m", requested=64, used=3)
    assert store.get(key) == stored
    assert store.read(stored) == ANSWER
    assert stored.descriptor.digest == "sha256:" + hashlib.sha256(ANSWER).hexdigest()
    assert stored.descriptor.size == len(ANSWER)
    assert (len(store), store.outcomes(), list(store)) == (1, (stored,), [stored])
    assert store.root == tmp_path / OUTCOMES_DIR


def test_a_reader_over_the_same_directory_sees_what_the_writer_recorded(tmp_path: Path) -> None:
    store = _writer(tmp_path)
    first = _record(store, _numbered(0))
    second = store.record(
        _numbered(1), "timeout", b'{"kind":"timeout"}', model=None, requested=8, used=None
    )
    reader = OutcomeStore.open(tmp_path, writer=False)
    assert reader.outcomes() == (first, second)
    assert reader.get(_numbered(1)) == second
    assert reader.read(second) == b'{"kind":"timeout"}'


def test_the_index_line_is_canonical_json_ending_in_a_line_feed(tmp_path: Path) -> None:
    store = _writer(tmp_path)
    stored = _record(store, _key())
    data = (tmp_path / INDEX_FILE).read_bytes()
    assert data.endswith(b"\n") and data.count(b"\n") == 1
    line = data[:-1]
    assert line == jcs_bytes(json.loads(line)) == stored.line()
    assert json.loads(line)["keyDigest"] == _key().digest()


def test_a_key_recorded_twice_is_refused_and_the_index_is_unchanged(tmp_path: Path) -> None:
    store = _writer(tmp_path)
    _record(store, _key())
    before = (tmp_path / INDEX_FILE).read_bytes()
    _refuses("FLX-4119", lambda: _record(store, _key(), b'{"model":"other","choices":[]}'))
    assert (tmp_path / INDEX_FILE).read_bytes() == before
    assert len(store) == 1


def test_a_key_already_in_the_index_is_refused_to_a_new_writer_too(tmp_path: Path) -> None:
    _record(_writer(tmp_path), _key())
    _refuses("FLX-4119", lambda: _record(_writer(tmp_path), _key()))


def test_a_reader_handle_can_neither_record_nor_truncate(tmp_path: Path) -> None:
    _record(_writer(tmp_path), _key())
    reader = OutcomeStore.open(tmp_path, writer=False)
    before = (tmp_path / INDEX_FILE).read_bytes()
    _refuses("FLX-4119", lambda: _record(reader, _numbered(5)))
    _refuses("FLX-4119", lambda: reader.retain([]))
    assert (tmp_path / INDEX_FILE).read_bytes() == before


def test_a_body_over_sixteen_mebibytes_is_refused_and_nothing_is_written(tmp_path: Path) -> None:
    store = _writer(tmp_path)
    _refuses("FLX-4119", lambda: _record(store, _key(), b"x" * (MAX_OUTCOME_BYTES + 1)))
    assert not (tmp_path / INDEX_FILE).exists() and len(store) == 0


def test_a_body_that_is_not_bytes_is_refused(tmp_path: Path) -> None:
    store = _writer(tmp_path)
    _refuses("FLX-4119", lambda: _record(store, _key(), "text"))  # type: ignore[arg-type]


def test_the_index_is_refused_to_a_writer_when_the_next_line_would_pass_its_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _writer(tmp_path)
    _record(store, _numbered(0))
    held = (tmp_path / INDEX_FILE).stat().st_size
    monkeypatch.setattr(outcomes, "MAX_INDEX_BYTES", held + MAX_LINE_BYTES - 1)
    _refuses("FLX-4119", lambda: _record(store, _numbered(1), b"{}"))


# -- reading the index ------------------------------------------------------------------------


def test_a_missing_index_is_an_empty_store(tmp_path: Path) -> None:
    for writer in (True, False):
        assert len(OutcomeStore.open(tmp_path / "none", writer=writer)) == 0


def test_a_line_that_repeats_a_key_of_an_earlier_line_is_refused(tmp_path: Path) -> None:
    line = _store_with_lines(tmp_path)[0]
    _set_index(tmp_path, line + b"\n" + line + b"\n")
    _refuses("FLX-4119", lambda: OutcomeStore.open(tmp_path, writer=False))
    _refuses("FLX-4119", lambda: OutcomeStore.open(tmp_path, writer=True))


def test_a_line_that_is_not_in_canonical_form_is_refused(tmp_path: Path) -> None:
    document = _one_line(tmp_path)
    _set_index(tmp_path, json.dumps(document).encode("utf-8") + b"\n")
    _refuses("FLX-4119", lambda: OutcomeStore.open(tmp_path, writer=False))


def test_a_line_with_the_members_in_another_order_is_refused(tmp_path: Path) -> None:
    document = _one_line(tmp_path)
    reordered = json.dumps(document, separators=(",", ":"), sort_keys=False)
    swapped = json.dumps(dict(reversed(list(document.items()))), separators=(",", ":"))
    assert reordered.encode() != swapped.encode()
    _set_index(tmp_path, swapped.encode("utf-8") + b"\n")
    _refuses("FLX-4119", lambda: OutcomeStore.open(tmp_path, writer=False))


def test_a_line_with_an_extra_or_a_missing_member_is_refused(tmp_path: Path) -> None:
    document = _one_line(tmp_path)
    _set_index(tmp_path, _jcs_line({**document, "extra": 1}))
    _refuses("FLX-4119", lambda: OutcomeStore.open(tmp_path, writer=False))
    without = {name: value for name, value in document.items() if name != "model"}
    _set_index(tmp_path, _jcs_line(without))
    _refuses("FLX-4119", lambda: OutcomeStore.open(tmp_path, writer=False))
    nested = {**document, "tokens": {**document["tokens"], "extra": 1}}
    _set_index(tmp_path, _jcs_line(nested))
    _refuses("FLX-4119", lambda: OutcomeStore.open(tmp_path, writer=False))


def test_a_line_with_a_float_is_refused(tmp_path: Path) -> None:
    line = _store_with_lines(tmp_path)[0].decode("utf-8")
    assert '"requested":64' in line
    _set_index(tmp_path, line.replace('"requested":64', '"requested":64.0').encode() + b"\n")
    _refuses("FLX-4119", lambda: OutcomeStore.open(tmp_path, writer=False))
    _set_index(tmp_path, line.replace('"requested":64', '"requested":6.4e1').encode() + b"\n")
    _refuses("FLX-4119", lambda: OutcomeStore.open(tmp_path, writer=False))


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_a_line_with_a_non_finite_constant_is_refused(tmp_path: Path, constant: str) -> None:
    line = _store_with_lines(tmp_path)[0].decode("utf-8")
    _set_index(tmp_path, line.replace('"used":3', f'"used":{constant}').encode() + b"\n")
    _refuses("FLX-4119", lambda: OutcomeStore.open(tmp_path, writer=False))


def test_a_line_that_repeats_a_member_name_is_refused(tmp_path: Path) -> None:
    line = _store_with_lines(tmp_path)[0].decode("utf-8")
    _set_index(tmp_path, ('{"kind":"answer",' + line[1:]).encode() + b"\n")
    _refuses("FLX-4119", lambda: OutcomeStore.open(tmp_path, writer=False))


def test_a_line_whose_key_digest_is_not_the_digest_of_its_key_is_refused(tmp_path: Path) -> None:
    document = _one_line(tmp_path)
    document["keyDigest"] = DIGEST_A
    _set_index(tmp_path, _jcs_line(document))
    _refuses("FLX-4119", lambda: OutcomeStore.open(tmp_path, writer=False))


@pytest.mark.parametrize(
    "line",
    [b"", b"not json", b"[]", b"null", b"\xff\xfe", b"{}", b'{"a":' * 5000],
)
def test_a_line_that_is_not_an_object_of_the_format_is_refused(tmp_path: Path, line: bytes) -> None:
    _set_index(tmp_path, line + b"\n")
    _refuses("FLX-4119", lambda: OutcomeStore.open(tmp_path, writer=False))


def test_a_line_over_8192_bytes_is_refused(tmp_path: Path) -> None:
    document = _one_line(tmp_path)
    document["key"]["modelPin"] = "p" * 9000
    _set_index(tmp_path, jcs_bytes(document) + b"\n")
    _refuses("FLX-4119", lambda: OutcomeStore.open(tmp_path, writer=False))


def test_an_index_over_its_cap_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _store_with_lines(tmp_path)
    size = (tmp_path / INDEX_FILE).stat().st_size
    monkeypatch.setattr(outcomes, "MAX_INDEX_BYTES", size - 1)
    _refuses("FLX-4119", lambda: OutcomeStore.open(tmp_path, writer=False))
    _refuses("FLX-4119", lambda: OutcomeStore.open(tmp_path, writer=True))
    monkeypatch.setattr(outcomes, "MAX_INDEX_BYTES", size)
    assert len(OutcomeStore.open(tmp_path, writer=False)) == 1


def test_an_index_that_is_a_symlink_is_refused(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    _store_with_lines(real)
    clone = tmp_path / "clone"
    clone.mkdir()
    os.symlink(real / INDEX_FILE, clone / INDEX_FILE)
    _refuses("FLX-4119", lambda: OutcomeStore.open(clone, writer=False))
    _refuses("FLX-4119", lambda: OutcomeStore.open(clone, writer=True))


def test_an_index_that_is_a_directory_is_refused(tmp_path: Path) -> None:
    (tmp_path / INDEX_FILE).mkdir()
    _refuses("FLX-4119", lambda: OutcomeStore.open(tmp_path, writer=False))


# -- a torn tail ------------------------------------------------------------------------------


def test_a_writer_cuts_a_part_of_a_line_after_the_last_line_feed(tmp_path: Path) -> None:
    lines = _store_with_lines(tmp_path, 2)
    whole = b"".join(line + b"\n" for line in lines)
    _set_index(tmp_path, whole + lines[0][:40])
    store = OutcomeStore.open(tmp_path, writer=True)
    assert len(store) == 2
    assert (tmp_path / INDEX_FILE).read_bytes() == whole
    _record(store, _numbered(7))
    assert len(OutcomeStore.open(tmp_path, writer=False)) == 3


def test_a_writer_cuts_a_lone_fragment_down_to_an_empty_index(tmp_path: Path) -> None:
    _set_index(tmp_path, b'{"key":')
    store = OutcomeStore.open(tmp_path, writer=True)
    assert len(store) == 0
    assert (tmp_path / INDEX_FILE).stat().st_size == 0


def test_a_reader_ignores_a_part_of_a_line_and_leaves_the_file_as_it_is(tmp_path: Path) -> None:
    lines = _store_with_lines(tmp_path, 2)
    whole = b"".join(line + b"\n" for line in lines)
    torn = whole + lines[0][:40]
    _set_index(tmp_path, torn)
    reader = OutcomeStore.open(tmp_path, writer=False)
    assert len(reader) == 2
    assert (tmp_path / INDEX_FILE).read_bytes() == torn


def test_a_writer_refuses_a_last_line_that_reads_whole_but_lacks_its_line_feed(
    tmp_path: Path,
) -> None:
    line = _store_with_lines(tmp_path)[0]
    _set_index(tmp_path, line)
    _refuses("FLX-4119", lambda: OutcomeStore.open(tmp_path, writer=True))
    assert (tmp_path / INDEX_FILE).read_bytes() == line


# -- blobs ------------------------------------------------------------------------------------


def _blob_path(store: OutcomeStore, stored: StoredOutcome) -> Path:
    return store.root / "blobs" / "sha256" / stored.descriptor.digest.split(":")[1]


def test_a_blob_that_changed_on_disk_is_refused_on_read(tmp_path: Path) -> None:
    store = _writer(tmp_path)
    stored = _record(store, _key())
    path = _blob_path(store, stored)
    path.write_bytes(b"x" * stored.descriptor.size)
    _refuses("FLX-3801", lambda: store.read(stored))
    path.write_bytes(ANSWER + b" ")
    _refuses("FLX-3801", lambda: store.read(stored))


def test_a_blob_that_is_missing_is_refused_on_read(tmp_path: Path) -> None:
    store = _writer(tmp_path)
    stored = _record(store, _key())
    _blob_path(store, stored).unlink()
    _refuses("FLX-3801", lambda: store.read(stored))


# -- retain -----------------------------------------------------------------------------------


def test_retain_keeps_the_named_outcomes_in_index_order_and_the_blobs_stay_on_disk(
    tmp_path: Path,
) -> None:
    store = _writer(tmp_path)
    made = [_record(store, _numbered(n), ANSWER + bytes([n])) for n in range(4)]
    store.retain([made[2].key_digest, made[0].key_digest])
    assert store.outcomes() == (made[0], made[2])
    assert store.get(_numbered(3)) is None and store.get(_numbered(2)) == made[2]
    assert (tmp_path / INDEX_FILE).read_bytes() == b"".join(
        i.line() + b"\n" for i in (made[0], made[2])
    )
    for item in made:
        assert _blob_path(store, item).is_file()
    assert OutcomeStore.open(tmp_path, writer=False).outcomes() == (made[0], made[2])


def test_a_cut_key_can_be_recorded_again(tmp_path: Path) -> None:
    store = _writer(tmp_path)
    made = [_record(store, _numbered(number)) for number in range(3)]
    store.retain([made[0].key_digest])
    again = _record(store, _numbered(2), b'{"model":"m","choices":[1]}')
    assert store.get(_numbered(2)) == again and len(store) == 2


def test_retain_everything_changes_nothing_and_retain_nothing_empties_the_index(
    tmp_path: Path,
) -> None:
    store = _writer(tmp_path)
    made = [_record(store, _numbered(number)) for number in range(3)]
    before = (tmp_path / INDEX_FILE).read_bytes()
    store.retain([item.key_digest for item in made])
    assert (tmp_path / INDEX_FILE).read_bytes() == before
    store.retain([])
    assert len(store) == 0 and (tmp_path / INDEX_FILE).stat().st_size == 0


def test_retain_a_digest_the_index_does_not_hold_is_refused(tmp_path: Path) -> None:
    store = _writer(tmp_path)
    held = _record(store, _key())
    _refuses("FLX-4119", lambda: store.retain([held.key_digest, "sha256:" + "00" * 32]))
    assert len(store) == 1


def test_a_reader_cannot_retain(tmp_path: Path) -> None:
    _store_with_lines(tmp_path)
    reader = OutcomeStore.open(tmp_path, writer=False)
    _refuses("FLX-4119", lambda: reader.retain([]))


def test_a_reader_refuses_a_last_line_that_reads_whole_but_has_no_line_feed(
    tmp_path: Path,
) -> None:
    store = _writer(tmp_path)
    _record(store, _key())
    index = tmp_path / INDEX_FILE
    index.write_bytes(index.read_bytes().rstrip(b"\n"))
    _refuses("FLX-4119", lambda: OutcomeStore.open(tmp_path, writer=False))


# -- the API key never reaches a file ---------------------------------------------------------

CANARY = "canary-key-XYZ"
SCHEMA = {
    "type": "object",
    "properties": {"pick": {"type": "string", "enum": ["a", "b"]}},
    "required": ["pick"],
    "additionalProperties": False,
}


def test_an_api_key_given_to_the_client_appears_in_no_file_of_the_clone(
    stub: Make, tmp_path: Path
) -> None:
    server = stub(honouring())
    client = ModelClient(Endpoint.on_port(server.port), api_key=CANARY)
    runner = Runner(
        policy={"allowedModels": [PIN], "tokenBudget": 10_000},
        use_case="clone",
        purpose="propose entries",
        client=client,
    )
    store = _writer(tmp_path)
    runner.attach(store)
    call = Call(
        skill="scenario",
        ordinal=0,
        tick=1,
        seed_path=PATH,
        seed=5,
        model_pin=PIN,
        model=MODEL,
        system="You propose.",
        user="Pick one.",
        schema_name="pick",
        schema=SCHEMA,
        token_budget=64,
    )
    batch = runner.run(
        [call], lambda call, answer: Judgement("accepted", json.dumps(answer).encode()), spent=0
    )
    assert batch.done[0].verdict == "accepted"
    sent = dict(server.requests[0].headers)
    assert sent["Authorization"] == f"Bearer {CANARY}"
    files = [path for path in tmp_path.rglob("*") if path.is_file()]
    assert any(path.name == INDEX_FILE for path in files) and len(files) >= 2
    for path in files:
        assert CANARY.encode() not in path.read_bytes(), path
    assert CANARY not in repr(client) and CANARY not in repr(batch)


def test_a_fixed_key_has_the_digest_it_has_always_had() -> None:
    key = CallKey(
        ("sim", "s", "agentic", "scenario", "subject", 0, 3),
        "local/m@sha256:" + "ab" * 32,
        "sha256:" + "cd" * 32,
        "sha256:" + "ef" * 32,
    )
    assert key.digest() == "sha256:d17f43f02a23a76ff5a1977b869e4e08050a7c017bddfed6d2443f3b4092d197"


def test_a_digest_with_a_line_feed_after_it_is_not_a_digest() -> None:
    with pytest.raises(FluxError):
        CallKey(
            ("sim", "s"),
            "local/m@sha256:" + "ab" * 32,
            "sha256:" + "cd" * 32 + "\n",
            "sha256:" + "ef" * 32,
        )
