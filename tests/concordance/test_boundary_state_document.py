# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The state document: what the owner's side writes, and the reader that checks it.

The tests pin four things.

* **One state, whoever forms it.** The state formed here is the one ``verify`` and ``ship``
  form over the same slice and state directory: the same ``S``, the same ordinal, the same
  blinding value and so the same ``C2``. Forming it asks the store no question, so the
  check counter is untouched.
* **What leaves.** The list under ``state`` is ``CommittedState.to_document`` to the byte, but
  for the slice, which is named by its keyed digest and never by its path. No record value, no
  blinding value, no vault field and no path is in the text, and none is in a refusal.
* **The writer.** It creates a name nobody holds. A file, a directory or a link at the name,
  even a dangling one, is refused and left as it was; a directory is not made; nothing
  half-written is left behind.
* **The reader.** It knows format 1-1-0, which the writer writes, and format 1-0-0, which it
  still reads. It refuses every other version, and every hostile or malformed file, with
  ``FLX-5044``, naming the file and the place, never a value.
"""

from __future__ import annotations

import copy
import dataclasses
import itertools
import json
import os
import re
import stat
import unicodedata
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from flux_engine.concordance.boundary import state_document as module
from flux_engine.concordance.boundary.consumer import check_owner_signature
from flux_engine.concordance.boundary.slice import (
    CommittedState,
    SliceReference,
    commitment_c2,
    slice_content_digest,
    slice_seal,
)
from flux_engine.concordance.boundary.state_document import (
    SLICE_DIGEST_FUNCTION,
    STATE_DOCUMENT_SCHEMA_URL,
    STATE_DOCUMENT_SCHEMA_URL_1_0_0,
    StateDocumentLimits,
    form_state,
    load_state_document,
    owner_key_id,
    read_state_document,
    render_state_document,
    state_document,
    state_signing_payload,
    write_state_document,
)
from flux_engine.concordance.boundary.store import BoundaryStore
from flux_engine.concordance.boundary.vault import BlindingVault
from flux_engine.concordance.compiler import EXTENSION_TRANSPORT_KEY
from flux_engine.concordance.record import Ed25519Signer
from flux_engine.core.canonical import canonical_bytes, sha256_hex
from flux_engine.core.errors import FluxError
from tests.concordance.conftest import build_committed, published_block

pytestmark = pytest.mark.unit

STAMPED = "2026-09-01T00:00:00.000Z"
LATER = "2026-10-01T00:00:00.000Z"
DECLARED = "2026-08-01T12:00:00.000Z"

#: Test key material, made for this module and never a key anything ships with.
OWNER_SEED = bytes(range(1, 33))
OTHER_SEED = bytes(range(33, 65))
#: The seed of the key that signs the published example: 32 bytes of 0x01, an example key.
EXAMPLE_SEED = b"\x01" * 32

#: A value planted in a field a refusal is about. No refusal may repeat it.
SECRET = "zz-secret-value-91"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _slice_file(directory: Path, rows: List[Mapping[str, Any]], name: str = "slice.ndjson") -> str:
    path = directory / name
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return f"file://{path}"


def _emit_entry(block: Mapping[str, Any]) -> Dict[str, Any]:
    entry = dict(copy.deepcopy(block["emit"]))
    entry[EXTENSION_TRANSPORT_KEY] = copy.deepcopy(block["extension"])
    return entry


def _form(
    block: Mapping[str, Any], slice_uri: str, state_dir: Path, **kwargs: Any
) -> CommittedState:
    kwargs.setdefault("stamped_at", STAMPED)
    return form_state(
        contract_document=block["contract"],
        emit_entry=_emit_entry(block),
        expose_id=block["expose"]["exposeId"],
        slice_uri=slice_uri,
        state_dir=state_dir,
        **kwargs,
    )


@pytest.fixture()
def block() -> Dict[str, Any]:
    return published_block()


@pytest.fixture()
def rows(block: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [dict(row) for row in block["committedSlice"]]


@pytest.fixture()
def state_dir(tmp_path: Path) -> Path:
    return tmp_path / "state"


@pytest.fixture()
def slice_uri(tmp_path: Path, rows: List[Dict[str, Any]]) -> str:
    return _slice_file(tmp_path, rows)


@pytest.fixture()
def state(block: Dict[str, Any], slice_uri: str, state_dir: Path) -> CommittedState:
    return _form(block, slice_uri, state_dir)


def _signer(seed: bytes = OWNER_SEED) -> Ed25519Signer:
    return Ed25519Signer(private_key=seed, key_id="owner")


def _public(seed: bytes) -> bytes:
    return _signer(seed).public_key


def _refused(action: Callable[[], Any]) -> FluxError:
    with pytest.raises(FluxError) as caught:
        action()
    assert caught.value.code.code == "FLX-5044", str(caught.value)
    return caught.value


def _walk_strings(node: Any) -> List[str]:
    """Every key and every string value of a parsed document."""
    found: List[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            found.append(key)
            found.extend(_walk_strings(value))
    elif isinstance(node, list):
        for item in node:
            found.extend(_walk_strings(item))
    elif isinstance(node, str):
        found.append(node)
    return found


# ---------------------------------------------------------------------------
# One state, whoever forms it
# ---------------------------------------------------------------------------


def test_the_state_formed_here_holds_the_same_statistic_the_vectors_commit(
    block: Dict[str, Any], state: CommittedState
) -> None:
    """One S function: the vectors file's state, committed by hand, holds the S this forms."""
    from tests.concordance.conftest import build_compiled

    committed = build_committed(block, build_compiled(block))
    assert state.statistic.to_document() == committed.statistic.to_document()
    assert state.record_count == committed.record_count


def test_the_column_commitments_formed_here_are_those_of_the_vaulted_blinding_value(
    block: Dict[str, Any],
    rows: List[Dict[str, Any]],
    slice_uri: str,
    state_dir: Path,
    state: CommittedState,
) -> None:
    """``C1`` is a function of the records and the state's blinding value, as ``C2`` is.

    The state formed here is under the blinding value its state directory keeps, so the vectors
    file's own value gives other roots over the same records, and the vaulted value gives these.
    """
    from flux_engine.concordance.boundary.slice import commit_state
    from tests.concordance.conftest import build_compiled

    compiled = build_compiled(block)
    reference = SliceReference(uri=slice_uri, first_line=1, last_line=len(rows))

    def under(blinding: bytes) -> List[Dict[str, Any]]:
        return [
            entry.to_document()
            for entry in commit_state(
                rows=rows,
                compiled=compiled,
                ordinal=state.ordinal,
                committed_at=state.committed_at,
                blinding=blinding,
                slice_reference=reference,
            ).c1
        ]

    vaulted = BlindingVault.for_state_dir(state_dir).resolve(
        expose_id=state.expose_id, slice_digest=slice_content_digest(rows), committed_at=STAMPED
    )
    assert [entry.to_document() for entry in state.c1] == under(vaulted.blinding)
    committed = build_committed(block, compiled)
    assert [entry.to_document() for entry in committed.c1] != [
        entry.to_document() for entry in state.c1
    ]


def test_a_second_formation_is_the_same_state_to_the_byte(
    block: Dict[str, Any], slice_uri: str, state_dir: Path, state: CommittedState
) -> None:
    again = _form(block, slice_uri, state_dir, stamped_at=LATER)
    assert again.ordinal == state.ordinal == 1
    assert again.committed_at == state.committed_at == STAMPED
    assert render_state_document(again) == render_state_document(state)


def test_the_state_the_store_gives_a_stage_is_this_state(
    block: Dict[str, Any], rows: List[Dict[str, Any]], slice_uri: str, state_dir: Path
) -> None:
    """Formed here first, then by the path ``ship`` and ``verify`` take: one ordinal, one ``C2``."""
    from tests.concordance.conftest import build_compiled

    compiled = build_compiled(block)
    here = _form(block, slice_uri, state_dir)
    store = BoundaryStore.for_state_dir(
        state_dir, max_checks_per_state=compiled.block.budget.max_checks_per_state
    )
    stage = store.commit(
        rows=rows,
        compiled=compiled,
        slice_reference=SliceReference(uri=slice_uri, first_line=1, last_line=len(rows)),
        stamped_at=LATER,
    )
    assert stage.to_document() == here.to_document()
    assert stage.c2 == here.c2


def test_a_state_formed_by_a_stage_first_is_the_one_written_after(
    block: Dict[str, Any], rows: List[Dict[str, Any]], slice_uri: str, state_dir: Path
) -> None:
    from tests.concordance.conftest import build_compiled

    compiled = build_compiled(block)
    store = BoundaryStore.for_state_dir(
        state_dir, max_checks_per_state=compiled.block.budget.max_checks_per_state
    )
    stage = store.commit(
        rows=rows,
        compiled=compiled,
        slice_reference=SliceReference(uri=slice_uri, first_line=1, last_line=len(rows)),
        stamped_at=DECLARED,
    )
    here = _form(block, slice_uri, state_dir, stamped_at=LATER)
    assert here.committed_at == DECLARED
    assert here.c2 == stage.c2
    assert here.ordinal == stage.ordinal


def test_a_state_a_stage_commits_carries_no_keyed_slice_digest_and_a_documents_does(
    block: Dict[str, Any], rows: List[Dict[str, Any]], slice_uri: str, state_dir: Path
) -> None:
    """Only a state formed to be written as a document pays for the keyed digest of its records."""
    from tests.concordance.conftest import build_compiled

    compiled = build_compiled(block)
    store = BoundaryStore.for_state_dir(
        state_dir, max_checks_per_state=compiled.block.budget.max_checks_per_state
    )
    stage = store.commit(
        rows=rows,
        compiled=compiled,
        slice_reference=SliceReference(uri=slice_uri, first_line=1, last_line=len(rows)),
        stamped_at=DECLARED,
    )
    assert stage.slice_sealed is None
    assert _form(block, slice_uri, state_dir).slice_sealed is not None


def test_c2_is_the_commitment_to_s_under_the_vaulted_blinding_value(
    block: Dict[str, Any], rows: List[Dict[str, Any]], state_dir: Path, state: CommittedState
) -> None:
    vaulted = BlindingVault.for_state_dir(state_dir).resolve(
        expose_id=state.expose_id, slice_digest=slice_content_digest(rows), committed_at=STAMPED
    )
    assert commitment_c2(state.statistic, vaulted.blinding) == state.c2


def test_a_changed_record_set_is_the_next_ordinal(
    block: Dict[str, Any],
    rows: List[Dict[str, Any]],
    tmp_path: Path,
    state_dir: Path,
    state: CommittedState,
) -> None:
    moved = [dict(row) for row in rows]
    moved[0]["attempts"] = int(moved[0]["attempts"]) + 1
    other = _form(block, _slice_file(tmp_path, moved, "moved.ndjson"), state_dir)
    assert (state.ordinal, other.ordinal) == (1, 2)
    assert other.c2 != state.c2


def test_forming_a_state_asks_the_store_no_question(
    block: Dict[str, Any],
    slice_uri: str,
    state_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The check counter belongs to the verifier's questions; writing a document is not one."""

    def never(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("the check counter was touched")

    monkeypatch.setattr(BoundaryStore, "record_check", never)
    monkeypatch.setattr(BoundaryStore, "require_fresh", never)
    for _ in range(3):
        _form(block, slice_uri, state_dir)


def test_a_declared_commitment_time_dates_the_first_state_and_is_the_time_of_every_later_document(
    block: Dict[str, Any], slice_uri: str, state_dir: Path
) -> None:
    first = _form(block, slice_uri, state_dir, committed_at=DECLARED)
    assert first.committed_at == DECLARED
    again = _form(block, slice_uri, state_dir)
    assert again.committed_at == DECLARED


def test_a_block_with_a_relationship_is_refused_before_the_slice_is_read(
    block: Dict[str, Any], state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.concordance.errors import FLX_5039
    from flux_engine.concordance.verifier import Refusal

    reads: List[str] = []
    monkeypatch.setattr(
        module,
        "slice_refusal",
        lambda _block: Refusal(code=FLX_5039.code, reason="a relationship is declared"),
    )
    monkeypatch.setattr(module, "read_slice", lambda *a, **k: reads.append("read"))
    with pytest.raises(FluxError) as caught:
        _form(block, "file:///nowhere.ndjson", state_dir)
    assert caught.value.code.code == "FLX-5039"
    assert reads == []


def test_a_slice_that_cannot_be_read_keeps_its_own_code(
    block: Dict[str, Any], tmp_path: Path, state_dir: Path
) -> None:
    with pytest.raises(FluxError) as caught:
        _form(block, f"file://{tmp_path}/missing.ndjson", state_dir)
    assert caught.value.code.code == "FLX-5035"
    assert not state_dir.exists()


# ---------------------------------------------------------------------------
# What leaves
# ---------------------------------------------------------------------------


def _listed(state: CommittedState, *, first: int = 1, last: int = 8) -> Dict[str, Any]:
    """The committed state's own document, with its slice named by the keyed digest."""
    listed = state.to_document()
    listed["slice"] = {
        "digest": state.slice_sealed,
        "digestFunction": SLICE_DIGEST_FUNCTION,
        "firstLine": first,
        "lastLine": last,
    }
    return listed


def test_the_list_under_state_is_the_committed_states_own_document_with_the_slice_by_digest(
    state: CommittedState,
) -> None:
    written = json.loads(render_state_document(state))
    assert written["state"] == _listed(state)
    assert set(written) == {"_producer", "_schemaURL", "state"}
    assert written["_schemaURL"] == STATE_DOCUMENT_SCHEMA_URL
    assert state_document(state)["state"] == _listed(state)


def test_the_column_commitments_are_written_as_the_committed_state_holds_them(
    state: CommittedState,
) -> None:
    written = json.loads(render_state_document(state))["state"]["C1"]
    assert written == [entry.to_document() for entry in state.c1]
    assert [entry["column"] for entry in written] == sorted(entry["column"] for entry in written)


def test_the_committed_states_own_document_is_unchanged(
    state: CommittedState, slice_uri: str
) -> None:
    """Writing the slice by its digest changes nothing the fidelity record or a golden reads."""
    own = state.to_document()
    assert set(own) == {
        "exposeId",
        "stateOrdinal",
        "G",
        "C1",
        "C2",
        "S",
        "recordCount",
        "committedAt",
        "slice",
    }
    assert own["slice"] == {"uri": slice_uri, "firstLine": 1, "lastLine": 8}
    assert state.slice_sealed is not None and state.slice_sealed not in json.dumps(own)


def test_a_state_that_was_not_formed_from_its_records_has_no_slice_digest_to_write(
    state: CommittedState,
) -> None:
    from dataclasses import replace

    bare = replace(state, slice_sealed=None)
    error = _refused(lambda: render_state_document(bare))
    assert "slice has no digest" in str(error)


def test_the_text_is_sorted_ascii_with_one_final_newline(state: CommittedState) -> None:
    text = render_state_document(state)
    assert text.endswith("}\n") and not text.endswith("\n\n")
    assert text.isascii()
    assert json.dumps(json.loads(text), indent=2, sort_keys=True) + "\n" == text


def test_the_state_holds_exactly_the_closed_list_of_the_spec(state: CommittedState) -> None:
    assert set(json.loads(render_state_document(state))["state"]) == {
        "exposeId",
        "stateOrdinal",
        "G",
        "C1",
        "C2",
        "S",
        "recordCount",
        "committedAt",
        "slice",
    }


def test_no_blinding_value_and_no_vault_field_is_in_the_text(
    block: Dict[str, Any], rows: List[Dict[str, Any]], state_dir: Path, state: CommittedState
) -> None:
    text = render_state_document(state)
    vaulted = BlindingVault.for_state_dir(state_dir).resolve(
        expose_id=state.expose_id, slice_digest=slice_content_digest(rows), committed_at=STAMPED
    )
    assert vaulted.blinding.hex() not in text
    assert vaulted.blinding.hex().upper() not in text
    document = json.loads(text)
    words = ("blinding", "vault", "secret", "checkordinal")
    for string in _walk_strings(document):
        assert not [word for word in words if word in string.lower()], string


def test_no_record_value_is_in_the_text(
    block: Dict[str, Any], tmp_path: Path, state_dir: Path
) -> None:
    """Every record's cells are distinctive strings; none of them is anywhere in the document."""
    rows = [dict(row) for row in block["committedSlice"]]
    marks = []
    for index, row in enumerate(rows):
        mark = f"sub-{index}-needle-{SECRET}"
        row["subscriber_id"] = mark
        marks.append(mark)
    state = _form(block, _slice_file(tmp_path, rows, "marked.ndjson"), state_dir)
    text = render_state_document(state)
    for mark in marks:
        assert mark not in text
        assert "needle" not in text
    assert SECRET not in text


@settings(
    max_examples=25,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(
    ids=st.lists(
        st.text(alphabet=st.characters(min_codepoint=0x61, max_codepoint=0x7A), min_size=14),
        min_size=8,
        max_size=8,
        unique=True,
    )
)
def test_no_identifier_of_any_record_leaves(
    block: Dict[str, Any], tmp_path_factory: pytest.TempPathFactory, ids: List[str]
) -> None:
    directory = tmp_path_factory.mktemp("rec")
    rows = [dict(row) for row in block["committedSlice"]]
    for index, identifier in enumerate(ids):
        rows[index]["subscriber_id"] = identifier
    state = _form(block, _slice_file(directory, rows), directory / "state")
    text = render_state_document(state)
    for identifier in ids:
        assert identifier not in text


def test_the_slice_is_named_by_a_keyed_digest_and_the_lines_it_was_read_from(
    rows: List[Dict[str, Any]], state_dir: Path, state: CommittedState
) -> None:
    vaulted = BlindingVault.for_state_dir(state_dir).resolve(
        expose_id=state.expose_id, slice_digest=slice_content_digest(rows), committed_at=STAMPED
    )
    written = json.loads(render_state_document(state))["state"]["slice"]
    assert written == {
        "digest": slice_seal(rows, vaulted.blinding),
        "digestFunction": SLICE_DIGEST_FUNCTION,
        "firstLine": 1,
        "lastLine": 8,
    }
    assert written["digest"].startswith("hmac-sha256:")


def test_the_slice_digest_is_not_the_plain_digest_a_guess_could_be_put_to(
    rows: List[Dict[str, Any]], state: CommittedState
) -> None:
    """The plain digest of the records is not in the text, nor anything that ends in its hex."""
    text = render_state_document(state)
    plain = slice_content_digest(rows)
    assert plain not in text and plain.split(":", 1)[1] not in text


def test_the_digest_of_a_record_set_is_another_under_another_blinding_value(
    rows: List[Dict[str, Any]],
) -> None:
    assert slice_seal(rows, bytes(range(32))) != slice_seal(rows, bytes(range(1, 33)))


def test_the_path_of_the_slice_is_not_in_the_text(state: CommittedState, slice_uri: str) -> None:
    text = render_state_document(state)
    assert slice_uri not in text
    assert slice_uri.removeprefix("file://") not in text
    assert "uri" not in json.loads(text)["state"]["slice"]


# ---------------------------------------------------------------------------
# The writer
# ---------------------------------------------------------------------------


def test_the_document_is_written_to_a_new_name(tmp_path: Path, state: CommittedState) -> None:
    target = tmp_path / "out.json"
    assert write_state_document(target, state) == target
    assert target.read_text(encoding="utf-8") == render_state_document(state)
    assert sorted(path.name for path in tmp_path.iterdir() if path.name.startswith(".")) == []


def test_a_signed_document_is_written_whole_and_the_signature_is_the_owners(
    tmp_path: Path, state: CommittedState
) -> None:
    target = write_state_document(tmp_path / "out.json", state, signer=_signer())
    assert target.read_text(encoding="utf-8") == render_state_document(state, signer=_signer())
    assert "signature" in json.loads(target.read_text(encoding="utf-8"))


def test_a_name_that_is_taken_is_refused_and_left_as_it_was(
    tmp_path: Path, state: CommittedState
) -> None:
    target = tmp_path / "out.json"
    target.write_text("owner's own text", encoding="utf-8")
    error = _refused(lambda: write_state_document(target, state))
    assert "out.json" in str(error)
    assert target.read_text(encoding="utf-8") == "owner's own text"
    assert [path.name for path in tmp_path.iterdir() if path.name.startswith(".")] == []


def test_a_link_at_the_name_is_refused_and_never_written_through(
    tmp_path: Path, state: CommittedState
) -> None:
    other = tmp_path / "other.txt"
    other.write_text("not the output", encoding="utf-8")
    link = tmp_path / "out.json"
    link.symlink_to(other)
    _refused(lambda: write_state_document(link, state))
    assert other.read_text(encoding="utf-8") == "not the output"
    assert link.is_symlink()


def test_a_dangling_link_at_the_name_is_refused_and_its_target_is_not_made(
    tmp_path: Path, state: CommittedState
) -> None:
    target = tmp_path / "made-by-writing-through.json"
    link = tmp_path / "out.json"
    link.symlink_to(target)
    _refused(lambda: write_state_document(link, state))
    assert not target.exists()


def test_a_directory_at_the_name_is_refused(tmp_path: Path, state: CommittedState) -> None:
    (tmp_path / "out.json").mkdir()
    _refused(lambda: write_state_document(tmp_path / "out.json", state))


def test_a_missing_directory_is_not_made(tmp_path: Path, state: CommittedState) -> None:
    _refused(lambda: write_state_document(tmp_path / "nowhere" / "out.json", state))
    assert not (tmp_path / "nowhere").exists()


def test_a_name_in_a_directory_that_is_a_link_is_written_where_the_link_points(
    tmp_path: Path, state: CommittedState
) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "alias").symlink_to(real)
    target = tmp_path / "alias" / "out.json"
    write_state_document(target, state)
    assert (real / "out.json").is_file()


def test_the_refusal_prints_a_control_character_in_the_name_written_out(
    tmp_path: Path, state: CommittedState
) -> None:
    name = tmp_path / "bad\nname\u202e.json"
    name.write_text("x", encoding="utf-8")
    error = _refused(lambda: write_state_document(name, state))
    message = str(error)
    assert "\n" not in message.split("FLX-5044", 1)[-1].strip("\n") or "\\u000a" in message
    assert "\\u000a" in message
    assert "\\u202e" in message


def test_a_failed_write_leaves_no_staged_file(
    tmp_path: Path, state: CommittedState, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: Any, **_kwargs: Any) -> None:
        raise PermissionError("no hard links here")

    monkeypatch.setattr(os, "link", broken)
    out = tmp_path / "out"
    out.mkdir()
    _refused(lambda: write_state_document(out / "out.json", state))
    assert list(out.iterdir()) == []


# ---------------------------------------------------------------------------
# The reader
# ---------------------------------------------------------------------------


def _document(state: CommittedState) -> Dict[str, Any]:
    return json.loads(render_state_document(state))


def _signed_document(state: CommittedState, seed: bytes = OWNER_SEED) -> Dict[str, Any]:
    return json.loads(render_state_document(state, signer=_signer(seed)))


#: The slice an owner's path named in format 1-0-0.
OLD_SLICE_URI = "file:///owner/slice.ndjson"


def _as_1_0_0(document: Dict[str, Any], uri: str = OLD_SLICE_URI) -> Dict[str, Any]:
    """A document of format 1-0-0, which no writer writes any more: no ``C1``, the slice by path."""
    old = copy.deepcopy(document)
    old["_schemaURL"] = STATE_DOCUMENT_SCHEMA_URL_1_0_0
    old.pop("signature", None)
    del old["state"]["C1"]
    reference = old["state"]["slice"]
    old["state"]["slice"] = {
        "uri": uri,
        "firstLine": reference["firstLine"],
        "lastLine": reference["lastLine"],
    }
    return old


def _bytes(document: Any) -> bytes:
    return json.dumps(document).encode("utf-8")


def test_a_written_document_reads_back_whole(tmp_path: Path, state: CommittedState) -> None:
    target = write_state_document(tmp_path / "out.json", state)
    read = read_state_document(target)
    assert read.to_document() == _listed(state)
    assert (read.expose_id, read.ordinal, read.g, read.c2) == (
        state.expose_id,
        state.ordinal,
        state.g,
        state.c2,
    )
    assert (read.record_count, read.committed_at) == (state.record_count, state.committed_at)
    assert read.schema_url == STATE_DOCUMENT_SCHEMA_URL
    assert read.carries_c1
    assert read.slice_digest == state.slice_sealed
    assert read.signature is None


def test_a_signed_document_reads_back_with_the_signature_it_was_written_with(
    tmp_path: Path, state: CommittedState
) -> None:
    target = write_state_document(tmp_path / "out.json", state, signer=_signer())
    read = read_state_document(target)
    written = json.loads(target.read_text(encoding="utf-8"))
    assert read.signature == written["signature"]
    assert read.signature is not None
    assert read.signature["alg"] == "ed25519"
    assert read.signature["keyId"] == owner_key_id(_public(OWNER_SEED))
    assert read.signed_payload == state_signing_payload(written)
    assert read.to_document() == _listed(state)


def test_the_signature_covers_every_other_member_and_verifies_with_the_public_half(
    state: CommittedState,
) -> None:
    read = load_state_document(_bytes(_signed_document(state)))
    attested = check_owner_signature(read, _public(OWNER_SEED), where="the document")
    assert attested.key_id == owner_key_id(_public(OWNER_SEED))
    other = load_state_document(_bytes(_signed_document(state, OTHER_SEED)))
    _refused_by_the_owner_key(lambda: check_owner_signature(other, _public(OWNER_SEED), where="x"))


def _refused_by_the_owner_key(action: Callable[[], Any]) -> None:
    with pytest.raises(FluxError) as caught:
        action()
    assert caught.value.code.code == "FLX-5046"


def test_a_document_of_format_1_0_0_is_still_read(state: CommittedState) -> None:
    """The reader reads the old format; the consumer is what refuses it, later."""
    old = _as_1_0_0(_document(state))
    read = load_state_document(_bytes(old), where="the document")
    assert read.schema_url == STATE_DOCUMENT_SCHEMA_URL_1_0_0
    assert not read.carries_c1
    assert read.slice_digest is None and read.signature is None
    assert (read.expose_id, read.ordinal, read.g, read.c2) == (
        state.expose_id,
        state.ordinal,
        state.g,
        state.c2,
    )
    assert (read.record_count, read.committed_at) == (state.record_count, state.committed_at)
    assert read.to_document() == old["state"]
    assert "C1" not in read.to_document()
    assert read.to_document()["slice"]["uri"] == OLD_SLICE_URI


def test_a_document_of_format_1_0_0_is_read_from_a_file(
    tmp_path: Path, state: CommittedState
) -> None:
    path = tmp_path / "old.json"
    path.write_text(json.dumps(_as_1_0_0(_document(state))), encoding="utf-8")
    assert read_state_document(path).schema_url == STATE_DOCUMENT_SCHEMA_URL_1_0_0


def test_the_view_hands_out_a_copy(state: CommittedState) -> None:
    read = load_state_document(render_state_document(state).encode("utf-8"))
    read.to_document()["S"]["spoiled"] = True
    assert "spoiled" not in read.to_document()["S"]


def test_the_view_of_a_document_of_format_1_0_0_prints_no_statistic_either(
    state: CommittedState,
) -> None:
    read = load_state_document(_bytes(_as_1_0_0(_document(state))))
    assert repr(read) == f"StateDocument(expose_id={state.expose_id!r}, ordinal=1)"


def test_the_view_prints_no_statistic(state: CommittedState) -> None:
    read = load_state_document(render_state_document(state).encode("utf-8"))
    assert repr(read) == f"StateDocument(expose_id={state.expose_id!r}, ordinal=1)"


@pytest.mark.parametrize(
    "schema_url",
    [
        "https://agenticstiger.github.io/flux/engine/spec/boundary-state/1-2-0/FluxBoundaryState.json",
        "https://agenticstiger.github.io/flux/engine/spec/boundary-state/0-9-0/FluxBoundaryState.json",
        "https://agenticstiger.github.io/flux/engine/spec/boundary-state/1-1-0/FluxBoundaryState.json ",
        "https://agenticstiger.github.io/flux/engine/spec/boundary-state/1-0-0/FluxBoundaryState.json ",
        "",
        None,
        1,
    ],
)
def test_an_unknown_format_or_version_is_refused(state: CommittedState, schema_url: Any) -> None:
    document = _document(state)
    document["_schemaURL"] = schema_url
    error = _refused(lambda: load_state_document(_bytes(document)))
    assert "_schemaURL" in str(error)


def _drop(path: List[Any]) -> Callable[[Dict[str, Any]], None]:
    def action(document: Dict[str, Any]) -> None:
        node = document
        for key in path[:-1]:
            node = node[key]
        del node[path[-1]]

    return action


def _put(path: List[Any], value: Any) -> Callable[[Dict[str, Any]], None]:
    def action(document: Dict[str, Any]) -> None:
        node = document
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] = value

    return action


def _columns_out_of_order(document: Dict[str, Any]) -> None:
    document["state"]["C1"].reverse()


def _a_column_twice(document: Dict[str, Any]) -> None:
    columns = document["state"]["C1"]
    columns[1] = dict(columns[0])


#: What a signature member holds when it is well formed; a mutation spoils one part of it.
SIGNATURE = {"alg": "ed25519", "keyId": "sha256:" + "0" * 64, "sig": "A" * 86 + "=="}

MUTATIONS: Dict[str, Callable[[Dict[str, Any]], None]] = {
    "no state": _drop(["state"]),
    "no producer": _drop(["_producer"]),
    "producer not text": _put(["_producer"], 4),
    "an unknown envelope member": _put(["extra"], 1),
    "an unknown state member": _put(["state", "records"], []),
    "no C1": _drop(["state", "C1"]),
    "C1 empty": _put(["state", "C1"], []),
    "C1 not a list": _put(["state", "C1"], {"column": "amount"}),
    "a C1 entry that is not an object": _put(["state", "C1", 0], "amount"),
    "a C1 entry with a member of its own": _put(["state", "C1", 0, "extra"], 1),
    "a C1 entry with no column": _drop(["state", "C1", 0, "column"]),
    "a C1 column that is empty": _put(["state", "C1", 0, "column"], ""),
    "a C1 entry with no root": _drop(["state", "C1", 0, "root"]),
    "a C1 root that is not a digest": _put(["state", "C1", 0, "root"], "sha256:abc"),
    "a C1 root in upper case": _put(["state", "C1", 0, "root"], "sha256:" + "A" * 64),
    "a C1 leaf count of zero": _put(["state", "C1", 0, "leafCount"], 0),
    "a C1 leaf count that is text": _put(["state", "C1", 0, "leafCount"], "8"),
    "a C1 entry with no leaf function": _drop(["state", "C1", 0, "leafFunction"]),
    "a C1 leaf function that is empty": _put(["state", "C1", 0, "leafFunction"], ""),
    "C1 out of column order": _columns_out_of_order,
    "C1 naming a column twice": _a_column_twice,
    "no exposeId": _drop(["state", "exposeId"]),
    "exposeId empty": _put(["state", "exposeId"], ""),
    "no ordinal": _drop(["state", "stateOrdinal"]),
    "ordinal zero": _put(["state", "stateOrdinal"], 0),
    "ordinal true": _put(["state", "stateOrdinal"], True),
    "ordinal text": _put(["state", "stateOrdinal"], "1"),
    "G not a digest": _put(["state", "G"], "sha256:abc"),
    "C2 not a digest": _put(["state", "C2"], "md5:" + "0" * 32),
    "C2 upper case": _put(["state", "C2"], "sha256:" + "A" * 64),
    "count zero": _put(["state", "recordCount"], 0),
    "no time": _drop(["state", "committedAt"]),
    "S not an object": _put(["state", "S"], []),
    "no slice": _drop(["state", "slice"]),
    "slice not an object": _put(["state", "slice"], "file:///x"),
    "slice member unknown": _put(["state", "slice", "rows"], 1),
    "slice digest missing": _drop(["state", "slice", "digest"]),
    "slice digest function missing": _drop(["state", "slice", "digestFunction"]),
    "slice digest that is not text": _put(["state", "slice", "digest"], 7),
    "slice digest that is a plain sha256": _put(["state", "slice", "digest"], "sha256:" + "0" * 64),
    "slice digest in upper case": _put(["state", "slice", "digest"], "hmac-sha256:" + "A" * 64),
    "slice digest that is too short": _put(["state", "slice", "digest"], "hmac-sha256:abc"),
    "slice digest function of another name": _put(
        ["state", "slice", "digestFunction"], "hmac-sha512/flux-fidelity-slice-seal/1"
    ),
    "slice digest function that is not text": _put(["state", "slice", "digestFunction"], 1),
    "the slice path of format 1-0-0": _put(["state", "slice", "uri"], OLD_SLICE_URI),
    "signature that is not an object": _put(["signature"], "ed25519"),
    "signature with a member of its own": _put(["signature"], {**SIGNATURE, "extra": 1}),
    "signature with no algorithm": _put(
        ["signature"], {k: v for k, v in SIGNATURE.items() if k != "alg"}
    ),
    "signature of another algorithm": _put(["signature"], {**SIGNATURE, "alg": "rsa"}),
    "signature with no key id": _put(
        ["signature"], {k: v for k, v in SIGNATURE.items() if k != "keyId"}
    ),
    "signature with a key id that is not a digest": _put(
        ["signature"], {**SIGNATURE, "keyId": "owner"}
    ),
    "signature with no sig": _put(
        ["signature"], {k: v for k, v in SIGNATURE.items() if k != "sig"}
    ),
    "signature that is too short": _put(["signature"], {**SIGNATURE, "sig": "AAAA"}),
    "signature that is not base64": _put(["signature"], {**SIGNATURE, "sig": "!" * 86 + "=="}),
    "first line zero": _put(["state", "slice", "firstLine"], 0),
    "last before first": _put(["state", "slice", "lastLine"], 0),
    "first after last": _put(["state", "slice", "firstLine"], 99),
    "S has no exposeId": _drop(["state", "S", "exposeId"]),
    "S has no properties": _drop(["state", "S", "properties"]),
    "S has no recordCount": _drop(["state", "S", "recordCount"]),
    "S names another table": _put(["state", "S", "exposeId"], "another"),
    "S counts other records": _put(["state", "S", "recordCount"], 3),
    "more records than lines": _put(["state", "recordCount"], 999),
    "time that is not a time": _put(["state", "committedAt"], "yesterday"),
    "ordinal past 2^53": _put(["state", "stateOrdinal"], 2**53),
    "line past 2^53": _put(["state", "slice", "lastLine"], 2**53),
    "table name that is not text": _put(["state", "exposeId"], "a\ud800b"),
    "producer without a scheme": _put(["_producer"], "x"),
    "a statistic with a member of its own": _put(["state", "S", "extra"], 1),
    "properties that are not objects": _put(["state", "S", "properties"], [1]),
}


@pytest.mark.parametrize("name", sorted(MUTATIONS))
def test_a_member_that_is_missing_unknown_or_of_the_wrong_shape_is_refused(
    state: CommittedState, name: str
) -> None:
    document = _document(state)
    MUTATIONS[name](document)
    _refused(lambda: load_state_document(_bytes(document), where="the document"))


#: What a document of format 1-0-0 may not hold; the reader refuses each, and its schema does.
OLD_MUTATIONS: Dict[str, Callable[[Dict[str, Any]], None]] = {
    "a C1 member": _put(["state", "C1"], []),
    "a signature member": _put(["signature"], SIGNATURE),
    "the slice digest in place of its path": _put(
        ["state", "slice", "digest"], "hmac-sha256:" + "0" * 64
    ),
    "slice uri missing": _drop(["state", "slice", "uri"]),
    "slice uri that is not text": _put(["state", "slice", "uri"], 7),
    "slice uri that is empty": _put(["state", "slice", "uri"], ""),
    "slice reference that is not a file URL": _put(["state", "slice", "uri"], "https://x"),
    "an unknown state member": _put(["state", "records"], []),
    "last before first": _put(["state", "slice", "lastLine"], 0),
}


@pytest.mark.parametrize("name", sorted(OLD_MUTATIONS))
def test_a_document_of_format_1_0_0_is_held_to_the_members_of_that_format(
    state: CommittedState, name: str
) -> None:
    document = _as_1_0_0(_document(state))
    OLD_MUTATIONS[name](document)
    _refused(lambda: load_state_document(_bytes(document), where="the document"))


def test_a_refusal_names_the_place_and_never_the_value(state: CommittedState) -> None:
    document = _document(state)
    document["state"]["stateOrdinal"] = SECRET
    document["state"]["committedAt"] = SECRET
    error = _refused(lambda: load_state_document(_bytes(document), where="the document"))
    assert "state.stateOrdinal" in str(error)
    assert SECRET not in str(error)
    document = _document(state)
    document["state"]["C2"] = SECRET
    assert SECRET not in str(_refused(lambda: load_state_document(_bytes(document))))
    document = _document(state)
    document["state"][SECRET] = 1
    unknown = _refused(lambda: load_state_document(_bytes(document)))
    assert SECRET not in str(unknown)


def test_a_member_name_in_a_refusal_is_not_printed_at_all(state: CommittedState) -> None:
    document = _document(state)
    document["state"]["x\u202ey"] = 1
    error = _refused(lambda: load_state_document(_bytes(document)))
    assert "\u202e" not in str(error)


@pytest.mark.parametrize(
    "text",
    [
        '{"_schemaURL": "a", "_schemaURL": "b"}',
        '{"a": NaN}',
        '{"a": Infinity}',
        '{"a": -Infinity}',
        '{"a": 1.5}',
        '{"a": 1e999}',
        "[1, 2]",
        '"text"',
        "null",
        "7",
        "",
        "{",
        '{"a": 1} {"b": 2}',
    ],
)
def test_a_text_that_is_not_one_strict_json_object_is_refused(text: str) -> None:
    _refused(lambda: load_state_document(text.encode("utf-8")))


@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity", "1.5", "1e999", "2E3"])
def test_a_number_that_is_not_an_integer_is_refused_inside_an_otherwise_good_document(
    state: CommittedState, number: str
) -> None:
    """Only the statistic is free-form, so a bad number is planted there, where nothing else looks."""
    text = render_state_document(state)
    assert text.count('"S": {') == 1
    planted = text.replace('"S": {', '"S": {\n      "zz": ' + number + ",", 1)
    error = _refused(lambda: load_state_document(planted.encode("utf-8")))
    assert number not in str(error)


def test_a_slice_that_ends_before_it_starts_is_refused_by_that_rule_alone(
    state: CommittedState,
) -> None:
    document = _document(state)
    document["state"]["slice"]["firstLine"] = 5
    document["state"]["slice"]["lastLine"] = 3
    error = _refused(lambda: load_state_document(_bytes(document)))
    assert "ends before it starts" in str(error)


def test_the_text_is_ascii_whatever_the_state_holds() -> None:
    class Stub:
        slice_sealed = "hmac-sha256:" + "0" * 64

        def to_document(self) -> Dict[str, Any]:
            return {
                "exposeId": "caf\u00e9\u202e\u0007",
                "slice": {"uri": OLD_SLICE_URI, "firstLine": 1, "lastLine": 1},
            }

    text = render_state_document(Stub())  # type: ignore[arg-type]
    assert text.isascii()
    assert "\\u202e" in text and "\\u0007" in text


def test_a_repeated_key_is_refused_wherever_it_is(state: CommittedState) -> None:
    text = render_state_document(state)
    assert text.count('"stateOrdinal": 1') == 1
    repeated = text.replace('"stateOrdinal": 1', '"stateOrdinal": 1,\n    "stateOrdinal": 1')
    error = _refused(lambda: load_state_document(repeated.encode("utf-8")))
    assert "duplicate key" in str(error)


def test_a_byte_order_mark_is_refused(state: CommittedState) -> None:
    _refused(lambda: load_state_document(b"\xef\xbb\xbf" + render_state_document(state).encode()))


def test_bytes_that_are_not_utf8_are_refused() -> None:
    _refused(lambda: load_state_document(b'{"a": "\xff"}'))


def test_an_integer_of_thousands_of_digits_is_refused() -> None:
    _refused(lambda: load_state_document(b'{"a": ' + b"9" * 5000 + b"}"))


def test_a_document_nested_past_the_bound_is_refused(tmp_path: Path) -> None:
    nested = "[" * 40 + "]" * 40
    path = tmp_path / "deep.json"
    path.write_text('{"a": ' + nested + "}", encoding="utf-8")
    error = _refused(lambda: read_state_document(path))
    assert "max_depth" in str(error)


def test_a_document_nested_past_the_stack_is_refused_not_crashed(tmp_path: Path) -> None:
    path = tmp_path / "deeper.json"
    path.write_text("[" * 100_000 + "]" * 100_000, encoding="utf-8")
    _refused(lambda: read_state_document(path, limits=StateDocumentLimits(max_containers=10**9)))


def test_a_string_past_the_bound_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "long.json"
    path.write_text(json.dumps({"a": "x" * 100}), encoding="utf-8")
    error = _refused(
        lambda: read_state_document(path, limits=StateDocumentLimits(max_string_chars=50))
    )
    assert "max_string_chars" in str(error)


def test_a_key_past_the_bound_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "longkey.json"
    path.write_text(json.dumps({"k" * 100: 1}), encoding="utf-8")
    _refused(lambda: read_state_document(path, limits=StateDocumentLimits(max_string_chars=50)))


def test_more_containers_than_the_bound_are_refused_before_they_are_built(tmp_path: Path) -> None:
    path = tmp_path / "many.json"
    path.write_text("[" + ",".join(["[]"] * 1000) + "]", encoding="utf-8")
    error = _refused(
        lambda: read_state_document(path, limits=StateDocumentLimits(max_containers=100))
    )
    assert "max_containers" in str(error)


def test_a_file_larger_than_the_bound_is_refused(tmp_path: Path, state: CommittedState) -> None:
    path = write_state_document(tmp_path / "out.json", state)
    error = _refused(lambda: read_state_document(path, limits=StateDocumentLimits(max_bytes=100)))
    assert "max_bytes" in str(error)
    assert read_state_document(path, limits=StateDocumentLimits(max_bytes=path.stat().st_size))


def test_a_file_one_byte_over_the_bound_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "edge.json"
    path.write_text("{" + " " * 20 + "}", encoding="utf-8")
    size = path.stat().st_size
    _refused(lambda: read_state_document(path, limits=StateDocumentLimits(max_bytes=size - 1)))


def test_bounds_that_are_not_bounds_are_refused(tmp_path: Path) -> None:
    path = tmp_path / "x.json"
    path.write_text("{}", encoding="utf-8")
    _refused(lambda: read_state_document(path, limits=object()))  # type: ignore[arg-type]


@pytest.mark.parametrize("size", [-1, 10**30])
def test_a_byte_bound_that_cannot_be_read_under_is_refused(tmp_path: Path, size: int) -> None:
    path = tmp_path / "x.json"
    path.write_text("{}", encoding="utf-8")
    _refused(lambda: read_state_document(path, limits=StateDocumentLimits(max_bytes=size)))


def test_a_missing_file_is_refused_naming_it(tmp_path: Path) -> None:
    error = _refused(lambda: read_state_document(tmp_path / "gone.json"))
    assert "gone.json" in str(error)


def test_a_link_is_not_read(tmp_path: Path, state: CommittedState) -> None:
    real = write_state_document(tmp_path / "real.json", state)
    link = tmp_path / "link.json"
    link.symlink_to(real)
    _refused(lambda: read_state_document(link))


def test_a_directory_is_not_read(tmp_path: Path) -> None:
    (tmp_path / "dir.json").mkdir()
    _refused(lambda: read_state_document(tmp_path / "dir.json"))


def test_a_pipe_is_not_read_and_does_not_hang(tmp_path: Path) -> None:
    pipe = tmp_path / "pipe.json"
    os.mkfifo(pipe)
    assert stat.S_ISFIFO(pipe.lstat().st_mode)
    _refused(lambda: read_state_document(pipe))


def test_a_parse_refusal_holds_no_frame_with_the_text(tmp_path: Path) -> None:
    """The refusal is raised outside the handler, so nothing of the file hangs off it."""
    path = tmp_path / "bad.json"
    path.write_text('{"a": "' + SECRET + '", "a": 2}', encoding="utf-8")
    error = _refused(lambda: read_state_document(path))
    assert error.__context__ is None and error.__cause__ is None
    frame = error.__traceback__
    while frame is not None:
        for value in frame.tb_frame.f_locals.values():
            assert SECRET not in repr(value)
        frame = frame.tb_next


def test_a_non_utf8_refusal_holds_no_context(tmp_path: Path) -> None:
    path = tmp_path / "bin.json"
    path.write_bytes(b"\xff\xfe")
    error = _refused(lambda: read_state_document(path))
    assert error.__context__ is None


def test_the_error_is_catalogued() -> None:
    from flux_engine.concordance.errors import FLX_5044, OWNED_CODES

    assert FLX_5044 in OWNED_CODES
    assert FLX_5044.code == "FLX-5044"


def test_no_name_in_the_module_is_the_name_of_the_command_that_uses_it() -> None:
    names = [name.lower() for name in dir(module) if not name.startswith("__")]
    assert "commit" not in names


# ---------------------------------------------------------------------------
# The published schema and example
# ---------------------------------------------------------------------------

SPEC = Path(__file__).resolve().parents[2] / "docs" / "spec"
SCHEMA = json.loads((SPEC / "boundary-state-1-1.schema.json").read_text(encoding="utf-8"))
SCHEMA_1_0 = json.loads((SPEC / "boundary-state-1-0.schema.json").read_text(encoding="utf-8"))


def test_the_schema_names_the_format_the_reader_writes() -> None:
    assert SCHEMA["$id"] == STATE_DOCUMENT_SCHEMA_URL
    assert SCHEMA["properties"]["_schemaURL"]["const"] == STATE_DOCUMENT_SCHEMA_URL
    state = SCHEMA["properties"]["state"]
    assert set(state["required"]) == set(module._STATE)
    assert set(state["properties"]) == set(module._STATE)
    assert set(SCHEMA["required"]) == set(module._ENVELOPE)
    assert set(SCHEMA["properties"]) == set(module._ENVELOPE_SIGNED)
    assert set(state["properties"]["slice"]["required"]) == set(module._SLICE)
    assert set(state["properties"]["slice"]["properties"]) == set(module._SLICE)
    assert set(state["properties"]["C1"]["items"]["required"]) == set(module._COLUMN)
    assert set(SCHEMA["properties"]["signature"]["required"]) == set(module._SIGNATURE)
    assert (
        state["properties"]["slice"]["properties"]["digestFunction"]["const"]
        == SLICE_DIGEST_FUNCTION
    )
    assert SCHEMA["properties"]["signature"]["properties"]["alg"]["const"] == "ed25519"


def test_the_schema_of_format_1_0_0_names_the_format_the_reader_still_reads() -> None:
    assert SCHEMA_1_0["$id"] == STATE_DOCUMENT_SCHEMA_URL_1_0_0
    assert SCHEMA_1_0["properties"]["_schemaURL"]["const"] == STATE_DOCUMENT_SCHEMA_URL_1_0_0
    state = SCHEMA_1_0["properties"]["state"]
    assert set(state["required"]) == set(module._STATE_1_0_0)
    assert set(state["properties"]["slice"]["required"]) == set(module._SLICE_1_0_0)
    assert set(SCHEMA_1_0["required"]) == set(module._ENVELOPE)
    assert set(SCHEMA_1_0["properties"]) == set(module._ENVELOPE)


def test_a_document_this_module_writes_validates_against_the_schema(state: CommittedState) -> None:
    jsonschema = pytest.importorskip("jsonschema")
    jsonschema.validate(_document(state), SCHEMA, format_checker=jsonschema.FormatChecker())


def test_a_signed_document_this_module_writes_validates_against_the_schema(
    state: CommittedState,
) -> None:
    jsonschema = pytest.importorskip("jsonschema")
    document = _signed_document(state)
    assert "signature" in document
    jsonschema.validate(document, SCHEMA, format_checker=jsonschema.FormatChecker())


def test_a_document_of_format_1_0_0_validates_against_the_schema_of_that_format_only(
    state: CommittedState,
) -> None:
    jsonschema = pytest.importorskip("jsonschema")
    old = _as_1_0_0(_document(state))
    jsonschema.validate(old, SCHEMA_1_0, format_checker=jsonschema.FormatChecker())
    assert not jsonschema.Draft202012Validator(SCHEMA).is_valid(old)
    assert not jsonschema.Draft202012Validator(SCHEMA_1_0).is_valid(_document(state))


#: A schema cannot say that one member is not smaller than another, or that a list is in order, or
#: that a name is not repeated; the reader does.
NOT_IN_THE_SCHEMA = {
    "first after last",
    "S names another table",
    "S counts other records",
    "more records than lines",
    "table name that is not text",
    "producer without a scheme",
    "C1 out of column order",
    "C1 naming a column twice",
}


@pytest.mark.parametrize("name", sorted(set(MUTATIONS) - NOT_IN_THE_SCHEMA))
def test_a_document_the_reader_refuses_for_its_shape_the_schema_refuses_too(
    state: CommittedState, name: str
) -> None:
    jsonschema = pytest.importorskip("jsonschema")
    document = _document(state)
    MUTATIONS[name](document)
    assert not jsonschema.Draft202012Validator(SCHEMA).is_valid(document), name


@pytest.mark.parametrize("name", sorted(OLD_MUTATIONS))
def test_a_document_of_format_1_0_0_the_reader_refuses_the_schema_of_that_format_refuses_too(
    state: CommittedState, name: str
) -> None:
    jsonschema = pytest.importorskip("jsonschema")
    document = _as_1_0_0(_document(state))
    OLD_MUTATIONS[name](document)
    assert not jsonschema.Draft202012Validator(SCHEMA_1_0).is_valid(document), name


def _vectors_state() -> CommittedState:
    from tests.concordance.conftest import build_compiled

    vectors = published_block()
    return build_committed(vectors, build_compiled(vectors), seal=True)


def test_the_published_example_is_the_document_the_vectors_state_renders() -> None:
    """Signed with the example key, so the example shows the signature member."""
    committed = _vectors_state()
    text = (SPEC / "boundary-state-1-1-example.json").read_text(encoding="utf-8")
    assert text == render_state_document(committed, signer=_signer(EXAMPLE_SEED))
    jsonschema = pytest.importorskip("jsonschema")
    jsonschema.validate(json.loads(text), SCHEMA, format_checker=jsonschema.FormatChecker())
    read = load_state_document(text.encode("utf-8"))
    assert read.ordinal == 1 and read.schema_url == STATE_DOCUMENT_SCHEMA_URL
    check_owner_signature(read, _public(EXAMPLE_SEED), where="the example")


def test_the_published_example_of_format_1_0_0_is_still_read_and_still_valid() -> None:
    text = (SPEC / "boundary-state-1-0-example.json").read_text(encoding="utf-8")
    jsonschema = pytest.importorskip("jsonschema")
    jsonschema.validate(json.loads(text), SCHEMA_1_0, format_checker=jsonschema.FormatChecker())
    read = load_state_document(text.encode("utf-8"))
    assert read.ordinal == 1 and read.schema_url == STATE_DOCUMENT_SCHEMA_URL_1_0_0
    assert not read.carries_c1


def test_the_published_example_of_format_1_0_0_is_the_old_form_of_the_vectors_state() -> None:
    """The example is what format 1-0-0 wrote for this state: the path where the digest now is."""
    committed = _vectors_state()
    text = (SPEC / "boundary-state-1-0-example.json").read_text(encoding="utf-8")
    now = json.loads(render_state_document(committed))
    assert json.loads(text) == _as_1_0_0(now, uri="file:///committed.ndjson")


# ---------------------------------------------------------------------------
# Names and bounds a caller may give that are not what they should be
# ---------------------------------------------------------------------------


def test_a_name_with_a_nul_in_it_is_a_refusal_not_a_crash(
    tmp_path: Path, state: CommittedState
) -> None:
    _refused(lambda: write_state_document(str(tmp_path / "a\0b.json"), state))


def test_a_state_directory_that_cannot_be_used_is_a_refusal_not_a_crash(
    block: Dict[str, Any], slice_uri: str, tmp_path: Path
) -> None:
    for place in (tmp_path / "slice.ndjson" / "sub", tmp_path / ("q" * 300), "a\0b"):
        with pytest.raises(FluxError) as caught:
            _form(block, slice_uri, place)  # type: ignore[arg-type]
        assert caught.value.code.code == "FLX-5013", str(place)


def test_a_commitment_time_that_is_not_a_time_is_refused_before_the_state_directory_is_touched(
    block: Dict[str, Any], slice_uri: str, state_dir: Path
) -> None:
    for bad in ("junk", "2026-13-40T00:00:00.000Z", "2026-09-01"):
        with pytest.raises(FluxError):
            _form(block, slice_uri, state_dir, committed_at=bad)
    with pytest.raises(FluxError):
        _form(block, slice_uri, state_dir, stamped_at="junk")
    assert not state_dir.exists()


@pytest.mark.parametrize("field", ["max_bytes", "max_containers", "max_depth", "max_string_chars"])
@pytest.mark.parametrize("value", [1.5, 1e6, None, "5", True, -1])
def test_a_bound_that_is_not_a_whole_number_is_refused_when_the_bounds_are_made(
    field: str, value: Any
) -> None:
    error = _refused(lambda: StateDocumentLimits(**{field: value}))
    assert field in str(error)


def test_a_nul_in_the_path_read_is_not_blamed_on_the_byte_bound(tmp_path: Path) -> None:
    error = _refused(lambda: read_state_document(str(tmp_path / "a\0b.json")))
    assert "byte bound" not in str(error)


@pytest.mark.parametrize("value", [[1], {}, [], {"a": 1}])
def test_a_schema_url_that_is_not_text_is_a_refusal_not_a_crash(
    state: CommittedState, value: Any
) -> None:
    document = _document(state)
    document["_schemaURL"] = value
    error = _refused(lambda: load_state_document(_bytes(document)))
    assert error.__context__ is None


def test_a_document_given_to_the_loader_is_held_to_the_bounds_too(state: CommittedState) -> None:
    data = render_state_document(state).encode("utf-8")
    assert load_state_document(data, limits=StateDocumentLimits(max_bytes=len(data)))
    error = _refused(
        lambda: load_state_document(data, limits=StateDocumentLimits(max_bytes=len(data) - 1))
    )
    assert "max_bytes" in str(error)
    _refused(lambda: load_state_document(data, limits=StateDocumentLimits(max_depth=2)))


def test_an_integer_of_thousands_of_digits_is_refused_whatever_the_process_allows(
    state: CommittedState,
) -> None:
    import sys

    document = render_state_document(state).replace(
        '"stateOrdinal": 1', '"stateOrdinal": ' + "9" * 6000
    )
    previous = sys.get_int_max_str_digits()
    sys.set_int_max_str_digits(0)
    try:
        error = _refused(lambda: load_state_document(document.encode("utf-8")))
    finally:
        sys.set_int_max_str_digits(previous)
    assert "digits" in str(error)


def test_the_written_file_is_for_the_owner_alone(tmp_path: Path, state: CommittedState) -> None:
    target = write_state_document(tmp_path / "out.json", state)
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


# ---------------------------------------------------------------------------
# Guards that each have a test of their own
# ---------------------------------------------------------------------------


def test_a_category_too_long_for_the_reader_is_not_written_as_a_document_nobody_can_read(
    block: Dict[str, Any], tmp_path: Path, state_dir: Path
) -> None:
    long_level = "x" * 70_000
    block["extension"]["fidelity"]["columns"]["market"]["support"]["values"] = ["ie", long_level]
    rows = [dict(row) for row in block["committedSlice"]]
    for row in rows:
        if row["market"] == "uk":
            row["market"] = long_level
    uri = _slice_file(tmp_path, rows, "long.ndjson")
    error = _refused(lambda: _form(block, uri, state_dir))
    assert "max_string_chars" in str(error)
    assert not state_dir.exists()


def test_the_writer_reads_the_document_back_before_it_writes_it(
    tmp_path: Path, state: CommittedState
) -> None:
    out = tmp_path / "out"
    out.mkdir()
    renamed = dataclasses.replace(state, expose_id="x" * 70_000)
    error = _refused(lambda: write_state_document(out / "doc.json", renamed))
    assert "the output would not be a document this reader reads" in str(error)
    assert "max_string_chars" in str(error)
    assert list(out.iterdir()) == []


def test_a_slice_over_records_max_is_refused_with_the_slice_code_before_a_state_is_formed(
    block: Dict[str, Any], tmp_path: Path, state_dir: Path
) -> None:
    block["extension"]["fidelity"]["records"]["max"] = 4
    with pytest.raises(FluxError) as caught:
        _form(block, _slice_file(tmp_path, block["committedSlice"]), state_dir)
    assert caught.value.code.code == "FLX-5035"
    assert "records.max" in str(caught.value)
    assert not state_dir.exists()


def test_a_slice_refusal_names_the_table(
    block: Dict[str, Any], tmp_path: Path, state_dir: Path
) -> None:
    with pytest.raises(FluxError) as caught:
        _form(block, f"file://{tmp_path}/absent.ndjson", state_dir)
    assert "recovery_moment" in str(caught.value)


@pytest.mark.parametrize("tail", ["\n", "x", " ", "\r\n"])
@pytest.mark.parametrize("member", ["G", "C2"])
def test_a_digest_with_anything_after_it_is_refused(
    state: CommittedState, member: str, tail: str
) -> None:
    document = _document(state)
    document["state"][member] = document["state"][member] + tail
    _refused(lambda: load_state_document(_bytes(document)))


@pytest.mark.parametrize("tail", ["\n", "x", " ", "\r\n"])
@pytest.mark.parametrize(
    "place",
    [["state", "slice", "digest"], ["state", "C1", 0, "root"], ["signature", "keyId"]],
    ids=["slice digest", "column root", "key id"],
)
def test_a_slice_digest_a_root_or_a_key_id_with_anything_after_it_is_refused(
    state: CommittedState, place: List[Any], tail: str
) -> None:
    document = _signed_document(state)
    node: Any = document
    for key in place[:-1]:
        node = node[key]
    node[place[-1]] = node[place[-1]] + tail
    data = _bytes(document)
    _refused(lambda: load_state_document(data))


def _depth(node: Any) -> int:
    if isinstance(node, dict):
        return 1 + max((_depth(value) for value in node.values()), default=0)
    if isinstance(node, list):
        return 1 + max((_depth(value) for value in node), default=0)
    return 0


def test_the_depth_bound_is_exact(state: CommittedState) -> None:
    document = _document(state)
    depth = _depth(document)
    assert load_state_document(_bytes(document), limits=StateDocumentLimits(max_depth=depth))
    _refused(
        lambda: load_state_document(
            _bytes(document), limits=StateDocumentLimits(max_depth=depth - 1)
        )
    )


def test_the_container_bound_is_exact(state: CommittedState) -> None:
    data = _bytes(_document(state))
    count = data.count(b"[") + data.count(b"{")
    assert load_state_document(data, limits=StateDocumentLimits(max_containers=count))
    error = _refused(
        lambda: load_state_document(data, limits=StateDocumentLimits(max_containers=count - 1))
    )
    assert "max_containers" in str(error)


def test_the_string_bound_is_exact_for_a_value_and_a_key(state: CommittedState) -> None:
    document = _document(state)
    longest = max(len(text) for text in _walk_strings(document))
    entry = document["state"]["S"]["properties"][0]
    entry["note"] = "n" * longest
    entry["k" * longest] = 1
    limits = StateDocumentLimits(max_string_chars=longest)
    assert load_state_document(_bytes(document), limits=limits)
    entry["note"] = "n" * (longest + 1)
    error = _refused(lambda: load_state_document(_bytes(document), limits=limits))
    assert "max_string_chars" in str(error)
    entry["note"] = "n"
    entry["k" * (longest + 1)] = 1
    error = _refused(lambda: load_state_document(_bytes(document), limits=limits))
    assert "max_string_chars" in str(error)


def test_a_long_name_in_a_refusal_is_cut(tmp_path: Path) -> None:
    long_name = "n" * 500 + ".json"
    error = _refused(lambda: read_state_document(tmp_path / long_name))
    assert "n" * 250 not in str(error)
    assert "..." in str(error)


def test_a_declared_time_that_differs_from_the_held_time_is_refused_not_dropped(
    block: Dict[str, Any], slice_uri: str, state_dir: Path
) -> None:
    first = _form(block, slice_uri, state_dir, committed_at=DECLARED)
    before = _tree(state_dir)
    same = _form(block, slice_uri, state_dir, committed_at=DECLARED)
    assert render_state_document(first) == render_state_document(same)
    with pytest.raises(FluxError) as caught:
        _form(block, slice_uri, state_dir, committed_at="2020-01-01T00:00:00.000Z")
    assert caught.value.code.code == "FLX-5044"
    assert "never re-dated" in str(caught.value)
    assert _tree(state_dir) == before


def test_a_state_another_stage_formed_first_keeps_the_time_it_was_given_and_a_declaration_is_refused(
    block: Dict[str, Any], rows: List[Dict[str, Any]], slice_uri: str, state_dir: Path
) -> None:
    from tests.concordance.conftest import build_compiled

    compiled = build_compiled(block)
    BoundaryStore.for_state_dir(
        state_dir, max_checks_per_state=compiled.block.budget.max_checks_per_state
    ).commit(
        rows=rows,
        compiled=compiled,
        slice_reference=SliceReference(uri=slice_uri, first_line=1, last_line=len(rows)),
        stamped_at="2026-01-01T00:00:00.000Z",
    )
    held = _form(block, slice_uri, state_dir)
    assert held.committed_at == "2026-01-01T00:00:00.000Z"
    with pytest.raises(FluxError) as caught:
        _form(block, slice_uri, state_dir, committed_at=DECLARED)
    assert caught.value.code.code == "FLX-5044"


def test_a_declared_instant_is_written_in_upper_case_so_the_document_fits_its_schema(
    block: Dict[str, Any], slice_uri: str, state_dir: Path
) -> None:
    state = _form(block, slice_uri, state_dir, committed_at="2026-08-01t12:00:00z")
    assert state.committed_at == "2026-08-01T12:00:00Z"
    jsonschema = pytest.importorskip("jsonschema")
    jsonschema.validate(_document(state), SCHEMA)


@pytest.mark.parametrize("bound", [None, 0, -1, True, 1.5, "10"])
def test_a_slice_bound_that_is_not_a_whole_number_is_refused_not_a_lenient_open(
    block: Dict[str, Any], slice_uri: str, state_dir: Path, bound: Any
) -> None:
    with pytest.raises(FluxError) as caught:
        _form(block, slice_uri, state_dir, max_slice_bytes=bound)
    assert caught.value.code.code == "FLX-5035"
    assert not state_dir.exists()


def test_the_default_slice_bound_is_the_one_the_help_and_the_reference_state() -> None:
    from flux_engine.concordance.boundary.state_document import DEFAULT_MAX_SLICE_BYTES

    assert DEFAULT_MAX_SLICE_BYTES == 64 * 1024 * 1024


@pytest.mark.parametrize("member", ["C1", "blinding", "extra"])
def test_a_statistic_may_hold_only_the_three_members_the_format_names(
    state: CommittedState, member: str
) -> None:
    document = _document(state)
    document["state"]["S"][member] = []
    _refused(lambda: load_state_document(_bytes(document)))


def test_the_properties_of_a_statistic_are_objects(state: CommittedState) -> None:
    document = _document(state)
    document["state"]["S"]["properties"] = [1, "x"]
    _refused(lambda: load_state_document(_bytes(document)))


@pytest.mark.parametrize(
    "uri", ["javascript:alert(1)", "http://example.org/x", "/tmp/x", "file:/x"]
)
def test_the_slice_reference_of_format_1_0_0_is_a_file_url(state: CommittedState, uri: str) -> None:
    document = _as_1_0_0(_document(state), uri=uri)
    _refused(lambda: load_state_document(_bytes(document)))


@pytest.mark.parametrize(
    "digest",
    [
        "javascript:alert(1)",
        "file:///owner/slice.ndjson",
        "sha256:" + "0" * 64,
        "hmac-sha256:" + "0" * 63,
        "hmac-sha256:" + "0" * 65,
        "hmac-sha256:" + "g" * 64,
        "HMAC-SHA256:" + "0" * 64,
    ],
)
def test_the_slice_digest_is_an_hmac_digest_and_nothing_else(
    state: CommittedState, digest: str
) -> None:
    document = _document(state)
    document["state"]["slice"]["digest"] = digest
    error = _refused(lambda: load_state_document(_bytes(document)))
    assert "state.slice.digest" in str(error)


def test_a_slice_digest_function_the_reader_does_not_know_is_refused_by_that_rule_alone(
    state: CommittedState,
) -> None:
    document = _document(state)
    document["state"]["slice"]["digestFunction"] = "hmac-sha256/flux-fidelity-slice-seal/2"
    error = _refused(lambda: load_state_document(_bytes(document)))
    assert "state.slice.digestFunction" in str(error)


def test_the_column_commitments_are_checked_for_their_shape_and_never_for_their_value(
    state: CommittedState,
) -> None:
    """A consumer cannot recompute ``C1``: the reader checks the shape and the order only."""
    document = _document(state)
    document["state"]["C1"][0]["root"] = "sha256:" + "0" * 64
    read = load_state_document(_bytes(document))
    assert read.to_document()["C1"][0]["root"] == "sha256:" + "0" * 64
    document["state"]["C1"][0]["column"] = SECRET
    error = _refused(lambda: load_state_document(_bytes(document)))
    assert SECRET not in str(error)


def test_a_signature_is_read_only_in_a_document_of_format_1_1_0(state: CommittedState) -> None:
    signed = _signed_document(state)
    assert load_state_document(_bytes(signed)).signature == signed["signature"]
    old = _as_1_0_0(signed)
    old["signature"] = signed["signature"]
    error = _refused(lambda: load_state_document(_bytes(old)))
    assert "document" in str(error)


def test_a_lone_surrogate_anywhere_in_the_document_is_refused(state: CommittedState) -> None:
    document = _document(state)
    document["state"]["S"]["properties"][0]["note"] = "a\ud800b"
    _refused(lambda: load_state_document(json.dumps(document).encode("ascii")))
    document = _document(state)
    document["state"]["S"]["properties"][0]["a\ud800b"] = 1
    _refused(lambda: load_state_document(json.dumps(document).encode("ascii")))


def test_a_large_input_is_refused_by_its_size_before_it_is_decoded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = b"{" + b" " * 100 + b"}"

    def never(self: bytes, *_args: Any, **_kwargs: Any) -> str:
        raise AssertionError("decoded before the size was checked")

    class Guarded(bytes):
        decode = never  # type: ignore[assignment]

    error = _refused(
        lambda: load_state_document(Guarded(data), limits=StateDocumentLimits(max_bytes=10))
    )
    assert "max_bytes" in str(error)


def test_a_count_larger_than_the_lines_is_refused_by_that_rule_alone(
    state: CommittedState,
) -> None:
    document = _document(state)
    document["state"]["recordCount"] = 999
    document["state"]["S"]["recordCount"] = 999
    error = _refused(lambda: load_state_document(_bytes(document)))
    assert "lines" in str(error)


def test_a_table_name_that_is_not_unicode_is_refused_by_that_rule_alone(
    state: CommittedState,
) -> None:
    document = _document(state)
    document["state"]["exposeId"] = "a\ud800b"
    document["state"]["S"]["exposeId"] = "a\ud800b"
    error = _refused(lambda: load_state_document(json.dumps(document).encode("ascii")))
    assert "not Unicode" in str(error)


def test_an_integer_past_2_to_the_53_is_refused_wherever_it_is(state: CommittedState) -> None:
    document = _document(state)
    document["state"]["S"]["properties"][0]["k"] = 2**60
    error = _refused(lambda: load_state_document(_bytes(document)))
    assert "past 9007199254740991" in str(error)
    document["state"]["S"]["properties"][0]["k"] = -(2**60)
    _refused(lambda: load_state_document(_bytes(document)))
    document["state"]["S"]["properties"][0]["k"] = 2**53 - 1
    assert load_state_document(_bytes(document))


# ---------------------------------------------------------------------------
# A level the bundle does not declare is not written
# ---------------------------------------------------------------------------


def _tree(directory: Path) -> Dict[str, bytes]:
    return {
        str(path.relative_to(directory)): path.read_bytes()
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


def _with_stray_level(
    rows: List[Dict[str, Any]], level: str = "zz-stray-level-17"
) -> List[Dict[str, Any]]:
    changed = [dict(row) for row in rows]
    changed[3]["market"] = level
    return changed


def test_a_level_the_bundle_does_not_declare_is_refused_naming_the_column_and_never_the_level(
    block: Dict[str, Any], rows: List[Dict[str, Any]], tmp_path: Path, state_dir: Path
) -> None:
    uri = _slice_file(tmp_path, _with_stray_level(rows), "stray.ndjson")
    with pytest.raises(FluxError) as caught:
        _form(block, uri, state_dir)
    assert caught.value.code.code == "FLX-5005"
    assert "market" in str(caught.value) and "row 3" in str(caught.value)
    assert "declared support" in str(caught.value)
    assert "zz-stray-level-17" not in str(caught.value)
    assert not state_dir.exists()


def test_a_refused_level_leaves_a_state_directory_that_holds_states_exactly_as_it_was(
    block: Dict[str, Any],
    rows: List[Dict[str, Any]],
    tmp_path: Path,
    state_dir: Path,
    slice_uri: str,
    state: CommittedState,
) -> None:
    before = _tree(state_dir)
    assert before
    block["extension"]["fidelity"]["records"]["min"] = 1  # only the level can refuse this slice
    with pytest.raises(FluxError) as caught:
        _form(block, _slice_file(tmp_path, _with_stray_level(rows), "stray.ndjson"), state_dir)
    assert "declared support" in str(caught.value)
    assert _tree(state_dir) == before


def test_a_declared_level_and_a_null_are_not_refused(
    block: Dict[str, Any], rows: List[Dict[str, Any]], tmp_path: Path, state_dir: Path
) -> None:
    block["extension"]["fidelity"]["columns"]["market"]["null"] = "exclude"
    block["extension"]["fidelity"]["records"]["min"] = 3
    changed = [dict(row) for row in rows]
    changed[3]["market"] = None
    state = _form(block, _slice_file(tmp_path, changed, "null.ndjson"), state_dir)
    assert state.ordinal == 1


def test_a_column_the_block_does_not_declare_is_not_read_and_its_values_stay_out_of_s(
    block: Dict[str, Any], rows: List[Dict[str, Any]], tmp_path: Path, state_dir: Path
) -> None:
    del block["extension"]["fidelity"]["columns"]["market"]
    block["extension"]["fidelity"]["properties"] = [
        entry
        for entry in block["extension"]["fidelity"]["properties"]
        if entry.get("column") != "market" and entry.get("groupBy") != "market"
    ]
    state = _form(block, _slice_file(tmp_path, _with_stray_level(rows), "free.ndjson"), state_dir)
    assert state.record_count == 8
    assert "zz-stray-level-17" not in json.dumps(state.to_document())


def test_the_command_writes_nothing_for_a_level_the_bundle_does_not_declare(
    block: Dict[str, Any], rows: List[Dict[str, Any]], tmp_path: Path, state_dir: Path
) -> None:
    uri = _slice_file(tmp_path, _with_stray_level(rows), "stray.ndjson")
    out = tmp_path / "out.json"
    block["extension"]["fidelity"]["records"]["min"] = 1  # only the level can refuse this slice
    with pytest.raises(FluxError) as caught:
        write_state_document(out, _form(block, uri, state_dir))
    assert "declared support" in str(caught.value)
    assert not out.exists()


def test_a_record_set_the_statistic_refuses_leaves_the_state_directory_as_it_was(
    block: Dict[str, Any],
    rows: List[Dict[str, Any]],
    tmp_path: Path,
    state_dir: Path,
    state: CommittedState,
) -> None:
    """A group below records.min is refused after the vault would have kept an ordinal for it."""
    before = _tree(state_dir)
    thin = [dict(row) for row in rows]
    for index in (0, 2):
        thin[index]["market"] = "uk"  # one market now holds six records, the other two
    with pytest.raises(FluxError) as caught:
        _form(block, _slice_file(tmp_path, thin, "thin.ndjson"), state_dir)
    assert caught.value.code.code == "FLX-5005"
    assert _tree(state_dir) == before
    again = _form(block, _slice_file(tmp_path, rows, "same.ndjson"), state_dir)
    assert again.ordinal == 1


# ---------------------------------------------------------------------------
# Keys and texts are held to the bounds before any of them is normalised
# ---------------------------------------------------------------------------

ACUTE = "\u0301"
#: Characters that are marks, or decompose to marks: U+0F73 is none by its own class and two by
#: its decomposition, and U+0344 is one and decomposes to two.
MARKS = "\u0301\u0316\u0344\u0f73"
A_RUN = re.compile(f"[{MARKS}]{{31}}")
TOO_MANY_MARKS = "more than 30 combining marks in a row"


def _in_a_key(entry: Dict[str, Any], text: str) -> None:
    entry[text] = 1


def _in_a_value(entry: Dict[str, Any], text: str) -> None:
    entry["note"] = text


def _in_a_list(entry: Dict[str, Any], text: str) -> None:
    entry["notes"] = ["first", text]


def _in_a_list_in_a_list(entry: Dict[str, Any], text: str) -> None:
    entry["notes"] = [["first"], [text]]


def _in_a_key_of_an_object_in_a_list(entry: Dict[str, Any], text: str) -> None:
    entry["notes"] = [{"a": 1}, {text: 1}]


PLACES = [
    _in_a_key,
    _in_a_value,
    _in_a_list,
    _in_a_list_in_a_list,
    _in_a_key_of_an_object_in_a_list,
]


def _holding(
    state: CommittedState, put: Callable[[Dict[str, Any], str], None], text: str
) -> Dict[str, Any]:
    document = _document(state)
    put(document["state"]["S"]["properties"][0], text)
    return document


@pytest.fixture()
def normalised(monkeypatch: pytest.MonkeyPatch) -> List[str]:
    """Every text given to ``unicodedata.normalize``, in this module or in any other."""
    given_texts: List[str] = []
    real = unicodedata.normalize

    def spy(form: Any, text: str) -> str:
        given_texts.append(text)
        return real(form, text)

    monkeypatch.setattr(unicodedata, "normalize", spy)
    return given_texts


def _none_outside_the_bounds(texts: List[str]) -> bool:
    longest = StateDocumentLimits().max_string_chars
    return all(len(text) <= longest and A_RUN.search(text) is None for text in texts)


@pytest.mark.parametrize("escaped", [True, False], ids=["escapes", "utf8"])
@pytest.mark.parametrize("character", [ACUTE, "\u00e9"], ids=["marks", "letters"])
@pytest.mark.parametrize("put", PLACES)
def test_a_text_past_the_bound_is_refused_and_never_normalised(
    state: CommittedState,
    normalised: List[str],
    put: Callable[[Dict[str, Any], str], None],
    character: str,
    escaped: bool,
) -> None:
    data = json.dumps(_holding(state, put, character * 65_537), ensure_ascii=escaped).encode()
    del normalised[:]
    error = _refused(lambda: load_state_document(data))
    assert "max_string_chars" in str(error)
    assert _none_outside_the_bounds(normalised)


@pytest.mark.parametrize("escaped", [True, False], ids=["escapes", "utf8"])
@pytest.mark.parametrize("length", [31, 65_536])
@pytest.mark.parametrize("put", PLACES)
def test_a_run_of_marks_past_the_limit_is_refused_and_never_normalised(
    state: CommittedState,
    normalised: List[str],
    put: Callable[[Dict[str, Any], str], None],
    length: int,
    escaped: bool,
) -> None:
    data = json.dumps(_holding(state, put, ACUTE * length), ensure_ascii=escaped).encode()
    del normalised[:]
    error = _refused(lambda: load_state_document(data))
    assert TOO_MANY_MARKS in str(error)
    assert ACUTE not in str(error)
    assert _none_outside_the_bounds(normalised)


def test_four_values_of_marks_at_the_string_bound_are_refused_and_never_normalised(
    tmp_path: Path, state: CommittedState, normalised: List[str]
) -> None:
    document = _signed_document(state)
    entry = document["state"]["S"]["properties"][0]
    for index in range(4):
        entry[f"note{index}"] = (ACUTE + "\u0316") * 32_768
    path = tmp_path / "marks.json"
    path.write_bytes(_bytes(document))
    del normalised[:]
    error = _refused(lambda: read_state_document(path))
    assert TOO_MANY_MARKS in str(error)
    assert _none_outside_the_bounds(normalised)


@pytest.mark.parametrize("escaped", [True, False], ids=["escapes", "utf8"])
@pytest.mark.parametrize("put", PLACES)
def test_a_run_of_marks_at_the_limit_is_read_with_the_digest_and_the_payload_of_the_whole_text(
    state: CommittedState, put: Callable[[Dict[str, Any], str], None], escaped: bool
) -> None:
    text = "x" + ACUTE * 30 + "y" + ACUTE * 30
    document = _holding(state, put, text)
    read = load_state_document(json.dumps(document, ensure_ascii=escaped).encode())
    assert read.document_digest == f"sha256:{sha256_hex(canonical_bytes(document))}"
    assert read.signed_payload == state_signing_payload(document)
    assert text in _walk_strings(read.to_document())


@pytest.mark.parametrize(
    "text, held",
    [
        ("\u00e9" + ACUTE * 29, True),
        ("\u00e9" + ACUTE * 30, False),
        ("\u0344" * 15, True),
        ("\u0344" * 16, False),
        ("\u0f73" * 15, True),
        ("\u0f73" * 16, False),
        ("\u00e9" * 1_000, True),
        ("\u5b57" * 1_000, True),
    ],
)
def test_a_run_of_marks_is_counted_over_the_decomposed_text(
    state: CommittedState, text: str, held: bool
) -> None:
    data = _bytes(_holding(state, _in_a_value, text))
    if held:
        assert load_state_document(data)
    else:
        assert TOO_MANY_MARKS in str(_refused(lambda: load_state_document(data)))


@given(
    st.lists(
        st.tuples(st.sampled_from("ax\u00e9\u1f82" + MARKS), st.integers(1, 32)), max_size=5
    ).map(lambda runs: "".join(character * count for character, count in runs))
)
def test_every_spelling_of_one_text_is_read_or_refused_alike(text: str) -> None:
    classes = [unicodedata.combining(c) != 0 for c in unicodedata.normalize("NFD", text)]
    longest = max((len(list(run)) for mark, run in itertools.groupby(classes) if mark), default=0)
    for spelling in (text, unicodedata.normalize("NFC", text), unicodedata.normalize("NFD", text)):
        assert module._has_long_run_of_marks(spelling) is (longest > 30)


@pytest.mark.parametrize(
    "name, document_digest, payload_digest",
    [
        (
            "boundary-state-1-1-example.json",
            "sha256:57fc2194e1e8cf690281496362c2e382536dacf38c902675da62a1491ed556a4",
            "49db34247d00f83cdb14a2668d15cb60ae224cda2d20c70134a832554c659493",
        ),
        (
            "boundary-state-1-0-example.json",
            "sha256:d7805042078755ca3ae8ec924b24625d4f47832aa026e9497dbd68c689c1114f",
            sha256_hex(b""),
        ),
    ],
)
def test_the_published_examples_keep_their_digest_and_their_signed_payload(
    name: str, document_digest: str, payload_digest: str
) -> None:
    read = read_state_document(SPEC / name)
    assert read.document_digest == document_digest
    assert sha256_hex(read.signed_payload) == payload_digest


@pytest.mark.parametrize("marks, written", [(30, True), (31, False)])
def test_the_owner_is_told_of_a_level_the_reader_would_refuse_and_nothing_is_written(
    block: Dict[str, Any], tmp_path: Path, state_dir: Path, marks: int, written: bool
) -> None:
    level = "uk" + ACUTE * marks
    block["extension"]["fidelity"]["columns"]["market"]["support"]["values"] = ["ie", level]
    rows = [dict(row) for row in block["committedSlice"]]
    for row in rows:
        if row["market"] == "uk":
            row["market"] = level
    uri = _slice_file(tmp_path, rows, "marks.ndjson")
    if written:
        state = _form(block, uri, state_dir)
        target = write_state_document(tmp_path / "doc.json", state, signer=_signer())
        check_owner_signature(
            read_state_document(target), _public(OWNER_SEED), where="the document"
        )
        return
    error = _refused(lambda: _form(block, uri, state_dir))
    assert "would not be a document this reader reads" in str(error)
    assert TOO_MANY_MARKS in str(error)
    assert not state_dir.exists()


def test_records_whose_document_no_reader_takes_leave_a_state_directory_as_it_was(
    block: Dict[str, Any], tmp_path: Path, state_dir: Path, state: CommittedState
) -> None:
    before = _tree(state_dir)
    level = "uk" + ACUTE * 31
    block["extension"]["fidelity"]["columns"]["market"]["support"]["values"] = ["ie", level]
    rows = [
        dict(row, market=level) if row["market"] == "uk" else dict(row)
        for row in block["committedSlice"]
    ]
    _refused(lambda: _form(block, _slice_file(tmp_path, rows, "marks.ndjson"), state_dir))
    assert _tree(state_dir) == before
