# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The limits of the statistical window lines of ``clone verify`` are the ones the simulation set (ADR 0043 section 8).

``limits_run.json`` is the record ``set_limits.py`` writes: the seeds, the lawful clones, where the limits start, the
clones that fail under them and what the lines catch. These tests hold the shipped limits to that record, hold the
simulation's arithmetic to the shipped classes, and replay a part of the record.

Pass criteria, deterministic (the seeds are fixed):

* ``flux_engine.clone.stat_limits`` holds exactly the start the record names, and the record, the pin and the code
  here all have the same digest;
* in every world, on both sets of at least 100,000 lawful clones, the upper end of the 95% interval of the share
  that ever fails is at or under 1 in 1,000 whole clones;
* the scores and the CUSUM the simulation makes from counts are the ones the shipped classes make from the same counts;
* other lawful clones, 4,000 of each world over 260 tests, fail no more often than 1 in 1,000 allows
  with a chance of one in a million;
* no real continuation of the record failed, and their scores have the mean and spread of the law: a mean within
  0.1 of zero for ends and no more than 0.1 above it for transitions (counts that match exactly score the floor,
  which pulls a small line down), and a standard deviation within 0.2 of one;
* the first 10 seeds of three cases, continued again by the code here, do not fail, and together their ends stand
  within four standard deviations of the law and their transitions no more than four above it: a change of
  the continuation's draws, which the digest does not cover, shows here;
* each departure the record measured is caught again by 1,000 other clones within 0.08 of the recorded share.
"""

from __future__ import annotations

from tests.accuracy.harness.deps import require

require("scipy")

import json  # noqa: E402
from fractions import Fraction  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any, Dict  # noqa: E402

import numpy as np  # noqa: E402
import pytest  # noqa: E402
from scipy import stats  # noqa: E402

from flux_engine.clone import stat_lines  # noqa: E402
from flux_engine.clone.stat_limits import CODE_DIGEST, LIMITS, TESTS  # noqa: E402
from flux_engine.generator.history import level_table  # noqa: E402
from tests.accuracy.clone import _counts, _pin, _sim, set_limits  # noqa: E402

RECORD = Path(__file__).resolve().parent / "limits_run.json"


@pytest.fixture(scope="module")
def record() -> Dict[str, Any]:
    held: Dict[str, Any] = json.loads(RECORD.read_text("utf-8"))
    return held


def test_the_shipped_limits_are_the_ones_the_record_names(record: Dict[str, Any]) -> None:
    assert record["tests"] == TESTS == _counts.TESTS
    assert {limit.start for limit in LIMITS.values()} == {record["start"]}
    assert record["codeDigest"] == CODE_DIGEST == _pin.code_digest()


def test_at_most_one_lawful_clone_in_a_thousand_ever_fails_in_every_world(
    record: Dict[str, Any],
) -> None:
    assert record["clones"] >= 100_000
    assert set(record["lawful"]) == {world.name for world in _counts.WORLDS}
    for name, world in record["lawful"].items():
        assert len(world["sets"]) == 2
        for held in world["sets"]:
            alarms = held["alarmsByTests"][str(TESTS)]
            assert set_limits.upper(alarms, record["clones"]) <= 1e-3, name


@pytest.mark.parametrize("world", _counts.WORLDS, ids=lambda world: world.name)
def test_the_simulation_scores_counts_as_the_shipped_lines_do(world: _counts.World) -> None:
    clones = 10
    for index, line in enumerate(world.lines[:2]):
        scorer, tracks = _counts.Scorer(line), _counts.Tracks(line, clones)
        shipped = [
            stat_lines._Cusum(LIMITS[_counts._name(line)], len(world.lines)) for _ in range(clones)
        ]
        rng = np.random.default_rng([9, index])
        for test in range(1, 16):
            counts = scorer.counts(rng, clones)
            scores = scorer.score(counts)
            heights = tracks.add(scores)
            for clone, cusum in enumerate(shipped):
                score = _shipped_score(line, [int(seen[clone]) for seen in counts])
                assert score == pytest.approx(scores[clone], abs=2e-3)
                cusum.add(float(scores[clone]))
                assert cusum.height == pytest.approx(heights[clone], abs=1e-9)
                start = cusum.rule.start
                assert cusum.limit == pytest.approx(
                    start + _counts.growth(test, len(world.lines)), abs=1e-12
                )


def _shipped_score(line: _counts.Line, counts: Any) -> float:
    if isinstance(line, _counts.Ends):
        ends = object.__new__(stat_lines._Ends)
        ends.held = stat_lines._Tally()
        ends.held.seen, ends.held.mean, ends.held.spread = counts[0], line.expected, line.expected
        score = ends.score()[0]
    else:
        held, place, group = stat_lines._Transitions(), 0, 0
        for times, changes, row in line.groups:
            table = level_table([(str(i), Fraction(str(share))) for i, share in enumerate(row)])
            if times > 1:
                splits = [
                    (first, changes - first)
                    for first in range(changes + 1)
                    for _ in range(counts[place + first])
                ]
                place += changes + 1
            else:
                splits = [tuple(counts[place : place + len(row)])]
                place += len(row)
            for split in splits:
                entering = [str(level) for level, count in enumerate(split) for _ in range(count)]
                for entity, name in enumerate(entering):
                    held.add(entity, (0, str(group), ()), name, table)
                group += 1
        score = held.score()[0]
    assert score is not None
    return score


@pytest.mark.parametrize("index", range(len(_counts.WORLDS)))
def test_other_lawful_clones_fail_no_more_often_than_the_target(index: int) -> None:
    clones, tests = 4_000, 260
    peak = _counts.peaks(_counts.WORLDS[index], clones, (5, index), (tests,))[tests]
    failed = int((peak > LIMITS["ends"].start).sum())
    assert failed <= stats.binom.ppf(1 - 1e-6, clones, 1e-3)


def test_no_real_continuation_of_the_record_failed_and_their_scores_follow_the_law(
    record: Dict[str, Any],
) -> None:
    assert set(record["histories"]) == {case.name for case in _sim.CASES}
    for name, held in record["histories"].items():
        assert held["failed"] == 0, name
        for line, shape in held["lines"].items():
            low = -0.1 if line == "ends" else -1.0
            assert low <= shape["mean"] <= 0.1 and abs(shape["sd"] - 1.0) <= 0.2, (name, line)


@pytest.mark.parametrize("case", _sim.CASES[:3], ids=lambda case: case.name)
def test_the_first_seeds_of_a_case_do_not_fail_or_drift_from_the_law(case: _sim.Case) -> None:
    lines = [line for seed in range(10) for window in _sim.lines_of(seed, case) for line in window]
    assert all(line.status != "fail" for line in lines)
    ends = [line for line in lines if line.name == "ends" and line.score is not None]
    gap = sum(line.counts["ends"] - line.counts["expected"] for line in ends)
    assert abs(gap) <= 4 * sum(line.counts["variance"] for line in ends) ** 0.5
    moves = [line.score for line in lines if line.name == "transitions" and line.score is not None]
    assert sum(moves) <= 4 * len(moves) ** 0.5


def test_the_lines_catch_what_the_record_says_they_catch(record: Dict[str, Any]) -> None:
    held = {
        (item["line"], item["departure"], item["afterTests"]): item
        for item in record["power"]["departures"]
    }
    assert len(held) == sum(len(sizes) for _, _, sizes in set_limits.DEPARTURES) * 2
    for name, line, sizes in set_limits.DEPARTURES:
        for size in sizes:
            for age in set_limits.AGES:
                delays = _counts.delays(
                    line, size, age, record["start"], 1_000, set_limits.WITHIN, (6, age)
                )
                caught = sum(delay is not None for delay in delays) / 1_000
                assert abs(caught - held[(name, size, age)]["caught"]) <= 0.08, (name, size, age)
