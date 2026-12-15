# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The publication rule for a child table's joined-row tables, over all its relationships at once.

A relationship's profile statistics count joined rows: the rows of a child whose
key finds a parent row. A rule's table splits the joined rows the rule covers
into those that violate it and those that hold it, and an expression's table
counts the joined rows on its declared bins. ADR 0011 (amendment of 2026-11-18,
points 6 and 10) and PROFILE-SPEC section 3 set the rule a profiler follows for
every such table of one child table, and :func:`check_relationships` is that
rule, so no profiler implements one of its own.

A reader of the profile holds more than these tables. The same profile publishes
the child table's row count, the null counts and the partition cells of every
column, the number of joined rows of each relationship (through the statistics
over children per parent), and the parent table's own counts. Subtracted from
the tables, they split the rows a table leaves out, and its cells, into smaller
sets. So the check is handed what it needs to know of every row of the child
table, never a value: whether it joins each relationship's parent, where it is
counted in each table or why it is left out, the class each table's columns put
it in, and its units. From them it forms the sets a reader can form, and holds
each to the threshold.

1. **Every published cell is large.** A cell holds at least ``minimum_cell``
   rows and at least ``minimum_cell`` distinct units of every unit kind that
   applies to all its rows. A cell of no rows fails only where zeros are
   disclosive.
2. **So is every class of the tables that read a common column.** Tables are
   linked when they read a common column, key columns included, and a child's
   foreign key and the parent key it matches count as one column, since they
   hold the same values on every joined row (:func:`child_label`,
   :func:`parent_label`). The tables a chain of links joins are checked
   together. Their rows, joined or not, by the cell each of
   those tables counts them in or the reason it leaves them out, by whether
   they join each relationship, and by their facets for those tables: the class
   each column the tables read puts them in, as the profile counts that column
   (NULL, or the cell of the column's published partition). A column's null
   count, less a table's rows, gives such a class back; and where two tables
   read the same values, a rule's bounds and an expression's bins say which
   pairs of their cells no row can hold, so one table less the other gives the
   rest back. A table that reads no column in common with another is a group
   of its own.
3. **So is every class across the tables.** The child rows, by whether they
   join each relationship and by the reason they are left out of each table, or
   that they are counted in it. A reader who knows each table's total and the
   row count knows each table's left-out rows, and these classes are what the
   left-out rows of several tables share.
4. **So is every class of parent rows that one child row each can be matched
   to.** Where a relationship's parent rows each join at most one child row,
   a parent's counts and a child's tables count the same rows, so its parent
   rows, by whether they join a child and by their facets, are classes too.
5. **One failure withholds every table.** Classes span relationships, so one
   failing cell or class withholds every table of every relationship of the
   child, each written ``C`` as ADR 0012 writes every withheld count.
6. **Then rounding.** Only a published call has its counts rounded, by the
   profiler's own rounding, after the check: a cell of 9 rows that rounds to
   10 still fails. A positive count that rounds to zero fails the check, since
   a cell written ``0`` reads as a cell of no rows, as
   :func:`flux_stats.edge_counts.check_edge_counts` withholds one.

A class is only a set some row falls in. A set no row falls in is not checked:
many are empty by the declaration or by the data's integrity, and PROFILE-SPEC
section 3 lists what a reader can still learn of them.

A unit kind is the child table's unit column, or a relationship's parent's.
A row counts toward the units of a kind that applies to it: the child's applies
to every row, and a parent's to the rows that join that parent. A NULL unit
counts toward the rows of its sets and not their units, since such rows may
all be one person.

The decision keeps the reason the call is withheld for the profiler's own
report. It names the kind of set and its table, never a count or a facet, so
even the report says nothing of the size of what it withholds. Statistics over
the number of children each parent has are formed over parent rows, and are
checked apart from these tables, as that count's column, by
:func:`flux_stats.edge_counts.check_edge_counts`.

The check judges one release. Two releases of one child table, before and
after its rows change, can be subtracted cell by cell to a set below
``minimum_cell`` that neither shows; the check does not hold such a difference,
a known limit of the rule (PROFILE-SPEC section 3).

The check refuses what it cannot judge with :class:`ValueError`, and never
guesses: facts of the wrong length, a status that is neither a cell nor a
reason, a row that joins no parent counted in a table, a unit of a parent the
row does not join, two tables under one key, no table at all. Everything here
is a pure function of its arguments. It imports the standard library alone,
as the package does.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import product
from typing import (
    Callable,
    Dict,
    FrozenSet,
    Hashable,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
    Union,
)

from flux_stats.integers import is_int_at_least

__all__ = [
    "ABOVE",
    "BELOW",
    "CHILD_NULL",
    "COUNTED",
    "NOT_CHOSEN",
    "NOT_COVERED",
    "NO_PARENT",
    "PARENT_NULL",
    "REASONS",
    "ZERO_DIVISOR",
    "ChildRow",
    "Join",
    "ParentRow",
    "RelationshipDecision",
    "RelationshipTable",
    "UnitKind",
    "check_relationships",
    "child_label",
    "nested_joins",
    "parent_label",
]

#: Why a child row is left out of a table (PROFILE-SPEC section 3). A profiler
#: names the first that holds, in this order: the row joins no parent; a rule's
#: ``when`` is not TRUE; an expression's child operand is NULL; its parent
#: operand is NULL; a ratio's divisor is zero; its value is below the first bin
#: or above the last.
NO_PARENT = "no parent"
NOT_COVERED = "not covered"
CHILD_NULL = "child operand null"
PARENT_NULL = "parent operand null"
ZERO_DIVISOR = "zero divisor"
BELOW = "below the bins"
ABOVE = "above the bins"
REASONS: Tuple[str, ...] = (
    NO_PARENT,
    NOT_COVERED,
    CHILD_NULL,
    PARENT_NULL,
    ZERO_DIVISOR,
    BELOW,
    ABOVE,
)

#: In a row's pattern across the tables: counted in some cell of the table. The
#: walk across the tables' left-out rows hands it to ``structural`` in place of a
#: cell.
COUNTED = ""
_COUNTED = COUNTED

#: Every reason a table may declare: joining no parent applies to every table.
_DECLARABLE = frozenset(reason for reason in REASONS if reason != NO_PARENT)

#: Where a row is in one table: the index of its cell, or why it is left out.
Status = Union[int, str]

#: A profiler's knowledge of the classes no row can hold by the declarations:
#: called with member tables, their statuses, the joins vector and columns (each
#: column's key to its class), it answers whether the declarations rule the
#: combination out. A group's walk passes the group's tables and columns; the
#: walk across the tables' left-out rows passes every table, :data:`COUNTED` for
#: a table that counts the row in some cell, and each key column's label to its
#: class. A rule with no ``when`` never leaves a joined row uncovered; a NULL
#: operand leaves a row out for that reason; a rule's bounds and an expression's
#: bins over the same values can rule a pair of their cells out; a relationship
#: every child joins never leaves a row with no parent. The check takes it on
#: the profiler's word.
Structural = Callable[
    [Tuple[int, ...], Tuple[Status, ...], Tuple[bool, ...], Mapping[object, Hashable]], bool
]

#: The most combinations of one group's margins the check walks to look for a
#: class of no rows. Past it the call is withheld rather than left unchecked.
_MOST_COMBINATIONS = 100_000


@dataclass(frozen=True)
class RelationshipTable:
    """One rule's or one expression's table of one relationship of the child.

    ``key`` names it, as ``store_returns_to_store_sales/rule:customer_of_sale``,
    and is unique in the call. ``relationship`` is the index of its relationship
    in the call, and ``cells`` the number of its cells: 2 for a rule (``false``
    and ``true``), one per bin for an expression. ``reads`` labels every column
    its rule or expression reads, key columns included, with
    :func:`child_label` and :func:`parent_label`, which give two columns one
    label exactly when they hold the same values on every row a table counts.
    ``reasons`` are the reasons besides joining no parent that the table may
    leave a joined row out for: a rule's ``not covered`` where it has a ``when``
    or follows an earlier derive of its column, an expression's NULL operands,
    a ratio's zero divisor, and the outside of its bins. A reason's count is
    never published, so a group's walk takes every reason the table declares,
    not only those rows hold, and a row left out for a reason its table does not
    declare is refused. Every reason by default.
    """

    key: str
    relationship: int
    cells: int
    reads: FrozenSet[str] = frozenset()
    reasons: FrozenSet[str] = _DECLARABLE


@dataclass(frozen=True)
class Join:
    """How one relationship joins: its parent expose, and its key pairs.

    ``keys`` pairs each child column of the relationship's ``fromColumns`` with
    the parent column of ``toColumns`` it is matched with, in declared order.
    """

    to: str
    keys: Tuple[Tuple[str, str], ...]

    def __post_init__(self) -> None:
        children = [child for child, _ in self.keys]
        parents = [parent for _, parent in self.keys]
        if (
            not self.keys
            or len(set(children)) != len(children)
            or len(set(parents)) != len(parents)
        ):
            # A key that matches one column to two would make two columns of
            # one value, which one label could not say.
            raise ValueError(
                f"a join to {self.to!r} pairs each key column with one other, at least one pair"
            )


def nested_joins(joins: Sequence[Join]) -> FrozenSet[int]:
    """The joins a profiler leaves out because another join to their parent nests inside them.

    A published join picks at most one parent row for each child row, so where one
    join's key pairs are a part of another's to the same parent, every row the
    larger join reaches is the row the smaller one reaches, and the parent's
    columns hold one value under two labels. The larger join is left out; joins
    on the same key pairs are not, since their labels already agree.
    """
    nested: Set[int] = set()
    for position, join in enumerate(joins):
        pairs = set(join.keys)
        for other, inner in enumerate(joins):
            if other != position and inner.to == join.to and set(inner.keys) < pairs:
                nested.add(position)
    return frozenset(nested)


def child_label(column: str) -> str:
    """The label of a child column in a table's ``reads``, a key column like any other."""
    return f"child:{column}"


def parent_label(join: Join, column: str) -> str:
    """The label of a parent column that a table reads through *join*.

    A parent key column equals the child column it is matched with on every
    joined row, so it takes that column's label. Any other parent column is
    labelled by its parent expose and its own name alone, whatever keys the join
    matches on: two joins to one parent on different keys of it, a primary key and
    a unique one, may reach the same row, and a label that links tables which
    read different rows only makes the classes finer (decided by the maintainers,
    2026-11-18).
    """
    for child_column, parent_column in join.keys:
        if parent_column == column:
            return child_label(child_column)
    return f"parent:{join.to}:{column}"


@dataclass(frozen=True)
class UnitKind:
    """One unit column the call counts: the child table's (``None``) or relationship *r*'s parent's."""

    relationship: Optional[int] = None


@dataclass(frozen=True)
class ChildRow:
    """What the check needs to know of one child row, and nothing of its values.

    ``joins`` holds, per relationship, whether the row joins a parent row.
    ``statuses`` holds, per table, the index of the cell the row is counted in,
    or the reason it is left out (one of :data:`REASONS`). ``facets`` holds, per
    table, the row's class on each column the table reads, in the order of
    ``sorted(table.reads)``, as the profile counts that column: ``None`` for NULL,
    or any other hashable value, equal for two rows exactly when the profile's
    counts of that column cannot tell them apart. A row that joins no parent holds
    ``None`` for every parent column. ``keys`` holds, per relationship, the row's
    class on each of its child key columns, in declared order, as ``facets``
    holds a column's: the key's own counts tell a row that joins no parent for a
    NULL key from one whose key finds none, so the classes across the tables
    split by them. ``units`` holds, per unit
    kind of the call, the row's unit, ``None`` where it is NULL or where the kind
    is a parent's that the row does not join.
    """

    joins: Tuple[bool, ...]
    statuses: Tuple[Status, ...]
    facets: Tuple[Tuple[Hashable, ...], ...]
    keys: Tuple[Tuple[Hashable, ...], ...]
    units: Tuple[Optional[Hashable], ...] = ()


@dataclass(frozen=True)
class ParentRow:
    """One parent row of a relationship whose parent rows each join at most one child row.

    ``has_child`` is whether a child row joins it, ``facets`` its class on the
    parent columns the relationship's tables read, as the profile counts them,
    and ``unit`` its value of the parent's unit column, ``None`` where it is
    NULL or the parent names none.
    """

    relationship: int
    has_child: bool
    facets: Hashable
    unit: Optional[Hashable] = None


#: Why every table is withheld when the owner has not chosen to release them without noise.
NOT_CHOSEN = (
    "the statistics over a relationship's joined rows are released without noise only by the "
    "owner's explicit choice, and none was stated"
)


@dataclass(frozen=True)
class RelationshipDecision:
    """What a profiler publishes of a child table's joined-row tables.

    ``published`` is whether every table is written. ``reason`` is empty then,
    and otherwise names the first failing set in words, by its kind and its
    table, never with a count or a facet. ``rounded`` holds each table's cell
    counts rounded by the profiler's rounding, in the order the tables were
    given, and is empty where the call is withheld.
    """

    published: bool
    reason: str
    rounded: Tuple[Tuple[int, ...], ...]


class _Tally:
    """The rows of one set, and up to ``minimum_cell`` of its distinct units of each kind."""

    __slots__ = ("rows", "units")

    def __init__(self, kinds: int) -> None:
        self.rows = 0
        self.units: List[Set[Hashable]] = [set() for _ in range(kinds)]

    def add(self, units: Sequence[Optional[Hashable]], limit: int) -> None:
        self.rows += 1
        for seen, unit in zip(self.units, units, strict=True):
            if unit is not None and len(seen) < limit:
                seen.add(unit)


def check_relationships(
    tables: Sequence[RelationshipTable],
    rows: Iterable[ChildRow],
    *,
    relationships: int,
    minimum_cell: int,
    zeros_disclosive: bool,
    round_count: Callable[[int], int],
    unit_kinds: Sequence[UnitKind] = (),
    parents: Iterable[ParentRow] = (),
    structural: Optional[Structural] = None,
    keys: Optional[Sequence[Tuple[str, ...]]] = None,
    parent_domains: Optional[Mapping[str, Iterable[Hashable]]] = None,
    without_noise: bool = False,
    joins: Optional[Sequence[Join]] = None,
) -> RelationshipDecision:
    """Apply the relationship rule to every joined-row table of one child table at once.

    The tables are counts released without noise, so they leave the owner only by the owner's
    explicit choice (PROFILE-SPEC section 3a, ``withoutNoise``): *without_noise* states it, and
    without it every table is withheld whatever its counts, with that as the reason. The profile
    then records the choice, and the run's evidence states it.

    *tables* are the child's rule and expression tables over all its
    *relationships*, all of them in the one call: a table checked in a call of
    its own is judged alone, and one published beside another that withheld
    itself could be subtracted from it. *rows* are every row of the child table,
    joined or not, and *parents* every parent row of each relationship whose
    parent rows each join at most one child row. *unit_kinds* are the unit
    columns counted, *minimum_cell* the rule's threshold, *zeros_disclosive*
    whether it holds a cell of no rows disclosive, and *round_count* the
    profiler's rounding, the one it rounds every other count with.

    Where zeros are disclosive, a class of no rows is a disclosure too once its
    margins are each published: a reader who knows every class holds no rows or
    at least ``minimum_cell`` can then tell it is empty. So a group's class of no
    rows whose one-way margins (each table's status, whether it joins each
    relationship, each column's class) all hold rows fails, unless *structural*
    says the declarations rule it out; and so does such a class of the tables'
    left-out rows (each group's pattern, whether it joins each relationship, its
    class on each key column), with one group as with several, or of a
    relationship's parent rows. *structural* is taken on the profiler's word, as
    every fact of a row is: the check cannot tell a class the declarations rule
    out from one they allow.

    A margin whose counts the profile publishes (a cell, a column's partition, a
    joined count, a key's partition) is walked over the values rows hold, which a
    reader knows. One whose counts it never publishes is walked over its whole
    domain, so the decision does not tell which of its values hold rows: each
    table's reasons (``RelationshipTable.reasons``), and each parent column a
    table reads, over *parent_domains*, which gives, by the column's label, the
    classes the parent's own published counts show it holds, NULL among them
    where the parent holds a NULL. *keys* labels each relationship's child key
    columns with :func:`child_label`, in the order of each row's key classes: a
    group's walk then skips a joined row with a NULL key, which the check refuses,
    and the walk across the left-out rows hands *structural* the key classes by
    label, and takes a column that keys two relationships as one column.

    *joins* gives each relationship's :class:`Join`, in the order of the call's
    relationships. A child's foreign key and the parent key it matches hold one
    value on every joined row, under every relationship to that parent: so a
    parent column that one relationship matches on is linked, as one column, to
    the tables that read it through another relationship to the same parent,
    where :func:`parent_label` names it by its parent alone. A call over several
    relationships needs them, and is refused without them. With them, *keys* may be
    left out: each relationship's key labels are its child key columns, in declared
    order.

    The first failing set, cells first, then each table's classes, the classes
    across the tables and the parent rows' classes, is named in the reason, and
    every table is withheld. Where nothing fails, every table's counts are
    rounded after the check, and a positive count that rounds to zero withholds
    them too. Anything the check cannot judge is refused with :class:`ValueError`.
    """
    if not is_int_at_least(minimum_cell, 1):
        raise ValueError(f"minimum_cell is a positive count, not {minimum_cell!r}")
    keys = _keys_of(joins, keys, relationships)
    _refuse_shapes(tables, relationships, unit_kinds, keys)
    if without_noise is not True:
        return _withheld(NOT_CHOSEN)
    domains = _parent_domains(tables, parent_domains)
    child_kind = next(
        (index for index, kind in enumerate(unit_kinds) if kind.relationship is None), None
    )
    parent_kind = {
        kind.relationship: index
        for index, kind in enumerate(unit_kinds)
        if kind.relationship is not None
    }
    cells = [[_Tally(len(unit_kinds)) for _ in range(table.cells)] for table in tables]
    groups = _linked(tables, _one_column(joins or ()))
    layouts = [_Layout(tables, members) for members in groups]
    group_classes: List[
        Dict[Tuple[Tuple[Status, ...], Tuple[bool, ...], Tuple[Hashable, ...]], _Tally]
    ] = [{} for _ in groups]
    across: Dict[
        Tuple[Tuple[bool, ...], Tuple[Tuple[Hashable, ...], ...], Tuple[str, ...]], _Tally
    ] = {}
    key_widths: Optional[Tuple[int, ...]] = None
    for number, row in enumerate(rows):
        _refuse_row(row, number, tables, relationships, unit_kinds, domains)
        widths = tuple(len(classes) for classes in row.keys)
        if key_widths is None:
            key_widths = widths
            if keys is not None and widths != tuple(len(labels) for labels in keys):
                raise ValueError(
                    f"child row {number} holds another number of key classes than its "
                    "relationships have key columns"
                )
        elif widths != key_widths:
            raise ValueError(
                f"child row {number} holds another number of key classes than child row 0"
            )
        joined = _applying(row.units, row.joins, child_kind, parent_kind)
        for position, table in enumerate(tables):
            status = row.statuses[position]
            if not isinstance(status, str):
                own = _applying(row.units, None, child_kind, parent_kind, table.relationship)
                cells[position][status].add(own, minimum_cell)
        for index, layout in enumerate(layouts):
            key = (
                tuple(row.statuses[member] for member in layout.members),
                row.joins,
                layout.classes(row, number),
            )
            tally = group_classes[index].get(key)
            if tally is None:
                tally = group_classes[index][key] = _Tally(len(unit_kinds))
            tally.add(joined, minimum_cell)
        pattern = tuple(status if isinstance(status, str) else _COUNTED for status in row.statuses)
        tally = across.get((row.joins, row.keys, pattern))
        if tally is None:
            tally = across[(row.joins, row.keys, pattern)] = _Tally(len(unit_kinds))
        tally.add(joined, minimum_cell)
    parent_classes = _parent_classes(parents, relationships, parent_kind, minimum_cell)

    for position, table in enumerate(tables):
        for index, tally in enumerate(cells[position]):
            failure = _failure(
                tally,
                _kinds_of(child_kind, parent_kind, (table.relationship,)),
                minimum_cell,
                zeros_disclosive,
            )
            if failure:
                return _withheld(f"table {table.key!r} cell {index} {failure}")
    for index, members in enumerate(groups):
        for (_, flags, _), tally in group_classes[index].items():
            failure = _failure(
                tally, _kinds_of(child_kind, parent_kind, _joined(flags)), minimum_cell, False
            )
            if failure:
                return _withheld(f"a class of {_named(tables, members)} {failure}")
    for (flags, _, _), tally in across.items():
        failure = _failure(
            tally, _kinds_of(child_kind, parent_kind, _joined(flags)), minimum_cell, False
        )
        if failure:
            return _withheld(f"a class across the tables {failure}")
    for (relationship, _, _), tally in parent_classes.items():
        kinds = (0,) if relationship in parent_kind else ()
        failure = _failure(tally, kinds, minimum_cell, False)
        if failure:
            return _withheld(f"a class of relationship {relationship}'s parent rows {failure}")
    if zeros_disclosive:
        for index, layout in enumerate(layouts):
            failure = _group_zero(layout, group_classes[index], tables, structural, keys, domains)
            if failure:
                return _withheld(f"a class of {_named(tables, layout.members)} {failure}")
        failure = _across_zero(across, groups, tables, structural, keys)
        if failure:
            return _withheld(failure)
        failure = _parent_zero(parent_classes)
        if failure:
            return _withheld(failure)

    rounded = tuple(tuple(round_count(tally.rows) for tally in counted) for counted in cells)
    for position, (table, counts) in enumerate(zip(tables, rounded, strict=True)):
        for index, (tally, count) in enumerate(zip(cells[position], counts, strict=True)):
            if tally.rows > 0 and count == 0:
                return _withheld(f"table {table.key!r} cell {index} rounds to zero")
    return RelationshipDecision(published=True, reason="", rounded=rounded)


def _column_key(table: RelationshipTable, label: str) -> object:
    """A column's key in a group: a child column is one column for every table, and
    a parent column is one column for the tables of one relationship, which read the
    same parent row."""
    return label if label.startswith("child:") else (table.relationship, label)


class _Layout:
    """One group's tables and columns, and where each table's facets land among them."""

    def __init__(self, tables: Sequence[RelationshipTable], members: Tuple[int, ...]) -> None:
        self.members = members
        self.tables = tables
        self.keys: List[object] = []
        self.places: List[List[int]] = []
        for member in members:
            table = tables[member]
            places = []
            for label in sorted(table.reads):
                key = _column_key(table, label)
                if key not in self.keys:
                    self.keys.append(key)
                places.append(self.keys.index(key))
            self.places.append(places)

    def classes(self, row: "ChildRow", number: int) -> Tuple[Hashable, ...]:
        """The row's class on each of the group's columns, the same from every table."""
        found: List[object] = [_UNSET] * len(self.keys)
        for member, places in zip(self.members, self.places, strict=True):
            for place, value in zip(places, row.facets[member], strict=True):
                if found[place] is _UNSET:
                    found[place] = value
                elif found[place] != value:
                    raise ValueError(f"child row {number} gives one column two classes")
        return tuple(found)


_UNSET = object()


def _joins_fit(
    tables: Sequence[RelationshipTable],
    members: Sequence[int],
    statuses: Sequence[Status],
    joins: Tuple[bool, ...],
) -> bool:
    """Whether a row could hold these statuses with these joins: a row that joins no
    parent is left out for that reason, and only such a row."""
    return all(
        (status == NO_PARENT) != joins[tables[member].relationship]
        for member, status in zip(members, statuses, strict=True)
    )


def _statuses_of(table: RelationshipTable) -> List[Status]:
    """Every status a row may hold in *table*: each cell, each declared reason, no parent.

    A cell's count is published, and a reason's never is, so a group's walk takes
    them all rather than the ones rows hold: which reasons hold rows would
    otherwise decide which classes are asked for, and the decision would tell it.
    """
    found: List[Status] = list(range(table.cells))
    found.extend(sorted(table.reasons))
    found.append(NO_PARENT)
    return found


def _group_zero(
    layout: _Layout,
    classes: Mapping[Tuple[Tuple[Status, ...], Tuple[bool, ...], Tuple[Hashable, ...]], "_Tally"],
    tables: Sequence[RelationshipTable],
    structural: Optional[Structural],
    keys: Optional[Sequence[Tuple[str, ...]]],
    domains: Mapping[str, FrozenSet[Hashable]],
) -> str:
    """Why a group has a class of no rows a reader could find, or ``""``."""
    held = set(classes)
    if not held:
        return ""
    statuses = [_statuses_of(tables[member]) for member in layout.members]
    # Each relationship's joined count is published on its own, so whether a row
    # joins it is a margin of its own: the joins walked are every combination of
    # the flags rows hold, not only the combinations some row holds.
    flags = _join_flags(key[1] for key in held)
    # A child column's margin is over every row, and its partition is published.
    # A parent column's classes over the joined rows are not (the parent's counts
    # count parents), so it is walked over its domain; a row that joins none holds
    # NULL there by construction, which is no class of the parent's values.
    joined_values: List[List[Hashable]] = []
    for j, key in enumerate(layout.keys):
        if isinstance(key, tuple):
            joined_values.append(sorted(domains[key[1]], key=repr))
        else:
            joined_values.append(sorted({held_key[2][j] for held_key in held}, key=repr))
    # A joined row's key is never NULL (the check refuses one), so where the group
    # reads a key column, the joined rows' NULL there is no class to ask for.
    key_places = [
        [place for place, key in enumerate(layout.keys) if keys is not None and key in labels]
        for labels in (keys or ())
    ]
    count = 1
    for values in statuses + flags + joined_values:
        count *= max(1, len(values))
    if count > _MOST_COMBINATIONS:
        return "has too many combinations of its margins to look for a class of no rows in"
    for joined in product(*flags):
        columns = [
            values if not isinstance(key, tuple) or joined[key[0]] else [None]
            for key, values in zip(layout.keys, joined_values, strict=True)
        ]
        for status in product(*statuses):
            if not _joins_fit(tables, layout.members, status, joined):
                continue
            for column in product(*columns):
                if (status, joined, column) in held:
                    continue
                if any(
                    joined[relationship] and column[place] is None
                    for relationship, places in enumerate(key_places)
                    for place in places
                ):
                    continue
                if structural is not None and structural(
                    layout.members, status, joined, dict(zip(layout.keys, column, strict=True))
                ):
                    continue
                return (
                    "holds no rows, though each of its margins holds some, "
                    "and zeros are disclosive"
                )
    return ""


def _across_zero(
    across: Mapping[
        Tuple[Tuple[bool, ...], Tuple[Tuple[Hashable, ...], ...], Tuple[str, ...]], "_Tally"
    ],
    groups: Sequence[Tuple[int, ...]],
    tables: Sequence[RelationshipTable],
    structural: Optional[Structural],
    keys: Optional[Sequence[Tuple[str, ...]]],
) -> str:
    """Why the tables' left-out rows cross in a class of no rows a reader could find.

    The margins are each group's left-out pattern, whether a row joins each
    relationship, and its class on each key column of each relationship: each
    is a margin of its own. A group's patterns are those its rows hold, which
    is every pattern its declarations allow once its own walk has passed, since
    that walk asks for every status a table declares. Every combination of
    them is walked, but for a joined row with a NULL key, which the check
    refuses, and for two classes of one key column under two relationships:
    three groups whose pairs all cross in rows can still leave a triple a
    reader pins empty, and one group still crosses the key classes of a
    relationship it has no table over. *structural* is asked of each, with
    every table, :data:`COUNTED` for a table that counts the row, and the key
    classes by label.
    """
    held = set(across)
    if not groups or not held:
        return ""
    patterns = [
        sorted({tuple(pattern[m] for m in members) for _, _, pattern in held}, key=repr)
        for members in groups
    ]
    flags = _join_flags(joins for joins, _, _ in held)
    # Every row holds as many key classes per relationship as the first (refused
    # otherwise), so each key column is one position of its relationship's tuple.
    widths = [len(classes) for classes in next(iter(held))[1]]
    key_values = [
        [sorted({keys_[r][i] for _, keys_, _ in held}, key=repr) for i in range(width)]
        for r, width in enumerate(widths)
    ]
    count = 1
    for values in patterns + flags + [v for per in key_values for v in per]:
        count *= len(values)
    if count > _MOST_COMBINATIONS:
        return (
            "the tables' left-out rows have too many combinations of their margins "
            "to look for a class of no rows in"
        )
    width = len(tables)
    every = tuple(range(width))
    for joins in product(*flags):
        # A row that joins a relationship holds no NULL in its key.
        choices = [
            [[value for value in values if not (joins[r] and value is None)] for values in per]
            for r, per in enumerate(key_values)
        ]
        for key_classes in product(*(product(*per) for per in choices)):
            by_label = _by_label(key_classes, keys)
            if by_label is None:
                continue  # one key column, two classes
            for parts in product(*patterns):
                if not all(
                    _joins_fit(tables, members, part, joins)
                    for members, part in zip(groups, parts, strict=True)
                ):
                    continue
                pattern: List[str] = [""] * width
                for members, part in zip(groups, parts, strict=True):
                    for member, status in zip(members, part, strict=True):
                        pattern[member] = status
                if (joins, key_classes, tuple(pattern)) in held:
                    continue
                if structural is not None and structural(every, tuple(pattern), joins, by_label):
                    continue
                return (
                    "the tables' left-out rows cross in a class of no rows, though "
                    "each of its margins holds some, and zeros are disclosive"
                )
    return ""


def _by_label(
    key_classes: Tuple[Tuple[Hashable, ...], ...], keys: Optional[Sequence[Tuple[str, ...]]]
) -> Optional[Dict[object, Hashable]]:
    """The key classes by their columns' labels, or ``None`` where one column holds two."""
    found: Dict[object, Hashable] = {}
    if keys is None:
        return found
    for labels, classes in zip(keys, key_classes, strict=True):
        for label, value in zip(labels, classes, strict=True):
            if label in found and found[label] != value:
                return None
            found[label] = value
    return found


def _join_flags(joins: Iterable[Tuple[bool, ...]]) -> List[List[bool]]:
    """Per relationship, whether a row joins it, over the rows: each a margin of its own."""
    seen: List[Set[bool]] = []
    for vector in joins:
        if not seen:
            seen = [set() for _ in vector]
        for relationship, joined in enumerate(vector):
            seen[relationship].add(joined)
    return [sorted(values) for values in seen]


def _parent_zero(parent_classes: Mapping[Tuple[int, bool, Hashable], "_Tally"]) -> str:
    """Why a relationship's parent rows have a class of no rows a reader could find."""
    by_relationship: Dict[int, Set[Tuple[bool, Hashable]]] = {}
    for relationship, has_child, facets in parent_classes:
        by_relationship.setdefault(relationship, set()).add((has_child, facets))
    for relationship, held in by_relationship.items():
        children = sorted({key[0] for key in held})
        widths = {len(key[1]) for key in held}  # type: ignore[arg-type]
        if len(widths) != 1:
            raise ValueError("a relationship's parent rows hold facets of different lengths")
        (width,) = widths
        columns = [
            sorted({key[1][j] for key in held}, key=repr)  # type: ignore[index]
            for j in range(width)
        ]
        count = len(children)
        for values in columns:
            count *= len(values)
        if count > _MOST_COMBINATIONS:
            return (
                f"relationship {relationship}'s parent rows have too many combinations of "
                "their margins to look for a class of no rows in"
            )
        for has_child in children:
            for column in product(*columns):
                if (has_child, tuple(column)) not in held:
                    return (
                        f"a class of relationship {relationship}'s parent rows holds no rows, "
                        "though each of its margins holds some, and zeros are disclosive"
                    )
    return ""


def _keys_of(
    joins: Optional[Sequence[Join]],
    keys: Optional[Sequence[Tuple[str, ...]]],
    relationships: int,
) -> Optional[Sequence[Tuple[str, ...]]]:
    """The key labels of each relationship: as given, or each join's child key columns.

    A call over several relationships needs their joins: without them the check cannot tell
    whether two of them reach one parent, and so whether two labels name one column.
    """
    if joins is None:
        if relationships > 1:
            raise ValueError(
                "a call over several relationships needs each relationship's join, so that a "
                "parent column read through two of them is one column"
            )
        return keys
    if len(joins) != relationships or not all(isinstance(join, Join) for join in joins):
        raise ValueError("the joins are one Join per relationship of the call")
    found = tuple(tuple(child_label(child) for child, _ in join.keys) for join in joins)
    if keys is not None and tuple(tuple(labels) for labels in keys) != found:
        raise ValueError("the key labels are not the child key columns of the joins")
    return found


def _one_column(joins: Sequence[Join]) -> Callable[[str], str]:
    """Each label's column: the labels that hold one value on a row that joins, under every join.

    A join's child key column and the parent key it matches are one column, so every join to a
    parent ties its key's child label to the parent's own label of that key, ``parent:P:c``, the
    one :func:`parent_label` gives the column read through another join to the same parent.
    """
    parent: Dict[str, str] = {}

    def find(label: str) -> str:
        root = label
        while parent.get(root, root) != root:
            root = parent[root]
        while label != root:
            parent[label], label = root, parent.get(label, label)
        return root

    for join in joins:
        for child_column, parent_column in join.keys:
            first, second = find(child_label(child_column)), find(
                f"parent:{join.to}:{parent_column}"
            )
            if first != second:
                parent[max(first, second)] = min(first, second)
    return find


def _linked(
    tables: Sequence[RelationshipTable], same: Callable[[str], str] = lambda label: label
) -> List[Tuple[int, ...]]:
    """The groups of tables a chain of common columns joins, each in table order.

    Two tables are linked when they read one column, *same* naming each label's column.
    """
    group = list(range(len(tables)))

    def root(position: int) -> int:
        while group[position] != position:
            group[position] = group[group[position]]
            position = group[position]
        return position

    first_reader: Dict[str, int] = {}
    for position, table in enumerate(tables):
        for column in sorted(same(label) for label in table.reads):
            if column in first_reader:
                group[root(position)] = root(first_reader[column])
            else:
                first_reader[column] = position
    members: Dict[int, List[int]] = {}
    for position in range(len(tables)):
        members.setdefault(root(position), []).append(position)
    return [tuple(found) for found in members.values()]


def _named(tables: Sequence[RelationshipTable], members: Sequence[int]) -> str:
    """The tables of one group, in words."""
    if len(members) == 1:
        return f"table {tables[members[0]].key!r}"
    return (
        "the tables "
        + ", ".join(repr(tables[m].key) for m in members)
        + ", which read a common column"
    )


def _withheld(reason: str) -> RelationshipDecision:
    """The decision for a call one of whose sets failed: nothing is written."""
    return RelationshipDecision(published=False, reason=reason, rounded=())


def _joined(joins: Tuple[bool, ...]) -> Tuple[int, ...]:
    """The relationships a set's rows all join."""
    return tuple(index for index, joined in enumerate(joins) if joined)


def _kinds_of(
    child_kind: Optional[int], parent_kind: Dict[int, int], relationships: Sequence[int]
) -> Tuple[int, ...]:
    """The unit kinds that apply to every row of a set whose rows join *relationships*."""
    kinds = [] if child_kind is None else [child_kind]
    kinds.extend(parent_kind[r] for r in relationships if r in parent_kind)
    return tuple(kinds)


def _applying(
    units: Tuple[Optional[Hashable], ...],
    joins: Optional[Tuple[bool, ...]],
    child_kind: Optional[int],
    parent_kind: Dict[int, int],
    only: Optional[int] = None,
) -> Tuple[Optional[Hashable], ...]:
    """*units* with the kinds that do not apply to the set it is added to blanked.

    With *only*, the set is one table's cell: the child's kind and that table's
    relationship's parent's apply. Otherwise the set holds rows that join
    exactly *joins*, and every kind of a relationship they join applies.
    """
    kept: List[Optional[Hashable]] = [None] * len(units)
    if child_kind is not None:
        kept[child_kind] = units[child_kind]
    for relationship, index in parent_kind.items():
        applies = relationship == only if joins is None else joins[relationship]
        if applies:
            kept[index] = units[index]
    return tuple(kept)


def _failure(tally: _Tally, kinds: Sequence[int], minimum_cell: int, zeros_disclosive: bool) -> str:
    """Why a set may not stay as it is, in words and without a count, or ``""``."""
    if tally.rows == 0:
        return "holds no rows, and zeros are disclosive" if zeros_disclosive else ""
    if tally.rows < minimum_cell:
        return "holds too few rows"
    if any(len(tally.units[kind]) < minimum_cell for kind in kinds):
        return "holds too few units"
    return ""


def _parent_classes(
    parents: Iterable[ParentRow],
    relationships: int,
    parent_kind: Dict[int, int],
    minimum_cell: int,
) -> Dict[Tuple[int, bool, Hashable], _Tally]:
    """The parent rows' classes: by relationship, by whether a child joins them, by their facets."""
    classes: Dict[Tuple[int, bool, Hashable], _Tally] = {}
    for number, parent in enumerate(parents):
        where = f"parent row {number}"
        if not is_int_at_least(parent.relationship, 0) or parent.relationship >= relationships:
            raise ValueError(f"{where} names no relationship of the call")
        if not isinstance(parent.has_child, bool):
            raise ValueError(f"{where} says whether a child joins it with something not a bool")
        if not isinstance(parent.facets, tuple):
            raise ValueError(f"{where}'s facets are not a tuple, one class per parent column")
        _require_hashable(parent.facets, f"{where}'s facets")
        if parent.unit is not None:
            _require_hashable(parent.unit, f"{where}'s unit")
            if parent.relationship not in parent_kind:
                raise ValueError(f"{where} holds a unit of a parent the call counts no units of")
        key = (parent.relationship, parent.has_child, parent.facets)
        tally = classes.get(key)
        if tally is None:
            tally = classes[key] = _Tally(1)
        tally.add((parent.unit,), minimum_cell)
    return classes


def _refuse_shapes(
    tables: Sequence[RelationshipTable],
    relationships: int,
    unit_kinds: Sequence[UnitKind],
    keys: Optional[Sequence[Tuple[str, ...]]],
) -> None:
    """Refuse a call whose tables, unit kinds or key labels are malformed, naming them."""
    if not is_int_at_least(relationships, 1):
        raise ValueError("a call checks at least one relationship")
    if not tables:
        raise ValueError("a call with no table has nothing to check")
    seen: Set[str] = set()
    for table in tables:
        if not isinstance(table.key, str) or not table.key:
            raise ValueError("a table's key is a non-empty string")
        if table.key in seen:
            raise ValueError(f"two tables of the call share the key {table.key!r}")
        seen.add(table.key)
        if not is_int_at_least(table.relationship, 0) or table.relationship >= relationships:
            raise ValueError(f"table {table.key!r} names no relationship of the call")
        if not is_int_at_least(table.cells, 1):
            raise ValueError(f"table {table.key!r} has no cell")
        if not isinstance(table.reads, frozenset) or not all(
            isinstance(column, str) and column for column in table.reads
        ):
            raise ValueError(f"table {table.key!r} names the columns it reads as non-empty strings")
        if not isinstance(table.reasons, frozenset) or not table.reasons <= _DECLARABLE:
            raise ValueError(
                f"table {table.key!r} declares a reason that is not one a table may leave a "
                "joined row out for"
            )
    if keys is not None:
        if len(keys) != relationships or not all(
            isinstance(labels, tuple)
            and labels
            and all(isinstance(label, str) and label.startswith("child:") for label in labels)
            for labels in keys
        ):
            raise ValueError(
                "the key labels are a tuple of child labels per relationship of the call"
            )
    kinds: Set[Optional[int]] = set()
    for kind in unit_kinds:
        if kind.relationship is not None and (
            not is_int_at_least(kind.relationship, 0) or kind.relationship >= relationships
        ):
            raise ValueError("a unit kind names no relationship of the call")
        if kind.relationship in kinds:
            raise ValueError("the call counts one unit kind twice")
        kinds.add(kind.relationship)


def _parent_domains(
    tables: Sequence[RelationshipTable], given: Optional[Mapping[str, Iterable[Hashable]]]
) -> Dict[str, FrozenSet[Hashable]]:
    """Each parent column's domain, by label, refusing a parent column read with none.

    A parent column's classes over the joined rows are never published (the
    parent's counts count parents), so a group's walk takes its domain, and a call
    that reads one without it cannot be judged.
    """
    found: Dict[str, FrozenSet[Hashable]] = {}
    for table in tables:
        for label in sorted(table.reads):
            if label.startswith("child:") or label in found:
                continue
            if given is None or label not in given:
                raise ValueError(
                    f"table {table.key!r} reads a parent column whose classes the call is not "
                    "given"
                )
            domain = frozenset(given[label])
            _require_hashable(domain, f"parent column {label!r}'s classes")
            if not domain:
                raise ValueError(f"parent column {label!r} is given no class")
            found[label] = domain
    return found


def _refuse_row(
    row: ChildRow,
    number: int,
    tables: Sequence[RelationshipTable],
    relationships: int,
    unit_kinds: Sequence[UnitKind],
    domains: Mapping[str, FrozenSet[Hashable]],
) -> None:
    """Refuse a row whose facts do not fit the call, naming the row and never a value."""
    where = f"child row {number}"
    if len(row.joins) != relationships or not all(isinstance(j, bool) for j in row.joins):
        raise ValueError(f"{where} does not say, for each relationship, whether it joins")
    if len(row.statuses) != len(tables) or len(row.facets) != len(tables):
        raise ValueError(f"{where} does not hold one status and one facet per table")
    for position, table in enumerate(tables):
        status = row.statuses[position]
        joined = row.joins[table.relationship]
        if isinstance(status, str):
            if status not in REASONS:
                raise ValueError(f"{where} is left out of table {table.key!r} for no known reason")
            if (status == NO_PARENT) == joined:
                raise ValueError(
                    f"{where} is left out of table {table.key!r} for a reason that does not "
                    "fit whether it joins a parent"
                )
            if status != NO_PARENT and status not in table.reasons:
                raise ValueError(
                    f"{where} is left out of table {table.key!r} for a reason it does not declare"
                )
        elif not is_int_at_least(status, 0) or status >= table.cells:
            raise ValueError(f"{where} is counted in no cell of table {table.key!r}")
        elif not joined:
            raise ValueError(f"{where} joins no parent and is counted in table {table.key!r}")
        facets = row.facets[position]
        if not isinstance(facets, tuple) or len(facets) != len(table.reads):
            raise ValueError(
                f"{where}'s facets for table {table.key!r} are not one class per column it reads"
            )
        _require_hashable(facets, f"{where}'s facet for table {table.key!r}")
        if not joined and any(
            value is not None
            for label, value in zip(sorted(table.reads), facets, strict=True)
            if not label.startswith("child:")
        ):
            raise ValueError(
                f"{where} joins no parent and holds a parent column of table {table.key!r}"
            )
        if joined and any(
            value not in domains[label]
            for label, value in zip(sorted(table.reads), facets, strict=True)
            if not label.startswith("child:")
        ):
            raise ValueError(
                f"{where} holds a class of a parent column of table {table.key!r} outside the "
                "classes the call is given"
            )
    if len(row.keys) != relationships or not all(
        isinstance(classes, tuple) and classes for classes in row.keys
    ):
        raise ValueError(f"{where} does not hold its key classes, a tuple per relationship")
    _require_hashable(row.keys, f"{where}'s key classes")
    for relationship, classes in enumerate(row.keys):
        if row.joins[relationship] and any(value is None for value in classes):
            raise ValueError(f"{where} joins a parent through a NULL key")
    if len(row.units) != len(unit_kinds):
        raise ValueError(f"{where} does not hold one unit per unit kind")
    for kind, unit in zip(unit_kinds, row.units, strict=True):
        if unit is None:
            continue
        _require_hashable(unit, f"{where}'s unit")
        if kind.relationship is not None and not row.joins[kind.relationship]:
            raise ValueError(f"{where} holds a unit of a parent it does not join")


def _require_hashable(value: object, what: str) -> None:
    """Refuse *value* when it cannot key a set, naming *what* and never the value."""
    try:
        hash(value)
    except TypeError:
        raise ValueError(f"{what} is not hashable") from None
