# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Rewrite one stored tick of a clone so that the directory still agrees with itself."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Callable, Dict

from flux_engine.clone.leaf import StreamTick, tick_leaf
from flux_engine.core.canonical import canonical_bytes
from tests.clone._recorded import EVENTS


def stream_file(root: Path, tick: int) -> Path:
    return root / "segments" / "streams" / EVENTS / f"{tick:012d}.ndjson"


def restamp(root: Path, tick: int, data: bytes) -> None:
    """Write *data* as tick *tick*'s stream file and bring the manifest, the leaf and the leaf line along.

    The directory is then self-consistent: its own record check passes, and only a regeneration
    from the bundle can tell the tick is not the one the bundle gives.
    """
    stream_file(root, tick).write_bytes(data)
    _rewrite(
        root,
        tick,
        lambda manifest: manifest["streams"].__setitem__(EVENTS, StreamTick.of(data).as_document()),
    )


def restamp_entries(root: Path, tick: int, entries: str) -> None:
    """Set tick *tick*'s segment manifest ``entries`` and bring the leaf and the leaf line along."""
    _rewrite(root, tick, lambda manifest: manifest.__setitem__("entries", entries))


def _rewrite(root: Path, tick: int, change: Callable[[Dict[str, Any]], object]) -> None:
    manifest_path = root / "segments" / f"{tick:012d}.manifest.json"
    manifest = json.loads(manifest_path.read_text("utf-8"))
    change(manifest)
    leaf = tick_leaf(
        tick,
        {
            name: StreamTick(part["digest"], part["rows"])
            for name, part in manifest["streams"].items()
        },
        manifest["entries"],
    )
    manifest["leaf"] = "sha256:" + hashlib.sha256(leaf).hexdigest()
    manifest_path.write_bytes(canonical_bytes(manifest))
    lines = (root / "leaves.ndjson").read_bytes().splitlines(keepends=True)
    lines[tick] = leaf + b"\n"
    (root / "leaves.ndjson").write_bytes(b"".join(lines))
