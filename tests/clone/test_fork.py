# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fork_clone``: a new clone that holds a parent's first K ticks and carries on from them.

Every test forks a clone of the small continuable fleet (``tests/clone/_recorded.py``), planned and
applied once for the module. The clone has nine one-day ticks.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
from pathlib import Path
from typing import Any, Dict

import pytest

from flux_engine.clone import (
    CloneUsageError,
    WallClock,
    resume_clone,
    start_clone,
    verify_clone,
)
from flux_engine.clone import fork as fork_module
from flux_engine.clone import leaf as leaf_mod
from flux_engine.clone.directory import (
    CloneDirectory,
    CloneDirectoryError,
    _check_manifest,
    new_manifest,
)
from flux_engine.clone.fork import ForkReport, fork_clone
from flux_engine.core.errors import FluxError
from tests.clone._recorded import EVENTS, Recorded, build
from tests.clone._stamp import restamp as _restamp
from tests.clone._stamp import stream_file as _stream
from tests.clone.test_verify import VARIANTS

pytestmark = pytest.mark.integration

TICKS = 9
NOW_MS = 1_800_000_000_000


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Recorded:
    return build(tmp_path_factory.mktemp("recorded"))


@pytest.fixture(scope="module")
def clone(recorded: Recorded, tmp_path_factory: pytest.TempPathFactory) -> Path:
    where = tmp_path_factory.mktemp("clones") / "clone"
    start_clone(
        recorded.bundle,
        run_id=recorded.run_id,
        state_dir=recorded.state,
        clone_dir=where,
        ticks=TICKS,
    )
    return where


def _clock() -> WallClock:
    return WallClock(lambda: 0.0, lambda _: None, lambda: NOW_MS)


def _tree(root: Path) -> Dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _fork(recorded: Recorded, clone: Path, target: Path, **kwargs: Any) -> ForkReport:
    return fork_clone(clone, clone_dir_new=target, state_dir=recorded.state, **kwargs)


def test_a_fork_holds_the_parents_first_ticks_under_a_new_identity(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    before = _tree(clone)
    report = _fork(recorded, clone, tmp_path / "fork", at=3)
    parent = CloneDirectory.open(clone)
    child = CloneDirectory.open(tmp_path / "fork")
    assert report.tick == 3
    assert report.clone_id == child.clone_id != parent.clone_id
    assert report.parent == parent.clone_id
    assert child.committed_tick() == 3
    assert child.leaves() == parent.leaves()[:4]
    head = leaf_mod.head(parent.leaves()[:4])
    assert report.head == head == child.head()
    assert child.manifest["fork"] == {
        "parent": parent.clone_id,
        "tick": "3",
        "head": head,
        "expires": None,
    }
    for tick in (1, 2, 3):
        assert _stream(tmp_path / "fork", tick).read_bytes() == _stream(clone, tick).read_bytes()
    kept = {key: value for key, value in child.manifest.items() if key not in ("fork", "cloneId")}
    kept.pop("preimage")
    source = {key: value for key, value in parent.manifest.items() if key in kept}
    assert kept == source, "the fork keeps the parent's g, tickMs, genesis, kernel and streams"
    assert child.read_source() == parent.read_source()
    assert _tree(clone) == before, "a fork writes nothing into its parent"


def test_a_fork_verifies_and_resumes_from_its_checkpoint_to_the_parents_leaves(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    _fork(recorded, clone, tmp_path / "fork", at=4)
    assert verify_clone(tmp_path / "fork", state_dir=recorded.state).ok
    report = resume_clone(tmp_path / "fork", ticks=3, state_dir=recorded.state)
    assert report.resumed_from == 4 and report.regenerated == 0
    parent = CloneDirectory.open(clone)
    child = CloneDirectory.open(tmp_path / "fork")
    assert child.committed_tick() == 7
    assert child.leaves() == parent.leaves()[:8]
    assert child.head() == leaf_mod.head(parent.leaves()[:8])


def test_a_fork_without_at_is_the_committed_tick_and_carries_its_expiry(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    report = _fork(recorded, clone, tmp_path / "fork", ttl="P1DT6H", clock=_clock())
    parent = CloneDirectory.open(clone)
    expires = NOW_MS + 30 * 3_600_000
    assert report.tick == TICKS
    assert report.expires_ms == expires
    document = report.as_document()
    assert document["expires"] == str(expires)
    assert document["expiresAt"] == "2027-01-16T14:00:00Z"
    assert document["parent"] == parent.clone_id and document["tick"] == TICKS
    assert document["cloneId"] == report.clone_id and document["head"] == parent.head()
    assert document["cloneDir"] == str(tmp_path / "fork")
    assert json.loads(json.dumps(document)) == document
    child = CloneDirectory.open(tmp_path / "fork")
    assert child.manifest["fork"]["expires"] == str(expires)


def test_a_fork_can_be_forked(recorded: Recorded, clone: Path, tmp_path: Path) -> None:
    first = _fork(recorded, clone, tmp_path / "one", at=5)
    second = _fork(recorded, tmp_path / "one", tmp_path / "two", at=2)
    child = CloneDirectory.open(tmp_path / "two")
    assert child.manifest["fork"]["parent"] == first.clone_id
    assert child.leaves() == CloneDirectory.open(clone).leaves()[:3]
    assert second.clone_id not in (first.clone_id, CloneDirectory.open(clone).clone_id)


def test_a_parent_whose_stored_tick_changed_is_refused_and_nothing_is_made(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    held = tmp_path / "held"
    shutil.copytree(clone, held)
    original = _stream(held, 3).read_bytes()
    changed = original.replace(b'"van","van"', b'"van","truck"', 1)
    if changed == original:
        changed = original.replace(b'"sedan","sedan"', b'"sedan","truck"', 1)
    assert changed != original
    _restamp(held, 3, changed)
    with pytest.raises(FluxError) as refused:
        _fork(recorded, held, tmp_path / "fork", at=5)
    assert "tick 3" in str(refused.value) and EVENTS in str(refused.value)
    assert not (tmp_path / "fork").exists()
    # A fork below the changed tick holds, so the refusal names the first tick that does not.
    _fork(recorded, held, tmp_path / "early", at=2)
    assert CloneDirectory.open(tmp_path / "early").committed_tick() == 2


@pytest.mark.parametrize("at", [0, -1, TICKS + 1, True, 2.5])
def test_at_outside_the_committed_ticks_is_a_usage_error(
    recorded: Recorded, clone: Path, tmp_path: Path, at: Any
) -> None:
    with pytest.raises(CloneUsageError):
        _fork(recorded, clone, tmp_path / "fork", at=at)
    assert not (tmp_path / "fork").exists()


@pytest.mark.parametrize("ttl", ["", "P1W", "P1M", "PT", "-P1D", "P0D", "1 day", "PT1.5H"])
def test_a_ttl_that_is_not_a_fixed_duration_is_a_usage_error(
    recorded: Recorded, clone: Path, tmp_path: Path, ttl: str
) -> None:
    with pytest.raises(CloneUsageError):
        _fork(recorded, clone, tmp_path / "fork", at=1, ttl=ttl)
    assert not (tmp_path / "fork").exists()


def test_a_directory_that_holds_something_is_refused_and_left_as_it_was(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    target = tmp_path / "fork"
    target.mkdir()
    (target / "keep.txt").write_text("mine", "utf-8")
    with pytest.raises(CloneDirectoryError):
        _fork(recorded, clone, target, at=2)
    assert [path.name for path in target.iterdir()] == ["keep.txt"]


def test_a_failed_copy_removes_what_the_fork_made(
    recorded: Recorded, clone: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = CloneDirectory.write_tick

    def broken(self: CloneDirectory, k: int, streams: Any, leaf: bytes) -> None:
        if k == 3:
            raise CloneDirectoryError("the disk is full")
        real(self, k, streams, leaf)

    monkeypatch.setattr(CloneDirectory, "write_tick", broken)
    with pytest.raises(CloneDirectoryError, match="the disk is full"):
        _fork(recorded, clone, tmp_path / "made" / "fork", at=4)
    assert not (tmp_path / "made" / "fork").exists()
    # An empty directory that was there before is left, empty.
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(CloneDirectoryError):
        _fork(recorded, clone, empty, at=4)
    assert empty.is_dir() and not list(empty.iterdir())


def _fork_member(**changes: Any) -> Dict[str, Any]:
    member: Dict[str, Any] = {
        "parent": "sha256:" + "a" * 64,
        "tick": "3",
        "head": "sha256:" + "b" * 64,
        "expires": None,
    }
    member.update(changes)
    return member


def _manifest(fork: Any = None) -> Dict[str, Any]:
    kwargs: Dict[str, Any] = {} if fork is None else {"fork": fork}
    return new_manifest(
        clone="sha256:" + "1" * 64,
        plan_digest="sha256:" + "2" * 64,
        g_ms=0,
        tick_ms=86_400_000,
        input_digest="sha256:" + "3" * 64,
        genesis="sha256:" + "4" * 64,
        kernel="1",
        streams=["events"],
        **kwargs,
    )


def test_a_manifest_without_a_fork_member_is_unchanged() -> None:
    assert "fork" not in _manifest()


@pytest.mark.parametrize("expires", [None, "0", "1800000000000"])
def test_a_fork_member_is_a_closed_shape(expires: Any) -> None:
    manifest = _manifest(_fork_member(expires=expires))
    assert manifest["fork"]["expires"] == expires
    _check_manifest(manifest)


@pytest.mark.parametrize(
    "bad",
    [
        {"parent": "nope"},
        {"parent": 3},
        {"tick": "0"},
        {"tick": "-1"},
        {"tick": "03"},
        {"tick": 3},
        {"head": "sha256:" + "B" * 64},
        {"expires": "-5"},
        {"expires": 5},
        {"expires": "1.5"},
        {"extra": "x"},
    ],
)
def test_a_fork_member_that_is_not_the_shape_is_refused(bad: Dict[str, Any]) -> None:
    with pytest.raises(CloneDirectoryError):
        _manifest(_fork_member(**bad))


@pytest.mark.parametrize("missing", ["parent", "tick", "head", "expires"])
def test_a_fork_member_with_a_key_missing_is_refused(missing: str) -> None:
    member = _fork_member()
    del member[missing]
    with pytest.raises(CloneDirectoryError):
        _manifest(member)
    with pytest.raises(CloneDirectoryError):
        _manifest("not an object")


def test_a_failure_after_the_target_path_was_swapped_removes_only_what_the_fork_made(
    recorded: Recorded, clone: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "fork"

    def swap_then_fail(*args: Any, **kwargs: Any) -> None:
        target.rename(tmp_path / "moved")
        target.mkdir()
        (target / "clone.json").write_text("someone else's", "utf-8")
        raise CloneDirectoryError("the disk is full")

    monkeypatch.setattr(fork_module, "_write_checkpoints", swap_then_fail)
    with pytest.raises(CloneDirectoryError, match="the disk is full"):
        _fork(recorded, clone, target, at=2)
    assert (target / "clone.json").read_text("utf-8") == "someone else's"
    assert not (tmp_path / "moved" / "clone.json").exists()


def test_the_expiry_counts_from_the_clock_after_the_parent_was_verified(
    recorded: Recorded, clone: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [NOW_MS]
    real = fork_module.regenerate

    def slow(*args: Any, **kwargs: Any) -> Any:
        found = real(*args, **kwargs)
        now[0] += 7 * 60_000
        return found

    monkeypatch.setattr(fork_module, "regenerate", slow)
    clock = WallClock(lambda: 0.0, lambda _: None, lambda: now[0])
    report = _fork(recorded, clone, tmp_path / "fork", at=2, ttl="PT1H", clock=clock)
    assert report.expires_ms == NOW_MS + 7 * 60_000 + 3_600_000


@pytest.mark.parametrize("digits", [21, 5000])
def test_an_expiry_of_more_than_twenty_digits_is_not_a_fork_member(digits: int) -> None:
    with pytest.raises(CloneDirectoryError):
        _manifest(_fork_member(expires="1" * digits))
    _manifest(_fork_member(expires="9" * 20))


@pytest.mark.parametrize("name", sorted(VARIANTS))
@pytest.mark.parametrize("at", [2, 5, 9])
def test_a_fork_of_each_kind_of_history_resumes_to_the_parents_leaves(
    name: str, at: int, tmp_path: Path
) -> None:
    held = build(tmp_path, name="variant", **VARIANTS[name])
    parent = tmp_path / "parent"
    start_clone(held.bundle, run_id=held.run_id, state_dir=held.state, clone_dir=parent, ticks=12)
    fork_clone(parent, clone_dir_new=tmp_path / "fork", at=at, state_dir=held.state)
    assert verify_clone(tmp_path / "fork", state_dir=held.state).ok
    resume_clone(tmp_path / "fork", ticks=12 - at, state_dir=held.state)
    assert CloneDirectory.open(tmp_path / "fork").leaves() == CloneDirectory.open(parent).leaves()


def test_the_folders_a_fork_makes_above_it_are_owner_only_whatever_the_umask(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    before = os.umask(0o002)
    try:
        _fork(recorded, clone, tmp_path / "a" / "b" / "fork", at=2)
    finally:
        os.umask(before)
    for folder in (tmp_path / "a", tmp_path / "a" / "b", tmp_path / "a" / "b" / "fork"):
        assert stat.S_IMODE(os.lstat(folder).st_mode) & 0o077 == 0, folder


@pytest.mark.parametrize("below", [".", "segments", "new/deeper"])
def test_a_fork_directory_equal_to_or_inside_the_parent_is_refused(
    recorded: Recorded, clone: Path, tmp_path: Path, below: str
) -> None:
    held = tmp_path / "held"
    shutil.copytree(clone, held)
    before = _tree(held)
    with pytest.raises(CloneDirectoryError, match="inside the clone"):
        _fork(recorded, held, held / below, at=2)
    assert _tree(held) == before
    assert not (held / "new").exists()


def test_a_zero_ttl_says_a_ttl_must_be_above_zero(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    with pytest.raises(CloneUsageError, match="above zero"):
        _fork(recorded, clone, tmp_path / "fork", at=1, ttl="P0D")
    with pytest.raises(CloneUsageError, match="fixed ISO 8601 duration"):
        _fork(recorded, clone, tmp_path / "fork", at=1, ttl="P1M")


def test_a_fork_directory_spelled_in_another_letter_case_is_still_inside_the_parent(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    probe = tmp_path / "CaseProbe"
    probe.mkdir()
    if not (tmp_path / "caseprobe").exists():
        pytest.skip("this volume tells letter cases apart")
    held = tmp_path / "Held"
    shutil.copytree(clone, held)
    before = _tree(held)
    with pytest.raises(CloneDirectoryError, match="inside the clone"):
        _fork(recorded, held, tmp_path / "hELD" / "new", at=2)
    assert _tree(held) == before
    assert not (held / "new").exists()


def _another_user_makes_first(monkeypatch: pytest.MonkeyPatch, name: Path) -> None:
    """Make *name* just before the clone code gets to it, as another user would in the race."""
    from flux_engine.clone import directory as directory_module

    real = directory_module.make_private_folder

    def racing(path: Path) -> bool:
        if path == name:
            os.mkdir(path, 0o700)
        return real(path)

    monkeypatch.setattr(directory_module, "make_private_folder", racing)


def test_a_failed_fork_leaves_a_folder_another_user_made_first(
    recorded: Recorded, clone: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _another_user_makes_first(monkeypatch, tmp_path / "a")
    real = CloneDirectory.write_tick

    def broken(self: CloneDirectory, k: int, streams: Any, leaf: bytes) -> None:
        if k == 3:
            raise CloneDirectoryError("the disk is full")
        real(self, k, streams, leaf)

    monkeypatch.setattr(CloneDirectory, "write_tick", broken)
    with pytest.raises(CloneDirectoryError, match="the disk is full"):
        _fork(recorded, clone, tmp_path / "a" / "b" / "fork", at=4)
    assert (tmp_path / "a").is_dir()
    assert not (tmp_path / "a" / "b").exists()
