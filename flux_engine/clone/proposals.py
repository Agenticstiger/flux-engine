# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The kernel a model-assisted clone lends its skills for one tick (ADR 0044 sections 2 and 4).

:class:`TickKernel` is :class:`flux_engine.clone.calls.Kernel` over the clone's entries book. A
skill states what a model proposed; the kernel judges it exactly as it judges a person's entry
(:meth:`~flux_engine.clone.entries.EntryBook.propose`: bounds, caps, pull-back, ``seq``, ``from``
and ``author``), and writes the line it accepts to the entries log, synced, before the next
proposal is judged. Every proposal of a tick is made before any row of the tick, so each tick's
leaf, which binds the digest of the entries that take effect at it, binds what was accepted.

Crash order. A call's outcome is stored and synced first (ADR 0044 section 4), then its entries
are written, then the tick is made and committed. A resume that finds the outcome without its
entries judges the proposals again and writes them. A resume that finds the entries written
without a committed tick finds them in the log, reads the same stored outcomes, judges the same
proposals again and checks that each gives the entry the log holds: it writes nothing a second
time. A part of a line a crash left at the end of the log is cut when the writer opens it, as for a
person's entry (:func:`~flux_engine.clone.entries.trim_partial_line`). A replay, and the
regeneration of a committed tick, write nothing at all: a proposal that would give an entry the
log does not hold is refused.

What a proposal is judged on. The book as it stood when the proposal was first judged, which is the
log before a cut: the next entry of a model the log holds for the tick; with none left, the first
entry that takes effect at a later tick. A person's entry between two of a model's is before the
cut of the second, as it was when that one was judged. With no later entry either, the proposal is
judged on the clone's own book, and only then may an entry be written: a resume of a tick that was
never committed so judges its last proposals again, with any entry a person added since. The cut never goes back in a
walk, so a :class:`JudgingBook` is moved forward and a replay reads each entry of the log once.
"""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from flux_engine.api.agentic import FLX_4121, FLX_4123
from flux_engine.clone import entries as entries_mod
from flux_engine.clone import tilt
from flux_engine.clone.calls import (
    MODEL_AUTHORS,
    MULTIPLIER,
    ROW,
    Decision,
    OpenParameter,
)
from flux_engine.clone.directory import CloneDirectoryError
from flux_engine.core.canonical import sha256_hex
from flux_engine.core.errors import FluxError

__all__ = ["JudgingBook", "TickKernel", "cut_unbound"]


def _digest(line: bytes) -> str:
    return "sha256:" + sha256_hex(line)


def _millionths(row: Mapping[str, Fraction]) -> Dict[str, int]:
    total = sum(row.values(), Fraction(0))
    if total <= 0:
        return {state: 0 for state in sorted(row)}
    # A state the bundle's row leaves to keeps at least one millionth, so the states a row may
    # name (those with a weight above zero) are the same in exact and in rounded weights.
    return {
        state: max(1, round(weight / total * tilt.GRID)) if weight > 0 else 0
        for state, weight in sorted(row.items())
    }


def _open_parameter(
    parameter: entries_mod.Parameter, in_force: Mapping[Tuple[str, ...], entries_mod.Entry]
) -> OpenParameter:
    bounds: Dict[str, str] = {}
    if parameter.times is not None:
        low, high = parameter.times
        bounds["times"] = f"{tilt.decimal_of(low):f} to {tilt.decimal_of(high):f}"
    if parameter.kl_per_decision is not None:
        bounds["klPerDecision"] = f"{parameter.kl_per_decision:f}"
    if parameter.kl_per_window is not None:
        bounds["klPerWindow"] = f"{parameter.kl_per_window:f}"
    held: Dict[Tuple[str, ...], Any] = {}
    for group in sorted(in_force):
        value = in_force[group].value
        held[group] = value if isinstance(value, int) else dict(value)
    return OpenParameter(
        key=parameter.key,
        kind=MULTIPLIER if parameter.kind == "multiplier" else ROW,
        by=parameter.by,
        column=parameter.column,
        levels={name: tuple(sorted(parameter.levels[name])) for name in parameter.by},
        bounds=bounds,
        bundle={source: _millionths(row) for source, row in sorted(parameter.rows.items())},
        in_force=held,
    )


class JudgingBook:
    """A clone's *book* as it stood at a place of its log, for one walk forward over the clone's ticks."""

    def __init__(self, book: entries_mod.EntryBook) -> None:
        self._book = book
        self._held: Optional[entries_mod.EntryBook] = None

    def before(self, seq: Optional[int]) -> entries_mod.EntryBook:
        """The book before entry *seq*, or the clone's own when the log holds no such entry."""
        if seq is None or seq > len(self._book):
            return self._book
        self._held = entries_mod.book_before(self._book, seq, self._held)
        return self._held


class TickKernel:
    """The kernel of one tick, over the clone's *book*, its *streams* and, for a writer, its entries *log*.

    With no *log* the kernel writes nothing, which is a replay's and a regeneration's: every entry
    its proposals yield must be one the book already holds for the tick. *judging* is the walk's.
    """

    def __init__(
        self,
        book: entries_mod.EntryBook,
        judging: JudgingBook,
        streams: Sequence[Any],
        tick: int,
        log: Optional[Path],
    ) -> None:
        self._book = book
        self._judging = judging
        self._streams = streams
        self._tick = tick
        self._log = log
        #: The model's entries the log holds for this tick, in the order it holds them.
        self._held: List[entries_mod.Entry] = [
            entry for entry in book.at_tick(tick) if entry.author in MODEL_AUTHORS
        ]
        self._next = 0
        through = book.count_through(tick)
        #: The first entry the log holds for a later tick, by ``seq``: only a regeneration has one.
        self._later: Optional[int] = through + 1 if through < len(book) else None
        self._stated: Optional[Tuple[OpenParameter, ...]] = None
        self._counted: Optional[Dict[str, Dict[str, Dict[str, int]]]] = None
        #: Who keeps the value in force of a parameter's group at this tick, by parameter and group.
        self._kept: Dict[Tuple[str, Tuple[Tuple[str, str], ...]], str] = {}

    # -- what a skill describes -----------------------------------------------------------------

    def parameters(self) -> Tuple[OpenParameter, ...]:
        if self._stated is None:
            # The law in force from the tick before: the entries of this tick are not in it, on a
            # first run or on a replay, so a prompt reads the same either way.
            past = self._tick - 1
            book = self._judging.before(self._book.count_through(past) + 1)
            self._stated = tuple(
                _open_parameter(parameter, book.in_force(parameter, past))
                for _, parameter in sorted(book.parameters.items())
                if parameter.problem is None
            )
        return self._stated

    def counts(self) -> Dict[str, Dict[str, Dict[str, int]]]:
        if self._counted is None:
            # Every draft of the tick reads the same counts: no row of it is made between them.
            self._counted = self._count()
        return self._counted

    def _count(self) -> Dict[str, Dict[str, Dict[str, int]]]:
        found: Dict[str, Dict[str, Dict[str, int]]] = {}
        for stream in sorted(self._streams, key=lambda held: str(held.expose_id)):
            columns: Dict[str, Dict[str, int]] = {
                name: dict.fromkeys(entries_mod.levels_of(stream.cont, place), 0)
                for place, name in enumerate(stream.tracked)
            }
            for held in stream.cursors.values():
                steps = held.steps
                if steps.ended:
                    continue
                for name, level in zip(stream.tracked, steps.levels, strict=True):
                    at = columns[name]
                    at[level] = at.get(level, 0) + 1
            found[str(stream.expose_id)] = {
                name: dict(sorted(levels.items())) for name, levels in sorted(columns.items())
            }
        return found

    # -- what a skill proposes ------------------------------------------------------------------

    def keep(self, author: str, parameter: str, group: Mapping[str, str]) -> None:
        self._kept.setdefault((parameter, tuple(sorted(group.items()))), author)

    def propose(
        self, author: str, parameter: str, group: Mapping[str, str], value: Any
    ) -> Decision:
        if author not in MODEL_AUTHORS:
            raise FluxError(FLX_4121, f"a model's entry is written by one of {MODEL_AUTHORS}")
        keeper = self._kept.get((parameter, tuple(sorted(group.items()))), author)
        if MODEL_AUTHORS.index(keeper) < MODEL_AUTHORS.index(author):
            # An entry of the keeper at this tick would outrank this one: keeping writes none, and
            # must not let this one through instead.
            reason = f"the {keeper} keeps the value in force for this group at this tick"
            return Decision(entries_mod.REFUSED, reason, None, None)
        held = self._held[self._next] if self._next < len(self._held) else None
        book = self._judging.before(self._later if held is None else held.seq)
        try:
            verdict = book.propose(
                parameter, group, value, author=author, tick=self._tick, held=held
            )
        except entries_mod.EntryError as error:
            raise FluxError(FLX_4121, str(error)) from None
        entry, reason = verdict.entry, verdict.reason
        if entry is not None and verdict.status == entries_mod.PULLED_BACK:
            # The same answer over the same cap comes back to one row each cadence: it is written once.
            group_key = tuple(group[name] for name in book.parameters[parameter].by)
            past = book.in_force(book.parameters[parameter], self._tick - 1).get(group_key)
            if past is not None and past.value == entry.value:
                entry, reason = None, f"{reason}; that row is in force already"
                self.keep(author, parameter, group)
        if entry is not None:
            if held is None:
                self._write(entry)
            elif entry != held:
                raise FluxError(
                    FLX_4123,
                    f"tick {self._tick}, entry {held.seq}: the log holds {_digest(held.line())} "
                    f"and the stored outcomes yield {_digest(entry.line())}",
                )
            else:
                self._next += 1
        return Decision(
            verdict.status,
            reason,
            None if entry is None else entry.as_document(),
            verdict.divergence,
        )

    def _write(self, entry: entries_mod.Entry) -> None:
        """Append *entry*, which the log does not hold, and make it part of the clone's book."""
        if self._log is None or self._later is not None:
            raise FluxError(
                FLX_4123,
                f"tick {self._tick}, entry {entry.seq}: the stored outcomes yield "
                f"{_digest(entry.line())} and the log holds no such entry; a replay, a "
                "committed tick and a tick with later entries write none",
            )
        try:
            entries_mod.append_line(self._log, entry.line())
        except OSError as error:
            raise CloneDirectoryError(f"the entries log cannot be written: {error}") from None
        self._book.record(entry)

    def finish(self) -> None:
        """Refuse when the log holds entries of a model at this tick that the stored outcomes did not yield."""
        if self._next < len(self._held):
            entry = self._held[self._next]
            raise FluxError(
                FLX_4123,
                f"tick {self._tick}, entry {entry.seq}: the log holds {_digest(entry.line())}, an "
                "entry of a model that the stored outcomes of the tick do not yield",
            )


def cut_unbound(clone_dir: Path, book: entries_mod.EntryBook, committed: int) -> bool:
    """Cut the entries of a model that no committed tick binds from a clone's log; whether it cut.

    A regeneration from genesis trusts nothing past what the committed leaves bind (ADR 0044
    section 5), and the outcomes that yielded these entries are cut with them, so the entries go
    too: the cadence is asked again and its proposals are judged anew. A log whose entries of a
    model are followed by an entry of a person (added after the crash) cannot be cut without
    renumbering it, and is refused (``FLX-4123``); a resume that is not from genesis keeps both.
    """
    held = book.entries
    first = next(
        (
            entry.seq
            for entry in held
            if entry.from_tick > committed and entry.author in MODEL_AUTHORS
        ),
        None,
    )
    if first is None:
        return False
    if any(entry.author not in MODEL_AUTHORS for entry in held[first - 1 :]):
        raise FluxError(
            FLX_4123,
            f"the log holds an entry of a model at tick {held[first - 1].from_tick}, past the "
            f"committed tick {committed}, and an entry of a person after it; a regeneration from "
            "genesis cannot cut the first without renumbering the second",
        )
    lines = [entry.line() for entry in held[: first - 1]]
    entries_mod.write_lines(entries_mod.log_path(clone_dir), lines)
    return True
