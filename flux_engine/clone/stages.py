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

import contextlib
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Union

from flux_engine.api.clone import (
    CloneReach,
    CloneTick,
    CloneView,
    StreamRows,
)
from flux_engine.api.stages import StageResult, failure_result
from flux_engine.clone.control import MAX_WAIT_SECONDS
from flux_engine.clone.run import CloneError, CloneUsageError, parse_pace
from flux_engine.clone.run import _utc_text as utc_text
from flux_engine.core.errors import FluxError

__all__ = [
    "CloneError",
    "CloneUsageError",
    "Glance",
    "Reading",
    "UpOptions",
    "check_ttl",
    "control_stage",
    "entry_stage",
    "export_stage",
    "fork_stage",
    "gc_stage",
    "glance_at",
    "head_stage",
    "list_stage",
    "parse_pace",
    "peek_stage",
    "reading_of",
    "recorded_state_dir",
    "resume_stage",
    "status_artifacts",
    "status_stage",
    "try_stage",
    "up_plan_stage",
    "up_stage",
    "utc_text",
    "view_of",
]

#: Where ``up`` keeps the run it makes the genesis of, when it is not told another.
_DEFAULT_STATE = ".flux"
#: Where ``up`` writes the built-in demo world, under the state directory, and what it names a clone of it.
_DEMO_NAME = "demo-world"
#: How long a detached start waits for its clone's first acknowledgement: as long as a request to
#: a running clone may wait (:data:`~flux_engine.clone.control.MAX_WAIT_SECONDS`), since the child
#: runs the genesis before it says anything.
_DETACH_WAIT_SECONDS = MAX_WAIT_SECONDS
#: What a detached ``--local`` start adds to that wait: the child may pull the image (600 s), run
#: four docker calls (60 s each) and wait for the broker (90 s) before it acknowledges.
_LOCAL_BROKER_WAIT_SECONDS = 600.0 + 4 * 60.0 + 90.0
_NAME = re.compile(r"[^A-Za-z0-9._-]+")
#: The longest default clone directory name, well inside every file system's limit for one part.
_NAME_LENGTH = 64
_NO_PROFILE_FOR_DEMO = "the profile is the one a bundle pins; the demo world pins none"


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
    profile: Union[str, Path, None] = None,
    scale: Any = None,
) -> StageResult:
    """``clone try``: *ticks* ticks of *bundle* (the built-in demo world when ``None``), then gone.

    *profile* is the profile document the bundle's Simulation pins, when it pins one, as ``run``
    takes it; the demo world pins none. *scale* sizes the genesis as ``run`` takes it (``--scale``).
    """

    def work() -> StageResult:
        from flux_engine.clone.demo.sample import try_clone
        from flux_engine.clone.ticks import parse_tick

        if profile is not None and bundle is None:
            raise CloneUsageError(_NO_PROFILE_FOR_DEMO)
        report = try_clone(
            bundle,
            ticks=ticks,
            rows=rows,
            tick_ms=parse_tick(tick),
            profile=profile,
            scale=scale,
        )
        document = report.as_document()
        document["ticks"] = tuple(
            CloneTick(
                tick=item.tick,
                start=item.start,
                end=item.end,
                counts=tuple(StreamRows(name, count) for name, count in item.counts.items()),
                sample=MappingProxyType(
                    {
                        name: tuple(MappingProxyType(dict(row)) for row in held)
                        for name, held in item.sample.items()
                    }
                ),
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
    #: Says how the state was told, when it was not told by the writer lock (Windows, which has no probe a reader may run).
    note: Optional[str] = None


def reading_of(clone_dir: Union[str, Path]) -> Reading:
    """One reading of the clone in *clone_dir*: its directory, its writer's lock and its badge.

    The state is told by the directory's writer lock alone, except where a reader may not probe it
    (Windows): there it is the writer's last report and :attr:`Reading.note` says so. The pace, rate
    and lag are the writer's last acknowledgement, and are ``None`` for a clone nobody runs.
    """
    from flux_engine.clone.badge import badge_for
    from flux_engine.clone.control import observed_liveness, read_live
    from flux_engine.clone.run import clone_status

    # One full open of the directory: the status. The badge reads the run's files the source names.
    held = clone_status(clone_dir)
    state, note = observed_liveness(clone_dir)
    recorded = read_live(clone_dir)
    live = None if state == "stopped" else recorded
    badge = badge_for(clone_dir)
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
    return Reading(held=held, view=view, request=request, note=note)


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
    if reading.note is not None:
        document["livenessNote"] = reading.note
    return document


@dataclass(frozen=True)
class Glance:
    """A watcher's cheap look at a clone: the committed tick and its head, the state and the writer's report."""

    tick: int
    state: str
    pace: Optional[str]
    ticks_per_second: Optional[str]
    lag_ms: Optional[int]
    head: str


def glance_at(clone_dir: Union[str, Path], known: int, head: str) -> Glance:
    """A look at the clone in *clone_dir* that opens and audits nothing.

    It reads ``live.json``, probes the writer lock and asks which ticks' manifests exist from tick
    *known* on (:func:`~flux_engine.clone.directory.committed_tick_from`). The head is *head*, the
    one the watcher holds for *known*, unless the tick moved: then it is read again from the
    leaves (:func:`~flux_engine.clone.directory.committed_head_through`). A watcher takes one full
    reading (:func:`reading_of`) at the start and this one every second after it.
    """
    from flux_engine.clone.control import observed_liveness, read_live
    from flux_engine.clone.directory import committed_head_through, committed_tick_from

    state, _ = observed_liveness(clone_dir)
    live = None if state == "stopped" else read_live(clone_dir)
    tick = committed_tick_from(clone_dir, known)
    if tick != known:
        moved = committed_head_through(clone_dir, tick)
        tick, head = (known, head) if moved is None else (tick, moved)
    return Glance(
        tick=tick,
        state=state,
        pace=None if live is None else live.pace,
        ticks_per_second=None if live is None else live.ticks_per_second,
        lag_ms=None if live is None else live.lag_ms,
        head=head,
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


# -- export, fork and gc ---------------------------------------------------------------------------


def export_stage(
    clone_dir: Union[str, Path],
    *,
    to: Union[str, Path],
    through: Optional[int] = None,
    bundle_dir: Union[str, Path, None] = None,
    state_dir: Union[str, Path, None] = None,
) -> StageResult:
    """``clone export``: the clone as of a tick, written as a run under *to*.

    ``artifacts`` is the :meth:`~flux_engine.clone.export.ExportReport.as_document` of the report.
    """

    def work() -> StageResult:
        from flux_engine.clone.export import export_clone

        report = export_clone(
            clone_dir, to=to, through=through, bundle_dir=bundle_dir, state_dir=state_dir
        )
        return StageResult(stage="clone-export", exit_code=0, _artifacts=report.as_document())

    return _guarded("clone-export", work)


def fork_stage(
    clone_dir: Union[str, Path],
    *,
    clone_dir_new: Union[str, Path],
    at: Optional[int] = None,
    ttl: Optional[str] = None,
    bundle_dir: Union[str, Path, None] = None,
    state_dir: Union[str, Path, None] = None,
) -> StageResult:
    """``clone fork``: a new clone that holds the first *at* ticks of *clone_dir*.

    ``artifacts`` is the :meth:`~flux_engine.clone.fork.ForkReport.as_document` of the report.
    """

    def work() -> StageResult:
        from flux_engine.clone.fork import fork_clone

        report = fork_clone(
            clone_dir,
            clone_dir_new=clone_dir_new,
            at=at,
            ttl=ttl,
            bundle_dir=bundle_dir,
            state_dir=state_dir,
        )
        return StageResult(stage="clone-fork", exit_code=0, _artifacts=report.as_document())

    return _guarded("clone-fork", work)


def entry_stage(
    clone_dir: Union[str, Path],
    *,
    parameter: str,
    group: Optional[Mapping[str, str]] = None,
    value: Any,
    bundle_dir: Union[str, Path, None] = None,
    state_dir: Union[str, Path, None] = None,
) -> StageResult:
    """``clone entry add``: give a clone no process runs an entry, from its next tick.

    ``artifacts`` is the :meth:`~flux_engine.clone.run.EntryReport.as_document` of the report. A
    refused entry, which writes nothing, is exit code 1 with the kernel's reason.
    """

    def work() -> StageResult:
        from flux_engine.clone.run import add_entry

        report = add_entry(
            clone_dir,
            parameter,
            {} if group is None else group,
            value,
            bundle_dir=bundle_dir,
            state_dir=state_dir,
        )
        if report.verdict.entry is None:
            return StageResult(
                stage="clone-entry-add",
                exit_code=1,
                _artifacts=report.as_document(),
                stderr=f"clone: refused: {report.verdict.reason}",
            )
        return StageResult(stage="clone-entry-add", exit_code=0, _artifacts=report.as_document())

    return _guarded("clone-entry-add", work)


def gc_stage(paths: Sequence[Union[str, Path]], *, dry_run: bool = False) -> StageResult:
    """``clone gc``: remove the forks under *paths* whose expiry has passed.

    ``artifacts`` is the :meth:`~flux_engine.clone.gc.GcReport.as_document` of the report.
    """

    def work() -> StageResult:
        from flux_engine.clone.gc import collect

        report = collect(list(paths), dry_run=dry_run)
        return StageResult(stage="clone-gc", exit_code=0, _artifacts=report.as_document())

    return _guarded("clone-gc", work)


def check_ttl(ttl: Optional[str]) -> None:
    """Refuse, as a :class:`CloneUsageError`, a fork *ttl* that ``clone fork`` would refuse."""
    from flux_engine.clone.fork import check_ttl as check

    check(ttl)


def recorded_state_dir(clone_dir: Union[str, Path]) -> Optional[str]:
    """The state directory the clone's ``source.json`` names for its recorded run, as written; ``None`` for none.

    It reads that one file, through the directory's size cap and without following a link.
    """
    from flux_engine.clone.directory import read_source_file

    named = read_source_file(clone_dir).get("stateDir")
    return None if named is None else str(named)


def list_stage(
    root: Union[str, Path],
    *,
    include_root: bool = False,
    seconds: Optional[float] = None,
    clock: Optional[Callable[[], float]] = None,
) -> StageResult:
    """The clones under *root*: ``artifacts["clones"]`` holds one ``{"path", "view"}`` each.

    ``path`` is relative to *root* and ``view`` is the clone's :class:`~flux_engine.api.clone.CloneView`.
    Each clone is opened once in full (:func:`~flux_engine.clone.browse.list_clones`). The walk is
    bounded in depth, entries, clones and time; ``artifacts["truncated"]`` says a bound kept
    something unread and ``artifacts["reasons"]`` says which. A directory that looks like a clone
    but cannot be read just now is left out. *seconds* and *clock* replace the time budget and its
    clock, for a caller that needs another.
    """

    def work() -> StageResult:
        from flux_engine.clone import browse

        options: Dict[str, Any] = {"include_root": include_root}
        if seconds is not None:
            options["seconds"] = seconds
        if clock is not None:
            options["clock"] = clock
        listing = browse.list_clones(root, **options)
        clones = tuple({"path": item.path, "view": item.reading.view} for item in listing.clones)
        return StageResult(
            stage="clone-list",
            exit_code=0,
            _artifacts={
                "clones": clones,
                "truncated": listing.truncated,
                "reasons": list(listing.reasons),
            },
        )

    return _guarded("clone-list", work)


def peek_stage(
    clone_dir: Union[str, Path],
    *,
    ticks: int = 1,
    rows: int = 5,
    stream: Optional[str] = None,
) -> StageResult:
    """A bounded look at the rows of a clone's last committed ticks (:func:`~flux_engine.clone.browse.peek_clone`).

    The artifacts are the peek's document. The reading is lock-free and moves nothing.
    """
    from flux_engine.clone.browse import peek_clone

    return _guarded(
        "clone-peek",
        lambda: StageResult(
            stage="clone-peek",
            exit_code=0,
            _artifacts=peek_clone(clone_dir, ticks=ticks, rows=rows, stream=stream),
        ),
    )


def head_stage(clone_dir: Union[str, Path], tick: int) -> StageResult:
    """The head of the clone in *clone_dir* through *tick*: ``artifacts["head"]``, ``None`` when it has not got that far.

    A caller that planned a change to a running clone uses it to learn whether the clone is still the
    one it planned for: the head through the planned tick does not move as the clone runs on, and
    does move when another clone, or an earlier state of this one, is put in its place. Read
    lock-free from the leaves, as :func:`glance_at` reads them.
    """

    def work() -> StageResult:
        from flux_engine.clone.directory import committed_head_through

        return StageResult(
            stage="clone-head",
            exit_code=0,
            _artifacts={"head": committed_head_through(clone_dir, tick)},
        )

    return _guarded("clone-head", work)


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
    to_options: Optional[Mapping[str, str]] = None,
) -> StageResult:
    """``clone resume``, told apart by the directory's writer lock.

    A clone whose process holds the lock is asked to run on: a paused clone is un-paused and a
    running one is left as it is. A clone no process runs is resumed from its latest checkpoint (or
    from genesis) and stepped to *ticks* or *until*, one of which it needs: a clone that runs on
    is started with ``up``, detached.

    *bundle*, *state_dir* and *to* (where rows go besides the clone directory: ``-``, a file or
    ``kafka:HOST:PORT``, with *to_options* for the last) are for a clone no process runs, and
    *foreground* lets that run go on with no stop condition. It is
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
                    ("to_options", bool(to_options)),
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
        if to_options and to is None:
            raise CloneUsageError("--to-opt is for a target: give --to kafka:HOST:PORT")
        sink = (
            None
            if to is None
            else _open_resume_target(to, clone_dir, state_dir, to_options, bundle)
        )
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
    to: str,
    clone_dir: Union[str, Path],
    state_dir: Union[str, Path, None],
    to_options: Optional[Mapping[str, str]] = None,
    bundle: Union[str, Path, None] = None,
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
        options=to_options,
        bundle=bundle,
        state_dir=state_dir,
    )


# -- up -------------------------------------------------------------------------------------------


def _safe_name(text: str) -> str:
    """*text* as one short path part: other characters become ``-``, at most 64 of them."""
    return _NAME.sub("-", text).strip("-.")[:_NAME_LENGTH].strip("-.")


#: What the bounded reader refuses a file with: YAML that does not read, or a limit it exceeds.
_UNREAD = frozenset({"FLX-3105", "FLX-1003"})


def _simulation_names(documents: Iterable[Any]) -> List[str]:
    """The ``name`` of each Simulation among *documents*, text of YAML or JSON, in order.

    Each is read as a bundle's files are, within one shared budget, so a document that nests too
    deeply or is too large is refused here as it is by ``fluxsim run``, not left to crash the read.
    """
    from flux_stats.exact_yaml import ReadBudget, load_documents

    budget = ReadBudget()
    found: List[str] = []
    for data in documents:
        try:
            text = data.decode("utf-8") if isinstance(data, (bytes, bytearray)) else str(data)
        except UnicodeDecodeError:
            continue
        try:
            documents = load_documents(text, name="the bundle", budget=budget)
        except FluxError as error:
            # A file that does not read names nothing. The run that follows reads it too, and its
            # refusal says which file and why, so it is not pre-empted by this one.
            if error.code.code in _UNREAD:
                continue
            raise
        for held in documents:
            if held.get("kind") == "Simulation":
                named = held.get("name")
                if isinstance(named, str):
                    found.append(named)
    return found


def _bundle_documents(bundle: Path) -> List[bytes]:
    """The bytes of each top-level YAML file of *bundle*, in name order; a file that cannot be read is skipped."""
    from flux_engine import safeio
    from flux_engine.seam.resolve import MAX_FILE_BYTES

    held: List[bytes] = []
    try:
        names = sorted(os.listdir(bundle))
    except OSError:
        return held
    for name in names:
        if name.endswith((".yml", ".yaml")):
            try:
                held.append(safeio.read_bytes_nofollow(bundle / name, MAX_FILE_BYTES))
            except (OSError, FluxError):
                continue
    return held


def _name_of(bundle: Union[str, Path]) -> str:
    """The name a clone of *bundle* is given: its Simulation's name, else the bundle directory's.

    A name is made a single path part. A bundle with no Simulation, or more than one, is named
    after its directory.
    """
    path = Path(bundle)
    named = _simulation_names(_bundle_documents(path))
    chosen = _safe_name(named[0]) if len(named) == 1 else ""
    return chosen or _safe_name(path.resolve().name) or "clone"


def _demo_clone_name() -> str:
    """What a clone of the demo world is named: its Simulation's name, from the files it ships."""
    from flux_engine.clone.demo import demo_files

    named = _simulation_names(entry.data for entry in demo_files())
    return (_safe_name(named[0]) if len(named) == 1 else "") or _DEMO_NAME


def _genesis_run(
    bundle: Path,
    state: Path,
    profile: Union[str, Path, None] = None,
    scale: Any = None,
) -> str:
    """Plan and apply *bundle* into *state*; the run's id, or its refusal raised.

    *profile* is the profile document the Simulation pins, when it pins one, as ``fluxsim run
    --profile`` takes it. *scale* sizes the run as ``fluxsim run --scale`` does.
    """
    from flux_engine.core.errors import get
    from flux_engine.stages.run import run

    result = run(bundle, state_dir=state, profile=profile, scale=scale)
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


def _is_the_demo(where: Path) -> bool:
    """Whether *where* holds the demo world's files as shipped, byte for byte, and nothing else."""
    from flux_engine import safeio
    from flux_engine.clone.demo import demo_files

    expected = {entry.name: entry.data for entry in demo_files()}
    try:
        held = sorted(os.listdir(where))
        return held == sorted(expected) and all(
            safeio.read_bytes_nofollow(where / name, len(data) + 1) == data
            for name, data in expected.items()
        )
    except (OSError, FluxError):
        return False


def _write_the_demo(where: Path) -> None:
    """Write the demo world so that *where* appears whole or not at all.

    It is written beside *where* and renamed into place. A process that lost the race (the rename
    finds a directory that holds the files) leaves the winner's, which the caller reads back.
    """
    import secrets

    from flux_engine.clone import demo
    from flux_engine.seam.coverage import printable
    from flux_engine.starter import ScaffoldError

    staging = where.with_name(f".{where.name}-{secrets.token_hex(4)}")
    try:
        demo.save_demo(staging)
        try:
            os.rename(staging, where)
        except OSError:
            if not os.path.lexists(where):
                raise
    except ScaffoldError as error:
        raise CloneUsageError(printable(str(error))) from error
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _demo_bundle(state: Path) -> Path:
    """The built-in demo world as a bundle under *state*, written once and reused.

    A clone records the bundle it was made from and ``resume`` reads it again, so the demo is
    written where it stays (``demo-world`` in the state directory) rather than in a temporary
    directory. Two processes that write it at once both get it. A directory of that name that is
    not the demo's bytes is refused, never overwritten.
    """
    where = state / _DEMO_NAME
    if not os.path.lexists(where):
        _write_the_demo(where)
    if not _is_the_demo(where):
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
    """The end of a child's standard error, bounded: its last lines, each made printable and indented.

    A line that is not plain text is quoted by :func:`~flux_engine.seam.coverage.printable`; the
    lines are never joined into one quoted string. ``""`` when there is nothing to quote.
    """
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
    kept: List[str] = []
    used = 0
    for line in reversed([line.rstrip() for line in text.splitlines() if line.strip()]):
        line = printable(line)[-_STDERR_TAIL:]
        if used + len(line) > _STDERR_TAIL and kept:
            break
        kept.append(line)
        used += len(line)
    return "\n".join(f"  {line}" for line in reversed(kept))


def _ack_is_the_childs(clone_dir: Path, process: Any, spawned_ns: int) -> bool:
    """Whether ``live.json`` is the acknowledgement of the child, or of a process it started.

    The child's own process id counts. So does a writer that started after the spawn: the
    ``fluxsim`` that is run can hand over to a Python process of its own, which has another id.
    A file older than the spawn (less a second, for the file system's clock) is an earlier
    writer's and counts for nothing.
    """
    from flux_engine.clone.control import LIVE_NAME, read_live

    held = read_live(clone_dir)
    if held is None:
        return False
    if held.pid == getattr(process, "pid", None):
        return True
    try:
        written = os.lstat(clone_dir / LIVE_NAME).st_mtime_ns
    except OSError:
        return False
    return written >= spawned_ns - 1_000_000_000


def _await_first_ack(
    clone_dir: Path, process: Any, seconds: float, log: Any = None, spawned_ns: int = 0
) -> None:
    """Return once the child (or a process it started) has written its first ``live.json``; refuse if it ends first.

    *spawned_ns* is the time the child was started (``time.time_ns()``). A file left by an earlier
    writer is never taken for the child's.
    """
    deadline = time.monotonic() + seconds
    while True:
        if _ack_is_the_childs(clone_dir, process, spawned_ns):
            return
        code = process.poll()
        if code is not None:
            if _ack_is_the_childs(clone_dir, process, spawned_ns):
                return
            said = _stderr_tail(log)
            raise CloneError(
                f"the clone process ended with exit code {code} before it started"
                + (f":\n{said}" if said else "; run `fluxsim clone up` yourself to see why")
            )
        if time.monotonic() >= deadline:
            raise CloneError(
                f"the clone process has not started within {seconds:g} s; it was left running"
            )
        time.sleep(0.05)


@dataclass(frozen=True)
class _UpRequest:
    """The arguments of one :func:`up_stage`, kept together while they are checked and used."""

    bundle: Union[str, Path, None]
    ticks: Optional[int]
    until: Optional[str]
    clone_dir: Union[str, Path, None]
    tick: Optional[str]
    pace: Optional[str]
    behind: Optional[str]
    detach: bool
    state_dir: Union[str, Path, None]
    to: Optional[str]
    profile: Union[str, Path, None]
    foreground: bool
    #: The size of the genesis run (``--scale``): text, a number or ``None``; ``_check_up`` reads it once.
    scale: Any = None
    #: The ``--to-opt`` pairs of a Kafka target.
    to_options: Optional[Mapping[str, str]] = None
    #: ``--local``: a Kafka broker in Docker for this run, in place of ``--to``.
    local: bool = False
    #: Asked with the text of what ``--local`` will start; ``True`` to go on. ``None`` refuses.
    confirm_local: Optional[Callable[[str], bool]] = None


@dataclass(frozen=True)
class _UpPlan:
    """What a request resolved to, before any work: the tick length, the stop, the places."""

    tick_ms: int
    stop_at: Optional[int]
    state: Path
    target: Path
    #: The genesis run's size as the plan records it (plain text), or ``None`` when it was given none.
    scale: Optional[str] = None


def _require_a_stop(request: _UpRequest) -> None:
    """Refuse a request that nothing would stop, before any work.

    A clone that runs on is never run inside a call, and one that runs at pace max with no count
    and no date runs until a signal at the speed of the machine, which a surface that wants a
    clone that stays up does not mean: that takes a pace.
    """
    from flux_engine.clone.run import parse_pace

    if request.ticks is not None or request.until is not None:
        return
    if not request.detach and not request.foreground:
        raise CloneUsageError(
            "a clone that runs on is never run inside a call: give ticks or until, or "
            "detach=True to start it as a process of its own"
        )
    if parse_pace(request.pace or "max").kind == "max":
        raise CloneUsageError(
            "a clone with no --ticks or --until and no pace would run at the speed of the "
            "machine and reach nothing to stop at: give --pace x3600 (one world hour per "
            "wall second) or --ticks N"
        )


def _check_up(request: _UpRequest) -> _UpPlan:
    """Everything about *request* that can be refused before the genesis run, refused.

    The stop condition's form, the pace, the tick, the profile, the size of the genesis (``FLX-3405``
    for one that is no size), an ``until`` at or before the demo world's G, and the clone directory
    (new or empty, and its owner and mode).
    """
    from flux_engine.clone.demo import DEMO_G_MS
    from flux_engine.clone.directory import check_start_directory
    from flux_engine.clone.run import check_until_after_g, parse_instant, parse_pace
    from flux_engine.clone.ticks import parse_tick

    _require_a_stop(request)
    if request.ticks is not None and request.until is not None:
        raise CloneUsageError("ticks and until are two ways to stop; give one")
    ticks = request.ticks
    if ticks is not None and (isinstance(ticks, bool) or ticks < 0):
        raise CloneUsageError(f"ticks is a whole number, 0 or more: {ticks!r}")
    tick_ms = parse_tick(request.tick)
    parse_pace(request.pace or "max")
    if request.behind not in (None, "wait", "fail"):
        raise CloneUsageError(f"behind is wait or fail, not {request.behind!r}")
    if request.profile is not None and request.bundle is None:
        raise CloneUsageError(_NO_PROFILE_FOR_DEMO)
    if request.local and request.to is not None:
        raise CloneUsageError(
            "--local and --to are two ways to name the target; give one (--local starts a "
            "broker of its own)"
        )
    if request.local and request.confirm_local is None:
        raise CloneUsageError(
            "--local starts a Docker container, and nothing was given to ask whether that is "
            "wanted: use the command line, which asks, or --yes"
        )
    if request.local and request.bundle is None:
        raise CloneUsageError(
            "--local sends a clone's rows to a Kafka broker, and the built-in demo world has no "
            "privacy grade, so the audience gate would refuse it (FLX-3512): give a bundle whose "
            "Simulation pins a profile, and --profile FILE"
        )
    if request.local:
        for name, value in sorted((request.to_options or {}).items()):
            if _local_broker_cannot_take(name, value):
                raise CloneUsageError(
                    f"--to-opt {name} is for a broker of your own: --local starts one node that "
                    "takes plaintext with no login"
                )
    if request.to_options and request.to is None and not request.local:
        raise CloneUsageError("--to-opt is for a target: give --to kafka:HOST:PORT (or --local)")
    sized = None
    if request.scale is not None:
        from flux_engine.core.sizing import parse_scale, scale_text

        sized = scale_text(parse_scale(request.scale))
    stop_at = None if request.until is None else parse_instant(request.until)
    if stop_at is not None and request.bundle is None:
        check_until_after_g(stop_at, DEMO_G_MS)
    state = Path(request.state_dir) if request.state_dir is not None else Path(_DEFAULT_STATE)
    named = _demo_clone_name() if request.bundle is None else _name_of(request.bundle)
    target = Path(request.clone_dir) if request.clone_dir is not None else state / "clones" / named
    _require_new_directory(target)
    check_start_directory(target)
    return _UpPlan(tick_ms=tick_ms, stop_at=stop_at, state=state, target=target, scale=sized)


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
    scale: Any = None,
    to_options: Optional[Mapping[str, str]] = None,
    local: bool = False,
    confirm_local: Optional[Callable[[str], bool]] = None,
) -> StageResult:
    """``clone up``: run *bundle*'s genesis, then start a clone of that run.

    With no *bundle* it is the built-in demo world, written under the state directory. Without
    *detach* the clone runs to *ticks* or *until* inside the call, so one of them is needed. With
    *detach* it is started as a child process (``fluxsim clone up``) and the call returns once the
    child has acknowledged its first request slot; from then on the clone is steered through its
    control file. A clone with neither *ticks* nor *until* needs a pace other than ``max``.
    *profile* is the profile document the bundle's Simulation pins, when it pins one. *scale* sizes
    the genesis run as ``fluxsim run --scale`` does: every emit's rows and every key column's span
    move together, so the clone is made of the larger world and reaches the same key checks.

    Everything that can be checked before the genesis run is: the stop condition's form, the pace,
    the tick, the profile, the scale, an ``until`` at or before the demo world's G, the target, and
    that the clone directory is new or empty and its user's.

    *to* names where rows go besides the clone directory (``-`` for standard output, a file, or
    ``kafka:HOST:PORT`` with *to_options*, the target's ``--to-opt`` pairs),
    and *foreground* lets the clone run with no stop condition: it is for ``fluxsim clone up``
    itself, a process that takes the signals and the control file, and is not a facade keyword.

    *local* starts one Kafka broker in Docker for the run, in place of *to*, and removes it when the
    run ends (:mod:`flux_engine.clone._local_broker`); *to_options* are the Kafka target's. Nothing
    is started until *confirm_local* has been shown what will run and answers ``True``, and a call
    with no *confirm_local* is refused. Like *to*, it is for the command line and Python, and no
    facade or MCP call takes it.
    """
    request = _UpRequest(
        bundle,
        ticks,
        until,
        clone_dir,
        tick,
        pace,
        behind,
        detach,
        state_dir,
        to,
        profile,
        foreground,
        scale,
        to_options,
        local,
        confirm_local,
    )
    return _guarded("clone-up", lambda: _up(request))


def _up(request: _UpRequest) -> StageResult:
    """The work of :func:`up_stage`: check, then the genesis run and the clone, or the detached child."""
    from flux_engine.clone.run import start_clone
    from flux_engine.clone.targets import open_target, stream_columns

    plan = _check_up(request)
    if request.detach:
        return _detached(request, plan)
    # Opened before the genesis run: a target that cannot be used refuses before any work. A local
    # broker has no address yet, so its target is opened for the options and the gate, and again
    # when the broker is up.
    sink = _first_target(request, open_target)
    broker: Any = None
    signals = contextlib.ExitStack()
    try:
        source = _demo_bundle(plan.state) if request.bundle is None else Path(request.bundle)
        run_id = _genesis_run(source, plan.state, request.profile, plan.scale)
        if sink is not None:
            # A target that reaches another system refuses a run it may not carry before the
            # clone is made, so the refusal leaves the run and no clone directory.
            preflight = getattr(sink, "preflight", None)
            if callable(preflight):
                preflight(source, plan.state, run_id)
        if request.local:
            # After the gate: a run the target would refuse starts no container.
            from flux_engine.clone._local_broker import terminate_as_exit

            signals.enter_context(terminate_as_exit())
            # Assigned before it starts, so the finally below removes it whenever it is cut short.
            broker, broker_plan = _confirmed_local_broker(request)
            broker.start(broker_plan)
            sink.close()
            sink = open_target(f"kafka:{broker.address}", options=request.to_options)
        if sink is not None:
            sink.columns_of = lambda stream: stream_columns(plan.state, run_id, stream)
        try:
            report = start_clone(
                source,
                run_id=run_id,
                state_dir=plan.state,
                clone_dir=plan.target,
                tick_ms=plan.tick_ms,
                pace=request.pace or "max",
                ticks=request.ticks,
                to=plan.stop_at,
                behind=request.behind or "wait",
                relay=sink,
            )
        except (FluxError, CloneError) as error:
            # Only a target that binds to the clone (the Kafka target) refuses after the clone is made.
            if (
                sink is None
                or not callable(getattr(sink, "bind", None))
                or not plan.target.exists()
            ):
                raise
            raise _where_the_clone_is(error, plan.target, request) from None
    finally:
        try:
            if sink is not None:
                sink.close()
        finally:
            try:
                if broker is not None:
                    # After the target is closed, so the producer is not left talking to a broker that
                    # is gone; and whatever the close did, the broker is removed.
                    broker.remove()
            finally:
                signals.close()
    document = report.as_document()
    document.update({"cloneDir": str(plan.target), "runId": run_id})
    if plan.scale is not None:
        # Present only for a sized start, so the document of an unsized one is what it was.
        document["scale"] = plan.scale
    return StageResult(stage="clone-up", exit_code=0, _artifacts=document)


_LOCAL_FIRST_ADDRESS = "kafka:127.0.0.1:9092"


def _local_broker_cannot_take(name: str, value: str) -> bool:
    """Whether the ``--to-opt`` *name* asks for something the local broker does not have.

    A login, TLS, a registry, and more replicas than its one node.
    """
    if name == "replication-factor":
        return value.strip() != "1"
    return (
        name == "security-protocol"
        or name.startswith(("sasl-", "mtls-", "oauth-", "ssl-"))
        or name == "registry"
        or name.startswith("registry-")
    )


def _first_target(request: "_UpRequest", open_target: Callable[..., Any]) -> Any:
    """The target a request names, opened and checked, with nothing contacted; ``None`` for none.

    For ``--local`` it is the Kafka target at a stand-in address: the options and the audience
    gate are checked with it, before any broker is started.
    """
    if request.local:
        return open_target(_LOCAL_FIRST_ADDRESS, options=request.to_options)
    if request.to is None:
        return None
    return open_target(request.to, options=request.to_options)


def _confirmed_local_broker(request: "_UpRequest", *, detached: bool = False) -> Any:
    """The broker of ``--local`` and what it will do, once Docker is there and it is agreed.

    Nothing is started. A detached start asks here, in the process the person is at, and the child
    that runs the clone starts the broker, with a name of its own: the text shows ``<run>`` where
    that name will be.
    """
    from flux_engine.clone._local_broker import LocalBroker

    if request.confirm_local is None:
        raise CloneUsageError(
            "--local starts a Docker container, and nothing was given to ask whether that is "
            "wanted: use the command line, which asks, or --yes"
        )
    broker = LocalBroker()
    plan = broker.prepare()
    text = plan.text.replace(broker.run, "<run>") if detached else plan.text
    if not request.confirm_local(text):
        raise CloneUsageError(
            "not started: the local broker was declined, and no container was started"
        )
    return broker, plan


def _where_the_clone_is(error: Exception, target: Path, request: "_UpRequest") -> Exception:
    """*error* with where the clone is and how to go on, when a target refused it after the clone was made.

    The clone is valid and resumable (a refusal at the target leaves it at the tick it had), and
    running ``up`` into the same directory again would be refused as not empty.
    """
    if request.local:
        # The broker was removed with the run, and a resume with --local is refused.
        again = (
            f"fluxsim clone resume {target} --ticks N --to kafka:HOST:PORT (and the same --to-opt) "
            "on a broker of your own; the local broker is gone"
        )
    else:
        again = f"fluxsim clone resume {target} --ticks N --to {request.to} (and the same --to-opt)"
    said = f"the clone was made at {target} and holds what it had; after the cause is dealt with: {again}"
    if isinstance(error, FluxError):
        return FluxError(error.code, f"{error.detail}; {said}" if error.detail else said)
    return type(error)(f"{error}; {said}")


def _bundle_facts(bundle: Union[str, Path, None], profile: Union[str, Path, None]) -> Any:
    """The digest of what a clone would be made of, the badge it would carry, and its profile's digest.

    The demo world is the files the engine ships, as shipped. A bundle is opened (the refusals of
    ``fluxsim run`` for a directory that is no bundle, and for a pin the run is not given the
    profile of), and its digest is taken over every file the loader read, so any edit to the
    bundle moves it.
    """
    from flux_engine.clone.badge import badge_of_pin
    from flux_engine.core.canonical import sha256_hex
    from flux_engine.core.digest import digest_of_document

    if bundle is None:
        from flux_engine.clone.demo import demo_files

        shipped = {entry.name: sha256_hex(entry.data) for entry in demo_files()}
        return digest_of_document(shipped, subject="demo world").value, badge_of_pin(False), None
    from flux_engine.seam.profile import require_profile
    from flux_engine.seam.resolve import load_bundle, profile_reference

    loaded = load_bundle(Path(bundle))
    pinned = False
    profile_digest: Optional[str] = None
    for simulation_id in loaded.simulation_ids():
        pin = profile_reference(loaded.simulation(simulation_id), where=simulation_id)
        held = require_profile(
            pin, Path(profile) if profile is not None else None, where=simulation_id
        )
        pinned = pinned or pin is not None
        if held is not None:
            profile_digest = held.digest.value
    return (
        digest_of_document(
            {name: sha256_hex(data) for name, data in loaded.file_bytes.items()},
            subject="bundle",
        ).value,
        badge_of_pin(pinned),
        profile_digest,
    )


@dataclass(frozen=True)
class UpOptions:
    """The arguments of a start besides its bundle, as :func:`up_plan_stage` takes them."""

    ticks: Optional[int] = None
    until: Optional[str] = None
    clone_dir: Union[str, Path, None] = None
    tick: Optional[str] = None
    pace: Optional[str] = None
    state_dir: Union[str, Path, None] = None
    profile: Union[str, Path, None] = None
    scale: Any = None


def up_plan_stage(
    bundle: Union[str, Path, None] = None, options: Optional[UpOptions] = None
) -> StageResult:
    """What ``up`` with ``detach=True`` and the same arguments would start, and nothing written.

    *options* holds the rest of the arguments of the start (:class:`UpOptions`). It refuses what
    the start would refuse before it does any work (:func:`_check_up`: the stop condition, the
    pace, the tick, an ``until``, a clone directory that holds anything; and that a detached start
    is possible here), and that *bundle* opens or is the demo world. The artifacts name the clone
    directory and state directory, the tick length, the world (``demo`` or ``bundle``), the digest
    of what the clone would be made of (``bundleDigest``), its ``badge`` and the digest of the
    profile it is made with (``profileDigest``, ``None`` when the bundle pins none) and the size of
    its genesis (``scale``, plain text, ``None`` when it is given none) and the rows its emits
    declare at that size (``declaredRows``; the genesis holds more, since the tables derived from a
    history are not declared). The bundle is resolved and scaled to take that, so a size the world
    cannot hold (a key column left fewer than two values, a layout left too small) is refused here
    with the code the genesis would refuse it with, and nothing is planned or written. A surface
    that shows a plan before it starts one calls this.
    """
    chosen = options or UpOptions()

    def work() -> StageResult:
        request = _UpRequest(
            bundle,
            chosen.ticks,
            chosen.until,
            chosen.clone_dir,
            chosen.tick,
            chosen.pace,
            None,
            True,
            chosen.state_dir,
            None,
            chosen.profile,
            False,
            chosen.scale,
        )
        plan = _check_up(request)
        _require_detach_possible()
        _fluxsim()
        digest, badge, profile_digest = _bundle_facts(bundle, chosen.profile)
        declared = _declared_rows(bundle, plan.scale)
        return StageResult(
            stage="clone-up-plan",
            exit_code=0,
            _artifacts={
                "cloneDir": str(plan.target),
                "stateDir": str(plan.state),
                "tickMs": plan.tick_ms,
                "world": "demo" if bundle is None else "bundle",
                "bundleDigest": digest,
                "badge": badge,
                "profileDigest": profile_digest,
                "scale": plan.scale,
                "declaredRows": declared,
            },
        )

    return _guarded("clone-up-plan", work)


def _declared_rows(bundle: Union[str, Path, None], scale: Optional[str]) -> int:
    """The rows the emits of *bundle* (the demo world when ``None``) declare at *scale*.

    Nothing is planned, drawn or kept: the bundle is resolved and scaled, so a size the world cannot
    hold is refused here with the code the genesis would refuse it with. The genesis holds more than
    this, since the tables derived from a history are not declared (about twice as many for the
    demo world), and a history can hold fewer than it declares.
    """
    import tempfile

    from flux_engine.stages.pipeline import declared_rows_at

    if bundle is not None:
        return declared_rows_at(bundle, scale)
    from flux_engine.clone.demo import save_demo

    with tempfile.TemporaryDirectory(prefix="fluxsim-size-") as held:
        save_demo(Path(held) / "bundle")
        return declared_rows_at(Path(held) / "bundle", scale)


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


def _detached_argv(request: _UpRequest, plan: _UpPlan) -> List[str]:
    """The arguments of the ``fluxsim clone up`` a detached start runs.

    Every flag that takes a value is one argument, ``--flag=value``, so a value that starts with a
    dash (an ``until`` or a path) is a value, never another flag. The bundle comes after ``--``.
    """
    argv: List[str] = [
        _fluxsim(),
        "clone",
        "up",
        f"--clone-dir={plan.target}",
        f"--state-dir={plan.state}",
    ]
    for flag, value in (
        ("--tick", request.tick),
        ("--pace", request.pace),
        ("--behind", request.behind),
        ("--profile", None if request.profile is None else str(request.profile)),
        ("--ticks", None if request.ticks is None else str(request.ticks)),
        ("--until", request.until),
        ("--scale", plan.scale),
    ):
        if value is not None:
            argv.append(f"{flag}={value}")
    if request.local:
        # The person was asked in this process; the child has no terminal, and it starts the
        # broker, owns it while the clone runs and removes it when it ends.
        argv += ["--local", "--yes"]
    if request.to is not None:
        if request.to == "-":
            raise CloneUsageError("a detached clone has no standard output to relay rows to")
        argv.append(f"--to={request.to}")
    if request.to is not None or request.local:
        for name, value in sorted((request.to_options or {}).items()):
            argv.append(f"--to-opt={name}={value}")
    if request.bundle is not None:
        # After `--`, so a bundle named like a flag is a path, never a flag.
        argv += ["--", str(request.bundle)]
    return argv


def _require_detach_possible() -> None:
    """Refuse a detached start this system or build cannot make, before any work."""
    if sys.platform == "win32":  # pragma: no cover - the CI matrix runs Linux and macOS
        raise CloneUsageError(
            "a detached clone is steered through a file lock that Windows does not give"
        )
    if not _up_command_available():
        raise CloneUsageError(
            "detach starts `fluxsim clone up`, which this build does not have; run the clone "
            "to a stop condition with ticks or until instead"
        )


def _detached(request: _UpRequest, plan: _UpPlan) -> StageResult:
    import tempfile

    _require_detach_possible()
    if request.to is not None and request.to.startswith("kafka:"):
        # The options are checked here, so a password given by mistake is refused and never
        # reaches the child's argument list, which the process table shows.
        from flux_engine.clone.targets import open_target

        open_target(request.to, options=request.to_options).close()
    if request.local:
        # Checked and agreed here, where the person is; nothing is started in this process.
        from flux_engine.clone.targets import open_target

        _first_target(request, open_target).close()
        _confirmed_local_broker(request, detached=True)
    argv = _detached_argv(request, plan)
    with tempfile.TemporaryFile() as log:
        spawned = time.time_ns()
        process = _spawn_clone_up(argv, log)
        _await_first_ack(
            plan.target,
            process,
            _DETACH_WAIT_SECONDS + (_LOCAL_BROKER_WAIT_SECONDS if request.local else 0.0),
            log,
            spawned,
        )
    return StageResult(
        stage="clone-up",
        exit_code=0,
        _artifacts={
            "cloneDir": str(plan.target),
            "pid": getattr(process, "pid", None),
            "detached": True,
        },
    )
