# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The regex subset a sample honours, as a small syntax tree that makes matching text.

A ``regex`` rule is read into a tree of literals, classes, sequences, alternatives and bounded
repeats, and a value is made by walking it with integer draws. Anything outside the subset is
refused by name (``FLX-3413``) rather than approximated, so a sampled value always matches the
rule. The subset: literals and escaped literals, ``.``, classes (``[a-z0-9_]``, ``[^,]``),
``\\d``, ``\\w``, ``\\s`` (and their capitals), groups (``(...)``, ``(?:...)``), ``|``, the
quantifiers ``?``, ``*``, ``+``, ``{m}``, ``{m,}`` and ``{m,n}`` (a lazy ``?`` after one is read
as the quantifier), and ``^`` and ``$`` at the ends. An open repeat is capped at eight more than
its minimum. A quantifier's count is ASCII digits. The longest match and the steps one value
costs (nested repeats multiply, even of an empty group) are computed before any value is made,
and each is bounded. A class never makes a surrogate, so every value is text.

Prior art: the shape is the usual one of a regex-to-strings generator (Python's own
``sre_parse`` tree, exrex, Hypothesis's ``from_regex``), reduced to what can be generated
without backtracking, and drawn from the engine's own streams so the bytes reproduce.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import Callable, Iterable, List, Tuple, Union

from flux_engine.core.errors import FluxError
from flux_engine.sample.bounds import BOUNDS
from flux_engine.sample.errors import FLX_3413, FLX_3420

__all__ = ["Pattern", "compile_pattern"]

_Range = Tuple[int, int]

_PRINTABLE: Tuple[_Range, ...] = ((0x20, 0x7E),)
_DIGITS: Tuple[_Range, ...] = ((0x30, 0x39),)
_WORD: Tuple[_Range, ...] = ((0x41, 0x5A), (0x61, 0x7A), (0x30, 0x39), (0x5F, 0x5F))
_SPACE: Tuple[_Range, ...] = ((0x20, 0x20),)
_DOT: Tuple[_Range, ...] = ((0x61, 0x7A), (0x30, 0x39))
_SURROGATES: _Range = (0xD800, 0xDFFF)
_ASCII_DIGITS = frozenset("0123456789")
_OPEN_EXTRA = 8
_MAX_REPEAT = 1000


@dataclass(frozen=True)
class _Chars:
    """A set of characters as inclusive code-point ranges, drawn by position in that order.

    A class is held as its ranges, never as its characters, so ``[ -\uffff]`` costs two
    ranges and not 65,000 strings.
    """

    ranges: Tuple[_Range, ...]
    size: int

    def char(self, index: int) -> str:
        for low, high in self.ranges:
            width = high - low + 1
            if index < width:
                return chr(low + index)
            index -= width
        raise IndexError(index)  # pragma: no cover - index is always below size


def _chars(ranges: Iterable[_Range]) -> _Chars:
    held = tuple(ranges)
    return _Chars(held, sum(high - low + 1 for low, high in held))


def _merged(ranges: Iterable[_Range]) -> List[_Range]:
    """*ranges* sorted and merged, with the surrogate block taken out: no value holds one."""
    out: List[_Range] = []
    for low, high in sorted(ranges):
        if out and low <= out[-1][1] + 1:
            out[-1] = (out[-1][0], max(out[-1][1], high))
        else:
            out.append((low, high))
    kept: List[_Range] = []
    for low, high in out:
        if low < _SURROGATES[0]:
            kept.append((low, min(high, _SURROGATES[0] - 1)))
        if high > _SURROGATES[1]:
            kept.append((max(low, _SURROGATES[1] + 1), high))
    return kept


def _complement(ranges: Iterable[_Range], within: Tuple[_Range, ...]) -> List[_Range]:
    """The code points of *within* that no range of *ranges* holds."""
    out: List[_Range] = []
    excluded = _merged(ranges)
    for low, high in within:
        at = low
        for e_low, e_high in excluded:
            if e_high < at or e_low > high:
                continue
            if e_low > at:
                out.append((at, e_low - 1))
            at = max(at, e_high + 1)
        if at <= high:
            out.append((at, high))
    return out


@dataclass(frozen=True)
class _End:
    """``$``: the text ends here. It makes nothing; nothing may be made after it."""


@dataclass(frozen=True)
class _Seq:
    items: Tuple["_Node", ...]


@dataclass(frozen=True)
class _Alt:
    options: Tuple["_Node", ...]


@dataclass(frozen=True)
class _Repeat:
    node: "_Node"
    low: int
    high: int


_Node = Union[_Chars, _End, _Seq, _Alt, _Repeat]


def _class_escape(char: str) -> Tuple[_Range, ...]:
    if char == "d":
        return _DIGITS
    if char == "w":
        return _WORD
    if char == "s":
        return _SPACE
    if char in "DWS":
        return tuple(_complement(_class_escape(char.lower()), _PRINTABLE))
    return ()


class _Parser:
    def __init__(self, text: str, where: str) -> None:
        self.text = text
        self.at = 0
        self.where = where

    def refuse(self, why: str) -> FluxError:
        return FluxError(FLX_3413, f"{self.where}: regex {self.text!r} {why}")

    def peek(self) -> str:
        return self.text[self.at] if self.at < len(self.text) else ""

    def take(self) -> str:
        char = self.peek()
        self.at += 1
        return char

    def alternation(self, depth: int) -> _Node:
        if depth > BOUNDS.max_type_depth:
            raise self.refuse("nests too deeply")
        options = [self.sequence(depth)]
        while self.peek() == "|":
            self.take()
            options.append(self.sequence(depth))
        return options[0] if len(options) == 1 else _Alt(tuple(options))

    def sequence(self, depth: int) -> _Node:
        items: List[_Node] = []
        while self.peek() not in ("", "|", ")"):
            if self.peek() == "$":
                self.take()
                if self.peek() in ("?", "*", "+", "{"):
                    raise self.refuse("repeats $")
                items.append(_End())
                continue
            atom = self.atom(depth)
            items.append(self.quantified(atom))
        return items[0] if len(items) == 1 else _Seq(tuple(items))

    def atom(self, depth: int) -> _Node:
        char = self.take()
        if char == "(":
            if self.peek() == "?":
                self.take()
                if self.take() != ":":
                    raise self.refuse("holds a group form outside the subset")
            node = self.alternation(depth + 1)
            if self.take() != ")":
                raise self.refuse("leaves a group open")
            return node
        if char == "[":
            return self.char_class()
        if char == ".":
            return _chars(_DOT)
        if char == "\\":
            return self.escape(in_class=False)
        if char in "*+?{":
            raise self.refuse("repeats nothing")
        if char in "^":
            raise self.refuse("holds ^ after its start")
        return _chars(((ord(char), ord(char)),))

    def escape(self, *, in_class: bool) -> _Chars:
        char = self.take()
        if not char:
            raise self.refuse("ends in a backslash")
        group = _class_escape(char)
        if group:
            return _chars(group)
        if char.isalnum():
            raise self.refuse(f"holds the escape \\{char}, outside the subset")
        return _chars(((ord(char), ord(char)),))

    def char_class(self) -> _Chars:
        negate = self.peek() == "^"
        if negate:
            self.take()
        members: List[_Range] = []
        first = True
        while True:
            char = self.take()
            if not char:
                raise self.refuse("leaves a class open")
            if char == "]" and not first:
                break
            first = False
            if char == "\\":
                members.extend(self.escape(in_class=True).ranges)
                continue
            if char == "[":
                raise self.refuse("holds a class form outside the subset")
            if (
                self.peek() == "-"
                and self.at + 1 < len(self.text)
                and self.text[self.at + 1] != "]"
            ):
                self.take()
                end = self.take()
                if end == "\\":
                    raise self.refuse("holds an escape as a range end")
                if ord(end) < ord(char):
                    raise self.refuse("holds a range whose end is before its start")
                members.append((ord(char), ord(end)))
                continue
            members.append((ord(char), ord(char)))
        chosen = _complement(members, _PRINTABLE) if negate else _merged(members)
        if not chosen:
            raise self.refuse("holds a class no character of text is in")
        return _chars(chosen)

    def number(self) -> int:
        digits = ""
        while self.peek() != "" and self.peek() in _ASCII_DIGITS:
            digits += self.take()
            if len(digits) > 4:
                raise self.refuse("repeats more than the subset allows")
        if not digits:
            raise self.refuse("holds a quantifier it cannot read")
        return int(digits)

    def quantified(self, atom: _Node) -> _Node:
        char = self.peek()
        if char not in ("?", "*", "+", "{"):
            return atom
        self.take()
        if char == "?":
            low, high = 0, 1
        elif char == "*":
            low, high = 0, _OPEN_EXTRA
        elif char == "+":
            low, high = 1, 1 + _OPEN_EXTRA
        else:
            low = self.number()
            high = low
            if self.peek() == ",":
                self.take()
                high = low + _OPEN_EXTRA if self.peek() == "}" else self.number()
            if self.take() != "}":
                raise self.refuse("holds a quantifier it cannot read")
            if high < low or high > _MAX_REPEAT:
                raise self.refuse("holds a quantifier outside the subset")
        if self.peek() == "?":
            self.take()
        if self.peek() in ("?", "*", "+", "{"):
            raise self.refuse("repeats a repeat")
        return _Repeat(atom, low, high)


def _lengths(node: _Node) -> Tuple[int, int]:
    if isinstance(node, _End):
        return 0, 0
    if isinstance(node, _Chars):
        return 1, 1
    if isinstance(node, _Seq):
        spans = [_lengths(item) for item in node.items]
        return sum(s[0] for s in spans), sum(s[1] for s in spans)
    if isinstance(node, _Alt):
        spans = [_lengths(item) for item in node.options]
        return min(s[0] for s in spans), max(s[1] for s in spans)
    low, high = _lengths(node.node)
    return low * node.low, high * node.high


def _range_bytes(low: int, high: int) -> int:
    """The most bytes a character of ``[low, high]`` takes in JSON text, in either form a
    sample writes: six for an escaped control, two for an escaped quote or backslash, one for
    other ASCII, and the escape's length past ASCII, which is never shorter than UTF-8."""
    if low < 0x20:
        return 6
    # Past ASCII, the escaped form (``\\uXXXX``, a surrogate pair past the BMP) is the longer.
    most = 1 if high < 0x80 else 6 if high < 0x10000 else 12
    if any(low <= code <= high for code in (0x22, 0x5C)):
        most = max(most, 2)
    return most


def _most_bytes(node: _Node) -> int:
    """The most bytes one value of *node* takes in JSON text, quotes left out."""
    if isinstance(node, _End):
        return 0
    if isinstance(node, _Chars):
        return max(_range_bytes(low, high) for low, high in node.ranges)
    if isinstance(node, _Seq):
        return sum(_most_bytes(item) for item in node.items)
    if isinstance(node, _Alt):
        return max(_most_bytes(item) for item in node.options)
    return node.high * _most_bytes(node.node)


def _steps(node: _Node) -> int:
    """The most nodes one value visits: what making it costs, whatever its length."""
    if isinstance(node, (_Chars, _End)):
        return 1
    if isinstance(node, _Seq):
        return 1 + sum(_steps(item) for item in node.items)
    if isinstance(node, _Alt):
        return 1 + max(_steps(item) for item in node.options)
    return 1 + node.high * _steps(node.node)


def _count(node: _Node, cap: int) -> int:
    """How many distinct strings *node* can make, at most *cap*: an upper bound, exact for a
    repeat of one string and for alternatives that are the same node."""
    if isinstance(node, _End):
        return 1
    if isinstance(node, _Chars):
        return min(node.size, cap)
    if isinstance(node, _Seq):
        total = 1
        for item in node.items:
            total = min(total * _count(item, cap), cap)
        return total
    if isinstance(node, _Alt):
        return min(sum(_count(item, cap) for item in dict.fromkeys(node.options)), cap)
    inner = _count(node.node, cap)
    if inner <= 1:
        # One string, repeated: each count of repeats is a different string unless it is empty.
        return 1 if _lengths(node.node)[1] == 0 else min(node.high - node.low + 1, cap)
    total = 0
    power = 1
    for times in range(node.high + 1):
        if times >= node.low:
            total = min(total + power, cap)
        if total >= cap:
            break
        power = min(power * inner, cap)
    return total


@dataclass(frozen=True)
class Pattern:
    """A compiled ``regex`` rule: its text, its length span, and a maker of matching text."""

    text: str
    node: _Node
    min_length: int
    max_length: int
    #: The most bytes one value takes in JSON text, quotes left out.
    most_bytes: int
    #: The most steps making one value takes.
    steps: int

    def distinct_at_most(self, cap: int) -> int:
        """How many different values the pattern can make, at most *cap*."""
        return _count(self.node, cap)

    def make(self, below: Callable[[int], int]) -> str:
        """One matching text, each choice drawn as ``below(n)``, an integer in ``[0, n)``."""
        out: List[str] = []
        _make(self.node, below, out)
        return "".join(out)


def _make(node: _Node, below: Callable[[int], int], out: List[str]) -> None:
    if isinstance(node, _End):
        return
    if isinstance(node, _Chars):
        out.append(node.char(below(node.size)) if node.size > 1 else node.char(0))
    elif isinstance(node, _Seq):
        for item in node.items:
            _make(item, below, out)
    elif isinstance(node, _Alt):
        _make(node.options[below(len(node.options))], below, out)
    else:
        times = node.low + (below(node.high - node.low + 1) if node.high > node.low else 0)
        for _ in range(times):
            _make(node.node, below, out)


def _ends_last(node: _Node, after: int, where: str, text: str) -> None:
    """Refuse an ``$`` that text could follow: *after* is the most characters that can still
    be made after *node* in a value. ``(a$|b)`` keeps it, ``(a$)b`` and ``(a$)*`` do not."""
    if isinstance(node, _End):
        if after:
            raise FluxError(FLX_3413, f"{where}: regex {text!r} holds $ before its end")
    elif isinstance(node, _Seq):
        tail = after
        for item in reversed(node.items):
            _ends_last(item, tail, where, text)
            tail += _lengths(item)[1]
    elif isinstance(node, _Alt):
        for option in node.options:
            _ends_last(option, after, where, text)
    elif isinstance(node, _Repeat):
        more = (node.high - 1) * _lengths(node.node)[1] if node.high > 1 else 0
        if node.high > 1 and _has_end(node.node):
            more = max(more, 1)
        _ends_last(node.node, after + more, where, text)


def _has_end(node: _Node) -> bool:
    if isinstance(node, _End):
        return True
    if isinstance(node, _Seq):
        return any(_has_end(item) for item in node.items)
    if isinstance(node, _Alt):
        return any(_has_end(option) for option in node.options)
    if isinstance(node, _Repeat):
        return _has_end(node.node)
    return False


def compile_pattern(text: str, where: str) -> Pattern:
    """Read *text*, refusing (``FLX-3413``, naming *where*) anything outside the subset, and
    (``FLX-3420``) a pattern whose one value costs more steps than the published bound."""
    if len(text) > BOUNDS.max_pattern_length:
        raise FluxError(
            FLX_3413, f"{where}: its regex is longer than {BOUNDS.max_pattern_length} characters"
        )
    if not unicodedata.is_normalized("NFC", text):
        raise FluxError(
            FLX_3413, f"{where}: its regex is not NFC text, so it matches text no value is"
        )
    body = text[1:] if text.startswith("^") else text
    parser = _Parser(body, where)
    node = parser.alternation(0)
    if parser.at != len(body):
        raise FluxError(FLX_3413, f"{where}: regex {text!r} closes a group it never opened")
    _ends_last(node, 0, where, text)
    steps = _steps(node)
    if steps > BOUNDS.max_pattern_steps:
        raise FluxError(
            FLX_3420,
            f"{where}: regex {text!r} takes up to {steps} steps to make one value, above the "
            f"{BOUNDS.max_pattern_steps} a sample spends",
        )
    low, high = _lengths(node)
    if high > BOUNDS.max_pattern_length:
        raise FluxError(
            FLX_3413,
            f"{where}: regex {text!r} matches up to {high} characters, above the "
            f"{BOUNDS.max_pattern_length} a sample makes",
        )
    return Pattern(
        text=text,
        node=node,
        min_length=low,
        max_length=high,
        most_bytes=_most_bytes(node),
        steps=steps,
    )
