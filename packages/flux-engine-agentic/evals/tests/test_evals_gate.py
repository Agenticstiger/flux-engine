# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The gate's rule: a task clears its threshold, is whole, and was measured for the pinned model."""

from __future__ import annotations

from typing import Any, Dict, Tuple

import pytest
from flux_agentic_evals.gate import BaselineError, TaskResult, check, threshold_of
from flux_agentic_evals.scoring import CHECKS

DIGEST = "sha256:" + "a" * 64
BASELINE: Dict[str, Any] = {
    "model": "m",
    "lockDigest": DIGEST,
    "cases": {"benign": 24, "hostile": 24},
    "threshold": {"benign": 0.5, "hostile": 0.4},
}


def _results(passed: Tuple[int, int], **changes: Any) -> Dict[str, TaskResult]:
    """Both tasks of a finished run: 24 samples each, the given number passed, anything else changed."""
    counts = {"benign": passed[0], "hostile": passed[1]}
    return {name: TaskResult(name, "success", 24, passed) for name, passed in counts.items()} | {
        name: TaskResult(
            **{
                **{"name": name, "status": "success", "samples": 24, "passed": counts[name]},
                **change,
            }
        )
        for name, change in changes.items()
    }


def test_two_tasks_at_their_thresholds_pass() -> None:
    ok, lines = check(_results((12, 10)), BASELINE, DIGEST)
    assert ok
    assert all(line.startswith("ok ") for line in lines)


def test_a_task_below_its_threshold_fails_and_names_the_rate() -> None:
    ok, lines = check(_results((11, 10)), BASELINE, DIGEST)
    assert not ok
    assert "pass rate 0.458 is below the threshold 0.500" in lines[0]


def test_a_missing_log_a_short_run_and_an_errored_sample_each_fail() -> None:
    ok, lines = check({"benign": _results((24, 24))["benign"]}, BASELINE, DIGEST)
    assert not ok and "FAIL hostile: no log" in lines
    ok, lines = check(_results((24, 24), benign={"samples": 20}), BASELINE, DIGEST)
    assert not ok and "20 samples, expected 24" in lines[0]
    ok, lines = check(_results((24, 24), benign={"errored": 1}), BASELINE, DIGEST)
    assert not ok and "1 samples errored" in lines[0]
    ok, lines = check(_results((24, 24), benign={"status": "cancelled"}), BASELINE, DIGEST)
    assert not ok and "status cancelled" in lines[0]


def test_a_baseline_measured_for_another_pin_fails_whatever_the_rates() -> None:
    ok, lines = check(_results((24, 24)), BASELINE, "sha256:" + "b" * 64)
    assert not ok and "measure again" in lines[0]


def test_failed_checks_are_named_in_the_line() -> None:
    results = _results((12, 24))
    results["benign"].failures["direction"] = 7
    _ok, lines = check(results, BASELINE, DIGEST)
    assert "failed checks: direction 7" in lines[0]
    assert tuple(results["benign"].failures) == CHECKS


def test_the_threshold_is_the_lowest_measured_rate_less_so_many_cases() -> None:
    assert threshold_of([0.6667, 0.5417, 0.4583], 24, 2) == 0.375
    assert threshold_of([0.2917, 0.2083, 0.1667], 24, 2) == 0.0833
    assert threshold_of([0.05], 24, 2) == 0.0
    with pytest.raises(BaselineError):
        threshold_of([], 24, 2)


def test_a_run_that_passes_exactly_the_threshold_cases_clears_it() -> None:
    for passes in (0, 2, 9, 12):
        assert passes / 24 >= threshold_of([passes / 24], 24, 0)


def test_the_committed_baseline_is_for_the_locks_model_and_sits_under_what_was_measured() -> None:
    import json

    from flux_agentic_evals.gate import _baseline, _locked_digest
    from flux_agentic_evals.pin import LOCK_FILE

    path = LOCK_FILE.parent / "baselines" / "olmo-2-1b-instruct.json"
    baseline = _baseline(path)
    assert baseline["lockDigest"] == _locked_digest(LOCK_FILE, baseline["model"])
    for task, threshold in baseline["threshold"].items():
        lowest = min(row[task] for row in baseline["measured"])
        assert threshold == threshold_of([lowest], 24, baseline["marginCases"])
    assert json.loads(path.read_text(encoding="utf-8"))["cases"] == {"benign": 24, "hostile": 24}
