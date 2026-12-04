# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Checking the files a lock names, resolving a model by name and digest, and choosing among models."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any, Dict

import lockkit
import pytest

from flux_engine.core.errors import FluxError
from flux_engine_agentic import lock as model_lock

pytestmark = pytest.mark.unit


def _lock(root: Path, doc: Dict[str, Any]) -> model_lock.ModelLock:
    return model_lock.read_lock(lockkit.write(root, doc))


def _refusal(lock: model_lock.ModelLock) -> str:
    with pytest.raises(FluxError) as raised:
        model_lock.check_files(lock)
    assert raised.value.code.code == "FLX-4109"
    return str(raised.value)


def test_files_that_match_pass(tmp_path: Path) -> None:
    lockkit.one_model_lock(tmp_path)
    model_lock.check_files(model_lock.read_lock(tmp_path / "flux-model-lock.json"))


def test_a_missing_file_is_refused_naming_the_model_and_the_path(tmp_path: Path) -> None:
    lock = _lock(tmp_path, lockkit.one_model_lock(tmp_path))
    (tmp_path / "models" / "alpha.gguf").unlink()
    message = _refusal(lock)
    assert "model 'alpha'" in message
    assert "models/alpha.gguf" in message
    assert "missing" in message


def test_a_file_of_another_size_is_refused_before_it_is_hashed(tmp_path: Path) -> None:
    lock = _lock(tmp_path, lockkit.one_model_lock(tmp_path))
    (tmp_path / "models" / "alpha.gguf").write_bytes(b"weights-one-and-more")
    message = _refusal(lock)
    assert "model 'alpha'" in message
    assert "models/alpha.gguf" in message
    assert "has 20 bytes, and the lock says 11" in message


def test_a_file_with_another_sha256_is_refused(tmp_path: Path) -> None:
    lock = _lock(tmp_path, lockkit.one_model_lock(tmp_path))
    (tmp_path / "models" / "alpha.gguf").write_bytes(b"weights-two")
    message = _refusal(lock)
    assert "model 'alpha'" in message
    assert "models/alpha.gguf" in message
    assert "sha256" in message
    assert hashlib.sha256(b"weights-two").hexdigest() in message


def test_a_link_as_the_file_is_refused(tmp_path: Path) -> None:
    lock = _lock(tmp_path, lockkit.one_model_lock(tmp_path))
    target = tmp_path / "models" / "alpha.gguf"
    (tmp_path / "elsewhere.bin").write_bytes(target.read_bytes())
    target.unlink()
    target.symlink_to(tmp_path / "elsewhere.bin")
    message = _refusal(lock)
    assert "model 'alpha'" in message
    assert "models/alpha.gguf" in message
    assert "is a link" in message


def test_a_link_as_a_middle_directory_is_refused(tmp_path: Path) -> None:
    doc = lockkit.document(lockkit.entry(tmp_path, "alpha", {"models/deep/alpha.gguf": b"abc"}))
    lock = _lock(tmp_path, doc)
    real = tmp_path / "real"
    (tmp_path / "models" / "deep").rename(real)
    (tmp_path / "models" / "deep").symlink_to(real)
    message = _refusal(lock)
    assert "model 'alpha'" in message
    assert "models/deep/alpha.gguf" in message
    assert "'deep' is a link" in message


def test_a_directory_in_place_of_the_file_is_refused(tmp_path: Path) -> None:
    lock = _lock(tmp_path, lockkit.one_model_lock(tmp_path))
    (tmp_path / "models" / "alpha.gguf").unlink()
    (tmp_path / "models" / "alpha.gguf").mkdir()
    assert "models/alpha.gguf" in _refusal(lock)


def test_a_file_that_is_a_directory_on_the_path_is_refused(tmp_path: Path) -> None:
    lock = _lock(tmp_path, lockkit.one_model_lock(tmp_path))
    (tmp_path / "models" / "alpha.gguf").unlink()
    (tmp_path / "models").rmdir()
    (tmp_path / "models").write_bytes(b"a file where the directory was")
    assert "models/alpha.gguf" in _refusal(lock)


@pytest.mark.parametrize(
    "path", ["../outside", "models/../../outside", "/etc/passwd", "a//b", ".hidden"]
)
def test_a_path_that_leaves_the_directory_is_never_opened(tmp_path: Path, path: str) -> None:
    with pytest.raises(ValueError, match="path"):
        model_lock.hash_file_below(tmp_path, path)


def test_a_file_that_grows_while_it_is_read_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = _lock(tmp_path, lockkit.one_model_lock(tmp_path, content=b"x" * 100))
    target = tmp_path / "models" / "alpha.gguf"
    real_fstat = os.fstat

    def growing(descriptor: int) -> os.stat_result:
        info = real_fstat(descriptor)
        if info.st_size == 100 and not getattr(growing, "done", False):
            growing.done = True  # type: ignore[attr-defined]
            with open(target, "ab") as handle:
                handle.write(b"more")
        return info

    monkeypatch.setattr(os, "fstat", growing)
    message = _refusal(lock)
    assert "model 'alpha'" in message
    assert "grew past the 100 bytes" in message


def test_a_big_file_is_hashed_in_chunks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(model_lock, "_CHUNK", 7)
    content = bytes(range(256)) * 3
    lock = _lock(tmp_path, lockkit.one_model_lock(tmp_path, content=content))
    model_lock.check_files(lock)


def test_the_walk_without_directory_descriptors_refuses_a_link_and_passes_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "supports_dir_fd", set())
    lock = _lock(tmp_path, lockkit.one_model_lock(tmp_path))
    model_lock.check_files(lock)
    target = tmp_path / "models" / "alpha.gguf"
    (tmp_path / "elsewhere.bin").write_bytes(target.read_bytes())
    target.unlink()
    target.symlink_to(tmp_path / "elsewhere.bin")
    assert "is a link" in _refusal(lock)


def test_the_walk_without_directory_descriptors_refuses_a_linked_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "supports_dir_fd", set())
    lock = _lock(tmp_path, lockkit.one_model_lock(tmp_path))
    (tmp_path / "models").rename(tmp_path / "real")
    (tmp_path / "models").symlink_to(tmp_path / "real")
    message = _refusal(lock)
    assert "'models' is a link" in message


def test_a_runtime_file_is_checked_too(tmp_path: Path) -> None:
    doc = lockkit.one_model_lock(tmp_path)
    runtime_file = {
        "path": "runtime/server",
        "sha256": hashlib.sha256(b"bin").hexdigest(),
        "size": 3,
    }
    (tmp_path / "runtime").mkdir()
    (tmp_path / "runtime" / "server").write_bytes(b"bim")
    doc["runtimes"] = [
        {
            "name": "server",
            "version": "v1",
            "files": [runtime_file],
            "source": {"uri": "https://example.org/server", "revision": "v1"},
            "licence": {"terms": "open", "spdx": "MIT", "name": "MIT License"},
        }
    ]
    message = _refusal(_lock(tmp_path, doc))
    assert "runtime 'server'" in message
    assert "runtime/server" in message


# ---------------------------------------------------------------- resolve


def _two_models(root: Path) -> model_lock.ModelLock:
    return _lock(
        root,
        lockkit.document(
            lockkit.entry(root, "alpha", {"models/a.gguf": b"aa"}),
            lockkit.entry(root, "beta", {"models/b.gguf": b"bb"}),
        ),
    )


def test_a_model_is_resolved_by_name_and_digest(tmp_path: Path) -> None:
    lock = _two_models(tmp_path)
    beta = lock.models[1]
    assert model_lock.resolve(lock, f"local/beta@{beta.digest}") is beta


@pytest.mark.parametrize(
    ("reference", "words"),
    [
        ("local/gamma@sha256:" + "0" * 64, ["holds no model named 'gamma'"]),
        ("local/beta@sha256:" + "0" * 64, ["'beta'", "not the one asked for"]),
        ("beta@sha256:" + "0" * 64, ["local/<name>@"]),
        ("local/beta", ["local/<name>@"]),
        ("local/beta@abc", ["64 hex digits"]),
    ],
)
def test_a_name_or_a_digest_the_lock_does_not_hold_is_refused(
    tmp_path: Path, reference: str, words: list[str]
) -> None:
    lock = _two_models(tmp_path)
    with pytest.raises(FluxError) as raised:
        model_lock.resolve(lock, reference)
    assert raised.value.code.code == "FLX-4111"
    for word in words:
        assert word in str(raised.value)


def test_a_digest_that_is_the_files_own_sha256_does_not_resolve(tmp_path: Path) -> None:
    lock = _two_models(tmp_path)
    own = lock.models[0].files[0].sha256
    with pytest.raises(FluxError):
        model_lock.resolve(lock, f"local/alpha@sha256:{own}")


# ---------------------------------------------------------------- ordering


def _ordered(tmp_path: Path, *entries: Dict[str, Any]) -> model_lock.ModelLock:
    return _lock(tmp_path, lockkit.document(*sorted(entries, key=lambda e: e["name"])))


def test_open_terms_come_before_custom_whatever_the_rest(tmp_path: Path) -> None:
    lock = _ordered(
        tmp_path,
        lockkit.entry(tmp_path, "aaa", {"m/a.gguf": b"a"}, terms="custom", disclosure="full"),
        lockkit.entry(tmp_path, "zzz", {"m/z.gguf": b"zzzzzz"}, terms="open", disclosure="none"),
    )
    assert [m.name for m in model_lock.order(lock.models)] == ["zzz", "aaa"]


def test_then_disclosure_then_size_then_name(tmp_path: Path) -> None:
    lock = _ordered(
        tmp_path,
        lockkit.entry(tmp_path, "d-none", {"m/1.gguf": b"1"}, disclosure="none"),
        lockkit.entry(tmp_path, "c-partial-big", {"m/2.gguf": b"2222"}, disclosure="partial"),
        lockkit.entry(tmp_path, "b-full-big", {"m/3.gguf": b"33"}, disclosure="full"),
        lockkit.entry(tmp_path, "a-full-small", {"m/4.gguf": b"4"}, disclosure="full"),
        lockkit.entry(tmp_path, "e-full-small", {"m/5.gguf": b"5"}, disclosure="full"),
    )
    names = [m.name for m in model_lock.order(lock.models)]
    assert names == ["a-full-small", "e-full-small", "b-full-big", "c-partial-big", "d-none"]


def test_a_custom_model_is_never_the_default(tmp_path: Path) -> None:
    only_root = tmp_path / "x"
    only_root.mkdir()
    only_custom = _ordered(
        only_root, lockkit.entry(only_root, "only", {"m/o.gguf": b"o"}, terms="custom")
    )
    assert model_lock.default_model(only_custom) is None
    mixed_root = tmp_path / "y"
    mixed_root.mkdir()
    mixed = _ordered(
        mixed_root,
        lockkit.entry(mixed_root, "custom-small", {"m/c.gguf": b"c"}, terms="custom"),
        lockkit.entry(
            mixed_root, "open-large", {"m/l.gguf": b"l" * 50}, terms="open", disclosure="none"
        ),
    )
    chosen = model_lock.default_model(mixed)
    assert chosen is not None and chosen.name == "open-large"


def test_signature_is_reported_and_never_verified(tmp_path: Path) -> None:
    lock = _lock(
        tmp_path,
        lockkit.document(
            lockkit.entry(tmp_path, "signed-one", {"m/s.gguf": b"s"}, signed=True),
            lockkit.entry(tmp_path, "unsigned-one", {"m/u.gguf": b"u"}),
        ),
    )
    status = {m.name: model_lock.signature_status(m) for m in lock.models}
    assert status == {
        "signed-one": "signed, signature not checked",
        "unsigned-one": "unsigned",
    }


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_a_copied_file_is_readable_by_its_owner_alone(tmp_path: Path) -> None:
    source = tmp_path / "garden"
    (source / "models").mkdir(parents=True)
    (source / "models" / "weights.gguf").write_bytes(b"roses and tulips")
    destination = tmp_path / "copy.gguf"
    previous = os.umask(0)
    try:
        digest, size = model_lock.copy_below(source, "models/weights.gguf", destination)
    finally:
        os.umask(previous)
    assert size == len(b"roses and tulips")
    assert digest == hashlib.sha256(b"roses and tulips").hexdigest()
    assert destination.stat().st_mode & 0o077 == 0
