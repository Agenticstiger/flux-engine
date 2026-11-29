# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Which entity of a history takes which version count (ADR 0017, the amendment of 2026-11-28).

The counts as a multiset follow from the declared rows, entities and shape alone, so what is left
to decide is who takes which. An entity takes a count its room fits: its own drawn lengths give a
capacity, the most versions its chain holds before its limit, and the counts go out from the
largest down, each to the entity with room for it that comes first in a keyed permutation. An
entity no count fits takes the largest count left, and its chain is compressed as the overrun
rule of the ADR says.

Everything here is exact integer arithmetic. What is drawn is the lengths of each entity's first
versions, at the addresses its chain draws them at (:func:`capacities`: an entity's capacity also
reads lengths past its own count, at addresses no counter moves), and the one permutation.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from flux_engine.core import kernel2

__all__ = [
    "FIT_WORK_PER_ROW",
    "LEAST_FIT_WORK",
    "MOST_FIT_WORK",
    "assign_counts",
    "capacities",
    "fit_budget",
    "fit_work",
    "priorities",
]

#: How many lengths :func:`capacities` holds at once: each piece draws its lengths, reduces them to
#: what each entity fits and drops them, so the pass holds this many words at most, whatever ``c``
#: and the rooms are.
_CHUNK_WORDS = 1 << 13
#: The largest int64. A block of lengths is never longer than its sums can be held in.
_TOP = (1 << 63) - 1
#: The fit's budget, in lengths: the larger of :data:`LEAST_FIT_WORK` and :data:`FIT_WORK_PER_ROW`
#: for each of the history's version rows, and never more than :data:`MOST_FIT_WORK`
#: (:func:`fit_budget`). A history whose capacities may read more (:func:`fit_work`) has its counts
#: dealt by rank, as a plan without ``versionCounts`` deals them, so the fit's work stays in
#: proportion to the rows it lays out, and a crafted shape costs minutes of one core at most,
#: whatever its row count.
LEAST_FIT_WORK = 1 << 24
FIT_WORK_PER_ROW = 512
MOST_FIT_WORK = 1 << 30


def fit_budget(rows: int) -> int:
    """The most lengths the capacities of a history of *rows* version rows may read."""
    return min(max(LEAST_FIT_WORK, FIT_WORK_PER_ROW * rows), MOST_FIT_WORK)


def fit_work(entities: int, largest: int, span: int, closing: int, shortest: int) -> int:
    """The most lengths :func:`capacities` can count, from declared values alone.

    Every room is at most *span*, from the window's start to ``until``, so an entity reaches at
    most ``min(c - 1, (span - 1 - closing) // shortest)`` lengths, and the entities at most
    *entities* times that. A block of :func:`capacities` never runs past the furthest reach of an
    entity still reading, so the pass reads no more lengths than this.
    """
    steps = largest - 1
    if entities <= 0 or steps <= 0:
        return 0
    return entities * min(steps, max(span - 1 - closing, 0) // max(1, shortest))


def capacities(
    key: kernel2.Key,
    table: Any,
    rooms: "np.ndarray",
    closing: int,
    largest: int,
    shortest: int = 1,
) -> "np.ndarray":
    """Each entity's capacity: the most versions its drawn lengths fit before its limit.

    *rooms* is each entity's limit less its first start; *closing* is 1 under ``closeLast`` and 0
    otherwise; *largest* is ``c``; *shortest* is the least length *table* gives (a length is one
    unit or more). With ``d_j`` the length at position 0 of version ``j``'s ``change`` path, the
    capacity is ``1 + max {k <= c - 1 : d_0 + ... + d_(k-1) <= room - 1 - closing}``, and 1 where
    no ``k`` qualifies.

    Only lengths that can count are drawn: an entity fits at most ``(room - 1 - closing) //
    shortest`` of them and never more than ``c - 1`` (its reach), and it stops at the first length
    that takes it past its room. The entities still inside their room and reach are read in blocks
    that double up to :data:`_CHUNK_WORDS` lengths (the doubling of an exponential search, Bentley
    and Yao 1976), drawn in pieces of at most that many, as
    :func:`~flux_engine.core.kernel2.column_bounded` draws again only the rows still pending. A
    length is held at one unit past the room left, and a block is never longer than such lengths
    sum to in int64, so every sum is exact. An entity reads at most twice the lengths it fits, and
    one more.
    """
    entities = int(rooms.shape[0])
    found = np.ones(entities, dtype=np.int64)
    steps = largest - 1
    if entities == 0 or steps <= 0:
        return found
    bound = rooms.astype(np.int64) - 1 - closing
    reach = np.minimum(np.maximum(bound, 0) // max(1, int(shortest)), steps)
    # The entities still reading, the room each has left, and how far each can reach.
    who = np.flatnonzero(reach > 0)
    left, far = bound[who], reach[who]
    done, width = 0, 1
    while who.shape[0]:
        span = min(width, int(far.max()) - done, _TOP // (int(left.max()) + 1))
        at = np.arange(done, done + span, dtype=np.int64)
        going = np.zeros(who.shape[0], dtype=bool)
        per = max(1, _CHUNK_WORDS // span)
        for low in range(0, who.shape[0], per):
            piece = slice(low, low + per)
            room, reached = left[piece], far[piece]
            sums = np.cumsum(np.minimum(_drawn(key, table, who[piece], at), room[:, None] + 1), 1)
            more = ((sums <= room[:, None]) & (at[None, :] < reached[:, None])).sum(axis=1)
            found[who[piece]] += more
            left[piece] = room - sums[:, -1]
            going[piece] = (more == span) & (reached > done + span)
        who, left, far = who[going], left[going], far[going]
        done += span
        width = min(2 * span, _CHUNK_WORDS)
    return found


def _drawn(key: kernel2.Key, table: Any, who: "np.ndarray", at: "np.ndarray") -> "np.ndarray":
    """The lengths of versions *at* of each entity of *who*, a row each, as its chain draws them.

    A counter-based draw is a function of its address alone, so a length read here is the one the
    chain reads, whichever block reads it.
    """
    size, span = int(who.shape[0]), int(at.shape[0])
    zero = np.zeros(size * span, dtype=np.uint64)
    entity = np.repeat(who.astype(np.uint64), span)
    words = kernel2.philox_word0(entity, np.tile(at.astype(np.uint64), size), zero, zero, key)
    lengths: "np.ndarray" = table.values(words >> np.uint64(11)).reshape(size, span)
    return lengths


def priorities(key: bytes, entities: int) -> "np.ndarray":
    """``permute/2(K_fit, E, e)`` for every entity: who comes first among those a count fits."""
    return kernel2.permute2_ndarray(key, entities, np.arange(entities, dtype=np.int64))


def assign_counts(
    multiset: "np.ndarray", capacity: "np.ndarray", priority: "np.ndarray"
) -> "np.ndarray":
    """The count of each entity: *multiset* dealt out by *capacity* and *priority*.

    The counts go out from the largest down. Count ``k`` goes to the entity with no count yet
    whose capacity is at least ``k`` and whose priority is the smallest. When there is none, it
    goes to the entity with no count that has the most capacity, a tie to the smaller priority.
    *priority* is a permutation of ``0 .. E - 1``, so no two entities tie.

    One count value ``k`` held ``m`` times deals ``m`` such counts one after the other, and the
    entities that fit ``k`` do not change while it does, so they go to the ``m`` smallest
    priorities among those that fit and have no count. What is left of ``m`` goes by capacity,
    largest first, then priority. The loop is over the distinct counts, with integer arrays only:
    ``O(distinct counts * E)``, and no entity is visited one at a time.
    """
    entities = int(capacity.shape[0])
    given = np.zeros(entities, dtype=np.int64)
    if entities == 0:
        return given
    values, copies = np.unique(multiset, return_counts=True)
    # The entities with no count yet, as their numbers and the two keys they are chosen by.
    left = np.arange(entities, dtype=np.int64)
    room = capacity.astype(np.int64, copy=False)
    first = priority.astype(np.int64, copy=False)
    for value, many in zip(values[::-1].tolist(), copies[::-1].tolist(), strict=True):
        fits = np.flatnonzero(room >= value)
        taken = min(many, int(fits.shape[0]))
        chosen = np.zeros(room.shape[0], dtype=bool)
        if taken:
            if taken < fits.shape[0]:
                near = np.argpartition(first[fits], taken - 1)[:taken]
                fits = fits[near]
            chosen[fits] = True
        if many > taken:
            # Nobody left has room: the most capacity first, a tie to the smaller priority.
            # Those that fit are all taken, so every one left is below *value*.
            free = np.flatnonzero(~chosen)
            chosen[free[np.lexsort((first[free], -room[free]))[: many - taken]]] = True
        given[left[chosen]] = value
        keep = ~chosen
        left, room, first = left[keep], room[keep], first[keep]
    return given
