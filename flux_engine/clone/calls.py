# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""What a tick leaf binds of a model-assisted clone, and the one hook the clone loop calls.

ADR 0044 section 4: each tick's leaf binds, for every model call due at the tick, the call's key,
the digest of its outcome, the kernel's verdict and the digest of what the call produced, and the
digest of the tick's decision records (RFC-11's ``calls`` and ``decisions``). A clone that is not
model-assisted has neither member in any leaf, so its bytes do not change.

The core holds the shapes and the hook, never a model: :class:`CadenceDriver` is what the clone
loop asks, once per tick and before the tick's streams are made, for the calls due at it. The
implementation lives in ``flux-engine-agentic``, which the core never imports. The driver is passed
in by the caller of the library functions of :mod:`flux_engine.clone.run`; no command line reaches
it yet, and ``fidelity: agentic`` stays refused there.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Protocol, Sequence, Tuple

__all__ = [
    "OUTCOMES_DIR",
    "OUTCOMES_INDEX",
    "VERDICTS",
    "CadenceDriver",
    "CallBinding",
    "TickCalls",
]

#: The outcome store of a model-assisted clone, a directory of the clone directory, and its index,
#: a file there (ADR 0044 section 5). Their presence is what marks a clone as one that asks a model.
OUTCOMES_DIR = "outcomes"
OUTCOMES_INDEX = "outcomes.ndjson"

#: What the kernel did with an answer: took it, took it pulled back inside its caps, refused it,
#: or fell back to the law in force (a call that got no answer).
VERDICTS = ("accepted", "pulledBack", "refused", "fallback")


@dataclass(frozen=True)
class CallBinding:
    """One call due at a tick, as its leaf binds it.

    *key* is the call's key document (``seedPath``, ``modelPin``, ``promptDigest`` and
    ``policyDigest``), *outcome* the digest of the stored outcome, *verdict* one of
    :data:`VERDICTS`, and *produced* the digest of what the call produced, or ``None``.
    """

    key: Mapping[str, Any]
    outcome: str
    verdict: str
    produced: Optional[str]

    def as_document(self) -> Dict[str, Any]:
        return {
            "key": dict(self.key),
            "outcome": self.outcome,
            "produced": self.produced,
            "verdict": self.verdict,
        }


@dataclass(frozen=True)
class TickCalls:
    """The calls due at one tick, in canonical order, and the digest of the tick's decision records.

    *decisions* is ``None`` for a tick no call is due at.
    """

    calls: Tuple[CallBinding, ...]
    decisions: Optional[str]


class CadenceDriver(Protocol):
    """What the clone loop asks of a model-assisted clone's skills. The core holds no implementation.

    Every method reads and writes the clone's outcomes only; none may change the world.
    """

    def bind(self, clone_dir: Path) -> None:
        """Open the outcome store of *clone_dir*, whose writer lock the caller holds.

        Called once a clone directory exists and is locked, by a start and by a resume. A replay
        reads a store the driver was given when it was built, and does not call this.
        """

    def before_tick(self, tick: int) -> TickCalls:
        """The calls due at *tick*, each with its outcome stored and synced, before its streams are made.

        Called for every tick the clone makes or regenerates. A driver that records answers calls
        its server for a call that has no stored outcome and stores the answer first; a driver that
        replays never does, and refuses (``FLX-4120``) a call that has none.
        """

    def held_through(self, tick: int) -> int:
        """How many outcomes the index holds for calls due at or before *tick*: a checkpoint states it."""

    def require_held(self, tick: int) -> None:
        """Refuse (``FLX-4120``) unless every call due at or before *tick* has a stored outcome."""

    def keep_bound(self, bound: Sequence[CallBinding]) -> None:
        """Keep only the outcomes *bound* names, the ones committed leaves bind, in the index's order.

        A regeneration from genesis trusts nothing the directory holds past what the leaves bind
        (ADR 0044 section 5): an outcome written ahead of a tick that never committed, one a changed
        key left behind, or one that was planted, is cut from the index and never reused. Each
        binding's key and outcome digest must be the index's (``FLX-4120`` otherwise). The blobs
        stay; the store deletes nothing.
        """
