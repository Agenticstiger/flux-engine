# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A plan records the confidentiality block of its pinned profile, value-free (PROFILE-SPEC 5c).

The key is present only when the pinned profile holds the block, so every other plan keeps its
bytes and its ``planDigest``. A delivery and a replay read it from the plan and need no profile.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import pytest

from flux_engine.stages.apply import load_recorded_plan
from flux_engine.stages.layout import RunLayout
from flux_engine.stages.plan import CONFIDENTIALITY_PLAN_KEY, plan
from flux_engine.stages.replay import replay
from flux_engine.stages.run import run
from tests.sinks._confidential import PROFILE, written

pytestmark = pytest.mark.integration


def _planned(tmp_path: Path, *, block: bool) -> Dict[str, Any]:
    bundle = written(tmp_path, block=block)
    outcome = plan(
        bundle,
        state_dir=tmp_path / "state",
        profile=tmp_path / PROFILE,
        kernel="0.2.0",
        stage=False,
    )
    assert outcome.success, outcome.stderr
    layout = RunLayout.for_state_dir(tmp_path / "state", str(outcome.artifacts["run_id"]))
    return dict(load_recorded_plan(layout))


def test_a_plan_without_the_block_has_no_key(tmp_path: Path) -> None:
    assert CONFIDENTIALITY_PLAN_KEY not in _planned(tmp_path, block=False)


def test_a_plan_with_the_block_records_classes_and_names_only(tmp_path: Path) -> None:
    document = _planned(tmp_path, block=True)
    assert document[CONFIDENTIALITY_PLAN_KEY] == {
        "classification": "confidential",
        "tier": ["coarse", "distorted"],
        "exposes": {
            "account": {"classification": "internal"},
            "dues": {
                "classification": "confidential",
                "transforms": [
                    {"column": "amount", "family": "dues-amounts", "kind": "scale"},
                    {"column": "club", "family": "clubs", "kind": "permute"},
                    {"column": "paid_on", "family": "dues-dates", "kind": "shift"},
                ],
                "sensitivity": {
                    "amount": "confidential",
                    "club": "confidential",
                    "paid_on": "internal",
                },
            },
        },
    }


@pytest.mark.parametrize("jobs", [1, 4])
def test_replay_reproduces_a_plan_that_holds_the_key(tmp_path: Path, jobs: int) -> None:
    bundle = written(tmp_path, block=True)
    state = tmp_path / "state"
    done = run(bundle, state_dir=state, profile=tmp_path / PROFILE)
    assert done.success, done.stderr
    run_id = str(done.artifacts["plan"]["run_id"])
    layout = RunLayout.for_state_dir(state, run_id)
    assert CONFIDENTIALITY_PLAN_KEY in load_recorded_plan(layout)
    digest = str(done.artifacts["apply"]["receipt"]["runDigest"])
    replayed = replay(bundle, run_id=run_id, assert_digest=digest, state_dir=state, jobs=jobs)
    assert replayed.success, replayed.stderr


def test_an_expose_the_profile_has_no_table_for_states_the_blocks_class_and_tier(
    tmp_path: Path,
) -> None:
    from flux_engine.stages._confidentiality import stream_confidentiality

    document = _planned(tmp_path, block=True)
    assert stream_confidentiality(document, "no-such-table") == {
        "classification": document[CONFIDENTIALITY_PLAN_KEY]["classification"],
        "tier": document[CONFIDENTIALITY_PLAN_KEY]["tier"],
        "transforms": [],
        "sensitivity": {},
    }
    assert stream_confidentiality({}, "no-such-table") is None


#: The ``planDigest`` of the gym contract planned from the example profile without its block, as
#: format 1-6-0, at the engine that read no block: a plan from a profile without the block is unmoved.
PLAN_DIGEST_WITHOUT_BLOCK = (
    "sha256:0ea71adb0d6110998db0cbc3baf93c96c3f99441754ea66a0f49c8642a08276e"
)


def test_a_plan_from_a_profile_without_the_block_keeps_the_plan_digest_it_had(
    tmp_path: Path,
) -> None:
    import json

    from flux_engine.cli._init import run_init
    from tests.sinks._confidential import CONTRACT, profile_document

    document = profile_document(block=False)
    document["_schemaURL"] = document["_schemaURL"].replace("1-7-0", "1-6-0")
    (tmp_path / "gym.fluid.yml").write_text(CONTRACT.read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / PROFILE).write_text(json.dumps(document), encoding="utf-8")
    run_init(
        str(tmp_path / "bundle"),
        contract=str(tmp_path / "gym.fluid.yml"),
        profile=str(tmp_path / PROFILE),
    )
    outcome = plan(
        tmp_path / "bundle",
        state_dir=tmp_path / "state",
        profile=tmp_path / PROFILE,
        kernel="0.2.0",
        stage=False,
    )
    assert outcome.success, outcome.stderr
    layout = RunLayout.for_state_dir(tmp_path / "state", str(outcome.artifacts["run_id"]))
    recorded = load_recorded_plan(layout)
    assert CONFIDENTIALITY_PLAN_KEY not in recorded
    assert recorded["planDigest"] == PLAN_DIGEST_WITHOUT_BLOCK
