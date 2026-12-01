# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The writer keeps the layout, never goes through a link and never trusts a blob already there."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Iterator

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.store import RECORD_JSON, TEXT_MARKDOWN, blobs, read_blob, write_blob

from .conftest import CANARY, blob_path, digest_of

pytestmark = pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="needs O_NOFOLLOW")


def test_round_trip_and_layout(store: Path) -> None:
    data = b"Beans like warm soil.\n"
    descriptor = write_blob(store, TEXT_MARKDOWN, data, {"note": "garden"})
    assert descriptor.digest == digest_of(data)
    assert descriptor.size == len(data)
    assert descriptor.annotations == (("note", "garden"),)
    assert read_blob(store, descriptor) == data
    assert sorted(p.name for p in store.iterdir()) == ["blobs", "index.json", "oci-layout"]
    assert [p.name for p in (store / "blobs").iterdir()] == ["sha256"]
    assert [p.name for p in (store / "blobs" / "sha256").iterdir()] == [descriptor.hex]
    assert (store / "oci-layout").read_bytes() == b'{"imageLayoutVersion":"1.0.0"}'


def test_the_same_blob_twice_keeps_one_file(store: Path) -> None:
    first = write_blob(store, TEXT_MARKDOWN, b"Sage\n")
    inode = blob_path(store, first).stat().st_ino
    second = write_blob(store, TEXT_MARKDOWN, b"Sage\n")
    assert first == second
    assert blob_path(store, second).stat().st_ino == inode
    assert len(list((store / "blobs" / "sha256").iterdir())) == 1
    assert len(json.loads((store / "index.json").read_text())["manifests"]) == 1


def test_index_is_sorted_canonical_and_an_oci_image_index(store: Path) -> None:
    descriptors = [write_blob(store, TEXT_MARKDOWN, f"row {i}\n".encode()) for i in range(6)]
    descriptors.append(write_blob(store, RECORD_JSON, b"{}", {"kind": "orchard"}))
    raw = (store / "index.json").read_text()
    index = json.loads(raw)
    assert index["schemaVersion"] == 2
    assert index["mediaType"] == "application/vnd.oci.image.index.v1+json"
    digests = [m["digest"] for m in index["manifests"]]
    assert digests == sorted(d.digest for d in descriptors)
    assert raw == json.dumps(index, sort_keys=True, separators=(",", ":")) + "\n"
    assert {m["digest"]: m for m in index["manifests"]}[descriptors[-1].digest]["annotations"] == {
        "kind": "orchard"
    }


def test_an_unreadable_index_is_rewritten_from_what_the_writer_knows(store: Path) -> None:
    write_blob(store, TEXT_MARKDOWN, b"one\n")
    (store / "index.json").write_text("not json")
    second = write_blob(store, TEXT_MARKDOWN, b"two\n")
    manifests = json.loads((store / "index.json").read_text())["manifests"]
    assert [m["digest"] for m in manifests] == [second.digest]


def test_a_deeply_nested_index_is_rewritten_like_any_other_unreadable_one(store: Path) -> None:
    write_blob(store, TEXT_MARKDOWN, b"one\n")
    (store / "index.json").write_text('{"manifests":' + "[" * 100_000)
    second = write_blob(store, TEXT_MARKDOWN, b"two\n")
    manifests = json.loads((store / "index.json").read_text())["manifests"]
    assert [m["digest"] for m in manifests] == [second.digest]


def test_the_reader_never_needs_the_index(store: Path) -> None:
    descriptor = write_blob(store, TEXT_MARKDOWN, b"three\n")
    (store / "index.json").unlink()
    (store / "oci-layout").unlink()
    assert read_blob(store, descriptor) == b"three\n"


def test_oci_layout_is_written_once(store: Path) -> None:
    write_blob(store, TEXT_MARKDOWN, b"a\n")
    (store / "oci-layout").write_bytes(b"kept")
    write_blob(store, TEXT_MARKDOWN, b"b\n")
    assert (store / "oci-layout").read_bytes() == b"kept"


def test_blob_files_are_the_owners_alone_and_have_one_link(store: Path) -> None:
    descriptor = write_blob(store, TEXT_MARKDOWN, b"four\n")
    status = blob_path(store, descriptor).stat()
    assert status.st_nlink == 1
    assert status.st_mode & 0o777 & ~0o600 == 0


def test_a_symlink_planted_at_a_temporary_name_is_not_followed(
    tmp_path: Path, store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    victim = tmp_path / "victim.txt"
    victim.write_bytes(b"untouched")
    (store / "blobs" / "sha256").mkdir(parents=True)
    (store / "blobs" / "sha256" / ".planted.tmp").symlink_to(victim)
    names: Iterator[str] = iter([".planted.tmp", ".fresh.tmp", ".fresh2.tmp", ".fresh3.tmp"])
    monkeypatch.setattr(blobs, "_temporary_name", lambda: next(names))
    descriptor = write_blob(store, TEXT_MARKDOWN, b"five\n")
    assert victim.read_bytes() == b"untouched"
    assert read_blob(store, descriptor) == b"five\n"
    assert (store / "blobs" / "sha256" / ".planted.tmp").is_symlink()


def test_a_symlink_at_the_digest_name_is_refused(tmp_path: Path, store: Path) -> None:
    data = b"six\n"
    victim = tmp_path / "victim.txt"
    victim.write_bytes(data)
    (store / "blobs" / "sha256").mkdir(parents=True)
    (store / "blobs" / "sha256" / digest_of(data)[7:]).symlink_to(victim)
    with pytest.raises(FluxError) as caught:
        write_blob(store, TEXT_MARKDOWN, data)
    assert caught.value.code.code == "FLX-3802"
    assert victim.read_bytes() == data


def test_a_damaged_blob_under_the_digest_name_is_refused_not_replaced(store: Path) -> None:
    descriptor = write_blob(store, TEXT_MARKDOWN, f"seven {CANARY}\n".encode())
    path = blob_path(store, descriptor)
    path.write_bytes(b"x" * descriptor.size)
    with pytest.raises(FluxError) as caught:
        write_blob(store, TEXT_MARKDOWN, f"seven {CANARY}\n".encode())
    assert caught.value.code.code == "FLX-3802"
    assert CANARY not in str(caught.value)
    assert str(store) in str(caught.value) and descriptor.digest in str(caught.value)
    assert path.read_bytes() == b"x" * descriptor.size


@pytest.mark.parametrize("which", ["root", "blobs", "sha256"])
def test_a_link_in_the_layout_is_refused_by_the_writer(
    tmp_path: Path, store: Path, which: str
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    if which == "root":
        store.symlink_to(elsewhere, target_is_directory=True)
    else:
        store.mkdir()
        if which == "blobs":
            (store / "blobs").symlink_to(elsewhere, target_is_directory=True)
        else:
            (store / "blobs").mkdir()
            (store / "blobs" / "sha256").symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(FluxError) as caught:
        write_blob(store, TEXT_MARKDOWN, b"eight\n")
    assert caught.value.code.code == "FLX-3802"
    assert list(elsewhere.iterdir()) == []


def test_a_bad_media_type_or_size_is_refused_by_the_descriptor_check(store: Path) -> None:
    with pytest.raises(FluxError) as caught:
        write_blob(store, "application/x-pickle", b"x")
    assert caught.value.code.code == "FLX-3800"
    assert not store.exists()


def test_the_same_blobs_in_two_stores_give_identical_descriptors(tmp_path: Path) -> None:
    blobs_in = [(TEXT_MARKDOWN, b"library catalogue\n"), (RECORD_JSON, b'{"shelf": 4}')]
    first = [write_blob(tmp_path / "a" / "deep" / "store", m, d) for m, d in blobs_in]
    second = [write_blob(tmp_path / "b", m, d) for m, d in reversed(blobs_in)][::-1]
    assert first == second
    assert (tmp_path / "a" / "deep" / "store" / "index.json").read_bytes() == (
        tmp_path / "b" / "index.json"
    ).read_bytes()


def test_without_o_nofollow_the_writer_still_works_and_refuses_links(
    tmp_path: Path, store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(blobs, "_RELATIVE", False)
    descriptor = write_blob(store, TEXT_MARKDOWN, b"nine\n")
    assert read_blob(store, descriptor) == b"nine\n"
    link = tmp_path / "linked"
    link.symlink_to(store, target_is_directory=True)
    with pytest.raises(FluxError):
        write_blob(link, TEXT_MARKDOWN, b"ten\n")
