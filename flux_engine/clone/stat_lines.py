# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The statistical lines of a window of ``clone verify`` (ADR 0043 section 8): transitions and ends.

A clone draws every change and end from the law its continuation declares, so a window's counts
should follow that law. This module counts what a window's steps did and what the law in force
expected of them, and scores the gap. It reads the steps a verify regenerates
(:meth:`~flux_engine.clone.verify._Pair.observe` passes each one), never a stored row. It holds a
current version for each entity, a number for each level an entity has left, and a counter for each test that
still waits. A change of a level few entities leave can open a test of its own, so in the worst case that
grows with the changes, never with the width of their rows.

* **Transitions.** Each change of a tracked column moves a level by one draw over the row of
  ``transitions`` of the level it leaves, a row an entry may have replaced from an instant on
  (:meth:`~flux_engine.clone.law.Law.row_piece`). Changes are grouped by the column and the level they
  leave, and those an entry's row gave are kept apart from the bundle's and from every other entry's. The
  level, the other levels an entry names and the law in force are all known before a change is drawn, so
  the grouping selects on nothing the draw decides, and the changes of a group are all draws of one row. The
  expected count of each level they enter is its exact probability (an integer over ``2**53``) times the changes. Cells
  that expect fewer than five are pooled (:func:`~flux_engine.clone.stat_math.pool_cells`), the G
  statistic of each group is scaled so that its mean under the law is its degrees of freedom
  (:func:`~flux_engine.clone.stat_math.mean_g`), the groups are added, and the upper tail of the sum
  under the chi-square law is the window's probability, scored as a normal ``z``.
* **Ends.** A version ends at ``origin + max(1, round(T))`` for ``T`` the time at which the declared
  hazard, scaled by the pieces of the law in force, has accumulated one exponential draw, and an end
  at the instant of a change wins. Each instant a version stands at risk therefore has the exact
  hazard ``1 - exp(-L)`` for ``L`` the hazard accumulated over the half unit either side of it (the
  first instant counts from the origin to one and a half units), and the ends counted in a window
  are compared with the sum of those hazards over the instants at risk: ``z = (O - E) / sqrt(V)``
  with ``V`` the sum of ``q (1 - q)``. The sums over an interval are differences of prefix sums over the
  pieces of the law (:class:`_Hazard`), so a version costs a few bisections a window however many
  entries the log holds.

**What waits.** A window with too little to test is ``not-checked``, never a pass, and its counts wait
for the next one: a group of changes until its rows expect two cells of five, the ends until their
variance is five. Whether a group can be tested must not depend on where its changes went, or the
groups tested would be the unusual ones. Counting changes would not do: an entity leaves a level a second
time only if it came back, which its first change decided. So a test counts an entity once for each level
it leaves, and its next change from that level waits for the level's next test. A level that fewer
than about ten entities ever leave is never tested, and nor is an entry's row that gave fewer changes than
that before another replaced it: such changes stay in the count of those waiting, which the line gives
beside the changes it tested. The ends wait on the exposure carried, not on how
many fell. An entity whose event
waits for its record time (a declared lag) is not looked at past that event, so its exposure is
counted up to there and no further, and a step seen after its window closed counts in the window
still open: ends and the exposure they fell in always move together. The last window of a verify is
not scored while it is partial, so a verify of the same clone at any length scores the same windows
and gives them the same scores.

**When a line fails.** Each line's scores are the input of a CUSUM over the tests of one verify, whose
limit rises with the number of tests and lines (:func:`limit_at`). In a lawful clone the chance that a
window's CUSUM passes ``h`` falls about as ``exp(-h)`` (a little slower for ends at small counts, whose
scores are skewed), so under a fixed limit a clone that lives long
enough always alarms, and under a limit that rises by ``ln(n)`` the chances add up as the sum of
``1 / n``, which has no bound. Rising by ``2 ln(n)`` they add up as the sum of ``1 / n**2``, which has one, so
the rate settles as a clone ages. This is the shape of the time-varying threshold of Huang
and Veeravalli (arXiv 2408.05817, equation 7, with ``r = 2``). Their theorem 1 bounds the chance of ever
alarming under two conditions: the observations are independent, and the CUSUM is the one of the log
likelihood ratio. These scores meet neither in full (the windows of one clone share its versions, and
``z - 1/2`` is that ratio only for a normal score), so the theorem gives the shape alone, and where a
limit starts is set by simulating lawful clones over twenty years of weekly windows
(:mod:`flux_engine.clone.stat_limits`).

Reported numbers are rounded to :data:`PLACES` places; the status compares the unrounded values.
"""

from __future__ import annotations

import math
from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass, field
from typing import (
    Any,
    Container,
    Dict,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
    TypeVar,
    Union,
)

from flux_engine.clone.block import YEAR_DAYS
from flux_engine.clone.continuation import (
    CHANGE,
    END_CLOSE,
    END_FINAL,
    Continuation,
    EntityAtHorizon,
    Step,
)
from flux_engine.clone.law import HAZARD, TRANSITIONS
from flux_engine.clone.stat_limits import LIMITS, Limit
from flux_engine.clone.stat_math import (
    MIN_EXPECTED,
    chi2_sf,
    g_statistic,
    mean_g,
    pool_cells,
    upper_normal_score,
)
from flux_engine.seam.contract import LogicalKind

__all__ = [
    "ENDS",
    "PLACES",
    "TRANSITIONS_LINE",
    "Geometry",
    "StatBook",
    "StatLine",
    "limit_at",
    "lines_of",
]

TRANSITIONS_LINE = "transitions"
ENDS = "ends"

#: The places reported numbers are rounded to.
PLACES = 4

PASS = "pass"
FAIL = "fail"
NOT_CHECKED = "not-checked"

_TWO53 = 1 << 53
#: The lowest score of a G statistic. One far smaller than the law gives is no evidence against it, and
#: without a floor a single window whose counts happen to match would wipe a CUSUM that had risen.
_LOWEST_SCORE = -3.0
#: How a limit rises with the tests a line has made: by ``GROWTH * ln(n / FLAT_TESTS)`` past the first ``FLAT_TESTS``.
GROWTH = 2.0
FLAT_TESTS = 12
_DAY_MS = 86_400_000


@dataclass(frozen=True)
class Geometry:
    """Where the windows of a verify lie in the instants of a history's chain.

    A window is ``window_ms`` of ticks laid from ``G``; *last_tick* is the last tick verified. The
    chain counts days (a DATE chain, each at its midnight) or milliseconds. Tick ``k`` holds the
    instants whose time falls in ``(G + (k - 1) t, G + k t]``.
    """

    kind: LogicalKind
    g_ms: int
    tick_ms: int
    window_ms: int
    last_tick: int

    def _ms(self, instant: int) -> int:
        return instant * _DAY_MS if self.kind is LogicalKind.DATE else instant

    def window_of_instant(self, instant: int) -> int:
        """The window (from 1) of an instant after ``G``: the one of the tick that holds it."""
        tick = max(1, -((self.g_ms - self._ms(instant)) // self.tick_ms))
        return (tick * self.tick_ms + self.window_ms - 1) // self.window_ms

    def bounds(self, window: int) -> Optional[Tuple[int, int]]:
        """The first and last instant of *window* inside the verified ticks; ``None`` for a window with no tick."""
        first = (self.window_ms * (window - 1)) // self.tick_ms + 1
        last = min(self.last_tick, (self.window_ms * window) // self.tick_ms)
        if first > last:
            return None
        start, end = self.g_ms + (first - 1) * self.tick_ms, self.g_ms + last * self.tick_ms
        if self.kind is LogicalKind.DATE:
            return start // _DAY_MS + 1, end // _DAY_MS
        return start + 1, end

    def with_tick(self, window: int) -> int:
        """*window*, or the next one that holds a tick (under a tick over seven days some hold none)."""
        first = (self.window_ms * (window - 1)) // self.tick_ms + 1
        return (first * self.tick_ms + self.window_ms - 1) // self.window_ms

    @property
    def last_instant(self) -> int:
        """The last instant of the verified ticks."""
        end = self.g_ms + self.last_tick * self.tick_ms
        return end // _DAY_MS if self.kind is LogicalKind.DATE else end


@dataclass(frozen=True)
class StatLine:
    """One statistical line of one window: its status, score, CUSUM, limit, the tests it has made so far and its counts."""

    name: str
    stream: str
    status: str
    detail: str
    score: Optional[float] = None
    cusum: float = 0.0
    limit: float = 0.0
    tests: int = 0
    counts: Mapping[str, float] = field(default_factory=dict)

    def as_document(self) -> Dict[str, Any]:
        return {
            "line": self.name,
            "stream": self.stream,
            "status": self.status,
            "detail": self.detail,
            "score": None if self.score is None else round(self.score, PLACES),
            "cusum": round(self.cusum, PLACES),
            "limit": round(self.limit, PLACES),
            "tests": self.tests,
            "counts": {name: round(value, PLACES) for name, value in sorted(self.counts.items())},
        }


def limit_at(start: float, lines: int, tests: int) -> float:
    """The limit of a line's CUSUM after *tests* tests, in a clone that has *lines* statistical lines.

    ``start + ln(lines) + 2 ln(max(tests, 12) / 12)``. ``ln(lines)`` shares one false-alarm rate between the
    lines of a clone, and the last term keeps that rate for a clone of any age (see the module's text).
    """
    return start + math.log(max(1, lines)) + GROWTH * math.log(max(tests, FLAT_TESTS) / FLAT_TESTS)


def lines_of(cont: Continuation) -> Tuple[str, ...]:
    """The statistical lines a continued history has: transitions with a tracked column, ends with a hazard."""
    held = [TRANSITIONS_LINE] if cont.specs else []
    return (*held, ENDS) if cont.hazard is not None else tuple(held)


class _Cusum:
    """A tabular CUSUM over the scores of one line, test by test, under a limit that rises with the tests."""

    def __init__(self, limit: Limit, lines: int) -> None:
        self.rule = limit
        self.lines = lines
        self.tests = 0
        self.up = 0.0
        self.down = 0.0

    def add(self, score: float) -> None:
        self.tests += 1
        self.up = max(0.0, self.up + score - self.rule.k)
        if self.rule.two_sided:
            self.down = max(0.0, self.down - score - self.rule.k)

    @property
    def height(self) -> float:
        return max(self.up, self.down)

    @property
    def limit(self) -> float:
        return limit_at(self.rule.start, self.lines, self.tests)

    @property
    def alarm(self) -> bool:
        return self.height > self.limit


def _levels_of(table: Any) -> Dict[str, int]:
    """The levels a :class:`~flux_engine.generator.history.LevelTable` can give, with their probabilities over ``2**53``."""
    bounds = (0, *table.thresholds, _TWO53)
    found: Counter[str] = Counter()
    for place, name in enumerate(table.names):
        found[name] += bounds[place + 1] - bounds[place]
    return {name: numerator for name, numerator in found.items() if numerator}


_Scored = Tuple[Optional[float], str, Dict[str, float]]


class _Group:
    """The changes one row gave in one test: how many, and how many of them entered each level."""

    __slots__ = ("table", "changes", "seen")

    def __init__(self, table: Any) -> None:
        self.table = table
        self.changes = 0
        self.seen: Counter[str] = Counter()

    def cells(self, row: Mapping[str, int]) -> List[Tuple[str, float, float]]:
        """``(level, seen, expected)`` of each level of *row*, the probabilities of the group's table."""
        return [
            (name, float(self.seen.get(name, 0)), row[name] * self.changes / _TWO53)
            for name in sorted(row)
        ]


#: The entry's row a change drew from: the instant it is in force from and the levels it is for. Empty for the bundle's.
_Given = Union[Tuple[()], Tuple[int, Tuple[str, ...]]]
#: A row changes drew from: the column's place, the level they left, and the entry that gave the row.
_Left = Tuple[int, str, _Given]
#: A change: the entity, the row it drew from, the level it entered and the table of that row.
_Move = Tuple[int, _Left, str, Any]


class _Transitions:
    """The changes not tested yet, by the row they drew from and by the test of that row they wait for.

    An entity is in one test of a row at most once, in the first it is not in yet. Whether it is in a test
    then depends on where it went in earlier ones and not in this, so a test may be made as soon as it
    is large enough. A change is only counted; its row is expanded into its levels when the counts are
    read and is not kept, so a wide row costs no more for having many changes or many tests that wait.
    """

    def __init__(self) -> None:
        self.groups: Dict[Tuple[_Left, int], _Group] = {}
        #: The changes the groups hold.
        self.waiting = 0
        #: The first test of each row still open, and for each entity the first test of a row it is not in.
        self.open: Dict[_Left, int] = {}
        self.turns: Dict[Tuple[int, _Left], int] = {}
        #: The groups that gained a change since they were last looked at: no other can have become large enough.
        self.grown: Set[Tuple[_Left, int]] = set()
        #: Changes into a level their own row gives no probability. The law cannot make one, so one is proof.
        self.impossible = 0

    def add(self, entity: int, left: _Left, entered: str, table: Any) -> None:
        """Count one change; every change of one *left* drew from the same *table*."""
        turn = max(self.open.get(left, 0), self.turns.get((entity, left), 0))
        self.turns[(entity, left)] = turn + 1
        key = (left, turn)
        group = self.groups.get(key)
        if group is None:
            group = self.groups[key] = _Group(table)
        group.seen[entered] += 1
        group.changes += 1
        self.waiting += 1
        self.grown.add(key)

    def _take(self, key: Tuple[_Left, int]) -> int:
        """Drop the group of *key*, and give how many changes it held."""
        changes = self.groups.pop(key).changes
        self.waiting -= changes
        return changes

    def _lawful(self, key: Tuple[_Left, int], row: Mapping[str, int]) -> bool:
        """Set aside the changes *row* cannot make, and whether the group of *key* has any left to test."""
        group = self.groups[key]
        for name in [name for name in group.seen if name not in row]:
            stray = group.seen.pop(name)
            group.changes -= stray
            self.waiting -= stray
            self.impossible += stray
        if len(row) < 2 or not group.changes:
            self._take(key)  # one level is certain: nothing to test
            return False
        return True

    def score(self) -> _Scored:
        """``(z, detail, counts)`` of the groups that can be tested, which are taken; ``None`` when none can.

        A group can be tested when the expected counts of its row make two cells or more. Only which
        entities left the level decides that, never what they entered.
        """
        total, degrees, changes = 0.0, 0, 0
        rows: Dict[_Left, Dict[str, int]] = {}
        for key in sorted(self.grown):
            left, turn = key
            if left not in rows:
                rows[left] = _levels_of(self.groups[key].table)
            if not self._lawful(key, rows[left]):
                continue
            if self.groups[key].changes < 2 * MIN_EXPECTED:
                continue  # too few for two cells, whatever the row
            cells = pool_cells(self.groups[key].cells(rows[left]))
            if len(cells) < 2:
                continue
            statistic, df = g_statistic(cells)
            total += statistic * df / mean_g([hoped for _, hoped in cells])
            degrees += df
            changes += self._take(key)
            self.open[left] = max(self.open.get(left, 0), turn + 1)
        self.grown = set()
        impossible, self.impossible = self.impossible, 0
        counts = {
            "changes": float(changes + impossible),
            "g": total,
            "df": float(degrees),
            "waiting": float(self.waiting),
        }
        if impossible:
            counts["p"] = 0.0
            return (
                upper_normal_score(0.0),
                f"the law cannot make {impossible} of the changes",
                counts,
            )
        if degrees < 1:
            return None, f"too few changes to test, {self.waiting} waiting", counts
        probability = chi2_sf(total, degrees)
        counts["p"] = probability
        score = max(_LOWEST_SCORE, upper_normal_score(probability))
        held = changes + self.waiting
        return (
            score,
            f"G {total:.4f} on {degrees} degrees of freedom, {changes} of {held} changes tested",
            counts,
        )


class _Hazard:
    """The hazard of an end at each instant of the versions of one group, as prefix sums over the law's pieces.

    The instant ``i`` of a version that starts at ``o`` has the hazard accumulated over ``[i - 1/2, i + 1/2)``,
    and the first, ``o + 1``, over ``[o, o + 3/2)``, because the end instant is ``o + max(1, round(T))``. A
    piece starts on an instant, so past the first instant ``q`` is one value inside a piece and another
    on the instant a piece starts at. :meth:`upto` gives the sums of ``q`` and ``q (1 - q)`` from the base to
    an instant with one bisection, and a law that gains pieces at its end adds only those.
    """

    def __init__(self, rate: float, base: int) -> None:
        self.rate = rate
        self.base = base
        self.pieces: Tuple[Tuple[float, float], ...] = ()
        self.starts: List[int] = []
        self.values: List[float] = []
        self.sums: List[Tuple[float, float]] = []

    def follow(self, pieces: Tuple[Tuple[float, float], ...]) -> None:
        """Read the law's *pieces*: those added at the end, or all of them when an earlier one changed."""
        if pieces is self.pieces:
            return
        known = len(self.pieces)
        if pieces[:known] != self.pieces:
            self.starts, self.values, self.sums, known = [], [], [], 0
        for start, value in pieces[known:]:
            at = int(start)
            mean, spread = self.upto(at - 1)
            q = self._q(0.5 * self._multiplier(at - 1) + 0.5 * value)
            self.starts.append(at)
            self.values.append(value)
            self.sums.append((mean + q, spread + q * (1.0 - q)))
        self.pieces = pieces

    def _q(self, multiplier: float) -> float:
        return -math.expm1(-self.rate * multiplier)

    def _multiplier(self, instant: int) -> float:
        place = bisect_right(self.starts, instant)
        return self.values[place - 1] if place else 1.0

    def upto(self, instant: int) -> Tuple[float, float]:
        """The sums of ``q`` and of ``q (1 - q)`` over the instants after the base through *instant*, none of them a first one."""
        place = bisect_right(self.starts, instant)
        since, mean, spread, value = self.base, 0.0, 0.0, 1.0
        if place:
            since, value = self.starts[place - 1], self.values[place - 1]
            mean, spread = self.sums[place - 1]
        q = self._q(value)
        return mean + q * (instant - since), spread + q * (1.0 - q) * (instant - since)

    def over(self, origin: int, first: int, last: int) -> Tuple[float, float]:
        """The sums over the instants *first* to *last* of a version that starts at *origin*."""
        if first > last or self.rate <= 0.0:
            return 0.0, 0.0
        mean = spread = 0.0
        if first == origin + 1:
            q = self._q(self._multiplier(origin) + 0.5 * self._multiplier(origin + 1))
            mean, spread, first = q, q * (1.0 - q), first + 1
        if first <= last:
            (high, wide), (low, narrow) = self.upto(last), self.upto(first - 1)
            mean += high - low
            spread += wide - narrow
        return mean, spread


_Held = TypeVar("_Held")


def _through(windows: Dict[int, _Held], window: int) -> List[_Held]:
    """Take out of *windows* what each up to *window* holds, in order.

    Not *window* alone: where a tick is over seven days some windows hold no tick and are never closed,
    and a step seen late counts in the window after the last one closed, which may be such a one.
    """
    return [windows.pop(place) for place in sorted(windows) if place <= window]


class _Version:
    """One entity's current version: where its end draw counts from, its levels and the last instant booked at risk."""

    __slots__ = ("origin", "levels", "booked")

    def __init__(self, origin: int, levels: Tuple[str, ...]) -> None:
        self.origin = origin
        self.levels = levels
        self.booked = origin


class _Tally:
    """Ends seen, and the sums of the hazards of the instants they were looked for in."""

    __slots__ = ("seen", "mean", "spread")

    def __init__(self) -> None:
        self.seen = 0
        self.mean = 0.0
        self.spread = 0.0

    def merge(self, other: "_Tally") -> None:
        self.seen += other.seen
        self.mean += other.mean
        self.spread += other.spread


class _Ends:
    """The ends not tested yet, and the hazard of each instant they were looked for in.

    Each live version is booked up to the instant of its next step, and up to a window's end when the
    window closes, so a version costs one booking for each window it lives through. The
    regeneration a verify makes already advances every entity every tick, so this adds a fraction of
    the work it does.
    """

    def __init__(
        self, cont: Continuation, geometry: Geometry, states: Mapping[int, EntityAtHorizon]
    ) -> None:
        self.cont = cont
        self.geometry = geometry
        self.versions = {
            entity: _Version(cont.horizon, state.levels) for entity, state in states.items()
        }
        self.rates: Dict[Optional[str], float] = {}
        self.hazards: Dict[Tuple[float, Tuple[str, ...]], _Hazard] = {}
        self.windows: Dict[int, _Tally] = {}
        self.held = _Tally()
        #: The first window not closed yet: a step seen late counts in it.
        self.open = 1
        self.last_window = geometry.window_of_instant(geometry.last_instant)

    def _rate(self, levels: Sequence[str]) -> float:
        """The declared hazard of a version at *levels*, for each unit of the chain."""
        cont = self.cont
        assert cont.hazard is not None
        level = None if cont.hazard_place is None else levels[cont.hazard_place]
        found = self.rates.get(level)
        if found is None:
            per_year = cont.hazard.for_level(level)
            found = self.rates[level] = float(per_year / (YEAR_DAYS * cont.day))
        return found

    def _hazard(self, levels: Tuple[str, ...]) -> _Hazard:
        """The hazard of a version at *levels*, under the law as it stands now."""
        schedule = self.cont.law.schedule(HAZARD)
        group = () if schedule is None else tuple(levels[place] for place in schedule.by)
        rate = self._rate(levels)
        found = self.hazards.get((rate, group))
        if found is None:
            found = self.hazards[(rate, group)] = _Hazard(rate, self.cont.horizon)
        found.follow(self.cont.law.multiplier_pieces(HAZARD, levels))
        return found

    def _tally(self, window: int) -> _Tally:
        return self.windows.setdefault(window, _Tally())

    def book(self, version: _Version, through: int) -> None:
        """Book the instants after the version's last booked one, up to *through*, each into its window or the open one."""
        low, high = version.booked + 1, min(through, self.geometry.last_instant)
        version.booked = max(version.booked, through)
        if low > high:
            return
        hazard = self._hazard(version.levels)
        window = self.geometry.with_tick(max(self.open, self.geometry.window_of_instant(low)))
        while low <= high and window <= self.last_window:
            bounds = self.geometry.bounds(window)
            if bounds is not None and low <= bounds[1]:
                last = min(high, bounds[1])
                mean, spread = hazard.over(version.origin, low, last)
                tally = self._tally(window)
                tally.mean += mean
                tally.spread += spread
                low = last + 1
            window = self.geometry.with_tick(window + 1)

    def step(self, step: Step) -> None:
        version = self.versions.get(step.entity)
        if version is None:
            return
        self.book(version, step.start)
        if step.kind in (END_CLOSE, END_FINAL):
            if step.start <= self.geometry.last_instant:
                window = max(self.open, self.geometry.window_of_instant(step.start))
                self._tally(window).seen += 1
            del self.versions[step.entity]
            return
        version.origin = version.booked = step.start
        version.levels = step.levels

    def close(self, window: int, waiting: Container[int]) -> None:
        """Book every version up to the end of *window*, but for the entities *waiting*, and take its counts."""
        bounds = self.geometry.bounds(window)
        if bounds is not None:
            for entity, version in self.versions.items():
                if version.booked < bounds[1] and entity not in waiting:
                    self.book(version, bounds[1])
        for held in _through(self.windows, window):
            self.held.merge(held)
        self.open = window + 1

    def score(self) -> _Scored:
        """``(z, detail, counts)`` of the ends held, which are taken; ``None`` while their variance is too small."""
        held = self.held
        counts = {"ends": float(held.seen), "expected": held.mean, "variance": held.spread}
        if held.spread < MIN_EXPECTED:
            return None, "too little exposure to the hazard to test yet", counts
        self.held = _Tally()
        score = (held.seen - held.mean) / math.sqrt(held.spread)
        return score, f"{held.seen} ends where {held.mean:.4f} are expected", counts


class StatBook:
    """The statistical lines of one continued history, window by window.

    :meth:`observe` is told every step the history takes, in the order the continuation takes them;
    :meth:`close` gives the lines of one window, and windows are closed in rising order. *lines* is
    the number of statistical lines of the whole clone, which share its false-alarm rate.
    """

    def __init__(
        self,
        stream: str,
        cont: Continuation,
        states: Mapping[int, EntityAtHorizon],
        geometry: Geometry,
        lines: int,
    ) -> None:
        self.stream = stream
        self.cont = cont
        self.geometry = geometry
        self.names = lines_of(cont)
        self.windows: Dict[int, List[_Move]] = {}
        self.held = _Transitions()
        self.open = 1
        self.ends = _Ends(cont, geometry, states) if ENDS in self.names else None
        self._cusum = {name: _Cusum(LIMITS[name], lines) for name in self.names}

    def observe(self, step: Step, before: Tuple[str, ...]) -> None:
        """Count one step: a change of a tracked column by the row it drew from, an end by the hazard it stood under."""
        if step.kind == CHANGE and step.reason is not None:
            self._change(step, step.reason, before)
        if self.ends is not None:
            self.ends.step(step)

    def _row(self, place: int, before: Tuple[str, ...], instant: int) -> Tuple[_Given, Any]:
        """The row a change of the column at *place* drew from: the entry that gave it, and its table.

        Only a row an entry gave is told apart, by the levels the entry is for and the instant it is in force from. An
        entry on one group then leaves every level it does not name in one group, on the bundle's row.
        """
        spec, law = self.cont.specs[place], self.cont.law
        path = TRANSITIONS + spec.column
        schedule = law.schedule(path) if law.active else None
        if schedule is not None:
            start, table = law.row_piece(path, before, instant)
            if table is not None:
                return (start, tuple(before[other] for other in schedule.by)), table
        return (), spec.table_of(before[place])

    def _change(self, step: Step, place: int, before: Tuple[str, ...]) -> None:
        if step.start > self.geometry.last_instant:
            return
        given, table = self._row(place, before, step.start)
        window = max(self.open, self.geometry.window_of_instant(step.start))
        self.windows.setdefault(window, []).append(
            (step.entity, (place, before[place], given), step.levels[place], table)
        )

    def close(
        self, window: int, *, partial: bool = False, waiting: Container[int] = ()
    ) -> Tuple[StatLine, ...]:
        """The lines of *window*, after the CUSUM of each has taken its score.

        *waiting* holds the entities not looked at past their last step, whose event waits for its
        record time. A *partial* window, the last of a verify, shows its counts and is not scored.
        """
        for moves in _through(self.windows, window):
            for move in moves:
                self.held.add(*move)
        self.open = window + 1
        if self.ends is not None:
            self.ends.close(window, waiting)
        found: List[StatLine] = []
        for name in self.names:
            line = self.ends if name == ENDS and self.ends is not None else self.held
            score, detail, counts = line.score()
            if partial:
                score, detail = None, "the window is not complete"
            found.append(self._line(name, score, detail, counts))
        return tuple(found)

    def _line(
        self, name: str, score: Optional[float], detail: str, counts: Dict[str, float]
    ) -> StatLine:
        cusum = self._cusum[name]
        if score is None:
            status = NOT_CHECKED
        else:
            cusum.add(score)
            status = FAIL if cusum.alarm else PASS
        return StatLine(
            name, self.stream, status, detail, score, cusum.height, cusum.limit, cusum.tests, counts
        )
