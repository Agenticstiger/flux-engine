# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A noisy statistic is a point estimate with a variance: what ``fluxsim init`` reads of one.

PROFILE-SPEC.md section 3a. A profile released under differential privacy writes the counts of a
noisy statistic as ``noisyCounts``: decimal strings that can be negative or fractional, each with
the variance its ``noise`` block gives. ``fluxsim init`` reads such a statistic as it reads an
exact one, through its **point estimate**: the noisy values made a valid distribution by the one
rule of :func:`flux_stats.noise.point_estimate` (non-negative, adding up to the noisy total,
every negative cell paid for by the cells above it, equal shares when the total is not above
zero), spelled as whole counts that add up to the estimated record count. It records the variance
each one carries, so a person reading the bundle's ledger can see how much noise stands behind a
number.

Everything here is post-processing of numbers the profiler released: nothing reads a record, and
nothing draws.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Collection, Dict, List, Mapping, Optional, Tuple

from flux_engine.author.basis import Basis
from flux_engine.author.forms import grouped
from flux_stats.cliques import CLIQUE_DEFINITION
from flux_stats.definitions import LEVEL_HISTOGRAM, MARGINAL_HISTOGRAM
from flux_stats.noise import PointEstimate, noise_floor, point_estimate, variance_of
from flux_stats.noise_merging import merged_runs, pooled_total, project_onto_total, spread_runs
from flux_stats.profile import NULL_COUNT_2
from flux_stats.spelling import render_exact

__all__ = ["READ_TOGETHER", "NoisyNote", "cite_noisy", "point_estimates"]

#: The key the read profile gives a history member whose bins were read together (each run's first
#: and last bin), so a reader can tell a histogram the release published from one rebuilt past the
#: noise floor. It is never in a document a profiler writes.
READ_TOGETHER = "readTogether"

_COUNT_KEYS = {
    LEVEL_HISTOGRAM.identifier: "levelCounts",
    MARGINAL_HISTOGRAM.identifier: "binCounts",
    NULL_COUNT_2: "levelCounts",
}

#: The members of a table's ``history`` that may carry noise (profile format 1-5-0), and those of
#: one of its tracked columns.
_HISTORY_MEMBERS = (
    "versionsPerEntity",
    "firstStart",
    "versionLength",
    "chain",
    "lastVersion",
    "reasons",
)
_TRACKED_MEMBERS = ("initial", "transitions")

#: Members of a history that count the same records, so they share one total: the entities (each
#: has a number of versions, a first start and a last version), and the pairs of consecutive
#: versions (each has a length and a way the two meet). A tracked column's ``initial`` is left out,
#: since a first version whose value is NULL is counted in none of its cells.
_SHARED_TOTALS = (
    ("versionsPerEntity", "firstStart", "lastVersion"),
    ("versionLength", "chain"),
)


@dataclass(frozen=True)
class NoisyNote:
    """What a noisy statistic of the profile carries, for the ledger."""

    tokens: Tuple[str, ...]
    mechanism: str
    scale: str
    #: The variance of each noisy cell, exact (``numerator/denominator`` when it does not terminate).
    variance: str
    #: The definition, and the records the point estimate counts: of an ungrouped statistic, or of
    #: a whole clique.
    definition: str = ""
    records: Optional[int] = None
    #: Of an ungrouped histogram, whether each cell's noisy count stands clear of the noise
    #: (:func:`flux_stats.noise.noise_floor`, ADR 0019, amendment of 2026-11-25); ``None`` else.
    clear: Optional[Tuple[bool, ...]] = None
    #: Of a ``nullCount/2`` (profile format 1-5-0), the count a cell must exceed to stand clear of
    #: the noise, over its two cells; ``None`` else.
    floor: Optional[Fraction] = None
    #: Of a history member, how its cells were read beyond the point estimate: the runs of bins
    #: read together and the total it shares with other members; empty when neither applies.
    read: str = ""

    @property
    def sentence(self) -> str:
        return (
            f"released with {self.mechanism} noise of scale {self.scale} (variance {self.variance} "
            "per cell), and read as a point estimate: negative cells clipped by projection, "
            "normalised, as whole counts"
        )

    def as_document(self) -> Dict[str, str]:
        document = {"mechanism": self.mechanism, "scale": self.scale, "variance": self.variance}
        if self.read:
            document["read"] = self.read
        return document


def point_estimates(
    profile: Mapping[str, Any],
    whole: Collection[Tuple[str, str]] = frozenset(),
) -> Tuple[Mapping[str, Any], Dict[Tuple[str, ...], NoisyNote]]:
    """The profile with each noisy statistic read as its point estimate, and what each one carried.

    The result has the shape of the document: a noisy statistic stays at its place in its column's
    list, so a pointer into the profile still reaches it. Its groups become ordinary count groups
    (``k`` the estimated records, ``levelCounts`` or ``binCounts`` the whole counts). A profile
    with no noisy statistic is returned as it is. The notes are keyed by the statistic's tokens.
    *whole* names the (expose, column) pairs the contract types as integers.
    """
    notes: Dict[Tuple[str, ...], NoisyNote] = {}
    tables = profile.get("tables")
    if not isinstance(tables, Mapping) or not _has_noise(profile):
        return profile, notes
    view = copy.deepcopy(dict(profile))
    for expose, table in view["tables"].items():
        cliques = table.get("cliques") if isinstance(table, dict) else None
        for index, clique in enumerate(cliques if isinstance(cliques, list) else ()):
            at: Tuple[str, ...] = ("tables", str(expose), "cliques", str(index))
            noise = clique["noise"]
            variance = variance_of(str(noise["mechanism"]), Fraction(noise["scale"]))
            notes[at] = NoisyNote(
                tokens=at,
                mechanism=str(noise["mechanism"]),
                scale=str(noise["scale"]),
                variance=render_exact(variance),
                definition=str(clique.get("definition", CLIQUE_DEFINITION)),
                records=point_estimate([Fraction(text) for text in clique["noisyCounts"]]).records,
            )
        columns = table.get("columns") if isinstance(table, dict) else None
        for name, column in (columns.items() if isinstance(columns, dict) else ()):
            statistics = column.get("statistics") if isinstance(column, dict) else None
            for index, statistic in enumerate(statistics if isinstance(statistics, list) else ()):
                tokens = ("tables", str(expose), "columns", str(name), "statistics", str(index))
                _estimate(statistic, tokens, notes)
        held = frozenset(name for table_of, name in whole if table_of == str(expose))
        _estimate_history(table, str(expose), notes, held)
    # A relationship's noisy histogram of children per parent, grouped or not (profile format
    # 1-4-0), is read as a column's is.
    relationships = view.get("relationships")
    for number, entry in enumerate(relationships if isinstance(relationships, list) else ()):
        listed = entry.get("statistics") if isinstance(entry, dict) else None
        for index, statistic in enumerate(listed if isinstance(listed, list) else ()):
            _estimate(statistic, ("relationships", str(number), "statistics", str(index)), notes)
    return view, notes


def _estimate_history(
    table: Any,
    expose: str,
    notes: Dict[Tuple[str, ...], NoisyNote],
    whole: Collection[str] = (),
) -> None:
    """Read each noisy member of a table's history, and of its tracked columns, with the noise
    floor."""
    history = table.get("history") if isinstance(table, dict) else None
    if not isinstance(history, dict):
        return
    base = ("tables", expose, "history")
    shared = _shared_totals(history, _most_records(table, history, whole))
    for key in _HISTORY_MEMBERS:
        _estimate(history.get(key), base + (key,), notes, floored=True, shared=shared.get(key))
    columns = history.get("columns")
    for name, column in (columns.items() if isinstance(columns, dict) else ()):
        for key in _TRACKED_MEMBERS:
            if isinstance(column, dict):
                _estimate(column.get(key), base + ("columns", str(name), key), notes, floored=True)


def _estimate(
    statistic: Any,
    tokens: Tuple[str, ...],
    notes: Dict[Tuple[str, ...], NoisyNote],
    *,
    floored: bool = False,
    shared: Optional[Tuple[Fraction, int]] = None,
) -> None:
    """Replace a noisy histogram's cells by their point estimate, in place, and note its noise.

    A *floored* statistic, a member of a history (profile format 1-5-0), keeps only the cells that
    stand clear of the noise (:func:`flux_stats.noise.noise_floor` over all its cells, ADR 0019,
    amendment of 2026-11-25): a cell inside it carries no weight, and a statistic with no cell
    clear of it says nothing, so its groups are read as withheld. Before that, adjacent bins of a
    marginal histogram that are each inside the floor are read together where their sum stands
    clear of it (:func:`flux_stats.noise_merging.merged_runs`), and a member that shares its total
    with other members (*shared*: the total and how many members state it) is projected onto that
    total (:func:`flux_stats.noise_merging.project_onto_total`). Both read released numbers only.
    """
    if not isinstance(statistic, dict) or "noise" not in statistic:
        return
    key = _COUNT_KEYS[statistic["definition"]]
    noise = statistic.pop("noise")
    mechanism, scale = str(noise["mechanism"]), Fraction(noise["scale"])
    cells = sum(len(group.get("noisyCounts", ())) for group in statistic["groups"])
    floor = noise_floor(mechanism, scale, max(cells, 1))
    read: List[str] = []
    if floored and not grouped(statistic):
        records, clear, standing = _estimate_merged(
            statistic, key, (mechanism, scale), shared, read
        )
    else:
        records, clear, standing = _estimate_groups(
            statistic, key, mechanism, scale, floor if floored else None
        )
    if floored and not standing:
        _withhold(statistic, key)
        records = None
    notes[tokens] = NoisyNote(
        tokens=tokens,
        mechanism=mechanism,
        scale=str(noise["scale"]),
        variance=render_exact(variance_of(mechanism, scale)),
        definition=str(statistic["definition"]),
        records=records,
        clear=clear,
        floor=floor if statistic["definition"] == NULL_COUNT_2 else None,
        read="; ".join(read),
    )


def _shared_totals(
    history: Mapping[str, Any], most: Tuple[Optional[int], ...] = (None, None)
) -> Dict[str, Tuple[Fraction, int]]:
    """The total each member of :data:`_SHARED_TOTALS` shares with the others, where two or more state one.

    A noisy member states the sum of its noisy cells, with the variance of that sum (a cell's
    variance times its cells); an exact member that publishes its count states it with none, and
    then decides the total. The shared total is the inverse-variance mean
    (:func:`flux_stats.noise_merging.pooled_total`), the best linear unbiased estimate of the one
    count the members describe. Each family's total is held to the most the profile lets the table
    hold (*most*, from :func:`_most_records`): the mean is unbiased, so where the true count is at
    that bound it would pass it half the time. Only noisy members are given it.
    """
    found: Dict[str, Tuple[Fraction, int]] = {}
    for number, family in enumerate(_SHARED_TOTALS):
        stated = [
            (key, *total)
            for key, total in ((key, _stated_total(history.get(key))) for key in family)
            if total is not None
        ]
        if len(stated) < 2:
            continue
        total = pooled_total([(value, variance) for _, value, variance in stated])
        bound = most[number]
        if bound is not None:
            total = min(total, Fraction(bound))
        if total <= 0:
            continue
        for key, _, variance in stated:
            if variance > 0:
                found[key] = (total, len(stated))
    return found


def _most_records(
    table: Mapping[str, Any], history: Mapping[str, Any], whole: Collection[str] = ()
) -> Tuple[Optional[int], ...]:
    """The most entities, and the most pairs of versions, the profile lets the history's table hold.

    The table's rows are its ``rowCount``, else its largest published column ``count``, the rows
    the bundle writes. Each entity has a version, so there are at most that many entities, and
    each has its own value of the entity key, so at most the values the key can take
    (:func:`_key_values`; *whole* names the table's columns the contract types as integers). Each pair is a version after an entity's first, so there are at most
    the rows less one. ``None`` where the profile says nothing. Published numbers only.
    """
    rows = _published_rows(table)
    bounds = [rows] if rows is not None else []
    entity = history.get("entity")
    columns = table.get("columns")
    if isinstance(entity, list) and len(entity) == 1 and isinstance(columns, Mapping):
        bounds += _key_values(columns.get(entity[0]), entity[0] in whole)
    return (min(bounds) if bounds else None, rows - 1 if rows is not None else None)


def _published_rows(table: Mapping[str, Any]) -> Optional[int]:
    """The table's ``rowCount``, else its largest published column ``count``; ``None`` if neither."""
    rows = table.get("rowCount")
    if isinstance(rows, int) and not isinstance(rows, bool) and rows >= 1:
        return rows
    columns = table.get("columns")
    counts = [
        count
        for column in (columns.values() if isinstance(columns, Mapping) else ())
        if isinstance(column, Mapping) and isinstance(column.get("metrics"), Mapping)
        for count in [_published_whole(column["metrics"].get("count"))]
        if count is not None and count >= 1
    ]
    return max(counts) if counts else None


def _key_values(column: Any, whole: bool) -> List[int]:
    """How many values a one-column key can take, by what its profile column publishes.

    *whole* says the contract types the key as an integer, so its published ``min`` to ``max``
    bounds its values too.
    """
    metrics = column.get("metrics") if isinstance(column, Mapping) else None
    if not isinstance(metrics, Mapping):
        return []
    found: List[int] = []
    distinct = _published_whole(metrics.get("distinctCount"))
    if distinct is not None and distinct >= 1:
        found.append(distinct)
    # The span of its min and max counts its values only where the contract holds it to whole
    # numbers: a profile does not say so, and a key of halves holds twice the values its span counts.
    low, high = _published_whole(metrics.get("min")), _published_whole(metrics.get("max"))
    if whole and low is not None and high is not None and high >= low:
        found.append(high - low + 1)
    return found


def _published_whole(metric: Any) -> Optional[int]:
    """A metric's published value when it is a whole number, or ``None``."""
    if not isinstance(metric, Mapping) or metric.get("status") != "F":
        return None
    value = metric.get("value")
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    try:
        number = Fraction(str(value))
    except (ValueError, ZeroDivisionError):
        return None
    return int(number) if number.denominator == 1 else None


def _stated_total(node: Any) -> Optional[Tuple[Fraction, Fraction]]:
    """The total an ungrouped history member states, with its variance; ``None`` if it states none."""
    if not isinstance(node, Mapping) or grouped(node):
        return None
    groups = node.get("groups")
    if not isinstance(groups, list) or len(groups) != 1 or not isinstance(groups[0], Mapping):
        return None
    group = groups[0]
    noise = node.get("noise")
    if isinstance(noise, Mapping):
        cells = [Fraction(text) for text in group.get("noisyCounts", ())]
        if not cells:
            return None
        cell = variance_of(str(noise["mechanism"]), Fraction(noise["scale"]))
        return sum(cells, Fraction(0)), cell * len(cells)
    count = group.get("k")
    if group.get("status") != "F" or not isinstance(count, int) or isinstance(count, bool):
        return None
    return Fraction(count), Fraction(0)


def _bin_widths(statistic: Mapping[str, Any], cells: int) -> Optional[List[Fraction]]:
    """The widths of a marginal histogram's bins, when it has one edge more than cells, increasing."""
    if statistic.get("definition") != MARGINAL_HISTOGRAM.identifier:
        return None
    edges = statistic.get("bins")
    if not isinstance(edges, list) or len(edges) != cells + 1:
        return None
    try:
        points = [Fraction(str(edge)) for edge in edges]
    except (ValueError, ZeroDivisionError):
        return None
    widths = [high - low for low, high in zip(points[:-1], points[1:], strict=True)]
    return widths if all(width > 0 for width in widths) else None


def _estimate_merged(
    statistic: Dict[str, Any],
    key: str,
    noise: Tuple[str, Fraction],
    shared: Optional[Tuple[Fraction, int]],
    read: List[str],
) -> Tuple[Optional[int], Optional[Tuple[bool, ...]], bool]:
    """Write an ungrouped history member's floored estimate in place, its bins merged and its total shared.

    A cell clear of the floor keeps its noisy value, a run of bins clear together shares its sum by
    the bins' widths, and every other cell is zero. With no run and no shared total the cells are
    read as :func:`_estimate_groups` reads them, so a release that needs neither reads as before.
    Otherwise the cells left are projected onto the shared total, or onto their own sum, and spelled
    as whole counts by the largest remainder. *read* receives a sentence for each step taken.
    """
    mechanism, scale = noise
    groups = statistic["groups"]
    if len(groups) != 1:
        cells = sum(len(group.get("noisyCounts", ())) for group in groups)
        floor = noise_floor(mechanism, scale, max(cells, 1))
        return _estimate_groups(statistic, key, mechanism, scale, floor)
    (group,) = groups
    noisy = [Fraction(text) for text in group["noisyCounts"]]
    floor = noise_floor(mechanism, scale, max(len(noisy), 1))
    widths = _bin_widths(statistic, len(noisy))
    runs = merged_runs(noisy, mechanism, scale) if widths is not None else ()
    if not runs and shared is None:
        return _estimate_groups(statistic, key, mechanism, scale, floor)
    group.pop("noisyCounts")
    clear = (
        tuple(value > floor for value in noisy)
        if statistic["definition"] in (MARGINAL_HISTOGRAM.identifier, NULL_COUNT_2)
        else None
    )
    kept = spread_runs(noisy, runs, widths or [Fraction(1)] * len(noisy), floor)
    positions = [position for position, value in enumerate(kept) if value > 0]
    for run in runs:
        read.append(f"bins {run.first + 1} to {run.last + 1}, each inside the noise, read together")
    if runs:
        statistic[READ_TOGETHER] = [[run.first, run.last] for run in runs]
    if not positions:
        group["k"] = 0
        group[key] = [0 for _ in noisy]
        return 0, clear, False
    total = shared[0] if shared is not None else sum(kept, Fraction(0))
    if shared is not None:
        read.append(
            f"projected onto the total of {int(total + Fraction(1, 2))} it shares with "
            f"{shared[1] - 1} other member{'s' if shared[1] > 2 else ''}"
        )
    projected = project_onto_total([kept[position] for position in positions], total)
    weights = [Fraction(0) for _ in noisy]
    for position, value in zip(positions, projected, strict=True):
        weights[position] = value
    counts = list(PointEstimate(total=total, weights=tuple(weights)).counts)
    group["k"] = sum(counts)
    group[key] = counts
    return group["k"], clear, True


def _estimate_groups(
    statistic: Dict[str, Any],
    key: str,
    mechanism: str,
    scale: Fraction,
    floor: Optional[Fraction],
) -> Tuple[Optional[int], Optional[Tuple[bool, ...]], bool]:
    """Write each group's point estimate in place; with a *floor*, a cell inside it counts 0.

    Returns the records of an ungrouped statistic, the cells of an ungrouped histogram or null
    count that stand clear of the noise over its own cells, and whether any cell stands clear of
    *floor*.
    """
    records: Optional[int] = None
    clear: Optional[Tuple[bool, ...]] = None
    standing = False
    whole = not grouped(statistic)
    per_cell = whole and statistic["definition"] in (MARGINAL_HISTOGRAM.identifier, NULL_COUNT_2)
    for group in statistic["groups"]:
        noisy = [Fraction(text) for text in group.pop("noisyCounts")]
        estimate = point_estimate(noisy)
        counts = list(estimate.counts)
        if floor is not None:
            counts = [
                count if value > floor else 0 for count, value in zip(counts, noisy, strict=True)
            ]
            standing = standing or any(value > floor for value in noisy)
        group["k"] = sum(counts) if floor is not None else estimate.records
        group[key] = counts
        records = group["k"] if whole else None
        if per_cell:
            single = noise_floor(mechanism, scale, len(noisy))
            clear = tuple(value > single for value in noisy)
    return records, clear, standing


def _withhold(statistic: Dict[str, Any], key: str) -> None:
    """Read every group of *statistic* as withheld: no cell of it stands clear of the noise."""
    for group in statistic["groups"]:
        group.pop("k", None)
        group.pop(key, None)
        group["status"] = "C"


def _has_noise(profile: Mapping[str, Any]) -> bool:
    tables = profile.get("tables")
    if _histories_have_noise(tables):
        return True
    for entry in profile.get("relationships") or ():
        statistics = entry.get("statistics") if isinstance(entry, Mapping) else None
        if any(isinstance(item, Mapping) and "noise" in item for item in statistics or ()):
            return True
    for table in tables.values() if isinstance(tables, Mapping) else ():
        if isinstance(table, Mapping) and table.get("cliques"):
            return True
        columns = table.get("columns") if isinstance(table, Mapping) else None
        for column in columns.values() if isinstance(columns, Mapping) else ():
            statistics = column.get("statistics") if isinstance(column, Mapping) else None
            if any(isinstance(item, Mapping) and "noise" in item for item in statistics or ()):
                return True
    return False


def _histories_have_noise(tables: Any) -> bool:
    """Whether a member of a table's history, or of one of its tracked columns, carries noise."""
    for table in tables.values() if isinstance(tables, Mapping) else ():
        history = table.get("history") if isinstance(table, Mapping) else None
        if isinstance(history, Mapping) and _history_has_noise(history):
            return True
    return False


def _history_has_noise(history: Mapping[str, Any]) -> bool:
    """Whether a member of *history*, or of one of its tracked columns, carries noise."""
    if any(
        isinstance(history.get(key), Mapping) and "noise" in history[key]
        for key in _HISTORY_MEMBERS
    ):
        return True
    columns = history.get("columns")
    return any(
        isinstance(column, Mapping)
        and any(
            isinstance(column.get(key), Mapping) and "noise" in column[key]
            for key in _TRACKED_MEMBERS
        )
        for column in (columns.values() if isinstance(columns, Mapping) else ())
    )


def cite_noisy(basis: Basis, notes: Mapping[Tuple[str, ...], NoisyNote]) -> Basis:
    """*basis* with a citation of a noisy statistic's counts pointing at the profile's own words.

    The point estimate has ``levelCounts``, ``binCounts`` and ``k`` where the document has
    ``noisyCounts``, so a pointer into the counts of a noisy statistic is rewritten to the
    ``noisyCounts`` list it was formed from (a cell stays the cell at its position).
    """
    if basis.statistic is None or not notes:
        return basis
    tokens, definition = basis.statistic
    for prefix in notes:
        size = len(prefix)
        if (
            tokens[:size] == prefix
            and tokens[size : size + 1] == ("groups",)
            and len(tokens) > size + 2
        ):
            leaf = tokens[size + 2]
            if leaf in ("levelCounts", "binCounts"):
                tokens = tokens[: size + 2] + ("noisyCounts",) + tokens[size + 3 :]
            elif leaf == "k":
                tokens = tokens[: size + 2] + ("noisyCounts",)
            return Basis(
                basis.source,
                statistic=(tokens, definition),
                contract=basis.contract,
                reason=basis.reason,
            )
    return basis


def variance_lines(notes: Mapping[Tuple[str, ...], NoisyNote]) -> List[str]:
    """One line for each noisy statistic: where it is and the noise it carries."""
    return [
        f"  - /{'/'.join(tokens)}: {note.mechanism}, scale {note.scale}, variance {note.variance}"
        for tokens, note in sorted(notes.items())
    ]
