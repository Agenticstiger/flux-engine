# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The owner's joined-row statistics and the availability measurement, offline.

The tables are small in-memory DuckDB tables with the columns the link rules read, never the
tpcds extension.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import types
from pathlib import Path
from typing import Any, Dict, List

import duckdb
import pytest
import yaml

from flux_e2e import availability, cli, joined_rows, link_rules, owner

CHILD, PARENT = joined_rows.CHILD, joined_rows.PARENT
ALL_RULES = [rule.id for rule in link_rules.LINK_RULES]
DISCLOSURE = joined_rows.Disclosure("acro-default", 10, 5, True)


def _tables(con: Any) -> None:
    con.execute(
        "CREATE TABLE store_sales (ss_item_sk BIGINT, ss_ticket_number BIGINT, "
        "ss_customer_sk BIGINT, ss_sold_date_sk BIGINT, ss_quantity BIGINT, "
        "ss_sales_price DECIMAL(7,2))"
    )
    con.execute(
        "CREATE TABLE store_returns (sr_item_sk BIGINT, sr_ticket_number BIGINT, "
        "sr_customer_sk BIGINT, sr_returned_date_sk BIGINT, sr_return_quantity BIGINT, "
        "sr_return_amt DECIMAL(7,2))"
    )


#: The days from the sale to the return, by the lag's kind: one for each cell and each reason.
LAGS = {"c0": 10, "c1": 70, "c2": 150, "below": 1, "above": 300}


def _grid(con: Any, copies: int = 12, skip: Any = None) -> int:
    """Every combination the customer rule and the lag can hold, ``copies`` rows each.

    A sale's customer is known or NULL, and a return's is the sale's or another; a sale's date
    is known or NULL; a return's date is NULL, or a lag in each cell and outside the bins. Every
    return has its own customer, and every sale has one return. Returns how many rows it made.
    """
    rows = 0
    key = 0
    for customer in ("same", "other", "none"):
        for sale_date in (True, False):
            kinds = [*LAGS, "null"] if sale_date else ["null", "known"]
            for kind in kinds:
                if skip is not None and skip(customer, sale_date, kind):
                    continue
                for _ in range(copies):
                    key += 1
                    own = 1000 + key
                    sale_customer = None if customer == "none" else 5000 + key
                    sold = 2450000 if sale_date else None
                    if kind == "null":
                        returned = None
                    elif kind == "known":
                        returned = 2450100
                    else:
                        returned = 2450000 + LAGS[kind]
                    con.execute(
                        "INSERT INTO store_sales VALUES (?, ?, ?, ?, 3, 9.99)",
                        [key, key, sale_customer, sold],
                    )
                    con.execute(
                        "INSERT INTO store_returns VALUES (?, ?, ?, ?, 1, 9.99)",
                        [key, key, sale_customer if customer == "same" else own, returned],
                    )
                    rows += 1
    return rows


def _decide(con: Any, written: List[str], **options: Any) -> joined_rows.Outcome:
    """The decision once the owner chose to release the tables, unless *options* say otherwise."""
    schemas = {table: owner._schema(con, table)[0] for table in (CHILD, PARENT)}
    options.setdefault("without_noise", True)
    return joined_rows.decide(con, schemas, written, DISCLOSURE, **options)


# ---- the tables ---------------------------------------------------------------------------


def test_one_table_per_written_rule_and_one_for_the_lag():
    specs = joined_rows.table_specs(["return_date_after_sale", "return_customer_of_sale"])
    assert [spec.name for spec in specs] == [
        "return_customer_of_sale",
        "return_date_after_sale",
        "lag",
    ]
    customer, date, lag = specs
    assert customer.cells == date.cells == 2 and lag.cells == len(link_rules.LAG_BINS) - 1
    # A rule reads the columns of its texts, a derive's column included.
    assert set(customer.reads) == {("child", "sr_customer_sk"), ("parent", "ss_customer_sk")}
    assert customer.covered_needs == (("parent", "ss_customer_sk"),)
    assert customer.holds_needs == (("child", "sr_customer_sk"),)
    assert ("child", "sr_returned_date_sk") in date.reads and date.reasons == {"not covered"}
    assert lag.operands == (("child", "sr_returned_date_sk"), ("parent", "ss_sold_date_sk"))
    assert lag.reasons == {
        "child operand null",
        "parent operand null",
        "below the bins",
        "above the bins",
    }
    amount = joined_rows.table_specs(["return_amount_at_sale_price"])[0]
    assert ("child", "sr_return_amt") in amount.reads
    # No rule is written: the lag is the only table.
    assert [spec.name for spec in joined_rows.table_specs([])] == ["lag"]


def test_the_written_rules_come_from_the_contract(tmp_path: Path):
    contract = tmp_path / "contract.yaml"
    contract.write_text(
        yaml.safe_dump(
            {
                "exposes": [
                    {"exposeId": "store_sales", "contract": {"invariants": [{"id": "x"}]}},
                    {
                        "exposeId": "store_returns",
                        "contract": {
                            "invariants": [
                                {"id": "return_date_after_sale"},
                                {"id": "not_a_link_rule"},
                            ]
                        },
                    },
                ]
            }
        )
    )
    assert joined_rows.written_rules(contract) == ["return_date_after_sale"]


# ---- what the check is told ---------------------------------------------------------------


def _capture():
    """A check module that records its call, with the real module's classes."""
    real = joined_rows.current_check_module()
    seen: Dict[str, Any] = {}

    def check_relationships(
        tables,
        rows,
        *,
        relationships,
        minimum_cell,
        zeros_disclosive,
        round_count,
        unit_kinds=(),
        parents=(),
        structural=None,
        keys=None,
        parent_domains=None,
        without_noise=False,
    ):
        seen.update(
            tables=list(tables),
            rows=list(rows),
            parents=list(parents),
            keys=keys,
            domains=parent_domains,
            without_noise=without_noise,
            minimum_cell=minimum_cell,
            zeros=zeros_disclosive,
            units=list(unit_kinds),
            structural=structural,
            rounded=[round_count(count) for count in (12, 13, 17, 22, 23)],
        )
        return real.RelationshipDecision(True, "", ((1, 2),) * len(seen["tables"]))

    names = ["RelationshipTable", "ChildRow", "ParentRow", "UnitKind", "Join"]
    module = types.SimpleNamespace(
        **{name: getattr(real, name) for name in names},
        child_label=real.child_label,
        parent_label=real.parent_label,
        COUNTED=real.COUNTED,
        NO_PARENT=real.NO_PARENT,
        check_relationships=check_relationships,
    )
    return module, seen


def test_the_check_is_told_each_rows_facts_and_the_owners_choice():
    con = duckdb.connect()
    _tables(con)
    con.execute(
        "INSERT INTO store_sales VALUES (1, 1, 7, 100, 3, 9.99), (2, 1, NULL, 100, 3, 9.99)"
    )
    con.execute("INSERT INTO store_sales VALUES (3, 1, 8, NULL, 3, 9.99), (4, 1, 8, 100, 3, 9.99)")
    # A return that follows its sale and violates the customer rule, one that has no sale,
    # one with no returned date, and one whose sale has no date.
    con.execute(
        "INSERT INTO store_returns VALUES (1, 1, 9, 130, 1, 9.99), (9, 9, 2, 130, 1, 9.99), "
        "(2, 1, NULL, NULL, 1, 9.99), (3, 1, 8, 130, 1, 9.99)"
    )
    module, seen = _capture()
    outcome = _decide(con, ["return_customer_of_sale"], module=module)
    assert outcome.published and outcome.rows == 4
    assert seen["without_noise"] is True and seen["minimum_cell"] == 10 and seen["zeros"] is True
    assert [kind.relationship for kind in seen["units"]] == [None]
    (key_labels,) = seen["keys"]
    assert key_labels == ("child:sr_item_sk", "child:sr_ticket_number")
    rule_table, lag_table = seen["tables"]
    assert rule_table.reads == {"child:sr_customer_sk", f"parent:{PARENT}:ss_customer_sk"}
    assert lag_table.cells == 3 and "below the bins" in lag_table.reasons
    assert seen["domains"] == {
        f"parent:{PARENT}:ss_customer_sk": ["known", None],
        f"parent:{PARENT}:ss_sold_date_sk": ["known", None],
    }
    by_unit = {row.units: row for row in seen["rows"]}
    violating = by_unit[(9,)]
    assert violating.joins == (True,) and violating.statuses == (0, 0)  # lag 30: the first bin
    assert violating.keys == (("known", "known"),)
    # The facets follow sorted(table.reads): the child column, then the parent column.
    assert violating.facets == (("known", "known"), ("known", "known"))
    orphan = by_unit[(2,)]
    assert orphan.joins == (False,) and orphan.statuses == ("no parent", "no parent")
    assert orphan.facets == (("known", None), ("known", None))
    # No customer and no returned date, on a sale with no customer: not covered, and its
    # child operand is NULL.
    unknown = by_unit[(None,)]
    assert unknown.statuses == ("not covered", "child operand null")
    assert unknown.facets == ((None, None), (None, "known"))
    # A return that keeps its sale's customer holds the rule; its sale has no date.
    holding = by_unit[(8,)]
    assert holding.statuses == (1, "parent operand null")
    assert holding.facets == (("known", "known"), ("known", None))
    # Every sale is handed over once, with whether a return joins it.
    assert sum(1 for _ in seen["parents"]) == 4
    assert sorted(row.has_child for row in seen["parents"]) == [False, True, True, True]


def test_a_check_that_does_not_know_the_newer_arguments_is_called_without_them():
    con = duckdb.connect()
    _tables(con)
    con.execute("INSERT INTO store_sales VALUES (1, 1, 7, 100, 3, 9.99)")
    con.execute("INSERT INTO store_returns VALUES (1, 1, 7, 130, 1, 9.99)")
    seen: Dict[str, Any] = {}

    # An older RelationshipTable has no ``reasons``, and an older ChildRow no ``keys``.
    @dataclasses.dataclass(frozen=True)
    class OldTable:
        key: str
        relationship: int
        cells: int
        reads: frozenset = frozenset()

    @dataclasses.dataclass(frozen=True)
    class OldRow:
        joins: tuple
        statuses: tuple
        facets: tuple
        units: tuple = ()

    def check_relationships(
        tables, rows, *, relationships, minimum_cell, zeros_disclosive, round_count, structural=None
    ):
        seen["tables"] = list(tables)
        seen["rows"] = list(rows)
        return types.SimpleNamespace(published=False, reason="an older reason", rounded=())

    module = types.SimpleNamespace(
        RelationshipTable=OldTable, ChildRow=OldRow, check_relationships=check_relationships
    )
    outcome = _decide(con, [], module=module)
    assert (outcome.published, outcome.reason) == (False, "an older reason")
    assert not hasattr(seen["tables"][0], "reasons")
    assert seen["rows"][0].units == (7,) and not hasattr(seen["rows"][0], "keys")


# ---- what the declarations rule out -------------------------------------------------------


def test_structural_names_only_what_the_declarations_rule_out():
    con = duckdb.connect()
    _tables(con)
    schemas = {table: owner._schema(con, table)[0] for table in (CHILD, PARENT)}
    rt = joined_rows.current_check_module()
    facts = joined_rows.Facts(con, schemas, joined_rows.table_specs(["return_customer_of_sale"]))
    structural = facts.structural(rt)
    child, parent = "child:sr_customer_sk", (0, f"parent:{PARENT}:ss_customer_sk")
    members = (0,)
    # The rule covers a row exactly when the sale's customer is known.
    assert structural(members, ("not covered",), (True,), {child: "known", parent: "known"})
    assert not structural(members, ("not covered",), (True,), {child: "known", parent: None})
    assert structural(members, (0,), (True,), {child: "known", parent: None})
    assert not structural(members, (0,), (True,), {child: None, parent: "known"})
    # Holding it needs the return's own customer; violating it does not.
    assert structural(members, (1,), (True,), {child: None, parent: "known"})
    # The lag leaves a row out for its first NULL operand, and counts only known ones.
    lag_child = "child:sr_returned_date_sk"
    lag_parent = (0, f"parent:{PARENT}:ss_sold_date_sk")
    both = (1,)
    for status, columns, ruled_out in (
        ("child operand null", {lag_child: "known", lag_parent: "known"}, True),
        ("child operand null", {lag_child: None, lag_parent: None}, False),
        ("parent operand null", {lag_child: None, lag_parent: None}, True),
        ("parent operand null", {lag_child: "known", lag_parent: None}, False),
        ("below the bins", {lag_child: "known", lag_parent: None}, True),
        (2, {lag_child: None, lag_parent: "known"}, True),
        (2, {lag_child: "known", lag_parent: "known"}, False),
    ):
        assert structural(both, (status,), (True,), columns) is ruled_out, (status, columns)
    # Nothing is said of how a rule's bounds sit against the lag's bins.
    assert not structural(
        (0, 1),
        (0, 0),
        (True,),
        {child: "known", parent: "known", lag_child: "known", lag_parent: "known"},
    )


def test_a_rule_with_no_when_never_leaves_a_joined_row_uncovered():
    con = duckdb.connect()
    _tables(con)
    schemas = {table: owner._schema(con, table)[0] for table in (CHILD, PARENT)}
    rt = joined_rows.current_check_module()
    facts = joined_rows.Facts(con, schemas, joined_rows.table_specs(["return_customer_of_sale"]))
    bare = joined_rows.TableSpec(
        key="bare",
        cells=2,
        reads=(("child", "sr_customer_sk"),),
        reasons=frozenset(),
        rule=link_rules.LinkRule("bare", CHILD, "sr_customer_sk IS NOT NULL"),
    )
    facts.specs = [bare]
    assert facts.structural(rt)((0,), ("not covered",), (True,), {"child:sr_customer_sk": None})


# ---- the decision -------------------------------------------------------------------------


def test_the_tables_are_published_when_every_class_holds_enough_rows_and_customers():
    con = duckdb.connect()
    _tables(con)
    made = _grid(con)
    outcome = _decide(con, ["return_customer_of_sale"])
    assert outcome.reason == "" and outcome.published and outcome.rows == made
    rule, lag = outcome.rounded
    # 12 rows round to 10 and 24 to 25, as the profiler rounds: to a multiple of 5.
    assert all(count % 5 == 0 for count in rule + lag)
    assert len(rule) == 2 and all(rule)
    assert len(lag) == 3 and all(lag)


def test_the_published_counts_are_the_rounded_counts_of_the_joined_rows():
    con = duckdb.connect()
    _tables(con)
    _grid(con)
    outcome = _decide(con, ["return_customer_of_sale"])
    covered_same = con.execute(
        "SELECT count(*) FILTER (WHERE r.sr_customer_sk = s.ss_customer_sk), "
        "count(*) FILTER (WHERE r.sr_customer_sk <> s.ss_customer_sk) "
        "FROM store_returns r JOIN store_sales s ON r.sr_item_sk = s.ss_item_sk "
        "AND r.sr_ticket_number = s.ss_ticket_number"
    ).fetchone()
    assert outcome.rounded[0] == (
        DISCLOSURE.round_count(covered_same[1]),
        DISCLOSURE.round_count(covered_same[0]),
    )
    in_bins = [
        con.execute(
            "SELECT count(*) FROM store_returns r JOIN store_sales s ON r.sr_item_sk = s.ss_item_sk "
            "AND r.sr_ticket_number = s.ss_ticket_number "
            f"WHERE r.sr_returned_date_sk - s.ss_sold_date_sk {condition}"
        ).fetchone()[0]
        for condition in ("BETWEEN 4 AND 59", "BETWEEN 60 AND 119", "BETWEEN 120 AND 181")
    ]
    assert outcome.rounded[1] == tuple(DISCLOSURE.round_count(count) for count in in_bins)


def test_one_small_class_withholds_every_table_and_the_reason_names_no_count():
    con = duckdb.connect()
    _tables(con)
    # No return follows a sale whose customer is NULL by more than a lag below the bins: the
    # class of rows below the bins with a NULL sale customer holds none.
    _grid(con, skip=lambda customer, sale_date, kind: customer == "none" and kind == "below")
    outcome = _decide(con, ["return_customer_of_sale"])
    assert not outcome.published and outcome.rounded == ()
    assert "class of no rows" in outcome.reason and "zeros are disclosive" in outcome.reason
    assert not any(character.isdigit() for character in outcome.reason.split("store_sales")[-1])


def test_the_tables_are_withheld_unless_the_owner_chose_to_release_them():
    con = duckdb.connect()
    _tables(con)
    _grid(con)
    outcome = _decide(con, [], without_noise=False)
    assert not outcome.published and "explicit choice" in outcome.reason
    schemas = {table: owner._schema(con, table)[0] for table in (CHILD, PARENT)}
    by_default = joined_rows.decide(con, schemas, [], DISCLOSURE)
    assert not by_default.published and "explicit choice" in by_default.reason


# ---- the document -------------------------------------------------------------------------


def _document() -> Dict[str, Any]:
    def table(columns: List[str]) -> Dict[str, Any]:
        return {
            "rowCount": 1000,
            "columns": {n: {"domain": "number", "metrics": {}} for n in columns},
        }

    return {
        "_producer": "https://example.org/producer",
        "_schemaURL": "https://agenticstiger.github.io/flux/engine/spec/profile/1-0-0/FluxProfile.json",
        "disclosureRules": {
            "acro-default": {
                "minimumCell": 10,
                "zerosDisclosive": True,
                "roundingBase": 5,
                "dominance": {"n": 2, "k": "0.90"},
                "pRatio": "0.10",
            }
        },
        "encoding": {"fractionalBits": 16, "rounding": "floor"},
        "tables": {
            CHILD: table(
                [
                    "sr_item_sk",
                    "sr_ticket_number",
                    "sr_customer_sk",
                    "sr_returned_date_sk",
                    "sr_return_quantity",
                    "sr_return_amt",
                ]
            ),
            PARENT: table(
                [
                    "ss_item_sk",
                    "ss_ticket_number",
                    "ss_customer_sk",
                    "ss_sold_date_sk",
                    "ss_quantity",
                    "ss_sales_price",
                ]
            ),
        },
    }


def _step(tmp_path: Path, build, rules=("return_customer_of_sale",)):
    database = tmp_path / "source.duckdb"
    with duckdb.connect(str(database)) as con:
        _tables(con)
        build(con)
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps(_document()))
    contract = tmp_path / "contract.yaml"
    contract.write_text(
        yaml.safe_dump(
            {
                "exposes": [
                    {
                        "exposeId": CHILD,
                        "contract": {"invariants": [{"id": rule} for rule in rules]},
                    }
                ]
            }
        )
    )
    record = tmp_path / "run" / "owner" / "decision.json"
    result = joined_rows.add_joined_rows(profile, database, [CHILD, PARENT], contract, record)
    return result, profile, record


def test_a_published_decision_is_written_with_the_rounded_counts_and_reads_as_1_8_0(tmp_path):
    result, profile, record = _step(tmp_path, _grid)
    assert result["added"] and result["published"] and result["reason"] == ""
    text = profile.read_bytes()
    assert result["digest"] == "sha256:" + hashlib.sha256(text).hexdigest()
    document = json.loads(text)
    assert document["withoutNoise"] == ["joinedRows"]
    assert document["_schemaURL"].endswith("/profile/1-8-0/FluxProfile.json")
    (entry,) = document["relationships"]
    assert entry["name"] == link_rules.SALE and entry["statistics"] == []
    assert entry["child"]["columns"] == ["sr_item_sk", "sr_ticket_number"]
    assert entry["parent"]["columns"] == ["ss_item_sk", "ss_ticket_number"]
    (rule,) = entry["rules"]
    assert rule["rule"] == "return_customer_of_sale"
    (statistic,) = rule["statistics"]
    assert statistic["levels"] == ["false", "true"] and statistic["disclosure"] == "acro-default"
    (group,) = statistic["groups"]
    assert group["status"] == "F" and group["k"] == sum(group["levelCounts"])
    assert all(count % 5 == 0 for count in group["levelCounts"])
    (expression,) = entry["expressions"]
    assert expression["expression"] == {
        "difference": {"column": "sr_returned_date_sk", "parent": "ss_sold_date_sk"}
    }
    (histogram,) = expression["statistics"]
    assert histogram["bins"] == [str(edge) for edge in link_rules.LAG_BINS]
    assert len(histogram["groups"][0]["binCounts"]) == len(link_rules.LAG_BINS) - 1
    # The decision and its reason stay with the run, and name no count.
    kept = json.loads(record.read_text())
    assert (
        kept["published"] is True
        and kept["reason"] == ""
        and kept["withoutNoise"] == ["joinedRows"]
    )
    assert oct(record.stat().st_mode & 0o777) == "0o600"
    # The document reads as the engine reads it, and keeps the counts as written.
    joined_rows.checkout_flux_stats()
    from flux_stats.profile import parse_profile

    (relationship,) = parse_profile(document).relationships
    assert relationship.rules[0].statistics[0].groups[0].status == "F"


def test_a_withheld_decision_writes_every_table_c_and_keeps_the_reason(tmp_path):
    result, profile, record = _step(
        tmp_path, lambda con: _grid(con, copies=9)
    )  # 9 rows a class: below the minimum cell
    assert result["added"] and result["published"] is False
    document = json.loads(profile.read_text())
    (entry,) = document["relationships"]
    groups = [
        statistic["groups"]
        for item in [*entry["rules"], *entry["expressions"]]
        for statistic in item["statistics"]
    ]
    assert groups == [[{"group": "", "status": "C"}]] * 2
    kept = json.loads(record.read_text())
    assert kept["published"] is False and "too few rows" in kept["reason"]
    joined_rows.checkout_flux_stats()
    from flux_stats.profile import parse_profile

    assert (
        parse_profile(document).relationships[0].expressions[0].statistics[0].groups[0].status
        == "C"
    )


def test_a_contract_without_link_rules_leaves_the_profile_as_it_is(tmp_path):
    result, profile, _ = _step(tmp_path, _grid, rules=())
    assert result == {"added": False, "digest": None}
    assert "relationships" not in json.loads(profile.read_text())


def test_a_profile_that_holds_queries_is_refused():
    outcome = joined_rows.Outcome(False, "x", (), tuple(joined_rows.table_specs([])), 10)
    with pytest.raises(ValueError, match="never both"):
        joined_rows.add_to_document({**_document(), "queries": [{}]}, outcome, DISCLOSURE)


def test_the_disclosure_rule_is_the_documents_own():
    assert joined_rows.disclosure_of(_document()) == DISCLOSURE
    with pytest.raises(ValueError, match="exactly one"):
        joined_rows.disclosure_of({"disclosureRules": {}})
    # A tie goes to the even multiple, as the profiler's rounding does.
    assert [DISCLOSURE.round_count(n) for n in (12, 13, 17, 18, 22, 23)] == [10, 15, 15, 20, 20, 25]
    assert DISCLOSURE.round_count(7) == 5 and DISCLOSURE.round_count(8) == 10


# ---- availability -------------------------------------------------------------------------


def _source(path: Path, returns: int = 60) -> Path:
    with duckdb.connect(str(path)) as con:
        con.execute(
            "CREATE TABLE store_sales (ss_item_sk BIGINT, ss_ticket_number BIGINT, "
            "ss_customer_sk BIGINT, ss_sold_date_sk BIGINT, ss_quantity BIGINT, "
            "ss_sales_price DECIMAL(7,2))"
        )
        con.execute(
            "CREATE TABLE store_returns (sr_item_sk BIGINT, sr_ticket_number BIGINT, "
            "sr_customer_sk BIGINT, sr_returned_date_sk BIGINT, sr_return_quantity BIGINT, "
            "sr_return_amt DECIMAL(7,2))"
        )
        for key in range(1, returns + 40):
            con.execute(
                "INSERT INTO store_sales VALUES (?, ?, ?, 2450000, 3, 9.99)", [key, key, 100 + key]
            )
        for key in range(1, returns + 1):
            con.execute(
                "INSERT INTO store_returns VALUES (?, ?, ?, 2450030, 1, 9.99)",
                [key, key, 100 + key],
            )
    return path


def test_a_slice_takes_returns_by_a_seeded_hash_and_nulls_only_the_columns_the_tables_read(
    tmp_path,
):
    source = _source(tmp_path / "source.duckdb")
    with duckdb.connect() as con:
        con.execute(f"ATTACH '{source}' AS src (READ_ONLY)")
        held = availability.slice_tables(con, 25, 0.0, seed=3)
        assert held[CHILD] == 25 and held[PARENT] == 25  # the sales of the slice's tickets
        first = con.execute("SELECT sr_item_sk FROM store_returns ORDER BY 1").fetchall()
        assert con.execute(
            "SELECT count(*) FROM store_returns WHERE sr_customer_sk IS NULL"
        ).fetchone() == (0,)
        availability.slice_tables(con, 25, 0.0, seed=3)
        assert con.execute("SELECT sr_item_sk FROM store_returns ORDER BY 1").fetchall() == first
        availability.slice_tables(con, 25, 0.0, seed=4)
        assert con.execute("SELECT sr_item_sk FROM store_returns ORDER BY 1").fetchall() != first
        # Every cell NULL: the columns the tables read, and never a key.
        availability.slice_tables(con, 25, 1.0, seed=3)
        for table, columns in availability._nulled().items():
            for column in columns:
                assert con.execute(f"SELECT count({column}) FROM {table}").fetchone() == (0,)
        assert con.execute(
            "SELECT count(sr_item_sk), count(sr_ticket_number) FROM store_returns"
        ).fetchone() == (25, 25)
        # A slice larger than the source is the whole source.
        assert availability.slice_tables(con, 10_000, 0.0, seed=3)[CHILD] == 60
        # Some, not all, at a share between.
        availability.slice_tables(con, 60, 0.5, seed=3)
        (nulls,) = con.execute(
            "SELECT count(*) FROM store_returns WHERE sr_customer_sk IS NULL"
        ).fetchone()
        assert 10 < nulls < 50


def test_the_measurement_reports_each_slice_with_the_checks_reason(tmp_path):
    source = _source(tmp_path / "source.duckdb")
    result = availability.measure(0.0, (30, 60), (0.0, 0.5), seed=3, source=source)
    assert [(s["returns"], s["nullShare"]) for s in result["slices"]] == [
        (30, 0.0),
        (60, 0.0),
        (30, 0.5),
        (60, 0.5),
    ]
    for entry in result["slices"]:
        assert set(entry) >= {"returnsHeld", "salesHeld", "current"}
        assert entry["current"]["published"] is False and entry["current"]["reason"]
        assert "checkModule" not in entry
    assert result["rules"] == ALL_RULES and result["checkModule"] is None
    written = availability.write(result, tmp_path / "out")
    assert [path.name for path in written] == ["availability.json", "availability.md"]
    assert json.loads(written[0].read_text()) == json.loads(json.dumps(result))
    table = written[1].read_text()
    assert "| returns | NULL share | current check |" in table
    assert table.count("| withheld: ") == 4 and "second check" not in table


OLDER = """
from dataclasses import dataclass


@dataclass(frozen=True)
class RelationshipTable:
    key: str
    relationship: int
    cells: int
    reads: frozenset = frozenset()


@dataclass(frozen=True)
class ChildRow:
    joins: tuple
    statuses: tuple
    facets: tuple
    units: tuple = ()


class Decision:
    def __init__(self, published, reason):
        self.published, self.reason, self.rounded = published, reason, ()


def check_relationships(tables, rows, *, relationships, minimum_cell, zeros_disclosive,
                        round_count, unit_kinds=(), parents=(), structural=None):
    seen = sum(1 for _ in rows)
    return Decision(seen > 40, "" if seen > 40 else "an older check withholds " + tables[0].key)
"""


def test_a_second_check_module_judges_the_same_slices_and_is_adapted_to_its_arguments(tmp_path):
    source = _source(tmp_path / "source.duckdb")
    module = tmp_path / "relationship_tables.py"
    module.write_text(OLDER)
    result = availability.measure(0.0, (30, 60), (0.0,), seed=3, source=source, check_module=module)
    verdicts = [entry["checkModule"] for entry in result["slices"]]
    assert verdicts[0]["published"] is False and "an older check withholds" in verdicts[0]["reason"]
    assert verdicts[1] == {"published": True, "reason": ""}
    assert result["checkModule"] == str(module)
    table = availability.markdown(result)
    assert "second check" in table and "| published |" in table
    # A module that cannot be called is reported, not skipped.
    (tmp_path / "broken.py").write_text("def check_relationships(a):\n    return 1\n")
    broken = availability.measure(
        0.0, (30,), (0.0,), seed=3, source=source, check_module=tmp_path / "broken.py"
    )
    assert broken["slices"][0]["checkModule"]["published"] is None
    assert "refused the call" in broken["slices"][0]["checkModule"]["reason"]
    (tmp_path / "empty.py").write_text("x = 1\n")
    with pytest.raises(ValueError, match="check_relationships"):
        availability.load_check_module(tmp_path / "empty.py")


def test_the_availability_command_takes_sizes_shares_and_a_second_check(tmp_path):
    args = cli.build_parser().parse_args(
        [
            "availability",
            "--scale-factor",
            "0.5",
            "--sizes",
            "10,20",
            "--null-shares",
            "0,0.1",
            "--check-module",
            "old.py",
            "--out",
            str(tmp_path),
        ]
    )
    assert (args.scale_factor, args.sizes, args.null_shares) == (0.5, (10, 20), (0.0, 0.1))
    assert args.check_module == Path("old.py") and args.out == tmp_path
    defaults = cli.build_parser().parse_args(["availability", "--out", str(tmp_path)])
    assert defaults.sizes == (1500, 30000) and defaults.null_shares == (0.0, 0.04)
    assert defaults.scale_factor == 1.0 and defaults.check_module is None
