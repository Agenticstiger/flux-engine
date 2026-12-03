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
from flux_engine.stages.ship import ship as _ship_stage
from flux_engine.stages.validate import validate as _validate_stage
from flux_engine.stages.verify import verify as _verify_stage

if TYPE_CHECKING:
    from flux_engine.concordance.sampling import SampleRequest

__all__ = ["apply", "envelope", "plan", "replay", "run", "sample", "ship", "validate", "verify"]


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

    *allow_generators* names the generator plugins the person allows to be imported (``--allow-generator``).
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

    *allow_generators* names the generator plugins the person allows to be imported (``--allow-generator``).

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

    *allow_generators* names the generator plugins the person allows to be imported (``--allow-generator``).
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
    timeout: Optional[float] = None,
) -> StageResult:
    """``fluxsim verify``, off the event loop.

    *held_out* is the held-out profile of the consumer queries, and *max_query_seconds* and
    *max_query_memory* raise the runtime ceilings of the query process (ADR 0028).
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
    )


async def ship(
    bundle_directory: Union[str, Path],
    *,
    run_id: str,
    out_dir: Union[str, Path],
    state_dir: Union[str, Path, None] = None,
    committed_slice: Optional[Dict[str, str]] = None,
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

    *allow_generators* names the generator plugins the person allows to be imported (``--allow-generator``).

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
