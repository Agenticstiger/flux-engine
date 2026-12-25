# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0
"""Small hand-made rows; every expected list follows from the documents."""

import duckdb
import pytest

from .second_count import (
    aggregate_rows,
    check_rows,
    copy_rows,
    declared,
    dependency_reverse_rows,
    dependency_rows,
    derive_rows,
    found,
    not_scored,
    nulls,
    one_to_one,
    relationship_checks,
    undecided,
    unique,
    unique_key,
    unique_key_sets,
)


def table(con, name, types, rows):
    cols = ", ".join(f'"{c}" {t}' for c, t in types.items())
    con.execute(f'CREATE TABLE "{name}" (_row INTEGER, {cols})')
    marks = ", ".join("?" * (len(types) + 1))
    for number, row in enumerate(rows):
        con.execute(f'INSERT INTO "{name}" VALUES ({marks})', [number, *row])


def rel(name, to, source, target, **extra):
    return {
        "name": name,
        "to": to,
        "fromColumns": source,
        "toColumns": target,
        "cardinality": "many_to_one",
        **extra,
    }


def expose(name, schema=(), rels=(), entities=(), invariants=(), dimensions=()):
    return {
        "exposeId": name,
        "contract": {"schema": list(schema), "invariants": list(invariants)},
        "semantics": {
            "relationships": list(rels),
            "entities": list(entities),
            "dimensions": list(dimensions),
        },
    }


CONTRACT = {
    "id": "library.loans",
    "exposes": [
        expose("member", entities=[{"name": "member", "type": "primary", "expr": "id"}]),
        expose(
            "loan",
            rels=[rel("member", "member", ["member_id"], ["id"])],
            entities=[{"name": "loan", "type": "primary", "expr": "loan_id"}],
        ),
        expose("fine", rels=[rel("loan", "loan", ["loan_id"], ["loan_id"])]),
    ],
}


@pytest.fixture
def con():
    connection = duckdb.connect()
    table(
        connection,
        "member",
        {"id": "INTEGER", "tier": "VARCHAR", "fee": "DECIMAL(6,2)"},
        [(1, "gold", "10.00"), (2, "plain", "2.50")],
    )
    table(
        connection,
        "loan",
        {
            "loan_id": "INTEGER",
            "member_id": "INTEGER",
            "tier": "VARCHAR",
            "days": "INTEGER",
            "price": "DECIMAL(6,3)",
            "total": "DECIMAL(8,2)",
            "out_on": "DATE",
            "back_on": "DATE",
            "fines": "DECIMAL(8,2)",
            "n": "INTEGER",
        },
        [
            (10, 1, "gold", 3, "0.375", "1.13", "2024-01-31", "2024-02-29", "3.50", 2),
            (11, 1, "plain", 2, "0.125", "0.25", "2024-01-01", None, "0.00", 0),
            (12, 2, None, None, "1.000", None, None, "2024-01-01", "9.00", 1),
            (13, None, None, 0, "1.000", "0.00", "2024-03-01", "2024-03-02", None, 0),
        ],
    )
    table(
        connection,
        "fine",
        {"loan_id": "INTEGER", "amount": "DECIMAL(6,2)"},
        [(10, "1.25"), (10, "2.25"), (12, None), (None, "5.00")],
    )
    return connection


def rule(**parts):
    return {"id": "r", **parts}


def test_check_null_is_not_true(con):
    assert check_rows(con, "loan", rule(check="days >= 1")) == ([0, 1, 2, 3], [2, 3])
    assert check_rows(con, "loan", rule(check="NOT days >= 1")) == ([0, 1, 2, 3], [0, 1])


def test_check_when(con):
    found_rows = check_rows(con, "loan", rule(check="back_on >= out_on", when="days > 1"))
    assert found_rows == ([0, 1], [1])


def test_check_paths_dates_and_lists(con):
    text = "member.tier IN ('gold', 'plain') AND member.fee BETWEEN 2.5 AND 10"
    assert check_rows(con, "loan", rule(check=text), CONTRACT) == ([0, 1, 2, 3], [3])
    text = "MONTHS_BETWEEN(out_on, back_on) = 1"
    assert check_rows(con, "loan", rule(check=text, when="loan_id = 10")) == ([0], [])
    text = "DAYS_BETWEEN(out_on, back_on) = 1"
    assert check_rows(con, "loan", rule(check=text)) == ([0, 1, 2, 3], [0, 1, 2])


def test_not_in_over_null_is_refused(con):
    with pytest.raises(NotImplementedError, match="NOT IN or NOT BETWEEN"):
        check_rows(con, "loan", rule(check="days NOT IN (1, 2)"))
    assert check_rows(con, "loan", rule(check="loan_id NOT IN (10)")) == ([0, 1, 2, 3], [0])


def test_unsupported_constructs_are_named(con):
    for text in ("tier LIKE 'g%'", "LOWER(tier) = 'gold'", "tier || 'x' = 'y'"):
        with pytest.raises(NotImplementedError):
            check_rows(con, "loan", rule(check=text))


def test_derive_rounds_ties_exactly(con):
    # 3 * 0.375 = 1.125: away from zero 1.13, to even 1.12; 2 * 0.125 = 0.25.
    away = rule(derive="total", expr="ROUND(days * price, 2)")
    assert derive_rows(con, "loan", away) == ([0, 1, 2, 3], [])
    even = rule(derive="total", expr="ROUND(days * price, 2, 'HALF_TO_EVEN')")
    assert derive_rows(con, "loan", even) == ([0, 1, 2, 3], [0])


def test_derive_division_is_exact_and_zero_divides_to_null(con):
    text = "CASE WHEN days / 3 * 3 = days THEN total ELSE 0 END"
    # Row 12 has no days: the comparison is FALSE, so the value is 0 and its NULL total differs.
    assert derive_rows(con, "loan", rule(derive="total", expr=text)) == ([0, 1, 2, 3], [2])
    assert derive_rows(con, "loan", rule(derive="total", expr="total / days * days")) == (
        [0, 1, 2, 3],
        [3],
    )


def test_derive_earlier_rule_takes_its_rows(con):
    first = rule(derive="n", expr="2", when="loan_id = 10")
    second = rule(derive="n", expr="0")
    assert derive_rows(con, "loan", second, earlier=[first]) == ([1, 2, 3], [2])


def test_copy_covers_rows_that_reach_and_compares_distinct(con):
    assert copy_rows(con, "loan", "tier", ["member"], CONTRACT) == ([0, 1, 2], [1, 2])


def test_contract_derive_over_a_link_covers_every_row(con):
    over = rule(derive="tier", expr="member.tier")
    assert derive_rows(con, "loan", over, CONTRACT) == ([0, 1, 2, 3], [1, 2])
    assert derive_rows(con, "loan", over, CONTRACT, sentinels=["tier"]) == ([0, 1, 2], [1, 2])


def test_chain_over_two_links(con):
    text = {"language": "flux-expr/2", "id": "r", "check": "loan.member.tier = 'gold'"}
    assert check_rows(con, "fine", text, CONTRACT) == ([0, 1, 2, 3], [2, 3])


def test_contract_aggregate(con):
    total = rule(
        derive="fines",
        aggregate={
            "function": "sum",
            "column": "amount",
            "from": "fine",
            "via": "loan",
            "ifNone": 0,
        },
    )
    # Row 10 sums to 3.50; rows 11 and 13 have no child and row 12 only a NULL: all 0.
    assert aggregate_rows(con, "loan", total, CONTRACT) == ([0, 1, 2, 3], [2, 3])
    count = rule(derive="n", aggregate={"function": "count", "from": "fine", "via": "loan"})
    assert derive_rows(con, "loan", count, CONTRACT) == ([0, 1, 2, 3], [])


def test_flux_aggregate(con):
    text = {
        "language": "flux-expr/2",
        "id": "r",
        "check": "COALESCE(SUM(CHILDREN.fine, amount * 2), 0) = fines",
    }
    assert check_rows(con, "loan", text, CONTRACT) == ([0, 1, 2, 3], [0, 2, 3])


def test_window(con):
    first = {
        "language": "flux-expr/2",
        "id": "r",
        "check": "(ROW_NUMBER() OVER (PARTITION BY member ORDER BY loan_id) = 1) = (loan_id <> 11)",
    }
    assert check_rows(con, "loan", first, CONTRACT) == ([0, 1, 2, 3], [])
    prior = {
        "language": "flux-expr/2",
        "id": "r",
        "derive": "n",
        "expr": "LAG(n, 1, 0) OVER (PARTITION BY member ORDER BY loan_id)",
    }
    assert derive_rows(con, "loan", prior, CONTRACT) == ([0, 1, 2, 3], [0, 1, 2])


def test_window_ties_are_refused(con):
    text = {
        "language": "flux-expr/2",
        "id": "r",
        "check": "ROW_NUMBER() OVER (PARTITION BY member ORDER BY tier) = 1",
    }
    con.execute("UPDATE loan SET tier = 'x' WHERE _row < 2")
    with pytest.raises(NotImplementedError, match="ties under a window"):
        check_rows(con, "loan", text, CONTRACT)


def test_dependency_ties_and_nulls(con):
    table(
        con,
        "visit",
        {"a": "VARCHAR", "b": "INTEGER", "to_value": "VARCHAR"},
        [
            ("x", 1, "p"),
            ("x", 1, "q"),
            ("x", 1, "q"),
            ("x", 1, "p"),
            ("y", 1, None),
            ("y", 1, None),
            ("y", 1, "r"),
            ("y", None, "s"),
            (None, 1, "s"),
            ("z", 2, "t"),
        ],
    )
    dependency = rule(dependency={"from": ["a", "b"], "to": ["to_value"]})
    assert dependency_rows(con, "visit", dependency) == ([0, 1, 2, 3, 4, 5, 6, 9], [1, 2, 6])


def test_dependency_both_ways_and_nfc_keys(con):
    table(
        con,
        "plot",
        {"bed": "VARCHAR", "code": "DECIMAL(4,2)"},
        [
            ("\u00e9", "1.00"),
            ("\u00e9", "1.00"),
            ("b", "1.00"),
            ("c", None),
        ],
    )
    dependency = rule(dependency={"from": ["bed"], "to": ["code"], "bothWays": True})
    assert dependency_rows(con, "plot", dependency) == ([0, 1, 2, 3], [])
    assert dependency_reverse_rows(con, "plot", dependency) == ([0, 1, 2], [2])
    # Two spellings of one string are one key, but how two spelled `to` values compare is open.
    con.execute("UPDATE plot SET bed = 'e\u0301' WHERE _row = 1")
    assert dependency_rows(con, "plot", dependency) == ([0, 1, 2, 3], [])
    with pytest.raises(NotImplementedError, match="to values that differ"):
        dependency_reverse_rows(con, "plot", dependency)


def relations():
    con = duckdb.connect()
    table(
        con,
        "locker",
        {"zone": "VARCHAR", "no": "INTEGER"},
        [("a", 1), ("a", 2), ("b", 1), ("b", None)],
    )
    table(
        con,
        "key",
        {"zone": "VARCHAR", "no": "INTEGER"},
        [("a", 1), ("a", 1), ("a", 2), ("c", 9), ("b", None), (None, None)],
    )
    link = rel(
        "locker",
        "locker",
        ["zone", "no"],
        ["zone", "no"],
        joinType="inner",
        cardinality="one_to_one",
    )
    contract = {"id": "gym", "exposes": [expose("locker"), expose("key", rels=[link])]}
    return con, contract


def test_integrity_with_half_filled_keys():
    con, contract = relations()
    assert found(con, contract, "key", "locker") == (3, 4)
    assert unique(con, contract, "key", "locker") == (3, 3)
    assert nulls(con, contract, "key", "locker") == (4, 6)
    assert one_to_one(con, contract, "key", "locker") == (1, 2)
    assert unique_key(con, "locker", ["zone", "no"]) == (1, 1)
    assert unique_key(con, "key", ["zone", "no"]) == (0, 1)
    assert unique_key_sets(contract) == {("locker", ("no", "zone")), ("key", ("no", "zone"))}


def test_integrity_repeated_parent_and_versioned_parent():
    con, contract = relations()
    con.execute("INSERT INTO locker VALUES (9, 'a', 1)")
    counted, left = relationship_checks(con, contract, "key", "locker")
    assert counted == {"found": (3, 4), "nulls": (4, 6), "oneToOne": (1, 2)}
    assert "repeated parent key" in left["unique"]
    contract["exposes"][0]["semantics"]["dimensions"] = [
        {"name": "from_day", "typeParams": {"validityParams": {"isStart": True}}}
    ]
    assert unique(con, contract, "key", "locker") is None


def test_declared_lines():
    contract = {
        "id": "garden",
        "exposes": [
            expose("bed", schema=[{"name": "soil", "sharedAttribute": "soil"}]),
            expose(
                "plant",
                schema=[{"name": "soil", "sharedAttribute": "soil"}],
                rels=[rel("bed", "bed", ["bed_id"], ["id"], sharedColumns=["row"])],
                invariants=[
                    {"id": "height", "check": "height > 0"},
                    {"id": "by_kind", "dependency": {"from": ["kind"], "to": ["family"]}},
                    {"id": "two", "dependency": {"from": ["a"], "to": ["b"], "bothWays": True}},
                    {
                        "id": "sum",
                        "derive": "n",
                        "aggregate": {"function": "count", "from": "leaf", "via": "plant"},
                    },
                ],
            ),
        ],
    }
    namespace = {
        "copies": True,
        "emits": {
            "plant": {"rules": [{"id": "first", "language": "flux-expr/2", "check": "height > 0"}]}
        },
    }
    bundle = {
        "kind": "Simulation",
        "extensions": {"com.agentics.flux/1": namespace},
        "spec": {"emits": [{"productRef": "garden", "exposeId": e} for e in ("bed", "plant")]},
    }
    assert declared(contract, bundle) == {
        ("plant", "height"),
        ("plant", "by_kind"),
        ("plant", "first"),
        ("plant", "bed.row"),
        ("plant", "soil"),
    }
    assert undecided(contract, bundle) == {("plant", "two"): "bothWays"}
    namespace.pop("copies")
    bundle["spec"]["emits"] = bundle["spec"]["emits"][1:]
    assert declared(contract, bundle) == {
        ("plant", "height"),
        ("plant", "by_kind"),
        ("plant", "first"),
    }


def test_float_dates_and_case(con):
    table(
        con,
        "seed",
        {"g": "DOUBLE", "sown": "DATE", "due": "DATE"},
        [
            (0.1, "2024-01-31", "2024-02-29"),
            (1e-7, "2024-02-29", "2024-03-29"),
            (None, None, None),
        ],
    )
    assert check_rows(con, "seed", rule(check="g * 10 = 1 OR g * 10000000 = 1")) == ([0, 1, 2], [2])
    due = rule(derive="due", expr="ADD_MONTHS(sown, 1)")
    assert derive_rows(con, "seed", due) == ([0, 1, 2], [])
    wrong = rule(derive="due", expr="CASE WHEN g > 0 THEN sown END")
    assert derive_rows(con, "seed", wrong) == ([0, 1, 2], [0, 1])


def test_arithmetic_with_null_on_either_side_is_null(con):
    decimals = "DECIMAL(6,2)"
    table(
        con,
        "bed",
        {"a": decimals, "b": decimals},
        [("1.13", None), (None, "2.00"), ("4.00", "2.00")],
    )
    every = [0, 1, 2]
    for op in "+-*/":
        assert check_rows(con, "bed", rule(check=f"a {op} b IS NULL")) == (every, [2]), op
        assert check_rows(con, "bed", rule(check=f"a {op} NULL IS NULL")) == (every, []), op
        assert check_rows(con, "bed", rule(check=f"NULL {op} a IS NULL")) == (every, []), op
    assert check_rows(con, "bed", rule(check="a / b > 100")) == (every, every)


@pytest.mark.parametrize("negation", ["d NOT IN (1, 2)", "d NOT BETWEEN 1 AND 2"])
def test_negation_over_null_is_refused_only_where_it_decides(con, negation):
    table(con, "bed", {"d": "INTEGER"}, [(1,), (3,), (None,)])
    guarded = rule(check=negation, when="d IS NOT NULL")
    assert check_rows(con, "bed", guarded) == ([0, 1], [0])
    either = rule(check=f"d IS NULL OR {negation}")
    assert check_rows(con, "bed", either) == ([0, 1, 2], [0])
    narrowed = rule(check="d = 3", when=f"d IS NOT NULL AND {negation}")
    assert check_rows(con, "bed", narrowed) == ([1], [])
    for open_rule in (rule(check=negation), rule(check="d = 3", when=negation)):
        with pytest.raises(NotImplementedError, match="NOT IN or NOT BETWEEN"):
            check_rows(con, "bed", open_rule)


def test_repeated_target_key_matters_only_for_covered_rows(con):
    con.execute("INSERT INTO member VALUES (2, 2, 'gold', '1.00')")
    linked = rule(check="member.tier = 'gold'", when="loan_id < 12")
    assert check_rows(con, "loan", linked, CONTRACT) == ([0, 1], [])
    with pytest.raises(NotImplementedError, match="repeats"):
        check_rows(con, "loan", rule(check="member.tier = 'gold'"), CONTRACT)


def test_spelling_of_a_link_key_matters_only_for_covered_rows(con):
    table(con, "bed", {"code": "VARCHAR"}, [("\u00e9",)])
    table(con, "plant", {"bed": "VARCHAR"}, [("\u00e9",), ("e\u0301",)])
    contract = {
        "id": "garden",
        "exposes": [expose("bed"), expose("plant", rels=[rel("bed", "bed", ["bed"], ["code"])])],
    }
    linked = rule(check="bed.code IS NOT NULL", when="bed = '\u00e9'")
    assert check_rows(con, "plant", linked, contract) == ([0], [])
    with pytest.raises(NotImplementedError, match="normal form"):
        check_rows(con, "plant", rule(check="bed.code IS NOT NULL"), contract)


def test_window_ties_matter_only_in_partitions_of_covered_rows(con):
    con.execute("UPDATE loan SET tier = 'x' WHERE _row < 2")
    text = {
        "language": "flux-expr/2",
        "id": "r",
        "check": "ROW_NUMBER() OVER (PARTITION BY member ORDER BY tier) = 1",
        "when": "loan_id = 12",
    }
    assert check_rows(con, "loan", text, CONTRACT) == ([2], [])


def test_dependency_refusals_read_covered_rows_only(con):
    table(
        con,
        "visit",
        {"at": "TIMESTAMP", "a": "INTEGER", "b": "INTEGER"},
        [("2024-01-01 00:00:00", 1, 1), ("2024-01-01 00:00:00.000001", None, 2)],
    )
    dependency = rule(dependency={"from": ["at", "a"], "to": ["b"]})
    assert dependency_rows(con, "visit", dependency) == ([0], [])


@pytest.mark.parametrize("text", ["a = NULL", "a <> NULL", "NULL < a", "NULL IN (1)"])
def test_comparison_with_the_null_literal_is_refused(con, text):
    table(con, "bed", {"a": "INTEGER"}, [(1,)])
    with pytest.raises(NotImplementedError, match="NULL literal"):
        check_rows(con, "bed", rule(check=text))


def test_versions_repeat_a_one_to_one_key():
    link = rel("locker", "locker", ["locker_id"], ["id"], cardinality="one_to_one")
    window = [{"name": "since", "typeParams": {"validityParams": {"isStart": True}}}]
    contract = {
        "id": "gym",
        "exposes": [expose("locker"), expose("holder", rels=[link], dimensions=window)],
    }
    assert unique_key_sets(contract) == {("locker", ("id",))}


def test_declared_aggregate_needs_the_counted_layout():
    summary = {"function": "count", "from": "fine", "via": "loan"}
    contract = {
        "id": "library.loans",
        "exposes": [
            expose("loan", invariants=[{"id": "n", "derive": "n", "aggregate": summary}]),
            expose("fine", rels=[rel("loan", "loan", ["loan_id"], ["loan_id"])]),
        ],
    }
    namespace = {"emits": {"fine": {"fidelity": {}}}}
    bundle = {
        "kind": "Simulation",
        "extensions": {"com.agentics.flux/1": namespace},
        "spec": {
            "emits": [{"productRef": "library.loans", "exposeId": e} for e in ("loan", "fine")]
        },
    }
    for counts in (None, [{"emit": "fine", "relationship": "other"}]):
        namespace["counts"] = counts
        assert declared(contract, bundle) == set()
        assert undecided(contract, bundle) == {}
    namespace["counts"] = [{"emit": "fine", "relationship": "loan"}]
    assert declared(contract, bundle) == {("loan", "n")}


def gym(rules, emits=None, invariants=(), copies=(), emitted=("pass", "locker")):
    """Two exposes; `pass` carries the rules and links to `locker`."""
    link = rel("locker", "locker", ["locker_id"], ["id"], sharedColumns=list(copies))
    contract = {
        "id": "gym",
        "exposes": [
            expose("locker"),
            expose("pass", rels=[link], invariants=invariants),
        ],
    }
    blocks = {"locker": {}, "pass": {"rules": rules}}
    for name, extra in (emits or {}).items():
        blocks[name].update(extra)
    namespace = {"emits": blocks, "copies": True}
    bundle = {
        "kind": "Simulation",
        "extensions": {"com.agentics.flux/1": namespace},
        "spec": {"emits": [{"productRef": "gym", "exposeId": e} for e in emitted]},
    }
    return contract, bundle


def flux(name, **parts):
    return {"id": name, "language": "flux-expr/2", **parts}


HIDDEN = {
    "pass": {"hiddenColumns": [{"name": "mood", "type": "INT"}, {"name": "age", "type": "INT"}]}
}


def test_a_rule_on_a_hidden_column_is_left_out_alone():
    rules = [
        flux("reads", check="mood > age"),
        flux("in_when", check="visits > 0", when="row.age > 1"),
        flux("in_window", check="RANK() OVER (PARTITION BY locker ORDER BY mood) = 1"),
        flux("sets", derive="mood", expr="1"),
        flux("kept", check="visits > 0"),
    ]
    contract, bundle = gym(
        rules, HIDDEN, invariants=[{"id": "plain", "check": "visits > 0"}], copies=["zone"]
    )
    assert declared(contract, bundle) == {
        ("pass", "kept"),
        ("pass", "plain"),
        ("pass", "locker.zone"),
    }
    assert not_scored(contract, bundle) == {
        ("pass", "reads"): ["age", "mood"],
        ("pass", "in_when"): ["age"],
        ("pass", "in_window"): ["mood"],
    }
    # Which columns a rule that sets one is listed with is not said.
    assert set(undecided(contract, bundle)) == {("pass", "sets")}


def test_later_derive_after_a_hidden_when():
    rules = [
        flux("first", derive="fee", expr="1", when="mood > 1"),
        flux("second", derive="fee", expr="2"),
        flux("other", derive="due", expr="mood"),
        flux("after_other", derive="due", expr="0"),
    ]
    contract, bundle = gym(rules, HIDDEN)
    assert declared(contract, bundle) == {("pass", "after_other")}
    assert not_scored(contract, bundle) == {
        ("pass", "first"): ["mood"],
        ("pass", "other"): ["mood"],
    }
    assert set(undecided(contract, bundle)) == {("pass", "second")}


def test_a_hidden_column_of_another_expose():
    emits = {"locker": {"hiddenColumns": [{"name": "wear", "type": "INT"}]}}
    rules = [flux("far", check="locker.wear > 0"), flux("near", check="visits > 0")]
    contract, bundle = gym(rules, emits)
    assert declared(contract, bundle) == {("pass", "near")}
    assert not_scored(contract, bundle) == {}
    assert set(undecided(contract, bundle)) == {("pass", "far")}


def test_a_hidden_table_darkens_the_expose_that_reads_it():
    emits = {"locker": {"hidden": True}}
    rules = [flux("far", check="locker.id > 0"), flux("near", check="visits > 0")]
    contract, bundle = gym(rules, emits, copies=["zone"])
    assert declared(contract, bundle) == set()
    assert undecided(contract, bundle) == {}
    # A copy alone: the copy is out, and what that means for the other rules is open.
    contract, bundle = gym(rules[1:], emits, copies=["zone"])
    assert declared(contract, bundle) == set()
    assert set(undecided(contract, bundle)) == {("pass", "near")}


def test_what_the_documents_leave_open_is_left_out():
    far = [flux("far", check="locker.id > 0"), flux("near", check="visits > 0")]
    contract, bundle = gym(far, emitted=("pass",))
    assert declared(contract, bundle) == {("pass", "near")}
    assert set(undecided(contract, bundle)) == {("pass", "far")}
    drawn = flux(
        "drawn", check="visits >= 0", generates="visits", distribution={"of": "visits - mood"}
    )
    contract, bundle = gym([drawn], HIDDEN)
    assert declared(contract, bundle) == set()
    assert set(undecided(contract, bundle)) == {("pass", "drawn")}


def test_scored_rules_count_without_the_hidden_columns(con):
    first = flux("first", derive="n", expr="mood", when="loan_id = 10")
    second = flux("second", derive="n", expr="0")
    assert derive_rows(con, "loan", second, earlier=[first]) == ([1, 2, 3], [2])
