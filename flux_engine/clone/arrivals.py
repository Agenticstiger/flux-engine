# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""New entities of a continued history (KERNEL-SPEC-2 section 8.8, ADR 0043 sections 2 and 7).

A continuation entry that declares ``arrivals`` lets a population grow. The arrivals are a Poisson
process whose rate at an instant is ``perDay`` times the seasonal factors there, drawn by thinning
(Lewis and Shedler, 1979) on **candidates numbered from 0**:

* candidate ``m`` comes a gap after candidate ``m - 1`` (the first, after ``G``): one exponential at
  the **envelope**, in whole milliseconds and at least 1;
* it is kept when its test, one ``uniform53``, falls below the rate at its instant over the
  envelope, compared as integers and exact rationals;
* a candidate that is kept is entity ``E + m`` of the history, ``E`` its entities at genesis. The
  number of one that is not kept is never used.

The envelope is ``perDay`` times the product of each factor's largest weight times the largest
multiplier the Simulation's ``spec.clone.open`` allows for :data:`PER_DAY`, so an entry on the rate can
only choose among candidates that are already there. A larger bound therefore gives other arrivals,
and a bound that names no largest multiplier is refused (:func:`largest_multiplier`).

Every draw is addressed by the candidate on a path of its own
(:data:`~flux_engine.generator.paths.ARRIVE_PATH_SHAPE`) and never by a tick, so no arrival depends on
how time is cut. This is the event-keyed addressing of Klein et al. (arXiv 2409.02086): it departs
from simulators that draw a number of births for each step. Nothing is kept between calls that is
not worked out again from the seed: :class:`Arrivals` holds its place and gives the same candidates
however it is read.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, replace
from decimal import Decimal, localcontext
from fractions import Fraction
from typing import Any, Deque, Dict, FrozenSet, Iterator, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from flux_engine.clone.block import ArrivalRate
from flux_engine.clone.continuation import POSITION_VALUE, Continuation, EntityCursor
from flux_engine.clone.entries import EntryError, parameter_for
from flux_engine.clone.keys import KeyRule, continued_key
from flux_engine.clone.refusals import clip, refuse, refuse_rate
from flux_engine.core import kernel2
from flux_engine.core.canonical import nfc
from flux_engine.core.errors import FluxError
from flux_engine.core.rng import FLX_5021
from flux_engine.core.seedtree import SeedTreeRoot, key_label, path_key
from flux_engine.generator import rows as _rows
from flux_engine.generator.dates import UNIFORM53
from flux_engine.generator.dwell import _rate_of
from flux_engine.generator.history import open_end_unit
from flux_engine.generator.paths import ARRIVE_PATH_SHAPE, arrive_path
from flux_engine.generator.rates import Rates
from flux_engine.generator.relations import (
    ChainColumn,
    EntityColumn,
    ForeignKey,
    IdentifierKey,
    KeyGrid,
    RelationReader,
    TrackedColumn,
    owner_of,
)
from flux_engine.seam.contract import LogicalKind
from flux_engine.seam.coverage import printable

__all__ = [
    "MOST_PER_DAY",
    "MOST_PER_TICK",
    "PER_DAY",
    "POSITION_GAP",
    "POSITION_PARENT",
    "POSITION_TEST",
    "Arrival",
    "ArrivalRows",
    "Arrivals",
    "arrival_holds",
    "check_arrival_rate",
    "check_arrival_rows",
    "largest_multiplier",
]

#: The positions of a history's ``arrive`` path (KERNEL-SPEC-2 section 8.8): the gap to the candidate
#: before; the thinning test; the genesis entity whose parent a new entity takes; and, from 256
#: (:data:`~flux_engine.clone.continuation.POSITION_VALUE`), the first level of tracked column ``c``.
POSITION_GAP = 0
POSITION_TEST = 1
POSITION_PARENT = 2

#: The path of the arrival rate in ``spec.clone.open``, after the history's ``exposeId`` and a dot.
PER_DAY = "arrivals.perDay"

#: The largest envelope, in candidates a day. A gap is a whole number of milliseconds of at least 1,
#: which makes a rate of ``r`` a millisecond low by about ``11 / 24 * r**2`` of itself: 6 in 100,000
#: here, and less than 1 in a billion at 1,000 a day.
MOST_PER_DAY = 1_000_000
#: The most candidates a tick may expect (``FLX-3406``).
MOST_PER_TICK = 1_000_000

_DAY_MS = 86_400_000
_HOUR_MS = 3_600_000
#: How many candidates are drawn at once: the first draw and the most, so memory stays flat.
_FIRST_CHUNK = 256
_LARGEST_CHUNK = 1 << 16
#: How much of a declared name a refusal repeats.
_SHOWN = 120
#: The picks of a foreign key that are a function of the row's own address, at any row.
_ROW_PICKS = frozenset({"declared", "uniform", "weighted"})


@dataclass(frozen=True)
class Arrival:
    """A candidate that was kept: its number and the start of the entity's first version, in the chain's unit."""

    candidate: int
    start: int


def largest_multiplier(simulation: Mapping[str, Any], cont: Continuation) -> Fraction:
    """The high end of ``times`` the Simulation's ``spec.clone.open`` gives *cont*'s arrival rate; 1 for no such key.

    The envelope is drawn under this number, and it cannot grow later without moving every candidate,
    so a bound that does not state it is refused (``FLX-3403``, naming the emit and the key): one with no
    ``times`` (``klPerWindow`` alone lets a multiplier pass 1 and names no end), one that cannot be
    read, and one with a ``by``, which has no meaning for entities that are not there yet. Any other key
    at or under the history's ``arrivals`` is refused too: opening one later, a factor say, would
    widen the envelope, and a misspelt one would leave its author with other entities than they meant.
    """
    spec = simulation.get("spec")
    clone = spec.get("clone") if isinstance(spec, Mapping) else None
    opened = clone.get("open") if isinstance(clone, Mapping) else None
    named = opened if isinstance(opened, Mapping) else {}
    root, key = f"{cont.expose_id}.arrivals", f"{cont.expose_id}.{PER_DAY}"
    under = [(nfc(str(name)), bound) for name, bound in named.items()]
    under = [(name, bound) for name, bound in under if name == root or name.startswith(root + ".")]
    for name, _ in under:
        if name != key:
            raise _refuse_open(
                cont, name, f"is no parameter of new entities; the one there is is {_shown(key)}"
            )
    if not under:
        return Fraction(1)
    bounds = [bound for _, bound in under]
    why = _unstated(key, bounds)
    if why is not None:
        raise _refuse_open(cont, key, why)
    times = parameter_for(key, bounds[0], [cont]).times
    assert times is not None  # _unstated has read it
    return times[1]


def _shown(name: str) -> str:
    """A name a bundle declares as a refusal writes it: cut at :data:`_SHOWN` characters, and quoted with
    its control characters escaped when it is not plain text."""
    return printable(name if len(name) <= _SHOWN else name[:_SHOWN] + "...")


def _refuse_open(cont: Continuation, name: str, why: str) -> FluxError:
    """``FLX-3403`` for a key of ``spec.clone.open`` at or under a history's ``arrivals``."""
    return refuse(
        cont.entry.emit,
        "arrivals",
        f"spec.clone.open[{_shown(name)}] {why}; its times, a range such as ['0.5', '2'], sets the "
        "envelope new entities are drawn under",
    )


def _unstated(key: str, bounds: Sequence[Any]) -> Optional[str]:
    """Why *bounds*, what ``spec.clone.open`` holds under *key*, do not state one largest multiplier; ``None`` when they do."""
    if len(bounds) > 1:
        return "is there twice, in two spellings of one name"
    if not isinstance(bounds[0], Mapping):
        return "is not a mapping"
    if "by" in bounds[0]:
        return "has a by, and the rate of new entities has no groups"
    if "times" not in bounds[0]:
        return "has no times"
    try:
        parameter_for(key, bounds[0], [])
    except EntryError as error:
        return f"cannot be read ({error})"
    return None


class Arrivals:
    """The numbered candidates of one continued history, and the ones that become entities.

    :attr:`accepted` lists the kept candidates in order as far as :meth:`draw_through` has read.
    Several streams of one history share one object, each with its own place in that list.
    """

    def __init__(
        self,
        cont: Continuation,
        declared: ArrivalRate,
        *,
        entities: int,
        multiplier: Fraction = Fraction(1),
    ) -> None:
        if declared.hour_of_week is not None and cont.kind is LogicalKind.DATE:
            raise refuse(
                cont.entry.emit,
                "arrivals.hourOfWeek",
                "the history's validity columns are DATE, which have no hour; a TIMESTAMP chain takes it",
            )
        self.cont = cont
        #: ``E``: the history's entities at genesis. Entity ``E + m`` is candidate ``m``.
        self.entities = entities
        self.per_day = Fraction(declared.per_day)
        self._unit = 1 if cont.kind is LogicalKind.TIMESTAMP else _DAY_MS
        #: How many units of the chain the rate is one number over: a day, or an hour of a TIMESTAMP.
        self._span = _HOUR_MS if cont.kind is LogicalKind.TIMESTAMP else 1
        self.seasons = Rates(
            column="arrivals",
            kind=cont.kind.value,
            month=declared.month,
            day_of_week=declared.day_of_week,
            hour_of_week=declared.hour_of_week,
        )
        self.constant = declared.month is declared.day_of_week is declared.hour_of_week is None
        #: The rate candidates come at, a day, which the rate at no instant passes.
        self.envelope = self.per_day * self.seasons.intensity.maximum * multiplier
        if self.envelope > MOST_PER_DAY:
            raise refuse(
                cont.entry.emit,
                "arrivals",
                f"perDay {clip(declared.per_day)}, times each factor's largest weight, times the largest "
                "multiplier spec.clone.open allows, gives an envelope above the most, "
                f"{MOST_PER_DAY} candidates a day",
            )
        self._rate: Optional[Decimal] = None
        if self.envelope > 0:
            try:
                # Section 5.4's bounds, checked before any draw (FLX-5021).
                self._rate = _rate_of(1 / self.envelope, _DAY_MS)
                longest = kernel2.exponential_units(UNIFORM53 - 1, self._rate, 0) + 1
            except FluxError as error:
                if error.code is not FLX_5021:
                    raise
                raise FluxError(
                    error.code,
                    f"continuation ({cont.entry.emit}).arrivals: perDay {clip(declared.per_day)} is "
                    "too low to draw a time from",
                ) from error
            self._chunk_cap = max(1, min(_LARGEST_CHUNK, (1 << 61) // longest))
        label, _ordinals = key_label(arrive_path(cont.sim_id, cont.expose_id, 0), ARRIVE_PATH_SHAPE)
        self._key = path_key(cont.root, label)
        self._thresholds: Dict[int, int] = {}
        self.accepted: List[Arrival] = []
        self._chunks = self._draw_chunks()
        self._reached = 0
        # The chunks that hold a candidate not yet counted, and how many went before them.
        self._held: Deque["np.ndarray"] = deque()
        self._passed = 0
        self._counted = 0

    # -- the draws --

    def draw(self, candidate: int, position: int) -> int:
        """The ``uniform53`` at *position* of *candidate*'s ``arrive`` path, at attempt 0."""
        return kernel2.philox_block((candidate, 0, position, 0), self._key)[0] >> 11

    def _uniforms(self, first: int, size: int, position: int) -> "np.ndarray":
        zeros = np.zeros(size, dtype=np.uint64)
        words = kernel2.philox_word0(
            np.arange(first, first + size, dtype=np.uint64),
            zeros,
            np.full(size, position, dtype=np.uint64),
            zeros,
            self._key,
        )
        return words >> np.uint64(11)

    def _draw_chunks(self) -> Iterator[Tuple[int, "np.ndarray"]]:
        """The candidates in chunks, without end: the first's number and each one's milliseconds after ``G``.

        The gaps are integers and are summed as integers, so the size of a chunk moves nothing.
        """
        if self._rate is None:
            return
        first, last, size = 0, 0, _FIRST_CHUNK
        while True:
            size = min(size, self._chunk_cap)
            gaps = kernel2.column_exponential_units(
                self._uniforms(first, size, POSITION_GAP), self._rate, 0
            )
            offsets = np.cumsum(np.maximum(gaps, 1)) + last
            yield first, offsets
            first, last, size = first + size, int(offsets[-1]), size * 2

    def rate_at(self, value: int) -> Fraction:
        """The arrivals a day at *value*, an instant in the chain's unit."""
        return self.per_day * self.seasons.lam(value)

    def _threshold(self, place: int) -> int:
        """The least ``uniform53`` refused in *place*, a day or for a TIMESTAMP an hour, over which the rate is one number.

        A test ``a`` is below it exactly when ``a * envelope < rate * 2**53``.
        """
        found = self._thresholds.get(place)
        if found is None:
            share = self.rate_at(place * self._span) * UNIFORM53 / self.envelope
            found = -(-share.numerator // share.denominator)
            if len(self._thresholds) >= _LARGEST_CHUNK:
                self._thresholds.clear()
            self._thresholds[place] = found
        return found

    def _starts(self, offsets: "np.ndarray") -> "np.ndarray":
        """Where candidates *offsets* milliseconds after ``G`` start: the first unit of the chain at or after each."""
        return self.cont.horizon + (offsets + (self._unit - 1)) // self._unit

    def _keep(self, first: int, offsets: "np.ndarray") -> None:
        """Test the candidates from *first* on and add the ones that are kept to :attr:`accepted`."""
        starts = self._starts(offsets)
        places = np.zeros(1, dtype=np.int64) if self.constant else starts // self._span
        distinct, at = np.unique(places, return_inverse=True)
        least = np.array([self._threshold(place) for place in distinct.tolist()], dtype=np.uint64)
        kept = self._uniforms(first, starts.shape[0], POSITION_TEST) < least[at.reshape(-1)]
        self.accepted.extend(
            Arrival(first + place, start)
            for place, start in zip(
                np.nonzero(kept)[0].tolist(), starts[kept].tolist(), strict=True
            )
        )

    def _draw_chunk(self) -> None:
        first, offsets = next(self._chunks)
        self._keep(first, offsets)
        self._held.append(offsets)
        self._reached = int(offsets[-1])

    def draw_through(self, until: int) -> None:
        """Have :attr:`accepted` hold every arrival that starts at or before *until*, in the chain's unit."""
        limit = (until - self.cont.horizon) * self._unit
        while self._rate is not None and self._reached <= limit:
            self._draw_chunk()

    def count_through(self, milliseconds: int) -> int:
        """How many candidates, kept or not, come at or before *milliseconds* since the epoch.

        A clone asks for later and later instants, and only the candidates past the last one asked
        for are held. An earlier instant is counted from the seed again.
        """
        limit = milliseconds - self.cont.horizon * self._unit
        if self._rate is None or limit <= 0:
            return 0
        if limit < self._counted:
            again = Arrivals.__new__(Arrivals)
            again.__dict__.update(self.__dict__)
            again.accepted, again._held, again._passed = [], deque(), 0
            again._chunks, again._reached, again._counted = again._draw_chunks(), 0, 0
            return again.count_through(milliseconds)
        self._counted = limit
        while True:
            while self._held and int(self._held[0][-1]) <= limit:
                self._passed += self._held.popleft().shape[0]
            if self._reached > limit:
                break
            self._draw_chunk()
        ahead = int(np.searchsorted(self._held[0], limit, side="right")) if self._held else 0
        return self._passed + ahead

    # -- an entity --

    def parent_entity(self, candidate: int) -> int:
        """The genesis entity whose parent *candidate* takes, picked uniformly over all ``E``."""
        return self.draw(candidate, POSITION_PARENT) * self.entities // UNIFORM53

    def levels(self, candidate: int) -> Tuple[str, ...]:
        """The tracked levels *candidate* starts at: each column's initial weights, at ``256 + c``."""
        return tuple(
            spec.initial.pick(self.draw(candidate, POSITION_VALUE + place))
            for place, spec in enumerate(self.cont.specs)
        )

    def cursor(self, arrival: Arrival) -> EntityCursor:
        """The cursor of the entity *arrival* makes, before its first step, which is its arrival."""
        return EntityCursor(
            entity=self.entities + arrival.candidate,
            version=0,
            levels=self.levels(arrival.candidate),
            origin=arrival.start,
            change_at=None,
            arriving=True,
        )

    # -- what is expected --

    def expected_between(self, after: int, through: int) -> Fraction:
        """The arrivals expected to start past *after* and by *through*, both in the chain's unit, exactly.

        The sum of the rate over the units, so a verifier can hold a window's count to it. The
        whole-millisecond gaps make the drawn rate lower by the share :data:`MOST_PER_DAY` states.
        """
        if through <= after:
            return Fraction(0)
        share = Fraction(self._unit, _DAY_MS)
        if self.constant:
            return self.per_day * (through - after) * share
        span = self._span
        total, value = Fraction(0), after + 1
        while value <= through:
            end = min(through, (value // span + 1) * span - 1)
            total += self.rate_at(value) * (end - value + 1)
            value = end + 1
        return total * share


def check_arrival_rate(arrivals: Arrivals, window_units: int) -> None:
    """Refuse (``FLX-3406``) a tick that expects more than :data:`MOST_PER_TICK` candidates, before any draw.

    *window_units* is the span one call reaches past the tick before it, in the chain's unit.
    """
    expected = arrivals.envelope * window_units * arrivals._unit / _DAY_MS
    if expected > MOST_PER_TICK:
        raise refuse_rate(
            arrivals.cont.entry.emit,
            "arrivals",
            f"an envelope of {float(arrivals.envelope):.6g} candidates a day gives more than "
            f"{MOST_PER_TICK} in a tick of {window_units} units; take a shorter tick or a lower rate",
        )


def arrival_holds(
    arrivals: Optional[Arrivals], arrival: Optional[Arrival], steps: EntityCursor, waiting: bool
) -> bool:
    """Whether a stored cursor has its entity arrive as the seed does; *arrival* is ``None`` for a recorded one.

    A tick takes a new entity up and steps it at once, so a cursor still arriving is one whose first
    event waits on its lag (*waiting*); any other starts nowhere before its entity does.
    """
    if arrivals is None or arrival is None:
        return not steps.arriving
    if steps.arriving:
        return waiting and steps == arrivals.cursor(arrival)
    return steps.origin >= arrival.start


# -- the row of a new entity --------------------------------------------------------------------------


def _set_by_history(driver: Any) -> bool:
    """Whether a column of the history's emit is set by the history's layout and not drawn as a cell."""
    return isinstance(driver, (EntityColumn, ChainColumn, TrackedColumn)) or (
        isinstance(driver, ForeignKey) and driver.pick == "history"
    )


def _split(plan: Any) -> Tuple[FrozenSet[str], FrozenSet[str]]:
    """The columns of *plan* the history sets, and its other keys, which no new entity's row holds yet."""
    drivers = () if plan.relations is None else plan.relations.drivers
    return (
        frozenset(name for name, driver in drivers if _set_by_history(driver)),
        frozenset(name for name, driver in drivers if isinstance(driver, (KeyGrid, IdentifierKey))),
    )


def _check_drivers(emit: str, plan: Any, primary: Sequence[str]) -> None:
    """Refuse a related column a row past the history's own has no value for."""
    for name, driver in plan.relations.drivers:
        if _set_by_history(driver):
            if isinstance(driver, ForeignKey) and driver.first_null is not None:
                raise refuse(
                    emit,
                    _shown(name),
                    "the parent's foreign key declares a nullFraction, drawn by row",
                )
            continue
        if isinstance(driver, ForeignKey) and driver.pick in _ROW_PICKS:
            continue
        if isinstance(driver, (KeyGrid, IdentifierKey)) and tuple(primary) == (name,):
            continue
        raise refuse(
            emit,
            _shown(name),
            "the column is laid out over the history's own rows (a key of several columns, a second "
            "key, or a foreign key that counts or permutes its rows), so a new entity has no value "
            "for it; a history with arrivals does not hold one",
        )


def _check_givens(emit: str, plan: Any, away: FrozenSet[str]) -> None:
    """Refuse a column drawn given one of *away*, which the history sets, or given a column of its parent."""
    parent = {
        driver.relationship
        for _, driver in plan.relations.drivers
        if isinstance(driver, ForeignKey) and driver.pick == "history"
    }
    for given in plan.relations.givens:
        if given.relationship in parent:
            raise refuse(
                emit,
                _shown(given.column),
                "the column is drawn given a column of the history's parent, which a new entity's "
                "row does not read",
            )
    for column_plan in plan.columns:
        name = column_plan.column.name
        read = [] if name in away else [p for p in column_plan.statistics.parents if p in away]
        if read:
            raise refuse(
                emit, _shown(name), f"the column is drawn given {read[0]!r}, which the history sets"
            )


def _check_rules(emit: str, plan: Any, keys: FrozenSet[str]) -> None:
    """Refuse a rule of the history's emit that reads more than the new entity's own first row."""
    rules = plan.rules
    if rules is None or rules.only_dates:
        return  # the entries of an emit with no rule date what other emits read, and no cell of its own
    if rules.links or rules.asof:
        raise refuse(
            emit,
            "arrivals",
            "the emit has a conditional or an as-of link, which a new entity cannot follow",
        )
    for rule in rules.rules:
        name = rule.column or rule.id
        reads_more = (
            rule.paths
            or rule.windowed
            or rule.previous
            or rule.summary is not None
            or rule.foreign
            or rule.foreign_columns
        ) and not rule.by_layout
        if reads_more:
            raise refuse(
                emit,
                _shown(name),
                "the rule reads another row, which a new entity's first row cannot",
            )
        if rule.within is not None or rule.duration is not None or rule.period is not None:
            raise refuse(
                emit,
                _shown(name),
                "the rule reads spec.timeBounds.end, which a new entity's row does not know",
            )
        if keys & {*rule.reads, *rule.from_columns}:
            raise refuse(
                emit,
                _shown(name),
                "the rule reads the history's surrogate key, which a clone does not make",
            )


def check_arrival_rows(emit: str, plan: Any, primary: Sequence[str]) -> None:
    """Refuse (``FLX-3403``) a history whose columns a new entity's first row cannot draw alone.

    *plan* is the history emit's plan and *primary* its primary key. A new entity's row is drawn at
    row ``N + m`` of the emit for candidate ``m``, so every column must be the history's own (the
    natural key, the parent's foreign key, the validity window, the activation, a tracked column) or a
    function of that row alone. Refused, naming the emit and the column: a column a generator plugin
    makes or a condition fixes, a second key, a foreign key that counts or permutes its rows, a
    column drawn given one the history sets, a copula over one, and a rule that reads another row,
    ``spec.timeBounds.end`` or the surrogate key.
    """
    if plan.plugin is not None or plan.conditions is not None:
        raise refuse(
            emit,
            "arrivals",
            "a generator plugin or a condition sets columns of the emit over its whole rows, so a "
            "new entity's row cannot be drawn alone",
        )
    assert plan.relations is not None  # a history's emit has a natural key
    _check_drivers(emit, plan, primary)
    held, keys = _split(plan)
    _check_givens(emit, plan, held | keys)
    if plan.copula is not None and (held | keys) & set(plan.copula.columns):
        raise refuse(emit, "arrivals", "the emit's copula holds a column the history sets")
    _check_rules(emit, plan, keys)


class ArrivalRows:
    """The first version's row of a new entity, in the history emit's columns.

    Candidate ``m``'s row is row ``N + m`` of the emit, ``N`` its genesis rows: a cell the history does
    not set is drawn there on the generator's own cell path, which no genesis row reads. The natural
    key is the one its layout gives entity ``E + m``. The parent is the parent of a genesis entity
    picked uniformly, so each parent keeps, in expectation, the share of entities genesis gave it. The
    surrogate key is NULL: a clone's streams do not carry it.
    """

    def __init__(self, arrivals: Arrivals, plan: Any, root: SeedTreeRoot, key: KeyRule) -> None:
        self.arrivals = arrivals
        self.plan = plan
        self.root = root
        self.key = key
        self._reader = RelationReader(root)
        self._reader.know(plan)
        held, keys = _split(plan)
        #: The history's surrogate key, which :meth:`row` leaves NULL.
        self.unmade = keys
        away = held | keys
        self._own = replace(
            plan,
            columns=tuple(item for item in plan.columns if item.column.name not in away),
            relations=replace(
                plan.relations,
                drivers=tuple(item for item in plan.relations.drivers if item[0] not in away),
            ),
            rules=None,
        )

    def hold_key(self, arrival: Arrival) -> None:
        """Refuse (``FLX-3403``) an entity past the room of the natural key when it comes, not at its first event."""
        room = self.key.room
        if room is not None and arrival.candidate >= room:
            continued_key(self.key, arrival.candidate)

    def parent_of(self, candidate: int, driver: ForeignKey) -> int:
        """The parent row *candidate*'s entity hangs under (:meth:`Arrivals.parent_entity`)."""
        layout = self._reader._history_of(owner_of(self.plan), driver)
        parent = layout.parent_of_entity(self.arrivals.parent_entity(candidate))
        assert parent is not None  # a history pick has a parent layout
        return parent

    def _set_value(self, name: str, driver: Any, arrival: Arrival) -> Any:
        if isinstance(driver, EntityColumn):
            return continued_key(self.key, arrival.candidate)[0]
        if isinstance(driver, ChainColumn):
            opened = open_end_unit(driver.history.entry, driver.history.kind)
            return driver.value_of(opened if driver.role == "end" else arrival.start)
        assert isinstance(driver, ForeignKey)
        parent = self.parent_of(arrival.candidate, driver)
        with localcontext(_rows._KERNEL_CONTEXT):
            return self._reader.view_value(driver.parent, driver.target_of(name), parent)

    def row(self, arrival: Arrival) -> List[Any]:
        """The row of the entity's first version, its tracked levels as text, the rules applied."""
        number = self.plan.rows + arrival.candidate
        drawn = _rows.cells_before_rules(self._own, number, number + 1, root=self.root)[0]
        cells = {
            item.column.name: value for item, value in zip(self._own.columns, drawn, strict=True)
        }
        levels = dict(
            zip(
                (tracked.column for tracked in self.arrivals.cont.entry.tracked),
                self.arrivals.levels(arrival.candidate),
                strict=True,
            )
        )
        for item in self.plan.columns:
            name = item.column.name
            if name in cells:
                continue
            if name in levels:
                cells[name] = _rows._level_to_value(levels[name], item.column)
                continue
            driver = self.plan.relations.driver(name)
            cells[name] = (
                self._set_value(name, driver, arrival) if _set_by_history(driver) else None
            )
        row = tuple(cells[item.column.name] for item in self.plan.columns)
        return list(_rows.with_rules(self.plan, (row,), number, root=self.root)[0])
