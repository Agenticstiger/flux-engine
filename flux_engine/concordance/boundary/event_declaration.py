# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The question asked of an event log: which activity follows which, for which object type.

An event log is read inside the boundary and only counts leave (ADR 0047). The counts are those
of the edges the owner names, and the owner names them in a file: a declaration of object types,
each with the ``from`` and ``to`` activities whose direct succession is to be counted. This module
reads that file (ADR 0050). It holds no number and no log: every member is text or a list of
text, so there is nothing to round, and a reader of the file sees the whole of the question.

The file is JSON in one format and version, named by ``_schemaURL``, with closed members at every
level. It is bounded: bytes and bracket bytes before it is parsed, and depth, the length of a string
and the number of object types and edges once it is, the byte bound keeping memory in check. It is
read as hostile input: a regular file only, the file itself never a link; UTF-8
only, with no byte order mark; no number of any kind, no non-finite constant, no key twice. Names are
put in Unicode normal form C, and two names that are one name once normalised, an object type
twice, an edge twice and an object type with no edge are refused.

Every refusal is ``FLX-5045`` and names the file and, where there is one, the place inside it
(``objectTypes[1].edges[0].to``). None repeats a value of the file, and none carries the exception
it came from, which would hold the text. :func:`read_event_log_declaration` raises a refusal from a
frame that holds only the path and the bounds.

The result holds the edges in normal form C, sorted, and the digest of the declaration in that form
(the ``jcs-document`` domain over the sorted, normalised declaration), so a reader of a counts
document can tell which question its counts answer and two spellings of one question give one
digest.
"""

from __future__ import annotations

import json
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Dict, List, Mapping, NoReturn, Optional, Sequence, Set, Tuple, Union

from flux_engine.concordance.errors import FLX_5045
from flux_engine.core.canonical import nfc
from flux_engine.core.digest import digest_of_document
from flux_engine.core.errors import FluxError
from flux_engine.safeio import UnsafeFileError, read_bytes_nofollow

__all__ = [
    "EVENT_LOG_DECLARATION_SCHEMA_URL",
    "DeclarationLimits",
    "EventLogDeclaration",
    "declaration_digest",
    "read_event_log_declaration",
]

#: The ``_schemaURL`` of format 1-0-0. The version is part of it.
EVENT_LOG_DECLARATION_SCHEMA_URL = (
    "https://agenticstiger.github.io/flux/engine/spec/event-log-declaration/1-0-0/"
    "FluxEventLogDeclaration.json"
)

_ENVELOPE = frozenset({"_schemaURL", "objectTypes"})
_OBJECT_TYPE = frozenset({"name", "edges"})
_EDGE = frozenset({"from", "to"})

_SHOWN_CHARACTERS = 200
_UNPRINTED = frozenset({"Cc", "Cf", "Zl", "Zp"})
_LIMIT_NAMES = (
    "max_bytes",
    "max_containers",
    "max_depth",
    "max_string_chars",
    "max_object_types",
    "max_edges",
)


@dataclass(frozen=True)
class DeclarationLimits:
    """What a read of a declaration accepts. Each bound must be at least 1.

    ``max_containers`` bounds the ``[`` and ``{`` bytes of the file, counted before it is parsed.
    ``max_edges`` is per object type, so a declaration yields at most
    ``max_object_types * max_edges`` rows.
    """

    max_bytes: int = 1024 * 1024
    max_containers: int = 100_000
    max_depth: int = 6
    max_string_chars: int = 256
    max_object_types: int = 64
    max_edges: int = 256

    def __post_init__(self) -> None:
        for name in _LIMIT_NAMES:
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be an integer of at least 1")


@dataclass(frozen=True)
class EventLogDeclaration:
    """A declaration that was read: its edges in normal form C, sorted, and its digest."""

    edges: Mapping[str, Tuple[Tuple[str, str], ...]] = field(repr=False)
    digest: str

    @property
    def edge_count(self) -> int:
        return sum(len(pairs) for pairs in self.edges.values())


def _refuse(where: str, why: str) -> NoReturn:
    raise FluxError(FLX_5045, f"{where} {why}")


def _written(character: str) -> str:
    code = ord(character)
    return f"\\u{code:04x}" if code <= 0xFFFF else f"\\U{code:08x}"


def _shown(text: str) -> str:
    """The part of a path a refusal prints, with control characters written out."""
    cut = text if len(text) <= _SHOWN_CHARACTERS else text[:_SHOWN_CHARACTERS]
    plain = "".join(_written(c) if unicodedata.category(c) in _UNPRINTED else c for c in cut)
    return plain if len(text) <= _SHOWN_CHARACTERS else plain + "..."


def declaration_digest(edges: Mapping[str, Sequence[Tuple[str, str]]]) -> str:
    """The digest of a declaration: the question, in normal form C, sorted by code point.

    The digest is ``sha256`` over the RFC 8785 bytes of ``{"_schemaURL", "objectTypes"}``, the
    object types sorted by name and each type's edges sorted by ``from`` and then ``to``, every
    name in Unicode normal form C. It is a function of the declared names alone, so it says which
    question was asked and nothing else, and a reader that holds the rows of a counts document can
    recompute it.
    """
    normal_form = {
        "_schemaURL": EVENT_LOG_DECLARATION_SCHEMA_URL,
        "objectTypes": [
            {"name": name, "edges": [{"from": a, "to": b} for a, b in sorted(edges[name])]}
            for name in sorted(edges)
        ],
    }
    return digest_of_document(normal_form, subject="eventLogDeclaration").value


def _read_bytes(path: Path, limits: DeclarationLimits, where: str) -> bytes:
    failure: Optional[str] = None
    data = b""
    try:
        data = read_bytes_nofollow(path, limit=limits.max_bytes + 1)
    except UnsafeFileError as exc:
        failure = f"cannot be opened: {exc.detail.rsplit(': ', 1)[-1]}"
    except FileNotFoundError:
        failure = "cannot be opened: it does not exist"
    except OSError as exc:
        failure = f"could not be read: {exc.strerror or 'an error'}"
    except (MemoryError, OverflowError):
        failure = "could not be read under the byte bound it was given"
    except ValueError:
        failure = "could not be read: its name is not one a file can have"
    if failure is not None:
        _refuse(where, failure)
    return data


def _parse(data: bytes, limits: DeclarationLimits, where: str) -> Any:
    """The JSON value in *data*, or a refusal raised outside any ``except`` block."""
    if len(data) > limits.max_bytes:
        _refuse(where, f"is larger than max_bytes ({limits.max_bytes} bytes)")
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
    if data.count(b"[") + data.count(b"{") > limits.max_containers:
        _refuse(where, f"holds more than max_containers ({limits.max_containers}) brackets")

    def no_constant(_name: str) -> NoReturn:
        _refuse(where, "holds a number, and a declaration holds none")

    def no_number(_text: str) -> NoReturn:
        _refuse(where, "holds a number, and a declaration holds none")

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
            parse_float=no_number,
            parse_int=no_number,
            object_pairs_hook=no_repeat,
        )
    except json.JSONDecodeError as exc:
        failure = f"is not JSON: {exc.msg} (line {exc.lineno})"
    except RecursionError:
        failure = "is nested too deeply to read"
    except MemoryError:
        failure = "is too large to read"
    except ValueError:
        failure = "could not be read as JSON"
    if failure is not None:
        _refuse(where, failure)
    return document


def _bounded_walk(document: Any, limits: DeclarationLimits, where: str) -> None:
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


def _members(value: Any, expected: "frozenset[str]", where: str, place: str) -> None:
    if not isinstance(value, dict):
        _refuse(where, f"has no object at {place}")
    for key in sorted(value):
        if key not in expected:
            _refuse(where, f"has a member that is not in the declaration's format at {place}")
    for key in sorted(expected):
        if key not in value:
            _refuse(where, f"has no member {key!r} at {place}")


def _name(value: Any, where: str, place: str) -> str:
    """A name: text of 1 or more characters that UTF-8 can hold."""
    if not isinstance(value, str) or not value:
        _refuse(where, f"has no name at {place}")
    failure: Optional[str] = None
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        failure = f"has a name at {place} that is not Unicode text"
    if failure is not None:
        _refuse(where, failure)
    return value


def _list(value: Any, where: str, place: str, *, most: int, what: str) -> List[Any]:
    if not isinstance(value, list) or not value:
        _refuse(where, f"has no list of {what} at {place}")
    if len(value) > most:
        _refuse(where, f"has more than {most} {what} at {place}")
    return value


def _declaration(document: Any, limits: DeclarationLimits, where: str) -> EventLogDeclaration:
    _members(document, _ENVELOPE, where, "the top level")
    if document["_schemaURL"] != EVENT_LOG_DECLARATION_SCHEMA_URL:
        _refuse(where, "names a format or version of a declaration that this reader does not read")
    types = _list(
        document["objectTypes"],
        where,
        "objectTypes",
        most=limits.max_object_types,
        what="object types",
    )
    declared: Dict[str, Tuple[Tuple[str, str], ...]] = {}
    spelled: Dict[str, str] = {}
    for type_index, entry in enumerate(types):
        here = f"objectTypes[{type_index}]"
        _members(entry, _OBJECT_TYPE, where, here)
        type_name = nfc(_name(entry["name"], where, f"{here}.name"))
        if type_name in declared:
            _refuse(where, f"names one object type twice at {here}.name")
        edges = _list(entry["edges"], where, f"{here}.edges", most=limits.max_edges, what="edges")
        seen: Set[Tuple[str, str]] = set()
        for edge_index, edge in enumerate(edges):
            place = f"{here}.edges[{edge_index}]"
            _members(edge, _EDGE, where, place)
            names: List[str] = []
            for end in ("from", "to"):
                raw = _name(edge[end], where, f"{place}.{end}")
                if spelled.setdefault(nfc(raw), raw) != raw:
                    _refuse(
                        where,
                        f"has two spellings of one activity name that differ only in Unicode "
                        f"form at {place}.{end}",
                    )
                names.append(nfc(raw))
            pair = (names[0], names[1])
            if pair in seen:
                _refuse(where, f"names one edge twice at {place}")
            seen.add(pair)
        declared[type_name] = tuple(sorted(seen))
    ordered = {name: declared[name] for name in sorted(declared)}
    return EventLogDeclaration(edges=MappingProxyType(ordered), digest=declaration_digest(ordered))


def read_event_log_declaration(
    path: Union[str, Path], *, limits: DeclarationLimits = DeclarationLimits()
) -> EventLogDeclaration:
    """Read the declaration at *path*, or refuse it (``FLX-5045``).

    The work is done in :func:`_read`; a refusal from it is raised again here, outside the
    ``except`` block and from a frame that holds only the path and the bounds. The refusal that
    left :func:`_read` would carry, in its traceback, the frames that held the file's bytes and
    its names.
    """
    if not isinstance(limits, DeclarationLimits):
        _refuse("the declaration", "was given bounds that are not a DeclarationLimits")
    refusal: Optional[str] = None
    declaration: Optional[EventLogDeclaration] = None
    try:
        declaration = _read(path, limits)
    except FluxError as exc:
        refusal = exc.detail
    if refusal is not None:
        raise FluxError(FLX_5045, refusal)
    assert declaration is not None
    return declaration


def _read(path: Union[str, Path], limits: DeclarationLimits) -> EventLogDeclaration:
    if not isinstance(path, (str, Path)):
        _refuse("the declaration", "is read from a path, which is a string or a Path")
    where = f"the declaration at {_shown(str(path))}"
    data = _read_bytes(Path(path), limits, where)
    document = _parse(data, limits, where)
    if not isinstance(document, dict):
        _refuse(where, "is not a JSON object")
    _bounded_walk(document, limits, where)
    return _declaration(document, limits, where)
