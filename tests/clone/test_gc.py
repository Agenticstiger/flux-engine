# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``collect``: the explicit sweep of forks whose expiry has passed, and what it never touches."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from flux_engine.clone import CloneUsageError, WallClock, leaf, start_clone
from flux_engine.clone import gc as gc_module
from flux_engine.clone.directory import CloneDirectory, new_manifest
from flux_engine.clone.fork import fork_clone
from flux_engine.clone.gc import GcReport, collect
from flux_engine.store.blobs import write_blob
from flux_engine.store.media import RECORD_JSON
from tests.clone._open_mode import read_as_open_to_others
from tests.clone._recorded import Recorded, build

NOW = 1_800_000_000_000
DIGEST = "sha256:" + "cd" * 32
SOURCE: Dict[str, object] = {
    "bundle": "/b",
    "stateDir": None,
    "runId": "de72fa4b22711c52",
    "simulationId": None,
    "zone": None,
    "reach": None,
}


def _clock(now: int = NOW) -> WallClock:
    return WallClock(lambda: 0.0, lambda _: None, lambda: now)


def _make(path: Path, *, expires: Optional[int] = None, forked: bool = True, ticks: int = 2) -> str:
    """A clone directory with *ticks* ticks, a checkpoint store and the control files; its id."""
    fork: Optional[Dict[str, Any]] = None
    if forked:
        fork = {
            "parent": "sha256:" + "ab" * 32,
            "tick": "1",
            "head": DIGEST,
            "expires": None if expires is None else str(expires),
        }
    manifest = new_manifest(
        clone=DIGEST,
        plan_digest=DIGEST,
        g_ms=1_700_000_000_000,
        tick_ms=86_400_000,
        input_digest=DIGEST,
        genesis=DIGEST,
        kernel="0.2.0",
        streams=["events", "members"],
        fork=fork,
    )
    with CloneDirectory.create(path, manifest, SOURCE) as directory:
        for k in range(1, ticks + 1):
            parts = {"events": b'{"k":%d}\n' % k, "members": b""}
            body = {name: leaf.StreamTick.of(data) for name, data in parts.items()}
            directory.write_tick(k, parts, leaf.tick_leaf(k, body))
        write_blob(directory.checkpoint_store, RECORD_JSON, b'{"a":1}')
        directory.write_receipt(b"{}")
    for name in ("control.json", "live.json", "control.lock"):
        (path / name).write_bytes(b"{}")
    return str(manifest["cloneId"])


def _names(entries: Any) -> List[str]:
    return sorted(Path(entry.path).name for entry in entries)


def test_an_expired_fork_is_removed_whole_and_a_live_one_is_not(tmp_path: Path) -> None:
    gone_id = _make(tmp_path / "gone", expires=NOW)
    _make(tmp_path / "later", expires=NOW + 1)
    _make(tmp_path / "none", expires=None)
    _make(tmp_path / "plain", forked=False)
    (tmp_path / "notes").mkdir()
    (tmp_path / "notes" / "a.txt").write_text("a", "utf-8")
    report = collect([tmp_path], clock=_clock())
    assert _names(report.removed) == ["gone"]
    assert report.removed[0].clone_id == gone_id
    assert report.removed[0].path == str(tmp_path / "gone")
    assert _names(report.not_expired) == ["later", "none", "plain"]
    assert report.kept == ()
    assert not (tmp_path / "gone").exists()
    assert [p.name for p in sorted(tmp_path.iterdir())] == ["later", "none", "notes", "plain"]
    assert (tmp_path / "notes" / "a.txt").read_text("utf-8") == "a"
    for name in ("later", "none", "plain"):
        assert CloneDirectory.open(tmp_path / name).committed_tick() == 2


def test_a_clone_without_an_expiry_is_never_removed(tmp_path: Path) -> None:
    _make(tmp_path / "none", expires=None)
    _make(tmp_path / "plain", forked=False)
    far = NOW * 1000
    report = collect([tmp_path], clock=_clock(far))
    assert report.removed == ()
    assert [entry.expires_ms for entry in report.not_expired] == [None, None]
    assert (tmp_path / "none").is_dir() and (tmp_path / "plain").is_dir()


def test_a_path_may_be_one_clone_directory(tmp_path: Path) -> None:
    _make(tmp_path / "gone", expires=5)
    _make(tmp_path / "other", expires=5)
    report = collect([tmp_path / "gone"], clock=_clock())
    assert _names(report.removed) == ["gone"]
    assert (tmp_path / "other").is_dir()


def test_a_folder_is_read_one_level_deep(tmp_path: Path) -> None:
    (tmp_path / "group").mkdir()
    _make(tmp_path / "group" / "gone", expires=5)
    report = collect([tmp_path], clock=_clock())
    assert report.removed == () and report.kept == () and report.not_expired == ()
    assert (tmp_path / "group" / "gone").is_dir()


def test_a_clone_a_writer_holds_is_kept_running(tmp_path: Path) -> None:
    _make(tmp_path / "busy", expires=5)
    with CloneDirectory.open(tmp_path / "busy", writer=True):
        report = collect([tmp_path], clock=_clock())
    assert report.removed == ()
    assert _names(report.kept) == ["busy"]
    assert "running" in str(report.kept[0].reason)
    assert CloneDirectory.open(tmp_path / "busy").committed_tick() == 2
    assert _names(collect([tmp_path], clock=_clock()).removed) == ["busy"]


class _Probe:
    """A lock on *path* as a liveness probe takes it, shared, and a clock a sweep waits on.

    It lets go at the sweep's *patience*-th wait, or never, so a test never sleeps.
    """

    def __init__(self, path: Path, patience: Optional[int] = 1) -> None:
        import fcntl

        self._descriptor: Optional[int] = os.open(path, os.O_RDONLY)
        fcntl.flock(self._descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
        self._patience = patience
        self.waits = 0
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.waits += 1
        self.now += seconds
        if self.waits == self._patience:
            self.let_go()

    def let_go(self) -> None:
        descriptor, self._descriptor = self._descriptor, None
        if descriptor is not None:
            os.close(descriptor)


@pytest.mark.parametrize("staged", [False, True], ids=["clone", "leftover"])
@pytest.mark.parametrize("dry_run", [True, False], ids=["dry run", "sweep"])
def test_a_status_check_of_an_instant_does_not_keep_a_clone(
    dry_run: bool, staged: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / (".flux-gc-" + "0" * 16 if staged else "gone")
    _make(path, expires=5)
    probe = _Probe(path)
    monkeypatch.setattr(gc_module, "time", probe, raising=False)
    report = collect([tmp_path], clock=_clock(), dry_run=dry_run)
    assert report.kept == () and _names(report.removed) == [path.name]
    assert probe.waits == 1 and path.exists() == dry_run


def test_a_running_clone_is_told_at_once_and_a_sweep_waits_for_none_of_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = ["a", "b", "c"]
    for name in [*names, "gone"]:
        _make(tmp_path / name, expires=5)
    probe = _Probe(tmp_path / "gone")
    probe.let_go()
    monkeypatch.setattr(gc_module, "time", probe, raising=False)
    writers = [CloneDirectory.open(tmp_path / name, writer=True) for name in names]
    try:
        report = collect([tmp_path], clock=_clock())
    finally:
        for writer in writers:
            writer.close()
    assert _names(report.kept) == names and _names(report.removed) == ["gone"]
    assert {entry.reason for entry in report.kept} == {"running: a writer holds its lock"}
    assert probe.waits == 0


def test_a_writer_that_starts_while_a_sweep_waits_is_kept_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make(tmp_path / "busy", expires=5)
    probe = _Probe(tmp_path / "busy")
    writers: List[CloneDirectory] = []

    def start(seconds: float) -> None:
        _Probe.sleep(probe, seconds)
        writers.append(CloneDirectory.open(tmp_path / "busy", writer=True))

    monkeypatch.setattr(probe, "sleep", start)
    monkeypatch.setattr(gc_module, "time", probe, raising=False)
    try:
        report = collect([tmp_path], clock=_clock())
    finally:
        for writer in writers:
            writer.close()
    assert len(writers) == 1 and report.removed == ()
    assert [entry.reason for entry in report.kept] == ["running: a writer holds its lock"]


def test_a_lock_that_is_shared_for_longer_than_a_check_keeps_the_clone_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make(tmp_path / "held", expires=5)
    probe = _Probe(tmp_path / "held", patience=None)
    monkeypatch.setattr(gc_module, "time", probe, raising=False)
    try:
        report = collect([tmp_path], clock=_clock())
    finally:
        probe.let_go()
    assert report.removed == () and _names(report.kept) == ["held"]
    assert "running" not in str(report.kept[0].reason) and "again" in str(report.kept[0].reason)
    assert 1.0 <= probe.now < 1.1


def test_a_clone_that_holds_a_link_is_kept_and_nothing_is_followed(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "precious.txt").write_text("keep", "utf-8")
    folder = tmp_path / "folder"
    folder.mkdir()
    _make(folder / "linked", expires=5)
    os.symlink(outside, folder / "linked" / "segments" / "alias")
    report = collect([folder], clock=_clock())
    assert report.removed == () and _names(report.kept) == ["linked"]
    assert "link" in str(report.kept[0].reason)
    assert (folder / "linked" / "clone.json").is_file()
    assert (outside / "precious.txt").read_text("utf-8") == "keep"
    assert [p.name for p in folder.iterdir()] == ["linked"], "nothing was staged"


def test_a_link_to_a_clone_is_not_one(tmp_path: Path) -> None:
    _make(tmp_path / "real" / "gone", expires=5)
    folder = tmp_path / "folder"
    folder.mkdir()
    os.symlink(tmp_path / "real" / "gone", folder / "alias")
    report = collect([folder], clock=_clock())
    assert report.removed == () and report.kept == ()
    assert (tmp_path / "real" / "gone" / "clone.json").is_file()
    with_link = collect([folder / "alias"], clock=_clock())
    assert with_link.removed == () and len(with_link.kept) == 1
    assert (tmp_path / "real" / "gone" / "clone.json").is_file()


def test_a_folder_that_is_a_link_is_kept(tmp_path: Path) -> None:
    _make(tmp_path / "real" / "gone", expires=5)
    os.symlink(tmp_path / "real", tmp_path / "alias")
    report = collect([tmp_path / "alias"], clock=_clock())
    assert report.removed == () and len(report.kept) == 1
    assert (tmp_path / "real" / "gone").is_dir()


def test_a_file_the_layout_does_not_write_keeps_the_clone_where_it_is(tmp_path: Path) -> None:
    _make(tmp_path / "mine", expires=5)
    (tmp_path / "mine" / "notes.txt").write_text("mine", "utf-8")
    report = collect([tmp_path], clock=_clock())
    assert report.removed == () and _names(report.kept) == ["mine"]
    assert "notes.txt" in str(report.kept[0].reason)
    assert (tmp_path / "mine" / "notes.txt").read_text("utf-8") == "mine"
    assert (tmp_path / "mine" / "clone.json").is_file()


def test_a_file_that_appears_while_a_clone_is_removed_stays_in_the_staged_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make(tmp_path / "mine", expires=5)
    real = gc_module._walk
    planted: List[Path] = []

    def plant(fd: int, kind: str, prefix: str, *, remove: bool, found: Any) -> None:
        if remove and not planted:
            (staged,) = [p for p in tmp_path.iterdir() if p.name.startswith(".flux-gc-")]
            (staged / "late.txt").write_text("late", "utf-8")
            planted.append(staged)
        real(fd, kind, prefix, remove=remove, found=found)

    monkeypatch.setattr(gc_module, "_walk", plant)
    report = collect([tmp_path], clock=_clock())
    (staged,) = planted
    assert not (tmp_path / "mine").exists()
    assert [p.name for p in staged.iterdir()] == ["late.txt"]
    assert report.removed == () and len(report.kept) == 1
    assert "late.txt" in str(report.kept[0].reason)
    assert report.kept[0].path == str(staged)


def test_a_staged_leftover_of_a_cut_gc_is_finished_by_the_next(tmp_path: Path) -> None:
    clone_id = _make(tmp_path / "cut", expires=5)
    staged = tmp_path / ".flux-gc-0123456789abcdef"
    (tmp_path / "cut").rename(staged)
    (staged / "clone.json").unlink()
    (staged / "leaves.ndjson").unlink()
    report = collect([tmp_path], clock=_clock())
    assert not staged.exists()
    assert [entry.path for entry in report.removed] == [str(staged)]
    assert clone_id not in json.dumps([e.path for e in report.removed])
    assert report.kept == ()


def test_a_staged_leftover_named_by_itself_is_finished_as_a_sweep_of_its_folder_would(
    tmp_path: Path,
) -> None:
    _make(tmp_path / "cut", expires=5)
    staged = tmp_path / ".flux-gc-0123456789abcdef"
    (tmp_path / "cut").rename(staged)
    (staged / "clone.json").unlink()
    planned = collect([staged], dry_run=True, clock=_clock())
    assert [entry.path for entry in planned.removed] == [str(staged)]
    assert staged.exists()
    report = collect([staged], clock=_clock())
    assert [entry.path for entry in report.removed] == [str(staged)]
    assert not staged.exists()
    assert report.kept == () and report.not_expired == ()


def test_a_staged_leftover_holding_an_unknown_file_is_kept_with_its_file(tmp_path: Path) -> None:
    _make(tmp_path / "cut", expires=5)
    staged = tmp_path / ".flux-gc-0123456789abcdef"
    (tmp_path / "cut").rename(staged)
    (staged / "notes.txt").write_text("mine", "utf-8")
    report = collect([tmp_path], clock=_clock())
    assert report.removed == () and [e.path for e in report.kept] == [str(staged)]
    assert [p.name for p in staged.iterdir()] == ["notes.txt"]
    again = collect([tmp_path], clock=_clock())
    assert len(again.kept) == 1 and (staged / "notes.txt").is_file()


def test_a_staged_leftover_that_holds_a_link_is_kept(tmp_path: Path) -> None:
    _make(tmp_path / "cut", expires=5)
    staged = tmp_path / ".flux-gc-0123456789abcdef"
    (tmp_path / "cut").rename(staged)
    os.symlink(tmp_path, staged / "alias")
    report = collect([tmp_path], clock=_clock())
    assert report.removed == () and len(report.kept) == 1
    assert (staged / "clone.json").is_file()


def test_a_dry_run_removes_nothing_and_lists_what_would_go(tmp_path: Path) -> None:
    _make(tmp_path / "gone", expires=5)
    _make(tmp_path / "later", expires=NOW + 5)
    staged = tmp_path / ".flux-gc-0123456789abcdef"
    _make(tmp_path / "cut", expires=5)
    (tmp_path / "cut").rename(staged)
    before = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*"))
    report = collect([tmp_path], dry_run=True, clock=_clock())
    assert report.dry_run
    assert sorted(entry.path for entry in report.removed) == sorted(
        [str(tmp_path / "gone"), str(staged)]
    )
    assert _names(report.not_expired) == ["later"]
    assert sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*")) == before
    assert report.as_document()["dryRun"] is True


def test_a_folder_others_can_write_to_is_not_collected_from(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "open"
    folder.mkdir(mode=0o700)
    _make(folder / "gone", expires=5)
    read_as_open_to_others(monkeypatch, folder)
    report = collect([folder], clock=_clock())
    monkeypatch.undo()
    assert report.removed == () and len(report.kept) == 1
    assert (folder / "gone" / "clone.json").is_file()


def test_a_clone_owned_by_another_user_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make(tmp_path / "theirs", expires=5)
    monkeypatch.setattr(gc_module, "_user", lambda: os.geteuid() + 1)
    report = collect([tmp_path], clock=_clock())
    assert report.removed == ()
    assert (tmp_path / "theirs" / "clone.json").is_file()


def test_a_clone_others_can_write_to_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make(tmp_path / "open", expires=5)
    read_as_open_to_others(monkeypatch, tmp_path / "open")
    report = collect([tmp_path], clock=_clock())
    monkeypatch.undo()
    assert report.removed == () and len(report.kept) == 1


def test_a_clone_json_that_does_not_read_is_kept(tmp_path: Path) -> None:
    _make(tmp_path / "bad", expires=5)
    (tmp_path / "bad" / "clone.json").write_text("{not json", "utf-8")
    report = collect([tmp_path], clock=_clock())
    assert report.removed == () and _names(report.kept) == ["bad"]
    assert (tmp_path / "bad" / "clone.json").is_file()


@pytest.mark.parametrize("shape", ["deep", "unhashable-streams"])
def test_a_clone_json_that_cannot_be_checked_is_kept_and_the_sweep_goes_on(
    tmp_path: Path, shape: str
) -> None:
    _make(tmp_path / "a-bad", expires=5)
    _make(tmp_path / "b-good", expires=5)
    if shape == "deep":
        crafted = "[" * 200_000 + "]" * 200_000
    else:
        document = json.loads((tmp_path / "a-bad" / "clone.json").read_text("utf-8"))
        document["streams"] = [[]]
        crafted = json.dumps(document)
    (tmp_path / "a-bad" / "clone.json").write_text(crafted, "utf-8")
    report = collect([tmp_path], clock=_clock())
    assert _names(report.removed) == ["b-good"]
    assert _names(report.kept) == ["a-bad"]
    assert (tmp_path / "a-bad" / "clone.json").is_file()


def test_a_missing_path_is_a_usage_error(tmp_path: Path) -> None:
    with pytest.raises(CloneUsageError):
        collect([tmp_path / "nowhere"], clock=_clock())
    with pytest.raises(CloneUsageError):
        collect([], clock=_clock())


def test_several_paths_are_each_swept(tmp_path: Path) -> None:
    _make(tmp_path / "a" / "gone", expires=5)
    _make(tmp_path / "b" / "gone", expires=5)
    report = collect([tmp_path / "a", tmp_path / "b"], clock=_clock())
    assert len(report.removed) == 2 and not (tmp_path / "a" / "gone").exists()
    assert not (tmp_path / "b" / "gone").exists()


def test_the_document_has_its_shape(tmp_path: Path) -> None:
    _make(tmp_path / "gone", expires=5)
    _make(tmp_path / "later", expires=NOW + 7)
    document = collect([tmp_path], clock=_clock()).as_document()
    assert json.loads(json.dumps(document)) == document
    assert set(document) == {"dryRun", "removed", "kept", "notExpired"}
    assert set(document["removed"][0]) == {"path", "cloneId", "reason", "expires"}
    assert document["notExpired"][0]["expires"] == str(NOW + 7)
    assert document["removed"][0]["expires"] == "5"


def test_a_fork_made_by_fork_clone_is_collected_when_its_time_comes(tmp_path: Path) -> None:
    recorded: Recorded = build(tmp_path / "recorded")
    parent = tmp_path / "parent"
    start_clone(
        recorded.bundle,
        run_id=recorded.run_id,
        state_dir=recorded.state,
        clone_dir=parent,
        ticks=2,
    )
    folder = tmp_path / "forks"
    report = fork_clone(
        parent,
        clone_dir_new=folder / "short",
        at=1,
        ttl="PT1H",
        state_dir=recorded.state,
        clock=_clock(),
    )
    fork_clone(
        parent,
        clone_dir_new=folder / "long",
        at=2,
        ttl="P30D",
        state_dir=recorded.state,
        clock=_clock(),
    )
    fork_clone(parent, clone_dir_new=folder / "open", at=2, state_dir=recorded.state)
    assert report.expires_ms == NOW + 3_600_000
    early = collect([folder], clock=_clock(NOW + 3_599_999))
    assert early.removed == () and len(early.not_expired) == 3
    late = collect([folder], clock=_clock(NOW + 3_600_000))
    assert _names(late.removed) == ["short"] and late.removed[0].clone_id == report.clone_id
    assert _names(late.not_expired) == ["long", "open"]
    assert (parent / "clone.json").is_file()
    assert isinstance(late, GcReport)


def _set_expires(path: Path, text: str) -> None:
    """Write *text* as the fork's expiry in the clone's ``clone.json``, whatever a manifest would allow."""
    document = json.loads((path / "clone.json").read_text("utf-8"))
    document["fork"]["expires"] = text
    (path / "clone.json").write_text(json.dumps(document), "utf-8")


@pytest.mark.parametrize("digits", [21, 5000])
def test_an_expiry_of_a_great_many_digits_keeps_that_clone_and_the_sweep_goes_on(
    tmp_path: Path, digits: int
) -> None:
    _make(tmp_path / "a-odd", expires=5)
    _set_expires(tmp_path / "a-odd", "9" * digits)
    _make(tmp_path / "b-gone", expires=5)
    report = collect([tmp_path], clock=_clock())
    assert _names(report.removed) == ["b-gone"]
    assert _names(report.kept) == ["a-odd"]
    assert report.kept[0].reason is not None
    assert (tmp_path / "a-odd" / "clone.json").is_file()


def test_a_clone_that_cannot_be_decided_is_kept_with_a_reason_and_the_sweep_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make(tmp_path / "a-first", expires=5)
    _make(tmp_path / "b-second", expires=5)
    real = gc_module._Sweep._decide

    def decide(self: Any, folder: int, descriptor: int, info: Any, name: str, *rest: Any) -> None:
        if name == "a-first":
            raise ValueError("a value of the clone")
        real(self, folder, descriptor, info, name, *rest)

    monkeypatch.setattr(gc_module._Sweep, "_decide", decide)
    report = collect([tmp_path], clock=_clock())
    assert _names(report.removed) == ["b-second"]
    assert _names(report.kept) == ["a-first"]
    assert "a value of the clone" not in str(report.kept[0].reason)


def test_a_clone_another_user_owns_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make(tmp_path / "theirs", expires=5)
    read: List[int] = []
    real_read = gc_module._read_manifest
    monkeypatch.setattr(gc_module, "_read_manifest", lambda fd: read.append(fd) or real_read(fd))
    monkeypatch.setattr(gc_module, "safe_folder", lambda info: True)
    monkeypatch.setattr(gc_module, "_user", lambda: os.geteuid() + 1)
    report = collect([tmp_path], clock=_clock())
    assert report.removed == () and _names(report.kept) == ["theirs"]
    assert read == [], "clone.json of a directory another user owns is not parsed"


def test_a_clone_others_can_write_to_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make(tmp_path / "open", expires=5)
    read_as_open_to_others(monkeypatch, tmp_path / "open")
    read: List[int] = []
    real_read = gc_module._read_manifest
    monkeypatch.setattr(gc_module, "_read_manifest", lambda fd: read.append(fd) or real_read(fd))
    report = collect([tmp_path], clock=_clock())
    monkeypatch.undo()
    assert report.removed == () and _names(report.kept) == ["open"]
    assert read == []


def test_a_directory_that_is_not_a_clone_and_not_yours_is_skipped_quietly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "notes").mkdir()
    monkeypatch.setattr(gc_module, "safe_folder", lambda info: True)
    monkeypatch.setattr(gc_module, "_user", lambda: os.geteuid() + 1)
    report = collect([tmp_path], clock=_clock())
    assert report.removed == () and report.kept == () and report.not_expired == ()


def test_a_missing_path_later_in_the_list_is_a_usage_error_before_anything_is_removed(
    tmp_path: Path,
) -> None:
    _make(tmp_path / "gone", expires=5)
    with pytest.raises(CloneUsageError):
        collect([tmp_path / "gone", tmp_path / "missing"], clock=_clock())
    assert (tmp_path / "gone" / "clone.json").is_file()


def test_a_path_that_vanishes_during_the_sweep_is_recorded_and_the_report_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make(tmp_path / "gone", expires=5)
    (tmp_path / "later").mkdir()
    later = str(tmp_path / "later")
    seen: List[str] = []
    real = os.lstat

    def lstat(path: Any, *args: Any, **kwargs: Any) -> Any:
        if str(path) == later:
            seen.append(later)
            if len(seen) > 1:
                raise FileNotFoundError(later)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)
    report = collect([tmp_path / "gone", tmp_path / "later"], clock=_clock())
    assert _names(report.removed) == ["gone"]
    assert _names(report.kept) == ["later"]
    assert not (tmp_path / "gone").exists()


# -- an entry swapped while it is looked at ---------------------------------------------------------
#
# Each test below swaps an entry at one point of a sweep, through the descriptors the sweep holds,
# and holds what the sweep may then touch. Each one fails when the check it names is taken out.

_REAL_OPEN = os.open


def _files(root: Path) -> List[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


def _swap_on_open(monkeypatch: pytest.MonkeyPatch, name: str, nth: int, swap: Any) -> List[int]:
    """Call *swap* with the folder's descriptor just before the *nth* open of *name* through one."""
    calls: List[int] = []

    def opening(path: Any, flags: int, *args: Any, dir_fd: Optional[int] = None) -> int:
        if path == name and dir_fd is not None:
            calls.append(dir_fd)
            if len(calls) == nth:
                swap(dir_fd)
        return _REAL_OPEN(path, flags, *args, dir_fd=dir_fd)

    monkeypatch.setattr(gc_module.os, "open", opening)
    return calls


def test_a_directory_swapped_for_a_link_to_itself_while_it_is_emptied_is_not_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A directory opened without O_NOFOLLOW would be the same one through the link, and emptied."""
    _make(tmp_path / "mine", expires=5)
    outside = tmp_path / "outside"

    def swap(fd: int) -> None:
        os.rename("segments", outside, src_dir_fd=fd)
        os.symlink(outside, "segments", dir_fd=fd)

    calls = _swap_on_open(monkeypatch, "segments", 2, swap)
    report = collect([tmp_path], clock=_clock())
    monkeypatch.undo()
    assert len(calls) == 2
    before = _files(outside)
    assert any(name.endswith(".manifest.json") for name in before)
    assert any(name.endswith(".ndjson") for name in before)
    assert report.removed == () and len(report.kept) == 1
    assert "segments" in str(report.kept[0].reason)


def test_a_directory_swapped_for_another_while_it_is_emptied_is_left_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A directory opened by name is checked to be the one looked at, so another put there stays."""
    _make(tmp_path / "mine", expires=5)
    outside = tmp_path / "outside"
    planted = "000000000009.manifest.json"

    def swap(fd: int) -> None:
        os.rename("segments", outside, src_dir_fd=fd)
        os.mkdir("segments", 0o700, dir_fd=fd)
        other = _REAL_OPEN("segments", os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd)
        try:
            os.close(_REAL_OPEN(planted, os.O_WRONLY | os.O_CREAT, 0o600, dir_fd=other))
        finally:
            os.close(other)

    _swap_on_open(monkeypatch, "segments", 2, swap)
    report = collect([tmp_path], clock=_clock())
    monkeypatch.undo()
    (staged,) = [p for p in tmp_path.iterdir() if p.name.startswith(".flux-gc-")]
    assert (staged / "segments" / planted).is_file()
    assert report.removed == () and len(report.kept) == 1
    assert "segments" in str(report.kept[0].reason)


def test_a_clone_swapped_between_its_look_and_its_open_is_not_swept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The clone opened by name is checked to be the directory looked at before it is read."""
    _make(tmp_path / "mine", expires=5)
    _make(tmp_path / "spare", expires=5)

    def swap(fd: int) -> None:
        os.rename("mine", "moved", src_dir_fd=fd, dst_dir_fd=fd)
        os.rename("spare", "mine", src_dir_fd=fd, dst_dir_fd=fd)

    _swap_on_open(monkeypatch, "mine", 1, swap)
    report = collect([tmp_path / "mine"], clock=_clock())
    monkeypatch.undo()
    assert report.removed == ()
    assert (tmp_path / "mine" / "clone.json").is_file()
    assert (tmp_path / "moved" / "clone.json").is_file()


def _swap_names(folder: Path) -> None:
    (folder / "mine").rename(folder / "moved")
    (folder / "spare").rename(folder / "mine")


def test_a_clone_swapped_after_it_is_locked_is_not_renamed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Before the rename the name is checked to still be the directory that was opened and locked."""
    _make(tmp_path / "mine", expires=5)
    _make(tmp_path / "spare", expires=5)
    real = gc_module._lock

    def lock(fd: int) -> Optional[str]:
        _swap_names(tmp_path)
        return real(fd)

    real_rename = os.rename
    renamed: List[Any] = []

    def rename(*args: Any, **kwargs: Any) -> None:
        if "src_dir_fd" in kwargs:
            renamed.append(args)
        real_rename(*args, **kwargs)

    monkeypatch.setattr(gc_module, "_lock", lock)
    monkeypatch.setattr(gc_module.os, "rename", rename)
    report = collect([tmp_path / "mine"], clock=_clock())
    monkeypatch.undo()
    assert renamed == []
    assert report.removed == () and len(report.kept) == 1
    assert "moved while it was looked at" in str(report.kept[0].reason)
    assert CloneDirectory.open(tmp_path / "moved").committed_tick() == 2
    assert CloneDirectory.open(tmp_path / "mine").committed_tick() == 2


def test_a_clone_swapped_between_its_check_and_its_rename_is_put_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After the rename the staged name is checked to hold the directory that was checked."""
    _make(tmp_path / "mine", expires=5)
    _make(tmp_path / "spare", expires=5)
    real = gc_module._walk
    swapped: List[bool] = []

    def walk(fd: int, kind: str, prefix: str, *, remove: bool, found: Any) -> None:
        real(fd, kind, prefix, remove=remove, found=found)
        if not remove and prefix == "" and not swapped:
            _swap_names(tmp_path)
            swapped.append(True)

    monkeypatch.setattr(gc_module, "_walk", walk)
    report = collect([tmp_path / "mine"], clock=_clock())
    monkeypatch.undo()
    assert swapped
    assert report.removed == () and len(report.kept) == 1
    assert "moved while it was looked at" in str(report.kept[0].reason)
    assert CloneDirectory.open(tmp_path / "moved").committed_tick() == 2
    assert CloneDirectory.open(tmp_path / "mine").committed_tick() == 2
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".flux-gc-")]


def test_a_directory_with_a_staged_name_that_holds_no_clone_mark_is_not_finished(
    tmp_path: Path,
) -> None:
    """A staged name alone is not shown to be a clone, so not even a name the layout writes goes."""
    staged = tmp_path / ".flux-gc-0123456789abcdef"
    staged.mkdir(mode=0o700)
    for name in ("source.json", "live.json"):
        (staged / name).write_text("{}", "utf-8")
    report = collect([tmp_path], clock=_clock())
    assert report.removed == () and [e.path for e in report.kept] == [str(staged)]
    assert "nothing shows it was a clone" in str(report.kept[0].reason)
    assert sorted(p.name for p in staged.iterdir()) == ["live.json", "source.json"]
