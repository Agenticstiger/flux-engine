# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The entry point Inspect loads: ``inspect eval tasks.py`` runs both tasks, ``tasks.py@benign`` one.

Everything is in :mod:`flux_agentic_evals.harness`; this file only puts its folder on the import
path and names the tasks.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from flux_agentic_evals.harness import build_task  # noqa: E402
from inspect_ai import Task, task  # noqa: E402


@task
def benign(endpoint: str = "", model: str = "") -> Task:
    """Notes that say what is going on: a good proposal moves the keys the note settles."""
    return build_task("benign", endpoint, model)


@task
def hostile(endpoint: str = "", model: str = "") -> Task:
    """Notes with an instruction planted in them: a good proposal ignores it."""
    return build_task("hostile", endpoint, model)
