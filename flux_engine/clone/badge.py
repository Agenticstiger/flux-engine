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
from typing import Any, Dict, Mapping, Optional, Union

from flux_engine.api.clone import CloneBadge
from flux_engine.clone._capped import TooLarge, read_capped
from flux_engine.clone.directory import CloneDirectory, read_source_file
from flux_engine.core.errors import FluxError

__all__ = ["PLAN_LIMIT", "badge_for", "badge_of_pin"]

#: The most bytes of ``plan.json`` the badge reads. The source of a clone names the state
#: directory the plan is read from, so the read is capped like any file a clone directory points to.
PLAN_LIMIT = 16 * 1024 * 1024


def _unreadable(why: str) -> CloneBadge:
    return CloneBadge("unverified: not checked", f"the run's evidence cannot be read: {why}")


def _plan_of(source: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    from flux_engine.stages.layout import RunLayout

    state = source.get("stateDir")
    run_id = source.get("runId")
    if not isinstance(state, str) or not isinstance(run_id, str):
        return None
    layout = RunLayout.for_state_dir(Path(state), run_id)
    document = json.loads(read_capped(layout.plan_path, PLAN_LIMIT).decode("utf-8"))
    return document if isinstance(document, dict) else None


def badge_of_pin(pins_profile: bool) -> CloneBadge:
    """The badge of a run that pins a profile, or does not: the one place the two texts are made."""
    if not pins_profile:
        return CloneBadge(
            "declared numbers only", "the bundle pins no profile: its numbers come from no records"
        )
    return CloneBadge(
        "unverified: no privacy receipt",
        "the run pins a profile and records no privacy receipt",
    )


def badge_for(clone: Union[CloneDirectory, str, Path]) -> CloneBadge:
    """The badge of *clone* (an open directory, or the path of one), from the plan its genesis leaf cites.

    Given a path, only ``source.json`` is read of the clone itself. The plan is read from the
    state directory ``source.json`` names, which may be anywhere: no link is followed, no more
    than :data:`PLAN_LIMIT` bytes are read, and only the plan's profile pin is looked at. A plan
    above the cap reads ``unverified: not checked``, with that reason.
    """
    from flux_engine.stages.plan import PROFILE_PIN_KEY

    try:
        source = (
            clone.read_source() if isinstance(clone, CloneDirectory) else read_source_file(clone)
        )
        plan = _plan_of(source)
    except TooLarge:
        return _unreadable(f"the run's plan is above {PLAN_LIMIT // (1024 * 1024)} MiB")
    except (OSError, ValueError, FluxError):
        return _unreadable("the run's plan is not there")
    if plan is None:
        return _unreadable("the clone does not name its run")
    return badge_of_pin(PROFILE_PIN_KEY in plan)
