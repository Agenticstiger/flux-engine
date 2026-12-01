# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The value engine of a sample: integer draws in, values of each declared type out.

**Streams.** Every field draws from its own stream, addressed by a path under the sample's
root on the seed tree (:mod:`flux_engine.core.seedtree`): ``("sample", <port kind>, <port id>,
<part>, <field path>..., <role>)``, where the role is ``v`` for values, ``n`` for nulls and
``len`` for a collection's sizes. A stream depends on its address alone, so adding a column
moves no other column's values, and a field's values for its first rows do not depend on how
many rows were asked for. The root is derived from the sample-mode version and the seed, not
from the contract, for the same reason.

**No binary float.** Every value is made from integers: a ``decimal(p, s)`` is an integer
count of ``10^-s``, a binary floating-point column is a decimal on a grid of seven significant
digits, a timestamp is a count of ticks of its declared precision. A number that is not an
integer is rendered as decimal text, the way the engine's canonical form spells a
``Decimal``; a JSON number is only ever an integer within the safe range.

**Draws.** :meth:`Draws.below` turns words into an integer in ``[0, n)`` by multiplying and
shifting (Lemire's method without its rejection step), with one word for ``n`` up to ``2^32``
and more words beyond, so each draw costs a fixed number of words for its bound and the bias
stays below ``2^-32``. Nulls compare one word with a fixed threshold, exactly the published
fraction of ``2^64``.
"""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Any, Callable, List, Optional, Sequence, Tuple

from flux_engine.core.errors import FluxError
from flux_engine.core.rng import DrawStream
from flux_engine.core.seedtree import SeedTreeRoot, path_label, stream_of_label
from flux_engine.sample.bounds import BOUNDS
from flux_engine.sample.errors import FLX_3413
from flux_engine.sample.model import Array, Empty, Field, MapOf, Node, Scalar, Struct

__all__ = ["Draws", "Maker", "Streams", "cells_of", "maker_for"]

_WORD = 1 << 64
_NULL_THRESHOLD = int(BOUNDS.null_fraction * _WORD)
_TOKEN = "abcdefghijklmnopqrstuvwxyz0123456789"
_DAY_MS = 86_400_000
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_FIRST_DAY = (datetime(1, 1, 1, tzinfo=timezone.utc) - _EPOCH).days
_LAST_DAY = (datetime(9999, 12, 31, tzinfo=timezone.utc) - _EPOCH).days
_DEFAULT_DAYS = 365
_DEFAULT_TIMESTAMP_DAYS = 30
_DEFAULT_INTEGER_SPAN = 1_000_000
_DEFAULT_DECIMAL_SPAN = Decimal(10_000)
_FLOAT_DIGITS = 7
_DEFAULT_FLOAT = Decimal(1000)
_SAFE_INTEGER = 2**53 - 1
_RESERVED_NETS = ("192.0.2", "198.51.100", "203.0.113")


class Streams:
    """The streams of one port's part, at ``prefix + field path + (role,)``, and the sample's as-of day."""

    __slots__ = ("_root", "_prefix", "as_of_day")

    def __init__(self, root: SeedTreeRoot, prefix: Tuple[str, ...], as_of_day: int) -> None:
        self._root = root
        self._prefix = prefix
        self.as_of_day = as_of_day

    def __call__(self, path: Tuple[str, ...], role: str) -> "Draws":
        label = path_label(self._prefix + tuple(path) + (role,))
        return Draws(stream_of_label(self._root, label))


class Draws:
    """A stream's words, read ahead in blocks and spent in order: the same words however read."""

    __slots__ = ("_stream", "_words", "_at")

    _BLOCK = 512

    def __init__(self, stream: DrawStream) -> None:
        self._stream = stream
        self._words: List[int] = []
        self._at = 0

    def word(self) -> int:
        if self._at == len(self._words):
            self._words = self._stream.next_raw_words(self._BLOCK)
            self._at = 0
        value = self._words[self._at]
        self._at += 1
        return value

    def below(self, n: int) -> int:
        """An integer in ``[0, n)``; a bound of one spends its word all the same."""
        if n <= 1 << 32:
            return (self.word() * n) >> 64
        count = n.bit_length() // 64 + 2
        value = 0
        for _ in range(count):
            value = (value << 64) | self.word()
        return (value * n) >> (64 * count)

    def null(self) -> bool:
        return self.word() < _NULL_THRESHOLD


def _refuse(field: Field, why: str) -> FluxError:
    return FluxError(FLX_3413, f"{field.where}: {why}")


#: Every three characters of ``[a-z0-9]``, by their base-36 value.
_TRIPLES = tuple(a + b + c for a in _TOKEN for b in _TOKEN for c in _TOKEN)


def _token(draws: Draws, length: int) -> str:
    """*length* characters of ``[a-z0-9]``, six characters to a draw."""
    out = ""
    while length >= 6:
        n = draws.below(2_176_782_336)
        out += _TRIPLES[n // 46_656] + _TRIPLES[n % 46_656]
        length -= 6
    if length:
        n = draws.below(36**length)
        out += "".join(_TOKEN[(n // 36**k) % 36] for k in range(length))
    return out


def _base36(n: int, width: int) -> str:
    digits = ""
    while n:
        n, r = divmod(n, 36)
        digits = _TOKEN[(r + 26) % 36] + digits
    return digits.rjust(width, "0")[-width:] if width else digits


def _stem(name: str) -> str:
    cleaned = "".join(c if c.isascii() and (c.isalnum() or c == "_") else "_" for c in name.lower())
    return cleaned.strip("_")[:16] or "value"


class Maker:
    """Makes the values of one field, *count* at a time, in row order."""

    def __init__(self, field: Field, streams: Streams) -> None:
        self.field = field
        self._nulls = streams(field.path, "n") if field.nullable and not field.unique else None

    def make(self, count: int, start: int) -> List[Any]:
        values = self._values(count, start)
        if self._nulls is not None:
            nulls = self._nulls
            return [None if nulls.null() else v for v in values]
        return values

    def _values(self, count: int, start: int) -> List[Any]:  # pragma: no cover - abstract
        raise NotImplementedError


class _EmptyMaker(Maker):
    def __init__(self, field: Field, node: Empty, streams: Streams) -> None:
        super().__init__(field, streams)
        self._array = node.container == "array"

    def _values(self, count: int, start: int) -> List[Any]:
        return [[] if self._array else {} for _ in range(count)]


class _StructMaker(Maker):
    def __init__(self, field: Field, node: Struct, streams: Streams, rows: int) -> None:
        super().__init__(field, streams)
        self._members = [(m.name, maker_for(m, streams, rows)) for m in node.fields]

    def _values(self, count: int, start: int) -> List[Any]:
        columns = [(name, maker.make(count, start)) for name, maker in self._members]
        return [{name: values[i] for name, values in columns} for i in range(count)]


def _sizes(draws: Draws, count: int, high: int) -> List[int]:
    low = min(BOUNDS.collection_min, high)
    return [low + draws.below(high - low + 1) for _ in range(count)]


class _ArrayMaker(Maker):
    def __init__(self, field: Field, node: Array, streams: Streams, rows: int) -> None:
        super().__init__(field, streams)
        self._lengths = streams(field.path, "len")
        self._element = maker_for(node.element, streams, rows * BOUNDS.collection_max)
        self._made = 0

    def _values(self, count: int, start: int) -> List[Any]:
        sizes = _sizes(self._lengths, count, BOUNDS.collection_max)
        elements = self._element.make(sum(sizes), self._made)
        self._made += len(elements)
        out: List[Any] = []
        at = 0
        for size in sizes:
            out.append(elements[at : at + size])
            at += size
        return out


class _MapMaker(Maker):
    def __init__(self, field: Field, node: MapOf, streams: Streams, rows: int) -> None:
        super().__init__(field, streams)
        self._lengths = streams(field.path, "len")
        self._key = _ScalarMaker(node.key, streams, BOUNDS.collection_max, distinct=True)
        self._high = min(BOUNDS.collection_max, self._key.domain)
        self._value = maker_for(node.value, streams, rows * BOUNDS.collection_max)
        self._made = 0

    def _values(self, count: int, start: int) -> List[Any]:
        sizes = _sizes(self._lengths, count, self._high)
        values = self._value.make(sum(sizes), self._made)
        self._made += len(values)
        out: List[Any] = []
        at = 0
        for size in sizes:
            keys = self._key.distinct_keys(size)
            out.append({_key_text(k): values[at + j] for j, k in enumerate(keys)})
            at += size
        return out


def _key_text(key: Any) -> str:
    if isinstance(key, bool):
        return "true" if key else "false"
    return str(key)


def _render_decimal(units: int, scale: int) -> str:
    return format(Decimal(units).scaleb(-scale), "f")


class _ScalarMaker(Maker):
    """One scalar field: every rule read in :mod:`flux_engine.sample.model` is held here."""

    def __init__(
        self, field: Field, streams: Streams, rows: int, *, distinct: bool = False
    ) -> None:
        if not distinct:
            super().__init__(field, streams)
        else:
            self.field = field
            self._nulls = None
        self._streams = streams
        assert isinstance(field.node, Scalar)
        self.scalar: Scalar = field.node
        self.rules = field.rules
        self._draws = streams(field.path, "v")
        self._unique = field.unique or distinct
        self._seen: Optional[set] = (
            set() if field.unique and field.rules.pattern is not None else None
        )
        self._make_one: Callable[[int], Any] = self._prepare()
        self.domain = self._domain()
        if field.unique and self.domain < rows:
            raise _refuse(
                field,
                f"is unique and holds {self.domain} values, fewer than the {rows} rows asked for",
            )

    # -- the ranges ---------------------------------------------------------

    def _integer_range(self, low: int, high: int, default_low: int, span: int) -> Tuple[int, int]:
        rules = self.rules
        lo = low
        hi = high
        if rules.low is not None:
            value = Decimal(rules.low)
            bound = int(value.to_integral_value(ROUND_CEILING))
            if rules.low_strict and value == bound:
                bound += 1
            lo = max(lo, bound)
        if rules.high is not None:
            value = Decimal(rules.high)
            bound = int(value.to_integral_value(ROUND_FLOOR))
            if rules.high_strict and value == bound:
                bound -= 1
            hi = min(hi, bound)
        if rules.low is None and rules.high is None:
            lo = max(lo, min(default_low, hi))
            hi = min(hi, lo + span - 1)
        elif rules.low is None:
            lo = max(lo, min(default_low, hi) if hi >= default_low else hi - span + 1)
        elif rules.high is None:
            hi = min(hi, lo + span - 1)
        if lo > hi:
            raise _refuse(self.field, "its range holds no value")
        return lo, hi

    # -- one value per kind -------------------------------------------------

    def _prepare(self) -> Callable[[int], Any]:
        kind = self.scalar.kind
        if self.rules.allowed:
            return self._prepare_allowed()
        if kind == "string":
            return self._prepare_string()
        if kind == "int":
            return self._prepare_integer()
        if kind == "decimal":
            return self._prepare_decimal()
        if kind == "float":
            return self._prepare_float()
        if kind == "bool":
            self._span = 2
            return lambda i: bool(i % 2) if self._unique else bool(self._draws.below(2))
        if kind == "date":
            return self._prepare_date()
        if kind == "timestamp":
            return self._prepare_timestamp()
        if kind == "uuid":
            return self._prepare_uuid()
        return self._prepare_bytes()

    def _domain(self) -> int:
        return self._span

    def _prepare_allowed(self) -> Callable[[int], Any]:
        values: Sequence[Any] = self.rules.allowed
        limit = self.rules.fixed_length or self.rules.max_length
        if limit is not None and any(len(v) > limit for v in values):
            raise _refuse(self.field, "an allowed value is longer than its type allows")
        if self.rules.pattern is not None:
            raise _refuse(self.field, "declares both allowed values and a regex")
        kind = self.scalar.kind
        if kind == "int":
            low, high = self._integer_range(
                self.scalar.int_low, self.scalar.int_high, -_SAFE_INTEGER, 2 * _SAFE_INTEGER
            )
            values = [int(v) for v in values if low <= int(v) <= high]
        elif kind == "bool":
            values = [v.lower() == "true" for v in values]
        if not values:
            raise _refuse(self.field, "no allowed value lies in its range")
        self._span = len(values)
        choices = list(values)
        if self._unique:
            return lambda i: choices[i % len(choices)]
        return lambda i: choices[self._draws.below(len(choices))]

    def _prepare_string(self) -> Callable[[int], Any]:
        rules = self.rules
        limit = rules.fixed_length or rules.max_length
        if rules.pattern is not None:
            pattern = rules.pattern
            if limit is not None and (
                pattern.max_length > limit
                or (rules.fixed_length and pattern.min_length != rules.fixed_length)
            ):
                raise _refuse(
                    self.field, "its regex can match text its type's length does not allow"
                )
            self._span = pattern.distinct_at_most(1 << 62)
            if self.field.unique:
                return self._unique_pattern
            return lambda i: pattern.make(self._draws.below)
        semantic = self._semantic(limit)
        if semantic is not None:
            return semantic
        if rules.fixed_length is not None:
            n = rules.fixed_length
            self._span = 36 ** min(n, 12) if n < 12 else 1 << 62
            if self._unique:
                return lambda i: _base36(i, n).rjust(n, "0")
            return lambda i: _token(self._draws, n)
        stem = _stem(
            self.field.name if not self.field.name.startswith(("[", "{")) else self.field.path[0]
        )
        longest = min(limit or BOUNDS.max_text_length, BOUNDS.max_text_length)
        self._span = 1 << 62
        if len(stem) + 7 <= longest:
            if self._unique:
                return lambda i: (
                    f"{stem}-{i + 1}" if len(f"{stem}-{i + 1}") <= longest else _base36(i, longest)
                )
            return lambda i: f"{stem}_{_token(self._draws, 6)}"
        size = min(longest, 8)
        self._span = 36**size
        if self._unique:
            return lambda i: _base36(i, size)
        return lambda i: _token(self._draws, size)

    def _unique_pattern(self, i: int) -> str:
        assert self.rules.pattern is not None and self._seen is not None
        for _ in range(64):
            value = self.rules.pattern.make(self._draws.below)
            if value not in self._seen:
                self._seen.add(value)
                return value
        raise _refuse(self.field, "is unique and its regex made no new value in 64 draws")

    def _semantic(self, limit: Optional[int]) -> Optional[Callable[[int], Any]]:
        semantic = self.field.semantic
        draws = self._draws
        unique = self._unique
        if semantic in ("email", "email_address", "emailaddress"):
            longest = len("user") + 12 + len("@example.com")
            self._span = 1 << 62
            maker: Callable[[int], str] = (
                (lambda i: f"user{i + 1}@example.com")
                if unique
                else (lambda i: f"{_token(draws, 8)}@example.com")
            )
        elif semantic in ("phone", "phone_number", "phonenumber", "telephone"):
            longest = len("+1-555-0100")
            self._span = 100
            maker = (
                (lambda i: f"+1-555-01{i % 100:02d}")
                if unique
                else (lambda i: f"+1-555-01{draws.below(100):02d}")
            )
        elif semantic in ("url", "uri", "website"):
            longest = len("https://example.com/item-") + 12
            self._span = 1 << 62
            maker = (
                (lambda i: f"https://example.com/item-{i + 1}")
                if unique
                else (lambda i: f"https://example.com/{_token(draws, 8)}")
            )
        elif semantic in ("ip", "ipv4", "ip_address", "ipaddress"):
            longest = len("198.51.100.255")
            self._span = 3 * 256

            def ip(i: int) -> str:
                n = i if unique else draws.below(3 * 256)
                return f"{_RESERVED_NETS[n // 256 % 3]}.{n % 256}"

            maker = ip
        elif semantic in ("uuid", "guid"):
            longest = 36
            self._span = 1 << 62
            maker = self._prepare_uuid()
        else:
            return None
        if limit is not None and longest > limit:
            raise _refuse(self.field, f"is a {semantic} longer than its type's length allows")
        return maker

    def _prepare_integer(self) -> Callable[[int], Any]:
        # A key counts from 1, as identifiers do; other integers draw from 0 up.
        low, high = self._integer_range(
            self.scalar.int_low,
            self.scalar.int_high,
            1 if self._unique else 0,
            _DEFAULT_INTEGER_SPAN,
        )
        self._span = high - low + 1
        if self._unique:
            return lambda i: low + i
        return lambda i: low + self._draws.below(high - low + 1)

    def _unit_range(self, scale: int, most: int, default_span: Decimal) -> Tuple[int, int]:
        factor = Decimal(10) ** scale
        rules = self.rules
        lo, hi = -most, most
        if rules.low is not None:
            value = Decimal(rules.low) * factor
            bound = int(value.to_integral_value(ROUND_CEILING))
            if rules.low_strict and value == bound:
                bound += 1
            lo = max(lo, bound)
        if rules.high is not None:
            value = Decimal(rules.high) * factor
            bound = int(value.to_integral_value(ROUND_FLOOR))
            if rules.high_strict and value == bound:
                bound -= 1
            hi = min(hi, bound)
        span = int(default_span * factor)
        if rules.low is None and rules.high is None:
            lo, hi = max(lo, 0), min(hi, span)
        elif rules.low is None:
            lo = max(lo, 0 if hi >= 0 else hi - span)
        elif rules.high is None:
            hi = min(hi, lo + span)
        if lo > hi:
            raise _refuse(self.field, "its range holds no value")
        return lo, hi

    def _prepare_decimal(self) -> Callable[[int], Any]:
        scale = self.scalar.scale
        low, high = self._unit_range(scale, 10**self.scalar.precision - 1, _DEFAULT_DECIMAL_SPAN)
        self._span = high - low + 1
        if self._unique:
            return lambda i: _render_decimal(low + i, scale)
        return lambda i: _render_decimal(low + self._draws.below(high - low + 1), scale)

    def _prepare_float(self) -> Callable[[int], Any]:
        """A grid of seven significant digits over the declared range, or over +-1000."""
        rules = self.rules
        ends: List[Decimal] = [abs(Decimal(v)) for v in (rules.low, rules.high) if v is not None]
        largest = max(ends, default=Decimal(0))
        magnitude = largest if largest else _DEFAULT_FLOAT
        scale = _FLOAT_DIGITS - 1 - magnitude.adjusted()
        low, high = self._unit_range(scale, 10**_FLOAT_DIGITS, magnitude)
        if not ends:
            low = -high
        self._span = high - low + 1
        if self._unique:
            return lambda i: _render_decimal(low + i, scale)
        return lambda i: _render_decimal(low + self._draws.below(high - low + 1), scale)

    def _day_range(self, as_of_day: int, days: int) -> Tuple[int, int]:
        rules = self.rules
        lo: Optional[int] = None
        hi: Optional[int] = None
        if rules.low is not None:
            lo = -((-int(rules.low)) // _DAY_MS)
        if rules.high is not None:
            hi = int(rules.high) // _DAY_MS
            if rules.high_strict and int(rules.high) % _DAY_MS == 0:
                hi -= 1
        if lo is None and hi is None:
            lo, hi = as_of_day - days, as_of_day
        elif lo is None:
            assert hi is not None
            lo = hi - days
        elif hi is None:
            hi = lo + days
        lo, hi = max(lo, _FIRST_DAY), min(hi, _LAST_DAY)
        if lo > hi:
            raise _refuse(self.field, "its range holds no date")
        return lo, hi

    def _prepare_date(self) -> Callable[[int], Any]:
        low, high = self._day_range(self._streams.as_of_day, _DEFAULT_DAYS)
        self._span = high - low + 1

        def render(day: int) -> str:
            return (_EPOCH + timedelta(days=day)).date().isoformat()

        if self._unique:
            return lambda i: render(low + i)
        return lambda i: render(low + self._draws.below(high - low + 1))

    def _prepare_timestamp(self) -> Callable[[int], Any]:
        digits = self.scalar.digits
        per_ms_num, per_ms_den = 10**digits, 1000
        rules = self.rules
        as_of = self._streams.as_of_day * _DAY_MS

        def ticks(ms: int, up: bool) -> int:
            value = ms * per_ms_num
            return -((-value) // per_ms_den) if up else value // per_ms_den

        first, last = ticks(_FIRST_DAY * _DAY_MS, True), ticks((_LAST_DAY + 1) * _DAY_MS, False) - 1
        window = ticks(_DEFAULT_TIMESTAMP_DAYS * _DAY_MS, False)
        lo = ticks(int(rules.low), True) if rules.low is not None else None
        hi = ticks(int(rules.high), False) if rules.high is not None else None
        if lo is not None and rules.low_strict:
            lo += 1
        if hi is not None and rules.high_strict:
            hi -= 1
        if lo is None and hi is None:
            hi = ticks(as_of, False) - 1
            lo = hi - window + 1
        elif lo is None:
            assert hi is not None
            lo = hi - window + 1
        elif hi is None:
            hi = lo + window - 1
        lo, hi = max(lo, first), min(hi, last)
        if lo > hi:
            raise _refuse(self.field, "its range holds no instant")
        self._span = hi - lo + 1
        unit = 10**digits
        suffix = "Z" if self.scalar.zoned else ""

        def render(t: int) -> str:
            seconds, fraction = divmod(t, unit)
            moment = (_EPOCH + timedelta(seconds=seconds)).replace(tzinfo=None).isoformat()
            if digits:
                moment += "." + str(fraction).rjust(digits, "0")
            return moment + suffix

        if self._unique:
            return lambda i: render(lo + i)
        return lambda i: render(lo + self._draws.below(hi - lo + 1))

    def _prepare_uuid(self) -> Callable[[int], Any]:
        self._span = 1 << 48
        unique = self._unique

        def make(i: int) -> str:
            value = (self._draws.word() << 64) | self._draws.word()
            if unique:
                value = (value & ~((1 << 48) - 1)) | i
            value = (value & ~(0xF << 76)) | (0x4 << 76)
            value = (value & ~(0x3 << 62)) | (0x2 << 62)
            text = f"{value:032x}"
            return f"{text[:8]}-{text[8:12]}-{text[12:16]}-{text[16:20]}-{text[20:]}"

        return make

    def _prepare_bytes(self) -> Callable[[int], Any]:
        self._span = 1 << 32
        unique = self._unique

        def make(i: int) -> str:
            size = 8 + self._draws.below(9)
            data = (self._draws.word().to_bytes(8, "big") + self._draws.word().to_bytes(8, "big"))[
                :size
            ]
            if unique:
                data = i.to_bytes(4, "big") + data
            return base64.b64encode(data).decode("ascii")

        return make

    # -- making -------------------------------------------------------------

    def _values(self, count: int, start: int) -> List[Any]:
        make = self._make_one
        return [make(start + i) for i in range(count)]

    def distinct_keys(self, size: int) -> List[Any]:
        """*size* different keys for one map: a key's own draws, then its position."""
        return [self._make_one(j) for j in range(size)]


def maker_for(field: Field, streams: Streams, rows: int) -> Maker:
    node: Node = field.node
    if isinstance(node, Scalar):
        return _ScalarMaker(field, streams, rows)
    if isinstance(node, Struct):
        return _StructMaker(field, node, streams, rows)
    if isinstance(node, Array):
        return _ArrayMaker(field, node, streams, rows)
    if isinstance(node, MapOf):
        return _MapMaker(field, node, streams, rows)
    return _EmptyMaker(field, node, streams)


def cells_of(field: Field) -> int:
    """The cells one row of *field* holds at most: a leaf is one, a collection at its largest."""
    node = field.node
    if isinstance(node, Struct):
        return max(sum(cells_of(m) for m in node.fields), 1)
    if isinstance(node, Array):
        return BOUNDS.collection_max * cells_of(node.element)
    if isinstance(node, MapOf):
        return BOUNDS.collection_max * (cells_of(node.key) + cells_of(node.value))
    return 1
