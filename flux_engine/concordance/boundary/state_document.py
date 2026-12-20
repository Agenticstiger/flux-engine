# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The state document: what the owner's side writes for the verifier's -- SEAM-FIDELITY-SPEC §4.

    What leaves the boundary in v0.1: ``S``, ``C1``, ``C2``, ``stateOrdinal``,
    record count (or declared range), commitment time. **Never a record.**

:meth:`~flux_engine.concordance.boundary.slice.CommittedState.to_document` is that
closed list. This module forms the committed state from a bundle's declarations and a
``file://`` slice, writes what a verifier of the statistic needs in an envelope that names
its own format and version, to a name nobody holds, and reads it back strictly.

**What the document holds.** ``S``, ``C2``, ``stateOrdinal``, ``G``, the record count, the
commitment time and the slice reference, each exactly as ``to_document`` gives it, so a
digest over them, an evidence record and a recorded golden move for nothing here. The
per-column commitments are left out: no reader of this document checks columns yet, and
they join it with the first consumer that does, in a format version of its own.

**The envelope is OpenLineage's** (``_producer``, ``_schemaURL``), as the profile's, the
scorecard's and the parameter register's are. A reader compares ``_schemaURL`` and refuses
a format or version it does not know.

**One state, whoever forms it.** The state is formed by the same
:meth:`~flux_engine.concordance.boundary.store.BoundaryStore.commit` that ``verify`` and
``ship`` form theirs with, through the same state directory. The first call over a record
set draws its blinding value, ordinal and commitment time; every later call, from this
module or from either stage, reads them back, so ``C2`` is one value for one record set.
Forming a state asks the store no question: the check counter
(``budget.maxChecksPerState``) is not touched, so writing a document can never use up
the checks a verifier is allowed.

**What it holds that is not a number.** The slice reference names the file the records
were read from, as every committed state does; a path is not a record, but it is the
owner's, so a document that is to travel names it knowingly.

Every refusal is ``FLX-5044`` and names the file and the place inside it, never a
value. No blinding value, vault entry or record is reachable from anything here that is
written or printed.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, NoReturn, Optional, Sequence, Tuple, Union

from flux_engine.concordance.boundary.slice import (
    CommittedState,
    commit_state,
    generate_blinding,
    read_slice,
)
from flux_engine.concordance.boundary.statistic import Row
from flux_engine.concordance.boundary.store import BoundaryStore
from flux_engine.concordance.compiler import compile_fidelity
from flux_engine.concordance.errors import FLX_5013, FLX_5035, FLX_5039, FLX_5044
from flux_engine.concordance.predicate import ColumnKind, FidelityBlock, expose_from_contract
from flux_engine.concordance.verifier import slice_refusal
from flux_engine.core.clock import parse_rfc3339_ms
from flux_engine.core.errors import FluxError
from flux_engine.lineage.emitter import OPENLINEAGE_PRODUCER
from flux_engine.safeio import UnsafeFileError, read_bytes_nofollow, write_text_new
from flux_stats.fixedpoint import FLX_5005
from flux_stats.reading import category, cell

__all__ = [
    "DEFAULT_MAX_SLICE_BYTES",
    "STATE_DOCUMENT_SCHEMA_URL",
    "StateDocument",
    "StateDocumentLimits",
    "form_state",
    "load_state_document",
    "read_state_document",
    "render_state_document",
    "state_document",
    "write_state_document",
]

#: The envelope's ``_schemaURL`` for format 1-0-0. The version is part of it.
STATE_DOCUMENT_SCHEMA_URL = (
    "https://agenticstiger.github.io/flux/engine/spec/boundary-state/1-0-0/FluxBoundaryState.json"
)

#: How much of a slice the owner's side reads. The file is held whole and parsed into rows, which
#: takes about ten times its size in memory, so the bound is a bound on memory.
DEFAULT_MAX_SLICE_BYTES = 64 * 1024 * 1024

_KNOWN_FORMATS = frozenset({STATE_DOCUMENT_SCHEMA_URL})

#: The members of the envelope, and of the list under ``state`` -- SEAM-FIDELITY-SPEC §4 and
#: ``CommittedState.to_document``. A document with any other member is refused.
_ENVELOPE = frozenset({"_producer", "_schemaURL", "state"})
_STATE = frozenset(
    {"exposeId", "stateOrdinal", "G", "C2", "S", "recordCount", "committedAt", "slice"}
)
_SLICE = frozenset({"uri", "firstLine", "lastLine"})
_STATISTIC = frozenset({"exposeId", "properties", "recordCount"})

#: Members of the closed list this format does not carry: they join it with a consumer that
#: reads them, in a format version of its own.
_LEFT_OUT = frozenset({"C1"})

_DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
_SHOWN_CHARACTERS = 200
_UNPRINTED = frozenset({"Cc", "Cf", "Zl", "Zp"})

#: A read cannot be fed an integer past this: Python refuses to turn a longer digit string
#: into an ``int`` and a refusal here reads better than the interpreter's.
_MAX_INTEGER_DIGITS = 4300


@dataclass(frozen=True)
class StateDocumentLimits:
    """What a read of a state document accepts, as bounds on the file before it is built."""

    max_bytes: int = 32 * 1024 * 1024
    max_containers: int = 2_000_000
    max_depth: int = 32
    max_string_chars: int = 65_536

    def __post_init__(self) -> None:
        for name in ("max_bytes", "max_containers", "max_depth", "max_string_chars"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                _refuse("the state document bounds", f"hold a {name} that is not a whole number")


@dataclass(frozen=True)
class StateDocument:
    """A state document that was read and found to be the closed list of §4, in format 1-0-0.

    Only the shape is checked: the members, their types and the spelling of the two digests.
    Whether ``C2`` is the commitment to ``S`` is the verifier's to find out, since it needs
    the blinding value that never leaves the owner.
    """

    expose_id: str
    ordinal: int
    g: str
    c2: str
    record_count: int
    committed_at: str
    _state: str

    def to_document(self) -> Dict[str, Any]:
        """The list under ``state``, as ``CommittedState.to_document`` wrote it (a fresh copy)."""
        document: Dict[str, Any] = json.loads(self._state)
        return document

    def __repr__(self) -> str:
        """The expose and the ordinal; no statistic is printed."""
        return f"StateDocument(expose_id={self.expose_id!r}, ordinal={self.ordinal})"


# ---------------------------------------------------------------------------
# Forming and writing
# ---------------------------------------------------------------------------


def form_state(
    *,
    contract_document: Mapping[str, Any],
    emit_entry: Mapping[str, Any],
    expose_id: str,
    slice_uri: str,
    state_dir: Union[str, Path],
    stamped_at: str,
    committed_at: Optional[str] = None,
    max_slice_bytes: int = DEFAULT_MAX_SLICE_BYTES,
) -> CommittedState:
    """The committed state of the slice at *slice_uri*, under the declarations of one emit.

    The path ``verify`` and ``ship`` take: the fidelity block is compiled from the contract
    and the emit entry, a block that declares statistics over a relationship is refused
    (``FLX-5039``) before the slice is read, the slice is read and the store commits it.
    The owner's *committed_at*, else *stamped_at*, dates a state formed for the first time. A
    state the store already holds keeps the date it was given, so two documents of one record set
    carry one time, and a *committed_at* that differs from the held one is refused (``FLX-5044``)
    rather than dropped. The check counter is not touched.

    The slice is opened the strict way (:func:`~flux_engine.concordance.boundary.slice.read_slice`
    with *max_slice_bytes*): a link, a pipe, a device or a directory is refused, and no more than
    that many bytes are read. ``verify`` and ``ship`` read their slices as they always did.
    """
    # Before anything is read or kept: the boundary stores the time it is given, and a time
    # that is not one would be kept for every later check of these records.
    for instant in (stamped_at, committed_at):
        if instant is not None:
            parse_rfc3339_ms(instant)
    # Written in upper case (`t` and `z` are read, but the document's schema has `T` and `Z`).
    stamped_at = stamped_at.upper()
    committed_at = committed_at.upper() if committed_at is not None else None
    if type(max_slice_bytes) is not int or max_slice_bytes < 1:
        raise FluxError(
            FLX_5035,
            "the committed slice was given a byte bound that is not a whole number of at least 1",
        )
    expose = expose_from_contract(dict(contract_document), expose_id)
    compiled = compile_fidelity(
        contract=dict(contract_document), emit=dict(emit_entry), expose=expose
    )
    declared = slice_refusal(compiled.block)
    if declared is not None:
        raise FluxError(FLX_5039, declared.reason)
    rows, reference = read_slice(
        slice_uri,
        maximum=compiled.block.records.maximum,
        expose_id=expose_id,
        max_bytes=max_slice_bytes,
    )
    _refuse_undeclared_levels(rows, compiled.block)
    # A trial formation, before the boundary keeps anything: a record set the statistic refuses
    # (a group below records.min, a value outside its range) must not leave an ordinal or a
    # blinding value in the state directory for records that were never committed.
    commit_state(
        rows=rows,
        compiled=compiled,
        ordinal=1,
        committed_at=committed_at or stamped_at,
        blinding=generate_blinding(),
        slice_reference=reference,
    )
    failure: Optional[str] = None
    state: Optional[CommittedState] = None
    try:
        store = BoundaryStore.for_state_dir(
            state_dir, max_checks_per_state=compiled.block.budget.max_checks_per_state
        )
        state = store.commit(
            rows=rows,
            compiled=compiled,
            slice_reference=reference,
            committed_at=None,
            stamped_at=committed_at or stamped_at,
        )
    except FluxError:
        raise
    except (OSError, ValueError, TypeError) as exc:
        failure = f"cannot be used: {type(exc).__name__}"
    if state is None:
        raise FluxError(FLX_5013, f"the state directory {_shown(str(state_dir))} {failure}")
    if committed_at is not None and parse_rfc3339_ms(state.committed_at) != parse_rfc3339_ms(
        committed_at
    ):
        # An owner's declaration is never dropped silently: this record set is already held at
        # another time, and a held state is never re-dated.
        _refuse(
            "the declared commitment time",
            "differs from the time this state directory holds for these records; "
            "a held state is never re-dated",
        )
    return state


def _refuse_undeclared_levels(rows: Sequence[Row], block: FidelityBlock) -> None:
    """``FLX-5005`` for a record that holds, in a column with a declared support, another level.

    The document is what leaves the owner's side, and a level the bundle does not declare is a
    value nobody vetted: a typo, or a value that landed in the wrong column. The refusal names the
    column and the row and never the level. A column that declares no support is read as it is.
    """
    for column in block.columns.values():
        if column.kind is not ColumnKind.SUPPORT or not column.support_values:
            continue
        declared = frozenset(column.support_values)
        for index, row in enumerate(rows):
            value = cell(row, column, row_index=index)
            if value is not None and category(value, column, row_index=index) not in declared:
                raise FluxError(
                    FLX_5005,
                    f"column {column.name!r} row {index}: value outside the declared support",
                )


def state_document(state: CommittedState) -> Dict[str, Any]:
    """The envelope around *state*'s list of §4, without the members this format leaves out."""
    return {
        "_producer": OPENLINEAGE_PRODUCER,
        "_schemaURL": STATE_DOCUMENT_SCHEMA_URL,
        "state": {key: value for key, value in state.to_document().items() if key not in _LEFT_OUT},
    }


def render_state_document(state: CommittedState) -> str:
    """The text of the document: sorted keys, two spaces, ASCII only, one final newline.

    ASCII only, so a name that holds a control or a bidirectional character is written out
    and a reader of the text sees what a parser sees.
    """
    return json.dumps(state_document(state), indent=2, sort_keys=True, ensure_ascii=True) + "\n"


def write_state_document(path: Union[str, Path], state: CommittedState) -> Path:
    """Write the document of *state* to *path*, a name that must not exist (``FLX-5044``).

    A taken name -- a file, a directory or a link, even a dangling one -- is refused, a
    missing directory is not created, and the text lands whole or not at all.
    """
    target = Path(path)
    text = render_state_document(state)
    # A document this reader would refuse is not written: a category of the data longer than the
    # reader's bound, say, would otherwise leave the owner with a file nobody can read.
    unreadable: Optional[str] = None
    try:
        load_state_document(text.encode("ascii"), where="the document")
    except FluxError as error:
        unreadable = error.detail
    if unreadable is not None:
        _refuse("the output", f"would not be a document this reader reads: {unreadable}")
    failure: Optional[str] = None
    try:
        write_text_new(target, text, mode=0o600)
    except FileExistsError:
        failure = "is taken, and the document is written to a new name only"
    except UnsafeFileError:
        failure = "cannot be created without replacing a name"
    except FileNotFoundError:
        failure = "has no directory beside it to be written to"
    except (ValueError, UnicodeError):
        failure = "has a name that no file can have"
    except OSError as exc:
        failure = f"could not be written: {exc.strerror or 'an error'}"
    if failure is not None:
        raise FluxError(FLX_5044, f"the output {_shown(str(target))} {failure}")
    return target


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def _refuse(where: str, why: str) -> NoReturn:
    raise FluxError(FLX_5044, f"{where} {why}")


def _written(character: str) -> str:
    code = ord(character)
    return f"\\u{code:04x}" if code <= 0xFFFF else f"\\U{code:08x}"


def _shown(text: str) -> str:
    """The part of a name or path a refusal prints, with control characters written out."""
    cut = text if len(text) <= _SHOWN_CHARACTERS else text[:_SHOWN_CHARACTERS]
    plain = "".join(_written(c) if unicodedata.category(c) in _UNPRINTED else c for c in cut)
    return plain if len(text) <= _SHOWN_CHARACTERS else plain + "..."


def _walk(document: Any, limits: StateDocumentLimits, where: str) -> None:
    """Refuse a document nested deeper, or holding a longer string, than the bounds."""
    longest = limits.max_string_chars
    stack: List[Tuple[Any, int]] = [(document, 1)]
    while stack:
        node, depth = stack.pop()
        if isinstance(node, dict):
            for key in node:
                if len(key) > longest:
                    _refuse(where, f"holds a string longer than max_string_chars ({longest})")
                _encodable(key, where)
            children: Any = node.values()
        else:
            children = node
        for child in children:
            if isinstance(child, (dict, list)):
                if depth + 1 > limits.max_depth:
                    _refuse(where, f"is nested deeper than max_depth ({limits.max_depth})")
                if child:
                    stack.append((child, depth + 1))
            elif isinstance(child, str):
                if len(child) > longest:
                    _refuse(where, f"holds a string longer than max_string_chars ({longest})")
                _encodable(child, where)


def _encodable(text: str, where: str) -> None:
    """Refuse text that is not Unicode (a lone surrogate): it cannot be written out as UTF-8."""
    if text.isascii():
        return
    failure: Optional[str] = None
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        failure = "holds text that is not Unicode"
    if failure is not None:
        _refuse(where, failure)


def _parse(data: bytes, limits: StateDocumentLimits, where: str) -> Dict[str, Any]:
    """The JSON object in *data*, or a refusal raised outside any ``except`` block.

    A refusal raised inside the handler would carry the parser's frames, and with them the
    text, as its context; the failure is kept as a string and raised after the handler.
    """
    if len(data) > limits.max_bytes:
        _refuse(where, f"is larger than max_bytes ({limits.max_bytes})")
    failure: Optional[str] = None
    text = ""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        failure = "is not UTF-8 text"
    if failure is not None:
        _refuse(where, failure)
    if data.count(b"[") + data.count(b"{") > limits.max_containers:
        _refuse(where, f"holds more than max_containers ({limits.max_containers}) containers")

    def no_constant(_name: str) -> NoReturn:
        _refuse(where, "holds a number that is not finite, which JSON does not allow")

    def no_float(_text: str) -> NoReturn:
        _refuse(where, "holds a binary floating-point number; the document holds integers only")

    def whole_number(digits: str) -> int:
        # Checked here, not left to the interpreter's own limit, which a host may have switched off.
        if len(digits) > _MAX_INTEGER_DIGITS:
            _refuse(where, f"holds an integer of more than {_MAX_INTEGER_DIGITS} digits")
        number = int(digits)
        if not -_MAX_WHOLE <= number <= _MAX_WHOLE:
            _refuse(where, f"holds an integer past {_MAX_WHOLE}, which the document does not use")
        return number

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
            parse_float=no_float,
            parse_int=whole_number,
            object_pairs_hook=no_repeat,
        )
    except json.JSONDecodeError as exc:
        failure = f"is not JSON: {exc.msg} (line {exc.lineno})"
    except RecursionError:
        failure = "is nested too deeply to read"
    except MemoryError:
        failure = "is too large to read"
    except ValueError:
        failure = f"holds an integer of more than {_MAX_INTEGER_DIGITS} digits"
    if failure is not None:
        _refuse(where, failure)
    if not isinstance(document, dict):
        _refuse(where, "is not a JSON object")
    _walk(document, limits, where)
    return document


def _members(value: Any, expected: "frozenset[str]", where: str, place: str) -> None:
    if not isinstance(value, dict):
        _refuse(where, f"has no object at {place}")
    for key in sorted(value):
        if key not in expected:
            _refuse(where, f"has a member that is not in the document's format at {place}")
    for key in sorted(expected):
        if key not in value:
            _refuse(where, f"has no member {key!r} at {place}")


#: The largest whole number a reader in any language holds exactly (2**53 - 1).
_MAX_WHOLE = 9_007_199_254_740_991
_URI_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*:")


def _whole(value: Any, where: str, place: str, *, least: int = 1) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not least <= value <= _MAX_WHOLE:
        _refuse(where, f"has no whole number from {least} to {_MAX_WHOLE} at {place}")
    return value


def _text(value: Any, where: str, place: str) -> str:
    if not isinstance(value, str) or not value:
        _refuse(where, f"has no text at {place}")
    failure: Optional[str] = None
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        failure = f"has text that is not Unicode at {place}"
    if failure is not None:
        _refuse(where, failure)
    return value


def _digest(value: Any, where: str, place: str) -> str:
    if not isinstance(value, str) or _DIGEST.match(value) is None:
        _refuse(where, f"has no sha256 digest at {place}")
    return value


def load_state_document(
    data: bytes,
    *,
    where: str = "the state document",
    limits: StateDocumentLimits = StateDocumentLimits(),
) -> StateDocument:
    """Read *data* as a state document in a format this reader knows, or refuse it (``FLX-5044``).

    *where* names the document in a refusal; the caller gives the file's name. The bounds are
    those of :func:`read_state_document`.
    """
    document = _parse(data, limits, where)
    return _checked(document, where)


def _checked(document: Dict[str, Any], where: str) -> StateDocument:
    _members(document, _ENVELOPE, where, "the document")
    producer = _text(document["_producer"], where, "_producer")
    if _URI_SCHEME.match(producer) is None:
        _refuse(where, "has no URI at _producer")
    schema_url = document["_schemaURL"]
    if not isinstance(schema_url, str) or schema_url not in _KNOWN_FORMATS:
        _refuse(where, "names a format or version this reader does not know at _schemaURL")
    state = document["state"]
    _members(state, _STATE, where, "state")
    expose_id = _text(state["exposeId"], where, "state.exposeId")
    ordinal = _whole(state["stateOrdinal"], where, "state.stateOrdinal")
    g = _digest(state["G"], where, "state.G")
    c2 = _digest(state["C2"], where, "state.C2")
    count = _whole(state["recordCount"], where, "state.recordCount")
    committed_at = _text(state["committedAt"], where, "state.committedAt")
    _time(committed_at, where, "state.committedAt")
    _statistic(state["S"], expose_id, count, where)
    _members(state["slice"], _SLICE, where, "state.slice")
    uri = _text(state["slice"]["uri"], where, "state.slice.uri")
    if not uri.startswith("file://"):
        _refuse(where, "has no file:// URL at state.slice.uri")
    first = _whole(state["slice"]["firstLine"], where, "state.slice.firstLine")
    last = _whole(state["slice"]["lastLine"], where, "state.slice.lastLine")
    if last < first:
        _refuse(where, "ends before it starts at state.slice")
    if count > last - first + 1:
        _refuse(where, "holds more records than the lines it was read from at state.recordCount")
    return StateDocument(
        expose_id=expose_id,
        ordinal=ordinal,
        g=g,
        c2=c2,
        record_count=count,
        committed_at=committed_at,
        _state=json.dumps(state, sort_keys=True),
    )


def _time(value: str, where: str, place: str) -> None:
    failure: Optional[str] = None
    try:
        parse_rfc3339_ms(value)
    except FluxError:
        failure = f"has no RFC 3339 instant at {place}"
    if failure is not None:
        _refuse(where, failure)


def _statistic(statistic: Any, expose_id: str, count: int, where: str) -> None:
    if not isinstance(statistic, dict):
        _refuse(where, "has no object at state.S")
    for member in sorted(statistic):
        if member not in _STATISTIC:
            _refuse(where, "has a member that is not in the document's format at state.S")
    for member in sorted(_STATISTIC):
        if member not in statistic:
            _refuse(where, f"has no member {member!r} at state.S")
    if statistic["exposeId"] != expose_id:
        _refuse(where, "has a statistic of another table at state.S.exposeId")
    if not isinstance(statistic["properties"], list):
        _refuse(where, "has no list at state.S.properties")
    for index, entry in enumerate(statistic["properties"]):
        if not isinstance(entry, dict):
            _refuse(where, f"has no object at state.S.properties[{index}]")
    if statistic["recordCount"] != count or isinstance(statistic["recordCount"], bool):
        _refuse(where, "has a statistic over other records at state.S.recordCount")


def read_state_document(
    path: Union[str, Path], *, limits: StateDocumentLimits = StateDocumentLimits()
) -> StateDocument:
    """Read the state document at *path*: a regular file, never a link, under the bounds.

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


def _read(path: Union[str, Path], limits: StateDocumentLimits) -> StateDocument:
    if not isinstance(limits, StateDocumentLimits):
        _refuse("the state document", "was given bounds that are not a StateDocumentLimits")
    where = f"the state document {_shown(str(path))}"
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
