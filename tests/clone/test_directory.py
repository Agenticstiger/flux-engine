# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The clone directory: layout, commit order, repair, the single writer and what it refuses."""

from __future__ import annotations

import errno
import json
import os
import stat
import tracemalloc
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

import pytest

from flux_engine import safeio
from flux_engine.clone import leaf, tree
from flux_engine.clone.directory import CloneDirectory, CloneDirectoryError, new_manifest
from flux_engine.core.errors import FluxError, get

DIGEST = "sha256:" + "cd" * 32


def make_manifest() -> Dict[str, object]:
    return new_manifest(
        clone=DIGEST,
        plan_digest=DIGEST,
        g_ms=1_700_000_000_000,
        tick_ms=86_400_000,
        input_digest=DIGEST,
        genesis=DIGEST,
        kernel="0.2.0",
        streams=["events", "members"],
    )


SOURCE: Dict[str, object] = {
    "bundle": "/b",
    "stateDir": None,
    "runId": "de72fa4b22711c52",
    "simulationId": None,
    "zone": None,
    "reach": None,
}


def make(
    path: Path, manifest: Optional[Mapping[str, object]] = None, source: object = SOURCE
) -> CloneDirectory:
    return CloneDirectory.create(path, manifest or make_manifest(), source)  # type: ignore[arg-type]


def tick_parts(k: int) -> Dict[str, bytes]:
    return {
        "events": b"".join(b'{"k":%d,"i":%d}\n' % (k, i) for i in range(k)),
        "members": b"",
    }


def tick_leaf_for(k: int, parts: Dict[str, bytes]) -> bytes:
    return leaf.tick_leaf(k, {name: leaf.StreamTick.of(data) for name, data in parts.items()})


def commit(directory: CloneDirectory, k: int) -> None:
    parts = tick_parts(k)
    directory.write_tick(k, parts, tick_leaf_for(k, parts))


def test_create_and_open_round_trip(tmp_path: Path) -> None:
    manifest = make_manifest()
    created = make(tmp_path / "clone", manifest)
    created.close()
    reader = CloneDirectory.open(tmp_path / "clone")
    assert reader.manifest == manifest
    assert reader.committed_tick() == 0
    assert reader.leaves() == [leaf.genesis_leaf(DIGEST)]
    assert not reader.is_writer


def test_create_refuses_a_non_empty_directory(tmp_path: Path) -> None:
    (tmp_path / "x").write_bytes(b"1")
    with pytest.raises(CloneDirectoryError):
        make(tmp_path)


def test_a_directory_that_cannot_be_used_is_flx_3408(tmp_path: Path) -> None:
    """Non-empty, a held lock and a link are each the one coded refusal, and still a ValueError."""
    (tmp_path / "x").write_bytes(b"1")
    with pytest.raises(CloneDirectoryError) as full:
        make(tmp_path)
    assert full.value.code.code == "FLX-3408" and isinstance(full.value, ValueError)
    assert full.value.detail in str(full.value) and "not empty" in full.value.detail

    first = make(tmp_path / "c")
    with pytest.raises(FluxError) as held:
        CloneDirectory.open(tmp_path / "c", writer=True)
    assert held.value.code.code == "FLX-3408"
    first.close()


def test_ticks_one_to_three_and_the_head(tmp_path: Path) -> None:
    with make(tmp_path / "c") as directory:
        for k in (1, 2, 3):
            commit(directory, k)
        expected = "sha256:" + tree.root(directory.leaves()).hex()
        assert directory.head() == expected
        assert directory.committed_tick() == 3
        assert directory.check() == expected
    reader = CloneDirectory.open(tmp_path / "c")
    assert reader.committed_tick() == 3
    assert reader.head() == expected
    assert reader.check() == expected
    assert reader.segment_manifest(2)["streams"]["events"].rows == 2


def test_a_tick_out_of_order_is_refused(tmp_path: Path) -> None:
    with make(tmp_path / "c") as directory:
        parts = tick_parts(2)
        with pytest.raises(CloneDirectoryError, match="out of order"):
            directory.write_tick(2, parts, tick_leaf_for(2, parts))
        commit(directory, 1)
        parts = tick_parts(1)
        with pytest.raises(CloneDirectoryError, match="out of order"):
            directory.write_tick(1, parts, tick_leaf_for(1, parts))


def test_a_leaf_that_misstates_the_bytes_is_refused(tmp_path: Path) -> None:
    with make(tmp_path / "c") as directory:
        parts = tick_parts(1)
        wrong = tick_leaf_for(1, {**parts, "events": b"other\n"})
        with pytest.raises(CloneDirectoryError):
            directory.write_tick(1, parts, wrong)
        assert directory.committed_tick() == 0


def test_a_second_writer_is_refused(tmp_path: Path) -> None:
    first = make(tmp_path / "c")
    with pytest.raises(CloneDirectoryError, match="another writer"):
        CloneDirectory.open(tmp_path / "c", writer=True)
    first.close()
    CloneDirectory.open(tmp_path / "c", writer=True).close()


def test_a_reader_cannot_write(tmp_path: Path) -> None:
    make(tmp_path / "c").close()
    reader = CloneDirectory.open(tmp_path / "c")
    parts = tick_parts(1)
    with pytest.raises(CloneDirectoryError, match="reader"):
        reader.write_tick(1, parts, tick_leaf_for(1, parts))


def test_a_crash_before_the_manifest_is_repaired(tmp_path: Path) -> None:
    root = tmp_path / "c"
    with make(root) as directory:
        commit(directory, 1)
        commit(directory, 2)
        head_through_two = directory.head()
    # Tick 3: stream files and the leaf line, no manifest, plus a torn half line and a staged file.
    parts = tick_parts(3)
    for name, data in parts.items():
        (root / "segments" / "streams" / name / f"{3:012d}.ndjson").write_bytes(data)
    (root / "segments" / "streams" / "events" / ".x-1.tmp").write_bytes(b"x")
    with open(root / "leaves.ndjson", "ab") as stream:
        stream.write(tick_leaf_for(3, parts) + b"\n" + b'{"torn')
    # A reader sees the committed ticks only.
    assert CloneDirectory.open(root).head() == head_through_two
    with CloneDirectory.open(root, writer=True) as writer:
        assert writer.head() == head_through_two
        assert writer.committed_tick() == 2
        assert not (root / "segments" / "streams" / "events" / f"{3:012d}.ndjson").exists()
        assert not (root / "segments" / "streams" / "events" / ".x-1.tmp").exists()
        assert writer.check() == head_through_two
        commit(writer, 3)
        assert writer.check() != head_through_two


def test_a_crash_between_the_manifest_and_the_leaf_is_repaired(tmp_path: Path) -> None:
    root = tmp_path / "c"
    with make(root) as directory:
        commit(directory, 1)
        commit(directory, 2)
        full_head = directory.head()
    lines = (root / "leaves.ndjson").read_bytes().split(b"\n")
    (root / "leaves.ndjson").write_bytes(b"\n".join(lines[:2]) + b"\n")  # genesis and tick 1
    before = (root / "leaves.ndjson").read_bytes()
    reader = CloneDirectory.open(root)  # rebuilt in memory, same head as the writer's
    assert reader.head() == full_head
    assert (root / "leaves.ndjson").read_bytes() == before
    with CloneDirectory.open(root, writer=True) as writer:
        assert writer.head() == full_head
        assert writer.check() == full_head


@pytest.mark.skipif(os.name != "posix", reason="links and pipes are checked on POSIX")
def test_a_symlink_in_segments_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "c"
    with make(root) as directory:
        commit(directory, 1)
    target = tmp_path / "elsewhere"
    target.write_bytes(b"")
    os.symlink(target, root / "segments" / "streams" / "events" / f"{2:012d}.ndjson")
    with pytest.raises(Exception, match="link"):
        CloneDirectory.open(root)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs mkfifo")
def test_a_fifo_in_segments_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "c"
    with make(root) as directory:
        commit(directory, 1)  # the stream folder exists once a tick has committed
    os.mkfifo(root / "segments" / "streams" / "events" / "pipe")
    with pytest.raises(CloneDirectoryError, match="not a plain file"):
        CloneDirectory.open(root)


def test_a_changed_segment_byte_is_detected(tmp_path: Path) -> None:
    root = tmp_path / "c"
    with make(root) as directory:
        commit(directory, 1)
        commit(directory, 2)
    path = root / "segments" / "streams" / "events" / f"{2:012d}.ndjson"
    data = bytearray(path.read_bytes())
    data[3] ^= 0x01
    path.write_bytes(bytes(data))
    with pytest.raises(CloneDirectoryError, match="does not match"):
        CloneDirectory.open(root).check()


def test_an_oversized_file_is_refused_before_it_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "c"
    with make(root) as directory:
        commit(directory, 1)
    monkeypatch.setattr("flux_engine.clone.directory.MAX_FILE_BYTES", 10)
    with pytest.raises(CloneDirectoryError, match="above"):
        CloneDirectory.open(root)


def test_two_creates_differ_in_identity_not_in_head(tmp_path: Path) -> None:
    heads, ids = [], []
    for name in ("a", "b"):
        with make(tmp_path / name) as directory:
            for k in (1, 2):
                commit(directory, k)
            heads.append(directory.head())
            ids.append(directory.clone_id)
    assert ids[0] != ids[1]
    assert heads[0] == heads[1]
    assert ids[0] not in b"".join(CloneDirectory.open(tmp_path / "a").leaves()).decode()


def test_a_forged_clone_id_is_refused(tmp_path: Path) -> None:
    manifest = make_manifest()
    manifest["cloneId"] = DIGEST
    with pytest.raises(CloneDirectoryError, match="preimage"):
        make(tmp_path / "c", manifest)


def test_an_expose_id_cannot_leave_the_directory() -> None:
    with pytest.raises(CloneDirectoryError):
        new_manifest(
            clone=DIGEST,
            plan_digest=DIGEST,
            g_ms=0,
            tick_ms=1,
            input_digest=DIGEST,
            genesis=DIGEST,
            kernel="0.2.0",
            streams=["../x"],
        )


# -- the stream namespace, links, readers, the leaves file, the lock, check and source.json ----


def manifest_for(*streams: str) -> Dict[str, object]:
    return new_manifest(
        clone=DIGEST,
        plan_digest=DIGEST,
        g_ms=0,
        tick_ms=1,
        input_digest=DIGEST,
        genesis=DIGEST,
        kernel="0.2.0",
        streams=list(streams),
    )


def commit_all(directory: CloneDirectory, k: int, names: "list[str]") -> None:
    parts = {name: b'{"a":1}\n' for name in names}
    directory.write_tick(k, parts, tick_leaf_for(k, parts))


def test_a_stream_named_like_a_tick_manifest_is_stored_safely(tmp_path: Path) -> None:
    name = "000000000002.manifest.json"
    root = tmp_path / "c"
    with make(root, manifest_for(name, "events")) as directory:
        for k in (1, 2, 3):
            commit_all(directory, k, [name, "events"])
        head = directory.check()
    assert (root / "segments" / "streams" / name / f"{3:012d}.ndjson").is_file()
    assert (root / "segments" / f"{2:012d}.manifest.json").is_file()
    reader = CloneDirectory.open(root)
    assert reader.committed_tick() == 3 and reader.check() == head


def test_two_streams_equal_once_case_is_folded_are_refused() -> None:
    with pytest.raises(CloneDirectoryError, match="case"):
        manifest_for("Orders", "orders")


@pytest.mark.parametrize("name", ["a\nb", "a\x1bb", ".hidden", "a b", "a/b", "", "é", "x."])
def test_an_expose_id_is_an_identifier(name: str) -> None:
    with pytest.raises(CloneDirectoryError):
        manifest_for(name)


@pytest.mark.skipif(os.name != "posix", reason="links are checked on POSIX")
def test_a_stream_directory_swapped_for_a_link_between_ticks_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "c"
    outside = tmp_path / "outside"
    outside.mkdir()
    with make(root) as directory:
        commit(directory, 1)
        streams = root / "segments" / "streams"
        (streams / "events").rename(tmp_path / "moved")
        os.symlink(outside, streams / "events")
        with pytest.raises(CloneDirectoryError) as refused:
            commit(directory, 2)
        assert refused.value.code.code == "FLX-3408"
    assert list(outside.iterdir()) == []
    assert not (root / "segments" / f"{2:012d}.manifest.json").exists()


@pytest.mark.skipif(os.name != "posix", reason="links are checked on POSIX")
def test_segments_swapped_for_a_link_between_ticks_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "c"
    outside = tmp_path / "outside"
    outside.mkdir()
    with make(root) as directory:
        commit(directory, 1)
        (root / "segments").rename(tmp_path / "moved")
        os.symlink(outside, root / "segments")
        with pytest.raises(CloneDirectoryError):
            commit(directory, 2)
    assert list(outside.iterdir()) == []


def test_a_reader_rebuilds_a_missing_tail_leaf_and_writes_nothing(tmp_path: Path) -> None:
    root = tmp_path / "c"
    with make(root) as directory:
        for k in (1, 2, 3):
            commit(directory, k)
        full = directory.head()
    lines = (root / "leaves.ndjson").read_bytes().split(b"\n")
    (root / "leaves.ndjson").write_bytes(b"\n".join(lines[:2]) + b"\n")
    before = (root / "leaves.ndjson").read_bytes()
    reader = CloneDirectory.open(root)
    assert reader.head() == full and reader.committed_tick() == 3
    assert reader.check() == full
    assert (root / "leaves.ndjson").read_bytes() == before
    with CloneDirectory.open(root, writer=True) as writer:
        assert writer.head() == full


def test_the_audit_skips_a_staged_file_renamed_while_it_walks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "c"
    with make(root) as directory:
        commit(directory, 1)
    (root / "segments" / ".000000000002.manifest.json-0123456789abcdef.tmp").write_bytes(b"x")
    real = os.lstat

    def lstat(path: object, *args: object, **kwargs: object) -> os.stat_result:
        if str(path).endswith(".tmp"):
            raise FileNotFoundError(path)
        return real(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "lstat", lstat)
    assert CloneDirectory.open(root).committed_tick() == 1


def test_a_long_clone_opens_beyond_the_old_whole_file_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "c"
    with make(root) as directory:
        for k in range(1, 9):
            commit(directory, k)
        head = directory.head()
    assert (root / "leaves.ndjson").stat().st_size > 1500
    monkeypatch.setattr("flux_engine.clone.directory.MAX_FILE_BYTES", 1500)
    with CloneDirectory.open(root, writer=True) as again:
        assert again.committed_tick() == 8 and again.head() == head


def test_one_leaf_line_above_its_cap_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "c"
    with make(root) as directory:
        commit(directory, 1)
    monkeypatch.setattr("flux_engine.clone.directory._MAX_LINE_BYTES", 50)
    with pytest.raises(CloneDirectoryError, match="line of leaves.ndjson"):
        CloneDirectory.open(root)


@pytest.mark.parametrize(
    "name", [".clone.json-0123456789abcdef.tmp", ".source.json-0123456789abcdef.tmp"]
)
def test_a_staged_file_in_the_root_is_swept_by_a_writer(tmp_path: Path, name: str) -> None:
    root = tmp_path / "c"
    make(root).close()
    (root / name).write_bytes(b"{")
    assert CloneDirectory.open(root).check()  # a reader's check is not refused over it
    with CloneDirectory.open(root, writer=True) as writer:
        assert not (root / name).exists()
        commit(writer, 1)
        assert writer.check() == writer.head()


def test_another_lock_failure_is_not_another_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fcntl

    root = tmp_path / "c"
    make(root).close()

    def enolck(*_args: object) -> None:
        raise OSError(errno.ENOLCK, "no locks")

    monkeypatch.setattr(fcntl, "flock", enolck)
    with pytest.raises(CloneDirectoryError, match=r"cannot be locked \(ENOLCK\)") as refused:
        CloneDirectory.open(root, writer=True)
    assert refused.value.code.code == "FLX-3408"


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs a non-root POSIX user")
def test_an_unreadable_directory_is_flx_3408_not_a_permission_error(tmp_path: Path) -> None:
    root = tmp_path / "c"
    make(root).close()
    root.chmod(0o300)
    try:
        with pytest.raises(CloneDirectoryError, match=r"cannot be locked \(EACCES\)"):
            CloneDirectory.open(root, writer=True)
    finally:
        root.chmod(0o700)


def test_a_second_create_is_refused_by_the_lock_not_the_emptiness(tmp_path: Path) -> None:
    first = make(tmp_path / "c")
    with pytest.raises(CloneDirectoryError, match="another writer"):
        make(tmp_path / "c")
    first.close()
    with pytest.raises(CloneDirectoryError, match="not empty"):
        make(tmp_path / "c")


def test_check_refuses_a_missing_segments_directory(tmp_path: Path) -> None:
    root = tmp_path / "c"
    make(root).close()
    reader = CloneDirectory.open(root)
    (root / "segments" / "streams").rmdir()
    (root / "segments").rmdir()
    with pytest.raises(CloneDirectoryError, match="segments/ is missing"):
        reader.check()


def test_check_refuses_a_stray_file_in_a_stream_directory(tmp_path: Path) -> None:
    root = tmp_path / "c"
    with make(root) as directory:
        commit(directory, 1)
        (root / "segments" / "streams" / "events" / "stray.txt").write_bytes(b"x")
        with pytest.raises(CloneDirectoryError, match="stray.txt"):
            directory.check()


def test_check_refuses_a_stray_stream_directory_and_a_stray_lock_file(tmp_path: Path) -> None:
    root = tmp_path / "c"
    with make(root) as directory:
        commit(directory, 1)
        (root / "segments" / "streams" / "other").mkdir()
        with pytest.raises(CloneDirectoryError, match="other"):
            directory.check()
        (root / "segments" / "streams" / "other").rmdir()
        (root / ".lock").write_bytes(b"")
        with pytest.raises(CloneDirectoryError, match=r"\.lock"):
            directory.check()


@pytest.mark.skipif(os.name != "posix", reason="a sparse file needs POSIX")
def test_check_hashes_a_stream_file_in_chunks(tmp_path: Path) -> None:
    root = tmp_path / "c"
    with make(root) as directory:
        commit(directory, 1)
        path = root / "segments" / "streams" / "events" / f"{1:012d}.ndjson"
        with open(path, "r+b") as handle:
            handle.truncate(160 * 1024 * 1024)  # sparse: no disk, but a whole read is 160 MiB
        tracemalloc.start()
        try:
            with pytest.raises(CloneDirectoryError):
                directory.check()
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
    assert peak < 32 * 1024 * 1024


def test_source_is_written_before_clone_json_and_read_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "c"
    order = []
    real = safeio.write_bytes_atomic

    def spy(path: object, data: bytes) -> Path:
        order.append(Path(str(path)).name)
        return real(path, data)  # type: ignore[arg-type]

    monkeypatch.setattr(safeio, "write_bytes_atomic", spy)
    source = dict(SOURCE, reach={"until": "5", "emit": "events", "column": "at"})
    make(root, source=source).close()
    assert order.index("source.json") < order.index("clone.json") == len(order) - 1
    assert CloneDirectory.open(root).read_source() == source


def test_a_clone_without_source_json_is_refused_naming_the_file(tmp_path: Path) -> None:
    root = tmp_path / "c"
    make(root).close()
    (root / "source.json").unlink()
    with pytest.raises(CloneDirectoryError, match="source.json is missing") as refused:
        CloneDirectory.open(root)
    assert refused.value.code.code == "FLX-3408"


@pytest.mark.parametrize(
    "bad",
    [
        {"bundle": "/b"},
        {**SOURCE, "extra": 1},
        {**SOURCE, "bundle": 3},
        {**SOURCE, "runId": "ABC"},
        {**SOURCE, "stateDir": 1},
        {**SOURCE, "zone": []},
        {**SOURCE, "simulationId": {}},
        {**SOURCE, "reach": "x"},
        {**SOURCE, "reach": {"until": "1", "emit": "e"}},
        {**SOURCE, "reach": {"until": 1, "emit": "e", "column": "c"}},
        [],
    ],
)
def test_a_source_that_is_not_the_closed_shape_is_refused(tmp_path: Path, bad: object) -> None:
    with pytest.raises(CloneDirectoryError):
        make(tmp_path / "c", source=bad)
    root = tmp_path / "d"
    make(root).close()
    (root / "source.json").write_text(json.dumps(bad))
    with pytest.raises(CloneDirectoryError):
        CloneDirectory.open(root)


def test_source_json_is_read_through_the_size_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "c"
    make(root).close()
    (root / "source.json").write_bytes(b" " * 2000 + b"{}")
    monkeypatch.setattr("flux_engine.clone.directory.MAX_FILE_BYTES", 1000)
    with pytest.raises(CloneDirectoryError, match="above"):
        CloneDirectory.open(root)


# -- a create that fails leaves the directory as it was ----------------------------------------


def _listing(path: Path) -> "list[str]":
    return sorted(str(p.relative_to(path)) for p in path.rglob("*"))


def test_a_source_that_cannot_be_encoded_leaves_no_directory_and_a_retry_works(
    tmp_path: Path,
) -> None:
    bad = dict(SOURCE, bundle="/x\udcff")
    root = tmp_path / "c"
    with pytest.raises(CloneDirectoryError) as refused:
        make(root, source=bad)
    assert refused.value.code.code == "FLX-3408"
    assert not root.exists()
    make(root).close()
    assert CloneDirectory.open(root).committed_tick() == 0

    empty = tmp_path / "e"
    empty.mkdir()
    with pytest.raises(CloneDirectoryError):
        make(empty, source=bad)
    assert empty.is_dir() and _listing(empty) == []
    make(empty).close()


@pytest.mark.parametrize("pre_existing", [False, True])
def test_a_failure_after_leaves_ndjson_is_written_removes_what_create_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pre_existing: bool
) -> None:
    root = tmp_path / "c"
    if pre_existing:
        root.mkdir()
    real = safeio.write_bytes_atomic

    def fail_on_source(path: object, data: bytes) -> Path:
        if Path(str(path)).name == "source.json":
            raise OSError(errno.EIO, "boom")
        return real(path, data)  # type: ignore[arg-type]

    monkeypatch.setattr(safeio, "write_bytes_atomic", fail_on_source)
    with pytest.raises(CloneDirectoryError) as refused:
        make(root)
    assert refused.value.code.code == "FLX-3408" and "EIO" in refused.value.detail
    assert root.is_dir() == pre_existing
    if pre_existing:
        assert _listing(root) == []
    monkeypatch.undo()
    make(root).close()
    assert CloneDirectory.open(root).check()


def test_a_refused_non_empty_directory_is_left_untouched(tmp_path: Path) -> None:
    (tmp_path / "keep").write_bytes(b"1")
    with pytest.raises(CloneDirectoryError):
        make(tmp_path)
    assert _listing(tmp_path) == ["keep"] and (tmp_path / "keep").read_bytes() == b"1"


def test_create_requires_a_source() -> None:
    with pytest.raises(TypeError):
        CloneDirectory.create("x", make_manifest())  # type: ignore[call-arg]


def test_a_directory_without_clone_json_says_it_is_not_a_clone_or_not_finished(
    tmp_path: Path,
) -> None:
    (tmp_path / "half").mkdir()
    with pytest.raises(CloneDirectoryError) as refused:
        CloneDirectory.open(tmp_path / "half")
    assert refused.value.code.code == "FLX-3408"
    assert "not a clone" in refused.value.detail and "did not finish" in refused.value.detail
    assert "can be removed" in refused.value.detail


# -- an OSError from the directory's own I/O is FLX-3408 ---------------------------------------


def test_enospc_at_fsync_while_appending_a_leaf_is_flx_3408(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make(tmp_path / "c") as directory:

        def full(_: int) -> None:
            raise OSError(errno.ENOSPC, "No space left on device")

        monkeypatch.setattr(os, "fsync", full)
        parts = tick_parts(1)
        with pytest.raises(CloneDirectoryError) as refused:
            directory.write_tick(1, parts, tick_leaf_for(1, parts))
        assert refused.value.code.code == "FLX-3408" and "ENOSPC" in refused.value.detail


def test_a_ticks_manifest_and_a_checkpoint_receipt_are_flushed_to_the_drive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The manifest commits a tick and the receipt commits a checkpoint: each is flushed through the
    # drive's own cache, which on macOS takes F_FULLFSYNC, and so is the directory that holds its
    # rename. The stream files before the manifest take the same flush along; the leaf line after
    # it is plain, as repair writes it back from the manifest.
    with make(tmp_path / "c") as directory:
        real = safeio.sync_file
        asked: "list[bool]" = []

        def sync_file(descriptor: int, *, to_drive: bool = False) -> None:
            asked.append(to_drive)
            real(descriptor, to_drive=to_drive)

        monkeypatch.setattr(safeio, "sync_file", sync_file)
        commit(directory, 1)
        assert asked.count(True) == 2 and asked[-1] is False  # the manifest and its directory
        asked.clear()
        directory.write_receipt(b"{}\n")
        assert asked == [True, True]  # the staged receipt, then its directory


# -- a segment manifest names the clone's streams ----------------------------------------------


def test_a_segment_manifest_with_other_stream_names_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "c"
    with make(root) as directory:
        commit(directory, 1)
    other = {"events": leaf.StreamTick.of(b""), "zzz": leaf.StreamTick.of(b"")}
    forged = leaf.tick_leaf(1, other)
    from flux_engine.clone import directory as directory_mod

    (root / "segments" / "000000000001.manifest.json").write_bytes(
        directory_mod._segment_manifest_bytes(1, other, forged) + b"\n"
    )
    lines = (root / "leaves.ndjson").read_bytes().split(b"\n")
    (root / "leaves.ndjson").write_bytes(lines[0] + b"\n")  # the leaf line is rebuilt from it
    with pytest.raises(CloneDirectoryError, match="streams"):
        CloneDirectory.open(root)
    with pytest.raises(CloneDirectoryError, match="streams"):
        CloneDirectory.open(root, writer=True)


# -- a reader's check beside a live writer -----------------------------------------------------


def test_a_reader_check_tolerates_the_next_ticks_stream_files_a_writer_check_does_not(
    tmp_path: Path,
) -> None:
    root = tmp_path / "c"
    with make(root) as writer:
        commit(writer, 1)
        for name in ("events", "members"):
            (root / "segments" / "streams" / name / f"{2:012d}.ndjson").write_bytes(b"")
        reader = CloneDirectory.open(root)
        assert reader.check() == reader.head()
        with pytest.raises(CloneDirectoryError, match="not part of the committed record"):
            writer.check()
        (root / "segments" / "streams" / "events" / f"{3:012d}.ndjson").write_bytes(b"")
        with pytest.raises(CloneDirectoryError, match="not part of the committed record"):
            reader.check()


def test_a_reader_check_tolerates_a_tick_a_writer_committed_after_the_reader_loaded(
    tmp_path: Path,
) -> None:
    root = tmp_path / "c"
    with make(root) as writer:
        commit(writer, 1)
        reader = CloneDirectory.open(root)
        commit(writer, 2)
        for name in ("events", "members"):
            (root / "segments" / "streams" / name / f"{3:012d}.ndjson").write_bytes(b"")
        assert reader.committed_tick() == 1
        assert reader.check() == reader.head()
        (root / "segments" / "streams" / "events" / f"{4:012d}.ndjson").write_bytes(b"")
        with pytest.raises(CloneDirectoryError, match="not part of the committed record"):
            reader.check()


def test_a_stream_file_that_does_not_end_in_a_line_feed_is_named_as_such(tmp_path: Path) -> None:
    root = tmp_path / "c"
    with make(root) as directory:
        commit(directory, 1)
    path = root / "segments" / "streams" / "events" / f"{1:012d}.ndjson"
    os.chmod(path, 0o600)
    path.write_bytes(path.read_bytes() + b"x")
    with pytest.raises(CloneDirectoryError) as refused:
        CloneDirectory.open(root).check()
    assert "do not end in a line feed" in refused.value.detail


def test_a_handle_whose_write_failed_takes_no_further_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "c"
    with make(root) as directory:
        real = safeio.write_bytes_atomic

        def fail_on_manifest(path: object, data: bytes, **kwargs: bool) -> Path:
            if str(path).endswith(".manifest.json"):
                raise OSError(errno.EIO, "boom")
            return real(path, data, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(safeio, "write_bytes_atomic", fail_on_manifest)
        with pytest.raises(CloneDirectoryError, match="EIO"):
            commit(directory, 1)
        monkeypatch.undo()
        with pytest.raises(CloneDirectoryError, match="open the clone again"):
            commit(directory, 1)
    with CloneDirectory.open(root, writer=True) as again:
        commit(again, 1)
        assert again.check() == again.head()


@pytest.mark.skipif(os.name != "posix", reason="links are checked on POSIX")
def test_a_create_refused_after_making_its_directories_leaves_none_of_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "a" / "b" / "c"
    real = safeio.require_real_directory

    def made_then_refused(path: object, *, create: bool = False) -> Path:
        real(path, create=create)  # type: ignore[arg-type]
        raise FluxError(get("FLX-2118"), "a link was planted at the path")

    monkeypatch.setattr(safeio, "require_real_directory", made_then_refused)
    with pytest.raises(CloneDirectoryError):
        make(root)
    assert _listing(tmp_path) == []


# -- who may use the directory ------------------------------------------------------------------------


def test_a_clone_directory_is_made_owner_only_whatever_the_umask(tmp_path: Path) -> None:
    import stat

    before = os.umask(0)
    try:
        make(tmp_path / "clone").close()
    finally:
        os.umask(before)
    assert stat.S_IMODE((tmp_path / "clone").stat().st_mode) == 0o700


@pytest.mark.parametrize("mode", [0o770, 0o707, 0o777])
def test_create_refuses_an_existing_directory_others_can_write_to(
    tmp_path: Path, mode: int
) -> None:
    where = tmp_path / "shared"
    where.mkdir()
    (where / "kept.txt").write_text("held")
    where.chmod(mode)
    with pytest.raises(CloneDirectoryError, match="group or other"):
        make(where)
    assert os.listdir(where) == ["kept.txt"]


@pytest.mark.parametrize("mode", [0o755, 0o770, 0o777])
def test_create_takes_an_empty_directory_its_user_owns_and_makes_it_owner_only(
    tmp_path: Path, mode: int
) -> None:
    import stat

    where = tmp_path / "ready"
    where.mkdir()
    where.chmod(mode)
    make(where).close()
    assert stat.S_IMODE(where.stat().st_mode) == 0o700


def test_create_refuses_an_existing_directory_another_user_owns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    where = tmp_path / "theirs"
    where.mkdir()
    monkeypatch.setattr(os, "geteuid", lambda: where.stat().st_uid + 1)
    with pytest.raises(CloneDirectoryError, match="not owned by you"):
        make(where)
    assert os.listdir(where) == []


# -- the lock-free reader of a watcher -----------------------------------------------------------------


def test_the_watchers_head_through_a_tick_is_the_head_the_directory_had_then(
    tmp_path: Path,
) -> None:
    from flux_engine.clone.directory import committed_head_through

    heads = {}
    with make(tmp_path / "c") as directory:
        heads[0] = directory.head()
        for k in (1, 2, 3):
            commit(directory, k)
            heads[k] = directory.head()
    for tick, head in heads.items():
        assert committed_head_through(tmp_path / "c", tick) == head


def test_the_watchers_head_is_none_while_a_ticks_leaf_is_not_yet_written(tmp_path: Path) -> None:
    from flux_engine.clone.directory import committed_head_through

    with make(tmp_path / "c") as directory:
        for k in (1, 2, 3):
            commit(directory, k)
    leaves = tmp_path / "c" / "leaves.ndjson"
    lines = leaves.read_bytes().splitlines(keepends=True)
    leaves.write_bytes(b"".join(lines[:-1]))
    # The manifest of tick 3 is committed before its leaf line: until that line is there, the
    # watcher has no head through tick 3, rather than the head through tick 2.
    assert committed_head_through(tmp_path / "c", 3) is None
    assert committed_head_through(tmp_path / "c", 2) is not None


def test_the_watchers_reader_refuses_a_segments_directory_that_is_a_link(tmp_path: Path) -> None:
    import shutil

    from flux_engine.clone.directory import committed_tick_from

    with make(tmp_path / "c") as directory:
        commit(directory, 1)
    elsewhere = tmp_path / "elsewhere"
    shutil.move(str(tmp_path / "c" / "segments"), str(elsewhere))
    os.symlink(elsewhere, tmp_path / "c" / "segments")
    with pytest.raises(CloneDirectoryError):
        committed_tick_from(tmp_path / "c", 0)


def test_a_failed_create_leaves_a_folder_another_user_made_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.clone import directory as directory_module

    real = directory_module.make_private_folder

    def racing(path: Path) -> bool:
        if path == tmp_path / "a":
            os.mkdir(path, 0o700)
        return real(path)

    def broken(root: Path, *, made: bool) -> None:
        raise CloneDirectoryError("the directory cannot be used")

    monkeypatch.setattr(directory_module, "make_private_folder", racing)
    monkeypatch.setattr(directory_module, "_make_private", broken)
    with pytest.raises(CloneDirectoryError, match="cannot be used"):
        make(tmp_path / "a" / "b" / "clone")
    assert (tmp_path / "a").is_dir()
    assert not (tmp_path / "a" / "b").exists()


def test_a_private_folder_is_not_made_private_through_a_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.clone.directory import make_private_folder

    aside = tmp_path / "aside"
    aside.mkdir()
    aside.chmod(0o500)
    real = os.mkdir

    def swapped(path: Any, *args: Any, **kwargs: Any) -> None:
        real(path, *args, **kwargs)
        os.rmdir(path)
        os.symlink(aside, path)

    monkeypatch.setattr(os, "mkdir", swapped)
    with pytest.raises(OSError):
        make_private_folder(tmp_path / "folder")
    monkeypatch.undo()
    assert os.lstat(aside).st_mode & 0o777 == 0o500


def test_a_target_under_a_second_spelling_of_the_base_is_inside_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A volume that does not tell cases apart names one folder twice; its identity decides, not its name."""
    from flux_engine.clone import directory as directory_module

    base = tmp_path / "held"
    base.mkdir()
    alias = tmp_path / "alias"
    alias.mkdir()
    spelled = alias.resolve()
    real = os.stat

    def stat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        return real(base if Path(path) == spelled else path, *args, **kwargs)

    monkeypatch.setattr(directory_module.os, "stat", stat)
    assert directory_module.is_same_or_inside(alias / "out", base)
    assert directory_module.is_same_or_inside(alias, base)
    assert not directory_module.is_same_or_inside(tmp_path / "elsewhere" / "out", base)


def test_the_final_flush_of_a_bulk_writer_holds_a_descriptor_that_can_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Windows flushes a handle it can write to, and refuses one it can only read.
    fcntl = pytest.importorskip("fcntl")

    seen: "list[int]" = []

    def sync_file(descriptor: int, *, to_drive: bool = False) -> None:
        if stat.S_ISREG(
            os.fstat(descriptor).st_mode
        ):  # a folder is flushed read-only; a file is not
            seen.append(fcntl.fcntl(descriptor, fcntl.F_GETFL) & os.O_ACCMODE)

    with make(tmp_path / "c") as directory:
        commit(directory, 1)
        monkeypatch.setattr(safeio, "sync_file", sync_file)
        directory.flush_to_drive()
    assert seen and all(mode != os.O_RDONLY for mode in seen)
