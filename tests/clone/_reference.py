# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A second, plain evaluator of KERNEL-SPEC-2 section 8.8, written from the section and not from the engine.

It reads declarations as plain dictionaries, never the engine's entry classes, and draws through
``tests/kernel2/reference.py``'s Philox, ``categorical`` and ``exponential`` alone. Nothing of
``flux_engine.clone`` or of ``flux_engine.generator`` is imported: the tests hold the engine's
continuation to this module, and the vector file is computed by it.

A *spec* is the history as a dictionary: ``kind`` (``DATE`` or ``TIMESTAMP``), ``until`` as a unit
count (the horizon ``G`` in the chain's unit), ``length`` (a histogram), ``tracked`` (a list of
``{column, transitions}``), ``reasons`` (``{levels, levelWeights}`` or ``None``), ``untracked`` (a
decimal text or ``None``), ``end`` (``{mode, share, column, value}`` or ``None``) and ``chain``. A
*rule* is the continuation block's entry as a dictionary: ``dwell``, ``end`` and ``arrivals``, each
optional.
"""

from __future__ import annotations

import hashlib
from bisect import bisect_right
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from tests.kernel2 import reference as k2

SEPARATOR = b"\x1f"
TWO_53 = 1 << 53
TOP = 1 << 62
YEAR_DAYS = Fraction(3652425, 10000)
DAY_MS = 86_400_000


def label(path: Sequence[Any], ordinals: Sequence[int]) -> bytes:
    """KERNEL-SPEC-2 section 2's key label: the parts joined by the separator, ordinals empty."""
    return SEPARATOR.join(
        b"" if i in ordinals else str(part).encode() for i, part in enumerate(path)
    )


def digest(root: bytes, path: Sequence[Any], ordinals: Sequence[int]) -> bytes:
    material = k2.SEED_TREE_VERSION.encode() + k2.NUL + root + k2.NUL + label(path, ordinals)
    return hashlib.sha256(material).digest()


def stream_key(root: bytes, path: Sequence[Any], ordinals: Sequence[int]) -> Tuple[int, int]:
    found = digest(root, path, ordinals)
    return int.from_bytes(found[:8], "big"), int.from_bytes(found[8:16], "big")


def continue_path(sim: str, expose: str, entity: int, version: int) -> Tuple[Any, ...]:
    return ("sim", sim, "gen", expose, "continue", entity, version)


def draw(root: bytes, sim: str, expose: str, entity: int, version: int, position: int) -> int:
    """The ``uniform53`` at *position* of one version's ``continue`` path, at attempt 0."""
    key = stream_key(root, continue_path(sim, expose, entity, version), (5, 6))
    return k2.philox_block((entity, version, position, 0), key)[0] >> 11


def arrive_draw(root: bytes, sim: str, expose: str, candidate: int, position: int) -> int:
    """The ``uniform53`` at *position* of one candidate's ``arrive`` path, at attempt 0."""
    key = stream_key(root, ("sim", sim, "gen", expose, "arrive", candidate), (5,))
    return k2.philox_block((candidate, 0, position, 0), key)[0] >> 11


def start_of(horizon: int, offset: int, scale: int) -> int:
    """The first unit of the chain, of *scale* milliseconds, at or after *offset* milliseconds past ``G``."""
    return horizon - (-offset // scale)


# -- histograms read as a section 6 histogram of whole days ------------------------------------------


def bins_inside(
    histogram: Dict[str, Any], scale: int, first: int, last: int
) -> List[Tuple[Fraction, int, int]]:
    """The bins of a histogram of whole days times *scale* inside ``[first, last]``.

    Each is its weight kept (the weight times the values inside over all its values), its first
    value inside and how many values lie inside. A bin of weight zero or with no value inside drops out.
    """
    edges = [int(text) * scale for text in histogram["bins"]]
    upper = histogram.get("closed") == "upper"
    kept = []
    for k, text in enumerate(histogram["binWeights"]):
        if upper:
            low, high = edges[k] + (1 if k else 0), edges[k + 1]
        else:
            low, high = edges[k], edges[k + 1] - (0 if k == len(edges) - 2 else 1)
        inside = min(high, last) - max(low, first) + 1
        weight = Fraction(text)
        if weight > 0 and inside > 0:
            kept.append((weight * Fraction(inside, high - low + 1), max(low, first), inside))
    return kept


def pick(u: int, bins: List[Tuple[Fraction, int, int]]) -> int:
    """The value one ``uniform53`` *u* picks from *bins*."""
    total = sum(weight for weight, _first, _count in bins)
    running, thresholds = Fraction(0), []
    for weight, _first, _count in bins:
        running += weight
        thresholds.append(int(TWO_53 * running / total))
    index = next(i for i, threshold in enumerate(thresholds) if u < threshold)
    before = thresholds[index - 1] if index else 0
    return bins[index][1] + (u - before) * bins[index][2] // (thresholds[index] - before)


def day_of(kind: str) -> int:
    return DAY_MS if kind == "TIMESTAMP" else 1


def dwell_histogram(
    histogram: Dict[str, Any], unit: int, low: int, high: int, u: int
) -> Tuple[bool, Optional[int]]:
    """A lifetime's duration histogram cut to ``[low, high]`` as ADR 0024 cuts an offset: ``(fits, units or None)``.

    Bin ``i`` holds the dwells ``first * unit`` to ``(last + 1) * unit - 1`` and keeps the part of
    its weight inside the interval; an ``open`` weight is one slot after the bins, kept whole, and a
    draw in it is no end. Without a finite bin left, nothing fits, whatever the ``open`` weight.
    """
    edges = [int(text) for text in histogram["bins"]]
    upper = histogram.get("closed") == "upper"
    kept: List[Tuple[Fraction, Optional[Tuple[int, int]]]] = []
    for k, text in enumerate(histogram["binWeights"]):
        if upper:
            first, last = edges[k] + (1 if k else 0), edges[k + 1]
        else:
            first, last = edges[k], edges[k + 1] - (0 if k == len(edges) - 2 else 1)
        weight = Fraction(text)
        if weight == 0:
            continue
        begin, close = first * unit, (last + 1) * unit - 1
        a, b = max(begin, low), min(close, high)
        if a > b:
            continue
        kept.append((weight * Fraction(b - a + 1, close - begin + 1), (a, b)))
    if not kept:
        # No finite bin meets the interval: an ``open`` weight alone does not make a fit.
        return False, None
    if "open" in histogram and Fraction(histogram["open"]) > 0:
        kept.append((Fraction(histogram["open"]), None))
    total = sum(weight for weight, _ in kept)
    running, cuts = Fraction(0), []
    for weight, _ in kept:
        running += weight
        cuts.append(int(running * TWO_53 / total))
    slot = bisect_right(cuts, u)
    span = kept[slot][1]
    if span is None:
        return True, None
    before = cuts[slot - 1] if slot else 0
    return True, span[0] + (u - before) * (span[1] - span[0] + 1) // (cuts[slot] - before)


def exponential_units(u: int, rate: Fraction) -> int:
    """KERNEL-SPEC-2 section 5.4's exponential at scale 0 with the exact *rate* rounded to binary64 once."""
    return int(k2.exponential(np.array([u], dtype=np.uint64), Decimal(float(rate)), 0)[0])


def dwell_exponential(declared: Dict[str, Any], unit: int, u: int) -> Optional[int]:
    """An exponential dwell: the ``open`` share first, then the exponential at rate ``1 / (mean * unit)``."""
    opened = Fraction(declared.get("open", "0"))
    cut = int(opened * TWO_53)
    if u < cut:
        return None
    v = (u - cut) * TWO_53 // (TWO_53 - cut)
    return exponential_units(v, Fraction(1) / (Fraction(declared["mean"]) * unit))


def dwell_draw(declared: Dict[str, Any], unit: int, u: int) -> Optional[int]:
    """An uncut dwell draw, whole units from the start; ``None`` for no end."""
    if "mean" in declared:
        return dwell_exponential(declared, unit, u)
    return dwell_histogram(declared, unit, 0, TOP, u)[1]


class Reference:
    """The continuation of one history by section 8.8, one entity at a time."""

    def __init__(
        self,
        root: bytes,
        sim: str,
        expose: str,
        spec: Dict[str, Any],
        rule: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.root, self.sim, self.expose = root, sim, expose
        self.spec = spec
        self.rule = rule or {}
        self.unit = day_of(spec["kind"])
        self.names = [held["column"] for held in spec["tracked"]]

    # -- one draw --

    def u(self, entity: int, version: int, position: int) -> int:
        return draw(self.root, self.sim, self.expose, entity, version, position)

    # -- the dwell of a version at some levels: a dwell declaration, or None for ``length`` --

    def dwell_of(self, levels: Sequence[str]) -> Optional[Dict[str, Any]]:
        declared = self.rule.get("dwell")
        if declared is None:
            return None
        if "given" not in declared:
            return declared  # type: ignore[no-any-return]
        level = levels[self.names.index(declared["given"])]
        return declared.get("states", {}).get(level, declared.get("otherwise"))  # type: ignore[no-any-return]

    def length_whole(self, u: int) -> int:
        """A length through ``length``: a whole number of units of at least one."""
        return pick(u, bins_inside(self.spec["length"], self.unit, 1, TOP))

    def remaining_life(
        self, entity: int, version: int, levels: Sequence[str], age: int
    ) -> Tuple[Optional[int], bool]:
        """``(R, past_last_edge)``: how much longer the version open at ``G`` lasts, ``None`` for no change."""
        u = self.u(entity, version, 0)
        dwell = self.dwell_of(levels)
        if dwell is None:
            inside = bins_inside(self.spec["length"], self.unit, age + 1, TOP)
            if inside:
                return pick(u, inside) - age, False
            return self.length_whole(u), True
        if "mean" in dwell:
            drawn = dwell_exponential(dwell, self.unit, u)
            return (None if drawn is None else max(1, drawn)), False
        fits, units = dwell_histogram(dwell, self.unit, age + 1, TOP, u)
        if fits:
            return (None if units is None else units - age), False
        uncut = dwell_histogram(dwell, self.unit, 0, TOP, u)[1]
        return (None if uncut is None else max(1, uncut)), True

    def length(self, entity: int, version: int, levels: Sequence[str]) -> Optional[int]:
        u = self.u(entity, version, 1)
        dwell = self.dwell_of(levels)
        if dwell is None:
            return self.length_whole(u)
        drawn = dwell_draw(dwell, self.unit, u)
        return None if drawn is None else max(1, drawn)

    # -- the reason of a change and what it moves --

    def classes(self) -> List[Tuple[int, Decimal]]:
        """The reason classes: ``(place in tracked, weight)``, the untracked class last at ``len(tracked)``."""
        share = self.spec.get("untracked")
        reasons = self.spec.get("reasons")
        if reasons is None:
            found = [(0, Decimal(1))]
        else:
            weights = [Decimal(text) for text in reasons["levelWeights"]]
            total = sum(weights)
            found = [
                (self.names.index(name), weight / total)
                for name, weight in zip(reasons["levels"], weights, strict=True)
            ]
        if share is not None:
            found = [(place, weight * (1 - Decimal(share))) for place, weight in found]
            found.append((len(self.names), Decimal(share)))
        return found

    def reason(self, entity: int, version: int) -> int:
        """The tracked place the change into *version* moves (``len(tracked)`` for untracked)."""
        if self.spec.get("untracked") is None and len(self.names) < 2:
            return 0
        classes = self.classes()
        width = len(str(len(classes) - 1))
        weights = {str(i).zfill(width): weight for i, (_, weight) in enumerate(classes)}
        chosen = k2.categorical(self.u(entity, version, 2), weights)
        return classes[int(chosen)][0]

    def move(self, entity: int, version: int, place: int, level: str) -> str:
        row = {
            target: Decimal(weight)
            for target, weight in self.spec["tracked"][place]["transitions"][level].items()
        }
        return k2.categorical(self.u(entity, version, 256 + place), row)

    # -- the hazard --

    def hazard_of(self, levels: Sequence[str]) -> Fraction:
        declared = self.rule.get("end")
        if declared is None:
            return Fraction(0)
        if "hazardPerYear" in declared:
            return Fraction(declared["hazardPerYear"])
        level = levels[self.names.index(declared["given"])]
        text = declared.get("states", {}).get(level, declared.get("otherwise"))
        return Fraction(0) if text is None else Fraction(text)

    def end_at(
        self, entity: int, version: int, levels: Sequence[str], origin: int
    ) -> Optional[int]:
        hazard = self.hazard_of(levels)
        if hazard == 0:
            return None
        rate = hazard / (YEAR_DAYS * self.unit)
        return origin + max(1, exponential_units(self.u(entity, version, 3), rate))

    def end_ties(self, state: Dict[str, Any], age: int) -> bool:
        """Whether the end drawn for the version open at ``G`` falls at the very instant it would change."""
        horizon = self.spec["until"]
        entity, version, levels = state["entity"], state["version"], state["levels"]
        life, _past = self.remaining_life(entity, version, levels, age)
        ends = self.end_at(entity, version, levels, horizon)
        return life is not None and ends is not None and ends == horizon + life

    # -- new entities --

    def seasonal(self, value: int) -> Fraction:
        """The product of the factors at *value*, an instant in the chain's unit, by the calendar."""
        declared = self.rule["arrivals"]
        at = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(
            milliseconds=value * (DAY_MS // self.unit)
        )
        found = Fraction(1)
        if "month" in declared:
            found *= Fraction(declared["month"][at.month - 1])
        if "dayOfWeek" in declared:
            found *= Fraction(declared["dayOfWeek"][at.isoweekday() - 1])
        if "hourOfWeek" in declared:
            found *= Fraction(declared["hourOfWeek"][(at.isoweekday() - 1) * 24 + at.hour])
        return found

    def envelope(self, multiplier: Fraction = Fraction(1)) -> Fraction:
        """``perDay`` times each factor's largest weight times the largest multiplier."""
        declared = self.rule["arrivals"]
        found = Fraction(declared["perDay"]) * multiplier
        for key in ("month", "dayOfWeek", "hourOfWeek"):
            if key in declared:
                found *= max(Fraction(text) for text in declared[key])
        return found

    def candidates(self, through: int, multiplier: Fraction = Fraction(1)) -> List[Dict[str, Any]]:
        """Every candidate that would start at or before *through*, one at a time, kept or not."""
        envelope, found = self.envelope(multiplier), []
        scale, offset, number = DAY_MS // self.unit, 0, 0
        while envelope > 0:
            gap = arrive_draw(self.root, self.sim, self.expose, number, 0)
            offset += max(1, exponential_units(gap, envelope / DAY_MS))
            start = start_of(self.spec["until"], offset, scale)
            if start > through:
                break
            test = arrive_draw(self.root, self.sim, self.expose, number, 1)
            rate = Fraction(self.rule["arrivals"]["perDay"]) * self.seasonal(start)
            found.append(
                {
                    "candidate": number,
                    "offsetMs": offset,
                    "start": start,
                    "kept": test * envelope < rate * TWO_53,
                }
            )
            number += 1
        return found

    def first_levels(self, candidate: int, initial: Sequence[Dict[str, Decimal]]) -> List[str]:
        """The tracked levels a new entity starts at, by each column's *initial* weights."""
        return [
            k2.categorical(arrive_draw(self.root, self.sim, self.expose, candidate, 256 + c), row)
            for c, row in enumerate(initial)
        ]

    # -- the steps --

    def _opening(self, state: Dict[str, Any]) -> Tuple[int, Optional[int]]:
        """Where the first version's clocks count from, and how long it lasts from there."""
        entity, version, start = state["entity"], state["version"], state["start"]
        if state.get("arrives"):
            return start, self.length(entity, version, state["levels"])
        horizon = self.spec["until"]
        return horizon, self.remaining_life(entity, version, state["levels"], horizon - start)[0]

    def steps(self, state: Dict[str, Any], limit: int) -> List[Dict[str, Any]]:
        """Up to *limit* steps of one entity from its state at ``G``: entity, version, start, levels, reason and kind.

        A state with ``arrives`` is a new entity's: its first step is its arrival at ``start``, and
        version 0 takes a later version's length and end.
        """
        entity, version, levels = state["entity"], state["version"], list(state["levels"])
        found: List[Dict[str, Any]] = []
        if state.get("arrives"):
            found.append(_step(entity, 0, state["start"], levels, None, "arrive"))
        origin, lasts = self._opening(state)
        change = None if lasts is None else origin + lasts
        end = self.spec.get("end")
        while len(found) < limit:
            ends = self.end_at(entity, version, levels, origin)
            if ends is not None and (change is None or ends <= change):
                if end["mode"] == "closeLast":
                    found.append(_step(entity, version, ends, levels, None, "end_close"))
                else:
                    final = list(levels)
                    if end.get("column") in self.names:
                        final[self.names.index(end["column"])] = end["value"]
                    found.append(_step(entity, version + 1, ends, final, None, "end_final"))
                return found
            if change is None:
                return found
            version += 1
            place = self.reason(entity, version)
            if place < len(self.names):
                levels[place] = self.move(entity, version, place, levels[place])
                kind: Optional[int] = place
            else:
                kind = None
            found.append(
                _step(
                    entity, version, change, levels, kind, "untracked" if kind is None else "change"
                )
            )
            origin = change
            length = self.length(entity, version, levels)
            change = None if length is None else origin + length
        return found


def _step(
    entity: int, version: int, start: int, levels: Sequence[str], reason: Optional[int], kind: str
) -> Dict[str, Any]:
    return {
        "entity": entity,
        "version": version,
        "start": start,
        "levels": list(levels),
        "reason": reason,
        "kind": kind,
    }


def lag(
    root: bytes,
    sim: str,
    expose: str,
    entity: int,
    version: int,
    histogram: Dict[str, Any],
    kind: str,
) -> int:
    """The uncut lag of the event about *version*: position 0 of the events emit's path through ``[0, 2**62]``.

    *kind* is the date column's type, which sets the unit the lag's bin edges (whole days) are read in.
    """
    bins = bins_inside(histogram, day_of(kind), 0, TOP)
    return pick(draw(root, sim, expose, entity, version, 0), bins)


def convert(instant: int, chain: str, date: str) -> int:
    """An instant of the chain's unit in the date column's: a day is its midnight, a millisecond is cut to its day."""
    if chain == date:
        return instant
    return instant * DAY_MS if chain == "DATE" else instant // DAY_MS


def first_record(horizon: int, chain: str, date: str) -> int:
    """``G+``: the first unit after the horizon in the date column's unit."""
    return convert(horizon, chain, date) + 1


def record_times(moments: Sequence[int], lags: Sequence[int], previous: Optional[int]) -> List[int]:
    """``r_k = max(i_k + lag_k, r_(k-1))``."""
    found: List[int] = []
    held = previous
    for moment, delay in zip(moments, lags, strict=True):
        reached = moment + delay
        held = reached if held is None else max(reached, held)
        found.append(held)
    return found
