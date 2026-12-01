# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Helpers shared by the store tests."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Dict

import pytest

from flux_engine.store import TEXT_MARKDOWN, Descriptor, write_blob

CANARY = "ROSEBED-CANARY-7731"


def digest_of(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def document(data: bytes, media_type: str = TEXT_MARKDOWN, **extra: Any) -> Dict[str, Any]:
    doc: Dict[str, Any] = {"mediaType": media_type, "digest": digest_of(data), "size": len(data)}
    doc.update(extra)
    return doc


@pytest.fixture
def store(tmp_path: Path) -> Path:
    return tmp_path / "store"


@pytest.fixture
def written(store: Path) -> Descriptor:
    """A store holding one text blob about a garden."""
    return write_blob(store, TEXT_MARKDOWN, f"Tomatoes ripen in August. {CANARY}\n".encode())


def blob_path(store: Path, descriptor: Descriptor) -> Path:
    return store / "blobs" / "sha256" / descriptor.hex
