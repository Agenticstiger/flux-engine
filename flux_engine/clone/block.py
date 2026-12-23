# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The ``continuation`` block: how a history goes on past its horizon (KERNEL-SPEC-2 section 8.8).

A Simulation declares it as a module fact (ADR 0018), under the namespace's ``continuation`` key:

.. code-block:: yaml

    extensions:
      com.agentics.flux/1:
        continuation:
          histories:
            - emit: membership_version
              dwell: { mean: "90", open: "0.1" }
              end:
                given: plan
                states: { basic: "0.2", pro: "0.05" }
                otherwise: "0.1"
              arrivals: { perDay: "12.5" }

Each entry names a history's emit, once. ``dwell`` is a duration as a lifetime declares one
(ADR 0025 section 3): a histogram, an exponential or a family by the level of a tracked column of
the history; without it a version lasts as the history's own ``length`` says. ``end`` is a hazard
per year, ``hazardPerYear`` for every level or ``given``, ``states`` and ``otherwise`` for one per
level of a tracked column; it needs the history's own ``end`` entry, which says how an ended entity
is written. A level that no ``states`` entry and no ``otherwise`` names has hazard zero, which
draws nothing. ``arrivals`` is the rate at which new entities come after the horizon: ``perDay``, and
the seasonal factors ``month``, ``dayOfWeek`` and ``hourOfWeek`` a ``rates`` entry has (ADR 0025
section 2), each multiplying it (:mod:`flux_engine.clone.arrivals`); without it no entity
comes. A history the block does not list is not continued; deciding what that means is the
caller's.

**The block is outside ``H``.** Genesis is planned from the bundle without it
(:func:`without_continuation`), so every genesis byte is that bundle's run. The block enters the plan
digest and the clone's identity through :meth:`ContinuationBlock.as_document` and
:meth:`ContinuationBlock.digest`, and never ``H``. Every refusal is ``FLX-3403``, naming the emit and
the key.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from flux_engine.clone.refusals import clip, clip_names, declared_names, refuse, short
from flux_engine.core.canonical import nfc
from flux_engine.core.digest import digest_of_document
from flux_engine.core.errors import get
from flux_engine.seam.dates import (
    MOST_STATES,
    Duration,
    DwellFamilyDeclaration,
    _duration,
    _factor,
)
from flux_engine.seam.history import HistoryEntry
from flux_stats.spelling import MOST_DIGITS

__all__ = [
    "CONTINUATION_KEY",
    "NAMESPACE",
    "YEAR_DAYS",
    "ArrivalRate",
    "ContinuationBlock",
    "ContinuedHistory",
    "Hazard",
    "continuation_member",
    "read_continuation_block",
    "without_continuation",
]

#: The namespace a Simulation's module facts live under, and the key of this block inside it.
NAMESPACE = "com.agentics.flux/1"
CONTINUATION_KEY = "continuation"

#: The engine's year in days: the Gregorian year, as ``author/bundle.py`` reads one.
YEAR_DAYS = Fraction(3652425, 10000)

_BLOCK_KEYS = ("histories",)
_ENTRY_KEYS = ("emit", "dwell", "end", "arrivals")
_HAZARD_KEYS = ("hazardPerYear", "given", "states", "otherwise")
_ARRIVAL_KEYS = ("perDay", "month", "dayOfWeek", "hourOfWeek")
_DECIMAL = re.compile(r"[0-9]+(\.[0-9]+)?")


@dataclass(frozen=True)
class Hazard:
    """The hazard per year of ending, as declared: one decimal, or one per level of a tracked column.

    ``per_year`` is the one hazard of every level, and then ``given`` is ``None`` and ``states``
    is empty. Otherwise ``given`` names the tracked column, ``states`` pairs a level's text with its
    hazard, sorted by text with no text twice, and ``otherwise`` is the hazard of a level no state
    names. Every hazard is a decimal string, as written.
    """

    per_year: Optional[str] = None
    given: Optional[str] = None
    states: Tuple[Tuple[str, str], ...] = ()
    otherwise: Optional[str] = None

    def for_level(self, level: Optional[str]) -> Fraction:
        """The hazard per year of a version whose level of ``given`` is *level*; zero when none is named."""
        if self.per_year is not None:
            return Fraction(self.per_year)
        if level is not None:
            for text, hazard in self.states:
                if text == level:
                    return Fraction(hazard)
        return Fraction(0) if self.otherwise is None else Fraction(self.otherwise)

    def as_member(self) -> Dict[str, Any]:
        """The hazard as the entry's ``end`` member holds it: each key only when declared."""
        if self.per_year is not None:
            return {"hazardPerYear": self.per_year}
        member: Dict[str, Any] = {"given": self.given, "states": dict(self.states)}
        if self.otherwise is not None:
            member["otherwise"] = self.otherwise
        return member


@dataclass(frozen=True)
class ArrivalRate:
    """The rate of new entities, as declared: ``perDay`` and up to three seasonal factors, as written.

    The rate at an instant is ``per_day`` times each factor's weight there, so ``per_day`` is the
    rate where every weight is 1. The factors are the ones a ``rates`` entry has (ADR 0025 section 2).
    """

    per_day: str
    month: Optional[Tuple[str, ...]] = None
    day_of_week: Optional[Tuple[str, ...]] = None
    hour_of_week: Optional[Tuple[str, ...]] = None

    def as_member(self) -> Dict[str, Any]:
        """The rate as the entry's ``arrivals`` member holds it: each factor only when declared."""
        member: Dict[str, Any] = {"perDay": self.per_day}
        for key, factor in (
            ("month", self.month),
            ("dayOfWeek", self.day_of_week),
            ("hourOfWeek", self.hour_of_week),
        ):
            if factor is not None:
                member[key] = list(factor)
        return member


@dataclass(frozen=True)
class ContinuedHistory:
    """One continued history: its emit, and optionally a dwell, a hazard of ending and a rate of arrivals."""

    emit: str
    dwell: Optional[Duration] = None
    end: Optional[Hazard] = None
    arrivals: Optional[ArrivalRate] = None

    def as_member(self) -> Dict[str, Any]:
        """The entry as a document holds it: ``emit``, then each key only when declared."""
        member: Dict[str, Any] = {"emit": self.emit}
        declared = {"dwell": self.dwell, "end": self.end, "arrivals": self.arrivals}
        member.update((key, held.as_member()) for key, held in declared.items() if held is not None)
        return member


@dataclass(frozen=True)
class ContinuationBlock:
    """The block as read: one entry per continued history, sorted by emit."""

    histories: Tuple[ContinuedHistory, ...] = ()

    def rule_for(self, emit: str) -> Optional[ContinuedHistory]:
        """The entry for *emit*, or ``None`` when the block does not continue it."""
        wanted = nfc(emit)
        for held in self.histories:
            if held.emit == wanted:
                return held
        return None

    def as_document(self) -> Dict[str, Any]:
        """The block in canonical form: what the plan digest and the clone's identity read."""
        return {"histories": [held.as_member() for held in self.histories]}

    def digest(self) -> str:
        """The digest of :meth:`as_document` in the ``jcs-document`` domain, as ``sha256:`` text."""
        return digest_of_document(self.as_document(), subject="continuation").value


def continuation_member(document: Mapping[str, Any]) -> Optional[Any]:
    """The raw ``continuation`` member of a Simulation document, or ``None`` when it declares none."""
    extensions = document.get("extensions")
    if not isinstance(extensions, Mapping):
        return None
    namespace = extensions.get(NAMESPACE)
    if not isinstance(namespace, Mapping):
        return None
    return namespace.get(CONTINUATION_KEY)


def without_continuation(simulation_doc: Mapping[str, Any]) -> Dict[str, Any]:
    """A deep copy of *simulation_doc* without its ``continuation`` member.

    Genesis is planned and run from this document, so every genesis byte equals the run of the
    bundle that never declared the block. Nothing else is touched, and *simulation_doc* is not.
    """
    found: Dict[str, Any] = copy.deepcopy(dict(simulation_doc))
    extensions = found.get("extensions")
    if isinstance(extensions, dict):
        namespace = extensions.get(NAMESPACE)
        if isinstance(namespace, dict):
            namespace.pop(CONTINUATION_KEY, None)
    return found


# -- reading ------------------------------------------------------------------------------------


def _decimal(text: Any, emit: str, key: str, what: str = "a hazard", per: str = " per year") -> str:
    """A hazard, or *what*: a decimal string of at least zero with at most :data:`MOST_DIGITS` digits."""
    if not isinstance(text, str) or _DECIMAL.fullmatch(text) is None:
        raise refuse(
            emit,
            key,
            f"{what}{per} is a decimal string of 0 or more, as '0.1', not {clip(text)}",
        )
    if len(text) - text.count(".") > MOST_DIGITS:
        raise refuse(emit, key, f"{what} of more than {MOST_DIGITS} digits: {clip(text)}")
    return text


def _hazard(raw: Any, entry: HistoryEntry) -> Hazard:
    emit, key = entry.emit, "end"
    if not isinstance(raw, Mapping):
        raise refuse(emit, key, "end is a mapping of hazardPerYear, or of given and states")
    unknown = sorted(str(name) for name in raw if str(name) not in _HAZARD_KEYS)
    if unknown:
        raise refuse(emit, key, f"declares {clip_names(unknown)}; it carries {list(_HAZARD_KEYS)}")
    if entry.end is None:
        raise refuse(
            emit,
            key,
            "a hazard of ending needs the history's own end entry, which says how an ended "
            "entity is written, and the history declares none",
        )
    if "hazardPerYear" in raw:
        if set(raw) != {"hazardPerYear"}:
            raise refuse(
                emit, key, "hazardPerYear is one hazard for every state, and takes no other key"
            )
        return Hazard(per_year=_decimal(raw["hazardPerYear"], emit, "end.hazardPerYear"))
    given = raw.get("given")
    tracked = [column.column for column in entry.tracked]
    if not isinstance(given, str) or not given:
        raise refuse(emit, key, "end names hazardPerYear, or given, the tracked column it reads")
    if nfc(given) not in tracked:
        raise refuse(
            emit,
            "end.given",
            f"{clip(given)} is not a tracked column of the history "
            f"(tracked: {declared_names(sorted(tracked))})",
        )
    if "states" not in raw and "otherwise" not in raw:
        raise refuse(emit, key, "end.given lists no states and no otherwise: it holds no hazard")
    states_raw = raw.get("states", {})
    if not isinstance(states_raw, Mapping):
        raise refuse(emit, "end.states", "states is a mapping from a level's text to a hazard")
    if len(states_raw) > MOST_STATES:
        raise refuse(emit, "end.states", f"states holds more than {MOST_STATES} states")
    found: List[Tuple[str, str]] = []
    for text, hazard in states_raw.items():
        if not isinstance(text, str) or not text:
            raise refuse(emit, "end.states", "states has a key that is not a non-empty string")
        found.append((nfc(text), _decimal(hazard, emit, f"end.states[{clip(text)}]")))
    texts = [text for text, _ in found]
    if len(set(texts)) != len(texts):
        raise refuse(emit, "end.states", "states names one level twice (after NFC)")
    otherwise = _decimal(raw["otherwise"], emit, "end.otherwise") if "otherwise" in raw else None
    return Hazard(given=nfc(given), states=tuple(sorted(found)), otherwise=otherwise)


def _dwell(raw: Any, entry: HistoryEntry) -> Duration:
    """A ``dwell``, read as a lifetime reads a duration; a family's ``given`` must be tracked."""
    code = get("FLX-3403")
    # A lifetime's duration refuses a family whose ``given`` is the lifetime's own start or end
    # column; a history's validity columns are fixed, so no name stands for either here.
    where = f"continuation ({entry.emit}).dwell"
    found = _duration(raw, where, code, start="", end="")
    if isinstance(found, DwellFamilyDeclaration):
        tracked = [column.column for column in entry.tracked]
        if found.given not in tracked:
            raise refuse(
                entry.emit,
                "dwell.given",
                f"{clip(found.given)} is not a tracked column of the history (tracked: "
                f"{declared_names(sorted(tracked))})",
            )
    return found


def _arrivals(raw: Any, entry: HistoryEntry) -> ArrivalRate:
    """An ``arrivals`` member: ``perDay``, and the factors as a ``rates`` entry reads them."""
    emit, key = entry.emit, "arrivals"
    if not isinstance(raw, Mapping):
        raise refuse(
            emit, key, "arrivals is a mapping of perDay, and optionally of the seasonal factors"
        )
    unknown = sorted(str(name) for name in raw if str(name) not in _ARRIVAL_KEYS)
    if unknown:
        raise refuse(emit, key, f"declares {clip_names(unknown)}; it carries {list(_ARRIVAL_KEYS)}")
    if "perDay" not in raw:
        raise refuse(emit, key, "arrivals names perDay, the rate of new entities a day")
    per_day = _decimal(raw["perDay"], emit, "arrivals.perDay", "a rate of arrivals", " per day")
    code, where = get("FLX-3403"), f"continuation ({emit}).arrivals"
    month, week, hours = (
        _factor(raw, name, where, code) for name in ("month", "dayOfWeek", "hourOfWeek")
    )
    return ArrivalRate(per_day, month=month, day_of_week=week, hour_of_week=hours)


def _read_entry(raw: Any, at: str, histories: Mapping[str, HistoryEntry]) -> ContinuedHistory:
    if not isinstance(raw, Mapping):
        raise refuse(
            at, None, "an entry is a mapping with an emit, and optionally dwell, end and arrivals"
        )
    named = raw.get("emit")
    emit = nfc(named) if isinstance(named, str) and named else at
    unknown = sorted(str(name) for name in raw if str(name) not in _ENTRY_KEYS)
    if unknown:
        raise refuse(
            # A declared emit (a key of *histories*) is named in full; any other text is clipped.
            emit if emit in histories else short(emit),
            None,
            f"declares {clip_names(unknown)}; an entry carries {list(_ENTRY_KEYS)}",
        )
    if emit == at:
        raise refuse(at, "emit", "emit is the non-empty name of a history's emit")
    entry = histories.get(emit)
    if entry is None:
        raise refuse(
            short(emit),
            "emit",
            f"{clip(emit)} has no history entry to continue "
            f"(histories: {declared_names(sorted(histories))})",
        )
    return ContinuedHistory(
        emit=emit,
        dwell=_dwell(raw["dwell"], entry) if "dwell" in raw else None,
        end=_hazard(raw["end"], entry) if "end" in raw else None,
        arrivals=_arrivals(raw["arrivals"], entry) if "arrivals" in raw else None,
    )


def read_continuation_block(
    raw: Any, *, histories: Sequence[HistoryEntry], where: str = "continuation"
) -> ContinuationBlock:
    """Read a ``continuation`` block against the Simulation's history entries, or refuse it (``FLX-3403``).

    *raw* is the member as written, a mapping with a ``histories`` list; *histories* are the
    Simulation's history entries; *where* names the block in a message that has no emit to name.
    Refused, naming the emit and the key: a key the block, an entry, an ``end`` or a hazard does not
    carry; an emit that has no history entry, or that is listed twice; a ``dwell`` that is not a
    duration as a lifetime reads one, or a family whose ``given`` is not a tracked column of the
    history; an ``end`` on a history with no ``end`` entry; a hazard that is not a decimal string of
    0 or more with at most ``MOST_DIGITS`` (1000) digits; an ``arrivals`` with no ``perDay``, or with a
    factor that is not one a ``rates`` entry has; a ``given`` that is not a tracked column; more than the most
    states a family lists, or a level written twice after NFC.
    """
    if not isinstance(raw, Mapping):
        raise refuse(where, None, "the block is a mapping with a histories list")
    unknown = sorted(str(name) for name in raw if str(name) not in _BLOCK_KEYS)
    if unknown:
        raise refuse(
            where, None, f"declares {clip_names(unknown)}; the block carries {list(_BLOCK_KEYS)}"
        )
    listed = raw.get("histories")
    if not isinstance(listed, Sequence) or isinstance(listed, (str, bytes)):
        raise refuse(
            where, "histories", "histories is a list of {emit, dwell, end, arrivals} entries"
        )
    by_emit = {entry.emit: entry for entry in histories}
    found: Dict[str, ContinuedHistory] = {}
    for index, item in enumerate(listed):
        held = _read_entry(item, f"{where}.histories[{index}]", by_emit)
        if held.emit in found:
            raise refuse(held.emit, None, "is listed twice: each history is continued by one entry")
        found[held.emit] = held
    return ContinuationBlock(histories=tuple(found[emit] for emit in sorted(found)))
