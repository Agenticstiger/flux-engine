# Copyright 2026 Agentics Transformation Limited
# SPDX-License-Identifier: Apache-2.0

"""The Docs workflow under a merge queue.

A merge queue waits for the checks it requires on its own ref, and a workflow that does not
run on ``merge_group`` never reports them, so the queue stalls. The pull request's run already
checked the pages, so a merge group passes at once under the same check name, as it does in
changelog.yml. The weekly link check stays off the queue.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import yaml

_WORKFLOW = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "docs.yml"
_MERGE_GROUP = "github.event_name == 'merge_group'"
_NOT_MERGE_GROUP = "github.event_name != 'merge_group'"


def _workflow() -> Dict[Any, Any]:
    doc = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(doc, dict)
    return doc


def test_the_workflow_runs_on_a_merge_group_as_well_as_on_a_pull_request() -> None:
    doc = _workflow()
    triggers = doc.get("on", doc.get(True))
    assert isinstance(triggers, dict)
    assert triggers["merge_group"] == {"types": ["checks_requested"]}
    assert "pull_request" in triggers and "push" in triggers


def test_the_required_check_passes_a_merge_group_without_running_the_checks() -> None:
    job = _workflow()["jobs"]["checks"]
    assert job["name"] == "Prose, structure, links and citation"
    steps = job["steps"]
    passing = [step for step in steps if step.get("if") == _MERGE_GROUP]
    assert len(passing) == 1 and "run" in passing[0], steps
    others = [step for step in steps if step is not passing[0]]
    assert others and all(
        step.get("if") == _NOT_MERGE_GROUP for step in others
    ), "a step of the Docs job runs on a merge group"


def test_the_weekly_link_check_stays_off_a_merge_group() -> None:
    condition = str(_workflow()["jobs"]["external-links"]["if"])
    assert "merge_group" not in condition
    assert "schedule" in condition and "workflow_dispatch" in condition
