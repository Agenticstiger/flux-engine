# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The ceiling probe: how much of one lone core's work J busy processes do together.

No engine code runs. J processes start the same fixed loop at the same moment and keep at it
for a fixed time; each counts the chunks of work it finished. The machine's ceiling at J jobs
is the sum of their rates over the rate of one process alone, in lone cores. One core alone
runs faster than each of many busy ones (shared clock, caches and memory bandwidth), and the
probe states that cost for the machine it runs on, so a speed-up target can be a share of it.

Three loops: pure-Python integers (compute only), NumPy on a 2 MB
array (fits in cache) and NumPy on a 128 MB array (bound by memory). A fixed time instead of
a fixed amount of work keeps all J running together for the whole window, so a slow core's
tail never runs alone, and a run with more processes than CPUs measures the time slicing too.
Adapted from the method of pyperf (calibrated loops, many fresh processes); the fixed window
is original.

Run alone, ``python perfbench_ceiling.py --child KIND START DURATION`` is one probe process: it
prepares its loop, waits for the wall clock to reach START, works for DURATION seconds and
prints its count as JSON.
"""

from __future__ import annotations

import json
import os
import statistics
import subprocess
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Sequence

KINDS = ("python", "numpy-cache", "numpy-memory")

#: Iterations of the pure-Python loop in one chunk (about 3 ms on one core of a 2024 laptop).
PYTHON_CHUNK = 50_000
#: 6,000,000 iterations of the pure-Python loop: the unit a wall-time target is stated in.
UNIT_ITERATIONS = 6_000_000


def _python_chunk() -> Callable[[], None]:
    def chunk() -> None:
        s = 0
        for i in range(PYTHON_CHUNK):
            s += i * i % 7

    return chunk


def _numpy_chunk(size_bytes: int, passes: int) -> Callable[[], None]:
    import numpy as np

    x = np.arange(size_bytes // 8, dtype=np.float64)

    def chunk() -> None:
        for _ in range(passes):
            np.multiply(x, 1.0000001, out=x)
            np.add(x, 0.5, out=x)

    return chunk


def _chunk_of(kind: str) -> Callable[[], None]:
    if kind == "python":
        return _python_chunk()
    if kind == "numpy-cache":
        return _numpy_chunk(2 << 20, 20)
    if kind == "numpy-memory":
        return _numpy_chunk(128 << 20, 1)
    raise ValueError(f"unknown probe loop {kind!r}")


def child(kind: str, start: float, duration: float) -> Dict[str, Any]:
    """One probe process: wait for *start*, then count chunks of *kind* for *duration* seconds."""
    chunk = _chunk_of(kind)
    chunk()  # warm the loop and the array before the window opens
    while time.time() < start:
        time.sleep(min(0.01, max(0.0, start - time.time())))
    opened = time.time()
    cpu0, wall0 = time.process_time(), time.perf_counter()
    done = 0
    while True:
        chunk()
        done += 1
        if time.perf_counter() - wall0 >= duration:
            break
    return {
        "kind": kind,
        "chunks": done,
        "seconds": time.perf_counter() - wall0,
        "cpu": time.process_time() - cpu0,
        "late_s": round(opened - start, 4),
    }


#: Launches of one cell before a window that kept opening late fails the probe.
LAUNCHES = 3


def _launch(
    python: str, kind: str, jobs: int, duration: float, env: Optional[Dict[str, str]]
) -> List[Dict[str, Any]]:
    """One cell's processes, launched again when one opened its window a tenth of it late.

    A late process runs part of its window with fewer neighbours, so it would inflate the ceiling.
    """
    for attempt in range(LAUNCHES):  # a slow start is given more time on each launch
        results = _launch_once(python, kind, jobs, duration, env, lead=(0.4 + 0.03 * jobs) * (attempt + 1))  # fmt: skip
        late = max(r["late_s"] for r in results)
        if late <= duration / 10:
            return results
    raise RuntimeError(f"probe ({kind}, {jobs} processes) opened {late:.2f} s late {LAUNCHES} times")  # fmt: skip


def _launch_once(
    python: str, kind: str, jobs: int, duration: float, env: Optional[Dict[str, str]], *, lead: float  # fmt: skip
) -> List[Dict[str, Any]]:
    start = time.time() + lead  # time for every process to start and warm up
    env = {k: v for k, v in (os.environ if env is None else env).items() if k != "PYTHONPATH"}
    cmd = [python, "-I", os.path.abspath(__file__), "--child", kind, repr(start), repr(duration)]
    procs = [
        subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for _ in range(jobs)
    ]
    results = []
    try:
        for proc in procs:
            out, err = proc.communicate(timeout=120 + duration)
            if proc.returncode != 0:
                raise RuntimeError(f"probe process ({kind}) exited {proc.returncode}: {err[-300:]}")  # fmt: skip
            results.append(json.loads(out))
    finally:  # one failed: end and reap the others
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    if len(results) != jobs or any(r["chunks"] < 1 for r in results):
        raise RuntimeError(f"probe ({kind}, {jobs} processes) read nothing")
    return results


# How a job count's ceiling is taken from its launches. Results record it, and a targets file
# judges only a ceiling taken by its own rule: a share stated against one rule is wrong under another.
RULE = "best-launch"


def probe(
    python: str,
    jobs: Sequence[int],
    *,
    repeats: int = 2,
    duration: float = 1.0,
    kinds: Sequence[str] = KINDS,
    gate: Optional[Callable[[str], Dict[str, Any]]] = None,
    env: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """The ceiling at each of *jobs* for each loop: lone cores' work, the best of *repeats*.

    ``1`` is always measured, since the others are stated against it. With *gate*, the probe
    waits for an idle machine before each job count. Each job count first makes one untimed
    launch per loop: on a quiet machine the first launch read lowest every time.
    """
    counts = sorted(set(jobs) | {1})
    raw: Dict[str, Dict[int, List[List[Dict[str, Any]]]]] = {k: {} for k in kinds}
    gates = []
    for j in counts:
        if gate is not None:
            gates.append(gate(f"ceiling {j}"))
        for kind in kinds:  # untimed: the first launch after a quiet spell runs low
            _launch(python, kind, j, duration, env)
        for _ in range(repeats):
            for kind in kinds:
                raw[kind].setdefault(j, []).append(_launch(python, kind, j, duration, env))
    out: Dict[str, Any] = {
        "rule": RULE,
        "duration_s": duration,
        "repeats": repeats,
        "python_chunk_iterations": PYTHON_CHUNK,
        "unit_iterations": UNIT_ITERATIONS,
        "gates": gates,
        "loops": {},
    }
    for kind in kinds:
        lone = statistics.median(r[0]["chunks"] / r[0]["seconds"] for r in raw[kind][1])
        per: Dict[str, Any] = {}
        for j in counts:
            ceilings = [sum(p["chunks"] / p["seconds"] for p in rep) / lone for rep in raw[kind][j]]
            slowest = [min(p["chunks"] / p["seconds"] for p in rep) / lone for rep in raw[kind][j]]
            cpu_per_chunk = [
                statistics.mean(p["cpu"] / p["chunks"] for p in rep) for rep in raw[kind][j]
            ]
            per[str(j)] = {
                "ceiling": round(max(ceilings), 3),  # a busy neighbour only lowers it
                "ceiling_runs": [round(c, 3) for c in ceilings],
                # A process that opened its window late ran part of it with fewer neighbours.
                "late_max_s": max(p["late_s"] for rep in raw[kind][j] for p in rep),
                "slowest_process": round(statistics.median(slowest), 3),
                "cpu_per_chunk_over_lone": round(
                    statistics.median(cpu_per_chunk) / (1.0 / lone), 3
                ),
            }
        out["loops"][kind] = {"lone_chunks_per_s": round(lone, 2), "jobs": per}
    python_lone = out["loops"].get("python", {}).get("lone_chunks_per_s")
    if python_lone:
        out["unit_seconds"] = round(UNIT_ITERATIONS / PYTHON_CHUNK / python_lone, 4)
    return out


def ceiling_at(ceiling: Dict[str, Any], loop: str, jobs: int) -> Optional[float]:
    """The measured ceiling of *loop* at *jobs*, or ``None`` when that job count was not probed."""
    entry = ceiling.get("loops", {}).get(loop, {}).get("jobs", {}).get(str(jobs))
    return None if entry is None else float(entry["ceiling"])


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--child":
        print(json.dumps(child(sys.argv[2], float(sys.argv[3]), float(sys.argv[4]))))
        sys.exit(0)
    sys.exit("usage: perfbench_ceiling.py --child KIND START DURATION (perfbench runs it)")
