# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Large conditional weight tables go to the bundle's artefact store (ADR 0040).

A column drawn given other columns holds its weights as a nested mapping of decimal texts, one text
for each cell of the product of the given columns' classes and its own. Spelled in YAML a cell costs
80 to 110 bytes with its register entry, so a wide clique outgrows the bundle file bound. A table of
at least :data:`STORE_MIN_CELLS` cells, and whose blob fits the media type's cap, is written instead
as its axes, a scale and the descriptor of a blob in ``<bundle>/store/``: an ``int64`` array holding
each text times ``10**scale``.
:func:`flux_engine.seam.resolve.load_bundle` reads it back as the same nested mapping, so the draws
do not move.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from flux_engine.starter import StarterFile
from flux_engine.store import CLIQUE_TABLE, MEDIA_TYPES, encode_clique_table, write_blob
from flux_engine.store.weights import WEIGHT_KEYS, cells_of, flatten, shape_of

__all__ = ["STORE_MIN_CELLS", "externalise_tables", "write_scratch_files"]

#: The fewest cells a table has to go to the store. A smaller table stays in the Simulation, where a
#: person can read it.
STORE_MIN_CELLS = 1024

_STORE_DIRECTORY = "store"
_PURPOSES = {
    "oci-layout": "marks the store's directory as an image layout the standard tools read",
    "index.json": "lists the blobs of the store for the standard tools; the engine does not read it",
}
_BLOB_PURPOSE = "a conditional weight table too large for the Simulation, cited there by its digest"


def _stored(value: Any, *, binned: bool) -> Optional[Tuple[Dict[str, Any], bytes]]:
    """The stored form of *value* with its blob, or ``None`` when it is small, cannot be stored exactly or is past the media type's cap."""
    axes = shape_of(value, binned=binned)
    if axes is None or cells_of(axes) < STORE_MIN_CELLS:
        return None
    cap = MEDIA_TYPES[CLIQUE_TABLE].cap
    if cells_of(axes) * 8 > cap:
        return None
    flat = flatten(value, axes, binned=binned)
    if flat is None:
        return None
    scale, array = flat
    body = encode_clique_table(array)
    if len(body) > cap:
        return None
    return {"axes": axes, "scale": scale, "table": None}, body


def _walk(node: Any, found: List[Tuple[Dict[str, Any], bytes]]) -> Any:
    if isinstance(node, dict):
        out: Dict[str, Any] = {}
        for key, value in node.items():
            stored = _stored(value, binned=key == "binWeightsGiven") if key in WEIGHT_KEYS else None
            if stored is not None:
                found.append(stored)
                out[key] = stored[0]
            else:
                out[key] = value if key in WEIGHT_KEYS else _walk(value, found)
        return out
    if isinstance(node, list):
        return [_walk(item, found) for item in node]
    return node


def externalise_tables(
    simulation: Mapping[str, Any],
) -> Tuple[Mapping[str, Any], Tuple[StarterFile, ...]]:
    """*simulation* with each large table in its stored form, and the files of the store to write.

    The files are the store's own: ``store/oci-layout``, ``store/index.json`` and a blob for each
    table, written by the store's writer in a scratch directory and read back, so the bundle's store
    is exactly what the writer makes. A Simulation with no table to store comes back as it is, with
    no file.
    """
    found: List[Tuple[Dict[str, Any], bytes]] = []
    walked = _walk(dict(simulation), found)
    if not found:
        return simulation, ()
    files: List[StarterFile] = []
    with tempfile.TemporaryDirectory(prefix="fluxsim-store-") as scratch:
        store = Path(scratch) / _STORE_DIRECTORY
        for form, body in found:
            form["table"] = write_blob(store, CLIQUE_TABLE, body).as_document()
        for here, _, names in sorted(os.walk(store)):
            for name in sorted(names):
                path = Path(here) / name
                relative = path.relative_to(Path(scratch)).as_posix()
                purpose = _PURPOSES.get(name, _BLOB_PURPOSE)
                files.append(StarterFile(relative, purpose, path.read_bytes()))
    files.sort(key=lambda entry: entry.name)
    return walked, tuple(files)


def write_scratch_files(directory: Path, files: Sequence[StarterFile]) -> None:
    """Write *files* into *directory*, a name with a directory in it into that directory."""
    for entry in files:
        path = directory / entry.name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(entry.data)
