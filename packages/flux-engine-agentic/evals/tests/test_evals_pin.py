# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The pin tool builds addresses from the lock alone and keeps only bytes that match it."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
from typing import Dict

import pytest
from flux_agentic_evals import pin

from flux_engine_agentic import lock as locks


def _bytes_response(data: bytes):
    class _Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    return _Response(data)


def _lock(
    directory: Path, files: Dict[str, bytes], *, host: str = "https://huggingface.co/acme/tiny"
) -> Path:
    for relative, data in files.items():
        target = directory / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    entry = locks.build_entry(
        lock_directory=directory,
        paths=list(files),
        name="tiny",
        file_format="gguf",
        source_uri=host,
        revision="rev-a",
        provider="Acme",
        terms="open",
        spdx="Apache-2.0",
        licence_uri=None,
        disclosure="full",
        training_data_uri=None,
        not_trained_on_records=True,
    )
    path = directory / "flux-model-lock.json"
    locks.write_lock(path, entry, replace=False)
    for relative in files:
        (directory / relative).unlink()
    return path


def test_the_real_lock_reads_and_every_address_is_on_an_allowed_host() -> None:
    shown = pin.show()
    assert set(shown) == {"llama.cpp", "olmo-2-1b-instruct"}
    for entry in shown.values():
        for item in entry["files"]:
            host = item["url"].split("/")[2]
            assert host in pin.ALLOWED_HOSTS
            assert entry["revision"] in item["url"]
            assert len(item["sha256"]) == 64 and item["size"] > 0


def test_a_model_address_is_the_repository_the_revision_and_the_file_name(tmp_path: Path) -> None:
    lock = locks.read_lock(_lock(tmp_path, {"models/tiny.gguf": b"abc"}))
    entry = lock.models[0]
    assert (
        pin.download_url(entry, entry.files[0])
        == "https://huggingface.co/acme/tiny/resolve/rev-a/tiny.gguf"
    )


@pytest.mark.parametrize(
    "host",
    [
        "https://example.org/acme/tiny",
        "https://user:pw@huggingface.co/acme/tiny",
        "https://huggingface.co:8443/acme/tiny",
    ],
)
def test_a_source_on_another_host_or_with_a_port_or_credentials_is_refused(
    tmp_path: Path, host: str
) -> None:
    lock = locks.read_lock(_lock(tmp_path, {"models/tiny.gguf": b"abc"}, host=host))
    with pytest.raises(pin.PinError, match="not an https page"):
        pin.download_url(lock.models[0], lock.models[0].files[0])


def test_a_fetch_keeps_matching_bytes_and_a_second_fetch_downloads_nothing(tmp_path: Path) -> None:
    data = b"model bytes"
    source = tmp_path / "source"
    source.mkdir()
    lock_path = _lock(source, {"models/tiny.gguf": data})
    asked = []

    def opener(url: str):
        asked.append(url)
        return _bytes_response(data)

    target = tmp_path / "work"
    placed = pin.fetch_pinned(target, lock_path, opener)
    assert placed.models[0].name == "tiny"
    assert (target / "models" / "tiny.gguf").read_bytes() == data
    assert asked == ["https://huggingface.co/acme/tiny/resolve/rev-a/tiny.gguf"]
    pin.fetch_pinned(target, lock_path, opener)
    assert len(asked) == 1


@pytest.mark.parametrize("served", [b"other bytes!", b"short", b"model bytes and more"])
def test_bytes_that_are_not_the_locked_file_are_refused_and_left_nowhere(
    tmp_path: Path, served: bytes
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    lock_path = _lock(source, {"models/tiny.gguf": b"model bytes"})
    target = tmp_path / "work"
    with pytest.raises(pin.PinError):
        pin.fetch_pinned(target, lock_path, lambda url: _bytes_response(served))
    assert not (target / "models" / "tiny.gguf").exists()
    assert not list((target / "models").glob("*.part"))


def test_a_cached_file_that_changed_is_fetched_again(tmp_path: Path) -> None:
    data = b"model bytes"
    source = tmp_path / "source"
    source.mkdir()
    lock_path = _lock(source, {"models/tiny.gguf": data})
    target = tmp_path / "work"
    (target / "models").mkdir(parents=True)
    (target / "models" / "tiny.gguf").write_bytes(b"model bytez")
    pin.fetch_pinned(target, lock_path, lambda url: _bytes_response(data))
    assert (
        hashlib.sha256((target / "models" / "tiny.gguf").read_bytes()).hexdigest()
        == hashlib.sha256(data).hexdigest()
    )


def test_the_lock_names_the_model_by_a_digest_the_baseline_can_refer_to() -> None:
    document = json.loads(pin.LOCK_FILE.read_text(encoding="utf-8"))
    assert document["models"][0]["digest"].startswith("sha256:")


def test_the_cache_key_is_every_locked_sha256_in_order() -> None:
    document = json.loads(pin.LOCK_FILE.read_text(encoding="utf-8"))
    expected = [
        item["sha256"]
        for key in ("models", "runtimes")
        for entry in document[key]
        for item in entry["files"]
    ]
    assert pin.cache_key() == "-".join(expected)
    assert len(expected) == 2 and all(len(value) == 64 for value in expected)


def test_a_locked_name_gives_the_path_of_its_file_below_a_directory(tmp_path: Path) -> None:
    assert (
        pin.path_of("olmo-2-1b-instruct", tmp_path)
        == tmp_path / "models" / "OLMo-2-0425-1B-Instruct-Q4_K_M.gguf"
    )
    assert pin.path_of("llama.cpp", tmp_path).name.startswith("llama-b")
    with pytest.raises(pin.PinError, match="no model or runtime named"):
        pin.path_of("nothing", tmp_path)
