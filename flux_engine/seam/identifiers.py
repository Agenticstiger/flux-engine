# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Identifier columns that follow their contract's format: the ``identifiers`` key (ADR 0030).

FLUID lets a string column declare ``identifierFormat``, a list of alternatives, each a list of
literal ``prefixes`` and a ``mask`` in COBOL PICTURE style: ``9`` is a digit, ``A`` an upper-case
letter, ``X`` either, a backslash makes the next character literal, and every other character
stands for itself. A Simulation lists the columns the engine generates in their format under the
top-level ``identifiers`` key of its namespace:

.. code-block:: yaml

    extensions:
      com.agentics.flux/1:
        identifiers:
          towers:
            tower_id:
              shares: {"MSC99999": "0.6", "TWR99999": "0.4"}

**Patterns.** Each alternative expands to one pattern per prefix (:func:`patterns_of`). A pattern's
label is its prefix in mask syntax, then its mask, so ``MSC`` before ``99999`` is ``MSC99999`` and
``A1`` before ``999`` is ``\\A1999``. Two patterns that share a value are refused, as FLUID refuses
them, so a value has one pattern.

**Shares.** ``shares`` holds one exact decimal per label, adding up to one. A format with one
pattern may leave them out.

**The key is part of what decides a row**, so an emit's entry is bound into its ``H``
(:func:`bound_into_h`), and only when it is declared: a bundle that lists no column hashes as it
did. ``G`` leaves the member out, since no committed statistic depends on it. A column whose
contract declares a format and that the Simulation does not list generates as it did before the
key existed.

The mask syntax is FLUID's own (the data rules RFC, section 3). Prior art looked at on 2026-12-22:
IntXeger maps an integer to the string of a pattern at that index, which is what
:meth:`Pattern.text` does over the mask's mixed radix.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence, Tuple

from flux_engine.core.canonical import nfc
from flux_engine.core.errors import ErrorCode, FluxError
from flux_engine.seam.coverage import printable

__all__ = [
    "IDENTIFIERS_KEY",
    "IdentifierEntry",
    "Pattern",
    "bound_into_h",
    "declared_columns",
    "format_expression",
    "identifier_entries_of",
    "patterns_of",
    "read_identifiers_block",
]

#: The top-level key of the namespace that lists formatted columns, and the member ``H`` gains.
IDENTIFIERS_KEY = "identifiers"

#: The FLUID column key the formats are read from.
FORMAT_KEY = "identifierFormat"

_DIGITS = "0123456789"
_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
#: What each symbol of a mask stands for, in the order a value counts through it.
SYMBOLS: Mapping[str, str] = {"9": _DIGITS, "A": _LETTERS, "X": _DIGITS + _LETTERS}
_CLASSES: Mapping[str, str] = {"9": "[0-9]", "A": "[A-Z]", "X": "[0-9A-Z]"}

_PRINTABLE = re.compile(r"[ -~]*")
_SHARE = re.compile(r"(?:0|1)(?:\.[0-9]{1,30})?")
_ALTERNATIVE_KEYS = frozenset({"prefixes", "mask"})
#: The keys of a column's entry this version reads, and the ones it names as not generated yet.
_ENTRY_KEYS = frozenset({"shares"})
_LINKED_KEYS = frozenset({"prefixFrom", "prefixMap"})
#: The longest mask FLUID allows, and the longest prefix and the most patterns a format may have here.
_LONGEST_MASK = 64
_LONGEST_PREFIX = 256
_MOST_PATTERNS = 1024


@dataclass(frozen=True)
class Pattern:
    """One prefix and one mask of a format.

    ``symbols`` holds each character of a value in order: an alphabet of several characters for a
    mask symbol, and a one-character string for a literal, the prefix's included.
    """

    label: str
    symbols: Tuple[str, ...]

    @property
    def capacity(self) -> int:
        """How many values the pattern holds: ``10**d * 26**a * 36**x``."""
        held = 1
        for alphabet in self.symbols:
            held *= len(alphabet)
        return held

    def text(self, value: int) -> str:
        """The *value*-th identifier of the pattern: the mask in mixed radix, last symbol least significant."""
        if not 0 <= value < self.capacity:
            raise ValueError(f"{value} is not a value of {self.label!r}")
        written: List[str] = []
        for alphabet in reversed(self.symbols):
            value, digit = divmod(value, len(alphabet))
            written.append(alphabet[digit])
        return "".join(reversed(written))


@dataclass(frozen=True)
class IdentifierEntry:
    """A column the Simulation lists: its patterns, in the format's order, and each one's share."""

    column: str
    patterns: Tuple[Pattern, ...]
    shares: Tuple[Fraction, ...]


def _named(value: Any) -> str:
    """*value* as a refusal names it: quoted, escaped where it is not plain text, and cut."""
    return repr(str(value)[:60])


def _listed(labels: Sequence[str]) -> str:
    """The first ten *labels* as they are written, each between backquotes, with none escaped."""
    more = f" and {len(labels) - 10} more" if len(labels) > 10 else ""
    return ", ".join(f"`{printable(label)}`" for label in labels[:10]) + more


def _mask_symbols(mask: str, at: str, code: ErrorCode) -> Tuple[str, ...]:
    symbols: List[str] = []
    position = 0
    while position < len(mask):
        character = mask[position]
        if character == "\\":
            position += 1
            if position == len(mask):
                raise FluxError(code, f"{at}.mask ends in a backslash, which escapes nothing")
            symbols.append(mask[position])
        else:
            symbols.append(SYMBOLS.get(character, character))
        position += 1
    if all(len(alphabet) == 1 for alphabet in symbols):
        raise FluxError(code, f"{at}.mask {_named(mask)} holds no symbol (9, A or X)")
    return tuple(symbols)


def _escaped(prefix: str) -> str:
    """*prefix* in mask syntax: a backslash before each character a mask would read as its own."""
    return "".join("\\" + c if c in SYMBOLS or c == "\\" else c for c in prefix)


def _refuse_too_many(count: int, at: str, code: ErrorCode) -> None:
    if count > _MOST_PATTERNS:
        raise FluxError(code, f"{at} expands to more than {_MOST_PATTERNS} patterns")


def _alternative(raw: Any, at: str, code: ErrorCode) -> List[Pattern]:
    if not isinstance(raw, Mapping) or not set(raw) <= _ALTERNATIVE_KEYS:
        raise FluxError(code, f"{at} is a mapping of mask and, when it has any, prefixes")
    mask = raw.get("mask")
    if not isinstance(mask, str) or not 1 <= len(mask) <= _LONGEST_MASK:
        raise FluxError(code, f"{at}.mask is a string of 1 to {_LONGEST_MASK} characters")
    prefixes = raw.get("prefixes", [""])
    listed = isinstance(prefixes, Sequence) and not isinstance(prefixes, (str, bytes))
    if listed:  # by its length alone, before anything reads the list
        _refuse_too_many(len(prefixes), at, code)
    if (
        not listed
        or not prefixes
        or not all(isinstance(p, str) and len(p) <= _LONGEST_PREFIX for p in prefixes)
    ):
        raise FluxError(
            code, f"{at}.prefixes is a list of strings of at most {_LONGEST_PREFIX} characters"
        )
    if not all(_PRINTABLE.fullmatch(text) for text in (mask, *prefixes)):
        raise FluxError(code, f"{at} holds a character that is not printable ASCII")
    symbols = _mask_symbols(mask, at, code)
    return [Pattern(_escaped(prefix) + mask, (*prefix, *symbols)) for prefix in prefixes]


def _meeting(alphabets: Iterable[str]) -> Dict[str, int]:
    """Each alphabet of one place, with a bit for every pattern whose own has a character of it."""
    held: Dict[str, int] = {}
    for index, alphabet in enumerate(alphabets):
        held[alphabet] = held.get(alphabet, 0) | 1 << index
    found: Dict[str, int] = {}
    for alphabet in held:
        characters = frozenset(alphabet)
        found[alphabet] = sum(bits for o, bits in held.items() if not characters.isdisjoint(o))
    return found


def _refuse_overlap(patterns: Sequence[Pattern], at: str, code: ErrorCode) -> None:
    """Refuse two patterns that share a value: one length, and a common character at every place.

    The patterns that meet a pattern so far are the bits of one integer, which each place narrows,
    so the work follows the format's characters and not its pairs of patterns.
    """
    by_length: Dict[int, List[Pattern]] = {}
    for pattern in patterns:
        by_length.setdefault(len(pattern.symbols), []).append(pattern)
    for alike in by_length.values():
        places = [_meeting(place) for place in zip(*(p.symbols for p in alike), strict=True)]
        for index, pattern in enumerate(alike):
            earlier = (1 << index) - 1
            for alphabet, meeting in zip(pattern.symbols, places, strict=True):
                earlier &= meeting[alphabet]
                if not earlier:
                    break
            if earlier:
                other = alike[(earlier & -earlier).bit_length() - 1]
                raise FluxError(
                    code,
                    f"{at}: the patterns {_named(other.label)} and {_named(pattern.label)} share "
                    "a value, so a value's pattern is not known",
                )


def patterns_of(declared: Any, *, where: str, code: ErrorCode) -> Tuple[Pattern, ...]:
    """The patterns a column's ``identifierFormat`` expands to, in its order, or a refusal (*code*).

    Refused: a value that is not a non-empty list of ``{prefixes, mask}``, a character that is not
    printable ASCII, a mask with no symbol or a trailing backslash, more than 1 024 patterns, and
    two patterns that share a value.
    """
    if not isinstance(declared, Sequence) or isinstance(declared, (str, bytes)) or not declared:
        raise FluxError(code, f"{where} is a non-empty list of alternatives")
    found: List[Pattern] = []
    for index, raw in enumerate(declared):
        found.extend(_alternative(raw, f"{where}[{index}]", code))
        _refuse_too_many(len(found), where, code)
    _refuse_overlap(found, where, code)
    return tuple(found)


def format_expression(patterns: Sequence[Pattern]) -> "re.Pattern[str]":
    """The expression a value of the format matches whole (``fullmatch``).

    An alternation of fixed-length sequences: each place is an escaped literal or one ASCII class,
    with no repetition, so a match reads a value once per pattern at most and never backtracks
    inside one.
    """
    classes = {alphabet: _CLASSES[symbol] for symbol, alphabet in SYMBOLS.items()}
    return re.compile(
        "|".join(
            "".join(classes.get(alphabet) or re.escape(alphabet) for alphabet in pattern.symbols)
            for pattern in patterns
        )
    )


def _share(value: Any, at: str, code: ErrorCode) -> Fraction:
    text = str(value) if isinstance(value, int) and not isinstance(value, bool) else value
    if not isinstance(text, str) or not _SHARE.fullmatch(text) or Fraction(text) > 1:
        raise FluxError(
            code, f'{at} is an exact decimal from 0 to 1 written as a string, such as "0.25"'
        )
    return Fraction(text)


def _share_text(share: Fraction) -> str:
    """*share* as the shortest decimal that is exactly it; a share has at most 30 places."""
    whole, places = divmod(share.numerator * 10**30 // share.denominator, 10**30)
    return f"{whole}.{places:030d}".rstrip("0").rstrip(".")


def _shares(
    raw: Any, patterns: Sequence[Pattern], at: str, code: ErrorCode
) -> Tuple[Fraction, ...]:
    labels = [pattern.label for pattern in patterns]
    if raw is None:
        if len(patterns) == 1:
            return (Fraction(1),)
        raise FluxError(
            code, f"{at} is missing: the format has {len(patterns)} patterns, each with a share"
        )
    if not isinstance(raw, Mapping):
        raise FluxError(code, f"{at} is a mapping of pattern labels to shares")
    unquoted = [key for key in raw if not isinstance(key, str)]
    if unquoted:
        raise FluxError(
            code, f"{at} names {_named(unquoted[0])} without quotes, so it is no text; quote it"
        )
    unknown = sorted(key for key in raw if key not in labels)
    if unknown:
        raise FluxError(
            code,
            f"{at} names {_named(unknown[0])}, which is no pattern of the column's format; its "
            f"labels are {_listed(labels)} (a backslash stands before each 9, A, X and backslash "
            "of a prefix)",
        )
    missing = [label for label in labels if label not in raw]
    if missing:
        raise FluxError(code, f"{at} gives {_named(missing[0])} no share")
    shares = tuple(_share(raw[label], f"{at}[{_named(label)}]", code) for label in labels)
    if sum(shares) != 1:
        raise FluxError(code, f"{at} do not add up to exactly 1")
    return shares


def _entry(column: str, raw: Any, declared: Any, at: str, code: ErrorCode) -> IdentifierEntry:
    if not isinstance(raw, Mapping):
        raise FluxError(code, f"{at} is a mapping that may hold shares")
    linked = sorted(str(key) for key in raw if key in _LINKED_KEYS)
    if linked:
        raise FluxError(
            code, f"{at} declares {linked[0]}, which this version of the engine does not generate"
        )
    unknown = sorted(str(key) for key in raw if key not in _ENTRY_KEYS)
    if unknown:
        raise FluxError(code, f"{at} declares {_named(unknown[0])}; an entry carries shares")
    if declared is None:
        raise FluxError(code, f"{at} is listed, and the contract's column declares no {FORMAT_KEY}")
    patterns = patterns_of(declared, where=f"{at}: the contract's {FORMAT_KEY}", code=code)
    return IdentifierEntry(
        column, patterns, _shares(raw.get("shares"), patterns, f"{at}.shares", code)
    )


def read_identifiers_block(
    block: Any, *, emits: FrozenSet[str], where: str, code: ErrorCode
) -> Dict[str, Dict[str, Any]]:
    """An ``identifiers`` block as ``{exposeId: {column: entry}}`` in NFC, or a refusal (*code*).

    The shape alone: what an entry holds is read against the contract's column
    (:func:`identifier_entries_of`). Refused here: a block, an emit or an entry that is not a
    mapping, an emit the Simulation does not emit, and two spellings of one name.
    """
    if not isinstance(block, Mapping):
        raise FluxError(code, f"{where} is a mapping of exposeIds to their formatted columns")
    found: Dict[str, Dict[str, Any]] = {}
    for emit, listed in block.items():
        name = nfc(str(emit))
        at = f"{where}[{_named(name)}]"
        if name not in emits:
            raise FluxError(code, f"{at} names an expose this Simulation does not emit")
        if name in found:
            raise FluxError(code, f"{at} is listed twice")
        if not isinstance(listed, Mapping) or not listed:
            raise FluxError(code, f"{at} is a mapping of one column or more to their entries")
        columns: Dict[str, Any] = {}
        for column, raw in listed.items():
            held = nfc(str(column))
            if held in columns:
                raise FluxError(code, f"{at} lists the column {_named(held)} twice")
            if not isinstance(raw, Mapping):
                raise FluxError(code, f"{at}[{_named(held)}] is a mapping that may hold shares")
            columns[held] = raw
        found[name] = columns
    return found


def declared_columns(expose: Mapping[str, Any]) -> Dict[str, Mapping[str, Any]]:
    """Each column a contract's *expose* declares, by its name in NFC."""
    contract = expose.get("contract")
    schema = contract.get("schema") if isinstance(contract, Mapping) else None
    return {
        nfc(str(column.get("name"))): column
        for column in (schema if isinstance(schema, Sequence) else ())
        if isinstance(column, Mapping)
    }


def identifier_entries_of(
    listed: Optional[Mapping[str, Any]],
    expose: Mapping[str, Any],
    *,
    where: str,
    code: ErrorCode,
) -> Tuple[IdentifierEntry, ...]:
    """The entries of one emit's member *listed*, read against its contract's *expose*, by column.

    Refused: a column the expose does not declare or that declares no format, a format
    :func:`patterns_of` refuses, a label that is no pattern of it, a pattern with no share, shares
    that do not add up to one, and ``prefixFrom`` and ``prefixMap``, which are not generated yet.
    """
    if not listed:
        return ()
    declared = declared_columns(expose)
    found: List[IdentifierEntry] = []
    for column in sorted(listed):
        at = f"{where}[{_named(column)}]"
        if column not in declared:
            raise FluxError(code, f"{at} is no column of the expose")
        found.append(_entry(column, listed[column], declared[column].get(FORMAT_KEY), at, code))
    return tuple(found)


def bound_into_h(entries: Sequence[IdentifierEntry]) -> Optional[Dict[str, Any]]:
    """The member an emit's entry for ``H`` gains, or ``None`` when it lists no column.

    Each share is written without trailing zeros, so ``0.5`` and ``0.50`` are one declaration, and
    a share left out is the one it stands for. :func:`identifier_entries_of` reads the member back.
    """
    if not entries:
        return None
    return {
        entry.column: {
            "shares": {
                pattern.label: _share_text(share)
                for pattern, share in zip(entry.patterns, entry.shares, strict=True)
            }
        }
        for entry in entries
    }
