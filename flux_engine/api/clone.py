# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""What a surface reads of a living clone, and what a control request returns.

A living clone (ADR 0043) is a directory a process steps forward on a clock. Every
surface that shows one or steers one (the command line, a terminal view, a tool server, a host
application) reads the same records from the engine facade and renders them. None of them reads a clone
directory, takes a digest or works out a badge: the engine does, once, and these records carry the answer.

Rates and lags are kept as the facade reports them: a rate as a decimal string (``"2.500"``, ticks
per second) and a lag as whole milliseconds, because nothing on this surface is a float.

The badge is made by one function in the engine from the clone's recorded evidence. A surface shows
its text and reason as they are, and shows the privacy receipt's digest when there is one; it never
computes either.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Mapping, Optional

__all__ = [
    "CloneBadge",
    "CloneControlResult",
    "CloneReach",
    "CloneState",
    "CloneTick",
    "CloneView",
    "StreamRows",
]

#: Whether a clone's writer is stepping it, is holding it paused, or is not there. Closed.
CloneState = ("running", "paused", "stopped")


@dataclass(frozen=True)
class CloneBadge:
    """What a clone's numbers rest on, in a line, with the reason.

    :attr:`text` is the line a surface prints (``declared numbers only``, or ``unverified: ...``, or
    ``verified``). :attr:`reason` says why in a sentence. :attr:`receipt_digest` is the digest of the
    privacy receipt the clone's run recorded, when there is one; it is shown, never computed by a
    surface.
    """

    text: str
    reason: str
    receipt_digest: Optional[str] = None


@dataclass(frozen=True)
class CloneReach:
    """How far a clone can run: the last instant (milliseconds since the epoch, as a decimal string)
    and the emit and column that set it."""

    until: str
    emit: str
    column: str


@dataclass(frozen=True)
class StreamRows:
    """The rows one stream holds."""

    stream: str
    rows: int


@dataclass(frozen=True)
class CloneView:
    """One reading of a clone.

    :attr:`tick` and :attr:`head` are the committed ticks and the tree head over them, read from the
    clone directory. :attr:`state` is one of :data:`CloneState`. :attr:`pace`, :attr:`ticks_per_second`
    and :attr:`lag_ms` come from the writer's last acknowledgement and are ``None`` when the clone has
    none or its writer is gone.
    """

    clone_id: str
    tick: int
    head: str
    g_ms: int
    tick_ms: int
    reach: Optional[CloneReach]
    rows: tuple[StreamRows, ...]
    checkpoints: tuple[int, ...]
    state: str
    badge: CloneBadge
    pace: Optional[str] = None
    ticks_per_second: Optional[str] = None
    lag_ms: Optional[int] = None


@dataclass(frozen=True)
class CloneTick:
    """One committed tick of a clone, as a sample shows it.

    *start* and *end* are the tick's window, UTC instants as text. *counts* holds the rows of each
    stream in the tick, and *sample* the first rows of each stream, each row a mapping of column to
    value. *sample* and each row are read-only views (:class:`types.MappingProxyType`).
    """

    tick: int
    start: str
    end: str
    counts: tuple[StreamRows, ...]
    sample: Mapping[str, tuple[Mapping[str, Any], ...]] = field(
        default_factory=lambda: MappingProxyType({})
    )


@dataclass(frozen=True)
class CloneControlResult:
    """The outcome of one control request.

    :attr:`sequence` is the request's number and :attr:`surface` the surface that asked (``cli``,
    ``api``, ``tui`` or ``mcp``). :attr:`state` and :attr:`pace` are what was asked for, and ``None``
    where the request kept it. :attr:`acknowledged` says whether the clone's writer answered in time:
    ``False`` means a request was written and no acknowledgement came before the wait ended. When it
    did, :attr:`state_now` and :attr:`pace_now` are what the writer reports.
    """

    sequence: int
    surface: str
    acknowledged: bool
    state: Optional[str] = None
    pace: Optional[str] = None
    state_now: Optional[str] = None
    pace_now: Optional[str] = None
