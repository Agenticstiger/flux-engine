# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The law in force over a clone's time: what entries change, and how a change reaches a draw.

A continuation draws every length, end and reason from one stored uniform per version (KERNEL-SPEC-2
section 8.8). An entry never adds a draw. It changes the law those draws are read under:

* a **multiplier** on the hazard of ending (``end.hazardPerYear``) or on the rate at which an
  exponential dwell ends a version (``dwell.rate``) scales the rate from an instant on. A version
  already open is re-timed by a change of time on its one recorded quantile: it ends when the
  cumulative hazard, under the multiplier in force on each piece of its life, reaches
  ``-ln(1 - u)``. The arithmetic is the kernel's own binary64, piece by piece, so a multiplier of 1
  on every piece gives the kernel's draw bit for bit (:func:`time_changed`).
* a **row** (``transitions.<column>``) replaces the row of ``transitions`` of one level, from an
  instant on. It is read when a change happens, so nothing already drawn moves.

A piece starts at an instant the clone gives (in the chain's unit): past every step the clone has
already taken, so an entry never moves a change a tick has drawn. A group is the levels of the
columns an entry names at the start of the version; the law of a group is its latest entry's, from
that entry's tick on.

The module reads no entry and no file: :class:`Law` holds what an entry log compiles to, and the
continuation asks it. A :class:`Law` with no schedule changes nothing.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from operator import itemgetter
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from flux_engine.core.kernel2 import log_basic
from flux_engine.generator.history import LevelTable
from flux_engine.seam.contract import LogicalKind

__all__ = [
    "DWELL",
    "HAZARD",
    "TRANSITIONS",
    "Law",
    "Schedule",
    "boundary_unit",
    "cumulative_hazard",
    "time_changed",
]

#: The paths a continuation's parameters have under its emit (``<exposeId>.<path>`` in ``open``).
HAZARD = "end.hazardPerYear"
DWELL = "dwell.rate"
TRANSITIONS = "transitions."

_DAY_MS = 86_400_000
_TWO_POW_MINUS_53 = 2.0**-53


def cumulative_hazard(u53: int) -> float:
    """``-ln(1 - u)`` in the kernel's binary64: the cumulative hazard a version's recorded quantile stands for."""
    return -log_basic(1.0 - float(u53) * _TWO_POW_MINUS_53)


def time_changed(
    hazard: float, rate: float, origin: int, pieces: Sequence[Tuple[float, float]]
) -> Optional[float]:
    """The time, from *origin*, at which *hazard* has accumulated at *rate* scaled by the pieces.

    *pieces* are ``(start, multiplier)`` in rising order of start, both as binary64; the multiplier
    before the first is 1. The result is a real number of units, never below 0, and ``None`` when
    the multiplier at the end of the pieces is 0 and the hazard is not reached. With every
    multiplier 1 it is ``hazard / rate``, as the kernel divides it.
    """
    position = float(origin)
    multiplier = 1.0
    index = 0
    while index < len(pieces) and pieces[index][0] <= position:
        multiplier = pieces[index][1]
        index += 1
    remaining = hazard
    while True:
        lam = rate * multiplier
        if index < len(pieces):
            start = pieces[index][0]
            span = start - position
            if lam > 0.0 and remaining <= lam * span:
                return (position - origin) + remaining / lam
            remaining -= lam * span
            position = start
            multiplier = pieces[index][1]
            index += 1
            continue
        if lam <= 0.0:
            return None
        return (position - origin) + remaining / lam


def boundary_unit(kind: LogicalKind, g_ms: int, tick_ms: int, tick: int) -> int:
    """The first instant, in the chain's unit, that tick *tick* can hold: one past the end of the tick before it.

    Tick ``k`` covers ``(G + (k - 1) t, G + k t]``. A TIMESTAMP chain counts milliseconds, so the
    first instant is one millisecond past the start. A DATE chain counts days, each at its
    midnight, so it is the first day whose midnight is past the start. A clone's law starts later
    still when its streams look ahead past a tick's end (``run._World.boundary``).
    """
    start = g_ms + (tick - 1) * tick_ms
    if kind is LogicalKind.DATE:
        return start // _DAY_MS + 1
    return start + 1


@dataclass(frozen=True)
class Schedule:
    """One parameter's law over time: the places of the levels that form a group, and each group's pieces.

    ``groups`` maps a group (its levels, in the order of ``by``) to its pieces in rising order of
    start. A piece's value is a multiplier (a ``Fraction``) for a rate, or for a row the table of
    its draw (``None`` returns the group to the bundle's row).
    """

    by: Tuple[int, ...]
    groups: Mapping[Tuple[str, ...], Tuple[Tuple[int, Any], ...]]


class Law:
    """What a continuation's draws are read under; empty until an entry log says otherwise."""

    def __init__(self) -> None:
        self._schedules: Dict[str, Schedule] = {}
        self._floats: Dict[Tuple[str, Tuple[str, ...]], Tuple[Tuple[float, float], ...]] = {}

    def set(self, schedules: Mapping[str, Schedule]) -> None:
        """Replace the law: the new schedules, nothing kept of the old."""
        self._schedules = dict(schedules)
        self._floats = {}

    @property
    def active(self) -> bool:
        """Whether any schedule is set."""
        return bool(self._schedules)

    def schedule(self, path: str) -> Optional[Schedule]:
        return self._schedules.get(path)

    def _pieces(self, path: str, levels: Sequence[str]) -> Tuple[Tuple[int, Any], ...]:
        schedule = self._schedules.get(path)
        if schedule is None:
            return ()
        group = tuple(levels[place] for place in schedule.by)
        return schedule.groups.get(group, ())

    def multiplier_pieces(
        self, path: str, levels: Sequence[str]
    ) -> Tuple[Tuple[float, float], ...]:
        """The pieces of the multiplier of the group *levels* belongs to, as binary64 ``(start, multiplier)``; ``()`` for none."""
        schedule = self._schedules.get(path)
        if schedule is None:
            return ()
        group = tuple(levels[place] for place in schedule.by)
        key = (path, group)
        found = self._floats.get(key)
        if found is None:
            found = tuple(
                (float(start), float(value)) for start, value in schedule.groups.get(group, ())
            )
            self._floats[key] = found
        return found

    def row_piece(
        self, path: str, levels: Sequence[str], instant: int
    ) -> Tuple[int, Optional[LevelTable]]:
        """The group's latest row piece at *instant*: where it starts and its table, ``None`` for the bundle's row."""
        pieces = self._pieces(path, levels)
        place = bisect_right(pieces, instant, key=itemgetter(0))
        return pieces[place - 1] if place else (0, None)

    def row_at(self, path: str, levels: Sequence[str], instant: int) -> Optional[LevelTable]:
        """The table the group's latest row piece at *instant* gives, or ``None`` for the bundle's row."""
        return self.row_piece(path, levels, instant)[1]

    def may_add_steps(self) -> bool:
        """Whether some entry, in force now or before, is of a kind that can give an entity more steps.

        That is a multiplier above 1 on the dwell's rate, one below 1 on the hazard of ending, or a row.
        It says only that an entry may be why a tick passed the cap: the bundle's own dwell may be.
        """
        return any(
            (path == DWELL and value > 1)
            or (path == HAZARD and value < 1)
            or (path.startswith(TRANSITIONS) and value is not None)
            for path, schedule in self._schedules.items()
            for pieces in schedule.groups.values()
            for _, value in pieces
        )

    def paths(self) -> List[str]:
        return sorted(self._schedules)
