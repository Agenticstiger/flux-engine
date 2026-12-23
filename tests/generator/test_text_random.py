# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The random source a text cell serves Faker from: one position of the cell's stream per value."""

from __future__ import annotations

import pickle
import random
from fractions import Fraction
from typing import Any, List

import pytest

from flux_engine.core.kernel2 import CounterStream
from flux_engine.generator.text_random import MOST_DRAWS, TextRandom, TextRefused

pytestmark = pytest.mark.unit

KEY = (0x0123456789ABCDEF, 0xFEDCBA9876543210)
ROW = 41


def _source() -> TextRandom:
    source = TextRandom()
    source.seat(KEY, ROW)
    return source


def _stream(position: int) -> CounterStream:
    return CounterStream(KEY, (ROW, 0), position=position)


# --- one position per value -----------------------------------------------------------------------


def test_every_method_takes_the_next_position_from_one() -> None:
    source = _source()
    assert source.random() == _stream(1).uniform53() / 2**53
    assert source.getrandbits(256) == int.from_bytes(
        b"".join(word.to_bytes(8, "big") for word in _stream(0).block(2)), "big"
    )
    assert source.getrandbits(9) == _stream(0).block(3)[0] >> 55
    assert source.randrange(10, 40, 7) == 10 + 7 * _stream(4).bounded(5)
    assert source.randrange(6) == _stream(5).bounded(6)
    assert source.randint(3, 9) == 3 + _stream(6).bounded(7)
    assert source.choice("abcde") == "abcde"[_stream(7).bounded(5)]
    assert source.choices("abcde", k=2) == [
        "abcde"[_stream(8).bounded(5)],
        "abcde"[_stream(9).bounded(5)],
    ]
    assert source.random() == _stream(10).uniform53() / 2**53


def test_a_seat_starts_again_at_position_one() -> None:
    source = _source()
    first = [source.random() for _ in range(3)]
    source.seat(KEY, ROW)
    assert [source.random() for _ in range(3)] == first
    source.seat(KEY, ROW + 1)
    assert source.random() != first[0]


@pytest.mark.parametrize("weights", [(0.1, 0.2, 0.7), (3, 1, 0), (1e-9, 1.0, 0.3), (0, 0, 5)])
def test_weighted_choices_compare_exact_rationals(weights: Any) -> None:
    """The first element whose exact running sum exceeds ``uniform53 * total / 2^53``."""
    source, found = _source(), []
    for _ in range(300):
        found.extend(source.choices("abc", weights=weights))
    exact: List[str] = []
    total = sum(Fraction(weight) for weight in weights)
    for position in range(1, 301):
        point = Fraction(_stream(position).uniform53(), 2**53) * total
        running = Fraction(0)
        for name, weight in zip("abc", weights, strict=True):
            running += Fraction(weight)
            if running > point:
                exact.append(name)
                break
    assert found == exact


def test_cumulative_weights_are_the_running_sums_they_say() -> None:
    plain, summed = _source(), _source()
    for _ in range(50):
        assert plain.choices("abc", weights=(1, 2, 5)) == summed.choices(
            "abc", cum_weights=(1, 3, 8)
        )


# --- what is refused ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "call",
    [
        lambda s: s.sample([1, 2, 3], 2),
        lambda s: s.uniform(0, 1),
        lambda s: s.shuffle([1, 2]),
        lambda s: s.seed(4),
        lambda s: s.getstate(),
        lambda s: s.setstate(random.Random(1).getstate()),
        lambda s: s.gauss(0, 1),
        lambda s: s.randbytes(4),
        lambda s: s._randbelow(4),
        lambda s: s.getrandbits(257),
        lambda s: s.getrandbits(-1),
        lambda s: s.randrange(3, 3),
        lambda s: s.randrange(1.5),
        lambda s: s.randrange(1, 9, 0),
        lambda s: s.choice([]),
        lambda s: s.choices([], k=1),
        lambda s: s.choices("ab", weights=(1,)),
        lambda s: s.choices("ab", weights=(0, 0)),
        lambda s: s.choices("ab", weights=(-1, 2)),
        lambda s: s.choices("ab", weights=(float("nan"), 2)),
        lambda s: s.choices("ab", weights=(1, 1), cum_weights=(1, 2)),
        lambda s: s.choices("ab", k=-1),
        lambda s: pickle.dumps(s),
    ],
)
def test_a_call_the_stream_does_not_define_is_refused(call: Any) -> None:
    with pytest.raises(TextRefused):
        call(_source())


def test_every_attribute_of_random_is_defined_here_or_refuses() -> None:
    """A method a newer Python adds to ``random.Random`` refuses until it is given a meaning."""
    defined = {"random", "getrandbits", "randrange", "randint", "choice", "choices", "seat"}
    for name in dir(random.Random):
        held = getattr(random.Random, name)
        if not callable(held) or (name.startswith("__") and name.endswith("__")):
            continue
        own = getattr(TextRandom, name)
        assert own is not held, name
        assert name in defined or own.__name__ == "refused", name


def test_a_cell_makes_a_bounded_number_of_draws() -> None:
    source = _source()
    for _ in range(MOST_DRAWS):
        source.random()
    with pytest.raises(TextRefused, match="4096"):
        source.random()
    source.seat(KEY, ROW)
    with pytest.raises(TextRefused, match="4096"):
        source.choices("ab", k=10**12)
