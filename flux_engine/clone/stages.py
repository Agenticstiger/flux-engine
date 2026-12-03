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
    "Glance",
    "Reading",
    "control_stage",
    "glance_at",
    "reading_of",
    "resume_stage",
    "status_artifacts",
    "status_stage",
    "try_stage",
    "up_stage",
    "view_of",
]

#: Where ``up`` keeps the run it makes the genesis of, when it is not told another.
_DEFAULT_STATE = ".flux"
#: Where ``up`` writes the built-in demo world, under the state directory, and what it names a clone of it.
_DEMO_NAME = "demo-world"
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


def status_artifacts(reading: Reading) -> Dict[str, Any]:
    """The artifacts of ``clone status`` for *reading*: the status document and the clone's view.

    The one place they are made, so the command line's ``--json`` and the facade's ``envelope``
    hold the same document. The flat members are the directory's status
    (:meth:`~flux_engine.clone.run.CloneStatus.as_document`) with the state, the writer's report,
    the last request it acknowledged and the badge; ``view`` is the
    :class:`~flux_engine.api.clone.CloneView` of the same reading.
    """
    view, request = reading.view, reading.request
    document = reading.held.as_document()
    document.update(
        {
            "state": view.state,
            "pace": view.pace,
            "ticksPerSecond": view.ticks_per_second,
            "lagMs": view.lag_ms,
            "lastRequest": (
                None
                if request is None
                else {"sequence": request.sequence, "surface": request.surface}
            ),
            "badge": {
                "text": view.badge.text,
                "reason": view.badge.reason,
                "receiptDigest": view.badge.receipt_digest,
            },
            "view": view,
        }
    )
    return document


@dataclass(frozen=True)
class Glance:
    """A watcher's cheap look at a clone: the committed tick, the state and the writer's report."""

    tick: int
    state: str
    pace: Optional[str]
    ticks_per_second: Optional[str]
    lag_ms: Optional[int]


def glance_at(clone_dir: Union[str, Path], known: int) -> Glance:
    """A look at the clone in *clone_dir* that opens and audits nothing.

    It reads ``live.json``, probes the writer lock and asks which ticks' manifests exist from tick
    *known* on (:func:`~flux_engine.clone.directory.committed_tick_from`). A watcher takes one full
    reading (:func:`reading_of`) at the start and this one every second after it.
    """
    from flux_engine.clone.control import liveness, read_live
    from flux_engine.clone.directory import committed_tick_from

    state = liveness(clone_dir)
    live = None if state == "stopped" else read_live(clone_dir)
    return Glance(
        tick=committed_tick_from(clone_dir, known),
        state=state,
        pace=None if live is None else live.pace,
        ticks_per_second=None if live is None else live.ticks_per_second,
        lag_ms=None if live is None else live.lag_ms,
    )


def view_of(clone_dir: Union[str, Path]) -> CloneView:
    """One reading of the clone in *clone_dir* as a :class:`~flux_engine.api.clone.CloneView`."""
    return reading_of(clone_dir).view


def status_stage(clone_dir: Union[str, Path]) -> StageResult:
    """``clone status``: one reading of a clone (:func:`status_artifacts`), its view among it."""
    return _guarded(
        "clone-status",
        lambda: StageResult(
            stage="clone-status",
            exit_code=0,
            _artifacts=status_artifacts(reading_of(clone_dir)),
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
        from flux_engine.clone.control import check_wait, request_control

        check_wait(wait)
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
    from flux_engine.clone.control import check_wait, liveness

    def work() -> StageResult:
        from flux_engine.clone.run import parse_instant, resume_clone

        check_wait(wait)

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


def _genesis_run(bundle: Path, state: Path, profile: Union[str, Path, None] = None) -> str:
    """Plan and apply *bundle* into *state*; the run's id, or its refusal raised.

    *profile* is the profile document the Simulation pins, when it pins one, as ``fluxsim run
    --profile`` takes it.
    """
    from flux_engine.core.errors import get
    from flux_engine.stages.run import run

    result = run(bundle, state_dir=state, profile=profile)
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


def _demo_bundle(state: Path) -> Path:
    """The built-in demo world as a bundle under *state*, written once and reused.

    A clone records the bundle it was made from and ``resume`` reads it again, so the demo is
    written where it stays (``demo-world`` in the state directory) rather than in a temporary
    directory. A directory of that name that is not the demo's bytes is refused, never overwritten.
    """
    from flux_engine import safeio
    from flux_engine.clone.demo import demo_files, save_demo

    where = state / _DEMO_NAME
    if not os.path.lexists(where):
        save_demo(where)
        return where
    expected = {entry.name: entry.data for entry in demo_files()}
    try:
        held = sorted(os.listdir(where))
        same = held == sorted(expected) and all(
            safeio.read_bytes_nofollow(where / name, len(data) + 1) == data
            for name, data in expected.items()
        )
    except (OSError, FluxError):
        same = False
    if not same:
        raise CloneUsageError(
            f"{where} is there and is not the demo world as shipped; remove it, or give a bundle"
        )
    return where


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
    """The ``fluxsim`` that sits beside the Python running this, and no other.

    A name found on the path could be any program, so a detached clone is started only from the
    install this process runs from.
    """
    folder = os.path.dirname(sys.executable)
    found = shutil.which("fluxsim", path=folder)
    if found is None:
        raise CloneUsageError(
            f"fluxsim is not beside the Python that runs this ({folder}), so a detached clone "
            "cannot be started from it"
        )
    return found


def _spawn_clone_up(argv: Sequence[str], stderr: Any = None) -> "subprocess.Popen[bytes]":
    """Start *argv* as a child that outlives the call: a list of arguments, never a shell.

    The child's standard error goes to *stderr* (a file), so a child that ends before it starts can
    say why; nothing else is connected.
    """
    return subprocess.Popen(  # noqa: S603 - a list of arguments, no shell
        list(argv),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL if stderr is None else stderr,
        start_new_session=True,
    )


#: The most characters of a failed child's standard error a refusal quotes.
_STDERR_TAIL = 800


def _stderr_tail(log: Any) -> str:
    """The end of a child's standard error, bounded and made printable, or ``""``."""
    from flux_engine.seam.coverage import printable

    if log is None:
        return ""
    try:
        log.seek(0, os.SEEK_END)
        size = log.tell()
        log.seek(max(0, size - 4 * _STDERR_TAIL))
        text = log.read().decode("utf-8", errors="replace")
    except (OSError, ValueError):
        return ""
    return printable(text.strip())[-_STDERR_TAIL:]


def _await_first_ack(clone_dir: Path, process: Any, seconds: float, log: Any = None) -> None:
    """Return once *process* has written its own first ``live.json``; refuse if it ends first.

    Only an acknowledgement that names this child's process id counts, so a file left by an earlier
    writer, or by another process, is never taken for the child's.
    """
    from flux_engine.clone.control import read_live

    deadline = time.monotonic() + seconds
    while True:
        held = read_live(clone_dir)
        if held is not None and held.pid == getattr(process, "pid", None):
            return
        code = process.poll()
        if code is not None:
            held = read_live(clone_dir)
            if held is not None and held.pid == getattr(process, "pid", None):
                return
            said = _stderr_tail(log)
            raise CloneError(
                f"the clone process ended with exit code {code} before it started"
                + (f": {said}" if said else "; run `fluxsim clone up` yourself to see why")
            )
        if time.monotonic() >= deadline:
            raise CloneError(
                f"the clone process has not started within {seconds:g} s; it was left running"
            )
        time.sleep(0.05)


def up_stage(
    bundle: Union[str, Path, None] = None,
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
    profile: Union[str, Path, None] = None,
    foreground: bool = False,
) -> StageResult:
    """``clone up``: run *bundle*'s genesis, then start a clone of that run.

    With no *bundle* it is the built-in demo world, written under the state directory. Without
    *detach* the clone runs to *ticks* or *until* inside the call, so one of them is needed. With
    *detach* it is started as a child process (``fluxsim clone up``) and the call returns once the
    child has acknowledged its first request slot; from then on the clone is steered through its
    control file. *profile* is the profile document the bundle's Simulation pins, when it pins one.

    Everything that can be checked before the genesis run is: the stop condition's form, the pace,
    the tick, the target and that the clone directory is new or empty.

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
        if ticks is not None and (isinstance(ticks, bool) or ticks < 0):
            raise CloneUsageError(f"ticks is a whole number, 0 or more: {ticks!r}")
        tick_ms = parse_tick(tick)
        parse_pace(pace or "max")
        if behind not in (None, "wait", "fail"):
            raise CloneUsageError(f"behind is wait or fail, not {behind!r}")
        stop_at = None if until is None else parse_instant(until)
        state = Path(state_dir) if state_dir is not None else Path(_DEFAULT_STATE)
        named = _DEMO_NAME if bundle is None else _name_of(bundle)
        target = Path(clone_dir) if clone_dir is not None else state / "clones" / named
        _require_new_directory(target)
        if detach:
            return _detached(bundle, target, state, tick, pace, behind, ticks, until, to, profile)
        from flux_engine.clone.targets import open_target

        # Opened before the genesis run: a target that cannot be used refuses before any work.
        sink = None if to is None else open_target(to)
        try:
            source = _demo_bundle(state) if bundle is None else Path(bundle)
            run_id = _genesis_run(source, state, profile)
            if sink is not None:
                from flux_engine.clone.targets import stream_columns

                sink.columns_of = lambda stream: stream_columns(state, run_id, stream)
            report = start_clone(
                source,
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


def _require_new_directory(target: Path) -> None:
    """Refuse (``FLX-3408``) a clone directory that holds anything: a clone starts in a new one."""
    from flux_engine.clone.directory import CloneDirectoryError

    try:
        entries = os.listdir(target)
    except (FileNotFoundError, NotADirectoryError):
        return
    except OSError:
        entries = []
    if entries or (os.path.lexists(target) and not os.path.isdir(target)):
        raise CloneDirectoryError(f"{target} is not empty; a clone starts in a new directory")


def _detached(
    bundle: Union[str, Path, None],
    target: Path,
    state: Path,
    tick: Optional[str],
    pace: Optional[str],
    behind: Optional[str],
    ticks: Optional[int],
    until: Optional[str],
    to: Optional[str] = None,
    profile: Union[str, Path, None] = None,
) -> StageResult:
    import tempfile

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
        "--clone-dir",
        str(target),
        "--state-dir",
        str(state),
    ]
    for flag, value in (
        ("--tick", tick),
        ("--pace", pace),
        ("--behind", behind),
        ("--profile", None if profile is None else str(profile)),
    ):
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
    if bundle is not None:
        # After `--`, so a bundle named like a flag is a path, never a flag.
        argv += ["--", str(bundle)]
    with tempfile.TemporaryFile() as log:
        process = _spawn_clone_up(argv, log)
        _await_first_ack(target, process, _DETACH_WAIT_SECONDS, log)
    return StageResult(
        stage="clone-up",
        exit_code=0,
        _artifacts={
            "cloneDir": str(target),
            "pid": getattr(process, "pid", None),
            "detached": True,
        },
    )
