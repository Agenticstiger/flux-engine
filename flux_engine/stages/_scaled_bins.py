# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""What ``--scale`` does to a number key, and to a foreign key, that declares bins and no range.

:func:`~flux_engine.stages.scaling.scale_emit` moves the bins of a key column beside its range, one
emit at a time. Bins alone stayed as they were declared, while the keys of the parent moved: at a
scale of 2 the children reached the first half of the parents, and at 0.5 every value past the last
parent took that one. Neither was refused, and ``verify`` passed. ``init`` writes such a foreign key
over the span of its parent's key when the profile says nothing of its values.

**The rule.** The span of a key is its first and its last value. A foreign key's bins move as the span
of the key it references moves, and only then: each edge goes to the same place in the new span. The
span is read twice, from the emits as the bundle declares them and from the emits as the run holds
them, so whatever the scale did to a key counts: its range, its rows when it counts them from 1, the
rows a parent keeps for a tracked level.

**A key** of one column with bins alone is settled first, since foreign keys follow it. It grows above 1,
and only when its bins no longer hold its rows, which was refused (``FLX-3403``). One that still holds
them is laid out as it was. The key of a projection stays as it is declared: how many rows it has the
history's layout decides, after the scale. So does the key of a history that has a snapshot, which holds
the same keys by a declaration of its own. The children of a snapshot move with that declaration only
when its history's key moves too.

**Bins no row is drawn from stay,** and nothing is said of them: those of a foreign key into a history's
natural entity or into a key that is itself a foreign key, of one that is part of a key or a side of a
bridge, and of a column a projection takes from its history. A ``counts`` entry that is ``given`` a
column lists its weights by the texts of the bins' edges, so the bins of that column stay too, and
``plan`` and ``verify`` say what that means for the rows.

A plan in which some bins moved says so (``scaleBins``). A recorded plan without it is made again as
it was.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from types import MappingProxyType
from typing import (
    Any,
    Dict,
    Iterable,
    List,
    Mapping,
    NamedTuple,
    Optional,
    Sequence,
    Set,
    Tuple,
)

from flux_engine.core.canonical import nfc
from flux_engine.generator.projections import projection_of
from flux_engine.generator.relations import key_bins_fit
from flux_engine.seam.bridges import bridge_entries_of
from flux_engine.seam.conditions import CONDITIONS_KEY
from flux_engine.seam.contract import CompiledColumn, LogicalKind
from flux_engine.seam.counts import count_entries_of
from flux_engine.seam.history import HISTORY_KEY
from flux_engine.seam.projections import SNAPSHOTS_KEY, EventsEntry
from flux_engine.seam.resolve import ResolvedEmit
from flux_engine.stages.scaling import scale_text, scaled_span

__all__ = [
    "MovedBins",
    "moved_bins",
    "foreign_keys_of",
    "left_notes",
    "ScaledBins",
    "with_moved_bins",
]

#: The new declaration of each column whose bins moved, by exposeId and column.
MovedBins = Mapping[str, Mapping[str, Mapping[str, Any]]]


class ScaledBins(NamedTuple):
    """What a scale does to the bins that stand alone: the ones it moves, and the foreign keys it has to
    leave behind (expose, column, the expose referenced)."""

    moved: MovedBins = MappingProxyType({})
    left: Tuple[Tuple[str, str, str], ...] = ()


class _Span(NamedTuple):
    """The first and the last value of a key. No last: it counts the rows of a projection from 1."""

    low: Decimal
    high: Optional[Decimal]


class _Grid(NamedTuple):
    """The step between the values of a number column, and whether it counts whole numbers."""

    step: Decimal
    whole: bool


_NUMBERS = (LogicalKind.INT, LogicalKind.DECIMAL)
_DRAW = ("bins", "binWeights", "binWeightsGiven", "given")


def _columns(emit: ResolvedEmit) -> Mapping[str, Any]:
    columns = _fidelity(emit).get("columns")
    return columns if isinstance(columns, Mapping) else {}


def _fidelity(emit: ResolvedEmit) -> Mapping[str, Any]:
    fidelity = (emit.extension or {}).get("fidelity")
    return fidelity if isinstance(fidelity, Mapping) else {}


def _edges(declared: Any) -> Optional[List[Decimal]]:
    """The edges of a declaration with bins and no range, or ``None`` for any other."""
    if not isinstance(declared, Mapping) or "range" in declared:
        return None
    bins = declared.get("bins")
    if not isinstance(bins, list) or len(bins) < 2:
        return None
    try:
        return [Decimal(str(edge)) for edge in bins]
    except InvalidOperation:
        return None


# -- moving the edges --------------------------------------------------------------------------------


def _apart(
    edges: Sequence[Decimal], weights: Sequence[Any], step: Decimal
) -> Tuple[List[Decimal], List[str]]:
    """*edges* that rise, and their *weights*, with a bin whose edges met kept in its place, one *step* wide.

    It takes that step from the bin after it, or from the bin before it at the last edge. A bin beside
    it that is one step wide has none to give, so the two are one, with both weights. What is kept
    depends on the edges alone, so several lists of weights keep the same bins.
    """
    kept, shares = [edges[0]], []  # type: List[Decimal], List[Decimal]
    for edge, weight in zip(edges[1:], weights, strict=True):
        share = Decimal(str(weight))
        if edge > kept[-1]:
            kept.append(edge)
        elif shares and kept[-1] - kept[-2] <= step:
            shares[-1] += share
            continue
        elif kept[-1] + step <= edges[-1]:
            kept.append(kept[-1] + step)
        else:
            kept[-1:] = [kept[-1] - step, kept[-1]]
        shares.append(share)
    return kept, [format(share, "f") for share in shares]


def _placed(
    edges: Sequence[Decimal],
    before: Tuple[Decimal, Decimal],
    after: Tuple[Decimal, Decimal],
    scale: Decimal,
    grid: _Grid,
) -> List[Decimal]:
    """Each of *edges* at the place in the span *after* that it has in the span *before*.

    A span that grew by *scale* itself moves its edges by it, as those beside a range move, and not by
    the ratio of the two widths, which the rounding of the end shifts.
    """
    (low, high), (first, last) = before, after
    extra = 1 if grid.whole else 0  # a whole-number span counts its last value
    wide, long = last - first + extra, high - low + extra
    grown = max(scaled_span(low, high, scale, whole=grid.whole), low)
    by_scale = long == 0 or (first, last) == (low, grown)
    if by_scale:
        wide, long = scale, Decimal(1)
    placed = []
    for edge in edges:
        moved = first + (edge - low) * wide / long
        if grid.whole or not by_scale:
            moved = (moved / grid.step).to_integral_value(ROUND_HALF_UP) * grid.step
        # The last value of the one span is that of the other, and no edge crosses it.
        if edge == high:
            moved = last
        placed.append(min(moved, last) if edge < high else max(moved, last))
    return placed


def _moved(
    declared: Mapping[str, Any],
    before: Tuple[Decimal, Decimal],
    after: Tuple[Decimal, Decimal],
    scale: Decimal,
    grid: _Grid,
) -> Mapping[str, Any]:
    """*declared*, bins alone, with its edges moved as the span *before* moves to *after*."""
    edges = _edges(declared)
    assert edges is not None  # the caller asks only for bins alone
    given = declared.get("binWeightsGiven")
    lists = {None: declared["binWeights"]} if isinstance(declared.get("binWeights"), list) else {}
    if isinstance(given, Mapping):
        lists.update(given)
    if any(
        not isinstance(weights, list) or len(weights) != len(edges) - 1
        for weights in lists.values()
    ):
        return declared  # the plan says what is wrong with it
    if (
        before[0] == before[1]
    ):  # every row named the one key, so the bins lie over all there are now
        before = (edges[0], edges[-1])
    placed = _placed(edges, before, after, scale, grid)
    if placed[0] == placed[-1]:
        if after[0] == after[1]:  # the parent holds one key, so nothing is left to draw
            return {key: value for key, value in declared.items() if key not in _DRAW}
        # The bins fell on one value: they keep that place, one step wide, within the span.
        start = min(placed[0], after[1] - grid.step)
        placed = [start, *([start + grid.step] * (len(placed) - 1))]
    merged = {level: _apart(placed, weights, grid.step) for level, weights in lists.items()}
    kept = next((found[0] for found in merged.values()), placed)
    result = {**declared, "bins": [format(edge, "f") for edge in kept]}
    if None in merged:
        result["binWeights"] = merged[None][1]
    if isinstance(given, Mapping):
        result["binWeightsGiven"] = {level: merged[level][1] for level in given}
    return result


# -- the spans ---------------------------------------------------------------------------------------


class _Tables:
    """The emits of a run as the bundle declares them, or as the scale leaves them, and their keys' spans."""

    def __init__(self, emits: Sequence[ResolvedEmit]) -> None:
        self.emits = {nfc(emit.expose_id): emit for emit in emits}
        #: The declarations that replace the emits' own, by exposeId and column.
        self.found: Dict[str, Dict[str, Mapping[str, Any]]] = {}
        self.kinds: Dict[str, Dict[str, CompiledColumn]] = {}

    def get(self, name: str) -> Optional[ResolvedEmit]:
        return self.emits.get(nfc(name))

    def declared(self, emit: ResolvedEmit, name: str) -> Any:
        return self.found.get(emit.expose_id, {}).get(name, _columns(emit).get(name))

    def held(self, emit: ResolvedEmit) -> Dict[str, CompiledColumn]:
        """The columns of *emit* by name."""
        if emit.expose_id not in self.kinds:
            self.kinds[emit.expose_id] = {held.name: held for held in emit.compile().columns}
        return self.kinds[emit.expose_id]

    def number(self, emit: ResolvedEmit, name: str) -> Optional[CompiledColumn]:
        """The number column *name* of *emit*, or ``None`` for one of another kind."""
        column = self.held(emit).get(name)
        return column if column is not None and column.logical_type.kind in _NUMBERS else None

    def source(self, emit: ResolvedEmit, name: str) -> Optional[Tuple[str, str]]:
        """The history, and the column of it, a projection takes its column *name* from.

        ``None`` for a column of any other emit, and for one a projection draws itself.
        """
        projected = projection_of(emit.extension, emit.expose_id)
        if projected is None:
            return None
        _kind, of, entry = projected
        if isinstance(entry, EventsEntry):
            mapped = {**dict(entry.before), **dict(entry.after)}
            if name in mapped:
                return of, mapped[name]
        history = self.get(of)
        return (of, name) if history is not None and name in self.held(history) else None

    def span_of(self, expose_id: str, name: str) -> Optional[_Span]:
        """The span of the one-column key *name*, or ``None`` where no bins are laid over it, or it cannot move.

        So for a key of another kind, of a reference expose, of listed levels, for one that is a foreign
        key itself, and for one that counts rows the bundle does not declare.
        """
        emit = self.get(expose_id)
        if emit is None or emit.is_reference or name in _linked(emit):
            return None
        column = self.number(emit, name)
        if column is None:
            return None
        declared = self.declared(emit, name)
        held = declared if isinstance(declared, Mapping) else {}
        edges = _edges(held)
        if edges is not None:
            return _Span(edges[0], edges[-1])
        limits = held.get("range")
        if isinstance(limits, Mapping) and {"min", "max"} <= set(limits):
            try:
                return _Span(Decimal(str(limits["min"])), Decimal(str(limits["max"])))
            except InvalidOperation:
                return None
        if column.logical_type.kind is not LogicalKind.INT or {"bins", "levels", "support"} & set(
            held
        ):
            return None
        if projection_of(emit.extension, emit.expose_id) is not None:
            return _Span(Decimal(1), None)
        rows, _natural_key = _laid_over(emit, name)
        return None if rows is None else _Span(Decimal(1), Decimal(rows))


class _Mover:
    """Works the moved columns of one run out: the keys, then the foreign keys."""

    def __init__(
        self, declared: Sequence[ResolvedEmit], scaled: Sequence[ResolvedEmit], scale: Decimal
    ) -> None:
        self.scale = scale
        self.declared, self.scaled = _Tables(declared), _Tables(scaled)
        self.left: List[Tuple[str, str, str]] = []
        projections = (projection_of(emit.extension, emit.expose_id) for emit in declared)
        self.with_snapshot = {
            nfc(found[1])
            for found in projections
            if found is not None and found[0] == SNAPSHOTS_KEY
        }
        #: The columns a ``counts`` entry of a child weighs the children by: the expose and the column.
        self.given = {
            (nfc(link.target), nfc(entry.given))
            for emit in declared
            for entry in count_entries_of(emit.extension, emit.expose_id)
            for link in (emit.keys.relationships if emit.keys is not None else ())
            if entry.given is not None and link.name == entry.relationship
        }

    def is_given(self, emit: ResolvedEmit, name: str) -> bool:
        """Whether the children of *emit* are counted given its column *name*."""
        return (nfc(emit.expose_id), nfc(name)) in self.given

    def put(self, emit: ResolvedEmit, name: str, declared: Mapping[str, Any]) -> None:
        if declared != _columns(emit).get(name):
            self.scaled.found.setdefault(emit.expose_id, {})[name] = declared

    def own_keys(self, emit: ResolvedEmit) -> List[Tuple[str, CompiledColumn]]:
        """The number keys of *emit* that declare bins alone and that the scale may lay out anew."""
        projected = projection_of(emit.extension, emit.expose_id) is not None
        if self.scale < 1 or projected or emit.keys is None or emit.is_reference:
            return []
        natural = _natural(emit)
        names = sorted({*emit.keys.one_column_keys, *natural})
        if nfc(emit.expose_id) in self.with_snapshot:
            names = [name for name in names if name not in natural]
        found = [(name, self.declared.number(emit, name)) for name in names]
        return [
            (name, column)
            for name, column in found
            if column is not None
            and _edges(_columns(emit).get(name)) is not None
            and name not in _linked(emit)
            and not self.is_given(emit, name)
        ]

    def key(self, emit: ResolvedEmit, name: str, column: CompiledColumn) -> None:
        """Grow the bins of a key that no longer hold its rows at the scale."""
        rows, natural = _laid_over(self.scaled.emits[nfc(emit.expose_id)], name)
        if rows is None or key_bins_fit(column, _fidelity(emit), rows, natural=natural):
            return
        declared = _columns(emit)[name]
        edges = _edges(declared)
        assert edges is not None  # own_keys lists only bins alone
        before, grid = (edges[0], edges[-1]), _grid(column)
        after = (before[0], scaled_span(*before, self.scale, whole=grid.whole))
        self.put(emit, name, _moved(declared, before, after, self.scale, grid))

    def foreign_key(self, emit: ResolvedEmit, name: str, target: str, to_column: str) -> None:
        """Move the bins of a foreign key as the span of the key it references moves."""
        column, parent = self.declared.number(emit, name), self.declared.get(target)
        edges = _edges(_columns(emit).get(name))
        if column is None or parent is None or edges is None or to_column in _natural(parent):
            return
        if self.declared.source(emit, name) is not None:
            return
        held = self.declared.source(parent, to_column)
        if held is not None and self.declared.span_of(*held) == self.scaled.span_of(*held):
            return  # the parent's keys are its history's, and those stay, whatever its range does
        before, after = (
            tables.span_of(target, to_column) for tables in (self.declared, self.scaled)
        )
        if before is None or after is None:
            return
        grid = _grid(column)
        if before == after and before.high is not None:
            return
        (low, high), (first, last) = before, after
        if high is None or last is None:  # as many keys as rows, which the scale multiplies
            high = edges[-1]
            last = max(scaled_span(low, high, self.scale, whole=grid.whole), low)
        if self.is_given(emit, name):
            self.left.append((emit.expose_id, name, target))
            return
        moved = _moved(_columns(emit)[name], (low, high), (first, last), self.scale, grid)
        self.put(emit, name, moved)


def _grid(column: CompiledColumn) -> _Grid:
    logical = column.logical_type
    if logical.kind is LogicalKind.INT:
        return _Grid(Decimal(1), True)
    return _Grid(Decimal((0, (1,), -(logical.scale or 0))), False)


def _links(emit: ResolvedEmit) -> List[Tuple[str, str, str]]:
    """Each one-column relationship of *emit*: its column, the expose it references and the key there."""
    links = emit.keys.relationships if emit.keys is not None else ()
    return [
        (link.from_columns[0], link.target, link.to_columns[0])
        for link in links
        if len(link.from_columns) == 1
    ]


def _linked(emit: ResolvedEmit) -> Set[str]:
    """The columns of *emit* that a relationship sets."""
    links = emit.keys.relationships if emit.keys is not None else ()
    return {name for link in links for name in link.from_columns}


def _drawn_links(emit: ResolvedEmit) -> List[Tuple[str, str, str]]:
    """The one-column relationships of *emit* whose column may read bins of its own.

    A column of a key takes its values from the key's layout, unless a smaller key lays the rows out, a
    column of a wider relationship from the row that one picks, and a side of a bridge from its pairs.
    """
    if emit.keys is None:
        return []
    sides = {
        name
        for bridge in bridge_entries_of(emit.extension, emit.expose_id)
        for name in bridge.relationships
    }
    keys = [frozenset(key) for key in (*emit.keys.keys, *emit.keys.instant_keys)]
    taken = {name for key in keys if not any(other < key for other in keys) for name in key}
    for link in emit.keys.relationships:
        if len(link.from_columns) > 1 or link.name in sides or link.cardinality == "one_to_one":
            taken |= set(link.from_columns)
    return [link for link in _links(emit) if link[0] not in taken]


def _laid_over(emit: ResolvedEmit, name: str) -> Tuple[Optional[int], bool]:
    """What the key *name* holds one value of each: the entities of a history, or the rows.

    The rows are those declared, or the ones the groups of ``conditions`` add up to.
    """
    if name in _natural(emit):
        entities = (emit.extension or {})[HISTORY_KEY].get("entities")
        return (entities if isinstance(entities, int) else None), True
    if emit.declared_row_count is not None:
        return emit.declared_row_count, False
    groups = (emit.extension or {}).get(CONDITIONS_KEY)
    counts = [group.get("count") for group in groups] if isinstance(groups, list) else []
    whole = [count for count in counts if isinstance(count, int)]
    return (sum(whole) if whole and len(whole) == len(counts) else None), False


def _natural(emit: ResolvedEmit) -> Set[str]:
    """The natural entity's column of a history, laid out over its entities."""
    if emit.keys is None or not isinstance((emit.extension or {}).get(HISTORY_KEY), Mapping):
        return set()
    return {item.column for item in emit.keys.entities if item.kind == "natural"}


# -- the run -----------------------------------------------------------------------------------------


def moved_bins(
    declared: Sequence[ResolvedEmit], scaled: Sequence[ResolvedEmit], scale: Optional[Decimal]
) -> ScaledBins:
    """The columns whose bins *scale* moves though they declare no range.

    *declared* are the emits as the bundle declares them, and *scaled* the same emits as
    :func:`~flux_engine.stages.scaling.scale_emits` leaves them, the rows a floor keeps included.
    """
    if scale is None or scale == 1:
        return ScaledBins()
    mover = _Mover(declared, scaled, scale)
    for emit in declared:
        for name, column in mover.own_keys(emit):
            mover.key(emit, name, column)
    for emit in declared:
        for link in _drawn_links(emit):
            mover.foreign_key(emit, *link)
    return ScaledBins(mover.scaled.found, tuple(mover.left))


def foreign_keys_of(
    emits: Sequence[ResolvedEmit], moved: MovedBins
) -> Tuple[Tuple[str, str, str], ...]:
    """Each foreign key in *moved*: its expose, its column and the expose it references."""
    return tuple(
        (emit.expose_id, name, target)
        for emit in emits
        for name, target, _to in _links(emit)
        if name in moved.get(emit.expose_id, {})
    )


def left_notes(
    left: Iterable[Tuple[str, str, str]], scale: Decimal, *, stale: bool
) -> Tuple[str, ...]:
    """A sentence for each foreign key of *left*, whose bins stayed while its parent's keys moved.

    *stale*: an older plan left them, and a new one does not. Otherwise a ``counts`` entry is given the
    foreign key.
    """
    why = (
        "plan again to correct it"
        if stale
        else "a counts entry is given it by the names of its bins, so they cannot move; "
        "declare the bins for this size instead of scaling them"
    )
    return tuple(
        f"note: {expose_id}.{name} declares bins and no range, and they stayed in place at --scale "
        f"{scale_text(scale)} while the keys of {target} moved, so its rows are not spread over "
        f"them: {why}"
        for expose_id, name, target in left
    )


def with_moved_bins(emits: Sequence[ResolvedEmit], moved: MovedBins) -> Tuple[ResolvedEmit, ...]:
    """*emits*, scaled, with the declarations of *moved* in place of the ones the scale left."""
    return tuple(
        _with_columns(emit, moved[emit.expose_id]) if emit.expose_id in moved else emit
        for emit in emits
    )


def _with_columns(emit: ResolvedEmit, moved: Mapping[str, Mapping[str, Any]]) -> ResolvedEmit:
    columns = {name: moved.get(name, declared) for name, declared in _columns(emit).items()}
    # A foreign key left with nothing to declare is not listed, as init leaves such a one out.
    columns = {
        name: declared for name, declared in columns.items() if declared or name not in moved
    }
    fidelity = {**_fidelity(emit), "columns": columns}
    return replace(emit, extension={**(emit.extension or {}), "fidelity": fidelity})
