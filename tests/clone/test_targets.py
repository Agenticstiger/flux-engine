# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The targets of a clone's rows: standard output and a file, relaying committed ticks only."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any, List, Mapping, Sequence, Tuple

import pytest

from flux_engine.clone import resume_clone, start_clone
from flux_engine.clone.directory import CloneDirectory
from flux_engine.clone.leaf import head
from flux_engine.clone.run import CloneUsageError
from flux_engine.clone.targets import TargetRefused, open_target, stream_columns
from tests.clone._recorded import Recorded, build

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Recorded:
    return build(tmp_path_factory.mktemp("recorded"))


def _open(held: Recorded, where: Path, **options: Any) -> Any:
    """A target on *where* that names columns from the recorded run's attestation."""
    return open_target(
        str(where),
        columns_of=lambda stream: stream_columns(held.state, held.run_id, stream),
        **options,
    )


def _start(held: Recorded, clone: Path, **options: Any) -> Any:
    return start_clone(
        held.bundle, run_id=held.run_id, state_dir=held.state, clone_dir=clone, **options
    )


class _Watcher:
    """A relay that looks at the directory each time it is given a tick."""

    def __init__(self, clone: Path) -> None:
        self.clone = clone
        self.seen: List[Tuple[int, int]] = []
        self.began: Sequence[bytes] = ()

    def begin(self, leaves: Sequence[bytes]) -> None:
        self.began = leaves

    def tick(self, tick: int, streams: Mapping[str, bytes], leaf: bytes) -> None:
        with CloneDirectory.open(self.clone) as directory:
            self.seen.append((tick, directory.committed_tick()))
            assert directory.leaves()[tick] == leaf
            for name, content in streams.items():
                assert directory.read_stream_tick(name, tick, limit=1 << 30) == content


def test_a_tick_is_relayed_only_after_its_manifest_is_committed(
    recorded: Recorded, tmp_path: Path
) -> None:
    clone = tmp_path / "clone"
    watcher = _Watcher(clone)
    _start(recorded, clone, ticks=3, relay=watcher)
    assert watcher.seen == [(1, 1), (2, 2), (3, 3)]
    assert len(watcher.began) == 1


def test_a_tick_that_fails_to_commit_is_not_relayed(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    watcher = _Watcher(tmp_path / "clone")

    def broken(self: CloneDirectory, k: int, streams: Any, leaf: bytes) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(CloneDirectory, "write_tick", broken)
    with pytest.raises(OSError):
        _start(recorded, tmp_path / "clone", ticks=2, relay=watcher)
    assert watcher.seen == []


def test_a_file_target_ends_in_a_progress_line_that_names_the_head(
    recorded: Recorded, tmp_path: Path
) -> None:
    clone, out = tmp_path / "clone", tmp_path / "rows.ndjson"
    with _open(recorded, out) as target:
        report = _start(recorded, clone, ticks=3, relay=target)
    lines = out.read_bytes().splitlines()
    last = json.loads(lines[-1])
    assert last == {"progress": {"head": report.head, "tick": 3}}
    progress = [json.loads(line) for line in lines if line.startswith(b'{"progress"')]
    assert [p["progress"]["tick"] for p in progress] == [1, 2, 3]
    with CloneDirectory.open(clone) as directory:
        leaves = directory.leaves()
        for held in progress:
            assert held["progress"]["head"] == head(leaves[: held["progress"]["tick"] + 1])
    assert (out.stat().st_mode & 0o077) == 0


def test_a_relayed_row_names_its_stream_its_tick_and_its_columns_in_order(
    recorded: Recorded, tmp_path: Path
) -> None:
    clone, out = tmp_path / "clone", tmp_path / "rows.ndjson"
    with _open(recorded, out) as target:
        _start(recorded, clone, ticks=3, relay=target)
    lines = [line for line in out.read_bytes().splitlines() if not line.startswith(b'{"progress"')]
    with CloneDirectory.open(clone) as directory:
        (name,) = directory.manifest["streams"]
        columns = stream_columns(recorded.state, recorded.run_id, name)
        stored = [
            (k, json.loads(row))
            for k in (1, 2, 3)
            for row in (directory.read_stream_tick(name, k, limit=1 << 30) or b"").splitlines()
        ]
    assert len(lines) == len(stored) and stored
    for line, (tick, values) in zip(lines, stored, strict=True):
        held = json.loads(line)
        assert list(held) == ["stream", "tick", "row"]
        assert held["stream"] == name and held["tick"] == tick
        assert list(held["row"]) == columns and list(held["row"].values()) == values


def test_two_streams_of_one_tick_are_told_apart(tmp_path: Path) -> None:
    out = tmp_path / "rows.ndjson"
    columns = {"a": ["id", "name"], "b": ["id", "note"]}
    with open_target(str(out), columns_of=lambda stream: columns[stream]) as target:
        target.begin([b"genesis"])
        target.tick(1, {"a": b'[1,"x"]\n[2,"y"]\n', "b": b'[7,"\xc3\xa9"]\n'}, b"leaf")
    lines = [json.loads(line) for line in out.read_text("ascii").splitlines()]
    assert lines[:3] == [
        {"stream": "a", "tick": 1, "row": {"id": 1, "name": "x"}},
        {"stream": "a", "tick": 1, "row": {"id": 2, "name": "y"}},
        {"stream": "b", "tick": 1, "row": {"id": 7, "note": "\u00e9"}},
    ]
    assert "\\u00e9" in out.read_text("ascii") and "progress" in lines[3]


def test_a_resume_with_the_same_file_goes_on_from_its_progress_line(
    recorded: Recorded, tmp_path: Path
) -> None:
    clone, out = tmp_path / "clone", tmp_path / "rows.ndjson"
    with _open(recorded, out) as target:
        _start(recorded, clone, ticks=2, relay=target)
    with _open(recorded, out, clone_dir=clone) as target:
        report = resume_clone(
            clone, ticks=2, bundle_dir=recorded.bundle, state_dir=recorded.state, relay=target
        )
    ticks = [
        json.loads(line)["progress"]["tick"]
        for line in out.read_bytes().splitlines()
        if line.startswith(b'{"progress"')
    ]
    assert ticks == [1, 2, 3, 4]
    assert json.loads(out.read_bytes().splitlines()[-1])["progress"]["head"] == report.head


def test_a_clone_ahead_of_its_file_is_caught_up_from_its_committed_ticks(
    recorded: Recorded, tmp_path: Path
) -> None:
    clone, out = tmp_path / "clone", tmp_path / "rows.ndjson"
    full = tmp_path / "full.ndjson"
    with _open(recorded, full) as target:
        _start(recorded, tmp_path / "other", ticks=3, relay=target)
    _start(recorded, clone, ticks=3)
    with _open(recorded, out, clone_dir=clone):
        pass
    assert out.read_bytes() == full.read_bytes()


def test_a_file_whose_progress_line_the_leaves_do_not_match_is_refused(
    recorded: Recorded, tmp_path: Path
) -> None:
    clone, out = tmp_path / "clone", tmp_path / "rows.ndjson"
    with _open(recorded, out) as target:
        _start(recorded, clone, ticks=2, relay=target)
    text = out.read_text("ascii")
    wrong = (
        text[: text.rindex("sha256:") + 7]
        + ("0" if "0" != text[-12] else "1")
        + text[text.rindex("sha256:") + 8 :]
    )
    out.write_text(wrong, "ascii")
    before = out.read_bytes()
    with pytest.raises(TargetRefused, match="does not match the clone's leaves"):
        _open(recorded, out, clone_dir=clone)
    assert out.read_bytes() == before


def test_a_file_that_is_ahead_of_the_clone_is_refused(recorded: Recorded, tmp_path: Path) -> None:
    clone, longer, out = tmp_path / "clone", tmp_path / "longer", tmp_path / "rows.ndjson"
    with _open(recorded, out) as target:
        _start(recorded, longer, ticks=3, relay=target)
    _start(recorded, clone, ticks=1)
    with pytest.raises(TargetRefused, match="does not match"):
        _open(recorded, out, clone_dir=clone)


def test_a_file_of_rows_with_no_progress_line_is_refused(tmp_path: Path) -> None:
    out = tmp_path / "rows.ndjson"
    out.write_text('[1,2,3]\n{"other":1}\n', "ascii")
    out.chmod(0o600)
    with pytest.raises(TargetRefused, match="does not end in a progress line"):
        open_target(str(out))


def test_a_new_run_refuses_a_file_that_already_holds_rows(
    recorded: Recorded, tmp_path: Path
) -> None:
    out = tmp_path / "rows.ndjson"
    with _open(recorded, out) as target:
        _start(recorded, tmp_path / "clone", ticks=1, relay=target)
    with pytest.raises(TargetRefused, match="already holds rows"):
        open_target(str(out))


def test_a_kafka_target_is_checked_before_anything_is_contacted(tmp_path: Path) -> None:
    from flux_engine.core.errors import FluxError

    with pytest.raises(FluxError) as caught:
        open_target("kafka:localhost:9092")
    assert caught.value.code.code == "FLX-3504" and "audience" in str(caught.value)
    with pytest.raises(CloneUsageError, match="empty"):
        open_target("")


def test_a_link_is_not_followed_for_a_file_target(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.write_text("", "ascii")
    link = tmp_path / "link"
    link.symlink_to(real)
    with pytest.raises(TargetRefused, match="cannot be opened"):
        open_target(str(link))


# -- a file target is the owner's alone ---------------------------------------------------------------


def _progress_file(path: Path, mode: int) -> None:
    path.write_text('{"progress":{"head":"sha256:' + "0" * 64 + '","tick":0}}\n', "ascii")
    path.chmod(mode)


@pytest.mark.parametrize("mode", [0o640, 0o604, 0o660, 0o666])
def test_an_existing_file_with_a_group_or_other_permission_is_refused(
    tmp_path: Path, mode: int
) -> None:
    out = tmp_path / "rows.ndjson"
    _progress_file(out, mode)
    with pytest.raises(TargetRefused, match="group or other permission"):
        open_target(str(out), clone_dir=tmp_path)


def test_an_existing_file_with_two_names_is_refused(tmp_path: Path) -> None:
    out = tmp_path / "rows.ndjson"
    _progress_file(out, 0o600)
    os.link(out, tmp_path / "second-name")
    with pytest.raises(TargetRefused, match="more than one name"):
        open_target(str(out), clone_dir=tmp_path)


def test_an_existing_file_of_another_owner_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "rows.ndjson"
    _progress_file(out, 0o600)
    monkeypatch.setattr(os, "geteuid", lambda: os.stat(out).st_uid + 1)
    with pytest.raises(TargetRefused, match="not owned by you"):
        open_target(str(out), clone_dir=tmp_path)


def test_a_new_file_is_made_owner_only_whatever_the_umask(tmp_path: Path) -> None:
    out = tmp_path / "rows.ndjson"
    before = os.umask(0)
    try:
        open_target(str(out)).close()
    finally:
        os.umask(before)
    assert stat.S_IMODE(out.stat().st_mode) == 0o600


def test_a_dangling_link_is_not_made_into_a_file(tmp_path: Path) -> None:
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "nowhere")
    with pytest.raises(TargetRefused):
        open_target(str(link))
    assert not (tmp_path / "nowhere").exists()


# -- what counts as a target that is not built --------------------------------------------------------


@pytest.mark.parametrize("spec", ["http://example.org/x", "s3://bucket/key"])
def test_only_a_scheme_form_is_a_target_that_is_not_built(spec: str) -> None:
    with pytest.raises(TargetRefused, match="is not built yet"):
        open_target(spec)


def test_a_file_name_with_a_colon_is_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    open_target("rows:today.ndjson").close()
    assert (tmp_path / "rows:today.ndjson").is_file()
