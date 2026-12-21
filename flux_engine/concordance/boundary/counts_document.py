# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""What leaves the owner's side of an event log: directly-follows counts, as one document.

An event log is records (ADR 0047), and what may leave is a count of how often one activity
directly follows another on the same object, for the edges the owner declared. This module writes
those counts as one document that names its format and version, and reads one back under bounds
(ADR 0050). It is the counterpart of :mod:`flux_engine.concordance.boundary.state_document`, with
the same envelope (``_producer``, ``_schemaURL``), the same way of writing and the same refusals, which are
``FLX-5044``.

The document holds the rows ``DirectlyFollowsCounts.to_document`` gives (every declared edge, in
order, zeros kept), the digest of the declaration the counts answer, and the minimum count the
document was written under. Nothing of the log is in it: no id, no time, no attribute, no size,
no number of events or objects, and no path.

**The minimum count.** An edge that few objects took can say something about them, so the owner sets
a floor, ``minCount`` (1 to 1,000, five when not given). It is held to the number of distinct
objects that took the step, not to the count, because one object that repeats a step makes a count
that no other object stands behind. An edge that from 1 up to ``minCount - 1`` objects took is
refused and nothing is written; an edge no object took, and an edge that ``minCount`` objects or
more took, pass. The document records the floor it was written under, and the reader refuses a
document that holds a count beneath it, which is all a reader can check, since the document does
not say how many objects stand behind a count. The floor is per document: it does not stop a
reader who holds two documents over overlapping logs from subtracting one from the other.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Dict, List, Mapping, Optional, Tuple, Union

from flux_engine.concordance.boundary.event_declaration import declaration_digest
from flux_engine.concordance.boundary.ocel import DirectlyFollowsCounts
from flux_engine.concordance.boundary.state_document import (
    _URI_SCHEME,
    StateDocumentLimits,
    _digest,
    _members,
    _parse,
    _refuse,
    _text,
    _whole,
    shown_text,
)
from flux_engine.concordance.errors import FLX_5044
from flux_engine.core.canonical import nfc
from flux_engine.core.errors import FluxError
from flux_engine.lineage.emitter import OPENLINEAGE_PRODUCER
from flux_engine.safeio import UnsafeFileError, read_bytes_nofollow, write_text_new

__all__ = [
    "COUNTS_DOCUMENT_SCHEMA_URL",
    "DEFAULT_MIN_COUNT",
    "MAX_MIN_COUNT",
    "MAX_ROWS",
    "CountsDocument",
    "CountsDocumentLimits",
    "check_document_fits",
    "check_min_count",
    "check_output_name",
    "counts_document",
    "load_counts_document",
    "read_counts_document",
    "refuse_small_counts",
    "render_counts_document",
    "write_counts_document",
]

#: The envelope's ``_schemaURL`` for format 1-0-0. The version is part of it.
COUNTS_DOCUMENT_SCHEMA_URL = (
    "https://agenticstiger.github.io/flux/engine/spec/boundary-counts/1-0-0/FluxBoundaryCounts.json"
)

#: The floor when the owner sets none, and the largest the owner may set.
DEFAULT_MIN_COUNT = 5
MAX_MIN_COUNT = 1_000

#: The most rows a document holds: a declaration holds at most 64 object types of 256 edges.
MAX_ROWS = 64 * 256

_KNOWN_FORMATS = frozenset({COUNTS_DOCUMENT_SCHEMA_URL})
_ENVELOPE = frozenset({"_producer", "_schemaURL", "counts"})
_COUNTS = frozenset({"declaration", "directlyFollows", "minCount"})
_DECLARATION = frozenset({"digest"})
_ROW = frozenset({"objectType", "from", "to", "count"})

#: How many rows a refusal for a count beneath the floor names.
_NAMED_ROWS = 10

#: The largest count a document holds, to render the worst document with.
_MAX_COUNT = 9_007_199_254_740_991


@dataclass(frozen=True)
class CountsDocumentLimits(StateDocumentLimits):
    """What a read of a counts document accepts, as bounds on the file before it is built."""

    max_bytes: int = 8 * 1024 * 1024
    max_containers: int = 200_000
    max_depth: int = 8
    max_string_chars: int = 1_024

    def __post_init__(self) -> None:
        for name in ("max_bytes", "max_containers", "max_depth", "max_string_chars"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                _refuse(
                    "the counts document bounds",
                    f"hold a {name} that is not a whole number of at least 1",
                )


@dataclass(frozen=True)
class CountsDocument:
    """A counts document that was read and found to be in format 1-0-0."""

    declaration_digest: str
    min_count: int
    rows: Tuple[Mapping[str, Any], ...] = field(repr=False)


def check_min_count(min_count: Any) -> int:
    """The floor as a whole number from 1 to 1,000, or a refusal (``FLX-5044``)."""
    if (
        isinstance(min_count, bool)
        or not isinstance(min_count, int)
        or not (1 <= min_count <= MAX_MIN_COUNT)
    ):
        _refuse("the minimum count", f"is a whole number from 1 to {MAX_MIN_COUNT}")
    return min_count


def _agree(counts: Mapping[Any, int], objects: Mapping[Any, int]) -> bool:
    """Whether objects stand behind a count exactly when there is one, and never more than it."""
    if set(counts) != set(objects):
        return False
    return all(
        (count > 0) == (objects[key] > 0) and objects[key] <= count for key, count in counts.items()
    )


def refuse_small_counts(counts: DirectlyFollowsCounts, min_count: int) -> None:
    """Refuse (``FLX-5044``) an edge that from 1 to ``min_count - 1`` objects took.

    The floor is held to the distinct objects behind each count when the counts carry them, and to
    the counts when they do not (a value built by hand): a count made by one object that repeats
    a step is not a count that any other object stands behind. A step no object took passes. The
    refusal names edges and never counts.
    """
    floor = check_min_count(min_count)
    basis = counts.objects if counts.objects is not None else counts.counts
    if counts.objects is not None and not _agree(counts.counts, counts.objects):
        _refuse("the counts", "do not agree with the objects behind them")
    small = [key for key, standing in sorted(basis.items()) if 0 < standing < floor]
    if not small:
        return
    named = "; ".join(
        f"object type '{shown_text(a)}', from '{shown_text(b)}' to '{shown_text(c)}'"
        for a, b, c in small[:_NAMED_ROWS]
    )
    more = f", and {len(small) - _NAMED_ROWS} more" if len(small) > _NAMED_ROWS else ""
    raise FluxError(
        FLX_5044,
        f"the counts hold {len(small)} edge{'s' if len(small) != 1 else ''} that fewer than "
        f"{floor} objects took, and nothing was written: {named}{more}. "
        "Keep this message on the owner's side: it says which edges are small. "
        "Drop the edge from the declaration, or set a lower --min-count if the owner accepts "
        "what an edge that few objects took says",
    )


def check_document_fits(edges: Mapping[str, Any], min_count: int) -> None:
    """Refuse (``FLX-5044``) a declaration whose document the reader would not read.

    Every declared edge is a row and every row repeats its names, so a declaration that is within
    its own bounds can still give a document past the reader's. The worst document is rendered with
    the largest count in every row, and read back under the reader's bounds. It is the question
    that is wrong, not the log, so it is asked before the log is opened.
    """
    floor = check_min_count(min_count)
    worst = {
        (object_type, source, target): _MAX_COUNT
        for object_type, pairs in edges.items()
        for source, target in pairs
    }
    text = render_counts_document(
        DirectlyFollowsCounts(counts=MappingProxyType(worst)), min_count=floor
    )
    unreadable: Optional[str] = None
    try:
        load_counts_document(text.encode("ascii"), where="the document")
    except FluxError as error:
        unreadable = error.detail
    if unreadable is not None:
        _refuse(
            "the declaration",
            f"would give a document this reader does not read: {unreadable}. "
            "Declare fewer edges or shorter names",
        )


def check_output_name(path: Any) -> None:
    """Refuse (``FLX-5044``) an output that could not be written, before anything is read.

    A name that is taken, a missing directory and a directory that cannot be written to are
    found here, so the owner does not wait for a log to be read to learn it. The hard link that
    the writer ends with stays the authority: this only asks first.
    """
    if not isinstance(path, (str, Path)):
        _refuse("the output", "is a path, which is a string or a Path")
    target = Path(path)
    failure: Optional[str] = None
    try:
        taken = os.path.lexists(target)
        parent = target.parent
        listable = os.path.isdir(parent) and os.access(parent, os.W_OK | os.X_OK)
    except (ValueError, OSError):
        taken, listable = False, True
        failure = "has a name that no file can have"
    if failure is None and taken:
        failure = "is taken, and the document is written to a new name only"
    elif failure is None and not os.path.isdir(target.parent):
        failure = "has no directory beside it to be written to"
    elif failure is None and not listable:
        failure = "is in a directory that cannot be written to"
    if failure is not None:
        raise FluxError(FLX_5044, f"the output {shown_text(str(target))} {failure}")


def _digest_of_rows(keys: Any) -> str:
    """The digest of the declaration that the declared edges ``keys`` are, rebuilt from them.

    Every declared edge is a row, so the declaration is the rows: the digest cannot name another
    question than the one the rows answer.
    """
    declared: Dict[str, List[Tuple[str, str]]] = {}
    for object_type, source, target in keys:
        declared.setdefault(object_type, []).append((source, target))
    return declaration_digest(declared)


def counts_document(counts: DirectlyFollowsCounts, *, min_count: int) -> Dict[str, Any]:
    """The envelope around the rows of *counts*, the declaration's digest and the floor.

    The floor is held here, so no document is built that holds an edge that too few objects took.
    The digest is that of the declaration the rows are: it is computed from them.
    """
    refuse_small_counts(counts, min_count)
    return {
        "_producer": OPENLINEAGE_PRODUCER,
        "_schemaURL": COUNTS_DOCUMENT_SCHEMA_URL,
        "counts": {
            "declaration": {"digest": _digest_of_rows(counts.counts)},
            "directlyFollows": counts.to_document(),
            "minCount": min_count,
        },
    }


def render_counts_document(counts: DirectlyFollowsCounts, *, min_count: int) -> str:
    """The text of the document: sorted keys, two spaces, ASCII only, one final newline.

    ASCII only, so a name that holds a control or a bidirectional character is written out and
    a reader of the text sees what a parser sees.
    """
    document = counts_document(counts, min_count=min_count)
    return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=True) + "\n"


def write_counts_document(
    path: Union[str, Path],
    counts: DirectlyFollowsCounts,
    *,
    min_count: int = DEFAULT_MIN_COUNT,
) -> Path:
    """Write the document of *counts* to *path*, a name that must not exist (``FLX-5044``).

    An edge that from 1 to ``min_count - 1`` objects took is refused first and nothing is written. A taken name,
    a link and a directory are refused and left as they were, a missing directory is not made,
    and the text lands whole or not at all.
    """
    if not isinstance(path, (str, Path)):
        _refuse("the output", "is a path, which is a string or a Path")
    target = Path(path)
    text = render_counts_document(counts, min_count=min_count)
    # A document this reader would refuse is not written: a name longer than the reader's bound,
    # say, would leave the owner with a file nobody can read.
    unreadable: Optional[str] = None
    try:
        load_counts_document(text.encode("ascii"), where="the document")
    except FluxError as error:
        unreadable = error.detail
    if unreadable is not None:
        _refuse("the output", f"would not be a document this reader reads: {unreadable}")
    failure: Optional[str] = None
    try:
        write_text_new(target, text, mode=0o600)
    except FileExistsError:
        failure = "is taken, and the document is written to a new name only"
    except UnsafeFileError as exc:
        failure = "cannot be created without replacing a name: " + exc.detail.rsplit(": ", 1)[-1]
    except FileNotFoundError:
        failure = "has no directory beside it to be written to"
    except (ValueError, UnicodeError):
        failure = "has a name that no file can have"
    except OSError as exc:
        failure = f"could not be written: {exc.strerror or 'an error'}"
    if failure is not None:
        raise FluxError(FLX_5044, f"the output {shown_text(str(target))} {failure}")
    return target


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def _name(value: Any, where: str, place: str) -> str:
    text = _text(value, where, place)
    if nfc(text) != text:
        _refuse(where, f"has a name that is not in Unicode normal form C at {place}")
    return text


def _row(entry: Any, where: str, place: str, floor: int) -> Tuple[Tuple[str, str, str], int]:
    _members(entry, _ROW, where, place)
    key = (
        _name(entry["objectType"], where, f"{place}.objectType"),
        _name(entry["from"], where, f"{place}.from"),
        _name(entry["to"], where, f"{place}.to"),
    )
    count = _whole(entry["count"], where, f"{place}.count", least=0)
    if 0 < count < floor:
        _refuse(where, f"holds a count beneath its own minCount at {place}.count")
    return key, count


def _checked(document: Dict[str, Any], where: str) -> CountsDocument:
    _members(document, _ENVELOPE, where, "the document")
    producer = _text(document["_producer"], where, "_producer")
    if _URI_SCHEME.match(producer) is None:
        _refuse(where, "has no URI at _producer")
    schema_url = document["_schemaURL"]
    if not isinstance(schema_url, str) or schema_url not in _KNOWN_FORMATS:
        _refuse(where, "names a format or version this reader does not know at _schemaURL")
    counts = document["counts"]
    _members(counts, _COUNTS, where, "counts")
    _members(counts["declaration"], _DECLARATION, where, "counts.declaration")
    digest = _digest(counts["declaration"]["digest"], where, "counts.declaration.digest")
    floor = counts["minCount"]
    if isinstance(floor, bool) or not isinstance(floor, int) or not 1 <= floor <= MAX_MIN_COUNT:
        _refuse(where, f"has no whole number from 1 to {MAX_MIN_COUNT} at counts.minCount")
    entries = counts["directlyFollows"]
    if not isinstance(entries, list) or not entries:
        _refuse(where, "has no list of rows at counts.directlyFollows")
    if len(entries) > MAX_ROWS:
        _refuse(where, f"has more than {MAX_ROWS} rows at counts.directlyFollows")
    rows: List[Mapping[str, Any]] = []
    previous: Optional[Tuple[str, str, str]] = None
    for index, entry in enumerate(entries):
        place = f"counts.directlyFollows[{index}]"
        key, _count = _row(entry, where, place, floor)
        if previous is not None and key <= previous:
            _refuse(where, f"has rows out of order, or one twice, at {place}")
        previous = key
        rows.append(dict(entry))
    if digest != _digest_of_rows(
        (str(row["objectType"]), str(row["from"]), str(row["to"])) for row in rows
    ):
        _refuse(
            where, "names a declaration other than the rows answer at counts.declaration.digest"
        )
    return CountsDocument(declaration_digest=digest, min_count=floor, rows=tuple(rows))


def load_counts_document(
    data: bytes,
    *,
    where: str = "the counts document",
    limits: CountsDocumentLimits = CountsDocumentLimits(),
) -> CountsDocument:
    """Read *data* as a counts document in a format this reader knows, or refuse it (``FLX-5044``).

    *where* names the document in a refusal; the caller gives the file's name. The bounds are
    those of :func:`read_counts_document`.
    """
    document = _parse(data, limits, where)
    return _checked(document, where)


def read_counts_document(
    path: Union[str, Path], *, limits: CountsDocumentLimits = CountsDocumentLimits()
) -> CountsDocument:
    """Read the counts document at *path*: a regular file, the file itself never a link, under the bounds.

    A refusal is raised again from this frame, which holds the path and the bounds and not
    the bytes, so a traceback that is kept or printed with its locals carries no part of the
    file.
    """
    failure: Optional[str] = None
    try:
        return _read(path, limits)
    except FluxError as error:
        failure = error.detail
    raise FluxError(FLX_5044, failure)


def _read(path: Union[str, Path], limits: CountsDocumentLimits) -> CountsDocument:
    if not isinstance(limits, CountsDocumentLimits):
        _refuse("the counts document", "was given bounds that are not a CountsDocumentLimits")
    where = f"the counts document {shown_text(str(path))}"
    failure: Optional[str] = None
    data = b""
    try:
        data = read_bytes_nofollow(Path(path), limit=limits.max_bytes + 1)
    except UnsafeFileError as exc:
        failure = f"cannot be opened: {exc.detail.rsplit(': ', 1)[-1]}"
    except OSError as exc:
        failure = f"could not be read: {exc.strerror or 'an error'}"
    except ValueError:
        failure = "cannot be opened: the name holds a character no file name can"
    except (MemoryError, OverflowError):
        failure = "could not be read under the byte bound it was given"
    if failure is not None:
        _refuse(where, failure)
    if len(data) > limits.max_bytes:
        _refuse(where, f"is larger than max_bytes ({limits.max_bytes})")
    document = _parse(data, limits, where)
    return _checked(document, where)
