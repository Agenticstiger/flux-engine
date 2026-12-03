# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A fit that moves one share of a list of shares moves the others with it, so the list still sums to 1.

The kernel refuses a list of weights that does not sum to 1 (``FLX-5020``) and never renormalises one,
so a candidate that sets one element of ``levelWeights``, ``binWeights`` or ``weights`` and leaves the
rest would be refused before it is counted. :func:`rescaled` gives the edits that write the elements
the candidate did not move: each is scaled by the same factor, so their proportions stay what the
bundle declared and the list sums to exactly 1.

The arithmetic is on exact rationals. A scaled element that does not terminate in decimal is rounded
to :data:`DIGITS` places and the rounding is given to the largest scaled element, so the written
spellings sum to 1 exactly, not to within the kernel's tolerance. Only a list a candidate moved is
touched: any other list keeps its bytes.

This module imports the standard library and the calibration patch's reader.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Dict, List, Mapping, Sequence, Tuple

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


def is_share_pointer(tokens: Sequence[str]) -> bool:
    """Whether *tokens* name one element of a list of shares (``.../levelWeights/2``)."""
    return (
        len(tokens) >= 2
        and tokens[-1].isdecimal()
        and (tokens[-2].endswith("Weights") or tokens[-2] == "weights")
    )


@dataclass(frozen=True)
class ShareList:
    """A list of shares in a document's text: where it is, and where and how much each element is."""

    document: str
    tokens: Tuple[str, ...]
    items: Tuple[Tuple[Located, Fraction], ...]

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
        found = locate_items(text, document, tokens[:-1])
        lists.append(
            ShareList(
                document,
                tuple(tokens[:-1]),
                tuple((where, _value(text, where)) for where in found),
            )
        )
    return tuple(lists)


def _decimal(value: Fraction) -> Fraction:
    """*value* rounded to :data:`DIGITS` decimal places (it is left alone when it already terminates)."""
    scale = 10**DIGITS
    return Fraction(round(value * scale), scale)


def rescaled(share_list: ShareList, moved: Mapping[int, Fraction]) -> List[Tuple[Located, str]]:
    """The edits that give the elements *moved* leaves alone the values that make the list sum to 1.

    Each is a place in the text and the value written there; see :func:`rescaled_values`.
    """
    return [
        (share_list.items[index][0], text)
        for index, text in rescaled_values(share_list, moved).items()
    ]


def rescaled_values(share_list: ShareList, moved: Mapping[int, Fraction]) -> Dict[int, str]:
    """The value text of each element *moved* leaves alone that must change for the list to sum to 1.

    *moved* is each moved element's index and value. The others are scaled together so the moved
    values and theirs sum to 1; an element whose value does not change is not written. ``FLX-7101``
    when the moved shares are 1 or more together, when no other element is positive but the moved
    ones do not sum to 1, or when a moved index is not in the list.
    """
    items = share_list.items
    if any(index >= len(items) for index in moved):
        raise FluxError(FLX_7101, f"{share_list.label()} has no such element; nothing was written")
    if any(value < 0 for value in moved.values()):
        raise FluxError(
            FLX_7101, f"{share_list.label()}: a share cannot be negative; nothing was written"
        )
    others = [index for index in range(len(items)) if index not in moved]
    room = 1 - sum(moved.values(), Fraction(0))
    held = sum((items[index][1] for index in others), Fraction(0))
    if not others:
        if room != 0:
            raise FluxError(
                FLX_7101,
                f"{share_list.label()}: its shares sum to {render_exact(1 - room)} and no other "
                "element can take the difference; nothing was written",
            )
        return {}
    if room <= 0 or held == 0:
        why = "the moved shares leave nothing for the others" if room <= 0 else "the others are 0"
        raise FluxError(
            FLX_7101,
            f"{share_list.label()}: {why}, so the list cannot sum to 1 again; nothing was written",
        )
    factor = room / held
    new = {index: _decimal(items[index][1] * factor) for index in others}
    largest = max(others, key=lambda index: (new[index], -index))
    new[largest] += room - sum(new.values(), Fraction(0))
    return {
        index: render_exact(value)
        for index, value in sorted(new.items())
        if value != items[index][1]
    }
