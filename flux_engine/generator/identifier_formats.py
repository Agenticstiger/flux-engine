# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The layout of an identifier column that follows its contract's format (ADR 0030 section 2).

A format is a list of patterns, each a prefix and a mask (:mod:`flux_engine.seam.identifiers`), and
a column of ``n`` rows takes its values from them by two permutations (KERNEL-SPEC-2 section 6.4):

1. each pattern ``g`` gets ``c_g`` rows, the largest-remainder rounding of ``n`` times its share,
   a tie going to the earlier pattern;
2. row ``i`` takes the position ``j = permute/2(K_rows, n, i)``, whose pattern is the one whose run
   of positions, in pattern order, holds ``j``, at the rank ``r = j - start_g``;
3. its value is ``permute/2(K_g, D_g, r)`` written in the pattern's mask, ``D_g`` the number of
   values the pattern holds.

Both maps are one-to-one and no two patterns share a value, so no two rows do. The keys read ``H``
and never the seed, so the column holds still across a sweep, as every identifier does, and
nothing is drawn. Kernel ``0.2.0`` only.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, field, replace
from fractions import Fraction
from typing import TYPE_CHECKING, AbstractSet, Any, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

from flux_engine.core import kernel2
from flux_engine.core.canonical import canonical_bytes, nfc, sha256_hex
from flux_engine.core.errors import FluxError, register
from flux_engine.core.lrm import largest_remainder
from flux_engine.core.permute import PERMUTE_MAX_DOMAIN, permute2
from flux_engine.core.seedtree import digest_bytes, key_label
from flux_engine.generator.families import is_identifier
from flux_engine.generator.paths import GENERATOR_RULE_PATH_SHAPE, generator_rule_path
from flux_engine.generator.statistics import ColumnStatistics
from flux_engine.seam.contract import CompiledColumn, LogicalKind
from flux_engine.seam.identifiers import IDENTIFIERS_KEY, IdentifierEntry, Pattern

if TYPE_CHECKING:  # pragma: no cover
    from flux_engine.generator.rows import ColumnPlan, GeneratorPlan

__all__ = [
    "FLX_3422",
    "ColumnFormat",
    "FormattedKey",
    "PatternRun",
    "check_formats_applied",
    "formatted_layout",
    "refuse_set_elsewhere",
    "refuse_unformattable",
    "with_identifier_formats",
]

FLX_3422 = register(
    "FLX-3422",
    "an identifier format holds fewer values than its rows",
    "A column listed under `identifiers` takes its values from the patterns of its contract's "
    "`identifierFormat`, and no two rows share one. Each pattern gets its share of the rows, so a "
    "pattern whose share is more rows than its mask holds values would have to repeat one: `999` "
    "holds 1,000 values. The message names the column, the pattern, its rows and its values. "
    "Give the mask more room in the contract, move share to a pattern with room, or take the "
    "column off the `identifiers` list, and it generates as an identifier without a format. "
    "`fluxsim init` can write such a list for a table projected from a history: it judges the "
    "room by the rows the profile publishes and by the history's, and the run derives its own. A pattern of more than "
    "2^256 values is refused with this code too, since the permutation that keeps its values "
    "apart covers no more.",
)

_NUL = b"\x00"
#: The most values of a pattern whose text is written a column at a time.
_ARRAY_VALUES = kernel2.ARRAY_ROWS


@dataclass(frozen=True)
class ColumnFormat:
    """What the Simulation lists for a column: its entry, read against the contract."""

    entry: IdentifierEntry

    def as_document(self) -> Dict[str, Any]:
        """The patterns with their shares, in order, for the plan's document."""
        return {
            "patterns": [
                {"label": pattern.label, "share": f"{share.numerator}/{share.denominator}"}
                for pattern, share in zip(self.entry.patterns, self.entry.shares, strict=True)
            ]
        }


@dataclass(frozen=True)
class PatternRun:
    """The rows of one pattern: its permutation key, its first position and its number of rows."""

    pattern: Pattern
    key: bytes
    start: int
    count: int
    space: int


@dataclass(frozen=True)
class FormattedKey:
    """A STRING column laid out over the patterns of its format, one value per row."""

    key: bytes
    rows: int
    runs: Tuple[PatternRun, ...]
    #: Each run's first position, which :meth:`value_at` searches on every row.
    starts: Tuple[int, ...] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "starts", tuple(run.start for run in self.runs))

    def __hash__(self) -> int:
        # A reader looks its texts up by layout on every cell, and the key is a digest of ``H``,
        # the expose and the column, so it alone tells almost every two layouts apart.
        return hash((self.key, self.rows))

    def value_at(self, row: int) -> str:
        """The identifier of *row*."""
        position = permute2(self.key, self.rows, row)
        # The last run that starts at or before the position: an empty run starts where the
        # next one does, so it is found only when it is the last of all, which no position reaches.
        run = self.runs[bisect_right(self.starts, position) - 1]
        rank = position - run.start
        if rank >= run.space:
            raise _without_room(run, self.rows)
        return run.pattern.text(permute2(run.key, run.space, rank))

    def values_at(self, rows: "np.ndarray") -> List[str]:
        """:meth:`value_at` of each of *rows*, a pattern at a time."""
        positions = kernel2.permute2_ndarray(self.key, self.rows, rows)
        held = np.searchsorted(np.array(self.starts, dtype=np.int64), positions, side="right") - 1
        found = np.empty(rows.shape[0], dtype=object)
        for index, run in enumerate(self.runs):
            at = np.nonzero(held == index)[0]
            if at.shape[0]:
                if run.count > run.space:
                    raise _without_room(run, self.rows)
                found[at] = _texts(run, positions[at] - run.start)
        values: List[str] = found.tolist()
        return values

    def as_document(self) -> Dict[str, Any]:
        return {
            "layout": "format",
            "rows": self.rows,
            "patterns": [{"label": run.pattern.label, "rows": run.count} for run in self.runs],
        }


def _without_room(run: PatternRun, rows: int, where: str = "") -> FluxError:
    return FluxError(
        FLX_3422,
        f"{where}pattern {run.pattern.label!r} takes {run.count} of the {rows} rows by its share "
        f"and holds {run.space} values. Give the mask more room in the contract, move share to "
        "another pattern, or take the column off the identifiers list, and it generates without "
        "a format",
    )


def _texts(run: PatternRun, ranks: "np.ndarray") -> List[str]:
    """The value of each of *ranks* in one pattern's run."""
    if run.space > kernel2.PERMUTE_ARRAY_MAX_DOMAIN:
        return [run.pattern.text(permute2(run.key, run.space, rank)) for rank in ranks.tolist()]
    if run.space > _ARRAY_VALUES:
        return [
            run.pattern.text(value) for value in kernel2.permute2_array(run.key, run.space, ranks)
        ]
    values = kernel2.permute2_ndarray(run.key, run.space, ranks)
    symbols = run.pattern.symbols
    written = np.empty((ranks.shape[0], len(symbols)), dtype=np.uint8)
    for place in range(len(symbols) - 1, -1, -1):
        alphabet = np.frombuffer(symbols[place].encode("ascii"), dtype=np.uint8)
        if alphabet.shape[0] == 1:
            written[:, place] = alphabet[0]
        else:
            values, digits = np.divmod(values, alphabet.shape[0])
            written[:, place] = alphabet[digits]
    # A value is printable ASCII, so the fixed-width view loses no character.
    texts: List[str] = written.view(f"S{len(symbols)}").ravel().astype(str).tolist()
    return texts


def pattern_counts(rows: int, shares: Sequence[Fraction]) -> Tuple[int, ...]:
    """*rows* split by *shares*: the largest-remainder rounding, ties to the earlier pattern."""
    if rows == 0:
        return (0,) * len(shares)
    # A tie goes by key, so the patterns are keyed by place. The rule reads a Fraction exactly.
    keyed: Dict[str, Any] = {f"{place:06d}": share for place, share in enumerate(shares)}
    return tuple(largest_remainder(rows, keyed).values())


def _format_key(plan: "GeneratorPlan", *parts: str) -> bytes:
    """The permutation key at ``("rule", R)`` of a row, ``R`` the canonical JSON of ``["format", *parts]``.

    ``sha256("flux-gen/2" NUL H_bytes NUL key_label(path))``, whole: ``permute/2`` takes 32 bytes.
    """
    text = canonical_bytes(["format", *parts]).decode("utf-8")
    path = generator_rule_path(plan.sim_id, plan.expose.expose_id, 0, text)
    label, _ordinals = key_label(path, GENERATOR_RULE_PATH_SHAPE)
    seam = digest_bytes(plan.seam_digest)
    return bytes.fromhex(sha256_hex(kernel2.IDENTIFIER_LABEL + _NUL + seam + _NUL + label))


def _space_of(pattern: Pattern, expose_id: str, column: str) -> int:
    """The values of *pattern*, or ``FLX-3422`` when they are more than the permutation covers."""
    space = pattern.capacity
    if space > PERMUTE_MAX_DOMAIN:
        raise FluxError(
            FLX_3422,
            f"expose {expose_id!r} column {column!r} pattern {pattern.label!r} "
            "holds more than 2^256 values; shorten its mask",
        )
    return space


def formatted_layout(
    plan: "GeneratorPlan", column: str, declared: ColumnFormat, rows: int
) -> FormattedKey:
    """The layout of *column* over *rows* rows.

    Refused with ``FLX-3422``: a pattern of more values than the permutation covers. A pattern
    without the room for its rows is laid out, and refused by :func:`check_formats_applied` or by
    the first row that asks for a value: a projected emit is planned at a guess of its rows before
    they are derived, and a guess past the room refuses nothing.
    """
    counts = pattern_counts(rows, declared.entry.shares)
    runs: List[PatternRun] = []
    start = 0
    for pattern, count in zip(declared.entry.patterns, counts, strict=True):
        space = _space_of(pattern, plan.expose.expose_id, column)
        key = _format_key(plan, column, "pattern", pattern.label)
        runs.append(PatternRun(pattern, key, start, count, space))
        start += count
    return FormattedKey(_format_key(plan, column, "rows"), rows, tuple(runs))


def _refuse(where: str, column: str, reason: str) -> FluxError:
    from flux_engine.seam.resolve import FLX_3105

    return FluxError(
        FLX_3105, f"{where}{IDENTIFIERS_KEY} lists the column {column!r}, which {reason}"
    )


def _not_an_identifier(
    column: CompiledColumn, statistics: ColumnStatistics, related: bool
) -> Optional[str]:
    """Why the column cannot take a format, as its contract and statistics declare it."""
    if column.logical_type.kind is not LogicalKind.STRING:
        return f"is {column.type_name}; a format is a string column's"
    if column.declared_type.strip().lower() in ("uuid", "uniqueidentifier", "guid"):
        return "is a UUID, whose form its type gives"
    if statistics.identifier_length is not None:
        return "declares an identifierLength; its format gives each value's length, so drop it"
    if not related and not is_identifier(column, statistics):
        return (
            "is no identifier: it is no key of its expose, declares no `unique` and has no "
            "identifier semanticType or tag"
        )
    return None


def refuse_unformattable(
    columns: Iterable[Tuple[CompiledColumn, ColumnStatistics]],
    entries: Sequence[IdentifierEntry],
    *,
    related: AbstractSet[str],
    where: str = "",
) -> None:
    """Refuse (``FLX-3105``) a listed column that is no string identifier, is a UUID or declares a length."""
    listed = {entry.column for entry in entries}
    for column, statistics in columns:
        if nfc(column.name) in listed:
            reason = _not_an_identifier(column, statistics, column.name in related)
            if reason is not None:
                raise _refuse(f"{where}: " if where else "", nfc(column.name), reason)


def _taken_elsewhere(by: str) -> str:
    return f"takes its values elsewhere ({by}); list the column they come from instead"


#: Why a history's own identifier takes no format: KERNEL-SPEC-2 section 8.4 carries it.
_CARRIED = (
    "every version of an entity repeats, so its values would not be unique; in a history a format "
    "is for the natural key and for a key of the versions"
)


def refuse_set_elsewhere(
    expose_id: str,
    entries: Sequence[IdentifierEntry],
    *,
    linked: AbstractSet[str],
    copied: AbstractSet[str],
    versioned: Optional[AbstractSet[str]],
    where: str,
) -> None:
    """Refuse, before any rows are known, a listing that :func:`check_formats_applied` refuses later.

    *linked* names the columns a relationship sets, *copied* those a projection reads from its
    history, and *versioned*, given for a history's emit alone, the only columns a format can
    set there. A pattern past the permutation's domain is refused here too (``FLX-3422``).
    """
    prefix = f"{where}: " if where else ""
    for entry in entries:
        if entry.column in copied:
            raise _refuse(prefix, entry.column, _taken_elsewhere("version"))
        if entry.column in linked:
            raise _refuse(prefix, entry.column, _taken_elsewhere("relationship"))
        if versioned is not None and entry.column not in versioned:
            raise _refuse(prefix, entry.column, _CARRIED)
        for pattern in entry.patterns:
            _space_of(pattern, expose_id, entry.column)


def with_identifier_formats(
    plan: "GeneratorPlan",
    entries: Sequence[IdentifierEntry],
    *,
    related: AbstractSet[str],
    where: str = "",
) -> "GeneratorPlan":
    """*plan* with the format of each column *entries* lists, each checked as its column is declared.

    A column the contract makes no key and no relationship sets (none of *related*) is laid out
    here over the plan's rows. The others are laid out where the contract's keys are
    (:func:`flux_engine.generator.relations.relate_plans`), which knows whether a key covers the
    rows or a history's entities. Refused with ``FLX-3105``: a plan of kernel 0.1.0 or of a
    reference expose, and a column that is no string identifier, is a UUID or declares an
    ``identifierLength``. Whether each pattern has the room is asked once the rows are settled
    (:func:`check_formats_applied`).
    """
    if not entries:
        return plan
    prefix = f"{where}: " if where else ""
    held = {entry.column: entry for entry in entries}
    if not plan.counter_based:
        raise _refuse(
            prefix, entries[0].column, "kernel 0.2.0 generates; this run is on kernel 0.1.0"
        )
    refuse_unformattable(
        [(item.column, item.statistics) for item in plan.columns],
        entries,
        related=related,
        where=where,
    )
    columns: List["ColumnPlan"] = []
    for column_plan in plan.columns:
        name = nfc(column_plan.column.name)
        entry = held.get(name)
        if entry is None:
            columns.append(column_plan)
            continue
        keyed = column_plan.column.name in related
        declared = ColumnFormat(entry)
        columns.append(
            replace(
                column_plan,
                format=declared,
                format_layout=None if keyed else formatted_layout(plan, name, declared, plan.rows),
            )
        )
    return replace(plan, columns=tuple(columns))


def _laid_out(plan: "GeneratorPlan", column_plan: "ColumnPlan") -> Any:
    """What lays the column's values out: its key's driver, over entities or rows, or its format."""
    from flux_engine.generator.relations import EntityColumn

    driver = None if plan.relations is None else plan.relations.driver(column_plan.column.name)
    if isinstance(driver, EntityColumn):
        return driver.layout
    return column_plan.format_layout if driver is None else driver


def _decided_by(plan: "GeneratorPlan") -> Dict[str, str]:
    """What decides each column's values; a column of a projection's history is always its version's."""
    from flux_engine.generator.coverage import coverage_of_plan

    decided = {held.column: held.decided_by for held in coverage_of_plan(plan).columns}
    if plan.projection is not None:
        history = plan.projection.history.columns
        decided.update(dict.fromkeys((item.column.name for item in history), "version"))
    return decided


def check_formats_applied(plan: "GeneratorPlan", *, where: str = "") -> None:
    """Refuse a listed column that something else sets (``FLX-3105``) or that lacks room (``FLX-3422``).

    Asked of a plan whose relations and projection are attached: a foreign key and a copied column
    hold the value of the row they read, whose own column follows its own format, a rule writes
    what it computes, and one column of a several-column key is a coordinate of that key. A
    history's identifier that is no key is drawn on an entity's first version and repeated on the
    others, so its values are not unique and its patterns' shares are not the declared ones.
    """
    from flux_engine.generator.relations import carried_columns

    listed = [item for item in plan.columns if item.format is not None]
    if not listed:
        return
    prefix = f"{where}: " if where else ""
    carried = carried_columns(plan)
    decided = _decided_by(plan)
    for column_plan in listed:
        name, laid_out = column_plan.column.name, _laid_out(plan, column_plan)
        by = decided[name]
        if not isinstance(laid_out, FormattedKey) or by not in ("identifier", "key", "entity"):
            raise _refuse(prefix, name, _taken_elsewhere(by))
        if name in carried:
            raise _refuse(prefix, name, _CARRIED)
        for run in laid_out.runs:
            if run.count > run.space:
                raise _without_room(
                    run, laid_out.rows, f"expose {plan.expose.expose_id!r} column {name!r} "
                )
