# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""FLUX Simulation Engine -- the runtime for FLUX bundles.

The sibling of the FLUID standard and CLI (``fluid``, ``data-product-forge``):
FLUX is the "wind tunnel" that runs a declarative simulation bundle and emits,
under a referenced FLUID contract, the exact rows that contract will see in
production.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Mapping, Tuple

# The root imports only `typing` and this hook at import time, so a process that imports a small
# part of the engine, such as a worker pool started early, loads no more than these.
from flux_engine.seam.store_reader import register_store_reader

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["__version__"]


def _read_blob(root: "Path", descriptor: Mapping[str, Any]) -> bytes:
    # The store reads files and names temporary ones; the kernel's loader reaches it only through
    # this registration, and `flux_engine.store` (which imports numpy) loads on the first read.
    # The buffer the read fills is handed on as it is: a copy of a stored table would hold it twice.
    from flux_engine.store import read_blob_buffer

    return read_blob_buffer(root, descriptor)


def _decode_table(data: bytes, shape: Tuple[int, ...]) -> Any:
    from flux_engine.store import decode_clique_table

    return decode_clique_table(data, shape)


register_store_reader(_read_blob, _decode_table)


def __getattr__(name: str) -> Any:
    # Read on first use: `importlib.metadata` costs about 30 ms to import and a worker
    # process, or any command that never prints the version, has no use for it.
    if name == "__version__":
        from importlib import metadata

        # The local keeps the name __version__: scripts/release_guard.py reads the fallback
        # literal from an assignment to that name in an except branch.
        try:
            __version__ = metadata.version("flux-sim-engine")
        except metadata.PackageNotFoundError:  # pragma: no cover - editable/dev tree
            __version__ = "0.21.0"
        globals()["__version__"] = __version__
        return __version__
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
