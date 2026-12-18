# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The reader refuses a wrong blob before it parses a byte, and never follows a link."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, List

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.store import (
    MEDIA_TYPES,
    TEXT_MARKDOWN,
    Descriptor,
    blobs,
    read_blob,
    read_blob_buffer,
    read_document,
    write_blob,
)

from .conftest import CANARY, blob_path, digest_of, document

pytestmark = pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="needs O_NOFOLLOW")


def refused(store: Path, descriptor: Descriptor, code: str = "FLX-3801") -> FluxError:
    with pytest.raises(FluxError) as caught:
        read_blob(store, descriptor)
    assert caught.value.code.code == code
    text = str(caught.value)
    assert CANARY not in text
    assert str(store) in text and descriptor.digest in text
    return caught.value


def test_a_good_blob_reads_back(store: Path, written: Descriptor) -> None:
    assert CANARY.encode() in read_blob(store, written)
    assert read_blob(store, written.as_document()) == read_blob(store, written)


def test_a_swapped_blob_is_refused(store: Path, written: Descriptor) -> None:
    other = b"x" * written.size
    blob_path(store, written).write_bytes(other)
    assert "digest" in str(refused(store, written))


def test_a_truncated_blob_is_refused_before_any_read(
    store: Path, written: Descriptor, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = blob_path(store, written)
    path.write_bytes(path.read_bytes()[:-1])
    reads: List[int] = []
    monkeypatch.setattr(blobs, "_read_chunk", lambda fd, n: reads.append(n) or b"")
    assert "size" in str(refused(store, written))
    assert reads == []


def test_an_appended_byte_is_refused_before_any_read(
    store: Path, written: Descriptor, monkeypatch: pytest.MonkeyPatch
) -> None:
    with blob_path(store, written).open("ab") as handle:
        handle.write(b"!")
    reads: List[int] = []
    monkeypatch.setattr(blobs, "_read_chunk", lambda fd, n: reads.append(n) or b"")
    refused(store, written)
    assert reads == []


def test_a_flipped_byte_is_refused(store: Path, written: Descriptor) -> None:
    path = blob_path(store, written)
    data = bytearray(path.read_bytes())
    data[0] ^= 1
    path.write_bytes(bytes(data))
    assert "digest" in str(refused(store, written))


def test_a_blob_that_grows_during_the_read_is_refused(
    store: Path, written: Descriptor, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = blob_path(store, written)
    real = os.read
    calls = {"n": 0}

    def growing(fd: int, count: int) -> bytes:
        calls["n"] += 1
        if calls["n"] == 1:
            data = real(fd, count)
            with path.open("ab") as handle:
                handle.write(b"!")
            return data
        return real(fd, count)

    monkeypatch.setattr(blobs, "_read_chunk", growing)
    assert "longer" in str(refused(store, written))


def test_a_blob_that_shrinks_during_the_read_is_refused(
    store: Path, written: Descriptor, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = os.read

    def short(fd: int, count: int) -> bytes:
        return real(fd, count)[:-3]

    monkeypatch.setattr(blobs, "_read_chunk", short)
    assert "shorter" in str(refused(store, written))


def test_a_missing_blob_is_refused(store: Path, written: Descriptor) -> None:
    blob_path(store, written).unlink()
    assert "missing" in str(refused(store, written))


def test_a_missing_store_is_refused(tmp_path: Path, written: Descriptor) -> None:
    refused(tmp_path / "elsewhere", written)


def test_a_link_at_the_root_is_refused(tmp_path: Path, store: Path, written: Descriptor) -> None:
    link = tmp_path / "link-to-store"
    link.symlink_to(store, target_is_directory=True)
    refused(link, written)


def test_the_roots_parents_may_be_links(tmp_path: Path, store: Path, written: Descriptor) -> None:
    (tmp_path / "alias").symlink_to(tmp_path, target_is_directory=True)
    assert read_blob(tmp_path / "alias" / "store", written) == read_blob(store, written)


@pytest.mark.parametrize("which", ["blobs", "sha256"])
def test_a_link_at_a_layout_directory_is_refused(
    tmp_path: Path, store: Path, written: Descriptor, which: str
) -> None:
    target = store / "blobs" if which == "blobs" else store / "blobs" / "sha256"
    elsewhere = tmp_path / "elsewhere"
    target.rename(elsewhere)
    target.symlink_to(elsewhere, target_is_directory=True)
    refused(store, written)


def test_a_link_at_the_blob_is_refused(tmp_path: Path, store: Path, written: Descriptor) -> None:
    path = blob_path(store, written)
    real = tmp_path / "real-copy"
    path.rename(real)
    path.symlink_to(real)
    refused(store, written)


def test_a_hard_link_to_a_file_outside_the_store_is_refused(
    tmp_path: Path, store: Path, written: Descriptor
) -> None:
    os.link(blob_path(store, written), tmp_path / "outside-copy")
    assert "link" in str(refused(store, written))


def test_a_fifo_in_the_blobs_place_is_refused_without_blocking(
    store: Path, written: Descriptor
) -> None:
    path = blob_path(store, written)
    path.unlink()
    os.mkfifo(path)
    assert "regular" in str(refused(store, written))


def test_a_directory_in_the_blobs_place_is_refused(store: Path, written: Descriptor) -> None:
    path = blob_path(store, written)
    path.unlink()
    path.mkdir()
    assert "regular" in str(refused(store, written))


def test_a_file_at_the_root_is_refused(tmp_path: Path, written: Descriptor) -> None:
    plain = tmp_path / "plain-file"
    plain.write_bytes(b"x")
    refused(plain, written)


def test_every_descriptor_is_checked_before_a_directory_is_opened(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the store was touched")

    monkeypatch.setattr(os, "open", forbidden)
    with pytest.raises(FluxError) as caught:
        read_blob(store, document(b"x", urls=[]))
    assert caught.value.code.code == "FLX-3800"


@pytest.mark.parametrize("media_type", sorted(MEDIA_TYPES))
def test_a_size_over_the_media_types_cap_is_refused_before_the_store_is_opened(
    tmp_path: Path, media_type: str
) -> None:
    over = {
        "mediaType": media_type,
        "digest": digest_of(b"x"),
        "size": MEDIA_TYPES[media_type].cap + 1,
    }
    with pytest.raises(FluxError) as caught:
        read_blob(tmp_path / "no-such-store", over)
    assert caught.value.code.code == "FLX-3800"


def test_the_bytes_handed_on_are_the_bytes_hashed(
    store: Path, written: Descriptor, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = blob_path(store, written)
    original = path.read_bytes()
    real = os.read
    state = {"done": False}

    def swap_after(fd: int, count: int) -> bytes:
        data = real(fd, count)
        if data and not state["done"]:
            state["done"] = True
            replacement = path.with_name("replacement")
            replacement.write_bytes(b"y" * len(original))
            os.replace(replacement, path)
        return data

    monkeypatch.setattr(blobs, "_read_chunk", swap_after)
    assert read_blob(store, written) == original


def test_an_empty_blob_reads_back(store: Path) -> None:
    descriptor = write_blob(store, TEXT_MARKDOWN, b"")
    assert read_blob(store, descriptor) == b""


def test_a_blob_larger_than_one_chunk_reads_back(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(blobs, "CHUNK_BYTES", 7)
    data = b"abcdefghij" * 5
    descriptor = write_blob(store, TEXT_MARKDOWN, data)
    assert read_blob(store, descriptor) == data


def test_the_media_reader_refusal_names_the_store_and_digest(store: Path) -> None:
    data = b"caf\xc3\xa9 \x07 " + CANARY.encode()
    descriptor = write_blob(store, TEXT_MARKDOWN, data)
    with pytest.raises(FluxError) as caught:
        read_document(store, descriptor)
    assert caught.value.code.code == "FLX-3803"
    assert str(store) in str(caught.value) and descriptor.digest in str(caught.value)
    assert CANARY not in str(caught.value)


def test_a_document_reads_through_its_media_reader(store: Path) -> None:
    descriptor = write_blob(store, TEXT_MARKDOWN, b"# Herbs\n\nbasil\tmint\r\n")
    assert read_document(store, descriptor) == "# Herbs\n\nbasil\tmint\r\n"
    assert descriptor.digest == digest_of(b"# Herbs\n\nbasil\tmint\r\n")


def test_without_o_nofollow_each_name_is_checked_by_path(
    tmp_path: Path, store: Path, written: Descriptor, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(blobs, "_RELATIVE", False)
    assert read_blob(store, written)
    link = tmp_path / "link-to-store"
    link.symlink_to(store, target_is_directory=True)
    refused(link, written)
    path = blob_path(store, written)
    real = tmp_path / "real-copy"
    path.rename(real)
    path.symlink_to(real)
    refused(store, written)


def test_an_os_error_while_reading_is_a_refusal(
    store: Path, written: Descriptor, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing(descriptor: int, count: int) -> bytes:
        raise OSError(5, "input/output error")

    monkeypatch.setattr(blobs, "_read_chunk", failing)
    error = refused(store, written)
    assert "the blob cannot be read" in str(error)


def test_a_blob_is_read_into_one_buffer_and_held_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A model-sized read does not build a list of pieces and then a joined copy of them."""
    import tracemalloc

    from flux_engine.store import MODEL_WEIGHTS

    size = 8 * 1024 * 1024
    store = tmp_path / "models"
    descriptor = write_blob(store, MODEL_WEIGHTS, os.urandom(size))
    tracemalloc.start()
    try:
        data = read_blob_buffer(store, descriptor)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert isinstance(data, bytearray) and len(data) == size
    assert peak < size + 3 * blobs.CHUNK_BYTES
    assert bytes(data) == read_blob(store, descriptor)


def test_a_store_path_with_a_control_character_is_quoted_in_the_refusal(tmp_path: Path) -> None:
    store = tmp_path / "bad\nname"
    with pytest.raises(FluxError) as caught:
        read_blob(store, {"mediaType": TEXT_MARKDOWN, "digest": "sha256:" + "0" * 64, "size": 1})
    assert "\n" not in str(caught.value).split("blob")[0]
    assert "\\n" in str(caught.value)
