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
its minimum. The longest match is computed before any value is made and is bounded.

Prior art: the shape is the usual one of a regex-to-strings generator (Python's own
``sre_parse`` tree, exrex, Hypothesis's ``from_regex``), reduced to what can be generated
without backtracking, and drawn from the engine's own streams so the bytes reproduce.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, List, Tuple, Union

from flux_engine.core.errors import FluxError
from flux_engine.sample.bounds import BOUNDS
from flux_engine.sample.errors import FLX_3413

__all__ = ["Pattern", "compile_pattern"]

_PRINTABLE = tuple(chr(c) for c in range(0x20, 0x7F))
_DIGITS = tuple("0123456789")
_WORD = tuple("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_")
_SPACE = (" ",)
_DOT = tuple("abcdefghijklmnopqrstuvwxyz0123456789")
_OPEN_EXTRA = 8
_MAX_REPEAT = 1000


@dataclass(frozen=True)
class _Chars:
    choices: Tuple[str, ...]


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


_Node = Union[_Chars, _Seq, _Alt, _Repeat]


def _class_escape(char: str) -> Tuple[str, ...]:
    if char == "d":
        return _DIGITS
    if char == "w":
        return _WORD
    if char == "s":
        return _SPACE
    if char in "DWS":
        excluded = set(_class_escape(char.lower()))
        return tuple(c for c in _PRINTABLE if c not in excluded)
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
                if self.peek() not in ("", "|", ")"):
                    raise self.refuse("holds $ before its end")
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
            return _Chars(_DOT)
        if char == "\\":
            return self.escape(in_class=False)
        if char in "*+?{":
            raise self.refuse("repeats nothing")
        if char in "^":
            raise self.refuse("holds ^ after its start")
        return _Chars((char,))

    def escape(self, *, in_class: bool) -> _Chars:
        char = self.take()
        if not char:
            raise self.refuse("ends in a backslash")
        group = _class_escape(char)
        if group:
            return _Chars(group)
        if char.isalnum():
            raise self.refuse(f"holds the escape \\{char}, outside the subset")
        return _Chars((char,))

    def char_class(self) -> _Chars:
        negate = self.peek() == "^"
        if negate:
            self.take()
        members: List[str] = []
        first = True
        while True:
            char = self.take()
            if not char:
                raise self.refuse("leaves a class open")
            if char == "]" and not first:
                break
            first = False
            if char == "\\":
                members.extend(self.escape(in_class=True).choices)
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
                if ord(end) - ord(char) > 0xFFFF:
                    raise self.refuse("holds a range outside the subset")
                members.extend(chr(c) for c in range(ord(char), ord(end) + 1))
                continue
            members.append(char)
        chosen = sorted(set(members))
        if negate:
            excluded = set(chosen)
            chosen = [c for c in _PRINTABLE if c not in excluded]
        if not chosen:
            raise self.refuse("holds a class no character is in")
        return _Chars(tuple(chosen))

    def number(self) -> int:
        digits = ""
        while self.peek().isdigit():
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


def _count(node: _Node, cap: int) -> int:
    """How many distinct strings *node* can make, at most *cap* (an upper bound when it repeats)."""
    if isinstance(node, _Chars):
        return min(len(node.choices), cap)
    if isinstance(node, _Seq):
        total = 1
        for item in node.items:
            total = min(total * _count(item, cap), cap)
        return total
    if isinstance(node, _Alt):
        return min(sum(_count(item, cap) for item in node.options), cap)
    inner = _count(node.node, cap)
    if inner <= 1:
        return 1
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

    def distinct_at_most(self, cap: int) -> int:
        """How many different values the pattern can make, at most *cap*."""
        return _count(self.node, cap)

    def make(self, below: Callable[[int], int]) -> str:
        """One matching text, each choice drawn as ``below(n)``, an integer in ``[0, n)``."""
        out: List[str] = []
        _make(self.node, below, out)
        return "".join(out)


def _make(node: _Node, below: Callable[[int], int], out: List[str]) -> None:
    if isinstance(node, _Chars):
        out.append(
            node.choices[below(len(node.choices))] if len(node.choices) > 1 else node.choices[0]
        )
    elif isinstance(node, _Seq):
        for item in node.items:
            _make(item, below, out)
    elif isinstance(node, _Alt):
        _make(node.options[below(len(node.options))], below, out)
    else:
        times = node.low + (below(node.high - node.low + 1) if node.high > node.low else 0)
        for _ in range(times):
            _make(node.node, below, out)


def compile_pattern(text: str, where: str) -> Pattern:
    """Read *text*, refusing (``FLX-3413``, naming *where*) anything outside the subset."""
    if len(text) > BOUNDS.max_pattern_length:
        raise FluxError(
            FLX_3413, f"{where}: its regex is longer than {BOUNDS.max_pattern_length} characters"
        )
    body = text[1:] if text.startswith("^") else text
    parser = _Parser(body, where)
    node = parser.alternation(0)
    if parser.at != len(body):
        raise FluxError(FLX_3413, f"{where}: regex {text!r} closes a group it never opened")
    low, high = _lengths(node)
    if high > BOUNDS.max_pattern_length:
        raise FluxError(
            FLX_3413,
            f"{where}: regex {text!r} matches up to {high} characters, above the "
            f"{BOUNDS.max_pattern_length} a sample makes",
        )
    return Pattern(text=text, node=node, min_length=low, max_length=high)
