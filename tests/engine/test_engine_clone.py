# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The clone callables of the engine facade (ADR 0045 section 1).

One ``async def`` per verb over the facade's own boundary: the bundle or clone directory
positional, everything else by keyword, a soft ``timeout``, a ``StageResult`` that ``envelope``
accepts. A clone that runs on is never run inside a call.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterator, List

import pytest

from flux_engine import engine
from flux_engine.api import CloneControlResult, CloneTick, CloneView
from flux_engine.api.stages import StageResult
from flux_engine.clone import control as control_mod
from flux_engine.clone import stages as stages_module
from flux_engine.clone.control import ControlChannel, LiveRecord, read_live
from flux_engine.clone.directory import CloneDirectory
from flux_engine.result_format import envelope
from tests.clone._recorded import Recorded, build

pytestmark = pytest.mark.integration

TICK = "PT2S"
VERBS = ("try", "up", "status", "pause", "resume", "speed", "stop")


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Recorded:
    return build(tmp_path_factory.mktemp("recorded"))


def _run(call: Any) -> StageResult:
    return asyncio.run(call)


@pytest.fixture
def clone(recorded: Recorded, tmp_path: Path) -> Path:
    """A clone of three ticks, with its run and its state kept in *tmp_path*."""
    result = _run(
        engine.clone_up(
            recorded.bundle,
            ticks=3,
            tick=TICK,
            clone_dir=tmp_path / "clone",
            state_dir=tmp_path / "state",
        )
    )
    assert result.success, result.stderr
    return tmp_path / "clone"


# -- shape ------------------------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize("verb", VERBS)
def test_every_clone_verb_is_a_coroutine_with_a_soft_timeout(verb: str) -> None:
    function = getattr(engine, f"clone_{verb}")
    assert asyncio.iscoroutinefunction(function)
    parameters = inspect.signature(function).parameters
    assert parameters["timeout"].kind is inspect.Parameter.KEYWORD_ONLY
    assert parameters["timeout"].default is None
    first = next(iter(parameters.values()))
    assert first.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
    assert [p.name for p in parameters.values() if p.default is p.empty][1:] in ([], ["pace"])


@pytest.mark.unit
def test_clone_up_keeps_the_keywords_of_its_first_release() -> None:
    names = list(inspect.signature(engine.clone_up).parameters)
    assert names[:10] == [
        "bundle",
        "ticks",
        "until",
        "clone_dir",
        "tick",
        "pace",
        "behind",
        "detach",
        "state_dir",
        "timeout",
    ]
    assert names[10:] == ["profile", "scale"]


@pytest.mark.unit
def test_importing_the_facade_loads_no_clone_code() -> None:
    import subprocess

    code = (
        "import sys, flux_engine.engine; "
        "print(any(m.startswith('flux_engine.clone') for m in sys.modules))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"


# -- try --------------------------------------------------------------------------------------------


def test_clone_try_returns_the_demo_world_tick_by_tick_and_envelope_takes_it() -> None:
    result = _run(engine.clone_try(ticks=2, rows=1))
    assert result.success and result.stage == "clone-try"
    ticks = result.artifacts["ticks"]
    assert len(ticks) == 2 and all(isinstance(item, CloneTick) for item in ticks)
    document = envelope(result)
    json.dumps(document)
    assert document["artifacts"]["world"] == "demo"
    assert [item["tick"] for item in document["artifacts"]["ticks"]] == [1, 2]


@pytest.mark.unit
def test_clone_try_refuses_a_bad_count_as_a_usage_error() -> None:
    result = _run(engine.clone_try(ticks=0))
    assert not result.success and result.exit_code == 2
    assert envelope(result)["error"]["message"].startswith("clone:")


# -- up ---------------------------------------------------------------------------------------------


@pytest.mark.unit
def test_clone_up_never_runs_a_clone_that_runs_on_inside_a_call(tmp_path: Path) -> None:
    result = _run(engine.clone_up(tmp_path, clone_dir=tmp_path / "c"))
    assert result.exit_code == 2 and "never run inside a call" in result.stderr
    assert not (tmp_path / "c").exists() and not (tmp_path / ".flux").exists()


@pytest.mark.unit
@pytest.mark.parametrize(
    "options",
    [
        {"ticks": 2, "until": "2030-01-01"},
        {"ticks": 2, "pace": "sideways"},
        {"ticks": 2, "tick": "P1M"},
        {"ticks": 2, "behind": "never"},
        {"until": "not a date"},
    ],
)
def test_clone_up_refuses_bad_arguments_before_any_run(
    tmp_path: Path, options: dict[str, Any]
) -> None:
    result = _run(engine.clone_up(tmp_path, state_dir=tmp_path / "state", **options))
    assert result.exit_code == 2
    assert not (tmp_path / "state").exists()


def test_clone_up_with_ticks_runs_the_genesis_and_a_clone_of_it(
    recorded: Recorded, tmp_path: Path
) -> None:
    from flux_engine.clone import start_clone

    result = _run(
        engine.clone_up(
            recorded.bundle,
            ticks=3,
            tick=TICK,
            clone_dir=tmp_path / "clone",
            state_dir=tmp_path / "state",
        )
    )
    assert result.success and result.stage == "clone-up"
    assert result.artifacts["stopped"] == "ticks" and result.artifacts["tick"] == 3
    assert "scale" not in result.artifacts
    by_hand = start_clone(
        recorded.bundle,
        run_id=recorded.run_id,
        state_dir=recorded.state,
        clone_dir=tmp_path / "by-hand",
        tick_ms=2000,
        ticks=3,
    )
    assert result.artifacts["head"] == by_hand.head
    assert result.artifacts["runId"] == recorded.run_id
    json.dumps(envelope(result))


def test_clone_up_names_its_directory_under_the_state_directory(
    recorded: Recorded, tmp_path: Path
) -> None:
    result = _run(engine.clone_up(recorded.bundle, ticks=1, state_dir=tmp_path / "state"))
    assert result.success
    assert Path(result.artifacts["cloneDir"]).parent == tmp_path / "state" / "clones"


def test_a_second_clone_up_into_the_same_directory_is_refused(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    again = _run(
        engine.clone_up(recorded.bundle, ticks=1, clone_dir=clone, state_dir=tmp_path / "state")
    )
    assert again.exit_code == 1 and again.error_code == "FLX-3408"


@pytest.mark.unit
def test_detach_is_refused_by_name_while_the_command_it_runs_is_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stages_module, "_up_command_available", lambda: False)
    spawned: List[Any] = []
    monkeypatch.setattr(
        stages_module, "_spawn_clone_up", lambda argv, stderr=None: spawned.append(argv)
    )
    result = _run(engine.clone_up(tmp_path, detach=True, pace="x60", clone_dir=tmp_path / "c"))
    assert result.exit_code == 2 and "fluxsim clone up" in result.stderr
    assert spawned == []


class _Child:
    pid = 4242

    def __init__(self, exit_code: Any = None) -> None:
        self.exit_code = exit_code

    def poll(self) -> Any:
        return self.exit_code


@pytest.mark.unit
def test_detach_starts_a_child_with_a_list_of_arguments_and_waits_for_its_first_acknowledgement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stages_module, "_up_command_available", lambda: True)
    monkeypatch.setattr(stages_module, "_fluxsim", lambda: "/bin/fluxsim")
    seen: List[Any] = []
    target = tmp_path / "c"

    def spawn(argv: Any, stderr: Any = None) -> Any:
        seen.append(argv)
        target.mkdir()
        control_mod._write_owner_only(
            target / "live.json",
            LiveRecord(0, None, "running", "max", "0.000", 0, "ab" * 8, _Child.pid).to_bytes(),
        )
        return _Child()

    monkeypatch.setattr(stages_module, "_spawn_clone_up", spawn)
    result = _run(
        engine.clone_up(
            tmp_path,
            detach=True,
            clone_dir=target,
            pace="x60",
            tick="PT6H",
            state_dir=tmp_path / "s",
        )
    )
    assert result.success and result.artifacts["detached"] is True
    (argv,) = seen
    assert isinstance(argv, list) and all(isinstance(item, str) for item in argv)
    assert argv[:3] == ["/bin/fluxsim", "clone", "up"]
    assert "--pace=x60" in argv and "--tick=PT6H" in argv
    assert f"--clone-dir={target}" in argv and f"--state-dir={tmp_path / 's'}" in argv
    # The bundle comes after `--`, so a name that looks like a flag is a path.
    assert argv[-2:] == ["--", str(tmp_path)] and argv.count("--") == 1
    assert all(item != str(tmp_path) for item in argv[: argv.index("--")])


@pytest.mark.unit
@pytest.mark.parametrize(
    "stop, expected",
    [
        ({"until": "2026-02-01T00:00:00Z"}, "--until=2026-02-01T00:00:00Z"),
        ({"ticks": 5}, "--ticks=5"),
    ],
)
def test_detach_gives_every_flag_its_value_in_the_one_argument(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stop: Any, expected: str
) -> None:
    monkeypatch.setattr(stages_module, "_up_command_available", lambda: True)
    monkeypatch.setattr(stages_module, "_fluxsim", lambda: "/bin/fluxsim")
    seen: List[Any] = []
    target = tmp_path / "c"

    def spawn(argv: Any, stderr: Any = None) -> Any:
        seen.append(argv)
        target.mkdir()
        control_mod._write_owner_only(
            target / "live.json",
            LiveRecord(0, None, "running", "max", "0.000", 0, "ab" * 8, _Child.pid).to_bytes(),
        )
        return _Child()

    monkeypatch.setattr(stages_module, "_spawn_clone_up", spawn)
    result = _run(
        engine.clone_up(
            None,
            detach=True,
            clone_dir=target,
            pace="x60",
            tick="PT6H",
            state_dir=tmp_path / "s",
            **stop,
        )
    )
    assert result.success, result.stderr
    (argv,) = seen
    assert expected in argv and "--pace=x60" in argv and "--tick=PT6H" in argv
    assert f"--clone-dir={target}" in argv and f"--state-dir={tmp_path / 's'}" in argv
    flags = [item for item in argv if item.startswith("--")]
    assert flags and all("=" in item for item in flags)


@pytest.mark.unit
def test_detach_says_so_when_the_child_ends_before_it_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stages_module, "_up_command_available", lambda: True)
    monkeypatch.setattr(stages_module, "_fluxsim", lambda: "/bin/fluxsim")
    monkeypatch.setattr(
        stages_module, "_spawn_clone_up", lambda argv, stderr=None: _Child(exit_code=2)
    )
    result = _run(engine.clone_up(tmp_path, detach=True, pace="x60", clone_dir=tmp_path / "c"))
    assert result.exit_code == 1 and "exit code 2" in result.stderr


@pytest.mark.unit
def test_the_spawn_is_never_a_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    calls: List[Any] = []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: calls.append((a, k)))
    stages_module._spawn_clone_up(["fluxsim", "clone", "up"])
    ((args, kwargs),) = calls
    assert args[0] == ["fluxsim", "clone", "up"] and not kwargs.get("shell")
    assert kwargs["start_new_session"] is True


# -- status -----------------------------------------------------------------------------------------


def test_clone_status_returns_a_view_with_the_badge_from_the_one_function(clone: Path) -> None:
    result = _run(engine.clone_status(clone))
    assert result.success and result.stage == "clone-status"
    view = result.artifacts["view"]
    assert isinstance(view, CloneView)
    assert (view.tick, view.state, view.pace, view.lag_ms) == (3, "stopped", None, None)
    assert view.badge.text == "declared numbers only" and view.badge.receipt_digest is None
    assert view.checkpoints[0] == 0 and view.rows and view.g_ms >= 0 and view.tick_ms == 2000
    document = envelope(result)
    assert document["artifacts"]["view"]["badge"]["text"] == "declared numbers only"
    assert document["artifacts"]["view"]["rows"] == {row.stream: row.rows for row in view.rows}


def test_clone_status_reads_running_and_paused_from_the_lock_and_the_writers_report(
    clone: Path,
) -> None:
    with CloneDirectory.open(clone, writer=True):
        control_mod._write_owner_only(
            clone / "live.json",
            LiveRecord(0, None, "running", "x60", "2.500", 40, "ab" * 8, os.getpid()).to_bytes(),
        )
        running = _run(engine.clone_status(clone)).artifacts["view"]
        control_mod._write_owner_only(
            clone / "live.json",
            LiveRecord(1, "tui", "paused", "x60", "0.000", 0, "ab" * 8, os.getpid()).to_bytes(),
        )
        paused = _run(engine.clone_status(clone)).artifacts["view"]
        # A probe while a writer holds the clone never takes its lock.
        assert (running.state, running.pace, running.ticks_per_second, running.lag_ms) == (
            "running",
            "x60",
            "2.500",
            40,
        )
        assert paused.state == "paused"
    # Once the process is gone the lock says stopped, whatever live.json still says.
    stopped = _run(engine.clone_status(clone)).artifacts["view"]
    assert stopped.state == "stopped" and stopped.pace is None


def test_clone_status_of_a_directory_that_is_not_a_clone_is_a_failed_result(
    tmp_path: Path,
) -> None:
    result = _run(engine.clone_status(tmp_path))
    assert not result.success and result.error_code == "FLX-3408"


# -- steering ---------------------------------------------------------------------------------------


@pytest.fixture
def writer(clone: Path) -> Iterator[Callable[[], List[Any]]]:
    """A process stand-in: holds the clone's lock and acknowledges each request it reads."""
    stop = threading.Event()
    seen: List[Any] = []
    held = CloneDirectory.open(clone, writer=True)
    channel = ControlChannel(clone)
    channel.publish(state="running", pace="max", ticks_per_second="0.000", lag_ms=0)
    state = {"name": "running", "pace": "max"}

    def serve() -> None:
        while not stop.is_set():
            request = channel.poll()
            if request is not None:
                seen.append(request)
                if request.state:
                    state["name"] = {"run": "running", "pause": "paused", "stop": "stopped"}[
                        request.state
                    ]
                state["pace"] = request.pace or state["pace"]
                channel.acknowledge(
                    request,
                    state=state["name"],
                    pace=state["pace"],
                    ticks_per_second="0.000",
                    lag_ms=0,
                )
            stop.wait(0.01)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield lambda: seen
    finally:
        stop.set()
        thread.join()
        held.close()


@pytest.mark.parametrize(
    ("call", "now"),
    [
        (lambda c: engine.clone_pause(c), "paused"),
        (lambda c: engine.clone_resume(c), "running"),
        (lambda c: engine.clone_speed(c, pace="x4"), "running"),
        (lambda c: engine.clone_stop(c), "stopped"),
    ],
    ids=["pause", "resume", "speed", "stop"],
)
def test_each_control_callable_writes_one_request_and_reports_the_acknowledgement(
    clone: Path, writer: Callable[[], List[Any]], call: Callable[[Path], Any], now: str
) -> None:
    result = _run(call(clone))
    assert result.success, result.stderr
    control = result.artifacts["control"]
    assert isinstance(control, CloneControlResult)
    assert control.acknowledged and control.state_now == now and control.surface == "api"
    assert [(item.sequence, item.surface) for item in writer()] == [(1, "api")]
    json.dumps(envelope(result))


def test_a_request_the_writer_does_not_acknowledge_is_written_and_reported_as_not_acknowledged(
    clone: Path,
) -> None:
    with CloneDirectory.open(clone, writer=True):
        result = _run(engine.clone_pause(clone, wait=0.05, surface="mcp"))
    assert result.exit_code == 1 and not result.success
    control = result.artifacts["control"]
    assert (control.sequence, control.surface, control.acknowledged) == (1, "mcp", False)
    assert "did not acknowledge" in result.stderr
    assert envelope(result)["artifacts"]["control"]["acknowledged"] is False


@pytest.mark.parametrize("verb", ["pause", "stop"])
def test_a_control_verb_on_a_clone_nobody_runs_is_a_usage_error(clone: Path, verb: str) -> None:
    result = _run(getattr(engine, f"clone_{verb}")(clone))
    assert result.exit_code == 2 and "not running" in result.stderr
    assert read_live(clone) is None or not (clone / "control.json").exists()


def test_clone_speed_refuses_a_pace_it_cannot_read(clone: Path) -> None:
    with CloneDirectory.open(clone, writer=True):
        result = _run(engine.clone_speed(clone, pace="sideways"))
    assert result.exit_code == 2 and not (clone / "control.json").exists()


def test_resume_of_a_running_clone_only_asks_it_to_run_on(
    clone: Path, writer: Callable[[], List[Any]]
) -> None:
    refused = _run(engine.clone_resume(clone, ticks=2))
    assert refused.exit_code == 2 and "is running" in refused.stderr
    assert writer() == []
    assert _run(engine.clone_resume(clone)).success


def test_resume_of_a_clone_nobody_runs_steps_it_from_its_checkpoint(
    clone: Path, recorded: Recorded, tmp_path: Path
) -> None:
    none = _run(engine.clone_resume(clone))
    assert none.exit_code == 2 and "ticks or until" in none.stderr
    more = _run(engine.clone_resume(clone, ticks=2))
    assert more.success and more.artifacts["tick"] == 5 and more.artifacts["stopped"] == "ticks"
    whole = _run(
        engine.clone_up(
            recorded.bundle,
            ticks=5,
            tick=TICK,
            clone_dir=tmp_path / "whole",
            state_dir=tmp_path / "state2",
        )
    )
    assert whole.artifacts["head"] == more.artifacts["head"]


def test_the_soft_timeout_still_raises_for_a_clone_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import time

    def slow(*_args: object, **_kwargs: object) -> StageResult:
        time.sleep(0.5)
        return StageResult(stage="clone-status", exit_code=0)

    monkeypatch.setattr(stages_module, "status_stage", slow)

    async def go() -> None:
        with pytest.raises(asyncio.TimeoutError):
            await engine.clone_status(tmp_path, timeout=0.01)

    asyncio.run(go())


# -- detach, for real ---------------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="the control file is POSIX only")
def test_detach_starts_a_real_fluxsim_clone_up_on_the_demo_world_and_stop_ends_it(
    tmp_path: Path,
) -> None:
    from flux_engine.clone.control import liveness
    from flux_engine.clone.demo import save_demo

    library = tmp_path / "library"
    save_demo(library)
    target = tmp_path / "clone"
    started = _run(
        engine.clone_up(
            library,
            detach=True,
            clone_dir=target,
            state_dir=tmp_path / "state",
            tick="PT1H",
            pace="x3600",
        )
    )
    try:
        assert started.success, started.stderr
        assert started.artifacts["detached"] is True and read_live(target) is not None
        assert liveness(target) in ("running", "paused")
        stopped = _run(engine.clone_stop(target))
        assert stopped.success and stopped.artifacts["control"].state_now == "stopped"
    finally:
        import os
        import signal

        pid = started.artifacts.get("pid")
        if pid is not None and liveness(target) != "stopped":
            os.kill(pid, signal.SIGKILL)
    deadline = time.monotonic() + 30
    while liveness(target) != "stopped" and time.monotonic() < deadline:
        time.sleep(0.05)
    assert liveness(target) == "stopped"


# -- a detached start --------------------------------------------------------------------------------


@pytest.mark.unit
def test_a_fluxsim_that_is_not_beside_the_python_is_never_found_on_the_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    beside, elsewhere = tmp_path / "bin", tmp_path / "other"
    beside.mkdir()
    elsewhere.mkdir()
    planted = elsewhere / "fluxsim"
    planted.write_text("#!/bin/sh\nexit 0\n", "utf-8")
    planted.chmod(0o755)
    monkeypatch.setenv("PATH", str(elsewhere))
    monkeypatch.setattr(sys, "executable", str(beside / "python"))
    with pytest.raises(stages_module.CloneUsageError, match="not beside the Python"):
        stages_module._fluxsim()
    (beside / "fluxsim").write_text("#!/bin/sh\nexit 0\n", "utf-8")
    (beside / "fluxsim").chmod(0o755)
    assert stages_module._fluxsim() == str(beside / "fluxsim")


@pytest.mark.unit
def test_detach_refuses_a_clone_directory_that_holds_anything_before_it_spawns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stages_module, "_up_command_available", lambda: True)
    monkeypatch.setattr(stages_module, "_fluxsim", lambda: "/bin/fluxsim")
    spawned: List[Any] = []
    monkeypatch.setattr(
        stages_module, "_spawn_clone_up", lambda argv, stderr=None: spawned.append(argv)
    )
    target = tmp_path / "c"
    target.mkdir()
    (target / "live.json").write_text("left by an earlier writer", "utf-8")
    result = _run(engine.clone_up(tmp_path, detach=True, pace="x60", clone_dir=target))
    assert result.exit_code == 1 and result.error_code == "FLX-3408"
    assert "not empty" in result.stderr and spawned == []


@pytest.mark.unit
def test_detach_takes_only_an_acknowledgement_from_the_child_it_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stages_module, "_up_command_available", lambda: True)
    monkeypatch.setattr(stages_module, "_fluxsim", lambda: "/bin/fluxsim")
    target = tmp_path / "c"

    def spawn(argv: Any, stderr: Any = None) -> Any:
        target.mkdir()
        # A live file of another process, from before the spawn: not this child's acknowledgement.
        control_mod._write_owner_only(
            target / "live.json",
            LiveRecord(0, None, "running", "max", "0.000", 0, "cd" * 8, 1111).to_bytes(),
        )
        os.utime(target / "live.json", (1_000_000, 1_000_000))
        return _Child(exit_code=3)

    monkeypatch.setattr(stages_module, "_spawn_clone_up", spawn)
    result = _run(engine.clone_up(tmp_path, detach=True, pace="x60", clone_dir=target))
    assert result.exit_code == 1 and "exit code 3" in result.stderr


@pytest.mark.unit
def test_detach_quotes_the_end_of_a_child_that_ended_before_it_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stages_module, "_up_command_available", lambda: True)
    monkeypatch.setattr(stages_module, "_fluxsim", lambda: "/bin/fluxsim")

    def spawn(argv: Any, stderr: Any = None) -> Any:
        stderr.write(b"x" * 20_000 + b"\nclone: the bundle is not a bundle\x1b[31m\n")
        stderr.flush()
        return _Child(exit_code=2)

    monkeypatch.setattr(stages_module, "_spawn_clone_up", spawn)
    result = _run(engine.clone_up(tmp_path, detach=True, pace="x60", clone_dir=tmp_path / "c"))
    assert result.exit_code == 1 and "exit code 2" in result.stderr
    assert "the bundle is not a bundle" in result.stderr
    assert len(result.stderr) < 1500 and "\x1b" not in result.stderr


# -- a wait is a bounded, finite, positive number -----------------------------------------------------


@pytest.mark.parametrize("wait", [0, -1, float("nan"), float("inf"), 601, 1e9, True, "5"])
@pytest.mark.parametrize("verb", ["pause", "stop", "resume"])
def test_a_wait_that_is_not_finite_above_0_and_at_most_600_is_a_usage_error(
    clone: Path, verb: str, wait: Any
) -> None:
    result = _run(getattr(engine, f"clone_{verb}")(clone, wait=wait))
    assert result.exit_code == 2 and "wait" in result.stderr
    assert not (clone / "control.json").exists()


def test_a_wait_of_600_is_the_longest_that_is_taken(clone: Path) -> None:
    # Not a running clone, so it is refused for that, which is after the wait is accepted.
    result = _run(engine.clone_pause(clone, wait=600))
    assert result.exit_code == 2 and "not running" in result.stderr


# -- up: the built-in world, a profile, a directory that is new ---------------------------------------


def test_a_clone_up_into_a_directory_that_holds_anything_refuses_before_the_genesis_run(
    recorded: Recorded, tmp_path: Path
) -> None:
    target = tmp_path / "c"
    target.mkdir()
    (target / "x").write_text("1", "utf-8")
    result = _run(
        engine.clone_up(recorded.bundle, ticks=1, clone_dir=target, state_dir=tmp_path / "state")
    )
    assert result.exit_code == 1 and result.error_code == "FLX-3408"
    assert not (tmp_path / "state").exists()


def test_a_clone_up_with_no_bundle_is_the_built_in_demo_world(tmp_path: Path) -> None:
    from flux_engine.clone.demo.sample import try_clone

    result = _run(
        engine.clone_up(None, ticks=10, clone_dir=tmp_path / "c", state_dir=tmp_path / "state")
    )
    assert result.success, result.stderr
    assert result.artifacts["head"] == try_clone(None, ticks=10, rows=0).head
    assert (tmp_path / "state" / "demo-world" / "simulation.flux.yml").is_file()
    # The demo is where `resume` reads it again, and a second clone of it reuses it.
    more = _run(engine.clone_resume(tmp_path / "c", ticks=2))
    assert more.success and more.artifacts["tick"] == 12
    again = _run(
        engine.clone_up(None, ticks=1, clone_dir=tmp_path / "d", state_dir=tmp_path / "state")
    )
    assert again.success


def test_a_clone_up_of_a_directory_that_is_not_the_demo_is_refused_not_overwritten(
    tmp_path: Path,
) -> None:
    where = tmp_path / "state" / "demo-world"
    where.mkdir(parents=True)
    (where / "simulation.flux.yml").write_text("mine", "utf-8")
    result = _run(
        engine.clone_up(None, ticks=1, clone_dir=tmp_path / "c", state_dir=tmp_path / "state")
    )
    assert result.exit_code == 2 and "not the demo world" in result.stderr
    assert (where / "simulation.flux.yml").read_text("utf-8") == "mine"


# -- one JSON form: the facade's envelope is what the command line prints ------------------------------


def _printed(argv: List[str], capsys: pytest.CaptureFixture[str]) -> Any:
    from flux_engine.cli import main

    capsys.readouterr()
    assert main(argv) == 0
    return json.loads(capsys.readouterr().out)


def test_the_envelope_of_a_status_is_what_the_command_line_prints(
    clone: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    result = _run(engine.clone_status(clone))
    printed = _printed(["clone", "status", str(clone), "--json"], capsys)
    assert json.loads(json.dumps(envelope(result), sort_keys=True)) == printed
    artifacts = printed["artifacts"]
    assert artifacts["lastRequest"] is None and artifacts["state"] == "stopped"
    assert artifacts["view"]["cloneId"] == artifacts["cloneId"]
    assert artifacts["view"]["tickMs"] == artifacts["tickMs"] and "tick_ms" not in artifacts["view"]


def test_the_envelope_of_a_try_is_what_the_command_line_prints(
    capsys: pytest.CaptureFixture[str],
) -> None:
    result = _run(engine.clone_try(ticks=3))
    printed = _printed(["clone", "try", "--ticks", "3", "--json"], capsys)
    assert json.loads(json.dumps(envelope(result), sort_keys=True)) == printed
    first = printed["artifacts"]["ticks"][0]
    assert list(first) == sorted(["tick", "from", "to", "counts", "sample"])
    assert isinstance(first["counts"], dict) and isinstance(first["sample"], dict)


def test_a_control_result_is_one_camel_case_document(
    clone: Path, writer: Callable[[], List[Any]]
) -> None:
    result = _run(engine.clone_pause(clone))
    assert envelope(result)["artifacts"]["control"] == {
        "sequence": 1,
        "surface": "api",
        "acknowledged": True,
        "state": "pause",
        "pace": None,
        "stateNow": "paused",
        "paceNow": "max",
    }


def test_the_status_of_a_clone_that_was_steered_names_the_last_request(
    clone: Path, writer: Callable[[], List[Any]]
) -> None:
    assert _run(engine.clone_speed(clone, pace="x4", surface="mcp")).success
    document = envelope(_run(engine.clone_status(clone)))["artifacts"]
    assert document["lastRequest"] == {"sequence": 1, "surface": "mcp"}
    assert document["state"] == "running" and document["pace"] == "x4"


@pytest.mark.unit
def test_detach_passes_the_profile_and_names_the_bundle_after_the_dashes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stages_module, "_up_command_available", lambda: True)
    monkeypatch.setattr(stages_module, "_fluxsim", lambda: "/bin/fluxsim")
    seen: List[Any] = []
    target = tmp_path / "c"

    def spawn(argv: Any, stderr: Any = None) -> Any:
        seen.append(argv)
        target.mkdir()
        control_mod._write_owner_only(
            target / "live.json",
            LiveRecord(0, None, "running", "max", "0.000", 0, "ab" * 8, _Child.pid).to_bytes(),
        )
        return _Child()

    monkeypatch.setattr(stages_module, "_spawn_clone_up", spawn)
    result = _run(
        engine.clone_up(
            tmp_path,
            detach=True,
            pace="x60",
            clone_dir=target,
            profile="p.json",
            state_dir=tmp_path / "state",
        )
    )
    assert result.success, result.stderr
    (argv,) = seen
    assert "--profile=p.json" in argv and argv[-2:] == ["--", str(tmp_path)]


# -- refusals that come before the genesis run -----------------------------------------------------------


@pytest.mark.unit
def test_a_detached_up_with_no_stop_and_pace_max_is_refused_before_it_spawns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stages_module, "_up_command_available", lambda: True)
    monkeypatch.setattr(stages_module, "_fluxsim", lambda: "/bin/fluxsim")
    spawned: List[Any] = []
    monkeypatch.setattr(
        stages_module, "_spawn_clone_up", lambda argv, stderr=None: spawned.append(argv)
    )
    result = _run(engine.clone_up(None, detach=True, clone_dir=tmp_path / "c", state_dir=tmp_path))
    assert result.exit_code == 2 and spawned == []
    assert "--pace x3600" in result.stderr and "--ticks N" in result.stderr


@pytest.mark.unit
def test_an_up_that_would_run_on_at_pace_max_is_refused_before_the_genesis_run(
    tmp_path: Path,
) -> None:
    result = stages_module.up_stage(
        None, clone_dir=tmp_path / "c", state_dir=tmp_path / "state", foreground=True
    )
    assert result.exit_code == 2 and "--pace x3600" in result.stderr
    assert not (tmp_path / "state").exists()


@pytest.mark.unit
def test_an_up_with_a_pace_and_no_stop_is_not_refused_for_its_stop(tmp_path: Path) -> None:
    import threading

    stop = threading.Event()
    stop.set()
    # Never gets as far as a run: a state directory that is a file refuses at the genesis.
    (tmp_path / "state").write_text("a file", "utf-8")
    result = stages_module.up_stage(
        None, pace="x3600", clone_dir=tmp_path / "c", state_dir=tmp_path / "state", foreground=True
    )
    assert "--pace x3600" not in result.stderr


@pytest.mark.unit
def test_clone_try_passes_the_profile_to_the_try(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.clone.demo import sample

    seen: List[Any] = []

    def fake(bundle: Any, **options: Any) -> Any:
        seen.append((bundle, options))
        raise sample.CloneUsageError("stop here")  # type: ignore[attr-defined]

    monkeypatch.setattr(sample, "try_clone", fake)
    result = _run(engine.clone_try(tmp_path, ticks=1, profile="p.json"))
    assert result.exit_code == 2
    ((bundle, options),) = seen
    assert options["profile"] == "p.json"


@pytest.mark.unit
def test_clone_try_refuses_a_profile_for_the_demo_world() -> None:
    result = _run(engine.clone_try(None, ticks=1, profile="p.json"))
    assert result.exit_code == 2 and "demo world" in result.stderr


def test_an_up_into_a_directory_another_user_owns_refuses_before_the_genesis_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "theirs"
    target.mkdir()
    monkeypatch.setattr(os, "geteuid", lambda: target.stat().st_uid + 1)
    result = _run(engine.clone_up(None, ticks=1, clone_dir=target, state_dir=tmp_path / "state"))
    assert result.exit_code == 1 and result.error_code == "FLX-3408"
    assert "not owned by you" in result.stderr
    assert not (tmp_path / "state").exists()


def test_an_up_takes_an_empty_directory_with_group_write_and_makes_it_owner_only(
    tmp_path: Path,
) -> None:
    import stat

    target = tmp_path / "shared"
    target.mkdir()
    target.chmod(0o775)
    result = _run(engine.clone_up(None, ticks=1, clone_dir=target, state_dir=tmp_path / "state"))
    assert result.success, result.stderr
    assert stat.S_IMODE(target.stat().st_mode) == 0o700


@pytest.mark.unit
def test_an_until_at_or_before_the_demo_worlds_g_is_refused_before_the_genesis_run(
    tmp_path: Path,
) -> None:
    result = _run(
        engine.clone_up(
            None, until="2025-06-01", clone_dir=tmp_path / "c", state_dir=tmp_path / "state"
        )
    )
    assert result.exit_code == 2 and "at or before G" in result.stderr
    assert not (tmp_path / "state").exists()


@pytest.mark.unit
def test_the_demo_worlds_g_is_the_one_a_run_of_it_has() -> None:
    from flux_engine.clone.demo import DEMO_G_MS
    from flux_engine.clone.demo.sample import try_clone
    from flux_engine.clone.run import parse_instant

    assert try_clone(None, ticks=1, rows=0).g == "2025-12-31T00:00:00Z"
    assert DEMO_G_MS == parse_instant("2025-12-31")


@pytest.mark.unit
def test_a_profile_with_no_bundle_is_refused_before_the_genesis_run(tmp_path: Path) -> None:
    result = _run(
        engine.clone_up(
            None, ticks=1, profile="p.json", clone_dir=tmp_path / "c", state_dir=tmp_path / "state"
        )
    )
    assert result.exit_code == 2 and "demo world" in result.stderr
    assert not (tmp_path / "state").exists()


@pytest.mark.unit
def test_a_demo_world_that_cannot_be_written_is_a_usage_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.clone import demo
    from flux_engine.starter import ScaffoldError

    def refuse(directory: Any) -> Any:
        raise ScaffoldError(f"cannot use {directory}: Permission denied")

    monkeypatch.setattr(demo, "save_demo", refuse)
    result = _run(
        engine.clone_up(None, ticks=1, clone_dir=tmp_path / "c", state_dir=tmp_path / "s")
    )
    assert result.exit_code == 2 and "Permission denied" in result.stderr


@pytest.mark.unit
def test_a_demo_world_another_process_wrote_first_is_used_not_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.clone import demo

    original = demo.save_demo
    state = tmp_path / "state"
    raced: List[bool] = []

    def racing(directory: Any) -> Any:
        if not raced:
            raced.append(True)
            original(state / "demo-world")  # the other process finishes first
        return original(directory)

    monkeypatch.setattr(demo, "save_demo", racing)
    assert stages_module._demo_bundle(state) == state / "demo-world"
    assert sorted(os.listdir(state)) == ["demo-world"]


@pytest.mark.unit
def test_two_calls_that_write_the_demo_world_at_once_both_get_it(tmp_path: Path) -> None:
    state = tmp_path / "state"
    barrier = threading.Barrier(2)
    found: List[Any] = []

    def call() -> None:
        barrier.wait()
        try:
            found.append(stages_module._demo_bundle(state))
        except Exception as error:  # noqa: BLE001 - the test reports what went wrong
            found.append(error)

    threads = [threading.Thread(target=call) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert found == [state / "demo-world", state / "demo-world"]
    assert sorted(os.listdir(state)) == ["demo-world"]


def test_an_up_names_its_default_directory_from_the_simulation(
    recorded: Recorded, tmp_path: Path
) -> None:
    result = _run(engine.clone_up(recorded.bundle, ticks=1, state_dir=tmp_path / "state"))
    assert result.success
    assert Path(result.artifacts["cloneDir"]) == tmp_path / "state" / "clones" / "Fleet"


@pytest.mark.unit
def test_a_simulation_name_that_is_not_a_path_part_is_made_one(tmp_path: Path) -> None:
    (tmp_path / "simulation.flux.yml").write_text(
        "kind: Simulation\nid: s\nname: 'A/B  c'\n", "utf-8"
    )
    (tmp_path / "other.flux.yml").write_text("kind: World\nid: w\nname: nope\n", "utf-8")
    assert stages_module._name_of(tmp_path) == "A-B-c"


@pytest.mark.unit
def test_a_long_simulation_name_gives_a_short_directory_name(tmp_path: Path) -> None:
    (tmp_path / "simulation.flux.yml").write_text(
        "kind: Simulation\nid: s\nname: '" + "x" * 300 + "'\n", "utf-8"
    )
    assert stages_module._name_of(tmp_path) == "x" * 64


@pytest.mark.unit
def test_a_bundle_with_no_simulation_name_is_named_after_its_directory(tmp_path: Path) -> None:
    where = tmp_path / "my bundle"
    where.mkdir()
    assert stages_module._name_of(where) == "my-bundle"


@pytest.mark.unit
def test_a_detach_quote_of_the_childs_end_is_plain_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stages_module, "_up_command_available", lambda: True)
    monkeypatch.setattr(stages_module, "_fluxsim", lambda: "/bin/fluxsim")

    def spawn(argv: Any, stderr: Any = None) -> Any:
        stderr.write(b"first line\nclone: the second line\n")
        stderr.flush()
        return _Child(exit_code=2)

    monkeypatch.setattr(stages_module, "_spawn_clone_up", spawn)
    result = _run(
        engine.clone_up(None, detach=True, pace="x60", clone_dir=tmp_path / "c", state_dir=tmp_path)
    )
    assert "\n  first line\n  clone: the second line" in result.stderr
    assert "\\n" not in result.stderr and "'" not in result.stderr


@pytest.mark.unit
def test_detach_takes_the_acknowledgement_of_a_descendant_of_the_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stages_module, "_up_command_available", lambda: True)
    monkeypatch.setattr(stages_module, "_fluxsim", lambda: "/bin/fluxsim")
    target = tmp_path / "c"

    def spawn(argv: Any, stderr: Any = None) -> Any:
        target.mkdir()
        # The console script ran Python as a process of its own: another pid, started after the spawn.
        control_mod._write_owner_only(
            target / "live.json",
            LiveRecord(0, None, "running", "x60", "0.000", 0, "ab" * 8, 9999).to_bytes(),
        )
        return _Child()

    monkeypatch.setattr(stages_module, "_spawn_clone_up", spawn)
    result = _run(
        engine.clone_up(None, detach=True, pace="x60", clone_dir=target, state_dir=tmp_path)
    )
    assert result.success, result.stderr


@pytest.mark.unit
def test_detach_waits_as_long_as_a_wait_may_be_and_no_longer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.clone.control import MAX_WAIT_SECONDS

    assert stages_module._DETACH_WAIT_SECONDS == MAX_WAIT_SECONDS


@pytest.mark.unit
def test_a_ticks_sample_and_its_rows_are_read_only_views_and_its_counts_a_tuple() -> None:
    from types import MappingProxyType

    result = _run(engine.clone_try(ticks=2, rows=1))
    first = result.artifacts["ticks"][0]
    assert isinstance(first.counts, tuple) and isinstance(first.sample, MappingProxyType)
    rows = next(iter(first.sample.values()))
    assert isinstance(rows, tuple) and isinstance(rows[0], MappingProxyType)
    with pytest.raises(TypeError):
        first.sample["x"] = ()  # type: ignore[index]
    with pytest.raises(TypeError):
        rows[0]["x"] = 1  # type: ignore[index]
    document = envelope(result)["artifacts"]["ticks"][0]
    assert isinstance(document["sample"], dict)
    assert all(isinstance(row, dict) for held in document["sample"].values() for row in held)


# -- export, fork and gc ----------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize("verb", ("export", "fork", "gc"))
def test_export_fork_and_gc_are_coroutines_with_a_soft_timeout(verb: str) -> None:
    function = getattr(engine, f"clone_{verb}")
    assert asyncio.iscoroutinefunction(function)
    timeout = inspect.signature(function).parameters["timeout"]
    assert timeout.kind is inspect.Parameter.KEYWORD_ONLY and timeout.default is None


def test_clone_export_writes_a_run_and_names_it_in_its_artifacts(
    clone: Path, tmp_path: Path
) -> None:
    result = _run(engine.clone_export(clone, to=tmp_path / "out", state_dir=tmp_path / "state"))
    assert result.success, result.stderr
    assert result.stage == "clone-export"
    artifacts = result.artifacts
    assert artifacts["through"] == 3
    assert Path(artifacts["runDir"]) == tmp_path / "out" / "runs" / artifacts["runId"]
    assert envelope(result)["artifacts"]["runId"] == artifacts["runId"]


def test_clone_export_refuses_a_target_that_exists_as_a_failed_result(
    clone: Path, tmp_path: Path
) -> None:
    first = _run(engine.clone_export(clone, to=tmp_path / "out", state_dir=tmp_path / "state"))
    assert first.success, first.stderr
    again = _run(engine.clone_export(clone, to=tmp_path / "out", state_dir=tmp_path / "state"))
    assert again.exit_code == 1 and not again.success
    outside = _run(
        engine.clone_export(clone, to=tmp_path / "x", through=9, state_dir=tmp_path / "state")
    )
    assert outside.exit_code == 2


def test_clone_fork_makes_a_clone_that_resumes(clone: Path, tmp_path: Path) -> None:
    result = _run(
        engine.clone_fork(
            clone,
            clone_dir_new=tmp_path / "fork",
            at=2,
            ttl="PT6H",
            state_dir=tmp_path / "state",
        )
    )
    assert result.success, result.stderr
    assert result.stage == "clone-fork"
    assert result.artifacts["tick"] == 2 and result.artifacts["expires"] is not None
    resumed = _run(engine.clone_resume(tmp_path / "fork", ticks=1))
    assert resumed.success, resumed.stderr
    bad = _run(engine.clone_fork(clone, clone_dir_new=tmp_path / "other", ttl="P1M"))
    assert bad.exit_code == 2


def test_clone_gc_lists_a_fork_that_has_not_expired_and_refuses_a_missing_path(
    clone: Path, tmp_path: Path
) -> None:
    folder = tmp_path / "forks"
    folder.mkdir()
    made = _run(
        engine.clone_fork(
            clone, clone_dir_new=folder / "a", ttl="P30D", state_dir=tmp_path / "state"
        )
    )
    assert made.success, made.stderr
    result = _run(engine.clone_gc([folder], dry_run=True))
    assert result.success, result.stderr
    assert result.stage == "clone-gc"
    assert result.artifacts["dryRun"] is True and result.artifacts["removed"] == []
    assert [Path(e["path"]).name for e in result.artifacts["notExpired"]] == ["a"]
    missing = _run(engine.clone_gc([tmp_path / "nowhere"]))
    assert missing.exit_code == 2


def test_clone_up_sizes_the_genesis_run_it_makes(recorded: Recorded, tmp_path: Path) -> None:
    result = _run(
        engine.clone_up(
            recorded.bundle,
            ticks=1,
            tick=TICK,
            clone_dir=tmp_path / "clone",
            state_dir=tmp_path / "state",
            scale="2",
        )
    )
    assert result.success, result.stderr
    plan = json.loads(
        (tmp_path / "state" / "runs" / str(result.artifacts["runId"]) / "plan.json").read_text()
    )
    assert plan["scale"] == "2"
    assert result.artifacts["scale"] == "2"
    assert result.artifacts["runId"] != recorded.run_id


@pytest.mark.unit
@pytest.mark.parametrize("scale", ["0", "-1", "nan", "1e3", "2x", "1000001", True, [2]])
def test_clone_up_refuses_a_scale_that_is_no_size_before_any_run(
    recorded: Recorded, tmp_path: Path, scale: Any
) -> None:
    result = _run(
        engine.clone_up(
            recorded.bundle,
            ticks=1,
            clone_dir=tmp_path / "clone",
            state_dir=tmp_path / "state",
            scale=scale,
        )
    )
    assert result.exit_code != 0 and result.error_code == "FLX-3405"
    assert not (tmp_path / "state").exists() and not (tmp_path / "clone").exists()


@pytest.mark.unit
def test_a_detached_start_hands_its_scale_to_the_child_as_the_plan_records_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stages_module, "_up_command_available", lambda: True)
    monkeypatch.setattr(stages_module, "_fluxsim", lambda: "/bin/fluxsim")
    seen: List[Any] = []
    target = tmp_path / "c"

    def spawn(argv: Any, stderr: Any = None) -> Any:
        seen.append(argv)
        target.mkdir()
        control_mod._write_owner_only(
            target / "live.json",
            LiveRecord(0, None, "running", "max", "0.000", 0, "ab" * 8, _Child.pid).to_bytes(),
        )
        return _Child()

    monkeypatch.setattr(stages_module, "_spawn_clone_up", spawn)
    result = _run(
        engine.clone_up(
            tmp_path,
            detach=True,
            clone_dir=target,
            pace="x60",
            state_dir=tmp_path / "s",
            scale=2.50,
        )
    )
    assert result.success
    assert "--scale=2.5" in seen[0]


@pytest.mark.unit
def test_a_detached_start_with_no_scale_passes_none_to_the_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stages_module, "_fluxsim", lambda: "/bin/fluxsim")
    request = stages_module._UpRequest(
        tmp_path,
        None,
        None,
        tmp_path / "c",
        None,
        "x60",
        None,
        True,
        tmp_path / "s",
        None,
        None,
        False,
    )
    plan = stages_module._check_up(request)
    assert plan.scale is None
    assert not any(
        part.startswith("--scale") for part in stages_module._detached_argv(request, plan)
    )
