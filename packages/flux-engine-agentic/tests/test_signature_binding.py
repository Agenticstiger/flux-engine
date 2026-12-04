# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A signature is bound to the bytes the lock pins, checked with a stand-in for the library.

The stand-in stands where ``model_signing.verifying`` does and accepts whatever it is given, so
what is shown is what this package asks of a bundle after the library has said yes.
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

import lockkit
import pytest

from flux_engine.core.errors import FluxError
from flux_engine_agentic import lock as model_lock
from flux_engine_agentic import signing

pytestmark = pytest.mark.unit

ALPHA = {"models/alpha.gguf": b"alpha-weights"}


class _Config:
    def __init__(self, seen: List[Dict[str, Any]], on_verify: Any) -> None:
        self.seen = seen
        self.on_verify = on_verify

    def use_elliptic_key_verifier(self, public_key: Path) -> "_Config":
        return self

    def verify(self, target: Path, bundle: Path) -> None:
        self.seen.append({"target": target, "bundle": bundle, "bytes": bundle.read_bytes()})
        if self.on_verify is not None:
            self.on_verify()


class _Library:
    def __init__(self, on_verify: Any = None) -> None:
        self.seen: List[Dict[str, Any]] = []
        self.on_verify = on_verify

    def Config(self) -> _Config:  # noqa: N802 - the name of the library's own class
        return _Config(self.seen, self.on_verify)


def _bundle(
    resources: List[Dict[str, str]],
    *,
    method: str = "files",
    hash_type: str = "sha256",
    predicate_type: str = "https://model_signing/signature/v1.0",
) -> bytes:
    payload = {
        "_type": "https://in-toto.io/Statement/v1",
        "predicateType": predicate_type,
        "predicate": {
            "serialization": {"method": method, "hash_type": hash_type},
            "resources": resources,
        },
    }
    document = {
        "dsseEnvelope": {"payload": base64.b64encode(json.dumps(payload).encode()).decode()},
        "verificationMaterial": {},
    }
    return json.dumps(document).encode()


def _setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, library: _Library
) -> model_lock.ModelLock:
    entry = lockkit.entry(tmp_path, "alpha", ALPHA, signed=True)
    lockkit.write(tmp_path, lockkit.document(entry))
    monkeypatch.setattr(signing, "_library", lambda model: library)
    return model_lock.read_lock(tmp_path / "flux-model-lock.json")


def _write_bundle(root: Path, data: bytes) -> Path:
    path = root / "signatures" / "alpha.sig"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _resource(lock: model_lock.ModelLock, *, digest: Optional[str] = None) -> Dict[str, str]:
    return {
        "name": ".",
        "algorithm": "sha256",
        "digest": digest or lock.models[0].files[0].sha256,
    }


def _refused(lock: model_lock.ModelLock, tmp_path: Path) -> str:
    with pytest.raises(FluxError) as raised:
        signing.verify_signatures(lock, key=str(tmp_path / "k.pem"))
    assert raised.value.code.code == "FLX-4113"
    return str(raised.value)


def test_a_statement_that_matches_the_lock_passes_and_the_library_gets_a_private_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    library = _Library()
    lock = _setup(tmp_path, monkeypatch, library)
    data = _bundle([_resource(lock)])
    original = _write_bundle(tmp_path, data)
    status = signing.verify_signatures(lock, key=str(tmp_path / "k.pem"))
    assert status == {"alpha": "signature verified (key)"}
    (seen,) = library.seen
    assert seen["bytes"] == data and seen["bundle"] != original
    assert not seen["bundle"].exists()


def test_the_library_is_not_given_the_path_that_can_be_swapped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    library = _Library()
    lock = _setup(tmp_path, monkeypatch, library)
    original = _write_bundle(tmp_path, _bundle([_resource(lock)]))
    library.on_verify = lambda: original.write_bytes(b"swapped")
    assert signing.verify_signatures(lock, key=str(tmp_path / "k.pem")) == {
        "alpha": "signature verified (key)"
    }
    assert library.seen[0]["bytes"].startswith(b'{"dsseEnvelope"')
    assert os.stat(original).st_size == len(b"swapped")


def test_a_signed_digest_that_is_not_the_locked_one_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = _setup(tmp_path, monkeypatch, _Library())
    _write_bundle(tmp_path, _bundle([_resource(lock, digest="0" * 64)]))
    message = _refused(lock, tmp_path)
    assert "not the pinned bytes" in message and "model 'alpha'" in message


def test_a_shard_serialized_bundle_is_refused_with_a_clear_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = _setup(tmp_path, monkeypatch, _Library())
    shard = {"name": "alpha.gguf:0:13", "algorithm": "sha256", "digest": "0" * 64}
    _write_bundle(tmp_path, _bundle([shard], method="shards"))
    assert "file-serialized bundles with sha256 only" in _refused(lock, tmp_path)


def test_another_hash_is_refused_with_the_same_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = _setup(tmp_path, monkeypatch, _Library())
    resource = {"name": ".", "algorithm": "blake2b", "digest": "0" * 128}
    _write_bundle(tmp_path, _bundle([resource], hash_type="blake2b"))
    assert "file-serialized bundles with sha256 only" in _refused(lock, tmp_path)


def test_a_statement_that_lists_other_names_than_the_entry_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = _setup(tmp_path, monkeypatch, _Library())
    other = {"name": "other.gguf", "algorithm": "sha256", "digest": "0" * 64}
    _write_bundle(tmp_path, _bundle([_resource(lock), other]))
    assert "other files than the lock names" in _refused(lock, tmp_path)


def test_another_predicate_type_is_refused_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = _setup(tmp_path, monkeypatch, _Library())
    _write_bundle(tmp_path, _bundle([_resource(lock)], predicate_type="https://example.test/x"))
    message = _refused(lock, tmp_path)
    assert "predicateType" in message and "https://model_signing/signature/v1.0" in message


def test_a_failure_to_make_the_private_copy_is_refused_for_that_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = _setup(tmp_path, monkeypatch, _Library())
    _write_bundle(tmp_path, _bundle([_resource(lock)]))

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(signing.tempfile, "mkstemp", broken)
    message = _refused(lock, tmp_path)
    assert "model 'alpha'" in message and "No space left" in message


def test_a_reparse_point_in_the_model_directory_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = {"models/a.gguf": b"a-weights", "models/b.gguf": b"b-weights"}
    entry = lockkit.entry(tmp_path, "alpha", files, signed=True)
    lockkit.write(tmp_path, lockkit.document(entry))
    monkeypatch.setattr(signing, "_library", lambda model: _Library())
    lock = model_lock.read_lock(tmp_path / "flux-model-lock.json")
    _write_bundle(tmp_path, _bundle([]))
    monkeypatch.setattr(signing, "is_reparse_point", lambda info: True)
    message = _refused(lock, tmp_path)
    assert "holds a link" in message
