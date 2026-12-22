# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``verify_clone(from_checkpoint=True)``: the record of the ticks after a checkpoint, not of the whole clone (ADR 0043).

A clone of nine one-day ticks that stopped at tick 5 and went on, so it keeps checkpoints at ticks
0, 5 and 9. A check through tick 8 then restores the one at 5 and regenerates only ticks 6 to 8.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from flux_engine.clone import verify_clone
from flux_engine.clone.checkpoint import CheckpointError
from flux_engine.clone.directory import CloneDirectory, CloneDirectoryError
from flux_engine.clone.run import add_entry, resume_clone, start_clone
from flux_engine.core.errors import FluxError
from tests.clone._recorded import EVENTS, HISTORY, Recorded, build, tracked_model
from tests.clone._stamp import restamp, stream_file

pytestmark = pytest.mark.integration

DWELL = f"{HISTORY}.dwell.rate"
OPEN: Dict[str, Dict[str, Any]] = {
    DWELL: {"times": ["0.5", "3"], "klPerWindow": "2", "by": ["model"]},
}
FIRST_LEG, TICKS = 5, 9


def _open(document: Dict[str, Any]) -> None:
    document["fluxVersion"] = "0.6.1"
    document["spec"]["clone"] = {"streams": [EVENTS], "open": OPEN}


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Recorded:
    return build(tmp_path_factory.mktemp("recorded"), simulation=_open, **tracked_model())


def _clone(recorded: Recorded, where: Path, *, entry: bool = False) -> Path:
    start_clone(
        recorded.bundle,
        run_id=recorded.run_id,
        state_dir=recorded.state,
        clone_dir=where,
        ticks=FIRST_LEG,
    )
    if entry:
        assert add_entry(where, DWELL, {"model": "van"}, 2500).verdict.status == "accepted"
    resume_clone(where, ticks=TICKS - FIRST_LEG)
    return where


@pytest.fixture(scope="module")
def clone(recorded: Recorded, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _clone(recorded, tmp_path_factory.mktemp("clones") / "clone")


@pytest.fixture(scope="module")
def steered(recorded: Recorded, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _clone(recorded, tmp_path_factory.mktemp("steered") / "clone", entry=True)


def _copy(source: Path, target: Path) -> Path:
    shutil.copytree(source, target)
    return target


def test_a_check_from_a_checkpoint_gives_the_head_and_says_where_it_started(
    recorded: Recorded, clone: Path
) -> None:
    full = verify_clone(clone, through=8, state_dir=recorded.state)
    tail = verify_clone(clone, through=8, state_dir=recorded.state, from_checkpoint=True)
    assert full.ok and tail.ok
    assert tail.head == full.head and tail.bundle_head == full.bundle_head
    document = tail.as_document()
    assert document["fromCheckpoint"] == {"tick": 5, "head": document["fromCheckpoint"]["head"]}
    assert document["fromCheckpoint"]["head"].startswith("sha256:")
    assert document["record"] == {
        "status": "pass",
        "verifiedFrom": 6,
        "verifiedThrough": 8,
        "failing": None,
    }
    assert document["order"]["status"] == "pass"
    assert full.as_document()["fromCheckpoint"] is None


def test_a_check_from_a_checkpoint_reads_and_digests_only_the_ticks_after_it(
    recorded: Recorded, clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.clone import directory as directory_module

    read: List[int] = []
    digested: List[str] = []
    real_read = CloneDirectory.read_stream_tick
    real_digest = directory_module._stream_tick_of_file

    def reading(self: CloneDirectory, expose_id: str, tick: int, *, limit: int) -> Any:
        read.append(tick)
        return real_read(self, expose_id, tick, limit=limit)

    def digesting(path: Path, what: str) -> Any:
        digested.append(path.name)
        return real_digest(path, what)

    monkeypatch.setattr(CloneDirectory, "read_stream_tick", reading)
    monkeypatch.setattr(directory_module, "_stream_tick_of_file", digesting)
    assert verify_clone(clone, through=8, state_dir=recorded.state, from_checkpoint=True).ok
    assert read and set(read) <= {6, 7, 8}, read
    with CloneDirectory.open(clone) as directory:
        streams = len(directory.manifest["streams"])
    # The committed ticks after the checkpoint at 5, and none before it.
    assert sorted(set(digested)) == [f"{tick:012d}.ndjson" for tick in (6, 7, 8, 9)]
    assert len(digested) == 4 * streams


def test_a_changed_tick_after_the_checkpoint_fails_the_record_at_that_tick(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    where = _copy(clone, tmp_path / "tail")
    original = stream_file(where, 7).read_bytes()
    restamp(where, 7, original + original.splitlines()[0] + b"\n")
    report = verify_clone(where, through=8, state_dir=recorded.state, from_checkpoint=True)
    assert not report.ok
    assert report.as_document()["record"]["failing"] == {"tick": 7, "stream": EVENTS}
    assert report.as_document()["record"]["verifiedThrough"] == 6
    assert report.as_document()["notChecked"]["ticks"] == [7, 8]


def test_a_tick_before_the_checkpoint_changed_with_its_manifest_and_leaf_is_refused_against_the_edge(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    """The leaf the restamp moved no longer gives the head the checkpoint's edge and receipt hold; the files are not read."""
    where = _copy(clone, tmp_path / "prefix")
    original = stream_file(where, 2).read_bytes()
    restamp(where, 2, original + original.splitlines()[0] + b"\n")
    assert not verify_clone(where, through=8, state_dir=recorded.state).ok
    # The leaf of tick 2 moved with the restamp, so the checkpoint's edge no longer gives the head.
    with pytest.raises(CheckpointError, match="recorded"):
        verify_clone(where, through=8, state_dir=recorded.state, from_checkpoint=True)


def test_a_receipt_that_is_not_the_recorded_head_is_refused(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    where = _copy(clone, tmp_path / "receipt")
    receipt = where / "checkpoints.json"
    document = json.loads(receipt.read_bytes())
    document["checkpoints"][1]["head"] = "sha256:" + "0" * 64
    receipt.write_bytes(
        json.dumps(document, sort_keys=True, separators=(",", ":")).encode() + b"\n"
    )
    with pytest.raises(CheckpointError):
        verify_clone(where, through=8, state_dir=recorded.state, from_checkpoint=True)


def test_the_window_lines_are_not_checked_from_a_checkpoint_and_the_report_says_so(
    recorded: Recorded, clone: Path
) -> None:
    full = verify_clone(clone, through=8, state_dir=recorded.state).as_document()
    tail = verify_clone(
        clone, through=8, state_dir=recorded.state, from_checkpoint=True
    ).as_document()
    assert full["windowLines"] == "checked" and full["windows"][0]["lines"]
    assert tail["windowLines"] == "not-checked"
    assert all(window["lines"] == {} for window in tail["windows"])


def test_a_clone_with_no_checkpoint_after_genesis_is_checked_in_full(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    where = _copy(clone, tmp_path / "bare")
    (where / "checkpoints.json").unlink()
    report = verify_clone(where, through=8, state_dir=recorded.state, from_checkpoint=True)
    document = report.as_document()
    assert report.ok
    assert document["fromCheckpoint"] is None and document["windowLines"] == "checked"
    assert document["windows"][0]["lines"]


def test_through_a_tick_before_the_first_checkpoint_after_genesis_is_checked_in_full(
    recorded: Recorded, clone: Path
) -> None:
    report = verify_clone(clone, through=4, state_dir=recorded.state, from_checkpoint=True)
    assert report.ok and report.as_document()["fromCheckpoint"] is None


def test_an_entry_in_the_tail_is_regenerated_and_the_entries_line_holds(
    recorded: Recorded, steered: Path
) -> None:
    full = verify_clone(steered, through=8, state_dir=recorded.state)
    tail = verify_clone(steered, through=8, state_dir=recorded.state, from_checkpoint=True)
    assert full.ok and tail.ok
    assert tail.head == full.head
    assert tail.entries["status"] == "pass" and tail.entries["inForce"] == full.entries["inForce"]
    assert tail.as_document()["fromCheckpoint"]["tick"] == 5


def test_a_log_that_lost_an_entry_of_the_tail_fails_the_record_at_its_tick(
    recorded: Recorded, steered: Path, tmp_path: Path
) -> None:
    """The entry takes effect at tick 6, after the checkpoint at 5, so the tail regenerates without it."""
    where = _copy(steered, tmp_path / "lost")
    (where / "entries.ndjson").write_bytes(b"")
    report = verify_clone(where, through=8, state_dir=recorded.state, from_checkpoint=True)
    assert not report.ok
    assert report.as_document()["record"]["failing"]["tick"] == 6


def test_a_log_that_lost_an_entry_before_the_checkpoint_is_refused_from_it(
    recorded: Recorded, tmp_path: Path
) -> None:
    where = tmp_path / "early"
    start_clone(
        recorded.bundle,
        run_id=recorded.run_id,
        state_dir=recorded.state,
        clone_dir=where,
        ticks=2,
    )
    assert add_entry(where, DWELL, {"model": "van"}, 2500).verdict.status == "accepted"
    resume_clone(where, ticks=FIRST_LEG - 2)
    resume_clone(where, ticks=TICKS - FIRST_LEG)
    assert verify_clone(where, through=8, state_dir=recorded.state, from_checkpoint=True).ok
    (where / "entries.ndjson").write_bytes(b"")
    with pytest.raises(CheckpointError, match="entries"):
        verify_clone(where, through=8, state_dir=recorded.state, from_checkpoint=True)


def _blobs_of_the_checkpoint_at(where: Path, tick: int) -> List[Path]:
    """The header and the body blob of the kept checkpoint at *tick*, read from the receipt and the store."""
    receipt = json.loads((where / "checkpoints.json").read_bytes())
    held = next(item for item in receipt["checkpoints"] if item["tick"] == str(tick))
    header = where / "checkpoints" / "blobs" / "sha256" / held["header"]["digest"].split(":")[1]
    document = json.loads(header.read_bytes())
    body = where / "checkpoints" / "blobs" / "sha256" / document["body"]["digest"].split(":")[1]
    return [header, body]


@pytest.mark.parametrize("which", [0, 1], ids=["header", "body"])
def test_one_flipped_byte_in_a_kept_checkpoint_is_refused_not_trusted(
    recorded: Recorded, clone: Path, tmp_path: Path, which: int
) -> None:
    where = _copy(clone, tmp_path / "flipped")
    blob = _blobs_of_the_checkpoint_at(where, 5)[which]
    data = bytearray(blob.read_bytes())
    data[len(data) // 2] ^= 1
    blob.write_bytes(bytes(data))
    with pytest.raises((CheckpointError, FluxError)):
        verify_clone(where, through=8, state_dir=recorded.state, from_checkpoint=True)
    assert verify_clone(clone, through=8, state_dir=recorded.state, from_checkpoint=True).ok


def test_a_check_from_a_checkpoint_never_reads_as_a_full_verify(
    recorded: Recorded, clone: Path
) -> None:
    full = verify_clone(clone, through=8, state_dir=recorded.state)
    tail = verify_clone(clone, through=8, state_dir=recorded.state, from_checkpoint=True)
    assert full.full and full.as_document()["scope"] == "full" and full.skipped == ()
    document = tail.as_document()
    assert not tail.full and document["scope"] == "from-checkpoint"
    assert [item.split(" ")[0] for item in document["skipped"]] == ["ticks", "the", "ticks", "the"]
    assert "window lines" in document["skipped"][1]
    assert document["skipped"][2].startswith("ticks 6-8 were regenerated")
    assert document["head"] is None and document["storedHead"] == full.head
    assert (
        full.as_document()["head"] == full.head and full.as_document()["order"]["checkedAfter"] == 0
    )
    assert document["order"]["checkedAfter"] == 5


def test_a_window_whose_divergence_fails_in_a_tail_says_fail_not_that_its_lines_did_not_run() -> (
    None
):
    from types import SimpleNamespace

    from flux_engine.cli.commands.clone import _window_lines

    window = SimpleNamespace(
        window=2, first=6, last=8, partial=True, lines={}, divergence=[], statistics=(), ok=False
    )
    assert _window_lines(window, lines_run=False)[0].endswith("partial): FAIL")
    held = SimpleNamespace(
        window=2, first=6, last=8, partial=True, lines={}, divergence=[], statistics=(), ok=True
    )
    assert _window_lines(held, lines_run=False)[0].endswith("partial): window lines not run")


def test_a_changed_entry_in_force_by_the_checkpoint_is_refused_not_passed(
    recorded: Recorded, tmp_path: Path
) -> None:
    """Its leaf is not regenerated from a checkpoint, so the log's entry is held to the digest the leaf binds."""
    where = tmp_path / "forged"
    start_clone(
        recorded.bundle,
        run_id=recorded.run_id,
        state_dir=recorded.state,
        clone_dir=where,
        ticks=FIRST_LEG,
    )
    assert add_entry(where, DWELL, {"model": "van"}, 2500).verdict.status == "accepted"
    resume_clone(where, ticks=3)
    resume_clone(where, ticks=1)
    assert verify_clone(where, state_dir=recorded.state, from_checkpoint=True).ok
    log = where / "entries.ndjson"
    log.write_bytes(log.read_bytes().replace(b'"person"', b'"scenario"'))
    assert not verify_clone(where, state_dir=recorded.state).ok
    with pytest.raises(CheckpointError, match="binds other entries"):
        verify_clone(where, state_dir=recorded.state, from_checkpoint=True)


def test_a_tail_that_fails_at_its_first_tick_has_checked_no_order_and_says_the_checkpoint_may_not_hold(
    recorded: Recorded, clone: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from flux_engine.cli import main

    where = _copy(clone, tmp_path / "first")
    original = stream_file(where, 6).read_bytes()
    restamp(where, 6, original + original.splitlines()[0] + b"\n")
    report = verify_clone(where, through=8, state_dir=recorded.state, from_checkpoint=True)
    assert report.as_document()["record"]["failing"] == {"tick": 6, "stream": EVENTS}
    assert report.order.status == "not-checked"
    assert report.as_document()["order"]["checkedAfter"] == 5
    assert report.skipped[2].startswith("ticks after 5 (none held) were regenerated")
    args = ["clone", "verify", str(where), "--through", "8", "--state-dir", str(recorded.state)]
    assert main([*args, "--from-checkpoint"]) == 1
    text = capsys.readouterr().out
    assert "or the checkpoint does not hold: run the full check" in text
    assert "order: no tick checked" in text


def test_the_divergence_line_still_runs_in_the_windows_of_a_tail(
    recorded: Recorded, steered: Path
) -> None:
    full = verify_clone(steered, through=8, state_dir=recorded.state).as_document()["windows"]
    tail = verify_clone(
        steered, through=8, state_dir=recorded.state, from_checkpoint=True
    ).as_document()["windows"]
    assert all("divergence:klPerWindow" in window["lines"] for window in tail)
    assert [window["divergence"] for window in tail] == [window["divergence"] for window in full]
    assert set(tail[0]["lines"]) == {"divergence:klPerWindow"}


def test_a_wrong_row_count_in_a_checkpoint_shows_as_a_tail_that_does_not_hold(
    recorded: Recorded, clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A count the receipt's header states and nothing binds moves the keys of the rows after the checkpoint."""
    import dataclasses

    from flux_engine.clone import run as run_module

    real = run_module.checkpoint_mod.read_header

    def moved(*args: Any, **kwargs: Any) -> Any:
        header = real(*args, **kwargs)
        return dataclasses.replace(
            header, rows={name: held + 3 for name, held in header.rows.items()}
        )

    monkeypatch.setattr(run_module.checkpoint_mod, "read_header", moved)
    try:
        report = verify_clone(clone, through=8, state_dir=recorded.state, from_checkpoint=True)
    except FluxError:
        return
    assert not report.ok, "a stream that keys by its row number reads the count"
    assert report.as_document()["record"]["failing"]["tick"] == 6


def test_the_first_window_of_a_tail_that_starts_inside_it_is_partial(
    recorded: Recorded, clone: Path
) -> None:
    windows = verify_clone(
        clone, through=8, state_dir=recorded.state, from_checkpoint=True
    ).as_document()["windows"]
    assert (windows[0]["ticks"], windows[0]["partial"]) == ([6, 7], True)


def test_a_receipt_entry_past_the_ticks_the_reader_loaded_is_passed_over(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    """A live writer commits a tick and a checkpoint after the reader opened the directory."""
    where = _copy(clone, tmp_path / "live")
    (where / "segments" / f"{TICKS:012d}.manifest.json").unlink()
    report = verify_clone(where, state_dir=recorded.state, from_checkpoint=True)
    assert report.ok and report.through == TICKS - 1
    assert report.as_document()["fromCheckpoint"]["tick"] == FIRST_LEG


def test_the_command_reads_from_a_checkpoint(
    recorded: Recorded, clone: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from flux_engine.cli import main

    args: Tuple[str, ...] = ("--through", "8", "--state-dir", str(recorded.state))
    assert main(["clone", "verify", str(clone), *args, "--from-checkpoint"]) == 0
    text = capsys.readouterr().out
    assert "from the checkpoint at tick 5" in text
    assert "window lines: not checked" in text
    assert "not checked: the window lines were not run" in text
    assert text.rstrip().endswith("this is not a full verify")
    assert "window 1 (ticks 6-7, partial): window lines not run" in text
    assert "window 1 (ticks 6-7, partial): pass" not in text
    assert main(["clone", "verify", str(clone), *args, "--from-checkpoint", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["artifacts"]["fromCheckpoint"]["tick"] == 5
    assert main(["clone", "verify", str(clone), *args]) == 0
    plain = capsys.readouterr().out
    assert "from the checkpoint" not in plain and plain.rstrip().endswith("the clone holds")


def test_a_clone_directory_that_does_not_hold_in_the_tail_is_refused(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    where = _copy(clone, tmp_path / "torn")
    stream_file(where, 7).write_bytes(b"not the stored bytes\n")
    with pytest.raises(CloneDirectoryError, match="does not hold"):
        verify_clone(where, through=8, state_dir=recorded.state, from_checkpoint=True)


@pytest.mark.parametrize(
    "stored", [b"", b"{", b"not json", b'{"leaf": "other"}', b"\xff\xfe", b"[]"]
)
def test_a_stored_leaf_that_is_not_a_leaf_is_refused_with_the_usual_error_not_a_traceback(
    stored: bytes,
) -> None:
    """An entry's own leaf is read to hold the log to it, and a directory under check may hold any bytes there."""
    from types import SimpleNamespace

    from flux_engine.clone.run import _require_entry_leaves

    entry = SimpleNamespace(from_tick=1)
    book = SimpleNamespace(
        through=lambda tick: [entry], digest_at=lambda tick: "sha256:" + "0" * 64
    )
    with pytest.raises(CheckpointError, match="the leaf of tick 1"):
        _require_entry_leaves(SimpleNamespace(book=book), [b"", stored], 1)
