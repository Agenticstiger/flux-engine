# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""What crosses the worker's pipe: a request, a statement and a plugin's values, as typed JSON.

Both ends use the frames of :mod:`flux_engine.consumers._frames` (a 4-byte length, then a JSON header
in which a float is refused). Nothing is pickled. A value is written so that the engine rebuilds the
same Python value the plugin returned, and so holds it to the same checks it would hold it to in its
own process:

* ``None``, a ``bool``, a ``str`` and an ``int`` are written as JSON;
* everything else is a two-item array, a tag and its payload: ``["d", text]`` a
  :class:`decimal.Decimal`, ``["f", hex]`` a float (refused later, as a float always is),
  ``["D", [y, m, d]]`` a date, ``["T", [y, m, d, h, mi, s, us, offset, fold]]`` a datetime, its
  offset in microseconds or ``null`` when it is naive, ``["B", base64]`` bytes, ``["l", [...]]`` a
  list, ``["t", [...]]`` a tuple, ``["m", [[key, value], ...]]`` a mapping, and ``["o", name]`` any
  other object, as its class name alone.

An instance of a subclass crosses as its base type (a ``numpy.str_`` as a ``str``), which is what the
engine's renderer reads of it in its own process; a class that is no subclass of these (a
``numpy.int64``) crosses as its name, so the engine refuses it with the words it always uses.

This module imports the standard library only, so the worker loads it before anything else.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Mapping
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional, Sequence, Tuple

__all__ = [
    "CHUNK_ROWS",
    "MAX_DEPTH",
    "Counted",
    "TooDeep",
    "WireError",
    "decode_columns_value",
    "decode_request",
    "decode_value",
    "encode_chunk",
    "encode_request",
    "encode_value",
    "opaque",
]

#: The most rows of one column one frame carries.
CHUNK_ROWS = 65_536

#: How deep a value may nest (a list in a mapping in a list ...) before the worker gives up on it.
MAX_DEPTH = 64

#: The longest class name that crosses for an object the pipe cannot carry.
_NAME_LIMIT = 64

#: The largest length the engine accepts as a count the worker reports.
_LENGTH_LIMIT = 1 << 62


class WireError(ValueError):
    """Something on the pipe that is not a value, a request or a reply of this protocol."""


class TooDeep(Exception):
    pass


# ----------------------------------------------------------------------------- values


def _text(value: str) -> str:
    return str.__str__(value)


def _offset_of(value: datetime) -> Any:
    """The datetime's UTC offset in whole microseconds, ``None`` when it is naive.

    A datetime whose ``tzinfo`` gives no offset names no instant the engine could render, and a
    ``tzinfo`` that raises is not one it can read either: both cross as the class name.
    """
    if value.tzinfo is None:
        return None
    offset = value.utcoffset()
    if not isinstance(offset, timedelta):
        raise TypeError("no offset")
    return (offset.days * 86_400 + offset.seconds) * 1_000_000 + offset.microseconds


def encode_value(value: Any, depth: int = 0, *, exact: bool = False) -> Any:
    """*value* as typed JSON (see the module docstring).

    With *exact*, a subclass of ``str`` or ``int`` crosses as its class name, so a check of the exact
    type (a plugin's statement) refuses it as it does in the engine's own process.
    """
    if depth > MAX_DEPTH:
        raise TooDeep()
    if value is None or type(value) is bool:
        return value
    if exact and isinstance(value, (str, int)) and type(value) not in (str, int):
        return ["o", _name_of(value)]
    if isinstance(value, str):
        return _text(value)
    if isinstance(value, int) and not isinstance(value, bool):
        return int.__int__(value)
    if isinstance(value, float):
        return ["f", float.hex(value)]
    if isinstance(value, Decimal):
        return ["d", Decimal.__str__(value)]
    if isinstance(value, datetime):
        try:
            offset = _offset_of(value)
        except Exception:  # noqa: BLE001 (a tzinfo of the plugin's own may raise anything)
            return ["o", _name_of(value)]
        return [
            "T",
            [
                value.year,
                value.month,
                value.day,
                value.hour,
                value.minute,
                value.second,
                value.microsecond,
                offset,
                value.fold,
            ],
        ]
    if isinstance(value, date):
        return ["D", [value.year, value.month, value.day]]
    if isinstance(value, (bytes, bytearray)):
        return ["B", base64.b64encode(bytes(value)).decode("ascii")]
    if isinstance(value, list):
        return ["l", [encode_value(item, depth + 1, exact=exact) for item in value]]
    if isinstance(value, tuple):
        return ["t", [encode_value(item, depth + 1, exact=exact) for item in value]]
    if isinstance(value, Mapping):
        return [
            "m",
            [
                [
                    encode_value(key, depth + 1, exact=exact),
                    encode_value(item, depth + 1, exact=exact),
                ]
                for key, item in value.items()
            ],
        ]
    return ["o", _name_of(value)]


def _name_of(value: Any) -> str:
    name = type(value).__name__
    return name if isinstance(name, str) else "object"


class _Opaque:
    """An object of the plugin's that did not cross: the engine sees only its class name."""

    __slots__ = ()

    def __repr__(self) -> str:
        # No address: a refusal that quotes the object reads the same on every run.
        return f"<{type(self).__name__} object>"


_OPAQUE: Dict[str, type] = {}


def opaque(name: str) -> Any:
    """A stand-in object whose class is called *name*, so a refusal names the class the plugin used.

    The name is the plugin's: only printable characters are kept, at most 64 of them, and a name made
    of nothing printable becomes ``object``.
    """
    shown = "".join(ch for ch in name if ch.isprintable())[:_NAME_LIMIT] or "object"
    found = _OPAQUE.get(shown)
    if found is None:
        if len(_OPAQUE) >= 256:
            shown = "object"
            found = _OPAQUE.get(shown)
        if found is None:
            found = type(shown, (_Opaque,), {"__slots__": ()})
            _OPAQUE[shown] = found
    return found()


def _whole(value: Any, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise WireError("a number that is not a whole number in range")
    return value


def decode_value(document: Any, depth: int = 0) -> Any:
    """The value *document* writes, or a :class:`WireError`."""
    if depth > MAX_DEPTH + 1:
        raise WireError("a value nests deeper than the bound")
    if document is None or type(document) in (bool, str, int):
        return document
    if type(document) is not list or len(document) != 2 or type(document[0]) is not str:
        raise WireError("a value that is neither JSON nor a tagged pair")
    tag, payload = document
    try:
        if tag == "d" and type(payload) is str:
            return Decimal(payload)
        if tag == "f" and type(payload) is str:
            return float.fromhex(payload)
        if tag == "D" and type(payload) is list and len(payload) == 3:
            return date(*(_whole(item, 1, 9999) for item in payload))
        if tag == "T" and type(payload) is list and len(payload) == 9:
            return _datetime(payload)
        if tag == "B" and type(payload) is str:
            return base64.b64decode(payload.encode("ascii"), validate=True)
        if tag == "l" and type(payload) is list:
            return [decode_value(item, depth + 1) for item in payload]
        if tag == "t" and type(payload) is list:
            return tuple(decode_value(item, depth + 1) for item in payload)
        if tag == "m" and type(payload) is list:
            return _mapping(payload, depth)
        if tag == "o" and type(payload) is str:
            return opaque(payload)
    except (InvalidOperation, ValueError, TypeError, OverflowError, binascii.Error) as error:
        if isinstance(error, WireError):
            raise
        raise WireError(f"a {tag!r} value that does not read: {type(error).__name__}") from error
    raise WireError("a tagged value of an unknown tag or shape")


def _datetime(payload: List[Any]) -> datetime:
    year, month, day, hour, minute, second, micro, offset, fold = payload
    zone: Optional[timezone] = None
    if offset is not None:
        shift = timedelta(microseconds=_whole(offset, -86_400_000_000 + 1, 86_400_000_000 - 1))
        zone = timezone(shift)
    return datetime(
        _whole(year, 1, 9999),
        _whole(month, 1, 12),
        _whole(day, 1, 31),
        _whole(hour, 0, 23),
        _whole(minute, 0, 59),
        _whole(second, 0, 59),
        _whole(micro, 0, 999_999),
        tzinfo=zone,
        fold=_whole(fold, 0, 1),
    )


def _mapping(payload: List[Any], depth: int) -> Dict[Any, Any]:
    found: Dict[Any, Any] = {}
    for pair in payload:
        if type(pair) is not list or len(pair) != 2:
            raise WireError("a mapping entry that is not a key and a value")
        key = decode_value(pair[0], depth + 1)
        try:
            found[key] = decode_value(pair[1], depth + 1)
        except TypeError as error:  # an unhashable key: a list, a mapping
            raise WireError("a mapping key that cannot be a key") from error
    return found


# ----------------------------------------------------------------------------- columns


def encode_chunk(values: Sequence[Any]) -> Tuple[str, List[Any]]:
    """One chunk of a column's values: its kind and its items.

    ``s`` when every value is exactly a ``str`` or ``None``, ``i`` when every one is exactly an
    ``int`` or ``None``, and ``v`` otherwise, each item then typed as :func:`encode_value` writes it.
    The first two are the common cases, written without a tag per value.
    """
    if all(type(item) is str or item is None for item in values):
        return "s", list(values)
    if all(type(item) is int or item is None for item in values):
        return "i", list(values)
    items: List[Any] = []
    for item in values:
        try:
            items.append(encode_value(item))
        except TooDeep:
            items.append(["o", "value nested too deep"])
    return "v", items


def decode_columns_value(kind: Any, items: Any) -> List[Any]:
    """The values of one chunk *kind* and *items* hold, or a :class:`WireError`."""
    if type(items) is not list:
        raise WireError("a chunk whose values are not a list")
    if kind == "s":
        if not all(type(item) is str or item is None for item in items):
            raise WireError("a text chunk holds something other than text")
        return items
    if kind == "i":
        if not all(type(item) is int or item is None for item in items):
            raise WireError("a whole-number chunk holds something other than whole numbers")
        return items
    if kind == "v":
        return [decode_value(item) for item in items]
    raise WireError("a chunk of an unknown kind")


class Counted(List[Any]):
    """A list the engine never fills: it stands for the plugin's list of *length* items.

    The worker sends no item of a list whose length is not the one asked for, so the refusal that
    names the length is the same as in the engine's own process, and a length of a billion costs
    nothing.
    """

    def __init__(self, length: int) -> None:
        super().__init__()
        self._length = length

    def __len__(self) -> int:
        return self._length


def counted(length: Any) -> Counted:
    """A :class:`Counted` of a length the worker reported, checked."""
    return Counted(_whole(length, 0, _LENGTH_LIMIT))


# ----------------------------------------------------------------------------- requests


def encode_request(request: Any) -> Dict[str, Any]:
    """A :class:`~flux_engine.generators.request.Request` as plain JSON."""
    return {
        "exposeId": request.expose_id,
        "columns": [
            {
                "name": column.name,
                "type": column.type,
                "nullable": column.nullable,
                "constraints": encode_value(dict(column.constraints)),
            }
            for column in request.columns
        ],
        "n": request.n,
        "start": request.start,
        "stop": request.stop,
        "seed": base64.b64encode(request.seed).decode("ascii"),
        "options": encode_value(dict(request.options)),
    }


def decode_request(document: Any, request_type: Any, column_type: Any) -> Any:
    """What *document* holds, as a request built with the engine's own two classes."""
    if not isinstance(document, dict):
        raise WireError("a request that is not an object")
    try:
        columns = tuple(
            column_type(
                name=item["name"],
                type=item["type"],
                nullable=item["nullable"],
                constraints=decode_value(item["constraints"]),
            )
            for item in document["columns"]
        )
        return request_type(
            expose_id=document["exposeId"],
            columns=columns,
            n=document["n"],
            start=document["start"],
            stop=document["stop"],
            seed=base64.b64decode(document["seed"].encode("ascii"), validate=True),
            options=decode_value(document["options"]),
        )
    except (KeyError, TypeError, AttributeError, binascii.Error) as error:
        raise WireError(f"a request that does not read: {type(error).__name__}") from error
