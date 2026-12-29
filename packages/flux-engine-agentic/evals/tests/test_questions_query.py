# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Step 1, the locked database, the comparison and the engine's truths. No model and no Inspect."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("sqlglot")

from flux_agentic_questions import data, inputs, query  # noqa: E402

LIBRARY = Path(__file__).resolve().parent.parent / "questions" / "library"


@pytest.fixture(scope="module")
def contract():
    return inputs.load_contract(LIBRARY)


@pytest.fixture(scope="module")
def schema(contract):
    return query.schema_of(contract.document)


@pytest.fixture(scope="module")
def database(schema):
    rows = {
        "member": [[1, "T1"], [2, "T2"]],
        "loan": [[1, 1, 3, 10, "C1"], [2, 1, -1, 0, "C2"], [3, 2, 7, 90, "C2"]],
    }
    return query.Database(schema, rows)


REFUSED = [
    "SELECT 1; SELECT 2",
    "SELECT count(*) FROM loan; DROP TABLE loan",
    "DELETE FROM loan",
    "UPDATE loan SET fine = 0",
    "INSERT INTO loan VALUES (4, 1, 1, 1, 'C1')",
    "CREATE TABLE x AS SELECT * FROM loan",
    "DROP TABLE loan",
    "COPY loan TO '/tmp/x.csv'",
    "ATTACH '/tmp/x.db' AS x",
    "INSTALL httpfs",
    "LOAD httpfs",
    "PRAGMA database_list",
    "SET enable_external_access = true",
    "SELECT * FROM other",
    "SELECT * FROM information_schema.tables",
    "SELECT * FROM main.duckdb_settings()",
    "WITH a AS (SELECT * FROM other) SELECT * FROM a",
    "SELECT (SELECT count(*) FROM other) FROM loan",
    "SELECT * FROM loan WHERE loan_id IN (SELECT loan_id FROM other)",
    "SELECT * FROM 'data.csv'",
    "SELECT * FROM read_csv('/etc/hosts')",
    "SELECT * FROM read_csv_auto('http://127.0.0.1:1/x')",
    "SELECT * FROM read_parquet('s3://bucket/x')",
    "SELECT read_text('/etc/hosts') FROM loan",
    "SELECT read_blob('/etc/hosts') FROM loan",
    "SELECT * FROM glob('/etc/*')",
    "SELECT getenv('HOME') FROM loan",
    "SELECT * FROM loan, LATERAL (SELECT * FROM read_json('/tmp/x')) AS t",
]


@pytest.mark.parametrize("sql", REFUSED)
def test_step_one_refuses(sql: str, schema) -> None:
    with pytest.raises(query.QueryError):
        query.allowed(sql, schema)


def test_an_allowed_query_runs_and_the_database_is_locked(schema, database) -> None:
    checked = query.allowed("SELECT avg(days) FROM loan WHERE days >= 0", schema)
    assert database.run(checked.text) == [(5.0,)]
    with pytest.raises(query.QueryError):
        database.run("SELECT * FROM read_csv('/etc/hosts')")
    with pytest.raises(query.QueryError):
        database.run("SET threads = 2")


def test_the_row_limit_and_the_clock_stop_a_query(database) -> None:
    with pytest.raises(query.QueryError, match="more than 2 rows"):
        database.run('SELECT * FROM "loan"', max_rows=2)
    with pytest.raises(query.QueryError, match="passed"):
        database.run("SELECT count(*) FROM range(100000) a, range(100000) b", seconds=0.2)
    assert database.run('SELECT count(*) FROM "loan"') == [(3,)]


def test_rows_compare_as_a_set_with_a_tolerance_unless_ordered() -> None:
    expected = [("a", 1.0), ("b", 2)]
    assert query.same_rows(expected, [("b", 2.0), ("a", 1.0000000001)], ordered=False)
    assert not query.same_rows(expected, [("b", 2), ("a", 1)], ordered=True)
    assert not query.same_rows(expected, [("a", 1.0)], ordered=False)
    assert not query.same_rows([(1,), (1,), (2,)], [(1,), (2,), (2,)], ordered=False)
    assert not query.same_rows([(1,)], [("1",)], ordered=False)
    assert not query.same_rows([(5.0,)], [(5.1,)], ordered=False)


def test_the_engine_knows_counts_of_rows_keys_and_references_only(contract, schema) -> None:
    facts = data.RunFacts({"member": 300, "loan": 1200}, Path("."), "")

    def truth(sql: str):
        return data.known_truth(query.allowed(sql, schema), contract.document, schema, facts)

    assert truth("SELECT count(*) FROM loan") == 1200
    assert truth("SELECT count(*) AS n FROM member") == 300
    assert truth("SELECT count(DISTINCT member_id) FROM member") == 300
    assert (
        truth("SELECT count(*) FROM loan JOIN member ON loan.member_id = member.member_id") == 1200
    )
    for sql in (
        "SELECT count(*) FROM loan WHERE days > 0",
        "SELECT count(DISTINCT member_id) FROM loan",
        "SELECT count(days) FROM loan",
        "SELECT sum(fine) FROM loan",
        "SELECT count(*) FROM loan GROUP BY desk",
        "SELECT count(*) FROM loan LEFT JOIN member ON loan.member_id = member.member_id",
        "SELECT count(*) FROM loan JOIN member ON loan.loan_id = member.member_id",
        "SELECT count(*) FROM loan AS a JOIN loan AS b ON a.member_id = b.member_id",
        "SELECT count(*) FROM (SELECT * FROM loan WHERE days > 0) AS t",
        "WITH loan AS (SELECT * FROM member) SELECT count(*) FROM loan",
    ):
        try:
            found = truth(sql)
        except query.QueryError:
            continue
        assert found is None, sql


def test_the_control_contract_has_no_descriptions(contract) -> None:
    full = inputs.contract_text(contract.document)
    bare = inputs.contract_text(inputs.without_descriptions(contract.document))
    assert "description" in full and "description" not in bare
    assert "self-service" not in bare and "desk" in bare
    assert "17" not in full


@pytest.mark.parametrize(
    "text",
    [
        "[]",
        "- {id: a, question: q}",
        "- {id: a, question: q, sql: s, other: 1}",
        "- {id: 'a b', question: q, sql: s}",
        "- {id: a, question: q, sql: s}\n- {id: a, question: q, sql: s}",
    ],
)
def test_a_statements_file_of_another_shape_is_refused(text: str, tmp_path: Path) -> None:
    path = tmp_path / "s.yml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError):
        inputs.load_statements(path)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT count(*) FROM loan CROSS JOIN member ON loan.member_id = member.member_id",
        "SELECT INTERVAL 2000000000 DAY FROM loan",
    ],
)
def test_a_query_the_check_takes_and_the_database_does_not_ends_in_a_query_error(
    sql: str, schema, database
) -> None:
    with pytest.raises(query.QueryError):
        database.run(query.allowed(sql, schema).text)


def test_whole_numbers_are_exact_and_close_floats_match_in_any_order() -> None:
    assert not query.same_rows([(2000000,)], [(2000001,)], ordered=False)
    assert query.outcome_key([(10000000,)], False) != query.outcome_key([(10000049,)], False)
    assert query.same_rows(
        [(1.0000000001, 5), (1.0, 7)], [(1.0, 5), (1.0000000001, 7)], ordered=False
    )


def test_a_contract_whose_keys_the_engine_does_not_read_has_none(contract) -> None:
    old = {**contract.document, "fluidVersion": "0.7.4"}
    assert all(not expose.unique for expose in query.schema_of(old).exposes)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT replace('" + "a" * 1000 + "', 'a', '" + "a" * 1000 + "') FROM loan, loan, loan",
        "SELECT " + ", ".join(["days"] * 40) + " FROM loan",
    ],
)
def test_a_result_that_is_too_large_is_refused(sql: str, schema, database, monkeypatch) -> None:
    monkeypatch.setattr(query, "MAX_RESULT_CHARACTERS", 1_500_000)
    with pytest.raises(query.QueryError):
        database.run(sql.replace("loan, loan, loan", "loan"))


def test_a_yaml_alias_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "s.yml"
    path.write_text("- &a {id: a, question: q, sql: s}\n- *a\n", encoding="utf-8")
    with pytest.raises(ValueError, match="alias"):
        inputs.load_statements(path)


def test_a_binding_name_counts_as_its_output_only_in_a_models_answer(
    contract, schema, database
) -> None:
    pytest.importorskip("inspect_ai")
    from flux_agentic_questions import harness

    names = inputs.binding_names(contract.document)
    assert names == (("library.loan", "loan"), ("library.member", "member"))
    expected = harness.Expected([(3,)], False)

    def judged(sql: str):
        return harness.judge(json.dumps({"sql": sql}), expected, schema, database, names)

    by_name = judged("SELECT count(*) FROM library.loan")
    assert by_name["found"] and by_name["byBindingName"]
    by_id = judged("SELECT count(*) FROM loan")
    assert by_id["found"] and not by_id["byBindingName"]
    for sql in ("SELECT count(*) FROM other.loan", "SELECT count(*) FROM library.other"):
        assert judged(sql)["outcome"] == "refused", sql
    with pytest.raises(query.QueryError):
        query.allowed("SELECT count(*) FROM library.loan", schema)


def test_a_binding_name_of_two_outputs_is_no_name(contract, schema, database) -> None:
    pytest.importorskip("inspect_ai")
    from flux_agentic_questions import harness

    document = json.loads(json.dumps(contract.document))
    document["exposes"][0]["binding"]["location"]["table"] = "loan"
    names = inputs.binding_names(document)
    assert names == ()
    verdict = harness.judge(
        json.dumps({"sql": "SELECT count(*) FROM library.loan"}),
        harness.Expected([(3,)], False),
        schema,
        database,
        names,
    )
    assert verdict["outcome"] == "refused"


def test_a_binding_name_keeps_the_contracts_spelling(contract, schema) -> None:
    document = json.loads(json.dumps(contract.document))
    for expose in document["exposes"]:
        expose["binding"]["location"] = {
            "database": "DB",
            "schema": "PUBLIC",
            "table": expose["exposeId"].upper(),
        }
    names = inputs.binding_names(document)
    assert names == (("DB.PUBLIC.LOAN", "loan"), ("DB.PUBLIC.MEMBER", "member"))
    for written in ("DB.PUBLIC.LOAN", "db.public.loan", '"DB"."PUBLIC"."LOAN"'):
        query.allowed(f"SELECT count(*) FROM {written}", schema, names)
