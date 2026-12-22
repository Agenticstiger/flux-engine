# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The tick leaf of a living clone, ``flux-clone-leaf/1`` (RFC-11 "The tick leaf", ADR 0043 section 3).

A clone's record is a list of leaves. Leaf 0 is genesis: it holds the digest of the run up to the
instant ``G`` where the world's history ends. Leaf ``k``, from 1, is one tick: for each stream, the
digest of that tick's NDJSON bytes exactly as written and the number of rows, and the digest of the
entries that took effect at the tick (or null). A leaf is its canonical JSON (RFC 8785), so any tool
that holds the same facts writes the same bytes. The tree head over the leaves is
:func:`head`; it never reads the clone's identity, so two clones of one world share a head.

Every digest is ``sha256:`` and 64 lowercase hex digits. :func:`read_leaf` is the one reader: it
refuses a leaf whose key set is not closed, whose types are wrong, whose digests are not of that
shape, or whose tick is negative or is 0 without being genesis.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional, Sequence

from flux_engine.clone import tree
from flux_engine.clone.calls import VERDICTS, CallBinding, TickCalls
from flux_engine.core.canonical import canonical_bytes, sha256_hex

__all__ = [
    "LEAF_FORMAT",
    "LeafError",
    "StreamTick",
    "genesis_leaf",
    "head",
    "read_leaf",
    "tick_calls_of",
    "tick_leaf",
]

#: The ``leaf`` member of every leaf document.
LEAF_FORMAT = "flux-clone-leaf/1"

_DIGEST = re.compile(r"\Asha256:[0-9a-f]{64}\Z")
_GENESIS_KEYS = frozenset({"genesis", "leaf", "tick"})
_TICK_KEYS = frozenset({"entries", "leaf", "streams", "tick"})
#: A model-assisted clone's tick leaf adds the calls due at the tick and the digest of their decisions.
_CALL_TICK_KEYS = _TICK_KEYS | {"calls", "decisions"}
_CALL_KEYS = frozenset({"key", "outcome", "produced", "verdict"})
_CALL_KEY_KEYS = frozenset({"modelPin", "policyDigest", "promptDigest", "seedPath"})
#: The most calls one tick's leaf binds: a cadence holds one scenario call and one per archetype.
MAX_CALLS_PER_TICK = 4096
_STREAM_KEYS = frozenset({"digest", "rows"})


class LeafError(ValueError):
    """A leaf, or the bytes of a stream tick, that the clone record does not allow."""


def _is_digest(value: object) -> bool:
    return isinstance(value, str) and _DIGEST.match(value) is not None


def _digest_of(data: bytes) -> str:
    return "sha256:" + sha256_hex(data)


@dataclass(frozen=True)
class StreamTick:
    """One stream's part of one tick: the digest of its NDJSON bytes and its row count."""

    digest: str
    rows: int

    def __post_init__(self) -> None:
        if not _is_digest(self.digest):
            raise LeafError(
                f"a stream digest is sha256: and 64 lowercase hex digits: {self.digest!r}"
            )
        if isinstance(self.rows, bool) or not isinstance(self.rows, int) or self.rows < 0:
            raise LeafError(f"a stream's rows is a whole number, 0 or more: {self.rows!r}")

    @classmethod
    def of(cls, ndjson: bytes) -> "StreamTick":
        """The digest of *ndjson* exactly as written, and its line count.

        The bytes are empty (a stream with no row that tick: 0 rows and the digest of the empty
        string) or end in a line feed, as each NDJSON line does. Anything else is refused.
        """
        if ndjson and not ndjson.endswith(b"\n"):
            raise LeafError("a stream's tick bytes end in a line feed")
        return cls(_digest_of(ndjson), ndjson.count(b"\n"))

    def as_document(self) -> Dict[str, Any]:
        return {"digest": self.digest, "rows": self.rows}


def genesis_leaf(run_digest: str) -> bytes:
    """Leaf 0: the canonical bytes of ``{"genesis": run_digest, "leaf": ..., "tick": 0}``."""
    if not _is_digest(run_digest):
        raise LeafError(
            f"the genesis digest is sha256: and 64 lowercase hex digits: {run_digest!r}"
        )
    return canonical_bytes({"genesis": run_digest, "leaf": LEAF_FORMAT, "tick": 0})


def _check_calls(calls: object, decisions: object) -> None:
    """Refuse a ``calls`` member that is not a list of closed call documents, or bad ``decisions``."""
    if not isinstance(calls, list) or len(calls) > MAX_CALLS_PER_TICK:
        raise LeafError(f"calls is a list of at most {MAX_CALLS_PER_TICK} calls")
    if decisions is not None and not _is_digest(decisions):
        raise LeafError("decisions is null or sha256: and 64 lowercase hex digits")
    if (decisions is None) != (not calls):
        raise LeafError("decisions is null exactly when no call is due at the tick")
    for call in calls:
        if not isinstance(call, dict) or frozenset(call) != _CALL_KEYS:
            raise LeafError("a call holds exactly key, outcome, produced and verdict")
        key = call["key"]
        if not isinstance(key, dict) or frozenset(key) != _CALL_KEY_KEYS:
            raise LeafError(
                "a call's key holds exactly modelPin, policyDigest, promptDigest and seedPath"
            )
        path = key["seedPath"]
        if not isinstance(path, list) or not 1 <= len(path) <= 16:
            raise LeafError("a call's seedPath is a list of 1 to 16 parts")
        for part in path:
            if not (isinstance(part, str) or (type(part) is int and part >= 0)):
                raise LeafError("a seedPath part is text or a whole number, 0 or more")
        if not isinstance(key["modelPin"], str) or not key["modelPin"]:
            raise LeafError("a call's modelPin is text")
        for name in ("policyDigest", "promptDigest"):
            if not _is_digest(key[name]):
                raise LeafError(f"a call's {name} is sha256: and 64 lowercase hex digits")
        if not _is_digest(call["outcome"]):
            raise LeafError("a call's outcome is sha256: and 64 lowercase hex digits")
        if call["produced"] is not None and not _is_digest(call["produced"]):
            raise LeafError("a call's produced is null or sha256: and 64 lowercase hex digits")
        if call["verdict"] not in VERDICTS:
            raise LeafError(f"a call's verdict is one of {', '.join(VERDICTS)}")


def tick_calls_of(document: Mapping[str, Any]) -> Optional[TickCalls]:
    """The calls a leaf document (or a segment manifest) binds, or ``None`` when it binds none at all.

    A leaf of a clone that is not model-assisted has no ``calls`` member, which is not the same as
    a tick with no call due: that one has ``calls: []``.
    """
    if "calls" not in document:
        return None
    _check_calls(document["calls"], document.get("decisions"))
    return TickCalls(
        calls=tuple(
            CallBinding(
                key=call["key"],
                outcome=call["outcome"],
                verdict=call["verdict"],
                produced=call["produced"],
            )
            for call in document["calls"]
        ),
        decisions=document["decisions"],
    )


def tick_leaf(
    tick: int,
    streams: Mapping[str, StreamTick],
    entries: Optional[str] = None,
    calls: Optional[TickCalls] = None,
) -> bytes:
    """Leaf *tick* (1 or more): each stream's digest and rows, the entries digest or null, and calls.

    *calls* is given by a model-assisted clone, for every tick, and adds the ``calls`` and
    ``decisions`` members; without it the leaf is the one every other clone has, byte for byte.
    """
    if isinstance(tick, bool) or not isinstance(tick, int) or tick < 1:
        raise LeafError(f"a tick leaf is for tick 1 or more: {tick!r}")
    if entries is not None and not _is_digest(entries):
        raise LeafError(f"entries is null or sha256: and 64 lowercase hex digits: {entries!r}")
    for expose_id, part in streams.items():
        if not isinstance(expose_id, str) or not isinstance(part, StreamTick):
            raise LeafError("streams maps each exposeId to a StreamTick")
    document: Dict[str, Any] = {
        "entries": entries,
        "leaf": LEAF_FORMAT,
        "streams": {expose_id: part.as_document() for expose_id, part in streams.items()},
        "tick": tick,
    }
    if calls is not None:
        document["calls"] = [call.as_document() for call in calls.calls]
        document["decisions"] = calls.decisions
        _check_calls(document["calls"], document["decisions"])
    return canonical_bytes(document)


def _check_tick_document(document: Mapping[str, Any], keys: frozenset) -> None:
    """Refuse a tick leaf whose members, entries digest, streams or calls are not its format's."""
    if keys != _TICK_KEYS and keys != _CALL_TICK_KEYS:
        raise LeafError(
            "a tick leaf holds exactly entries, leaf, streams and tick, and calls and "
            "decisions when the clone is model-assisted"
        )
    if keys == _CALL_TICK_KEYS:
        _check_calls(document["calls"], document["decisions"])
    entries = document["entries"]
    if entries is not None and not _is_digest(entries):
        raise LeafError("entries is null or sha256: and 64 lowercase hex digits")
    streams = document["streams"]
    if not isinstance(streams, dict):
        raise LeafError("streams is an object")
    for expose_id, part in streams.items():
        if not isinstance(part, dict) or frozenset(part) != _STREAM_KEYS:
            raise LeafError(f"stream {expose_id!r} holds exactly digest and rows")
        StreamTick(part["digest"], part["rows"])


def read_leaf(data: bytes) -> Dict[str, Any]:
    """The document of a leaf, checked: closed keys, types, digest shapes and the tick rule.

    Tick 0 is genesis and only genesis. The bytes must also be the leaf's canonical form, so a
    reader and a writer never disagree about what a leaf hashes.
    """
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise LeafError(f"a leaf is JSON: {error}") from error
    if not isinstance(document, dict):
        raise LeafError("a leaf is a JSON object")
    if document.get("leaf") != LEAF_FORMAT:
        raise LeafError(f"a leaf says leaf: {LEAF_FORMAT!r}")
    tick = document.get("tick")
    if isinstance(tick, bool) or not isinstance(tick, int) or tick < 0:
        raise LeafError("a leaf's tick is a whole number, 0 or more")
    keys = frozenset(document)
    if tick == 0:
        if keys != _GENESIS_KEYS:
            raise LeafError("leaf 0 is genesis and holds exactly genesis, leaf and tick")
        if not _is_digest(document["genesis"]):
            raise LeafError("genesis is sha256: and 64 lowercase hex digits")
    else:
        _check_tick_document(document, keys)
    if canonical_bytes(document) != data:
        raise LeafError("a leaf is written in its canonical form")
    return document


def head(leaves: Sequence[bytes]) -> str:
    """The tree head over *leaves*: ``sha256:`` and the hex of the Merkle root (RFC 9162 2.1.1)."""
    return "sha256:" + tree.root(leaves).hex()
