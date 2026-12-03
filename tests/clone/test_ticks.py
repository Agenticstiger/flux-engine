# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The clone clock: tick lengths and the ranges they cut after ``G``."""

from __future__ import annotations

import pytest

from flux_engine.clone import ticks

DAY = 86_400_000


@pytest.mark.parametrize(
    ("text", "ms"),
    [
        ("P1D", DAY),
        ("PT6H", 6 * 3_600_000),
        ("P1DT12H", DAY + 12 * 3_600_000),
        ("PT90S", 90_000),
        ("PT15M", 900_000),
        ("P2DT3H4M5S", 2 * DAY + 3 * 3_600_000 + 4 * 60_000 + 5_000),
        (None, DAY),
    ],
)
def test_parse_tick(text: object, ms: int) -> None:
    assert ticks.parse_tick(text) == ms  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "text",
    [
        "P1M",
        "P1Y",
        "P1W",
        "PT0S",
        "P0D",
        "P",
        "PT",
        "P1DT",
        "-P1D",
        "PT1.5S",
        "PT-5S",
        "",
        "1D",
        "PT1H1D",
        "P1DT1H ",
        "pt1h",
    ],
)
def test_parse_tick_refuses(text: str) -> None:
    with pytest.raises(ticks.TickError):
        ticks.parse_tick(text)


def test_bounds_are_half_open_and_adjacent() -> None:
    g, t = 1_000, DAY
    assert ticks.tick_bounds(g, t, 1) == (g, g + t)
    assert ticks.tick_bounds(g, t, 3) == (g + 2 * t, g + 3 * t)
    assert ticks.tick_bounds(g, t, 2)[0] == ticks.tick_bounds(g, t, 1)[1]
    with pytest.raises(ticks.TickError):
        ticks.tick_bounds(g, t, 0)


def test_tick_of_places_each_instant_in_its_range() -> None:
    g, t = 5, 10
    for instant in range(g + 1, g + 45):
        k = ticks.tick_of(g, t, instant)
        start, end = ticks.tick_bounds(g, t, k)
        assert start < instant <= end
    with pytest.raises(ticks.TickError):
        ticks.tick_of(g, t, g)


def test_tick_through_is_the_last_whole_tick() -> None:
    g, t = 5, 10
    assert ticks.tick_through(g, t, g) == 0
    assert ticks.tick_through(g, t, g + 9) == 0
    assert ticks.tick_through(g, t, g + 10) == 1
    assert ticks.tick_through(g, t, g + 29) == 2
    assert ticks.tick_through(g, t, g - 100) == 0
    assert ticks.tick_bounds(g, t, ticks.tick_through(g, t, g + 29))[1] <= g + 29


def test_arithmetic_is_exact_beyond_float_range() -> None:
    g = 2**60 + 1
    assert ticks.tick_through(g, 7, g + 7 * 10**15 + 6) == 10**15
    assert ticks.tick_of(g, 7, g + 7 * 10**15 + 1) == 10**15 + 1


def test_a_zero_tick_is_refused_by_the_arithmetic() -> None:
    with pytest.raises(ticks.TickError):
        ticks.tick_through(0, 0, 5)


def test_a_tick_length_is_written_back_as_the_duration_it_is() -> None:
    from flux_engine.clone.run import _tick_text

    assert [_tick_text(ms) for ms in (86_400_000, 21_600_000, 129_600_000, 90_000)] == [
        "P1D",
        "PT6H",
        "P1DT12H",
        "PT1M30S",
    ]
    # A part of a second, which the library takes, is a fraction of the seconds, never dropped.
    assert [_tick_text(ms) for ms in (500, 1_500, 86_400_001)] == ["PT0.5S", "PT1.5S", "P1DT0.001S"]
