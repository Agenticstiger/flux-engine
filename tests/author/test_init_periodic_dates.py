# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim init`` keeps a DATE column only a periodic table declares inside its row's pair.

A periodic row is one (version, period) pair. Its period column and the columns that name the
history's columns are set per row, but any other column is drawn from the emit's own statistics,
so a billing date landed anywhere in the window. ``init`` lists such columns in the entry's
``dates`` and the generator holds each inside its row's period and its version's validity. Pinned
here, on the gym's monthly fees:

* the entry lists each own DATE column, in schema order, and never the period column, a column
  carried from the version, a column a rule of the contract sets, one that declares a range, or one
  a lifetime, ``within`` or ``rates`` entry places (a contract's order between two dates);
* after a plan and a run, every fee's date lies in its own month and in its version's validity;
* a contract with no such column writes the entry it wrote before.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any, Dict, List

import pytest
import yaml

from .test_history_date_pairs import _block, _history_file, _init
from .test_history_init import _metrics, _ms
from .test_init_declared_lifecycle import PASS, START, _lifecycle
from .test_init_periods_end_marker import (
    FEE_END,
    FEE_MONTH,
    FEE_PASS,
    FEES,
    MARKER,
    _day,
    _profile,
    _run,
)

pytestmark = pytest.mark.integration

#: A version row's validity end.
VERSION_END = 4
_END_LINE = "        - { name: valid_to, type: DATE, required: false }\n"


def _contract(*extra: str) -> str:
    """The gym with its fees, the fee table gaining each DATE column of *extra* after ``valid_to``."""
    head, fees = FEES.split("      schema:\n", 1)
    added = "".join(f"        - {{ name: {name}, type: DATE, required: true }}\n" for name in extra)
    assert _END_LINE in fees
    return (
        _lifecycle(endMarker=MARKER)
        + head
        + "      schema:\n"
        + fees.replace(_END_LINE, _END_LINE + added, 1)
    )


def _dated(*extra: str) -> Dict[str, Any]:
    profile = _profile()
    columns = profile["tables"]["pass_fee"]["columns"]
    for name in extra:
        columns[name] = {
            "domain": "timestamp",
            "metrics": _metrics(_ms(2025, 1, 1), _ms(2025, 9, 30), 6000),
        }
    return profile


def _entry(tmp_path: Path) -> Dict[str, Any]:
    (entry,) = _block(tmp_path)["periods"]
    found: Dict[str, Any] = entry
    return found


def _next_month(day: date) -> date:
    return date(day.year + (day.month == 12), day.month % 12 + 1, 1)


def test_init_lists_the_own_date_column_and_no_other(tmp_path: Path) -> None:
    result = _init(tmp_path, _dated("billed_on"), _contract("billed_on"))
    assert result.exit_code == 0, result.stderr
    # valid_to is carried from the version and month is the period column: neither is listed.
    assert _entry(tmp_path)["dates"] == ["billed_on"]


def test_init_lists_every_own_date_column_in_schema_order(tmp_path: Path) -> None:
    result = _init(
        tmp_path, _dated("billed_on", "reminded_on"), _contract("billed_on", "reminded_on")
    )
    assert result.exit_code == 0, result.stderr
    assert _entry(tmp_path)["dates"] == ["billed_on", "reminded_on"]


def test_a_date_a_rule_of_the_contract_sets_is_not_listed(tmp_path: Path) -> None:
    rule = '      invariants:\n        - {id: reminder, derive: reminded_on, expr: "add_days(billed_on, 7)"}\n'
    contract = _contract("billed_on", "reminded_on")
    head, fees = contract.split("  - exposeId: pass_fee\n")
    fees = fees.replace("    semantics:\n", rule + "    semantics:\n", 1)
    result = _init(tmp_path, _dated("billed_on"), head + "  - exposeId: pass_fee\n" + fees)
    assert result.exit_code == 0, result.stderr
    # The derive sets reminded_on after the row's own cells: the entry holds only billed_on.
    assert _entry(tmp_path)["dates"] == ["billed_on"]


def test_a_date_a_guarded_rule_sets_is_not_listed(tmp_path: Path) -> None:
    rule = (
        "      invariants:\n"
        '        - {id: reminder, derive: reminded_on, expr: "add_days(billed_on, 400)",'
        " when: \"tier = 'basic'\"}\n"
    )
    contract = _contract("billed_on", "reminded_on")
    head, fees = contract.split("  - exposeId: pass_fee\n")
    fees = fees.replace("    semantics:\n", rule + "    semantics:\n", 1)
    result = _init(tmp_path, _dated("billed_on"), head + "  - exposeId: pass_fee\n" + fees)
    assert result.exit_code == 0, result.stderr
    # The rule sets reminded_on on some rows after the move, so the entry leaves it out.
    assert _entry(tmp_path)["dates"] == ["billed_on"]


def test_a_date_with_a_declared_range_keeps_its_own_draw(tmp_path: Path) -> None:
    plain = "        - { name: billed_on, type: DATE, required: true }\n"
    ranged = (
        "        - { name: billed_on, type: DATE, required: true, validationRules:"
        ' [{ type: range, constraint: "between 2025-01-01 and 2025-03-31" }] }\n'
    )
    contract = _contract("billed_on", "reminded_on")
    assert plain in contract
    result = _init(tmp_path, _dated("billed_on", "reminded_on"), contract.replace(plain, ranged, 1))
    assert result.exit_code == 0, result.stderr
    # The declared range bounds billed_on's own draw; only reminded_on is moved.
    assert _entry(tmp_path)["dates"] == ["reminded_on"]


def test_two_dates_a_contract_check_orders_keep_their_lifetime(tmp_path: Path) -> None:
    check = (
        "      invariants:\n"
        '        - {id: reminded_after_billed, check: "reminded_on >= billed_on"}\n'
    )
    contract = _contract("billed_on", "reminded_on", "paid_on")
    head, fees = contract.split("  - exposeId: pass_fee\n")
    fees = fees.replace("    semantics:\n", check + "    semantics:\n", 1)
    result = _init(
        tmp_path,
        _dated("billed_on", "reminded_on", "paid_on"),
        head + "  - exposeId: pass_fee\n" + fees,
    )
    assert result.exit_code == 0, result.stderr
    block = _block(tmp_path)
    # The order is a lifetime over the two dates, as before; only paid_on is moved.
    lifetimes = [entry for entry in block.get("lifetimes", []) if entry["emit"] == "pass_fee"]
    assert {(entry["start"], entry.get("end")) for entry in lifetimes} == {
        ("billed_on", "reminded_on")
    }
    assert _entry(tmp_path)["dates"] == ["paid_on"]


@pytest.mark.parametrize("dates", [5, ["billed_on", 5], ["reminded_on", "billed_on"]])
def test_a_history_files_dates_are_read_as_written(tmp_path: Path, dates: Any) -> None:
    document = yaml.safe_load(_history_file(tmp_path).read_text(encoding="utf-8"))
    document["periods"] = [
        {
            "emit": "pass_fee",
            "of": "tier_version",
            "column": "month",
            "grain": "month",
            "dates": dates,
        }
    ]
    path = tmp_path / "declared.yml"
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    check = (
        "      invariants:\n"
        '        - {id: reminded_after_billed, check: "reminded_on >= billed_on"}\n'
    )
    head, fees = _contract("billed_on", "reminded_on").split("  - exposeId: pass_fee\n")
    fees = fees.replace("    semantics:\n", check + "    semantics:\n", 1)
    contract = head + "  - exposeId: pass_fee\n" + fees
    result = _init(tmp_path, _dated("billed_on", "reminded_on"), contract, history=path)
    # Refused by the bundle's own checks, never dropped or raised past them: a dates that is no
    # list of names, or one naming a column the contract's order gives a lifetime.
    assert result.exit_code != 0
    assert (
        ".dates is not a non-empty list" in result.stderr or "more than one source" in result.stderr
    )


def test_a_contract_without_an_own_date_column_writes_no_dates(tmp_path: Path) -> None:
    result = _init(tmp_path, _profile(), _contract())
    assert result.exit_code == 0, result.stderr
    assert "dates" not in _entry(tmp_path)


def test_every_fee_date_lies_in_its_months_and_its_versions_validity(tmp_path: Path) -> None:
    columns = ("billed_on", "reminded_on")
    result = _init(tmp_path, _dated(*columns), _contract(*columns))
    assert result.exit_code == 0, result.stderr
    versions, fees = _run(tmp_path)
    assert fees
    # billed_on and reminded_on follow valid_to in the fee row.
    places = {name: FEE_END + 1 + index for index, name in enumerate(columns)}
    by_end: Dict[Any, List[List[Any]]] = {}
    for version in versions:
        by_end.setdefault((version[PASS], version[VERSION_END]), []).append(version)
    for fee in fees:
        month = _day(fee[FEE_MONTH])
        (version,) = by_end[(fee[FEE_PASS], fee[FEE_END])]
        for place in places.values():
            billed = _day(fee[place])
            assert month <= billed < _next_month(month)
            assert _day(version[START]) <= billed
            if fee[FEE_END] is not None:
                # A version is valid up to its end, which it excludes.
                assert billed < _day(fee[FEE_END])
