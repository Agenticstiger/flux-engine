# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""One emit's rows generated in several processes, byte for byte as one process makes them.

SEAM-FIDELITY-SPEC §1 addresses every generator draw by its row and column,
never by the order the generator reaches it, so rows ``i`` to ``j`` are the
same rows in whichever process they are made. A run with more than one job
cuts its row range into slices, has a pool of worker processes generate,
render and frame each slice, and joins the framed lines in row order. The
lines are what an ``outputDigest`` covers (KERNEL-SPEC §8), so joining them
in order is all it takes for the digest, and every byte the run writes, to
be what one job gives. A slice comes back as one block, its framed lines
joined into one ``bytes`` object (:func:`~flux_engine.seam.emit.frame_block`),
so a slice of forty thousand rows is one object to pickle, send and unpickle.

The pattern is borrowed from tpchgen-rs (Apache-2.0), which generates TPC-H
data as independent, deterministic parts in parallel and stays byte-identical
with the reference generator. Here the parts are row slices and the pool is
the standard library's :class:`concurrent.futures.ProcessPoolExecutor`.

**One pool per run.** A run starts its pool once and submits the slices of
every emit that is worth workers together, so the workers move from one emit
to the next without idling and without being started again. A slice names the
emit it belongs to. Joining is per emit in declared order, so refusals keep the
order one process gives them. The idea, one reusable executor that outlives a
single call, is loky's (BSD-3-Clause); it is a pattern here and no dependency.

**Started before the plans exist.** The pool is started right after the bundle
is loaded (:class:`EarlyPool`), sized from the rows the emits declare, and its
workers start while this process compiles, simulates and plans. A pool starts a
worker as a task is submitted to it (CPython's ``ProcessPoolExecutor``), so the
pool is given one first task a worker, and each waits until the run's plans are
handed over; none can end before every worker has started, so every submit
starts one. The plans are handed over once (:meth:`FramedPool.bind`): pickled
once, and one copy a worker put on a queue the workers were given when they
started, as the pool's own queues are; each worker takes one copy, the first
time it needs the plans, and never another. A guess that does not match the
workers the plans call for costs the early pool, never a byte: the run then
starts a pool as it would have without one.

Workers start from a ``forkserver`` where the platform has one (every POSIX
system), with the engine imported once in the server so that a worker is a fork
of an interpreter that already holds it, and with ``spawn`` elsewhere. Either way
a worker is never a ``fork`` of this process, which may be running threads. A
worker still costs something to start, so an emit smaller than
:data:`MIN_ROWS_PER_JOB` rows per job is generated in this process instead.
A worker starts with the current directory off its import path, and it ends when
the process that started it ends, even one that was killed.

Refusals keep their order. One process generates every row of an emit
before it renders any, so a generation refusal anywhere comes before a
rendering refusal anywhere, and within each kind the lowest row comes
first. The join applies the same rule to the slices' outcomes, and raises
the refusal again in this process with its own code and message.
"""

from __future__ import annotations

import os
import pickle
import sys
import threading
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from decimal import setcontext
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Dict,
    Iterator,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
)

from flux_engine.core import kernel2
from flux_engine.core.errors import ErrorCode, FluxError, is_registered
from flux_engine.core.errors import get as get_code
from flux_engine.core.rng import kernel_context
from flux_engine.core.seedtree import SeedTreeRoot
from flux_engine.generator import memo_check
from flux_engine.generator.associations import pairings_of, seed_pairings
from flux_engine.generator.dates import DatesTally
from flux_engine.generator.history import hand_chains, seed_chains
from flux_engine.generator.periods import PeriodLayout, warm_history_rows
from flux_engine.generator.projections import chain_of, sources_of
from flux_engine.generator.relations import RelationReader, history_pick_of
from flux_engine.generator.rows import GeneratorPlan, generate_row_slice, written_rows
from flux_engine.generator.rules import new_tally
from flux_engine.seam.contract import CompiledExpose
from flux_engine.seam.emit import block_lines, frame_block
from flux_engine.stages._prewarm import (
    children_keep_the_working_directory_off_their_path,
    children_start_safe,
    children_without_the_working_directory,
    cpu_jobs,
    pool_context,
)
from flux_stats.integers import is_int_at_least

if TYPE_CHECKING:
    from flux_engine.generator.handover import Tables

__all__ = [
    "MIN_ROWS_PER_JOB",
    "EarlyPool",
    "FramedEmit",
    "FramedPool",
    "cpu_jobs",
    "early_pool",
    "framed_pool",
    "generate_framed",
    "map_in_pool",
    "pooled_rows",
    "require_jobs",
    "reserve_workers",
    "run_pool",
    "workers_for",
]

#: The fewest rows a worker process is started for.
MIN_ROWS_PER_JOB = 4096

#: Slices per worker. More than one, so that one slow slice does not leave
#: the other workers idle at the end of the run.
_SLICES_PER_WORKER = 4

#: ``ProcessPoolExecutor`` refuses more workers than this on Windows.
_WINDOWS_MAX_WORKERS = 61

#: How long a pool that has shut down waits for each copy of the plans no worker took. The
#: copies are already queued in this process, so only a worker killed while it read one
#: can make a read wait this long; it bounds that case, and no other case waits at all.
_TAKE_BACK_SECONDS = 5.0

Rows = Tuple[Tuple[Any, ...], ...]


def require_jobs(jobs: int) -> int:
    """*jobs* if it is a usable job count; ``ValueError`` otherwise."""
    if not is_int_at_least(jobs, 1):
        raise ValueError(f"jobs must be a positive integer, got {jobs!r}")
    return jobs


def _platform_max_workers() -> int:
    """The most workers one pool may have here."""
    return _WINDOWS_MAX_WORKERS if sys.platform == "win32" else sys.maxsize


def workers_for(rows: int, jobs: int) -> int:
    """How many worker processes an emit of *rows* rows gets under *jobs*; 1 is this one.

    Never more than one per CPU: generating rows is CPU-bound, so a process
    beyond that only adds a start-up cost, and a job count typed with an
    extra digit cannot start thousands of processes.
    """
    cap = min(require_jobs(jobs), cpu_jobs(), _platform_max_workers())
    if not _children_keep_the_working_directory_off_their_path():
        return 1
    return max(1, min(cap, rows // MIN_ROWS_PER_JOB))


_children_keep_the_working_directory_off_their_path = (
    children_keep_the_working_directory_off_their_path
)
_children_without_the_working_directory = children_without_the_working_directory


class _WorkerBudget:
    """The worker processes every run in this process may have at once: one per CPU.

    Only workers are counted. A run that makes its rows itself, in its own
    process, reserves nothing.

    Runs that share a process (a host running several through the async
    facade) would otherwise each start a full pool, and together run several
    workers per CPU. A run takes the workers it asks for or what is left,
    whichever is fewer, and gives them back when its emit is done. One left
    with fewer than two makes its rows itself rather than wait, so no run
    ever blocks on another.

    A run's pool (:func:`framed_pool`) takes its workers from this one count,
    so the pools of runs that share a process never add up to more than one
    worker per CPU.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._in_use = 0

    def take(self, wanted: int) -> int:
        """Reserve up to *wanted* workers: how many were reserved, 0 when fewer than two were left."""
        with self._lock:
            granted = min(wanted, cpu_jobs() - self._in_use)
            if granted < 2:
                return 0
            self._in_use += granted
            return granted

    def give(self, reserved: int) -> None:
        """Give back *reserved* workers that :meth:`take` reserved."""
        if reserved:
            with self._lock:
                self._in_use -= reserved

    @contextmanager
    def reserve(self, wanted: int) -> Iterator[int]:
        reserved = self.take(wanted)
        try:
            # With nothing reserved, this process makes the rows.
            yield reserved or 1
        finally:
            self.give(reserved)


_BUDGET = _WorkerBudget()


def reserve_workers(wanted: int) -> AbstractContextManager[int]:
    """Reserve up to *wanted* workers for one emit: ``with reserve_workers(n) as workers:``.

    *workers* is how many to start, and 1 means this process makes the rows
    (see :class:`_WorkerBudget`).
    """
    return _BUDGET.reserve(wanted)


def _slices(rows: int, count: int) -> List[Tuple[int, int]]:
    """``[start, stop)`` bounds cutting ``range(rows)`` into at most *count* slices, in order."""
    step = max(1, -(-rows // max(1, count)))
    return [(start, min(start + step, rows)) for start in range(0, rows, step)]


@dataclass(frozen=True)
class _SliceOutcome:
    """What a worker hands back for one slice: its framed lines, or where it stopped.

    The rows themselves stay in the worker unless the caller asks for them.
    Nothing downstream of the lines reads them (the digest, the file, a sink and
    the verdicts are all over the lines), and carrying a few million Decimal and
    date objects across a pipe, to be unpickled by one process, was the serial
    part of a parallel run. The lines come back joined, as one block, for the
    same reason: one ``bytes`` object a slice, where a tuple of lines was one
    object a row for this process to unpickle, gather and join again.

    A refusal travels as its catalog entry and detail. The parent raises it
    again from its own entry for that code, so its error is the very code
    object one process would have raised, and from the carried entry when
    its catalog has none: the catalog fills by import, and a worker may have
    imported a module the parent never does.
    """

    rows: Rows = ()
    #: The slice's framed lines, in row order, joined (:func:`~flux_engine.seam.emit.frame_block`).
    block: bytes = b""
    #: How many lines *block* holds: the slice's rows.
    count: int = 0
    #: What the slice's rows came to for the facts of ``lifetimes`` and ``within`` that carry a
    #: target, and for the rules that generate a share of violations, when the emit has either
    #: (ADR 0024 section 7, EXPR-SPEC-2 section 7); the join adds the slices' counts.
    dates: Optional[DatesTally] = None
    generation_refusal: Optional[Tuple[ErrorCode, str]] = None
    framing_refusal: Optional[Tuple[ErrorCode, str]] = None


def _first_refusal(outcomes: Sequence[_SliceOutcome]) -> Optional[Tuple[ErrorCode, str]]:
    """The refusal one process would have raised: any generation one first, by row."""
    for outcome in outcomes:
        if outcome.generation_refusal is not None:
            return outcome.generation_refusal
    for outcome in outcomes:
        if outcome.framing_refusal is not None:
            return outcome.framing_refusal
    return None


#: A worker's copy of what it serves: set by :func:`_start_worker`, and by :func:`_take_run`
#: once the run's plans are handed over.
_WORKER: Dict[str, Any] = {}

#: One emit as a worker holds it: its plan and its compiled expose.
_EmitJob = Tuple[GeneratorPlan, CompiledExpose]


def _start_worker(handover: Any, takers: Any, check_memos: bool) -> None:
    _exit_with_parent()
    # The pipeline evaluates a run in the kernel's decimal context; a new
    # process starts in Python's default one, so install the kernel's here.
    setcontext(kernel_context())
    # The parent's FLUX_CHECK_MEMOS switch, whichever way the worker was started.
    memo_check.check_memos(check_memos)
    _WORKER.update(handover=handover, takers=takers)


def _await_run() -> None:
    """A worker's first task: wait until the run's plans are handed over, then take them in."""
    _take_run()


def _take_run() -> None:
    """Take one copy of the run's plans off the hand-over queue, once in this worker's life.

    ``None`` in its place is the pool closing before the run reached its rows: there is
    nothing to take, and the worker is free to stop. A worker that could not take its
    copy in raises why on every slice it is handed, since no second copy comes for it.
    """
    if "emits" in _WORKER or _WORKER.get("closed"):
        return
    failure = _WORKER.get("failure")
    if failure is not None:
        raise failure
    try:
        # Counted before it is read, so the pool never waits for a copy no worker left.
        _WORKER["takers"].release()
        data = _WORKER["handover"].get()
        if data is None:
            _WORKER["closed"] = True
            return
        emits, root, pairings, chains, tables = pickle.loads(data)
        # An association that holds each pair once is worked out once, by the process that
        # starts the pool, and every worker holds it as that process does (ADR 0039).
        seed_pairings(pairings)
        # A history's version layout reads every entity, so it too is worked out once, there,
        # and a worker holds it as that process does (ADR 0017, the amendment of 2026-11-28).
        seed_chains(chains)
        # The rest of the tables a run reads over a whole parent are worked out there once too.
        from flux_engine.generator import handover

        handover.seed(tables)
    except BaseException as error:
        _WORKER["failure"] = error
        raise
    _WORKER.update(emits=emits, root=root)


def _exit_with_parent() -> None:
    """End this worker when the process that started it ends, however it ends.

    A pool's shutdown stops its workers, but a parent that is killed (the
    out-of-memory killer, SIGKILL, an unhandled SIGTERM) never shuts its
    pool down, and its workers would wait on the call queue for ever: each
    of them holds the queue's write end as well, so no end of file comes.
    The sentinel multiprocessing gives every child it starts becomes ready
    when the parent exits.
    """
    import multiprocessing
    from multiprocessing.connection import wait

    parent = multiprocessing.parent_process()
    if parent is None:  # pragma: no cover - always set in a spawned worker
        return
    sentinel = parent.sentinel

    def watch() -> None:
        wait([sentinel])
        os._exit(1)

    threading.Thread(target=watch, name="flux-parent-watch", daemon=True).start()


def _run_slice(task: Tuple[str, int, int, bool]) -> _SliceOutcome:
    """Generate, render and frame rows ``start`` to ``stop - 1`` of one emit, in a worker."""
    expose_id, start, stop, keep_rows = task
    _take_run()  # a worker started late takes the plans on its first slice
    plan, expose = _WORKER["emits"][expose_id]
    try:
        if plan.counter_based:
            # This process computes kernel 0.2.0's binary64 draws too (FLX-5050).
            kernel2.require_subnormals()
        tally = new_tally(plan)
        rows = written_rows(
            plan, generate_row_slice(plan, start, stop, root=_WORKER["root"], tally=tally)
        )
    except FluxError as error:
        return _SliceOutcome(generation_refusal=(error.code, error.detail))
    try:
        # The slice a column at a time; a slice that cannot be is rendered row by row, so a
        # refusal is the row renderer's own, naming its row.
        block, count = frame_block(rows, expose, first_row=start)
    except FluxError as error:
        return _SliceOutcome(framing_refusal=(error.code, error.detail))
    return _SliceOutcome(rows=rows if keep_rows else (), block=block, count=count, dates=tally)


def _pairings(emits: Mapping[str, _EmitJob], root: SeedTreeRoot) -> Dict[Any, Any]:
    """The distinct association pairings the emits read, worked out in this process (ADR 0039).

    A pairing that does not fit in the budget of what the workers are handed
    (:func:`~flux_engine.generator.handover.afford`) is left out, and each worker works it out
    itself, as it did before they were handed.
    """
    from flux_engine.generator import handover

    found = pairings_of([plan for plan, _ in emits.values()], root)
    return {key: pairing for key, pairing in found.items() if handover.afford(pairing)}


def _chains(emits: Mapping[str, _EmitJob], root: SeedTreeRoot) -> Dict[Any, Any]:
    """The version layout of every history the emits read, worked out in this process, one build each.

    Each is the layout its own plan's history returned, so a layout this process holds for another
    run, or for another key, is never handed over. One that does not fit in the budget of what the
    workers are handed (:func:`~flux_engine.generator.handover.afford`) is left out, and each
    worker works it out itself.
    """
    from flux_engine.generator import handover

    layouts = []
    for plan, _ in emits.values():
        histories = [plan] if plan.projection is None else [plan, plan.projection.history]
        for history in histories:
            if history_pick_of(history) is not None:
                layouts.append(chain_of(history, root))
    handed = hand_chains(layouts)
    return {key: layout for key, layout in handed.items() if handover.afford(layout)}


def _prime(plan: GeneratorPlan, root: SeedTreeRoot) -> None:
    """Work out, in this process, the tables the slices of *plan* read over a whole parent."""
    if plan.counter_based:
        kernel2.require_subnormals()
    reader = RelationReader(root)
    if plan.projection is not None:
        if plan.rows:
            found = sources_of(plan, root)
            if isinstance(found, PeriodLayout):
                warm_history_rows(plan, found, root)
        reader.prime(plan.projection.history)
        reader.prime_views(plan)
    else:
        reader.prime(plan)


def _context() -> Any:
    """The multiprocessing context workers start from (see :func:`~flux_engine.stages._prewarm.pool_context`)."""
    return pool_context()


def _payload(emits: Mapping[str, _EmitJob], root: SeedTreeRoot) -> bytes:
    """What every worker is handed once: the plans, the run root and the tables worked out here.

    The tables travel in the one pickle with the plans, so a key that holds an object of a plan
    (a hook, a declaration) finds that very object in the worker. A table that cannot be pickled
    is left out (:func:`_picklable`), and each worker works it out as it always did.
    """
    from flux_engine.generator import handover

    with handover.recording() as tables:
        pairings = _pairings(emits, root)
        chains = _chains(emits, root)
        # A table a worker would work out for itself on its first slice (a counted layout, the
        # entities per parent, a period or event layout, the sources of a projection, the
        # thresholds of a weighted pick, a version view) is worked out here, as the first row
        # that reads it would. A refusal is left to the slice that meets it, which raises it in
        # the order one process gives them.
        for plan, _ in emits.values():
            try:
                _prime(plan, root)
            except FluxError:
                continue
    try:
        return pickle.dumps(
            (emits, root, pairings, chains, tables), protocol=pickle.HIGHEST_PROTOCOL
        )
    except _UNPICKLABLE:
        return pickle.dumps(
            (emits, root, pairings, chains, _picklable(tables)), protocol=pickle.HIGHEST_PROTOCOL
        )


#: What :func:`pickle.dumps` raises for an object it cannot pickle, such as a local function.
_UNPICKLABLE = (pickle.PicklingError, TypeError, AttributeError)


def _picklable(tables: Tables) -> Tables:
    """*tables* without each table that cannot be pickled, which its workers then work out."""
    kept: Tables = {}
    for memo, found in tables.items():
        for key, table in found.items():
            try:
                pickle.dumps((key, table), protocol=pickle.HIGHEST_PROTOCOL)
            except _UNPICKLABLE:
                continue
            kept.setdefault(memo, {})[key] = table
    return kept


@dataclass(frozen=True)
class FramedEmit:
    """One emit's slices, in flight in a :class:`FramedPool`; :meth:`join` waits for them."""

    expose_id: str
    _pending: Any
    #: The slices' counts added up, set by :meth:`join`; ``None`` for an emit with no date target
    #: and no rule that generates violations.
    dates: Optional[DatesTally] = None

    def join(self) -> Tuple[Rows, List[bytes], int]:
        """The emit's rows (when asked for), framed blocks in row order and line count; a refusal is raised again."""
        from concurrent.futures.process import BrokenProcessPool

        try:
            outcomes = list(self._pending)
        except BrokenProcessPool as error:
            raise _worker_stopped(self.expose_id) from error
        refusal = _first_refusal(outcomes)
        if refusal is not None:
            entry, detail = refusal
            raise FluxError(get_code(entry.code) if is_registered(entry.code) else entry, detail)
        rows = tuple(row for outcome in outcomes for row in outcome.rows)
        counted = [outcome.dates for outcome in outcomes if outcome.dates is not None]
        if counted:
            object.__setattr__(self, "dates", DatesTally.merged(counted))
        blocks = [outcome.block for outcome in outcomes if outcome.block]
        return rows, blocks, sum(outcome.count for outcome in outcomes)


def _worker_stopped(expose_id: str) -> RuntimeError:
    return RuntimeError(
        f"a worker process generating {expose_id!r} stopped before it "
        "finished: it could not start, ran out of memory or was killed. A script "
        'that starts the run needs an `if __name__ == "__main__":` guard, because '
        "each worker imports the script again. jobs=1 generates the rows in this "
        "process."
    )


class FramedPool:
    """The one pool a run generates its emits with.

    Built before the run's plans exist: each of its *workers* is started at once, by
    one first task that waits for the plans (see the module's notes), from this thread
    or, with *background*, from a thread of its own while this one goes on.
    :meth:`bind` hands every worker the plans once; :meth:`submit` then cuts an
    emit's rows into slices and hands them to the pool without waiting, so the slices
    of several emits are in flight together. *on_closed* is called once the pool is
    shut down and its workers are gone.
    """

    def __init__(
        self,
        workers: int,
        *,
        background: bool = False,
        on_closed: Optional[Callable[[], None]] = None,
    ) -> None:
        # Imported here, so that a one-job run and `fluxsim --help` never load them.
        from concurrent.futures import ProcessPoolExecutor

        context = _context()
        self.workers = workers
        self._slices_for = workers
        self._emits: Dict[str, _EmitJob] = {}
        self._on_closed = on_closed
        self._lock = threading.Lock()
        self._closing = False
        self._failed = False
        self._started = False
        self._bound = False
        self._start_error: Optional[BaseException] = None
        # Given to each worker as it starts, as the pool's own queues are. The parent never
        # waits for it to be read: copies a worker that died did not take stay behind.
        self._handover = context.Queue()
        self._handover.cancel_join_thread()
        # Each worker counts itself here as it goes for its copy (see `_take_back_copies`).
        self._takers = context.Semaphore(0)
        with children_without_the_working_directory():
            # The pool starts its resource tracker when it is built; its workers start
            # as tasks are submitted, and so does the forkserver, so every `submit`
            # runs under the same guard.
            self._pool = ProcessPoolExecutor(
                max_workers=workers,
                mp_context=context,
                initializer=_start_worker,
                initargs=(self._handover, self._takers, memo_check.CHECKING),
            )
        self._starter: Optional[threading.Thread] = None
        if background:
            self._starter = threading.Thread(
                target=self._start_workers, name="flux-pool-start", daemon=True
            )
            try:
                self._starter.start()
            except BaseException:
                self._pool.shutdown(wait=False)
                self._handover.close()
                raise
        else:
            self._start_workers()
            if self._start_error is not None:
                self.close(failed=True)
                raise self._start_error

    def _start_workers(self) -> None:
        """Start every worker with one first task, which waits for the run's plans."""
        try:
            with children_without_the_working_directory():
                for _ in range(self.workers):
                    with self._lock:
                        if self._closing:
                            break
                    self._pool.submit(_await_run)
        except BaseException as error:  # raised again by `bind`, in the run's own thread
            self._start_error = error
        finally:
            with self._lock:
                self._started = True
                finish = self._closing and self._starter is not None
            if finish:
                # The run closed the pool while its workers were starting: it is shut down
                # here, so the run did not wait for a worker to start.
                self._shut_down()

    def bind(
        self,
        emits: Mapping[str, _EmitJob],
        *,
        root: SeedTreeRoot,
        workers: Optional[int] = None,
    ) -> None:
        """Hand every worker the run's plans, once; the slices of *workers* workers are cut after.

        *workers*, when it is fewer than the pool's, is the workers the plans call for: the
        slices are then cut as for that many, and the bytes are the same either way.
        """
        if self._starter is not None:
            self._starter.join()
        if self._start_error is not None:
            raise self._start_error
        self._emits = dict(emits)
        if workers is not None:
            self._slices_for = min(self.workers, workers)
        payload = _payload(self._emits, root)
        # One copy a worker: each takes one, the first time it needs the plans.
        for _ in range(self.workers):
            self._handover.put(payload)
        self._bound = True

    def submit(
        self,
        expose_id: str,
        *,
        keep_rows: bool = False,
        rows: Optional[Tuple[int, int]] = None,
    ) -> FramedEmit:
        """Start generating *expose_id*'s rows; returns what joins them.

        The workers keep the rows themselves unless *keep_rows* asks for them back.
        *rows* is the ``[start, stop)`` range to make, all of the emit's when ``None``.
        """
        from concurrent.futures.process import BrokenProcessPool

        plan, _ = self._emits[expose_id]
        first, last = (0, plan.rows) if rows is None else rows
        slices = [
            (first + start, first + stop)
            for start, stop in _slices(last - first, self._slices_for * _SLICES_PER_WORKER)
        ]
        try:
            with children_without_the_working_directory():
                pending = self._pool.map(
                    _run_slice, [(expose_id, start, stop, keep_rows) for start, stop in slices]
                )
        except BrokenProcessPool as error:  # a worker died while it waited for the plans
            raise _worker_stopped(expose_id) from error
        return FramedEmit(expose_id, pending)

    def close(self, *, failed: bool = False) -> None:
        """Shut the pool down, waiting for the slices a worker is running.

        After a failure the slices not yet started are cancelled and the workers
        still running one finish it (or die with it) before this returns: the
        caller then gives their share of the budget back
        (:func:`reserve_workers`), and a worker still busy must not be counted
        as free. A pool whose workers are still being started is shut down by
        the thread starting them, once the worker it is starting is up, so that
        a run refused before its rows does not wait for a worker it will not use.
        """
        with self._lock:
            if self._closing:
                return
            self._closing = True
            self._failed = failed
            starting = self._starter is not None and not self._started
        if not self._bound:
            # A worker that still waits for plans takes none and is free to stop.
            for _ in range(self.workers):
                self._handover.put(None)
        if not starting:
            self._shut_down()

    def wait(self) -> None:
        """Return once the pool is shut down, when :meth:`close` left that to the thread starting it."""
        if self._starter is not None:
            self._starter.join()

    def _shut_down(self) -> None:
        try:
            self._pool.shutdown(wait=True, cancel_futures=self._failed)
        finally:
            try:
                if self._bound:
                    self._take_back_copies()
            finally:
                self._handover.close()
                if self._on_closed is not None:
                    self._on_closed()

    def _take_back_copies(self) -> None:
        """Read back the copies of the plans that no worker took, once every worker is gone.

        The queue's own thread writes the copies into a pipe, and while the pipe is full it
        waits for a reader. A copy no worker took (a run refused after its slices were handed
        out, or a worker given no slice) would hold that thread, the pipe and the plans for as
        long as this process lives. This process reads those copies itself, so the thread ends.
        Workers count themselves before they read, so this never waits for a copy that is not
        there; a worker killed while it read leaves the rest unread, and nothing waits on them.
        """
        taken = 0
        while self._takers.acquire(block=False):
            taken += 1
        for _ in range(self.workers - taken):
            try:
                self._handover.get(timeout=_TAKE_BACK_SECONDS)
            except Exception:  # noqa: BLE001 - an unreadable pipe has nothing left to free
                break


@contextmanager
def framed_pool(
    emits: Mapping[str, _EmitJob], *, root: SeedTreeRoot, workers: int
) -> Iterator[FramedPool]:
    """``with framed_pool(...) as pool:`` one pool for the run; closed however the block ends."""
    pool = FramedPool(workers)
    failed = True
    try:
        pool.bind(emits, root=root)
        yield pool
        failed = False
    finally:
        pool.close(failed=failed)


def pooled_rows(rows: Sequence[int], jobs: int) -> int:
    """The rows of the emits among *rows* that are each worth workers: what a run's pool is sized from."""
    return sum(count for count in rows if workers_for(count, jobs) > 1)


class EarlyPool:
    """The pool a run starts right after its bundle is loaded, until its emits take it.

    :meth:`start` sizes the pool from the rows the emits declare, the way the run would
    size it from the rows they are planned to hold (:func:`pooled_rows`,
    :func:`workers_for`), reserves its workers from the process's budget and starts them
    from a thread of its own. :meth:`take` gives the pool to the run's emits when it has
    the workers their plans call for, and closes it when it does not. Whatever is left
    is closed when the run ends (:func:`early_pool`).

    A pool is started early only where its workers can be started from another thread
    without changing the environment (:func:`~flux_engine.stages._prewarm.children_start_safe`),
    so no other thread ever sees it change; elsewhere the run starts its pool when its
    rows are made, as it always did.
    """

    def __init__(self) -> None:
        self._pool: Optional[FramedPool] = None

    def start(self, rows: Sequence[int], jobs: int) -> int:
        """Start the pool for emits that declare *rows*, under *jobs*; how many workers it has, or 0."""
        if self._pool is not None or not _can_start_early(jobs):
            return 0
        wanted = workers_for(pooled_rows(rows, jobs), jobs)
        if wanted < 2:
            return 0
        reserved = _BUDGET.take(wanted)
        if not reserved:
            return 0
        try:
            self._pool = FramedPool(
                reserved, background=True, on_closed=lambda: _BUDGET.give(reserved)
            )
        except BaseException:
            _BUDGET.give(reserved)
            raise
        return reserved

    def take(self, workers: int) -> Optional[FramedPool]:
        """The pool, when it has exactly *workers* workers; otherwise it is shut down and ``None``.

        A pool of another size is gone, and its workers given back, before this returns,
        so the pool the run then starts is sized from the whole budget.
        """
        pool = self._handed_out()
        if pool is not None and pool.workers != workers:
            pool.close(failed=True)
            pool.wait()
            return None
        return pool

    def close(self, *, failed: bool = False) -> None:
        """Close the pool if no emit took it."""
        left = self._handed_out()
        if left is not None:
            left.close(failed=failed)

    def _handed_out(self) -> Optional[FramedPool]:
        """The pool, which this no longer holds."""
        pool, self._pool = self._pool, None
        return pool


def _can_start_early(jobs: int) -> bool:
    """Whether a run at *jobs* may start its pool before its plans exist."""
    return (
        require_jobs(jobs) > 1
        and cpu_jobs() > 1
        and _children_keep_the_working_directory_off_their_path()
        and children_start_safe()
    )


@contextmanager
def early_pool() -> Iterator[EarlyPool]:
    """``with early_pool() as early:`` a run's early pool, closed when the run ends if no emit took it."""
    early = EarlyPool()
    failed = True
    try:
        yield early
        failed = False
    finally:
        early.close(failed=failed)


@contextmanager
def run_pool(
    emits: Mapping[str, _EmitJob],
    *,
    root: SeedTreeRoot,
    workers: int,
    early: Optional[EarlyPool] = None,
) -> Iterator[Tuple[Optional[FramedPool], int]]:
    """``with run_pool(...) as (pool, processes):`` the pool to generate *emits* with, and its workers.

    *workers* is what the plans call for (:func:`workers_for` of their :func:`pooled_rows`).
    The pool *early* started is taken when it has that many; otherwise the workers are
    reserved from the process's budget and a pool is started now. ``(None, 1)`` when this
    process makes the rows. The pool is closed however the block ends.
    """
    pool = early.take(workers) if early is not None and workers > 1 else None
    if early is not None and pool is None:
        early.close(failed=True)  # no emit is worth workers: the early pool is not needed
    if pool is not None:
        failed = True
        try:
            pool.bind(emits, root=root, workers=workers)
            yield pool, pool.workers
            failed = False
        finally:
            pool.close(failed=failed)
        return
    with reserve_workers(workers) as processes:
        if processes <= 1:
            yield None, 1
            return
        with framed_pool(emits, root=root, workers=processes) as made:
            yield made, processes


def map_in_pool(
    function: Callable[[Any], Any],
    tasks: Sequence[Any],
    jobs: int,
    *,
    initializer: Optional[Callable[[], None]] = None,
) -> List[Any]:
    """Map *function* over *tasks* in the run's kind of pool; the results are in the order of *tasks*.

    ``verify`` reads its emits with this. The workers come from the process's budget
    (:func:`reserve_workers`) and start as a generation's do, from the forkserver with the
    engine loaded and the working directory off their path; with fewer than two workers
    to be had, or fewer than two tasks, the tasks run here in order. *function* and
    *initializer* are module-level callables, since a worker finds them by name.
    """
    from concurrent.futures import ProcessPoolExecutor

    wanted = min(require_jobs(jobs), cpu_jobs(), _platform_max_workers(), len(tasks))
    if wanted <= 1 or not _children_keep_the_working_directory_off_their_path():
        return [function(task) for task in tasks]
    with reserve_workers(wanted) as workers:
        if workers <= 1:
            return [function(task) for task in tasks]
        with children_without_the_working_directory():
            pool = ProcessPoolExecutor(
                max_workers=workers, mp_context=_context(), initializer=initializer
            )
        failed = True
        try:
            with children_without_the_working_directory():
                results = list(pool.map(function, tasks))
            failed = False
            return results
        finally:
            pool.shutdown(wait=True, cancel_futures=failed)


def generate_framed(
    plan: GeneratorPlan, *, root: SeedTreeRoot, expose: CompiledExpose, workers: int
) -> Tuple[Rows, List[bytes]]:
    """*plan*'s rows and their framed lines, made by *workers* worker processes.

    The same rows, in the same order, and the same lines
    (``row_line(render_row(row))``) as one process makes. A refusal from a
    worker is raised again here with its code and message; the exception it
    was chained from, if any, stays in the worker. One emit in a pool of its
    own: a run with several emits uses :func:`framed_pool`.
    """
    with framed_pool({expose.expose_id: (plan, expose)}, root=root, workers=workers) as pool:
        rows, blocks, _ = pool.submit(expose.expose_id, keep_rows=True).join()
    return rows, [line for block in blocks for line in block_lines(block)]
