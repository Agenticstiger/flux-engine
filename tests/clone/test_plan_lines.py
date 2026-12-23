# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``plan`` accepts the continuation block and reports a clone's reach and rate (ADR 0043 section 2).

The block lifts the ``FLX-3105`` ``plan`` refused it with, is read with the Simulation (an unknown
key under it is ``FLX-3403``, an unknown key beside it still ``FLX-3105``) and is held to
:func:`~flux_engine.clone.check_continuable` against the contract. Its lines go to stdout only: no
plan document, digest or run id carries them, and a bundle without the block never loads the clone
package.
"""

from __future__ import annotations

import copy
import subprocess
import sys
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, Optional

import pytest
import yaml

from flux_engine.clone import CONTINUATION_KEY
from flux_engine.clone import run as run_module
from flux_engine.clone.block import YEAR_DAYS, ContinuedHistory, read_continuation_block
from flux_engine.clone.continuation import _means
from flux_engine.clone.keys import IDENTIFIER, Reach
from flux_engine.clone.plan_lines import (
    CheckedContinuation,
    CheckedHistory,
    CheckedStream,
    _lines_of,
    _rates_of,
    _reach_line,
    _room_text,
    _short,
    check_continuation,
    check_events_plan,
    check_same_horizon,
    key_rule_of,
)
from flux_engine.core.errors import FluxError
from flux_engine.generator.relations import IdentifierKey
from flux_engine.generator.rows import IDENTIFIER_DEFAULT_LENGTH
from flux_engine.seam.contract import LogicalKind
from tests.clone._recorded import events_column, events_key_type, prepare
from tests.clone._world import world
from tests.stages._fleet import HISTORY, NAMESPACE, bundle, plan_outcome, with_range

pytestmark = pytest.mark.integration

#: Plan digests of the fixture bundles, worked out on the engine before the block was accepted. A
#: bundle that never names the block must keep them.
FLEET_DIGEST = "sha256:2bc89964f6e9928d69f21dbca94ebf9297d4ea685a18086118012207bb21eab3"
CONTINUABLE_DIGEST = "sha256:c0b4106b12d4b4fe43e05419794d67199a964cb9c6fef72a470421e72d2d8a8c"
BLOCK = {"histories": [{"emit": HISTORY, "dwell": {"mean": "90", "open": "0.1"}}]}
ROOM = "9.223 quintillion rows"  # 2**63 - 1 less the rows of the events emit
RATES = (
    "changes per entity-year: 0.7783 before G (the layout's mean over the window), "
    "4.058 after G (the dwell)"
)
#: The line of the history: the key room is the room of its events emit, the one the clone numbers.
LINE = f"continuation: vehicle_version: key room vehicle_change {ROOM}; {RATES}"
#: The line of the reach, which is the one the clone enforces: the least over the histories.
REACH_LINE = (
    "continuation: clone reach none (no range end declared), the least over the histories, "
    "which a clone enforces"
)


def _edit(target: Path, change: Any) -> None:
    path = target / "simulation.flux.yml"
    document = yaml.safe_load(path.read_text("utf-8"))
    change(document)
    path.write_text(yaml.safe_dump(document, sort_keys=False), "utf-8")


def _drop_projections(document: Dict[str, Any]) -> None:
    """The fleet without its snapshot and periods, which a continued history cannot have."""
    flux = document["extensions"][NAMESPACE]
    flux.pop("snapshots")
    flux.pop("periods")
    gone = ("vehicle_current", "vehicle_month")
    for name in gone:
        flux["emits"].pop(name)
    document["spec"]["emits"] = [e for e in document["spec"]["emits"] if e["exposeId"] not in gone]


def _open_key(document: Dict[str, Any]) -> None:
    """``vehicle_sk`` with no declared range, which an INT key needs to be continued."""
    declared = document["extensions"][NAMESPACE]["emits"][HISTORY]["fidelity"]
    declared["columns"]["vehicle_sk"] = {}
    declared["properties"][0]["column"] = "vehicle_id"
    events = document["extensions"][NAMESPACE]["emits"]["vehicle_change"]["fidelity"]
    events["columns"].pop("event_id")  # the events emit's key, too, has room only with no range
    events["properties"][0]["column"] = "vehicle_id"


def _continuable(
    tmp_path: Path, name: str = "bundle", block: Optional[Any] = BLOCK, open_key: bool = True
) -> Path:
    """The fleet bundle without its projections, declaring *block* when it is not ``None``."""
    target = bundle(tmp_path, name=name)

    def change(document: Dict[str, Any]) -> None:
        _drop_projections(document)
        if open_key:
            _open_key(document)
        if block is not None:
            document["extensions"][NAMESPACE][CONTINUATION_KEY] = copy.deepcopy(block)

    _edit(target, change)
    return target


def test_a_bundle_without_the_block_plans_as_before(tmp_path: Path) -> None:
    whole = plan_outcome(bundle(tmp_path, name="whole"), tmp_path / "state-whole")
    assert whole.success, whole.stderr
    assert whole.artifacts["plan_digest"] == FLEET_DIGEST
    plain = plan_outcome(
        _continuable(tmp_path, block=None, open_key=False), tmp_path / "state-plain"
    )
    assert plain.success, plain.stderr
    assert plain.artifacts["plan_digest"] == CONTINUABLE_DIGEST
    assert "continuation" not in whole.stdout + plain.stdout


def test_a_bundle_without_the_block_never_loads_the_clone_package() -> None:
    code = (
        "import sys; import flux_engine.stages.plan; import flux_engine.cli;"
        "print(sorted(m for m in sys.modules if m.startswith('flux_engine.clone')))"
    )
    done = subprocess.run(
        [sys.executable, "-I", "-c", code], capture_output=True, text=True, check=True
    )
    assert done.stdout.strip() == "[]"


def test_a_valid_block_plans_and_its_line_is_stdout_only(tmp_path: Path) -> None:
    planned = plan_outcome(_continuable(tmp_path), tmp_path / "state")
    assert planned.success, planned.stderr
    assert planned.stdout.splitlines()[-2:] == [LINE, REACH_LINE]
    plan_text = Path(planned.artifacts["plan_path"]).read_text("utf-8")
    assert "continuation" not in plan_text and "entity-year" not in plan_text
    assert planned.artifacts["plan_digest"] in planned.stdout


def test_the_reach_is_the_least_declared_range_end(tmp_path: Path) -> None:
    target = with_range(
        _continuable(tmp_path),
        "vehicle_change",
        "changed_at",
        "between '2023-01-01' and '2030-06-30'",
    )
    planned = plan_outcome(target, tmp_path / "state")
    assert planned.success, planned.stderr
    assert planned.stdout.splitlines()[-1] == (
        "continuation: clone reach 2030-06-30T23:59:59.999Z (range end of "
        "vehicle_change.changed_at), the least over the histories, which a clone enforces"
    )


@pytest.mark.parametrize(
    "raw",
    [
        {"histories": [{"emit": HISTORY, "bogus": "1"}]},
        {
            "histories": [
                {"emit": HISTORY, "dwell": {"mean": "90"}, "end": {"hazardPerYear": "0.1"}}
            ]
        },
        {"histories": [], "extra": []},
    ],
    ids=["an unknown key of an entry", "an end the history has no entry for", "an unknown key"],
)
def test_a_key_the_block_does_not_carry_is_refused(tmp_path: Path, raw: Dict[str, Any]) -> None:
    refused = plan_outcome(_continuable(tmp_path, block=raw), tmp_path / "state")
    assert not refused.success and refused.error_code == "FLX-3403"
    assert "continuation" in refused.stderr


def test_an_unknown_key_beside_the_block_is_still_refused(tmp_path: Path) -> None:
    target = _continuable(tmp_path)
    _edit(target, lambda doc: doc["extensions"][NAMESPACE].update({"continuations": {}}))
    refused = plan_outcome(target, tmp_path / "state")
    assert not refused.success and refused.error_code == "FLX-3105"
    assert "continuations" in refused.stderr


def test_a_history_with_a_snapshot_is_refused_by_name(tmp_path: Path) -> None:
    target = bundle(tmp_path)
    _edit(target, lambda doc: doc["extensions"][NAMESPACE].update({CONTINUATION_KEY: BLOCK}))
    refused = plan_outcome(target, tmp_path / "state")
    assert not refused.success and refused.error_code == "FLX-3403"
    assert "vehicle_version" in refused.stderr and "snapshots" in refused.stderr


def _rate_cont(dwell: Any, **changes: Any) -> Any:
    held = world("DATE", **changes)
    rule = read_continuation_block(
        {"histories": [{"emit": held.entry.emit, **({} if dwell is None else {"dwell": dwell})}]},
        histories=[held.entry],
        where="test",
    ).rule_for(held.entry.emit)
    return held.continuation(rule)


def test_the_rate_is_one_over_the_dwell_mean_the_step_cap_reads() -> None:
    # The Gregorian year, 365.2425 days, over each mean: the cap's own means, so a printed rate and
    # the cap's refusal agree (a histogram's bins are each at the middle of the days it holds).
    assert _rates_of(_rate_cont({"mean": "90"})) == "4.058"
    assert _rates_of(_rate_cont({"bins": ["0", "30", "60"], "binWeights": ["1", "1"]})) == "12.28"
    family = {
        "given": "plan",
        "states": {"basic": {"mean": "365.2425"}, "pro": {"mean": "30"}},
        "otherwise": {"mean": "60"},
    }
    assert _rates_of(_rate_cont(family)) == "basic=1, pro=12.17, otherwise=6.087"
    # No dwell: a version lasts as the history's own length says (bins 30, 90, 365 at 0.4, 0.6).
    assert _rates_of(_rate_cont(None)) == "2.278"


def test_the_printed_rate_is_the_one_the_step_cap_refuses_by() -> None:
    cont = _rate_cont({"bins": ["0", "30", "60"], "binWeights": ["1", "1"]})
    ((_, mean),) = _means(cont)
    assert _rates_of(cont) == _short(YEAR_DAYS / mean)


def test_a_key_spread_over_a_declared_range_is_refused_by_name(tmp_path: Path) -> None:
    """The fixture's ``vehicle_sk`` declares a range, which has no room for another row."""
    refused = plan_outcome(_continuable(tmp_path, open_key=False), tmp_path / "state")
    assert not refused.success and refused.error_code == "FLX-3403"
    assert "vehicle_version" in refused.stderr and "vehicle_sk" in refused.stderr


def _string_key_outcome(declared: str, *, length: Optional[int] = None, rows: int = 100) -> Any:
    """What ``key_rule_of`` reads of an emit whose one primary key is a STRING column.

    The plan's relations hold the layout the generator laid the key out with, which has a real
    permutation key: ``key_rule_of`` takes that very object.
    """
    uuid = declared.strip().lower() in ("uuid", "uniqueidentifier", "guid")
    layout = IdentifierKey(
        key=b"k" * 32,
        length=length or IDENTIFIER_DEFAULT_LENGTH,
        as_uuid=uuid,
        rows=rows,
        counter_based=True,
    )
    column = SimpleNamespace(
        name="event_id",
        declared_type=declared,
        logical_type=SimpleNamespace(kind=LogicalKind.STRING),
    )
    statistics = SimpleNamespace(
        range_min=None, range_max=None, bins=None, identifier_length=length
    )
    plan = SimpleNamespace(
        columns=[SimpleNamespace(column=column, statistics=statistics)],
        rows=rows,
        counter_based=True,
        relations=SimpleNamespace(driver=lambda name: layout if name == "event_id" else None),
    )
    keys = SimpleNamespace(entities=[SimpleNamespace(kind="primary", column="event_id")])
    resolved = SimpleNamespace(keys=keys, contract_document={})
    return SimpleNamespace(plan=plan, resolved=resolved, layout=layout)


def test_the_driver_and_plan_read_one_key_rule() -> None:
    """One function reads a stream's key: the driver has none of its own."""
    assert not hasattr(run_module, "_key_rule_of") and not hasattr(run_module, "_UUID_TYPES")


def test_a_string_key_rule_holds_the_layout_the_generator_laid_out() -> None:
    held = _string_key_outcome("string")
    rule = key_rule_of("events", held)
    assert rule.kind == IDENTIFIER and rule.identifier is held.layout
    assert rule.identifier.key == b"k" * 32  # a key the permutation takes; never an empty one
    assert rule.room == 16**IDENTIFIER_DEFAULT_LENGTH - 100
    declared = key_rule_of("events", _string_key_outcome("string", length=12))
    assert declared.room == 16**12 - 100


@pytest.mark.parametrize("declared", ["uuid", "UUID", "uniqueidentifier", "guid"])
def test_every_type_the_generator_formats_as_a_uuid_is_a_uuid_key(declared: str) -> None:
    rule = key_rule_of("events", _string_key_outcome(declared))
    assert rule.identifier is not None and rule.identifier.as_uuid
    assert rule.room == rule.identifier.space - 100


def test_a_string_key_the_plan_laid_out_no_identifier_for_is_refused() -> None:
    held = _string_key_outcome("string")
    held.plan.relations = SimpleNamespace(driver=lambda name: None)
    with pytest.raises(FluxError, match="FLX-3403") as refused:
        key_rule_of("events", held)
    assert "event_id" in str(refused.value)


def test_a_key_room_is_a_plain_integer_up_to_1e15_and_words_after() -> None:
    assert _room_text(0) == "0"
    assert _room_text(123_456) == "123456"
    assert _room_text(10**15) == "1000000000000000"
    assert _room_text(10**15 + 1) == "1 quadrillion"
    assert _room_text(2**63 - 1 - 200) == "9.223 quintillion"
    assert _room_text(16**32 - 1000) == "340.3 undecillion"  # a 32-digit identifier's space


def test_the_reach_line_names_the_reach_the_clone_enforces() -> None:
    end = Reach(1_940_000_000_000, "events", "at")
    assert _reach_line(end) == (
        "continuation: clone reach 2031-06-23T16:53:20.000Z (range end of events.at), "
        "the least over the histories, which a clone enforces"
    )
    assert _reach_line(None) == REACH_LINE


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (Fraction(0), "0"),
        (Fraction(1, 2), "0.5"),
        (Fraction(1234), "1234"),
        (Fraction(123456, 10), "12350"),  # 5 significant digits are cut to 4, with no exponent
        (Fraction(99995, 10), "10000"),
        (Fraction(12345), "12350"),  # a tie is rounded up, not to the even digit
        (Fraction(12335), "12340"),
        (Fraction(123449, 10), "12340"),
        (Fraction(10**25), "1" + "0" * 25),
        (Fraction(1, 20000), "0.00005"),
        (Fraction(1, 81 * 10**3), "0.00001235"),
        (Fraction(4, 10**13), "0.0000000000004"),  # below 5e-13 it was written as "0."
        (Fraction(1234567, 10**20), "0.00000000000001235"),
    ],
)
def test_a_short_number_has_four_significant_digits_and_never_an_exponent(
    value: Fraction, text: str
) -> None:
    assert _short(value) == text


def _two_histories(first: Optional[Reach], second: Optional[Reach]) -> Any:
    """What ``plan_lines`` reads of a block of two histories whose clone reach is the least of the two."""
    held = world("DATE")
    cont = held.continuation()

    def one(emit: str) -> tuple[CheckedHistory, CheckedStream]:
        history = CheckedHistory(
            rule=ContinuedHistory(emit=emit), entry=held.entry, outcome=None, pick=None, cont=cont
        )
        rule = SimpleNamespace(room=None)
        stream = CheckedStream(
            entry=SimpleNamespace(emit=f"{emit}_events", of=emit),  # type: ignore[arg-type]
            outcome=None,
            history=history,
            rule=rule,  # type: ignore[arg-type]
        )
        return history, stream

    pairs = [one("first"), one("second")]
    reaches = [r for r in (first, second) if r is not None]
    return CheckedContinuation(
        block=None,
        g_ms=0,
        reach=min(reaches, key=lambda r: r.until, default=None),
        histories=tuple(h for h, _ in pairs),
        streams=tuple(st for _, st in pairs),
    )


def test_two_histories_print_one_reach_the_least_and_name_it_as_enforced() -> None:
    lines = _lines_of(
        _two_histories(Reach(2_000_000_000_000, "x", "a"), Reach(1_000_000_000_000, "y", "b"))
    )
    reaches = [line for line in lines if "reach" in line]
    assert reaches == [
        "continuation: clone reach 2001-09-09T01:46:40.000Z (range end of y.b), the least "
        "over the histories, which a clone enforces"
    ]


# -- what plan refuses of an events emit, before a clone is started -------------------------------

PLAN_REFUSALS = {
    "window": (
        events_column("valid_to", "DATE", {"range": {"min": "2023-01-01", "max": "2025-12-31"}}),
        "valid_to",
    ),
    "when": (
        {
            "simulation": lambda d: d["extensions"][NAMESPACE]["events"][0].update(
                {"when": "valid_to IS NOT NULL"}
            )
        },
        "when",
    ),
    "exact": (
        events_column(
            "channel", "STRING", {"levels": {"a": "0.5", "b": "0.5"}, "allocation": "exact"}
        ),
        "channel",
    ),
    "windowed": (
        {
            "contract": lambda c: events_column("event_no", "INT", {})["contract"](c),
            "simulation": lambda d: d["extensions"][NAMESPACE]["emits"]["vehicle_change"].update(
                {
                    "rules": [
                        {
                            "language": "flux-expr/2",
                            "id": "event_no",
                            "derive": "event_no",
                            "expr": "ROW_NUMBER() OVER (PARTITION BY vehicle ORDER BY event_id)",
                        }
                    ]
                }
            ),
        },
        "event_no",
    ),
    "no events": (
        {"simulation": lambda d: d["extensions"][NAMESPACE].pop("events")},
        "no events emit",
    ),
}


@pytest.mark.parametrize("name", list(PLAN_REFUSALS))
def test_plan_refuses_what_a_clone_would_refuse_of_an_events_emit(
    tmp_path: Path, name: str
) -> None:
    edits, wanted = PLAN_REFUSALS[name]
    target = prepare(tmp_path, name=name.replace(" ", "-"), **edits)
    refused = plan_outcome(target, tmp_path / "state")
    assert not refused.success and refused.error_code == "FLX-3403", refused.stderr
    assert wanted in refused.stderr
    if name != "no events":
        assert "vehicle_change" in refused.stderr


def test_the_driver_and_plan_call_one_check() -> None:
    assert run_module.check_continuation is check_continuation


def _plan_stub(**held: Any) -> Any:
    column = SimpleNamespace(
        column=SimpleNamespace(name="c"),
        statistics=SimpleNamespace(allocation=None),
        format=None,
    )
    return SimpleNamespace(columns=[column], rules=None, plugin=None, **held)


def test_a_plugin_column_of_an_events_emit_is_refused_naming_it() -> None:
    plan = _plan_stub()
    plan.plugin = SimpleNamespace(names=("risk_score",))
    with pytest.raises(FluxError) as refused:
        check_events_plan("vehicle_change", plan)
    assert refused.value.code.code == "FLX-3403"
    assert "vehicle_change" in str(refused.value) and "risk_score" in str(refused.value)


@pytest.mark.parametrize("held", ["within", "duration", "period"])
def test_a_rule_that_reads_the_window_end_is_refused_naming_its_column(held: str) -> None:
    rule = SimpleNamespace(
        id="r", column="seen_on", windowed=False, within=None, duration=None, period=None
    )
    setattr(rule, held, object())
    plan = _plan_stub()
    plan.rules = SimpleNamespace(rules=(rule,), windowed=False)
    with pytest.raises(FluxError) as refused:
        check_events_plan("vehicle_change", plan)
    assert refused.value.code.code == "FLX-3403"
    assert "vehicle_change" in str(refused.value) and "seen_on" in str(refused.value)
    assert "timeBounds.end" in str(refused.value)


def test_histories_that_end_at_different_instants_are_refused() -> None:
    check_same_horizon("sim", {5})
    with pytest.raises(FluxError) as refused:
        check_same_horizon("sim", {5, 6})
    assert refused.value.code.code == "FLX-3403" and "one G" in str(refused.value)


def test_a_history_on_a_hidden_emit_is_refused_by_name_and_never_a_key_error(
    tmp_path: Path,
) -> None:
    target = prepare(
        tmp_path,
        name="hidden",
        simulation=lambda d: d["extensions"][NAMESPACE]["emits"]["vehicle_version"].update(
            {"hidden": True}
        ),
    )
    refused = plan_outcome(target, tmp_path / "state")
    assert not refused.success and refused.error_code == "FLX-3403", refused.stderr
    assert "vehicle_version" in refused.stderr and "hidden" in refused.stderr


def test_an_emit_with_no_plan_is_refused_by_name_and_never_an_assertion() -> None:
    with pytest.raises(FluxError) as refused:
        key_rule_of("vehicle_version", SimpleNamespace(plan=None, resolved=None))  # type: ignore[arg-type]
    assert refused.value.code.code == "FLX-3403" and "vehicle_version" in str(refused.value)


# -- the events emit's key, in the plan's line ------------------------------------------------------


@pytest.mark.parametrize("kind", ["STRING", "UUID"])
def test_plan_prints_the_room_of_the_events_emit_key(tmp_path: Path, kind: str) -> None:
    target = prepare(tmp_path, name=kind.lower(), **events_key_type(kind))
    planned = plan_outcome(target, tmp_path / "state")
    assert planned.success, planned.stderr
    line = planned.stdout.splitlines()[-2]
    # The history's INT key has room to 2**63 - 1; the line is about the events emit's identifier.
    assert "key room vehicle_change " in line and "quintillion" not in line
    space = 16**IDENTIFIER_DEFAULT_LENGTH if kind == "STRING" else 2**122
    assert f"key room vehicle_change {_room_text(space - 1)} rows" in line


def _second_events_emit(name: str) -> Dict[str, Any]:
    """A copy of the events emit under *name*: in the contract, the emits and the events list."""

    def contract(document: Dict[str, Any]) -> None:
        for item in list(document["exposes"]):
            if item["exposeId"] == "vehicle_change":
                document["exposes"].append({**copy.deepcopy(item), "exposeId": name})

    def simulation(document: Dict[str, Any]) -> None:
        flux = document["extensions"][NAMESPACE]
        flux["emits"][name] = copy.deepcopy(flux["emits"]["vehicle_change"])
        for entry in list(flux["events"]):
            if entry["emit"] == "vehicle_change":
                flux["events"].append({**copy.deepcopy(entry), "emit": name})
        document["spec"]["emits"].append(
            {
                **copy.deepcopy(
                    next(e for e in document["spec"]["emits"] if e["exposeId"] == "vehicle_change")
                ),
                "exposeId": name,
            }
        )

    return {"contract": contract, "simulation": simulation}


def test_plan_refuses_two_streams_equal_once_case_is_folded_naming_both(tmp_path: Path) -> None:
    target = prepare(tmp_path, name="fold", **_second_events_emit("Vehicle_Change"))
    refused = plan_outcome(target, tmp_path / "state")
    assert not refused.success and refused.error_code == "FLX-3403", refused.stderr
    assert "vehicle_change" in refused.stderr and "Vehicle_Change" in refused.stderr
    assert "case" in refused.stderr
