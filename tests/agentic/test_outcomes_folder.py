# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Moving a clone's outcomes to another machine: what is written, what an import refuses, and the replay.

The small fleet's scenario and archetype skills are recorded for seven ticks with one entry of a person. Each
refusal of docs/spec/OUTCOMES-FOLDER-SPEC.md has a test here that makes the manifest agree with the
change first, so what refuses the folder is the check the row names and not the manifest's digests.
"""

from __future__ import annotations

import getpass
import hashlib
import inspect
import json
import os
import shutil
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List

import pytest

if not os.environ.get("FLUX_AGENTIC_INSTALLED"):
    pytest.importorskip("flux_engine_agentic")

from flux_engine import safeio  # noqa: E402
from flux_engine.clone import leaf as leaf_mod  # noqa: E402
from flux_engine.clone import resume_clone, start_clone  # noqa: E402
from flux_engine.clone.calls import CallBinding, TickCalls  # noqa: E402
from flux_engine.clone.run import add_entry  # noqa: E402
from flux_engine.core.canonical import canonical_bytes  # noqa: E402
from flux_engine.core.errors import FluxError  # noqa: E402
from flux_engine_agentic import outcomes_folder  # noqa: E402
from flux_engine_agentic.client import Answer, ModelClient  # noqa: E402
from flux_engine_agentic.endpoint import parse_endpoint  # noqa: E402
from flux_engine_agentic.outcomes import OutcomeStore  # noqa: E402
from flux_engine_agentic.outcomes_folder import (  # noqa: E402
    MayBePrivate,
    export_outcomes,
    import_outcomes,
)
from tests.agentic._folder import (  # noqa: E402
    LINE_FILES,
    MANIFEST,
    RECORDED,
    THROUGH,
    edit_lines,
    files_of,
    read_manifest,
    record,
    reindex,
    replace_blob,
    replay,
    reseal,
    write_manifest,
)
from tests.agentic._scenario import (  # noqa: E402
    DWELL,
    Down,
    Scripted,
    drift,
    gentle,
    opened,
    skills_driver,
)
from tests.clone._recorded import Recorded  # noqa: E402

pytestmark = pytest.mark.integration

recorded = pytest.fixture(scope="module", name="recorded")(opened)


@pytest.fixture(scope="module")
def clone(recorded: Recorded, tmp_path_factory: pytest.TempPathFactory) -> Any:
    where = tmp_path_factory.mktemp("clone") / "c"
    return SimpleNamespace(path=where, head=record(recorded, where))


@pytest.fixture(scope="module")
def exported(clone: Any, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return export_outcomes(clone.path, tmp_path_factory.mktemp("exported") / "folder").path


@pytest.fixture
def folder(exported: Path, tmp_path: Path) -> Path:
    """A copy of the exported folder, for a test to change."""
    return Path(shutil.copytree(exported, tmp_path / "folder"))


def _refused(folder: Path, head: str, *words: str) -> str:
    """Import *folder*, which must be refused with all of *words* and leave nothing behind."""
    out = folder.parent / "imported"
    before = sorted(path.name for path in folder.parent.iterdir())
    with pytest.raises(FluxError) as caught:
        import_outcomes(folder, out, assert_head=head)
    assert caught.value.code.code == "FLX-4124", caught.value
    text = str(caught.value)
    for word in words:
        assert word in text, text
    assert sorted(path.name for path in folder.parent.iterdir()) == before
    return text


# -- the round trip ----------------------------------------------------------------------------------


def test_a_folder_replays_to_the_same_head_with_no_model_and_no_network_once_the_clone_is_gone(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    where = tmp_path / "c"
    head = record(recorded, where)
    written = export_outcomes(where, tmp_path / "folder")
    shutil.rmtree(where)

    def no_socket(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a socket was opened")

    monkeypatch.setattr(socket, "socket", no_socket)
    monkeypatch.setattr(socket, "create_connection", no_socket)
    moved = import_outcomes(written.path, tmp_path / "moved", assert_head=head)
    shutil.rmtree(written.path)
    assert moved.head == written.head == head and moved.through == THROUGH
    assert replay(recorded, moved.path, head) == head


def test_a_folder_recorded_on_another_machine_replays_to_its_head_here(tmp_path: Path) -> None:
    """``tests/fixtures/outcomes-folder``, recorded once and replayed on every system the tests run on."""
    head = "sha256:c8d972c11f0aec63a77bb03782c670d736576c27976a61ae0ebe0daa9785e324"
    (run,) = (RECORDED / "state" / "runs").iterdir()
    held = Recorded(RECORDED / "bundle", RECORDED / "state", run.name)
    moved = import_outcomes(RECORDED / "folder", tmp_path / "moved", assert_head=head)
    assert files_of(moved.path) == files_of(RECORDED / "folder")
    assert replay(held, moved.path, head) == head


def test_an_import_copies_the_folder_byte_for_byte_and_says_what_the_export_said(
    clone: Any, exported: Path, tmp_path: Path
) -> None:
    again = export_outcomes(clone.path, tmp_path / "again")
    moved = import_outcomes(exported, tmp_path / "moved", assert_head=clone.head)
    assert files_of(moved.path) == files_of(exported) == files_of(again.path)
    assert {**vars(moved), "path": None} == {**vars(again), "path": None}
    twice = import_outcomes(moved.path, tmp_path / "twice", assert_head=clone.head)
    assert files_of(twice.path) == files_of(exported)


def test_an_export_reads_the_clone_and_changes_nothing(clone: Any, tmp_path: Path) -> None:
    before = files_of(clone.path)
    export_outcomes(clone.path, tmp_path / "folder")
    assert files_of(clone.path) == before


def test_the_result_names_what_a_replay_needs(
    clone: Any, recorded: Recorded, tmp_path: Path
) -> None:
    written = export_outcomes(clone.path, tmp_path / "folder")
    lines = (clone.path / "outcomes.ndjson").read_bytes().splitlines()
    keys = [json.loads(line)["key"] for line in lines]
    assert written.run_id == recorded.run_id and written.tick_ms == 86_400_000
    assert written.simulation_id == "s"
    assert written.policy_digests == tuple(sorted({key["policyDigest"] for key in keys}))
    assert written.model_pins == tuple(sorted({key["modelPin"] for key in keys}))


@pytest.mark.skipif(os.name != "posix", reason="POSIX modes")
def test_a_folder_is_its_owners_alone(exported: Path) -> None:
    assert exported.stat().st_mode & 0o777 == 0o700
    for path in exported.rglob("*"):
        assert path.stat().st_mode & 0o077 == 0, path


def test_the_line_files_and_the_manifest_hold_no_path_host_user_or_time(
    clone: Any, exported: Path, recorded: Recorded
) -> None:
    text = b"".join((exported / name).read_bytes() for name in (MANIFEST, *LINE_FILES)).decode()
    for secret in (
        str(clone.path),
        str(recorded.bundle),
        str(recorded.state),
        socket.gethostname(),
        getpass.getuser(),
    ):
        assert secret not in text
    assert set(read_manifest(exported)) == {
        "_schemaURL",
        "digest",
        "files",
        "formatVersion",
        "head",
        "runDigest",
        "runId",
        "simulationId",
        "through",
        "tickMs",
    }


def test_only_what_a_committed_leaf_binds_is_exported(recorded: Recorded, tmp_path: Path) -> None:
    where = tmp_path / "c"
    head = record(recorded, where)
    whole = files_of(export_outcomes(where, tmp_path / "before").path)
    # An outcome a crash left ahead of its tick, and an entry for a tick that is not made yet.
    store = OutcomeStore.open(where, writer=True)
    first = store.outcomes()[0]
    path = (*first.key.seed_path[:-1], 99)
    key = type(first.key)(path, first.key.model_pin, "sha256:" + "0" * 64, first.key.policy_digest)
    ahead = b'{"kind":"timeout","reason":"deadline"}'
    store.record(key, "timeout", ahead, model=None, requested=1, used=None)
    assert add_entry(where, DWELL, {"model": "sedan"}, 900).verdict.accepted
    written = export_outcomes(where, tmp_path / "after")
    assert files_of(written.path) == whole and written.head == head


def test_a_clone_whose_model_never_answered_moves_too(recorded: Recorded, tmp_path: Path) -> None:
    where = tmp_path / "c"
    head = record(recorded, where, Down())
    written = export_outcomes(where, tmp_path / "folder")
    assert written.may_be_private.raw_replies == 0
    assert written.may_be_private.reported_models == ()
    # Every timeout is the same record, so the store holds it once.
    assert len(list((written.path / "outcomes/blobs/sha256").iterdir())) == 1
    moved = import_outcomes(written.path, tmp_path / "moved", assert_head=head)
    assert replay(recorded, moved.path, head) == head


# -- what may be private -------------------------------------------------------------------------------


class _Chatty(Scripted):
    """A server that states a time and a file's path, and answers its second call in words that repeat the prompt."""

    MODEL_PATH = "/Users/ada/models/fleet.gguf"

    def call(self, request: Any, *, prompt_digest: str, deadline: float) -> Any:
        reply = json.loads(super().call(request, prompt_digest="", deadline=deadline).raw)
        reply.update(id="chatcmpl-1", created=1797968361, model=self.MODEL_PATH)
        if len(self.asked) == 1:
            reply["choices"][0]["message"]["content"] = self.asked[0]["messages"][1]["content"]
        return Answer(json.dumps(reply).encode("utf-8"))


def test_the_export_returns_what_may_be_private(clone: Any, tmp_path: Path) -> None:
    written = export_outcomes(clone.path, tmp_path / "folder")
    entries = (written.path / "entries.ndjson").read_bytes().splitlines()
    assert written.may_be_private == MayBePrivate(
        outcomes=6,
        raw_replies=6,
        reported_models=("test-model-1b",),
        replies_with_time=0,
        replies_with_text=0,
        person_entries=1,
        model_entries=len(entries) - 1,
    )


def test_a_note_leaves_with_the_folder_only_when_a_reply_repeats_it_and_the_result_says_so(
    recorded: Recorded, tmp_path: Path
) -> None:
    notes = "canary: the depot in Marl closes in May"
    quiet, loud = tmp_path / "quiet", tmp_path / "loud"
    record(recorded, quiet, notes=notes)
    record(recorded, loud, _Chatty(drift), notes=notes)
    first = export_outcomes(quiet, tmp_path / "first")
    assert not any(b"canary" in data for data in files_of(first.path).values())
    assert first.may_be_private.replies_with_text == 0
    second = export_outcomes(loud, tmp_path / "second")
    assert any(b"canary" in data for data in files_of(second.path).values())
    assert second.may_be_private.replies_with_text == 1
    assert second.may_be_private.replies_with_time == 6
    assert second.may_be_private.reported_models == (_Chatty.MODEL_PATH,)


def _says(**members: Any) -> Callable[[Dict[str, Any]], Any]:
    return lambda reply: reply["choices"][0]["message"].update(members)


@pytest.mark.parametrize(
    ("change", "text"),
    [
        (lambda reply: None, False),
        (_says(content='{"s0": 1, "t2": {"t0": 2.5}}'), False),
        (_says(refusal=None, tool_calls=[], reasoning=None), False),
        (lambda reply: reply.update(system_fingerprint="fp", timings={"prompt_ms": 1.5}), False),
        (lambda reply: reply.update(prompt_token_ids=None), False),
        (_says(content='{"s0": "word"}'), True),
        (_says(content='{"word": 1}'), True),
        (_says(content='{"s0": [101, 2054]}'), True),
        (_says(content='{"s0": 1'), True),
        (_says(content="7"), True),
        (_says(content="", refusal="No."), True),
        (_says(reasoning_content="I see"), True),
        (_says(role="the note"), True),
        (lambda reply: reply["choices"][0].update(finish_reason="length"), True),
        (lambda reply: reply["choices"][0].update(finish_reason="the note"), True),
        (lambda reply: reply["choices"][0].update(logprobs={"content": [{"token": "a"}]}), True),
        (lambda reply: reply.update(object="the note"), True),
        (lambda reply: reply.update(prompt_token_ids=[101, 2054]), True),
        (lambda reply: reply.update(served_by={"host": "ada-mac"}), True),
        (lambda reply: reply.update({"the note": None}), True),
        (lambda reply: reply["usage"].update({"the note": 1}), True),
        (lambda reply: reply.update(created="today"), True),
        (lambda reply: reply.update(id={"the note": 1}), True),
    ],
)
def test_text_in_a_reply_is_counted_wherever_the_server_put_it(
    change: Callable[[Dict[str, Any]], Any], text: bool
) -> None:
    reply = {
        "id": "r",
        "model": "m",
        "choices": [
            {"message": {"role": "assistant", "content": '{"s0": 1}'}, "finish_reason": "stop"}
        ],
        "usage": {"completion_tokens": 3, "prompt_tokens_details": {"cached_tokens": 1}},
    }
    change(reply)
    body = json.dumps(reply).encode("utf-8")
    stored = SimpleNamespace(kind="answer", model="m", used=3)
    found = outcomes_folder._reply(SimpleNamespace(where="here"), stored, body)
    assert found is not None and found[1] is not text


class _Keyed(BaseHTTPRequestHandler):
    """A loopback server that answers by the schema and keeps the key each request came with."""

    model = Scripted(drift)
    keys: List[str] = []

    def do_POST(self) -> None:  # noqa: N802 - the name http.server looks for
        body = self.rfile.read(int(self.headers["Content-Length"]))
        type(self).keys.append(self.headers["Authorization"])
        reply = self.model.call(SimpleNamespace(body=body), prompt_digest="", deadline=1.0).raw
        self.send_response(200)
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass


def test_an_api_key_is_not_in_the_folder(recorded: Recorded, tmp_path: Path) -> None:
    with ThreadingHTTPServer(("127.0.0.1", 0), _Keyed) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        endpoint = parse_endpoint(f"http://127.0.0.1:{server.server_address[1]}")
        record(recorded, tmp_path / "c", ModelClient(endpoint, api_key="canary-key"))
        server.shutdown()
    assert _Keyed.keys and all("canary-key" in key for key in _Keyed.keys)
    written = export_outcomes(tmp_path / "c", tmp_path / "folder")
    assert not any(b"canary-key" in data for data in files_of(written.path).values())


# -- a damaged folder ----------------------------------------------------------------------------------


def test_one_flipped_byte_in_any_file_is_refused(clone: Any, folder: Path) -> None:
    files = files_of(folder)
    assert len(files) == 4 + 2 + 6
    for name, data in files.items():
        for place in (0, len(data) // 2, len(data) - 1):
            changed = bytearray(data)
            changed[place] ^= 1
            (folder / name).write_bytes(changed)
            _refused(folder, clone.head)
        (folder / name).write_bytes(data)
    import_outcomes(folder, folder.parent / "whole", assert_head=clone.head)


def test_a_value_no_leaf_binds_is_held_by_the_folders_own_digests(clone: Any, folder: Path) -> None:
    """A tick length and a token budget pass every other check, so a digest alone tells that one changed."""
    document = read_manifest(folder)
    whole = (folder / MANIFEST).read_bytes()
    write_manifest(folder, {**document, "tickMs": document["tickMs"] + 1}, digest=False)
    _refused(folder, clone.head, f"{MANIFEST}: its digest is not the digest of its other members")
    (folder / MANIFEST).write_bytes(whole)
    index = folder / "outcomes.ndjson"
    lines = index.read_bytes()
    index.write_bytes(lines.replace(b'"requested":400', b'"requested":399', 1))
    assert index.read_bytes() != lines
    _refused(folder, clone.head, "outcomes.ndjson: its digest is not the one the manifest states")


def test_a_missing_file_is_refused_by_name(clone: Any, folder: Path) -> None:
    for name, data in files_of(folder).items():
        (folder / name).unlink()
        _refused(folder, clone.head, name, "missing")
        (folder / name).write_bytes(data)


@pytest.mark.parametrize("inside", ["", "outcomes", "outcomes/blobs", "outcomes/blobs/sha256"])
@pytest.mark.parametrize("directory", [False, True])
def test_a_file_or_a_folder_the_format_does_not_have_is_refused(
    clone: Any, folder: Path, inside: str, directory: bool
) -> None:
    extra = folder / inside / "extra\x1b[31m"
    extra.mkdir() if directory else extra.write_bytes(b"")
    text = _refused(folder, clone.head, "extra", "not a file of the format")
    assert "\x1b" not in text


@pytest.mark.skipif(os.name != "posix", reason="links and pipes")
def test_a_link_a_pipe_or_a_second_name_is_refused(
    clone: Any, folder: Path, exported: Path
) -> None:
    for name, data in files_of(folder).items():
        (folder / name).unlink()
        (folder / name).symlink_to(exported / name)
        _refused(folder, clone.head)
        (folder / name).unlink()
        os.mkfifo(folder / name)
        _refused(folder, clone.head)
        (folder / name).unlink()
        (folder / name).write_bytes(data)
    blob = next((folder / "outcomes/blobs/sha256").iterdir())
    os.link(blob, folder.parent / "second")
    _refused(folder, clone.head, "more than one link")
    (folder.parent / "second").unlink()
    for inside in ("outcomes/blobs/sha256", "outcomes/blobs", "outcomes"):
        shutil.rmtree(folder / inside)
        (folder / inside).symlink_to(exported / inside, target_is_directory=True)
        _refused(folder, clone.head, "is a link")
        (folder / inside).unlink()
        shutil.copytree(exported / inside, folder / inside)
    linked = folder.parent / "linked"
    linked.symlink_to(folder, target_is_directory=True)
    with pytest.raises(FluxError, match="is a link"):
        import_outcomes(linked, folder.parent / "out", assert_head=clone.head)


@pytest.mark.parametrize("name", ["../outside", "/etc/passwd", "outcomes/../../outside", "extra"])
def test_a_manifest_that_lists_another_path_is_refused(clone: Any, folder: Path, name: str) -> None:
    document = read_manifest(folder)
    document["files"][name] = {"sha256": "0" * 64, "size": 1}
    write_manifest(folder, document)
    _refused(folder, clone.head, MANIFEST)


@pytest.mark.parametrize(
    "change",
    [
        lambda text: text.replace(b'"through":7', b'"through":7.0'),
        lambda text: text.replace(b'"through":7', b'"through":7,"through":7'),
        lambda text: text.replace(b'"through":7', b'"through": 7'),
        lambda text: text.replace(b'"through":7', b'"through":NaN'),
        lambda text: text.replace(b'"formatVersion":"1-0-0"', b'"formatVersion":"1-1-0"'),
        lambda text: b"[" * 60_000,
        lambda text: b"\xff" + text,
        lambda text: text + b" " * outcomes_folder.MAX_MANIFEST_BYTES,
        lambda text: b"[]\n",
    ],
)
def test_a_manifest_that_is_not_the_format_is_refused(
    clone: Any, folder: Path, change: Callable[[bytes], bytes]
) -> None:
    path = folder / MANIFEST
    path.write_bytes(change(path.read_bytes()))
    _refused(folder, clone.head, MANIFEST)


# -- a foreign or changed outcome ------------------------------------------------------------------------


def _reply_of(folder: Path, line: int) -> Dict[str, Any]:
    document = json.loads((folder / "outcomes.ndjson").read_bytes().splitlines()[line])
    return json.loads(
        (folder / "outcomes/blobs/sha256" / document["outcome"]["digest"][7:]).read_bytes()
    )


def test_a_changed_answer_is_refused_by_tick_and_skill(clone: Any, folder: Path) -> None:
    reply = _reply_of(folder, 2)
    reply["choices"][0]["message"]["content"] = '{"s0": 1000}'
    replace_blob(folder, 2, json.dumps(reply).encode("utf-8"))
    _refused(folder, clone.head, "tick 4, skill 'scenario'", "not the outcome the leaf binds")


def test_a_changed_answer_under_its_old_name_is_refused_by_tick_and_skill(
    clone: Any, folder: Path
) -> None:
    line = json.loads((folder / "outcomes.ndjson").read_bytes().splitlines()[3])
    blob = folder / "outcomes/blobs/sha256" / line["outcome"]["digest"][7:]
    blob.write_bytes(blob.read_bytes().replace(b"stop", b"plop"))
    _refused(folder, clone.head, "tick 4, skill 'archetype'", "digest of the bytes differs")


def test_an_outcome_of_another_clone_is_refused(
    clone: Any, recorded: Recorded, folder: Path, tmp_path: Path
) -> None:
    record(recorded, tmp_path / "other", Scripted(gentle))
    other = export_outcomes(tmp_path / "other", tmp_path / "other-folder").path
    foreign = json.loads((other / "outcomes.ndjson").read_bytes().splitlines()[0])
    body = (other / "outcomes/blobs/sha256" / foreign["outcome"]["digest"][7:]).read_bytes()
    replace_blob(folder, 0, body, model=foreign["model"], tokens=foreign["tokens"])
    _refused(folder, clone.head, "tick 1, skill 'scenario'", "not the outcome the leaf binds")


def test_a_dropped_repeated_or_moved_outcome_is_refused(clone: Any, folder: Path) -> None:
    path = folder / "outcomes.ndjson"
    whole = path.read_bytes()

    def drop_last(lines: List[bytes]) -> List[bytes]:
        return lines[:-1]

    def drop_first(lines: List[bytes]) -> List[bytes]:
        return lines[1:]

    def repeat(lines: List[bytes]) -> List[bytes]:
        return [*lines, lines[-1]]

    def move(lines: List[bytes]) -> List[bytes]:
        return [lines[1], lines[0], *lines[2:]]

    for change, words in (
        (drop_last, ("tick 7, skill 'archetype'", "no line for the call")),
        (drop_first, ("tick 1, skill 'scenario'", "not the outcome the leaf binds")),
        (repeat, ("line 7", "nothing is asked twice")),
        (move, ("tick 1, skill 'scenario'", "not the outcome the leaf binds")),
    ):
        path.write_bytes(whole)
        edit_lines(folder, "outcomes.ndjson", change)
        _refused(folder, clone.head, *words)


def test_a_planted_outcome_is_refused(clone: Any, folder: Path) -> None:
    def plant(lines: List[bytes]) -> List[bytes]:
        document = json.loads(lines[-1])
        document["key"]["seedPath"][-1] += 1
        key = hashlib.sha256(canonical_bytes(document["key"])).hexdigest()
        document["keyDigest"] = "sha256:" + key
        return [*lines, canonical_bytes(document)]

    edit_lines(folder, "outcomes.ndjson", plant)
    _refused(folder, clone.head, "7 lines", "bind 6 calls")


def test_a_blob_no_line_names_is_refused(clone: Any, folder: Path) -> None:
    body = b"planted"
    name = hashlib.sha256(body).hexdigest()
    (folder / "outcomes/blobs/sha256" / name).write_bytes(body)
    _refused(folder, clone.head, name, "not a file of the format")


@pytest.mark.parametrize(
    "change",
    [
        {"model": "a-better-model"},
        {"tokens": {"requested": 400, "used": 31}},
        {"tokens": {"requested": 400, "used": None}},
        {"kind": "timeout", "model": None, "tokens": {"requested": 400, "used": None}},
    ],
)
def test_a_line_that_states_what_the_reply_does_not_hold_is_refused(
    clone: Any, folder: Path, change: Dict[str, Any]
) -> None:
    """No leaf binds a line's kind, model name or token count, so the head alone would let these pass."""

    def restate(lines: List[bytes]) -> List[bytes]:
        return [canonical_bytes({**json.loads(lines[0]), **change}), *lines[1:]]

    edit_lines(folder, "outcomes.ndjson", restate)
    _refused(folder, clone.head, "tick 1, skill 'scenario'", "line states")


def test_a_call_that_got_no_answer_keeps_its_kind(recorded: Recorded, tmp_path: Path) -> None:
    head = record(recorded, tmp_path / "c", Down())
    folder = export_outcomes(tmp_path / "c", tmp_path / "folder").path

    def rename(lines: List[bytes]) -> List[bytes]:
        return [lines[0].replace(b'"kind":"timeout"', b'"kind":"transportError"'), *lines[1:]]

    edit_lines(folder, "outcomes.ndjson", rename)
    _refused(folder, head, "tick 1, skill 'scenario'", "not the transportError its line states")


def test_calls_of_two_simulations_are_refused(clone: Any, folder: Path) -> None:
    lines = (folder / "leaves.ndjson").read_bytes().split(b"\n")[:-1]
    lines[1] = lines[1].replace(b'["sim","s",', b'["sim","t",', 1)
    leaves = outcomes_folder._read_leaves(lines)
    store = OutcomeStore.open(folder, writer=False)
    with pytest.raises(FluxError, match="not all of one simulation"):
        outcomes_folder._check(leaves, [], store.outcomes(), store.root, whole=True)


def test_a_source_that_is_no_path_is_named_as_the_source(tmp_path: Path) -> None:
    with pytest.raises(FluxError, match="cannot be listed") as caught:
        import_outcomes("a\x00b", tmp_path / "out", assert_head="sha256:" + "0" * 64)
    assert caught.value.code.code == "FLX-4124"


def test_the_replay_refuses_a_token_budget_no_leaf_binds(
    clone: Any, recorded: Recorded, folder: Path
) -> None:
    def restate(lines: List[bytes]) -> List[bytes]:
        document = json.loads(lines[0])
        document["tokens"]["requested"] = 399
        return [canonical_bytes(document), *lines[1:]]

    edit_lines(folder, "outcomes.ndjson", restate)
    moved = import_outcomes(folder, folder.parent / "moved", assert_head=clone.head)
    with pytest.raises(FluxError) as caught:
        replay(recorded, moved.path, clone.head)
    assert caught.value.code.code == "FLX-4120"


def test_a_tick_length_is_found_by_the_replay_only_when_it_moves_an_event(
    clone: Any, recorded: Recorded, folder: Path
) -> None:
    """The limit the page states: a wrong length that leaves every event in its tick gives the true head."""
    reseal(folder, tickMs=43_200_000)
    half = import_outcomes(folder, folder.parent / "half", assert_head=clone.head)
    with pytest.raises(FluxError):
        replay(recorded, half.path, clone.head)
    reseal(folder, tickMs=86_400_001)
    near = import_outcomes(folder, folder.parent / "near", assert_head=clone.head)
    assert replay(recorded, near.path, clone.head) == clone.head


def test_a_run_id_no_leaf_binds_is_taken_and_the_replay_refuses_it(
    clone: Any, recorded: Recorded, folder: Path
) -> None:
    for wrong in (recorded.run_id + "\n", recorded.run_id.upper() + "x", ""):
        reseal(folder, runId=wrong)
        _refused(folder, clone.head, "runId")
    reseal(folder, runId="0" * 16)
    moved = import_outcomes(folder, folder.parent / "moved", assert_head=clone.head)
    with pytest.raises(FluxError):
        replay(recorded, moved.path, clone.head)


def test_bytes_after_the_last_line_are_refused(clone: Any, folder: Path) -> None:
    """The index's own reader drops a part of a line a crash left; a folder has no such part."""
    for name in LINE_FILES:
        whole = (folder / name).read_bytes()
        for tail in (b"SECRET", whole[: whole.index(b"\n")], b"\n"):
            (folder / name).write_bytes(whole + tail)
            reseal(folder)
            _refused(folder, clone.head, name.partition(".")[0])
        (folder / name).write_bytes(whole)


@pytest.mark.parametrize("name", LINE_FILES)
def test_a_file_of_very_short_lines_is_refused_before_it_is_split(
    clone: Any, folder: Path, name: str
) -> None:
    (folder / name).write_bytes(b"\n" * 1_000_000)
    reseal(folder)
    _refused(folder, clone.head, name, "too short")


# -- changed leaves and entries, and a folder rewritten to agree ---------------------------------------------


def _change_entry(lines: List[bytes]) -> List[bytes]:
    place = next(i for i, line in enumerate(lines) if json.loads(line)["author"] == "person")
    return [*lines[:place], lines[place].replace(b"1200", b"1201"), *lines[place + 1 :]]


@pytest.mark.parametrize(
    ("change", "words"),
    [
        (_change_entry, ("tick 6", "not the ones the leaf binds")),
        (lambda lines: lines[:-1], ("tick 7", "not the ones the leaf binds")),
        (lambda lines: lines[1:], ("tick 1", "not the ones the leaf binds")),
        (lambda lines: [lines[1], lines[0], *lines[2:]], ("tick 1", "not the ones the leaf binds")),
        (lambda lines: [*lines[1:], lines[0]], ("before the line above",)),
        (
            lambda lines: [*lines, lines[-1].replace(b'"from":7', b'"from":8')],
            ("tick 8", "after the last leaf"),
        ),
        (lambda lines: [*lines, b"{}"], ("an entry holds exactly",)),
    ],
)
def test_a_changed_entry_is_refused_by_tick(
    clone: Any, folder: Path, change: Callable[[List[bytes]], List[bytes]], words: Any
) -> None:
    edit_lines(folder, "entries.ndjson", change)
    _refused(folder, clone.head, *words)


def _another_verdict(lines: List[bytes]) -> List[bytes]:
    assert b'"verdict":"accepted"' in lines[1]
    changed = lines[1].replace(b'"verdict":"accepted"', b'"verdict":"pulledBack"', 1)
    return [lines[0], changed, *lines[2:]]


def _no_calls(lines: List[bytes]) -> List[bytes]:
    document = json.loads(lines[2])
    del document["calls"], document["decisions"]
    return [*lines[:2], canonical_bytes(document), *lines[3:]]


@pytest.mark.parametrize(
    ("change", "words"),
    [
        (_another_verdict, ()),
        (lambda lines: lines[:-1], ()),
        (lambda lines: [lines[0], *lines[2:]], ("line 2", "not the leaf of tick 1")),
        (lambda lines: lines[:1], ("one leaf or more after it",)),
        (_no_calls, ("tick 2 binds no calls",)),
        (lambda lines: [*lines, b"[" * 100_000], ("line 9", "cannot be read")),
        (lambda lines: [*lines, b" " * (1024 * 1024 + 1)], ("line 9", "above 1048576 bytes")),
    ],
)
def test_changed_leaves_are_refused(
    clone: Any, folder: Path, change: Callable[[List[bytes]], List[bytes]], words: Any
) -> None:
    edit_lines(folder, "leaves.ndjson", change)
    held = (folder / "leaves.ndjson").read_bytes().split(b"\n")[:-1]
    if max(map(len, held)) <= outcomes_folder.MAX_LEAF_BYTES:
        _refused(folder, clone.head, "hash to the head")
    if words:
        # Under a head of their own, so that what refuses them is the leaves' own form.
        reseal(folder, head=leaf_mod.head(held))
        _refused(folder, leaf_mod.head(held), *words)


@pytest.mark.parametrize(
    ("members", "word"),
    [
        ({"through": 6}, "through"),
        ({"runDigest": "sha256:" + "0" * 64}, "runDigest"),
        ({"simulationId": "t"}, "simulationId"),
        ({"head": "sha256:" + "0" * 64}, "is of the head"),
    ],
)
def test_a_manifest_that_does_not_fit_the_leaves_is_refused(
    clone: Any, folder: Path, members: Dict[str, Any], word: str
) -> None:
    reseal(folder, **members)
    _refused(folder, clone.head, word)


def test_leaves_that_agree_with_nothing_but_the_folders_own_head_are_refused(
    clone: Any, folder: Path
) -> None:
    edit_lines(folder, "leaves.ndjson", _another_verdict)
    lines = (folder / "leaves.ndjson").read_bytes().split(b"\n")[:-1]
    reseal(folder, head=leaf_mod.head(lines))
    _refused(folder, clone.head, "is of the head")
    reseal(folder, head=clone.head)
    _refused(folder, clone.head, "hash to the head")


def test_a_folder_rewritten_to_agree_is_told_only_by_a_head_from_elsewhere(
    clone: Any, recorded: Recorded, tmp_path: Path
) -> None:
    """What an import cannot prove: another clone's folder is whole under its own head."""
    forged = record(recorded, tmp_path / "forged", Scripted(gentle))
    folder = export_outcomes(tmp_path / "forged", tmp_path / "folder").path
    _refused(folder, clone.head, forged, clone.head)
    assert import_outcomes(folder, tmp_path / "taken", assert_head=forged).head == forged


def test_a_head_is_asked_for_and_never_taken_from_the_folder(clone: Any, folder: Path) -> None:
    asked = inspect.signature(import_outcomes).parameters["assert_head"]
    assert asked.kind is asked.KEYWORD_ONLY and asked.default is asked.empty
    for head in (None, "", clone.head[7:], clone.head.upper(), clone.head + "\n"):
        _refused(folder, head, "assert_head")  # type: ignore[arg-type]


def test_two_leaves_that_bind_one_call_are_refused(clone: Any, folder: Path) -> None:
    lines = (folder / "leaves.ndjson").read_bytes().split(b"\n")[:-1]
    first = json.loads(lines[1])["calls"][0]
    binding = CallBinding(first["key"], first["outcome"], first["verdict"], first["produced"])
    lines.append(leaf_mod.tick_leaf(8, {}, None, TickCalls((binding,), "sha256:" + "0" * 64)))
    (folder / "leaves.ndjson").write_bytes(b"".join(line + b"\n" for line in lines))
    head = leaf_mod.head(lines)
    reseal(folder, head=head, through=8)
    _refused(folder, head, "tick 8", "no line for the call")
    leaves = outcomes_folder._read_leaves(lines)
    store = OutcomeStore.open(folder, writer=False)
    held = [*store.outcomes(), store.outcomes()[0]]
    with pytest.raises(FluxError, match="two leaves bind the same call"):
        outcomes_folder._check(leaves, [], held, store.root, whole=True)


# -- sizes before reads ------------------------------------------------------------------------------------


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> List[str]:
    """The names of the files an import opens, in order."""
    opened_files: List[str] = []
    read_bytes, read_blob = safeio.read_bytes_nofollow, outcomes_folder.read_blob

    def spy_bytes(path: Any, limit: Any = None) -> bytes:
        opened_files.append(Path(path).name)
        assert limit is not None, f"{path} is read with no cap"
        return read_bytes(path, limit)

    def spy_blob(root: Any, descriptor: Any) -> bytes:
        opened_files.append(descriptor.hex)
        return read_blob(root, descriptor)

    monkeypatch.setattr(safeio, "read_bytes_nofollow", spy_bytes)
    monkeypatch.setattr(outcomes_folder, "read_blob", spy_blob)
    return opened_files


@pytest.mark.parametrize("name", LINE_FILES)
def test_a_line_file_stated_above_its_cap_is_refused_before_it_is_opened(
    clone: Any, folder: Path, reads: List[str], name: str
) -> None:
    document = read_manifest(folder)
    document["files"][name]["size"] = outcomes_folder._CAPS[name] + 1
    write_manifest(folder, document)
    _refused(folder, clone.head, MANIFEST)
    assert reads == [MANIFEST]


def test_no_read_goes_past_the_size_the_manifest_states(clone: Any, folder: Path) -> None:
    with (folder / "entries.ndjson").open("r+b") as stream:
        stream.truncate(1 << 40)  # sparse: a terabyte that takes no room, and is not read
    _refused(folder, clone.head, "entries.ndjson does not have the")


def test_outcomes_above_their_cap_together_are_refused_before_one_is_opened(
    clone: Any, folder: Path, reads: List[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    total = sum(path.stat().st_size for path in (folder / "outcomes/blobs/sha256").iterdir())
    monkeypatch.setattr(outcomes_folder, "MAX_STORE_BYTES", total - 1)
    _refused(folder, clone.head, f"{total} bytes together")
    assert not [name for name in reads if len(name) == 64]
    monkeypatch.setattr(outcomes_folder, "MAX_STORE_BYTES", total)
    import_outcomes(folder, folder.parent / "fits", assert_head=clone.head)


def test_an_export_never_writes_what_an_import_would_not_take(
    clone: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in LINE_FILES:
        with monkeypatch.context() as patch:
            patch.setitem(outcomes_folder._CAPS, name, 100)
            with pytest.raises(FluxError, match=name):
                export_outcomes(clone.path, tmp_path / "folder")
    assert list(tmp_path.iterdir()) == []


# -- a replay's copy and nothing more ------------------------------------------------------------------------


def test_nothing_is_written_over_or_into_what_exists(
    clone: Any, folder: Path, tmp_path: Path
) -> None:
    held = tmp_path / "held"
    held.mkdir()
    (tmp_path / "file").write_bytes(b"kept")
    targets = [held, tmp_path / "file", folder, clone.path]
    if os.name == "posix":
        (tmp_path / "dangling").symlink_to(tmp_path / "nowhere")
        targets.append(tmp_path / "dangling")
    for target in targets:
        for write in (
            lambda: export_outcomes(clone.path, target),  # noqa: B023 - called in this turn
            lambda: import_outcomes(folder, target, assert_head=clone.head),  # noqa: B023
        ):
            with pytest.raises(FluxError, match="exists") as caught:
                write()
            assert caught.value.code.code == "FLX-4124"
    assert list(held.iterdir()) == [] and (tmp_path / "file").read_bytes() == b"kept"
    assert not os.path.lexists(tmp_path / "nowhere")


def test_a_folder_is_not_written_into_what_it_is_read_from_or_where_no_folder_is(
    clone: Any, folder: Path, tmp_path: Path
) -> None:
    for write in (
        lambda: export_outcomes(clone.path, clone.path / "inside"),
        lambda: import_outcomes(folder, folder / "outcomes" / "in", assert_head=clone.head),
        lambda: export_outcomes(clone.path, tmp_path / "none" / "folder"),
    ):
        with pytest.raises(FluxError) as caught:
            write()
        assert caught.value.code.code == "FLX-4124"
    assert not (clone.path / "inside").exists() and not (tmp_path / "none").exists()


def test_an_import_is_not_a_clone_and_nothing_resumes_it(
    clone: Any, recorded: Recorded, folder: Path, tmp_path: Path
) -> None:
    moved = import_outcomes(folder, tmp_path / "moved", assert_head=clone.head).path
    before = files_of(moved)
    with pytest.raises(FluxError):
        resume_clone(moved, ticks=1, agentic=skills_driver(Scripted(drift)))
    with pytest.raises(FluxError):
        start_clone(
            recorded.bundle,
            run_id=recorded.run_id,
            state_dir=recorded.state,
            clone_dir=moved,
            ticks=1,
            agentic=skills_driver(Scripted(drift)),
        )
    assert files_of(moved) == before


def test_a_clone_with_nothing_to_move_is_refused(recorded: Recorded, tmp_path: Path) -> None:
    for name, ticks, driver, word in (
        ("plain", 2, None, "asks no model"),
        ("new", 0, skills_driver(Scripted(drift)), "no tick"),
    ):
        start_clone(
            recorded.bundle,
            run_id=recorded.run_id,
            state_dir=recorded.state,
            clone_dir=tmp_path / name,
            ticks=ticks,
            agentic=driver,
        )
        with pytest.raises(FluxError, match=word) as caught:
            export_outcomes(tmp_path / name, tmp_path / "folder")
        assert caught.value.code.code == "FLX-4124"


@pytest.mark.parametrize("damage", ["entries.ndjson", "outcomes.ndjson", "blob"])
def test_a_clone_that_does_not_hold_is_not_exported(
    recorded: Recorded, tmp_path: Path, damage: str
) -> None:
    where = tmp_path / "c"
    record(recorded, where)
    if damage == "blob":
        first = OutcomeStore.open(where, writer=False).outcomes()[0]
        (where / "outcomes/blobs/sha256" / first.descriptor.hex).write_bytes(b"{}")
    else:
        lines = (where / damage).read_bytes().splitlines(keepends=True)
        (where / damage).write_bytes(b"".join(lines[1:]))
    with pytest.raises(FluxError, match="tick 1") as caught:
        export_outcomes(where, tmp_path / "folder")
    assert caught.value.code.code == "FLX-4124" and not (tmp_path / "folder").exists()


def test_a_damaged_index_of_the_clone_is_refused_with_the_folders_code(
    recorded: Recorded, tmp_path: Path
) -> None:
    where = tmp_path / "c"
    record(recorded, where)
    with (where / "outcomes.ndjson").open("ab") as stream:
        stream.write(b"{}\n")
    with pytest.raises(FluxError, match="outcomes.ndjson") as caught:
        export_outcomes(where, tmp_path / "folder")
    assert caught.value.code.code == "FLX-4124"


def test_a_target_that_is_no_path_or_cannot_be_looked_at_is_refused(
    clone: Any, folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def denied(self: Path, **options: Any) -> bool:
        raise PermissionError(13, "Permission denied")

    for prepare, target in (
        (lambda: None, str(tmp_path / "a\x00b")),
        # What Path.is_dir does below a folder with no search permission, before Python 3.14.
        (lambda: monkeypatch.setattr(Path, "is_dir", denied), str(tmp_path / "out")),
    ):
        prepare()
        with pytest.raises(FluxError, match="cannot be written") as caught:
            import_outcomes(folder, target, assert_head=clone.head)
        assert caught.value.code.code == "FLX-4124"


def test_an_outcome_that_changes_while_it_is_copied_is_refused(
    clone: Any, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fill = outcomes_folder._fill

    def swap(*arguments: Any) -> None:
        blob = next((folder / "outcomes/blobs/sha256").iterdir())
        blob.write_bytes(blob.read_bytes().replace(b"stop", b"plop"))
        fill(*arguments)

    monkeypatch.setattr(outcomes_folder, "_fill", swap)
    _refused(folder, clone.head, "changed while it was copied")


# -- a failed or killed write ----------------------------------------------------------------------------------


def test_a_write_that_fails_leaves_nothing(
    clone: Any, folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    put, seen = outcomes_folder._put, [0]
    files = len(files_of(folder))
    names = sorted(path.name for path in tmp_path.iterdir())
    for nth in range(1, files + 1):
        seen[0] = 0

        def full(path: Path, data: bytes, nth: int = nth) -> None:
            seen[0] += 1
            if seen[0] == nth:
                raise OSError(28, "No space left on device")
            put(path, data)

        monkeypatch.setattr(outcomes_folder, "_put", full)
        for write in (
            lambda: export_outcomes(clone.path, tmp_path / "out"),
            lambda: import_outcomes(folder, tmp_path / "out", assert_head=clone.head),
        ):
            seen[0] = 0
            with pytest.raises(FluxError, match="No space left") as caught:
                write()
            assert caught.value.code.code == "FLX-4124"
            assert sorted(path.name for path in tmp_path.iterdir()) == names


def test_the_manifest_is_written_last(
    clone: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    put, written = outcomes_folder._put, []

    def spy(path: Path, data: bytes) -> None:
        written.append(path.name)
        put(path, data)

    monkeypatch.setattr(outcomes_folder, "_put", spy)
    export_outcomes(clone.path, tmp_path / "folder")
    assert written.index(MANIFEST) == len(written) - 1 == 11


def test_the_layout_files_are_the_ones_the_store_writes(clone: Any, exported: Path) -> None:
    for name in ("index.json", "oci-layout"):
        assert (exported / "outcomes" / name).read_bytes() == (
            clone.path / "outcomes" / name
        ).read_bytes()
    before = files_of(exported)
    reindex(exported)
    assert files_of(exported) == before
