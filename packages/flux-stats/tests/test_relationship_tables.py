# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""ADR 0011's rule for a child table's joined-row tables, over all its relationships at once."""

from __future__ import annotations

import functools
import inspect
import itertools
import random
import textwrap
from dataclasses import dataclass, replace
from fractions import Fraction
from math import lcm
from typing import (
    Callable,
    Dict,
    FrozenSet,
    Hashable,
    Iterable,
    Iterator,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
)

import pytest

from flux_stats import relationship_tables
from flux_stats.relationship_tables import (
    ABOVE,
    BELOW,
    CHILD_NULL,
    COUNTED,
    NO_PARENT,
    NOT_CHOSEN,
    NOT_COVERED,
    PARENT_NULL,
    REASONS,
    ChildRow,
    Join,
    ParentRow,
    RelationshipDecision,
    RelationshipTable,
    UnitKind,
    check_relationships,
    child_label,
    nested_joins,
    parent_label,
)

pytestmark = pytest.mark.unit

MINIMUM = 10


def _round(count: int, base: int = 5) -> int:
    """A count to the nearest multiple of *base*, a tie to the even one (ACRO's rounding)."""
    quotient, remainder = divmod(count, base)
    if 2 * remainder > base or (2 * remainder == base and quotient % 2 == 1):
        quotient += 1
    return quotient * base


#: A rule with no `when` leaves a joined row out for no reason of its own; an
#: expression may for each of its own.
NO_REASON: FrozenSet[str] = frozenset()
EXPRESSION_REASONS = frozenset({CHILD_NULL, PARENT_NULL, BELOW, ABOVE})
RULE = RelationshipTable("sale/rule:customer_of_sale", 0, 2, reasons=NO_REASON)
EXPRESSION = RelationshipTable("sale/expression:0", 0, 3, reasons=EXPRESSION_REASONS)
#: The same tables, reading one child column each.
OWN_RULE = RelationshipTable(RULE.key, 0, 2, frozenset({"child:own"}), NO_REASON)
OWN_EXPRESSION = RelationshipTable(EXPRESSION.key, 0, 3, frozenset({"child:x"}), EXPRESSION_REASONS)
#: A rule with a `when`, which leaves the rows it does not cover out.
WHEN_RULE = RelationshipTable(RULE.key, 0, 2, reasons=frozenset({NOT_COVERED}))


def _check(
    tables: Sequence[RelationshipTable],
    rows: Sequence[ChildRow],
    *,
    relationships: int = 1,
    zeros: bool = False,
    minimum: int = MINIMUM,
    rounding: Callable[[int], int] = _round,
    kinds: Sequence[UnitKind] = (),
    parents: Sequence[ParentRow] = (),
    structural: Optional[Callable[..., bool]] = None,
    keys: Optional[Sequence[Tuple[str, ...]]] = None,
    domains: Optional[Mapping[str, Sequence[Hashable]]] = None,
    joins: Optional[Sequence[Join]] = None,
) -> RelationshipDecision:
    if joins is None and relationships > 1:
        # Each relationship to a parent of its own, on the key columns the rows hold: no two
        # of them reach one parent, so no column is read through two.
        labels = keys or tuple((child_label(f"key{r}"),) for r in range(relationships))
        joins = [
            Join(f"parent{r}", tuple((name[len("child:") :],) * 2 for name in names))
            for r, names in enumerate(labels)
        ]
    return check_relationships(
        tables,
        rows,
        relationships=relationships,
        minimum_cell=minimum,
        zeros_disclosive=zeros,
        round_count=rounding,
        unit_kinds=kinds,
        parents=parents,
        structural=structural,
        keys=keys,
        parent_domains=domains,
        without_noise=True,
        joins=joins,
    )


def _alike(
    count: int,
    statuses: Sequence[object],
    *,
    joins: Tuple[bool, ...] = (True,),
    facets: Optional[Sequence[Hashable]] = None,
    unit: Optional[Callable[[int], Tuple[Optional[Hashable], ...]]] = None,
    keys: Optional[Tuple[Tuple[Hashable, ...], ...]] = None,
) -> List[ChildRow]:
    """*count* child rows with one status per table, and their units from *unit* by position."""
    return [
        ChildRow(
            joins=joins,
            statuses=tuple(statuses),  # type: ignore[arg-type]
            facets=tuple(facets) if facets is not None else tuple(() for _ in statuses),
            units=unit(index) if unit is not None else (),
            keys=keys if keys is not None else tuple(("known",) for _ in joins),
        )
        for index in range(count)
    ]


# ---------------------------------------------------------------------------
# The rule, one set at a time
# ---------------------------------------------------------------------------


def test_a_call_whose_every_cell_and_class_is_large_is_published_rounded() -> None:
    rows = _alike(40, (0,)) + _alike(12, (1,))
    decision = _check([RULE], rows)
    assert decision == RelationshipDecision(published=True, reason="", rounded=((40, 10),))


def test_by_default_nothing_is_published_without_the_owner_s_choice() -> None:
    """Counts released without noise leave only by the owner's explicit choice, never by default."""
    rows = _alike(40, (0,)) + _alike(12, (1,))
    for decision in (
        check_relationships(
            [RULE],
            rows,
            relationships=1,
            minimum_cell=MINIMUM,
            zeros_disclosive=False,
            round_count=_round,
        ),
        check_relationships(
            [RULE],
            rows,
            relationships=1,
            minimum_cell=MINIMUM,
            zeros_disclosive=False,
            round_count=_round,
            without_noise=False,
        ),
    ):
        assert decision == RelationshipDecision(published=False, reason=NOT_CHOSEN, rounded=())
    assert _check([RULE], rows).published, "the same call publishes once the choice is stated"


def test_a_cell_of_9_rows_fails_though_it_rounds_to_the_threshold() -> None:
    assert _round(9) == MINIMUM
    decision = _check([RULE], _alike(9, (0,)) + _alike(30, (1,)))
    assert not decision.published
    assert decision.reason == f"table {RULE.key!r} cell 0 holds too few rows"


def test_a_cell_of_no_rows_fails_only_where_zeros_are_disclosive() -> None:
    rows = _alike(30, (1,))
    assert _check([RULE], rows).published
    decision = _check([RULE], rows, zeros=True)
    assert decision.reason == f"table {RULE.key!r} cell 0 holds no rows, and zeros are disclosive"


def test_a_null_count_that_splits_a_cell_withholds_the_call() -> None:
    # The copy rule's violating cell holds 27 rows whose own column is NULL and 3
    # that name another value. The column's null count, published as every
    # column's is, takes the 27 away and leaves the 3.
    null, value = (None,), ("known",)
    rows = (
        _alike(27, (0,), facets=(null,))
        + _alike(3, (0,), facets=(value,))
        + _alike(200, (1,), facets=(value,))
    )
    decision = _check([OWN_RULE], rows)
    assert not decision.published
    assert decision.reason == f"a class of table {RULE.key!r} holds too few rows"


def test_rows_left_out_for_one_reason_are_a_class_apart_from_those_left_out_for_another() -> None:
    # Population A of the review: 40 rows out for a NULL child operand, 3 below the
    # bins. The child column's null count gives the 40 back, and so the 3.
    rows = (
        _alike(40, (1, CHILD_NULL), facets=((), (None,)))
        + _alike(3, (1, BELOW), facets=((), ("known",)))
        + _alike(457, (1, 0), facets=((), ("known",)))
        + _alike(30, (0, 1), facets=((), ("known",)))
        + _alike(30, (0, 2), facets=((), ("known",)))
    )
    decision = _check([RULE, OWN_EXPRESSION], rows)
    assert not decision.published
    assert decision.reason == f"a class of table {EXPRESSION.key!r} holds too few rows"


def test_rows_that_join_no_parent_are_a_class_of_their_own() -> None:
    # Population C of the review: the statistics over children per parent give the
    # joined count, and the row count less it gives the 3 rows that join none.
    table = RelationshipTable("sale/expression:0", 0, 2)
    rows = (
        _alike(3, (NO_PARENT,), joins=(False,))
        + _alike(17, (BELOW,))
        + _alike(50, (0,))
        + _alike(50, (1,))
    )
    decision = _check([table], rows)
    assert not decision.published
    assert decision.reason == f"a class of table {table.key!r} holds too few rows"


def test_one_rule_over_two_relationships_is_withheld_where_their_joined_rows_part() -> None:
    # Population B of the review: the rule counted over two relationships' joined
    # rows, which differ by the 15 rows that join only the first, 3 of which
    # violate it. Both tables in one call make those 3 a class.
    first = RelationshipTable("first/rule:r", 0, 2)
    second = RelationshipTable("second/rule:r", 1, 2)
    rows = (
        _alike(3, (0, NO_PARENT), joins=(True, False))
        + _alike(12, (1, NO_PARENT), joins=(True, False))
        + _alike(47, (0, 0), joins=(True, True))
        + _alike(138, (1, 1), joins=(True, True))
    )
    decision = _check([first, second], rows, relationships=2)
    assert not decision.published
    assert decision.reason == f"a class of table {first.key!r} holds too few rows"


def test_rows_left_out_of_two_tables_together_are_a_class() -> None:
    # Each table leaves out 24 rows, which each table's total gives back. Four
    # rows are out of both: what their left-out rows share.
    rows = (
        _alike(4, (NOT_COVERED, CHILD_NULL))
        + _alike(20, (NOT_COVERED, 0))
        + _alike(20, (0, CHILD_NULL))
        + _alike(100, (1, 1))
        + _alike(100, (0, 2))
    )
    decision = _check([WHEN_RULE, EXPRESSION], rows)
    assert not decision.published
    assert decision.reason == "a class across the tables holds too few rows"


def test_parent_rows_that_one_child_each_can_be_matched_to_are_classes() -> None:
    # One child per parent: the parent's own row count, less the joined rows,
    # gives the parents that no child joins.
    rows = _alike(40, (0,)) + _alike(40, (1,))
    parents = [ParentRow(0, True, ()) for _ in range(80)] + [ParentRow(0, False, ())] * 3
    decision = _check([RULE], rows, parents=parents)
    assert not decision.published
    assert decision.reason == "a class of relationship 0's parent rows holds too few rows"
    assert _check([RULE], rows, parents=[ParentRow(0, True, ())] * 80).published


def test_two_joins_to_one_parent_on_different_keys_read_one_column() -> None:
    # A population where orders join customers by id and by email. A rule on
    # the customer's age through each join reads one value, so the cells of the
    # two tables differ by the 5 rows aged from 30 to 39.
    by_id = Join("customers", (("customer_id", "customer_id"),))
    by_email = Join("customers", (("email", "email"),))
    assert nested_joins([by_id, by_email]) == frozenset()
    assert parent_label(by_id, "age") == parent_label(by_email, "age")
    under_30 = RelationshipTable(
        "by_id/rule:under_30", 0, 2, frozenset({parent_label(by_id, "age")}), NO_REASON
    )
    under_40 = RelationshipTable(
        "by_email/rule:under_40", 1, 2, frozenset({parent_label(by_email, "age")}), NO_REASON
    )
    rows = (
        _alike(20, (1, 1), joins=(True, True), facets=(("known",), ("known",)))
        + _alike(5, (0, 1), joins=(True, True), facets=(("known",), ("known",)))
        + _alike(20, (0, 0), joins=(True, True), facets=(("known",), ("known",)))
    )
    decision = _check(
        [under_30, under_40],
        rows,
        relationships=2,
        zeros=True,
        domains={parent_label(by_id, "age"): ["known"]},
        joins=[by_id, by_email],
    )
    assert not decision.published
    assert "which read a common column" in decision.reason


def test_a_parent_key_read_through_another_join_to_its_parent_is_one_column() -> None:
    # Orders join customers by account number and by id. One rule reads the customer's
    # account number through the join on it, where it is the order's own key column; the
    # other reads it through the join on the id, as any column of the parent. Wherever both
    # join they read one value, so the two tables are one group, and the orders between the
    # two limits are a class of their own: 3 of them fail, and none, where zeros are
    # disclosive, fails too.
    by_account = Join("customers", (("account_no", "account_no"),))
    by_id = Join("customers", (("customer_id", "customer_id"),))
    assert nested_joins([by_account, by_id]) == frozenset()
    under_10 = RelationshipTable(
        "by_account/rule:under_10",
        0,
        2,
        frozenset({parent_label(by_account, "account_no")}),
        NO_REASON,
    )
    under_15 = RelationshipTable(
        "by_id/rule:under_15", 1, 2, frozenset({parent_label(by_id, "account_no")}), NO_REASON
    )
    domains = {parent_label(by_id, "account_no"): ["known"]}
    known = (("known",), ("known",))

    def rows(between: int) -> List[ChildRow]:
        return (
            _alike(40, (1, 1), joins=(True, True), facets=known)
            + _alike(between, (0, 1), joins=(True, True), facets=known)
            + _alike(40, (0, 0), joins=(True, True), facets=known)
        )

    def decide(between: int, zeros: bool) -> RelationshipDecision:
        return _check(
            [under_10, under_15],
            rows(between),
            relationships=2,
            zeros=zeros,
            rounding=lambda n: n,
            domains=domains,
            joins=[by_account, by_id],
        )

    for between, zeros in ((3, False), (3, True), (0, True)):
        decision = decide(between, zeros)
        assert not decision.published, (between, zeros)
        assert "which read a common column" in decision.reason
    assert decide(15, False).published


def test_a_call_over_several_relationships_without_their_joins_is_refused() -> None:
    first = RelationshipTable("first/rule:r", 0, 2)
    second = RelationshipTable("second/rule:r", 1, 2)
    rows = _alike(30, (0, 0), joins=(True, True)) + _alike(30, (1, 1), joins=(True, True))
    with pytest.raises(ValueError, match="needs each relationship's join"):
        check_relationships(
            [first, second],
            rows,
            relationships=2,
            minimum_cell=MINIMUM,
            zeros_disclosive=False,
            round_count=_round,
            without_noise=True,
        )


def test_the_joins_give_the_key_labels_and_must_agree_with_them() -> None:
    by_id = Join("customers", (("customer_id", "customer_id"),))
    rows = _alike(30, (0,), facets=((),)) + _alike(30, (1,), facets=((),))
    assert _check([RULE], rows, joins=[by_id]).published
    with pytest.raises(ValueError, match="the key labels are not the child key columns"):
        _check([RULE], rows, joins=[by_id], keys=((child_label("other"),),))
    with pytest.raises(ValueError, match="one Join per relationship"):
        _check([RULE], rows, joins=[by_id, by_id])


@pytest.mark.parametrize("breaking_low", range(16))
def test_a_class_a_reader_could_pin_empty_withholds_where_zeros_are_disclosive(
    breaking_low: int,
) -> None:
    # A second population: the rule `amount <= parent.limit` over the
    # amount's two cells. Before this rule only the split that empties two pairs
    # published, and so showed that every low order broke its limit.
    table = RelationshipTable(
        "orders/rule:within_limit",
        0,
        2,
        frozenset({"child:amount", "parent:customers:limit"}),
        NO_REASON,
    )
    pairs = {
        (0, "low"): breaking_low,
        (1, "low"): 15 - breaking_low,
        (0, "high"): 15 - breaking_low,
        (1, "high"): 5 + breaking_low,
    }
    rows = [
        row
        for (verdict, cell), count in pairs.items()
        for row in _alike(count, (verdict,), facets=((cell, "known"),))
    ]
    domains = {"parent:customers:limit": ["known"]}
    assert not _check([table], rows, zeros=True, domains=domains).published


def test_a_class_the_declarations_rule_out_is_not_a_zero() -> None:
    # A rule whose verdict is settled by the cell: high orders always break it.
    # The pair (holds, high) holds no rows, and the profiler says no row can.
    table = RelationshipTable("orders/rule:low_only", 0, 2, frozenset({"child:amount"}), NO_REASON)
    rows = (
        _alike(30, (1,), facets=(("low",),))
        + _alike(20, (0,), facets=(("high",),))
        + _alike(15, (0,), facets=(("low",),))
    )
    assert not _check([table], rows, zeros=True).published

    def ruled_out(members: Tuple[int, ...], statuses: Tuple[object, ...], joins, columns) -> bool:  # type: ignore[no-untyped-def]
        return statuses == (1,) and columns == {"child:amount": "high"}

    assert check_relationships(
        [table],
        rows,
        relationships=1,
        minimum_cell=MINIMUM,
        zeros_disclosive=True,
        round_count=_round,
        structural=ruled_out,
        without_noise=True,
    ).published
    assert _check([table], rows, zeros=False).published


def test_rows_that_join_no_parent_give_no_parent_column_a_margin() -> None:
    # Twelve rows join no parent, so they hold NULL for the parent's price by
    # construction; no joined row's price is NULL. That NULL is no class of the
    # parent's values, so "a joined row with a NULL price" is no class to miss.
    table = RelationshipTable(
        "sale/rule:under_price", 0, 2, frozenset({"parent:sales:price"}), NO_REASON
    )
    rows = (
        _alike(12, (NO_PARENT,), joins=(False,), facets=((None,),))
        + _alike(30, (0,), facets=(("known",),))
        + _alike(30, (1,), facets=(("known",),))
    )
    assert _check([table], rows, zeros=True, domains={"parent:sales:price": ["known"]}).published


def test_two_groups_that_cross_in_no_rows_withhold_where_zeros_are_disclosive() -> None:
    # Each table leaves out some rows, but none of the same row: the reader who
    # knows each pair is empty or large can pin that.
    covered = frozenset({NOT_COVERED})
    first = RelationshipTable("sale/rule:a", 0, 2, frozenset({"child:a"}), covered)
    second = RelationshipTable("sale/rule:b", 0, 2, frozenset({"child:b"}), covered)
    rows = (
        _alike(20, (NOT_COVERED, 1), facets=((None,), ("k",)))
        + _alike(20, (1, NOT_COVERED), facets=(("k",), (None,)))
        + _alike(50, (1, 1), facets=(("k",), ("k",)))
        + _alike(50, (0, 0), facets=(("k",), ("k",)))
    )

    def ruled_out(members, statuses, joins, columns) -> bool:  # type: ignore[no-untyped-def]
        # `when: column IS NOT NULL`: a NULL column leaves the row uncovered, and
        # only a NULL one does. The walk across the tables asks of both tables
        # and holds none of their columns.
        if len(members) != 1:
            return False
        (value,) = columns.values()
        return (statuses[0] == NOT_COVERED) != (value is None)

    decision = check_relationships(
        [first, second],
        rows,
        relationships=1,
        minimum_cell=MINIMUM,
        zeros_disclosive=True,
        round_count=_round,
        structural=ruled_out,
        without_noise=True,
    )
    assert not decision.published
    assert decision.reason.startswith("the tables' left-out rows cross in a class of no rows")


def test_three_groups_whose_pairs_all_cross_can_still_leave_a_triple_empty() -> None:
    # The fifth review's population: three rules, each a `when` over its own
    # column with no partition. Every pair of their left-out patterns holds rows,
    # but a reader with the row count and the tables' totals pins two triples.
    tables = [
        RelationshipTable(
            f"sale/rule:{i}", 0, 2, frozenset({f"child:w{i}"}), frozenset({NOT_COVERED})
        )
        for i in range(3)
    ]
    classes = {(0, 0, 1): 11, (0, 1, 0): 10, (1, 0, 0): 10, (1, 1, 1): 12}
    rows = [
        ChildRow(
            (True,),
            tuple(NOT_COVERED if bit else (j % 2) for bit in pattern),  # type: ignore[arg-type]
            (("known",),) * 3,
            (("known",),),
        )
        for pattern, count in classes.items()
        for j in range(count)
    ]
    decision = _check(tables, rows, zeros=True, rounding=lambda n: n)
    assert not decision.published
    assert decision.reason.startswith("the tables' left-out rows cross in a class of no rows")
    assert _check(tables, rows, zeros=False, rounding=lambda n: n).published


def _joins_world(cells: Mapping[Tuple[int, int], int]) -> RelationshipDecision:
    """One one-bin table on each of two relationships, each reading its own key.

    Cell ``(i, j)`` holds the rows that join the first relationship where ``i``
    is 1 and the second where ``j`` is 1. A reader holds the row count and each
    relationship's joined count: the table's sums.
    """
    first = RelationshipTable("sale/expression:0", 0, 1, frozenset({child_label("k0")}), NO_REASON)
    second = RelationshipTable(
        "customer/expression:0", 1, 1, frozenset({child_label("k1")}), NO_REASON
    )
    rows: List[ChildRow] = []
    for (i, j), count in cells.items():
        rows += _alike(
            count,
            (0 if i else NO_PARENT, 0 if j else NO_PARENT),
            joins=(bool(i), bool(j)),
            facets=(("x",), ("y",)),
            keys=(("x",), ("y",)),
        )
    return _check(
        [first, second],
        rows,
        relationships=2,
        zeros=True,
        keys=((child_label("k0"),), (child_label("k1"),)),
    )


def _keys_world(cells: Mapping[Tuple[int, int], int]) -> RelationshipDecision:
    """One table on the sale, and a relationship to the customer with no table.

    Cell ``(i, j)`` holds the rows the rule counts where ``i`` is 1 (its `when`
    leaves the others uncovered) whose customer key is in class ``j``. Every row
    joins both. A reader holds the rule's counted rows, the row count and the
    customer key's partition: the table's sums.
    """
    table = RelationshipTable(
        "sale/rule:0", 0, 1, frozenset({child_label("k0")}), frozenset({NOT_COVERED})
    )
    rows: List[ChildRow] = []
    for (i, j), count in cells.items():
        rows += _alike(
            count,
            (0 if i else NOT_COVERED,),
            joins=(True, True),
            facets=(("x",),),
            keys=(("x",), (f"c{j}",)),
        )
    return _check(
        [table],
        rows,
        relationships=2,
        zeros=True,
        keys=((child_label("k0"),), (child_label("k1"),)),
    )


def _key_columns_world(cells: Mapping[Tuple[int, int], int]) -> RelationshipDecision:
    """One table over a relationship whose key has two columns, every row joined.

    Cell ``(i, j)`` holds the rows whose first key column is in class ``i`` and
    whose second is in class ``j``. A reader holds each key column's partition:
    the table's sums.
    """
    table = RelationshipTable("sale/expression:0", 0, 1, frozenset({child_label("x")}), NO_REASON)
    rows: List[ChildRow] = []
    for (i, j), count in cells.items():
        rows += _alike(count, (0,), facets=(("x",),), keys=((f"a{i}", f"b{j}"),))
    return _check([table], rows, zeros=True, keys=((child_label("ka"), child_label("kb")),))


def _split(first: int, row: Tuple[int, int], column: Tuple[int, int]) -> Dict[Tuple[int, int], int]:
    """The two by two table with these row and column sums whose cell ``(0, 0)`` is *first*."""
    return {
        (0, 0): first,
        (0, 1): row[0] - first,
        (1, 0): column[0] - first,
        (1, 1): row[1] - column[0] + first,
    }


def test_each_relationship_s_join_is_a_margin_of_its_own() -> None:
    # The sixth review's first probe: 35 rows, 15 joining the sale and 20 the
    # customer, so the rows joining neither and the rows joining both are one
    # count. A call that published only when that count was 0 would pin both
    # classes empty; it publishes at no split.
    for neither in range(16):
        cells = _split(neither, (20, 15), (15, 20))
        assert not _joins_world(cells).published, neither
    assert _joins_world({cell: 12 for cell in _split(0, (24, 24), (24, 24))}).published


def test_one_table_crosses_the_key_classes_of_a_relationship_it_has_no_table_over() -> None:
    # The sixth review's second probe: the rule counts 15 of 35 rows, and the
    # customer key splits them 15 and 20. A call that published only when every
    # counted row held the first class would pin two crossings empty; it
    # publishes at no split.
    for uncovered_first in range(16):
        cells = _split(uncovered_first, (20, 15), (15, 20))
        assert not _keys_world(cells).published, uncovered_first
    assert _keys_world({cell: 12 for cell in _split(0, (24, 24), (24, 24))}).published


def test_each_key_column_is_a_margin_of_its_own() -> None:
    # A key of two columns, each partition published on its own: a pair of
    # classes no row holds is pinned as one key column's class would be.
    for first in range(16):
        cells = _split(first, (15, 20), (15, 20))
        assert not _key_columns_world(cells).published, first
    assert _key_columns_world({cell: 12 for cell in _split(0, (24, 24), (24, 24))}).published


def test_a_joined_row_with_a_null_key_is_no_class_to_miss() -> None:
    # The check refuses a joined row with a NULL key, so the rows that join hold
    # no NULL key class, and that pairing is no zero.
    rows = (
        _alike(15, (NO_PARENT,), joins=(False,), keys=((None,),))
        + _alike(12, (NO_PARENT,), joins=(False,), keys=(("known",),))
        + _alike(60, (0,), keys=(("known",),))
        + _alike(60, (1,), keys=(("known",),))
    )
    assert _check([RULE], rows, zeros=True).published


def test_an_optional_key_whose_every_known_value_joins_withholds_where_zeros_are_disclosive() -> (
    None
):
    # An optional key with no dangling value: no row joins none through a known
    # key, though some rows join none and some hold a known key. The margins
    # give that class's count (rows less joined less NULL keys), and a declared
    # relationship does not make its zero structural, so where zeros are
    # disclosive it withholds like any other observed zero (decided by the
    # maintainers, 2026-11-19). Where zeros are not disclosive it publishes.
    rows = (
        _alike(15, (NO_PARENT,), joins=(False,), keys=((None,),))
        + _alike(60, (0,), keys=(("known",),))
        + _alike(60, (1,), keys=(("known",),))
    )
    decision = _check([RULE], rows, zeros=True)
    assert not decision.published
    assert decision.reason.startswith("the tables' left-out rows cross in a class of no rows")
    assert _check([RULE], rows).published


def test_a_group_with_too_many_combinations_of_its_margins_is_withheld() -> None:
    # Fifty classes on each of three columns, each row on the diagonal: 125,000
    # combinations, more than the check walks.
    table = RelationshipTable(
        "sale/expression:0", 0, 1, frozenset(child_label(c) for c in ("a", "b", "c")), NO_REASON
    )
    rows = [row for i in range(50) for row in _alike(10, (0,), facets=((i, i, i),))]
    decision = _check([table], rows, zeros=True)
    assert not decision.published
    assert "too many combinations" in decision.reason
    assert _check([table], rows).published


def test_left_out_rows_with_too_many_combinations_of_their_margins_are_withheld() -> None:
    rows = [row for i in range(50) for row in _alike(10, (0,), keys=((i, i, i),))]
    decision = _check([RULE], rows + _alike(10, (1,), keys=((0, 0, 0),)), zeros=True)
    assert not decision.published
    assert "too many combinations" in decision.reason


def test_parent_rows_with_too_many_combinations_of_their_margins_are_withheld() -> None:
    table = RelationshipTable("sale/expression:0", 0, 1, reasons=NO_REASON)
    rows = _alike(500, (0,))
    parents = [ParentRow(0, True, (i, i, i)) for i in range(50) for _ in range(10)]
    decision = _check([table], rows, parents=parents, zeros=True)
    assert not decision.published
    assert "too many combinations" in decision.reason
    assert _check([table], rows, parents=parents).published


def test_a_row_with_another_number_of_key_classes_is_refused() -> None:
    rows = _alike(20, (0,), keys=(("known",),)) + _alike(20, (1,), keys=(("known", "known"),))
    with pytest.raises(ValueError, match="another number of key classes"):
        _check([RULE], rows)


def _reasons_world(world: Sequence[int]) -> RelationshipDecision:
    """An expression's one bin over a child column whose partition, low and high, is published.

    *world* counts the rows counted low, counted high, below the bins low, above
    the bins low and above the bins high: the column's declared range puts the
    high values where none falls below the bins. A reason's count is never
    published, so a reader holds the counted rows and the two cells of the column.
    """
    table = RelationshipTable(
        "sale/expression:0", 0, 1, frozenset({child_label("x")}), frozenset({BELOW, ABOVE})
    )
    atoms = [(0, "low"), (0, "high"), (BELOW, "low"), (ABOVE, "low"), (ABOVE, "high")]
    rows = [
        row
        for (status, cell), count in zip(atoms, world, strict=True)
        for row in _alike(count, (status,), facets=((cell,),))
    ]

    def ruled_out(members, statuses, joins, columns) -> bool:  # type: ignore[no-untyped-def]
        return statuses == (BELOW,) and columns.get("child:x") == "high"

    return _check([table], rows, zeros=True, structural=ruled_out)


def _reasons_worlds(world: Sequence[int]) -> List[Tuple[int, ...]]:
    """Every world with *world*'s published counts: counted rows, and each cell of the column."""
    counted, low = world[0] + world[1], world[0] + world[2] + world[3]
    high = world[1] + world[4]
    found = []
    for counted_low in range(counted + 1):
        counted_high, above_high = counted - counted_low, high - (counted - counted_low)
        for below_low in range(low - counted_low + 1):
            found.append(
                (counted_low, counted_high, below_low, low - counted_low - below_low, above_high)
            )
    return [w for w in found if min(w) >= 0]


def test_a_reason_no_row_holds_is_asked_for_as_if_it_held_some() -> None:
    # The sixth review's first probe: 15 rows left out of a one-bin expression,
    # all below the bins and all low. A reader holds the counted rows and the
    # column's two cells, but no reason's count, so 136 worlds fit; only the one
    # with no row above the bins published, which said so. Every declared reason
    # is now asked for, so none of them publishes.
    worlds = _reasons_worlds((30, 30, 15, 0, 0))
    assert len(worlds) == 136
    assert not any(_reasons_world(w).published for w in worlds)
    assert _reasons_world((30, 30, 15, 10, 10)).published


def _parent_world(true_low: int, *, verdicts: Tuple[int, int] = (15, 15)) -> RelationshipDecision:
    """A rule `p < 100` over a parent column whose partition is low and high.

    The parents may join several children, so the parent's own counts say nothing
    of the joined rows' classes; *verdicts* are the rule's published cells, and a
    breaking row's parent is high, which the profiler rules out otherwise.
    """
    table = RelationshipTable(
        "sale/rule:p_under_100", 0, 2, frozenset({"parent:sales:p"}), NO_REASON
    )
    breaking, holding = verdicts
    rows = (
        _alike(breaking, (0,), facets=(("high",),))
        + _alike(true_low, (1,), facets=(("low",),))
        + _alike(holding - true_low, (1,), facets=(("high",),))
    )

    def ruled_out(members, statuses, joins, columns) -> bool:  # type: ignore[no-untyped-def]
        return statuses == (0,) and columns.get((0, "parent:sales:p")) == "low"

    return _check(
        [table], rows, zeros=True, structural=ruled_out, domains={"parent:sales:p": ["low", "high"]}
    )


def test_a_parent_column_is_asked_for_over_its_classes_not_the_joined_rows() -> None:
    # The sixth review's parent probe: 16 worlds fit the rule's cells, 15 of them
    # with a joined row on a low parent, and only the one with none published.
    # The parent column is now walked over its classes, so none publishes.
    assert not any(_parent_world(low).published for low in range(16))
    assert _parent_world(15, verdicts=(15, 30)).published


def test_a_group_that_reads_a_key_does_not_ask_for_a_joined_row_with_it_null() -> None:
    # The sixth review's third probe: a rule reads its own key column. A joined
    # row's key is never NULL, which the check refuses; with the key's label the
    # walk does not ask for one, and without it, it does and withholds.
    table = RelationshipTable("sale/rule:0", 0, 2, frozenset({child_label("k")}), NO_REASON)
    rows = (
        _alike(60, (0,), facets=(("known",),))
        + _alike(60, (1,), facets=(("known",),))
        + _alike(15, (NO_PARENT,), joins=(False,), facets=((None,),), keys=((None,),))
        + _alike(12, (NO_PARENT,), joins=(False,), facets=(("known",),))
    )
    assert _check([table], rows, zeros=True, keys=((child_label("k"),),)).published
    assert not _check([table], rows, zeros=True).published


def test_the_walk_across_the_tables_asks_the_declarations() -> None:
    # The sixth review's fifth probe: an expression on the sale reads the
    # customer key as its operand, so a row is left out for a NULL operand
    # exactly when that key is NULL. The walk across the tables now asks
    # `structural`, which says so, of every crossing.
    table = RelationshipTable(
        "sale/expression:0", 0, 1, frozenset({child_label("k1")}), frozenset({CHILD_NULL})
    )

    def ruled_out(members, statuses, joins, columns) -> bool:  # type: ignore[no-untyped-def]
        return (statuses[0] == CHILD_NULL) != (columns.get("child:k1") is None)

    rows = (
        _alike(40, (0,), joins=(True, True), facets=(("known",),), keys=(("k",), ("known",)))
        + _alike(15, (0,), joins=(True, False), facets=(("known",),), keys=(("k",), ("known",)))
        + _alike(20, (CHILD_NULL,), joins=(True, False), facets=((None,),), keys=(("k",), (None,)))
    )
    keys = ((child_label("k0"),), (child_label("k1"),))
    decision = _check([table], rows, relationships=2, zeros=True, structural=ruled_out, keys=keys)
    assert decision.published, decision.reason


def test_parent_rows_with_no_child_and_a_null_column_must_hold_some() -> None:
    rows = _alike(40, (0,)) + _alike(40, (1,))
    parents = (
        [ParentRow(0, True, ("known",)) for _ in range(60)]
        + [ParentRow(0, True, (None,)) for _ in range(20)]
        + [ParentRow(0, False, ("known",)) for _ in range(30)]
    )
    decision = _check([RULE], rows, parents=parents, zeros=True)
    assert not decision.published
    assert "parent rows holds no rows" in decision.reason


def test_rows_with_a_null_key_and_rows_whose_key_finds_none_are_classes_apart() -> None:
    # The key's own count tells a NULL key from one that finds no parent.
    rows = (
        _alike(15, (NO_PARENT,), joins=(False,), keys=((None,),))
        + _alike(3, (NO_PARENT,), joins=(False,), keys=(("known",),))
        + _alike(60, (0,), keys=(("known",),))
        + _alike(60, (1,), keys=(("known",),))
    )
    decision = _check([RULE], rows)
    assert not decision.published
    assert decision.reason == "a class across the tables holds too few rows"


def test_a_cell_of_12_rows_from_3_units_withholds_the_call() -> None:
    rows = _alike(12, (0,), unit=lambda i: (i % 3,)) + _alike(30, (1,), unit=lambda i: (100 + i,))
    decision = _check([RULE], rows, kinds=[UnitKind()])
    assert decision.reason == f"table {RULE.key!r} cell 0 holds too few units"


def test_a_null_unit_counts_toward_rows_and_not_units() -> None:
    rows = _alike(12, (0,), unit=lambda i: (None,)) + _alike(30, (1,), unit=lambda i: (i,))
    assert _check([RULE], rows, kinds=[UnitKind()]).reason == (
        f"table {RULE.key!r} cell 0 holds too few units"
    )
    assert _check([RULE], _alike(12, (0,)) + _alike(30, (1,))).published


def test_a_parent_unit_applies_to_the_rows_that_join_that_parent() -> None:
    # Twelve joined rows of one parent's person fail; the rows that join no parent
    # hold no parent unit, and are not held to it.
    joined = _alike(12, (0,), unit=lambda i: (7,)) + _alike(30, (1,), unit=lambda i: (i,))
    assert _check([RULE], joined, kinds=[UnitKind(0)]).reason == (
        f"table {RULE.key!r} cell 0 holds too few units"
    )
    rows = (
        _alike(15, (0,), unit=lambda i: (i,))
        + _alike(30, (1,), unit=lambda i: (100 + i,))
        + _alike(20, (NO_PARENT,), joins=(False,), unit=lambda i: (None,))
    )
    assert _check([RULE], rows, kinds=[UnitKind(0)]).published


def test_a_positive_count_that_rounds_to_zero_withholds_the_call() -> None:
    assert _round(2) == 0
    decision = _check([RULE], _alike(2, (0,)) + _alike(30, (1,)), minimum=1)
    assert decision.reason == f"table {RULE.key!r} cell 0 rounds to zero"
    assert decision.rounded == ()


def test_the_check_reads_the_unrounded_counts() -> None:
    decision = _check([RULE], _alike(12, (0,)) + _alike(30, (1,)), rounding=lambda n: 7)
    assert decision.published
    assert decision.rounded == ((7, 7),)


def test_nothing_is_rounded_where_the_call_is_withheld() -> None:
    seen: List[int] = []

    def spy(count: int) -> int:
        seen.append(count)
        return count

    assert not _check([RULE], _alike(9, (0,)) + _alike(30, (1,)), rounding=spy).published
    assert seen == []


def test_a_reason_never_holds_a_count_or_a_facet() -> None:
    secret = "facet-that-is-data"
    cases = [
        (
            OWN_RULE,
            _alike(7, (0,), facets=((secret,),)) + _alike(30, (1,), facets=((secret,),)),
        ),
        (
            OWN_RULE,
            _alike(30, (0,), facets=((secret,),))
            + _alike(7, (0,), facets=(("x",),))
            + _alike(30, (1,), facets=((secret,),)),
        ),
        (RULE, _alike(30, (0,)) + _alike(30, (1,)) + _alike(7, (NO_PARENT,), joins=(False,))),
    ]
    for table, rows in cases:
        decision = _check([table], rows)
        assert not decision.published
        assert "7" not in decision.reason.replace(RULE.key, "")
        assert secret not in decision.reason


def test_the_rows_may_come_from_a_generator_read_once() -> None:
    def rows() -> Iterator[ChildRow]:
        yield from _alike(20, (0,)) + _alike(20, (1,))

    assert _check([RULE], rows()).rounded == ((20, 20),)  # type: ignore[arg-type]


def test_every_reason_is_named_once() -> None:
    assert len(set(REASONS)) == len(REASONS) == 7
    assert NO_PARENT in REASONS and ABOVE in REASONS and PARENT_NULL in REASONS


# ---------------------------------------------------------------------------
# What the check refuses
# ---------------------------------------------------------------------------

_GOOD = ChildRow((True,), (0,), ((),), (("known",),))


@pytest.mark.parametrize(
    ("tables", "rows", "kwargs", "message"),
    [
        pytest.param([], [_GOOD], {}, "no table", id="no table"),
        pytest.param([RULE, RULE], [], {}, "share the key", id="two tables under one key"),
        pytest.param(
            [RelationshipTable("x", 1, 2)], [], {}, "names no relationship", id="a table's"
        ),
        pytest.param([RelationshipTable("x", 0, 0)], [], {}, "has no cell", id="no cell"),
        pytest.param([RULE], [], {"relationships": 0}, "at least one", id="no relationship"),
        pytest.param(
            [RULE], [], {"kinds": [UnitKind(), UnitKind()]}, "twice", id="one unit kind twice"
        ),
        pytest.param([RULE], [], {"kinds": [UnitKind(3)]}, "names no", id="a unit kind's"),
        pytest.param(
            [RULE],
            [ChildRow((True, True), (0,), ((),), (("known",), ("known",)))],
            {},
            "whether it joins",
            id="joins",
        ),
        pytest.param(
            [RULE], [ChildRow((1,), (0,), ((),), (("known",),))], {}, "whether it joins", id="a join not a bool"  # type: ignore[arg-type]
        ),
        pytest.param(
            [RULE],
            [ChildRow((True,), (0, 1), ((),), (("known",),))],
            {},
            "one status",
            id="statuses",
        ),
        pytest.param(
            [RULE],
            [ChildRow((True,), ("lost",), ((),), (("known",),))],
            {},
            "no known reason",
            id="a reason",
        ),
        pytest.param(
            [RULE],
            [ChildRow((True,), (NO_PARENT,), ((),), (("known",),))],
            {},
            "does not fit",
            id="joined",
        ),
        pytest.param(
            [RULE],
            [ChildRow((False,), (NOT_COVERED,), ((),), (("known",),))],
            {},
            "does not fit",
            id="not joined",
        ),
        pytest.param(
            [RULE],
            [ChildRow((True,), (2,), ((),), (("known",),))],
            {},
            "no cell of",
            id="a cell out of range",
        ),
        pytest.param(
            [RULE], [ChildRow((True,), (True,), ((),), (("known",),))], {}, "no cell of", id="a bool cell"  # type: ignore[arg-type]
        ),
        pytest.param(
            [RULE],
            [ChildRow((False,), (0,), ((),), (("known",),))],
            {},
            "joins no parent",
            id="counted",
        ),
        pytest.param(
            [OWN_RULE],
            [ChildRow((True,), (0,), (([],),), (("known",),))],
            {},
            "not hashable",
            id="a facet",
        ),
        pytest.param(
            [OWN_RULE],
            [ChildRow((True,), (0,), ((),), (("known",),))],
            {},
            "one class per column",
            id="facets of the wrong length",
        ),
        pytest.param(
            [RelationshipTable("x", 0, 2, frozenset({"parent:sales:price"}))],
            [ChildRow((False,), (NO_PARENT,), (("known",),), (("known",),))],
            {"domains": {"parent:sales:price": ["known"]}},
            "holds a parent column",
            id="a parent column of a row that joins none",
        ),
        pytest.param(
            [RULE],
            [],
            {"parents": [ParentRow(0, True, "known")]},
            "not a tuple",
            id="a parent row's facets",
        ),
        pytest.param(
            [RULE],
            [ChildRow((True,), (0,), ((),), (("known",),), (1,))],
            {},
            "one unit",
            id="units",
        ),
        pytest.param(
            [RULE], [ChildRow((True,), (0,), ((),), ())], {}, "key classes", id="no key classes"
        ),
        pytest.param(
            [RULE],
            [ChildRow((False,), (NO_PARENT,), ((),), (("known",),), (5,))],
            {"kinds": [UnitKind(0)]},
            "does not join",
            id="a parent's unit unjoined",
        ),
        pytest.param(
            [RULE],
            [],
            {"parents": [ParentRow(1, True, ())]},
            "names no relationship",
            id="a parent row's relationship",
        ),
        pytest.param(
            [RULE],
            [],
            {"parents": [ParentRow(0, 1, ())]},  # type: ignore[arg-type]
            "not a bool",
            id="a parent row's child",
        ),
        pytest.param(
            [RULE],
            [],
            {"parents": [ParentRow(0, True, (), 3)]},
            "counts no units",
            id="a parent row's unit",
        ),
        pytest.param(
            [RULE],
            [ChildRow((True,), (0,), ((),), ((None,),))],
            {},
            "NULL key",
            id="a joined row with a NULL key",
        ),
        pytest.param([RULE], [_GOOD], {"minimum": 0}, "positive count", id="threshold"),
        pytest.param([RULE], [_GOOD], {"minimum": True}, "positive count", id="bool threshold"),
    ],
)
def test_what_cannot_be_judged_is_refused(
    tables: List[RelationshipTable],
    rows: List[ChildRow],
    kwargs: Dict[str, object],
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        _check(tables, rows, **kwargs)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Against an oracle: no small set is derivable from what a reader holds
# ---------------------------------------------------------------------------


def _spans(functionals: Sequence[Sequence[Fraction]], target: Sequence[Fraction]) -> bool:
    """Whether *target* is a combination of *functionals*, by exact elimination."""
    width = len(target)
    basis: List[List[Fraction]] = []
    pivots: List[int] = []
    for vector in functionals:
        row = list(vector)
        for pivot, base in zip(pivots, basis, strict=True):
            if row[pivot]:
                factor = row[pivot] / base[pivot]
                row = [a - factor * b for a, b in zip(row, base, strict=True)]
        lead = next((i for i in range(width) if row[i]), None)
        if lead is not None:
            basis.append(row)
            pivots.append(lead)
    rest = list(target)
    for pivot, base in zip(pivots, basis, strict=True):
        if rest[pivot]:
            factor = rest[pivot] / base[pivot]
            rest = [a - factor * b for a, b in zip(rest, base, strict=True)]
    return not any(rest)


def _kernel(equations: Sequence[Sequence[int]]) -> List[List[int]]:
    """An integer basis of the vectors every equation sends to zero, by exact elimination."""
    width = len(equations[0])
    matrix = [[Fraction(value) for value in row] for row in equations]
    pivots: List[int] = []
    for column in range(width):
        row = len(pivots)
        found = next((r for r in range(row, len(matrix)) if matrix[r][column]), None)
        if found is None:
            continue
        matrix[row], matrix[found] = matrix[found], matrix[row]
        lead = matrix[row][column]
        matrix[row] = [value / lead for value in matrix[row]]
        for other in range(len(matrix)):
            if other != row and matrix[other][column]:
                factor = matrix[other][column]
                matrix[other] = [
                    a - factor * b for a, b in zip(matrix[other], matrix[row], strict=True)
                ]
        pivots.append(column)
    basis: List[List[int]] = []
    for free in (column for column in range(width) if column not in pivots):
        vector = [Fraction(0)] * width
        vector[free] = Fraction(1)
        for row, pivot in enumerate(pivots):
            vector[pivot] = -matrix[row][free]
        scale = lcm(*(value.denominator for value in vector))
        basis.append([int(value * scale) for value in vector])
    return basis


#: One kernel coordinate is packed into this many bits of one integer, so that
#: adding two packed vectors adds every coordinate at once and a packed vector is
#: zero exactly when every coordinate is.
_FIELD = 1 << 64


def _columns(equations: Sequence[Sequence[int]]) -> List[int]:
    """Each unknown's column of the kernel, packed into one integer."""
    kernel = _kernel(equations)
    columns = []
    for unknown in range(len(equations[0])):
        packed = 0
        for position, vector in enumerate(kernel):
            assert abs(vector[unknown]) * len(equations[0]) < _FIELD // 2
            packed += vector[unknown] * _FIELD**position
        columns.append(packed)
    return columns


def _derivable_small(
    counts: Sequence[int], equations: Sequence[Sequence[int]], minimum_cell: int
) -> Optional[Tuple[int, ...]]:
    """A set of unknowns holding 1 to *minimum_cell* - 1 rows that the equations give back.

    The equations are the published sums of the unknowns. A set's indicator
    vector is a combination of the equations exactly when it is orthogonal to the
    kernel of the equations, so a set is found by adding up packed kernel columns,
    each half of the unknowns apart and the halves matched, and no set is missed.
    """
    columns = _columns(equations)
    half = len(counts) // 2

    def sums(low: int, high: int) -> List[Tuple[int, int]]:
        width = high - low
        table: List[Tuple[int, int]] = [(0, 0)] * (1 << width)
        for mask in range(1, 1 << width):
            bit = (mask & -mask).bit_length() - 1
            before_key, before_count = table[mask & (mask - 1)]
            table[mask] = (before_key + columns[low + bit], before_count + counts[low + bit])
        return table

    right_sums = sums(half, len(counts))
    by_key: Dict[int, Dict[int, int]] = {}
    for mask, (key, count) in enumerate(right_sums):
        by_key.setdefault(key, {}).setdefault(count, mask)
    for left_mask, (key, count) in enumerate(sums(0, half)):
        for right_count, right_mask in by_key.get(-key, {}).items():
            if 1 <= count + right_count < minimum_cell:
                chosen = [i for i in range(half) if left_mask >> i & 1]
                chosen += [half + i for i in range(len(counts) - half) if right_mask >> i & 1]
                return tuple(chosen)
    return None


def _derivable_sets(equations: Sequence[Sequence[int]], width: int, cap: int) -> List[int]:
    """Every non-empty set of unknowns, as a bit mask, whose sum the equations give back.

    The meet-in-the-middle of :func:`_derivable_small`, keeping every match; at
    most *cap* sets, past which the caller does not look at units.
    """
    columns = _columns(equations)
    half = width // 2

    def keys(low: int, high: int) -> List[int]:
        out = [0] * (1 << (high - low))
        for mask in range(1, 1 << (high - low)):
            bit = (mask & -mask).bit_length() - 1
            out[mask] = out[mask & (mask - 1)] + columns[low + bit]
        return out

    right: Dict[int, List[int]] = {}
    for mask, key in enumerate(keys(half, width)):
        right.setdefault(key, []).append(mask)
    found: List[int] = []
    for left_mask, key in enumerate(keys(0, half)):
        for right_mask in right.get(-key, ()):
            whole = left_mask | (right_mask << half)
            if whole:
                found.append(whole)
                if len(found) > cap:
                    return found
    return found


@dataclass(frozen=True)
class _TableShape:
    """One table of a drawn shape: its relationship, its kind, what it reads and how it decides.

    ``child`` and ``parent`` are the child variables and its relationship's parent
    variables it reads, ``when`` the variable whose NULL leaves a rule's row
    uncovered (or ``None``), and ``outcome`` maps each combination of the values
    it reads, none of them NULL, to the cell or the reason the declarations give
    it: a rule's verdict, an expression's bin. Two tables that read one variable
    read the same values, so a reader knows which pairs of their cells no row can
    hold.
    """

    relationship: int
    rule: bool
    cells: int
    child: Tuple[int, ...]
    parent: Tuple[int, ...]
    when: Optional[Tuple[str, int]]
    outcome: Tuple[Tuple[Tuple[int, ...], object], ...]


@dataclass(frozen=True)
class _Shape:
    relationships: int
    child_values: Tuple[int, ...]  # per child variable, its non-NULL values
    child_nullable: Tuple[bool, ...]
    partition: Tuple[Tuple[int, ...], ...]  # per child variable, each value's partition cell
    parent_values: Tuple[Tuple[int, ...], ...]  # per relationship, per parent variable
    tables: Tuple[_TableShape, ...]
    one_to_one: bool  # whether relationship 0's parents each join at most one child
    #: Relationship 0's key pairs: a child variable and the parent variable it
    #: is matched with, equal on every joined row, as a foreign key and its key are.
    keys: Tuple[Tuple[int, int], ...] = ()
    #: Whether relationships 0 and 1 reach one parent row, as two joins on two
    #: candidate keys of one parent may: their parent variables are then equal.
    one_parent: bool = False
    #: Whether a parent variable may be NULL. A parent column's classes over the
    #: joined rows are walked over its domain, which holds NULL only where it may.
    parent_nullable: bool = True
    #: Whether each relationship's child key column is modelled: NULL, which joins
    #: no parent, or known, which joins one or finds none.
    key_nulls: bool = False


#: A class of child rows before counting: whether it joins each relationship,
#: each child variable's value (``None`` for NULL), per relationship each parent
#: variable's value (``None`` for NULL; empty where it joins none), and per
#: relationship whether its child key is NULL. Its status in every table follows.
_Atom = Tuple[
    Tuple[bool, ...],
    Tuple[Optional[int], ...],
    Tuple[Tuple[Optional[int], ...], ...],
    Tuple[bool, ...],
]


def _status(table: _TableShape, atom: _Atom) -> object:
    joins, child, parents, _ = atom
    if not joins[table.relationship]:
        return NO_PARENT
    parent = parents[table.relationship]
    child_read = tuple(child[v] for v in table.child)
    parent_read = tuple(parent[v] for v in table.parent)
    if table.rule:
        if table.when is not None:
            side, variable = table.when
            if (child[variable] if side == "child" else parent[variable]) is None:
                return NOT_COVERED
        if any(value is None for value in child_read):
            return 0  # a derive whose own column is NULL violates
        if any(value is None for value in parent_read):
            return 0
    else:
        if any(value is None for value in child_read):
            return CHILD_NULL
        if any(value is None for value in parent_read):
            return PARENT_NULL
    return dict(table.outcome)[child_read + parent_read]  # type: ignore[index]


def _join(shape: _Shape, relationship: int) -> Join:
    if relationship == 0 and shape.keys:
        keys = tuple((f"c{u}", f"q{v}") for u, v in shape.keys)
    else:
        keys = ((f"key{relationship}", f"key{relationship}"),)
    to = "parent0" if shape.one_parent else f"parent{relationship}"
    return Join(to=to, keys=keys)


def _sources(shape: _Shape, table: _TableShape) -> Dict[str, Tuple[str, int]]:
    """*table*'s columns by label, as a profiler labels them, and the variable behind each."""
    found: Dict[str, Tuple[str, int]] = {child_label(f"c{v}"): ("child", v) for v in table.child}
    join = _join(shape, table.relationship)
    for v in table.parent:
        label = parent_label(join, f"q{v}")
        if label.startswith("child:c"):
            found.setdefault(label, ("child", int(label[len("child:c") :])))
        else:
            found[label] = ("parent", v)
    return found


def _reads(shape: _Shape, table: _TableShape) -> FrozenSet[str]:
    """*table*'s columns, labelled as a profiler labels them, key columns included."""
    return frozenset(_sources(shape, table))


def _class_of(shape: _Shape, source: Tuple[str, int], relationship: int, atom: _Atom) -> Hashable:
    """A row's class on one column, as the profile counts that column."""
    joins, child, parents, _ = atom
    side, variable = source
    if side == "child":
        value = child[variable]
        return None if value is None else shape.partition[variable][value]
    if not joins[relationship] or parents[relationship][variable] is None:
        return None
    return "known"


def _facets(shape: _Shape, table: _TableShape, atom: _Atom) -> Tuple[Hashable, ...]:
    """A row's class on each column *table* reads, in the order of its sorted labels."""
    sources = _sources(shape, table)
    return tuple(
        _class_of(shape, sources[label], table.relationship, atom) for label in sorted(sources)
    )


def _key_classes(shape: _Shape, atom: _Atom) -> Tuple[Tuple[Hashable, ...], ...]:
    """A row's class on each key column of each relationship, as its facets hold the column."""
    return tuple(
        (
            tuple(_class_of(shape, ("child", u), 0, atom) for u, _ in shape.keys)
            if r == 0 and shape.keys
            else ((None,) if atom[3][r] else ("known",))
        )
        for r in range(shape.relationships)
    )


def _key_labels(shape: _Shape) -> Tuple[Tuple[str, ...], ...]:
    """Each relationship's child key columns, labelled as :func:`_join` keys them."""
    return tuple(
        (
            tuple(child_label(f"c{u}") for u, _ in shape.keys)
            if r == 0 and shape.keys
            else (child_label(f"key{r}"),)
        )
        for r in range(shape.relationships)
    )


def _reasons_of(table: _TableShape) -> FrozenSet[str]:
    """The reasons a profiler declares for *table*: a rule's `when`, an expression's own."""
    if table.rule:
        return frozenset({NOT_COVERED}) if table.when is not None else frozenset()
    return frozenset({CHILD_NULL, PARENT_NULL, BELOW, ABOVE})


def _parent_domain_of(shape: _Shape) -> Dict[str, FrozenSet[Hashable]]:
    """Each parent column a table reads, to the classes a parent variable takes."""
    return {
        label: frozenset({None, "known"} if shape.parent_nullable else {"known"})
        for t in shape.tables
        for label, source in _sources(shape, t).items()
        if source[0] == "parent"
    }


def _atoms(shape: _Shape) -> List[_Atom]:
    """Every class of child rows the declarations allow, empty or not: a reader's unknowns."""
    child_choices = [
        ((None,) if nullable else ()) + tuple(range(k))
        for k, nullable in zip(shape.child_values, shape.child_nullable, strict=True)
    ]
    atoms: List[_Atom] = []
    for joins in itertools.product((False, True), repeat=shape.relationships):
        parent_choices = []
        for r in range(shape.relationships):
            if joins[r]:
                parent_choices.append(
                    list(
                        itertools.product(
                            *(
                                ((None,) if shape.parent_nullable else ()) + tuple(range(k))
                                for k in shape.parent_values[r]
                            )
                        )
                    )
                )
            else:
                parent_choices.append([()])
        null_choices = [
            ((False,) if joins[r] else (False, True)) if shape.key_nulls else (False,)
            for r in range(shape.relationships)
        ]
        for child in itertools.product(*child_choices):
            for parents in itertools.product(*parent_choices):
                if (
                    joins
                    and joins[0]
                    and any(child[u] is None or parents[0][v] != child[u] for u, v in shape.keys)
                ):
                    continue  # a joined row's key equals its parent's; a NULL key joins none
                if shape.one_parent and joins[0] and joins[1] and parents[0] != parents[1]:
                    continue  # two joins that reach one parent row read one value
                for nulls in itertools.product(*null_choices):
                    atoms.append((joins, child, tuple(parents), tuple(nulls)))
    return atoms


def _unknowns(shape: _Shape) -> List[Tuple[str, object]]:
    """The child row classes, and relationship 0's parents that no child joins, by NULL-ness."""
    unknowns: List[Tuple[str, object]] = [("child", atom) for atom in _atoms(shape)]
    if shape.one_to_one:
        unknowns += [("parent", value) for value in _lonely_values(shape)]
    return unknowns


def _lonely_values(shape: _Shape) -> List[Tuple[Optional[int], ...]]:
    return list(
        itertools.product(
            *(
                ((None,) if shape.parent_nullable else ()) + tuple(range(k))
                for k in shape.parent_values[0]
            )
        )
    )


def _parent_facets(shape: _Shape, values: Tuple[Optional[int], ...]) -> Tuple[Hashable, ...]:
    read = sorted({v for t in shape.tables if t.relationship == 0 for v in t.parent})
    return tuple(None if values[v] is None else "known" for v in read)


def _draw_table(
    chance: random.Random, relationship: int, shape_parts: Dict[str, object]
) -> _TableShape:
    child_values: Tuple[int, ...] = shape_parts["child_values"]  # type: ignore[assignment]
    parent_values: Tuple[Tuple[int, ...], ...] = shape_parts["parent_values"]  # type: ignore[assignment]
    rule = chance.random() < 0.5
    child = tuple(v for v in range(len(child_values)) if chance.random() < 0.6)
    parent = tuple(v for v in range(len(parent_values[relationship])) if chance.random() < 0.7)
    cells = 2 if rule else chance.choice([1, 2, 3])
    when: Optional[Tuple[str, int]] = None
    if rule and chance.random() < 0.5 and (child or parent):
        when = (
            ("parent", parent[0])
            if parent and chance.random() < 0.6
            else (("child", child[0]) if child else ("parent", parent[0]))
        )
    return _redraw_outcome(
        chance, _TableShape(relationship, rule, cells, child, parent, when, ()), shape_parts
    )


def _redraw_outcome(
    chance: random.Random, table: _TableShape, parts: Dict[str, object]
) -> _TableShape:
    """*table* with an outcome over every combination of the values it now reads."""
    child_values: Tuple[int, ...] = parts["child_values"]  # type: ignore[assignment]
    parent_values: Tuple[Tuple[int, ...], ...] = parts["parent_values"]  # type: ignore[assignment]
    combos = list(
        itertools.product(
            *(range(child_values[v]) for v in table.child),
            *(range(parent_values[table.relationship][v]) for v in table.parent),
        )
    )
    choices: Tuple[object, ...] = (
        (0, 1) if table.rule else tuple(range(table.cells)) + (BELOW, ABOVE)
    )
    return replace(table, outcome=tuple((combo, chance.choice(choices)) for combo in combos))


def _draw_shape(chance: random.Random) -> _Shape:
    while True:
        relationships = chance.choice([1, 1, 1, 2])
        child_values = tuple(
            chance.choice([1, 2, 3, 3]) for _ in range(chance.choice([0, 1, 1, 2]))
        )
        child_nullable = tuple(chance.random() < 0.7 for _ in child_values)
        # Half the variables are hidden from the column counts (one partition cell
        # for every value), as the difference of two columns is: only the tables
        # that read it say anything of its values.
        partition = tuple(
            (
                tuple(0 for _ in range(k))
                if chance.random() < 0.5
                else tuple(
                    chance.randrange(k) if chance.random() < 0.5 else value for value in range(k)
                )
            )
            for k in child_values
        )
        parent_values = tuple(
            tuple(chance.choice([1, 2]) for _ in range(chance.choice([0, 1, 1])))
            for _ in range(relationships)
        )
        parts: Dict[str, object] = {"child_values": child_values, "parent_values": parent_values}
        tables = tuple(
            _draw_table(chance, chance.randrange(relationships), parts)
            for _ in range(chance.choice([1, 2, 2, 3]))
        )
        if child_values and len(tables) > 1 and chance.random() < 0.5:
            # Two tables over one value, as a rule's bounds and an expression's
            # bins over the same lag are.
            shared = chance.randrange(len(child_values))
            tables = tuple(
                (
                    _redraw_outcome(
                        chance,
                        replace(table, child=tuple(sorted(set(table.child) | {shared}))),
                        parts,
                    )
                    if index < 2
                    else table
                )
                for index, table in enumerate(tables)
            )
        shape = _Shape(
            relationships,
            child_values,
            child_nullable,
            partition,
            parent_values,
            tables,
            chance.random() < 0.4 and bool(parent_values[0]),
            key_nulls=chance.random() < 0.4,
        )
        if len(_unknowns(shape)) <= 28:
            return shape


@dataclass(frozen=True)
class _Population:
    shape: _Shape
    #: Each child row's class, its unit, and its parent's unit (relationship 0's).
    rows: Tuple[Tuple[_Atom, Optional[int], Optional[int]], ...]
    #: Relationship 0's parents that no child joins: their values and unit.
    lonely: Tuple[Tuple[Tuple[Optional[int], ...], Optional[int]], ...]
    child_units: bool
    parent_units: bool
    zeros: bool


@functools.lru_cache(maxsize=None)
def _population(seed: int) -> _Population:
    """Draw a shape and its rows, some classes of them small."""
    chance = random.Random(seed)
    shape = _draw_shape(chance)
    orphans = chance.choice([0.0, 0.0, 0.02, 0.1])
    null = chance.choice([0.0, 0.02, 0.1, 0.3])
    null_key = chance.choice([0.0, 0.5, 1.0])
    child_weights = [[chance.choice([1, 1, 0.01]) for _ in range(k)] for k in shape.child_values]
    parent_weights = [
        [[chance.choice([1, 1, 1, 0.01]) for _ in range(k)] for k in variables]
        for variables in shape.parent_values
    ]
    pool = chance.randint(3, 80)
    unit_null = chance.choice([0.0, 0.05, 0.3])

    def value(weights: List[float], nullable: bool) -> Optional[int]:
        if nullable and chance.random() < null:
            return None
        return chance.choices(range(len(weights)), weights=weights)[0]

    rows = []
    for _ in range(chance.randint(80, 1500)):
        joins = tuple(chance.random() >= orphans for _ in range(shape.relationships))
        child = tuple(
            value(child_weights[v], shape.child_nullable[v]) for v in range(len(shape.child_values))
        )
        parents = tuple(
            (
                tuple(value(parent_weights[r][v], True) for v in range(len(shape.parent_values[r])))
                if joins[r]
                else ()
            )
            for r in range(shape.relationships)
        )
        nulls = tuple(
            shape.key_nulls and not joins[r] and chance.random() < null_key
            for r in range(shape.relationships)
        )
        unit = None if chance.random() < unit_null else chance.randrange(pool)
        parent_unit = (
            (None if chance.random() < unit_null else chance.randrange(pool)) if joins[0] else None
        )
        rows.append(((joins, child, parents, nulls), unit, parent_unit))
    lonely = tuple(
        (
            tuple(value(parent_weights[0][v], True) for v in range(len(shape.parent_values[0]))),
            None if chance.random() < unit_null else chance.randrange(pool),
        )
        for _ in range(chance.choice([0, 3, 12, 60]) if shape.one_to_one else 0)
    )
    return _Population(
        shape=shape,
        rows=tuple(rows),
        lonely=lonely,
        child_units=chance.random() < 0.5,
        parent_units=chance.random() < 0.3,
        zeros=chance.random() < 0.5,
    )


def _tables(shape: _Shape) -> List[RelationshipTable]:
    return [
        RelationshipTable(
            f"r{t.relationship}/table:{i}",
            t.relationship,
            t.cells,
            _reads(shape, t),
            _reasons_of(t),
        )
        for i, t in enumerate(shape.tables)
    ]


def _column_class(shape: _Shape, key: object, atom: _Atom) -> Hashable:
    """A row's class on one of a group's columns, by the check's column key."""
    if isinstance(key, str):
        if key.startswith("child:key"):
            return None if atom[3][int(key[len("child:key") :])] else "known"
        return _class_of(shape, ("child", int(key[len("child:c") :])), 0, atom)
    relationship, label = key  # type: ignore[misc]
    return _class_of(shape, ("parent", int(label.rsplit(":q", 1)[1])), relationship, atom)


def _matches(status: object, wanted: object) -> bool:
    """Whether a row's status is *wanted*, where ``COUNTED`` is any cell."""
    return isinstance(status, int) if wanted == COUNTED else status == wanted


@functools.lru_cache(maxsize=None)
def _structural(shape: _Shape) -> Callable[..., bool]:
    """The declarations' own zeros, worked out exactly: no class of rows they allow holds it."""
    atoms = _atoms(shape)
    seen: Dict[Tuple[object, ...], bool] = {}

    def ruled_out(
        members: Tuple[int, ...],
        statuses: Tuple[object, ...],
        joins: Tuple[bool, ...],
        columns: Dict[object, Hashable],
    ) -> bool:
        key = (members, statuses, joins, tuple(sorted(columns.items(), key=repr)))
        if key not in seen:
            seen[key] = not any(
                atom[0] == joins
                and all(
                    _matches(_status(shape.tables[m], atom), s)
                    for m, s in zip(members, statuses, strict=True)
                )
                and all(_column_class(shape, k, atom) == v for k, v in columns.items())
                for atom in atoms
            )
        return seen[key]

    return ruled_out


@functools.lru_cache(maxsize=None)
def _call(population: _Population) -> RelationshipDecision:
    shape = population.shape
    kinds = ([UnitKind()] if population.child_units else []) + (
        [UnitKind(0)] if population.parent_units else []
    )

    def units(unit: Optional[int], parent_unit: Optional[int]) -> Tuple[Optional[int], ...]:
        return ((unit,) if population.child_units else ()) + (
            (parent_unit,) if population.parent_units else ()
        )

    rows = [
        ChildRow(
            joins=atom[0],
            statuses=tuple(_status(t, atom) for t in shape.tables),  # type: ignore[arg-type]
            facets=tuple(_facets(shape, t, atom) for t in shape.tables),
            units=units(unit, parent_unit),
            keys=_key_classes(shape, atom),
        )
        for atom, unit, parent_unit in population.rows
    ]
    parents: List[ParentRow] = []
    if shape.one_to_one:
        parents = [
            ParentRow(
                0,
                True,
                _parent_facets(shape, atom[2][0]),
                parent_unit if population.parent_units else None,
            )
            for atom, _, parent_unit in population.rows
            if atom[0][0]
        ] + [
            ParentRow(
                0, False, _parent_facets(shape, values), unit if population.parent_units else None
            )
            for values, unit in population.lonely
        ]
    return check_relationships(
        _tables(shape),
        rows,
        relationships=shape.relationships,
        minimum_cell=MINIMUM,
        zeros_disclosive=population.zeros,
        round_count=_round,
        unit_kinds=kinds,
        parents=parents,
        structural=_structural(shape),
        keys=_key_labels(shape),
        parent_domains=_parent_domain_of(shape),
        without_noise=True,
        joins=[_join(shape, r) for r in range(shape.relationships)],
    )


def _every_equation(shape: _Shape, unknowns: Sequence[Tuple[str, object]]) -> List[List[int]]:
    """Every count a reader may hold: each table cell first, then the child's and parent's own."""

    def child(test: Callable[[_Atom], bool]) -> List[int]:
        return [int(kind == "child" and test(value)) for kind, value in unknowns]  # type: ignore[arg-type]

    equations = [
        child(lambda atom, t=t, j=j: _status(t, atom) == j)
        for t in shape.tables
        for j in range(t.cells)
    ]
    equations.append(child(lambda atom: True))
    equations += [child(lambda atom, r=r: atom[0][r]) for r in range(shape.relationships)]
    for v in range(len(shape.child_values)):
        classes = sorted(set(shape.partition[v]))
        equations.append(child(lambda atom, v=v: atom[1][v] is None))
        equations += [
            child(
                lambda atom, v=v, c=c: atom[1][v] is not None
                and shape.partition[v][atom[1][v]] == c
            )
            for c in classes
        ]
    if shape.key_nulls:
        equations += [child(lambda atom, r=r: atom[3][r]) for r in range(shape.relationships)]
    if shape.one_to_one:
        equations.append(
            [int((kind == "child" and value[0][0]) or kind == "parent") for kind, value in unknowns]  # type: ignore[index]
        )
        for v in range(len(shape.parent_values[0])):
            equations.append(
                [
                    int(
                        (kind == "child" and value[0][0] and value[2][0][v] is None)  # type: ignore[index]
                        or (kind == "parent" and value[v] is None)  # type: ignore[index]
                    )
                    for kind, value in unknowns
                ]
            )
    return equations


def _equations(population: _Population, unknowns: Sequence[Tuple[str, object]]) -> List[List[int]]:
    """What a reader holds: every table cell, and every other count where its own check lets it out.

    A count its own check withholds, of 1 to ``MINIMUM - 1`` rows or units, or a zero
    where zeros are disclosive, is not held.
    """
    shape = population.shape
    counts = _counts(population, unknowns)
    child_units, parent_units = _unit_sets(population, unknowns)
    every = _every_equation(shape, unknowns)
    tables = sum(t.cells for t in shape.tables)
    held = every[:tables]
    for row in every[tables:]:
        chosen = [i for i, c in enumerate(row) if c]
        rows = sum(counts[i] for i in chosen)
        parent = any(unknowns[i][0] == "parent" for i in chosen)
        if rows == 0:
            if not population.zeros:
                held.append(row)
            continue
        if rows < MINIMUM:
            continue
        counted = population.parent_units if parent else population.child_units
        units = set().union(*((parent_units if parent else child_units)[i] for i in chosen))
        if counted and len(units) < MINIMUM:
            continue
        held.append(row)
    return held


def _unit_sets(
    population: _Population, unknowns: Sequence[Tuple[str, object]]
) -> Tuple[List[Set[int]], List[Set[int]]]:
    """Each unknown's distinct child units and distinct parent units."""
    child_units: List[Set[int]] = [set() for _ in unknowns]
    parent_units: List[Set[int]] = [set() for _ in unknowns]
    index = {unknown: position for position, unknown in enumerate(unknowns)}
    for atom, unit, parent_unit in population.rows:
        position = index[("child", atom)]
        if unit is not None:
            child_units[position].add(unit)
        if parent_unit is not None:
            parent_units[position].add(parent_unit)
    for values, unit in population.lonely:
        if unit is not None:
            parent_units[index[("parent", values)]].add(unit)
    return child_units, parent_units


def _counts(population: _Population, unknowns: Sequence[Tuple[str, object]]) -> List[int]:
    tally: Dict[Tuple[str, object], int] = {unknown: 0 for unknown in unknowns}
    for atom, _, _ in population.rows:
        tally[("child", atom)] += 1
    for values, _ in population.lonely:
        tally[("parent", values)] += 1
    return [tally[unknown] for unknown in unknowns]


def _columns_of(shape: _Shape, table: _TableShape) -> Set[str]:
    """The columns *table* reads: a parent column that a join matches on is that join's child key."""
    same: Dict[str, str] = {}
    for r in range(shape.relationships):
        join = _join(shape, r)
        for child, parent in join.keys:
            same[f"parent:{join.to}:{parent}"] = child_label(child)
    return {same.get(label, label) for label in _reads(shape, table)}


def _groups(shape: _Shape) -> List[List[int]]:
    """The tables a chain of common columns joins, worked out apart from the check's own code."""
    groups: List[Set[int]] = []
    for position, table in enumerate(shape.tables):
        joined = [
            g
            for g in groups
            if any(_columns_of(shape, shape.tables[m]) & _columns_of(shape, table) for m in g)
        ]
        merged = {position}.union(*joined) if joined else {position}
        groups = [g for g in groups if g not in joined] + [merged]
    return [sorted(g) for g in groups]


def _group_columns(shape: _Shape, members: Sequence[int]) -> List[object]:
    """A group's columns by the check's key: a child label alone, a parent label with its relationship."""
    keys: List[object] = []
    for m in members:
        table = shape.tables[m]
        for label in sorted(_reads(shape, table)):
            key = label if label.startswith("child:") else (table.relationship, label)
            if key not in keys:
                keys.append(key)
    return keys


def _rule_fails(population: _Population) -> bool:
    """The rule, stated again from the rows alone: whether any set of it fails."""
    shape = population.shape
    rows = population.rows

    def small(
        members: List[Tuple[_Atom, Optional[int], Optional[int]]], parent_units: bool
    ) -> bool:
        if len(members) < MINIMUM:
            return True
        if population.child_units and len({u for _, u, _ in members if u is not None}) < MINIMUM:
            return True
        if parent_units and len({p for _, _, p in members if p is not None}) < MINIMUM:
            return True
        return False

    for table in shape.tables:
        for j in range(table.cells):
            members = [row for row in rows if _status(table, row[0]) == j]
            if not members:
                if population.zeros:
                    return True
                continue
            if small(members, population.parent_units and table.relationship == 0):
                return True
    groups = _groups(shape)
    columns = [_group_columns(shape, g) for g in groups]
    group_keys: List[Dict[Tuple[object, ...], List[Tuple[_Atom, Optional[int], Optional[int]]]]] = [
        {} for _ in groups
    ]
    across: Dict[Tuple[object, ...], List[Tuple[_Atom, Optional[int], Optional[int]]]] = {}
    for row in rows:
        atom = row[0]
        statuses = [_status(t, atom) for t in shape.tables]
        for g, members in enumerate(groups):
            key = (
                tuple(statuses[m] for m in members),
                atom[0],
                tuple(_column_class(shape, k, atom) for k in columns[g]),
            )
            group_keys[g].setdefault(key, []).append(row)
        out = tuple(s if isinstance(s, str) else "" for s in statuses)
        across.setdefault((atom[0], _key_classes(shape, atom), out), []).append(row)
    for g in range(len(groups)):
        for key, members in group_keys[g].items():
            if small(members, population.parent_units and key[1][0]):  # type: ignore[index]
                return True
    for key, members in across.items():
        if small(members, population.parent_units and key[0][0]):  # type: ignore[index]
            return True
    parent_classes: Dict[Tuple[bool, Hashable], List[Optional[int]]] = {}
    if shape.one_to_one:
        for atom, _, parent_unit in rows:
            if atom[0][0]:
                parent_classes.setdefault((True, _parent_facets(shape, atom[2][0])), []).append(
                    parent_unit
                )
        for values, unit in population.lonely:
            parent_classes.setdefault((False, _parent_facets(shape, values)), []).append(unit)
        for units in parent_classes.values():
            if len(units) < MINIMUM:
                return True
            if population.parent_units and len({u for u in units if u is not None}) < MINIMUM:
                return True
    if not population.zeros:
        return False
    # Where zeros are disclosive: a class of no rows whose margins all hold rows.
    # A cell, a column's partition, a joined count and a key's partition are
    # published, so their margins are the values rows hold; a table's reasons and
    # a parent column's classes over the joined rows are not, so they are walked
    # over their whole domain.
    ruled_out = _structural(shape)
    labels = _key_labels(shape)
    domains = _parent_domain_of(shape)
    for g, members in enumerate(groups):
        held = set(group_keys[g])
        status_values = [
            list(range(shape.tables[m].cells)) + sorted(_reasons_of(shape.tables[m])) + [NO_PARENT]
            for m in members
        ]
        # Each relationship's joined count is a margin of its own.
        join_values = list(
            itertools.product(
                *(sorted({k[1][r] for k in held}) for r in range(shape.relationships))
            )
        )
        column_values = [
            (
                sorted(domains[key[1]], key=repr)  # type: ignore[index]
                if isinstance(key, tuple)
                else sorted({k[2][j] for k in held}, key=repr)
            )
            for j, key in enumerate(columns[g])
        ]
        for statuses in itertools.product(*status_values):
            for joins in join_values:
                if any(
                    (s == NO_PARENT) == joins[shape.tables[m].relationship]
                    for m, s in zip(members, statuses, strict=True)
                ):
                    continue
                choices = [
                    values if isinstance(key, str) or joins[key[0]] else [None]  # type: ignore[index]
                    for key, values in zip(columns[g], column_values, strict=True)
                ]
                for classes in itertools.product(*choices):
                    if (statuses, joins, classes) in held:
                        continue
                    named = dict(zip(columns[g], classes, strict=True))
                    if any(
                        joins[r] and label in named and named[label] is None
                        for r in range(shape.relationships)
                        for label in labels[r]
                    ):
                        continue  # a joined row's key is never NULL
                    if not ruled_out(tuple(members), statuses, joins, named):
                        return True
    # The left-out rows: each group's pattern, each relationship's join and each
    # key column's class are margins of their own, one group as several; a
    # joined row's key is never NULL, one key column holds one class, and the
    # declarations' own zeros are asked of every table.
    held_across = set(across)
    group_patterns = [
        sorted({tuple(out[m] for m in g) for _, _, out in held_across}, key=repr)  # type: ignore[misc]
        for g in groups
    ]
    across_joins = [sorted({k[0][r] for k in held_across}) for r in range(shape.relationships)]  # type: ignore[index]
    some_keys = next(iter(held_across))[1]
    key_values = [
        [sorted({k[1][r][i] for k in held_across}, key=repr) for i in range(len(some_keys[r]))]  # type: ignore[index]
        for r in range(shape.relationships)
    ]
    everyone = tuple(range(len(shape.tables)))
    for joins in itertools.product(*across_joins):
        per_key = [
            itertools.product(
                *([v for v in values if not (joins[r] and v is None)] for values in per)
            )
            for r, per in enumerate(key_values)
        ]
        for keys in itertools.product(*(list(choices) for choices in per_key)):
            by_label: Dict[object, Hashable] = {}
            agree = True
            for r in range(shape.relationships):
                for label, value in zip(labels[r], keys[r], strict=True):
                    agree = agree and by_label.get(label, value) == value
                    by_label[label] = value
            if not agree:
                continue
            for parts in itertools.product(*group_patterns):
                fits = all(
                    (s == NO_PARENT) != joins[shape.tables[m].relationship]  # type: ignore[index]
                    for g, part in zip(groups, parts, strict=True)
                    for m, s in zip(g, part, strict=True)
                )
                if not fits:
                    continue
                pattern = [""] * len(shape.tables)
                for g, part in zip(groups, parts, strict=True):
                    for m, s in zip(g, part, strict=True):
                        pattern[m] = s
                if (joins, keys, tuple(pattern)) in held_across:
                    continue
                if not ruled_out(everyone, tuple(pattern), joins, by_label):
                    return True
    if parent_classes:
        children = sorted({k[0] for k in parent_classes})
        width = len(next(iter(parent_classes))[1])  # type: ignore[arg-type]
        values = [sorted({k[1][j] for k in parent_classes}, key=repr) for j in range(width)]  # type: ignore[index]
        for has_child in children:
            for column in itertools.product(*values):
                if (has_child, tuple(column)) not in parent_classes:
                    return True
    return False


def _explained_by_own_counts(
    members: Sequence[int], counts: Sequence[int], own_columns: Optional[List[int]]
) -> bool:
    """Whether the child's and the parent's own counts explain a derived set's size.

    They do when the set, less some of its classes of no rows, is a set those
    counts give back without a table: then its rows are what they already say,
    and all the tables add is that the classes left over hold none, which is a
    set of no rows (PROFILE-SPEC section 3, outside the rule).
    """
    if own_columns is None:
        return False
    target = sum(own_columns[i] for i in members)
    empty = [i for i in members if counts[i] == 0]
    if len(empty) == len(members):
        return False
    half = len(empty) // 2

    def sums(chosen: Sequence[int]) -> Dict[int, int]:
        out: Dict[int, int] = {0: 0}
        for i in chosen:
            out.update({key + own_columns[i]: 0 for key in list(out)})
        return out

    right = sums(empty[half:])
    return any(target - key in right for key in sums(empty[:half]))


@functools.lru_cache(maxsize=None)
def _population_over_one_value(seed: int) -> _Population:
    """Two or three tables over one value no column count shows, one of its values rare.

    The shape of a rule's bounds and an expression's bins over the same lag: the
    tables read the same values, so a reader knows which pairs of their cells no
    row holds, and one table less another may give a small set back.
    """
    chance = random.Random(seed)
    values = chance.choice([3, 3, 4])
    tables = []
    for _ in range(chance.choice([2, 2, 3])):
        rule = chance.random() < 0.5
        cells = 2 if rule else chance.choice([1, 2])
        choices: Tuple[object, ...] = (0, 1) if rule else tuple(range(cells)) + (BELOW, ABOVE)
        outcome = tuple(((v,), chance.choice(choices)) for v in range(values))
        tables.append(_TableShape(0, rule, cells, (0,), (), None, outcome))
    shape = _Shape(
        1, (values,), (False,), (tuple(0 for _ in range(values)),), ((),), tuple(tables), False
    )
    rare = chance.randrange(values)
    rare_rows = chance.randint(1, 9)
    rows = []
    for value in range(values):
        count = rare_rows if value == rare else chance.randint(10, 400)
        rows += [(((True,), (value,), ((),), (False,)), None, None) for _ in range(count)]
    return _Population(shape, tuple(rows), (), False, False, chance.random() < 0.5)


@functools.lru_cache(maxsize=None)
def _population_over_a_key(seed: int) -> _Population:
    """Tables that read a child's foreign key and its parent's key: one value, two names.

    The key is the child variable 0 and the parent variable 0, equal on every
    joined row, and no column count shows its values. Each table reads it on the
    child's side or the parent's, so only labels that make the two one column
    link them.
    """
    chance = random.Random(seed)
    values = chance.choice([3, 3, 4])
    tables = []
    sides = [chance.choice(["child", "parent"]) for _ in range(chance.choice([2, 2, 3]))]
    if len(set(sides)) == 1:
        sides[0] = "parent" if sides[0] == "child" else "child"
    for side in sides:
        rule = chance.random() < 0.5
        cells = 2 if rule else chance.choice([1, 2])
        choices: Tuple[object, ...] = (0, 1) if rule else tuple(range(cells)) + (BELOW, ABOVE)
        outcome = tuple(((v,), chance.choice(choices)) for v in range(values))
        child, parent = ((0,), ()) if side == "child" else ((), (0,))
        tables.append(_TableShape(0, rule, cells, child, parent, None, outcome))
    shape = _Shape(
        1,
        (values,),
        (False,),
        (tuple(0 for _ in range(values)),),
        ((values,),),
        tuple(tables),
        False,
        keys=((0, 0),),
        parent_nullable=False,
    )
    rare = chance.randrange(values)
    rare_rows = chance.randint(1, 9)
    rows = []
    for value in range(values):
        count = rare_rows if value == rare else chance.randint(10, 400)
        rows += [(((True,), (value,), ((value,),), (False,)), None, None) for _ in range(count)]
    return _Population(shape, tuple(rows), (), False, False, chance.random() < 0.5)


@functools.lru_cache(maxsize=None)
def _population_over_one_parent(seed: int) -> _Population:
    """Tables over one parent reached through two relationships on different keys of it.

    A child joins one customer by its id and the same customer by its email: two
    relationships, one parent row, so a parent column read through either is one
    value. Each relationship holds a rule over that value, the second's holding
    wherever the first's does and on one more value, a rare one: so one table less
    the other counts it. Only labels that name a parent column by its parent alone
    link the two.
    """
    chance = random.Random(seed)
    values = chance.choice([3, 3, 4])
    rare = chance.randrange(values)
    holds_first = {v for v in range(values) if v != rare and chance.random() < 0.5}
    holds_second = holds_first | {rare}
    first = _TableShape(
        0, True, 2, (), (0,), None, tuple(((v,), int(v in holds_first)) for v in range(values))
    )
    second = _TableShape(
        1, True, 2, (), (0,), None, tuple(((v,), int(v in holds_second)) for v in range(values))
    )
    shape = _Shape(
        2,
        (),
        (),
        (),
        ((values,), (values,)),
        (first, second) if chance.random() < 0.5 else (second, first),
        False,
        one_parent=True,
        parent_nullable=False,
    )
    rare_rows = chance.randint(1, 30)  # small on most draws; large enough to publish on some
    rows = []
    for value in range(values):
        count = rare_rows if value == rare else chance.randint(10, 400)
        rows += [
            (((True, True), (), ((value,), (value,)), (False, False)), None, None)
            for _ in range(count)
        ]
    return _Population(shape, tuple(rows), (), False, False, chance.random() < 0.5)


@functools.lru_cache(maxsize=None)
def _population_over_two_keys_of_one_parent(seed: int) -> _Population:
    """Two joins to one parent on two of its keys, a rule over the first join's key on each.

    The first relationship matches the child variable 0 to the parent variable 0, its key;
    the second reaches the same parent row by another key, and its table reads the parent
    variable 0 as any column of the parent. The two rules read one value, the second's
    holding wherever the first's does and on one more value, a rare one.
    """
    chance = random.Random(seed)
    values = chance.choice([3, 3, 4])
    rare = chance.randrange(values)
    holds_first = {v for v in range(values) if v != rare and chance.random() < 0.5}
    holds_second = holds_first | {rare}
    first = _TableShape(
        0, True, 2, (), (0,), None, tuple(((v,), int(v in holds_first)) for v in range(values))
    )
    second = _TableShape(
        1, True, 2, (), (0,), None, tuple(((v,), int(v in holds_second)) for v in range(values))
    )
    shape = _Shape(
        2,
        (values,),
        (False,),
        (tuple(0 for _ in range(values)),),
        ((values,), (values,)),
        (first, second) if chance.random() < 0.5 else (second, first),
        False,
        keys=((0, 0),),
        one_parent=True,
        parent_nullable=False,
    )
    rare_rows = chance.randint(1, 30)
    rows = []
    for value in range(values):
        count = rare_rows if value == rare else chance.randint(10, 400)
        rows += [
            (((True, True), (value,), ((value,), (value,)), (False, False)), None, None)
            for _ in range(count)
        ]
    return _Population(shape, tuple(rows), (), False, False, chance.random() < 0.5)


@functools.lru_cache(maxsize=None)
def _population_for_zeros(seed: int) -> _Population:
    """A rule over a published child column and a hidden parent value, zeros disclosive.

    The rule's verdict on a row follows the child column's cell and a parent value
    no count shows, so every pair of a verdict and a cell is possible. A reader who
    holds the rule's cells and the column's cells, and knows that every class
    holds no rows or at least ``MINIMUM``, can sometimes tell a pair holds none.
    """
    chance = random.Random(seed)
    classes = chance.choice([2, 2, 3])
    parent_values = 2
    combos = [(c, p) for c in range(classes) for p in range(parent_values)]
    while True:
        outcome = {combo: chance.choice([0, 1]) for combo in combos}
        if all({outcome[(c, p)] for p in range(parent_values)} == {0, 1} for c in range(classes)):
            break
    table = _TableShape(0, True, 2, (0,), (0,), None, tuple(outcome.items()))
    shape = _Shape(
        1,
        (classes,),
        (False,),
        (tuple(range(classes)),),
        ((parent_values,),),
        (table,),
        False,
        parent_nullable=False,
    )
    rows = []
    for c in range(classes):
        for p in range(parent_values):
            count = chance.choice([0, 0, chance.randint(10, 40), chance.randint(1, 60)])
            rows += [(((True,), (c,), ((p,),), (False,)), None, None) for _ in range(count)]
    if not rows:
        rows = [(((True,), (0,), ((0,),), (False,)), None, None)] * 20
    return _Population(shape, tuple(rows), (), False, False, True)


def _forced_zeros(population: _Population) -> List[Tuple[object, int]]:
    """The pairs of a verdict and a cell that every table a reader can picture leaves empty.

    The reader holds the rule's two cells and the column's cells, and knows that
    each pair holds no rows or at least ``MINIMUM``: every table with those sums
    and that knowledge is pictured, and a pair empty in all of them is forced.
    """
    shape = population.shape
    (table,) = shape.tables
    classes = shape.child_values[0]
    verdicts = [0, 1]
    pairs: Dict[Tuple[int, int], int] = {(s, c): 0 for s in verdicts for c in range(classes)}
    for atom, _, _ in population.rows:
        pairs[(_status(table, atom), atom[1][0])] += 1  # type: ignore[index]
    rows_of = [sum(pairs[(s, c)] for c in range(classes)) for s in verdicts]
    cols_of = [sum(pairs[(s, c)] for s in verdicts) for c in range(classes)]
    ok = lambda n: n == 0 or n >= MINIMUM  # noqa: E731
    always_zero = {pair: True for pair in pairs}
    found = False
    for first in itertools.product(*(range(cols_of[c] + 1) for c in range(classes - 1))):
        top = list(first) + [rows_of[0] - sum(first)]
        if top[-1] < 0 or top[-1] > cols_of[-1]:
            continue
        bottom = [cols_of[c] - top[c] for c in range(classes)]
        if any(n < 0 for n in bottom) or not all(ok(n) for n in top + bottom):
            continue
        found = True
        for c in range(classes):
            if top[c]:
                always_zero[(0, c)] = False
            if bottom[c]:
                always_zero[(1, c)] = False
    if not found:
        return []
    return [
        pair
        for pair, forced in always_zero.items()
        if forced and rows_of[pair[0]] and cols_of[pair[1]]
    ]


def _oracle(seed: int, population: Optional[_Population] = None) -> bool:
    """Draw a population, check it, and look for a small set the tables let a reader derive.

    The reader holds every count :func:`_equations` names and knows the
    declarations, so its unknowns are every class of rows they allow, empty or
    not. A set whose size the child's and the parent's own counts already give,
    less classes of no rows (:func:`_explained_by_own_counts`), is those counts'
    concern and not this check's, so only a set the tables make derivable counts
    against the rule. Returns whether the call was published. A failing assertion
    names its stage first: ``[agreement]``, ``[rows]``, ``[units]`` or ``[zeros]``.
    """
    if population is None:
        population = _population(seed)
    decision = _call(population)
    assert decision.published == (not _rule_fails(population)), f"[agreement] seed {seed}"
    if not decision.published:
        return False
    shape = population.shape
    if (
        population.zeros
        and len(shape.tables) == 1
        and shape.tables[0].parent
        and shape.child_values
    ):
        forced = (
            [
                pair
                for pair in _forced_zeros(population)
                if not _structural(shape)(
                    (0,),
                    (pair[0],),
                    (True,),
                    {
                        key: value
                        for key, value in zip(
                            _group_columns(shape, [0]), (pair[1], "known"), strict=True
                        )
                    },
                )
            ]
            if population is _population_for_zeros(seed)
            else []
        )
        assert not forced, f"[zeros] seed {seed}: the pairs {forced} are forced empty"
    unknowns = _unknowns(shape)
    equations = _equations(population, unknowns)
    counts = _counts(population, unknowns)
    own_rows = equations[sum(t.cells for t in shape.tables) :]
    own_columns = _columns(own_rows) if own_rows else None
    child_units, parent_units = _unit_sets(population, unknowns)
    sets = _derivable_sets(equations, len(unknowns), cap=40000)
    if len(sets) > 40000:
        found = _derivable_small(counts, equations, MINIMUM)
        assert found is None or _explained_by_own_counts(
            found, counts, own_columns
        ), f"[rows] seed {seed}: {[unknowns[i] for i in found or ()]}"
        return True
    for mask in sets:
        members = [i for i in range(len(unknowns)) if mask >> i & 1]
        rows = sum(counts[i] for i in members)
        if rows == 0:
            continue
        kinds = {unknowns[i][0] for i in members}
        joined = all(
            unknowns[i][0] == "parent" or unknowns[i][1][0][0]  # type: ignore[index]
            for i in members
        )
        short_of_units = (
            kinds == {"child"}
            and population.child_units
            and len(set().union(*(child_units[i] for i in members))) < MINIMUM
        ) or (
            population.parent_units
            and joined
            and (kinds == {"child"} or shape.one_to_one)
            and len(set().union(*(parent_units[i] for i in members))) < MINIMUM
        )
        if rows >= MINIMUM and not short_of_units:
            continue
        if _explained_by_own_counts(members, counts, own_columns):
            continue  # the child's and the parent's own counts give it back without a table
        stage = "rows" if rows < MINIMUM else "units"
        raise AssertionError(
            f"[{stage}] seed {seed}: the classes {[unknowns[i] for i in members]} hold "
            f"{rows} rows, and the tables let a reader derive them"
        )
    return True


def test_the_oracle_finds_a_rule_s_bounds_less_an_expression_s_bin() -> None:
    # The second review's population: a rule and an expression read the same
    # value. Every row that holds the rule lies in the bin, so the bin less the
    # holding cell counts the 3 rows in the bin that break the rule.
    variable = 0  # in the bin and holding, in the bin and breaking, below the bin
    rule = _TableShape(0, True, 2, (variable,), (), None, (((0,), 1), ((1,), 0), ((2,), 0)))
    expression = _TableShape(
        0, False, 1, (variable,), (), None, (((0,), 0), ((1,), 0), ((2,), BELOW))
    )
    shape = _Shape(1, (3,), (False,), ((0, 0, 0),), ((),), (rule, expression), False)
    rows = tuple(
        (((True,), (value,), ((),), (False,)), None, None)
        for value, count in ((0, 240), (1, 3), (2, 15))
        for _ in range(count)
    )
    population = _Population(shape, rows, (), False, False, False)
    unknowns = _unknowns(shape)
    assert _derivable_small(
        _counts(population, unknowns), _every_equation(shape, unknowns), MINIMUM
    )
    decision = _call(population)
    assert not decision.published
    assert "which read a common column" in decision.reason


def test_tables_that_read_no_common_column_are_not_crossed() -> None:
    # Two rules over different values: their cells cross freely, and a reader who
    # holds both tables' cells cannot tell how. A small cross of them is no set.
    first = _TableShape(0, True, 2, (0,), (), None, (((0,), 0), ((1,), 1)))
    second = _TableShape(0, True, 2, (1,), (), None, (((0,), 0), ((1,), 1)))
    shape = _Shape(1, (2, 2), (False, False), ((0, 0), (0, 0)), ((),), (first, second), False)
    counts = {(0, 0): 100, (0, 1): 3, (1, 0): 100, (1, 1): 100}
    rows = tuple(
        (((True,), values, ((),), (False,)), None, None)
        for values, count in counts.items()
        for _ in range(count)
    )
    population = _Population(shape, rows, (), False, False, False)
    assert _call(population).published
    unknowns = _unknowns(shape)
    assert (
        _derivable_small(_counts(population, unknowns), _every_equation(shape, unknowns), MINIMUM)
        is None
    )


def test_the_zeros_oracle_finds_a_split_a_hidden_parent_value_settles() -> None:
    # A population with a rule over two cells of a published column, whose
    # verdict a hidden parent value settles. Every low row breaks the rule: the
    # reader who knows each pair holds none or at least ten finds that pinned.
    table = _TableShape(
        0, True, 2, (0,), (0,), None, ((((0, 0)), 0), (((0, 1)), 1), (((1, 0)), 0), (((1, 1)), 1))
    )
    shape = _Shape(1, (2,), (False,), ((0, 1),), ((2,),), (table,), False)
    rows = tuple(
        [(((True,), (0,), ((0,),), (False,)), None, None)] * 15
        + [(((True,), (1,), ((1,),), (False,)), None, None)] * 20
    )
    population = _Population(shape, rows, (), False, False, True)
    assert _forced_zeros(population)
    assert not _call(population).published


@pytest.mark.parametrize("seed", range(12))
def test_the_oracle_agrees_with_plain_elimination(seed: int) -> None:
    chance = random.Random(seed)
    shape = _draw_shape(chance)
    unknowns = _unknowns(shape)
    equations = _every_equation(shape, unknowns)
    columns = _columns(equations)
    functionals = [[Fraction(value) for value in row] for row in equations]
    for _ in range(40):
        chosen = [i for i in range(len(unknowns)) if chance.random() < 0.4]
        target = [Fraction(int(i in chosen)) for i in range(len(unknowns))]
        assert (sum(columns[i] for i in chosen) == 0) == _spans(functionals, target)


def test_enough_draws_are_published_for_the_oracle_to_say_something() -> None:
    populations = [_population(seed) for seed in range(400)]
    published = [p for p in populations if _call(p).published]
    assert 40 <= len(published) <= 360
    assert any(p.shape.relationships == 2 for p in published)
    assert any(p.shape.one_to_one and p.lonely for p in published)
    assert any(len(p.shape.tables) > 1 for p in published)
    assert any(p.child_units for p in published)
    assert any(p.parent_units for p in published)
    assert any(p.zeros for p in published)
    assert any(p.shape.key_nulls for p in published)
    assert any(any(t.child or t.parent for t in p.shape.tables) for p in published)
    assert any(any(len(g) > 1 for g in _groups(p.shape)) for p in published)


@pytest.mark.parametrize("seed", range(400))
def test_no_small_set_is_derivable_from_what_a_reader_holds(seed: int) -> None:
    _oracle(seed)


@pytest.mark.parametrize("seed", range(300))
def test_no_small_set_is_derivable_for_tables_over_one_value(seed: int) -> None:
    _oracle(seed, _population_over_one_value(seed))


@pytest.mark.parametrize("seed", range(200))
def test_no_small_set_is_derivable_for_tables_over_a_key(seed: int) -> None:
    _oracle(seed, _population_over_a_key(seed))


@pytest.mark.parametrize("seed", range(200))
def test_no_small_set_is_derivable_for_tables_over_one_parent(seed: int) -> None:
    _oracle(seed, _population_over_one_parent(seed))


@pytest.mark.parametrize("seed", range(200))
def test_no_small_set_is_derivable_for_two_keys_of_one_parent(seed: int) -> None:
    _oracle(seed, _population_over_two_keys_of_one_parent(seed))


@pytest.mark.parametrize("seed", range(300))
def test_no_class_is_forced_empty_where_zeros_are_disclosive(seed: int) -> None:
    _oracle(seed, _population_for_zeros(seed))


def test_each_family_is_published_often_enough_to_say_something() -> None:
    for family, draws, least in (
        (_population_over_one_value, 300, 20),
        (_population_over_a_key, 200, 15),
        (_population_over_one_parent, 200, 15),
        (_population_over_two_keys_of_one_parent, 200, 15),
        (_population_for_zeros, 300, 20),
    ):
        published = sum(_call(family(seed)).published for seed in range(draws))
        assert published >= least, family.__name__


@pytest.mark.slow
def test_no_small_set_is_derivable_over_two_thousand_populations() -> None:
    # Two thousand keeps the package's own CI job inside its budget; the nightly
    # tier runs more.
    published = sum(_oracle(seed) for seed in range(400, 2400))
    assert published > 200


@pytest.mark.nightly
def test_no_small_set_is_derivable_over_the_nightly_draws() -> None:
    assert sum(_oracle(seed) for seed in range(2400, 7400)) > 500
    for family, start in (
        (_population_over_one_value, 300),
        (_population_over_a_key, 200),
        (_population_over_one_parent, 200),
        (_population_over_two_keys_of_one_parent, 200),
        (_population_for_zeros, 300),
    ):
        for seed in range(start, start + 2000):
            _oracle(seed, family(seed))
    for world in _TWO_BY_TWO.values():
        assert sum(_pins_nothing(seed, world) for seed in range(300, 5300)) > 150


# ---------------------------------------------------------------------------
# Zeros a reader pins from the decision
# ---------------------------------------------------------------------------


def _two_by_two(seed: int) -> Dict[Tuple[int, int], int]:
    """A two by two table of counts, some cells empty and some small."""
    chance = random.Random(seed)
    return {
        cell: chance.choice(
            [0, 0, chance.randint(10, 30), chance.randint(10, 30), chance.randint(1, 30)]
        )
        for cell in itertools.product((0, 1), repeat=2)
    }


def _pinned_by_the_decision(
    cells: Mapping[Tuple[int, int], int],
    world: Callable[[Mapping[Tuple[int, int], int]], RelationshipDecision],
) -> List[Tuple[int, int]]:
    """The cells a reader pins empty from the table's sums and the check's decision alone.

    The reader holds the row and column sums, which the published counts give,
    and knows the check: it pictures every table with those sums, keeps the
    ones the check publishes, and a cell empty in all of them, though its row
    and its column hold rows, is pinned.
    """
    row = (cells[(0, 0)] + cells[(0, 1)], cells[(1, 0)] + cells[(1, 1)])
    column = (cells[(0, 0)] + cells[(1, 0)], cells[(0, 1)] + cells[(1, 1)])
    empty_in_all = {cell: True for cell in cells}
    for first in range(max(0, row[0] - column[1]), min(row[0], column[0]) + 1):
        pictured = _split(first, row, column)
        if min(pictured.values()) < 0 or not world(pictured).published:
            continue
        for cell, count in pictured.items():
            empty_in_all[cell] = empty_in_all[cell] and count == 0
    return [
        cell for cell, empty in empty_in_all.items() if empty and row[cell[0]] and column[cell[1]]
    ]


def _pins_nothing(
    seed: int, world: Callable[[Mapping[Tuple[int, int], int]], RelationshipDecision]
) -> bool:
    """Assert a published world leaves no cell a reader pins empty; return whether it published."""
    cells = _two_by_two(seed)
    if not world(cells).published:
        return False
    pinned = _pinned_by_the_decision(cells, world)
    assert not pinned, f"[decision] seed {seed}: the cells {pinned} of {cells} are pinned empty"
    return True


#: The worlds a reader holds a two by two table's sums of, by the margins they cross.
_TWO_BY_TWO: Dict[str, Callable[[Mapping[Tuple[int, int], int]], RelationshipDecision]] = {
    "each_join": _joins_world,
    "a_key_with_no_table": _keys_world,
    "each_key_column": _key_columns_world,
}


@pytest.mark.parametrize("name", sorted(_TWO_BY_TWO))
def test_no_zero_is_pinned_by_the_decision(name: str) -> None:
    world = _TWO_BY_TWO[name]
    assert sum(_pins_nothing(seed, world) for seed in range(300)) >= 15, name


def _pinned_among(
    worlds: Sequence[Tuple[int, ...]], decide: Callable[[Tuple[int, ...]], RelationshipDecision]
) -> List[int]:
    """The counts the decision pins empty: empty wherever the check publishes, not everywhere."""
    published = [w for w in worlds if decide(w).published]
    return [
        i
        for i in range(len(worlds[0]))
        if published and all(w[i] == 0 for w in published) and any(w[i] for w in worlds)
    ]


def _reasons_pin_nothing(seed: int) -> bool:
    """A drawn reasons world: if it publishes, the decision pins no reason's count empty."""
    chance = random.Random(seed)
    world = tuple(
        chance.choice([0, 0, chance.randint(10, 30), chance.randint(1, 30)]) for _ in range(5)
    )
    if not _reasons_world(world).published:
        return False
    pinned = _pinned_among(_reasons_worlds(world), _reasons_world)
    assert not pinned, f"[decision] seed {seed}: the counts {pinned} of {world} are pinned empty"
    return True


def _parent_pins_nothing(seed: int) -> bool:
    """A drawn parent world: if it publishes, the decision pins no class of the joined rows empty."""
    chance = random.Random(seed)
    breaking = chance.choice([0, chance.randint(10, 30)])
    holding = chance.choice([chance.randint(10, 45), chance.randint(1, 45)])
    low = chance.choice([0, holding, chance.randint(0, holding)])

    def decide(world: Tuple[int, ...]) -> RelationshipDecision:
        return _parent_world(world[0], verdicts=(breaking, holding))

    if not decide((low,)).published:
        return False
    worlds = [(x, holding - x) for x in range(holding + 1)]
    pinned = _pinned_among(worlds, lambda w: decide((w[0],)))
    assert not pinned, f"[decision] seed {seed}: the classes {pinned} are pinned empty"
    return True


def test_no_reason_is_pinned_by_the_decision() -> None:
    assert sum(_reasons_pin_nothing(seed) for seed in range(300)) >= 5


def test_no_parent_class_is_pinned_by_the_decision() -> None:
    assert sum(_parent_pins_nothing(seed) for seed in range(300)) >= 5


def test_a_parent_column_is_labelled_by_its_parent_alone_and_a_key_as_its_child() -> None:
    join = Join(to="store_sales", keys=(("sr_ticket_number", "ss_ticket_number"),))
    assert parent_label(join, "ss_ticket_number") == child_label("sr_ticket_number")
    assert parent_label(join, "ss_quantity") == "parent:store_sales:ss_quantity"
    other_keys = Join(to="store_sales", keys=(("sr_reason_sk", "ss_reason_sk"),))
    # Two joins to one parent, on two keys of it, may reach one row: one label.
    assert parent_label(other_keys, "ss_quantity") == parent_label(join, "ss_quantity")


def test_a_join_nested_inside_another_to_one_parent_is_left_out() -> None:
    # A on the date key, B on the date key and the year: wherever B joins, it
    # reaches A's row, so the parent's columns hold one value under two labels.
    by_date = Join(to="date_dim", keys=(("sr_returned_date_sk", "d_date_sk"),))
    by_date_and_year = Join(
        to="date_dim", keys=(("sr_returned_date_sk", "d_date_sk"), ("sr_year", "d_year"))
    )
    elsewhere = Join(to="store_sales", keys=(("sr_returned_date_sk", "ss_sold_date_sk"),))
    assert nested_joins([by_date, by_date_and_year, elsewhere]) == frozenset({1})
    assert nested_joins([by_date, by_date]) == frozenset()
    assert nested_joins([by_date_and_year, elsewhere]) == frozenset()


@pytest.mark.parametrize(
    "keys",
    [(), (("a", "x"), ("b", "x")), (("a", "x"), ("a", "y"))],
    ids=["no pair", "one parent column twice", "one child column twice"],
)
def test_a_join_pairs_each_key_column_with_one_other(keys: Tuple[Tuple[str, str], ...]) -> None:
    with pytest.raises(ValueError, match="pairs each key column with one other"):
        Join(to="parent", keys=keys)


# ---------------------------------------------------------------------------
# The audit: every world a reader can picture, the check's decision included
# ---------------------------------------------------------------------------
#
# The oracles above hold the published counts as equations. A reader also knows the
# check and sees its decision: a call that publishes says the world is one the check
# publishes. A decision leaks unless the reader could have reached it from what it
# already holds (Kenthapadi, Mishra and Nissim, "Simulatable auditing", PODS 2005).
# So the audit pictures, in tiny calls, every world that gives the same published
# counts and that the check publishes, as an audit of cell suppression computes the
# interval each withheld cell may lie in, and asks of every set the rule forms
# whether those worlds pin it: a count of 1 to ``minimum - 1`` rows, or, where zeros
# are disclosive, no rows in a set whose published margins all hold some.

#: The most worlds the audit pictures for one call. Past it the call is not judged.
_MOST_WORLDS = 20_000

#: Whether a count may be written: a count's own check, as `_equations` holds it.
_Publishable = Callable[[int], bool]


@dataclass(frozen=True)
class _Call:
    """A tiny call: its tables, and every class of rows the declarations allow, as the check takes them.

    A class is one child row, with the parent rows it brings to a relationship whose
    parents each join at most one child, or one such parent row that no child joins
    (no child row). A world counts each class's rows.
    """

    tables: Tuple[RelationshipTable, ...]
    relationships: int
    classes: Tuple[Tuple[Optional[ChildRow], Tuple[ParentRow, ...]], ...]
    keys: Tuple[Tuple[str, ...], ...]
    structural: Optional[Callable[..., bool]] = None
    domains: Tuple[Tuple[str, Tuple[Hashable, ...]], ...] = ()
    joins: Tuple[Join, ...] = ()


#: A count, by its weight on each class of a call.
_Vector = Tuple[int, ...]


def _dot(vector: _Vector, world: Sequence[int]) -> int:
    return sum(weight * count for weight, count in zip(vector, world, strict=True))


def _decide(
    call: _Call,
    world: Sequence[int],
    *,
    minimum: int,
    zeros: bool,
    rounding: Callable[[int], int],
) -> RelationshipDecision:
    """The check's decision on a world, through the module so a test may stand a mutant in."""
    rows = [
        row
        for (row, _), count in zip(call.classes, world, strict=True)
        if row is not None
        for _ in range(count)
    ]
    parents = [
        parent
        for (_, brought), count in zip(call.classes, world, strict=True)
        for parent in brought
        for _ in range(count)
    ]
    return relationship_tables.check_relationships(
        call.tables,
        rows,
        relationships=call.relationships,
        minimum_cell=minimum,
        zeros_disclosive=zeros,
        round_count=rounding,
        parents=parents,
        structural=call.structural,
        keys=call.keys or None,
        parent_domains={label: values for label, values in call.domains} or None,
        without_noise=True,
        joins=list(call.joins) or None,
    )


def _child_class(row: ChildRow, tables: Sequence[RelationshipTable], label: str) -> Hashable:
    """A row's class on a child column some table reads, from that table's facets."""
    for position, table in enumerate(tables):
        reads = sorted(table.reads)
        if label in reads:
            return row.facets[position][reads.index(label)]
    raise KeyError(label)


def _margins(call: _Call) -> Dict[Tuple[object, ...], _Vector]:
    """Every one-way count a reader can name, by name: the published ones and their complements.

    The row count, each relationship's joined rows and the rest, each class of each
    child column a table reads and of each key column, each table's cells and its
    counted rows, and, for a relationship whose parents each join one child at most,
    its parent rows, those a child joins and the rest, and each class of each parent
    column the tables read.
    """
    found: Dict[Tuple[object, ...], List[int]] = {}

    def add(name: Tuple[object, ...], index: int, weight: int = 1) -> None:
        found.setdefault(name, [0] * len(call.classes))[index] += weight

    for index, (row, brought) in enumerate(call.classes):
        for parent in brought:
            r = parent.relationship
            add(("parents", r), index)
            add(("parents with a child" if parent.has_child else "parents with none", r), index)
            for position, value in enumerate(parent.facets):  # type: ignore[arg-type]
                add(("parent column", r, position, value), index)
        if row is None:
            continue
        add(("rows",), index)
        for r, joined in enumerate(row.joins):
            add(("joined" if joined else "not joined", r), index)
        for t, status in enumerate(row.statuses):
            if not isinstance(status, str):
                add(("cell", t, status), index)
                add(("counted", t), index)
        labels = {label for table in call.tables for label in table.reads}
        for label in sorted(label for label in labels if label.startswith("child:")):
            add(("column", label, _child_class(row, call.tables, label)), index)
        for r, names in enumerate(call.keys):
            for name, value in zip(names, row.keys[r], strict=True):
                add(("column", name, value), index)
    width = len(call.classes)
    every = {name: tuple(vector) for name, vector in found.items()}
    # A count no class holds is zero in every world, and a name nobody holds is that count.
    return {name: every.get(name, (0,) * width) for name in every}


#: The counts the profile publishes beside the tables, which a reader holds where their
#: own check lets them out: the row count, the joined counts, the columns' and the keys'
#: classes, and a one-to-one relationship's parent rows and their classes.
_HELD = ("rows", "joined", "column", "parents", "parents with a child", "parent column")


def _sets(call: _Call) -> List[Tuple[str, _Vector, List[Tuple[object, ...]]]]:
    """Every set the rule forms, worked out from the classes alone: its name, its rows, its margins.

    The margins are the published one-way counts the set lies in: a cell's own count,
    each join, each child column's and key column's class, and each counted table.
    A reason's count, and a parent column's classes over the joined rows, are never
    published, so they are no margin. A cell is its own margin.
    """
    width = len(call.classes)
    tables = call.tables
    sets: Dict[Tuple[object, ...], List[int]] = {}
    margins: Dict[Tuple[object, ...], List[Tuple[object, ...]]] = {}

    def add(name: Tuple[object, ...], index: int, names: List[Tuple[object, ...]]) -> None:
        sets.setdefault(name, [0] * width)[index] += 1
        margins.setdefault(name, names)

    def of_status(t: int, status: object) -> List[Tuple[object, ...]]:
        if status == NO_PARENT:
            return [("not joined", tables[t].relationship)]
        if status == COUNTED:
            return [("counted", t)]
        return [] if isinstance(status, str) else [("cell", t, status)]

    def of_joins(joins: Tuple[bool, ...]) -> List[Tuple[object, ...]]:
        return [("joined" if joined else "not joined", r) for r, joined in enumerate(joins)]

    # Groups by a chain of common columns, worked out here apart from the check's own code: a
    # parent column a join matches on is that join's child key, read through any join.
    same = {
        f"parent:{join.to}:{parent}": child_label(child)
        for join in call.joins
        for child, parent in join.keys
    }

    def columns(table: RelationshipTable) -> Set[str]:
        return {same.get(label, label) for label in table.reads}

    groups: List[Set[int]] = []
    for position, table in enumerate(tables):
        linked = [g for g in groups if any(columns(tables[m]) & columns(table) for m in g)]
        merged = {position}.union(*linked) if linked else {position}
        groups = [g for g in groups if g not in linked] + [merged]
    for index, (row, brought) in enumerate(call.classes):
        for parent in brought:
            name = ("parent class", parent.relationship, parent.has_child, parent.facets)
            names: List[Tuple[object, ...]] = [
                (
                    "parents with a child" if parent.has_child else "parents with none",
                    parent.relationship,
                )
            ]
            names += [
                ("parent column", parent.relationship, position, value)
                for position, value in enumerate(parent.facets)  # type: ignore[arg-type]
            ]
            add(name, index, names)
        if row is None:
            continue
        for t, status in enumerate(row.statuses):
            if not isinstance(status, str):
                add(("cell", t, status), index, [])
        for members in (sorted(g) for g in groups):
            columns: List[Tuple[object, Hashable]] = []
            for m in members:
                reads = sorted(tables[m].reads)
                for place, label in enumerate(reads):
                    key = label if label.startswith("child:") else (tables[m].relationship, label)
                    if all(key != seen for seen, _ in columns):
                        columns.append((key, row.facets[m][place]))
            statuses = tuple(row.statuses[m] for m in members)
            name = ("group class", tuple(members), statuses, row.joins, tuple(columns))
            names = [n for m, s in zip(members, statuses, strict=True) for n in of_status(m, s)]
            names += of_joins(row.joins)
            names += [("column", key, value) for key, value in columns if isinstance(key, str)]
            add(name, index, names)
        pattern = tuple(s if isinstance(s, str) else COUNTED for s in row.statuses)
        name = ("class across", row.joins, row.keys, pattern)
        names = of_joins(row.joins) + [n for t, s in enumerate(pattern) for n in of_status(t, s)]
        names += [
            ("column", label, value)
            for labels, values in zip(call.keys, row.keys, strict=True)
            for label, value in zip(labels, values, strict=True)
        ]
        add(name, index, names)
    return [(repr(name), tuple(vector), margins[name]) for name, vector in sets.items()]


def _worlds(
    constraints: Sequence[Tuple[_Vector, FrozenSet[int]]], width: int
) -> Optional[List[Tuple[int, ...]]]:
    """Every world whose counts take allowed values: each constraint a vector and its totals.

    A depth-first walk over the classes, each count bounded by what the constraints it
    lies in still allow, and each constraint checked once its last class is counted.
    ``None`` past :data:`_MOST_WORLDS`.
    """
    within = [[(c, v[i]) for c, (v, _) in enumerate(constraints) if v[i]] for i in range(width)]
    assert all(within), "every class lies in some count a reader holds"
    closing: Dict[int, List[int]] = {}
    for c, (vector, allowed) in enumerate(constraints):
        placed = [i for i in range(width) if vector[i]]
        if placed:
            closing.setdefault(placed[-1], []).append(c)
        elif 0 not in allowed:
            return []
    tops = [max(allowed) for _, allowed in constraints]
    partial = [0] * len(constraints)
    world = [0] * width
    found: List[Tuple[int, ...]] = []

    def walk(i: int) -> bool:
        if i == width:
            found.append(tuple(world))
            return len(found) <= _MOST_WORLDS
        top = min((tops[c] - partial[c]) // weight for c, weight in within[i])
        for count in range(top + 1):
            for c, weight in within[i]:
                partial[c] += count * weight
            world[i] = count
            if all(partial[c] in constraints[c][1] for c in closing.get(i, ())):
                if not walk(i + 1):
                    return False
            for c, weight in within[i]:
                partial[c] -= count * weight
        world[i] = 0
        return True

    return found if walk(0) else None


def _audit(
    call: _Call,
    world: Sequence[int],
    *,
    minimum: int,
    zeros: bool,
    rounding: Callable[[int], int] = lambda n: n,
    name: str = "",
) -> Optional[bool]:
    """Audit one world: whether it published, ``None`` where it has too many worlds to picture.

    The walks take every count of :data:`_HELD` as published, so a profiler publishes
    each beside the tables, where its own check lets it out, or withholds the tables
    (PROFILE-SPEC section 3). A reader of a published call so holds the tables' rounded
    cells and each of those counts, rounded the same way. It pictures every world with
    those counts and keeps those the check publishes. A set the rule forms that those worlds pin at 1 to ``minimum - 1`` rows
    fails ``[small]``; one they pin empty where zeros are disclosive, though each of
    its published margins holds rows, fails ``[zero]``.
    """
    decision = _decide(call, world, minimum=minimum, zeros=zeros, rounding=rounding)
    if not decision.published:
        return False

    def publishable(count: int) -> bool:
        if count == 0:
            return not zeros
        return count >= minimum and rounding(count) > 0

    width = len(call.classes)
    margins = _margins(call)
    held = {label: vector for label, vector in margins.items() if label[0] in _HELD}
    if not all(publishable(_dot(vector, world)) for vector in held.values()):
        return False  # the profiler withholds the tables beside a count it cannot publish
    top = 2 * _dot(margins.get(("rows",), (0,) * width), world) + 2 * minimum + 10
    constraints: List[Tuple[_Vector, FrozenSet[int]]] = []
    for vector in held.values():
        count = _dot(vector, world)
        allowed = {n for n in range(top + 1) if publishable(n) and rounding(n) == rounding(count)}
        constraints.append((vector, frozenset(allowed)))
    for t, cells in enumerate(decision.rounded):
        for j, written in enumerate(cells):
            vector = margins.get(("cell", t, j), (0,) * width)
            allowed = {n for n in range(top + 1) if rounding(n) == written}
            constraints.append((vector, frozenset(allowed)))
    possible = _worlds(constraints, width)
    if possible is None:
        return None
    assert tuple(world) in possible, f"[audit] {name}: the world is not among those it pictures"
    consistent = [
        w
        for w in possible
        if _decide(call, w, minimum=minimum, zeros=zeros, rounding=rounding).published
    ]
    for label, vector, names in _sets(call):
        values = {_dot(vector, w) for w in consistent}
        if len(values) != 1:
            continue
        (value,) = values
        if 1 <= value < minimum:
            raise AssertionError(f"[small] {name}: {label} is pinned at {value} rows")
        protected = all(_dot(margins[n], world) > 0 for n in names if n in margins)
        if value == 0 and zeros and protected:
            raise AssertionError(f"[zero] {name}: {label} is pinned empty")
    return True


def _lives(call: _Call, *, minimum: int, zeros: bool, name: str = "") -> bool:
    """Assert a world in which every class holds ``minimum`` rows publishes; whether it was asked.

    Every set the rule forms then holds rows enough, so a check that withholds it asks for
    a class the declarations rule out. Not asked where zeros are disclosive and some cell
    no class reaches, since that cell is empty in every world.
    """
    margins = _margins(call)
    if zeros and any(
        ("cell", t, j) not in margins
        for t, table in enumerate(call.tables)
        for j in range(table.cells)
    ):
        return False
    world = (minimum,) * len(call.classes)
    decision = _decide(call, world, minimum=minimum, zeros=zeros, rounding=lambda n: n)
    assert decision.published, f"[lives] {name}: withheld, {decision.reason}"
    return True


def _declared(shape: _Shape) -> Callable[..., bool]:
    """The declarations' own zeros, as a profiler states them: nothing about a joined row's key.

    A joined row's key is never NULL, and the check knows it; a profiler's `structural`
    need not say so, so this one says nothing of it, and the check must keep from
    asking for such a row itself.
    """
    exact = _structural(shape)
    labels = _key_labels(shape)

    def ruled_out(
        members: Tuple[int, ...],
        statuses: Tuple[object, ...],
        joins: Tuple[bool, ...],
        columns: Dict[object, Hashable],
    ) -> bool:
        for r, names in enumerate(labels):
            if joins[r] and any(n in columns and columns[n] is None for n in names):
                return False
        return exact(members, statuses, joins, columns)

    return ruled_out


@functools.lru_cache(maxsize=None)
def _call_of(shape: _Shape) -> _Call:
    """A drawn shape as a tiny call: one class per class of rows its declarations allow."""
    classes: List[Tuple[Optional[ChildRow], Tuple[ParentRow, ...]]] = []
    for kind, value in _unknowns(shape):
        if kind == "parent":
            classes.append((None, (ParentRow(0, False, _parent_facets(shape, value)),)))  # type: ignore[arg-type]
            continue
        atom: _Atom = value  # type: ignore[assignment]
        row = ChildRow(
            joins=atom[0],
            statuses=tuple(_status(t, atom) for t in shape.tables),  # type: ignore[arg-type]
            facets=tuple(_facets(shape, t, atom) for t in shape.tables),
            keys=_key_classes(shape, atom),
        )
        brought: Tuple[ParentRow, ...] = ()
        if shape.one_to_one and atom[0][0]:
            brought = (ParentRow(0, True, _parent_facets(shape, atom[2][0])),)
        classes.append((row, brought))
    domains = tuple(
        sorted(
            (label, tuple(sorted(values, key=repr)))
            for label, values in _parent_domain_of(shape).items()
        )
    )
    return _Call(
        tuple(_tables(shape)),
        shape.relationships,
        tuple(classes),
        _key_labels(shape),
        _declared(shape),
        domains,
        tuple(_join(shape, r) for r in range(shape.relationships)),
    )


def _tiny_shape(chance: random.Random) -> _Shape:
    """A drawn shape small enough to picture every world of: two tables at most, few classes."""
    while True:
        if chance.random() < 0.25:
            shape = _key_shape(chance)
        else:
            shape = _draw_shape(chance)
        if len(shape.tables) <= 2 and len(_unknowns(shape)) <= 14:
            return shape


def _key_shape(chance: random.Random) -> _Shape:
    """Tables over a child's foreign key and its parent's key, the key optional or not."""
    values = chance.choice([1, 2])
    tables = []
    for _ in range(chance.choice([1, 2])):
        rule = chance.random() < 0.5
        cells = 2 if rule else chance.choice([1, 2])
        child, parent = ((0,), ()) if chance.random() < 0.5 else ((), (0,))
        choices: Tuple[object, ...] = (0, 1) if rule else tuple(range(cells)) + (BELOW, ABOVE)
        outcome = tuple(((v,), chance.choice(choices)) for v in range(values))
        tables.append(_TableShape(0, rule, cells, child, parent, None, outcome))
    partition = tuple(range(values)) if chance.random() < 0.5 else tuple(0 for _ in range(values))
    return _Shape(
        1,
        (values,),
        (chance.random() < 0.6,),
        (partition,),
        ((values,),),
        tuple(tables),
        chance.random() < 0.3,
        keys=((0, 0),),
        parent_nullable=False,
    )


def _tiny_world(seed: int) -> Tuple[_Call, Tuple[int, ...], int, bool]:
    """A drawn tiny call and a world of it: a few classes hold ``minimum`` rows each, a few one more."""
    chance = random.Random(seed)
    call = _call_of(_tiny_shape(chance))
    minimum = chance.choice([2, 2, 3])
    zeros = chance.random() < 0.5
    world = [0] * len(call.classes)
    children = [i for i, (row, _) in enumerate(call.classes) if row is not None]
    lonely = [i for i, (row, _) in enumerate(call.classes) if row is None]
    holding = chance.sample(children, min(len(children), chance.randint(1, 8 // minimum)))
    for index in holding:
        world[index] += minimum
    for _ in range(chance.choice([0, 0, 1, 2])):
        world[chance.choice(holding)] += 1
    for index in chance.sample(lonely, min(len(lonely), chance.choice([0, 1, 2]))):
        world[index] += minimum
    return call, tuple(world), minimum, zeros


def _audit_seed(seed: int) -> Optional[bool]:
    call, world, minimum, zeros = _tiny_world(seed)
    return _audit(call, world, minimum=minimum, zeros=zeros, name=f"seed {seed}")


def _lives_seed(seed: int) -> bool:
    call, _, minimum, zeros = _tiny_world(seed)
    return _lives(call, minimum=minimum, zeros=zeros, name=f"seed {seed}")


def _classes(
    rows: Sequence[ChildRow],
) -> Tuple[Tuple[Optional[ChildRow], Tuple[ParentRow, ...]], ...]:
    return tuple((row, ()) for row in rows)


def _reasons_call() -> _Call:
    """The reasons probe's call: one bin, a published low and high column, no reason's count."""
    table = RelationshipTable(
        "sale/expression:0", 0, 1, frozenset({child_label("x")}), frozenset({BELOW, ABOVE})
    )

    def ruled_out(members, statuses, joins, columns) -> bool:  # type: ignore[no-untyped-def]
        return statuses == (BELOW,) and columns.get("child:x") == "high"

    atoms = [(0, "low"), (0, "high"), (BELOW, "low"), (ABOVE, "low"), (ABOVE, "high")]
    rows = [ChildRow((True,), (status,), ((cell,),), (("known",),)) for status, cell in atoms]  # type: ignore[arg-type]
    return _Call((table,), 1, _classes(rows), ((child_label("k"),),), ruled_out)


def _parent_call() -> _Call:
    """The parent probe's call: a rule over a parent column whose classes over joined rows no count shows."""
    table = RelationshipTable(
        "sale/rule:p_under_100", 0, 2, frozenset({"parent:sales:p"}), NO_REASON
    )

    def ruled_out(members, statuses, joins, columns) -> bool:  # type: ignore[no-untyped-def]
        return statuses == (0,) and columns.get((0, "parent:sales:p")) == "low"

    atoms = [(0, "high"), (1, "low"), (1, "high")]
    rows = [ChildRow((True,), (status,), ((cell,),), (("known",),)) for status, cell in atoms]
    domains = (("parent:sales:p", ("high", "low")),)
    return _Call((table,), 1, _classes(rows), ((child_label("k"),),), ruled_out, domains)


def _joins_call() -> _Call:
    """The joins probe's call: one table on each of two relationships, each reading its own key."""
    first = RelationshipTable("sale/expression:0", 0, 1, frozenset({child_label("k0")}), NO_REASON)
    second = RelationshipTable(
        "customer/expression:0", 1, 1, frozenset({child_label("k1")}), NO_REASON
    )
    rows = [
        ChildRow(
            (bool(i), bool(j)),
            (0 if i else NO_PARENT, 0 if j else NO_PARENT),
            (("x",), ("y",)),
            (("x",), ("y",)),
        )
        for i, j in itertools.product((0, 1), repeat=2)
    ]
    keys = ((child_label("k0"),), (child_label("k1"),))
    joins = (Join("sale", (("k0", "k0"),)), Join("customer", (("k1", "k1"),)))
    return _Call((first, second), 2, _classes(rows), keys, joins=joins)


def _optional_key_call() -> _Call:
    """An optional key: rows that join none hold a NULL key or one that finds no parent."""
    rows = [
        ChildRow((False,), (NO_PARENT,), ((),), ((None,),)),
        ChildRow((False,), (NO_PARENT,), ((),), (("known",),)),
        ChildRow((True,), (0,), ((),), (("known",),)),
        ChildRow((True,), (1,), ((),), (("known",),)),
    ]
    return _Call((RULE,), 1, _classes(rows), ((child_label("k"),),))


def _parent_rows_call() -> _Call:
    """A one-to-one relationship whose rule is not covered exactly where the parent column is NULL.

    The table's rows left out are the joined rows on a NULL parent, so the parent's
    own NULL count, less them, counts the parents that no child joins and that hold a
    NULL: a class of parent rows a reader can count.
    """
    table = RelationshipTable(
        "sale/rule:0", 0, 2, frozenset({"parent:sales:p"}), frozenset({NOT_COVERED})
    )

    def ruled_out(members, statuses, joins, columns) -> bool:  # type: ignore[no-untyped-def]
        if (0, "parent:sales:p") not in columns:
            return False
        return (statuses[0] == NOT_COVERED) != (columns[(0, "parent:sales:p")] is None)

    def joined(status: object, value: Hashable) -> Tuple[Optional[ChildRow], Tuple[ParentRow, ...]]:
        row = ChildRow((True,), (status,), ((value,),), (("known",),))  # type: ignore[arg-type]
        return row, (ParentRow(0, True, (value,)),)

    classes = (
        joined(0, "known"),
        joined(1, "known"),
        joined(NOT_COVERED, None),
        (None, (ParentRow(0, False, ("known",)),)),
        (None, (ParentRow(0, False, (None,)),)),
    )
    domains = (("parent:sales:p", (None, "known")),)
    return _Call((table,), 1, classes, ((child_label("k"),),), ruled_out, domains)


def _two_keys_call() -> _Call:
    """Orders reach one customer by account number and by id; each join's rule reads the account."""
    by_account = Join("customers", (("account_no", "account_no"),))
    by_id = Join("customers", (("customer_id", "customer_id"),))
    first = RelationshipTable(
        "by_account/rule:under_10", 0, 2, frozenset({parent_label(by_account, "account_no")})
    )
    second = RelationshipTable(
        "by_id/rule:under_15", 1, 2, frozenset({parent_label(by_id, "account_no")})
    )
    rows = [
        ChildRow((True, True), statuses, (("known",), ("known",)), (("known",), ("known",)))
        for statuses in ((1, 1), (0, 1), (0, 0))
    ]
    domains = ((parent_label(by_id, "account_no"), ("known",)),)
    joins = (by_account, by_id)
    keys = ((child_label("account_no"),), (child_label("customer_id"),))
    return _Call((first, second), 2, _classes(rows), keys, None, domains, joins)


def _null_key_call() -> _Call:
    """A rule over its own key column, with NULL keys and keys that find no parent."""
    table = RelationshipTable("sale/rule:0", 0, 2, frozenset({child_label("k")}), NO_REASON)
    rows = [
        ChildRow((True,), (0,), (("known",),), (("known",),)),
        ChildRow((True,), (1,), (("known",),), (("known",),)),
        ChildRow((False,), (NO_PARENT,), ((None,),), ((None,),)),
        ChildRow((False,), (NO_PARENT,), (("known",),), (("known",),)),
    ]
    return _Call((table,), 1, _classes(rows), ((child_label("k"),),))


def _operand_key_call() -> _Call:
    """An expression whose operand is another relationship's key, NULL exactly where that key is."""
    table = RelationshipTable(
        "sale/expression:0", 0, 1, frozenset({child_label("k1")}), frozenset({CHILD_NULL})
    )

    def ruled_out(members, statuses, joins, columns) -> bool:  # type: ignore[no-untyped-def]
        return (statuses[0] == CHILD_NULL) != (columns.get("child:k1") is None)

    rows = [
        ChildRow((True, True), (0,), (("known",),), (("k",), ("known",))),
        ChildRow((True, False), (0,), (("known",),), (("k",), ("known",))),
        ChildRow((True, False), (CHILD_NULL,), ((None,),), (("k",), (None,))),
    ]
    keys = ((child_label("k0"),), (child_label("k1"),))
    joins = (Join("sale", (("k0", "k0"),)), Join("customer", (("k1", "k1"),)))
    return _Call((table,), 2, _classes(rows), keys, ruled_out, joins=joins)


#: Worlds the reviews of this rule found a leak in, each a call and the world a reader
#: holds the counts of, with the threshold and whether zeros are disclosive.
_PROBES: Dict[str, Tuple[Callable[[], _Call], Tuple[int, ...], int, bool]] = {
    "a reason no row holds": (_reasons_call, (30, 30, 15, 0, 0), 10, True),
    "a parent class over the joined rows": (_parent_call, (15, 0, 15), 10, True),
    "joins that cross in no rows": (_joins_call, (0, 20, 15, 0), 10, True),
    "an optional key with no dangling value": (_optional_key_call, (15, 0, 60, 60), 10, True),
    "parent rows with no child and a NULL": (_parent_rows_call, (40, 40, 20, 30, 0), 10, True),
    "a parent key read through another join": (_two_keys_call, (40, 3, 40), 10, False),
}

#: Calls a reader may picture every class of holding rows of: the check must publish them.
_LIVING: Dict[str, Callable[[], _Call]] = {
    "a rule over its own key": _null_key_call,
    "an operand that is another key": _operand_key_call,
    "a reason no row holds": _reasons_call,
    "a parent class over the joined rows": _parent_call,
    "parent rows with no child and a NULL": _parent_rows_call,
}


def _probe(name: str) -> Optional[bool]:
    make, world, minimum, zeros = _PROBES[name]
    return _audit(make(), world, minimum=minimum, zeros=zeros, name=name)


def _probe_lives(name: str) -> bool:
    return _lives(_LIVING[name](), minimum=10, zeros=True, name=name)


#: Each mutant undoes one thing the rule needs: the functions it rewrites, each with
#: the line it replaces and the line it puts in.
_MUTANTS: Dict[str, Tuple[Tuple[str, str, str], ...]] = {
    "statuses from the rows": (
        (
            "_group_zero",
            "statuses = [_statuses_of(tables[member]) for member in layout.members]",
            "statuses = [sorted({key[0][i] for key in held}, key=repr) "
            "for i in range(len(layout.members))]",
        ),
    ),
    "parent classes from the joined rows": (
        (
            "_group_zero",
            "joined_values.append(sorted(domains[key[1]], key=repr))",
            "joined_values.append(sorted({held_key[2][j] for held_key in held}, key=repr))",
        ),
    ),
    "a joined row with a NULL key asked for": (
        ("_group_zero", "for labels in (keys or ())", "for labels in ()"),
    ),
    "the walk across ignores the declarations": (
        (
            "_across_zero",
            "if structural is not None and structural(every, tuple(pattern), joins, by_label):",
            "if False:",
        ),
    ),
    "joins walked as rows hold them": (
        (
            "_group_zero",
            "for joined in product(*flags):",
            "for joined in sorted({k[1] for k in held}):",
        ),
        (
            "_across_zero",
            "for joins in product(*flags):",
            "for joins in sorted({k[0] for k in held}):",
        ),
    ),
    "the walk across only for two groups or more": (
        ("_across_zero", "if not groups or not held:", "if len(groups) < 2 or not held:"),
    ),
    "a class of parent rows of no rows let out": (
        ("check_relationships", "failure = _parent_zero(parent_classes)", 'failure = ""'),
    ),
    "a parent key read through another join is another column": (
        (
            "check_relationships",
            "groups = _linked(tables, _one_column(joins or ()))",
            "groups = _linked(tables)",
        ),
    ),
}


def _mutate(monkeypatch: pytest.MonkeyPatch, mutant: str) -> None:
    """Stand *mutant* in for the check's own functions, for this test only."""
    for function, old, new in _MUTANTS[mutant]:
        source = textwrap.dedent(inspect.getsource(getattr(relationship_tables, function)))
        assert source.count(old) == 1, f"{mutant}: {function} no longer holds the line it rewrites"
        namespace = dict(vars(relationship_tables))
        # Compiled here, the source keeps this module's future import, as the package's has.
        code = compile(source.replace(old, new), relationship_tables.__file__, "exec")
        exec(code, namespace)  # the module's own source, one line rewritten
        monkeypatch.setattr(relationship_tables, function, namespace[function])


def _audit_finds_something(seeds: Iterable[int]) -> bool:
    """Whether any probe, any living call or any drawn tiny call fails its audit."""
    try:
        for name in _PROBES:
            _probe(name)
        for name in _LIVING:
            _probe_lives(name)
        for seed in seeds:
            _audit_seed(seed)
            _lives_seed(seed)
    except AssertionError:
        return True
    return False


@pytest.mark.parametrize("name", sorted(_PROBES))
def test_a_probe_s_world_pins_nothing_once_published(name: str) -> None:
    assert _probe(name) is not None


@pytest.mark.parametrize("name", sorted(_LIVING))
def test_a_probe_whose_every_class_holds_rows_publishes(name: str) -> None:
    assert _probe_lives(name)


@pytest.mark.parametrize("seed", range(160))
def test_a_published_tiny_call_pins_nothing_the_rule_protects(seed: int) -> None:
    _audit_seed(seed)


@pytest.mark.parametrize("seed", range(160))
def test_a_tiny_call_whose_every_class_holds_rows_publishes(seed: int) -> None:
    _lives_seed(seed)


def test_the_audit_judges_enough_tiny_calls_to_say_something() -> None:
    outcomes = [_audit_seed(seed) for seed in range(160)]
    assert sum(outcome is True for outcome in outcomes) >= 25
    assert sum(outcome is None for outcome in outcomes) <= 8
    calls = [_tiny_world(seed) for seed in range(160)]
    assert any(call.keys and call.keys[0] != (child_label("key0"),) for call, *_ in calls)
    assert any(call.relationships == 2 for call, *_ in calls)
    assert any(any(row is None for row, _ in call.classes) for call, *_ in calls)
    assert sum(_lives_seed(seed) for seed in range(160)) >= 80


@pytest.mark.parametrize("mutant", sorted(_MUTANTS))
def test_the_audit_catches_each_mutant(mutant: str, monkeypatch: pytest.MonkeyPatch) -> None:
    assert not _audit_finds_something(range(40))
    _mutate(monkeypatch, mutant)
    assert _audit_finds_something(range(40)), mutant


@pytest.mark.nightly
def test_the_audit_over_the_nightly_draws() -> None:
    outcomes = [_audit_seed(seed) for seed in range(160, 4160)]
    assert sum(outcome is True for outcome in outcomes) >= 600
    assert sum(_lives_seed(seed) for seed in range(160, 4160)) >= 2000
