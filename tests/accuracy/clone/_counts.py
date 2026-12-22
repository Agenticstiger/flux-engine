# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Lawful clones drawn as counts: the simulation that sets where the limits of ``clone verify``'s statistical lines start.

A limit that holds at most 1 lawful clone in 1,000 needs about 100,000 clones over a thousand tests to
set, far more than the continuation can make. So the counts of each test are drawn here from the law
itself (the ends of a test as a Poisson count, the changes that left a level as a multinomial one)
and scored as the lines score them: the G of the cells scaled to its mean by the shipped function, the
shipped tail and normal score, the shipped growth of the limit. ``test_limits.py`` holds this arithmetic to the shipped classes on the same counts, and
the real continuations of :mod:`tests.accuracy.clone._sim` check that their scores have the shape drawn here.

A test is made as soon as it can be, so the least a test holds is an ends variance of five and cells that
expect five, where the counts are most skewed, and most worlds stand there. Ten even changes can match their
law exactly and then score the floor, which pulls their scores down; eleven never can. One world has a
transitions table of hundreds of levels, where a small error in the mean of every group's G would add up,
and two have many lines of ends, whose skewed scores share a rate by ``ln(lines)`` less than fully.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np

from flux_engine.clone import stat_lines
from flux_engine.clone.stat_limits import LIMITS
from flux_engine.clone.stat_math import chi2_sf, mean_g, upper_normal_score

#: The tests each line makes: twenty years of weekly windows.
TESTS = 1040
#: The clones simulated at once.
BATCH = 25_000


@dataclass(frozen=True)
class Ends:
    """An ends line whose every test expects *expected* ends."""

    expected: float


@dataclass(frozen=True)
class Changes:
    """A transitions line whose every test holds these groups.

    A group is how many levels are like it, the changes that left each, and their row. A row that many levels
    share has two levels, so that the groups can be drawn by how many of them took each split.
    """

    groups: Tuple[Tuple[int, int, Tuple[float, ...]], ...]


Line = Union[Ends, Changes]


@dataclass(frozen=True)
class World:
    """One lawful clone: its statistical lines."""

    name: str
    lines: Tuple[Line, ...]


def _rows(changes: int) -> Changes:
    """Six levels left, as the two tracked columns of the continuation's test world have."""
    rows = ((0.6, 0.4), (0.5, 0.5), (0.5, 0.5), (0.7, 0.3), (0.5, 0.5), (0.5, 0.5))
    return Changes(tuple((1, changes, row) for row in rows))


WORLDS: Tuple[World, ...] = (
    World("one line, 5 ends a test", (Ends(5.0),)),
    World("one line, 1 group of 10 changes", (Changes(((1, 10, (0.5, 0.5)),)),)),
    World("one line, 1 group of 11 changes", (Changes(((1, 11, (0.5, 0.5)),)),)),
    World("one line, 6 groups of 17 changes", (_rows(17),)),
    World(
        "one line, 1 group of 30 changes to 4 levels",
        (Changes(((1, 30, (0.4, 0.23, 0.2, 0.17)),)),),
    ),
    World(
        "one line, 500 groups of 10 to 17 changes",
        (Changes(((300, 10, (0.5, 0.5)), (200, 17, (0.7, 0.3)))),),
    ),
    World("two lines, few of each", (_rows(17), Ends(5.0))),
    World("two lines, many of each", (_rows(100), Ends(50.0))),
    World("eight lines, few of each", (_rows(17), Ends(5.0)) * 4),
    World("eight lines, 5 ends a test in each", (Ends(5.0),) * 8),
    World("24 lines, 5 ends a test in each", (Ends(5.0),) * 24),
)


def _score_table(df: int) -> Tuple[Any, Any]:
    """The shipped score of a G on *df* degrees of freedom, on a grid of G fine enough to read between.

    The score is steepest where G is near zero, so the points stand closest there.
    """
    grid = (df + 14.0 * math.sqrt(2.0 * df) + 80.0) * np.linspace(0.0, 1.0, 10_000) ** 2
    scores = [
        max(stat_lines._LOWEST_SCORE, upper_normal_score(chi2_sf(float(g), df))) for g in grid
    ]
    return grid, np.array(scores)


def _g_of(changes: int, expected: Sequence[float]) -> List[Any]:
    """For each level of a row, what each count of it adds to the scaled G of a group of *changes*."""
    assert min(expected) >= stat_lines.MIN_EXPECTED, "a cell the lines would pool"
    scale = (len(expected) - 1) / mean_g(expected)
    seen, tables = np.arange(changes + 1.0), []
    for hoped in expected:
        table = np.zeros(changes + 1)
        table[1:] = 2.0 * scale * seen[1:] * np.log(seen[1:] / hoped)
        tables.append(table)
    return tables


def _shifted(row: Tuple[float, ...], departure: float) -> List[float]:
    """*row* with *departure* moved from its least to its most likely level."""
    drawn = list(row)
    least, most = drawn.index(min(drawn)), len(drawn) - 1 - drawn[::-1].index(max(drawn))
    moved = min(departure, drawn[least])
    drawn[least] -= moved
    drawn[most] += moved
    return drawn


def _split(rng: Any, left: Any, shares: Sequence[float]) -> List[Any]:
    """*left* things in each clone split by *shares*: a multinomial draw, one binomial at a time."""
    found, share_left = [], 1.0
    for share in shares[:-1]:
        counts = rng.binomial(left, min(1.0, share / share_left))
        found.append(counts)
        left, share_left = left - counts, share_left - share
    return [*found, left]


class Scorer:
    """The scores of one line: the counts of a test drawn for many clones at once, and what they score."""

    def __init__(self, line: Line) -> None:
        self.line = line
        self.tables: List[Any] = []
        if isinstance(line, Ends):
            return
        df = 0
        for times, changes, row in line.groups:
            tables = _g_of(changes, [changes * share for share in row])
            if times > 1:
                assert len(row) == 2, "a row that many levels share has two levels"
                self.tables.append(tables[0] + tables[1][::-1])
            else:
                self.tables.append(tables)
            df += times * (len(row) - 1)
        self.grid, self.scores = _score_table(df)

    def counts(self, rng: Any, clones: int, departure: float = 0.0) -> List[Any]:
        """The counts of one test in each clone.

        For ends, the ends. For each group of changes, the changes into each level; for a group that many levels
        share, how many of them sent 0, 1, 2 and so on of their changes into the first level. A *departure* of 0
        is the law. For ends it is the share by which the hazard is above the law's; for changes the points of
        each row moved from its least to its most likely level.
        """
        if isinstance(self.line, Ends):
            return [rng.poisson(self.line.expected * (1.0 + departure), clones)]
        found = []
        for times, changes, row in self.line.groups:
            drawn = _shifted(row, departure)
            total = changes
            if times > 1:
                first, total = drawn[0], times
                drawn = [
                    math.comb(changes, k) * first**k * (1.0 - first) ** (changes - k)
                    for k in range(changes + 1)
                ]
            found.extend(_split(rng, np.full(clones, total), drawn))
        return found

    def score(self, counts: Sequence[Any]) -> Any:
        if isinstance(self.line, Ends):
            return (counts[0] - self.line.expected) / math.sqrt(self.line.expected)
        total: Any = 0.0
        place = 0
        for (times, changes, row), table in zip(self.line.groups, self.tables, strict=True):
            if times > 1:
                for split in range(changes + 1):
                    total = total + table[split] * counts[place + split]
                place += changes + 1
            else:
                for level in range(len(row)):
                    total = total + table[level][counts[place + level]]
                place += len(row)
        return np.interp(np.maximum(total, 0.0), self.grid, self.scores)

    def draw(self, rng: Any, clones: int, departure: float = 0.0) -> Any:
        return self.score(self.counts(rng, clones, departure))


def _name(line: Line) -> str:
    return stat_lines.ENDS if isinstance(line, Ends) else stat_lines.TRANSITIONS_LINE


def growth(test: int, lines: int) -> float:
    """What the shipped limit adds to where it starts."""
    return stat_lines.limit_at(0.0, lines, test)


class Tracks:
    """The CUSUM of one line in many clones at once, by the arithmetic of the shipped one."""

    def __init__(self, line: Line, clones: int) -> None:
        self.rule = LIMITS[_name(line)]
        self.draw = Scorer(line).draw
        self.up = np.zeros(clones)
        self.down = np.zeros(clones)

    def add(self, scores: Any) -> Any:
        self.up = np.maximum(0.0, self.up + scores - self.rule.k)
        if self.rule.two_sided:
            self.down = np.maximum(0.0, self.down - scores - self.rule.k)
        return np.maximum(self.up, self.down)


def peaks(world: World, clones: int, seed: Sequence[int], marks: Sequence[int]) -> Dict[int, Any]:
    """For each clone, the highest any line's CUSUM stood above the growth of its limit, by each of *marks* tests.

    A clone fails under limits that start at ``s`` exactly when its value is above ``s``.
    """
    found: Dict[int, List[Any]] = {mark: [] for mark in marks}
    for batch, first in enumerate(range(0, clones, BATCH)):
        held = min(BATCH, clones - first)
        rng = np.random.default_rng([*seed, batch])
        tracks = [Tracks(line, held) for line in world.lines]
        peak = np.full(held, -np.inf)
        for test in range(1, max(marks) + 1):
            above = growth(test, len(world.lines))
            for track in tracks:
                np.maximum(peak, track.add(track.draw(rng, held)) - above, out=peak)
            if test in found:
                found[test].append(peak.copy())
    return {mark: np.concatenate(parts) for mark, parts in found.items()}


def delays(
    line: Line,
    departure: float,
    age: int,
    start: float,
    clones: int,
    within: int,
    seed: Sequence[int],
) -> List[Optional[int]]:
    """The tests each clone takes to fail once *departure* starts after *age* lawful tests, in a clone of two lines."""
    rng = np.random.default_rng([*seed])
    track = Tracks(line, clones)
    first = np.zeros(clones, dtype=int)
    for test in range(1, age + within + 1):
        height = track.add(track.draw(rng, clones, departure if test > age else 0.0))
        if test > age:
            first[(first == 0) & (height > start + growth(test, 2))] = test - age
    return [int(value) or None for value in first]
