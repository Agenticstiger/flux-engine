# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The privacy badge of a clone (ADR 0045 section 7): one function, from recorded evidence.

Every surface shows one badge per clone, and none makes it. :func:`badge_for` reads what the
clone's genesis leaf cites: the run whose digest is leaf 0, and in that run's recorded plan whether
the Simulation pinned a profile.

* A run that pins no profile reads ``declared numbers only``: its numbers come from no records.
* A run that pins a profile reads ``unverified: no privacy receipt``: a run records no privacy
  receipt yet, so there is nothing to check. When runs record one, this function reads it from
  where they write it, and a badge is never better than what was checked.

A surface shows :attr:`~flux_engine.api.clone.CloneBadge.text` and the reason, and never computes
either.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional

from flux_engine.api.clone import CloneBadge
from flux_engine.clone.directory import CloneDirectory
from flux_engine.core.errors import FluxError

__all__ = ["badge_for"]


def _unreadable(why: str) -> CloneBadge:
    return CloneBadge("unverified: not checked", f"the run's evidence cannot be read: {why}")


def _plan_of(directory: CloneDirectory) -> Optional[Dict[str, Any]]:
    from flux_engine.stages.layout import RunLayout

    source = directory.read_source()
    state = source.get("stateDir")
    run_id = source.get("runId")
    if not isinstance(state, str) or not isinstance(run_id, str):
        return None
    layout = RunLayout.for_state_dir(Path(state), run_id)
    from flux_engine import safeio

    document = json.loads(safeio.read_text_nofollow(layout.plan_path))
    return document if isinstance(document, dict) else None


def badge_for(directory: CloneDirectory) -> CloneBadge:
    """The badge of the clone in *directory*, from the plan of the run its genesis leaf cites."""
    from flux_engine.stages.plan import PROFILE_PIN_KEY

    try:
        plan = _plan_of(directory)
    except (OSError, ValueError, FluxError):
        return _unreadable("the run's plan is not there")
    if plan is None:
        return _unreadable("the clone does not name its run")
    if PROFILE_PIN_KEY not in plan:
        return CloneBadge(
            "declared numbers only", "the bundle pins no profile: its numbers come from no records"
        )
    return CloneBadge(
        "unverified: no privacy receipt",
        "the run pins a profile and records no privacy receipt",
    )
