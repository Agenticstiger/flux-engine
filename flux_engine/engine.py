# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Async engine facade -- the library entry point a host process imports.

Mirrors forge-cli's ``fluid_build.engine`` (Pulumi Automation API pattern):
one ``async def`` per stage, dispatching to the synchronous
:mod:`flux_engine.stages` functions via ``asyncio.to_thread`` so an
in-process consumer (a host application's backend, a hosted runner) never
blocks its event loop on a run that can take real wall-clock time.

Frozen kwarg names, from this module's first release forward: adding an
optional kwarg to any of these functions is not a breaking change,
renaming or removing one is. Every callable accepts an optional
``timeout: float | None`` -- when it fires the awaiter gets
``TimeoutError``, but (Python threads cannot be cancelled) the stage
thread keeps running in the background; this is the same soft-timeout
contract forge-cli's engine documents, not a hard kill.
A stage given ``on_event`` keeps offering its events to that callback after a timeout, until it ends;
raising from the callback is how a host stops it.

Every keyword the stage functions in :mod:`flux_engine.stages` accept is
accepted here too, and ``tests/engine`` asserts that pairing so the two
boundaries cannot drift apart again: a library host that could not sign a
fidelity record, or could not accept a declared-baseline drift, was
structurally confined to a subset of what the command line can do.

:func:`envelope` turns any result this module returns into the document
``fluxsim <stage> --json`` prints for it, with its ``formatVersion``
(:mod:`flux_engine.result_format`): a host that stores or forwards results
holds one versioned, schema-backed shape whether it called the library or
ran the command.

The clone callables (``clone_try``, ``clone_up``, ``clone_status``, ``clone_pause``,
``clone_resume``, ``clone_speed``, ``clone_stop``, ``clone_export``, ``clone_fork``,
``clone_entry_add``, ``clone_gc``) are the one way a surface reaches a living clone
(ADR 0045); their results are named ``clone-<verb>``.

Kernel packages (``core``, ``world``, ``runtime``, ``expr``, ``seam``) may
not import this module -- see the import-linter contract in
``pyproject.toml`` -- so nothing here is on any digest path; it is purely
an orchestration layer over :mod:`flux_engine.stages`.
"""

from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Mapping, Optional, Sequence, Union

from flux_engine.api.stages import StageResult, failure_result
from flux_engine.result_format import envelope
from flux_engine.stages.apply import apply as _apply_stage
from flux_engine.stages.plan import plan as _plan_stage
from flux_engine.stages.progress import EventSink
from flux_engine.stages.replay import replay as _replay_stage
from flux_engine.stages.run import run as _run_stage
from flux_engine.stages.sample import sample as _sample_stage
from flux_engine.stages.validate import validate as _validate_stage
from flux_engine.stages.validate import validate_grades as _validate_grades_stage

if TYPE_CHECKING:
    from flux_engine.concordance.sampling import SampleRequest

__all__ = [
    "apply",
    "clone_entry_add",
    "clone_export",
    "clone_fork",
    "clone_gc",
    "clone_pause",
    "clone_resume",
    "clone_speed",
    "clone_status",
    "clone_stop",
    "clone_try",
    "clone_up",
    "envelope",
    "plan",
    "replay",
    "run",
    "sample",
    "ship",
    "validate",
    "validate_grades",
    "verify",
]


def _verify_stage(*args: Any, **kwargs: Any) -> StageResult:
    """:func:`flux_engine.stages.verify.verify`, imported by the first call: a host that only plans needs none of it."""
    from flux_engine.stages.verify import verify as stage

    return stage(*args, **kwargs)


def _ship_stage(*args: Any, **kwargs: Any) -> StageResult:
    """:func:`flux_engine.stages.ship.ship`, imported by the first call, as :func:`_verify_stage` is."""
    from flux_engine.stages.ship import ship as stage

    return stage(*args, **kwargs)


async def _call(fn: Any, timeout: Optional[float], stage: str, /, **kwargs: Any) -> StageResult:
    # `timeout` is positional-only: with only
    # `fn` marked `/`, a future stage kwarg literally named ``timeout``
    # arriving through **kwargs would silently bind to this function's own
    # `timeout` parameter instead of forwarding to the stage call -- moving
    # the `/` past `timeout` closes that off structurally rather than by
    # convention.
    # The same failure boundary the CLI has. Without it, a stage that
    # raised -- a truncated receipt is a real one: present, so the file
    # check passes, and then `json.loads` raises -- reached a host's event
    # loop as a raw exception while the identical failure reached a CLI
    # caller as a typed envelope. `TimeoutError` is deliberately NOT
    # converted: it is this function's own contract (see the module
    # docstring), not a stage's outcome.
    coro = asyncio.to_thread(fn, **kwargs)
    try:
        if timeout is None:
            return await coro
        return await asyncio.wait_for(coro, timeout=timeout)
    except asyncio.TimeoutError:
        raise
    except Exception as error:  # noqa: BLE001 - the facade's outermost boundary
        return failure_result(stage, error)


async def validate(
    bundle_directory: Union[str, Path],
    *,
    tolerate_additive: bool = True,
    profile: Union[str, Path, None] = None,
    timeout: Optional[float] = None,
) -> StageResult:
    """``fluxsim validate``, off the event loop."""
    return await _call(
        _validate_stage,
        timeout,
        "validate",
        bundle_directory=bundle_directory,
        tolerate_additive=tolerate_additive,
        profile=profile,
    )


async def validate_grades(
    contract: Union[str, Path],
    profile: Union[str, Path],
    *,
    timeout: Optional[float] = None,
) -> StageResult:
    """``fluxsim validate --contract C --profile P``, off the event loop: the grade floor, before any bundle."""
    return await _call(
        _validate_grades_stage, timeout, "validate", contract=contract, profile=profile
    )


async def plan(
    bundle_directory: Union[str, Path],
    *,
    simulation_id: Optional[str] = None,
    state_dir: Union[str, Path, None] = None,
    zone: Optional[str] = None,
    jobs: int = 1,
    strict_coverage: bool = False,
    profile: Union[str, Path, None] = None,
    kernel: Optional[str] = None,
    stage: bool = True,
    scale: Any = None,
    timings: bool = False,
    allow_generators: Sequence[str] = (),
    generator_path: Optional[Path] = None,
    max_rows: Optional[int] = None,
    on_event: Optional[EventSink] = None,
    timeout: Optional[float] = None,
) -> StageResult:
    """``fluxsim plan``, off the event loop.

    *allow_generators* names the generator plugins the person allows to be imported (``--allow-generator``);
    to name the store a declared model is read from (``--generator-store``) pass a
    :class:`flux_engine.generators.sandbox.AllowedGenerators` built with ``store=``.
    *max_rows* is the rows each periodic emit may be estimated to derive (``--max-rows``).

    *on_event* is called with each progress event, in order, from the stage's own thread
    (:mod:`flux_engine.stages.progress`); an exception it raises fails the stage.
    """
    return await _call(
        _plan_stage,
        timeout,
        "plan",
        bundle_directory=bundle_directory,
        simulation_id=simulation_id,
        state_dir=state_dir,
        zone=zone,
        jobs=jobs,
        strict_coverage=strict_coverage,
        profile=profile,
        kernel=kernel,
        stage=stage,
        scale=scale,
        timings=timings,
        allow_generators=allow_generators,
        generator_path=generator_path,
        max_rows=max_rows,
        on_event=on_event,
    )


async def apply(
    bundle_directory: Union[str, Path],
    *,
    run_id: Optional[str] = None,
    simulation_id: Optional[str] = None,
    state_dir: Union[str, Path, None] = None,
    zone: Optional[str] = None,
    auto_plan: bool = True,
    jobs: int = 1,
    strict_coverage: bool = False,
    profile: Union[str, Path, None] = None,
    use_stage: bool = True,
    scale: Any = None,
    shard: Any = None,
    timings: bool = False,
    sink: Optional[str] = None,
    sink_options: Optional[Mapping[str, str]] = None,
    allow_generators: Sequence[str] = (),
    generator_path: Optional[Path] = None,
    max_rows: Optional[int] = None,
    on_event: Optional[EventSink] = None,
    timeout: Optional[float] = None,
) -> StageResult:
    """``fluxsim apply``, off the event loop.

    When this call generates the rows of a recorded plan, it holds the plan to the generator digests
    it records: one that this engine does not work out again is refused with ``FLX-2126``, as the
    command refuses it, and no argument turns that off. Rows that ``plan`` staged, and a committed
    run that is kept, are taken as they are.

    *allow_generators* names the generator plugins the person allows to be imported (``--allow-generator``);
    to name the store a declared model is read from (``--generator-store``) pass a
    :class:`flux_engine.generators.sandbox.AllowedGenerators` built with ``store=``.

    *on_event* is called with each progress event, in order, from the stage's own thread
    (:mod:`flux_engine.stages.progress`); an exception it raises fails the stage.
    """
    return await _call(
        _apply_stage,
        timeout,
        "apply",
        bundle_directory=bundle_directory,
        run_id=run_id,
        simulation_id=simulation_id,
        state_dir=state_dir,
        zone=zone,
        auto_plan=auto_plan,
        jobs=jobs,
        strict_coverage=strict_coverage,
        profile=profile,
        use_stage=use_stage,
        scale=scale,
        shard=shard,
        timings=timings,
        sink=sink,
        sink_options=sink_options,
        allow_generators=allow_generators,
        generator_path=generator_path,
        max_rows=max_rows,
        check_generator_digests=True,
        on_event=on_event,
    )


async def run(
    bundle_directory: Union[str, Path],
    *,
    simulation_id: Optional[str] = None,
    state_dir: Union[str, Path, None] = None,
    zone: Optional[str] = None,
    verify: bool = False,
    ship: bool = False,
    out_dir: Union[str, Path, None] = None,
    committed_slice: Optional[Dict[str, str]] = None,
    max_slice_bytes: Optional[int] = None,
    boundary_state: Optional[Dict[str, str]] = None,
    trust_owner_key: Optional[bytes] = None,
    update_golden: bool = False,
    reason: Optional[str] = None,
    allow_declared_baseline_drift: bool = False,
    signing_key: Optional[bytes] = None,
    trust_key: Optional[bytes] = None,
    committed_at: Optional[str] = None,
    sink: Optional[str] = None,
    sink_options: Optional[Mapping[str, str]] = None,
    jobs: int = 1,
    strict_coverage: bool = False,
    profile: Union[str, Path, None] = None,
    scale: Any = None,
    timings: bool = False,
    allow_generators: Sequence[str] = (),
    generator_path: Optional[Path] = None,
    most_rows: Optional[int] = None,
    max_rows: Optional[int] = None,
    on_event: Optional[EventSink] = None,
    timeout: Optional[float] = None,
) -> StageResult:
    """``fluxsim run`` (``plan`` + ``apply``, with ``--verify``/``--sink``/``--ship`` sugar), off the event loop.

    *allow_generators* names the generator plugins the person allows to be imported (``--allow-generator``);
    to name the store a declared model is read from (``--generator-store``) pass a
    :class:`flux_engine.generators.sandbox.AllowedGenerators` built with ``store=``.
    *most_rows* bounds the rows the plans hold before any is drawn; a plan above it raises
    ``PlannedRowsAboveCeiling``, which is not a ``FluxError`` and so is not turned into a result.

    *on_event* is called with each progress event, in order, from the stage's own thread
    (:mod:`flux_engine.stages.progress`); an exception it raises fails the stage.
    """
    return await _call(
        _run_stage,
        timeout,
        "run",
        bundle_directory=bundle_directory,
        simulation_id=simulation_id,
        state_dir=state_dir,
        zone=zone,
        verify=verify,
        ship=ship,
        out_dir=out_dir,
        committed_slice=committed_slice,
        max_slice_bytes=max_slice_bytes,
        boundary_state=boundary_state,
        trust_owner_key=trust_owner_key,
        update_golden=update_golden,
        reason=reason,
        allow_declared_baseline_drift=allow_declared_baseline_drift,
        signing_key=signing_key,
        trust_key=trust_key,
        committed_at=committed_at,
        sink=sink,
        sink_options=sink_options,
        jobs=jobs,
        strict_coverage=strict_coverage,
        profile=profile,
        scale=scale,
        timings=timings,
        allow_generators=allow_generators,
        generator_path=generator_path,
        most_rows=most_rows,
        max_rows=max_rows,
        on_event=on_event,
    )


async def verify(
    bundle_directory: Union[str, Path],
    *,
    run_id: str,
    state_dir: Union[str, Path, None] = None,
    update_golden: bool = False,
    reason: Optional[str] = None,
    committed_slice: Optional[Dict[str, str]] = None,
    max_slice_bytes: Optional[int] = None,
    boundary_state: Optional[Dict[str, str]] = None,
    trust_owner_key: Optional[bytes] = None,
    vectors_path: Union[str, Path, None] = None,
    allow_declared_baseline_drift: bool = False,
    signing_key: Optional[bytes] = None,
    trust_key: Optional[bytes] = None,
    profile: Union[str, Path, None] = None,
    sample: Optional[SampleRequest] = None,
    jobs: int = 1,
    held_out: Union[str, Path, None] = None,
    max_query_seconds: Optional[int] = None,
    max_query_memory: Optional[int] = None,
    statement: Union[str, Path, None] = None,
    statement_key: Union[str, Path, None] = None,
    scorecard_out: Union[str, Path, None] = None,
    timeout: Optional[float] = None,
) -> StageResult:
    """``fluxsim verify``, off the event loop.

    *held_out* is the held-out profile of the consumer queries, and *max_query_seconds* and
    *max_query_memory* raise the runtime ceilings of the query process (ADR 0028). *statement* is
    a signed privacy statement checked against the run with the public key at *statement_key*.
    *scorecard_out* is the file the scorecard is written to, instead of the run directory.
    """
    return await _call(
        _verify_stage,
        timeout,
        "verify",
        bundle_directory=bundle_directory,
        run_id=run_id,
        state_dir=state_dir,
        update_golden=update_golden,
        reason=reason,
        committed_slice=committed_slice,
        max_slice_bytes=max_slice_bytes,
        boundary_state=boundary_state,
        trust_owner_key=trust_owner_key,
        vectors_path=vectors_path,
        allow_declared_baseline_drift=allow_declared_baseline_drift,
        signing_key=signing_key,
        trust_key=trust_key,
        profile=profile,
        sample=sample,
        jobs=jobs,
        held_out=held_out,
        max_query_seconds=max_query_seconds,
        max_query_memory=max_query_memory,
        statement=statement,
        statement_key=statement_key,
        scorecard_out=scorecard_out,
    )


async def ship(
    bundle_directory: Union[str, Path],
    *,
    run_id: str,
    out_dir: Union[str, Path],
    state_dir: Union[str, Path, None] = None,
    committed_slice: Optional[Dict[str, str]] = None,
    max_slice_bytes: Optional[int] = None,
    boundary_state: Optional[Dict[str, str]] = None,
    trust_owner_key: Optional[bytes] = None,
    signing_key: Optional[bytes] = None,
    trust_key: Optional[bytes] = None,
    committed_at: Optional[str] = None,
    profile: Union[str, Path, None] = None,
    held_out: Union[str, Path, None] = None,
    max_query_seconds: Optional[int] = None,
    max_query_memory: Optional[int] = None,
    timeout: Optional[float] = None,
) -> StageResult:
    """``fluxsim ship``, off the event loop.

    *held_out* is the held-out profile of the consumer queries, and *max_query_seconds* and
    *max_query_memory* raise the runtime ceilings of the query process (ADR 0028).
    """
    return await _call(
        _ship_stage,
        timeout,
        "ship",
        bundle_directory=bundle_directory,
        run_id=run_id,
        out_dir=out_dir,
        state_dir=state_dir,
        committed_slice=committed_slice,
        max_slice_bytes=max_slice_bytes,
        boundary_state=boundary_state,
        trust_owner_key=trust_owner_key,
        signing_key=signing_key,
        trust_key=trust_key,
        committed_at=committed_at,
        profile=profile,
        held_out=held_out,
        max_query_seconds=max_query_seconds,
        max_query_memory=max_query_memory,
    )


async def replay(
    bundle_directory: Union[str, Path],
    *,
    run_id: str,
    assert_digest: str,
    simulation_id: Optional[str] = None,
    state_dir: Union[str, Path, None] = None,
    zone: Optional[str] = None,
    jobs: int = 1,
    allow_generators: Sequence[str] = (),
    generator_path: Optional[Path] = None,
    on_event: Optional[EventSink] = None,
    timeout: Optional[float] = None,
) -> StageResult:
    """``fluxsim replay --assert-digest``, off the event loop.

    *allow_generators* names the generator plugins the person allows to be imported (``--allow-generator``);
    to name the store a declared model is read from (``--generator-store``) pass a
    :class:`flux_engine.generators.sandbox.AllowedGenerators` built with ``store=``.

    *on_event* is called with each progress event, in order, from the stage's own thread
    (:mod:`flux_engine.stages.progress`); an exception it raises fails the stage.
    """
    return await _call(
        _replay_stage,
        timeout,
        "replay",
        bundle_directory=bundle_directory,
        run_id=run_id,
        assert_digest=assert_digest,
        simulation_id=simulation_id,
        state_dir=state_dir,
        zone=zone,
        jobs=jobs,
        allow_generators=allow_generators,
        generator_path=generator_path,
        on_event=on_event,
    )


async def sample(
    contract: Union[str, bytes],
    *,
    port: Optional[str] = None,
    rows: int = 100,
    seed: str = "0",
    as_of: Union[date, str, None] = None,
    input_streams: bool = True,
    view: str = "as-produced",
    principal: Optional[str] = None,
    deadline: Union[int, float, Decimal, None] = None,
    timeout: Optional[float] = None,
) -> StageResult:
    """``fluxsim sample``, off the event loop: rows with the shape of *contract*'s ports.

    *contract* is FLUID contract text, YAML or JSON; nothing else is read. *view* is
    ``"as-produced"`` or ``"protected"`` (the rows as each output port's policy lets a reader
    see them, ``FLX-3415`` when it cannot be applied), and *principal* names that reader and is
    accepted with the protected view only. *deadline* is seconds the sample may take, checked
    between chunks of rows (``FLX-3417``); *timeout* is this facade's soft wait, as for every
    stage. See :func:`flux_engine.sample.sample_contract`.
    """
    return await _call(
        _sample_stage,
        timeout,
        "sample",
        contract=contract,
        port=port,
        rows=rows,
        seed=seed,
        as_of=as_of,
        input_streams=input_streams,
        view=view,
        principal=principal,
        deadline=deadline,
    )


# -- living clones (ADR 0045) ---------------------------------------------------------------------
#
# The clone stages are imported by the call that uses one, so importing this module loads no clone
# code. Each result's ``stage`` is ``clone-<verb>``.


async def _clone_call(
    function: str, command: str, timeout: Optional[float], **arguments: Any
) -> StageResult:
    """Run *function* of :mod:`flux_engine.clone.stages` with *arguments*, off the event loop.

    The module is imported on the first call, and the result is named ``clone-<command>``.
    """
    from flux_engine.clone import stages

    return await _call(getattr(stages, function), timeout, f"clone-{command}", **arguments)


async def clone_try(
    bundle: Union[str, Path, None] = None,
    *,
    ticks: int = 10,
    rows: int = 3,
    tick: Optional[str] = None,
    timeout: Optional[float] = None,
    profile: Union[str, Path, None] = None,
    scale: Union[str, int, float, None] = None,
) -> StageResult:
    """``fluxsim clone try``, off the event loop: a clone's first ticks, then gone.

    With no *bundle*, the built-in demo world. *ticks* is how many ticks to run, *rows* how many
    rows of each stream and tick the result holds, and *tick* a tick length such as ``PT6H``.
    *profile* is the profile document the bundle's Simulation pins, when it pins one, as ``run``
    takes it. *scale* sizes the genesis as ``run`` takes it (``--scale``): every emit's rows and
    every key column's span together; a try still refuses a genesis of more than a million rows.
    The result's ``artifacts["ticks"]`` holds one :class:`~flux_engine.api.clone.CloneTick` per
    tick.
    """
    return await _clone_call(
        "try_stage",
        "try",
        timeout,
        bundle=bundle,
        ticks=ticks,
        rows=rows,
        tick=tick,
        profile=profile,
        scale=scale,
    )


async def clone_up(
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
    timeout: Optional[float] = None,
    profile: Union[str, Path, None] = None,
    scale: Union[str, int, float, None] = None,
) -> StageResult:
    """``fluxsim clone up``, off the event loop: run *bundle*'s genesis and start a clone of it.

    With no *bundle*, the built-in demo world, written under *state_dir*. *profile* is the profile
    document the bundle's Simulation pins, when it pins one, as ``run`` takes it. *scale* sizes the
    genesis run as ``run`` takes it (``--scale``): every emit's rows and every key column's span
    together.

    A clone that runs on outlives a call (a facade call runs in a worker thread, its *timeout*
    only stops the waiting, and no signal handler can be set there), so without *detach* one of
    *ticks* and *until* is needed and the clone runs to it inside the call. With ``detach=True``
    the clone is started as a child process (``fluxsim clone up``, a list of arguments, never a
    shell) and the call returns once that process has acknowledged its first request slot; from
    then on the clone is steered with :func:`clone_pause`, :func:`clone_resume`,
    :func:`clone_speed` and :func:`clone_stop`. *clone_dir* defaults to a directory named from the
    bundle's Simulation under *state_dir* (``.flux`` by default), where the genesis run is kept too.
    """
    return await _clone_call(
        "up_stage",
        "up",
        timeout,
        bundle=bundle,
        ticks=ticks,
        until=until,
        clone_dir=clone_dir,
        tick=tick,
        pace=pace,
        behind=behind,
        detach=detach,
        state_dir=state_dir,
        profile=profile,
        scale=scale,
    )


async def clone_status(
    clone_dir: Union[str, Path], *, timeout: Optional[float] = None
) -> StageResult:
    """``fluxsim clone status``, off the event loop: one reading of a clone.

    ``artifacts["view"]`` is a :class:`~flux_engine.api.clone.CloneView`. Reading it takes no lock
    apart from the liveness probe, which asks for the writer lock without blocking and drops it at
    once.
    """
    return await _clone_call("status_stage", "status", timeout, clone_dir=clone_dir)


async def clone_pause(
    clone_dir: Union[str, Path],
    *,
    surface: str = "api",
    wait: float = 5.0,
    timeout: Optional[float] = None,
) -> StageResult:
    """``fluxsim clone pause``: ask the running clone to commit the tick in hand, checkpoint and wait.

    The request goes through the clone's control file; *wait* is how many seconds to wait for the
    writer's acknowledgement (above 0 and at most 600, else a usage error) and *surface* names who
    asked (``api``, ``cli``, ``tui`` or ``mcp``).
    ``artifacts["control"]`` is a :class:`~flux_engine.api.clone.CloneControlResult`. A system
    without ``fcntl`` (Windows) refuses with a usage error.
    """
    return await _clone_call(
        "control_stage",
        "pause",
        timeout,
        verb="pause",
        clone_dir=clone_dir,
        pace=None,
        surface=surface,
        wait=wait,
    )


async def clone_resume(
    clone_dir: Union[str, Path],
    *,
    from_genesis: bool = False,
    ticks: Optional[int] = None,
    until: Optional[str] = None,
    pace: Optional[str] = None,
    behind: Optional[str] = None,
    surface: str = "api",
    wait: float = 5.0,
    timeout: Optional[float] = None,
) -> StageResult:
    """``fluxsim clone resume``, told apart by the directory's writer lock.

    A clone a process runs is asked to run on (un-paused if paused). A clone no process runs is
    resumed from its latest checkpoint, or from genesis with ``from_genesis=True``, and stepped to
    *ticks* or *until*, one of which it needs.
    """
    return await _clone_call(
        "resume_stage",
        "resume",
        timeout,
        clone_dir=clone_dir,
        from_genesis=from_genesis,
        ticks=ticks,
        until=until,
        pace=pace,
        behind=behind,
        surface=surface,
        wait=wait,
    )


async def clone_speed(
    clone_dir: Union[str, Path],
    *,
    pace: str,
    surface: str = "api",
    wait: float = 5.0,
    timeout: Optional[float] = None,
) -> StageResult:
    """``fluxsim clone speed``: the running clone takes a new *pace* within 200 ms, from a new anchor."""
    return await _clone_call(
        "control_stage",
        "speed",
        timeout,
        verb="speed",
        clone_dir=clone_dir,
        pace=pace,
        surface=surface,
        wait=wait,
    )


async def clone_stop(
    clone_dir: Union[str, Path],
    *,
    surface: str = "api",
    wait: float = 5.0,
    timeout: Optional[float] = None,
) -> StageResult:
    """``fluxsim clone stop``: the running clone commits the tick in hand, checkpoints and exits."""
    return await _clone_call(
        "control_stage",
        "stop",
        timeout,
        verb="stop",
        clone_dir=clone_dir,
        pace=None,
        surface=surface,
        wait=wait,
    )


async def clone_export(
    clone_dir: Union[str, Path],
    *,
    to: Union[str, Path],
    through: Optional[int] = None,
    bundle_dir: Union[str, Path, None] = None,
    state_dir: Union[str, Path, None] = None,
    timeout: Optional[float] = None,
) -> StageResult:
    """``fluxsim clone export``: write a clone, as of a tick, as a run under *to*.

    The clone is checked first, and one that does not hold is refused (exit code 1). The run is
    ``<to>/runs/<run id>`` and ``fluxsim verify`` takes it. ``artifacts`` is the export report's
    document: ``runId``, ``runDir``, the digests, ``rows``, ``leftOut``, ``eventsLeftOut``, the events of
    each stream about changes another stream of the history has not recorded yet, and
    ``statisticalAlarms``, the statistical lines of the clone's verify that fail, which warn and
    refuse nothing.
    """
    return await _clone_call(
        "export_stage",
        "export",
        timeout,
        clone_dir=clone_dir,
        to=to,
        through=through,
        bundle_dir=bundle_dir,
        state_dir=state_dir,
    )


async def clone_fork(
    clone_dir: Union[str, Path],
    *,
    clone_dir_new: Union[str, Path],
    at: Optional[int] = None,
    ttl: Optional[str] = None,
    bundle_dir: Union[str, Path, None] = None,
    state_dir: Union[str, Path, None] = None,
    timeout: Optional[float] = None,
) -> StageResult:
    """``fluxsim clone fork``: a new clone that holds the first *at* ticks of *clone_dir*.

    *at* defaults to the committed tick. *ttl* is a fixed ISO 8601 duration that marks when the
    fork may be collected; only :func:`clone_gc` removes it. ``artifacts`` is the fork report's
    document: ``cloneId``, ``parent``, ``tick``, ``head``, ``expires``, ``cloneDir`` and
    ``statisticalAlarms``, the statistical lines of the parent's verify that fail, which warn and refuse nothing.
    """
    return await _clone_call(
        "fork_stage",
        "fork",
        timeout,
        clone_dir=clone_dir,
        clone_dir_new=clone_dir_new,
        at=at,
        ttl=ttl,
        bundle_dir=bundle_dir,
        state_dir=state_dir,
    )


async def clone_entry_add(
    clone_dir: Union[str, Path],
    *,
    parameter: str,
    group: Optional[Mapping[str, str]] = None,
    value: Any,
    bundle_dir: Union[str, Path, None] = None,
    state_dir: Union[str, Path, None] = None,
    timeout: Optional[float] = None,
) -> StageResult:
    """``fluxsim clone entry add``: give a clone no process runs an entry, from its next tick.

    *parameter* is a key of the Simulation's ``spec.clone.open``, *group* a level for each column
    of its ``by``, and *value* a multiplier in thousandths or a transition row in millionths. The
    kernel checks it against its bounds and writes it, pulled back when a row is past its cap.
    ``artifacts`` is the report's document: ``status``, ``reason``, ``entry``, ``divergence``,
    ``from``. A refused entry writes nothing and is exit code 1.
    """
    return await _clone_call(
        "entry_stage",
        "entry-add",
        timeout,
        clone_dir=clone_dir,
        parameter=parameter,
        group=group,
        value=value,
        bundle_dir=bundle_dir,
        state_dir=state_dir,
    )


async def clone_gc(
    paths: Sequence[Union[str, Path]],
    *,
    dry_run: bool = False,
    timeout: Optional[float] = None,
) -> StageResult:
    """``fluxsim clone gc``: remove the forks under *paths* whose expiry has passed.

    Each path is a clone directory or a folder of them. With *dry_run* nothing is removed.
    ``artifacts`` is the sweep report's document: ``removed``, ``kept`` and ``notExpired``.
    """
    return await _clone_call("gc_stage", "gc", timeout, paths=paths, dry_run=dry_run)
