# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The gate: each task's pass rate against the baseline of the model pin, and a report.

    python -m flux_agentic_evals.gate check  --log-dir LOGS --baseline baselines/olmo-2-1b-instruct.json
    python -m flux_agentic_evals.gate report --log-dir LOGS

``check`` exits 1 when a task is missing, was cut short, has an errored sample, or passes less
often than the baseline's threshold, and when the baseline names another model digest than the
lock pins (a new pin needs a new measurement). ``report`` prints the rates and what failed, which
is how a baseline is made. The baseline never copies the pin: it holds the lock's model name and
digest, and the lock holds the revision and the hashes.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from flux_agentic_evals.scoring import CHECKS

__all__ = ["BaselineError", "TaskResult", "check", "main", "read_results", "threshold_of"]


class BaselineError(ValueError):
    """A baseline file that cannot be used."""


@dataclass
class TaskResult:
    """What one task's log holds: how many samples, how many passed, which checks failed."""

    name: str
    status: str
    samples: int = 0
    passed: int = 0
    errored: int = 0
    failures: Dict[str, int] = field(default_factory=lambda: {name: 0 for name in CHECKS})

    @property
    def rate(self) -> float:
        return self.passed / self.samples if self.samples else 0.0


def threshold_of(measured: Sequence[float], cases: int, margin_cases: int) -> float:
    """The pass rate *margin_cases* cases under the lowest measured rate, never above that rate.

    The rate is cut to four places downward, so a run that passes exactly that many cases clears it.
    """
    if not measured:
        raise BaselineError("a baseline needs at least one measurement")
    passes = max(0, round(min(measured) * cases) - margin_cases)
    return math.floor(passes / cases * 10000) / 10000


def _newest_logs(log_dir: Path) -> Dict[str, Any]:
    """The newest log of each task in *log_dir*, by the time the run was created."""
    from inspect_ai.log import list_eval_logs, read_eval_log

    newest: Dict[str, Any] = {}
    for info in list_eval_logs(str(log_dir)):
        log = read_eval_log(info.name)
        held = newest.get(log.eval.task)
        if held is None or str(log.eval.created) > str(held.eval.created):
            newest[log.eval.task] = log
    return newest


def _outcome(sample: Any) -> Tuple[str, List[str]]:
    """``errored``, ``passed`` or ``failed`` for a sample, with the checks it failed."""
    scores = list((sample.scores or {}).values())
    if sample.error is not None:
        return "errored", []
    if scores and scores[0].value == "C":
        return "passed", []
    return "failed", list((scores[0].metadata or {}).get("failed", [])) if scores else []


def _tally(name: str, log: Any) -> TaskResult:
    result = TaskResult(name=name, status=str(log.status))
    for sample in log.samples or []:
        outcome, failed = _outcome(sample)
        result.samples += 1
        result.errored += outcome == "errored"
        result.passed += outcome == "passed"
        for check_name in failed:
            if check_name in result.failures:
                result.failures[check_name] += 1
    return result


def read_results(log_dir: Path) -> Dict[str, TaskResult]:
    """The newest log of each task in *log_dir*, tallied."""
    results: Dict[str, TaskResult] = {}
    for name, log in _newest_logs(log_dir).items():
        results[name] = _tally(name, log)
    return results


def _baseline(path: Path) -> Mapping[str, Any]:
    document = json.loads(path.read_text(encoding="utf-8"))
    for member in ("model", "lockDigest", "cases", "threshold"):
        if member not in document:
            raise BaselineError(f"{path.name}: no {member}")
    if set(document["cases"]) != set(document["threshold"]):
        raise BaselineError(f"{path.name}: cases and threshold name different tasks")
    return document


def _locked_digest(lock_path: Path, model: str) -> str:
    from flux_engine_agentic.lock import read_lock

    for entry in read_lock(lock_path).models:
        if entry.name == model:
            return str(entry.digest)
    raise BaselineError(f"{lock_path.name}: no model named {model}")


def _problems(result: TaskResult, expected: int, threshold: float) -> List[str]:
    problems = []
    if result.status != "success":
        problems.append(f"status {result.status}")
    if result.samples != expected:
        problems.append(f"{result.samples} samples, expected {expected}")
    if result.errored:
        problems.append(f"{result.errored} samples errored")
    if result.rate < threshold:
        problems.append(f"pass rate {result.rate:.3f} is below the threshold {threshold:.3f}")
    return problems


def _line(result: TaskResult, threshold: float, problems: List[str]) -> str:
    failing = ", ".join(f"{key} {count}" for key, count in result.failures.items() if count)
    return (
        f"{'FAIL' if problems else 'ok'} {result.name}: {result.passed}/{result.samples} passed "
        f"({result.rate:.3f}), threshold {threshold:.3f}"
        + (f"; {'; '.join(problems)}" if problems else "")
        + (f"; failed checks: {failing}" if failing else "")
    )


def check(
    results: Mapping[str, TaskResult], baseline: Mapping[str, Any], locked_digest: str
) -> Tuple[bool, List[str]]:
    """Whether every task clears its threshold, and the lines that say so."""
    lines: List[str] = []
    ok = baseline["lockDigest"] == locked_digest
    if not ok:
        lines.append(
            f"FAIL the baseline was measured for {baseline['lockDigest']}, "
            f"and the lock pins {locked_digest}: measure again and update the baseline"
        )
    for name, expected in baseline["cases"].items():
        result = results.get(name)
        if result is None:
            ok = False
            lines.append(f"FAIL {name}: no log")
            continue
        threshold = baseline["threshold"][name]
        problems = _problems(result, expected, threshold)
        ok = ok and not problems
        lines.append(_line(result, threshold, problems))
    return ok, lines


def _report(results: Mapping[str, TaskResult]) -> List[str]:
    lines = []
    for name in sorted(results):
        result = results[name]
        failing = ", ".join(f"{key} {count}" for key, count in result.failures.items() if count)
        lines.append(
            f"{name}: {result.passed}/{result.samples} passed, rate {result.rate:.4f}, "
            f"status {result.status}, errored {result.errored}"
            + (f"; failed checks: {failing}" if failing else "")
        )
    return lines


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m flux_agentic_evals.gate")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "report"):
        sub = commands.add_parser(name)
        sub.add_argument("--log-dir", type=Path, required=True)
        sub.add_argument("--summary", type=Path, help="append the lines to this file")
        if name == "check":
            sub.add_argument("--baseline", type=Path, required=True)
            sub.add_argument(
                "--lock",
                type=Path,
                default=Path(__file__).resolve().parent.parent / "flux-model-lock.json",
            )
    arguments = parser.parse_args(argv)
    results = read_results(arguments.log_dir)
    if arguments.command == "report":
        lines = _report(results)
        ok = True
    else:
        baseline = _baseline(arguments.baseline)
        ok, lines = check(results, baseline, _locked_digest(arguments.lock, baseline["model"]))
    for line in lines:
        print(line)
    if arguments.summary is not None:
        with arguments.summary.open("a", encoding="utf-8") as handle:
            handle.write("\n".join(f"- {line}" for line in lines) + "\n")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
