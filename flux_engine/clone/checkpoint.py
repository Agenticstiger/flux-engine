# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A living clone's checkpoints: a header and a body in the clone's own store (ADR 0043 section 4).

A checkpoint lets a clone resume without regenerating every tick from genesis. It is two blobs of
the artefact store at ``checkpoints/`` in the clone directory (ADR 0040), and it is a cache, never
evidence: whoever can write the directory can write a checkpoint and a receipt that agree.

**The header** is RFC-11's normative record, ``flux-clone-checkpoint/1``, as canonical JSON of the
store's record type: the tick, the kernel, the plan digest, the clone id, the arrival cursor, the
rows each stream has placed, the tree's right edge at the tick (one hash per set bit of the
number of leaves, :func:`~flux_engine.clone.tree.edge_of`), the counts of entries and outcomes in
force, and the body as a full descriptor with the plain bytes' digest and size beside it.

**The body** is canonical NDJSON, gzip on disk (``mtime`` 0, so its bytes follow from the tick):
one line per stream and entity, sorted by stream then entity, holding the entity's events cursor
(:meth:`~flux_engine.clone.events.EventCursor.as_document`, bound to the continuation block) and
whether an event waits on a lag past the tick. A waiting event is not written out: the line
holds the cursor before it, and the reader takes it again with
:func:`~flux_engine.clone.events.advance_events`, which gives the same event and the same cursor
after it, since a step's draw reads its entity and ordinal alone. The current version's final row
is not held either: it is the genesis row of the entity's last version, which the bundle gives.

**The receipt** is ``checkpoints.json`` (the store is ``checkpoints/``; both are named in
:mod:`flux_engine.clone.directory`), the commit of a checkpoint, written after both blobs: the
tick, the tree head at the tick and the header's descriptor of each checkpoint kept, genesis (tick
0) first. A crash before it is replaced leaves the previous receipt and blobs no receipt cites,
which the next prune removes. Genesis and the last :data:`KEEP` checkpoints are kept.

**Reading** follows ADR 0040's reader for both blobs, so the stored size and then the stored
digest are checked before a byte is parsed. Since the header is not bound, a stated plain size
above :data:`PLAIN_CEILING` is refused before the body is opened, and the body is inflated to at
most the stated size and its plain digest checked before a line is read.
"""

from __future__ import annotations

import gzip
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Tuple

from flux_engine.core.canonical import JCS_MAX_SAFE_INTEGER, canonical_bytes, nfc, sha256_hex
from flux_engine.core.clonecodes import FLX_3409
from flux_engine.core.errors import FluxError
from flux_engine.store.descriptor import Descriptor, parse_descriptor
from flux_engine.store.media import NDJSON_GZIP, NDJSON_PLAIN_CAP, RECORD_JSON

__all__ = [
    "CHECKPOINT_FORMAT",
    "EVERY_SECONDS",
    "EVERY_TICKS",
    "KEEP",
    "PLAIN_CEILING",
    "RECEIPT_FORMAT",
    "BodyLine",
    "CheckpointError",
    "Header",
    "ReceiptEntry",
    "UnknownCheckpoint",
    "over_ceiling",
    "canonical_line",
    "cited_blobs",
    "decode_receipt",
    "encode_body",
    "encode_receipt",
    "kept",
    "read_body",
    "read_header",
    "write_checkpoint",
]

#: The ``checkpoint`` member of a header.
CHECKPOINT_FORMAT = "flux-clone-checkpoint/1"
#: The ``format`` member of ``checkpoints.json``.
RECEIPT_FORMAT = "flux-clone-checkpoints/1"
#: The most plain bytes a header may state for its body, checked before the body is opened.
PLAIN_CEILING = NDJSON_PLAIN_CAP
#: A checkpoint follows a committed tick at least this many ticks after the last one ...
EVERY_TICKS = 100
#: ... or this many wall seconds after it, whichever comes first, and at every stop.
EVERY_SECONDS = 300
#: The checkpoints kept besides genesis.
KEEP = 3

_HEADER_KEYS = frozenset(
    {
        "arrivalCursor",
        "body",
        "checkpoint",
        "cloneId",
        "entries",
        "kernel",
        "outcomes",
        "plain",
        "planDigest",
        "rows",
        "tick",
        "treeEdge",
    }
)
_PLAIN_KEYS = frozenset({"digest", "size"})
_RECEIPT_KEYS = frozenset({"checkpoints", "format"})
_ENTRY_KEYS = frozenset({"head", "header", "tick"})
_LINE_KEYS = frozenset({"cursor", "entity", "pending", "stream"})
_DIGEST = re.compile(r"\Asha256:[0-9a-f]{64}\Z")
_DECIMAL = re.compile(r"\A(?:0|[1-9][0-9]{0,19})\Z")
#: The largest whole number a header holds as a JSON number (I-JSON, RFC 7493 section 2.2).
_SAFE = (1 << 53) - 1
_MAX_LINE_BYTES = 1024 * 1024
#: A receipt holds genesis and KEEP more; a few spare entries for one cut between write and prune.
_MAX_RECEIPT_ENTRIES = 64
#: An entry is under 400 bytes (a tick, a head and a descriptor); the receipt is held to that.
_MAX_RECEIPT_BYTES = _MAX_RECEIPT_ENTRIES * 1024


class CheckpointError(FluxError, ValueError):
    """A checkpoint that does not hold (``FLX-3409``): the message names the tick and the check."""

    def __init__(self, detail: str) -> None:
        super().__init__(FLX_3409, detail)


class UnknownCheckpoint(CheckpointError):
    """A header of a format this engine does not read; an older checkpoint is used instead."""


def _refuse(tick: Optional[int], check: str) -> CheckpointError:
    where = "the checkpoint receipt" if tick is None else f"the checkpoint of tick {tick}"
    return CheckpointError(f"{where}: {check}")


def _whole(value: Any, what: str, tick: Optional[int]) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= _SAFE:
        raise _refuse(tick, f"{what} is not a whole number from 0 to 2**53 - 1")
    return value


def _digest_text(value: Any, what: str, tick: Optional[int]) -> str:
    if not isinstance(value, str) or _DIGEST.match(value) is None:
        raise _refuse(tick, f"{what} is not sha256 and 64 lowercase hex digits")
    return value


def _plain_json(value: Any) -> Any:
    """*value* with every string NFC, or ``None`` when it holds what the quick path does not spell as JCS does.

    The quick path takes mappings with ASCII keys, lists, strings, booleans, ``None`` and
    integers in the JCS domain. ASCII keys sort the same by code point as by UTF-16 code unit,
    and the standard library's encoder escapes a string as JCS does (see
    :func:`flux_engine.core.canonical.canonical_array_bytes`), so the two give the same bytes.
    """
    kind = type(value)
    if kind is str:
        return nfc(value)
    if kind is bool or value is None:
        return value
    if kind is int:
        return value if abs(value) <= JCS_MAX_SAFE_INTEGER else None
    if kind is list:
        items = [_plain_json(item) for item in value]
        return (
            None
            if any(item is None and raw is not None for item, raw in zip(items, value, strict=True))
            else items
        )
    if kind is dict:
        out: Dict[str, Any] = {}
        for key, item in value.items():
            if type(key) is not str or not key.isascii():
                return None
            found = _plain_json(item)
            if found is None and item is not None:
                return None
            out[key] = found
        return out
    return None


def canonical_line(document: Mapping[str, Any]) -> bytes:
    """``canonical_bytes(document)``, quicker for a body line: RFC 8785, checked by a property test."""
    plain = _plain_json(dict(document))
    if plain is not None:
        try:
            return json.dumps(
                plain, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            ).encode("utf-8")
        except UnicodeEncodeError:
            pass  # a lone surrogate: JCS refuses it, and the refusal is canonical_bytes's
    return canonical_bytes(document)


def _json(data: bytes, what: str, tick: Optional[int], *, encode: Any = canonical_bytes) -> Any:
    """*data* as canonical JSON (RFC 8785): any other spelling of the same document is refused."""
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise _refuse(tick, f"{what} is not JSON") from None
    try:
        canonical = encode(document)
    except (FluxError, TypeError, ValueError, RecursionError):
        raise _refuse(tick, f"{what} cannot be put in its canonical form") from None
    if canonical != data:
        raise _refuse(tick, f"{what} is not in its canonical form")
    return document


# -- the body ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class BodyLine:
    """One stream's entity in a checkpoint: its events cursor and whether an event waits past the tick."""

    stream: str
    entity: int
    cursor: Mapping[str, Any]
    pending: bool

    def as_document(self) -> Dict[str, Any]:
        return {
            "cursor": dict(self.cursor),
            "entity": str(self.entity),
            "pending": self.pending,
            "stream": self.stream,
        }


def over_ceiling(plain: bytes) -> bool:
    """Whether a plain body is above :data:`PLAIN_CEILING`, which no reader would inflate."""
    return len(plain) > PLAIN_CEILING


def encode_body(lines: Iterable[BodyLine], *, limit: Optional[int] = None) -> Optional[bytes]:
    """The plain body: one canonical line per :class:`BodyLine`, which come sorted by stream then entity.

    The lines are encoded as they come, so a caller can hand a generator and never hold every
    line's document at once. With *limit*, ``None`` comes back as soon as the body would pass it.
    Lines out of order are a ``ValueError``: the order is the format's.
    """
    pieces: List[bytes] = []
    size = 0
    previous: Optional[Tuple[str, int]] = None
    for line in lines:
        key = (line.stream, line.entity)
        if previous is not None and key <= previous:
            raise ValueError("body lines come sorted by stream then entity, each once")
        previous = key
        piece = canonical_line(line.as_document()) + b"\n"
        size += len(piece)
        if limit is not None and size > limit:
            return None
        pieces.append(piece)
    return b"".join(pieces)


def _lines_of(plain: bytes) -> Iterator[bytes]:
    """The lines of *plain* without their line feeds, one at a time: no list of every line is built."""
    start = 0
    while start < len(plain):
        end = plain.index(b"\n", start)
        yield plain[start:end]
        start = end + 1


def _decode_body(
    plain: bytes, streams: Sequence[str], tick: int, *, entities: Optional[int] = None
) -> List[BodyLine]:
    """The lines of a plain body; each is canonical, the order strict and the streams the clone's."""
    if plain and not plain.endswith(b"\n"):
        raise _refuse(tick, "the body does not end in a line feed")
    wanted = set(streams)
    found: List[BodyLine] = []
    previous: Optional[Tuple[str, int]] = None
    for number, raw in enumerate(_lines_of(plain), start=1):
        if entities is not None and number > entities:
            raise _refuse(tick, f"the body holds more lines than its {entities} entities")
        if len(raw) > _MAX_LINE_BYTES:
            raise _refuse(tick, f"body line {number} is longer than its cap")
        document = _json(raw, f"body line {number}", tick, encode=canonical_line)
        if not isinstance(document, dict) or frozenset(document) != _LINE_KEYS:
            raise _refuse(tick, f"body line {number} holds exactly cursor, entity, pending, stream")
        stream, entity, pending = document["stream"], document["entity"], document["pending"]
        if not isinstance(stream, str) or stream not in wanted:
            raise _refuse(tick, f"body line {number} names a stream the clone does not write")
        if not isinstance(entity, str) or _DECIMAL.match(entity) is None or int(entity) >= 1 << 64:
            raise _refuse(tick, f"body line {number}: the entity is not a decimal below 2**64")
        if not isinstance(pending, bool):
            raise _refuse(tick, f"body line {number}: pending is not true or false")
        if not isinstance(document["cursor"], dict):
            raise _refuse(tick, f"body line {number}: the cursor is not an object")
        key = (stream, int(entity))
        if previous is not None and key <= previous:
            raise _refuse(tick, f"body line {number} is out of order or repeats an entity")
        previous = key
        found.append(BodyLine(stream, int(entity), document["cursor"], pending))
    return found


# -- the header -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Header:
    """A checkpoint header, read and checked for its shape."""

    tick: int
    kernel: str
    plan_digest: str
    clone_id: str
    rows: Mapping[str, int]
    tree_edge: Tuple[str, ...]
    body: Descriptor
    plain_size: int
    plain_digest: str
    #: How many entries of the clone's log are in force at the tick: those whose ``from`` is at or before it.
    entries: int = 0
    #: How many outcomes the outcome index held for calls due at or before the tick (ADR 0044 section 5).
    outcomes: int = 0
    #: How many candidates for a new entity come by the tick, over every continued history.
    arrival_cursor: int = 0


def _header_document(
    *,
    tick: int,
    kernel: str,
    plan_digest: str,
    clone_id: str,
    rows: Mapping[str, int],
    tree_edge: Sequence[str],
    body: Descriptor,
    plain: bytes,
    entries: int = 0,
    outcomes: int = 0,
    arrival_cursor: int = 0,
) -> Dict[str, Any]:
    return {
        "arrivalCursor": arrival_cursor,
        "body": body.as_document(),
        "checkpoint": CHECKPOINT_FORMAT,
        "cloneId": clone_id,
        "entries": entries,
        "kernel": kernel,
        "outcomes": outcomes,
        "plain": {"digest": "sha256:" + sha256_hex(plain), "size": len(plain)},
        "planDigest": plan_digest,
        "rows": {name: int(count) for name, count in sorted(rows.items())},
        "tick": tick,
        "treeEdge": list(tree_edge),
    }


def _read_header(data: bytes, tick: int, streams: Sequence[str]) -> Header:
    document = _json(data, "the header", tick)
    if not isinstance(document, dict):
        raise _refuse(tick, "the header is not an object")
    if document.get("checkpoint") != CHECKPOINT_FORMAT:
        raise UnknownCheckpoint(
            f"the checkpoint of tick {tick}: a header of another format, which this engine does "
            "not read"
        )
    if frozenset(document) != _HEADER_KEYS:
        raise _refuse(tick, "the header does not hold exactly the members its format defines")
    if _whole(document["tick"], "the header's tick", tick) != tick:
        raise _refuse(tick, "the header is of another tick than the receipt says")
    # The entries count is the log's own, which the clone compares with the log before it reads the
    # body; the outcomes count is the outcome index's, which a resume holds the index to the same way;
    # and the arrival cursor is the seed's, which the clone works out again and compares.
    arrival_cursor = _whole(document["arrivalCursor"], "arrivalCursor", tick)
    outcomes = _whole(document["outcomes"], "outcomes", tick)
    entries = _whole(document["entries"], "entries", tick)
    for name in ("kernel", "cloneId", "planDigest"):
        if not isinstance(document[name], str):
            raise _refuse(tick, f"{name} is not text")
    _digest_text(document["cloneId"], "cloneId", tick)
    _digest_text(document["planDigest"], "planDigest", tick)
    rows = document["rows"]
    if not isinstance(rows, dict) or sorted(rows) != sorted(streams):
        raise _refuse(tick, "rows does not name exactly the clone's streams")
    counts = {name: _whole(rows[name], f"rows of {name}", tick) for name in rows}
    edge = document["treeEdge"]
    if not isinstance(edge, list):
        raise _refuse(tick, "treeEdge is not a list")
    hashes = tuple(_digest_text(item, "a treeEdge hash", tick) for item in edge)
    if len(hashes) != bin(tick + 1).count("1"):
        raise _refuse(tick, "treeEdge does not hold one hash for each set bit of the leaf count")
    plain = document["plain"]
    if not isinstance(plain, dict) or frozenset(plain) != _PLAIN_KEYS:
        raise _refuse(tick, "plain holds exactly digest and size")
    plain_size = plain["size"]
    if isinstance(plain_size, bool) or not isinstance(plain_size, int) or plain_size < 0:
        raise _refuse(tick, "the stated plain size is not a whole number")
    # The header is not bound, so the stated size is held to the engine's own ceiling before the
    # body is opened or a byte of it inflated (ADR 0043 section 4, threat row C7).
    if plain_size > PLAIN_CEILING:
        raise _refuse(tick, "the stated plain size is above the ceiling of 1 GiB")
    plain_digest = _digest_text(plain["digest"], "the stated plain digest", tick)
    try:
        body = parse_descriptor(document["body"])
    except FluxError:
        raise _refuse(tick, "the body's descriptor is not one the store accepts") from None
    if body.media_type != NDJSON_GZIP:
        raise _refuse(tick, "the body is not of the gzip NDJSON media type")
    return Header(
        tick=tick,
        kernel=document["kernel"],
        plan_digest=document["planDigest"],
        clone_id=document["cloneId"],
        rows=counts,
        tree_edge=hashes,
        body=body,
        plain_size=plain_size,
        plain_digest=plain_digest,
        entries=entries,
        outcomes=outcomes,
        arrival_cursor=arrival_cursor,
    )


# -- the receipt ------------------------------------------------------------------------------


@dataclass(frozen=True)
class ReceiptEntry:
    """One kept checkpoint: its tick, the tree head at the tick and its header's descriptor."""

    tick: int
    head: str
    header: Descriptor

    def as_document(self) -> Dict[str, Any]:
        return {"head": self.head, "header": self.header.as_document(), "tick": str(self.tick)}


def encode_receipt(entries: Sequence[ReceiptEntry]) -> bytes:
    ordered = sorted(entries, key=lambda entry: entry.tick)
    document = {
        "checkpoints": [entry.as_document() for entry in ordered],
        "format": RECEIPT_FORMAT,
    }
    return canonical_bytes(document) + b"\n"


def decode_receipt(data: bytes) -> List[ReceiptEntry]:
    """The entries of ``checkpoints.json``, by tick; genesis (tick 0) first."""
    if len(data) > _MAX_RECEIPT_BYTES:
        raise _refuse(None, "it is longer than a receipt of its most entries can be")
    if not data.endswith(b"\n"):
        raise _refuse(None, "it does not end in a line feed")
    document = _json(data[:-1], "it", None)
    if not isinstance(document, dict) or frozenset(document) != _RECEIPT_KEYS:
        raise _refuse(None, "it holds exactly checkpoints and format")
    if document["format"] != RECEIPT_FORMAT:
        raise _refuse(None, "it is of a format this engine does not read")
    listed = document["checkpoints"]
    if not isinstance(listed, list) or not 1 <= len(listed) <= _MAX_RECEIPT_ENTRIES:
        raise _refuse(None, f"it lists from 1 to {_MAX_RECEIPT_ENTRIES} checkpoints")
    entries: List[ReceiptEntry] = []
    for item in listed:
        if not isinstance(item, dict) or frozenset(item) != _ENTRY_KEYS:
            raise _refuse(None, "an entry holds exactly head, header and tick")
        tick = item["tick"]
        if not isinstance(tick, str) or _DECIMAL.match(tick) is None or int(tick) > _SAFE:
            raise _refuse(None, "an entry's tick is not a decimal string")
        head = _digest_text(item["head"], "an entry's head", None)
        try:
            header = parse_descriptor(item["header"])
        except FluxError:
            raise _refuse(None, "a header's descriptor is not one the store accepts") from None
        if header.media_type != RECORD_JSON:
            raise _refuse(None, "a header is not of the record media type")
        if entries and int(tick) <= entries[-1].tick:
            raise _refuse(None, "its entries are not in rising tick order")
        entries.append(ReceiptEntry(int(tick), head, header))
    if entries[0].tick != 0:
        raise _refuse(None, "its first entry is not the genesis checkpoint, tick 0")
    return entries


def kept(entries: Sequence[ReceiptEntry]) -> List[ReceiptEntry]:
    """Genesis and the last :data:`KEEP` checkpoints of *entries*, by tick."""
    ordered = sorted(entries, key=lambda entry: entry.tick)
    genesis = [entry for entry in ordered if entry.tick == 0]
    rest = [entry for entry in ordered if entry.tick != 0]
    return genesis + rest[-KEEP:]


# -- writing and reading ----------------------------------------------------------------------


def write_checkpoint(
    store: Path,
    *,
    tick: int,
    head: str,
    kernel: str,
    plan_digest: str,
    clone_id: str,
    rows: Mapping[str, int],
    tree_edge: Sequence[str],
    plain: bytes,
    entries: int = 0,
    outcomes: int = 0,
    arrival_cursor: int = 0,
) -> ReceiptEntry:
    """Write the body, then the header, to *store*; the receipt entry that commits them.

    Nothing cites the blobs until the caller writes the receipt, so a crash here leaves only blobs
    the next prune removes.
    """
    from flux_engine.store.blobs import write_blob

    if over_ceiling(plain):
        raise _refuse(tick, "the body is above the ceiling of 1 GiB")
    body = write_blob(store, NDJSON_GZIP, gzip.compress(plain, mtime=0))
    document = _header_document(
        tick=tick,
        kernel=kernel,
        plan_digest=plan_digest,
        clone_id=clone_id,
        rows=rows,
        tree_edge=tree_edge,
        body=body,
        plain=plain,
        entries=entries,
        outcomes=outcomes,
        arrival_cursor=arrival_cursor,
    )
    header = write_blob(store, RECORD_JSON, canonical_bytes(document))
    return ReceiptEntry(tick, head, header)


def read_header(store: Path, entry: ReceiptEntry, *, streams: Sequence[str]) -> Header:
    """The header the receipt *entry* cites, read through ADR 0040's reader and checked for its shape.

    The caller checks what only the clone knows (the receipt's head against the recorded leaves,
    the kernel, the clone id, the plan digest, the tree edge and the rows) before it reads the body
    with :func:`read_body`, so a header that does not hold costs no inflation.
    """
    from flux_engine.store.blobs import read_blob

    try:
        data = read_blob(store, entry.header)
    except FluxError as error:
        # The store's refusals name the store, the digest and the check, never a byte of a blob.
        raise _refuse(entry.tick, f"the header fails its read: {error.detail}") from None
    return _read_header(data, entry.tick, streams)


def read_body(
    store: Path, header: Header, *, streams: Sequence[str], entities: int
) -> List[BodyLine]:
    """The lines of *header*'s body: read, inflated and decoded, one line for each of *entities*.

    A body holds one line for each entity of each stream, each at most 1 MiB, so a stated plain
    size above that is refused before the body is opened, as one above the 1 GiB ceiling is, and
    a body with more lines than *entities* is refused at the first line past them.
    """
    from flux_engine.store.blobs import read_blob
    from flux_engine.store.media import inflate_ndjson

    tick = header.tick
    if header.plain_size > entities * (_MAX_LINE_BYTES + 1):
        raise _refuse(tick, "the stated plain size is more than its entities' lines can hold")
    try:
        stored = read_blob(store, header.body)
        plain = inflate_ndjson(
            stored, plain_size=header.plain_size, plain_digest=header.plain_digest
        )
    except FluxError as error:
        raise _refuse(tick, f"the body fails its read: {error.detail}") from None
    del stored
    return _decode_body(plain, streams, tick, entities=entities)


def cited_blobs(
    store: Path, entries: Sequence[ReceiptEntry], *, streams: Sequence[str]
) -> Tuple[Optional[List[Descriptor]], Optional[str]]:
    """Every blob the checkpoints *entries* cite (each header and its body) and ``None``; or ``None`` and why not.

    A prune keeps exactly these. When a kept header is of another format, or cannot be read, its
    body cannot be named, so the caller prunes nothing rather than delete a blob a checkpoint may
    still cite, and says which of the two it is.
    """
    from flux_engine.store.blobs import read_blob

    found: List[Descriptor] = []
    for entry in entries:
        try:
            header = _read_header(read_blob(store, entry.header), entry.tick, streams)
        except UnknownCheckpoint:
            return None, f"the checkpoint of tick {entry.tick} is of another format"
        except (FluxError, RecursionError, ValueError):
            return None, f"the header of the checkpoint of tick {entry.tick} does not read"
        found.extend((entry.header, header.body))
    return found, None
