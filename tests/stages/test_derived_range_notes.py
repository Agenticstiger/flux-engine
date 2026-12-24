# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``plan`` says when a drawn date can take a derived column out of its contract's range (ADR 0024).

Pinned here, on the library's fees whose month index must be 0 to 11: a bundle whose date is drawn
over two years is noted with the column, its range, the derive, the days and how many of them leave
it, and ``verify`` then fails; one whose date keeps inside is not noted; a long window is looked at on
a bounded number of days and the note says so; the note changes no digest and refuses nothing.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from flux_engine.stages._derived_ranges import MOST_DAYS, _days_looked_at, _of_the_calendar
from flux_engine.stages.plan import plan
from flux_engine.stages.run import run
from tests.author import test_init_derived_date_range as fees

pytestmark = pytest.mark.integration

NOTE = "fee.month_index can leave the contract's range"


def _planned(tmp_path: Path) -> Any:
    outcome = plan(
        tmp_path / "bundle", state_dir=tmp_path / "plans", profile=tmp_path / "p.json", stage=False
    )
    assert outcome.success, outcome.stderr
    return outcome


def _said(outcome: Any) -> str:
    return " ".join((outcome.stdout + outcome.stderr).split())


def _draw_from(tmp_path: Path, first: str, last: str) -> None:
    """Rewrite the bundle's fee month to be drawn from *first* to *last*."""
    path = tmp_path / "bundle" / "simulation.flux.yml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    block = document["extensions"][fees.NAMESPACE]
    block["emits"]["fee"]["fidelity"]["columns"]["fee_month"]["bins"] = [first, last]
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")


def test_a_date_drawn_over_two_years_is_noted_and_verify_fails(tmp_path: Path) -> None:
    fees._bundle(tmp_path, fees._contract())
    _draw_from(tmp_path, "2019-01-01", "2020-12-31")
    said = _said(_planned(tmp_path))
    assert NOTE + " >= 0 and <= 11" in said
    assert "it is derived from fee_month (MONTHS_BETWEEN(DATE '2020-01-01', fee_month))" in said
    assert "drawn from 2019-01-01 to 2020-12-31" in said
    # 2019-12-02 is the first day whose month difference is 0: the 335 days before it leave.
    assert "335 of these 731 days give a value outside it" in said
    outcome = run(
        tmp_path / "bundle", state_dir=tmp_path / "state", profile=tmp_path / "p.json", verify=True
    )
    assert not outcome.success and "rows are outside the declared range" in _said(outcome)


def test_a_date_that_keeps_the_range_is_not_noted(tmp_path: Path) -> None:
    fees._bundle(tmp_path, fees._contract())
    assert NOTE not in _said(_planned(tmp_path))


def test_a_derive_of_another_shape_over_the_window_is_noted(tmp_path: Path) -> None:
    fees._bundle(tmp_path, fees._contract("MONTHS_BETWEEN(DATE '2020-01-01', fee_month) + 1"))
    said = _said(_planned(tmp_path))
    assert NOTE in said
    # The run's window holds more days than a plan looks at, and the note says so.
    assert re.search(rf"\d+ of the {MOST_DAYS} days looked at, of \d+, give", said)


def test_a_decimal_one_step_past_its_bound_is_counted(tmp_path: Path) -> None:
    contract = fees._contract().replace(
        "- name: month_index\n          type: INT",
        "- name: month_index\n          type: DECIMAL(4,0)",
    )
    assert "DECIMAL(4,0)" in contract
    fees._bundle(tmp_path, contract)
    _draw_from(tmp_path, "2019-12-01", "2020-12-31")
    assert "1 of these 397 days give a value outside it" in _said(_planned(tmp_path))


def test_a_derived_column_without_a_range_is_not_noted(tmp_path: Path) -> None:
    contract = fees._contract(index_rules="          validationRules: []")
    fees._bundle(tmp_path, contract)
    assert NOTE not in _said(_planned(tmp_path))


def test_the_note_moves_no_digest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from flux_engine.stages import _derived_ranges

    fees._bundle(tmp_path, fees._contract())
    _draw_from(tmp_path, "2019-01-01", "2020-12-31")
    noted = _planned(tmp_path)
    monkeypatch.setattr(_derived_ranges, "derived_range_notes", lambda *given: ())
    silent = _planned(tmp_path)
    assert NOTE in _said(noted) and NOTE not in _said(silent)
    assert noted.artifacts["plan_digest"] == silent.artifacts["plan_digest"]


@pytest.mark.parametrize(
    "spans", [[(0, 9)], [(0, 9), (20, 24)], [(0, 5000)], [(0, 400), (1000, 3000), (9000, 9001)]]
)
def test_the_days_looked_at_lie_in_the_draw_with_both_ends_and_are_bounded(spans: Any) -> None:
    days = _days_looked_at(spans)
    total = sum(last - first + 1 for first, last in spans)
    assert len(days) == min(total, MOST_DAYS)
    assert days == sorted(set(days))
    assert (days[0], days[-1]) == (spans[0][0], spans[-1][1])
    assert all(any(first <= day <= last for first, last in spans) for day in days)


@pytest.mark.parametrize(
    "bounds",
    [
        {"min": "18262", "max": "18322"},
        {"min": "2020-01-01", "max": "2020-03-01"},
        {"min": "2020-02-02", "max": "2020-02-02"},
        {"min": "18294", "max": "18294"},
    ],
)
def test_each_spelling_of_a_date_range_and_one_day_run_and_verify(
    tmp_path: Path, bounds: Any
) -> None:
    fees._bundle(tmp_path, fees._contract(index_rules="          validationRules: []"))
    path = tmp_path / "bundle" / "simulation.flux.yml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    block = document["extensions"][fees.NAMESPACE]
    block["emits"]["fee"]["fidelity"]["columns"]["fee_month"] = {"range": bounds}
    for key in ("parameters", "unused"):
        block.pop(key, None)
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    outcome = run(
        tmp_path / "bundle", state_dir=tmp_path / "state", profile=tmp_path / "p.json", verify=True
    )
    assert outcome.success, outcome.stderr + outcome.stdout
    (stream,) = (tmp_path / "state").glob("runs/*/emits/fee.ndjson")
    months = {line.split('"')[1] for line in stream.read_text(encoding="utf-8").splitlines()}
    if bounds["min"] == bounds["max"]:
        assert months == {"2020-02-02"}
    else:
        assert min(months) >= "2020-01-01" and max(months) <= "2020-03-01" and len(months) > 1


def test_days_no_calendar_holds_are_not_looked_at() -> None:
    last = 2932896  # 9999-12-31
    assert _of_the_calendar([(-900000, -800000), (0, 9), (last - 1, 3000000)]) == [
        (0, 9),
        (last - 1, last),
    ]
    assert _of_the_calendar([(last + 1, last + 5)]) == []
