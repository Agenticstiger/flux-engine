# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A date within linked lifetimes, set a slice at a time, is the date the rows' path sets (ADR 0024 section 5).

``tests/fixtures/temporal`` is copied with ``lifetimes`` and ``within`` blocks and edits that give each case
its situation: lifetimes with no end, a window that cuts them, a range that excludes them, a date that is
NULL on some rows. Each bundle is run twice through the pipeline every command uses, once as it is and once
with the array path refused, and the rows and the counts a tally keeps must agree.
The first run must also have taken the array path for the steps the case is about.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from flux_engine.core.kernels import KERNEL_V2
from flux_engine.generator import datearrays, rules
from flux_engine.stages import pipeline
from tests.fixtures.temporal.bundle import CHAIN, copy_bundle

pytestmark = pytest.mark.integration

CUSTOMER_START = "cu_start: { range: { min: '2023-01-01', max: '2025-06-30' } }"
CUSTOMER_END = "cu_end: { nullFraction: '0.6', range: { min: '2024-01-01', max: '2025-12-31' } }"
ACCOUNT_OPEN = "a_open: { range: { min: '2023-01-01', max: '2025-09-30' } }"
WINDOW = 'start: "2025-01-01T00:00:00Z"\n    end: "2025-12-31T23:59:59Z"'

OPEN_CUSTOMERS = "lifetimes:\n  - { emit: customer, start: cu_start }\n"
WITHIN_ACCOUNT = "within:\n  - { emit: account, relationship: customer, date: a_open }\n"
WITHIN_ALL = (
    "within:\n"
    "  - { emit: account, relationship: customer, date: a_open }\n"
    "  - { emit: invoice, relationship: account, date: i_issued }\n"
    "  - { emit: payment, relationship: invoice, date: p_paid }\n"
)

ALL_LIFETIMES = (
    "lifetimes:\n"
    "  - { emit: customer, start: cu_start }\n"
    "  - { emit: account, start: a_open, end: a_close }\n"
    "  - { emit: invoice, start: i_issued }\n"
)
#: The contract's digest as the fixture declares it, and as it is once ``a_open`` is optional.
FIXTURE_DIGEST = "sha256:8d0bfac56a029742791402300989494668526814465d3f1e4df5ad1bb4d093bd"
OPTIONAL_DIGEST = "sha256:56d31ef808387a80576faad649bd12d144b133f4f33072f8bc7de3350160f562"
A_OPEN_OPTIONAL = (
    "{ name: a_open, type: DATE, required: true }",
    "{ name: a_open, type: DATE, required: false }",
)

#: name, the keys written under the namespace, the edits of the Simulation text and those of the contract.
CASES: Tuple[Tuple[str, str, Tuple[Tuple[str, str], ...], Tuple[Tuple[str, str], ...]], ...] = (
    ("chain", CHAIN, (), ()),
    (
        "window that cuts",
        CHAIN,
        ((WINDOW, 'start: "2025-04-01T00:00:00Z"\n    end: "2025-08-31T23:59:59Z"'),),
        (),
    ),
    (
        "window late in the year",
        CHAIN,
        ((WINDOW, 'start: "2025-07-01T00:00:00Z"\n    end: "2025-12-31T23:59:59Z"'),),
        (),
    ),
    ("customers with no end", ALL_LIFETIMES + WITHIN_ALL, (), ()),
    ("no declared range on the date", CHAIN, ((ACCOUNT_OPEN, "a_open: {}"),), ()),
    (
        "a range that cuts the draw",
        OPEN_CUSTOMERS + WITHIN_ACCOUNT,
        (
            (CUSTOMER_START, "cu_start: { range: { min: '2025-01-01', max: '2025-02-28' } }"),
            (ACCOUNT_OPEN, "a_open: { range: { min: '2023-01-01', max: '2025-03-31' } }"),
        ),
        (),
    ),
    (
        "a date that is NULL on some rows",
        CHAIN,
        (
            (
                ACCOUNT_OPEN,
                "a_open: { nullFraction: '0.3', range: { min: '2023-01-01', max: '2025-09-30' } }",
            ),
        ),
        (A_OPEN_OPTIONAL,),
    ),
    (
        "an entry with a target, which the rows set",
        "lifetimes:\n  - { emit: customer, start: cu_start, end: cu_end }\n"
        "within:\n  - { emit: account, relationship: customer, date: a_open, target: '5' }\n",
        (),
        (),
    ),
)


def _edited(
    root: Path,
    name: str,
    keys: str,
    edits: Tuple[Tuple[str, str], ...],
    contract: Tuple[Tuple[str, str], ...] = (),
) -> Path:
    bundle = copy_bundle(root, name, keys)
    for file, changes in (("simulation.flux.yml", edits), ("billing.fluid.yml", contract)):
        path = bundle / file
        text = path.read_text("utf-8")
        for old, new in changes:
            assert text.count(old) == 1, old
            text = text.replace(old, new)
        if file == "simulation.flux.yml" and contract:
            text = text.replace(FIXTURE_DIGEST, OPTIONAL_DIGEST)
        path.write_text(text, "utf-8")
    return bundle


def _seen(run: pipeline.PipelineResult) -> Dict[str, Any]:
    return {
        outcome.resolved.expose_id: (
            outcome.rows,
            None if outcome.dates is None else outcome.dates.as_document(),
        )
        for outcome in run.emits
    }


@pytest.mark.parametrize("case", range(len(CASES)), ids=[case[0] for case in CASES])
def test_a_slice_set_a_column_at_a_time_is_the_rows_the_per_row_path_sets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: int
) -> None:
    name, keys, edits, contract = CASES[case]
    bundle = _edited(tmp_path, "case", keys, edits, contract)
    taken: List[bool] = []
    real = datearrays.within_column

    def spy(*args: Any) -> Any:
        found = real(*args)
        taken.append(True)
        return found

    applied: List[bool] = []
    real_apply = rules._apply_on_arrays

    def apply_spy(*args: Any) -> Any:
        done = real_apply(*args)
        applied.append(done is not None)
        return done

    with monkeypatch.context() as patch:
        patch.setattr(datearrays, "within_column", spy)
        patch.setattr(rules, "_apply_on_arrays", apply_spy)
        by_arrays = _seen(pipeline.execute(bundle, kernel=KERNEL_V2))
    with monkeypatch.context() as patch:
        patch.setattr(rules, "_apply_on_arrays", lambda *args: None)
        by_rows = _seen(pipeline.execute(bundle, kernel=KERNEL_V2))
    assert by_arrays == by_rows
    if "target" not in name:
        assert taken, "the array path took no date within a lifetime"
        assert all(applied), "a slice with a date within a lifetime went to the rows"
    else:
        assert not taken


def test_a_step_the_array_path_does_not_take_sends_its_slice_to_the_rows_with_nothing_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.generator.rulearrays import Unfit

    bundle = _edited(tmp_path, "unfit", CHAIN, ())

    def refuse(*args: Any) -> Any:
        raise Unfit("refused for the test")

    with monkeypatch.context() as patch:
        patch.setattr(datearrays, "within_column", refuse)
        by_rows_after_refusal = _seen(pipeline.execute(bundle, kernel=KERNEL_V2))
    by_arrays = _seen(pipeline.execute(bundle, kernel=KERNEL_V2))
    assert by_rows_after_refusal == by_arrays


def _chain_run(tmp_path: Path) -> pipeline.PipelineResult:
    return pipeline.execute(_edited(tmp_path, "chain", CHAIN, ()), kernel=KERNEL_V2)


@pytest.mark.parametrize("expose_id", ["account", "invoice", "payment"])
def test_the_counts_a_tally_keeps_are_the_counts_the_rows_keep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, expose_id: str
) -> None:
    from dataclasses import replace

    from flux_engine.generator.dates import DatesTally
    from flux_engine.generator.rows import generate_rows

    run = _chain_run(tmp_path)
    outcome = next(e for e in run.emits if e.resolved.expose_id == expose_id)
    planned = outcome.plan
    assert planned is not None and planned.rules is not None
    cells = generate_rows(replace(planned, rules=None), root=run.root)
    facts = planned.rules.date_facts()
    by_arrays, by_rows = DatesTally(facts), DatesTally(facts)
    set_by_arrays = rules.apply_rules(planned, cells, 0, run.root, by_arrays)
    with monkeypatch.context() as patch:
        patch.setattr(rules, "_apply_on_arrays", lambda *args: None)
        set_by_rows = rules.apply_rules(planned, cells, 0, run.root, by_rows)
    assert set_by_arrays == set_by_rows
    assert by_arrays.as_document() == by_rows.as_document()
    assert sum(sum(found.values()) for found in by_rows.as_document().values()) == len(cells)


def test_rows_that_do_not_lie_side_by_side_are_the_rows_a_slice_of_each_makes(
    tmp_path: Path,
) -> None:
    from flux_engine.generator.rows import generate_row_slice, generate_rows_at

    run = _chain_run(tmp_path)
    for expose_id in ("account", "invoice", "payment"):
        planned = next(e for e in run.emits if e.resolved.expose_id == expose_id).plan
        assert planned is not None
        numbers = [0, 2, 3, 5, 8, 9, 10, 40, 41, 42, 99, planned.rows - 1]
        made = generate_rows_at(planned, numbers, root=run.root)
        assert made is not None
        assert list(made) == [
            generate_row_slice(planned, number, number + 1, root=run.root)[0] for number in numbers
        ]


def test_a_step_is_the_array_paths_only_when_every_entry_is_a_plain_lifetime_through_one_link(
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    from flux_engine.generator.dates import Duration
    from flux_engine.generator.rates import Rates
    from flux_engine.seam.dates import Histogram

    run = _chain_run(tmp_path)
    planned = next(e for e in run.emits if e.resolved.expose_id == "account").plan
    assert planned is not None and planned.rules is not None
    compiled = planned.rules._compiled(planned)
    step = next(s for s in compiled.steps if getattr(s, "within", None) is not None)
    assert datearrays.takes(step, planned)
    drawn = step.within
    level = drawn.levels[0]
    offset = Histogram(bins=("0", "10"), bin_weights=("1",))

    def with_level(**changes: Any) -> Any:
        return replace(step, within=replace(drawn, levels=(replace(level, **changes),)))

    assert not datearrays.takes(with_level(offset=offset), planned)
    assert not datearrays.takes(with_level(target="5"), planned)
    assert datearrays.takes(with_level(target="0"), planned)
    assert not datearrays.takes(with_level(relationship=("customer", "customer")), planned)
    assert not datearrays.takes(with_level(relationship=("nothing",)), planned)
    assert not datearrays.takes(replace(step, rates=object()), planned)
    assert step.plan.family is not None
    assert datearrays.takes(replace(step, keeps_nulls=True), planned)
    own_draw = replace(step.plan, family=None)
    assert not datearrays.takes(replace(step, keeps_nulls=True, plan=own_draw), planned)
    assert not datearrays.takes(replace(step, duration=object()), planned)
    assert not datearrays.takes(replace(step, within=None), planned)
    assert Rates and Duration  # the kinds a step that is the rows' carries


def test_parents_made_a_block_at_a_time_give_the_rows_of_parents_made_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.generator import lifetimes
    from flux_engine.generator import rows as rows_module

    # The parents a run made whole keep their lifetimes for the children: none is kept here, so
    # every child makes the parent rows its picks reach.
    monkeypatch.setattr(lifetimes, "offer", lambda *args, **kwargs: None)
    at_once = _seen(_chain_run(tmp_path))
    made: List[int] = []
    real = rows_module.generate_rows_at

    def counting(plan: Any, numbers: Any, **kwargs: Any) -> Any:
        made.append(len(numbers))
        return real(plan, numbers, **kwargs)

    monkeypatch.setattr(datearrays, "PARENT_BLOCK", 7)
    monkeypatch.setattr(rows_module, "generate_rows_at", counting)
    (tmp_path / "blocks").mkdir()
    by_blocks = _seen(_chain_run(tmp_path / "blocks"))

    assert by_blocks == at_once
    assert made and max(made) <= 7
    assert len(made) > 3
