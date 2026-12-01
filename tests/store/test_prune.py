# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Pruning a store: only what the kept set cites stays, and nothing outside the store is touched."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.store import TEXT_MARKDOWN, prune_blobs, read_blob, write_blob

from .conftest import blob_path

pytestmark = pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="needs O_NOFOLLOW")


def _names(store: Path) -> "list[str]":
    return sorted(os.listdir(store / "blobs" / "sha256"))


def test_prune_keeps_what_is_cited_and_removes_the_rest(store: Path) -> None:
    beds = [write_blob(store, TEXT_MARKDOWN, f"bed {i}\n".encode()) for i in range(5)]
    kept = [beds[0], beds[3]]
    removed = prune_blobs(store, kept)
    assert removed == sorted(item.hex for item in (beds[1], beds[2], beds[4]))
    assert _names(store) == sorted(item.hex for item in kept)
    for item in kept:
        assert read_blob(store, item) == read_blob(store, item)
    index = json.loads((store / "index.json").read_text())
    assert [entry["digest"] for entry in index["manifests"]] == sorted(i.digest for i in kept)
    assert prune_blobs(store, kept) == []


def test_prune_sweeps_a_staged_name_a_link_and_a_stray_name(store: Path, tmp_path: Path) -> None:
    kept = write_blob(store, TEXT_MARKDOWN, b"compost\n")
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"keep me")
    sha = store / "blobs" / "sha256"
    (sha / ".0123456789abcdef.tmp").write_bytes(b"cut off")
    (sha / "notes").write_bytes(b"stray")
    os.symlink(outside, sha / ("ab" * 32))
    if hasattr(os, "mkfifo"):
        os.mkfifo(sha / ("cd" * 32))
    prune_blobs(store, [kept])
    assert _names(store) == [kept.hex]
    assert outside.read_bytes() == b"keep me"


def test_a_directory_in_sha256_is_refused_as_a_damaged_store(store: Path) -> None:
    kept = write_blob(store, TEXT_MARKDOWN, b"mulch\n")
    (store / "blobs" / "sha256" / ("ef" * 32)).mkdir()
    with pytest.raises(FluxError) as refused:
        prune_blobs(store, [kept])
    assert refused.value.code.code == "FLX-3802" and "directory" in refused.value.detail
    assert blob_path(store, kept).exists()


def test_a_refused_prune_removes_nothing_at_all(store: Path) -> None:
    kept = write_blob(store, TEXT_MARKDOWN, b"mulch\n")
    other = write_blob(store, TEXT_MARKDOWN, b"bark\n")
    (store / "blobs" / "sha256" / ("ff" * 32)).mkdir()
    with pytest.raises(FluxError):
        prune_blobs(store, [kept])
    assert blob_path(store, other).exists()


@pytest.mark.parametrize("where", ["root", "blobs", "sha256"])
def test_a_link_in_the_layout_is_refused_and_nothing_behind_it_is_removed(
    tmp_path: Path, where: str
) -> None:
    real = tmp_path / "real"
    kept = write_blob(real, TEXT_MARKDOWN, b"trellis\n")
    other = write_blob(real, TEXT_MARKDOWN, b"hedge\n")
    store = tmp_path / "store"
    if where == "root":
        os.symlink(real, store)
    else:
        store.mkdir()
        if where == "blobs":
            os.symlink(real / "blobs", store / "blobs")
        else:
            (store / "blobs").mkdir()
            os.symlink(real / "blobs" / "sha256", store / "blobs" / "sha256")
    with pytest.raises(FluxError) as refused:
        prune_blobs(store, [kept])
    assert refused.value.code.code == "FLX-3802"
    assert blob_path(real, other).exists()


def test_a_kept_descriptor_is_checked_before_the_store_is_touched(store: Path) -> None:
    write_blob(store, TEXT_MARKDOWN, b"seed\n")
    before = _names(store)
    with pytest.raises(FluxError) as refused:
        prune_blobs(store, [{"mediaType": TEXT_MARKDOWN, "digest": "sha256:XYZ", "size": 1}])
    assert refused.value.code.code == "FLX-3800"
    assert _names(store) == before


@pytest.mark.parametrize("made", [(), ("blobs",)])
def test_a_store_whose_layout_is_not_finished_has_nothing_to_prune(
    store: Path, made: "tuple[str, ...]"
) -> None:
    store.mkdir()
    if made:
        (store / "blobs").mkdir()
    assert prune_blobs(store, []) == []


def test_a_dry_run_checks_everything_and_removes_nothing(store: Path) -> None:
    kept = write_blob(store, TEXT_MARKDOWN, b"seed\n")
    other = write_blob(store, TEXT_MARKDOWN, b"sprout\n")
    index = (store / "index.json").read_bytes()
    assert prune_blobs(store, [kept], dry_run=True) == [other.hex]
    assert blob_path(store, other).exists() and (store / "index.json").read_bytes() == index
    (store / "blobs" / "sha256" / ("ee" * 32)).mkdir()
    with pytest.raises(FluxError):
        prune_blobs(store, [kept], dry_run=True)
