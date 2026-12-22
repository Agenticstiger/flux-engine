# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Rules that determine a foreign key: a copy of another row's key, and a bounds form over an ordered key.

A return follows the sale it names (EXPR-SPEC-2 section 6, "A foreign key a rule determines"):

* its customer is its sale's customer, a copy of a foreign key to the same target key;
* its date is a key of the date table four to a hundred and eighty days after the sale's, a
  bounds form over an ordered key.

The tests run the bundle through the pipeline every command uses, and then through ``plan``,
``apply`` and ``verify``.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any, Dict, List

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.core.kernels import KERNEL_V1, KERNEL_V2
from flux_engine.expr2.errors import Expr2Error
from flux_engine.generator import columns
from flux_engine.stages import _parallel as parallel
from flux_engine.stages import pipeline
from tests.bundles import repin_contract
from tests.generator.test_rules_over_links import _by_both_paths

from ._same_run import rules_alike_at_one_and_four_jobs
from .conftest import REPO_ROOT
from .test_rules_over_links_run import _BINDING, _FIDELITY

FIXTURE = REPO_ROOT / "tests" / "fixtures" / "related-star"
_CONTRACT = "returns.fluid.yml"
_SIMULATION = "simulation.flux.yml"
RETURNS = 2 * parallel.MIN_ROWS_PER_JOB + 301
DAYS = 800
_EXPOSES = ("day", "customer", "sale", "sale_return")

_CONTRACT_TEXT = f"""\
fluidVersion: "0.7.7"
kind: DataProduct
id: shop.returns
name: Returns
metadata:
  owner:
    team: growth-lab
exposes:
  - exposeId: day
    kind: table
{_BINDING.format(name="day")}    contract:
      schema:
        - {{ name: d_sk, type: INT, required: true }}
    semantics:
      entities:
        - {{ name: day, type: primary, expr: d_sk }}
  - exposeId: customer
    kind: table
{_BINDING.format(name="customer")}    contract:
      schema:
        - {{ name: cu_id, type: STRING, required: true }}
        - {{ name: cu_segment, type: STRING, required: false }}
        - {{ name: cu_age, type: INT, required: false }}
    semantics:
      entities:
        - {{ name: customer, type: primary, expr: cu_id }}
  - exposeId: sale
    kind: table
{_BINDING.format(name="sale")}    contract:
      schema:
        - {{ name: s_id, type: STRING, required: true }}
        - {{ name: s_customer, type: STRING, required: false }}
        - {{ name: s_day, type: INT, required: false }}
        - {{ name: s_amount, type: INT, required: false }}
    semantics:
      entities:
        - {{ name: sale, type: primary, expr: s_id }}
      relationships:
        - name: customer
          to: customer
          fromColumns: [s_customer]
          toColumns: [cu_id]
          cardinality: many_to_one
        - name: day
          to: day
          fromColumns: [s_day]
          toColumns: [d_sk]
          cardinality: many_to_one
  - exposeId: sale_return
    kind: table
{_BINDING.format(name="sale_return")}    contract:
      schema:
        - {{ name: r_id, type: STRING, required: true }}
        - {{ name: r_sale, type: STRING, required: false }}
        - {{ name: r_customer, type: STRING, required: false }}
        - {{ name: r_day, type: INT, required: false }}
        - {{ name: r_amount, type: INT, required: false }}
      invariants:
        - id: same_customer
          derive: r_customer
          expr: "sale.s_customer"
          when: "sale.s_customer IS NOT NULL"
        - id: returned_after_sale
          check: "r_day >= sale.s_day + 4 AND r_day <= sale.s_day + 180"
          when: "sale.s_day IS NOT NULL"
    semantics:
      entities:
        - {{ name: sale_return, type: primary, expr: r_id }}
      relationships:
        - name: sale
          to: sale
          fromColumns: [r_sale]
          toColumns: [s_id]
          cardinality: many_to_one
        - name: customer
          to: customer
          fromColumns: [r_customer]
          toColumns: [cu_id]
          cardinality: many_to_one
        - name: day
          to: day
          fromColumns: [r_day]
          toColumns: [d_sk]
          cardinality: many_to_one
"""


def _extension(rows: int, generates: str = "") -> str:
    day = _FIDELITY.format(
        rows=DAYS,
        columns=f"            d_sk: {{ range: {{ min: '1', max: '{DAYS}' }} }}\n",
        mean="d_sk",
    )
    customer = _FIDELITY.format(
        rows=90,
        columns="            cu_segment: { levels: { retail: '0.6', sme: '0.4' } }\n"
        "            cu_age: { range: { min: '18', max: '90' } }\n",
        mean="cu_age",
    )
    sale = _FIDELITY.format(
        rows=1500,
        columns="            s_customer: { nullFraction: '0.1' }\n"
        f"            s_day: {{ range: {{ min: '1', max: '{DAYS - 200}' }} }}\n"
        "            s_amount: { range: { min: '1', max: '500' } }\n",
        mean="s_amount",
    )
    returned = _FIDELITY.format(
        rows=rows,
        columns="            r_sale: { nullFraction: '0.05' }\n"
        "            r_amount: { range: { min: '1', max: '500' } }\n",
        mean="r_amount",
    )
    returned += (
        "        invariants:\n          returned_after_sale:\n            generates: r_day\n"
        + generates
    )
    return f"      day:\n{day}      customer:\n{customer}      sale:\n{sale}      sale_return:\n{returned}"


def _bundle(
    tmp_path: Path,
    *,
    rows: int = RETURNS,
    name: str = "bundle",
    contract: str = _CONTRACT_TEXT,
    days_range: str = "",
    generates: str = "",
) -> Path:
    target = tmp_path / name
    shutil.copytree(FIXTURE, target)
    (target / _CONTRACT).write_text(contract, "utf-8")
    text = (target / _SIMULATION).read_text("utf-8")
    head, _, _ = text.partition("    - productRef:")
    refs = "".join(
        f"    - productRef: shop.returns\n      exposeId: {expose}\n"
        '      fluidVersion: "0.7.7"\n'
        '      provenance: { contractDigest: "sha256:' + "0" * 64 + '" }\n'
        for expose in _EXPOSES
    )
    emits = _extension(rows, generates)
    if days_range:
        emits = emits.replace(f"max: '{DAYS}'", days_range, 1)
    extension = "extensions:\n  com.agentics.flux/1:\n    emits:\n" + emits
    (target / _SIMULATION).write_text(head + refs + extension, "utf-8")
    repin_contract(target / _CONTRACT, target / _SIMULATION, "shop.returns")
    return target


def _tables(outcome: pipeline.PipelineResult) -> Dict[str, List[Dict[str, Any]]]:
    return {
        e.resolved.expose_id: [
            dict(zip(list(e.expose.column_names), row, strict=True)) for row in e.rows
        ]
        for e in outcome.emits
    }


@pytest.fixture(scope="module")
def bundle(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _bundle(tmp_path_factory.mktemp("fk-rules"))


@pytest.fixture(scope="module")
def result(bundle: Path) -> pipeline.PipelineResult:
    return pipeline.execute(bundle, kernel=KERNEL_V2)


@pytest.mark.integration
def test_a_return_holds_its_sales_customer_and_a_day_inside_the_window(
    result: pipeline.PipelineResult,
) -> None:
    tables = _tables(result)
    sales = {row["s_id"]: row for row in tables["sale"]}
    days = {row["d_sk"] for row in tables["day"]}
    customers = {row["cu_id"] for row in tables["customer"]}
    linked = inside = 0
    for row in tables["sale_return"]:
        assert row["r_customer"] is None or row["r_customer"] in customers
        assert row["r_day"] is None or row["r_day"] in days
        if row["r_sale"] is None:
            continue
        sale = sales[row["r_sale"]]
        if sale["s_customer"] is not None:
            assert row["r_customer"] == sale["s_customer"]
        if sale["s_day"] is not None:
            assert 4 <= row["r_day"] - sale["s_day"] <= 180
            inside += 1
        linked += 1
    assert linked > 0.9 * RETURNS and inside > 0.8 * linked


@pytest.mark.integration
def test_kernel_0_1_0_refuses_the_bundle_and_says_which_kernel_generates_it(bundle: Path) -> None:
    with pytest.raises(FluxError) as caught:
        pipeline.execute(bundle, kernel=KERNEL_V1)
    assert caught.value.code.code == "FLX-6210"
    assert "Kernel 0.2.0 generates" in str(caught.value)


@pytest.mark.slow
@pytest.mark.integration
def test_plan_apply_and_verify_give_the_same_digests_for_any_number_of_jobs(
    bundle: Path, tmp_path: Path
) -> None:
    rules = rules_alike_at_one_and_four_jobs(bundle, tmp_path)["sale_return"]
    by_rule = {entry["rule"]: entry for entry in rules}
    assert {"same_customer", "returned_after_sale"} <= set(by_rule)
    for entry in by_rule.values():
        assert entry["satisfied"] == entry["total"] and entry["total"] > 0


def _refusal(tmp_path: Path, **edits: Any) -> str:
    """The message of the refusal a bundle earns, which begins with its code."""
    with pytest.raises((FluxError, Expr2Error)) as caught:
        pipeline.execute(_bundle(tmp_path, **edits), kernel=KERNEL_V2)
    return str(caught.value)


def _contract_with(old: str, new: str) -> str:
    assert old in _CONTRACT_TEXT
    return _CONTRACT_TEXT.replace(old, new, 1)


_EXTRA_COLUMN = "        - { name: r_amount, type: INT, required: false }\n"


@pytest.mark.integration
def test_a_copy_of_a_column_that_is_no_foreign_key_to_the_same_keys_is_refused(
    tmp_path: Path,
) -> None:
    for expr in ("sale.s_id",):
        contract = _contract_with('expr: "sale.s_customer"', f'expr: "{expr}"')
        caught = _refusal(tmp_path, contract=contract, name=expr)
        assert caught.startswith("FLX-6210") and "not a foreign key to the same keys" in caught


@pytest.mark.integration
def test_a_rule_that_reads_through_the_link_it_sets_is_a_cycle(tmp_path: Path) -> None:
    contract = _contract_with(
        _EXTRA_COLUMN,
        _EXTRA_COLUMN + "        - { name: r_segment, type: STRING, required: false }\n",
    ).replace(
        "        - id: returned_after_sale\n",
        '        - id: segment_copy\n          derive: r_segment\n          expr: "customer.cu_segment"\n'
        "        - id: returned_after_sale\n",
    )
    caught = _refusal(tmp_path, contract=contract)
    assert caught.startswith("FLX-6208") and "same_customer" in caught


@pytest.mark.integration
def test_a_bounds_form_over_a_foreign_key_to_an_identifier_is_refused(tmp_path: Path) -> None:
    contract = _contract_with(
        "        - id: same_customer\n          derive: r_customer\n"
        '          expr: "sale.s_customer"\n          when: "sale.s_customer IS NOT NULL"\n',
        "        - id: ordered_customer\n"
        '          check: "r_customer >= sale.s_customer"\n'
        '          when: "sale.s_customer IS NOT NULL"\n',
    )
    generates = "          ordered_customer:\n            generates: r_customer\n"
    caught = _refusal(tmp_path, contract=contract, generates=generates)
    assert caught.startswith("FLX-6210") and "ordered key" in caught


@pytest.mark.integration
def test_a_share_of_violating_rows_over_a_foreign_key_is_refused(tmp_path: Path) -> None:
    contract = _contract_with(
        'when: "sale.s_customer IS NOT NULL"\n',
        'when: "sale.s_customer IS NOT NULL"\n          mustBeBetween: [2, 10]\n          unit: percent\n',
    )
    caught = _refusal(tmp_path, contract=contract)
    assert caught.startswith("FLX-6210") and "violating rows" in caught


@pytest.mark.integration
def test_a_bounds_form_over_a_key_with_gaps_is_refused_before_a_row_exists(tmp_path: Path) -> None:
    caught = _refusal(tmp_path, days_range="max: '1600'")
    assert caught.startswith("FLX-6210") and "every value between" in caught


@pytest.mark.integration
def test_the_plan_marks_the_rules_that_set_a_foreign_key_and_no_other(
    result: pipeline.PipelineResult,
) -> None:
    returned = next(e for e in result.emits if e.resolved.expose_id == "sale_return")
    assert returned.plan is not None and returned.plan.rules is not None
    marked = {
        rule["id"]: rule.get("foreignKey") for rule in returned.plan.rules.as_document()["rules"]
    }
    assert marked == {"same_customer": True, "returned_after_sale": True}
    sale = next(e for e in result.emits if e.resolved.expose_id == "sale")
    assert sale.plan is not None and sale.plan.rules is None


@pytest.mark.integration
def test_a_distribution_relative_to_the_sale_shapes_the_days_on(tmp_path: Path) -> None:
    rules = (
        "        invariants:\n          returned_after_sale:\n            generates: r_day\n"
        "            distribution:\n              of: r_day - sale.s_day\n"
        "              bins: ['4', '30', '180']\n              binWeights: ['9', '1']\n"
    )
    bundle = _bundle(tmp_path)
    text = (bundle / _SIMULATION).read_text("utf-8")
    old = "        invariants:\n          returned_after_sale:\n            generates: r_day\n"
    assert old in text
    (bundle / _SIMULATION).write_text(text.replace(old, rules), "utf-8")
    repin_contract(bundle / _CONTRACT, bundle / _SIMULATION, "shop.returns")
    tables = _tables(pipeline.execute(bundle, kernel=KERNEL_V2))
    sales = {row["s_id"]: row for row in tables["sale"]}
    near = far = 0
    for row in tables["sale_return"]:
        sale = sales.get(row["r_sale"])
        if sale is None or sale["s_day"] is None:
            continue
        gap = row["r_day"] - sale["s_day"]
        assert 4 <= gap <= 180
        near += gap < 30
        far += gap >= 30
    assert near > 6 * far


@pytest.mark.integration
def test_the_own_nulls_of_a_copied_key_come_first_and_a_rows_band_admits_them(
    tmp_path: Path,
) -> None:
    contract = _contract_with(
        'when: "sale.s_customer IS NOT NULL"\n',
        'when: "sale.s_customer IS NOT NULL"\n          mustBeLessOrEqualTo: 1500\n          unit: rows\n',
    )
    bundle = _bundle(tmp_path, contract=contract)
    text = (bundle / _SIMULATION).read_text("utf-8")
    old = "            r_sale: { nullFraction: '0.05' }\n"
    assert old in text
    (bundle / _SIMULATION).write_text(
        text.replace(old, old + "            r_customer: { nullFraction: '0.1' }\n"), "utf-8"
    )
    repin_contract(bundle / _CONTRACT, bundle / _SIMULATION, "shop.returns")
    tables = _tables(pipeline.execute(bundle, kernel=KERNEL_V2))
    sales = {row["s_id"]: row for row in tables["sale"]}
    own_nulls = copied = 0
    for row in tables["sale_return"]:
        sale = sales.get(row["r_sale"])
        if sale is None or sale["s_customer"] is None:
            continue
        if row["r_customer"] is None:
            own_nulls += 1
        else:
            assert row["r_customer"] == sale["s_customer"]
            copied += 1
    assert 0.05 * RETURNS < own_nulls < 0.15 * RETURNS and copied > 0.7 * RETURNS


@pytest.mark.parametrize("chunk", [5, 64])
def test_the_column_path_and_the_per_row_path_give_the_same_rows(
    monkeypatch: pytest.MonkeyPatch, bundle: Path, chunk: int
) -> None:
    monkeypatch.setattr(columns, "CHUNK_ROWS", chunk)
    by_columns, by_rows, taken = _by_both_paths(
        monkeypatch, lambda: pipeline.execute(bundle, kernel=KERNEL_V2)
    )
    for expose_id in _EXPOSES:
        assert by_columns.emit(expose_id).rows == by_rows.emit(expose_id).rows, expose_id
    assert taken and all(taken)


@pytest.mark.parametrize("count", [3, 7])
def test_the_shares_joined_are_the_whole_runs_bytes(bundle: Path, count: int) -> None:
    whole = pipeline.execute(bundle, kernel=KERNEL_V2)
    parts = [
        pipeline.execute(bundle, kernel=KERNEL_V2, shard=(i, count)) for i in range(1, count + 1)
    ]
    joined = b"".join(part.emit("sale_return").writer.stream_bytes() for part in parts)
    assert joined == whole.emit("sale_return").writer.stream_bytes()


@pytest.mark.integration
def test_a_window_over_siblings_that_reads_through_the_link_a_rule_sets_is_a_cycle(
    tmp_path: Path,
) -> None:
    contract = _contract_with(
        _EXTRA_COLUMN,
        _EXTRA_COLUMN + "        - { name: r_segment, type: STRING, required: false }\n",
    )
    bundle = _bundle(tmp_path, contract=contract, rows=400)
    text = (bundle / _SIMULATION).read_text("utf-8")
    old = "            r_amount: { range: { min: '1', max: '500' } }\n"
    anchor = "            generates: r_day\n"
    assert old in text and anchor in text
    text = text.replace(
        old, old + "            r_segment: { levels: { retail: '0.6', sme: '0.4' } }\n"
    ).replace(
        anchor,
        anchor
        + "        rules:\n          - id: segment_of_first\n            language: flux-expr/2\n"
        "            derive: r_segment\n"
        '            expr: "FIRST_VALUE(customer.cu_segment) OVER (PARTITION BY sale ORDER BY r_id)"\n',
    )
    (bundle / _SIMULATION).write_text(text, "utf-8")
    repin_contract(bundle / _CONTRACT, bundle / _SIMULATION, "shop.returns")
    with pytest.raises((FluxError, Expr2Error)) as caught:
        pipeline.execute(bundle, kernel=KERNEL_V2)
    assert str(caught.value).startswith("FLX-6208") and "same_customer" in str(caught.value)


@pytest.mark.integration
def test_a_column_that_a_composite_foreign_key_also_sets_is_refused(tmp_path: Path) -> None:
    contract = _contract_with(
        _EXTRA_COLUMN,
        _EXTRA_COLUMN + "        - { name: r_other, type: STRING, required: false }\n",
    ).replace(
        'expr: "sale.s_customer"\n          when: "sale.s_customer IS NOT NULL"',
        'expr: "other.s_customer"\n          when: "other.s_customer IS NOT NULL"',
    )
    old = (
        "        - name: sale\n          to: sale\n          fromColumns: [r_sale]\n"
        "          toColumns: [s_id]\n          cardinality: many_to_one\n"
    )
    assert old in contract
    contract = contract.replace(
        old,
        "        - name: sale\n          to: sale\n          fromColumns: [r_sale, r_customer]\n"
        "          toColumns: [s_id, s_customer]\n          cardinality: many_to_one\n"
        "        - name: other\n          to: sale\n          fromColumns: [r_other]\n"
        "          toColumns: [s_id]\n          cardinality: many_to_one\n",
    )
    caught = _refusal(tmp_path, contract=contract)
    assert caught.startswith("FLX-6210") and "more than one relationship" in caught


@pytest.mark.integration
def test_a_copy_that_can_write_null_into_a_required_foreign_key_is_refused_up_front(
    tmp_path: Path,
) -> None:
    contract = _contract_with(
        "{ name: r_customer, type: STRING, required: false }",
        "{ name: r_customer, type: STRING, required: true }",
    ).replace('\n          when: "sale.s_customer IS NOT NULL"', "", 1)
    caught = _refusal(tmp_path, contract=contract)
    assert caught.startswith("FLX-6210") and "requires" in caught


@pytest.mark.integration
def test_every_copy_on_a_required_foreign_key_is_checked_not_only_the_last(tmp_path: Path) -> None:
    contract = _contract_with(
        "{ name: r_customer, type: STRING, required: false }",
        "{ name: r_customer, type: STRING, required: true }",
    ).replace(
        '          when: "sale.s_customer IS NOT NULL"\n',
        '        - id: unsafe_copy\n          derive: r_customer\n          expr: "sale.s_customer"\n'
        '        - id: safe_copy\n          derive: r_customer\n          expr: "sale.s_customer"\n'
        '          when: "sale.s_customer IS NOT NULL"\n',
        1,
    )
    caught = _refusal(tmp_path, contract=contract)
    assert caught.startswith("FLX-6210") and "requires" in caught


_DECIMAL_2 = '"DECIMAL(10,2)"'
_DECIMAL_4 = '"DECIMAL(12,4)"'


def _retyped(*, key: str = "INT", sale_day: str = "INT", return_day: str = "INT") -> str:
    """The contract with the calendar's key, and the sale's and the return's foreign keys to it, retyped."""
    return (
        _contract_with(
            "{ name: d_sk, type: INT, required: true }",
            f"{{ name: d_sk, type: {key}, required: true }}",
        )
        .replace(
            "{ name: s_day, type: INT, required: false }",
            f"{{ name: s_day, type: {sale_day}, required: false }}",
            1,
        )
        .replace(
            "{ name: r_day, type: INT, required: false }",
            f"{{ name: r_day, type: {return_day}, required: false }}",
            1,
        )
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    ("label", "types", "days_range"),
    [
        ("another kind (a decimal over an integer key)", {"return_day": _DECIMAL_4}, ""),
        (
            "another scale (a finer decimal over a decimal key)",
            {"key": _DECIMAL_2, "sale_day": _DECIMAL_2, "return_day": _DECIMAL_4},
            "max: '8.99'",
        ),
    ],
)
def test_a_foreign_key_of_another_type_than_its_key_is_refused_before_a_rule_draws_it(
    tmp_path: Path, label: str, types: Dict[str, str], days_range: str
) -> None:
    """The relationship check (FLX-3403) refuses a foreign key typed unlike its key, so a bounds form never meets one.

    A bounds form draws in the column's own units, which are the key's only when the type is the same;
    a finer decimal would write values the parent does not hold.
    """
    caught = _refusal(tmp_path, contract=_retyped(**types), days_range=days_range)
    assert caught.startswith("FLX-3403") and "declare both columns with one type" in caught, label
