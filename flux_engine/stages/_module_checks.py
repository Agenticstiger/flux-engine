# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""What ``verify`` checks on a run's rows beyond the declared properties (ADR 0018).

The rules of every emit's contract, and the bundle's own rules, are checked on the output as the
share of rows that holds them (:mod:`flux_engine.concordance.rule_shares`), and every declared
relationship as four shares (:mod:`flux_engine.concordance.integrity`). Every key the contract keeps
unique on all rows of an emitted table is counted once: in the relationship that targets it, or on its own.

The work is in three steps, so that it joins ``verify``'s single read of each emit
(:func:`flux_engine.stages.verify._emit_pass`): :func:`plan_module_checks` reads the bundle once and says what
each emit needs, :func:`module_pass` is the per-emit work, run by whichever worker holds the emit's
decoded columns, and :func:`finish_module_checks` joins the emits' answers in the order of the emits, so
the shares and every byte of the scorecard are the same for any number of jobs. :func:`module_checks` runs the
three in one process, for ``ship``. An emit the decoded reader does not take is read by the row path, which
reads every cell as it always did.

The bundle is read as ``verify`` reads it for ``inputDigest`` (:func:`recompute_input_digest`), and
the run's rows are read back from the run directory, through the emit's seam attestation, never
following a link. A run with nothing to check, which is every run of a bundle that declares no
rule, adds no line and no key to ``verify``'s result.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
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

from flux_engine.concordance.date_facts import date_shares
from flux_engine.concordance.formats import FORMAT_FORM, FormatCheck, format_checks, format_share
from flux_engine.concordance.history_checks import crosses_as_of, rows_as_of
from flux_engine.concordance.integrity import (
    CHECK_WORDING,
    KeyColumns,
    KeyIntegrity,
    LinkIntegrity,
    grouped_spread,
    key_columns,
    link_integrity,
    link_integrity_columns,
    unique_key,
)
from flux_engine.concordance.projection_checks import projection_entry_of
from flux_engine.concordance.rule_shares import (
    RuleShare,
    RuleSource,
    score_rules,
    stored_rows_of,
    tables_needed,
)
from flux_engine.concordance.shares import Holds
from flux_engine.core import kernel2
from flux_engine.core.errors import FluxError
from flux_engine.generator.reference import ReferenceRows, reference_rows
from flux_engine.generator.relations import related_columns
from flux_engine.generator.rules import (
    model_from_contract,
    shared_copy_texts,
    shared_copy_texts_not_generated,
)
from flux_engine.safeio import is_regular_file, json_lines, read_text_nofollow
from flux_engine.seam.asof import AsOfEntry, asof_entries_of
from flux_engine.seam.associations import association_entries_of
from flux_engine.seam.bridges import bridge_entries_of
from flux_engine.seam.copies import copies_of
from flux_engine.seam.counts import CountsEntry
from flux_engine.seam.date_lines import DateLine, contract_step, date_lines
from flux_engine.seam.dates import lifetime_entries_of, within_entries_of
from flux_engine.seam.emit import frame_rows
from flux_engine.seam.facts import Fact, contract_rule_ids, rule_ids_of
from flux_engine.seam.history import HistoryEntry, history_entries_of
from flux_engine.seam.identifiers import IDENTIFIERS_KEY
from flux_engine.seam.keys import Relationship, compile_keys, declared_exposes
from flux_engine.seam.links import link_entries_of
from flux_engine.seam.projections import SnapshotEntry
from flux_engine.stages._range_setters import uncut_columns
from flux_engine.stages.layout import RunLayout

if TYPE_CHECKING:
    from flux_engine.concordance.scorecard import PropertyScore
    from flux_stats.profile import Profile

__all__ = ["ModuleChecks", "REFERENCE_FORM", "REFERENCE_RULE_ID", "module_checks"]

#: The rule a reference expose is held to: its output equals the rows its profile published
#: (ADR 0023 section 2). A line of the expose's rules in the result, enforced, never a scorecard row.
REFERENCE_RULE_ID = "published-rows"
REFERENCE_FORM = "reference"

#: What reading a run's records can raise besides a catalogued refusal.
_UNREADABLE = (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError)


@dataclass(frozen=True)
class NotMade:
    """A check that could have failed the run and could not be made: the table it is about, and why.

    ``line`` is its line among the notes, and ``code`` is the refusal's own, or ``FLX-8001`` when the
    run's rows could not be read. It fails the run, since nothing says the check would have passed.
    """

    expose_id: str
    line: str
    code: str


class _Notes:
    """The notes of a pass in the order they are found, and which of them fail the run."""

    def __init__(self) -> None:
        self.lines: List[str] = []
        self.not_made: List[NotMade] = []

    def note(self, line: str) -> None:
        """A check that is left out by design: it is named, and fails nothing."""
        self.lines.append(line)

    def fail(self, expose_id: str, line: str, error: Optional[BaseException] = None) -> None:
        """A check of *expose_id* that could not be made, for *error* when that is what kept it."""
        from flux_engine.concordance.errors import FLX_8001

        code = error.code if isinstance(error, FluxError) else FLX_8001
        self.lines.append(line)
        self.not_made.append(NotMade(expose_id, line, code.code))


@dataclass(frozen=True)
class _Tables:
    """Which tables the run holds, and why it holds no rows of another."""

    emitted: Mapping[str, Any]
    layout: RunLayout
    #: The tables the Simulation emits rows of: every one it names that it does not hide.
    expected: FrozenSet[str]
    hidden: FrozenSet[str]

    def written(self, expose_id: str) -> bool:
        """Whether the run emits the table and its file is there."""
        return expose_id in self.emitted and is_regular_file(self.layout.emit_path(expose_id))

    def absent(self, names: Iterable[str]) -> List[str]:
        """Those of *names* the run does not emit and does not hide, in order.

        A hidden table is not among them: what reads one is left out by name where it is scored
        (:data:`flux_engine.concordance.rule_shares.LeftOut`), and the rest is scored.
        """
        return sorted(
            name for name in names if name not in self.emitted and name not in self.hidden
        )

    def report(self, notes: _Notes, expose_id: str, absent: Sequence[str], what: str) -> None:
        """Say that *what* of *expose_id* cannot be checked, since the run emits no rows of *absent*.

        It fails the run when the Simulation emits one of them, so the run lacks what it should hold.
        A run directory that lost a file is refused before this (``FLX-2110``). A table the Simulation
        hides or leaves out is a note. For one it leaves out, no run was found that reaches the note,
        and none was shown impossible.
        """
        listed = ", ".join(absent)
        if self.expected.intersection(absent):
            notes.fail(
                expose_id,
                f"{what} {listed}, which this run does not emit though its Simulation does",
            )
        elif self.hidden.issuperset(absent):
            notes.note(f"{what} {listed}, which is hidden, so this run does not emit it")
        else:
            notes.note(f"{what} {listed}, which this run does not emit")


def _rule_part(share: RuleShare) -> str:
    """One rule in the line of its emit: its id, its share, and what a reader has to know beside it."""
    if share.met is None:
        state = " (not enforced)"
    elif share.met:
        state = ""
    elif share.band is not None:
        state = " (outside its band)"
    else:
        state = " (outside its target)" if share.target is not None else " (violated)"
    said = "" if share.note is None else f" ({share.note})"
    return f"{share.rule_id} {share.holds.text()}{state}{said}"


@dataclass(frozen=True)
class ModuleChecks:
    """The shares ``verify`` found on a run's rows, and what it could not check."""

    rules: Tuple[RuleShare, ...] = ()
    #: Referential integrity of every declared relationship both of whose tables the run emits.
    links: Tuple[LinkIntegrity, ...] = ()
    #: Each declared key no relationship above counts: how far it is unique in its table.
    keys: Tuple[KeyIntegrity, ...] = ()
    #: The facts the Simulation declares: each rule's tolerance (ADR 0018).
    facts: Tuple[Fact, ...] = ()
    #: One line for each emit the checks could not read or evaluate, and why. Never a value.
    notes: Tuple[str, ...] = ()
    #: The facts over dates the run's streams cannot score, each ``(name, reason)``: they read a
    #: hidden column or a hidden table (ADR 0024 section 8). Never counted as passing.
    not_scored: Tuple[Tuple[str, str], ...] = ()
    #: The rules that read a hidden column, which the run's rows do not hold, each ``(name, reason)``.
    #: Never counted as passing.
    left_out: Tuple[Tuple[str, str], ...] = ()
    #: Set when the run's artifacts do not reproduce its digest: its rows are not the run's.
    skipped: str = ""
    #: The Simulation's ``counts`` entries, whose tolerances the children-per-parent rows take.
    counts: Tuple[CountsEntry, ...] = ()
    #: A sentence for each relationship whose contract ``minChildren`` the run could not hold the
    #: output to (a parent that repeats its key by version, rows that cannot be read). Advice only.
    min_children_unchecked: Tuple[str, ...] = ()
    #: The refusal that kept the run's own bundle from being read, so that nothing here was checked.
    refused: Optional[FluxError] = None
    #: The notes that fail the run: each a check that could have failed it and could not be made.
    not_made: Tuple[NotMade, ...] = ()

    @property
    def empty(self) -> bool:
        """Whether there was nothing to check: no rule and no note."""
        return not (
            self.rules
            or self.links
            or self.keys
            or self.notes
            or self.skipped
            or self.not_scored
            or self.left_out
        )

    def failed(self) -> List[Tuple[str, str]]:
        """What fails the stage, as ``(exposeId, line)``: what is :meth:`broken`, then what is :meth:`unchecked`."""
        return [*self.broken(), *self.unchecked()]

    def unchecked(self) -> List[Tuple[str, str]]:
        """Each check that could have failed the run and could not be made, as ``(exposeId, line)``."""
        return [(each.expose_id, not_made_line(each)) for each in self.not_made]

    def broken(self) -> List[Tuple[str, str]]:
        """Each rule off its band, each link not whole, each key that repeats and each parent
        short of its minimum, as ``(exposeId, line)``."""
        found = [
            (
                share.expose_id,
                f"rule {share.name}: {share.holds.text()} of the rows it covers hold it, "
                "outside what the rule allows" + ("" if share.note is None else f" ({share.note})"),
            )
            for share in self.rules
            if share.met is False
        ]
        found.extend(
            (
                link.child,
                f"integrity {link.child}.{link.name} -> {link.parent}: "
                + "; ".join(
                    f"{CHECK_WORDING.get(name, name)} {holds.text()}"
                    for name, holds in link.checks
                    if not holds.whole
                ),
            )
            for link in self.links
            if not link.whole
        )
        found.extend((key.expose_id, f"integrity {key.line()}") for key in self.keys if key.broken)
        found.extend((link.child, min_children_line(link)) for link in self.below_minimum())
        return found

    def below_minimum(self) -> List[LinkIntegrity]:
        """The relationships whose contract ``minChildren`` some parent of the output falls short of.

        A parent with no child counts as having none, and a child row with a NULL key belongs to no
        parent (:func:`~flux_engine.concordance.integrity.link_integrity`). The minimum is the
        contract's own (``Relationship.min_children``), not a ``counts`` entry's, so a layout that
        left it unwritten is held to it too. A parent that repeats its key by version has no spread
        to read, so its relationships are not counted. In the order of the relationships.
        """
        return [
            link
            for link in self.links
            if link.min_children > 0
            and link.parents_by_children is not None
            and any(
                number < link.min_children and parents > 0
                for number, parents in link.parents_by_children.items()
            )
        ]

    def failures(self) -> List[str]:
        """A rule whose share is not what it promises, one line each: each fails the stage."""
        return [line for _, line in self.failed()]

    def lines(self) -> List[str]:
        """What a person reads under the legs: each emit's rules with their shares."""
        if self.skipped:
            return [f"  rules and integrity: not checked -- {self.skipped}"]
        out: List[str] = []
        for expose_id in sorted({share.expose_id for share in self.rules}):
            parts = [_rule_part(share) for share in self.rules if share.expose_id == expose_id]
            out.append(f"  rules {expose_id}: " + "; ".join(parts))
        out.extend(f"  integrity {link.line()}" for link in self.links)
        if self.keys:
            repeated = [key.line() for key in self.keys if not key.unique.whole]
            held = f"{len(self.keys) - len(repeated)} of {len(self.keys)} unique"
            out.append(f"  integrity keys: {'; '.join([held, *repeated])}")
        out.extend(f"  facts: not scored -- {name}: {reason}" for name, reason in self.not_scored)
        out.extend(self.left_out_lines())
        return out

    def summary(self) -> str:
        """The part of ``verify``'s first line that says how many rules were not scored, or ``""``."""
        count = len(self.left_out)
        return f" | {count} rule{'' if count == 1 else 's'} not scored" if count else ""

    def left_out_lines(self) -> List[str]:
        """A line for each rule not scored and each check not made: what ``ship`` prints of a run it packs."""
        return [
            *(f"  rules: not scored -- {name}: {reason}" for name, reason in self.left_out),
            *(f"  checks: not run -- {note}" for note in self.notes),
        ]

    def scorecard_rows(self, profile: Optional[Profile]) -> Mapping[str, Sequence["PropertyScore"]]:
        """The fact and relationship rows these checks make for the scorecard, by ``exposeId``.

        Scored against *profile*, the pinned profile (format 1-2-0 holds the facts' shares).
        """
        from flux_engine.concordance.module_scores import module_rows

        return module_rows(
            [share for share in self.rules if share.form not in (REFERENCE_FORM, FORMAT_FORM)],
            self.links,
            self.facts,
            profile,
            self.counts,
        )

    def artifact(self) -> Dict[str, Any]:
        """The ``rules`` artifact key of ``verify``'s result, or nothing when there was nothing to check."""
        if self.empty:
            return {}
        emits: Dict[str, List[Dict[str, Any]]] = {}
        for share in self.rules:
            emits.setdefault(share.expose_id, []).append(share.to_document())
        document: Dict[str, Any] = {
            "ok": self.refused is None
            and not self.not_made
            and not any(share.met is False for share in self.rules),
            "emits": emits,
        }
        if self.notes:
            document["notChecked"] = list(self.notes)
        if self.not_scored or self.left_out:
            document["notScored"] = [
                *({"fact": name, "reason": reason} for name, reason in self.not_scored),
                *({"rule": name, "reason": reason} for name, reason in self.left_out),
            ]
        if self.skipped:
            document["skipped"] = self.skipped
        found: Dict[str, Any] = (
            {"rules": document}
            if (self.rules or self.notes or self.skipped or self.not_scored or self.left_out)
            else {}
        )
        if self.links or self.keys:
            integrity: Dict[str, Any] = {
                "ok": all(link.whole for link in self.links)
                and not any(key.broken for key in self.keys),
                "relationships": [link.to_document() for link in self.links],
            }
            if self.keys:
                integrity["keys"] = [key.to_document() for key in self.keys]
            found["integrity"] = integrity
        return found


def min_children_line(link: LinkIntegrity) -> str:
    """The line for a relationship whose parents the output leaves short of the contract's ``minChildren``.

    It names the child expose, the relationship and the contract's minimum, and holds no count:
    not the parents short of it, not a key, not a row.
    """
    return (
        f"{link.child}.{link.name}: the output leaves a parent with fewer children than the "
        f"contract's minChildren {link.min_children}"
    )


def not_made_line(found: NotMade) -> str:
    """The line that fails the run for a check that could not be made."""
    return f"check not run: {found.line}"


def _min_children_unchecked(link: Relationship, why: str) -> Tuple[str, ...]:
    """The advisory for a relationship that declares a ``minChildren`` the check could not hold the run to."""
    if link.min_children <= 0:
        return ()
    return (f"{link.source}.{link.name}: minChildren {link.min_children} not checked: {why}",)


def _read_rows(layout: RunLayout, expose_id: str) -> Tuple[List[str], List[List[Any]]]:
    """An emit's column names and raw rows, as the run recorded them (the row path)."""
    attestation = json.loads(read_text_nofollow(layout.seam_attestation_path(expose_id)))
    names = [str(name) for name in attestation["columns"]]
    rows: List[List[Any]] = []
    for line in json_lines(read_text_nofollow(layout.emit_path(expose_id))):
        if line:
            rows.append(json.loads(line))
    return names, rows


@dataclass(frozen=True)
class RuleJob:
    """What one emit's rules need: its contract and extension, and the exposes they read."""

    contract_document: Mapping[str, Any]
    extension: Optional[Mapping[str, Any]]
    generated: bool
    needed: Tuple[str, ...]
    copies: Tuple[Tuple[str, str, str, Optional[str]], ...] = ()
    reported: Tuple[Tuple[str, str, str, Optional[str]], ...] = ()
    #: The relationships the run laid out with a ``counts`` entry (kernel 0.2.0), which a generated aggregate reads.
    counted: FrozenSet[Tuple[str, str]] = frozenset()
    #: The emit's ``counts`` entries, whose minimum and condition are lines of its rules.
    counts: Tuple[CountsEntry, ...] = ()
    #: The facts over dates the emit's lifetimes and ``within`` entries make (ADR 0024 section 8).
    dates: Tuple[DateLine, ...] = ()
    #: The Simulation's ``spec.timeBounds``, which lays the periods of a periodic emit.
    time_bounds: Optional[Mapping[str, Any]] = None
    #: The history of each emit that declares one, which an as-of link reads as versions.
    histories: Tuple[HistoryEntry, ...] = ()
    #: The start and end column of each emit's ``lifetimes`` entry, read by a history that keeps to
    #: its parent's lifetime (ADR 0017, amendment of 2026-11-24).
    lifetimes: Mapping[str, Tuple[str, Optional[str]]] = field(default_factory=dict)
    #: The as-of entries of every emit, which a path from this one may cross.
    asof: Tuple[AsOfEntry, ...] = ()
    #: The contract with the hidden columns the plan read the rules against, or ``None`` when no
    #: emit declares one. The run's rows hold none of them.
    planning_document: Optional[Mapping[str, Any]] = None
    #: The hidden columns of every emit, each ``(exposeId, column)``.
    hidden: FrozenSet[Tuple[str, str]] = frozenset()
    #: The hidden tables, whose rows the run does not hold.
    hidden_tables: FrozenSet[str] = frozenset()

    def source(self) -> RuleSource:
        """What the rules are scored against besides the contract and the rows."""
        return RuleSource(
            extension=self.extension,
            generated=self.generated,
            copies=self.copies,
            reported=self.reported,
            counted=self.counted,
            counts=self.counts,
            time_bounds=self.time_bounds,
            histories=self.histories,
            lifetimes=self.lifetimes,
            asof=self.asof,
            hidden=self.hidden,
            hidden_tables=self.hidden_tables,
        )


@dataclass(frozen=True)
class ModuleJob:
    """One emit's share of the module checks: its rules, its formats, and the keys other emits are joined on."""

    expose_id: str
    rules: Optional[RuleJob] = None
    keys: Tuple[Tuple[str, ...], ...] = ()
    #: The keys the contract keeps unique that no relationship's check counts, each with why nothing
    #: holds it (:func:`_unheld`), or ``""``.
    unique: Tuple[Tuple[Tuple[str, ...], str], ...] = ()
    #: The columns whose contract declares an identifier format (ADR 0030 section 4).
    formats: Tuple[FormatCheck, ...] = ()


@dataclass(frozen=True)
class EmitModule:
    """What one emit's pass found: its rule shares, its key columns, and what it could not do."""

    rules: Tuple[RuleShare, ...] = ()
    #: Each key (a tuple of column names) as decoded columns, or ``None`` when the row path must read it.
    keys: Mapping[Tuple[str, ...], Optional[KeyColumns]] = field(default_factory=dict)
    unique: Tuple[KeyIntegrity, ...] = ()
    notes: Tuple[str, ...] = ()
    #: The facts over dates no row is covered by, each ``(name, reason)``.
    not_scored: Tuple[Tuple[str, str], ...] = ()
    #: Those of *notes* that fail the run.
    not_made: Tuple[NotMade, ...] = ()
    #: The rules that read a hidden column, each ``(name, reason)``.
    left_out: Tuple[Tuple[str, str], ...] = ()


@dataclass(frozen=True)
class PlannedLink:
    """A declared relationship both of whose tables the run emits, and whether the parent repeats keys."""

    link: Any
    parent_versioned: bool


@dataclass(frozen=True)
class ModulePlan:
    """What the module checks need of the run, read once: the bundle's facts, and each emit's job."""

    jobs: Mapping[str, ModuleJob] = field(default_factory=dict)
    links: Tuple[PlannedLink, ...] = ()
    facts: Tuple[Fact, ...] = ()
    notes: Tuple[str, ...] = ()
    skipped: str = ""
    #: The facts over dates that read a hidden column or table, each ``(name, reason)``.
    not_scored: Tuple[Tuple[str, str], ...] = ()
    #: Each reference expose's output compared with its published rows, read once with the bundle.
    reference_rules: Tuple[RuleShare, ...] = ()
    #: The Simulation's ``counts`` entries.
    counts: Tuple[CountsEntry, ...] = ()
    #: The refusal of the run's own bundle, when this engine cannot read what it declares.
    refused: Optional[FluxError] = None
    #: The hidden columns of every emit, each ``(exposeId, column)``.
    hidden_columns: FrozenSet[Tuple[str, str]] = frozenset()
    #: Those of *notes* that fail the run.
    not_made: Tuple[NotMade, ...] = ()


def _reference_share(emit: Any, layout: RunLayout, plan_document: Mapping[str, Any]) -> RuleShare:
    """A reference expose's output against the rows its plan records: how many lines are equal.

    The published rows are read as the plan read them (typed by the contract's columns) and framed
    as the emit frames its rows, so a line holds when it is the line the published row makes. A
    row the run lacks or adds is a row that does not hold.
    """
    from flux_engine.stages.plan import REFERENCES_PLAN_KEY

    expose_id = emit.expose_id
    recorded = (plan_document.get(REFERENCES_PLAN_KEY) or {}).get(expose_id)
    table = ReferenceRows.from_document(recorded, where=f"the plan's rows of {expose_id!r}")
    expose = emit.compile()
    expected = [
        line.decode("utf-8").rstrip("\n")
        for line in frame_rows(list(reference_rows(expose, table, where=expose_id)), expose)
    ]
    text = read_text_nofollow(layout.emit_path(expose_id))
    written = [line for line in text.split("\n") if line]
    same = sum(1 for want, have in zip(expected, written, strict=False) if want == have)
    return RuleShare(
        expose_id=expose_id,
        rule_id=REFERENCE_RULE_ID,
        form=REFERENCE_FORM,
        origin=REFERENCE_FORM,
        holds=Holds(same, max(len(expected), len(written))),
        enforced=True,
    )


def _said(error: BaseException) -> str:
    """An error as a note names it: the code of a refusal, else its type. Never its text, which may quote a value."""
    return error.code.code if isinstance(error, FluxError) else type(error).__name__


def _plan_reference_share(
    emit: Any,
    tables: _Tables,
    plan_document: Mapping[str, Any],
    notes: _Notes,
    reference_rules: List[RuleShare],
) -> None:
    """Add a reference expose's published-rows share to *reference_rules*, or a note saying why not."""
    expose_id = emit.expose_id
    if not tables.written(expose_id):
        notes.fail(expose_id, f"{expose_id}: the run holds no rows for it")
        return
    try:
        reference_rules.append(_reference_share(emit, tables.layout, plan_document))
    except (FluxError, *_UNREADABLE) as error:
        notes.fail(
            expose_id,
            f"{expose_id}: its published rows cannot be compared ({_said(error)})",
            error,
        )


def _has_module_rules(
    emit: Any,
    entry: Any,
    made: Sequence[Any],
    unmade: Sequence[Any],
    counts: Sequence[Any] = (),
    dates: Sequence[Any] = (),
) -> bool:
    """Whether an expose declares anything the module checks read: rules, copies, links, bridges, associations, counts or dates."""
    expose_id = emit.expose_id
    return bool(
        dates
        or contract_rule_ids(entry)
        or rule_ids_of(entry, emit.extension)
        or made
        or unmade
        or counts
        or history_entries_of(emit.extension, expose_id)
        or asof_entries_of(emit.extension, expose_id)
        or projection_entry_of(emit.extension, expose_id) is not None
        or link_entries_of(emit.extension, expose_id)
        or bridge_entries_of(emit.extension, expose_id)
        or association_entries_of(emit.extension, expose_id)
    )


def _usable_copies(
    emit: Any,
    tables: _Tables,
    copies: Sequence[Tuple[str, str, str, Optional[str]]],
    needed: Set[str],
    notes: _Notes,
    histories: Sequence[str] = (),
) -> Tuple[Tuple[str, str, str, Optional[str]], ...]:
    """The copies whose tables this run emits; each adds its tables to *needed*, each other has a note."""
    expose_id = emit.expose_id
    usable = []
    for copy in copies:
        more = tables_needed(
            emit.planning_document, expose_id, emit.extension, (copy,), histories=histories
        )
        missing = tables.absent(more)
        if missing:
            tables.report(
                notes,
                expose_id,
                missing,
                f"{expose_id}: the copy {copy[0]} cannot be checked, it reads",
            )
        else:
            usable.append(copy)
            needed |= more
    return tuple(usable)


def _note_unwritten_history(emit: Any, tables: _Tables, needed: Set[str], notes: _Notes) -> None:
    """Leave out of *needed* a projected history the run wrote no rows for, and say it is not scored."""
    entry = projection_entry_of(emit.extension, emit.expose_id)
    if entry is None or entry.of not in needed:
        return
    if tables.written(entry.of):
        return
    needed.discard(entry.of)
    if entry.of in tables.expected:
        notes.fail(
            emit.expose_id,
            f"{emit.expose_id}: its projection reads {entry.of}, whose rows this run does not hold",
        )
        return
    notes.note(
        f"{emit.expose_id}: its projection reads {entry.of}, whose rows this run did not write "
        "(the emit is hidden), so the projection is not scored"
    )


def _plan_rule_job(
    emit: Any,
    tables: _Tables,
    copy_groups: Tuple[Any, Any],
    rule_jobs: Dict[str, RuleJob],
    notes: _Notes,
    counted: FrozenSet[Tuple[str, str]] = frozenset(),
    counts: Tuple[CountsEntry, ...] = (),
    dates: Tuple[DateLine, ...] = (),
    time_bounds: Optional[Mapping[str, Any]] = None,
    histories: Tuple[HistoryEntry, ...] = (),
    lifetimes: Optional[Mapping[str, Tuple[str, Optional[str]]]] = None,
    asof: Tuple[AsOfEntry, ...] = (),
    hidden_columns: FrozenSet[Tuple[str, str]] = frozenset(),
) -> None:
    """Plan one expose's rule job into *rule_jobs*, or add the note saying what keeps it from running."""
    expose_id = emit.expose_id
    if not tables.written(expose_id):
        notes.fail(expose_id, f"{expose_id}: the run holds no rows for it")
        return
    try:
        # With the hidden columns: a rule left out still names the tables that say whose a row is.
        needed = tables_needed(
            emit.planning_document,
            expose_id,
            emit.extension,
            counted=counted,
            counts=counts,
            histories=[found.emit for found in histories],
        )
        for line in dates:
            needed |= set(line.tables)
        _note_unwritten_history(emit, tables, needed, notes)
        absent = tables.absent(needed)
        if absent:
            tables.report(notes, expose_id, absent, f"{expose_id}: its rules read")
            return
        made, unmade = (
            _usable_copies(emit, tables, group, needed, notes, [found.emit for found in histories])
            for group in copy_groups
        )
        rule_jobs[expose_id] = RuleJob(
            emit.contract_document,
            emit.extension,
            bool(tables.emitted[expose_id].get("declaresFidelity")),
            tuple(sorted(needed - tables.hidden)),
            made,
            unmade,
            counted,
            counts,
            dates,
            time_bounds,
            histories,
            dict(lifetimes or {}),
            asof,
            emit.rules_document,
            hidden_columns,
            tables.hidden,
        )
    except FluxError as error:
        notes.fail(expose_id, f"{expose_id}: its rules cannot be read ({_said(error)})", error)


def _plan_links(
    emit: Any,
    tables: _Tables,
    notes: _Notes,
    links: List[PlannedLink],
    key_columns_of: Dict[str, List[Tuple[str, ...]]],
) -> None:
    """Plan one expose's relationship checks and the key columns each side must be read as."""
    expose_id = emit.expose_id
    try:
        keys = compile_keys(emit.contract_document)
    except FluxError as error:
        # Resolving the bundle reads the same keys first and refuses it as a whole, so no run comes
        # here. Were that to change, the table's relationships must not go unchecked without a word.
        notes.fail(
            expose_id, f"{expose_id}: its relationships cannot be read ({_said(error)})", error
        )
        return
    if keys is None or expose_id not in tables.emitted:
        return
    for link in keys.expose(expose_id).relationships:
        if link.target not in tables.emitted:
            tables.report(
                notes, expose_id, [link.target], f"{expose_id}.{link.name}: its parent is"
            )
            continue
        links.append(PlannedLink(link, keys.expose(link.target).versioned))
        key_columns_of.setdefault(expose_id, []).append(tuple(link.from_columns))
        key_columns_of.setdefault(link.target, []).append(tuple(link.to_columns))


def _hidden_reason(
    line: DateLine, hidden_tables: Set[str], hidden_columns: Mapping[str, Set[str]]
) -> str:
    """Why a fact over dates cannot be scored on the run's streams, or ``""`` when it can."""
    tables = sorted({name for name in line.tables if name in hidden_tables})
    columns = sorted(
        {
            f"{expose}.{column}"
            for expose, column in line.reads
            if column in hidden_columns.get(expose, ())
        }
    )
    return _hidden_text(columns, tables) if columns or tables else ""


def _hidden_text(columns: Sequence[str], tables: Sequence[str] = ()) -> str:
    """The reason of a line that reads hidden *columns*, each ``exposeId.column``, or hidden *tables*."""
    parts = []
    if columns:
        parts.append("the hidden column " + ", ".join(columns))
    if tables:
        parts.append("the hidden table " + ", ".join(tables))
    return (
        "it reads " + " and ".join(parts) + "; the run's streams hold no hidden column and "
        "no hidden table"
    )


def _plan_date_lines(
    resolved: Sequence[Any], facts: Sequence[Fact]
) -> Tuple[Dict[str, Tuple[DateLine, ...]], Tuple[Tuple[str, str], ...]]:
    """The facts over dates the bundle's lifetimes and ``within`` entries make (ADR 0024 section 8).

    Returns the lines each emit can score, with the tolerance a ``facts`` entry gives them, and the
    ``(name, reason)`` of each line that reads a hidden column or a hidden table, which the run's
    streams do not hold. A bundle that declares neither key makes none.
    """
    lifetimes = [
        entry for emit in resolved for entry in lifetime_entries_of(emit.extension, emit.expose_id)
    ]
    within = [
        entry for emit in resolved for entry in within_entries_of(emit.extension, emit.expose_id)
    ]
    if not (lifetimes or within):
        return {}, ()
    contracts = {emit.expose_id: emit.contract_document for emit in resolved}
    steps = {id(document): contract_step(document) for document in contracts.values()}

    def step(expose_id: str, relationship: str) -> Optional[str]:
        document = contracts.get(expose_id)
        return None if document is None else steps[id(document)](expose_id, relationship)

    hidden_tables = {emit.expose_id for emit in resolved if emit.is_hidden_table}
    hidden_columns = {
        emit.expose_id: {column.name for column in emit.hidden_columns} for emit in resolved
    }
    tolerances = {(fact.emit, fact.rule): fact.tolerance for fact in facts}
    scorable: Dict[str, List[DateLine]] = {}
    unscored: List[Tuple[str, str]] = []
    for line in date_lines(lifetimes, within, step):
        reason = _hidden_reason(line, hidden_tables, hidden_columns)
        if reason:
            unscored.append((line.name, reason))
            continue
        tolerance = tolerances.get((line.emit, line.rule_id))
        scorable.setdefault(line.emit, []).append(replace(line, tolerance=tolerance))
    return (
        {expose_id: tuple(lines) for expose_id, lines in scorable.items()},
        tuple(sorted(unscored)),
    )


def _copy_texts(
    emit: Any, related: Any, generates: bool
) -> Tuple[Tuple[Any, ...], Tuple[Any, ...]]:
    """The shared copy texts the emit generates, and those it does not, when it asks for copies."""
    expose_id = emit.expose_id
    # Only a Simulation that declares ``copies: true`` has copies to score or to report; any
    # other keeps the checks it always had (ADR 0022 section 4).
    if not copies_of(emit.extension):
        return (), ()
    made = shared_copy_texts(emit.contract_document, expose_id, related) if generates else ()
    unmade = shared_copy_texts_not_generated(
        emit.contract_document, expose_id, related, generates=generates
    )
    return made, unmade


#: Why nothing holds a key (:func:`_unheld`).
FOLLOWS_THE_SCENARIO = "its rows follow the scenario, which holds no key"
FOLLOWS_A_HISTORY = "a history or a projection of one sets the key's columns"


def _repeated_by_history(emit: Any, emits: Sequence[Any]) -> Set[str]:
    """The columns of *emit* a history or an events or periods entry sets with no regard to a key.

    A history sets its validity dates, and gives every version of an entity one natural key. Any other key
    of its emit is laid out for each version, and a tracked, an activation or an end column is refused as a
    key, as is a foreign key, which the versions copy, unless every entity has one version: a run recorded
    before that refusal repeats such a key and fails. A projected cell is a value of the version.
    """
    found = set(uncut_columns(emit, emits))
    if history_entries_of(emit.extension, emit.expose_id) and emit.keys is not None:
        found |= _natural(emit)
    return found


def _natural(emit: Any) -> Set[str]:
    return {entity.column for entity in emit.keys.entities if entity.kind == "natural"}


def _unheld(emit: Any, key: Tuple[str, ...], emits: Sequence[Any]) -> str:
    """Why nothing makes the rows of *emit* hold *key*, or ``""`` when something does.

    An emit generated from statistics lays each key out from the row index, the engine derives the key
    columns of a plugin's expose, and a reference expose has the owner's published rows. An emit with none of
    these takes its rows from the run's moments, and one subject has as many rows as moments.

    A history and its projections write over that layout (:func:`_repeated_by_history`). A snapshot is
    the last version of each entity, column by column of the same name, so it holds the keys that include the
    natural entity or a key its history holds.
    """
    if not (emit.fidelity is not None or emit.generated_by_plugin or emit.is_reference):
        return FOLLOWS_THE_SCENARIO
    projection = projection_entry_of(emit.extension, emit.expose_id)
    if isinstance(projection, SnapshotEntry):
        source = next((other for other in emits if other.expose_id == projection.of), None)
        if source is None or source.keys is None:
            return FOLLOWS_A_HISTORY
        held = [set(own) for own in source.keys.keys if not _unheld(source, own, emits)]
        whole = any(own and own <= set(key) for own in (_natural(source), *held))
        return "" if whole else FOLLOWS_A_HISTORY
    return FOLLOWS_A_HISTORY if _repeated_by_history(emit, emits) & set(key) else ""


def _plan_unique(
    resolved: Sequence[Any], emitted: Mapping[str, Any], links: Sequence[PlannedLink]
) -> Dict[str, Tuple[Tuple[Tuple[str, ...], str], ...]]:
    """The keys of each emitted table that its contract keeps unique on every row and no planned link counts.

    A link counts the key it targets, unless the target has versions, and the key a ``one_to_one``
    child holds. What is left is the key of a table nothing emitted points to, a second key of one
    that something does, and a surrogate key beside versions, each with why nothing holds it. One set of
    columns is one key, in whatever order two relationships name them. A key that is unique only at each
    instant is the history checks' to hold.
    """
    counted: Set[Tuple[str, FrozenSet[str]]] = set()
    for planned in links:
        link = planned.link
        if not planned.parent_versioned:
            counted.add((link.target, frozenset(link.to_columns)))
        if link.cardinality == "one_to_one":
            counted.add((link.source, frozenset(link.from_columns)))
    found: Dict[str, List[Tuple[Tuple[str, ...], str]]] = {}
    for emit in resolved:
        expose_id = emit.expose_id
        if emit.is_hidden_table or expose_id not in emitted:
            continue
        try:
            keys = compile_keys(emit.contract_document)
        except FluxError:
            continue
        declared = keys.expose(expose_id).keys if keys is not None else ()
        for key in declared:
            if (expose_id, frozenset(key)) in counted:
                continue
            counted.add((expose_id, frozenset(key)))
            found.setdefault(expose_id, []).append((key, _unheld(emit, key, resolved)))
    return {expose_id: tuple(keys) for expose_id, keys in found.items()}


def plan_module_checks(
    bundle_directory: Union[str, Path],
    layout: RunLayout,
    receipt: Mapping[str, Any],
    plan_document: Mapping[str, Any],
    *,
    artifacts_ok: bool,
) -> ModulePlan:
    """Read the bundle once and say what every emit's module checks need.

    The bundle must be the run's: the same ``inputDigest`` the run recorded, under the kernel its plan
    names, since the facts' tolerances and the rules are read from it. A bundle that is the run's and
    that this engine refuses is the plan's ``refused``: nothing is checked, so the stage must fail. An
    emit whose rules cannot be read adds a note and costs the other emits nothing.
    """
    from flux_engine.seam.resolve import (
        declared_counts,
        declared_facts,
        load_bundle,
        resolve_all_emits,
    )
    from flux_engine.stages.apply import plan_kernel
    from flux_engine.stages.pipeline import input_digest_of

    if not artifacts_ok:
        return ModulePlan(
            skipped="the run's artifacts do not reproduce run-digest.json (FLX-2110), so its "
            "rows are not the run's; re-run apply"
        )
    emitted = receipt.get("emits")
    emitted = emitted if isinstance(emitted, Mapping) else {}
    simulation_id = str(receipt.get("simulationId") or plan_document.get("simulationId"))
    try:
        loaded = load_bundle(Path(bundle_directory))
        if input_digest_of(loaded, kernel=plan_kernel(plan_document)).ref.value != str(
            receipt.get("inputDigest")
        ):
            return ModulePlan(
                skipped="the bundle is not the one this run was produced from (its inputDigest "
                "differs), so its rules and tolerances are not the run's"
            )
        resolved = resolve_all_emits(loaded, simulation_id=simulation_id)
        facts = declared_facts(loaded.simulation(simulation_id), where=simulation_id)
        entries = declared_counts(loaded.simulation(simulation_id), where=simulation_id)
        spec = loaded.simulation(simulation_id).get("spec")
        time_bounds = spec.get("timeBounds") if isinstance(spec, Mapping) else None
        declared = frozenset((entry.emit, entry.relationship) for entry in entries)
    except FluxError as error:
        return ModulePlan(notes=(f"the bundle cannot be read ({error.code.code})",), refused=error)
    counter_based = plan_kernel(plan_document).seed_tree_version == kernel2.SEED_TREE_VERSION
    counted = declared if counter_based else frozenset()
    counted_entries = entries if counter_based else ()
    scored_dates, not_scored = _plan_date_lines(resolved, facts)
    rule_jobs: Dict[str, RuleJob] = {}
    key_columns_of: Dict[str, List[Tuple[str, ...]]] = {}
    formats_of: Dict[str, Tuple[FormatCheck, ...]] = {}
    notes = _Notes()
    links: List[PlannedLink] = []
    hidden = frozenset(emit.expose_id for emit in resolved if emit.is_hidden_table)
    hidden_columns = frozenset(
        (emit.expose_id, column.name) for emit in resolved for column in emit.hidden_columns
    )
    expected = frozenset(emit.expose_id for emit in resolved) - hidden
    tables = _Tables(emitted, layout, expected, hidden)
    reference_rules: List[RuleShare] = []
    histories = tuple(
        found for emit in resolved for found in history_entries_of(emit.extension, emit.expose_id)
    )
    asof = tuple(
        found for emit in resolved for found in asof_entries_of(emit.extension, emit.expose_id)
    )
    lifetimes = {
        emit.expose_id: (held[0].start, held[0].end)
        for emit in resolved
        if (held := lifetime_entries_of(emit.extension, emit.expose_id)[:1])
    }
    for emit in resolved:
        expose_id = emit.expose_id
        if emit.is_hidden_table:
            continue  # no stream holds its rows: what reads it is not scored (ADR 0024 section 3)
        if emit.is_reference:
            _plan_reference_share(emit, tables, plan_document, notes, reference_rules)
        entry = declared_exposes(emit.contract_document).get(expose_id)
        related = related_columns(emit.keys)
        generates = counter_based and emit.fidelity is not None
        # Only a Simulation that declares ``copies: true`` has copies to score or to report; any
        # other keeps the checks it always had (ADR 0022 section 4).
        made, unmade = _copy_texts(emit, related, generates)
        counts = tuple(item for item in counted_entries if item.emit == expose_id)
        dates = scored_dates.get(expose_id, ())
        if entry is not None and _has_module_rules(emit, entry, made, unmade, counts, dates):
            _plan_rule_job(
                emit,
                tables,
                (made, unmade),
                rule_jobs,
                notes,
                counted,
                counts,
                dates,
                time_bounds,
                histories,
                lifetimes,
                asof,
                hidden_columns,
            )
        _plan_links(emit, tables, notes, links, key_columns_of)
        if counter_based:
            _plan_formats(emit, tables, notes, formats_of)
    unique_of = _plan_unique(resolved, emitted, links)
    jobs = {
        expose_id: ModuleJob(
            expose_id,
            rule_jobs.get(expose_id),
            tuple(dict.fromkeys(key_columns_of.get(expose_id, ()))),
            unique_of.get(expose_id, ()),
            formats_of.get(expose_id, ()),
        )
        for expose_id in sorted({*rule_jobs, *key_columns_of, *unique_of, *formats_of})
    }
    return ModulePlan(
        jobs=jobs,
        links=tuple(links),
        facts=facts,
        notes=tuple(notes.lines),
        not_scored=not_scored,
        reference_rules=tuple(reference_rules),
        counts=tuple(entries),
        not_made=tuple(notes.not_made),
        hidden_columns=hidden_columns,
    )


def _plan_formats(
    emit: Any,
    tables: _Tables,
    notes: _Notes,
    formats_of: Dict[str, Tuple[FormatCheck, ...]],
) -> None:
    """Add the emit's columns that declare an identifier format to *formats_of*, or a note saying why not.

    A reference expose's rows are held to the published ones instead.
    """
    from flux_engine.seam.resolve import FLX_3105

    expose_id = emit.expose_id
    if emit.is_reference:
        return
    listed = frozenset((emit.extension or {}).get(IDENTIFIERS_KEY) or ())
    checks, unread = format_checks(emit.expose, listed, where=expose_id, code=FLX_3105)
    for line in unread:  # a format of a column the Simulation does not list: nothing is held to it
        notes.note(line)
    if not checks:
        return
    if not tables.written(expose_id):
        notes.fail(
            expose_id, f"{expose_id}: the run holds no rows to check its identifier formats on"
        )
        return
    formats_of[expose_id] = checks


def _format_shares(
    reader: Any, expose_id: str, checks: Sequence[FormatCheck], notes: _Notes
) -> Tuple[RuleShare, ...]:
    """The share of each column of *checks*, or a failing note when the emit's rows cannot be read."""
    if not checks:
        return ()
    table, problem = reader.table(expose_id)
    if problem is not None:
        notes.fail(
            expose_id,
            f"{expose_id}: its rows cannot be read, so its identifier formats are not checked",
        )
        return ()
    cells = getattr(table, "cells", None) or (lambda name: [row[name] for row in table])
    return tuple(format_share(expose_id, check, cells(check.column)) for check in checks)


def _unique_keys(
    reader: Any, expose_id: str, job: ModuleJob, notes: _Notes
) -> Tuple[KeyIntegrity, ...]:
    """How far each key of *job* is unique in the emit, or a note when the emit's rows cannot be read.

    The note fails the run when a repeat of one of the keys would: a key nothing holds only informs.
    """
    if not job.unique:
        return ()
    table, problem = reader.table(expose_id)
    try:
        if problem is not None:
            raise ValueError("rows unreadable")
        types = _types_of(reader.layout, expose_id)
        return tuple(
            KeyIntegrity(expose_id, key, unique_key(table, key, types), unheld)
            for key, unheld in job.unique
        )
    except _UNREADABLE:
        line = f"{expose_id}: its rows cannot be read, so its keys are not checked"
        if any(not unheld for _, unheld in job.unique):
            notes.fail(expose_id, line)
        else:
            notes.note(line)
        return ()


def _types_of(layout: RunLayout, expose_id: str) -> Dict[str, str]:
    attestation = json.loads(read_text_nofollow(layout.seam_attestation_path(expose_id)))
    return dict(zip(attestation["columns"], attestation["types"], strict=True))


def _rule_tables(
    reader: Any, rules: RuleJob, model: Any, expose_id: str, notes: _Notes
) -> Optional[Dict[str, List[Dict[str, Any]]]]:
    """The rows the rules of *expose_id* read, by table, or ``None`` with a failing note."""
    tables: Dict[str, List[Dict[str, Any]]] = {}
    try:
        for name in rules.needed:
            table, problem = reader.table(name)
            if problem is not None:
                raise ValueError("rows unreadable")
            tables[name] = stored_rows_of(model, name, table)
    except (FluxError, *_UNREADABLE) as error:
        notes.fail(
            expose_id,
            f"{expose_id}: its rows cannot be read as the contract types them ({_said(error)})",
            error,
        )
        return None
    return tables


def _rule_pass(
    reader: Any, rules: RuleJob, expose_id: str, notes: _Notes
) -> Tuple[Tuple[RuleShare, ...], Tuple[Tuple[str, str], ...], Tuple[Tuple[str, str], ...]]:
    """The shares of the emit's rules and of its date facts, the facts no row is covered by, and the rules left out.

    The rules are read against the contract the plan read them against, which holds the hidden
    columns the run's rows do not. A rule that reads one, or a hidden table, is left out with that
    reason, and every other rule is scored.
    """

    def unread(what: str, error: BaseException) -> None:
        notes.fail(expose_id, f"{expose_id}: its {what} cannot be read ({_said(error)})", error)

    try:
        model = model_from_contract(rules.contract_document)
    except FluxError as error:
        unread("rules", error)
        return (), (), ()
    tables = _rule_tables(reader, rules, model, expose_id, notes)
    if tables is None:
        return (), (), ()
    found: Tuple[RuleShare, ...] = ()
    not_scored: Tuple[Tuple[str, str], ...] = ()
    left_out: Tuple[Tuple[str, str], ...] = ()
    document = (
        rules.contract_document if rules.planning_document is None else rules.planning_document
    )
    try:
        found, hidden = score_rules(document, expose_id, tables, rules.source())
        left_out = tuple(
            (
                f"{expose_id}.{rule_id}",
                _hidden_text(
                    [f"{name}.{column}" for name, column in reads if column is not None],
                    [name for name, column in reads if column is None],
                ),
            )
            for rule_id, reads in hidden
        )
    except (FluxError, *_UNREADABLE) as error:
        unread("rules", error)
    if rules.dates:
        try:
            dated, not_scored = _dated(rules, model, expose_id, tables)
            found += dated
        except (FluxError, *_UNREADABLE) as error:
            unread("date facts", error)
    return found, not_scored, left_out


def module_pass(reader: Any, expose_id: str, job: ModuleJob) -> EmitModule:
    """One emit's module work, on the columns *reader* (a ``RunRows``) decoded once for every leg.

    The emit's rules are evaluated on its decoded cells, and each key column set other emits are joined on
    is taken as codes. Nothing is parsed again. What the decoded reader does not take, a key of another
    type or an emit it refused, is left to the row path with the same refusal (``None`` for the key).
    """
    notes = _Notes()
    found: Tuple[RuleShare, ...] = ()
    not_scored: Tuple[Tuple[str, str], ...] = ()
    left_out: Tuple[Tuple[str, str], ...] = ()
    if job.rules is not None:
        found, not_scored, left_out = _rule_pass(reader, job.rules, expose_id, notes)
    keys: Dict[Tuple[str, ...], Optional[KeyColumns]] = {}
    if job.keys:
        table, problem = reader.table(expose_id)
        try:
            types = _types_of(reader.layout, expose_id) if problem is None else {}
        except _UNREADABLE:
            types = {}
        for columns in job.keys:
            keys[columns] = (
                key_columns(table, columns, types) if problem is None and types else None
            )
    unique = _unique_keys(reader, expose_id, job, notes)
    shares = _format_shares(reader, expose_id, job.formats, notes)
    return EmitModule(
        found + shares,
        keys,
        unique,
        tuple(notes.lines),
        not_scored,
        tuple(notes.not_made),
        left_out,
    )


#: Why a date within an as-of link's lifetime is not scored when it covers no row of an emit with rows.
NO_VERSION = (
    "it covers no row: its path crosses an as-of link, and no row has a date and reaches a version "
    "to compare it with"
)


def _dated(
    rules: RuleJob, model: Any, expose_id: str, tables: Mapping[str, Sequence[Mapping[str, Any]]]
) -> Tuple[Tuple[RuleShare, ...], Tuple[Tuple[str, str], ...]]:
    """The shares of the emit's date facts, and each line that is not scored, with its reason.

    A row whose as-of link reaches no version is not covered, which is right for a row and says
    nothing for a whole line: an enforced fact of no row at all would read as met.
    """
    rows = rows_as_of(model, tables, rules.asof, rules.histories)
    shares = date_shares(rules.dates, rows, generated=rules.generated)
    if not tables[expose_id]:
        return shares, ()
    crossing = {
        line.rule_id
        for line in rules.dates
        if crosses_as_of(model, expose_id, line.path, rules.asof)
    }
    empty = [share for share in shares if share.holds.total == 0 and share.rule_id in crossing]
    return (
        tuple(share for share in shares if share not in empty),
        tuple((share.name, NO_VERSION) for share in empty),
    )


def finish_module_checks(
    plan: ModulePlan, results: Mapping[str, EmitModule], layout: RunLayout
) -> ModuleChecks:
    """Join the emits' answers, in the order of the plan's emits, into the run's :class:`ModuleChecks`."""
    if (
        plan.skipped
        or not plan.jobs
        and not plan.notes
        and not plan.reference_rules
        and not plan.not_scored
    ):
        return ModuleChecks(
            skipped=plan.skipped, notes=plan.notes, facts=plan.facts, counts=plan.counts
        )
    notes = _Notes()
    notes.lines.extend(plan.notes)
    notes.not_made.extend(plan.not_made)
    rules: List[RuleShare] = list(plan.reference_rules)
    keys: List[KeyIntegrity] = []
    for expose_id in sorted(results):
        rules.extend(results[expose_id].rules)
        keys.extend(results[expose_id].unique)
        notes.lines.extend(results[expose_id].notes)
        notes.not_made.extend(results[expose_id].not_made)
    rows: Dict[str, Tuple[List[str], List[List[Any]]]] = {}

    def row_path(expose_id: str) -> Tuple[List[str], List[List[Any]]]:
        if expose_id not in rows:
            rows[expose_id] = _read_rows(layout, expose_id)
        return rows[expose_id]

    links: List[LinkIntegrity] = []
    unchecked: List[str] = []
    for planned in plan.links:
        link = planned.link
        child = results.get(link.source)
        parent = results.get(link.target)
        child_keys = child.keys.get(tuple(link.from_columns)) if child is not None else None
        parent_keys = parent.keys.get(tuple(link.to_columns)) if parent is not None else None
        found = (
            link_integrity_columns(
                link, child_keys, parent_keys, parent_versioned=planned.parent_versioned
            )
            if child_keys is not None and parent_keys is not None
            else None
        )
        if found is None:
            try:
                child_names, child_rows = row_path(link.source)
                parent_names, parent_rows = row_path(link.target)
                found = link_integrity(
                    link,
                    child_names,
                    child_rows,
                    parent_names,
                    parent_rows,
                    parent_versioned=planned.parent_versioned,
                )
            except _UNREADABLE as error:
                notes.fail(
                    link.source,
                    f"{link.source}.{link.name}: the rows of {link.source} or of its parent "
                    f"{link.target} cannot be read ({_said(error)})",
                )
                unchecked.extend(_min_children_unchecked(link, "its rows cannot be read"))
                continue
        if planned.parent_versioned:
            unchecked.extend(
                _min_children_unchecked(
                    link, f"its parent {link.target} repeats its key by version"
                )
            )
        given = _given_of(plan.counts, link)
        if given is not None and (link.target, given) in plan.hidden_columns:
            notes.note(
                f"{link.source}.{link.name}: its rows are not grouped by the column its counts entry "
                "is given, which is hidden"
            )
        elif given is not None and not planned.parent_versioned:
            # A relationship laid out given a column of its parent is scored per class of it
            # (ADR 0037 decision 7), so its parents are counted apart by that column's value.
            try:
                child_names, child_rows = row_path(link.source)
                parent_names, parent_rows = row_path(link.target)
                found = replace(
                    found,
                    parents_by_group=grouped_spread(
                        link,
                        child_names,
                        child_rows,
                        parent_names,
                        parent_rows,
                        given,
                        _types_of(layout, link.target).get(given, ""),
                    ),
                )
            except _UNREADABLE as error:
                notes.fail(
                    link.source,
                    f"{link.source}.{link.name}: its rows cannot be grouped by {given} "
                    f"({_said(error)})",
                )
        links.append(found)
    return ModuleChecks(
        rules=tuple(rules),
        links=tuple(links),
        keys=tuple(keys),
        facts=plan.facts,
        notes=tuple(notes.lines),
        counts=plan.counts,
        not_scored=plan.not_scored
        + tuple(item for expose_id in sorted(results) for item in results[expose_id].not_scored),
        left_out=tuple(
            item for expose_id in sorted(results) for item in results[expose_id].left_out
        ),
        min_children_unchecked=tuple(unchecked),
        refused=plan.refused,
        not_made=tuple(notes.not_made),
    )


def _given_of(counts: Sequence[CountsEntry], link: Relationship) -> Optional[str]:
    """The column of the parent a ``counts`` entry lays the relationship out given, or ``None``."""
    for entry in counts:
        if (entry.emit, entry.relationship) == (link.source, link.name):
            return entry.given
    return None


def module_checks(
    bundle_directory: Union[str, Path],
    layout: RunLayout,
    receipt: Mapping[str, Any],
    plan_document: Mapping[str, Any],
    *,
    artifacts_ok: bool,
) -> ModuleChecks:
    """Plan, run and join the module checks in this process: what ``ship`` calls."""
    from flux_engine.stages.verify import RunRows

    plan = plan_module_checks(
        bundle_directory, layout, receipt, plan_document, artifacts_ok=artifacts_ok
    )
    reader = RunRows(layout)
    results = {
        expose_id: module_pass(reader, expose_id, job) for expose_id, job in plan.jobs.items()
    }
    return finish_module_checks(plan, results, layout)
