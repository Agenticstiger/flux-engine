# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A fit that moves one share of a list of shares moves the others with it, so the list keeps its total.

The kernel refuses a list of weights that does not sum to what it summed to (``FLX-5020`` for one that
must sum to 1) and never renormalises one, so a candidate that sets one element of ``levelWeights``,
``binWeights``, ``weights`` or a ``*WeightsGiven`` row and leaves the rest would be refused before it
is counted, or would change what the moved value means. :func:`rescaled` gives the edits that write the
elements the candidate did not move: each is scaled by the same factor, so their proportions stay what
the bundle declared and the list keeps the total it had before the move (1 for a list of shares, the
sum of its weights for a list of relative weights, which leaves an ``open`` weight beside the list
where it was).

The arithmetic is on exact rationals. A scaled element that does not terminate in decimal is rounded
to :data:`DIGITS` places and the rounding is given to the largest scaled element, so the written
spellings sum to the total exactly, not to within the kernel's tolerance. Only a list a candidate moved
is touched: any other list keeps its bytes, and so does a list that cannot be read as plain numbers
one to a line (an alias, a number written another way, a mapping).

This module imports the standard library and the calibration patch's reader.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Dict, List, Mapping, Sequence, Tuple

from flux_engine.calibrate.errors import FLX_7101
from flux_engine.calibrate.patch import Located, locate_items
from flux_engine.core.errors import FluxError
from flux_engine.seam.coverage import printable
from flux_stats.spelling import parse_exact, render_exact

__all__ = [
    "DIGITS",
    "ShareList",
    "is_share_pointer",
    "locate_share_lists",
    "rescaled",
    "rescaled_values",
]

#: The decimal places a rescaled share is written to when its exact value does not terminate sooner.
DIGITS = 18


def _given_row(tokens: Sequence[str]) -> bool:
    """Whether *tokens* run through a ``*WeightsGiven`` mapping: a level of it is a key, never a list's name."""
    return any(token.endswith("WeightsGiven") for token in tokens[:-2])


def is_share_pointer(tokens: Sequence[str]) -> bool:
    """Whether *tokens* name one element of a list of shares (``.../levelWeights/2``, ``.../binWeightsGiven/low/2``)."""
    if len(tokens) < 2 or not tokens[-1].isdecimal():
        return False
    if _given_row(tokens):
        return True
    return tokens[-2].endswith("Weights") or tokens[-2] == "weights"


@dataclass(frozen=True)
class ShareList:
    """A list of shares in a document's text: where it is, and where and how much each element is."""

    document: str
    tokens: Tuple[str, ...]
    items: Tuple[Tuple[Located, Fraction], ...]
    #: The register source of each element, in order, where the caller knows them (else empty).
    sources: Tuple[Any, ...] = ()

    def label(self) -> str:
        return f"{printable(self.document)} {printable('/' + '/'.join(self.tokens))}"


def _value(text: str, where: Located) -> Fraction:
    return parse_exact(text[where.start + len(where.quote) : where.end - len(where.quote)])


def locate_share_lists(
    text: str, document: str, moved: Sequence[Sequence[str]]
) -> Tuple[ShareList, ...]:
    """The lists of shares *moved* (the tokens of the elements a fit may move) belong to, once each."""
    lists: List[ShareList] = []
    seen: List[Tuple[str, ...]] = []
    for tokens in moved:
        if not is_share_pointer(tokens) or tuple(tokens[:-1]) in seen:
            continue
        seen.append(tuple(tokens[:-1]))
        try:
            found = locate_items(text, document, tokens[:-1])
            items = tuple((where, _value(text, where)) for where in found)
        except (FluxError, ValueError, ArithmeticError):
            continue  # not plain numbers one to a line: the list is left as it was
        lists.append(ShareList(document, tuple(tokens[:-1]), items))
    return tuple(lists)


def _decimal(value: Fraction) -> Fraction:
    """*value* rounded to :data:`DIGITS` decimal places (it is left alone when it already terminates)."""
    scale = 10**DIGITS
    return Fraction(round(value * scale), scale)


def rescaled(share_list: ShareList, moved: Mapping[int, Fraction]) -> List[Tuple[Located, str]]:
    """The edits that give the elements *moved* leaves alone the values that keep the list's total.

    Each is a place in the text and the value written there; see :func:`rescaled_values`.
    """
    return [
        (share_list.items[index][0], text)
        for index, text in rescaled_values(share_list, moved).items()
    ]


def rescaled_values(share_list: ShareList, moved: Mapping[int, Fraction]) -> Dict[int, str]:
    """The value text of each element *moved* leaves alone that must change for the list to keep its total.

    *moved* is each moved element's index and value. The others are scaled together so the moved
    values and theirs sum to what the whole list summed to before; an element whose value does not
    change is not written. ``FLX-7101`` when the moved shares are the whole total or more, when no
    other element is positive but the moved ones do not sum to the total, when a moved index is not
    in the list, or when a scaled value would be below 0.
    """
    items = share_list.items
    if any(index >= len(items) for index in moved):
        raise FluxError(FLX_7101, f"{share_list.label()} has no such element; nothing was written")
    if any(value < 0 for value in moved.values()):
        raise FluxError(
            FLX_7101, f"{share_list.label()}: a share cannot be negative; nothing was written"
        )
    others = [index for index in range(len(items)) if index not in moved]
    total = sum((value for _, value in items), Fraction(0))
    room = total - sum(moved.values(), Fraction(0))
    held = sum((items[index][1] for index in others), Fraction(0))
    if not others:
        if room != 0:
            raise FluxError(
                FLX_7101,
                f"{share_list.label()}: its shares sum to {render_exact(total - room)}, not the "
                f"{render_exact(total)} the list held, and no other element can take the "
                "difference; nothing was written",
            )
        return {}
    if held == 0 and room == 0:
        return {}
    if room <= 0 or held == 0:
        why = "the moved shares leave nothing for the others" if room <= 0 else "the others are 0"
        raise FluxError(
            FLX_7101,
            f"{share_list.label()}: {why}, so the list cannot keep its total again; "
            "nothing was written",
        )
    factor = room / held
    new = {index: _decimal(items[index][1] * factor) for index in others}
    largest = max(others, key=lambda index: (new[index], -index))
    new[largest] += room - sum(new.values(), Fraction(0))
    if any(value < 0 for value in new.values()):
        raise FluxError(
            FLX_7101,
            f"{share_list.label()}: rescaling the others would write a share below 0 (the "
            "rounding of the written spellings leaves one negative); nothing was written",
        )
    return {
        index: render_exact(value)
        for index, value in sorted(new.items())
        if value != items[index][1]
    }
