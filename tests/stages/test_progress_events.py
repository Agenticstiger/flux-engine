# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Progress events: their order, their shape, and that they change nothing a run writes."""

from __future__ import annotations

import ast
import asyncio
import contextvars
import json
import re
import threading
from pathlib import Path
from typing import Any, Dict, List, Mapping

import pytest
from jsonschema import Draft202012Validator

import flux_engine
from flux_engine import engine
from flux_engine.core.errors import FluxError
from flux_engine.result_format import (
    PROGRESS_EVENT_VERSION,
    progress_event_schema,
    progress_event_schema_id,
)
from flux_engine.stages import progress
from flux_engine.stages.apply import apply
from flux_engine.stages.pipeline import PlannedRowsAboveCeiling
from flux_engine.stages.plan import plan
from flux_engine.stages.replay import replay
from flux_engine.stages.run import run
from flux_engine.stages.timings import span
from tests.stages.test_counts_run import bundle_with

pytestmark = pytest.mark.integration

_KEYS = {
    "specversion",
    "id",
    "source",
    "type",
    "time",
    "datacontenttype",
    "sequence",
    "subject",
    "data",
}
_DATA_KEYS = {
    "flux.stage.started": {"stage"},
    "flux.phase.finished": {"stage", "phase", "seconds", "port"},
    "flux.stage.finished": {"stage", "outcome", "seconds", "code"},
    "flux.port.emitted": {"stage", "port", "rows"},
}


class _Collector:
    def __init__(self) -> None:
        self.events: List[Dict[str, Any]] = []

    def __call__(self, event: Mapping[str, Any]) -> None:
        self.events.append(json.loads(json.dumps(event)))

    def shape(self) -> List[str]:
        return [
            f"{event['type'].rsplit('.', 1)[1]}:{event['data']['stage']}"
            for event in self.events
            if event["type"] != "flux.phase.finished"
        ]


def _checked(events: List[Dict[str, Any]], source: str) -> None:
    validator = Draft202012Validator(progress_event_schema())
    assert events
    for position, event in enumerate(events, start=1):
        validator.validate(event)
        assert set(event) <= _KEYS
        assert set(event["data"]) <= _DATA_KEYS[event["type"]]
        assert event["sequence"] == str(position)
        assert event["source"] == f"fluxsim/{source}"
    assert len({event["id"] for event in events}) == len(events)


#: The two fields of a run's files that hold the wall-clock time it was made at, whatever events
#: are asked for: the ``generated_at`` of a plan and the ``eventTime`` of each lineage line.
_CLOCKS = {
    "plan.json": re.compile(rb'("generated_at": ")[^"]*(")'),
    "lineage.ndjson": re.compile(rb'("eventTime": ")[^"]*(")'),
}


def _files(root: Path) -> Dict[str, bytes]:
    """Every file under *root*, byte for byte, but for the two wall-clock fields."""
    found: Dict[str, bytes] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            data = path.read_bytes()
            clock = _CLOCKS.get(path.name)
            if clock is not None:
                data = clock.sub(rb"\1<time>\2", data)
            found[path.relative_to(root).as_posix()] = data
    return found


def test_the_schema_is_the_one_describe_names() -> None:
    from flux_engine.describe import self_describe

    schema = progress_event_schema()
    Draft202012Validator.check_schema(schema)
    assert schema["$id"] == progress_event_schema_id()
    assert self_describe()["progress_events"] == {
        "version": PROGRESS_EVENT_VERSION,
        "schema": schema["$id"],
    }


def test_a_plan_reports_its_start_its_phases_its_ports_and_its_end(
    bundle_dir: Path, state_dir: Path
) -> None:
    seen = _Collector()
    result = plan(bundle_dir, state_dir=state_dir, on_event=seen)
    assert result.success
    _checked(seen.events, "plan")
    assert seen.shape() == ["started:plan", "emitted:plan", "finished:plan"]
    phases = [e["data"]["phase"] for e in seen.events if e["type"] == "flux.phase.finished"]
    assert phases[:3] == ["load", "compile", "simulate"]
    ports = [e["data"] for e in seen.events if e["type"] == "flux.port.emitted"]
    assert ports and all(port["rows"] > 0 for port in ports)
    assert seen.events[-1]["data"]["outcome"] == "succeeded"
    assert "code" not in seen.events[-1]["data"]


def test_an_apply_reports_its_start_its_phases_and_its_end(
    bundle_dir: Path, state_dir: Path
) -> None:
    planned = plan(bundle_dir, state_dir=state_dir)
    seen = _Collector()
    result = apply(
        bundle_dir, run_id=planned.artifacts["run_id"], state_dir=state_dir, on_event=seen
    )
    assert result.success
    _checked(seen.events, "apply")
    assert seen.shape() == ["started:apply", "finished:apply"]
    assert any(e["data"].get("phase") == "commit" for e in seen.events)


def test_a_run_reports_its_plan_and_its_apply_under_its_own_source(
    bundle_dir: Path, state_dir: Path
) -> None:
    seen = _Collector()
    assert run(bundle_dir, state_dir=state_dir, on_event=seen).success
    _checked(seen.events, "run")
    assert seen.shape() == [
        "started:run",
        "started:plan",
        "emitted:plan",
        "finished:plan",
        "started:apply",
        "finished:apply",
        "finished:run",
    ]
    assert {e["subject"] for e in seen.events if "subject" in e} == {"sim-payment-recovery"}


def test_a_replay_reports_the_apply_it_makes(bundle_dir: Path, state_dir: Path) -> None:
    done = run(bundle_dir, state_dir=state_dir)
    seen = _Collector()
    result = replay(
        bundle_dir,
        run_id=done.artifacts["plan"]["run_id"],
        assert_digest=done.artifacts["apply"]["run_digest"],
        state_dir=state_dir,
        on_event=seen,
    )
    assert result.success
    _checked(seen.events, "replay")
    assert seen.shape() == [
        "started:replay",
        "started:apply",
        "emitted:apply",
        "finished:apply",
        "finished:replay",
    ]


def test_a_failed_stage_reports_its_code_and_nothing_else(tmp_path: Path) -> None:
    seen = _Collector()
    result = plan(tmp_path / "missing", state_dir=tmp_path / "s", on_event=seen)
    assert not result.success
    _checked(seen.events, "plan")
    final = seen.events[-1]["data"]
    assert final["outcome"] == "failed"
    assert final["code"] == result.error_code
    assert str(tmp_path) not in json.dumps(seen.events)


def test_no_event_carries_a_path_a_message_or_an_input_count(
    bundle_dir: Path, state_dir: Path
) -> None:
    seen = _Collector()
    assert run(bundle_dir, state_dir=state_dir, on_event=seen).success
    text = json.dumps(seen.events)
    assert str(bundle_dir) not in text and str(state_dir) not in text
    for event in seen.events:
        assert set(event["data"]) <= _DATA_KEYS[event["type"]]
        if event["type"] != "flux.port.emitted":
            assert "rows" not in event["data"]


@pytest.mark.parametrize("stage", ["plan", "run"])
def test_a_callback_that_raises_stops_the_stage_and_is_not_called_again(
    bundle_dir: Path, state_dir: Path, stage: str
) -> None:
    calls: List[str] = []

    def refuse(event: Mapping[str, Any]) -> None:
        calls.append(event["type"])
        if event["type"] == "flux.phase.finished":
            raise RuntimeError("the reader went away")

    stages = {"plan": plan, "run": run}
    with pytest.raises(RuntimeError, match="the reader went away"):
        stages[stage](bundle_dir, state_dir=state_dir, on_event=refuse)
    assert calls.count("flux.phase.finished") == 1


def test_the_facade_turns_a_raising_callback_into_a_failed_result(
    bundle_dir: Path, state_dir: Path
) -> None:
    def refuse(event: Mapping[str, Any]) -> None:
        raise RuntimeError("no")

    result = asyncio.run(engine.plan(bundle_dir, state_dir=state_dir, on_event=refuse))
    assert not result.success
    assert "RuntimeError" in result.stderr


def test_the_facade_passes_the_callback_to_every_stage(bundle_dir: Path, state_dir: Path) -> None:
    seen = _Collector()
    result = asyncio.run(engine.run(bundle_dir, state_dir=state_dir, on_event=seen))
    assert result.success
    _checked(seen.events, "run")


@pytest.mark.parametrize("jobs", [1, 4])
def test_events_change_no_byte_a_run_writes(bundle_dir: Path, tmp_path: Path, jobs: int) -> None:
    plain, listened = tmp_path / "plain", tmp_path / "listened"
    assert run(bundle_dir, state_dir=plain, jobs=jobs).success
    seen = _Collector()
    assert run(bundle_dir, state_dir=listened, jobs=jobs, on_event=seen).success
    assert seen.events
    assert _files(plain) == _files(listened)
    assert any(name.endswith("plan.json") for name in _files(plain))


def _closed_sink(events: List[Dict[str, Any]], then: Any = None) -> Any:
    def sink(event: Mapping[str, Any]) -> None:
        events.append(json.loads(json.dumps(event)))
        if then is not None:
            then(event)

    return sink


def test_a_stage_called_from_a_callback_reports_to_its_own_sink(
    bundle_dir: Path, tmp_path: Path
) -> None:
    outer: List[Dict[str, Any]] = []
    inner = _Collector()
    done = [False]

    def nested(event: Mapping[str, Any]) -> None:
        if not done[0]:
            done[0] = True
            assert plan(bundle_dir, state_dir=tmp_path / "inner", on_event=inner).success

    assert plan(
        bundle_dir, state_dir=tmp_path / "outer", on_event=_closed_sink(outer, nested)
    ).success
    _checked(inner.events, "plan")
    _checked(outer, "plan")
    assert inner.shape() == ["started:plan", "emitted:plan", "finished:plan"]
    assert outer[-1]["type"] == "flux.stage.finished"


def test_a_stage_that_runs_after_its_caller_ended_does_not_inherit_its_sink(
    bundle_dir: Path, tmp_path: Path
) -> None:
    """Work scheduled from a callback copies the stage thread's context: the stage's sink is not its."""
    outer: List[Dict[str, Any]] = []
    held: List[contextvars.Context] = []

    def keep(event: Mapping[str, Any]) -> None:
        if not held:
            held.append(contextvars.copy_context())

    planned = plan(bundle_dir, state_dir=tmp_path / "s", on_event=_closed_sink(outer, keep))
    assert planned.success
    count = len(outer)
    inner = _Collector()
    again = held[0].run(
        apply,
        bundle_dir,
        run_id=planned.artifacts["run_id"],
        state_dir=tmp_path / "s",
        on_event=inner,
    )
    assert again.success
    _checked(inner.events, "apply")
    assert inner.shape() == ["started:apply", "finished:apply"]
    assert len(outer) == count
    silent = held[0].run(plan, bundle_dir, state_dir=tmp_path / "s2")
    assert silent.success and len(outer) == count


def test_a_sink_that_fails_on_the_finished_event_does_not_replace_the_stage_error(
    bundle_dir: Path, tmp_path: Path
) -> None:
    def refuse(event: Mapping[str, Any]) -> None:
        if event["type"] == "flux.stage.finished":
            raise BrokenPipeError(32, "reader gone")

    with pytest.raises(PlannedRowsAboveCeiling):
        run(bundle_dir, state_dir=tmp_path / "s", most_rows=1, on_event=refuse)


def test_a_sink_that_fails_on_the_finished_event_of_a_stage_that_succeeded_is_heard(
    bundle_dir: Path, tmp_path: Path
) -> None:
    def refuse(event: Mapping[str, Any]) -> None:
        if event["type"] == "flux.stage.finished":
            raise BrokenPipeError(32, "reader gone")

    with pytest.raises(BrokenPipeError):
        plan(bundle_dir, state_dir=tmp_path / "s", on_event=refuse)
    assert list((tmp_path / "s" / "runs").glob("*/plan.json"))  # the files are committed by then


def test_a_refusal_before_the_work_is_still_a_started_and_a_finished_event(
    bundle_dir: Path, tmp_path: Path
) -> None:
    for kwargs in (
        {"sink_options": {"a": "b"}},
        {"sink": "csv:out", "shard": (1, 2)},
        {"sink": "no-such-sink:out"},
    ):
        seen = _Collector()
        result = apply(
            bundle_dir, run_id="x", state_dir=tmp_path / "s", on_event=seen, **kwargs  # type: ignore[arg-type]
        )
        assert not result.success
        _checked(seen.events, "apply")
        assert seen.shape() == ["started:apply", "finished:apply"]
        assert seen.events[-1]["data"]["outcome"] == "failed"


def _span_names() -> List[ast.expr]:
    """The first argument of every call to ``span`` or ``lap`` in the engine."""
    root = Path(flux_engine.__file__).parent
    found: List[ast.expr] = []
    for path in sorted(root.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and node.args):
                continue
            function = node.func
            name = function.id if isinstance(function, ast.Name) else getattr(function, "attr", "")
            if name in {"span", "lap"} and path.name not in {"timings.py", "progress.py"}:
                found.append(node.args[0])
    return found


def test_every_span_and_lap_name_is_a_phase_the_schema_lists() -> None:
    schema = progress_event_schema()
    listed = schema["$defs"]["phaseFinished"]["properties"]["data"]["properties"]["phase"]["enum"]
    assert listed == list(progress.PHASES)
    names = _span_names()
    assert len(names) > 15
    for argument in names:
        if isinstance(argument, ast.Constant):
            assert argument.value == "start" or argument.value in progress.PHASES, argument.value
            continue
        # An f-string is the port's ``emit <id>`` or ``frame <id>``: the id goes in ``port``.
        assert isinstance(argument, ast.JoinedStr), ast.dump(argument)
        head, *rest = argument.values
        assert isinstance(head, ast.Constant) and head.value in {"emit ", "frame "}
        assert len(rest) == 1 and isinstance(rest[0], ast.FormattedValue)
        assert head.value.strip() in progress.PHASES


def test_a_port_phase_names_the_port_apart_and_every_event_fits_the_schema(
    bundle_dir: Path, state_dir: Path
) -> None:
    seen = _Collector()
    assert plan(bundle_dir, state_dir=state_dir, on_event=seen).success
    _checked(seen.events, "plan")
    ported = [e["data"] for e in seen.events if e["data"].get("phase") in {"emit", "frame"}]
    assert ported and all(data["port"] for data in ported)
    assert all("port" not in e["data"] for e in seen.events if e["data"].get("phase") == "load")


def test_a_port_id_longer_than_a_phase_may_be_still_validates() -> None:
    long_id = "p" * 400
    seen: List[Dict[str, Any]] = []
    with progress.emitting(_closed_sink(seen), "plan"):
        progress.phase_span("emit " + long_id, 0.1)
    Draft202012Validator(progress_event_schema()).validate(seen[1])
    assert seen[1]["data"]["phase"] == "emit" and seen[1]["data"]["port"] == long_id


def test_the_phase_events_are_the_same_with_timings_off_and_on(
    bundle_dir: Path, tmp_path: Path
) -> None:
    names = []
    for label, timings in (("off", False), ("on", True)):
        seen = _Collector()
        assert plan(bundle_dir, state_dir=tmp_path / label, timings=timings, on_event=seen).success
        _checked(seen.events, "plan")
        names.append(
            [
                (e["data"]["phase"], e["data"].get("port"))
                for e in seen.events
                if e["type"] == "flux.phase.finished"
            ]
        )
    assert names[0] == names[1] and names[0]


def test_the_probe_of_a_scaled_refusal_reports_each_phase_once(tmp_path: Path) -> None:
    target = bundle_with(tmp_path, "both", account_minimum=5)
    seen = _Collector()
    result = plan(target, state_dir=tmp_path / "s", kernel="0.2.0", scale=2, on_event=seen)
    assert not result.success
    phases = [e["data"]["phase"] for e in seen.events if e["type"] == "flux.phase.finished"]
    assert len(phases) == len(set(phases))
    assert seen.events[-1]["type"] == "flux.stage.finished"
    assert seen.events[-1]["data"]["code"] == result.error_code


def test_a_sink_is_not_asked_during_the_probe_and_still_hears_the_end(tmp_path: Path) -> None:
    target = bundle_with(tmp_path, "both", account_minimum=5)
    seen: List[Dict[str, Any]] = []

    def refuse(event: Mapping[str, Any]) -> None:
        if event["type"] == "flux.phase.finished" and any(
            e["data"].get("phase") == event["data"]["phase"] for e in seen
        ):  # a phase the sink has heard: only a probe that runs the stage again reports it
            raise FluxError(progress.FLX_3421, "a line could not be written")
        seen.append(dict(event))

    plan(target, state_dir=tmp_path / "s", kernel="0.2.0", scale=2, on_event=refuse)
    assert seen[-1]["type"] == "flux.stage.finished"


def test_a_sink_that_raises_flx_3421_on_a_reported_event_surfaces_it(tmp_path: Path) -> None:
    target = bundle_with(tmp_path, "both", account_minimum=5)

    def refuse(event: Mapping[str, Any]) -> None:
        if event["type"] == "flux.phase.finished" and event["data"]["phase"] == "simulate":
            raise FluxError(progress.FLX_3421, "a line could not be written")

    result = plan(target, state_dir=tmp_path / "s", kernel="0.2.0", scale=2, on_event=refuse)
    assert result.error_code == "FLX-3421"


def test_an_apply_and_a_replay_carry_the_simulation_once_the_recorded_plan_is_read(
    bundle_dir: Path, state_dir: Path
) -> None:
    done = run(bundle_dir, state_dir=state_dir)
    run_id = done.artifacts["plan"]["run_id"]
    applied = _Collector()
    assert apply(bundle_dir, run_id=run_id, state_dir=state_dir, on_event=applied).success
    replayed = _Collector()
    assert replay(
        bundle_dir,
        run_id=run_id,
        assert_digest=done.artifacts["apply"]["run_digest"],
        state_dir=state_dir,
        on_event=replayed,
    ).success
    for seen in (applied, replayed):
        assert seen.events[0].get("subject") is None
        assert seen.events[-1]["subject"] == "sim-payment-recovery"
        carrying = [e for e in seen.events if e["type"] == "flux.phase.finished"]
        assert carrying and all(e["subject"] == "sim-payment-recovery" for e in carrying)


def test_a_call_that_names_the_simulation_carries_it_from_the_first_event(
    bundle_dir: Path, state_dir: Path
) -> None:
    seen = _Collector()
    assert plan(
        bundle_dir, state_dir=state_dir, simulation_id="sim-payment-recovery", on_event=seen
    ).success
    assert all(e["subject"] == "sim-payment-recovery" for e in seen.events)


def test_a_stage_on_another_thread_with_no_sink_does_not_share_the_running_stage_emitter(
    bundle_dir: Path, tmp_path: Path
) -> None:
    """A copied context carries the emitter to a host-scheduled stage; that stage is not part of it."""
    planned = plan(bundle_dir, state_dir=tmp_path / "s")
    assert planned.success
    run_id = planned.artifacts["run_id"]
    seen: List[Dict[str, Any]] = []
    other: List[Any] = []

    def apply_elsewhere() -> None:
        other.append(apply(bundle_dir, run_id=run_id, state_dir=tmp_path / "s"))

    with progress.emitting(_closed_sink(seen), "plan"):
        held = contextvars.copy_context()
        worker = threading.Thread(target=held.run, args=(apply_elsewhere,))
        worker.start()
        worker.join()
        progress.phase_span("load", 0.1)
    assert other and other[0].success
    assert [event["data"]["stage"] for event in seen] == ["plan", "plan", "plan"]
    assert [event["sequence"] for event in seen] == ["1", "2", "3"]


def test_a_stage_a_sink_runs_with_no_sink_of_its_own_emits_nothing_into_the_outer_log(
    bundle_dir: Path, tmp_path: Path
) -> None:
    outer: List[Dict[str, Any]] = []
    ran: List[Any] = []

    def nested(event: Mapping[str, Any]) -> None:
        if not ran:
            ran.append(plan(bundle_dir, state_dir=tmp_path / "inner"))

    assert plan(
        bundle_dir, state_dir=tmp_path / "outer", on_event=_closed_sink(outer, nested)
    ).success
    assert ran and ran[0].success
    _checked(outer, "plan")
    assert {event["data"]["stage"] for event in outer} == {"plan"}
    assert [event["type"] for event in outer].count("flux.stage.started") == 1


def test_a_sink_that_fails_on_a_phase_does_not_replace_the_error_the_stage_is_raising() -> None:
    def refuse(event: Mapping[str, Any]) -> None:
        if event["type"] == "flux.phase.finished":
            raise BrokenPipeError(32, "reader gone")

    with pytest.raises(KeyError):
        with progress.emitting(refuse, "plan"):
            with span("simulate"):
                raise KeyError("the stage's own failure")


def test_a_sink_that_fails_on_a_phase_of_a_span_that_succeeded_is_heard() -> None:
    def refuse(event: Mapping[str, Any]) -> None:
        if event["type"] == "flux.phase.finished":
            raise BrokenPipeError(32, "reader gone")

    with pytest.raises(BrokenPipeError):
        with progress.emitting(refuse, "plan"):
            with span("simulate"):
                pass


def test_a_sink_error_kept_back_while_unwinding_is_heard_when_the_stage_goes_on_to_succeed() -> (
    None
):
    def refuse(event: Mapping[str, Any]) -> None:
        if event["type"] == "flux.phase.finished":
            raise BrokenPipeError(32, "reader gone")

    with pytest.raises(BrokenPipeError):
        with progress.emitting(refuse, "plan"):
            try:
                with span("simulate"):
                    raise KeyError("caught by the stage, which then goes on")
            except KeyError:
                pass


def _phase_event(phase: str, **extra: Any) -> Dict[str, Any]:
    return {
        "specversion": "1.0",
        "id": "00000000-0000-4000-8000-000000000000",
        "source": "fluxsim/plan",
        "type": "flux.phase.finished",
        "time": "2026-01-01T00:00:00.000Z",
        "datacontenttype": "application/json",
        "sequence": "1",
        "data": {"stage": "plan", "phase": phase, "seconds": 0.1, **extra},
    }


@pytest.mark.parametrize("phase", ["emit", "frame"])
def test_the_schema_requires_a_port_on_a_port_phase(phase: str) -> None:
    validator = Draft202012Validator(progress_event_schema())
    validator.validate(_phase_event(phase, port="orders"))
    assert not validator.is_valid(_phase_event(phase))


@pytest.mark.parametrize("phase", ["load", "simulate", "commit"])
def test_the_schema_forbids_a_port_on_any_other_phase(phase: str) -> None:
    validator = Draft202012Validator(progress_event_schema())
    validator.validate(_phase_event(phase))
    assert not validator.is_valid(_phase_event(phase, port="orders"))
