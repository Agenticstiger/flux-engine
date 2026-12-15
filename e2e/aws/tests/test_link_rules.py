# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The step-3 rules over a relationship (ADR 0011), offline: a toy pair of tables and dsdgen's own."""

from __future__ import annotations

import inspect
from pathlib import Path

import pytest
import yaml

from flux_e2e import link_rules, owner, tpcds

SALE = link_rules.SALE
STORE_STAR = tpcds.SCOPES["store"]


def _toy(con, returns, sales=None):
    """A sale table and a return table keyed by ``(item, ticket)``, with the columns the rules read."""
    con.execute(
        "CREATE TABLE store_sales (ss_item_sk BIGINT, ss_ticket_number BIGINT, ss_customer_sk BIGINT,"
        " ss_sold_date_sk BIGINT, ss_quantity BIGINT, ss_sales_price DECIMAL(7,2),"
        " ss_list_price DECIMAL(7,2))"
    )
    con.execute(
        "CREATE TABLE store_returns (sr_item_sk BIGINT, sr_ticket_number BIGINT,"
        " sr_customer_sk BIGINT, sr_returned_date_sk BIGINT, sr_return_quantity BIGINT,"
        " sr_return_amt DECIMAL(7,2), sr_return_ship_cost DECIMAL(7,2))"
    )
    for i in range(sales or 100):
        con.execute(f"INSERT INTO store_sales VALUES ({i}, 1, {i}, 1000, 10, 2.50, 4.00)")
    for i, row in enumerate(returns):
        con.execute(f"INSERT INTO store_returns VALUES ({i}, 1, {row})")
    return {t: owner._schema(con, t)[0] for t in ("store_sales", "store_returns")}


def _good(i):
    """A return that holds every rule on the toy sale (customer i, day 1000, quantity 10)."""
    return f"{i}, 1010, 4, 10.00, 1.00"


def test_a_toy_source_gets_a_rows_band_rounded_up_from_a_published_count():
    import duckdb

    with duckdb.connect() as con:
        # 20 returns, 12 of which name another customer than the sale's: 60 % violate.
        rows = [_good(i) for i in range(8)] + [_good(i + 50) for i in range(8, 20)]
        schemas = _toy(con, rows)
        written = link_rules.contract_link_invariants(
            con, "store_returns", schemas, minimum_cell=10
        )
    by_id = {entry["id"]: entry for entry in written}
    copy = by_id["return_customer_of_sale"]
    # Checked, not derived: a rule that determines a foreign key is not generated yet.
    assert copy["check"] == f"sr_customer_sk = {SALE}.ss_customer_sk" and "derive" not in copy
    assert copy["when"] == f"{SALE}.ss_customer_sk IS NOT NULL"
    # 12 violating rows are published as 15, an integer, as a rule's band is.
    assert (copy["mustBeLessOrEqualTo"], copy["unit"]) == (15, "rows")
    # Every other rule holds on every covered row, so it carries no band at all.
    for name in (
        "return_date_after_sale",
        "return_quantity_within_sale",
        "return_amount_at_sale_price",
    ):
        assert set(by_id[name]) <= {"id", "check", "derive", "expr", "when"}, name


def test_a_rule_that_few_rows_or_few_people_violate_is_left_out():
    import duckdb

    with duckdb.connect() as con:
        # Three returns name another customer: below the minimum cell of 10 rows.
        schemas = _toy(con, [_good(i) for i in range(17)] + [_good(i + 50) for i in range(17, 20)])
        few_rows = link_rules.contract_link_invariants(
            con, "store_returns", schemas, minimum_cell=10
        )
    assert "return_customer_of_sale" not in {entry["id"] for entry in few_rows}
    with duckdb.connect() as con:
        # Twelve returns break the date bounds, but all of them are one customer's.
        late = ["7, 9999, 4, 10.00, 1.00" for _ in range(12)]
        schemas = _toy(con, [_good(i) for i in range(8)] + late, sales=100)
        few_people = link_rules.contract_link_invariants(
            con, "store_returns", schemas, minimum_cell=10
        )
    assert "return_date_after_sale" not in {entry["id"] for entry in few_people}


def test_an_orphan_return_reads_nulls_and_is_not_covered():
    import duckdb

    with duckdb.connect() as con:
        schemas = _toy(con, [_good(i) for i in range(5)] + [_good(500)], sales=5)
        rule = link_rules.LINK_RULES[0]
        covered, violating, _ = link_rules.counts(con, "store_returns", schemas, rule)
    # The sixth return joins no sale, so the sale's customer is NULL and the row is outside `when`.
    assert (covered, violating) == (5, 0)


def test_a_rule_that_reads_a_column_the_tables_lack_does_not_apply():
    schemas = {
        "store_returns": [{"name": "sr_customer_sk", "type": "BIGINT"}],
        "store_sales": [{"name": "ss_item_sk", "type": "BIGINT"}],
    }
    assert not link_rules.applies("store_returns", schemas, link_rules.LINK_RULES[0])


def test_the_column_sql_reads_only_a_relationship_the_rule_joins():
    column = link_rules.link_column_sql([SALE])
    assert column(None, "sr_customer_sk") == 't."sr_customer_sk"'
    assert column(SALE, "ss_quantity") == f'"{SALE}"."ss_quantity"'
    with pytest.raises(ValueError, match="not a relationship"):
        column("store_returns_sr_store_sk_to_store", "s_store_sk")


def test_the_sale_relationship_is_the_one_the_contract_declares():
    declared = {fk.name for fk in tpcds.foreign_keys(STORE_STAR) if fk.table == "store_returns"}
    assert SALE in declared
    assert SALE == "store_returns_sr_item_sk_sr_ticket_number_to_store_sales"


def test_the_bounds_rules_name_the_column_flux_generates():
    written = [{"id": rule.id} for rule in link_rules.LINK_RULES]
    # The return's date is a foreign key, which no rule determines yet: it is checked only.
    assert link_rules.generates_settings(written) == {
        "return_quantity_within_sale": {"generates": "sr_return_quantity"},
    }
    assert link_rules.generates_settings([{"id": "return_customer_of_sale"}]) == {}


def test_a_run_writes_rules_over_a_relationship_only_when_asked():
    from flux_e2e import cli

    assert inspect.signature(owner.write_contract).parameters["with_link_rules"].default is False
    assert cli.build_parser().parse_args(["run"]).link_rules is False
    assert cli.build_parser().parse_args(["run", "--link-rules"]).link_rules is True
    # A resumed run cannot change it: the contract its finished steps used depends on it.
    assert "linkRules" in cli._LOCKED and cli._BEFORE["linkRules"] is False


def test_no_third_table_reads_the_returned_quantity():
    # The quantity and the amount read it; a third joined-row table over it would withhold
    # the group's rare classes (PROFILE-SPEC section 3), so no other rule does.
    reading = [
        rule.id
        for rule in link_rules.LINK_RULES
        if "sr_return_quantity" in rule.text + (rule.when or "") + (rule.generates or "")
    ]
    assert reading == ["return_quantity_within_sale", "return_amount_at_sale_price"]
    assert link_rules.LAG_BINS == (4, 60, 120, 181)


@pytest.fixture(scope="module")
def dsdgen_source(tmp_path_factory):
    import duckdb

    database = tmp_path_factory.mktemp("link") / "source.duckdb"
    with duckdb.connect(str(database)) as con:
        try:
            con.execute("INSTALL tpcds; LOAD tpcds")
        except duckdb.Error as error:  # pragma: no cover - needs the extension once
            pytest.skip(f"DuckDB's tpcds extension is not available: {error}")
        con.execute("CALL dsdgen(sf=0.01, keys=true)")
    return database


def test_the_link_rules_hold_on_dsdgen_s_own_tables(dsdgen_source):
    import duckdb

    with duckdb.connect(str(dsdgen_source), read_only=True) as con:
        schemas = {table: owner._schema(con, table)[0] for table in STORE_STAR}
        # A rule fails here when a text no longer fits its column, or reads a column that is gone.
        for rule in link_rules.LINK_RULES:
            assert link_rules.applies(rule.table, schemas, rule), rule.id
            covered, violating, people = link_rules.counts(con, rule.table, schemas, rule)
            assert covered > 0, rule.id
            if rule.id == "return_customer_of_sale":
                # dsdgen keeps the sale's customer on most returns and draws the rest.
                assert 0.5 * covered < covered - violating < covered, rule.id
                continue
            # The bounds and the price hold on every return that has a value to check: what
            # violates is the return's own NULL, which dsdgen leaves in about one row in 28.
            target = rule.generates or rule.column
            (own_null,) = con.execute(
                f'SELECT count(*) FROM store_returns t LEFT JOIN store_sales "{SALE}" ON '
                f't.sr_item_sk = "{SALE}".ss_item_sk AND t.sr_ticket_number = "{SALE}".ss_ticket_number '
                f"WHERE t.{target} IS NULL AND {rule.when}"
            ).fetchone()
            assert violating == own_null, rule.id
            assert people <= violating


def test_the_contract_writes_the_link_rules_only_when_asked(dsdgen_source, tmp_path: Path):
    plain = tmp_path / "plain.yaml"
    owner.write_contract(dsdgen_source, STORE_STAR, plain, region="eu-west-1")
    asked = tmp_path / "asked.yaml"
    summary = owner.write_contract(
        dsdgen_source, STORE_STAR, asked, region="eu-west-1", with_link_rules=True
    )
    assert [rule.id for rule in link_rules.LINK_RULES] == summary["rules"]["store_returns"]

    def returns_rules(path: Path):
        contract = yaml.safe_load(path.read_text(encoding="utf-8"))
        (expose,) = [e for e in contract["exposes"] if e["exposeId"] == "store_returns"]
        return expose["contract"].get("invariants", [])

    assert returns_rules(plain) == []
    written = returns_rules(asked)
    assert [entry["id"] for entry in written] == [rule.id for rule in link_rules.LINK_RULES]
    # Every text is one the contract's own relationship can answer: it names that relationship.
    # A band is an integer count of rows: a contract that declares keys carries no float.
    for entry in written:
        assert SALE in (entry.get("expr") or entry["check"])
        if "mustBeLessOrEqualTo" in entry:
            assert entry["unit"] == "rows" and isinstance(entry["mustBeLessOrEqualTo"], int)


def test_one_source_counted_twice_gives_one_comparison(dsdgen_source):
    import duckdb

    with duckdb.connect(str(dsdgen_source), read_only=True) as con:
        schemas = {table: owner._schema(con, table)[0] for table in STORE_STAR}
        counted = link_rules.side_counts(con, schemas)
        joined = con.execute(
            "SELECT count(*) FROM store_returns r JOIN store_sales s ON "
            "r.sr_item_sk = s.ss_item_sk AND r.sr_ticket_number = s.ss_ticket_number"
        ).fetchone()[0]
    assert set(counted["rules"]) == {rule.id for rule in link_rules.LINK_RULES}
    # dsdgen's returns come a few days to a half year after the sale, so the lag's bins hold
    # every joined return whose two dates are known.
    assert counted["lag"]["bins"] == list(link_rules.LAG_BINS)
    assert 0 < sum(counted["lag"]["counts"]) <= joined
    # A run's generated tables are read through views of the same names: the same rows give
    # the same counts.
    with duckdb.connect() as con:
        con.execute(f"ATTACH '{dsdgen_source}' AS src (READ_ONLY)")
        for table in ("store_returns", "store_sales"):
            con.execute(f"CREATE VIEW {table} AS SELECT * FROM src.main.{table}")
        assert link_rules.side_counts(con, schemas) == counted
