# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The clone verbs as stages: each a function of its arguments returning a ``StageResult``.

The engine facade (:mod:`flux_engine.engine`) runs these off the event loop, and every surface goes
through the facade (ADR 0045 section 1), so this is the one place a clone is tried, started, read
or steered on a surface's behalf. The work is the clone package's: :mod:`flux_engine.clone.run`
steps a clone, :mod:`flux_engine.clone.control` steers a running one, :mod:`flux_engine.clone.badge`
makes the badge, :mod:`flux_engine.clone.demo` holds the built-in world.

A stage's ``stage`` name is ``clone-<verb>``, as the command line's results are named. A bad
argument is exit code 2, as it is on the command line; a refusal the engine catalogues carries its
``FLX`` code. A clone that runs on outlives a call (a call's thread cannot be cancelled and takes no
signal), so ``up`` runs to a stop condition inside a call or, detached, as a child process.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Union

from flux_engine.api.clone import (
    CloneReach,
    CloneTick,
    CloneView,
    StreamRows,
)
from flux_engine.api.stages import StageResult, failure_result
from flux_engine.clone.run import CloneError, CloneUsageError
from flux_engine.core.errors import FluxError

__all__ = [
    "Reading",
    "control_stage",
    "reading_of",
    "resume_stage",
    "status_stage",
    "try_stage",
    "up_stage",
    "view_of",
]

#: Where ``up`` keeps the run it makes the genesis of, when it is not told another.
_DEFAULT_STATE = ".flux"
#: How long a detached start waits for its clone's first acknowledgement.
_DETACH_WAIT_SECONDS = 120.0
_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def _guarded(stage: str, work: Callable[[], StageResult]) -> StageResult:
    """*work*'s result; a bad argument is exit code 2 and a refusal is the failed result of *stage*."""
    from flux_engine.clone.ticks import TickError

    try:
        return work()
    except (CloneUsageError, TickError) as error:
        return StageResult(stage=stage, exit_code=2, stderr=f"clone: {error}")
    except FluxError as error:
        return failure_result(stage, error)
    except CloneError as error:
        return StageResult(stage=stage, exit_code=1, stderr=f"clone: {error}")


# -- try ------------------------------------------------------------------------------------------


def try_stage(
    bundle: Union[str, Path, None] = None,
    *,
    ticks: int = 10,
    rows: int = 3,
    tick: Optional[str] = None,
) -> StageResult:
    """``clone try``: *ticks* ticks of *bundle* (the built-in demo world when ``None``), then gone."""

    def work() -> StageResult:
        from flux_engine.clone.demo.sample import try_clone
        from flux_engine.clone.ticks import parse_tick

        report = try_clone(bundle, ticks=ticks, rows=rows, tick_ms=parse_tick(tick))
        document = report.as_document()
        document["ticks"] = tuple(
            CloneTick(
                tick=item.tick,
                start=item.start,
                end=item.end,
                counts=tuple(StreamRows(name, count) for name, count in item.counts.items()),
                sample={
                    name: tuple(dict(row) for row in held) for name, held in item.sample.items()
                },
            )
            for item in report.ticks
        )
        return StageResult(stage="clone-try", exit_code=0, _artifacts=document)

    return _guarded("clone-try", work)


# -- status ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Reading:
    """One reading of a clone: the directory's status, the view built from it, the last request.

    :attr:`request` is the writer's last acknowledgement, kept even when no process runs the clone
    (it says who asked last); it is ``None`` when no request was ever acknowledged.
    """

    held: Any
    view: CloneView
    request: Optional[Any]


def reading_of(clone_dir: Union[str, Path]) -> Reading:
    """One reading of the clone in *clone_dir*: its directory, its writer's lock and its badge.

    The state is told by the directory's writer lock alone. The pace, rate and lag are the
    writer's last acknowledgement, and are ``None`` for a clone nobody runs.
    """
    from flux_engine.clone.badge import badge_for
    from flux_engine.clone.control import liveness, read_live
    from flux_engine.clone.directory import CloneDirectory
    from flux_engine.clone.run import clone_status

    held = clone_status(clone_dir)
    state = liveness(clone_dir)
    recorded = read_live(clone_dir)
    live = None if state == "stopped" else recorded
    with CloneDirectory.open(clone_dir) as directory:
        badge = badge_for(directory)
    reach = held.reach
    view = CloneView(
        clone_id=held.clone_id,
        tick=held.tick,
        head=held.head,
        g_ms=held.g_ms,
        tick_ms=held.tick_ms,
        reach=(
            None
            if reach is None
            else CloneReach(
                until=str(reach["until"]), emit=str(reach["emit"]), column=str(reach["column"])
            )
        ),
        rows=tuple(StreamRows(name, held.rows[name]) for name in held.streams),
        checkpoints=tuple(held.checkpoints),
        state=state,
        badge=badge,
        pace=None if live is None else live.pace,
        ticks_per_second=None if live is None else live.ticks_per_second,
        lag_ms=None if live is None else live.lag_ms,
    )
    request = recorded if recorded is not None and recorded.sequence > 0 else None
    return Reading(held=held, view=view, request=request)


def view_of(clone_dir: Union[str, Path]) -> CloneView:
    """One reading of the clone in *clone_dir* as a :class:`~flux_engine.api.clone.CloneView`."""
    return reading_of(clone_dir).view


def status_stage(clone_dir: Union[str, Path]) -> StageResult:
    """``clone status``: one reading of a clone, as a :class:`~flux_engine.api.clone.CloneView`."""
    return _guarded(
        "clone-status",
        lambda: StageResult(
            stage="clone-status", exit_code=0, _artifacts={"view": view_of(clone_dir)}
        ),
    )


# -- control --------------------------------------------------------------------------------------

_ASKS: Dict[str, Dict[str, Optional[str]]] = {
    "pause": {"state": "pause"},
    "resume": {"state": "run"},
    "stop": {"state": "stop"},
}


def control_stage(
    verb: str,
    clone_dir: Union[str, Path],
    *,
    pace: Optional[str] = None,
    surface: str = "api",
    wait: float = 5.0,
) -> StageResult:
    """``clone pause``, ``resume``, ``speed`` or ``stop`` of a running clone, through its control file.

    A request the writer acknowledges is exit code 0. One it does not acknowledge in *wait* seconds
    is written and stands, and the result is exit code 1 with the request in its artifacts.
    """
    stage = f"clone-{verb}"

    def work() -> StageResult:
        from flux_engine.clone.control import request_control

        asked = _ASKS.get(verb, {})
        result = request_control(
            clone_dir, surface=surface, state=asked.get("state"), pace=pace, wait_seconds=wait
        )
        if result.acknowledged:
            return StageResult(stage=stage, exit_code=0, _artifacts={"control": result})
        return StageResult(
            stage=stage,
            exit_code=1,
            _artifacts={"control": result},
            stderr=(
                f"clone: request {result.sequence} is written and the clone did not acknowledge it "
                f"within {wait:g} s"
            ),
        )

    return _guarded(stage, work)


def resume_stage(
    clone_dir: Union[str, Path],
    *,
    from_genesis: bool = False,
    ticks: Optional[int] = None,
    until: Optional[str] = None,
    pace: Optional[str] = None,
    behind: Optional[str] = None,
    surface: str = "api",
    wait: float = 5.0,
    bundle: Union[str, Path, None] = None,
    state_dir: Union[str, Path, None] = None,
    to: Optional[str] = None,
    foreground: bool = False,
) -> StageResult:
    """``clone resume``, told apart by the directory's writer lock.

    A clone whose process holds the lock is asked to run on: a paused clone is un-paused and a
    running one is left as it is. A clone no process runs is resumed from its latest checkpoint (or
    from genesis) and stepped to *ticks* or *until*, one of which it needs: a clone that runs on
    is started with ``up``, detached.

    *bundle*, *state_dir* and *to* (where rows go besides the clone directory: ``-`` or a file) are
    for a clone no process runs, and *foreground* lets that run go on with no stop condition. It is
    for ``fluxsim clone resume`` itself, a process that takes the signals and the control file, and
    is not a facade keyword.
    """
    from flux_engine.clone.control import liveness

    def work() -> StageResult:
        from flux_engine.clone.run import parse_instant, resume_clone

        if liveness(clone_dir) != "stopped":
            stepping = [
                name
                for name, given in (
                    ("to", to is not None),
                    ("bundle", bundle is not None),
                    ("behind", behind is not None),
                    ("state_dir", state_dir is not None),
                    ("ticks", ticks is not None),
                    ("until", until is not None),
                    ("from_genesis", from_genesis),
                )
                if given
            ]
            if stepping:
                raise CloneUsageError(
                    "the clone is running, so resume only asks it to run on; "
                    f"{', '.join(stepping)} is for a clone no process runs"
                )
            return control_stage("resume", clone_dir, pace=pace, surface=surface, wait=wait)
        if ticks is None and until is None and not foreground:
            raise CloneUsageError(
                "the clone is not running: give ticks or until to step it, or start it with "
                "clone_up(detach=True), because a clone that runs on is never run inside a call"
            )
        stop_at = None if until is None else parse_instant(until)
        sink = None if to is None else _open_resume_target(to, clone_dir, state_dir)
        try:
            report = resume_clone(
                clone_dir,
                from_genesis=from_genesis,
                ticks=ticks,
                to=stop_at,
                pace=pace or "max",
                behind=behind or "wait",
                bundle_dir=bundle,
                state_dir=state_dir,
                relay=sink,
            )
        finally:
            if sink is not None:
                sink.close()
        return StageResult(stage="clone-resume", exit_code=0, _artifacts=report.as_document())

    return _guarded("clone-resume", work)


def _open_resume_target(
    to: str, clone_dir: Union[str, Path], state_dir: Union[str, Path, None]
) -> Any:
    """The target *to* for a resumed clone, naming columns from the clone's recorded run."""
    from flux_engine.clone.directory import CloneDirectory
    from flux_engine.clone.targets import open_target, stream_columns

    with CloneDirectory.open(clone_dir) as directory:
        source = directory.read_source()
    state = state_dir if state_dir is not None else source.get("stateDir")
    run_id = source.get("runId")
    if state is None or run_id is None:
        raise CloneUsageError("the clone does not say which run it is of, so rows cannot be named")
    return open_target(
        to,
        clone_dir=clone_dir,
        columns_of=lambda stream: stream_columns(state, str(run_id), stream),
    )


# -- up -------------------------------------------------------------------------------------------


def _name_of(bundle: Union[str, Path]) -> str:
    name = _NAME.sub("-", Path(bundle).resolve().name).strip("-.") or "clone"
    return name


def _genesis_run(bundle: Path, state: Path) -> str:
    """Plan and apply *bundle* into *state*; the run's id, or its refusal raised."""
    from flux_engine.core.errors import get
    from flux_engine.stages.run import run

    result = run(bundle, state_dir=state)
    if not result.success:
        if result.error_code:
            code = get(result.error_code)
            text = result.stderr.strip()
            said = f"{code.code}: {code.title} -- "
            while text.startswith(said):
                text = text[len(said) :]
            raise FluxError(code, text)
        raise CloneError(result.stderr.strip() or "the genesis run did not complete")
    return str(result.artifacts["apply"]["run_id"])


def _up_command_available() -> bool:
    """Whether this build has ``fluxsim clone up``, which a detached start runs."""
    import argparse

    from flux_engine.cli import build_parser

    for action in build_parser()._actions:
        if isinstance(action, argparse._SubParsersAction):
            clone = action.choices.get("clone")
            if clone is None:
                return False
            for inner in clone._actions:
                if isinstance(inner, argparse._SubParsersAction):
                    return "up" in inner.choices
    return False


def _fluxsim() -> str:
    beside = shutil.which("fluxsim", path=os.path.dirname(sys.executable))
    found = beside or shutil.which("fluxsim")
    if found is None:
        raise CloneUsageError("fluxsim is not on the path, so a detached clone cannot be started")
    return found


def _spawn_clone_up(argv: Sequence[str]) -> "subprocess.Popen[bytes]":
    """Start *argv* as a child that outlives the call: a list of arguments, never a shell."""
    return subprocess.Popen(  # noqa: S603 - a list of arguments, no shell
        list(argv),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def _await_first_ack(clone_dir: Path, process: Any, seconds: float) -> None:
    """Return once the clone has written its first ``live.json``; refuse if the process ends first."""
    from flux_engine.clone.control import read_live

    deadline = time.monotonic() + seconds
    while True:
        if read_live(clone_dir) is not None:
            return
        code = process.poll()
        if code is not None:
            raise CloneError(
                f"the clone process ended with exit code {code} before it started; run "
                "`fluxsim clone up` yourself to see why"
            )
        if time.monotonic() >= deadline:
            raise CloneError(
                f"the clone process has not started within {seconds:g} s; it was left running"
            )
        time.sleep(0.05)


def up_stage(
    bundle: Union[str, Path],
    *,
    ticks: Optional[int] = None,
    until: Optional[str] = None,
    clone_dir: Union[str, Path, None] = None,
    tick: Optional[str] = None,
    pace: Optional[str] = None,
    behind: Optional[str] = None,
    detach: bool = False,
    state_dir: Union[str, Path, None] = None,
    to: Optional[str] = None,
    foreground: bool = False,
) -> StageResult:
    """``clone up``: run *bundle*'s genesis, then start a clone of that run.

    Without *detach* the clone runs to *ticks* or *until* inside the call, so one of them is
    needed. With *detach* it is started as a child process (``fluxsim clone up``) and the call
    returns once the child has acknowledged its first request slot; from then on the clone is
    steered through its control file.

    *to* names where rows go besides the clone directory (``-`` for standard output, or a file),
    and *foreground* lets the clone run with no stop condition: it is for ``fluxsim clone up``
    itself, a process that takes the signals and the control file, and is not a facade keyword.
    """

    def work() -> StageResult:
        from flux_engine.clone.run import parse_instant, parse_pace, start_clone
        from flux_engine.clone.ticks import parse_tick

        if not detach and not foreground and ticks is None and until is None:
            raise CloneUsageError(
                "a clone that runs on is never run inside a call: give ticks or until, or "
                "detach=True to start it as a process of its own"
            )
        if ticks is not None and until is not None:
            raise CloneUsageError("ticks and until are two ways to stop; give one")
        tick_ms = parse_tick(tick)
        parse_pace(pace or "max")
        if behind not in (None, "wait", "fail"):
            raise CloneUsageError(f"behind is wait or fail, not {behind!r}")
        stop_at = None if until is None else parse_instant(until)
        state = Path(state_dir) if state_dir is not None else Path(_DEFAULT_STATE)
        target = Path(clone_dir) if clone_dir is not None else state / "clones" / _name_of(bundle)
        if detach:
            return _detached(bundle, target, state, tick, pace, behind, ticks, until, to)
        from flux_engine.clone.targets import open_target

        # Opened before the genesis run: a target that cannot be used refuses before any work.
        sink = None if to is None else open_target(to)
        try:
            run_id = _genesis_run(Path(bundle), state)
            if sink is not None:
                from flux_engine.clone.targets import stream_columns

                sink.columns_of = lambda stream: stream_columns(state, run_id, stream)
            report = start_clone(
                bundle,
                run_id=run_id,
                state_dir=state,
                clone_dir=target,
                tick_ms=tick_ms,
                pace=pace or "max",
                ticks=ticks,
                to=stop_at,
                behind=behind or "wait",
                relay=sink,
            )
        finally:
            if sink is not None:
                sink.close()
        document = report.as_document()
        document.update({"cloneDir": str(target), "runId": run_id})
        return StageResult(stage="clone-up", exit_code=0, _artifacts=document)

    return _guarded("clone-up", work)


def _detached(
    bundle: Union[str, Path],
    target: Path,
    state: Path,
    tick: Optional[str],
    pace: Optional[str],
    behind: Optional[str],
    ticks: Optional[int],
    until: Optional[str],
    to: Optional[str] = None,
) -> StageResult:
    if sys.platform == "win32":  # pragma: no cover - the CI matrix runs Linux and macOS
        raise CloneUsageError(
            "a detached clone is steered through a file lock that Windows does not give"
        )
    if not _up_command_available():
        raise CloneUsageError(
            "detach starts `fluxsim clone up`, which this build does not have; run the clone "
            "to a stop condition with ticks or until instead"
        )
    argv: List[str] = [
        _fluxsim(),
        "clone",
        "up",
        str(bundle),
        "--clone-dir",
        str(target),
        "--state-dir",
        str(state),
    ]
    for flag, value in (("--tick", tick), ("--pace", pace), ("--behind", behind)):
        if value is not None:
            argv += [flag, value]
    if ticks is not None:
        argv += ["--ticks", str(ticks)]
    if until is not None:
        argv += ["--until", until]
    if to is not None:
        if to == "-":
            raise CloneUsageError("a detached clone has no standard output to relay rows to")
        argv += ["--to", to]
    process = _spawn_clone_up(argv)
    _await_first_ack(target, process, _DETACH_WAIT_SECONDS)
    return StageResult(
        stage="clone-up",
        exit_code=0,
        _artifacts={
            "cloneDir": str(target),
            "pid": getattr(process, "pid", None),
            "detached": True,
        },
    )
