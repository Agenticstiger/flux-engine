# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Progress events: a stage's own account of where it is, outside every digest.

A caller that wants to follow a long stage as it runs hands the stage ``on_event``, a function
called once for each event, synchronously, in order, from the stage's own thread. The command
line writes the same events as JSON lines (``--events``). Each event is a CloudEvents 1.0
object in the JSON event format (structured mode), built here from the standard library alone;
its data keys and types are closed by ``progress-event-1.schema.json``
(:mod:`flux_engine.result_format`).

What an event may say is fixed: which stage, which phase, how many seconds, whether the stage
succeeded, the ``FLX`` code of a failure, and the rows an output port emitted. It never carries a
message, a path, a value or a count read from an input. Nothing here reaches a plan, a receipt, a
file of a run or a digest, so a run's bytes are the same with and without a sink, at any ``--jobs``.

The sink is a context variable, the way :mod:`flux_engine.stages.timings` keeps its spans, and
with none set an event costs one lookup. Worker processes emit nothing: a phase is the serial
path of one process. A sink that raises stops the stage with that exception; the stage reports it
as it reports any failure, and no further event is offered to the sink.
"""

from __future__ import annotations

import threading
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, TypeVar

from flux_engine.core.errors import ErrorCode, register

__all__ = [
    "FLX_3421",
    "PHASES",
    "EventSink",
    "active",
    "emitting",
    "event",
    "muted",
    "phase_lap",
    "phase_span",
    "port_emitted",
    "set_subject",
    "staged",
]

EventSink = Callable[[Mapping[str, Any]], None]

#: The phases a ``flux.phase.finished`` event names: the closed set the schema lists. ``emit`` and
#: ``frame`` are the two that belong to an output port, which the event names apart in ``port``
#: (a phase never holds a port id, which has no length bound). A new span or lap name is added
#: here and to the schema, or ``tests/stages/test_progress_events.py`` fails.
PHASES = (
    "load",
    "compile",
    "simulate",
    "plan emits",
    "emit",
    "frame",
    "digests",
    "profile",
    "plan record",
    "stage",
    "write ledgers",
    "write emits",
    "attestation",
    "write run files",
    "check stage",
    "check bundle",
    "commit",
)
_PORT_PHASES = ("emit", "frame")

FLX_3421: ErrorCode = register(
    "FLX-3421",
    "--events names a file that cannot be written as a progress log",
    "`--events PATH` writes one progress event per line to PATH, a new file readable and "
    "writable by its owner only (mode 0600), or to standard error when PATH is `-`. The file is "
    "created exclusively and its last path component is never a link, so a name that is already taken, a symbolic "
    "link and a directory are refused before any work is done, and nothing is overwritten or "
    "followed. A line that cannot be written while the stage runs stops the stage with this code. "
    "Name a path that does not exist yet in a directory you can write to, or use `-`.",
)

_T = TypeVar("_T")


class _Emitter:
    """The sink of one outermost stage call, and what the events of it share."""

    __slots__ = (
        "sink",
        "source",
        "sequence",
        "stages",
        "subject",
        "last",
        "broken",
        "closed",
        "muted",
        "thread",
        "delivering",
        "unheard",
    )

    def __init__(self, sink: EventSink, source: str) -> None:
        self.sink = sink
        self.source = source
        self.sequence = 0
        self.stages: List[str] = []
        self.subject: Optional[str] = None
        self.last = time.perf_counter()
        self.broken = False
        # Set when the outermost stage that made this emitter ends: a call made afterwards from
        # inside that stage's context (a callback that schedules work, a stage run by a sink)
        # finds a closed emitter and is not part of it.
        self.closed = False
        self.muted = 0
        # The thread that made the emitter and whether its sink is running now: a stage asked
        # for from another thread (a host's scheduled call that copied this context) or from
        # inside the sink is not part of this stage, so it does not join it.
        self.thread = threading.get_ident()
        self.delivering = False
        # A sink error kept back while a stage exception unwound: heard when a stage that caught
        # that exception goes on to succeed, so a log the sink could not take never ends quietly.
        self.unheard: Optional[BaseException] = None

    def emit(self, kind: str, data: Dict[str, Any]) -> None:
        if self.broken or self.muted:
            return
        self.sequence += 1
        now = datetime.now(timezone.utc)
        document: Dict[str, Any] = {
            "specversion": "1.0",
            "id": str(uuid.uuid4()),
            "source": f"fluxsim/{self.source}",
            "type": kind,
            "time": now.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "datacontenttype": "application/json",
            "sequence": str(self.sequence),
        }
        if self.subject is not None:
            document["subject"] = self.subject
        document["data"] = data
        self.delivering = True
        try:
            self.sink(document)
        except BaseException:
            # The stage stops with this exception; nothing more is offered to a sink that raised.
            self.broken = True
            raise
        finally:
            self.delivering = False


_CURRENT: ContextVar[Optional[_Emitter]] = ContextVar("flux_progress", default=None)


class _Outcome:
    """What a stage reports when it ends: set by :func:`staged` from the result."""

    __slots__ = ("code", "failed")

    def __init__(self) -> None:
        self.failed = False
        self.code: Optional[str] = None


def active() -> Optional[_Emitter]:
    """The emitter of the stage that is running, or ``None``.

    None when none is set, its stage has ended, its sink is running (a stage a sink starts is not
    part of the stage it hears), or the caller is on another thread than the one that made it.
    """
    emitter = _CURRENT.get()
    if (
        emitter is None
        or emitter.closed
        or emitter.delivering
        or emitter.thread != threading.get_ident()
    ):
        return None
    return emitter


def _finish(emitter: _Emitter, begun: float, outcome: _Outcome, *, keep_error: bool) -> None:
    data: Dict[str, Any] = {
        "stage": emitter.stages[-1],
        "outcome": "failed" if outcome.failed else "succeeded",
        "seconds": round(time.perf_counter() - begun, 3),
    }
    if outcome.failed and outcome.code is not None:
        data["code"] = outcome.code
    if not keep_error:
        emitter.emit("flux.stage.finished", data)
        return
    try:
        emitter.emit("flux.stage.finished", data)
    except BaseException:
        # The stage's own exception is in flight and is what the caller must see: a sink that
        # fails on the last event does not replace it. The emitter is already marked broken.
        pass


@contextmanager
def emitting(
    sink: Optional[EventSink], stage: str, *, subject: Optional[str] = None
) -> Iterator[_Outcome]:
    """Offer the events of the stage that runs inside to *sink*.

    A *sink* starts an emitter of its own, whatever runs around it. With no *sink* the stage
    joins the emitter of the stage that is running (``run`` calls ``plan`` and ``apply``): its
    events go to that sink, under the outer ``source`` and the next ``sequence``. An emitter
    whose outermost stage has ended is closed and counts as absent, so work started later from
    that stage's context (a callback that schedules a stage, a stage run by a sink) never
    inherits it. With no sink anywhere this does nothing.

    A sink that raises on ``flux.stage.finished`` while the stage's own exception is in flight
    does not replace that exception. A sink error kept back that way on a phase is raised when a
    stage that caught the exception ends in success instead. When the stage succeeded, the sink's error propagates: the
    log is incomplete, and the run's files are already committed by then.
    """
    outer = active()
    if sink is None and outer is None:
        yield _Outcome()
        return
    token = None
    if sink is not None:
        emitter = _Emitter(sink, stage)
        token = _CURRENT.set(emitter)
    else:
        assert outer is not None
        emitter = outer
    if subject is not None and emitter.subject is None:
        emitter.subject = subject
    outcome = _Outcome()
    begun = time.perf_counter()
    emitter.stages.append(stage)
    try:
        emitter.emit("flux.stage.started", {"stage": stage})
        emitter.last = time.perf_counter()
        try:
            yield outcome
        except BaseException as error:
            from flux_engine.api.stages import classified_code

            outcome.failed = True
            outcome.code = classified_code(error)
            _finish(emitter, begun, outcome, keep_error=True)
            raise
        _finish(emitter, begun, outcome, keep_error=False)
        if emitter.unheard is not None:
            unheard, emitter.unheard = emitter.unheard, None
            raise unheard
    finally:
        emitter.stages.pop()
        if token is not None:
            emitter.closed = True
            _CURRENT.reset(token)


def staged(
    sink: Optional[EventSink],
    stage: str,
    call: Callable[[], _T],
    *,
    result_of: Optional[Callable[[_T], Any]] = None,
    subject: Optional[str] = None,
) -> _T:
    """*call*'s result, with the started and finished events of *stage* around it.

    A result whose ``exit_code`` is not zero is a stage that failed, and its ``error_code`` is the
    code the finished event carries. *result_of* picks that result out of what *call* returns.
    """
    with emitting(sink, stage, subject=subject) as outcome:
        result = call()
        reported = result if result_of is None else result_of(result)
        exit_code = getattr(reported, "exit_code", 0)
        if isinstance(exit_code, int) and exit_code != 0:
            outcome.failed = True
            code = getattr(reported, "error_code", None)
            outcome.code = code if isinstance(code, str) else None
    return result


def event(kind: str, data: Dict[str, Any]) -> None:
    """Offer one event to the sink of the stage that is running; nothing when it has none."""
    emitter = active()
    if emitter is not None:
        emitter.emit(kind, data)


def port_emitted(port: str, rows: int) -> None:
    """An output port's synthetic rows are made: ``flux.port.emitted``, when a sink is set."""
    emitter = active()
    if emitter is not None and emitter.stages:
        emitter.emit("flux.port.emitted", {"stage": emitter.stages[-1], "port": port, "rows": rows})


def set_subject(simulation_id: Optional[str]) -> None:
    """Name the simulation the events are about, once the stage knows it."""
    emitter = active()
    if emitter is not None and simulation_id is not None and emitter.subject is None:
        emitter.subject = simulation_id


@contextmanager
def muted() -> Iterator[None]:
    """Offer no event to the sink while the block runs: work a stage does only to decide.

    A stage that runs part of itself again to learn something (a probe) wraps that run here, so
    its phases are not reported twice and a sink is not asked about work that is not the stage's.
    """
    emitter = active()
    if emitter is None:
        yield
        return
    emitter.muted += 1
    try:
        yield
    finally:
        emitter.muted -= 1


def _phase(emitter: _Emitter, name: str, seconds: float) -> None:
    data: Dict[str, Any] = {"stage": emitter.stages[-1]}
    head, space, port = name.partition(" ")
    if space and head in _PORT_PHASES:
        data["phase"] = head
        data["port"] = port
    else:
        data["phase"] = name
    data["seconds"] = round(seconds, 3)
    emitter.emit("flux.phase.finished", data)


def phase_span(name: str, seconds: float, *, keep_error: bool = False) -> None:
    """A span of *seconds* ended: one ``flux.phase.finished`` when a sink is set.

    With *keep_error* (a span ended by an exception in flight) a sink that fails is not heard:
    the stage's own exception is what the caller must see, and the emitter is already broken.
    """
    emitter = active()
    if emitter is not None and emitter.stages:
        if keep_error:
            try:
                _phase(emitter, name, seconds)
            except BaseException as error:
                if emitter.unheard is None:
                    emitter.unheard = error
        else:
            _phase(emitter, name, seconds)
        emitter.last = time.perf_counter()


def phase_lap(name: str) -> None:
    """A lap ended under *name* (``"start"`` only restarts the clock): one event when a sink is set."""
    emitter = active()
    if emitter is None or not emitter.stages:
        return
    now = time.perf_counter()
    if name != "start":
        _phase(emitter, name, now - emitter.last)
        now = time.perf_counter()
    emitter.last = now
