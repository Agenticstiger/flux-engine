# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A fidelity block's ``relationships`` (ADR 0011, step 3) and the two helpers that measure them.

The grammar is read against two small stand-ins, one for the child expose
(:class:`~flux_stats.fidelity.ExposeSchema`) and one for what the contract says
about it (:class:`~flux_stats.fidelity.RelationsSchema`), so nothing here needs
the engine. Each refusal the specification names has a test of its own, and each
names the smallest thing that is wrong.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
from typing import Any, Callable, Dict, FrozenSet, Mapping, Optional

import pytest

from flux_stats.errors import FluxError
from flux_stats.expressions import encoded_edges, expression_bin, expression_value
from flux_stats.fidelity import (
    DeclaredExpose,
    ExpressionDeclaration,
    RelationshipDeclaration,
    RelationshipSchema,
    RelationsSchema,
    RuleDeclaration,
    ToleranceKind,
    ValueDomain,
    declared_value_domain,
    parse_fidelity_block,
)
from flux_stats.fixedpoint import Grid

pytestmark = pytest.mark.unit

CHILD = DeclaredExpose(
    expose_id="store_returns",
    column_names=("sr_customer_sk", "sr_returned_at", "sr_amount", "sr_attempts", "sr_reason"),
    column_types={
        "sr_customer_sk": "STRING",
        "sr_returned_at": "TIMESTAMP",
        "sr_amount": "DECIMAL(18,4)",
        "sr_attempts": "INT",
        "sr_reason": "varchar(20)",
    },
)

PARENT_TYPES: Mapping[str, str] = {
    "ss_sold_at": "timestamp with time zone",
    "ss_amount": "decimal(18,4)",
    "ss_count": "BIGINT",
    "ss_name": "STRING",
    "ss_day": "DATE",
}


@dataclass(frozen=True)
class _Relationship:
    to: str = "store_sales"
    parent_column_types: Mapping[str, str] = field(default_factory=lambda: dict(PARENT_TYPES))


@dataclass(frozen=True)
class _Relations:
    relationships: Mapping[str, _Relationship] = field(
        default_factory=lambda: {"sale": _Relationship()}
    )
    invariant_ids: FrozenSet[str] = frozenset({"customer_follows_sale", "amount_not_above_sale"})

    def relationship(self, name: str) -> Optional[RelationshipSchema]:
        return self.relationships.get(name)


RELATIONS = _Relations()

DISTANCE = {"type": "distance", "measure": "totalVariation", "max": "0.05"}

BLOCK: Dict[str, Any] = {
    "encoding": {"fractionalBits": 4, "rounding": "floor"},
    "records": {"min": 2, "max": 8},
    "columns": {"sr_amount": {"range": {"min": "0", "max": "100"}, "null": "exclude"}},
    "properties": [
        {"property": "mean", "column": "sr_amount", "tolerance": {"type": "absolute", "value": "1"}}
    ],
    "budget": {"maxChecksPerState": 3},
    "relationships": [
        {
            "relationship": "sale",
            "rules": [
                {"rule": "customer_follows_sale", "tolerance": DISTANCE},
                {"rule": "amount_not_above_sale", "tolerance": DISTANCE},
            ],
            "expressions": [
                {
                    "expression": {
                        "difference": {"column": "sr_returned_at", "parent": "ss_sold_at"}
                    },
                    "bins": ["0", "86400000", "864000000", "5184000000"],
                    "tolerance": DISTANCE,
                },
                {
                    "expression": {"ratio": {"column": "sr_amount", "parent": "ss_amount"}},
                    "bins": ["0", "0.5", "1", "2"],
                    "tolerance": DISTANCE,
                },
            ],
        }
    ],
}


def _block() -> Dict[str, Any]:
    return copy.deepcopy(BLOCK)


def _entry(block: Dict[str, Any]) -> Dict[str, Any]:
    entry: Dict[str, Any] = block["relationships"][0]
    return entry


def _expression(block: Dict[str, Any], index: int = 0) -> Dict[str, Any]:
    expression: Dict[str, Any] = _entry(block)["expressions"][index]
    return expression


def _parse(raw: Dict[str, Any], relations: Optional[RelationsSchema] = RELATIONS) -> Any:
    return parse_fidelity_block(raw, expose=CHILD, relations=relations)


# ---------------------------------------------------------------------------
# The positive case
# ---------------------------------------------------------------------------


def test_the_stand_ins_satisfy_the_protocols() -> None:
    assert isinstance(RELATIONS, RelationsSchema)
    assert isinstance(_Relationship(), RelationshipSchema)


def test_a_block_with_a_relationship_parses_in_declaration_order() -> None:
    block = _parse(_block())
    (entry,) = block.relationships
    assert isinstance(entry, RelationshipDeclaration)
    assert entry.relationship == "sale"
    assert [rule.rule for rule in entry.rules] == ["customer_follows_sale", "amount_not_above_sale"]
    assert all(isinstance(rule, RuleDeclaration) for rule in entry.rules)
    assert entry.rules[0].tolerance.kind is ToleranceKind.DISTANCE
    assert entry.rules[0].tolerance.magnitude == Fraction(1, 20)
    first, second = entry.expressions
    assert isinstance(first, ExpressionDeclaration)
    assert (first.form, first.column, first.parent) == (
        "difference",
        "sr_returned_at",
        "ss_sold_at",
    )
    assert first.bins == tuple(Fraction(edge) for edge in (0, 86400000, 864000000, 5184000000))
    assert first.tolerance.kind is ToleranceKind.DISTANCE
    assert (second.form, second.column, second.parent) == ("ratio", "sr_amount", "ss_amount")
    assert second.bins == (Fraction(0), Fraction(1, 2), Fraction(1), Fraction(2))
    assert second.edges(Grid(4)) == (0, 8, 16, 32)


def test_a_block_without_relationships_has_none() -> None:
    raw = _block()
    del raw["relationships"]
    assert _parse(raw, relations=None).relationships == ()
    assert _parse(raw).relationships == ()


def test_a_relationship_may_declare_rules_only_or_expressions_only() -> None:
    rules_only = _block()
    del _entry(rules_only)["expressions"]
    assert _parse(rules_only).relationships[0].expressions == ()
    expressions_only = _block()
    del _entry(expressions_only)["rules"]
    assert _parse(expressions_only).relationships[0].rules == ()
    empty_rules = _block()
    _entry(empty_rules)["rules"] = []
    assert len(_parse(empty_rules).relationships[0].expressions) == 2


def test_two_relationships_and_two_forms_over_one_pair_are_distinct() -> None:
    raw = _block()
    amounts = {"column": "sr_amount", "parent": "ss_amount"}
    _entry(raw)["expressions"] = [
        {"expression": {"difference": amounts}, "bins": ["-10", "0", "10"], "tolerance": DISTANCE},
        {"expression": {"ratio": amounts}, "bins": ["0", "1", "2"], "tolerance": DISTANCE},
    ]
    other = copy.deepcopy(_entry(raw))
    other["relationship"] = "return_reason"
    other["rules"] = []  # a rule is counted under one relationship of the block
    raw["relationships"].append(other)
    relations = _Relations(
        relationships={"sale": _Relationship(), "return_reason": _Relationship(to="reason")}
    )
    block = _parse(raw, relations)
    assert [entry.relationship for entry in block.relationships] == ["sale", "return_reason"]


def test_a_difference_reads_numbers_of_either_integer_or_decimal_type() -> None:
    raw = _block()
    _expression(raw, 1)["expression"] = {
        "difference": {"column": "sr_attempts", "parent": "ss_amount"}
    }
    block = _parse(raw)
    assert block.relationships[0].expressions[1].form == "difference"


# ---------------------------------------------------------------------------
# What the grammar refuses
# ---------------------------------------------------------------------------


def _set(path: tuple, value: Any) -> Callable[[Dict[str, Any]], None]:
    def change(block: Dict[str, Any]) -> None:
        found: Any = block["relationships"][0]
        for step in path[:-1]:
            found = found[step]
        found[path[-1]] = value

    return change


def _drop(*path: Any) -> Callable[[Dict[str, Any]], None]:
    def change(block: Dict[str, Any]) -> None:
        found: Any = block["relationships"][0]
        for step in path[:-1]:
            found = found[step]
        del found[path[-1]]

    return change


FIRST_EXPRESSION = ("expressions", 0)
DIFFERENCE_OPERANDS = (*FIRST_EXPRESSION, "expression", "difference")

#: (the change, the code, a piece of the message that says what is wrong)
REFUSED = [
    # closed keys, at every level
    (_set(("surplus",), 1), "FLX-5030", "fidelity.relationships[0]: unknown key 'surplus'"),
    (
        _set(("rules", 0, "surplus"), 1),
        "FLX-5030",
        "fidelity.relationships[0].rules[0]: unknown key 'surplus'",
    ),
    (
        _set((*FIRST_EXPRESSION, "surplus"), 1),
        "FLX-5030",
        "fidelity.relationships[0].expressions[0]: unknown key 'surplus'",
    ),
    (
        _set((*FIRST_EXPRESSION, "expression", "surplus"), 1),
        "FLX-5030",
        "expressions[0].expression: unknown key 'surplus'",
    ),
    (
        _set((*DIFFERENCE_OPERANDS, "surplus"), "x"),
        "FLX-5030",
        "expressions[0].expression.difference: unknown key 'surplus'",
    ),
    # required keys
    (_drop("relationship"), "FLX-5034", "fidelity.relationships[0] needs a relationship"),
    # the person is the profiler's, per table, and no longer part of a declaration
    (
        _set(("person",), "sr_customer_sk"),
        "FLX-5030",
        "fidelity.relationships[0]: unknown key 'person'",
    ),
    (_drop("rules", 0, "tolerance"), "FLX-5034", "rules[0] needs its tolerance"),
    (_drop("rules", 0, "rule"), "FLX-5034", "rules[0] needs its rule"),
    (_drop(*FIRST_EXPRESSION, "bins"), "FLX-5034", "expressions[0] needs its bins"),
    (_drop(*FIRST_EXPRESSION, "tolerance"), "FLX-5034", "expressions[0] needs its tolerance"),
    (_drop(*FIRST_EXPRESSION, "expression"), "FLX-5034", "expressions[0] needs its expression"),
    (_drop(*DIFFERENCE_OPERANDS, "column"), "FLX-5034", "difference needs a column"),
    (_drop(*DIFFERENCE_OPERANDS, "parent"), "FLX-5034", "difference needs a parent"),
    # at least one rule or expression
    (
        lambda block: _entry(block).update(rules=[], expressions=[]),
        "FLX-5034",
        "declares no rule and no expression",
    ),
    (
        lambda block: (_entry(block).pop("rules"), _entry(block).pop("expressions")),
        "FLX-5034",
        "declares no rule and no expression",
    ),
    # a relationship at most once, and one that exists
    (
        lambda block: block["relationships"].append(copy.deepcopy(_entry(block))),
        "FLX-5030",
        "fidelity.relationships[1].relationship 'sale' is declared twice",
    ),
    (_set(("relationship",), "refund"), "FLX-5034", "'refund' is not a relationship of the expose"),
    # the rules
    (
        _set(("rules", 0, "rule"), "not_an_invariant"),
        "FLX-5034",
        "rules[0].rule 'not_an_invariant' is not an invariant",
    ),
    (
        _set(("rules", 1, "rule"), "customer_follows_sale"),
        "FLX-5030",
        "rules[1].rule 'customer_follows_sale' is declared twice: a rule is counted under one",
    ),
    (
        _set(("rules", 0, "tolerance"), {"type": "absolute", "value": "1"}),
        "FLX-5030",
        "rules[0].tolerance.type 'absolute' is not a tolerance a levelHistogram comparison",
    ),
    (_set(("rules",), {"rule": "x"}), "FLX-5030", "fidelity.relationships[0].rules must be a list"),
    # an expression is exactly one of difference and ratio
    (
        _set(
            (*FIRST_EXPRESSION, "expression", "ratio"),
            {"column": "sr_amount", "parent": "ss_amount"},
        ),
        "FLX-5034",
        "expression is exactly one of difference and ratio, got 2",
    ),
    (
        _set((*FIRST_EXPRESSION, "expression"), {}),
        "FLX-5034",
        "exactly one of difference and ratio, got 0",
    ),
    (
        _set(
            (*FIRST_EXPRESSION, "expression"),
            {"sum": {"column": "sr_amount", "parent": "ss_amount"}},
        ),
        "FLX-5030",
        "expression: unknown key 'sum'",
    ),
    (_set((*FIRST_EXPRESSION, "expression", "difference"), ["a"]), "FLX-5030", "must be a mapping"),
    # the columns
    (
        _set((*DIFFERENCE_OPERANDS, "column"), "sr_nobody"),
        "FLX-5031",
        "difference.column 'sr_nobody' is not a member of the expose",
    ),
    (
        _set((*DIFFERENCE_OPERANDS, "parent"), "sr_returned_at"),
        "FLX-5031",
        "difference.parent 'sr_returned_at' is not a member of the parent expose",
    ),
    # the domains: a difference of two numbers or two timestamps, a ratio of two numbers
    (
        _set((*DIFFERENCE_OPERANDS, "parent"), "ss_amount"),
        "FLX-5030",
        "a difference reads two numbers or two timestamps, and 'sr_returned_at' and "
        "'ss_amount' are a timestamp and a number",
    ),
    (
        _set((*DIFFERENCE_OPERANDS, "column"), "sr_amount"),
        "FLX-5030",
        "a difference reads two numbers or two timestamps, and 'sr_amount' and "
        "'ss_sold_at' are a number and a timestamp",
    ),
    (
        _set((*DIFFERENCE_OPERANDS, "column"), "sr_reason"),
        "FLX-5030",
        "column 'sr_reason' is declared 'varchar(20)', which is neither a number nor a timestamp",
    ),
    (
        _set((*DIFFERENCE_OPERANDS, "parent"), "ss_day"),
        "FLX-5030",
        "column 'ss_day' is declared 'DATE', which is neither a number nor a timestamp",
    ),
    (
        _set(
            ("expressions", 1, "expression"),
            {"ratio": {"column": "sr_returned_at", "parent": "ss_sold_at"}},
        ),
        "FLX-5030",
        "a ratio reads two numbers, and 'sr_returned_at' and 'ss_sold_at' are a timestamp and a timestamp",
    ),
    (
        _set(
            ("expressions", 1, "expression"),
            {"ratio": {"column": "sr_amount", "parent": "ss_sold_at"}},
        ),
        "FLX-5030",
        "a ratio reads two numbers, and 'sr_amount' and 'ss_sold_at' are a number and a timestamp",
    ),
    # the bins: strictly increasing, at least two, on the grid, exact numbers
    (_set((*FIRST_EXPRESSION, "bins"), "0,1"), "FLX-5030", "expressions[0].bins must be a list"),
    (
        _set((*FIRST_EXPRESSION, "bins"), ["0"]),
        "FLX-5032",
        "expressions[0].bins needs at least two edges",
    ),
    (
        _set((*FIRST_EXPRESSION, "bins"), []),
        "FLX-5032",
        "expressions[0].bins needs at least two edges",
    ),
    (
        _set((*FIRST_EXPRESSION, "bins"), ["0", "5", "5", "9"]),
        "FLX-5032",
        "expressions[0].bins[2] does not increase",
    ),
    (
        _set((*FIRST_EXPRESSION, "bins"), ["0", "9", "5"]),
        "FLX-5032",
        "expressions[0].bins[2] does not increase",
    ),
    (
        _set((*FIRST_EXPRESSION, "bins"), ["0", "0.01", "1"]),
        "FLX-5032",
        "expressions[0].bins[1] does not land on the grid",
    ),
    (
        _set((*FIRST_EXPRESSION, "bins"), ["0", "1", "2.03125"]),
        "FLX-5032",
        "expressions[0].bins[2] does not land on the grid",
    ),
    (
        _set((*FIRST_EXPRESSION, "bins"), ["2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z"]),
        "FLX-5032",
        "expressions[0].bins[0] is not in the same domain",
    ),
    (_set((*FIRST_EXPRESSION, "bins"), ["0", 1.5]), "FLX-5030", "never floats"),
    # a word that is no number is read as an instant, as a marginalHistogram's edge is
    (_set((*FIRST_EXPRESSION, "bins"), ["0", "abc"]), "FLX-5022", "RFC 3339"),
    # a tolerance of a marginalHistogram's kind
    (
        _set((*FIRST_EXPRESSION, "tolerance"), {"type": "relative", "value": "0.1"}),
        "FLX-5030",
        "expressions[0].tolerance.type 'relative' is not a tolerance a marginalHistogram comparison",
    ),
    (
        _set((*FIRST_EXPRESSION, "tolerance"), {"type": "distance", "max": "0.1"}),
        "FLX-5034",
        "expressions[0].tolerance needs a measure",
    ),
    # an expression at most once
    (
        lambda block: _entry(block)["expressions"].append(copy.deepcopy(_expression(block))),
        "FLX-5030",
        "expressions[2].expression repeats a difference of 'sr_returned_at' and 'ss_sold_at'",
    ),
]


@pytest.mark.parametrize("change, code, said", REFUSED)
def test_a_relationship_declaration_the_specification_refuses_is_refused(
    change: Callable[[Dict[str, Any]], None], code: str, said: str
) -> None:
    raw = _block()
    change(raw)
    with pytest.raises(FluxError) as caught:
        _parse(raw)
    assert caught.value.code.code == code, caught.value
    assert said in caught.value.detail, caught.value.detail


def test_a_block_that_declares_relationships_is_refused_without_the_contracts_relationships() -> (
    None
):
    with pytest.raises(FluxError) as caught:
        _parse(_block(), relations=None)
    assert caught.value.code.code == "FLX-5034"
    assert "cannot be checked without the contract's relationships" in caught.value.detail


def test_the_relationships_must_be_a_list() -> None:
    raw = _block()
    raw["relationships"] = {"relationship": "sale"}
    with pytest.raises(FluxError) as caught:
        _parse(raw)
    assert caught.value.code.code == "FLX-5030"
    assert "fidelity.relationships must be a list" in caught.value.detail


def test_a_relationship_entry_must_be_a_mapping() -> None:
    raw = _block()
    raw["relationships"] = ["sale"]
    with pytest.raises(FluxError, match="fidelity.relationships\\[0\\] must be a mapping"):
        _parse(raw)


def test_the_block_s_own_keys_stay_closed() -> None:
    raw = _block()
    raw["relations"] = []
    with pytest.raises(FluxError, match="unknown key 'relations'"):
        _parse(raw)


def test_a_column_with_no_declared_type_has_no_domain() -> None:
    bare = DeclaredExpose(expose_id="store_returns", column_names=CHILD.column_names)
    with pytest.raises(FluxError, match="column 'sr_returned_at' has no declared type") as caught:
        parse_fidelity_block(_block(), expose=bare, relations=RELATIONS)
    assert caught.value.code.code == "FLX-5034"


# ---------------------------------------------------------------------------
# A type's domain
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "declared, domain",
    [
        ("INT", ValueDomain.NUMBER),
        ("  BigInt  ", ValueDomain.NUMBER),
        ("decimal(18,4)", ValueDomain.NUMBER),
        ("DECIMAL(18, 4)", ValueDomain.NUMBER),
        ("NUMERIC(10,2)", ValueDomain.NUMBER),
        ("timestamp", ValueDomain.TIMESTAMP),
        ("TIMESTAMP   WITH  TIME ZONE", ValueDomain.TIMESTAMP),
        ("timestamp_ntz", ValueDomain.TIMESTAMP),
        ("datetime2", ValueDomain.TIMESTAMP),
        ("date", None),
        ("string", None),
        ("varchar(20)", None),
        ("enum('1', '2')", None),
        ("boolean", None),
        ("float", None),
        ("", None),
        (None, None),
        (7, None),
    ],
)
def test_a_declared_type_names_the_domain_its_values_are_read_in(
    declared: Any, domain: Optional[ValueDomain]
) -> None:
    assert declared_value_domain(declared) is domain


# ---------------------------------------------------------------------------
# expression_value
# ---------------------------------------------------------------------------

GRID = Grid(fractional_bits=4)


def test_a_difference_is_the_column_less_the_parent_on_the_grid() -> None:
    assert expression_value("difference", Fraction(10), Fraction(4), GRID) == 6 * 16
    assert expression_value("difference", Fraction(3, 2), Fraction(1, 4), GRID) == 20


def test_a_negative_difference_floors_toward_minus_infinity() -> None:
    assert expression_value("difference", Fraction(4), Fraction(10), GRID) == -6 * 16
    # -1/32 lies between the grid points -1/16 and 0; the floor is -1/16.
    assert expression_value("difference", Fraction(0), Fraction(1, 32), GRID) == -1
    assert expression_value("difference", Fraction(5), Fraction(5), GRID) == 0


def test_a_ratio_is_the_exact_quotient_floored_onto_the_grid() -> None:
    assert expression_value("ratio", Fraction(3), Fraction(2), GRID) == 24
    assert expression_value("ratio", Fraction(-3), Fraction(2), GRID) == -24
    assert expression_value("ratio", Fraction(0), Fraction(7), GRID) == 0


@pytest.mark.parametrize(
    "bits, column, parent, expected",
    [
        (4, 1, 3, 5),  # 1/3 * 16 = 5.33, floored
        (4, -1, 3, -6),  # -5.33 floors to -6, not -5
        (4, 2, 3, 10),  # 10.67
        (16, 1, 3, 21845),  # 65536/3 = 21845.33
        (0, 7, 2, 3),  # a grid of whole numbers
        (0, -7, 2, -4),
    ],
)
def test_a_ratio_that_does_not_terminate_is_floored(
    bits: int, column: int, parent: int, expected: int
) -> None:
    assert expression_value("ratio", column, parent, Grid(bits)) == expected


def test_a_zero_divisor_has_no_value() -> None:
    assert expression_value("ratio", Fraction(5), Fraction(0), GRID) is None
    assert expression_value("ratio", 5, 0, GRID) is None
    assert expression_value("ratio", Decimal("0.0"), Decimal("0.00"), GRID) is None
    # Zero is a divisor only of a ratio: a difference by zero is the value itself.
    assert expression_value("difference", Fraction(5), Fraction(0), GRID) == 80


@pytest.mark.parametrize("form", ["difference", "ratio"])
def test_an_operand_that_is_none_leaves_the_row_out(form: str) -> None:
    assert expression_value(form, None, Fraction(1), GRID) is None
    assert expression_value(form, Fraction(1), None, GRID) is None
    assert expression_value(form, None, None, GRID) is None


def test_a_timestamp_difference_is_in_milliseconds() -> None:
    returned = 1_767_312_000_000 + 3 * 86_400_000
    sold = 1_767_312_000_000
    assert expression_value("difference", returned, sold, Grid(0)) == 3 * 86_400_000
    assert expression_value("difference", sold, returned, Grid(0)) == -3 * 86_400_000
    assert expression_value("difference", returned, sold, GRID) == 3 * 86_400_000 * 16


def test_the_operands_may_be_ints_decimals_or_fractions() -> None:
    assert expression_value("difference", 3, Decimal("1.5"), GRID) == 24
    assert expression_value("difference", Decimal("0.0625"), Fraction(1, 16), GRID) == 0
    assert expression_value("ratio", Decimal("1"), Fraction(1, 3), GRID) == 48


def test_a_large_value_is_exact() -> None:
    big = 10**600
    assert expression_value("difference", big + 1, big, Grid(0)) == 1
    assert expression_value("difference", big, -big, Grid(0)) == 2 * big
    assert expression_value("ratio", big, big, GRID) == 16
    assert expression_value("ratio", big + 1, big, Grid(16)) == 65536
    assert expression_value("ratio", 1, big, Grid(16)) == 0
    assert expression_value("ratio", -1, big, Grid(16)) == -1
    assert expression_value("ratio", big, 3, Grid(0)) == big // 3


@pytest.mark.parametrize("operand", [True, 1.5, "abc", object(), float("nan")])
def test_an_operand_that_is_not_an_exact_number_is_refused(operand: Any) -> None:
    with pytest.raises(FluxError) as caught:
        expression_value("difference", operand, Fraction(1), GRID)
    assert caught.value.code.code == "FLX-5005"


def test_an_unknown_form_is_a_caller_error() -> None:
    with pytest.raises(ValueError, match="a difference or a ratio"):
        expression_value("sum", Fraction(1), Fraction(1), GRID)


# ---------------------------------------------------------------------------
# expression_bin
# ---------------------------------------------------------------------------

EDGES = (0, 16, 160, 480)  # 0, 1, 10, 30 on a grid of four fractional bits


def test_a_value_is_in_the_bin_it_is_closed_on_the_left_of() -> None:
    assert expression_bin(0, EDGES) == 0
    assert expression_bin(15, EDGES) == 0
    assert expression_bin(16, EDGES) == 1
    assert expression_bin(159, EDGES) == 1
    assert expression_bin(160, EDGES) == 2


def test_a_value_inside_a_bin_is_in_it() -> None:
    assert expression_bin(1, EDGES) == 0
    assert expression_bin(100, EDGES) == 1
    assert expression_bin(300, EDGES) == 2


def test_the_last_edge_closes_the_last_bin() -> None:
    assert expression_bin(479, EDGES) == 2
    assert expression_bin(480, EDGES) == 2


def test_a_value_outside_the_bins_is_in_none() -> None:
    assert expression_bin(-1, EDGES) is None
    assert expression_bin(481, EDGES) is None
    assert expression_bin(10**30, EDGES) is None


def test_a_row_with_no_value_is_in_no_bin() -> None:
    assert expression_bin(None, EDGES) is None


def test_two_edges_are_one_bin_closed_on_both_sides() -> None:
    assert [expression_bin(value, (-5, 5)) for value in (-6, -5, 0, 5, 6)] == [None, 0, 0, 0, None]


def test_a_single_edge_is_a_caller_error() -> None:
    with pytest.raises(ValueError, match="at least two edges"):
        expression_bin(0, (0,))


def test_the_declared_edges_are_the_grid_values_the_bin_reads() -> None:
    edges = encoded_edges((Fraction(0), Fraction(1, 2), Fraction(3)), GRID)
    assert edges == (0, 8, 48)
    value = expression_value("ratio", Fraction(1), Fraction(3), GRID)
    assert value == 5 and expression_bin(value, edges) == 0
    assert expression_bin(expression_value("ratio", Fraction(3), Fraction(1), GRID), edges) == 1
    assert expression_bin(expression_value("ratio", Fraction(4), Fraction(1), GRID), edges) is None


# ---------------------------------------------------------------------------
# The type names agree with the engine's
# ---------------------------------------------------------------------------


def test_the_domain_names_are_the_ones_the_engines_type_table_maps_to_numbers_and_instants() -> (
    None
):
    """flux-stats repeats the names; where the engine is installed, they must not drift.

    Skipped in the job that installs flux-stats alone, which has no engine to compare with.
    """
    from flux_stats import fidelity

    contract = pytest.importorskip("flux_engine.seam.contract")
    kinds = contract.LogicalKind
    numbers = {
        name for name, kind in contract.TYPE_ALIASES.items() if kind in (kinds.INT, kinds.DECIMAL)
    }
    instants = {name for name, kind in contract.TYPE_ALIASES.items() if kind is kinds.TIMESTAMP}
    assert fidelity._NUMBER_TYPE_NAMES == numbers
    assert fidelity._TIMESTAMP_TYPE_NAMES == instants


def test_a_rule_is_counted_under_one_relationship_of_the_block() -> None:
    # Listed under two relationships, a rule's two tables would differ by the rows
    # one relationship joins and the other does not.
    relations = _Relations(
        relationships={"sale": _Relationship(), "refund": _Relationship(to="store_refunds")}
    )
    block = _block()
    second = copy.deepcopy(_entry(block))
    second["relationship"] = "refund"
    second["rules"] = [second["rules"][0]]
    second["expressions"] = []
    block["relationships"].append(second)
    with pytest.raises(FluxError) as caught:
        _parse(block, relations)
    assert caught.value.code.code == "FLX-5030"
    said = "fidelity.relationships[1].rules[0].rule 'customer_follows_sale' is declared twice"
    assert said in caught.value.detail
    second["rules"] = [{"rule": "amount_not_above_sale", "tolerance": DISTANCE}]
    _entry(block)["rules"] = [_entry(block)["rules"][0]]
    assert len(_parse(block, relations).relationships) == 2
