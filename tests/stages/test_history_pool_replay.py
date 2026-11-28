# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Recorded plans at pool size replay their own bytes with one job and with four.

A history whose fit could read past its budget is dealt by rank: its plan says so in a note, and the
run it makes replays with four jobs too.

``tests/fixtures/history-pool-runs`` is the fleet bundle at 4,000 vehicles and 12,288 versions,
planned and applied twice and kept as each engine wrote ``plan.json`` and ``run-digest.json``:

* by flux-sim-engine 0.13.1, whose plan gives the version counts by rank and carries no
  ``versionCounts``;
* by the first engine that fitted the counts to the rooms, before its capacity pass read only the
  lengths a room can fit, whose plan records ``versionCounts: "fit"``.

The history's emit holds three workers' share of rows, so a replay with four jobs makes its rows in
worker processes, each of which takes the layout the parent worked out. Each run must replay to the
digest it was recorded with, whatever the jobs.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Dict, Tuple

import pytest
import yaml

from flux_engine.core.digest import digest_of_document
from flux_engine.stages._parallel import MIN_ROWS_PER_JOB
from flux_engine.stages.replay import replay

from ._fleet import NAMESPACE, apply_module, bundle, plan_module

pytestmark = pytest.mark.integration

RECORDED = Path(__file__).resolve().parents[1] / "fixtures" / "history-pool-runs"
HISTORY = "vehicle_version"
#: Each recorded run id, the digest of its run, and the version counts its plan says it takes.
RUNS: Dict[str, Tuple[str, str]] = {
    "3ca44ce44e9d8fa8": (
        "sha256:a8c782e111fbc32683593b8697ae2333d33d108d6f7fc2e6f2bef533873bde10",
        "rank",
    ),
    "aab02235d73a58e0": (
        "sha256:1813185a5946bc986f94291da1fa3e13affefa36d00d2f84a17fa0ce748e5e51",
        "fit",
    ),
}


def test_the_recorded_runs_are_the_two_eras_at_pool_size() -> None:
    runs = RECORDED / "state" / "runs"
    assert sorted(entry.name for entry in runs.iterdir()) == sorted(RUNS)
    for run_id, (_, counts) in RUNS.items():
        document: Dict[str, Any] = json.loads((runs / run_id / "plan.json").read_text("utf-8"))
        assert document.get("versionCounts", "rank") == counts
        assert document["emits"][HISTORY]["generator"]["rows"] >= 3 * MIN_ROWS_PER_JOB


@pytest.mark.parametrize("jobs", [1, 4])
@pytest.mark.parametrize("run_id", sorted(RUNS))
def test_a_recorded_plan_at_pool_size_replays_its_run_digest(
    tmp_path: Path, run_id: str, jobs: int
) -> None:
    shutil.copytree(RECORDED, tmp_path / "run")
    digest, _ = RUNS[run_id]
    replayed = replay(
        tmp_path / "run" / "bundle",
        run_id=run_id,
        assert_digest=digest,
        state_dir=tmp_path / "run" / "state",
        jobs=jobs,
    )
    assert replayed.success, replayed.stderr


def _past_its_budget(tmp_path: Path) -> Path:
    """The fleet bundle whose fit could read 4,000 * 8,288 lengths, twice its budget of 2**24.

    One vehicle in four thousand takes 9,000 versions (``c`` = 8,289) of one or two days in a window
    from 1900, so every room reaches ``c - 1`` lengths. The projections are left out: the rows of the
    history are what this reads.
    """
    target = bundle(
        tmp_path,
        versions=12_288,
        entities=4_000,
        depots=200,
        history={
            "versions": {"levels": ["1", "9000"], "levelWeights": ["0.99975", "0.00025"]},
            "length": {"bins": ["1", "2"], "binWeights": ["1"]},
        },
    )
    path = target / "simulation.flux.yml"
    document = yaml.safe_load(path.read_text("utf-8"))
    document["spec"]["timeBounds"]["start"] = "1900-01-01T00:00:00Z"
    flux = document["extensions"][NAMESPACE]
    flux["history"][0].pop("start")
    for projection in ("snapshots", "events", "periods"):
        flux.pop(projection)
    projected = {"vehicle_current", "vehicle_change", "vehicle_month"}
    document["spec"]["emits"] = [
        emit for emit in document["spec"]["emits"] if emit["exposeId"] not in projected
    ]
    for name in projected:
        del flux["emits"][name]
    for emit in flux["emits"].values():
        for column in emit["fidelity"]["columns"].values():
            if str(column.get("range", {}).get("min", "")).startswith("2023-"):
                column["range"]["min"] = "1900-01-01"
    path.write_text(yaml.safe_dump(document, sort_keys=False), "utf-8")
    return target


def test_a_history_past_its_fit_budget_is_dealt_by_rank_says_so_and_replays_with_workers(
    tmp_path: Path,
) -> None:
    target = _past_its_budget(tmp_path)
    state = tmp_path / "state"
    planned = plan_module.plan(target, state_dir=state, kernel="0.2.0", stage=False)
    assert planned.success, planned.stderr
    assert (
        f"note: history ({HISTORY}): fitting the version counts to the rooms could read "
        f"{4000 * 8288} lengths, past the history's budget of {1 << 24}, so its counts are dealt "
        "by rank" in planned.stderr
    )
    run_id = planned.artifacts["run_id"]
    applied = apply_module.apply(target, run_id=run_id, state_dir=state)
    assert applied.success, applied.stderr
    recorded = json.loads((state / "runs" / run_id / "run-digest.json").read_text("utf-8"))
    digest = digest_of_document(recorded, subject="runDigest").value
    replayed = replay(target, run_id=run_id, assert_digest=digest, state_dir=state, jobs=4)
    assert replayed.success, replayed.stderr
