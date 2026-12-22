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
    "MODEL_AUTHORS",
    "MULTIPLIER",
    "OUTCOMES_DIR",
    "OUTCOMES_INDEX",
    "ROW",
    "VERDICTS",
    "CadenceDriver",
    "CallBinding",
    "Decision",
    "Kernel",
    "OpenParameter",
    "TickCalls",
]

#: The authors a model's entries carry (ADR 0044 section 2): the scenario skill's and an archetype's.
MODEL_AUTHORS = ("scenario", "archetype")

#: The two kinds of parameter ``spec.clone.open`` opens: a rate's multiplier in thousandths and a
#: transition row's weights in millionths (ADR 0043 section 6).
MULTIPLIER = "multiplier"
ROW = "row"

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


@dataclass(frozen=True)
class OpenParameter:
    """One parameter of ``spec.clone.open`` that takes entries, as the kernel states it to a skill.

    ``levels`` holds, for each column of ``by``, its levels in sorted order. ``bounds`` is each
    bound ``open`` states (``times``, ``klPerDecision``, ``klPerWindow``) as text. ``bundle`` is,
    for a row, the bundle's row of each level of its own column, as weights in millionths: it is for
    judging what a model answered, and no prompt holds it or anything worked out from it. ``in_force``
    is the value in force from the tick before the one asked about, for each group (its levels in
    ``by`` order) that has an entry: a whole number of thousandths, or a row of weights.
    """

    key: str
    kind: str
    by: Tuple[str, ...]
    column: Optional[str]
    levels: Mapping[str, Tuple[str, ...]]
    bounds: Mapping[str, str]
    bundle: Mapping[str, Mapping[str, int]]
    in_force: Mapping[Tuple[str, ...], Any]


@dataclass(frozen=True)
class Decision:
    """What the kernel did with one proposed entry: its status, its reason in words and the entry it wrote.

    ``status`` is ``accepted``, ``pulledBack`` or ``refused``; ``entry`` is the entry's document as
    the log holds it, or ``None`` when refused or when a row was pulled back to the one in force; ``divergence`` is a row's, in nats, as text.
    """

    status: str
    reason: str
    entry: Optional[Mapping[str, Any]]
    divergence: Optional[str]


class Kernel(Protocol):
    """What the clone loop lends a driver for one tick: the state to describe and the one way to propose.

    The kernel decides every proposal exactly as it decides a person's (ADR 0044 section 2): its
    bounds, its caps and the pull-back, with ``seq`` and ``from`` set by the kernel, ``from`` being
    the tick. Proposals of a tick are made in canonical order. An accepted proposal is written to the
    entries log and synced before the next is judged, so no row of the tick rests on an entry the
    log does not hold. On a resume the log may hold entries of the tick already, and on a replay it holds
    them all: a proposal is then checked to give the entry the log holds, and writes nothing (``FLX-4123`` when it does not).
    A committed tick that is regenerated never has an entry written for it.
    """

    def parameters(self) -> Tuple[OpenParameter, ...]:
        """The open parameters that take an entry, by key, with the law in force before this tick."""

    def counts(self) -> Mapping[str, Mapping[str, Mapping[str, int]]]:
        """For each stream and tracked column, the entities at each level the history declares, 0 included.

        They are counted as the tick begins: an entity whose changes were taken ahead, for an event
        recorded late, stands at the level those changes left it at. An ended entity is at none.
        """

    def keep(self, author: str, parameter: str, group: Mapping[str, str]) -> None:
        """Say that *author* answered with the value in force from the tick before: it writes no entry.

        It is an answer all the same. A proposal of a lower author for the group at this tick is
        refused, as an entry of *author* would have outranked it (ADR 0043 section 6).
        """

    def propose(
        self, author: str, parameter: str, group: Mapping[str, str], value: Any
    ) -> Decision:
        """Judge one entry of *author* (one of :data:`MODEL_AUTHORS`) taking effect at this tick."""


class CadenceDriver(Protocol):
    """What the clone loop asks of a model-assisted clone's skills. The core holds no implementation.

    Every method reads and writes the clone's outcomes only. None changes the world but through the
    kernel :meth:`before_tick` is lent, which decides each entry and writes the log itself.
    """

    def bind(self, clone_dir: Path) -> None:
        """Open the outcome store of *clone_dir*, whose writer lock the caller holds.

        Called once a clone directory exists and is locked, by a start and by a resume. A replay
        reads a store the driver was given when it was built, and does not call this.
        """

    def before_tick(self, tick: int, kernel: Kernel) -> TickCalls:
        """The calls due at *tick*, each with its outcome stored and synced, before its streams are made.

        *kernel* is the tick's: a driver reads the state to describe through it and proposes the
        entries a call's answer holds through it, in canonical order, so the entries log holds what
        was accepted before any row of the tick is made. A driver may be called again for a tick
        whose entries the log holds already; the kernel then writes nothing.

        Called for every tick the clone makes or regenerates. A driver that records answers calls
        its server for a call that has no stored outcome and stores the answer first; a driver that
        replays never does, and refuses (``FLX-4120``) a call that has none.
        """

    def held_through(self, tick: int) -> int:
        """How many outcomes the index holds for calls due at or before *tick*: a checkpoint states it."""

    def require_held(self, tick: int) -> None:
        """Refuse (``FLX-4120``) unless every call due at or before *tick* has a stored outcome."""

    def require_bound(self, bound: Sequence[CallBinding], tick: int) -> None:
        """Refuse (``FLX-4120``) unless *bound* is what the leaves through *tick* must bind; writes nothing.

        That is one binding for every call due at or before *tick* and no other, each with the key
        and the outcome digest the index holds. A regeneration from genesis asks it before it cuts
        the entries log or, with :meth:`keep_bound`, the index.
        """

    def keep_bound(self, bound: Sequence[CallBinding]) -> None:
        """Keep only the outcomes *bound* names, the ones committed leaves bind, in the index's order.

        A regeneration from genesis trusts nothing the directory holds past what the leaves bind
        (ADR 0044 section 5): an outcome written ahead of a tick that never committed, one a changed
        key left behind, or one that was planted, is cut from the index and never reused. Each
        binding's key and outcome digest must be the index's (``FLX-4120`` otherwise). The blobs
        stay; the store deletes nothing.
        """
