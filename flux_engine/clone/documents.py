# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The one JSON form of the clone records of :mod:`flux_engine.api.clone` (ADR 0045 section 1).

Every surface that prints a clone record as JSON uses :func:`clone_document`: the command line's
``--json`` and the facade's ``envelope`` both go through the result envelope, and the envelope
renders a clone record here, so ``envelope(await clone_status(d))`` holds what ``fluxsim clone
status d --json`` prints. The form is camelCase, as every other document of the engine is:

``CloneView``
    ``cloneId``, ``tick``, ``head``, ``g`` and ``tickMs`` (the last two as decimal text, as the
    status document has them), ``reach`` (``until``, ``emit``, ``column`` or ``null``), ``rows``
    (an object of stream to row count), ``checkpoints``, ``state``, ``badge`` (``text``,
    ``reason``, ``receiptDigest``), ``pace``, ``ticksPerSecond`` and ``lagMs``.
``CloneTick``
    ``tick``, ``from``, ``to``, ``counts`` (an object of stream to row count) and ``sample`` (an
    object of stream to a list of rows), the shape ``clone try`` prints for each tick.
``CloneControlResult``
    ``sequence``, ``surface``, ``acknowledged``, ``state``, ``pace``, ``stateNow`` and ``paceNow``.
``CloneBadge``, ``CloneReach`` and ``StreamRows``
    As their members are named in the forms above (a ``StreamRows`` alone is ``stream`` and
    ``rows``).
"""

from __future__ import annotations

from typing import Any, Dict

from flux_engine.api.clone import (
    CloneBadge,
    CloneControlResult,
    CloneReach,
    CloneTick,
    CloneView,
    StreamRows,
)

__all__ = ["clone_document"]


def _counts(rows: Any) -> Dict[str, int]:
    return {item.stream: item.rows for item in rows}


def clone_document(record: Any) -> Dict[str, Any]:
    """The camelCase document of a clone record; a ``TypeError`` for anything else."""
    if isinstance(record, CloneView):
        return {
            "cloneId": record.clone_id,
            "tick": record.tick,
            "head": record.head,
            "g": str(record.g_ms),
            "tickMs": str(record.tick_ms),
            "reach": None if record.reach is None else clone_document(record.reach),
            "rows": _counts(record.rows),
            "checkpoints": list(record.checkpoints),
            "state": record.state,
            "badge": clone_document(record.badge),
            "pace": record.pace,
            "ticksPerSecond": record.ticks_per_second,
            "lagMs": record.lag_ms,
        }
    if isinstance(record, CloneTick):
        return {
            "tick": record.tick,
            "from": record.start,
            "to": record.end,
            "counts": _counts(record.counts),
            "sample": {name: [dict(row) for row in rows] for name, rows in record.sample.items()},
        }
    if isinstance(record, CloneControlResult):
        return {
            "sequence": record.sequence,
            "surface": record.surface,
            "acknowledged": record.acknowledged,
            "state": record.state,
            "pace": record.pace,
            "stateNow": record.state_now,
            "paceNow": record.pace_now,
        }
    if isinstance(record, CloneBadge):
        return {
            "text": record.text,
            "reason": record.reason,
            "receiptDigest": record.receipt_digest,
        }
    if isinstance(record, CloneReach):
        return {"until": record.until, "emit": record.emit, "column": record.column}
    if isinstance(record, StreamRows):
        return {"stream": record.stream, "rows": record.rows}
    raise TypeError(f"{type(record).__name__} is not a clone record")
