# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The refusal of a read of a history that does not say which version it means (ADR 0017 section 8).

A link into a history names an entity by its key, and every version of the entity holds that key.
Without an ``asOf`` entry the run reads the version whose row the key picked, which the written rows
do not say, so ``verify`` can only read some version by the key. The two agree where every version
holds the same, and :func:`refuse_unnamed_versions` refuses the rest: a ``within`` entry whose
lifetime can differ from one version to the next, any path that goes on through a foreign key of
the history that can, and a column that can where a check that sets no column reads it, which
``verify`` counts, or a window over siblings does. What any other rule reads on the version itself is
refused beside it (:func:`flux_engine.generator.relations.readable_without_asof`). Three reads take no date, so an
entry does not help them: the lifetime of a parent that is itself a history (``parent.lifetime``), the condition
such a parent is eligible by (``parent.parentWhen``), and the column of a linked row that a column is drawn ``given``.
"""

from __future__ import annotations

from collections import deque
from typing import (
    TYPE_CHECKING,
    Collection,
    Dict,
    FrozenSet,
    Iterator,
    List,
    Mapping,
    NamedTuple,
    Optional,
    Sequence,
    Set,
    Tuple,
)

from flux_engine.core.errors import FluxError
from flux_engine.expr2.errors import FLX_6106
from flux_engine.generator.history import largest_count
from flux_engine.generator.relations import (
    FLX_3403,
    ForeignKey,
    LinkedGiven,
    history_pick_of,
    names_one_version,
    readable_without_asof,
)
from flux_engine.generator.rules import FORM_DEPENDENCY, FORM_DERIVE, PlannedRule, RulePlan
from flux_engine.generator.statistics import FLX_3402
from flux_engine.seam.keys import ContractKeys, Relationship

if TYPE_CHECKING:
    from flux_engine.generator.rows import GeneratorPlan

__all__ = ["UnnamedVersion", "refuse_unnamed_versions"]


class UnnamedVersion(FluxError):
    """A read of a history that does not say which version it means.

    ``undated`` is the ``(exposeId, relationship, column)`` of every ``within`` date of the contract
    that is refused so, and ``ungiven`` the ``(exposeId, column)`` of every linked given, for
    ``fluxsim init``, which then writes neither. ``link`` is the ``(exposeId, relationship)`` an
    ``asOf`` entry would have to name, for a path.
    """

    undated: Tuple[Tuple[str, str, str], ...] = ()
    ungiven: Tuple[Tuple[str, str], ...] = ()
    link: Optional[Tuple[str, str]] = None


class _Read(NamedTuple):
    """What a path reads of a history whose version it does not name."""

    #: The link into the history: the emit it leaves and its name.
    link: Tuple[str, str]
    #: The history's emit, and the columns read of it that its versions can differ in.
    history: str
    columns: Tuple[str, ...]


class _Versions:
    """What the versions of one entity hold alike, for the emits of one contract."""

    def __init__(
        self,
        related: Mapping[str, "GeneratorPlan"],
        keys: ContractKeys,
        asof_links: Collection[Tuple[str, str]],
    ) -> None:
        self._related = related
        self._keys = keys
        self._asof_links = asof_links
        self._alike: Dict[str, FrozenSet[str]] = {}

    def unnamed(
        self, expose_id: str, path: Sequence[str], columns: Sequence[str]
    ) -> Iterator[_Read]:
        """Each history *path* crosses with no version named, where what it reads there can differ.

        *path* starts at *expose_id* and *columns* are read on the row it ends at. On a row it goes on
        from, it reads the columns of the next link.
        """
        source = expose_id
        links = []
        for name in path:
            link = next(r for r in self._keys.expose(source).relationships if r.name == name)
            links.append((source, link))
            source = link.target
        for index, (holder, link) in enumerate(links):
            read = links[index + 1][1].from_columns if index + 1 < len(links) else columns
            if not self._names_a_version(holder, link):
                differing = tuple(name for name in read if name not in self.alike(link.target))
                if differing:
                    yield _Read((holder, link.name), link.target, differing)

    def picked(
        self, expose_id: str, relationship: str, columns: Sequence[str]
    ) -> Tuple[str, Tuple[str, ...]]:
        """What *relationship* reaches from *expose_id*, and which of *columns* differ by the version picked."""
        link = next(r for r in self._keys.expose(expose_id).relationships if r.name == relationship)
        if self._one_row(link):
            return link.target, ()
        return link.target, tuple(name for name in columns if name not in self.alike(link.target))

    def _one_row(self, link: Relationship) -> bool:
        """Whether *link*'s key names one row: of no history, or one version."""
        target = self._related.get(link.target)
        return (
            target is None
            or history_pick_of(target) is None
            or names_one_version(link, target, self._keys)
        )

    def _names_a_version(self, holder: str, link: Relationship) -> bool:
        """Whether a row of *holder* says which row *link* reaches, by the key or as of a date."""
        if self._one_row(link):
            return True
        rules = self._related[holder].rules
        if rules is not None and rules.asof_date(link.name) is not None:
            return True
        return (holder, link.name) in self._asof_links

    def alike(self, expose_id: str) -> FrozenSet[str]:
        """The columns of a history's emit that hold one value on every version of an entity."""
        found = self._alike.get(expose_id)
        if found is None:
            found = self._alike[expose_id] = self._worked_out(expose_id)
        return found

    def _worked_out(self, expose_id: str) -> FrozenSet[str]:
        plan = self._related[expose_id]
        pick = history_pick_of(plan)
        assert pick is not None, "only a history's versions are compared"
        if largest_count(pick.entities, plan.rows, pick.entry.versions) <= 1:
            return frozenset(item.column.name for item in plan.columns)
        held = set(readable_without_asof(plan, self._keys))
        if plan.rules is None:
            return frozenset(held)
        index = _index(plan.rules)
        ruled = plan.rules.determined
        waiting = deque(sorted(ruled - held))
        queued = set(waiting)
        while waiting:
            column = waiting.popleft()
            queued.remove(column)
            if not _set_alike(plan, column, held, index):
                continue
            held.add(column)
            # one more column is alike: only a column whose rules read it can follow now
            for reader in index.readers.get(column, ()):
                if reader in ruled and reader not in held and reader not in queued:
                    waiting.append(reader)
                    queued.add(reader)
        return frozenset(held)


class _Index(NamedTuple):
    """An emit's rules, read once for the comparison of its versions."""

    #: The rules that determine each column, in the order :meth:`RulePlan.rules_of` gives them.
    rules_of: Mapping[str, Sequence[PlannedRule]]
    covers_every_row: FrozenSet[str]
    #: The column that dates a read through each relationship with an as-of entry.
    dated: Mapping[str, str]
    #: The columns whose rules read each column, an as-of date among what a rule reads.
    readers: Mapping[str, Collection[str]]


def _index(rules: RulePlan) -> _Index:
    dated: Dict[str, str] = {}
    for entry in rules.asof:
        dated.setdefault(entry.relationship, entry.date)
    rules_of: Dict[str, List[PlannedRule]] = {}
    readers: Dict[str, Dict[str, None]] = {}
    for rule in rules.rules:
        dates = [dated[path[0]] for path in rule.paths if path[0] in dated]
        for column in dict.fromkeys(rule.determines):
            rules_of.setdefault(column, []).append(rule)
            for read in (*rule.reads, *rule.from_columns, *dates):
                readers.setdefault(read, {})[column] = None
    return _Index(rules_of, rules.covers_every_row, dated, readers)


def _set_alike(plan: "GeneratorPlan", column: str, held: Set[str], index: _Index) -> bool:
    """Whether the rules that set *column* give it one value on every version, *held* being alike.

    A row no rule covers takes a draw of its own, and so does a NULL and a share that breaks a rule, so
    each has to be out of the question. A dependency covers no row with a NULL in what it reads, and a
    column that a rule sets is taken to hold one unless the contract requires it.
    """
    rules = plan.rules
    assert rules is not None
    every = index.rules_of.get(column, ())
    found = [rule for rule in every if not _keeps_the_first(plan, rule)]
    if any(rule.target is not None or not set(rule.reads) <= held for rule in found):
        return False
    if any(rule.form == FORM_DEPENDENCY for rule in found):
        return all(rule.null_rows is None for rule in found) and all(
            name in held and _never_null(plan, name) for rule in found for name in rule.from_columns
        )
    if column not in index.covers_every_row:
        return False
    # a rule that reads a linked row keeps the NULLs the column's own draw made (EXPR-SPEC-2 section 9)
    if plan.column_plan(column).statistics.null_fraction is not None and any(
        rule.paths for rule in every
    ):
        return False
    return all(_derived_alike(rule, rules, held, index) for rule in found)


def _keeps_the_first(plan: "GeneratorPlan", rule: PlannedRule) -> bool:
    """Whether *rule* gives every version what the first one took, whatever else its versions hold.

    It falls back on a column the contract requires, so the first version took a value and no later one
    falls back again.
    """
    assert plan.rules is not None
    if rule.form != FORM_DERIVE or not rule.previous or rule.target is not None:
        return False
    names = plan.rules.carried_from(rule)
    return names is not None and any(plan.column_plan(name).column.required for name in names)


def _never_null(plan: "GeneratorPlan", column: str) -> bool:
    """Whether *column* is known to hold a value on every row."""
    column_plan = plan.column_plan(column)
    ruled = plan.rules is not None and column in plan.rules.determined
    return column_plan.column.required or (
        column_plan.statistics.null_fraction is None and not ruled
    )


def _derived_alike(rule: PlannedRule, rules: RulePlan, held: Set[str], index: _Index) -> bool:
    """Whether a rule that covers every row reads no more than what every version holds."""
    if rule.form != FORM_DERIVE or rule.summary is not None or rule.windowed:
        return False
    if rule.previous and rules.carried_from(rule) is None:
        return False
    # the key of a path's first link is among the reads; an as-of date decides the row beside it
    dates = (index.dated.get(path[0]) for path in rule.paths)
    return all(date is None or date in held for date in dates)


def _lifetime_read(rule: PlannedRule) -> Tuple[str, ...]:
    """The columns a ``within`` entry reads on the row its path ends at; none for any other rule."""
    level = rule.within
    if level is None:
        return ()
    return (level.start,) if level.end is None else (level.start, level.end)


def refuse_unnamed_versions(
    related: Mapping[str, "GeneratorPlan"],
    keys: ContractKeys,
    asof_links: Collection[Tuple[str, str]],
) -> None:
    """Refuse a read of what the versions of an entity can differ in, where nothing says which is meant.

    A path is ``FLX-6106``, a parent's lifetime ``FLX-3403`` and a linked given ``FLX-3402``.
    *asof_links* is the ``(exposeId, relationship)`` pairs the Simulation declares an ``asOf`` entry
    for: the plan of an emit with no rule holds only the entries a rule of another emit reads through.
    """
    versions = _Versions(related, keys, asof_links)
    found: List[UnnamedVersion] = []
    undated: List[Tuple[str, str, str]] = []
    ungiven: List[Tuple[str, str]] = []
    for expose_id in sorted(related):
        plan = related[expose_id]
        for rule, path, read in _unnamed_paths(expose_id, plan, versions):
            found.append(_unnamed(expose_id, rule, path, read))
            if rule.within is not None:
                undated.append((expose_id, ".".join(path), rule.within.column))
        found.extend(_differing_parent_life(expose_id, plan, versions))
        found.extend(_differing_condition(expose_id, plan, versions))
        for given in _differing_givens(expose_id, plan, versions):
            found.append(_unnamed_given(expose_id, given))
            ungiven.append((expose_id, given.column))
    if found:
        found[0].undated, found[0].ungiven = tuple(undated), tuple(ungiven)
        raise found[0]


def _unnamed_paths(
    expose_id: str, plan: "GeneratorPlan", versions: _Versions
) -> Iterator[Tuple[PlannedRule, Sequence[str], _Read]]:
    """Each path of the emit's rules that crosses a version it does not name, and what it reads there.

    A check that sets no column is among them: ``verify`` counts it on the written rows, and holds the
    run to a contract's band.
    """
    if plan.rules is None:
        return
    for rule in plan.rules.rules:
        for path in rule.paths:
            for read in versions.unnamed(expose_id, path, _lifetime_read(rule)):
                yield rule, path, read
    for rule, start, path, column in plan.rules.other_reads():
        for read in versions.unnamed(start, path, (column,)):
            yield rule, path, read


def _differing_parent_life(
    expose_id: str, plan: "GeneratorPlan", versions: _Versions
) -> Iterator[UnnamedVersion]:
    """The refusal of a history held to the life of a parent whose versions differ in it.

    An entity's versions span dates of their own, so no date says which version of the parent bounds
    them, and an ``asOf`` entry is not read here.
    """
    pick = history_pick_of(plan)
    if pick is None or pick.parent_lifetime is None or pick.entry.parent is None:
        return
    columns = tuple(name for name in pick.parent_lifetime if name is not None)
    target, differing = versions.picked(expose_id, pick.entry.parent.relationship, columns)
    if differing:
        yield UnnamedVersion(
            FLX_3403,
            f"history ({expose_id}).parent.lifetime reads {_named(differing)} of {target!r}, which "
            "can differ from one version of a parent to the next, so the bound would hold an entity "
            "to an arbitrary one. Let every version hold the same: a column with no duration and no "
            "within entry is drawn once for an entity",
        )


def _differing_condition(
    expose_id: str, plan: "GeneratorPlan", versions: _Versions
) -> Iterator[UnnamedVersion]:
    """The refusal of a history whose parents are eligible by what their versions differ in.

    Each version of a parent is a row the condition is read on, and one that meets it was enough. An
    entity has no date of its own that says which version decides, so an ``asOf`` entry is not read here.
    """
    pick = history_pick_of(plan)
    if pick is None or pick.entry.parent is None or plan.relations is None:
        return
    name = pick.entry.parent.relationship
    conditions = (
        driver.counted.parent_when
        for _, driver in plan.relations.drivers
        if isinstance(driver, ForeignKey)
        and driver.relationship == name
        and driver.counted is not None
    )
    condition = next((found for found in conditions if found is not None), None)
    if condition is None:
        return
    target, differing = versions.picked(expose_id, name, condition.reads)
    if differing:
        yield UnnamedVersion(
            FLX_3403,
            f"history ({expose_id}).parent.parentWhen reads {_named(differing)} of {target!r}, which "
            "can differ from one version of a parent to the next, and nothing says which version "
            f"decides. Let the condition read a column that every version of {target!r} holds alike "
            "(one with no duration and no within entry, that the history does not track, is drawn "
            f"once for an entity), or let the relationship {name!r} reference the key of one version, "
            f"the primary key of {target!r}",
        )


def _differing_givens(
    expose_id: str, plan: "GeneratorPlan", versions: _Versions
) -> Iterator[LinkedGiven]:
    """The columns drawn given a column that differs by the version the key picked."""
    for given in () if plan.relations is None else plan.relations.givens:
        if versions.picked(expose_id, given.relationship, (given.parent_column,))[1]:
            yield given


def _unnamed_given(expose_id: str, given: LinkedGiven) -> UnnamedVersion:
    return UnnamedVersion(
        FLX_3402,
        f"expose {expose_id!r} column {given.column!r} is drawn given "
        f"{given.relationship}.{given.parent_column}, which can differ from one version of an "
        f"entity of {given.parent!r} to the next; the draw reads the version the key picked, "
        "whatever an asOf entry says. Draw it given a column that every version holds",
    )


def _named(columns: Sequence[str]) -> str:
    return " and ".join(repr(name) for name in columns)


def _unnamed(expose_id: str, rule: PlannedRule, path: Sequence[str], read: _Read) -> UnnamedVersion:
    where = (
        f"rule {rule.id!r} of {expose_id!r}"
        if rule.within is None
        else f"the within entry of {expose_id!r} for {rule.column!r}"
    )
    link = ".".join(read.link)
    error = UnnamedVersion(
        FLX_6106,
        f"{where} follows {'.'.join(path)} and reads {_named(read.columns)} of {read.history!r}, which can differ "
        f"from one version of an entity to the next, and nothing says which version a row reads; "
        f"declare asOf for {link} to read the version valid on a date",
    )
    error.link = read.link
    return error
