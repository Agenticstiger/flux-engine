# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Sample a FLUID contract: a few thousand rows with the shape of its ports, from its text alone.

A host (a workbench, a notebook, a CI job) asks for rows that show a contract's columns, types,
nesting, input streams and constraints, in about a second, before any profile or run exists.
:func:`sample_contract` makes them; ``fluxsim sample`` and :func:`flux_engine.engine.sample`
call it. The rows make no claim about real-world distributions, and every result says so
(:data:`SCOPE`): ``profile``, ``init``, ``plan``, ``run`` and ``verify`` remain the way to make
realistic, governed data.

The same contract text, seed, rows, options, as-of day and :data:`SAMPLE_MODE_VERSION` give the
same bytes on every platform and supported Python. The bounds a request may reach are
:data:`flux_engine.sample.bounds.BOUNDS`, published by ``self_describe()``.

The package keeps to the cold path: making a sample imports the seed tree, the canonical form
and the contract reader, and no stage, generator or sink; importing the package imports none.
"""

from __future__ import annotations

import importlib
from typing import Any

__all__ = ["BOUNDS", "SAMPLE_MODE_VERSION", "SCOPE", "published_bounds", "sample_contract"]

#: Where each public name lives. Resolved on first use (PEP 562), so ``fluxsim --help`` can
#: read the bounds without importing the seed tree and numpy with them.
_HOMES = {
    "BOUNDS": "flux_engine.sample.bounds",
    "published_bounds": "flux_engine.sample.bounds",
    "SAMPLE_MODE_VERSION": "flux_engine.sample.run",
    "SCOPE": "flux_engine.sample.run",
    "sample_contract": "flux_engine.sample.run",
}


def __getattr__(name: str) -> Any:
    home = _HOMES.get(name)
    if home is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(home), name)
    globals()[name] = value
    return value
