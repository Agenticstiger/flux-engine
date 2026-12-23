# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A sentinel's line covers the rows that are left to its copy, and no row an earlier rule sets.

An invoice's ``a_score`` has two contract rules: 5 on a small amount, then a copy of the account's
score, whose sentinel is ``-1``. The invoice holds an account only on a larger amount, so on every
small one the link reaches no row, and the first rule has set 5 there (EXPR-SPEC-2 section 6). Such
a run is right, and one that loses a sentinel is not. The expected counts come from the written rows.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from flux_engine.stages.layout import RunLayout
from flux_engine.stages.run import run
from flux_engine.stages.verify import verify
from tests.bundles import repin_contract

from .test_sentinels_run import NAMESPACE, ROWS
from .test_shared_columns_run import _CONTRACT, _CONTRACT_TEXT, _SIMULATION, _bundle
from .test_verify_links import _checks, _edit

pytestmark = pytest.mark.integration

LINKS = (
    "    links:\n"
    "      - emit: invoice\n"
    "        relationship: account\n"
    '        when: "i_amount > 250"\n'
    "        sentinels: { a_score: '-1' }\n"
)
_LAST_COLUMN = "        - { name: i_amount, type: INT, required: false }\n"
_FIRST = '        - { id: small, derive: a_score, expr: "5", when: "i_amount <= 100" }\n'
_COPY = '        - { id: score_copy, derive: a_score, expr: "account.a_score" }\n'
#: A second copy after the first, which covers no row: the first one has no ``when``.
_SECOND = '        - { id: never, derive: a_score, expr: "account.a_score" }\n'
SENTINEL = "sentinel:account.a_score"


def _ran(tmp_path: Path, rules: str = "", own: str = "") -> Tuple[Path, RunLayout]:
    """A run of the invoices under the contract's *rules*, or under the bundle's *own*."""
    contract = _CONTRACT_TEXT.replace(
        "sharedColumns: [region, a_score, i_account]", "sharedColumns: [region, i_account]"
    )
    assert contract.count(_LAST_COLUMN) == 1
    if rules:
        contract = contract.replace(_LAST_COLUMN, f"{_LAST_COLUMN}      invariants:\n{rules}")
    bundle = _bundle(tmp_path, rows=ROWS, contract=contract)
    simulation = bundle / _SIMULATION
    text = simulation.read_text("utf-8")
    head, invoice, rest = text.replace(NAMESPACE, NAMESPACE + LINKS, 1).rpartition(
        "      invoice:\n"
    )
    assert invoice
    simulation.write_text(f"{head}{invoice}{own}{rest}", "utf-8")
    repin_contract(bundle / _CONTRACT, simulation, "retail.store_star")
    state = tmp_path / "state"
    done = run(bundle, state_dir=state)
    assert done.success, done.stderr
    return bundle, RunLayout.for_state_dir(state, str(done.artifacts["plan"]["run_id"]))


def _rows_of(layout: RunLayout, emit: str = "invoice") -> List[Dict[str, Any]]:
    names = json.loads(layout.seam_attestation_path(emit).read_text("utf-8"))["columns"]
    lines = layout.emit_path(emit).read_text("utf-8").splitlines()
    return [dict(zip(names, json.loads(line), strict=True)) for line in lines]


def _small(row: Dict[str, Any]) -> bool:
    return row["i_amount"] is not None and row["i_amount"] <= 100


@pytest.mark.parametrize("rules", [_FIRST + _COPY, _FIRST + _COPY + _SECOND], ids=["one", "two"])
def test_a_row_an_earlier_rule_sets_is_not_the_sentinels(tmp_path: Path, rules: str) -> None:
    bundle, layout = _ran(tmp_path, rules)
    rows = _rows_of(layout)
    small = [row for row in rows if _small(row)]
    assert small and all(row["a_score"] == 5 and row["i_account"] is None for row in small)
    left = [row for row in rows if row["i_account"] is None and not _small(row)]
    assert left and all(row["a_score"] == -1 for row in left)

    result = verify(
        bundle,
        run_id=layout.run_id,
        state_dir=tmp_path / "state",
        allow_declared_baseline_drift=True,
    )
    lines = {line["rule"]: line for line in result.artifacts["rules"]["emits"]["invoice"]}
    assert (lines["small"]["satisfied"], lines["small"]["total"]) == (len(small), len(small))
    assert (lines[SENTINEL]["satisfied"], lines[SENTINEL]["total"]) == (len(left), len(left))
    assert result.success, result.stderr


def test_a_row_left_to_the_copy_that_loses_its_sentinel_breaks_the_line(tmp_path: Path) -> None:
    bundle, layout = _ran(tmp_path, _FIRST + _COPY)
    left = [row for row in _rows_of(layout) if row["i_account"] is None and not _small(row)]

    def lose(row: Dict[str, Any], cells: List[Any], at: int) -> bool:
        if row["i_account"] is not None or _small(row):
            return False
        cells[at] = 5  # what the first rule sets, on a row it does not cover
        return True

    _edit(layout, "a_score", lose)
    lines = {line.rule_id: line for line in _checks(bundle, layout).rules}
    held = lines[SENTINEL].holds
    assert (held.satisfied, held.total) == (len(left) - 1, len(left))
    assert not lines[SENTINEL].met


def _counts(bundle: Path, layout: RunLayout) -> Dict[str, Tuple[int, int]]:
    """What ``verify`` counts for each of the invoice's rules: satisfied and total."""
    lines = [line for line in _checks(bundle, layout).rules if line.expose_id == "invoice"]
    return {line.rule_id: (line.holds.satisfied, line.holds.total) for line in lines}


def test_a_rule_that_only_reads_the_link_is_not_the_sentinels_copy(tmp_path: Path) -> None:
    """``COALESCE`` gives a row with no account a value of its own, and the rule's own line counts it."""
    reads = _FIRST.replace('"5"', '"COALESCE(account.a_score, 9)"')
    bundle, layout = _ran(tmp_path, reads + _COPY)
    rows = _rows_of(layout)
    small = [row for row in rows if _small(row)]
    left = [row for row in rows if row["i_account"] is None and not _small(row)]
    assert small and {row["a_score"] for row in small} == {9}
    counts = _counts(bundle, layout)
    assert counts["small"] == (len(small), len(small))
    assert counts[SENTINEL] == (len(left), len(left))

    def swap(row: Dict[str, Any], cells: List[Any], at: int) -> bool:
        if not _small(row):
            return False
        cells[at] = -1  # the sentinel, on a row that is not the copy's
        return True

    _edit(layout, "a_score", swap)
    counts = _counts(bundle, layout)
    assert counts["small"] == (len(small) - 1, len(small))
    assert counts[SENTINEL] == (len(left), len(left))


def test_a_guarded_copy_before_the_sentinels_copy_keeps_its_own_rows(tmp_path: Path) -> None:
    """Two rules of the bundle: the first has a ``when``, so the sentinel is the second one's alone."""
    copy = "language: flux-expr/2, derive: a_score, expr: account.customer.cu_age"
    guarded = (
        "        rules:\n"
        f'          - {{ id: guarded, {copy}, when: "account.a_score > 50" }}\n'
        f"          - {{ id: rest, {copy} }}\n"
    )
    bundle, layout = _ran(tmp_path, own=guarded)
    accounts = {row["a_id"]: row for row in _rows_of(layout, "account")}
    rows = [(row, accounts.get(row["i_account"])) for row in _rows_of(layout)]
    first = [(row, account) for row, account in rows if account and account["a_score"] > 50]
    left = [
        row
        for row, account in rows
        if account is None or (account["a_score"] <= 50 and account["a_customer"] is None)
    ]
    unread = [row for row, account in first if account["a_customer"] is None]
    assert unread and all(row["a_score"] is None for row in unread)
    assert left and all(row["a_score"] == -1 for row in left)
    counts = _counts(bundle, layout)
    assert counts["guarded"] == (len(first), len(first))
    assert counts["rest"] == (len(rows) - len(first) - len(left),) * 2
    assert counts[SENTINEL] == (len(left), len(left))
