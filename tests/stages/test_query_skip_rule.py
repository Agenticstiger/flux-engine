# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The skip rule of ``verify`` is fail-closed (PROFILE-SPEC 5c).

A question that references a transformed column is skipped unless it is one of the provably relative
forms: a count or a share of rows, a ratio of two quantities of one scale family, or an order
comparison between two columns of one shift family. A scale family counts as relative only when every
entry of the family says ``sharedFactor: true``. Everything else that reads such a column (a
negation, a function, arithmetic, a case, a cast, a window, a form that cannot be resolved) is skipped.
"""

from __future__ import annotations

import logging
from typing import Optional

import pytest

pytest.importorskip("sqlglot")

from flux_engine.consumers._relative import absolute_value_of as _absolute_value_of  # noqa: E402
from flux_engine.consumers.check import check_registry  # noqa: E402
from flux_engine.consumers.schema import ExposeSchema, bundle_schema  # noqa: E402
from flux_engine.seam.consumers import read_consumers_block  # noqa: E402
from flux_stats.confidentiality import Confidentiality, Transform  # noqa: E402

pytestmark = pytest.mark.unit

SCHEMA = bundle_schema(
    [
        ExposeSchema(
            "dues",
            (
                ("id", "BIGINT"),
                ("amount", "DECIMAL(10,2)"),
                ("cost", "DECIMAL(10,2)"),
                ("fee", "DECIMAL(10,2)"),
                ("tip", "DECIMAL(10,2)"),
                ("paid_on", "DATE"),
                ("due_on", "DATE"),
                ("club", "VARCHAR"),
                ("note", "VARCHAR"),
            ),
            unique=(("id",),),
        ),
        ExposeSchema("account", (("id", "BIGINT"), ("plan", "VARCHAR")), unique=(("id",),)),
    ]
)
BLOCK = Confidentiality(
    classification="confidential",
    tier=("distorted",),
    transforms=(
        Transform("dues", "amount", "scale", "money", shared_factor=True),
        Transform("dues", "cost", "scale", "money", shared_factor=True),
        Transform("dues", "fee", "scale", "fees"),
        Transform("dues", "tip", "scale", "tips"),
        Transform("dues", "paid_on", "shift", "dates"),
        Transform("dues", "due_on", "shift", "dates"),
        Transform("dues", "club", "permute", "clubs"),
    ),
)


@pytest.fixture(autouse=True)
def _quiet_sqlglot() -> None:
    logging.getLogger("sqlglot").setLevel(logging.ERROR)


def _named(sql: str, block: Confidentiality = BLOCK) -> Optional[str]:
    registry = read_consumers_block(
        {"queries": [{"id": "q", "sql": sql}]}, emits=frozenset({"dues", "account"}), where="c"
    )
    query = check_registry(registry, SCHEMA).queries[0]
    return _absolute_value_of(block, query, SCHEMA)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM dues WHERE club <> 'uptown'",
        "SELECT * FROM dues WHERE club NOT IN ('uptown')",
        "SELECT * FROM dues WHERE NOT club = 'uptown'",
        "SELECT * FROM dues WHERE year(paid_on) = 2025",
        "SELECT * FROM dues WHERE amount * 2 > 100",
        "SELECT * FROM dues WHERE amount > 100",
        "SELECT * FROM dues WHERE paid_on < DATE '2025-03-01'",
        "SELECT * FROM dues WHERE CASE WHEN amount > 1 THEN TRUE ELSE FALSE END",
        "SELECT * FROM dues WHERE CAST(amount AS INTEGER) = 1",
        "SELECT * FROM (SELECT *, SUM(amount) OVER () AS total FROM dues) WHERE total > 0",
        "SELECT * FROM dues ORDER BY club, id LIMIT 3",
        "SELECT club, COUNT(*) FROM dues GROUP BY club",
        "SELECT SUM(amount) FROM dues",
        "SELECT SUM(amount) / SUM(fee) FROM dues",
        "SELECT SUM(amount) / 100 FROM dues",
        "SELECT SUM(CASE WHEN club = 'x' THEN amount END) / SUM(amount) FROM dues",
        "SELECT * FROM dues WHERE paid_on < amount",
        "SELECT * FROM dues WHERE amount < cost",
        "SELECT * FROM dues WHERE amount = fee",
        "WITH x AS (SELECT amount AS a FROM dues) SELECT * FROM x WHERE a > 5",
        "SELECT * FROM account WHERE plan IN (SELECT club FROM dues)",
        "SELECT club FROM dues UNION SELECT plan FROM account",
        "SELECT * FROM dues d JOIN account a ON d.club = a.plan",
        "SELECT SUM(CASE club WHEN 'x' THEN amount END) / SUM(cost) FROM dues",
        "SELECT SUM(CASE paid_on WHEN DATE '2025-01-01' THEN amount END) / SUM(cost) FROM dues",
        "SELECT SUM(CASE amount WHEN 100 THEN cost END) / SUM(cost) FROM dues",
        "SELECT SUM(CASE WHEN id > 3 THEN amount ELSE 1 END) / SUM(cost) FROM dues",
        "SELECT MAX(CASE WHEN id > 3 THEN amount ELSE 1000 END) / MAX(cost) FROM dues",
        "SELECT SUM(amount) / SUM(CASE WHEN id > 3 THEN cost ELSE 7 END) FROM dues",
        "SELECT * FROM dues WHERE (SELECT SUM(CASE WHEN note = 'x' THEN amount ELSE 1000 END)"
        " / SUM(cost) FROM dues d2 WHERE d2.id = dues.id) > 1",
        "SELECT * FROM dues WHERE club > (SELECT MIN(club) FROM dues)",
        "SELECT * FROM dues WHERE club <= (SELECT MIN(club) FROM dues)",
        "SELECT * FROM dues WHERE club > (SELECT MAX(club) FROM dues)",
        "SELECT * FROM dues WHERE (SELECT MIN(club) FROM dues) < club",
        "SELECT * FROM dues WHERE club > (SELECT MAX(club) FROM dues d2 WHERE d2.id < dues.id)",
    ],
)
def test_a_form_that_is_not_provably_relative_is_skipped(sql: str) -> None:
    assert _named(sql) is not None


@pytest.mark.parametrize(
    ("sql", "named"),
    [
        ("SELECT * FROM dues WHERE club <> 'uptown'", "dues.club"),
        ("SELECT * FROM dues WHERE year(paid_on) = 2025", "dues.paid_on"),
        ("SELECT * FROM dues WHERE amount * 2 > 100", "dues.amount"),
    ],
)
def test_the_note_names_the_column(sql: str, named: str) -> None:
    assert _named(sql) == named


def test_a_reference_that_cannot_be_resolved_names_the_table() -> None:
    sql = "SELECT * FROM (SELECT amount * 2 AS twice FROM dues) WHERE twice > 5"
    assert _named(sql) == "dues.amount"
    union = "SELECT * FROM (SELECT amount AS v FROM dues UNION SELECT cost FROM dues) WHERE v > 5"
    named = _named(union)
    assert named is not None and "dues" in named


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM dues",
        "SELECT * FROM dues WHERE note = 'x'",
        "SELECT COUNT(*) FROM dues",
        "SELECT COUNT(amount), COUNT(DISTINCT club) FROM dues",
        "SELECT * FROM dues WHERE amount IS NULL",
        "SELECT * FROM dues WHERE paid_on IS NOT NULL",
        "SELECT SUM(amount) / SUM(cost) FROM dues",
        "SELECT SUM(amount) / AVG(amount) FROM dues",
        "SELECT SUM(CASE WHEN note = 'x' THEN amount END) / SUM(amount) FROM dues",
        "SELECT * FROM dues WHERE paid_on < due_on",
        "SELECT * FROM dues WHERE due_on >= paid_on",
        "SELECT * FROM account WHERE plan = 'basic'",
    ],
)
def test_a_provably_relative_form_is_not_skipped(sql: str) -> None:
    assert _named(sql) is None


def test_a_table_without_transforms_is_never_skipped() -> None:
    registry = read_consumers_block(
        {"queries": [{"id": "q", "sql": "SELECT * FROM dues WHERE club <> 'x'"}]},
        emits=frozenset({"dues", "account"}),
        where="c",
    )
    query = check_registry(registry, SCHEMA).queries[0]
    bare = Confidentiality(classification="confidential", tier=("distorted",))
    assert _absolute_value_of(bare, query, SCHEMA) is None


def test_a_skip_note_with_a_line_break_forges_no_line_of_the_text() -> None:
    from flux_engine.concordance.queries import QueryRow, _query_line

    reason = "names an absolute value of a transformed column dues.amount\n  threshold overall: met"
    row = QueryRow(
        "q", "calibration", "sha256:0", None, None, None, None, None, None, "skipped", None, reason
    )
    line = _query_line(row)
    assert "\n" not in line


@pytest.mark.parametrize(
    "status", ["crashed", "timedOut", "outOfMemory", "error", "versionsDiffer"]
)
def test_a_skip_leaves_a_row_that_failed_to_run_as_it_was(status: str) -> None:
    from flux_engine.concordance.queries import QueryRow
    from flux_engine.stages._query_skips import skip_rows

    failed = QueryRow(
        "q", "calibration", "sha256:0", None, None, None, None, None, None, status, None, "why"
    )
    measured = QueryRow(
        "m", "calibration", "sha256:1", 5, 10, None, None, None, None, "measured", None
    )
    rows = skip_rows(
        (failed, measured), {"q": "names an absolute value", "m": "names an absolute value"}
    )
    assert rows[0] == failed
    assert rows[1].status == "skipped" and rows[1].rows is None


def test_calibrate_skips_what_verify_skips_and_owes_no_gap_for_it() -> None:
    from types import SimpleNamespace

    from flux_engine.calibrate.fit import _counted

    registry = read_consumers_block(
        {
            "queries": [
                {"id": "moved", "sql": "SELECT * FROM dues WHERE club <> 'x'"},
                {"id": "relative", "sql": "SELECT * FROM dues"},
            ]
        },
        emits=frozenset({"dues", "account"}),
        where="c",
    )
    prepared = SimpleNamespace(
        registry=registry,
        checked=check_registry(registry, SCHEMA),
        plan=SimpleNamespace(schema=SCHEMA),
        pinned=SimpleNamespace(profile=SimpleNamespace(confidentiality=BLOCK, queries=())),
    )
    counted = _counted(prepared, held_out=False)  # type: ignore[arg-type]
    assert list(counted.skips) == ["moved"]
    assert counted.skips["moved"].endswith("dues.club")


@pytest.mark.parametrize(
    ("sql", "skipped"),
    [
        ("SELECT * FROM dues WHERE amount > (SELECT AVG(amount) FROM dues)", False),
        ("SELECT * FROM dues WHERE amount <= (SELECT MAX(cost) FROM dues)", False),
        ("SELECT * FROM dues WHERE amount > (SELECT SUM(amount) FROM dues)", False),
        ("SELECT * FROM dues WHERE paid_on > (SELECT MIN(due_on) FROM dues)", False),
        ("SELECT * FROM dues WHERE paid_on > (SELECT AVG(paid_on) FROM dues)", True),
        ("SELECT * FROM dues WHERE amount > (SELECT AVG(amount) FROM dues) + 10", True),
        ("SELECT * FROM dues WHERE amount > 2 * (SELECT AVG(amount) FROM dues)", True),
        ("SELECT * FROM dues WHERE amount > (SELECT AVG(fee) FROM dues)", True),
        ("SELECT * FROM dues WHERE amount > (SELECT AVG(amount) + 1 FROM dues)", True),
        ("SELECT * FROM dues WHERE amount > (SELECT AVG(amount) FROM dues WHERE club = 'x')", True),
    ],
)
def test_a_scaled_or_shifted_column_against_a_summary_of_its_family_is_relative(
    sql: str, skipped: bool
) -> None:
    assert (_named(sql) is not None) is skipped


#: ``tip`` is a scale family that says nothing of its factor, so it may be drawn for each contributor.
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT SUM(tip) / AVG(tip) FROM dues",
        "SELECT MAX(tip) / MIN(tip) FROM dues",
        "SELECT * FROM dues WHERE tip > (SELECT AVG(tip) FROM dues)",
        "SELECT * FROM dues WHERE tip <= (SELECT MAX(tip) FROM dues)",
        "SELECT * FROM dues WHERE tip > (SELECT SUM(tip) FROM dues)",
        "SELECT * FROM dues WHERE (SELECT MAX(tip) FROM dues) > tip",
    ],
)
def test_a_scale_family_without_a_shared_factor_is_skipped_for_a_ratio_and_an_extreme(
    sql: str,
) -> None:
    assert _named(sql) == "dues.tip"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT SUM(amount) / SUM(cost) FROM dues",
        "SELECT MAX(amount) / MIN(cost) FROM dues",
        "SELECT * FROM dues WHERE amount > (SELECT AVG(amount) FROM dues)",
        "SELECT * FROM dues WHERE amount <= (SELECT MAX(cost) FROM dues)",
        "SELECT * FROM dues WHERE (SELECT MAX(amount) FROM dues) > cost",
    ],
)
def test_a_scale_family_with_a_shared_factor_runs_the_same_questions(sql: str) -> None:
    assert _named(sql) is None


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COUNT(tip) FROM dues",
        "SELECT COUNT(DISTINCT tip) FROM dues",
        "SELECT * FROM dues WHERE tip IS NOT NULL",
    ],
)
def test_count_forms_of_a_scale_family_stay_relative_whatever_it_says_of_its_factor(
    sql: str,
) -> None:
    assert _named(sql) is None


@pytest.mark.parametrize(
    ("sql", "skipped"),
    [
        # A ratio is not invariant under a shift, and an extreme is not invariant under a permutation.
        ("SELECT SUM(paid_on) / SUM(due_on) FROM dues", True),
        ("SELECT MAX(club) FROM dues", True),
        ("SELECT * FROM dues WHERE club > (SELECT MIN(club) FROM dues)", True),
        # An order comparison within one shift family, and a shift column against an extreme, stay relative.
        ("SELECT * FROM dues WHERE paid_on < due_on", False),
        ("SELECT * FROM dues WHERE paid_on > (SELECT MIN(due_on) FROM dues)", False),
    ],
)
def test_shift_and_permute_keep_their_own_rules(sql: str, skipped: bool) -> None:
    assert (_named(sql) is not None) is skipped


#: ``amount`` says its factor is shared and ``cost`` says nothing, though both are of one family.
MIXED = Confidentiality(
    classification="confidential",
    tier=("distorted",),
    transforms=(
        Transform("dues", "amount", "scale", "money", shared_factor=True),
        Transform("dues", "cost", "scale", "money"),
    ),
)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT SUM(amount) / SUM(cost) FROM dues",
        "SELECT SUM(cost) / SUM(amount) FROM dues",
        "SELECT MAX(amount) / MIN(cost) FROM dues",
        "SELECT * FROM dues WHERE amount > (SELECT AVG(amount) FROM dues)",
        "SELECT * FROM dues WHERE cost > (SELECT AVG(cost) FROM dues)",
        "SELECT * FROM dues WHERE amount <= (SELECT MAX(cost) FROM dues)",
        "SELECT * FROM dues WHERE (SELECT MAX(amount) FROM dues) > cost",
    ],
)
def test_a_scale_family_that_mixes_a_shared_entry_and_an_unstated_one_is_skipped(sql: str) -> None:
    """A family counts as shared only when each of its entries says so."""
    assert _named(sql, MIXED) is not None
    assert _named(sql) is None, "the same question runs when each entry says so"


def test_every_entry_of_the_family_saying_so_makes_it_shared() -> None:
    sql = "SELECT SUM(amount) / SUM(cost) FROM dues"
    assert _named(sql, MIXED) is not None
    assert _named(sql) is None


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM dues WHERE tip >= (SELECT MIN(tip) FROM dues)",
        "SELECT * FROM dues WHERE tip < (SELECT MAX(tip) FROM dues)",
        "SELECT * FROM dues WHERE (SELECT MIN(tip) FROM dues) <= tip",
    ],
)
def test_an_extreme_form_against_an_unshared_scale_family_is_skipped(sql: str) -> None:
    assert _named(sql) == "dues.tip"


def _with_quantile(sql: str, column: str) -> Optional[str]:
    """The rule's answer for *sql* with its ``MAX(column)`` made ``QUANTILE(column, 0.5)``.

    The registry admits no quantile function today, so the tree of the checked query is rewritten:
    the rule reads the tree, and a quantile is a form it names beside the extremes.
    """
    import dataclasses

    from sqlglot import exp

    registry = read_consumers_block(
        {"queries": [{"id": "q", "sql": sql}]}, emits=frozenset({"dues", "account"}), where="c"
    )
    query = check_registry(registry, SCHEMA).queries[0]
    tree = query.tree.copy()
    extreme = next(tree.find_all(exp.Max))
    extreme.replace(exp.Quantile(this=extreme.this.copy(), quantile=exp.Literal.number("0.5")))
    assert not list(tree.find_all(exp.Max))
    return _absolute_value_of(BLOCK, dataclasses.replace(query, tree=tree), SCHEMA)


def test_a_quantile_form_follows_the_familys_factor() -> None:
    shared = "SELECT * FROM dues WHERE amount > (SELECT MAX(amount) FROM dues)"
    unshared = "SELECT * FROM dues WHERE tip > (SELECT MAX(tip) FROM dues)"
    assert _with_quantile(shared, "amount") is None
    assert _with_quantile(unshared, "tip") == "dues.tip"
