# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Checks that one run is the same run however it is cut: by jobs, or by shares joined in order."""

from __future__ import annotations

import json
from importlib import import_module
from pathlib import Path
from typing import Any, Callable, Dict, List, Sequence, Tuple

from flux_engine.stages import pipeline
from flux_engine.stages.layout import RunLayout, run_id_for
from flux_engine.stages.plan import build_plan_document

from .test_hidden_columns_run import _loop

apply_module = import_module("flux_engine.stages.apply")
plan_module = import_module("flux_engine.stages.plan")


def execute_at_one_and_four_jobs(bundle: Path, **options: Any) -> Tuple[Any, Any]:
    """The bundle's run in one job and in four, in memory; ``options`` go to both."""
    one = pipeline.execute(bundle, jobs=1, **options)
    four = pipeline.execute(bundle, jobs=4, **options)
    return one, four


def rules_alike_at_one_and_four_jobs(bundle: Path, tmp_path: Path) -> Dict[str, Any]:
    """Plan, apply and verify in one job and in four: the digests and every emit's rules agree.

    Returns the verified rules of every emit.
    """
    runs = [_loop(bundle, tmp_path / f"state-{jobs}", jobs) for jobs in (1, 4)]
    digests = [(run["plan"], run["digests"]) for run in runs]
    emits: List[Dict[str, Any]] = [run["verify"].artifacts["rules"]["emits"] for run in runs]
    assert digests[0] == digests[1]
    assert emits[0] == emits[1]
    return emits[0]


def assert_same_emits(four: Any, one: Any, *, plan: bool = True, result: bool = False) -> None:
    """Four jobs wrote every emit's lines one job wrote, and the plan and results with the flags."""
    if plan:
        assert build_plan_document(four) == build_plan_document(one)
    for mine, theirs in zip(four.emits, one.emits, strict=True):
        if result:
            assert mine.result == theirs.result
        assert mine.writer.lines() == theirs.writer.lines()


def assert_same_run_at_one_and_four_jobs(
    bundle: Path, *, plan: bool = True, result: bool = False, **options: Any
) -> Tuple[Any, Any]:
    """Run the bundle in one job and four, check them alike, and return both runs."""
    one, four = execute_at_one_and_four_jobs(bundle, **options)
    assert_same_emits(four, one, plan=plan, result=result)
    return one, four


def assert_the_run_repeats(
    bundle: Path, tmp_path: Path, run: Callable[[Path, Path], RunLayout], expose_id: str
) -> None:
    """Run twice, ``run(bundle, state)`` each time: the emit's bytes are the same."""
    first = run(bundle, tmp_path / "a")
    second = run(bundle, tmp_path / "b")
    assert first.emit_path(expose_id).read_bytes() == second.emit_path(expose_id).read_bytes()


def plan_naming(state: Path, layout: RunLayout, key: str, value: Any) -> RunLayout:
    """The recorded plan of *layout* with *key* naming *value*, recorded as a run of its own in *state*."""
    forged = {**apply_module.load_recorded_plan(layout), key: value}
    forged["planDigest"] = plan_module.build_plan_digest(forged).ref.value
    moved = RunLayout.for_state_dir(state, run_id_for(forged["planDigest"]))
    moved.run_dir.mkdir(parents=True)
    moved.plan_path.write_text(json.dumps(forged, indent=2, sort_keys=True), "utf-8")
    return moved


def assert_shares_join_to_the_run(
    bundle: Path,
    tmp_path: Path,
    run: Callable[[Path, Path], RunLayout],
    count: int,
    expose_ids: Sequence[str],
    *,
    kernel: str = "0.2.0",
) -> None:
    """Applied in ``count`` shares, the bundle's emits joined in order are one run's bytes."""
    whole = run(bundle, tmp_path / "whole")
    state = tmp_path / "shards"
    planned = plan_module.plan(bundle, state_dir=state, kernel=kernel, stage=False)
    run_id = planned.artifacts["run_id"]
    assert run_id == whole.run_id
    for index in range(1, count + 1):
        part = apply_module.apply(bundle, run_id=run_id, state_dir=state, shard=(index, count))
        assert part.success, part.stderr
    shards = RunLayout.for_state_dir(state, run_id)
    for expose_id in expose_ids:
        joined = b"".join(
            shards.shard_emit_path(expose_id, index, count).read_bytes()
            for index in range(1, count + 1)
        )
        assert joined == whole.emit_path(expose_id).read_bytes(), expose_id
