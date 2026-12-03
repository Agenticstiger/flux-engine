# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The privacy statement, format 1-0-0: build one, and check one (docs/spec/PRIVACY-STATEMENT-SPEC.md).

A privacy statement says, in a form a third party can check, what guarantee stands behind a released
profile or a bundle made from one. This module is the one implementation of the format, so that the
profiler that writes a release statement and the engine's verifier that reads one agree by sharing code.
It uses the Python standard library and :mod:`flux_stats.canonical` and nothing else. It takes the sha256
from the standard library over artefact bytes as given and over its own JCS bytes (the ``jcs-document``
digest, KERNEL-SPEC section 2).

* :func:`build_release_statement` makes a release statement from a profile's bytes and, for a release
  under differential privacy, the owner's record of the release. It refuses, naming an event and never a
  count or a value of a record, what the specification does not allow a statement to say
  (:class:`StatementRefused`).
* :func:`statement_bytes` writes the statement as RFC 8785 canonical JSON.
* :func:`check` reads a statement's bytes and returns one :class:`Finding` for each rule of section 5 of
  the specification that it breaks, so an empty tuple means the statement passes. It does what needs only
  the statement and the artefacts the caller holds. The caller verifies the signature (rule 1) over the same
  bytes before it calls :func:`check`: a signature check needs keys and an identity this module does not
  have. The ledger's own reader and its composition live in the engine, so the caller gives them through
  :class:`LedgerHooks`, and a statement that holds a ledger is refused with ``ledger-unchecked`` when none
  are given. A statement that names a ``policy`` is refused with ``policy-unchecked``: the reader of the
  contract's policy is not part of this format's checks yet. That a bundle pins the profile
  ``release.digest`` names (the last part of rule 7) is checked against ``pinned_profile_digest``, which
  the caller reads from the bundle.
* :func:`notes` returns what a reader reports beside a statement that passes: no formal guarantee, a
  partial cover, a structure not shown to be public. It may quote the producer's public texts (the
  opt-in and what a partial cover leaves out), with every character that is not printable escaped.

A statement is read as the schema states it, by hand: a closed object refuses an unknown key, every bound
and every pattern of section 1 holds for the whole string, a duplicate key, a float and a document over
1 MiB are refused, and no finding of :func:`check` quotes a value of the statement.

:func:`jcs_bytes` is a small RFC 8785 serialiser for the float-free JSON a statement and a profile are
made of, after the one in rfc8785 by Trail of Bits (Apache-2.0, https://github.com/trailofbits/rfc8785.py):
keys sorted by UTF-16 code units, the strings escaped as RFC 8785 section 3.2.2.2 says, and an integer
only within the safe range of a double.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from datetime import datetime
from decimal import ROUND_CEILING, Context, Decimal
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    List,
    Mapping,
    NamedTuple,
    Optional,
    Sequence,
    Set,
    Tuple,
)

from flux_stats.canonical import JCS_MAX_SAFE_INTEGER, canonicalise
from flux_stats.errors import FluxError
from flux_stats.reading import nfc

__all__ = [
    "MAX_STATEMENT_BYTES",
    "PREDICATE_TYPE",
    "STATEMENT_TYPE",
    "Finding",
    "LedgerHooks",
    "NonDp",
    "StatementRefused",
    "build_release_statement",
    "check",
    "jcs_bytes",
    "notes",
    "statement_bytes",
]

STATEMENT_TYPE = "https://in-toto.io/Statement/v1"
PREDICATE_TYPE = "https://agenticstiger.github.io/flux/engine/spec/privacy-statement/1-0-0"

#: A statement is at most this many bytes (specification section 1).
MAX_STATEMENT_BYTES = 1024 * 1024

#: How deep a statement or a profile may nest before it is read. A statement nests under 12 levels
#: unless a ledger event does, and an event is refused past 8, so 64 leaves room and bounds the reader.
_MOST_STATEMENT_DEPTH = 64
_MOST_PROFILE_DEPTH = 128

#: The most findings one reading returns, so a hostile document cannot make a long list.
_MOST_FINDINGS = 64

#: A profile is read up to this many bytes (a statement's own bound is MAX_STATEMENT_BYTES).
_MAX_PROFILE_BYTES = 64 * 1024 * 1024

#: The first profile format that states a cover (specification section 3.3): a formal statement needs it.
_FORMAL_FLOOR = "1-6-0"

#: The delta a conversion may use at most, and the delta of a release statement's closed form.
_CONVERSION_DELTA = "0.000001"
_BOUND_DELTA = Decimal(_CONVERSION_DELTA)

_ZCDP = "zeroConcentratedDP"
_APPROX = "approximateDP"

_ROLES_RELEASE = ("profile", "releaseRecord")
_ROLES_BUNDLE = ("bundle", "plan")
_MECHANISMS = ("discreteGaussian", "gaussian", "laplace")

#: The profile's ``_schemaURL`` names its format with this URL.
_PROFILE_URL = re.compile(
    r"https://agenticstiger\.github\.io/flux/engine/spec/profile/([0-9]+-[0-9]+-[0-9]+)/FluxProfile\.json"
)

# ---------------------------------------------------------------------------
# The shapes of section 1, anchored at both ends (each pattern is used with fullmatch)
# ---------------------------------------------------------------------------

_TEXT = re.compile(r"[^\u0000-\u001f\u007f-\u009f]+")
_HEX = re.compile(r"[0-9a-f]{64}")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_DECIMAL = re.compile(r"-?(?=(?:\.?[0-9]){1,1000}\Z)(0|[1-9][0-9]*)(\.[0-9]+)?")
_POSITIVE = re.compile(r"[0-9.]*[1-9][0-9.]*")
_OPEN_UNIT = re.compile(r"0\.[0-9]*[1-9][0-9]*")
_LEDGER_DECIMAL = re.compile(r"[0-9]+(\.[0-9]+)?([eE][+-]?[0-9]{1,9})?")
_LEDGER_DELTA = re.compile(r"0\.(0{6,}[0-9]*[1-9][0-9]*|0000010*)")
_EVENT_COUNT = re.compile(r"[1-9][0-9]*")
_ISSUED_AT = re.compile(
    r"([0-9]{4})-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):([0-5][0-9]):([0-5][0-9])Z"
)
_PROFILE_FORMAT = re.compile(r"[0-9]+-[0-9]+-[0-9]+")
_RECORDS = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}")

_MAX_TEXT = 256
_MAX_LEDGER_NAME = 512
_MAX_DECIMAL = 1002
_MAX_LEDGER_DECIMAL = 64
_MAX_LIST = 64
_MAX_AUDITS = 256
_MAX_ENTRIES = 1024
_MAX_FOLLOWS = 1024
_MAX_RELATIONSHIPS = 1024

# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------


class Finding(NamedTuple):
    """One rule of section 5 that a statement breaks.

    *name* is a stable identifier (``schema``, ``subject-digest``, ``conversion-epsilon`` ...) and *detail*
    says where, in the statement's own field names. A detail never quotes a value of the statement.
    """

    name: str
    detail: str


class StatementRefused(Exception):
    """A statement the specification does not allow, refused before it is written.

    *event* is a stable name, as forge's release refusals have (``privacy_statement_no_cover``), and
    *message* says what to change. Neither holds a count or a value of a record.
    """

    def __init__(self, event: str, message: str) -> None:
        super().__init__(f"{event}: {message}")
        self.event = event
        self.message = message


class NonDp(NamedTuple):
    """What stands in for a guarantee in an output-checked release (specification section 3.3).

    *opt_in* names the owner's explicit choice as its producer spells it, such as a command-line flag.
    *checks* names the output checks the release passed.
    """

    opt_in: str
    checks: Sequence[str]


class LedgerHooks(NamedTuple):
    """The ledger's own reader and composition, which live in the engine (ADR 0041).

    *parse_event* takes an event as the statement writes it (a mapping) and returns anything, or raises
    when the ledger's reader refuses the event. *compose* takes every entry of the statement's ledger (each
    a mapping as the statement writes it: the engine sets the partial ones apart itself), the ledger's
    ``total.delta`` (a decimal string) and the ledger's ``unit`` (a mapping), and returns the pair
    ``(epsilon, delta_c)`` of the ledger's own composition, each a ``Decimal`` or a decimal string, or
    raises when the ledger refuses. An answer that is not a finite number of zero or more is a finding.
    """

    parse_event: Callable[[Mapping[str, Any]], Any]
    compose: Callable[[Sequence[Mapping[str, Any]], str, Mapping[str, Any]], Tuple[Any, Any]]


# ---------------------------------------------------------------------------
# RFC 8785
# ---------------------------------------------------------------------------

_ESCAPES = {
    '"': '\\"',
    "\\": "\\\\",
    "\b": "\\b",
    "\f": "\\f",
    "\n": "\\n",
    "\r": "\\r",
    "\t": "\\t",
}


def jcs_bytes(value: Any) -> bytes:
    """The RFC 8785 canonical bytes of a float-free JSON value.

    An object's keys are sorted by UTF-16 code units, the separators are ``,`` and ``:``, a string is
    written in UTF-8 with only ``"`` and ``\\`` and the controls escaped (the short forms for backspace,
    form feed, newline, return and tab, ``\\u00xx`` in lowercase for the others), and an integer is
    written as is. A float, a non-string key, a lone surrogate and an integer past 2^53-1 raise
    ``ValueError``: they have no canonical spelling here.
    """
    out: List[str] = []
    _jcs(value, out)
    return "".join(out).encode("utf-8")


def _jcs(value: Any, out: List[str]) -> None:
    if value is True:
        out.append("true")
    elif value is False:
        out.append("false")
    elif value is None:
        out.append("null")
    elif isinstance(value, int):
        if abs(value) > JCS_MAX_SAFE_INTEGER:
            raise ValueError("an integer past 2^53-1 has no canonical spelling")
        out.append(str(value))
    elif isinstance(value, str):
        out.append(_jcs_string(value))
    elif isinstance(value, (list, tuple)):
        out.append("[")
        for index, item in enumerate(value):
            if index:
                out.append(",")
            _jcs(item, out)
        out.append("]")
    elif isinstance(value, Mapping):
        out.append("{")
        for index, key in enumerate(sorted(value, key=_utf16_key)):
            if index:
                out.append(",")
            out.append(_jcs_string(key))
            out.append(":")
            _jcs(value[key], out)
        out.append("}")
    else:
        raise ValueError(f"a {type(value).__name__} has no canonical spelling")


def _utf16_key(key: Any) -> bytes:
    if not isinstance(key, str):
        raise ValueError("a key is a string")
    try:
        # Big-endian UTF-16 bytes compare as the code units do.
        return key.encode("utf-16-be")
    except UnicodeEncodeError:
        raise ValueError("a string holds a lone surrogate") from None


def _jcs_string(text: str) -> str:
    pieces = ['"']
    for char in text:
        if char in _ESCAPES:
            pieces.append(_ESCAPES[char])
        elif ord(char) < 0x20:
            pieces.append("\\u%04x" % ord(char))
        elif 0xD800 <= ord(char) <= 0xDFFF:
            raise ValueError("a string holds a lone surrogate")
        else:
            pieces.append(char)
    pieces.append('"')
    return "".join(pieces)


def statement_bytes(statement: Mapping[str, Any]) -> bytes:
    """A statement as canonical JSON (RFC 8785), the bytes that are signed and that :func:`check` reads."""
    return jcs_bytes(statement)


def _sha256(data: bytes) -> str:
    """The sha256 of *data*, as given: no framing, sorting or encoding of its own."""
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# Reading JSON strictly
# ---------------------------------------------------------------------------


class _Unreadable(Exception):
    """A document that is not read, as a finding: its name and where."""

    def __init__(self, name: str, detail: str) -> None:
        super().__init__(detail)
        self.finding = Finding(name, detail)


def _no_duplicates(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _Unreadable("schema", "an object names a key twice")
        result[key] = value
    return result


def _refuse_float(_text: str) -> Any:
    raise _Unreadable("schema", "a number is written with a fraction or an exponent")


def _refuse_constant(_text: str) -> Any:
    raise _Unreadable("schema", "NaN and Infinity are not JSON")


def _read_int(text: str) -> int:
    if len(text.lstrip("-")) > 20:
        raise _Unreadable("bound", "an integer has more digits than any count")
    return int(text)


def _nesting(text: str, most: int) -> bool:
    """Whether *text* opens more than *most* arrays and objects at once, outside its strings."""
    depth = 0
    in_string = False
    escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "[{":
            depth += 1
            if depth > most:
                return True
        elif char in "]}":
            depth -= 1
    return False


def _has_surrogate(value: Any) -> bool:
    stack = [value]
    while stack:
        node = stack.pop()
        if isinstance(node, str):
            if any(0xD800 <= ord(char) <= 0xDFFF for char in node):
                return True
        elif isinstance(node, dict):
            for key, member in node.items():
                stack.append(key)
                stack.append(member)
        elif isinstance(node, list):
            stack.extend(node)
    return False


def _loads(data: bytes, *, most_bytes: Optional[int], most_depth: int, what: str) -> Any:
    if not isinstance(data, (bytes, bytearray)):
        raise _Unreadable("schema", f"the {what} is not bytes")
    if most_bytes is not None and len(data) > most_bytes:
        raise _Unreadable("bound", f"the {what} is over 1 MiB")
    try:
        text = bytes(data).decode("utf-8")
    except UnicodeDecodeError:
        raise _Unreadable("schema", f"the {what} is not UTF-8") from None
    if _nesting(text, most_depth):
        raise _Unreadable("bound", f"the {what} nests deeper than {most_depth}")
    try:
        document = json.loads(
            text,
            parse_float=_refuse_float,
            parse_int=_read_int,
            parse_constant=_refuse_constant,
            object_pairs_hook=_no_duplicates,
        )
    except json.JSONDecodeError as exc:
        raise _Unreadable("schema", f"the {what} is not JSON: {exc.msg}") from None
    except RecursionError:
        raise _Unreadable("bound", f"the {what} nests deeper than it is read") from None
    if _has_surrogate(document):
        raise _Unreadable("schema", f"the {what} holds a lone surrogate")
    return document


# ---------------------------------------------------------------------------
# The shape the schema states
# ---------------------------------------------------------------------------


class _Shape:
    """The findings of one reading, bounded."""

    def __init__(self) -> None:
        self.found: List[Finding] = []

    def add(self, name: str, path: str, why: str) -> None:
        if len(self.found) < _MOST_FINDINGS:
            self.found.append(Finding(name, f"{path}: {why}"))

    def schema(self, path: str, why: str) -> None:
        self.add("schema", path, why)

    def bound(self, path: str, why: str) -> None:
        self.add("bound", path, why)


def _object(
    s: _Shape,
    value: Any,
    path: str,
    required: Sequence[str] = (),
    optional: Sequence[str] = (),
) -> bool:
    """Whether *value* is an object holding every required key and no key besides the optional ones."""
    if not isinstance(value, dict):
        s.schema(path, "expected an object")
        return False
    ok = True
    for key in sorted(value):
        if key not in required and key not in optional:
            s.schema(path, "a key this format does not define")
            ok = False
    for key in required:
        if key not in value:
            s.schema(path, f"missing key {key}")
            ok = False
    return ok


def _string(s: _Shape, value: Any, path: str) -> bool:
    if not isinstance(value, str):
        s.schema(path, "expected a string")
        return False
    return True


def _text(s: _Shape, value: Any, path: str, most: int = _MAX_TEXT) -> bool:
    """A text: 1 to *most* characters and no control character."""
    if not _string(s, value, path):
        return False
    if not value:
        s.schema(path, "an empty text")
        return False
    if len(value) > most:
        s.bound(path, f"a text of more than {most} characters")
        return False
    if _TEXT.fullmatch(value) is None:
        s.schema(path, "a text holds a control character")
        return False
    if nfc(value) != value:
        s.schema(path, "a text is not in Unicode Normalization Form C")
        return False
    return True


def _name(s: _Shape, value: Any, path: str) -> bool:
    if not _string(s, value, path):
        return False
    if not value:
        s.schema(path, "an empty name")
        return False
    if nfc(value) != value:
        s.schema(path, "a name is not in Unicode Normalization Form C")
        return False
    return True


def _matches(s: _Shape, value: Any, path: str, pattern: "re.Pattern[str]", what: str) -> bool:
    if not _string(s, value, path):
        return False
    if pattern.fullmatch(value) is None:
        s.schema(path, f"not {what}")
        return False
    return True


def _digest(s: _Shape, value: Any, path: str) -> bool:
    return _matches(s, value, path, _DIGEST, "sha256: and 64 lowercase hexadecimal digits")


def _hex(s: _Shape, value: Any, path: str) -> bool:
    return _matches(s, value, path, _HEX, "64 lowercase hexadecimal digits")


def _decimal(s: _Shape, value: Any, path: str) -> bool:
    """A decimal string with no exponent (specification section 1)."""
    if not _string(s, value, path):
        return False
    if len(value) > _MAX_DECIMAL:
        s.bound(path, "a decimal of more than 1000 digits")
        return False
    if _DECIMAL.fullmatch(value) is None:
        s.schema(path, "not a decimal string with no exponent")
        return False
    return True


def _positive_decimal(s: _Shape, value: Any, path: str) -> bool:
    if not _decimal(s, value, path):
        return False
    if _POSITIVE.fullmatch(value) is None:
        s.schema(path, "not above zero")
        return False
    return True


def _open_unit(s: _Shape, value: Any, path: str) -> bool:
    if not _decimal(s, value, path):
        return False
    if _OPEN_UNIT.fullmatch(value) is None:
        s.schema(path, "not above zero and below one")
        return False
    return True


def _ledger_decimal(s: _Shape, value: Any, path: str) -> bool:
    if not _string(s, value, path):
        return False
    if len(value) > _MAX_LEDGER_DECIMAL:
        s.bound(path, f"a number of more than {_MAX_LEDGER_DECIMAL} characters")
        return False
    if _LEDGER_DECIMAL.fullmatch(value) is None:
        s.schema(path, "not a decimal string")
        return False
    return True


def _count(s: _Shape, value: Any, path: str, most: int = JCS_MAX_SAFE_INTEGER) -> bool:
    """A JSON integer from 1 to *most*."""
    if isinstance(value, bool) or not isinstance(value, int):
        s.schema(path, "expected a whole number")
        return False
    if value < 1 or value > most:
        s.bound(path, f"a whole number outside 1 to {most}")
        return False
    return True


def _list(s: _Shape, value: Any, path: str, least: int, most: int) -> bool:
    if not isinstance(value, list):
        s.schema(path, "expected an array")
        return False
    if len(value) < least:
        s.schema(path, f"fewer than {least} items")
        return False
    if len(value) > most:
        s.bound(path, f"more than {most} items")
        return False
    return True


def _enum(s: _Shape, value: Any, path: str, allowed: Sequence[str]) -> bool:
    if not isinstance(value, str) or value not in allowed:
        s.schema(path, "not one of " + ", ".join(allowed))
        return False
    return True


def _texts(s: _Shape, value: Any, path: str, most_items: int, unique: bool = False) -> bool:
    if not _list(s, value, path, 1, most_items):
        return False
    ok = True
    if unique and len(set(m for m in value if isinstance(m, str))) != len(
        [m for m in value if isinstance(m, str)]
    ):
        s.schema(path, "a text is repeated")
        ok = False
    for index, member in enumerate(value):
        ok = _text(s, member, f"{path}[{index}]") and ok
    return ok


def _issued_at(s: _Shape, value: Any, path: str) -> bool:
    if not _string(s, value, path):
        return False
    match = _ISSUED_AT.fullmatch(value)
    if match is None:
        s.schema(path, "not an RFC 3339 time in UTC ending in Z, to the second")
        return False
    year, month, day, hour, minute, second = (int(part) for part in match.groups())
    try:
        datetime(year, month, day, hour, minute, second)
    except ValueError:
        s.schema(path, "a date that does not exist")
        return False
    return True


def _program(s: _Shape, value: Any, path: str) -> bool:
    if not _object(s, value, path, required=("name", "version")):
        return False
    first = _text(s, value["name"], f"{path}.name")
    return _text(s, value["version"], f"{path}.version") and first


def _key(s: _Shape, value: Any, path: str) -> bool:
    if not _object(s, value, path, required=("table", "columns")):
        return False
    ok = _name(s, value["table"], f"{path}.table")
    columns = value["columns"]
    if _list(s, columns, f"{path}.columns", 1, 2**31):
        for index, column in enumerate(columns):
            ok = _name(s, column, f"{path}.columns[{index}]") and ok
    else:
        ok = False
    return ok


def _privacy(s: _Shape, value: Any, path: str) -> bool:
    optional = ("publicStructure", "records", "covers", "leavesOut")
    if not _object(
        s,
        value,
        path,
        required=("measure", "privacyLoss", "privacyUnit"),
        optional=optional,
    ):
        return False
    ok = _enum(s, value["measure"], f"{path}.measure", (_ZCDP, _APPROX))
    ok = _loss(s, value["privacyLoss"], f"{path}.privacyLoss") and ok
    ok = _unit_of_privacy(s, value["privacyUnit"], f"{path}.privacyUnit") and ok
    if "publicStructure" in value and not isinstance(value["publicStructure"], bool):
        s.schema(f"{path}.publicStructure", "expected true or false")
        ok = False
    if "records" in value:
        ok = _matches(s, value["records"], f"{path}.records", _RECORDS, "a record set name") and ok
    covers_ok = True
    if "covers" in value:
        covers_ok = _enum(s, value["covers"], f"{path}.covers", ("full", "partial"))
        ok = covers_ok and ok
    if "leavesOut" in value:
        ok = _texts(s, value["leavesOut"], f"{path}.leavesOut", _MAX_LIST, True) and ok
        if "covers" not in value:
            s.schema(f"{path}.leavesOut", "leavesOut without covers")
            ok = False
    if covers_ok and "covers" in value:
        if value["covers"] == "partial" and "leavesOut" not in value:
            s.schema(path, "a partial cover names what it leaves out")
            ok = False
        if value["covers"] == "full" and "leavesOut" in value:
            s.schema(f"{path}.leavesOut", "a full cover leaves nothing out")
            ok = False
    return ok


def _loss(s: _Shape, value: Any, path: str) -> bool:
    if not isinstance(value, dict):
        s.schema(path, "expected an object")
        return False
    if set(value) == {"rho"}:
        return _decimal(s, value["rho"], f"{path}.rho")
    if set(value) == {"epsilon", "delta"}:
        first = _decimal(s, value["epsilon"], f"{path}.epsilon")
        return _decimal(s, value["delta"], f"{path}.delta") and first
    s.schema(path, "either rho, or epsilon and delta")
    return False


def _unit_of_privacy(s: _Shape, value: Any, path: str) -> bool:
    if not _object(s, value, path, required=("expose",), optional=("follows",)):
        return False
    ok = _name(s, value["expose"], f"{path}.expose")
    if "follows" in value:
        follows = value["follows"]
        if not _list(s, follows, f"{path}.follows", 1, _MAX_FOLLOWS):
            return False
        for index, edge in enumerate(follows):
            at = f"{path}.follows[{index}]"
            if not _object(s, edge, at, required=("parent", "child", "maxChildren")):
                ok = False
                continue
            ok = _key(s, edge["parent"], f"{at}.parent") and ok
            ok = _key(s, edge["child"], f"{at}.child") and ok
            ok = _count(s, edge["maxChildren"], f"{at}.maxChildren") and ok
    return ok


_EVENT_FIELDS: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...]]] = {
    "ZCDpEvent": (("rho",), ("xi",)),
    "GaussianDpEvent": (("noise_multiplier",), ()),
    "DiscreteGaussianDpEvent": (("sigma",), ("sensitivity",)),
    "LaplaceDpEvent": (("noise_multiplier",), ()),
    "PoissonSampledDpEvent": (("sampling_probability", "event"), ()),
    "SelfComposedDpEvent": (("event", "count"), ()),
    "ComposedDpEvent": (("events",), ()),
    "EpsilonDeltaDpEvent": (("epsilon", "delta"), ()),
}

_EVENT_NUMBERS = {
    "rho",
    "xi",
    "noise_multiplier",
    "sigma",
    "sensitivity",
    "sampling_probability",
    "epsilon",
    "delta",
}


def _event(s: _Shape, value: Any, path: str) -> bool:
    if not isinstance(value, dict):
        s.schema(path, "expected an object")
        return False
    name = value.get("class_name")
    if not isinstance(name, str) or name not in _EVENT_FIELDS:
        s.schema(f"{path}.class_name", "not one of the eight events of the ledger")
        return False
    required, optional = _EVENT_FIELDS[name]
    if not _object(s, value, path, required=("class_name",) + required, optional=optional):
        return False
    ok = True
    for key in required + optional:
        if key not in value:
            continue
        at = f"{path}.{key}"
        if key in _EVENT_NUMBERS:
            ok = _ledger_decimal(s, value[key], at) and ok
        elif key == "count":
            ok = _matches(s, value[key], at, _EVENT_COUNT, "a whole number of at least 1") and ok
            if ok and len(value[key]) > _MAX_LEDGER_DECIMAL:
                s.bound(at, f"a count of more than {_MAX_LEDGER_DECIMAL} characters")
                ok = False
        elif key == "events":
            if _list(s, value[key], at, 1, 2**31):
                for index, member in enumerate(value[key]):
                    ok = _event(s, member, f"{at}[{index}]") and ok
            else:
                ok = False
        else:  # event
            inner_ok = _event(s, value[key], at)
            ok = inner_ok and ok
            if (
                inner_ok
                and name == "PoissonSampledDpEvent"
                and value[key].get("class_name") != "GaussianDpEvent"
            ):
                s.schema(at, "a sampled event holds a GaussianDpEvent")
                ok = False
    return ok


def _ledger_unit(s: _Shape, value: Any, path: str) -> bool:
    if not _object(s, value, path, required=("expose", "relationships")):
        return False
    ok = _text(s, value["expose"], f"{path}.expose", _MAX_LEDGER_NAME)
    relationships = value["relationships"]
    if _list(s, relationships, f"{path}.relationships", 0, _MAX_RELATIONSHIPS):
        for index, member in enumerate(relationships):
            ok = _text(s, member, f"{path}.relationships[{index}]", _MAX_LEDGER_NAME) and ok
    else:
        ok = False
    return ok


def _entry(s: _Shape, value: Any, path: str) -> bool:
    if not _object(
        s,
        value,
        path,
        required=("release", "event", "covers", "unit"),
        optional=("leavesOut", "groupSize", "stated"),
    ):
        return False
    ok = _digest(s, value["release"], f"{path}.release")
    ok = _event(s, value["event"], f"{path}.event") and ok
    covers_ok = _enum(s, value["covers"], f"{path}.covers", ("full", "partial"))
    ok = covers_ok and ok
    ok = _ledger_unit(s, value["unit"], f"{path}.unit") and ok
    if "leavesOut" in value:
        ok = _texts(s, value["leavesOut"], f"{path}.leavesOut", _MAX_LIST, True) and ok
    if covers_ok:
        if value["covers"] == "partial" and "leavesOut" not in value:
            s.schema(path, "a partial entry names what it leaves out")
            ok = False
        if value["covers"] == "full" and "leavesOut" in value:
            s.schema(f"{path}.leavesOut", "a full entry leaves nothing out")
            ok = False
    if "groupSize" in value:
        ok = _count(s, value["groupSize"], f"{path}.groupSize") and ok
    if "stated" in value:
        at = f"{path}.stated"
        if _object(s, value["stated"], at, required=("epsilon", "delta")):
            first = _ledger_decimal(s, value["stated"]["epsilon"], f"{at}.epsilon")
            ok = _ledger_decimal(s, value["stated"]["delta"], f"{at}.delta") and first and ok
        else:
            ok = False
    return ok


def _ledger(s: _Shape, value: Any, path: str) -> bool:
    if not _object(
        s,
        value,
        path,
        required=("version", "accountant", "unit", "entries", "total", "complete"),
    ):
        return False
    ok = True
    if value["version"] != "flux-ledger/1":
        s.schema(f"{path}.version", "not flux-ledger/1")
        ok = False
    ok = _program(s, value["accountant"], f"{path}.accountant") and ok
    ok = _ledger_unit(s, value["unit"], f"{path}.unit") and ok
    entries = value["entries"]
    if _list(s, entries, f"{path}.entries", 1, _MAX_ENTRIES):
        for index, member in enumerate(entries):
            ok = _entry(s, member, f"{path}.entries[{index}]") and ok
    else:
        ok = False
    total = value["total"]
    at = f"{path}.total"
    if _object(s, total, at, required=("epsilon", "delta", "deltaConverted")):
        ok = _positive_decimal(s, total["epsilon"], f"{at}.epsilon") and ok
        delta_ok = _open_unit(s, total["delta"], f"{at}.delta")
        if delta_ok and _LEDGER_DELTA.fullmatch(total["delta"]) is None:
            s.schema(f"{at}.delta", "above 0.000001")
            delta_ok = False
        ok = _open_unit(s, total["deltaConverted"], f"{at}.deltaConverted") and delta_ok and ok
    else:
        ok = False
    if not isinstance(value["complete"], bool):
        s.schema(f"{path}.complete", "expected true or false")
        ok = False
    return ok


def _conversion(s: _Shape, value: Any, path: str) -> bool:
    if not _object(s, value, path, required=("epsilon", "delta", "method")):
        return False
    ok = _positive_decimal(s, value["epsilon"], f"{path}.epsilon")
    method_ok = _enum(
        s, value["method"], f"{path}.method", ("zcdpClosedForm", "flux-ledger/1", "stated")
    )
    ok = method_ok and ok
    if method_ok and value["method"] != "stated":
        ok = _open_unit(s, value["delta"], f"{path}.delta") and ok
    elif _string(s, value["delta"], f"{path}.delta"):
        if value["delta"] != "0":
            ok = _open_unit(s, value["delta"], f"{path}.delta") and ok
    else:
        ok = False
    return ok


def _audit(s: _Shape, value: Any, path: str) -> bool:
    if not _object(
        s,
        value,
        path,
        required=("name", "tool", "metric", "value", "threshold", "passesWhen", "result"),
    ):
        return False
    ok = _text(s, value["name"], f"{path}.name")
    ok = _program(s, value["tool"], f"{path}.tool") and ok
    ok = _text(s, value["metric"], f"{path}.metric") and ok
    ok = _decimal(s, value["value"], f"{path}.value") and ok
    ok = _decimal(s, value["threshold"], f"{path}.threshold") and ok
    ok = _enum(s, value["passesWhen"], f"{path}.passesWhen", ("atMost", "atLeast")) and ok
    ok = _enum(s, value["result"], f"{path}.result", ("passed", "failed")) and ok
    return ok


def _subjects(s: _Shape, value: Any, path: str) -> bool:
    if not _list(s, value, path, 1, 2):
        return False
    ok = True
    for index, member in enumerate(value):
        at = f"{path}[{index}]"
        if not _object(s, member, at, required=("name", "digest")):
            ok = False
            continue
        ok = _enum(s, member["name"], f"{at}.name", _ROLES_RELEASE + _ROLES_BUNDLE) and ok
        digest = member["digest"]
        if _object(s, digest, f"{at}.digest", required=("sha256",)):
            ok = _hex(s, digest["sha256"], f"{at}.digest.sha256") and ok
        else:
            ok = False
    return ok


def _predicate(s: _Shape, value: Any, path: str) -> bool:
    keys = ("conversion", "mechanisms", "nonDp", "ledger", "policy", "audits")
    if not _object(
        s,
        value,
        path,
        required=("statementOf", "producer", "issuedAt", "release", "formalDp"),
        optional=keys,
    ):
        return False
    ok = _enum(s, value["statementOf"], f"{path}.statementOf", ("release", "bundle"))
    ok = _program(s, value["producer"], f"{path}.producer") and ok
    ok = _issued_at(s, value["issuedAt"], f"{path}.issuedAt") and ok
    formal = value["formalDp"]
    if not isinstance(formal, bool):
        s.schema(f"{path}.formalDp", "expected true or false")
        ok = False
    ok = _release(s, value["release"], f"{path}.release") and ok
    if "conversion" in value:
        ok = _conversion(s, value["conversion"], f"{path}.conversion") and ok
    if "mechanisms" in value:
        at = f"{path}.mechanisms"
        if _list(s, value["mechanisms"], at, 1, len(_MECHANISMS) * 2**20):
            for index, member in enumerate(value["mechanisms"]):
                ok = _enum(s, member, f"{at}[{index}]", _MECHANISMS) and ok
        else:
            ok = False
    if "nonDp" in value:
        at = f"{path}.nonDp"
        if _object(s, value["nonDp"], at, required=("optIn", "checks")):
            ok = _text(s, value["nonDp"]["optIn"], f"{at}.optIn") and ok
            ok = _texts(s, value["nonDp"]["checks"], f"{at}.checks", _MAX_LIST) and ok
        else:
            ok = False
    if "ledger" in value:
        ok = _ledger(s, value["ledger"], f"{path}.ledger") and ok
    if "policy" in value:
        at = f"{path}.policy"
        if _object(s, value["policy"], at, required=("contract", "block", "result")):
            ok = _digest(s, value["policy"]["contract"], f"{at}.contract") and ok
            ok = _digest(s, value["policy"]["block"], f"{at}.block") and ok
            if value["policy"]["result"] != "met":
                s.schema(f"{at}.result", "not met")
                ok = False
        else:
            ok = False
    if "audits" in value:
        at = f"{path}.audits"
        if _list(s, value["audits"], at, 1, _MAX_AUDITS):
            for index, member in enumerate(value["audits"]):
                ok = _audit(s, member, f"{at}[{index}]") and ok
        else:
            ok = False
    return _presence(s, value, path) and ok


def _release(s: _Shape, value: Any, path: str) -> bool:
    if not _object(s, value, path, required=("digest", "profileFormat"), optional=("privacy",)):
        return False
    ok = _digest(s, value["digest"], f"{path}.digest")
    ok = (
        _matches(
            s,
            value["profileFormat"],
            f"{path}.profileFormat",
            _PROFILE_FORMAT,
            "a format such as 1-6-0",
        )
        and ok
    )
    if "privacy" in value:
        ok = _privacy(s, value["privacy"], f"{path}.privacy") and ok
    return ok


def _presence(s: _Shape, predicate: Dict[str, Any], path: str) -> bool:
    """What the predicate holds by ``formalDp``, and a bundle statement's ledger (specification section 3)."""
    formal = predicate.get("formalDp")
    release = predicate.get("release")
    if not isinstance(formal, bool) or not isinstance(release, dict):
        return True
    ok = True
    if formal:
        for key in ("conversion", "mechanisms"):
            if key not in predicate:
                s.schema(path, f"a formal release holds {key}")
                ok = False
        if "nonDp" in predicate:
            s.add("non-dp", f"{path}.nonDp", "a formal release holds no nonDp")
            ok = False
        privacy = release.get("privacy")
        if privacy is None:
            s.schema(f"{path}.release", "a formal release holds privacy")
            ok = False
        elif isinstance(privacy, dict) and "covers" not in privacy:
            s.add(
                "cover",
                f"{path}.release.privacy",
                "the cover must be stated (profile format 1-6-0 or later)",
            )
            ok = False
        if predicate.get("statementOf") == "bundle" and "ledger" not in predicate:
            s.schema(path, "a bundle statement under differential privacy holds a ledger")
            ok = False
    else:
        if "nonDp" not in predicate:
            s.add("non-dp", path, "a release with no formal guarantee holds nonDp")
            ok = False
        for key in ("conversion", "mechanisms", "ledger"):
            if key in predicate:
                s.add(
                    "non-dp", f"{path}.{key}", "a release with no formal guarantee holds no " + key
                )
                ok = False
        if "privacy" in release:
            s.add(
                "non-dp",
                f"{path}.release.privacy",
                "a release with no formal guarantee holds no privacy block",
            )
            ok = False
    return ok


def _statement_shape(document: Any) -> List[Finding]:
    s = _Shape()
    if not _object(
        s, document, "statement", required=("_type", "subject", "predicateType", "predicate")
    ):
        return s.found
    _subjects(s, document["subject"], "subject")
    _predicate(s, document["predicate"], "predicate")
    return s.found


# ---------------------------------------------------------------------------
# Numbers
# ---------------------------------------------------------------------------

#: The context the closed form is computed in: 60 digits, as forge computes it.
_CLOSED_FORM = Context(prec=60)
#: The context a figure is rounded up in: wide enough for any decimal the schema allows.
_ROUNDING = Context(prec=2200)


def _round_up(figure: Decimal, places: int) -> Decimal:
    return figure.quantize(Decimal(1).scaleb(-places), rounding=ROUND_CEILING, context=_ROUNDING)


def _closed_form(rho: Decimal, delta: Decimal) -> Decimal:
    """``rho + 2 sqrt(rho ln(1/delta))`` (Bun and Steinke 2016, Proposition 1.3), at 60 digits."""
    ctx = _CLOSED_FORM
    root = ctx.sqrt(ctx.multiply(rho, ctx.ln(ctx.divide(Decimal(1), delta))))
    return ctx.add(rho, ctx.multiply(Decimal(2), root))


def _epsilon_for(rho: Decimal, places: int = 3) -> str:
    return format(_round_up(_closed_form(rho, _BOUND_DELTA), places), "f")


def _decimal_of(text: Any) -> Optional[Decimal]:
    """A decimal string as a ``Decimal``, or ``None`` when it is not a finite decimal."""
    try:
        number = Decimal(text)
    except Exception:
        return None
    return number if number.is_finite() else None


# ---------------------------------------------------------------------------
# Reading a profile
# ---------------------------------------------------------------------------


def _read_profile(profile: bytes) -> Dict[str, Any]:
    """The profile document as the profile reader reads it, or ``_Unreadable``: strict JSON, every string NFC."""
    if len(profile) > _MAX_PROFILE_BYTES:
        raise _Unreadable("profile-unreadable", "the profile is over 64 MiB")
    try:
        document = _loads(profile, most_bytes=None, most_depth=_MOST_PROFILE_DEPTH, what="profile")
    except _Unreadable as exc:
        raise _Unreadable("profile-unreadable", exc.finding.detail) from None
    if not isinstance(document, dict):
        raise _Unreadable("profile-unreadable", "the profile is not an object")
    try:
        canonical = canonicalise(document)
    except FluxError:
        raise _Unreadable("profile-unreadable", "the profile has no canonical form") from None
    if canonical != document:
        raise _Unreadable(
            "profile-unreadable", "a string of the profile is not in Unicode Normalization Form C"
        )
    return document


def _profile_digest(document: Mapping[str, Any]) -> str:
    """The profile's ``jcs-document`` digest (PROFILE-SPEC section 1)."""
    return "sha256:" + _sha256(jcs_bytes(canonicalise(document)))


def _noise_mechanisms(document: Any) -> Set[str]:
    """The mechanisms the ``noise`` blocks of a profile name."""
    names: Set[str] = set()
    stack = [document]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            for key, member in node.items():
                if key == "noise" and isinstance(member, dict):
                    mechanism = member.get("mechanism")
                    if isinstance(mechanism, str):
                        names.add(mechanism)
                stack.append(member)
        elif isinstance(node, list):
            stack.extend(node)
    return names


def _format_key(text: str) -> Tuple[Tuple[int, str], ...]:
    """A profile format such as ``1-10-0`` as a key that orders as the numbers do, without ``int``.

    Each part is compared by its length without leading zeros and then by its digits, so ``1-10-0`` is
    above ``1-6-0`` and a part of any length is compared in linear time.
    """
    parts = []
    for part in text.split("-"):
        digits = part.lstrip("0")
        parts.append((len(digits), digits))
    return tuple(parts)


def _below_formal_floor(text: str) -> bool:
    """Whether a well-formed profile format is below 1-6-0, the first that states a cover."""
    return _format_key(text) < _format_key(_FORMAL_FLOOR)


def _format_of(document: Mapping[str, Any]) -> Optional[str]:
    url = document.get("_schemaURL")
    match = _PROFILE_URL.fullmatch(url) if isinstance(url, str) else None
    return match.group(1) if match else None


# ---------------------------------------------------------------------------
# Building a release statement
# ---------------------------------------------------------------------------


def build_release_statement(
    *,
    profile: bytes,
    release_record: Optional[bytes],
    producer: Tuple[str, str],
    issued_at: str,
    formal_dp: bool,
    non_dp: Optional[NonDp] = None,
    audits: Iterable[Mapping[str, Any]] = (),
    policy: Optional[Tuple[str, str]] = None,
) -> Dict[str, Any]:
    """A release statement for a profile, as the profile's bytes were written (specification section 2).

    The subjects are the sha256 of the profile's bytes and, when *formal_dp* is true, of the owner's
    *release_record*. ``release.digest`` is the profile's ``jcs-document`` digest, ``profileFormat`` the
    format its ``_schemaURL`` names and ``release.privacy`` the profile's ``privacy`` block as written.
    ``mechanisms`` are the mechanisms the profile's ``noise`` blocks name, in name order. The conversion is
    the closed form ``rho + 2 sqrt(rho ln(1/delta))`` at delta 0.000001 under zero-concentrated DP,
    rounded up to three places, and the stated loss under approximate DP. Each of *audits* is a mapping
    with ``name``, ``tool`` (``{name, version}``), ``metric``, ``value``, ``threshold`` and ``passesWhen``;
    the statement states each ``result``, recomputed. *producer* is ``(name, version)`` and *issued_at* an
    RFC 3339 time in UTC ending in ``Z``. *policy* is ``(contract digest, policy block digest)``, each ``sha256:`` and 64 hexadecimal digits; the
    statement states it as met, and :func:`check` refuses it as ``policy-unchecked`` until a reader of the
    contract's policy is part of the format's checks.

    Refused with :class:`StatementRefused`: an argument of the wrong kind, named and never quoted
    (``privacy_statement_argument``), formal DP from a profile whose ``privacy`` block states no
    ``covers`` or that names a format before 1-6-0, whatever it carries (``privacy_statement_no_cover``),
    formal DP without a release record
    (``privacy_statement_no_release_record``), no formal DP without ``non_dp.opt_in``
    (``privacy_statement_no_opt_in``), no formal DP with a release record
    (``privacy_statement_record_on_non_dp``), no formal DP from a profile that holds a ``privacy`` key,
    whatever its value (``privacy_statement_non_dp_has_privacy``), a profile over 64 MiB
    (``privacy_statement_profile_unreadable``), and anything else the statement's own reader would refuse,
    with each finding named and placed in the message (``privacy_statement_invalid``).
    """
    audit_entries = _check_arguments(
        profile, release_record, producer, issued_at, formal_dp, non_dp, audits, policy
    )
    try:
        document = _read_profile(profile)
    except _Unreadable as exc:
        raise StatementRefused("privacy_statement_profile_unreadable", exc.finding.detail) from None
    privacy = document.get("privacy")
    subjects = [{"name": "profile", "digest": {"sha256": _sha256(profile)}}]
    release: Dict[str, Any] = {
        "digest": _profile_digest(document),
        "profileFormat": _format_of(document) or "",
    }
    predicate: Dict[str, Any] = {
        "statementOf": "release",
        "producer": {"name": producer[0], "version": producer[1]},
        "issuedAt": issued_at,
        "release": release,
        "formalDp": bool(formal_dp),
    }
    if formal_dp:
        _formal_parts(document, privacy, release_record, predicate, subjects)
    else:
        _non_dp_parts(document, release_record, non_dp, predicate)
    if policy is not None:
        predicate["policy"] = {"contract": policy[0], "block": policy[1], "result": "met"}
    built = [_audit_of(entry) for entry in audit_entries]
    if built:
        predicate["audits"] = sorted(built, key=lambda entry: str(entry["name"]))
    statement: Dict[str, Any] = {
        "_type": STATEMENT_TYPE,
        "subject": subjects,
        "predicateType": PREDICATE_TYPE,
        "predicate": predicate,
    }
    try:
        written = statement_bytes(statement)
    except ValueError:
        raise StatementRefused(
            "privacy_statement_invalid", "the statement has no canonical form"
        ) from None
    findings = check(
        written,
        profile=profile,
        release_record=release_record if formal_dp else None,
        pinned_profile_digest=None,
    )
    # The policy is named and not checked yet, and a release statement has no bundle to pin it.
    findings = tuple(f for f in findings if f.name != "policy-unchecked")
    if findings:
        raise StatementRefused(
            "privacy_statement_invalid",
            "the statement would not pass its own reader: "
            + "; ".join(f"{f.name}: {f.detail}" for f in findings),
        )
    return statement


def _refuse_argument(name: str, why: str) -> StatementRefused:
    """A refusal that names the argument, never its value."""
    return StatementRefused("privacy_statement_argument", f"the argument {name} {why}")


def _two_texts(value: Any, *, empty_ok: bool = False) -> bool:
    """A tuple or list of exactly two texts, not empty unless *empty_ok*."""
    return (
        isinstance(value, (tuple, list))
        and len(value) == 2
        and all(isinstance(part, str) and (empty_ok or part) for part in value)
    )


def _check_arguments(
    profile: Any,
    release_record: Any,
    producer: Any,
    issued_at: Any,
    formal_dp: Any,
    non_dp: Any,
    audits: Any,
    policy: Any,
) -> List[Mapping[str, Any]]:
    """Refuse an argument of the wrong kind by its name, and return the audits as a list."""
    if not isinstance(profile, bytes):
        raise _refuse_argument("profile", "is the profile's bytes")
    if release_record is not None and not isinstance(release_record, bytes):
        raise _refuse_argument("release_record", "is bytes, or None")
    if not _two_texts(producer):
        raise _refuse_argument("producer", "is a name and a version, two texts that are not empty")
    if not isinstance(issued_at, str):
        raise _refuse_argument("issued_at", "is a text")
    if not isinstance(formal_dp, bool):
        raise _refuse_argument("formal_dp", "is True or False")
    if non_dp is not None:
        if formal_dp:
            raise _refuse_argument(
                "non_dp", "is not given for a release under differential privacy"
            )
        if not isinstance(non_dp, NonDp):
            raise _refuse_argument("non_dp", "is a NonDp, or None")
        if not isinstance(non_dp.opt_in, str):
            raise _refuse_argument("non_dp", "names its opt-in as a text")
        checks = non_dp.checks
        if (
            not isinstance(checks, (list, tuple))
            or not all(isinstance(name, str) for name in checks)
            or len(set(checks)) != len(checks)
        ):
            raise _refuse_argument("non_dp", "names its checks as a list of texts, each once")
    if policy is not None and not _two_texts(policy, empty_ok=True):
        raise _refuse_argument("policy", "is a contract digest and a policy block digest, or None")
    if (
        audits is None
        or isinstance(audits, (str, bytes, bytearray, Mapping))
        or not isinstance(audits, Iterable)
    ):
        raise _refuse_argument("audits", "is a sequence of audits")
    entries = list(audits)
    if not all(isinstance(entry, Mapping) for entry in entries):
        raise _refuse_argument("audits", "holds only audits, each a mapping")
    return entries


def _formal_parts(
    document: Mapping[str, Any],
    privacy: Any,
    release_record: Optional[bytes],
    predicate: Dict[str, Any],
    subjects: List[Dict[str, Any]],
) -> None:
    named = _format_of(document)
    if (
        not isinstance(privacy, dict)
        or "covers" not in privacy
        or named is None
        or _below_formal_floor(named)
    ):
        raise StatementRefused(
            "privacy_statement_no_cover",
            "a release under differential privacy states what its noise covers: the profile's privacy "
            "block needs covers, which profile format 1-6-0 added, and the profile names that format "
            "or a later one",
        )
    if release_record is None:
        raise StatementRefused(
            "privacy_statement_no_release_record",
            "a release under differential privacy names the owner's record of the release",
        )
    subjects.append({"name": "releaseRecord", "digest": {"sha256": _sha256(release_record)}})
    predicate["release"]["privacy"] = _plain(privacy)
    mechanisms = sorted(_noise_mechanisms(document))
    if not mechanisms:
        raise StatementRefused(
            "privacy_statement_no_mechanism",
            "the profile has no noise block, so no mechanism to state",
        )
    predicate["mechanisms"] = mechanisms
    predicate["conversion"] = _conversion_of(privacy)


def _non_dp_parts(
    document: Mapping[str, Any],
    release_record: Optional[bytes],
    non_dp: Optional[NonDp],
    predicate: Dict[str, Any],
) -> None:
    if non_dp is None or not non_dp.opt_in:
        raise StatementRefused(
            "privacy_statement_no_opt_in",
            "a release without formal differential privacy names the owner's explicit opt-in",
        )
    if release_record is not None:
        raise StatementRefused(
            "privacy_statement_record_on_non_dp",
            "a release without formal differential privacy has no release record to name",
        )
    if "privacy" in document:
        raise StatementRefused(
            "privacy_statement_non_dp_has_privacy",
            "the profile holds a privacy block, so the release is stated under it, not without a guarantee",
        )
    checks = sorted({str(check_name) for check_name in non_dp.checks})
    if not checks:
        raise StatementRefused(
            "privacy_statement_no_checks",
            "a release without formal differential privacy names the checks it passed",
        )
    predicate["nonDp"] = {"optIn": non_dp.opt_in, "checks": checks}


def _conversion_of(privacy: Mapping[str, Any]) -> Dict[str, Any]:
    measure = privacy.get("measure")
    loss = privacy.get("privacyLoss")
    if measure == _ZCDP and isinstance(loss, dict) and isinstance(loss.get("rho"), str):
        rho = _decimal_of(loss["rho"])
        if rho is None or rho <= 0:
            raise StatementRefused("privacy_statement_bad_loss", "rho is above zero")
        return {
            "epsilon": _epsilon_for(rho),
            "delta": _CONVERSION_DELTA,
            "method": "zcdpClosedForm",
        }
    if (
        measure == _APPROX
        and isinstance(loss, dict)
        and isinstance(loss.get("epsilon"), str)
        and isinstance(loss.get("delta"), str)
    ):
        delta = _decimal_of(loss["delta"])
        return {
            "epsilon": loss["epsilon"],
            "delta": "0" if delta is not None and delta == 0 else loss["delta"],
            "method": "stated",
        }
    raise StatementRefused(
        "privacy_statement_bad_loss", "the privacy loss is not in the measure the block names"
    )


def _audit_of(entry: Mapping[str, Any]) -> Dict[str, Any]:
    try:
        value = _decimal_of(entry["value"])
        threshold = _decimal_of(entry["threshold"])
        passes_when = entry["passesWhen"]
        if value is None or threshold is None or passes_when not in ("atMost", "atLeast"):
            raise KeyError
        passed = value <= threshold if passes_when == "atMost" else value >= threshold
        return {
            "name": entry["name"],
            "tool": _plain(entry["tool"]),
            "metric": entry["metric"],
            "value": entry["value"],
            "threshold": entry["threshold"],
            "passesWhen": passes_when,
            "result": "passed" if passed else "failed",
        }
    except (KeyError, TypeError):
        raise StatementRefused(
            "privacy_statement_bad_audit",
            "an audit holds name, tool, metric, value, threshold and passesWhen",
        ) from None


def _plain(value: Any) -> Any:
    """A copy of parsed JSON, so the statement shares no object with the profile."""
    if isinstance(value, dict):
        return {key: _plain(member) for key, member in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(member) for member in value]
    return value


# ---------------------------------------------------------------------------
# Checking a statement
# ---------------------------------------------------------------------------


def check(
    statement: bytes,
    *,
    profile: Optional[bytes] = None,
    release_record: Optional[bytes] = None,
    bundle_digest: Optional[str] = None,
    plan_digest: Optional[str] = None,
    pinned_profile_digest: Optional[str] = None,
    ledger: Optional[LedgerHooks] = None,
) -> Tuple[Finding, ...]:
    """The rules of section 5 that *statement* breaks, as named findings; an empty tuple means it passes.

    Call it after the signature over these same bytes verified (rule 1, the caller's). The artefacts are
    the bytes the reader holds in each role: *profile*, *release_record*, and the digest of the *bundle*
    and of the *plan* (the hexadecimal part, with or without a ``sha256:`` prefix). Unverifiable is never
    passed: a statement of either kind checked without its *profile* is refused with
    ``profile-unchecked``, and one that holds a release record, a bundle or a plan the caller did not give
    with ``release-record-unchecked``, ``bundle-unchecked`` or ``plan-unchecked``. For a bundle statement,
    *pinned_profile_digest* is the ``jcs-document`` digest of the profile the bundle pins, read by the
    caller from the bundle, with or without a ``sha256:`` prefix like the other two: absent is ``bundle-pin-unchecked``, and one that is not ``release.digest`` is
    ``bundle-pin``. *ledger* gives the engine's ledger reader and composition; a statement that holds a
    ledger and no hooks is refused with ``ledger-unchecked``. A statement that names a ``policy`` is
    refused with ``policy-unchecked``: the reader of the contract's policy is not part of this format's
    checks yet.

    The names are ``schema``, ``bound``, ``predicate-type``, ``subjects``, ``subject-digest``,
    ``profile-unreadable``, ``release-digest``, ``privacy-block``, ``mechanisms``, ``profile-format``,
    ``profile-unchecked``, ``release-record-unchecked``, ``bundle-unchecked``, ``plan-unchecked``,
    ``bundle-pin``, ``bundle-pin-unchecked``, ``non-dp``, ``cover``, ``measure``, ``method``,
    ``conversion-epsilon``, ``conversion-delta``, ``ledger-release``, ``ledger-event``, ``ledger-unit``,
    ``ledger-group-size``, ``ledger-complete``, ``ledger-total``, ``ledger-unchecked``,
    ``policy-unchecked``, ``audit-result`` and ``order``. A detail names where in the statement, never a
    value.

    A formal statement whose ``release.profileFormat`` is before 1-6-0 is ``cover``, whatever the profile
    carries: the cover is stated only from that format on (specification section 3.3).

    For a caller. The ``*-unchecked`` findings are not noise: a third-party reader, which holds no release
    record, always gets ``release-record-unchecked`` for a formal release. A verifier reports them and
    never drops them by name, since filtering them out turns "not checked" into "passed". The check does
    not require the statement's bytes to be canonical: the signature must cover exactly the bytes given
    here, as they were written, and the caller verifies it over the same bytes. A wrong type raises
    ``TypeError`` naming the argument, before anything is read: the statement and the artefacts are
    ``bytes`` (or ``None``) and the digests are ``str`` (or ``None``).
    """
    _check_types(
        statement, profile, release_record, bundle_digest, plan_digest, pinned_profile_digest
    )
    try:
        document = _loads(
            statement,
            most_bytes=MAX_STATEMENT_BYTES,
            most_depth=_MOST_STATEMENT_DEPTH,
            what="statement",
        )
    except _Unreadable as exc:
        return (exc.finding,)
    if isinstance(document, dict):
        wrong = _predicate_type_findings(document)
        if wrong:
            return wrong
    shape = _statement_shape(document)
    if shape:
        return tuple(shape)
    found: List[Finding] = []
    _rule_subjects(document, found, profile, release_record, bundle_digest, plan_digest)
    predicate = document["predicate"]
    if profile is None:
        found.append(
            Finding("profile-unchecked", "the profile is not checked: no profile was given")
        )
    else:
        _rule_profile(predicate, found, profile)
    if predicate["statementOf"] == "bundle":
        _rule_pin(predicate, found, pinned_profile_digest)
    if predicate["formalDp"]:
        _rule_floor(predicate, found)
        _rule_conversion(predicate, found)
        if "ledger" in predicate:
            _rule_ledger(predicate, found, ledger)
    _rule_policy(predicate, found)
    _rule_audits(predicate, found)
    _rule_order(predicate, found)
    return tuple(found[:_MOST_FINDINGS])


def _check_types(
    statement: Any,
    profile: Any,
    release_record: Any,
    bundle_digest: Any,
    plan_digest: Any,
    pinned_profile_digest: Any,
) -> None:
    """``TypeError``, naming the argument, for one of the wrong type; nothing is read first."""
    if not isinstance(statement, bytes):
        raise TypeError("the argument statement is bytes")
    for name, value in (("profile", profile), ("release_record", release_record)):
        if value is not None and not isinstance(value, bytes):
            raise TypeError(f"the argument {name} is bytes, or None")
    for name, value in (
        ("bundle_digest", bundle_digest),
        ("plan_digest", plan_digest),
        ("pinned_profile_digest", pinned_profile_digest),
    ):
        if value is not None and not isinstance(value, str):
            raise TypeError(f"the argument {name} is a str, or None")


def _predicate_type_findings(document: Mapping[str, Any]) -> Tuple[Finding, ...]:
    found: List[Finding] = []
    if document.get("_type") != STATEMENT_TYPE:
        found.append(Finding("predicate-type", "_type is not " + STATEMENT_TYPE))
    if document.get("predicateType") != PREDICATE_TYPE:
        found.append(Finding("predicate-type", "predicateType is not the one of format 1-0-0"))
    return tuple(found)


#: The finding for a subject whose artefact the caller did not give: unverifiable is refused.
_UNCHECKED = {
    "releaseRecord": "release-record-unchecked",
    "bundle": "bundle-unchecked",
    "plan": "plan-unchecked",
}


def _rule_subjects(
    document: Mapping[str, Any],
    found: List[Finding],
    profile: Optional[bytes],
    release_record: Optional[bytes],
    bundle_digest: Optional[str],
    plan_digest: Optional[str],
) -> None:
    predicate = document["predicate"]
    names = [subject["name"] for subject in document["subject"]]
    if predicate["statementOf"] == "release":
        expected = set(_ROLES_RELEASE) if predicate["formalDp"] else {"profile"}
    else:
        expected = set(_ROLES_BUNDLE)
    if len(names) != len(set(names)) or set(names) != expected:
        found.append(
            Finding("subjects", "the subjects are " + ", ".join(sorted(expected)) + ", each once")
        )
        return
    held = {subject["name"]: subject["digest"]["sha256"] for subject in document["subject"]}
    given: List[Tuple[str, Optional[str]]] = [
        ("profile", None if profile is None else _sha256(bytes(profile))),
        ("releaseRecord", None if release_record is None else _sha256(bytes(release_record))),
        ("bundle", _bare_hex(bundle_digest)),
        ("plan", _bare_hex(plan_digest)),
    ]
    for role, digest in given:
        if digest is None:
            if role in held and role in _UNCHECKED:
                found.append(
                    Finding(
                        _UNCHECKED[role],
                        f"the {role} subject is not checked: no {role} was given",
                    )
                )
            continue
        if role not in held:
            if role in ("bundle", "plan") or role == "releaseRecord":
                found.append(Finding("subject-digest", f"the statement has no {role} subject"))
            continue
        if held[role] != digest:
            found.append(
                Finding(
                    "subject-digest", f"the {role} subject is not the digest of the {role} held"
                )
            )


def _bare_hex(digest: Optional[str]) -> Optional[str]:
    if digest is None:
        return None
    return digest[len("sha256:") :] if digest.startswith("sha256:") else digest


def _rule_profile(predicate: Mapping[str, Any], found: List[Finding], profile: bytes) -> None:
    try:
        document = _read_profile(profile)
    except _Unreadable as exc:
        found.append(exc.finding)
        return
    release = predicate["release"]
    if release["digest"] != _profile_digest(document):
        found.append(
            Finding("release-digest", "release.digest is not the digest of the profile held")
        )
    named = _format_of(document)
    if named is None or release["profileFormat"] != named:
        found.append(
            Finding(
                "profile-format",
                "release.profileFormat is not the format the profile's _schemaURL names",
            )
        )
    if predicate["formalDp"]:
        stated = release["privacy"]
        held = document.get("privacy")
        if not isinstance(held, dict) or jcs_bytes(held) != jcs_bytes(stated):
            found.append(
                Finding("privacy-block", "release.privacy is not the profile's privacy block")
            )
        if sorted(_noise_mechanisms(document)) != list(predicate["mechanisms"]):
            found.append(
                Finding("mechanisms", "mechanisms are not the set the profile's noise blocks name")
            )
    elif "privacy" in document:
        found.append(
            Finding(
                "non-dp",
                "the profile holds a privacy block, and the statement says it has no guarantee",
            )
        )


def _rule_floor(predicate: Mapping[str, Any], found: List[Finding]) -> None:
    """A formal statement names a profile of format 1-6-0 or later, the first to state a cover."""
    if _below_formal_floor(predicate["release"]["profileFormat"]):
        found.append(
            Finding(
                "cover",
                "release.profileFormat is before 1-6-0, so a formal statement cannot state its cover",
            )
        )


def _rule_conversion(predicate: Mapping[str, Any], found: List[Finding]) -> None:
    privacy = predicate["release"]["privacy"]
    conversion = predicate["conversion"]
    measure = privacy["measure"]
    loss = privacy["privacyLoss"]
    # Rule 13: the loss is in the measure's own form, and above zero where it must be.
    if measure == _ZCDP and set(loss) != {"rho"}:
        found.append(Finding("measure", "privacyLoss is not a rho under zeroConcentratedDP"))
        return
    if measure == _APPROX and set(loss) != {"epsilon", "delta"}:
        found.append(
            Finding("measure", "privacyLoss is not an epsilon and a delta under approximateDP")
        )
        return
    numbers = {key: Decimal(text) for key, text in loss.items()}
    for key in ("rho", "epsilon"):
        if key in numbers and numbers[key] <= 0:
            found.append(Finding("measure", f"privacyLoss.{key} is not above zero"))
            return
    if "delta" in numbers and not 0 <= numbers["delta"] < 1:
        found.append(Finding("measure", "privacyLoss.delta is not in [0, 1)"))
        return
    # Rule 11: the measure, the ledger and the method agree.
    expected = (
        "stated"
        if measure == _APPROX
        else ("flux-ledger/1" if "ledger" in predicate else "zcdpClosedForm")
    )
    method = conversion["method"]
    if method != expected:
        found.append(
            Finding(
                "method", f"the method is not {expected}, which the measure and the ledger give"
            )
        )
        return
    epsilon = Decimal(conversion["epsilon"])
    delta = Decimal(conversion["delta"])
    if method == "zcdpClosedForm":
        if epsilon < _closed_form(numbers["rho"], delta):
            found.append(
                Finding(
                    "conversion-epsilon", "conversion.epsilon is below the closed form, rounded up"
                )
            )
    elif method == "flux-ledger/1":
        total = predicate["ledger"]["total"]
        if epsilon != Decimal(total["epsilon"]) or delta != Decimal(total["delta"]):
            found.append(
                Finding(
                    "method", "conversion.epsilon or conversion.delta differs from ledger.total's"
                )
            )
    else:
        if epsilon != numbers["epsilon"] or delta != numbers["delta"]:
            found.append(Finding("method", "under stated, conversion is not equal to privacyLoss"))
    if method != "stated" and delta > _BOUND_DELTA:
        found.append(Finding("conversion-delta", "conversion.delta is above 0.000001"))


def _rule_ledger(
    predicate: Mapping[str, Any], found: List[Finding], hooks: Optional[LedgerHooks]
) -> None:
    ledger = predicate["ledger"]
    release = predicate["release"]
    privacy = release["privacy"]
    entries = ledger["entries"]
    mine = [entry for entry in entries if entry["release"] == release["digest"]]
    if len(mine) != 1:
        found.append(
            Finding(
                "ledger-release", "the ledger does not hold exactly one entry for release.digest"
            )
        )
    else:
        _rule_entry(mine[0], ledger, privacy, found)
    _rule_ledger_unit(ledger, privacy, found)
    partial = any(entry["covers"] == "partial" for entry in entries)
    if ledger["complete"] == partial:
        found.append(Finding("ledger-complete", "ledger.complete is not what the entries say"))
    if hooks is None:
        found.append(
            Finding("ledger-unchecked", "no ledger reader was given, so the ledger is not checked")
        )
        return
    refused = False
    for index, entry in enumerate(entries):
        try:
            hooks.parse_event(entry["event"])
        except Exception as exc:
            refused = True
            found.append(
                Finding(
                    "ledger-event",
                    f"ledger.entries[{index}].event is refused by the ledger's reader ({type(exc).__name__})",
                )
            )
    if refused:
        return
    total = ledger["total"]
    try:
        epsilon, delta_c = hooks.compose(entries, total["delta"], ledger["unit"])
        composed = _hook_number(epsilon)
        converted = _hook_number(delta_c)
        if composed is None or converted is None:
            found.append(Finding("ledger-total", "the ledger's composition is not a number"))
            return
        if Decimal(total["epsilon"]) < composed:
            found.append(
                Finding(
                    "ledger-total",
                    "ledger.total.epsilon is below the ledger's own composition",
                )
            )
        if Decimal(total["deltaConverted"]) != converted:
            found.append(
                Finding(
                    "ledger-total", "ledger.total.deltaConverted differs from the composition's"
                )
            )
    except Exception as exc:
        found.append(
            Finding("ledger-total", f"the ledger refused its composition ({type(exc).__name__})")
        )


def _hook_number(value: Any) -> Optional[Decimal]:
    """A number a hook returned: a ``Decimal`` or a decimal string, finite and not below zero."""
    if isinstance(value, bool) or not isinstance(value, (str, Decimal)):
        return None
    number = _decimal_of(value if isinstance(value, Decimal) else value.strip())
    if number is None or number < 0:
        return None
    return number


def _rule_entry(
    entry: Mapping[str, Any],
    ledger: Mapping[str, Any],
    privacy: Mapping[str, Any],
    found: List[Finding],
) -> None:
    if entry["covers"] != privacy["covers"] or sorted(entry.get("leavesOut", [])) != sorted(
        privacy.get("leavesOut", [])
    ):
        found.append(
            Finding("cover", "the ledger entry's covers or leavesOut differ from release.privacy's")
        )
    if not _event_matches(entry["event"], privacy):
        found.append(
            Finding(
                "ledger-event", "the ledger entry's event is not the one the release's loss defines"
            )
        )
    if entry["unit"] != ledger["unit"]:
        found.append(Finding("ledger-unit", "the ledger entry's unit is not ledger.unit"))
    if "groupSize" in entry:
        found.append(
            Finding("ledger-group-size", "the ledger entry for the release holds a groupSize")
        )


def _event_matches(event: Mapping[str, Any], privacy: Mapping[str, Any]) -> bool:
    loss = privacy["privacyLoss"]
    if privacy["measure"] == _ZCDP:
        if event["class_name"] != "ZCDpEvent" or "rho" not in loss:
            return False
        xi = _decimal_of(event["xi"]) if "xi" in event else Decimal(0)
        rho = _decimal_of(event["rho"])
        return xi == 0 and rho is not None and rho == _decimal_of(loss["rho"])
    if event["class_name"] != "EpsilonDeltaDpEvent" or "epsilon" not in loss or "delta" not in loss:
        return False
    return _decimal_of(event["epsilon"]) == _decimal_of(loss["epsilon"]) and _decimal_of(
        event["delta"]
    ) == _decimal_of(loss["delta"])


def _rule_ledger_unit(
    ledger: Mapping[str, Any], privacy: Mapping[str, Any], found: List[Finding]
) -> None:
    unit = privacy["privacyUnit"]
    children = [edge["child"]["table"] for edge in unit.get("follows", [])]
    if ledger["unit"]["expose"] != unit["expose"] or ledger["unit"]["relationships"] != children:
        found.append(
            Finding(
                "ledger-unit",
                "ledger.unit is not the privacy unit's expose and the child tables of its follows, in order",
            )
        )


def _rule_pin(predicate: Mapping[str, Any], found: List[Finding], pinned: Optional[str]) -> None:
    if pinned is None:
        found.append(
            Finding(
                "bundle-pin-unchecked",
                "the profile the bundle pins is not checked: no pinned digest was given",
            )
        )
    elif _bare_hex(pinned) != predicate["release"]["digest"][len("sha256:") :]:
        found.append(Finding("bundle-pin", "release.digest is not the profile the bundle pins"))


def _rule_policy(predicate: Mapping[str, Any], found: List[Finding]) -> None:
    if "policy" in predicate:
        found.append(
            Finding(
                "policy-unchecked",
                "the policy is not checked: the contract policy reader is not part of this "
                "format's checks yet",
            )
        )


def _rule_audits(predicate: Mapping[str, Any], found: List[Finding]) -> None:
    for index, audit in enumerate(predicate.get("audits", [])):
        value = Decimal(audit["value"])
        threshold = Decimal(audit["threshold"])
        passes = value <= threshold if audit["passesWhen"] == "atMost" else value >= threshold
        if (audit["result"] == "passed") != passes:
            found.append(
                Finding("audit-result", f"audits[{index}].result disagrees with its comparison")
            )


def _rule_order(predicate: Mapping[str, Any], found: List[Finding]) -> None:
    lists: List[Tuple[str, List[str]]] = []
    if "audits" in predicate:
        lists.append(("audits", [audit["name"] for audit in predicate["audits"]]))
    if "mechanisms" in predicate:
        lists.append(("mechanisms", list(predicate["mechanisms"])))
    if "nonDp" in predicate:
        lists.append(("nonDp.checks", list(predicate["nonDp"]["checks"])))
    for where, names in lists:
        if any(names[i] >= names[i + 1] for i in range(len(names) - 1)):
            found.append(Finding("order", f"{where} is not in name order, or repeats a name"))


# ---------------------------------------------------------------------------
# What a reader reports beside a statement that passes
# ---------------------------------------------------------------------------


#: The general categories of a character that prints as nothing: format characters, and line, paragraph
#: and space separators (U+0020 is kept). Combining marks are kept, since scripts such as Devanagari and
#: Hebrew are written with them; the marks that draw nothing are listed below.
_INVISIBLE_CATEGORIES = frozenset({"Cf", "Zl", "Zp", "Zs"})
#: Letters and symbols that draw as blank, and the combining marks that draw nothing: the grapheme
#: joiner, the Mongolian free variation selectors and the variation selectors.
_BLANK_CHARACTERS = frozenset(
    {0x115F, 0x1160, 0x3164, 0xFFA0, 0x2800, 0x034F, 0x180B, 0x180C, 0x180D, 0x180F}
    | set(range(0xFE00, 0xFE10))
    | set(range(0xE0100, 0xE01F0))
)


def _escaped(text: str) -> str:
    """*text* with every character that does not show as itself written as ``\\uxxxx`` or ``\\Uxxxxxxxx``.

    That is every character that is not printable, the invisible categories (:data:`_INVISIBLE_CATEGORIES`
    but for the plain space) and the blank characters, with eight digits above U+FFFF.
    """
    out = []
    for char in text:
        code = ord(char)
        shown = char == " " or (
            char.isprintable()
            and unicodedata.category(char) not in _INVISIBLE_CATEGORIES
            and code not in _BLANK_CHARACTERS
        )
        if shown:
            out.append(char)
        elif code > 0xFFFF:
            out.append("\\U%08x" % code)
        else:
            out.append("\\u%04x" % code)
    return "".join(out)


def notes(statement: bytes) -> Tuple[Finding, ...]:
    """What a reader says beside a statement, whether it passes or not: its limits, as named notes.

    ``no-formal-guarantee`` for a release with no differential privacy (the detail names the opt-in);
    ``partial-cover`` with what the release leaves out; ``structure-not-public`` when the profile does not
    state a public structure; ``ledger-incomplete`` when no total bounds every release of the records; and
    ``stated-delta-above-bound`` for a stated delta above 0.000001; and ``audit-failed``, one for each audit
    whose result is ``failed``, by its name (a failed check is stated, never dropped: specification section
    3.6). Raises :class:`StatementRefused`
    (``privacy_statement_unreadable``) for a statement that is not read.
    """
    try:
        document = _loads(
            statement,
            most_bytes=MAX_STATEMENT_BYTES,
            most_depth=_MOST_STATEMENT_DEPTH,
            what="statement",
        )
    except _Unreadable as exc:
        raise StatementRefused("privacy_statement_unreadable", exc.finding.detail) from None
    if _statement_shape(document):
        raise StatementRefused(
            "privacy_statement_unreadable", "the statement does not read as the schema states it"
        )
    predicate = document["predicate"]
    out: List[Finding] = []
    failed = [
        Finding("audit-failed", "audit failed: " + _escaped(audit["name"]))
        for audit in predicate.get("audits", [])
        if audit["result"] == "failed"
    ]
    if not predicate["formalDp"]:
        out.append(
            Finding("no-formal-guarantee", "opt-in: " + _escaped(predicate["nonDp"]["optIn"]))
        )
        return tuple(out + failed)
    privacy = predicate["release"]["privacy"]
    if privacy["covers"] == "partial":
        out.append(
            Finding(
                "partial-cover",
                "leaves out: " + "; ".join(_escaped(text) for text in privacy["leavesOut"]),
            )
        )
    if privacy.get("publicStructure") is not True:
        out.append(Finding("structure-not-public", "structure not shown to be public"))
    if "ledger" in predicate and not predicate["ledger"]["complete"]:
        out.append(Finding("ledger-incomplete", "no total bounds every release of these records"))
    conversion = predicate["conversion"]
    if conversion["method"] == "stated" and Decimal(conversion["delta"]) > _BOUND_DELTA:
        out.append(Finding("stated-delta-above-bound", "the stated delta is above 0.000001"))
    return tuple(out + failed)
