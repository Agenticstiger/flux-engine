# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The random source a text cell serves Faker from (ADR 0030 section 6, KERNEL-SPEC-2 section 6.5).

Python promises that ``random()`` alone repeats across its versions. :class:`TextRandom` is a
``random.Random`` whose every method reads the cell's own counter stream instead of the Mersenne
Twister, one position for each value drawn, so a cell depends on its row, on Faker's code and data,
and on nothing of the interpreter's ``random``. A method without a meaning here raises
:class:`TextRefused`, a method a newer Python adds included.
"""

from __future__ import annotations

import random
from bisect import bisect_right
from fractions import Fraction
from functools import lru_cache
from itertools import accumulate, pairwise
from typing import Any, Callable, List, Optional, Sequence, Tuple

from flux_engine.core.kernel2 import CounterStream, Key

__all__ = ["MOST_DRAWS", "TextRandom", "TextRefused"]

#: The most positions one cell may take.
MOST_DRAWS = 4096

#: The most bits one draw gives: a block is four words of 64.
_BLOCK_BITS = 256


class TextRefused(Exception):
    """A call the cell's stream gives no value to, which refuses the cell."""


@lru_cache(maxsize=1024)
def _thresholds(weights: Tuple[Any, ...], summed: bool) -> Tuple[int, ...]:
    """For each element, how many values of ``uniform53`` fall before its end.

    A weight is the exact rational its binary64 is, and the running sums are exact, so element ``i``
    is the first whose sum exceeds ``u * total / 2**53``: the first whose threshold exceeds ``u``.
    """
    try:
        exact = [Fraction(weight) for weight in weights]
    except (TypeError, ValueError, OverflowError) as error:
        raise TextRefused("choices was given a weight that is no number") from error
    sums = exact if summed else list(accumulate(exact))
    if not sums or sums[-1] <= 0 or any(b < a for a, b in pairwise([Fraction(0), *sums])):
        raise TextRefused("choices was given weights that no element can be drawn by")
    return tuple(-(-(total * 2**53) // sums[-1]) for total in sums)


class TextRandom(random.Random):
    """The draws of one text cell, each from the next position of the cell's stream."""

    def __init__(self) -> None:
        # Random.__init__ seeds; there is nothing to seed, and `seed` refuses.
        self._stream: Optional[CounterStream] = None
        self._left = 0

    def seat(self, key: Key, row: int) -> None:
        """Serve the cell of *row* on the stream keyed *key*, from position 1."""
        self._stream = CounterStream(key, (row, 0), position=1)
        self._left = MOST_DRAWS

    def _next(self, count: int = 1) -> CounterStream:
        """The stream, once *count* more positions are known to be allowed."""
        self._left -= count
        if self._stream is None or self._left < 0:
            raise TextRefused(f"the cell asked for more than {MOST_DRAWS} draws")
        return self._stream

    def random(self) -> float:
        return self._next().uniform53() / 2**53

    def getrandbits(self, k: int, /) -> int:
        if not isinstance(k, int) or not 0 <= k <= _BLOCK_BITS:
            raise TextRefused(f"getrandbits gives 0 to {_BLOCK_BITS} bits")
        stream = self._next()
        words = stream.block(stream.position)
        stream._take()
        return int.from_bytes(b"".join(word.to_bytes(8, "big") for word in words), "big") >> (
            _BLOCK_BITS - k
        )

    def randrange(self, start: Any, stop: Any = None, step: Any = 1) -> int:
        first, end = (0, start) if stop is None else (start, stop)
        if not all(isinstance(value, int) for value in (first, end, step)) or step == 0:
            raise TextRefused("randrange takes whole numbers and a step that is not zero")
        values = range(first, end, step)
        return values[self._index(len(values), "randrange was given an empty range")]

    def randint(self, a: int, b: int) -> int:
        return self.randrange(a, b + 1)

    def choice(self, seq: Any) -> Any:
        return seq[self._index(len(seq), "choice was given nothing to choose from")]

    def _index(self, size: int, nothing: str) -> int:
        if size < 1:
            raise TextRefused(nothing)
        return self._next().bounded(size)

    def choices(
        self,
        population: Any,
        weights: Optional[Sequence[Any]] = None,
        *,
        cum_weights: Optional[Sequence[Any]] = None,
        k: int = 1,
    ) -> List[Any]:
        given = weights if cum_weights is None else cum_weights
        if (weights is not None and cum_weights is not None) or not isinstance(k, int) or k < 0:
            raise TextRefused(
                "choices takes weights or cum_weights, and a count that is not below 0"
            )
        if not len(population) or (given is not None and len(given) != len(population)):
            raise TextRefused("choices takes one weight for each of one element or more")
        stream = self._next(k)
        if given is None:
            return [population[stream.bounded(len(population))] for _ in range(k)]
        ends = _thresholds(tuple(given), cum_weights is not None)
        return [population[bisect_right(ends, stream.uniform53())] for _ in range(k)]


def _refusing(name: str) -> Callable[..., Any]:
    def refused(self: TextRandom, *_args: Any, **_kwargs: Any) -> Any:
        raise TextRefused(f"it called random.{name}, which a text cell's stream does not define")

    return refused


#: The methods this module gives a meaning; ``Random`` sets ``_randbelow`` on a subclass by itself.
_DEFINED = frozenset({"random", "getrandbits", "randrange", "randint", "choice", "choices"})

# Every other method of the interpreter's own Random refuses, whatever that Python version has.
for _name in dir(random.Random):
    if _name in _DEFINED or not callable(getattr(random.Random, _name)):
        continue
    if not (_name.startswith("__") and _name.endswith("__")):
        setattr(TextRandom, _name, _refusing(_name))
for _name in ("__reduce__", "__getstate__", "__setstate__"):
    setattr(TextRandom, _name, _refusing(_name))
