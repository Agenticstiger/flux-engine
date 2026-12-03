# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The built-in demo world of a living clone (ADR 0045 section 3): a lending library.

Its branches, the members' memberships (a history whose plan changes and which ends), their loans
and the changes to each membership as events. The Simulation declares a ``continuation`` block
and pins no profile, so the world runs with no data, no model, no network and no container, and
every number in it is declared in the bundle.

The bundle lives in ``flux_engine/clone/demo/bundle/`` as package data and is read through
:mod:`importlib.resources`, as the starter project is (:mod:`flux_engine.starter`), and copied
byte for byte: its digests are taken over its bytes. ``tests/clone/test_try.py`` pins its genesis
run digest and its head after ten ticks, so a change here moves them on purpose.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, Tuple, Union

from flux_engine.starter import StarterFile, packaged_files, write_project

__all__ = ["DEMO_G_MS", "DEMO_PURPOSES", "demo_files", "save_demo"]

_PACKAGE = "flux_engine.clone.demo"

#: G of the demo world, the day before the end of its recorded history (2025-12-31 UTC), in
#: milliseconds since the epoch. It is known without a run, so a request that stops a clone at or
#: before it is refused before one; a test holds it equal to the G a run of the demo has.
DEMO_G_MS = 1_767_139_200_000

#: One line per file of the demo bundle, in the order a reader meets them. A test holds this
#: equal to the files shipped.
DEMO_PURPOSES: Dict[str, str] = {
    "simulation.flux.yml": (
        "the run: its window, the membership history, its events and how it goes on past its end"
    ),
    "library.fluid.yml": "the FLUID contract: branches, memberships, loans and membership changes",
    "world.flux.yml": "the population the Simulation runs over",
    "persona.flux.yml": "a kind of member",
}


def demo_files() -> Tuple[StarterFile, ...]:
    """Every file of the demo bundle, in the order of :data:`DEMO_PURPOSES`."""
    return packaged_files(_PACKAGE, DEMO_PURPOSES)


def save_demo(directory: Union[str, Path]) -> Tuple[str, ...]:
    """Write the demo bundle into *directory*, which must not exist or be empty; the names written.

    It is :func:`flux_engine.starter.write_project`, so the directory is checked, nothing is
    overwritten, and a failed write removes what it made, as ``fluxsim init`` does.
    """
    return write_project(Path(directory), demo_files)
