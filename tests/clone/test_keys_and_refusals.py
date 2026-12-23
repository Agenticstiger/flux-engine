# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The key policy, the reach and what version 1 refuses of a continued history (KERNEL-SPEC-2 section 8.8)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Dict, List

import numpy as np
import pytest

from flux_engine.clone import (
    COUNTER,
    IDENTIFIER,
    VERSION,
    KeyColumn,
    ReachColumn,
    check_continuable,
    check_reach,
    continue_entity,
    continued_key,
    horizon_states,
    key_rule,
    reach_column,
    reach_of,
    read_continuation_block,
)
from flux_engine.core.errors import FluxError
from flux_engine.generator.history import chain_columns
from flux_engine.generator.relations import IdentifierKey, KeyGrid
from flux_engine.seam.contract import CompiledColumn, LogicalKind, LogicalType
from flux_engine.seam.dates import WithinEntry
from flux_engine.seam.history import HistoryParent
from flux_engine.seam.projections import PeriodsEntry, SnapshotEntry
from tests.clone._world import EXPOSE, SIM, entry_of, world

pytestmark = pytest.mark.unit

DAY_MS = 86_400_000
LAYOUT_KEY = bytes(range(32))

COLUMNS = {
    "membership_sk": KeyColumn("membership_sk", LogicalKind.INT),
    "ranged_sk": KeyColumn("ranged_sk", LogicalKind.INT, has_range=True),
    "binned_sk": KeyColumn("binned_sk", LogicalKind.INT, has_bins=True),
    "price": KeyColumn("price", LogicalKind.DECIMAL),
    "valid_from": KeyColumn("valid_from", LogicalKind.DATE),
    "event_id": KeyColumn("event_id", LogicalKind.STRING),
    "event_uuid": KeyColumn("event_uuid", LogicalKind.STRING, uuid=True),
    "membership_id": KeyColumn("membership_id", LogicalKind.INT),
}


def _identifier(rows: int, *, length: int = 8, uuid: bool = False) -> IdentifierKey:
    return IdentifierKey(key=LAYOUT_KEY, length=length, as_uuid=uuid, rows=rows, counter_based=True)


def _rule(primary_key: List[str], **options: Any) -> Any:
    return key_rule(
        EXPOSE, primary_key, COLUMNS, genesis_rows=options.pop("genesis_rows", 100), **options
    )


# -- the key a continued row takes ------------------------------------------------------------------------


def test_an_identifier_key_never_repeats_over_genesis_and_ten_thousand_continued_rows() -> None:
    genesis = 2_000
    layout = _identifier(genesis)
    rule = _rule(["event_id"], genesis_rows=genesis, identifier=layout)
    assert rule.kind == IDENTIFIER and rule.room == 16**8 - genesis
    held = {layout.value_at(row) for row in range(genesis)}
    assert len(held) == genesis
    continued = [continued_key(rule, p)[0] for p in range(10_000)]
    assert len(set(continued)) == 10_000 and not held & set(continued)
    assert continued == [layout.value_at(genesis + p) for p in range(10_000)]
    assert all(len(text) == 8 for text in continued)


def test_a_uuid_key_continues_over_its_own_space_without_repeating() -> None:
    genesis = 1_500
    layout = _identifier(genesis, uuid=True)
    rule = _rule(["event_uuid"], genesis_rows=genesis, identifier=layout)
    assert rule.kind == IDENTIFIER and rule.room == layout.space - genesis
    held = {layout.value_at(row) for row in range(genesis)}
    continued = [continued_key(rule, p)[0] for p in range(2_000)]
    assert len(set(continued)) == 2_000 and not held & set(continued)
    assert all(len(text) == 36 and text[14] == "8" for text in continued)


def test_an_identifier_that_has_run_out_of_values_is_refused_naming_the_emit_and_the_key() -> None:
    layout = _identifier(4_000, length=3)  # 4096 values
    rule = _rule(["event_id"], genesis_rows=4_000, identifier=layout)
    assert rule.room == 96
    assert len({continued_key(rule, p)[0] for p in range(96)}) == 96
    with pytest.raises(FluxError) as caught:
        continued_key(rule, 96)
    assert caught.value.code.code == "FLX-3403"
    assert EXPOSE in str(caught.value) and "event_id" in str(caught.value)


@pytest.mark.parametrize(
    "column",
    [
        KeyColumn("id\x1b[2J\n", LogicalKind.STRING),
        KeyColumn("id\x1b[2J\n", LogicalKind.INT, has_range=True),
        KeyColumn("id\x1b[2J\n", LogicalKind.DECIMAL),
    ],
    ids=["text", "ranged", "decimal"],
)
def test_a_refused_key_is_named_with_its_control_characters_escaped(column: KeyColumn) -> None:
    with pytest.raises(FluxError) as caught:
        key_rule(EXPOSE, [column.name], {column.name: column}, genesis_rows=10)
    assert caught.value.detail.isprintable() and "id\\x1b[2J\\n" in caught.value.detail


def test_an_undeclared_int_key_takes_the_next_integer_after_genesis_as_the_key_grid_lays_it_out() -> (
    None
):
    genesis = 1_000
    grid = KeyGrid("INT", 0, (1,), (genesis,), (genesis,), (0,), genesis)
    held = [grid.units_at(row) for row in range(genesis)]
    assert held == list(range(1, genesis + 1))
    rule = _rule(["membership_sk"], genesis_rows=genesis)
    assert rule.kind == COUNTER and rule.room == (1 << 63) - 1 - genesis
    continued = [continued_key(rule, p)[0] for p in range(10_000)]
    assert continued == list(range(genesis + 1, genesis + 10_001))
    assert not set(held) & set(continued) and len(set(continued)) == 10_000
    with pytest.raises(FluxError, match="membership_sk"):
        continued_key(rule, (1 << 63) - 1 - genesis)


def test_the_version_key_is_the_entity_and_the_start_and_starts_strictly_increase() -> None:
    held = world("DATE")
    rule = _rule(
        ["membership_id", "valid_from"],
        entity=["membership_id"],
        start="valid_from",
        genesis_rows=held.plan.rows,
    )
    assert rule.kind == VERSION and rule.room is None
    assert (
        key_rule(
            EXPOSE,
            ["valid_from", "membership_id"],
            COLUMNS,
            genesis_rows=1,
            entity=["membership_id"],
            start="valid_from",
        ).kind
        == VERSION
    )
    rows = np.arange(held.plan.rows, dtype=np.int64)
    starts, _ends, _opened = chain_columns(
        held.root, SIM, EXPOSE, held.entry, held.kind, held.plan, rows
    )
    seen = {(int(held.plan.entity_of(row)), int(starts[row])) for row in range(held.plan.rows)}
    assert len(seen) == held.plan.rows
    cont = held.continuation(
        read_continuation_block(
            {"histories": [{"emit": EXPOSE, "end": {"hazardPerYear": "0.4"}}]},
            histories=[held.entry],
            where="test",
        ).rule_for(EXPOSE)
    )
    continued = 0
    for state in horizon_states(cont, held.plan):
        for step in continue_entity(cont, state):
            key = continued_key(rule, continued, entity_key=(step.entity,), start=step.start)
            assert key not in seen
            seen.add(key)
            continued += 1
    assert continued > 50
    assert continued_key(rule, 0, entity_key=(7,), start=20_000) == (7, 20_000)


@pytest.mark.parametrize(
    ("key", "named"),
    [
        (["ranged_sk"], "ranged_sk"),
        (["binned_sk"], "binned_sk"),
        (["price"], "price"),
        (["valid_from"], "valid_from"),
        (["membership_id", "event_id"], "membership_id, event_id"),
        ([], "no primary key"),
    ],
)
def test_a_primary_key_outside_the_policy_is_refused_naming_the_emit_and_the_key(
    key: List[str], named: str
) -> None:
    with pytest.raises(FluxError) as caught:
        _rule(key, entity=["membership_id"], start="valid_from")
    assert caught.value.code.code == "FLX-3403"
    assert EXPOSE in str(caught.value) and named in str(caught.value)


def test_a_key_spread_over_a_declared_range_is_named_as_such() -> None:
    with pytest.raises(FluxError, match="declared range"):
        _rule(["ranged_sk"])
    with pytest.raises(FluxError, match="declared range or in bins"):
        _rule(["binned_sk"])


def test_an_identifier_laid_out_by_the_first_kernels_permute_is_refused_by_name() -> None:
    old_layout = IdentifierKey(
        key=LAYOUT_KEY, length=8, as_uuid=False, rows=10, counter_based=False
    )
    with pytest.raises(FluxError) as caught:
        _rule(["event_id"], genesis_rows=10, identifier=old_layout)
    assert caught.value.code.code == "FLX-3403"
    assert EXPOSE in str(caught.value) and "event_id" in str(caught.value)
    assert "0.1.0" in str(caught.value)


def test_a_string_key_without_its_layout_is_refused_by_name() -> None:
    with pytest.raises(FluxError) as caught:
        _rule(["event_id"])
    assert caught.value.code.code == "FLX-3403"
    assert EXPOSE in str(caught.value) and "event_id" in str(caught.value)


def test_a_continued_rows_place_is_never_negative() -> None:
    rule = _rule(["membership_sk"])
    with pytest.raises(ValueError):
        continued_key(rule, -1)


# -- the reach ---------------------------------------------------------------------------------------------


def _day(days: int) -> int:
    return days * DAY_MS


def test_the_reach_is_the_least_declared_range_end_in_milliseconds() -> None:
    columns = [
        ReachColumn(EXPOSE, "valid_from", LogicalKind.DATE, _day(20_500)),
        ReachColumn(EXPOSE, "valid_to", LogicalKind.DATE, _day(20_600)),
        ReachColumn("membership_change", "changed_at", LogicalKind.TIMESTAMP, _day(20_400) + 5_000),
        ReachColumn("membership_change", "recorded_at", LogicalKind.DATE, None),
    ]
    found = reach_of(columns)
    assert found is not None and found.until == _day(20_400) + 5_000
    assert (found.emit, found.column) == ("membership_change", "changed_at")


def test_a_date_end_covers_its_whole_day() -> None:
    found = reach_of([ReachColumn(EXPOSE, "valid_to", LogicalKind.DATE, _day(20_500))])
    assert found is not None and found.until == _day(20_501) - 1


def test_no_declared_end_means_no_reach() -> None:
    assert reach_of([ReachColumn(EXPOSE, "valid_from", LogicalKind.DATE, None)]) is None
    assert reach_of([]) is None
    check_reach(None, 10**12, kind=LogicalKind.TIMESTAMP, emit=EXPOSE)


def test_a_step_past_the_reach_is_refused_naming_the_emit_and_the_column() -> None:
    found = reach_of([ReachColumn(EXPOSE, "valid_to", LogicalKind.DATE, _day(20_500))])
    check_reach(found, 20_500, kind=LogicalKind.DATE, emit=EXPOSE)
    with pytest.raises(FluxError) as caught:
        check_reach(found, 20_501, kind=LogicalKind.DATE, emit=EXPOSE, what="a record")
    assert caught.value.code.code == "FLX-3403"
    assert EXPOSE in str(caught.value) and "valid_to" in str(caught.value)


def test_a_timestamp_end_keeps_its_time_of_day_against_a_date_chain_and_a_date_record() -> None:
    # The end is 06:00 on day 20500. A day-20500 step or record (its midnight) is inside it and a
    # day-20501 one is not; a TIMESTAMP record is compared to the millisecond, not cut to its day.
    found = reach_of(
        [ReachColumn(EXPOSE, "valid_to", LogicalKind.TIMESTAMP, _day(20_500) + 6 * 3_600_000)]
    )
    assert found is not None
    check_reach(found, 20_500, kind=LogicalKind.DATE, emit=EXPOSE)
    with pytest.raises(FluxError):
        check_reach(found, 20_501, kind=LogicalKind.DATE, emit=EXPOSE)
    check_reach(found, found.until, kind=LogicalKind.TIMESTAMP, emit=EXPOSE, what="a record")
    with pytest.raises(FluxError):
        check_reach(
            found, found.until + 1, kind=LogicalKind.TIMESTAMP, emit=EXPOSE, what="a record"
        )
    with pytest.raises(ValueError):
        check_reach(found, 1, kind=LogicalKind.INT, emit=EXPOSE)


def test_a_compiled_columns_contract_range_gives_its_reach_column() -> None:
    declared = CompiledColumn(
        "valid_to", LogicalType(LogicalKind.DATE), True, "DATE", declared_range=(None, _day(20_500))
    )
    plain = CompiledColumn("valid_from", LogicalType(LogicalKind.DATE), True, "DATE")
    assert reach_column(EXPOSE, declared) == ReachColumn(
        EXPOSE, "valid_to", LogicalKind.DATE, _day(20_500)
    )
    assert reach_column(EXPOSE, plain).high_ms is None


# -- what version 1 refuses ----------------------------------------------------------------------------------

PARENT_HISTORY = "customer_version"


def _refused(**options: Any) -> FluxError:
    entry = options.pop("entry", entry_of())
    with pytest.raises(FluxError) as caught:
        check_continuable(entry, **options)
    return caught.value


@pytest.mark.parametrize(
    ("what", "options", "key"),
    [
        (
            "a history that keeps to its parent's lifetime",
            {"entry": replace(entry_of(), parent=HistoryParent("customer", lifetime=True))},
            "parent.lifetime",
        ),
        (
            "a parent that is itself a history",
            {"parent_emit": PARENT_HISTORY, "history_emits": {PARENT_HISTORY, EXPOSE}},
            "parent",
        ),
        (
            "a snapshot of the history",
            {"snapshots": [SnapshotEntry("membership_current", EXPOSE)]},
            "snapshots",
        ),
        (
            "periods of the history",
            {"periods": [PeriodsEntry("membership_month", EXPOSE, "month", grain="month")]},
            "periods",
        ),
        ("a column under exact allocation", {"exact_columns": ["plan"]}, "plan"),
        (
            "a within entry that counts exposure",
            {"within": [WithinEntry(EXPOSE, ("customer",), date="signed", exposure=True)]},
            "within",
        ),
    ],
)
def test_version_1_refuses_each_declaration_by_name_with_flx_3403(
    what: str, options: Dict[str, Any], key: str
) -> None:
    error = _refused(**options)
    assert error.code.code == "FLX-3403"
    assert EXPOSE in str(error) and key in str(error), what


def test_a_history_with_a_parent_is_refused_when_the_parents_emit_is_not_given() -> None:
    entry = replace(entry_of(), parent=HistoryParent("customer"))
    error = _refused(entry=entry)
    assert error.code.code == "FLX-3403" and EXPOSE in str(error) and "parent" in str(error)
    check_continuable(entry, parent_emit="customer", history_emits={EXPOSE})


def test_the_package_exports_the_path_positions_and_the_op_codes() -> None:
    import flux_engine.clone as clone

    for name in (
        "POSITION_LIFE",
        "POSITION_LENGTH",
        "POSITION_REASON",
        "POSITION_END",
        "POSITION_VALUE",
        "OPS",
        "EntityCursor",
        "EventCursor",
        "advance",
        "advance_events",
    ):
        assert name in clone.__all__ and hasattr(clone, name)
    assert all(hasattr(clone, name) for name in clone.__all__)
    assert clone.OPS == ("c", "u", "d")


def test_a_plain_history_and_unrelated_declarations_are_continuable() -> None:
    entry = replace(entry_of(), parent=HistoryParent("customer"))
    check_continuable(
        entry,
        snapshots=[SnapshotEntry("device_current", "device_version")],
        periods=[PeriodsEntry("device_week", "device_version", "week", grain="week")],
        within=[
            WithinEntry(EXPOSE, ("customer",), date="signed", exposure=False),
            WithinEntry("visit", ("membership",), date="due", exposure=True),
        ],
        exact_columns=[],
        parent_emit="customer",
        history_emits={EXPOSE},
    )


def test_the_first_refusal_in_the_order_of_the_note_is_the_one_raised() -> None:
    error = _refused(
        entry=replace(entry_of(), parent=HistoryParent("customer", lifetime=True)),
        snapshots=[SnapshotEntry("membership_current", EXPOSE)],
        exact_columns=["plan"],
    )
    assert "parent.lifetime" in str(error)


def test_the_step_cap_refusal_is_flx_3406_naming_the_emit_the_entity_and_the_instant() -> None:
    from flux_engine.clone import refuse_rate, refuse_steps
    from flux_engine.core.errors import ensure_core_codes_loaded, is_registered

    ensure_core_codes_loaded()
    assert is_registered("FLX-3406")
    error = refuse_steps(EXPOSE, 7, 12345, 4096)
    assert error.code.code == "FLX-3406"
    assert EXPOSE in str(error) and "entity 7" in str(error) and "12345" in str(error)
    assert "raise the dwell's mean" in str(error) and "entry" not in str(error)
    by_entry = refuse_steps(EXPOSE, 7, 12345, 4096, by_entry=True)
    assert "clone fork --at" in str(by_entry) and "tick 1" in str(by_entry)
    assert "clone entry add" in str(by_entry) and "raise the dwell's mean" in str(by_entry)
    assert refuse_rate(EXPOSE, "length", "x").code.code == "FLX-3406"
