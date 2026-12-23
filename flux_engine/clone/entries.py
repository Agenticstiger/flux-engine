# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The entries log of a living clone: the only way to change a running clone's law (ADR 0043 section 6).

``entries.ndjson`` in the clone directory holds one canonical JSON object per line (RFC 8785), in
RFC-11's form::

    {"author":"person","from":61,"group":{"plan":"basic"},"parameter":"membership_version.end.hazardPerYear","seq":4,"value":1500}

An author gives ``parameter``, ``group`` and ``value``. The kernel sets the rest: ``author`` (a
person for an entry given on the command line, ``scenario`` or ``archetype`` for the role of the
skill whose proposal it accepted), ``seq`` (the entry's place in the log) and ``from`` (the first
tick not yet generated), so no author can backdate an entry or choose how it ranks. A line is
written and synced before the first row it shapes is drawn, and the digest of the lines that take
effect at a tick is bound into that tick's leaf (:func:`digest_of`).

**What an entry can change.** The Simulation's ``spec.clone.open`` lists the parameters, keyed
``<exposeId>.<path>``, each with its bounds. This engine names three paths under a continued
history's emit and refuses, by name, an ``open`` entry for any other (it stays unchanged):

* ``<emit>.end.hazardPerYear``: a multiplier, in thousandths, on the hazard of ending.
* ``<emit>.dwell.rate``: a multiplier on the rate at which an exponential dwell ends a version, so
  a multiplier of 2 halves the dwell. A histogram dwell or the history's own ``length`` is not
  re-timed by this version and takes no entry.
* ``<emit>.transitions.<column>``: a row of the tracked column's ``transitions``, an object from
  each state the bundle allows to an integer weight in millionths that totals 1,000,000.

A group is one combination of levels of the tracked columns ``by`` names, read when a version
starts (at most 256 per parameter). A row's ``by`` holds its own column: the level there is the
state the row leaves.

**No composing.** The latest entry per group and parameter wins: by ``from``, then by author (a
person over ``scenario`` over ``archetype``), then by ``seq``. Every value is measured from the
bundle's own, never from another entry's. A multiplier outside ``times`` is refused; so is an entry
that could take an entity past the cap on its steps in a tick; a multiplier
whose group divergences would pass ``klPerWindow`` is refused; a row over ``klPerDecision``, or over
what ``klPerWindow`` leaves, is pulled back along the exponential tilt path (:mod:`.tilt`).

This module reads the Simulation and the continuations and writes nothing but the log's lines.
:class:`EntryBook` is the log in memory: it accepts proposals, replays a stored log under the same
rules, compiles what is in force at a tick into each continuation's :class:`~flux_engine.clone.law.Law`
and names the digest a tick's leaf binds.
"""

from __future__ import annotations

import dataclasses
import json
import os
import stat
from bisect import bisect_right
from dataclasses import dataclass
from decimal import Decimal, DecimalException
from fractions import Fraction
from pathlib import Path
from typing import (
    Any,
    Callable,
    Dict,
    FrozenSet,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
    Union,
)

from flux_engine import safeio
from flux_engine.clone import tilt
from flux_engine.clone.block import YEAR_DAYS
from flux_engine.clone.continuation import (
    EXPECTED_STEPS_UNDER_ENTRY,
    MAX_STEPS_PER_TICK,
    Continuation,
    leaves_no_room,
    most_dwell_rate,
)
from flux_engine.clone.law import DWELL, HAZARD, TRANSITIONS, Schedule
from flux_engine.core.canonical import canonical_bytes, sha256_hex
from flux_engine.core.errors import FluxError
from flux_engine.core.kernel2 import exponential_units
from flux_engine.generator.dwell import ExponentialDwell, _rate_of
from flux_engine.generator.history import _weight, level_table

__all__ = [
    "AUTHORS",
    "ENTRIES_FILE",
    "MOST_GROUPS",
    "Entry",
    "EntryBook",
    "EntryError",
    "Parameter",
    "Verdict",
    "append_line",
    "cut_partial_line",
    "digest_of",
    "entry_from_line",
    "levels_of",
    "read_lines",
    "trim_partial_line",
    "write_lines",
    "book_before",
]

#: The log in the clone directory.
ENTRIES_FILE = "entries.ndjson"
#: Who may write an entry, strongest first: a person's wins a tie over a scenario's over an archetype's.
AUTHORS = ("person", "scenario", "archetype")
_RANK = {name: len(AUTHORS) - place for place, name in enumerate(AUTHORS)}
#: The most groups one parameter holds (RFC-11).
MOST_GROUPS = 256
#: The most bytes of one line, and of the log, a reader takes.
MAX_LINE_BYTES = 64 * 1024
MAX_LOG_BYTES = 64 * 1024 * 1024
#: The most entries a log holds.
MOST_ENTRIES = 1_000_000

_ENTRY_KEYS = frozenset({"author", "from", "group", "parameter", "seq", "value"})
_MULTIPLIER = "multiplier"
_ROW = "row"


class EntryError(ValueError):
    """An entry or a log the kernel does not take, with the reason in words."""


# -- the record --------------------------------------------------------------------------------------


Value = Union[int, Tuple[Tuple[str, int], ...]]


@dataclass(frozen=True)
class Entry:
    """One line of the log.

    ``group`` is ``(column, level)`` pairs sorted by column; ``value`` is an integer in
    thousandths for a multiplier or ``(state, weight)`` pairs sorted by state for a row.
    """

    seq: int
    from_tick: int
    author: str
    parameter: str
    group: Tuple[Tuple[str, str], ...]
    value: Value

    def as_document(self) -> Dict[str, Any]:
        value: Any = self.value if isinstance(self.value, int) else dict(self.value)
        return {
            "author": self.author,
            "from": self.from_tick,
            "group": dict(self.group),
            "parameter": self.parameter,
            "seq": self.seq,
            "value": value,
        }

    def line(self) -> bytes:
        """The entry's canonical JSON, without its line feed."""
        return canonical_bytes(self.as_document())

    @property
    def rank(self) -> Tuple[int, int, int]:
        """What decides between two entries of one group and parameter: ``from``, author, ``seq``; the greatest wins."""
        return (self.from_tick, _RANK[self.author], self.seq)


#: The largest whole number an entry holds: the most a JSON number carries exactly (I-JSON, RFC 7493).
MOST_WHOLE = 2**53 - 1


def _whole(value: Any, what: str, *, least: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not least <= value <= MOST_WHOLE:
        raise EntryError(f"{what} is a whole number from {least} to {MOST_WHOLE}")
    return value


def entry_from_line(line: bytes) -> Entry:
    """The entry one stored line holds, or an :class:`EntryError` saying what is wrong with it.

    The key set is closed, the types are exact and the line is the entry's canonical form, so a
    reader and a writer never disagree about what is hashed.
    """
    try:
        document = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise EntryError("a line of the log is a JSON object") from None
    if not isinstance(document, dict) or frozenset(document) != _ENTRY_KEYS:
        raise EntryError("an entry holds exactly author, from, group, parameter, seq and value")
    author = document["author"]
    if author not in AUTHORS:
        raise EntryError(f"an author is one of {', '.join(AUTHORS)}")
    parameter = document["parameter"]
    if not isinstance(parameter, str) or not parameter:
        raise EntryError("a parameter is a non-empty text")
    group = document["group"]
    if not isinstance(group, dict) or not all(
        isinstance(name, str) and isinstance(level, str) for name, level in group.items()
    ):
        raise EntryError("a group maps each column to a level, both text")
    raw = document["value"]
    value: Value
    if isinstance(raw, dict):
        if not raw or not all(isinstance(state, str) for state in raw):
            raise EntryError("a row maps each state to a weight")
        value = tuple(
            (state, _whole(weight, f"the weight of {state!r}"))
            for state, weight in sorted(raw.items())
        )
    else:
        value = _whole(raw, "a multiplier")
    entry = Entry(
        seq=_whole(document["seq"], "seq", least=1),
        from_tick=_whole(document["from"], "from", least=1),
        author=author,
        parameter=parameter,
        group=tuple(sorted(group.items())),
        value=value,
    )
    try:
        canonical = entry.line()
    except (FluxError, UnicodeError, ValueError):
        raise EntryError("a line of the log has no canonical form") from None
    if canonical != line:
        raise EntryError("a line of the log is written in its canonical form")
    return entry


def digest_of(lines: Iterable[bytes]) -> Optional[str]:
    """The digest the leaf of a tick binds: SHA-256 of the entries that took effect there.

    The bytes are the lines in the order the log holds them, each followed by a line feed, as a
    stream's tick digest is taken. ``None`` for no entry.
    """
    data = b"".join(line + b"\n" for line in lines)
    return "sha256:" + sha256_hex(data) if data else None


# -- the parameters ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Parameter:
    """One parameter of ``spec.clone.open`` as this engine reads it against a continued history.

    ``problem`` is why the parameter takes no entry (or ``None``): ``open`` may name a path this
    engine does not change, and then the clone runs as if it were not listed.
    """

    key: str
    path: str
    cont: Optional[Continuation]
    kind: str
    by: Tuple[str, ...]
    times: Optional[Tuple[Fraction, Fraction]]
    kl_per_decision: Optional[Decimal]
    kl_per_window: Optional[Decimal]
    column: Optional[str]
    levels: Mapping[str, FrozenSet[str]]
    rows: Mapping[str, Mapping[str, Fraction]]
    problem: Optional[str]

    def places(self) -> Tuple[int, ...]:
        assert self.cont is not None
        return tuple(_tracked_place(self.cont, name) for name in self.by)


def _tracked_place(cont: Continuation, column: str) -> int:
    for place, tracked in enumerate(cont.entry.tracked):
        if tracked.column == column:
            return place
    raise EntryError(f"{column!r} is not a tracked column of {cont.expose_id!r}")


def _decimal(text: Any, where: str) -> Decimal:
    try:
        value = tilt.CONTEXT.create_decimal(text) if isinstance(text, str) else None
    except DecimalException:
        value = None
    if value is None or not value.is_finite() or value < 0:
        raise EntryError(f"{where} is a decimal string of 0 or more")
    return value


def _fraction(text: Any, where: str) -> Fraction:
    try:
        if not isinstance(text, str):
            raise ValueError
        return Fraction(text)
    except (ValueError, ZeroDivisionError):
        raise EntryError(f"{where} is a decimal string") from None


def levels_of(cont: Continuation, place: int) -> FrozenSet[str]:
    """Every level the history declares for its tracked column at *place*."""
    tracked = cont.entry.tracked[place]
    found = {name for name, _ in tracked.transitions}
    for _, row in tracked.transitions:
        found.update(target for target, _ in row)
    if tracked.initial is not None:
        found.update(tracked.initial.values)
    return frozenset(found)


def _dwell_is_exponential(cont: Continuation) -> bool:
    """Whether every dwell a version of the continuation can draw its length from is exponential."""
    family = cont.family
    if family is None:
        return False
    members = [dwell for _, dwell in family.states]
    if family.otherwise is not None:
        members.append(family.otherwise)
    if not members or not all(isinstance(dwell, ExponentialDwell) for dwell in members):
        return False
    if family.given is None or family.otherwise is not None:
        return True
    place = cont.family_place
    assert place is not None
    named = {state for state, _ in family.states}
    return levels_of(cont, place) <= named


def parameter_for(key: str, bound: Mapping[str, Any], conts: Sequence[Continuation]) -> Parameter:
    """The parameter ``open[key]`` is for the continued histories *conts*; never raises for a path this engine does not change.

    A bound that is not in RFC-11's shape is an :class:`EntryError`: the validator checks it
    before a run, so this is a second look at what the engine relies on.
    """
    held = [cont for cont in conts if key.startswith(cont.expose_id + ".")]
    cont = max(held, key=lambda found: len(found.expose_id)) if held else None
    path = key[len(cont.expose_id) + 1 :] if cont is not None else key
    times: Optional[Tuple[Fraction, Fraction]] = None
    if "times" in bound:
        raw = bound["times"]
        if not isinstance(raw, (list, tuple)) or len(raw) != 2:
            raise EntryError(f"open[{key!r}].times is a range [low, high]")
        low, high = (_fraction(item, f"open[{key!r}].times") for item in raw)
        if low < 0 or not low <= 1 <= high:
            raise EntryError(f"open[{key!r}].times is a range from 0 or more that holds 1")
        times = (low, high)
    per_decision = (
        _decimal(bound["klPerDecision"], f"open[{key!r}].klPerDecision")
        if "klPerDecision" in bound
        else None
    )
    per_window = (
        _decimal(bound["klPerWindow"], f"open[{key!r}].klPerWindow")
        if "klPerWindow" in bound
        else None
    )
    by_raw = bound.get("by", [])
    if not isinstance(by_raw, (list, tuple)) or not all(isinstance(name, str) for name in by_raw):
        raise EntryError(f"open[{key!r}].by is a list of columns")
    by = tuple(by_raw)

    def refused(why: str, kind: str = _MULTIPLIER, column: Optional[str] = None) -> Parameter:
        return Parameter(
            key, path, cont, kind, by, times, per_decision, per_window, column, {}, {}, why
        )

    if cont is None:
        return refused("its exposeId is not a continued history of this clone")
    tracked_names = [tracked.column for tracked in cont.entry.tracked]
    outside = [name for name in by if name not in tracked_names]
    kind, column = _MULTIPLIER, None
    if path == HAZARD:
        if cont.hazard is None:
            return refused("the history's continuation declares no hazard of ending")
    elif path == DWELL:
        if not _dwell_is_exponential(cont):
            return refused(
                "this engine re-times only an exponential dwell, and the history's dwell is not "
                "exponential for every level"
            )
    elif path.startswith(TRANSITIONS) and path[len(TRANSITIONS) :] in tracked_names:
        kind, column = _ROW, path[len(TRANSITIONS) :]
    else:
        return refused(
            "this engine changes the paths "
            f"{HAZARD!r}, {DWELL!r} and {TRANSITIONS}<tracked column> of a continued history"
        )
    if outside:
        return refused(
            f"by names {outside}, which {cont.expose_id!r} does not track "
            f"(tracked: {sorted(tracked_names)}); this engine groups by tracked columns",
            kind,
            column,
        )
    if len(set(by)) != len(by):
        return refused("by names a column twice", kind, column)
    levels = {name: levels_of(cont, _tracked_place(cont, name)) for name in by}
    if kind == _MULTIPLIER:
        if times is None and per_window is None:
            return refused("a rate needs times or klPerWindow", kind, column)
        if per_decision is not None and times is not None:
            return refused("klPerDecision cannot accompany times", kind, column)
        return Parameter(
            key, path, cont, kind, by, times, per_decision, per_window, None, levels, {}, None
        )
    assert column is not None
    if times is not None:
        return refused("a row takes caps in nats, not times", kind, column)
    if column not in by:
        return refused(f"a row's by names its own column, {column!r}", kind, column)
    if per_decision is None and per_window is None:
        return refused("a row needs klPerDecision or klPerWindow", kind, column)
    tracked = cont.entry.tracked[_tracked_place(cont, column)]
    rows: Dict[str, Dict[str, Fraction]] = {}
    for state, row in tracked.transitions:
        rows[state] = {
            target: _weight(text, f"history tracked column {column!r}.transitions")
            for target, text in row
        }
    return Parameter(
        key, path, cont, kind, by, None, per_decision, per_window, column, levels, rows, None
    )


# -- the verdict ------------------------------------------------------------------------------------


ACCEPTED = "accepted"
PULLED_BACK = "pulledBack"
REFUSED = "refused"


@dataclass(frozen=True)
class Verdict:
    """What the kernel did with a proposal: accepted as given, accepted pulled back, or refused.

    ``entry`` is the entry to write (``None`` when refused). ``divergence`` is, for a row, the
    divergence in nats of the row in force from the bundle's, as a decimal string.
    """

    status: str
    reason: str
    entry: Optional[Entry] = None
    divergence: Optional[str] = None

    @property
    def accepted(self) -> bool:
        return self.entry is not None

    def as_document(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "reason": self.reason,
            "entry": None if self.entry is None else self.entry.as_document(),
            "divergence": self.divergence,
        }


# -- the book ---------------------------------------------------------------------------------------


Group = Tuple[str, ...]


class EntryBook:
    """The entries of one clone in memory, and the rules they are held to."""

    def __init__(
        self,
        parameters: Mapping[str, Parameter],
        *,
        boundary: Callable[[Continuation, int], int],
        spans: Callable[[Continuation, int], Sequence[Tuple[int, int]]],
        continuations: Sequence[Continuation],
    ) -> None:
        self.parameters = dict(parameters)
        self._boundary = boundary
        self._spans = spans
        self._conts = list(continuations)
        self._entries: List[Entry] = []
        self._by_tick: Dict[int, List[Entry]] = {}
        #: The winner of each group of each parameter over every entry the law takes: the law in
        #: force from the last ``from`` on. Kept as entries arrive, so judging one costs no pass over
        #: the log.
        self._current: Dict[str, Dict[Group, Entry]] = {}
        #: For each parameter and group, the winner at each ``from``: the pieces of the law.
        self._timeline: Dict[str, Dict[Group, Dict[int, Entry]]] = {}
        #: The ``seq`` of each stored entry the law cannot take (its parameter or its shape is not
        #: one the bundle opens): it is in the log and its tick's digest, and never in the law.
        self._outside: Set[int] = set()
        #: Where each entry's line starts in the log, in bytes, and last where the next one will.
        self._ends: List[int] = [0]
        #: Each entry's own divergence from the bundle, worked out once.
        self._divergences: Dict[int, Decimal] = {}
        #: The schedules each continuation's law was last set to, and the tick they hold through.
        self._schedules: Dict[int, Dict[str, Schedule]] = {}
        self._compiled: Optional[int] = None

    @classmethod
    def build(
        cls,
        simulation: Mapping[str, Any],
        continuations: Sequence[Continuation],
        *,
        boundary: Callable[[Continuation, int], int],
        spans: Callable[[Continuation, int], Sequence[Tuple[int, int]]],
    ) -> "EntryBook":
        """The book for a Simulation's ``spec.clone.open`` over the clone's continued histories.

        *boundary* gives, for a continuation and a tick, the first instant in the chain's unit that
        the law an entry sets at that tick holds from (:meth:`compile`). *spans* gives what one call
        can read from that tick on, in the same unit, each as the units before the law holds and
        after: an entry is held to the step cap over them (:meth:`propose`). A bound this engine cannot
        read makes its parameter take no entry; it never stops a clone.
        """
        spec = simulation.get("spec")
        clone = spec.get("clone") if isinstance(spec, Mapping) else None
        opened = clone.get("open") if isinstance(clone, Mapping) else None
        parameters: Dict[str, Parameter] = {}
        if isinstance(opened, Mapping):
            for key in sorted(name for name in opened if isinstance(name, str)):
                bound = opened[key]
                try:
                    if not isinstance(bound, Mapping):
                        raise EntryError(f"open[{key!r}] is a mapping")
                    parameters[key] = parameter_for(key, bound, continuations)
                except EntryError as error:
                    parameters[key] = _unreadable(key, str(error))
        return cls(parameters, boundary=boundary, spans=spans, continuations=continuations)

    # -- the log --

    def __len__(self) -> int:
        return len(self._entries)

    @property
    def entries(self) -> Tuple[Entry, ...]:
        return tuple(self._entries)

    def lines(self) -> List[bytes]:
        return [entry.line() for entry in self._entries]

    def at_tick(self, tick: int) -> List[Entry]:
        """The entries that take effect at *tick*, in the order the log holds them."""
        return list(self._by_tick.get(tick, ()))

    def digest_at(self, tick: int) -> Optional[str]:
        """The digest of the entries that take effect at *tick*, for its leaf; ``None`` for none."""
        return digest_of(entry.line() for entry in self._by_tick.get(tick, ()))

    def count_through(self, tick: int) -> int:
        """How many entries are in force by *tick*: those whose ``from`` is *tick* or earlier."""
        # ``from`` never goes back along the log, so the entries by *tick* are its first ones.
        return bisect_right(self._entries, tick, key=lambda entry: entry.from_tick)

    def through(self, tick: int) -> List[Entry]:
        return [entry for entry in self._entries if entry.from_tick <= tick]

    def _add(self, entry: Entry, *, lawful: bool = True, size: Optional[int] = None) -> None:
        self._entries.append(entry)
        self._ends.append(self._ends[-1] + (len(entry.line()) + 1 if size is None else size))
        self._by_tick.setdefault(entry.from_tick, []).append(entry)
        if not lawful:
            self._outside.add(entry.seq)
            return
        declared = self.parameters[entry.parameter]
        group = self._group_key(declared, entry)
        held = self._current.setdefault(entry.parameter, {})
        best = held.get(group)
        if best is None or entry.rank > best.rank:
            held[group] = entry
        at = self._timeline.setdefault(entry.parameter, {}).setdefault(group, {})
        best = at.get(entry.from_tick)
        if best is None or entry.rank > best.rank:
            at[entry.from_tick] = entry

    # -- what is in force --

    def _group_key(self, parameter: Parameter, entry: Entry) -> Group:
        held = dict(entry.group)
        return tuple(held[name] for name in parameter.by)

    def in_force(self, parameter: Parameter, tick: int) -> Dict[Group, Entry]:
        """The winning entry of each group of *parameter* at *tick*: the greatest ``(from, author rank, seq)``.

        An entry the law cannot take is never in force.
        """
        winners: Dict[Group, Entry] = {}
        for group, at in self._timeline.get(parameter.key, {}).items():
            # The pieces are in the order of the log, whose ``from`` never goes back.
            latest = next((from_tick for from_tick in reversed(at) if from_tick <= tick), None)
            if latest is not None:
                winners[group] = at[latest]
        return winners

    def _latest(self, parameter: Parameter, extra: Optional[Entry] = None) -> Dict[Group, Entry]:
        """The winners of *parameter* over every entry the law takes, with *extra* judged among them.

        Every ``from`` in the log is at or before the next one's, so this is the law in force at the
        ``from`` of an entry being judged, read from what :meth:`_add` keeps.
        """
        winners = dict(self._current.get(parameter.key, {}))
        if extra is not None:
            group = self._group_key(parameter, extra)
            best = winners.get(group)
            if best is None or extra.rank > best.rank:
                winners[group] = extra
        return winners

    # -- the rules --

    def _shape(self, parameter: Parameter, group: Any, value: Any, *, bounds: bool = True) -> Entry:
        """The entry an author's three members make, checked; the kernel's members are filled in by the caller.

        Without *bounds* only what the law needs to apply the entry is checked: the parameter
        takes entries, the group names a level of each column of ``by``, and the value is a
        multiplier or a row over the states the bundle allows. With *bounds*, also the range of a
        multiplier and the rates it gives, and a row's weights of one step at least totalling the grid.
        """
        if parameter.problem is not None:
            raise EntryError(f"{parameter.key} takes no entry: {parameter.problem}")
        if not isinstance(group, Mapping) or not all(
            isinstance(name, str) and isinstance(level, str) for name, level in group.items()
        ):
            raise EntryError("a group maps each column of the parameter's by to a level, both text")
        if set(group) != set(parameter.by):
            raise EntryError(
                f"the group of {parameter.key} names the columns {list(parameter.by)}, "
                f"not {sorted(group)}"
            )
        for name in parameter.by:
            level = group[name]
            if level not in parameter.levels[name]:
                raise EntryError(
                    f"{level!r} is not a level of {name!r} "
                    f"(levels: {sorted(parameter.levels[name])})"
                )
        pairs = tuple(sorted(group.items()))
        if parameter.kind == _MULTIPLIER:
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or not 0 <= value <= MOST_WHOLE
            ):
                raise EntryError(
                    f"the value of {parameter.key} is a whole number of thousandths from 0 to "
                    f"{MOST_WHOLE} (1500 is 1.5 times the bundle's rate)"
                )
            if bounds and parameter.times is not None:
                low, high = parameter.times
                if not low * tilt.THOUSANDTHS <= value <= high * tilt.THOUSANDTHS:
                    raise EntryError(
                        f"{value} thousandths is outside the range open for {parameter.key}: "
                        f"{float(low * tilt.THOUSANDTHS):g} to {float(high * tilt.THOUSANDTHS):g}"
                    )
            if bounds:
                _check_rates(parameter, value)
            return Entry(0, 0, "person", parameter.key, pairs, value)
        if not isinstance(value, Mapping) or not value:
            raise EntryError(
                f"the value of {parameter.key} is an object from each state to a weight in millionths"
            )
        source = dict(pairs)[parameter.column or ""]
        allowed = {name for name, weight in parameter.rows.get(source, {}).items() if weight > 0}
        if not all(isinstance(state, str) for state in value) or set(value) != allowed:
            raise EntryError(
                f"a row leaving {source!r} names exactly the states the bundle allows "
                f"({sorted(allowed)}), not {sorted(str(state) for state in value)}"
            )
        weights = {}
        least = 1 if bounds else 0
        for state, weight in value.items():
            if (
                isinstance(weight, bool)
                or not isinstance(weight, int)
                or not least <= weight <= MOST_WHOLE
            ):
                raise EntryError(
                    f"the weight of {state!r} is a whole number of millionths, {least} or more"
                )
            weights[state] = weight
        total = sum(weights.values())
        if total == 0 or (bounds and total != tilt.GRID):
            raise EntryError(f"the weights of a row total {tilt.GRID:,} millionths, not {total:,}")
        return Entry(0, 0, "person", parameter.key, pairs, tuple(sorted(weights.items())))

    def _divergence_of(self, parameter: Parameter, entry: Entry) -> Decimal:
        """*entry*'s own divergence from the bundle's law, worked out once per entry of the log."""
        held = self._divergences.get(entry.seq) if entry.seq else None
        if held is not None:
            return held
        if parameter.kind == _MULTIPLIER:
            assert isinstance(entry.value, int)
            found = tilt.multiplier_divergence(entry.value)
        else:
            source = dict(entry.group)[parameter.column or ""]
            assert isinstance(entry.value, tuple)
            found = tilt.row_divergence(dict(entry.value), parameter.rows[source])
        return found

    def _window_total(self, parameter: Parameter, winners: Mapping[Group, Entry]) -> Decimal:
        """The sum, over the groups of *parameter* in canonical order, of each winner's divergence."""
        total = Decimal(0)
        for group in sorted(winners):
            total = tilt.CONTEXT.add(total, self._divergence_of(parameter, winners[group]))
        return total

    def _row_cap(self, parameter: Parameter, entry: Entry) -> Decimal:
        """What a row of *entry*'s group may diverge by: ``klPerDecision`` and what ``klPerWindow`` leaves."""
        group = self._group_key(parameter, entry)
        others = {name: held for name, held in self._latest(parameter).items() if name != group}
        caps: List[Decimal] = []
        if parameter.kl_per_decision is not None:
            caps.append(parameter.kl_per_decision)
        if parameter.kl_per_window is not None:
            used = self._window_total(parameter, others)
            caps.append(max(Decimal(0), tilt.CONTEXT.subtract(parameter.kl_per_window, used)))
        return min(caps)

    def _multiplier_over(self, parameter: Parameter, entry: Entry) -> Optional[str]:
        """Why a multiplier passes a cap: its own divergence over ``klPerDecision``, or its groups' over ``klPerWindow``."""
        own = self._divergence_of(parameter, entry)
        if parameter.kl_per_decision is not None and own > parameter.kl_per_decision:
            return (
                f"{entry.value} thousandths diverges {own:.6g} nats from the bundle's rate, over "
                f"klPerDecision, {parameter.kl_per_decision:g}"
            )
        total = self._window_total(parameter, self._latest(parameter, entry))
        if parameter.kl_per_window is not None and total > parameter.kl_per_window:
            return (
                f"the groups of {parameter.key} would diverge {total:.6g} nats from the bundle, "
                f"over klPerWindow, {parameter.kl_per_window:g}"
            )
        return None

    def _too_many_steps(self, parameter: Parameter, entry: Entry) -> Optional[str]:
        """Why an entry could take an entity past the cap on its steps in a tick.

        A tick past the cap is refused whole (``FLX-3406``), and every resume meets it again, so
        such an entry would stop the clone there. A multiplier of 1 or less on the dwell is always taken.
        """
        if parameter.path != DWELL:
            return self._adds_steps(parameter, entry)
        cont = parameter.cont
        assert cont is not None and cont.family is not None and isinstance(entry.value, int)
        most = most_dwell_rate(
            cont,
            self._spans(cont, entry.from_tick),
            dict(entry.group).get(cont.family.given or ""),
        )
        if most is None or entry.value <= most * tilt.THOUSANDTHS:
            return None
        return (
            f"{entry.value} thousandths is too fast for this clone: an entity takes at most "
            f"{MAX_STEPS_PER_TICK} steps in one tick, those a lag held back and those it takes in other "
            "levels among them, and an entry may give it "
            f"{EXPECTED_STEPS_UNDER_ENTRY} expected steps at most, to leave room for chance; the "
            f"largest value for this group is {int(most * tilt.THOUSANDTHS)} thousandths"
        )

    def _adds_steps(self, parameter: Parameter, entry: Entry) -> Optional[str]:
        """Why a hazard below the bundle's, or a row that is not the bundle's, could take an entity past the cap.

        Neither changes a dwell. The first keeps an entity going that would have ended, and the second
        can send it to a short dwell more often. Where every dwell leaves room for an entity that stays
        in it, at each rate :meth:`_no_room` counts, both are taken. A value in force already changes no step.
        """
        cont = parameter.cont
        assert cont is not None
        if parameter.kind == _MULTIPLIER:
            assert isinstance(entry.value, int)
            if entry.value >= tilt.THOUSANDTHS:
                return None
            what, taken = f"{entry.value} thousandths lets", "a value of 1000 or more is"
        else:
            assert isinstance(entry.value, tuple)
            source = dict(entry.group)[parameter.column or ""]
            if tilt.is_bundles_row(dict(entry.value), parameter.rows[source]):
                return None
            if _tracked_place(cont, parameter.column or "") not in self._read_places(parameter):
                return None
            what, taken = "this row could let", "the bundle's own row is"
        past = self.in_force(parameter, entry.from_tick - 1).get(self._group_key(parameter, entry))
        if past is not None and past.value == entry.value:
            return None
        if not self._no_room(cont, entry.from_tick):
            return None
        return (
            f"{what} an entity take more steps than the bundle does, and the shortest dwell leaves no "
            f"room for that: an entity takes at most {MAX_STEPS_PER_TICK} steps in one tick, those a "
            "lag held back among them, and one that stays in that dwell, at the bundle's rate or a "
            f"faster one, is expected to take more than {EXPECTED_STEPS_UNDER_ENTRY}; {taken} still taken"
        )

    def _read_places(self, parameter: Parameter) -> Set[int]:
        """The tracked places a dwell, a hazard or another parameter of *parameter*'s history reads."""
        cont = parameter.cont
        assert cont is not None
        found = {place for place in (cont.family_place, cont.hazard_place) if place is not None}
        for other in self.parameters.values():
            if other is not parameter and other.cont is cont and other.problem is None:
                found.update(other.places())
        return found

    def _no_room(self, cont: Continuation, tick: int) -> bool:
        """Whether the rule finds a dwell, at *tick*, that is too short for an entity to stay in.

        Each dwell counts at the bundle's rate, even where an entry slows it, since a multiplier of 1 is
        always taken again. A faster rate of an earlier version counts too when the rule refuses it at
        the tick it was given for, until another replaces it.
        """
        spans = self._spans(cont, tick)
        if leaves_no_room(cont, spans):
            return True
        rate = self.parameters.get(f"{cont.expose_id}.{DWELL}")
        if rate is None or rate.problem is not None:
            return False
        return any(self._too_many_steps(rate, held) for held in self._latest(rate).values())

    def _check_groups(self, parameter: Parameter, candidate: Entry) -> None:
        if len(self._latest(parameter, candidate)) > MOST_GROUPS:
            raise EntryError(f"{parameter.key} holds at most {MOST_GROUPS} groups")

    def propose(
        self,
        parameter: str,
        group: Mapping[str, str],
        value: Any,
        *,
        author: str = "person",
        tick: int,
        held: Optional[Entry] = None,
    ) -> Verdict:
        """Accept, pull back or refuse an author's proposal to take effect from *tick*, the first tick not yet generated.

        The returned entry has its ``seq`` and ``from`` set and its value as the kernel will hold
        it. Nothing is written; the caller appends the entry's line to the log, and then
        :meth:`record` makes it part of the book. *tick* is never before the ``from`` of the last
        entry in the log.

        *held* is the entry the log holds for the proposal, when a tick is made again. An earlier
        version did not judge an entry on the step cap, so one the log holds is taken as it was then.
        """
        if author not in AUTHORS:
            raise EntryError(f"an author is one of {', '.join(AUTHORS)}")
        if isinstance(tick, bool) or not isinstance(tick, int) or not 1 <= tick <= MOST_WHOLE:
            raise EntryError("an entry takes effect from tick 1 or later")
        if self._entries and tick < self._entries[-1].from_tick:
            raise EntryError(
                f"an entry takes effect from tick {self._entries[-1].from_tick} or later, the "
                "last entry's tick"
            )
        if len(self._entries) >= MOST_ENTRIES:
            return Verdict(REFUSED, f"the log holds {MOST_ENTRIES:,} entries, its most")
        declared = self.parameters.get(parameter)
        if declared is None:
            named = sorted(self.parameters)
            return Verdict(
                REFUSED,
                f"{parameter!r} is not open: the Simulation's spec.clone.open names "
                f"{named if named else 'no parameter'}",
            )
        try:
            shaped = self._shape(declared, group, value)
            entry = dataclasses.replace(
                shaped, seq=len(self._entries) + 1, from_tick=tick, author=author
            )
            self._check_groups(declared, entry)
        except EntryError as error:
            return Verdict(REFUSED, str(error))
        if declared.kind == _MULTIPLIER:
            over = self._multiplier_over(declared, entry)
            total = self._window_total(declared, self._latest(declared, entry))
            if over is None and entry != held:
                over = self._too_many_steps(declared, entry)
            if over is not None:
                return Verdict(REFUSED, over, divergence=format(total, "f"))
            return _written(
                Verdict(ACCEPTED, "accepted", entry, format(total, "f")), self._ends[-1]
            )
        return _written(self._propose_row(declared, entry, held), self._ends[-1])

    def _propose_row(self, parameter: Parameter, entry: Entry, held: Optional[Entry]) -> Verdict:
        cap = self._row_cap(parameter, entry)
        source = dict(entry.group)[parameter.column or ""]
        assert isinstance(entry.value, tuple)
        row, divergence = tilt.pull_back(dict(entry.value), parameter.rows[source], cap)
        if row is None:
            return Verdict(
                REFUSED,
                f"no row within {cap:g} nats of the bundle's row fits for {parameter.key}; "
                "the bundle's row stays in force",
            )
        pulled = tuple(sorted(row.items())) != entry.value
        entry = dataclasses.replace(entry, value=tuple(sorted(row.items())))
        over = None if entry == held else self._too_many_steps(parameter, entry)
        if over is not None:
            return Verdict(REFUSED, over)
        return Verdict(
            PULLED_BACK if pulled else ACCEPTED,
            (
                f"pulled back to {divergence:.6g} nats from the bundle's row, the most {cap:g} allows"
                if pulled
                else "accepted"
            ),
            entry,
            format(divergence, "f"),
        )

    def record(self, entry: Entry) -> None:
        """Make an accepted entry part of the book, once its line is written and synced."""
        if entry.seq != len(self._entries) + 1:
            raise EntryError(f"the next entry is seq {len(self._entries) + 1}, not {entry.seq}")
        self._add(entry)

    # -- replaying a stored log --

    def load(self, lines: Sequence[bytes]) -> List[str]:
        """Read a stored log into the book, and say what does not hold in it, in words.

        Every line is read as :func:`entry_from_line` reads one, ``seq`` runs from 1 and ``from``
        never goes back, and each entry is held to the bounds of its parameter against the entries
        before it: a ``times`` range, the rates the kernel draws, the groups of a parameter, the
        caps per decision and per window, and a row's divergence within what its caps leave. Only a
        damaged log breaks them, since an entry that passed them at acceptance passes them again.
        The step cap is not among them: it is judged only when an entry is proposed, since a log an
        earlier version wrote may hold an entry past it, and its clone must still open to take
        the entry that lets it go on.
        The book keeps every entry that reads, so its tick's digest is the log's. An entry the law
        can apply is in the law even when it breaks a bound, so a window it takes past its cap
        shows it; one it cannot apply (a parameter not open, a group or a value of another shape)
        is left out of the law. The problems are reported with the rest of the clone.
        """
        problems: List[str] = []
        self._entries, self._by_tick, self._outside, self._ends = [], {}, set(), [0]
        self._current, self._timeline, self._divergences = {}, {}, {}
        self._schedules, self._compiled = {}, None
        for cont in self._conts:
            cont.law.set({})
        last_from = 1
        for place, line in enumerate(lines, start=1):
            try:
                entry = entry_from_line(line)
            except EntryError as error:
                problems.append(f"entry {place}: {error}")
                break
            if entry.seq != place:
                problems.append(f"entry {place}: seq is {entry.seq}, the line's place in the log")
                break
            if entry.from_tick < last_from:
                problems.append(f"entry {place}: from {entry.from_tick} goes back from {last_from}")
                break
            last_from = entry.from_tick
            found, lawful = self._hold(entry)
            problems.extend(found)
            self._add(entry, lawful=lawful, size=len(line) + 1)
        return problems

    def _hold(self, entry: Entry) -> Tuple[List[str], bool]:
        """What *entry* breaks against the entries before it, and whether the law can apply it."""
        place = f"entry {entry.seq}"
        declared = self.parameters.get(entry.parameter)
        if declared is None:
            return [f"{place}: {entry.parameter!r} is not open in the Simulation"], False
        value = entry.value if isinstance(entry.value, int) else dict(entry.value)
        try:
            self._shape(declared, dict(entry.group), value, bounds=False)
        except EntryError as error:
            return [f"{place}: {error}"], False
        self._divergences[entry.seq] = self._divergence_of(declared, entry)
        try:
            shaped = self._shape(declared, dict(entry.group), value)
            self._check_groups(declared, entry)
        except EntryError as error:
            return [f"{place}: {error}"], True
        if shaped.value != entry.value:
            return [f"{place}: its value is not the one it states"], True
        if declared.kind == _MULTIPLIER:
            over = self._multiplier_over(declared, entry)
            return ([] if over is None else [f"{place}: {over}"]), True
        if self._divergence_of(declared, entry) > self._row_cap(declared, entry):
            return [f"{place}: its row is farther from the bundle's than the caps allow"], True
        return [], True

    # -- the law --

    def window_total(self, parameter: str, tick: int) -> Decimal:
        """The summed divergence, in nats, of the groups of *parameter* in force at *tick*."""
        declared = self.parameters[parameter]
        return self._window_total(declared, self.in_force(declared, tick))

    def compile(self, tick: int) -> None:
        """Set each continuation's law to what the entries in force by *tick* say.

        A piece starts where the book's *boundary* says for its ``from``. Only the groups some
        entry names have a schedule, so a clone with no entry has a law that changes nothing. A
        clone steps through its ticks in order, so a call for a later tick rebuilds only the groups
        an entry in between names; any other call rebuilds the whole law.
        """
        touched: Optional[Set[Tuple[str, Group]]] = None
        if self._compiled is not None and tick >= self._compiled:
            touched = set()
            for from_tick in range(self._compiled + 1, tick + 1):
                for entry in self._by_tick.get(from_tick, ()):
                    if entry.seq not in self._outside:
                        declared = self.parameters[entry.parameter]
                        touched.add((entry.parameter, self._group_key(declared, entry)))
        for cont in self._conts:
            held = self._schedules.setdefault(id(cont), {})
            for parameter in self.parameters.values():
                if parameter.problem is not None or parameter.cont is not cont:
                    continue
                if touched is None:
                    made = self._schedule(parameter, tick, None, None)
                elif any(key == parameter.key for key, _ in touched):
                    groups = {group for key, group in touched if key == parameter.key}
                    made = self._schedule(parameter, tick, held.get(parameter.path), groups)
                else:
                    continue
                if made is None:
                    held.pop(parameter.path, None)
                else:
                    held[parameter.path] = made
            cont.law.set(held)
        self._compiled = tick

    def _schedule(
        self,
        parameter: Parameter,
        tick: int,
        before: Optional[Schedule],
        groups: Optional[Set[Group]],
    ) -> Optional[Schedule]:
        """*parameter*'s schedule by *tick*: the pieces of *groups* made again over *before*, or of every group."""
        assert parameter.cont is not None
        cont = parameter.cont
        timeline = self._timeline.get(parameter.key, {})
        made: Dict[Group, Tuple[Tuple[int, Any], ...]] = (
            dict(before.groups) if before is not None and groups is not None else {}
        )
        for group in sorted(timeline if groups is None else groups):
            at = timeline.get(group, {})
            pieces: List[Tuple[int, Any]] = []
            previous: Any = Fraction(1) if parameter.kind == _MULTIPLIER else None
            for from_tick in sorted(from_tick for from_tick in at if from_tick <= tick):
                value = self._value_of(parameter, at[from_tick])
                if value == previous:
                    continue
                previous = value
                pieces.append((self._boundary(cont, from_tick), value))
            if pieces:
                made[group] = tuple(pieces)
            else:
                made.pop(group, None)
        if not made:
            return None
        return Schedule(parameter.places(), made)

    def _value_of(self, parameter: Parameter, entry: Entry) -> Any:
        if parameter.kind == _MULTIPLIER:
            assert isinstance(entry.value, int)
            return Fraction(entry.value, tilt.THOUSANDTHS)
        source = dict(entry.group)[parameter.column or ""]
        assert isinstance(entry.value, tuple)
        bundle = parameter.rows[source]
        total = sum(bundle.values(), Fraction(0))
        if all(
            bundle.get(state, Fraction(0)) * tilt.GRID == weight * total
            for state, weight in entry.value
        ) and {state for state, weight in bundle.items() if weight > 0} == {
            state for state, _ in entry.value
        }:
            return None
        return level_table(
            [(state, Fraction(weight, tilt.GRID)) for state, weight in entry.value],
            f"entry {entry.seq}",
        )


def _written(verdict: Verdict, held: int) -> Verdict:
    """*verdict*, refused when a log of *held* bytes with its entry could not be read back (:func:`read_lines`)."""
    if verdict.entry is None:
        return verdict
    line = verdict.entry.line()
    if len(line) > MAX_LINE_BYTES:
        return Verdict(REFUSED, f"the entry's line is above {MAX_LINE_BYTES:,} bytes")
    if held + len(line) + 1 > MAX_LOG_BYTES:
        return Verdict(REFUSED, f"the log would pass {MAX_LOG_BYTES:,} bytes, its most")
    return verdict


def book_before(book: EntryBook, seq: int, held: Optional[EntryBook] = None) -> EntryBook:
    """*book* as it stood when entry *seq* was judged: its entries before *seq*, over the same parameters.

    *held*, a book this function gave for an earlier place of the same log, is moved forward to
    *seq* rather than made again, so a walk along a log adds each entry once. A book ahead of
    *seq* is not used. The book holds no continuation to set, so judging on it changes no clone's law.
    """
    if held is None or len(held) > seq - 1:
        held = EntryBook(
            book.parameters, boundary=book._boundary, spans=book._spans, continuations=()
        )
    for place in range(len(held), min(seq - 1, len(book))):
        entry = book._entries[place]
        if entry.seq in book._divergences:
            held._divergences[entry.seq] = book._divergences[entry.seq]
        size = book._ends[place + 1] - book._ends[place]
        held._add(entry, lawful=entry.seq not in book._outside, size=size)
    return held


def _unreadable(key: str, why: str) -> Parameter:
    """A parameter whose ``open`` bound this engine cannot read: it takes no entry, and says why."""
    return Parameter(key, key, None, _MULTIPLIER, (), None, None, None, None, {}, {}, why)


def _base_rates(parameter: Parameter) -> List[Decimal]:
    """The rates a multiplier on *parameter* scales, each as the kernel's draw reads it."""
    cont = parameter.cont
    assert cont is not None
    found: List[Decimal] = []
    if parameter.path == HAZARD and cont.hazard is not None:
        hazard = cont.hazard
        for text in (hazard.per_year, hazard.otherwise, *(held for _, held in hazard.states)):
            if text is not None and Fraction(text) > 0:
                found.append(_rate_of(YEAR_DAYS / Fraction(text), cont.day))
    elif parameter.path == DWELL and cont.family is not None:
        members = [dwell for _, dwell in cont.family.states]
        if cont.family.otherwise is not None:
            members.append(cont.family.otherwise)
        for dwell in members:
            if isinstance(dwell, ExponentialDwell):
                found.append(_rate_of(dwell.mean, cont.day))
    return found


def _check_rates(parameter: Parameter, thousandths: int) -> None:
    """Refuse a multiplier that takes a rate outside what the kernel's binary64 draws hold (section 5.4)."""
    if thousandths == 0:
        return
    for rate in _base_rates(parameter):
        try:
            scaled = float(rate) * float(Fraction(thousandths, tilt.THOUSANDTHS))
            exponential_units(0, Decimal(scaled), 0)
        except (FluxError, OverflowError, ArithmeticError):
            raise EntryError(
                f"{thousandths} thousandths takes a rate of {parameter.key} outside what the "
                "kernel's draws hold"
            ) from None


# -- the file --------------------------------------------------------------------------------------


def log_path(clone_dir: Union[str, "os.PathLike[str]"]) -> Path:
    return Path(clone_dir) / ENTRIES_FILE


def read_lines(path: Union[str, "os.PathLike[str]"]) -> List[bytes]:
    """The whole lines of the log at *path*; none when it does not exist.

    The file is read without following a link, at most :data:`MAX_LOG_BYTES` of it, and a line
    above :data:`MAX_LINE_BYTES` is refused. A part of a line at the end, which a crash while
    appending leaves, is not a line: a writer cuts it (:func:`trim_partial_line`) before it appends.
    """
    try:
        data = safeio.read_bytes_nofollow(path, MAX_LOG_BYTES + 1)
    except FileNotFoundError:
        return []
    if len(data) > MAX_LOG_BYTES:
        raise EntryError(f"the entries log is above {MAX_LOG_BYTES:,} bytes")
    lines = data.split(b"\n")
    lines.pop()
    for line in lines:
        if len(line) > MAX_LINE_BYTES:
            raise EntryError(f"a line of the entries log is above {MAX_LINE_BYTES:,} bytes")
    return lines


def cut_partial_line(
    path: Union[str, "os.PathLike[str]"],
    *,
    limit: int,
    reads_whole: Callable[[bytes], bool],
    refuse: Callable[[str], Exception],
) -> bool:
    """Cut a part of a line a crash left at the end of an append-only log; whether it cut.

    Only a part that is not a whole line is cut: a crash cuts a line before its line feed, and a
    line cut that way does not read (*reads_whole* says whether one does). A last line that reads
    whole but lacks its line feed is not cut (a committed leaf may bind it), and neither is a log
    above *limit* bytes, which is not read whole: *refuse* is called with ``"size"``,
    ``"unterminated"`` or ``"irregular"`` and its exception raised. The entries log and a
    model-assisted clone's outcome index share this rule.
    """
    target = Path(path)
    try:
        data = safeio.read_bytes_nofollow(target, limit + 1)
    except FileNotFoundError:
        return False
    if len(data) > limit:
        raise refuse("size")
    if not data or data.endswith(b"\n"):
        return False
    size = data.rfind(b"\n") + 1
    if reads_whole(data[size:]):
        raise refuse("unterminated")
    flags = os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(target, flags)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise refuse("irregular")
        os.ftruncate(descriptor, size)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    return True


def _reads_as_entry(line: bytes) -> bool:
    try:
        entry_from_line(line)
    except EntryError:
        return False
    return True


_TRIM_REFUSALS = {
    "size": f"the entries log is above {MAX_LOG_BYTES:,} bytes",
    "unterminated": "the last entry of the log has no line feed after it",
    "irregular": "the entries log is not a regular file",
}


def trim_partial_line(path: Union[str, "os.PathLike[str]"]) -> bool:
    """Cut a part of a line at the end of the log, left by a crash while appending; whether it cut.

    :func:`cut_partial_line` over the entries log: a last line that reads as an entry but lacks its
    line feed, and a log above :data:`MAX_LOG_BYTES`, are refused as a log that does not hold.
    """
    return cut_partial_line(
        path,
        limit=MAX_LOG_BYTES,
        reads_whole=_reads_as_entry,
        refuse=lambda why: EntryError(_TRIM_REFUSALS[why]),
    )


def write_lines(path: Union[str, "os.PathLike[str]"], lines: Sequence[bytes]) -> None:
    """Write *lines* as a whole log, atomically (staged, synced to the drive, renamed): a fork's copy, or a cut.

    A cut is followed by the cut of the outcome index, and must not be the one a power loss undoes.
    """
    data = b"".join(line + b"\n" for line in lines)
    safeio.write_bytes_atomic(Path(path), data, to_drive=True)


def append_line(path: Union[str, "os.PathLike[str]"], line: bytes) -> None:
    """Append one entry's line, flushed and synced through the drive's cache, the directory too when new."""
    target = Path(path)
    existed = target.exists()
    with safeio.open_append(target) as stream:
        stream.write(line + b"\n")
        stream.flush()
        safeio.sync_file(stream.fileno(), to_drive=True)
    if not existed and os.name == "posix":
        descriptor = os.open(target.parent, os.O_RDONLY)
        try:
            safeio.sync_file(descriptor, to_drive=True)
        finally:
            os.close(descriptor)
