# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""An object-centric event log read inside the boundary -- SEAM-FIDELITY-SPEC §4.

The owner's event log is an OCEL 2.0 JSON file. It holds events and the objects
they touch, so it is records, and records never leave the boundary. What
leaves is one kind of aggregate: for each declared object type and each
declared edge ``(a, b)``, the number of times activity ``b`` comes directly
after activity ``a`` on the same object. :func:`directly_follows_counts` is that
function. It returns integers and nothing else: no id, no time, no attribute.
The keys of the result are the declared names in Unicode normal form C, and a
declaration whose names collide in that form is refused.

**What is read.** Only the fields the counts need: the names in ``objectTypes``
and ``eventTypes``, each object's ``id`` and ``type``, and each event's ``id``,
``type``, ``time`` and the ``objectId`` of each of its ``relationships``.
Attributes are walked for the size bounds and otherwise ignored. A number
written with a fraction or an exponent is never turned into a binary float
(KERNEL-SPEC §2.1); it is read as a placeholder, since no attribute is read.

**How the order is fixed.** The events of one object are ordered by instant,
then by their position in the file. An instant is an RFC 3339 date-time with
an offset and no more than millisecond precision, the same reading the
virtual clock uses, so a leap second is refused. Events at one instant keep their
file order, so a partition must keep that order too. An event that names one
object more than once counts once for it. An event with no ``relationships``
touches no object.

**What counts are over.** Per object, so counts over logs that hold disjoint
objects add up. A partition must hold every event of each of its objects, and
an event that touches objects in two partitions has to be written out in each
with only the objects that partition holds: a reference to an object the log
does not hold is refused. An object whose events are split between two logs
is two shorter objects, and the counts will not say so.

**What a declaration is.** The caller names, per object type, the edges it
wants. Only those edges are counted. An event of any other activity stays in
its object's sequence, so it is not counted but it still separates the events
around it: with ``A``, ``C``, ``B`` on one object and only ``(A, B)`` declared,
``B`` does not directly follow ``A`` and the count is zero. A declared edge
nothing followed is in the result with a count of zero, and so is a declared
object type or activity the log does not hold: the returned counts say nothing
about what the log holds beyond the counts that were asked for. How long the
call takes is not hidden, and it grows with the objects of the declared types.

**Hostile input.** The file is opened through :mod:`flux_engine.safeio`: the
last part of the path must not be a link, and the file must be a regular file;
a link in a directory above it is followed, as safeio's own notes say. The path
must be absolute. The file's size and the count of its containers are bounded
before it is parsed, and the document is bounded in events, objects,
relationships, nesting and string length. A non-finite number and a key that
appears twice are refused, and so is a document that is not a JSON object. A
URL with a control character or a space in it, or with a ``?`` or a ``#``, is
refused, because parsing would drop them and the file read would not be the one
named; a file name that holds one is written percent-encoded. Every refusal is ``FLX-5043`` and names the file and, where there is
one, the place inside it. None repeats a value from the file. None carries the
exception it came from, which would hold the file, and a refusal from
:func:`read_ocel_log` is raised from a frame that holds only the URL and the
bounds, so a handler that prints locals prints none of the file. This holds for
any file. An argument a caller builds wrongly, such as a mapping whose methods
raise, raises its own error.

What this does not close. The standard library parses the whole document
before the structural bounds are checked, so the bounds on bytes and on
containers are what limit memory, and a parsed document takes up to about fifty
times the bytes it came from: raise a bound only for a log that is meant to be
that large. The counts are exact. Nothing here applies a disclosure floor or
noise: that is the job of the document that writes the counts out
(:mod:`flux_engine.concordance.boundary.counts_document`, ADR 0050), which holds
each edge to the distinct objects behind it (``objects``).
"""

from __future__ import annotations

import json
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType
from typing import Any, Dict, FrozenSet, List, Mapping, NoReturn, Optional, Sequence, Set, Tuple
from urllib.parse import unquote, urlparse

from flux_engine.concordance.errors import FLX_5043
from flux_engine.core.canonical import nfc
from flux_engine.core.clock import parse_rfc3339_ms
from flux_engine.core.errors import FluxError
from flux_engine.safeio import UnsafeFileError, read_bytes_nofollow

__all__ = [
    "DirectlyFollowsCounts",
    "OcelLimits",
    "OcelLog",
    "directly_follows_counts",
    "read_ocel_log",
]

#: The most of a path a refusal prints. A path is the operator's, not the file's;
#: it is cut so a very long one does not fill a log line.
_SHOWN_PATH = 200

#: Unicode categories a path's refusal text writes out: controls, format characters
#: (such as a right-to-left override) and line and paragraph separators.
_UNPRINTED = frozenset({"Cc", "Cf", "Zl", "Zp"})

_LIMIT_NAMES = (
    "max_bytes",
    "max_containers",
    "max_events",
    "max_objects",
    "max_relationships",
    "max_depth",
    "max_string_chars",
)


@dataclass(frozen=True)
class OcelLimits:
    """The bounds a log is read under. Each must be at least 1.

    The defaults hold a large real log and refuse a file made to exhaust memory.
    Raise one only for a log that is meant to exceed it. ``max_containers`` bounds
    the objects and lists of the whole document, attributes included, and is
    checked before the file is parsed.
    """

    max_bytes: int = 16 * 1024 * 1024
    max_containers: int = 2_000_000
    max_events: int = 1_000_000
    max_objects: int = 1_000_000
    max_relationships: int = 4_000_000
    max_depth: int = 16
    max_string_chars: int = 65_536

    def __post_init__(self) -> None:
        for name in _LIMIT_NAMES:
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be an integer of at least 1")


@dataclass(frozen=True)
class _Event:
    """One event, reduced to what the counts read."""

    index: int = field(repr=False)
    activity: str = field(repr=False)
    time_ms: int = field(repr=False)
    objects: Tuple[str, ...] = field(repr=False)


@dataclass(frozen=True)
class OcelLog:
    """A log read inside the boundary. It prints no record and is not published."""

    source: str
    object_types: FrozenSet[str] = field(repr=False)
    event_types: FrozenSet[str] = field(repr=False)
    objects: Tuple[Tuple[str, str], ...] = field(repr=False)
    events: Tuple[_Event, ...] = field(repr=False)


@dataclass(frozen=True)
class DirectlyFollowsCounts:
    """The directly-follows counts that may leave the boundary, in normal form C.

    ``objects`` holds, for each of the same keys, how many distinct objects took the step at
    least once. It never leaves the boundary on its own: it is what a disclosure floor is held
    to, since one object that repeats a step makes a count that no other object stands behind.
    It is ``None`` for a value built by hand from counts alone.
    """

    counts: Mapping[Tuple[str, str, str], int] = field(repr=False)
    objects: Optional[Mapping[Tuple[str, str, str], int]] = field(default=None, repr=False)

    def to_document(self) -> List[Dict[str, Any]]:
        """The counts as rows sorted by object type, then ``from``, then ``to``."""
        return [
            {"objectType": object_type, "from": source, "to": target, "count": count}
            for (object_type, source, target), count in sorted(self.counts.items())
        ]


#: What a number written with a fraction or an exponent reads as. No attribute is
#: read, so the value is never used; it is not a binary float.
_UNREAD = Decimal(0)


def _refuse(where: str, why: str) -> NoReturn:
    raise FluxError(FLX_5043, f"{where} {why}")


def _shown(path: str) -> str:
    """The part of a path a refusal prints, with control characters written out."""
    cut = path if len(path) <= _SHOWN_PATH else path[:_SHOWN_PATH]
    plain = "".join(_written(c) if unicodedata.category(c) in _UNPRINTED else c for c in cut)
    return plain if len(path) <= _SHOWN_PATH else plain + "..."


def _written(character: str) -> str:
    code = ord(character)
    return f"\\u{code:04x}" if code <= 0xFFFF else f"\\U{code:08x}"


def _local_path(uri: str) -> str:
    """The absolute path of a ``file://`` URL on this host, or a refusal.

    Every refusal here is raised outside an ``except`` block, so none carries the
    parser's exception, which holds the text it was given.
    """
    where = "the event log"
    if type(uri) is not str:
        _refuse(where, "is read from a file:// URL, which is a string")
    if any(ord(c) <= 0x20 or ord(c) == 0x7F for c in uri):
        _refuse(where, "is read from a file:// URL that has a control character or a space in it")
    if "?" in uri or "#" in uri:
        _refuse(
            where,
            "is read from a file:// URL that has a query or a fragment marker in it "
            "(write ? as %3F and # as %23 in a file name)",
        )
    failure: Optional[str] = None
    path = ""
    try:
        parsed = urlparse(uri)
        path = unquote(parsed.path, errors="strict")
    except ValueError:
        failure = "is read from a file:// URL, and this one cannot be read as a URL"
    if failure is not None:
        _refuse(where, failure)
    if parsed.scheme != "file":
        _refuse(
            where,
            "is read from a file:// URL; got "
            + (
                f"the scheme {_shown(parsed.scheme)!r}"
                if parsed.scheme
                else "a bare path, which is not a URL"
            ),
        )
    if parsed.netloc not in ("", "localhost"):
        _refuse(where, "names no host other than localhost")
    if not path.startswith("/") or "\x00" in path:
        _refuse(where, "names no readable absolute path")
    encodable = True
    try:
        path.encode("utf-8")
    except UnicodeEncodeError:
        encodable = False
    if not encodable:
        _refuse(where, "names a path that UTF-8 cannot hold")
    return path


def _text(value: Any, where: str, place: str) -> str:
    """A string that UTF-8 can hold, in Unicode normal form C."""
    if not isinstance(value, str):
        _refuse(where, f"has a value at {place} that is not a string")
    clean = True
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        clean = False
    if not clean:
        _refuse(where, f"has a string at {place} that UTF-8 cannot hold")
    return nfc(value)


def _section(document: Mapping[str, Any], name: str, where: str) -> List[Any]:
    section = document.get(name)
    if not isinstance(section, list):
        _refuse(where, f"has no list at {name}")
    return section


def _bounded_walk(document: Any, limits: OcelLimits, where: str) -> None:
    """Refuse a document nested deeper, or holding a longer string, than the bounds."""
    longest = limits.max_string_chars
    stack: List[Tuple[Any, int]] = [(document, 1)]
    while stack:
        node, depth = stack.pop()
        if isinstance(node, dict):
            for key in node:
                if len(key) > longest:
                    _refuse(where, f"holds a string longer than max_string_chars ({longest})")
            children: Any = node.values()
        else:
            children = node
        for child in children:
            if isinstance(child, (dict, list)):
                if depth + 1 > limits.max_depth:
                    _refuse(where, f"is nested deeper than max_depth ({limits.max_depth})")
                if child:
                    stack.append((child, depth + 1))
            elif isinstance(child, str) and len(child) > longest:
                _refuse(where, f"holds a string longer than max_string_chars ({longest})")


def _parse(data: bytes, limits: OcelLimits, where: str) -> Any:
    failure: Optional[str] = None
    text = ""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        failure = "is not UTF-8 text"
    if failure is not None:
        _refuse(where, failure)
    if text.startswith("\ufeff"):
        _refuse(where, "starts with a byte order mark, which JSON does not allow")

    def no_constant(_name: str) -> NoReturn:
        _refuse(where, "holds a number that is not finite, which JSON does not allow")

    def no_repeat(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
        seen: Dict[str, Any] = {}
        for key, value in pairs:
            if key in seen:
                _refuse(where, "holds an object with a duplicate key")
            seen[key] = value
        return seen

    document: Any = None
    try:
        document = json.loads(
            text,
            parse_constant=no_constant,
            parse_float=lambda _text: _UNREAD,
            object_pairs_hook=no_repeat,
        )
    except json.JSONDecodeError as exc:
        failure = f"is not JSON: {exc.msg} (line {exc.lineno})"
    except RecursionError:
        failure = "is nested too deeply to read"
    except MemoryError:
        failure = "is too large to read"
    except ValueError:
        failure = "holds a number too long to read"
    if failure is not None:
        _refuse(where, failure)
    if not isinstance(document, dict):
        _refuse(where, "is not a JSON object")
    _bounded_walk(document, limits, where)
    return document


def _names(entries: List[Any], section: str, where: str) -> FrozenSet[str]:
    """The ``name`` of each entry of ``objectTypes`` or ``eventTypes``, each once."""
    seen: Set[str] = set()
    for index, entry in enumerate(entries):
        place = f"{section}[{index}].name"
        if not isinstance(entry, dict) or "name" not in entry:
            _refuse(where, f"has no name at {place}")
        name = _text(entry["name"], where, place)
        if name in seen:
            _refuse(where, f"repeats a name at {place}")
        seen.add(name)
    return frozenset(seen)


def _read_bytes(path: str, limits: OcelLimits, where: str) -> bytes:
    failure: Optional[str] = None
    data = b""
    try:
        data = read_bytes_nofollow(Path(path), limit=limits.max_bytes + 1)
    except UnsafeFileError as exc:
        failure = f"cannot be opened: {exc.detail.rsplit(': ', 1)[-1]}"
    except OSError as exc:
        failure = f"could not be read: {exc.strerror or 'an error'}"
    except (MemoryError, OverflowError):
        failure = "could not be read under the byte bound it was given"
    except ValueError:
        failure = "could not be read"
    if failure is not None:
        _refuse(where, failure)
    return data


def read_ocel_log(uri: str, *, limits: OcelLimits = OcelLimits()) -> OcelLog:
    """Read an OCEL 2.0 JSON log from a ``file://`` URL, or refuse it (``FLX-5043``).

    The work is done in :func:`_read_log`; a refusal from it is raised again here,
    outside the ``except`` block, from a frame that holds only the URL and the
    bounds. The refusal that left :func:`_read_log` would carry, in its traceback,
    the frames that held the file's bytes and ids.
    """
    if not isinstance(limits, OcelLimits):
        _refuse("the event log", "was given bounds that are not an OcelLimits")
    refusal: Optional[str] = None
    log: Optional[OcelLog] = None
    try:
        log = _read_log(uri, limits)
    except FluxError as exc:
        refusal = exc.detail
    if refusal is not None:
        raise FluxError(FLX_5043, refusal)
    assert log is not None
    return log


def _read_log(uri: str, limits: OcelLimits) -> OcelLog:
    path = _local_path(uri)
    where = f"the event log at {_shown(path)}"
    data = _read_bytes(path, limits, where)
    if len(data) > limits.max_bytes:
        _refuse(
            where,
            f"is larger than max_bytes ({limits.max_bytes} bytes); for a log that is meant to be "
            "larger, raise it with --max-log-bytes of `fluxsim boundary count`",
        )
    # Every list or object opens with one of these two bytes, so the count is an
    # upper bound on the containers the parser will build, and it is taken
    # before a single one is built.
    if data.count(b"[") + data.count(b"{") > limits.max_containers:
        _refuse(where, f"holds more containers than max_containers ({limits.max_containers})")
    document = _parse(data, limits, where)

    object_entries = _section(document, "objectTypes", where)
    event_entries = _section(document, "eventTypes", where)
    raw_objects = _section(document, "objects", where)
    raw_events = _section(document, "events", where)
    if len(raw_objects) > limits.max_objects:
        _refuse(where, f"holds more objects than max_objects ({limits.max_objects})")
    if len(raw_events) > limits.max_events:
        _refuse(where, f"holds more events than max_events ({limits.max_events})")
    object_types = _names(object_entries, "objectTypes", where)
    event_types = _names(event_entries, "eventTypes", where)

    object_type_of: Dict[str, str] = {}
    for index, entry in enumerate(raw_objects):
        if not isinstance(entry, dict):
            _refuse(where, f"has an entry that is not an object at objects[{index}]")
        object_id = _text(entry.get("id"), where, f"objects[{index}].id")
        object_type = _text(entry.get("type"), where, f"objects[{index}].type")
        if object_id in object_type_of:
            _refuse(where, f"repeats an id at objects[{index}].id")
        if object_type not in object_types:
            _refuse(where, f"has a type at objects[{index}].type that objectTypes does not declare")
        object_type_of[object_id] = object_type

    seen_events: Set[str] = set()
    events: List[_Event] = []
    relationship_total = 0
    for index, entry in enumerate(raw_events):
        if not isinstance(entry, dict):
            _refuse(where, f"has an entry that is not an object at events[{index}]")
        event_id = _text(entry.get("id"), where, f"events[{index}].id")
        activity = _text(entry.get("type"), where, f"events[{index}].type")
        if event_id in seen_events:
            _refuse(where, f"repeats an id at events[{index}].id")
        seen_events.add(event_id)
        if activity not in event_types:
            _refuse(where, f"has a type at events[{index}].type that eventTypes does not declare")
        if "time" not in entry:
            _refuse(where, f"has no time at events[{index}].time")
        time_text = entry["time"]
        if not isinstance(time_text, str):
            _refuse(where, f"has a time at events[{index}].time that is not a string")
        time_ms: Optional[int] = None
        try:
            time_ms = parse_rfc3339_ms(time_text)
        except FluxError:
            time_ms = None
        if time_ms is None:
            _refuse(
                where,
                f"has a time at events[{index}].time that is not an RFC 3339 date-time "
                "with an offset and at most millisecond precision",
            )
        relationships = entry.get("relationships", [])
        if not isinstance(relationships, list):
            _refuse(where, f"has no list at events[{index}].relationships")
        relationship_total += len(relationships)
        if relationship_total > limits.max_relationships:
            _refuse(
                where,
                f"holds more relationships than max_relationships ({limits.max_relationships})",
            )
        touched: Dict[str, None] = {}
        for position, relationship in enumerate(relationships):
            place = f"events[{index}].relationships[{position}]"
            if not isinstance(relationship, dict):
                _refuse(where, f"has an entry that is not an object at {place}")
            object_id = _text(relationship.get("objectId"), where, f"{place}.objectId")
            if object_id not in object_type_of:
                _refuse(where, f"refers to an object that is not in the log at {place}.objectId")
            touched[object_id] = None
        events.append(
            _Event(index=index, activity=activity, time_ms=time_ms, objects=tuple(touched))
        )

    return OcelLog(
        source=_shown(path),
        object_types=object_types,
        event_types=event_types,
        objects=tuple(object_type_of.items()),
        events=tuple(events),
    )


def _encodable(name: str, where: str) -> None:
    """Refuse a declared name that UTF-8 cannot hold: its result key could not be written."""
    holds = True
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        holds = False
    if not holds:
        _refuse(where, "was given a declared name that UTF-8 cannot hold")


def _is_pair(pair: Any) -> bool:
    return (
        isinstance(pair, (list, tuple))
        and len(pair) == 2
        and type(pair[0]) is str
        and type(pair[1]) is str
    )


def _declared_edges(
    edges: Mapping[str, Sequence[Tuple[str, str]]], where: str
) -> Dict[str, Set[Tuple[str, str]]]:
    """The declaration in normal form C, or a refusal.

    A name that collides with another after normalisation is refused: two
    spellings of one activity would otherwise be two keys over one count.
    """
    if not isinstance(edges, Mapping) or not edges:
        _refuse(where, "was asked for no edges")
    declared: Dict[str, Set[Tuple[str, str]]] = {}
    spelled: Dict[str, str] = {}
    for object_type, pairs in edges.items():
        if type(object_type) is not str:
            _refuse(where, "was given an object type in the declared edges that is not a string")
        _encodable(object_type, where)
        name = nfc(object_type)
        if name in declared:
            _refuse(where, "was asked for one object type twice in the declared edges")
        if not isinstance(pairs, (list, tuple)) or not pairs:
            _refuse(where, "was asked for an object type with no edges in the declared edges")
        seen: Set[Tuple[str, str]] = set()
        for pair in pairs:
            if not _is_pair(pair):
                _refuse(where, "was given a declared edge that is not a pair of activity names")
            for raw in (pair[0], pair[1]):
                _encodable(raw, where)
                if spelled.setdefault(nfc(raw), raw) != raw:
                    _refuse(
                        where,
                        "was given two spellings of one activity name in the declared edges "
                        "that differ only in Unicode form",
                    )
            edge = (nfc(pair[0]), nfc(pair[1]))
            if edge in seen:
                _refuse(where, "was given the same edge twice in the declared edges")
            seen.add(edge)
        declared[name] = seen
    return declared


def directly_follows_counts(
    log: OcelLog, edges: Mapping[str, Sequence[Tuple[str, str]]]
) -> DirectlyFollowsCounts:
    """How often one activity directly follows another on the same object.

    *edges* maps an object type to the ``(from, to)`` activity pairs wanted.
    For every object of such a type, the events that name it are ordered by
    instant and then by position in the file, and each consecutive pair that
    is a declared edge adds one. An event of an activity no declared edge names
    is not counted but stays in the sequence, so it still separates its
    neighbours. Every declared edge is in the result, keyed in Unicode normal
    form C, at zero when nothing followed, and a declared name the log does not
    hold gives zeros, not a refusal. ``FLX-5043`` when the declaration is
    malformed or has names that collide in normal form C.
    """
    where = f"the event log at {log.source}"
    declared = _declared_edges(edges, where)
    counts: Dict[Tuple[str, str, str], int] = {
        (object_type, source, target): 0
        for object_type, pairs in declared.items()
        for source, target in pairs
    }
    objects: Dict[Tuple[str, str, str], int] = dict(counts)
    type_of = dict(log.objects)
    by_object: Dict[str, List[_Event]] = {
        object_id: [] for object_id, object_type in log.objects if object_type in declared
    }
    for event in log.events:
        for object_id in event.objects:
            sequence = by_object.get(object_id)
            if sequence is not None:
                sequence.append(event)
    for object_id, sequence in by_object.items():
        object_type = type_of[object_id]
        edge_set = declared[object_type]
        sequence.sort(key=lambda event: (event.time_ms, event.index))
        taken: Set[Tuple[str, str]] = set()
        for before, after in zip(sequence, sequence[1:], strict=False):
            edge = (before.activity, after.activity)
            if edge in edge_set:
                counts[(object_type,) + edge] += 1
                taken.add(edge)
        for edge in taken:
            objects[(object_type,) + edge] += 1
    return DirectlyFollowsCounts(counts=MappingProxyType(counts), objects=MappingProxyType(objects))
