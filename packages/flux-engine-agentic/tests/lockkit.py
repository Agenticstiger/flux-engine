# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A model lock on disk for the tests: files below a directory and a lock that names them."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

from flux_engine_agentic.lock import files_digest

SCHEMA_URL = "https://agenticstiger.github.io/flux/engine/spec/model-lock/1-0-0/FluxModelLock.json"


def entry(
    root: Path,
    name: str,
    files: Mapping[str, bytes],
    *,
    terms: str = "open",
    disclosure: str = "full",
    signed: bool = False,
) -> Dict[str, Any]:
    """A model entry for *files* (path to content), written below *root*."""
    listed = []
    for path in sorted(files):
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(files[path])
        listed.append(
            {
                "path": path,
                "sha256": hashlib.sha256(files[path]).hexdigest(),
                "size": len(files[path]),
            }
        )
    licence: Dict[str, Any] = (
        {"terms": "open", "spdx": "Apache-2.0", "name": "Apache License 2.0"}
        if terms == "open"
        else {
            "terms": "custom",
            "name": "Example Community Licence",
            "uri": "https://example.org/licence",
        }
    )
    model: Dict[str, Any] = {
        "name": name,
        "digest": files_digest(listed),
        "format": "gguf" if len(listed) == 1 else "safetensors",
        "files": listed,
        "source": {"uri": "https://example.org/models/" + name, "revision": None},
        "provider": "Example Publisher",
        "licence": licence,
        "trainingData": {"disclosure": disclosure, "trainedOnRecords": False},
    }
    if signed:
        model["signature"] = {"bundle": f"signatures/{name}.sig", "method": "key"}
    return model


def document(*models: Mapping[str, Any]) -> Dict[str, Any]:
    return {"_schemaURL": SCHEMA_URL, "formatVersion": "1-0-0", "models": [dict(m) for m in models]}


def write(root: Path, doc: Mapping[str, Any], name: str = "flux-model-lock.json") -> Path:
    path = root / name
    path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    return path


def one_model_lock(root: Path, *, content: bytes = b"weights-one") -> Dict[str, Any]:
    """A lock of one model, "alpha", of one file, written below *root*."""
    doc = document(entry(root, "alpha", {"models/alpha.gguf": content}))
    write(root, doc)
    return doc


def copy_of(doc: Mapping[str, Any]) -> Dict[str, Any]:
    return copy.deepcopy(dict(doc))


def restate(model: Dict[str, Any], digest: Optional[str] = None) -> None:
    """Set a model's digest to the one of its files (or *digest*), after a test changed them."""
    model["digest"] = digest or files_digest(model["files"])
