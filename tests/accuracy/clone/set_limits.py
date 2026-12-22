# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Set where the limits of the statistical window lines of ``clone verify`` start, by simulation, and measure them.

    python -m tests.accuracy.clone.set_limits [--clones 100000] [--histories 300] [--jobs 1] [--write]

A line fails when its CUSUM passes ``start + ln(lines) + 2 ln(max(tests, 12) / 12)``. ``start`` is one number for
both lines: the smallest multiple of 0.25 for which, in every world of
:data:`~tests.accuracy.clone._counts.WORLDS`, the upper end of the 95% interval (Clopper and Pearson) of the share of
lawful clones that ever fail is at or under 1 in 1,000 whole clones, over 1,040 tests. It must hold on two sets of
*clones* clones for each world, drawn with other seeds.

The run then measures, with that start:

* the score shape and the alarms of real continuations (:data:`~tests.accuracy.clone._sim.CASES`, *histories* seeds
  each and a tenth of that for the world of five years), beside the shape of the drawn counts;
* what the lines catch: departures of stated sizes, from the first test and after 260 lawful ones.

The draws of each world and set have seeds of their own, so *jobs* processes find what one does.
With ``--write`` it rewrites ``flux_engine/clone/stat_limits.py`` and the record, ``limits_run.json`` beside this file.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import statistics
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any, Dict, Iterator, List, Sequence, Tuple

import numpy as np
from scipy import stats

from flux_engine.clone import stat_lines
from tests.accuracy.clone import _counts, _pin, _sim

RECORD = Path(__file__).resolve().parent / "limits_run.json"
STEP = 0.25
TARGET = 1e-3
MARKS = (12, 52, 260, _counts.TESTS)
#: The seeds of the two sets of clones the start must hold on.
SETS = (1, 2)
WITHIN = 104
AGES = (0, 260)
DEPARTURES: Tuple[Tuple[str, _counts.Line, Tuple[float, ...]], ...] = (
    *(
        (f"ends, {expected} expected a test", _counts.Ends(float(expected)), (0.2, 0.5))
        for expected in (5, 20, 50, 150)
    ),
    *(
        (f"transitions, 6 groups of {changes} changes", _counts._rows(changes), (0.1, 0.2))
        for changes in (17, 100)
    ),
)


def upper(alarms: int, clones: int) -> float:
    """The upper end of the 95% interval of a rate, by Clopper and Pearson."""
    return float(stats.beta.ppf(0.975, alarms + 1, clones - alarms))


def lower(alarms: int, clones: int) -> float:
    """The lower end of the same interval."""
    return float(stats.beta.ppf(0.025, alarms, clones - alarms + 1)) if alarms else 0.0


@contextlib.contextmanager
def starting_at(start: float) -> Iterator[None]:
    """The shipped lines with limits that start at *start*."""
    held = stat_lines.LIMITS
    stat_lines.LIMITS = {name: replace(limit, start=start) for name, limit in held.items()}
    try:
        yield
    finally:
        stat_lines.LIMITS = held


def _choose(peaks: Sequence[Any]) -> float:
    start = STEP
    while any(upper(int((peak > start).sum()), len(peak)) > TARGET for peak in peaks):
        start += STEP
    return start


def _shape(scores: Sequence[float]) -> Dict[str, float]:
    held = np.asarray(scores)
    return {
        "mean": round(float(held.mean()), 3),
        "sd": round(float(held.std()), 3),
        "above2": round(float((held > 2.0).mean()), 5),
        "above3": round(float((held > 3.0).mean()), 5),
    }


def lawful(clones: int, jobs: int) -> Tuple[float, Dict[str, Any]]:
    """The start, and for each world the lawful clones that fail under it by each number of tests."""
    with ProcessPoolExecutor(jobs) as pool:
        running = {
            (world.name, held): pool.submit(_counts.peaks, world, clones, (held, index), MARKS)
            for index, world in enumerate(_counts.WORLDS)
            for held in SETS
        }
        found = {key: held.result() for key, held in running.items()}
    start = _choose([marks[MARKS[-1]] for marks in found.values()])
    record: Dict[str, Any] = {}
    for world in _counts.WORLDS:
        sets = []
        for held in SETS:
            alarms = {
                mark: int((peak > start).sum()) for mark, peak in found[(world.name, held)].items()
            }
            last = alarms[MARKS[-1]]
            sets.append(
                {
                    "alarmsByTests": {str(mark): count for mark, count in alarms.items()},
                    "interval95": [round(lower(last, clones), 6), round(upper(last, clones), 6)],
                }
            )
        record[world.name] = {
            "lines": [{_counts._name(line): asdict(line)} for line in world.lines],
            "sets": sets,
        }
    return start, record


def drawn_shapes(clones: int) -> Dict[str, Any]:
    """The score shape of one test of each line of the worlds."""
    lines = {line: world.name for world in reversed(_counts.WORLDS) for line in world.lines}
    return {
        f"{_counts._name(line)}, {name}": _shape(
            _counts.Scorer(line).draw(np.random.default_rng([3, index]), clones)
        )
        for index, (line, name) in enumerate(sorted(lines.items(), key=lambda item: item[1]))
    }


def histories(case: _sim.Case, seeds: int) -> Dict[str, Any]:
    """The scores and the alarms of *seeds* real continuations of *case*."""
    scores: Dict[str, List[float]] = {}
    windows: Dict[str, int] = {}
    failed = 0
    for seed in range(seeds):
        lines = [line for window in _sim.lines_of(seed, case) for line in window]
        failed += any(line.status == stat_lines.FAIL for line in lines)
        for line in lines:
            windows[line.name] = windows.get(line.name, 0) + 1
            if line.score is not None:
                scores.setdefault(line.name, []).append(line.score)
    return {
        "clones": seeds,
        "windowsEach": case.windows,
        "failed": failed,
        "lines": {
            name: {"windows": windows[name], "tests": len(held), **_shape(held)}
            for name, held in sorted(scores.items())
        },
    }


def power(start: float, clones: int) -> List[Dict[str, Any]]:
    """For each departure, how many clones fail within :data:`WITHIN` tests of its start, and the median test."""
    found = []
    for index, (name, line, sizes) in enumerate(DEPARTURES):
        for size in sizes:
            for age in AGES:
                delays = _counts.delays(line, size, age, start, clones, WITHIN, (4, index, age))
                late = WITHIN + 1
                median = statistics.median(late if delay is None else delay for delay in delays)
                found.append(
                    {
                        "line": name,
                        "departure": size,
                        "afterTests": age,
                        "clones": clones,
                        "caught": round(sum(delay is not None for delay in delays) / clones, 4),
                        "medianTests": None if median >= late else median,
                    }
                )
    return found


def run(clones: int, seeds: int, jobs: int) -> Dict[str, Any]:
    start, worlds = lawful(clones, jobs)
    with starting_at(start):
        real = {
            case.name: histories(case, max(2, seeds // 10) if case is _sim.DENSE else seeds)
            for case in _sim.CASES
        }
    return {
        "codeDigest": _pin.code_digest(),
        "target": "the upper end of the 95% interval is at or under 1 in 1,000 whole clones",
        "clones": clones,
        "seeds": {
            "lawful": "numpy default_rng([set, world, batch]), worlds and batches of "
            f"{_counts.BATCH} clones counted from 0 in their order",
            "sets": list(SETS),
            "drawnScores": "default_rng([3, line])",
            "power": "default_rng([4, line, afterTests])",
            "histories": "each case from seed 0 to its number of clones less 1",
        },
        "tests": _counts.TESTS,
        "start": start,
        "lawful": worlds,
        "drawnScores": drawn_shapes(max(100_000, clones)),
        "histories": real,
        "power": {
            "within": WITHIN,
            "lines": 2,
            "departures": power(start, max(2_000, clones // 10)),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--clones", type=int, default=100_000, help="lawful clones drawn, for each world and set"
    )
    parser.add_argument(
        "--histories", type=int, default=300, help="real continuations of each case"
    )
    parser.add_argument("--jobs", type=int, default=1, help="processes that draw the lawful clones")
    parser.add_argument(
        "--write", action="store_true", help="rewrite stat_limits.py and limits_run.json"
    )
    arguments = parser.parse_args()
    if upper(0, arguments.clones) > TARGET:
        parser.error(
            f"{arguments.clones} clones cannot show a rate of 1 in 1,000: 3,700 or more can"
        )
    record = run(arguments.clones, arguments.histories, arguments.jobs)
    text = json.dumps(record, indent=2, sort_keys=True) + "\n"
    print(text, end="")
    if arguments.write:
        start = record["start"]
        starts = {stat_lines.TRANSITIONS_LINE: start, stat_lines.ENDS: start}
        _pin.PIN.write_text(_pin.render(starts, record["tests"], record["codeDigest"]), "utf-8")
        RECORD.write_text(text, "utf-8")


if __name__ == "__main__":
    main()
