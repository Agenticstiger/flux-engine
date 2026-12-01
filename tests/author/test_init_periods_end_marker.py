# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim init`` keeps periodic rows inside an entity's life when the contract ends it by a marker.

A contract that declares ``lifecycle.endMarker`` ends an entity with a final version that holds the
marker's value, and that version stays open to the window's end (ADR 0017). A periods entry holds
every version valid in a period (``match: overlap``), so without more the marked version would hold
every later period. Pinned here, on a gym whose passes end on ``ENDED`` and whose monthly fees are
projected from the passes:

* each kind of the periods entry is written with a ``when`` that leaves out the marked version, so no
  fee row falls in a period that starts on or after the day the marked version starts, and a pass
  that begins on the marker has no fee row;
* the value is written as a literal through the expression writer, so a value holding a quote is
  quoted, never pasted;
* a ``when`` a kind already holds keeps holding, joined by ``AND``;
* a marker column the periods cannot read leaves the expose unprojected, with the reason;
* a contract without an end marker writes the periods entry it wrote before.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from flux_engine.author.projection import HistoryTarget, with_end_marker
from flux_engine.core.kernels import KERNEL_V2
from flux_engine.expr2 import Side, check, model_from_json, parse
from flux_engine.seam.contract import compile_expose
from flux_engine.stages.plan import plan
from flux_engine.stages.run import run

from .test_history_date_pairs import _block, _init
from .test_history_init import _levels, _metrics, _ms
from .test_init_declared_lifecycle import GYM, PASS, START, STATE, _gym_profile, _lifecycle

pytestmark = pytest.mark.integration

#: A monthly fee row of a pass: the version valid in the month carries its tier and its end.
FEES = """\
  - exposeId: pass_fee
    kind: table
    binding:
      platform: local
      format: parquet
      location: { path: ./out/pass_fee.parquet }
    contract:
      schema:
        - { name: fee_id, type: INT, required: true }
        - { name: pass_id, type: INT, required: true }
        - { name: month, type: DATE, required: true }
        - { name: tier, type: STRING, required: true }
        - { name: valid_to, type: DATE, required: false }
    semantics:
      entities:
        - { name: fee, type: primary, expr: fee_id }
      dimensions:
        - { name: month, type: time, typeParams: { timeGranularity: month } }
        - { name: tier, type: categorical }
      relationships:
        - name: pass
          to: tier_version
          fromColumns: [pass_id]
          toColumns: [pass_id]
          cardinality: many_to_one
"""

# A row of pass_fee: fee_id, pass_id, month, tier, valid_to.
FEE_PASS, FEE_MONTH, FEE_END = 1, 2, 4

MARKER = {"column": "status", "value": "ENDED"}


def _contract(marker: Dict[str, str] | None = MARKER) -> str:
    base = GYM if marker is None else _lifecycle(endMarker=marker)
    return base + FEES


def _profile(ended: str = "ENDED") -> Dict[str, Any]:
    """The gym's profile with the fee table, its months published over the history's span."""
    profile = _gym_profile()
    profile["tables"]["pass_fee"] = {
        "rowCount": 6000,
        "columns": {
            "fee_id": {"domain": "number", "metrics": _metrics("1", "6000", 6000)},
            "pass_id": {"domain": "number", "metrics": _metrics("1", "1000", 6000)},
            "month": {
                "domain": "timestamp",
                "metrics": _metrics(_ms(2025, 1, 1), _ms(2025, 9, 1), 6000),
            },
            "tier": {
                "domain": "category",
                "statistics": [_levels(["gold", "silver"], [3000, 3000], 6000)],
            },
            "valid_to": {
                "domain": "timestamp",
                "metrics": _metrics(_ms(2025, 2, 1), _ms(2025, 10, 1), 6000),
            },
        },
    }
    if ended != "ENDED":
        profile = json.loads(json.dumps(profile).replace('"ENDED"', json.dumps(ended)))
    return profile


def _kinds(tmp_path: Path, profile: Dict[str, Any], contract: str) -> List[Dict[str, Any]]:
    """The kinds of the one periods entry ``init`` writes from *contract* and *profile*."""
    result = _init(tmp_path, profile, contract)
    assert result.exit_code == 0, result.stderr
    (entry,) = _block(tmp_path)["periods"]
    kinds: List[Dict[str, Any]] = entry["kinds"]
    return kinds


def _run(tmp_path: Path) -> Tuple[List[List[Any]], List[List[Any]]]:
    profile = tmp_path / "tiers.profile.json"
    planned = plan(
        tmp_path / "bundle",
        state_dir=tmp_path / "state",
        profile=profile,
        kernel=KERNEL_V2.version,
        stage=False,
    )
    assert planned.success, planned.stderr
    outcome = run(tmp_path / "bundle", state_dir=tmp_path / "run", profile=profile)
    assert outcome.success, outcome.stderr
    found = []
    for emit in ("tier_version", "pass_fee"):
        (stream,) = (tmp_path / "run").glob(f"runs/*/emits/{emit}.ndjson")
        lines = stream.read_text(encoding="utf-8").splitlines()
        found.append([json.loads(line) for line in lines if line])
    return found[0], found[1]


def _day(value: Any) -> date:
    if isinstance(value, int):
        return date(1970, 1, 1) + timedelta(days=value // 86_400_000)
    return date.fromisoformat(str(value)[:10])


def _ended(versions: List[List[Any]], value: str) -> Dict[Any, date]:
    """Each pass that ends, with the day its marked version starts."""
    by_pass: Dict[Any, List[List[Any]]] = {}
    for row in versions:
        by_pass.setdefault(row[PASS], []).append(row)
    found = {}
    for key, held in by_pass.items():
        last = max(held, key=lambda row: _day(row[START]))
        if last[STATE] == value:
            found[key] = _day(last[START])
    return found


def _assert_fees_stop(versions: List[List[Any]], fees: List[List[Any]], value: str) -> None:
    ended = _ended(versions, value)
    assert ended, "the profile ends some passes"
    starts = {}
    for row in versions:
        day = _day(row[START])
        starts[row[PASS]] = min(starts.get(row[PASS], day), day)
    late = [
        row
        for row in fees
        if row[FEE_PASS] in ended and _day(row[FEE_MONTH]) >= ended[row[FEE_PASS]]
    ]
    assert late == []
    # A period that holds the version before the marked one carries that version's end, which is
    # the marked start at the latest: no date of the row falls inside the marked version's span.
    carried = [
        row
        for row in fees
        if row[FEE_PASS] in ended
        and row[FEE_END] is not None
        and _day(row[FEE_END]) > ended[row[FEE_PASS]]
    ]
    assert carried == []
    assert any(row[FEE_END] is not None for row in fees if row[FEE_PASS] in ended)
    begun_ended = {key for key, day in ended.items() if day == starts[key]}
    assert not [row for row in fees if row[FEE_PASS] in begun_ended]
    # Passes that do not end keep their fees to the window's end.
    assert [row for row in fees if row[FEE_PASS] not in ended]


@pytest.mark.parametrize(
    ("value", "when"),
    [
        ("ENDED", "status IS DISTINCT FROM 'ENDED'"),
        (
            "ENDED AT THE MEMBER'S REQUEST",
            "status IS DISTINCT FROM 'ENDED AT THE MEMBER''S REQUEST'",
        ),
    ],
    ids=["plain", "holding-a-quote"],
)
def test_periodic_rows_stop_where_the_marked_version_starts(
    tmp_path: Path, value: str, when: str
) -> None:
    # The value is written as a literal through the expression writer, so a quote is doubled.
    contract = _contract({"column": "status", "value": f'"{value}"'})
    assert _kinds(tmp_path, _profile(value), contract) == [{"count": 1, "when": when}]
    versions, fees = _run(tmp_path)
    _assert_fees_stop(versions, fees, value)


def test_a_contract_without_an_end_marker_writes_the_periods_it_wrote_before(
    tmp_path: Path,
) -> None:
    assert _kinds(tmp_path, _profile(), _contract(None)) == [{"count": 1}]


def _target(marker: Tuple[str, str]) -> HistoryTarget:
    expose = {
        "exposeId": "tier_version",
        "contract": {
            "schema": [
                {"name": "pass_id", "type": "INT", "required": True},
                {"name": "status", "type": "STRING", "required": True},
                {"name": "renewed_on", "type": "DATE", "required": False},
                {"name": "visits", "type": "INT", "required": True},
                {"name": "fee", "type": "DECIMAL(10,2)", "required": True},
                {"name": "lapsed", "type": "BOOL", "required": True},
                {"name": "pass state", "type": "STRING", "required": True},
            ]
        },
    }
    columns = {column.name: column for column in compile_expose(expose).columns}
    return HistoryTarget("tier_version", ("pass_id",), columns, closes=True, marker=marker)


def test_a_when_a_kind_holds_is_kept_and_joined_with_the_end() -> None:
    kinds, miss = with_end_marker(
        [{"count": 1, "when": "tier = 'gold' OR tier = 'silver'"}, {"count": 2}],
        _target(("status", "ENDED")),
    )
    assert miss is None
    assert kinds == [
        {
            "count": 1,
            "when": "(tier = 'gold' OR tier = 'silver') AND status IS DISTINCT FROM 'ENDED'",
        },
        {"count": 2, "when": "status IS DISTINCT FROM 'ENDED'"},
    ]


@pytest.mark.parametrize(
    ("marker", "when"),
    [
        (("visits", "0"), "visits IS DISTINCT FROM 0"),
        (("visits", "-3"), "visits IS DISTINCT FROM -3"),
        (("fee", "12.50"), "fee IS DISTINCT FROM 12.50"),
        (("lapsed", "true"), "lapsed IS DISTINCT FROM TRUE"),
        (("pass state", "ENDED"), "\"pass state\" IS DISTINCT FROM 'ENDED'"),
        (("visits", "0E-100000000"), "visits IS DISTINCT FROM 0"),
    ],
    ids=["int", "negative-int", "decimal", "bool", "a-name-that-needs-quoting", "a-long-exponent"],
)
def test_the_value_is_written_as_a_literal_of_the_columns_type(
    marker: Tuple[str, str], when: str
) -> None:
    assert with_end_marker([{"count": 1}], _target(marker)) == ([{"count": 1, "when": when}], None)


@pytest.mark.parametrize(
    "marker",
    [
        ("missing", "ENDED"),
        ("renewed_on", "2025-01-01"),
        ("visits", "3.7"),
        ("fee", "3.555"),
        ("lapsed", "True"),
        ("visits", "1E+28"),
        ("fee", "123456789012.5"),
    ],
    ids=[
        "not-a-column-of-the-history",
        "a-column-no-literal-names",
        "a-whole-number-column-and-a-fraction",
        "finer-than-the-column-holds",
        "a-bool-spelled-otherwise",
        "more-digits-than-a-whole-number-holds",
        "more-digits-than-the-decimal-holds",
    ],
)
def test_a_marker_column_the_periods_cannot_read_is_refused(marker: Tuple[str, str]) -> None:
    kinds, miss = with_end_marker([{"count": 1}], _target(marker))
    assert kinds == [{"count": 1}]
    assert miss is not None and repr(marker[0]) in miss


class _Version:
    """One version of a pass, as a ``when`` reads it."""

    def __init__(self, status: Any) -> None:
        self.key = ("version", id(self))
        self._status = status

    def get(self, column: str) -> Any:
        return self._status if column == "status" else None

    def follow(self, relationship: str) -> None:
        return None

    def previous(self) -> None:
        return None


def test_a_version_whose_marker_column_holds_no_value_keeps_its_periodic_rows() -> None:
    # A NULL is not the marker's value, so the version that holds it is not the marked one.
    (kind,), why = with_end_marker([{"count": 1}], _target(("status", "ENDED")))
    assert why is None
    model = model_from_json(
        {"exposes": {"tier_version": {"columns": {"status": {"type": "string"}}}}}
    )
    checked = check(parse(kind["when"], side=Side.FLUX), model, "tier_version")
    assert checked.evaluate(_Version(None)) is True
    assert checked.evaluate(_Version("ACTIVE")) is True
    assert checked.evaluate(_Version("ENDED")) is False
