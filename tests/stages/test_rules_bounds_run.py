# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A whole run whose invoices are drawn inside their account's window, some of them outside it.

``tests/fixtures/related-star`` is copied and its contract and emits are replaced by two related
tables, account to invoice. The invoice's due date is generated from a bounds form over the
account's opening date (EXPR-SPEC-2 section 6), under a ``percent`` band of positive width, so a
share of the invoices is generated outside the window (section 7). The tests run the bundle through
the pipeline every command uses, and then through ``plan``, ``apply`` and ``verify``:

* the share of invoices outside the window is the middle of the band, and ``verify`` finds it inside;
* the receipt carries the rule's counts, and the evidence text counts the violations injected on purpose;
* a bounds form with no band is counted and never violated, and a bundle with no bounds form and
  no target keeps its receipt free of the ``rules`` key;
* ``--jobs 1`` and ``--jobs 4`` give the same digests and counts;
* kernel 0.1.0 refuses the bundle with ``FLX-6210``, saying which kernel generates it.
"""

from __future__ import annotations

import json
import shutil
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, List

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.core.kernels import KERNEL_V1, KERNEL_V2
from flux_engine.stages import _parallel as parallel
from flux_engine.stages import pipeline
from flux_engine.stages.apply import apply
from flux_engine.stages.layout import RunLayout
from flux_engine.stages.plan import plan
from flux_engine.stages.ship import _injected_violations_text
from flux_engine.stages.validate import validate
from flux_engine.stages.verify import verify as run_verify
from tests.bundles import repin_contract

from .conftest import REPO_ROOT

FIXTURE = REPO_ROOT / "tests" / "fixtures" / "related-star"
_CONTRACT = "store-star.fluid.yml"
_SIMULATION = "simulation.flux.yml"
INVOICES = 2 * parallel.MIN_ROWS_PER_JOB + 301

_BINDING = (
    "    binding:\n      platform: aws\n      format: glue_table\n"
    "      location: {{ database: retail, table: {name}, region: eu-west-1 }}\n"
)

_CONTRACT_TEXT = f"""\
fluidVersion: "0.7.7"
kind: DataProduct
id: retail.store_star
name: Billing
metadata:
  owner:
    team: garden-team
exposes:
  - exposeId: account
    kind: table
{_BINDING.format(name="account")}    contract:
      schema:
        - {{ name: a_id, type: STRING, required: true }}
        - {{ name: a_opened, type: DATE, required: false }}
        - {{ name: a_limit, type: INT, required: false }}
    semantics:
      entities:
        - {{ name: account, type: primary, expr: a_id }}
  - exposeId: invoice
    kind: table
{_BINDING.format(name="invoice")}    contract:
      schema:
        - {{ name: i_id, type: STRING, required: true }}
        - {{ name: i_account, type: STRING, required: false }}
        - {{ name: i_due, type: DATE, required: false }}
        - {{ name: i_amount, type: INT, required: false }}
      invariants:
        - id: due_window
          check: "i_due >= account.a_opened AND i_due <= ADD_DAYS(account.a_opened, 30)"
          mustBeBetween: [8, 12]
          unit: percent
        - id: amount_cap
          check: "i_amount >= 1 AND i_amount <= account.a_limit"
    semantics:
      entities:
        - {{ name: invoice, type: primary, expr: i_id }}
      relationships:
        - name: account
          to: account
          fromColumns: [i_account]
          toColumns: [a_id]
          cardinality: many_to_one
"""

_FIDELITY = """\
        rows: {rows}
        fidelity:
          encoding: {{ fractionalBits: 16, rounding: floor }}
          records: {{ min: 1, max: 1000000 }}
          columns:
{columns}          properties:
            - property: mean
              column: {mean}
              tolerance: {{ type: absolute, value: "100" }}
          budget: {{ maxChecksPerState: 20, maxStateAge: P30D }}
          failureAction: withholdBundle
"""


def _extension(rows: int, *, generates: bool) -> str:
    account = _FIDELITY.format(
        rows=120,
        columns="            a_opened: { range: { min: '2026-01-01', max: '2026-06-30' } }\n"
        "            a_limit: { range: { min: '20', max: '80' } }\n",
        mean="a_limit",
    )
    invoice = _FIDELITY.format(
        rows=rows,
        columns="            i_due: { range: { min: '2026-01-01', max: '2027-12-31' } }\n"
        "            i_amount: { range: { min: '1', max: '500' } }\n",
        mean="i_amount",
    )
    if generates:
        invoice += (
            "        invariants:\n"
            "          due_window:\n            generates: i_due\n"
            "          amount_cap:\n            generates: i_amount\n"
        )
    return f"      account:\n{account}      invoice:\n{invoice}"


def _bundle(
    tmp_path: Path, *, name: str = "bundle", rows: int = 2400, generates: bool = True
) -> Path:
    target = tmp_path / name
    shutil.copytree(FIXTURE, target)
    (target / _CONTRACT).write_text(_CONTRACT_TEXT, "utf-8")
    text = (target / _SIMULATION).read_text("utf-8")
    head, _, _ = text.partition("    - productRef:")
    emits = "".join(
        f"    - productRef: retail.store_star\n      exposeId: {expose}\n"
        '      fluidVersion: "0.7.7"\n'
        '      provenance: { contractDigest: "sha256:' + "0" * 64 + '" }\n'
        for expose in ("account", "invoice")
    )
    extension = "extensions:\n  com.agentics.flux/1:\n    emits:\n" + _extension(
        rows, generates=generates
    )
    (target / _SIMULATION).write_text(head + emits + extension, "utf-8")
    repin_contract(target / _CONTRACT, target / _SIMULATION, "retail.store_star")
    return target


@pytest.fixture(scope="module")
def bundle(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _bundle(tmp_path_factory.mktemp("bounds-run"))


@pytest.fixture(scope="module")
def result(bundle: Path) -> pipeline.PipelineResult:
    return pipeline.execute(bundle, kernel=KERNEL_V2)


def _tables(outcome: pipeline.PipelineResult) -> Dict[str, List[Dict[str, Any]]]:
    return {
        e.resolved.expose_id: [
            dict(zip(list(e.expose.column_names), row, strict=True)) for row in e.rows
        ]
        for e in outcome.emits
    }


def _loop(bundle: Path, state: Path, jobs: int) -> Dict[str, Any]:
    planned = plan(bundle, state_dir=state, jobs=jobs, kernel="0.2.0")
    assert planned.success, planned.stderr
    applied = apply(bundle, state_dir=state, run_id=str(planned.artifacts["run_id"]), jobs=jobs)
    assert applied.success, applied.stderr
    layout = RunLayout.for_state_dir(state, str(applied.artifacts["run_id"]))
    verified = run_verify(
        bundle,
        run_id=layout.run_id,
        state_dir=state,
        allow_declared_baseline_drift=True,
        jobs=jobs,
    )
    assert verified.success, verified.stderr
    return {
        "plan": planned.artifacts.get("plan_digest"),
        "digests": {
            k: v for k, v in applied.artifacts.items() if "digest" in k.lower() and k != "run_id"
        },
        "receipt": json.loads(layout.receipt_path.read_text("utf-8")),
        "verify": verified,
    }


@pytest.mark.integration
def test_the_share_of_invoices_outside_their_window_is_the_middle_of_the_band(
    result: pipeline.PipelineResult,
) -> None:
    tables = _tables(result)
    opened = {row["a_id"]: row["a_opened"] for row in tables["account"]}
    outside = linked = 0
    for row in tables["invoice"]:
        if row["i_account"] is None:
            continue
        linked += 1
        start = opened[row["i_account"]]
        outside += not start <= row["i_due"] <= start + timedelta(days=30)
        assert 1 <= row["i_amount"]
    assert linked == len(tables["invoice"])
    # The band is 8 to 12 percent, its middle 10, and four binomial deviations are about 2.5 points.
    assert abs(outside / linked - 0.10) < 4 * (0.1 * 0.9 / linked) ** 0.5
    invoice = next(e for e in result.emits if e.resolved.expose_id == "invoice")
    assert invoice.dates is not None and not invoice.dates.dated
    counts = invoice.dates.rules_document()
    assert counts["due_window"]["drawn"] == outside
    assert sum(counts["due_window"].values()) == linked
    assert counts["amount_cap"] == {"held": linked, "drawn": 0, "infeasible": 0, "notViolated": 0}
    account = next(e for e in result.emits if e.resolved.expose_id == "account")
    assert account.dates is None


@pytest.mark.integration
def test_the_amounts_stay_inside_the_account_limit(result: pipeline.PipelineResult) -> None:
    tables = _tables(result)
    limits = {row["a_id"]: row["a_limit"] for row in tables["account"]}
    assert all(row["i_amount"] <= limits[row["i_account"]] for row in tables["invoice"])


@pytest.mark.integration
def test_the_plan_lists_the_comparisons_and_the_targets_the_rules_take(
    result: pipeline.PipelineResult,
) -> None:
    invoice = next(e for e in result.emits if e.resolved.expose_id == "invoice")
    assert invoice.plan is not None
    rules = {rule["id"]: rule for rule in invoice.plan.as_document()["rules"]["rules"]}
    assert rules["due_window"]["target"] == "10"
    assert rules["due_window"]["bounds"] == [
        [">=", "account.a_opened"],
        ["<=", "ADD_DAYS(account.a_opened, 30)"],
    ]
    assert "target" not in rules["amount_cap"]


@pytest.mark.integration
def test_kernel_0_1_0_refuses_the_bundle_and_says_which_kernel_generates_it(bundle: Path) -> None:
    with pytest.raises(FluxError) as caught:
        pipeline.execute(bundle, kernel=KERNEL_V1)
    assert caught.value.code.code == "FLX-6210"
    assert "Kernel 0.2.0 generates" in str(caught.value)


@pytest.mark.integration
def test_validate_accepts_the_bundle_as_plan_reads_it(bundle: Path) -> None:
    assert validate(bundle).exit_code == 0


@pytest.mark.integration
def test_the_receipt_the_verified_share_and_the_evidence_text_agree(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path, rows=3000)
    run = _loop(bundle, tmp_path / "state", 1)
    entry = run["receipt"]["emits"]["invoice"]
    counts = entry["rules"]
    assert set(counts) == {"due_window", "amount_cap"}
    assert set(counts["due_window"]) == {"held", "drawn", "infeasible", "notViolated"}
    assert "dates" not in entry and "rules" not in run["receipt"]["emits"]["account"]
    assert sum(counts["due_window"].values()) == 3000 and counts["due_window"]["drawn"] > 0
    rules = {item["rule"]: item for item in run["verify"].artifacts["rules"]["emits"]["invoice"]}
    window = rules["due_window"]
    assert window["total"] == 3000 and window["met"] is True
    # The violating share is inside the band: 8 to 12 percent of the rows are outside the window.
    assert 0.88 * 3000 <= window["satisfied"] <= 0.92 * 3000
    assert window["satisfied"] == 3000 - counts["due_window"]["drawn"]
    assert rules["amount_cap"]["satisfied"] == rules["amount_cap"]["total"] == 3000
    text = _injected_violations_text(run["receipt"])
    assert "Violations injected on purpose into rules" in text
    assert f"`invoice.due_window`: {counts['due_window']['drawn']} drawn and 0 infeasible" in text
    assert "amount_cap" not in text and "date facts" not in text


@pytest.mark.integration
def test_a_bundle_that_generates_nothing_from_its_bounds_keeps_its_receipt(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path, generates=False)
    state = tmp_path / "state"
    planned = plan(bundle, state_dir=state, kernel="0.2.0")
    applied = apply(bundle, state_dir=state, run_id=str(planned.artifacts["run_id"]))
    assert applied.success, applied.stderr
    receipt = json.loads(
        RunLayout.for_state_dir(state, str(planned.artifacts["run_id"])).receipt_path.read_text(
            "utf-8"
        )
    )
    assert all("rules" not in entry and "dates" not in entry for entry in receipt["emits"].values())


@pytest.mark.slow
@pytest.mark.integration
def test_jobs_one_and_four_give_the_same_digests_and_counts(tmp_path: Path) -> None:
    big = _bundle(tmp_path, name="big", rows=INVOICES)
    runs = [_loop(big, tmp_path / f"state-{jobs}", jobs) for jobs in (1, 4)]
    assert runs[0]["plan"] == runs[1]["plan"]
    assert runs[0]["digests"] == runs[1]["digests"]
    first = runs[0]["receipt"]["emits"]["invoice"]
    second = runs[1]["receipt"]["emits"]["invoice"]
    assert first["rules"] == second["rules"]
    assert first["outputDigest"] == second["outputDigest"]
    assert sum(first["rules"]["due_window"].values()) == INVOICES
