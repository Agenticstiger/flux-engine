# Copyright 2026 Agentics Transformation Limited
# SPDX-License-Identifier: Apache-2.0

"""The runs a release waits for: `CI` by hand, and the night's accuracy run.

GitHub lets one run of a concurrency group run and one wait. A release starts `CI` twice on one
commit, on the locked versions and on the newest ones, so the two need groups of their own to run
side by side. The accuracy run's verdict reads the jobs its last job needs, so a job left out of
them could fail without turning the night red.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import pytest
import yaml

_WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"
#: The part of CI's group that only a run started by hand has, unique to that run.
_OWN_GROUP = (
    "${{ github.event_name == 'workflow_dispatch' && format('-{0}', github.run_id) || '' }}"
)


def _workflow(name: str) -> Dict[Any, Any]:
    doc = yaml.safe_load((_WORKFLOWS / name).read_text(encoding="utf-8"))
    assert isinstance(doc, dict)
    return doc


@pytest.mark.unit
def test_a_run_of_ci_started_by_hand_waits_for_no_other_run() -> None:
    group = _workflow("ci.yml")["concurrency"]["group"]
    assert group.endswith(_OWN_GROUP), group
    shared = group.removesuffix(_OWN_GROUP)
    assert "github.ref" in shared, "the runs of one ref no longer share a group"
    assert "run_id" not in shared, "every run has a group of its own, so none replaces another"


@pytest.mark.unit
def test_only_a_pull_request_cancels_its_older_run_of_ci() -> None:
    concurrency = _workflow("ci.yml")["concurrency"]
    assert concurrency["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"


@pytest.mark.unit
def test_the_nights_verdict_reads_every_job_of_the_night() -> None:
    jobs = _workflow("accuracy-nightly.yml")["jobs"]
    # The pull request's tier runs on other events; the last job gives the verdict.
    night = set(jobs) - {"pr-tier", "artefact"}
    assert set(jobs["artefact"]["needs"]) == night


@pytest.mark.unit
def test_the_nights_full_counts_are_counted_in_full() -> None:
    job = _workflow("accuracy-nightly.yml")["jobs"]["nightly-counts"]
    # The second count's worlds follow the night's seed; without it they are the same every night.
    assert job["env"]["FLUX_ACCURACY_SEED"] == "${{ needs.seed.outputs.base_seed }}"
    # The oracles are flux-stats's own tests, collected from its folder.
    folders = [
        step.get("working-directory")
        for step in job["steps"]
        if step.get("run", "").startswith("pytest -m nightly")
    ]
    assert folders == ["flux-engine/packages/flux-stats"]
    steps = [(step.get("run", ""), step.get("env", {})) for step in job["steps"]]
    asked = [
        ("pytest -m nightly", {"FLUX_STATS_NIGHTLY": "1"}),
        ("pytest tests/concordance -k second_count", {"FLUX_SECOND_COUNT": "full"}),
        (
            "python -m pytest -m nightly -p no:cacheprovider tests/agentic/test_hostile_answers.py",
            {"FLUX_STATS_NIGHTLY": "1", "FLUX_AGENTIC_INSTALLED": "1"},
        ),
    ]
    for command, env in asked:
        found = [
            run for run, got in steps if run.startswith(command) and env.items() <= got.items()
        ]
        assert len(found) == 1, f"{len(found)} steps run {command} with {env}"
