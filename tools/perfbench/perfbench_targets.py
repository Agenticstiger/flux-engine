# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""perfbench's verdicts, as pure functions of the results: the per-PR gate and the targets.

Kept apart from the runners so a saved results file can be judged again without running
anything (``perfbench.py --check-targets targets.json --from results.json``), and so every rule
has a unit test.

The per-PR rule. Two trees run alternately (ABAB), the base and the change, best of N each.
A job count is slower when the change's best wall exceeds the base's by more than the spread,
the larger of the two trees' own ``(max - min) / min``: the noise the cell itself showed.
With three runs a side a rank test has no power (asv runs one only from 6 against 6, Google
Benchmark's compare.py asks for at least 9), so the rule is a ratio, as asv's ``--factor`` is,
with the factor measured instead of fixed; a cell that fails is run again and judged on every
run, so one unlucky sample does not fail a pull request.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

#: The ``--timings`` phases that are generation: in workers when there are any, else here.
PARALLEL_PREFIXES = ("emit ", "frame ")


class ProbeError(RuntimeError):
    """A probe run that read nothing, or missed a hook it needs."""


#: Hooks a probe run must have installed in the run's own process.
REQUIRED_HOOKS = (
    "flux_engine.core.kernel2.philox_arrays",
    "flux_engine.core.kernel2.philox_word0",
    "flux_engine.core.kernel2._block",
    "flux_engine.generator.relations.RelationReader._view_batch",
    "flux_engine.stages.timings.Timings",
)


def spread(walls: Sequence[float]) -> float:
    """``(max - min) / min`` of the walls: the cell's own noise, as a fraction."""
    if not walls or min(walls) <= 0:
        return 0.0
    return (max(walls) - min(walls)) / min(walls)


def compare_cell(base: Sequence[float], change: Sequence[float]) -> Dict[str, Any]:
    """The per-PR comparison of one job count: base walls against the change's."""
    if not base or not change:
        raise ValueError("a comparison needs runs on both sides")
    a, b = min(base), min(change)
    band = max(spread(base), spread(change))
    return {
        "base_best": round(a, 4),
        "change_best": round(b, 4),
        "ratio": round(b / a, 4),
        "gain_pct": round(100.0 * (1.0 - b / a), 2),
        "band_pct": round(100.0 * band, 2),
        "runs": [len(base), len(change)],
        "slower": b > a * (1.0 + band),
        "faster_beyond_band": b < a * (1.0 - band),
    }


_PREDICT = re.compile(
    r"^\s*([A-Za-z0-9_.-]+)@([1-9][0-9]*|equal-cores|all-cpus)=(-?\d+(?:\.\d+)?)%?\s*$"
)


def parse_predict(text: str) -> List[Tuple[str, str, float]]:
    """``world@jobs=pct`` items, comma separated: the wall share the change says it saves."""
    items = []
    for part in (p for p in text.split(",") if p.strip()):
        match = _PREDICT.match(part)
        if match is None:
            raise ValueError(f"--predict: {part.strip()!r} is not world@jobs=pct")
        items.append((match.group(1), match.group(2), float(match.group(3))))
    return items


def summarize_probe(docs: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    """One probe run's figures from its processes' files: work, CPU per phase and per worker."""
    docs = list(docs)
    mains = [d for d in docs if d.get("role") == "main"]
    if len(mains) != 1:
        raise ProbeError(f"a probe run left {len(mains)} files from the run's own process, not 1")
    main = mains[0]
    missing = [h for h in REQUIRED_HOOKS if not main.get("hooks", {}).get(h)]
    if missing:
        raise ProbeError(f"the probe could not hook {', '.join(missing)}: update probe/HOOKS")
    workers = [d for d in docs if d.get("role") == "worker"]
    totals: Dict[str, Dict[str, int]] = {"counts": {}, "builds": {}, "lru_misses": {}}
    for doc in docs:
        for table, into in totals.items():
            for key, value in doc.get(table, {}).items():
                into[key] = into.get(key, 0) + int(value)
    phases = main.get("phases", {})
    generation = sum(v[0] for k, v in phases.items() if k.startswith(PARALLEL_PREFIXES))
    serial = sum(v[0] for k, v in phases.items() if not k.startswith(PARALLEL_PREFIXES))
    startup = float(main.get("startup_cpu") or 0.0)
    last = main.get("last_boundary_cpu")
    rows_per = [sum(s[2] - s[1] for s in w.get("slices", [])) for w in workers]
    out: Dict[str, Any] = {
        "work": totals["counts"],
        "builds": totals["builds"],
        "lru_misses_total": sum(totals["lru_misses"].values()),
        "parent_cpu": {
            "total": round(float(main["cpu"]), 4),
            "startup": round(startup, 4),
            "serial": round(serial, 4),
            "generation": round(generation, 4),
            "teardown": round(float(main["cpu"]) - float(last), 4) if last is not None else None,
        },
        "phases": phases,
        "workers": len(workers),
        "worker_cpu": round(sum(float(w["cpu"]) for w in workers), 4),
        "worker_slice_cpu": round(sum(s[3] for w in workers for s in w.get("slices", [])), 4),
        "per_worker_cpu": [round(float(w["cpu"]), 4) for w in workers],
        "rows_per_worker": rows_per,
        "footprint_peak_bytes": {
            "main": main.get("footprint_peak_bytes"),
            "workers_sum": sum(int(w.get("footprint_peak_bytes") or 0) for w in workers),
        },
        "hooks_missing": sorted(k for k, v in main.get("hooks", {}).items() if not v),
        "last_boundary_cpu": last,
    }
    if out["work"].get("probe_errors"):
        raise ProbeError(f"a probe hook failed {out['work']['probe_errors']} times: its counts are partial")  # fmt: skip
    if not out["work"].get("philox_blocks"):
        raise ProbeError("a probe run counted no Philox block: the counters read nothing")
    if totals["counts"].get("pools", 0) and not workers:
        raise ProbeError("the run started a pool of workers, but no worker wrote its figures")
    return out


# -- the targets -------------------------------------------------------------------------------


def load_targets(path: Path) -> Dict[str, Any]:
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc.get("targets"), list) or not doc["targets"]:
        raise ValueError(f"{path}: no targets")
    ids = [row.get("id") for row in doc["targets"]]
    if len(set(ids)) != len(ids) or not all(ids):
        raise ValueError(f"{path}: every target needs its own id")
    return doc


def _jobs_of(token: Any, topology: Dict[str, Any]) -> int:
    if token == "equal-cores":
        return int(topology["equal_cores"])
    if token == "all-cpus":
        return int(topology["usable_cpus"])
    return int(token)


def _tree_label(results: Dict[str, Any]) -> str:
    trees = list(results.get("machine", {}).get("trees", {}) or ["A"])
    return trees[-1]


def _timed(results: Dict[str, Any], case: str, jobs: int) -> Optional[Dict[str, Any]]:
    entry = results.get("timed", {}).get(case)
    if entry is None:
        return None
    return entry["trees"].get(_tree_label(results), {}).get("jobs", {}).get(str(jobs))


def _probe(results: Dict[str, Any], case: str, jobs: int) -> Optional[Dict[str, Any]]:
    return results.get("probe", {}).get(case, {}).get(str(jobs))


def _cases(row: Dict[str, Any], results: Dict[str, Any], table: str) -> List[str]:
    wanted = row.get("cases", "all")
    measured = list(results.get(table, {}))
    return measured if wanted == "all" else [c for c in wanted if c in measured]


def _ceiling(results: Dict[str, Any], loop: str, jobs: int) -> Optional[float]:
    entry = results.get("ceiling", {}).get("loops", {}).get(loop, {}).get("jobs", {}).get(str(jobs))
    return None if entry is None else float(entry["ceiling"])


Line = Dict[str, Any]
#: A checker's ``(forced verdict or None, lines, note)``; ``None`` lets the lines decide.
Checked = Tuple[Optional[str], List[Line], str]


def _line(case: str, jobs: int, value: Any, required: Any, met: bool) -> Line:
    return {"case": case, "jobs": jobs, "value": value, "required": required, "met": met}


def _check_bytes(row: Dict[str, Any], results: Dict[str, Any], jobs: int, **_: Any) -> Checked:
    """Bytes the same across jobs, trees and shards, against the baseline: and something compared."""
    if not results.get("digests"):
        return "unread", [], "no fingerprint was compared"
    differing = len(results.get("problems", [])) + len(results.get("mismatches", []))
    return None, [_line("all", jobs, differing, 0, differing == 0)], ""


def _check_timed(row: Dict[str, Any], results: Dict[str, Any], jobs: int, loop: str, **_: Any) -> Checked:  # fmt: skip
    """A speed-up as a share of the ceiling, or a wall time in lone-core units."""
    ceiling = _ceiling(results, row.get("loop", loop), jobs)
    if ceiling is None:
        return "unread", [], f"no ceiling probe at {jobs} jobs"
    if ceiling < float(row.get("min_ceiling", 0)):
        return "n/a", [], f"ceiling {ceiling:.2f} at {jobs} jobs is below this target's {row['min_ceiling']}"  # fmt: skip
    unit = results.get("ceiling", {}).get("unit_seconds")
    if row["kind"] == "wall" and not unit:
        return "unread", [], "the ceiling probe gave no unit"
    lines = []
    for case in _cases(row, results, "timed"):
        one, at = _timed(results, case, 1), _timed(results, case, jobs)
        if at is None:
            continue
        if row["kind"] == "wall":
            limit = float(row["max_lone_core_units"]) * float(unit)
            lines.append(_line(case, jobs, round(at["best_wall"], 3), round(limit, 3), at["best_wall"] <= limit))  # fmt: skip
        elif one is not None and int(at["rows"]) >= int(row.get("min_rows", 0)):
            value, needed = (
                one["best_wall"] / at["best_wall"],
                float(row["share_of_ceiling"]) * ceiling,
            )
            lines.append(_line(case, jobs, round(value, 3), round(needed, 3), value >= needed))
    return None, lines, ""


def _check_probe(row: Dict[str, Any], results: Dict[str, Any], jobs: int, **_: Any) -> Checked:
    """Repeated work, or the builds of each per-run table, against one job's."""
    lines = []
    for case in _cases(row, results, "probe"):
        one, at = _probe(results, case, 1), _probe(results, case, jobs)
        if one is None or at is None:
            continue
        if row["kind"] == "work_ratio":
            base, now = int(one["work"].get(row["counter"], 0)), int(at["work"].get(row["counter"], 0))  # fmt: skip
            limit = float(row["max_ratio"])
            if base > 0:
                lines.append(_line(case, jobs, round(now / base, 4), limit, now / base <= limit))
            elif now > 0:  # work one job never did: no ratio is small enough
                lines.append(_line(case, jobs, f"0 to {now}", limit, False))
            continue
        for builder in row["builders"]:
            a, b = int(one["builds"].get(builder, 0)), int(at["builds"].get(builder, 0))
            if a or b:
                limit = a * float(row.get("max_over_one_job", 1.0))
                lines.append(_line(f"{case}: {builder}", jobs, b, limit, b <= limit))
    return None, lines, ""


def _check_memory(row: Dict[str, Any], results: Dict[str, Any], jobs: int,
                  baseline: Optional[Dict[str, Any]] = None, **_: Any) -> Checked:  # fmt: skip
    """The footprint summed over every process, against the baseline's at the same job count."""
    if baseline is None:
        return "unread", [], "needs the baseline (--against) to compare memory with"
    lines = []
    for case in _cases(row, results, "timed"):
        at, old = _timed(results, case, jobs), _timed(baseline, case, jobs)
        if at and old and at.get("footprint_sum_mib") and old.get("footprint_sum_mib"):
            value, limit = at["footprint_sum_mib"] / old["footprint_sum_mib"], 1.0 + float(row["max_growth"])  # fmt: skip
            lines.append(_line(case, jobs, round(value, 4), limit, value <= limit))
    return None, lines, ""


_CHECKERS: Dict[str, Callable[..., Checked]] = {
    "bytes": _check_bytes,
    "speedup": _check_timed,
    "wall": _check_timed,
    "work_ratio": _check_probe,
    "builds": _check_probe,
    "memory": _check_memory,
}


def _check(row: Dict[str, Any], results: Dict[str, Any], baseline: Optional[Dict[str, Any]],
           loop: str) -> Tuple[str, List[Line], str]:  # fmt: skip
    """``(verdict, per-case lines, note)`` of one target row."""
    checker = _CHECKERS.get(row["kind"])
    if checker is None:
        return "unread", [], f"unknown target kind {row['kind']!r}"
    jobs = _jobs_of(row["jobs"], results["machine"]["topology"])
    forced, lines, note = checker(row, results, jobs=jobs, loop=loop, baseline=baseline)
    if forced is not None:
        return forced, lines, note
    if not lines:
        return "unread", lines, "no measured case this target applies to"
    return ("met" if all(line["met"] for line in lines) else "missed"), lines, ""


def ceiling_rule_differs(targets: Dict[str, Any], results: Dict[str, Any]) -> Optional[str]:
    """Why *results* cannot be judged by *targets*: a ceiling taken by another rule, or ``None``."""
    want = targets.get("ceiling", {}).get("rule")
    if want is None or not results.get("ceiling"):
        return None
    got = results["ceiling"].get("rule")
    if got == want:
        return None
    took = f"by the rule {got!r}" if got else "before the rule was recorded"
    return f"its ceiling was taken {took}; the targets need one taken by {want!r}: measure it again"


def evaluate(
    targets: Dict[str, Any], results: Dict[str, Any], baseline: Optional[Dict[str, Any]] = None
) -> List[Dict[str, Any]]:
    """Every target row's verdict: ``met``, ``missed``, ``unread`` (read nothing) or ``n/a``."""
    loop = targets.get("ceiling", {}).get("loop", "python")
    out = []
    for row in targets["targets"]:
        verdict, lines, note = _check(row, results, baseline, loop)
        out.append({"id": row["id"], "kind": row["kind"], "verdict": verdict,
                    "lines": lines, "note": note})  # fmt: skip
    return out


def targets_failed(verdicts: Sequence[Dict[str, Any]]) -> bool:
    """A missed target fails, and so does one that read nothing; ``n/a`` does not."""
    return any(v["verdict"] in ("missed", "unread") for v in verdicts)


def needed_jobs(targets: Dict[str, Any], topology: Dict[str, Any]) -> List[int]:
    """The job counts the targets are read at, with 1, which every ratio is stated against."""
    jobs = {1}
    for row in targets["targets"]:
        if row["kind"] != "bytes":
            jobs.add(_jobs_of(row["jobs"], topology))
    return sorted(jobs)


def needed_cases(
    targets: Dict[str, Any], known: Sequence[str], default: Sequence[str]
) -> List[str]:
    """The cases the targets name (``all`` meaning *default*), in the order *known* lists them."""
    wanted: set = set()
    for row in targets["targets"]:
        cases = row.get("cases", "all")
        wanted.update(default if cases == "all" else cases)
    return [c for c in known if c in wanted]
