# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""What a continued history refuses in version 1 (KERNEL-SPEC-2 section 8.8, ADR 0043 section 2).

Every refusal is ``FLX-3403`` (``FLX-3406`` for the step cap, :func:`refuse_steps` and
:func:`refuse_rate`), and its message names the history's emit and the key it is about:
a key of the continuation block, a column of the emit, or the primary key of a stream. A value at
time ``t`` reads only its own addresses and values at or before ``t``, so what would read the whole
window is refused here by name and never drawn.

:func:`check_continuable` is the one place the declarations that must not meet a continued history
are listed. It reads what the Simulation declares (the history entry, the projections, the ``within``
entries and the columns under ``allocation: exact``), so it needs no contract and no plan.
"""

from __future__ import annotations

from typing import Any, Collection, Iterable, Optional, Sequence

from flux_engine.core.clonecodes import FLX_3406
from flux_engine.core.errors import FluxError, get
from flux_engine.seam.dates import WithinEntry
from flux_engine.seam.history import HistoryEntry
from flux_engine.seam.projections import PeriodsEntry, SnapshotEntry

__all__ = [
    "check_continuable",
    "clip",
    "clip_names",
    "declared_names",
    "refuse",
    "refuse_rate",
    "refuse_steps",
    "short",
]

#: How much of a value a refusal repeats: a declared value can be as long as the document.
SHOWN = 16
#: How many names of a list a refusal repeats.
MOST_NAMES = 8


def short(value: Any) -> str:
    """The first :data:`SHOWN` characters of *value* as text, then ``...`` when it was longer."""
    text = value if isinstance(value, str) else repr(value)
    return text[:SHOWN] + ("..." if len(text) > SHOWN else "")


def clip(value: Any) -> str:
    """:func:`short` of *value* in quotes: a refusal never repeats a contract value at full length."""
    text = value if isinstance(value, str) else repr(value)
    return repr(text[:SHOWN]) + ("..." if len(text) > SHOWN else "")


def clip_names(names: Iterable[Any]) -> str:
    """The first :data:`MOST_NAMES` of *names*, each cut as :func:`clip` cuts, as a list in text."""
    held = list(names)
    shown = [clip(name) for name in held[:MOST_NAMES]]
    if len(held) > MOST_NAMES:
        shown.append(f"... {len(held) - MOST_NAMES} more")
    return "[" + ", ".join(shown) + "]"


def declared_names(names: Iterable[str]) -> str:
    """The first :data:`MOST_NAMES` of *names* in full, as a list in text.

    For names the Simulation itself declares: an emit is an ``exposeId`` and a column is a column
    name, and a contract bounds both by its identifier grammar, so a refusal that names one repeats
    no more than the contract already carries once, and cutting it would hide which one is meant.
    The repo holds no length bound of its own to cite (``IDENTIFIER_PATTERN`` has none; the bound
    is the FLUID contract schema's), so use this only for a name matched against a declared set,
    never for a value read from the clone's block: that stays under :func:`clip`.
    """
    held = list(names)
    shown = [repr(name) for name in held[:MOST_NAMES]]
    if len(held) > MOST_NAMES:
        shown.append(f"... {len(held) - MOST_NAMES} more")
    return "[" + ", ".join(shown) + "]"


def refuse(emit: str, key: Optional[str], message: str) -> FluxError:
    """``FLX-3403`` naming *emit* and *key*: ``continuation (emit).key: message``.

    *key* is a key of the continuation block, a column or the primary key of a stream; ``None``
    names the emit alone.
    """
    place = f"continuation ({emit})" if key is None else f"continuation ({emit}).{key}"
    return FluxError(get("FLX-3403"), f"{place}: {message}")


def refuse_rate(emit: str, key: Optional[str], message: str) -> FluxError:
    """``FLX-3406`` naming *emit* and *key*, as :func:`refuse` names them: the step cap's refusal."""
    place = f"continuation ({emit})" if key is None else f"continuation ({emit}).{key}"
    return FluxError(FLX_3406, f"{place}: {message}")


def refuse_steps(
    emit: str, entity: int, through: int, max_steps: int, *, by_entry: bool = False
) -> FluxError:
    """``FLX-3406`` for an entity that took more than *max_steps* steps in one call up to *through*.

    It names the history's emit, the entity and the instant (in the chain's unit), and the cap:
    nothing that depends on the records beyond *through*, such as how many steps were left.
    *by_entry* says an entry may have added to the steps, and the advice then also names the two ways on. The
    bundle's own value takes effect from the tick that was refused; it does not reach steps drawn before
    it that an event's lag held back, and a fork from before the entry does.
    """
    advice = "raise the dwell's mean or take a tick of fewer units"
    if by_entry:
        advice = (
            "if an entry sped up its dwell, lowered its hazard of ending or changed a row of its "
            "transitions, give each such group the bundle's own value with fluxsim clone entry add (1000 "
            "for a rate, the bundle's weights for a row), and if this tick is still refused, go on from "
            "a fork made with fluxsim clone fork --at the tick before that entry's, or start the clone "
            f"again when that entry is of tick 1; if the bundle's own steps pass the cap, {advice}"
        )
    return refuse_rate(
        emit,
        "steps",
        f"entity {entity} took more than {max_steps} steps in one call through instant "
        f"{through}; {advice}",
    )


def check_continuable(
    entry: HistoryEntry,
    *,
    snapshots: Sequence[SnapshotEntry] = (),
    periods: Sequence[PeriodsEntry] = (),
    within: Sequence[WithinEntry] = (),
    exact_columns: Collection[str] = (),
    parent_emit: Optional[str] = None,
    history_emits: Collection[str] = (),
) -> None:
    """Refuse (``FLX-3403``) a history version 1 cannot continue, naming its emit and what is wrong.

    *parent_emit* is the emit of the entry's parent entity and is required when the entry has a
    ``parent`` (refused otherwise, so the check is never skipped by leaving it out).

    Refused: ``parent.lifetime: true``; a parent emit that is itself a history (*parent_emit* is in
    *history_emits*); a ``snapshots`` or ``periods`` entry of this history (*snapshots* and *periods*
    are every entry of the Simulation, and those whose ``of`` is this emit are the refused ones); a
    column of the emit under ``allocation: exact`` (*exact_columns*); and a ``within`` entry with
    ``exposure: true`` on the emit (*within* is every ``within`` entry of the Simulation).
    """
    emit = entry.emit
    if entry.parent is not None and entry.parent.lifetime:
        raise refuse(
            emit,
            "parent.lifetime",
            "a history that keeps to its parent's lifetime cannot be continued: its entities end "
            "when their parent does, which reads the whole window",
        )
    if entry.parent is not None and parent_emit is None:
        raise refuse(
            emit,
            "parent",
            "the entry has a parent, and the parent's emit is needed to tell whether it is itself "
            "a history",
        )
    if parent_emit is not None and parent_emit in history_emits:
        raise refuse(
            emit,
            "parent",
            f"the parent emit {parent_emit!r} is itself a history, so the parent a continued "
            "entity belongs to would move too",
        )
    for snapshot in snapshots:
        if snapshot.of == emit:
            raise refuse(
                emit,
                "snapshots",
                f"{snapshot.emit!r} is a snapshot of this history; a snapshot of a continued "
                "history is refused in version 1",
            )
    for projected in periods:
        if projected.of == emit:
            raise refuse(
                emit,
                "periods",
                f"{projected.emit!r} holds the periodic rows of this history, which read the "
                "whole window; periods of a continued history are refused in version 1",
            )
    for column in sorted(exact_columns):
        raise refuse(
            emit,
            column,
            "the column declares allocation exact, which reads the row count, so a continued "
            "history cannot hold it",
        )
    for entry_within in within:
        if entry_within.emit == emit and entry_within.exposure:
            raise refuse(
                emit,
                "within",
                f"a within entry on {'.'.join(entry_within.relationship)!r} counts exposure, "
                "which reads the whole window",
            )
