# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The entries log on a clone: ``add_entry``, the leaf that binds it, replay, resume, verify and fork.

The small continuable fleet (``tests/clone/_recorded.py``) with ``model`` tracked, planned and applied
once for the module, and a Simulation that opens two parameters: the rate of the exponential dwell by
model and the model's transitions. A clone takes five one-day ticks, then an entry, then five more.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Dict, List

import pytest

from flux_engine.clone import leaf as leaf_mod
from flux_engine.clone import verify_clone
from flux_engine.clone.directory import CloneDirectory, CloneDirectoryError
from flux_engine.clone.entries import ENTRIES_FILE
from flux_engine.clone.fork import fork_clone
from flux_engine.clone.gc import collect
from flux_engine.clone.run import (
    WallClock,
    add_entry,
    replay_clone,
    resume_clone,
    start_clone,
)
from flux_engine.core.canonical import sha256_hex
from flux_engine.core.errors import FluxError
from tests.clone._recorded import EVENTS, HISTORY, Recorded, build, tracked_model

pytestmark = pytest.mark.integration

DWELL = f"{HISTORY}.dwell.rate"
ROW = f"{HISTORY}.transitions.model"
OPEN: Dict[str, Dict[str, Any]] = {
    DWELL: {"times": ["0.5", "3"], "klPerWindow": "2", "by": ["model"]},
    ROW: {"klPerDecision": "0.2", "klPerWindow": "1", "by": ["model"]},
}
FAST = (DWELL, {"model": "van"}, 2500)
NOW_MS = 1_800_000_000_000


def _open(document: Dict[str, Any]) -> None:
    document["fluxVersion"] = "0.6.1"
    document["spec"]["clone"] = {"streams": [EVENTS], "open": OPEN}


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Recorded:
    return build(tmp_path_factory.mktemp("recorded"), simulation=_open, **tracked_model())


def _start(recorded: Recorded, where: Path, ticks: int) -> str:
    return start_clone(
        recorded.bundle,
        run_id=recorded.run_id,
        state_dir=recorded.state,
        clone_dir=where,
        ticks=ticks,
    ).head


def _streams(where: Path, tick: int) -> bytes:
    with CloneDirectory.open(where) as directory:
        return directory.read_stream_tick(EVENTS, tick, limit=1 << 26) or b""


@pytest.fixture(scope="module")
def plain(recorded: Recorded, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A clone of ten ticks with no entry."""
    where = tmp_path_factory.mktemp("plain") / "clone"
    _start(recorded, where, 10)
    return where


@pytest.fixture(scope="module")
def steered(recorded: Recorded, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Five ticks, one entry that speeds up the vans' changes, five more ticks."""
    where = tmp_path_factory.mktemp("steered") / "clone"
    _start(recorded, where, 5)
    report = add_entry(where, *FAST)
    assert report.verdict.status == "accepted", report.verdict.reason
    resume_clone(where, ticks=5)
    return where


def _leaves(where: Path) -> List[Dict[str, Any]]:
    with CloneDirectory.open(where) as directory:
        return [leaf_mod.read_leaf(leaf) for leaf in directory.leaves()]


def test_an_entry_binds_into_the_leaf_of_the_tick_it_takes_effect_from(
    steered: Path, plain: Path
) -> None:
    line = (where := steered / ENTRIES_FILE).read_bytes()
    assert line.endswith(b"\n") and line.count(b"\n") == 1
    entry = json.loads(line)
    assert entry == {
        "author": "person",
        "from": 6,
        "group": {"model": "van"},
        "parameter": DWELL,
        "seq": 1,
        "value": 2500,
    }
    leaves = _leaves(steered)
    assert [leaf.get("entries") for leaf in leaves[1:]] == [None] * 5 + [
        "sha256:" + sha256_hex(line)
    ] + [None] * 4
    # Before the entry the clone is the plain one, byte for byte; from it on the rows move.
    assert _leaves(plain)[:6] == leaves[:6]
    assert all(_streams(plain, k) == _streams(steered, k) for k in range(1, 6))
    assert any(_streams(plain, k) != _streams(steered, k) for k in range(6, 11))
    assert where.exists()


def test_replay_with_the_log_gives_the_head_and_without_it_refuses(
    recorded: Recorded, steered: Path
) -> None:
    with CloneDirectory.open(steered) as directory:
        head = directory.head()
    kwargs: Dict[str, Any] = dict(run_id=recorded.run_id, state_dir=recorded.state, through=10)
    assert (
        replay_clone(recorded.bundle, assert_head=head, entries=steered / ENTRIES_FILE, **kwargs)
        == head
    )
    with pytest.raises(FluxError) as caught:
        replay_clone(recorded.bundle, assert_head=head, **kwargs)
    assert caught.value.code.code == "FLX-3407"


def test_the_head_is_the_same_however_the_ticks_after_an_entry_are_cut(
    recorded: Recorded, steered: Path, tmp_path: Path
) -> None:
    where = tmp_path / "split"
    _start(recorded, where, 5)
    assert add_entry(where, *FAST).verdict.accepted
    for ticks in (1, 3, 1):
        resume_clone(where, ticks=ticks)
    resume_clone(where, from_genesis=True, ticks=0)
    with CloneDirectory.open(where) as one, CloneDirectory.open(steered) as other:
        assert one.leaves() == other.leaves()


def test_verify_holds_and_names_each_entry_in_force(steered: Path, plain: Path) -> None:
    report = verify_clone(steered)
    assert report.ok
    entries = report.as_document()["entries"]
    assert entries["status"] == "pass"
    assert [item["seq"] for item in entries["inForce"]] == [1]
    line = (steered / ENTRIES_FILE).read_bytes().rstrip(b"\n")
    assert entries["inForce"][0]["digest"] == "sha256:" + sha256_hex(line)
    windows = report.as_document()["windows"]
    assert windows[-1]["lines"]["divergence:klPerWindow"]["status"] == "pass"
    assert windows[-1]["divergence"][0]["parameter"] == DWELL
    # A clone with no entry has no divergence line, and its entries line says so.
    bare = verify_clone(plain).as_document()
    assert bare["entries"] == {"status": "none", "detail": "no entries", "count": 0}
    assert all("divergence:klPerWindow" not in window["lines"] for window in bare["windows"])
    assert all("divergence" not in window for window in bare["windows"])


def test_a_removed_entry_fails_the_record_at_its_tick_and_refuses_a_resume(
    steered: Path, tmp_path: Path
) -> None:
    copy = tmp_path / "copy"
    shutil.copytree(steered, copy)
    (copy / ENTRIES_FILE).unlink()
    report = verify_clone(copy)
    assert not report.ok
    assert report.record.failing is not None and report.record.failing[0] == 6
    # The latest checkpoint counts an entry the log no longer holds, and a resume from genesis
    # regenerates tick 6 without it: both refuse.
    with pytest.raises(FluxError) as caught:
        resume_clone(copy, ticks=1)
    assert caught.value.code.code == "FLX-3409"
    with pytest.raises(FluxError) as caught:
        resume_clone(copy, from_genesis=True, ticks=1)
    assert caught.value.code.code == "FLX-3407"


def test_a_damaged_log_fails_the_entries_line_and_refuses_a_resume(
    steered: Path, tmp_path: Path
) -> None:
    copy = tmp_path / "damaged"
    shutil.copytree(steered, copy)
    line = (copy / ENTRIES_FILE).read_bytes()
    (copy / ENTRIES_FILE).write_bytes(line.replace(b'"value":2500', b'"value":9000'))
    report = verify_clone(copy)
    assert not report.ok
    entries = report.as_document()["entries"]
    assert entries["status"] == "fail" and "outside the range" in entries["detail"]
    with pytest.raises(CloneDirectoryError, match="entries log does not hold"):
        resume_clone(copy, ticks=1)


def test_a_part_line_a_crash_left_is_cut_by_the_next_writer(steered: Path, tmp_path: Path) -> None:
    copy = tmp_path / "torn"
    shutil.copytree(steered, copy)
    whole = (copy / ENTRIES_FILE).read_bytes()
    with (copy / ENTRIES_FILE).open("ab") as stream:
        stream.write(b'{"author":"person","fr')
    assert verify_clone(copy).ok
    resume_clone(copy, ticks=1)
    assert (copy / ENTRIES_FILE).read_bytes() == whole


def test_the_kernel_refuses_what_the_open_block_does_not_allow(
    recorded: Recorded, tmp_path: Path
) -> None:
    where = tmp_path / "refusals"
    _start(recorded, where, 2)
    refusals = [
        add_entry(where, DWELL, {"model": "van"}, 4000),
        add_entry(where, DWELL, {"model": "bus"}, 2000),
        add_entry(where, DWELL, {}, 2000),
        add_entry(where, f"{HISTORY}.end.hazardPerYear", {}, 2000),
        add_entry(where, ROW, {"model": "van"}, {"sedan": 600_000, "truck": 300_000}),
        add_entry(where, ROW, {"model": "van"}, {"sedan": 1_000_000}),
    ]
    assert [report.verdict.status for report in refusals] == ["refused"] * len(refusals)
    assert not (where / ENTRIES_FILE).exists()
    pulled = add_entry(where, ROW, {"model": "van"}, {"sedan": 990_000, "truck": 10_000})
    assert pulled.verdict.status == "pulledBack"
    assert pulled.from_tick == 3 and pulled.verdict.entry is not None
    assert pulled.verdict.entry.seq == 1
    assert add_entry(where, DWELL, {"model": "sedan"}, 3000).verdict.accepted
    over = add_entry(where, DWELL, {"model": "truck"}, 3000)
    assert over.verdict.status == "refused" and "klPerWindow" in over.verdict.reason
    assert len((where / ENTRIES_FILE).read_bytes().splitlines()) == 2


def test_an_entry_is_not_added_to_a_clone_a_process_holds(
    recorded: Recorded, tmp_path: Path
) -> None:
    where = tmp_path / "held"
    _start(recorded, where, 1)
    with CloneDirectory.open(where, writer=True):
        with pytest.raises(CloneDirectoryError, match="stop it first"):
            add_entry(where, *FAST)


def test_a_fork_diverges_from_its_parent_by_one_entry_and_replays(
    recorded: Recorded, steered: Path, tmp_path: Path
) -> None:
    wall = WallClock(lambda: 0.0, lambda _: None, lambda: NOW_MS)
    # Forked before the parent's entry took effect: the fork holds none of it.
    early = tmp_path / "early"
    report = fork_clone(steered, clone_dir_new=early, at=5, ttl="P1D", clock=wall)
    assert not (early / ENTRIES_FILE).exists()
    given = add_entry(early, DWELL, {"model": "van"}, 600)
    assert given.verdict.accepted and given.verdict.entry is not None
    assert (given.verdict.entry.seq, given.from_tick) == (1, 6)
    resume_clone(early, ticks=5)
    with CloneDirectory.open(early) as fork, CloneDirectory.open(steered) as parent:
        assert fork.leaves()[:6] == parent.leaves()[:6]
        assert fork.leaves()[6] != parent.leaves()[6]
        head = fork.head()
        assert head != parent.head()
    assert report.head == leaf_mod.head(_raw_leaves(steered)[:6])
    assert (
        replay_clone(
            recorded.bundle,
            run_id=recorded.run_id,
            state_dir=recorded.state,
            through=10,
            assert_head=head,
            entries=early / ENTRIES_FILE,
        )
        == head
    )
    assert verify_clone(early).ok
    # Forked after it: the fork carries the entry, and runs on to the parent's head.
    late = tmp_path / "late"
    fork_clone(steered, clone_dir_new=late, at=8, clock=wall)
    assert (late / ENTRIES_FILE).read_bytes() == (steered / ENTRIES_FILE).read_bytes()
    resume_clone(late, ticks=2)
    with CloneDirectory.open(late) as fork, CloneDirectory.open(steered) as parent:
        assert fork.head() == parent.head()
    # An expired fork that holds a log is collected like any other.
    removed = collect([early], clock=WallClock(lambda: 0.0, lambda _: None, lambda: NOW_MS * 2))
    assert [entry.path for entry in removed.removed] == [str(early)]


def _raw_leaves(where: Path) -> List[bytes]:
    with CloneDirectory.open(where) as directory:
        return directory.leaves()


def test_the_checkpoint_counts_the_entries_in_force(steered: Path) -> None:
    from flux_engine.clone import checkpoint as checkpoint_mod

    with CloneDirectory.open(steered) as directory:
        receipt = checkpoint_mod.decode_receipt(directory.read_receipt() or b"")
        streams = list(directory.manifest["streams"])
        counts = {
            entry.tick: checkpoint_mod.read_header(
                directory.checkpoint_store, entry, streams=streams
            ).entries
            for entry in receipt
        }
    assert counts[0] == 0
    assert counts[max(counts)] == 1
    assert all(count == (1 if tick >= 6 else 0) for tick, count in counts.items())


def test_the_command_line_adds_an_entry_and_says_why_it_refuses_one(
    recorded: Recorded, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from flux_engine.cli import main

    where = tmp_path / "cli"
    _start(recorded, where, 2)
    good = tmp_path / "good.json"
    good.write_text(json.dumps({"parameter": DWELL, "group": {"model": "van"}, "value": 2000}))
    assert main(["clone", "entry", "add", str(where), str(good), "--json"]) == 0
    document = json.loads(capsys.readouterr().out)
    assert document["artifacts"]["status"] == "accepted"
    assert document["artifacts"]["from"] == 3
    assert document["artifacts"]["entry"]["seq"] == 1
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"parameter": DWELL, "group": {"model": "van"}, "value": 9000}))
    assert main(["clone", "entry", "add", str(where), str(bad)]) == 1
    assert "outside the range" in capsys.readouterr().err
    shaped = tmp_path / "shaped.json"
    shaped.write_text(json.dumps({"parameter": DWELL, "value": 2000, "seq": 9}))
    assert main(["clone", "entry", "add", str(where), str(shaped)]) == 2
    assert "kernel sets" in capsys.readouterr().err
    assert len((where / ENTRIES_FILE).read_bytes().splitlines()) == 1


def test_the_facade_adds_an_entry(recorded: Recorded, tmp_path: Path) -> None:
    import asyncio

    from flux_engine import engine

    where = tmp_path / "facade"
    _start(recorded, where, 1)
    result = asyncio.run(
        engine.clone_entry_add(where, parameter=DWELL, group={"model": "truck"}, value=1500)
    )
    assert result.stage == "clone-entry-add" and result.exit_code == 0
    assert result.artifacts["status"] == "accepted"
    refused = asyncio.run(engine.clone_entry_add(where, parameter="nope", value=1500))
    assert refused.exit_code == 1 and refused.artifacts["status"] == "refused"
    shaped = asyncio.run(
        engine.clone_entry_add(where, parameter=DWELL, group=["model"], value=1500)  # type: ignore[arg-type]
    )
    assert shaped.exit_code == 1 and "group maps" in shaped.artifacts["reason"]


def test_a_whole_last_entry_without_its_line_feed_is_refused_not_cut(
    steered: Path, tmp_path: Path
) -> None:
    copy = tmp_path / "unfed"
    shutil.copytree(steered, copy)
    whole = (copy / ENTRIES_FILE).read_bytes()
    (copy / ENTRIES_FILE).write_bytes(whole.rstrip(b"\n"))
    with pytest.raises(CloneDirectoryError, match="no line feed"):
        resume_clone(copy, ticks=1)
    assert (copy / ENTRIES_FILE).read_bytes() == whole.rstrip(b"\n")


def test_a_log_above_its_cap_is_refused_not_cut(
    steered: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.clone import entries as entries_module

    copy = tmp_path / "large"
    shutil.copytree(steered, copy)
    before = (copy / ENTRIES_FILE).read_bytes()
    monkeypatch.setattr(entries_module, "MAX_LOG_BYTES", 10)
    with pytest.raises(CloneDirectoryError, match="above"):
        resume_clone(copy, ticks=1)
    assert (copy / ENTRIES_FILE).read_bytes() == before


def test_replay_refuses_an_entries_log_that_does_not_exist(
    recorded: Recorded, tmp_path: Path
) -> None:
    from flux_engine.clone.run import CloneUsageError

    with pytest.raises(CloneUsageError, match="does not exist"):
        replay_clone(
            recorded.bundle,
            run_id=recorded.run_id,
            state_dir=recorded.state,
            through=1,
            assert_head="sha256:" + "0" * 64,
            entries=tmp_path / "entires.ndjson",
        )


def test_a_clone_whose_log_does_not_hold_is_not_forked_and_the_refusal_says_why(
    steered: Path, tmp_path: Path
) -> None:
    copy = tmp_path / "bad-log"
    shutil.copytree(steered, copy)
    line = (copy / ENTRIES_FILE).read_bytes()
    (copy / ENTRIES_FILE).write_bytes(line.replace(b'"value":2500', b'"value":9000'))
    with pytest.raises(FluxError) as caught:
        fork_clone(copy, clone_dir_new=tmp_path / "child", at=4)
    assert "entries line" in str(caught.value)
