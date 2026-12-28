# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The ops of a table of change events beside the ops its history will make.

An ``events`` emit has one event for each version of its history (ADR 0027 section 4), so how many
inserts, updates and deletes a run holds follows from the history. The profile counted the source's
own events, and a source also sends an update that changes no tracked column. ``fluxsim verify``
compares the two as the ``levelHistogram`` of the op column. :func:`missed_event_counts` compares
them the same way before a run is made, and says so where they lie past the tolerance. ``verify``
also allows for the sampling of a run, which shrinks as the run grows (``fluxsim run --scale``),
while this distance stays: the sentence says whether a run at the bundle's own size fails already.
It changes nothing in the bundle.
"""

from __future__ import annotations

import math
from decimal import Decimal
from fractions import Fraction
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, NamedTuple, Optional, Tuple

from flux_engine.core.errors import get
from flux_engine.seam.coverage import printable
from flux_engine.seam.history import HISTORY_KEY, HistoryEntry, read_history_block
from flux_engine.seam.parameters import render_pointer
from flux_engine.seam.projections import EVENTS_KEY, EventsEntry, read_events_block
from flux_engine.seam.resolve import EXTENSION_NAMESPACE
from flux_stats.definitions import LEVEL_HISTOGRAM
from flux_stats.noise import sampling_widening, widening

if TYPE_CHECKING:
    from flux_stats.profile import ColumnEntry, Profile, StatisticEntry

__all__ = ["missed_event_counts"]

_OPS = ("c", "d", "u")
_PROPERTY = "levelHistogram"


class _Compared(NamedTuple):
    """The published and the made events per op, over the ops whose count the profile published."""

    published: Mapping[str, int]
    made: Mapping[str, int]
    #: The ops the profile lists with no count.
    withheld: Tuple[str, ...] = ()


def _exact(side: Mapping[str, int]) -> Dict[str, Fraction]:
    return {op: Fraction(count) for op, count in side.items()}


def _distance(one: Mapping[str, Fraction], other: Mapping[str, Fraction]) -> Fraction:
    """The total variation distance of the shares of two sides over the same ops."""
    whole = sum(one.values(), Fraction(0))
    rest = sum(other.values(), Fraction(0))
    apart = (abs(one[op] / whole - other[op] / rest) for op in one)
    return sum(apart, Fraction(0)) / 2


class _Judged(NamedTuple):
    """What ``verify`` compares, and what it would take to pass."""

    compared: _Compared
    #: The tolerance that covers the distance with no allowance for sampling: the distance less the
    #: reach of the profile's own noise, neither of which grows or shrinks with a run.
    needed: Fraction
    #: What ``verify`` adds to the tolerance for the sampling of a run at the bundle's own size.
    sampling: Fraction


def missed_event_counts(namespace: Mapping[str, Any], profile: "Profile") -> List[Tuple[str, str]]:
    """Subject and sentence for each events emit whose op counts lie past the tolerance of ``verify``.

    *namespace* is the simulation's namespace block as it is written. An emit is passed over when
    declared values alone do not give its counts (:func:`~flux_engine.generator.events.declared_counts`),
    and when its block scores no ungrouped ``levelHistogram`` of its op column. An emit whose ``on``
    leaves out the changes that end an entity has a sentence of its own, whatever ``verify`` finds.
    """
    histories, events = _entries(namespace)
    found: List[Tuple[str, str]] = []
    for entry in events:
        history = histories.get(entry.of)
        rows = namespace["emits"][entry.of].get("rows")
        if history is None or not isinstance(rows, int):
            continue
        lost = _ends_sentence(entry, history, rows)
        if lost is not None:
            found.append((f"{entry.emit}: events on", lost))
        place = _op_property(namespace, entry)
        if place is None:
            continue
        table = profile.tables.get(entry.emit)
        column = table.columns.get(entry.op or "") if table is not None else None
        if column is None:
            continue
        sentence = _missed(entry, history, rows, column, place)
        if sentence is not None:
            found.append((f"{entry.emit}: events {entry.op}", sentence))
    return found


def _loses_ends(entry: EventsEntry, history: HistoryEntry) -> bool:
    """Whether a change that ends an entity is in no event.

    Under ``finalVersion`` the change into the final version is the ``d``, so where ``on`` keeps no
    ``d`` that version is in the history and in no event. Under ``closeLast`` the ``d`` is the close
    of a version whose own event is there, so no change is lost.
    """
    return "d" not in entry.on and history.end is not None and history.end.mode == "finalVersion"


def _ends_sentence(entry: EventsEntry, history: HistoryEntry, rows: int) -> Optional[str]:
    """What is said of the changes that end an entity and are in no event, ``None`` when there is none.

    Under a parent's lifetime only the plan can count them, so the sentence gives no number.
    """
    from flux_engine.generator.history import ended_from_declared

    lost = ended_from_declared(history, rows) if _loses_ends(entry, history) else 0
    if lost == 0:
        return None
    many = "" if lost is None else f"{lost} "
    return (
        f"the {many}changes that end an entity of {printable(entry.of)} are in the history and in no "
        "event, since the entry's `on` leaves out d"
    )


def _missed(
    entry: EventsEntry,
    history: HistoryEntry,
    rows: int,
    column: "ColumnEntry",
    place: Tuple[int, Mapping[str, Any]],
) -> Optional[str]:
    """What is said when the counts lie past the tolerance at *place*: the numbers and the ways on."""
    from flux_engine.generator.events import declared_counts

    made = declared_counts(entry, history, rows)
    if made is None:
        return None
    index, tolerance = place
    written = str(tolerance["max"])
    allowed = Fraction(Decimal(written))
    judged = _judged(column, made, bool(tolerance.get("sampling")))
    if judged is None or judged.needed <= allowed:
        return None
    if judged.needed - judged.sampling > allowed:
        fails, sooner = "will fail", ""
    else:
        fails, sooner = "can fail", ", the sooner the more rows the run has"
    return (
        f"{_numbers(entry, history, made, judged.compared)}. So `fluxsim verify --profile` {fails} "
        f"the {_PROPERTY} of {printable(entry.op or '')}{sooner}. {_to_look_at(entry, judged.compared)}. "
        f"Otherwise {_widen(entry, index, written, judged.needed)}"
    )


def _entries(
    namespace: Mapping[str, Any],
) -> Tuple[Dict[str, HistoryEntry], Tuple[EventsEntry, ...]]:
    """The histories by emit and the events entries, as the plan reads them."""
    emits = frozenset(namespace["emits"])
    code, refusal = get("FLX-3105"), get("FLX-3403")
    events = read_events_block(
        namespace.get(EVENTS_KEY, []), emits=emits, where=EVENTS_KEY, code=code, refusal=refusal
    )
    if not events:
        return {}, ()
    histories = read_history_block(
        namespace.get(HISTORY_KEY, []), emits=emits, where=HISTORY_KEY, code=code, refusal=refusal
    )
    return {entry.emit: entry for entry in histories}, events


def _op_property(
    namespace: Mapping[str, Any], entry: EventsEntry
) -> Optional[Tuple[int, Mapping[str, Any]]]:
    """Where the block of *entry*'s emit scores the counts of its op column, and with what tolerance."""
    listed = namespace["emits"][entry.emit].get("fidelity", {}).get("properties", [])
    for index, item in enumerate(listed):
        tolerance = item.get("tolerance")
        if (
            item.get("property") == _PROPERTY
            and item.get("column") == entry.op
            and "groupBy" not in item
            and isinstance(tolerance, Mapping)
            and tolerance.get("measure") == "totalVariation"
        ):
            return index, tolerance
    return None


def _ungrouped(statistics: Tuple["StatisticEntry", ...]) -> Optional["StatisticEntry"]:
    """The level histogram of *statistics* that counts the rows of the table, in one group."""
    return next(
        (
            item
            for item in statistics
            if item.identifier == LEVEL_HISTOGRAM.identifier
            and item.group_by is None
            and item.group_by_link is None
            and item.group_by_bins is None
            and not item.per
            and len(item.groups) == 1
        ),
        None,
    )


def _published(reference: "StatisticEntry") -> Dict[str, int]:
    """The events of each op whose count the profile published: ``verify`` compares over those."""
    (group,) = reference.groups
    if group.statistic is None:
        return {}
    withheld = set(group.suppressed_cells)
    counts = zip(reference.levels, group.statistic.level_counts, strict=True)
    return {op: count for index, (op, count) in enumerate(counts) if index not in withheld}


def _noise_reach(
    column: "ColumnEntry", reference: "StatisticEntry", cells: int
) -> Optional[Fraction]:
    """How far the noise of *reference* can move the shares, ``None`` when no record is left of it.

    A column in a clique is drawn from the clique, so the noise of its own count adds to it.
    """
    reach = Fraction(0)
    for noisy in (reference, _ungrouped(column.clique_statistics)):
        if reference.cell_variance is None or noisy is None or noisy.cell_variance is None:
            continue
        (held,) = noisy.groups
        records = held.statistic.k if held.statistic is not None else 0
        total = sum(held.noisy, Fraction(0)) if held.noisy else Fraction(records)
        if total <= 0 or records <= 0:
            return None
        reach += widening(noisy.cell_variance, cells, total, records)
    return reach


def _judged(column: "ColumnEntry", made: Mapping[str, int], sampled: bool) -> Optional[_Judged]:
    """The two sides as ``verify`` compares them, or ``None`` when it has nothing to compare.

    ``verify`` compares them over the ops the profile published. It adds to the tolerance what the
    profile's noise can move the shares by (SCORECARD-SPEC.md section 9) and, for a tolerance that
    declares ``sampling`` (*sampled*), what the run's sampling can (section 9a).
    """
    reference = _ungrouped(column.statistics)
    if reference is None or not {op for op in made if made[op]} <= set(reference.levels):
        return None
    published = _published(reference)
    compared = _Compared(
        published,
        {op: made.get(op, 0) for op in published},
        tuple(op for op in reference.levels if op not in published),
    )
    rows, records = sum(compared.made.values()), sum(published.values())
    noise = _noise_reach(column, reference, len(published)) if published else None
    if noise is None or rows < 1 or records < 1:
        return None
    sampling = Fraction(0)
    if sampled:
        largest = Fraction(max(published.values()), records)
        sampling = sampling_widening(len(published), rows, largest)
    return _Judged(compared, _distance(_exact(published), _exact(compared.made)) - noise, sampling)


def _numbers(
    entry: EventsEntry,
    history: HistoryEntry,
    made: Mapping[str, int],
    compared: _Compared,
) -> str:
    """The events of the run and of the profile, each op with its count, and what the run's follow from."""
    of = printable(entry.of)
    if set(entry.on) != set(_OPS):
        follows = f"the changes of {of} that the entry keeps (`on`)"
    elif history.end is not None and history.end.mode == "closeLast":
        follows = f"one for each version of {of} and one for each entity that ends"
    else:
        follows = f"one for each version of {of}"
    counts = ", ".join(f"{op} {made[op]}" for op in _OPS if op in made)
    published = {**dict.fromkeys(compared.withheld, "withheld"), **compared.published}
    listed = ", ".join(f"{op} {published[op]}" for op in _OPS if op in published)
    return (
        f"the run makes {sum(made.values())} events ({counts}), {follows}, and the profile counts "
        f"{listed}"
    )


def _to_look_at(entry: EventsEntry, compared: _Compared) -> str:
    """What to look at before the tolerance is raised.

    The counts do not say why they differ, so each sentence names what the run holds and what follows
    *where* the profile counts something else.
    """
    published, made = compared.published, compared.made
    said = []
    dropped = [op for op in _OPS if op not in entry.on and published.get(op)]
    if dropped:
        said.append(
            f"The entry's `on` leaves out {', '.join(dropped)}, which the profile counts: where that "
            "is meant, profile the other ops alone, which keeps the check"
        )
    more = "u" in entry.on and published.get("u", 0) * sum(made.values()) > made.get("u", 0) * sum(
        published.values()
    )
    if more:
        said.append(
            "A run holds no update that changes no tracked column: where the profile counts such "
            "updates, profile the other events alone, which keeps the check"
        )
    if not said:
        said.append(
            "Where the two tables were counted over other days, profile them over the same ones, "
            "which keeps the check"
        )
    return ". ".join(said)


def _widen(entry: EventsEntry, index: int, written: str, needed: Fraction) -> str:
    """How to widen the tolerance of property *index*: its place, and the value that covers *needed*."""
    place = render_pointer(
        ("extensions", EXTENSION_NAMESPACE, "emits", entry.emit, "fidelity", "properties")
        + (str(index), "tolerance", "max")
    )
    least = Decimal(math.ceil(needed * 100)) / 100
    return (
        f"widen its tolerance: in simulation.flux.yml, raise {place} from {written} to {least} or "
        "more, which covers their whole distance"
    )
