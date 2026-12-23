# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A whole run whose invoices are dated by a FLUX-side check, two links away from the row.

Customer, account and invoice, on the bundle ``test_rules_bounds_run`` builds. The invoice's due date
is drawn between two dates of the customer its account belongs to, a chain no contract text can
follow, and a share of the invoices is generated outside them. A FLUX-side ``derive`` with a band
sets the amount. The tests take the bundle through ``validate``, ``plan``, ``apply`` and ``verify``:

* ``verify`` counts each rule as the run did, and holds its share to its band, on both forms;
* the receipt and the evidence text count the violations injected on purpose;
* ``--jobs 1`` and ``--jobs 4`` give the same digests and counts.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from flux_engine.core.kernels import KERNEL_V2
from flux_engine.generator import rules as rules_module
from flux_engine.stages import pipeline
from flux_engine.stages.replay import replay
from flux_engine.stages.ship import _injected_violations_text
from flux_engine.stages.validate import validate
from tests.bundles import repin_contract

from . import test_fk_rules_run as keyed
from . import test_rules_bounds_run as bounds

pytestmark = pytest.mark.integration

ROWS = 3000

_KEYED = """\
    semantics:
      entities:
        - {{ name: {name}, type: primary, expr: {key} }}
"""
_LINK = """\
      relationships:
        - name: {to}
          to: {to}
          fromColumns: [{column}]
          toColumns: [{key}]
          cardinality: many_to_one
"""


def _expose(name: str, key: str, columns: str, link: str = "") -> str:
    listed = "".join(
        f"        - {{ name: {column.split()[0]}, type: {column.split()[1]}, required: false }}\n"
        for column in columns.split(", ")
    )
    return (
        f"  - exposeId: {name}\n    kind: table\n{bounds._BINDING.format(name=name)}"
        f"    contract:\n      schema:\n        - {{ name: {key}, type: STRING, required: true }}\n"
        + listed
        + _KEYED.format(name=name, key=key)
        + link
    )


_CONTRACT = (
    bounds._CONTRACT_TEXT.partition("exposes:\n")[0]
    + "exposes:\n"
    + _expose("customer", "c_id", "c_since DATE, c_until DATE, c_score INT")
    + _expose(
        "account",
        "a_id",
        "a_customer STRING, a_limit INT",
        _LINK.format(to="customer", column="a_customer", key="c_id"),
    )
    + _expose(
        "invoice",
        "i_id",
        "i_account STRING, i_due DATE, i_amount INT",
        _LINK.format(to="account", column="i_account", key="a_id"),
    )
)

_RULES = """\
        rules:
          - id: due_window
            language: flux-expr/2
            check: "i_due >= account.customer.c_since AND i_due <= account.customer.c_until"
            generates: i_due
            mustBeBetween: [8, 12]
            unit: percent
            target: "9"
          - id: amount_of_score
            language: flux-expr/2
            derive: i_amount
            expr: "account.customer.c_score + 1"
            mustBeBetween: [3, 7]
            unit: percent
"""

_COLUMNS = {
    "customer": (
        "            c_since: { range: { min: '2026-01-01', max: '2026-06-30' } }\n"
        "            c_until: { range: { min: '2026-09-01', max: '2026-12-31' } }\n"
        "            c_score: { range: { min: '20', max: '80' } }\n",
        "c_score",
        40,
    ),
    "account": ("            a_limit: { range: { min: '20', max: '80' } }\n", "a_limit", 120),
    "invoice": (
        "            i_due: { range: { min: '2025-01-01', max: '2027-12-31' } }\n"
        "            i_amount: { range: { min: '1', max: '500' } }\n",
        "i_amount",
        0,
    ),
}


def _bundle(tmp_path: Path, rows: int = ROWS) -> Path:
    target = tmp_path / "bundle"
    shutil.copytree(bounds.FIXTURE, target)
    contract, simulation = target / bounds._CONTRACT, target / bounds._SIMULATION
    contract.write_text(_CONTRACT, "utf-8")
    head = simulation.read_text("utf-8").partition("    - productRef:")[0]
    emits = "".join(
        f"    - productRef: retail.store_star\n      exposeId: {expose}\n"
        '      fluidVersion: "0.7.7"\n'
        '      provenance: { contractDigest: "sha256:' + "0" * 64 + '" }\n'
        for expose in _COLUMNS
    )
    blocks = "".join(
        f"      {expose}:\n"
        + bounds._FIDELITY.format(rows=count or rows, columns=columns, mean=mean)
        for expose, (columns, mean, count) in _COLUMNS.items()
    )
    simulation.write_text(
        head + emits + "extensions:\n  com.agentics.flux/1:\n    emits:\n" + blocks + _RULES,
        "utf-8",
    )
    repin_contract(contract, simulation, "retail.store_star")
    return target


def test_verify_holds_each_share_to_its_band_and_agrees_with_the_receipt(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    assert validate(bundle).exit_code == 0
    run = bounds._loop(bundle, tmp_path / "state", 1)
    counts = run["receipt"]["emits"]["invoice"]["rules"]
    assert set(counts) == {"due_window", "amount_of_score"}
    listed = run["verify"].artifacts["rules"]["emits"]["invoice"]
    found = {item["rule"]: item for item in listed}
    for name, form, low, high in (
        ("due_window", "check", 8, 12),
        ("amount_of_score", "derive", 3, 7),
    ):
        rule = found[name]
        assert (rule["form"], rule["origin"], rule["enforced"]) == (form, "bundle", True)
        assert rule["total"] == sum(counts[name].values()) == ROWS
        drawn = counts[name]["drawn"]
        assert low * ROWS < 100 * drawn < high * ROWS
        assert rule["satisfied"] == ROWS - drawn
        assert rule["met"] is True and rule["band"]["unit"] == "percent"
        text = _injected_violations_text(run["receipt"])
        assert f"`invoice.{name}`: {drawn} drawn and 0 infeasible" in text


def test_a_day_that_is_a_foreign_key_is_drawn_among_the_keys_the_parent_holds(
    tmp_path: Path,
) -> None:
    """The contract's rule over a foreign key, written FLUX-side: the days are keys, inside the window."""
    text = keyed._CONTRACT_TEXT
    start, end = text.index("        - id: returned_after_sale\n"), text.index(
        "    semantics:", text.index("returned_after_sale")
    )
    bundle = keyed._bundle(tmp_path, rows=ROWS, contract=text[:start] + text[end:])
    simulation = bundle / keyed._SIMULATION
    setting = "        invariants:\n          returned_after_sale:\n            generates: r_day\n"
    declared = simulation.read_text("utf-8")
    assert declared.count(setting) == 1
    rule = """\
        rules:
          - id: returned_after_sale
            language: flux-expr/3
            check: "r_day >= sale.s_day + 4 AND r_day <= sale.s_day + 180"
            when: "sale.s_day + EXTRACT(DAY FROM DATE '2026-03-09') > 0"
            generates: r_day
"""
    simulation.write_text(declared.replace(setting, rule), "utf-8")
    tables = keyed._tables(pipeline.execute(bundle, kernel=KERNEL_V2))
    sold = {row["s_id"]: row["s_day"] for row in tables["sale"]}
    days = {row["d_sk"] for row in tables["day"]}
    last, inside = max(days), 0
    for row in tables["sale_return"]:
        day = sold.get(row["r_sale"])
        assert row["r_day"] is None or row["r_day"] in days
        if day is not None and row["r_day"] is not None and day + 4 <= last:
            assert day + 4 <= row["r_day"] <= day + 180
            inside += 1
    assert inside > ROWS // 2


def test_a_recorded_plan_with_one_id_for_two_counted_rules_replays_and_a_new_plan_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The contract's ``due_window`` generates a date, and a FLUX-side derive of that id an amount."""
    rows = bounds.INVOICES  # enough for a second job to have rows of its own
    bundle, state = bounds._bundle(tmp_path, rows=rows), tmp_path / "state"
    simulation = bundle / bounds._SIMULATION
    setting = "          amount_cap:\n            generates: i_amount\n"
    declared = simulation.read_text("utf-8")
    assert declared.count(setting) == 1
    rule = """\
        rules:
          - id: due_window
            language: flux-expr/3
            derive: i_amount
            expr: "EXTRACT(DAY FROM account.a_opened)"
            mustBeBetween: [3, 7]
            unit: percent
"""
    simulation.write_text(declared.replace(setting, rule), "utf-8")
    with monkeypatch.context() as patched:
        patched.setattr(rules_module, "_refuse_shared_counts", lambda *_: None)
        run = bounds._loop(bundle, state, 1)
    receipt = run["receipt"]
    counts = receipt["emits"]["invoice"]["rules"]
    assert list(counts) == ["due_window"]
    assert sum(counts["due_window"].values()) == 2 * rows, "what the refusal is for"
    for jobs in (1, 2):
        again = replay(
            bundle,
            run_id=receipt["runId"],
            assert_digest=receipt["runDigest"],
            state_dir=state,
            jobs=jobs,
        )
        assert again.success, again.stderr
    refused = validate(bundle)
    assert refused.exit_code != 0
    assert "FLX-6201" in refused.stderr and "change one of the two ids" in refused.stderr


@pytest.mark.slow
def test_jobs_one_and_four_give_the_same_digests_and_counts(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path, rows=bounds.INVOICES)
    one, four = (bounds._loop(bundle, tmp_path / f"state-{jobs}", jobs) for jobs in (1, 4))
    assert one["plan"] == four["plan"] and one["digests"] == four["digests"]
    first, second = (run["receipt"]["emits"]["invoice"] for run in (one, four))
    assert first["rules"] == second["rules"]
    assert first["outputDigest"] == second["outputDigest"]
    assert sum(first["rules"]["due_window"].values()) == bounds.INVOICES
