# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The quality bench passes the real run and fails the weakened one.

A bar that cannot fail measures nothing, so the bench carries a deliberately
weakened setting: the generator is fed a profile of the same rows with every
dependency between columns and tables left out. Each column keeps its own
shape, so Column Shapes stays high, and everything that relates one column to
another drops. The bench must report FAIL for that run and pass for the real
one. One world (the gym) keeps this to a few seconds; the nightly job runs all
three through ``python -m tests.accuracy.fidelity.quality_bench --self-test``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List

import pytest

from tests.accuracy.fidelity.quality_bench import (
    QUALITY_BAR,
    Case,
    main,
    run_world,
    weakness_caught,
)
from tests.accuracy.fidelity.quality_worlds import world_named

pytestmark = pytest.mark.integration

SEED = 20261207


def _by_property(cases: List[Case]) -> Dict[str, Case]:
    return {case.case.split(": ", 1)[1]: case for case in cases}


@pytest.fixture(scope="module")
def real_run() -> List[Case]:
    return run_world(world_named("gym"), seed=SEED, weaken=False)


@pytest.fixture(scope="module")
def weakened_run() -> List[Case]:
    return run_world(world_named("gym"), seed=SEED, weaken=True)


def test_the_real_run_meets_every_bar(real_run: List[Case]) -> None:
    failed = [case for case in real_run if not case.passed]
    assert not failed, [(case.case, case.measured) for case in failed]
    assert len(real_run) == 7


def test_the_weakened_run_reports_fail(weakened_run: List[Case]) -> None:
    properties = _by_property(weakened_run)
    assert any(not case.passed for case in weakened_run)
    # What the weakening removes is what relates one thing to another.
    assert not properties["Column Pair Trends"].passed
    assert not properties["Intertable Trends"].passed
    # Each column on its own, and the rows' own rules, still hold.
    assert properties["Column Shapes"].passed
    assert properties["Data Validity"].passed
    assert properties["Relationship Validity"].passed


def test_the_weakened_run_must_fail_the_relating_properties_in_every_world(
    weakened_run: List[Case],
) -> None:
    assert weakness_caught(weakened_run, ["gym"])
    # A weakening that breaks one unrelated case only is not caught.
    only_one = [
        Case(c.case, c.n, not c.case.endswith("Cardinality"), c.measured, c.criterion)
        for c in weakened_run
    ]
    assert any(not c.passed for c in only_one)
    assert not weakness_caught(only_one, ["gym"])
    # One relating property failing is not enough, and a world that is missing is not caught.
    pairs_only = [
        Case(c.case, c.n, not c.case.endswith("Column Pair Trends"), c.measured, c.criterion)
        for c in weakened_run
    ]
    assert not weakness_caught(pairs_only, ["gym"])
    assert not weakness_caught(weakened_run, ["gym", "library"])


def test_a_bar_above_what_a_generator_can_reach_fails_the_real_run() -> None:
    cases = run_world(world_named("gym"), seed=SEED, weaken=False, bar=0.999)
    assert not _by_property(cases)["Column Pair Trends"].passed


def test_self_test_exits_zero_and_writes_both_tables(tmp_path: Path) -> None:
    assert main(["--self-test", "--world", "gym", "--out", str(tmp_path)]) == 0
    real = json.loads((tmp_path / "quality.json").read_text(encoding="utf-8"))
    weak = json.loads((tmp_path / "quality-weakened.json").read_text(encoding="utf-8"))
    assert (real["verdict"], weak["verdict"]) == ("pass", "fail")
    assert weak["weakened"] is True
    assert real["cases"][0].keys() == {"case", "n", "result", "measured", "criterion"}
    table = (tmp_path / "quality.md").read_text(encoding="utf-8")
    assert "| Case | n | Result | Measured | Criterion |" in table
    assert f"score >= {QUALITY_BAR:.2f}" in table


def test_a_weaken_run_alone_exits_zero_only_when_the_weakening_is_caught(
    weakened_run: List[Case], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.accuracy.fidelity import quality_bench

    monkeypatch.setattr(quality_bench, "_run", lambda names, seed, weaken: weakened_run)
    assert main(["--weaken", "--world", "gym", "--out", str(tmp_path)]) == 0
    # One unrelated case failing is not a caught weakening.
    only_one = [
        Case(c.case, c.n, not c.case.endswith("Cardinality"), c.measured, c.criterion)
        for c in weakened_run
    ]
    monkeypatch.setattr(quality_bench, "_run", lambda names, seed, weaken: only_one)
    assert main(["--weaken", "--world", "gym", "--out", str(tmp_path)]) == 1
    # Nothing failing is not caught either.
    passing = [Case(c.case, c.n, True, c.measured, c.criterion) for c in weakened_run]
    monkeypatch.setattr(quality_bench, "_run", lambda names, seed, weaken: passing)
    assert main(["--weaken", "--world", "gym", "--out", str(tmp_path)]) == 1
