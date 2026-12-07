# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The exact statistic a gym's declarations describe, against a brute-force count of the grid.

The world is a gym: a log of visits whose minutes, fee, visit count and lockers each declare a
distribution. Every statistic :mod:`flux_engine.concordance.declared` forms is an exact rational,
so each is compared here by equality with the one a plain enumeration of the generator's grid
points gives, edge by edge: a point on an inner bin edge belongs to the bin above, and the last bin
is closed at its top.
"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence, Tuple

import pytest

from flux_engine.concordance import declared
from flux_engine.concordance.compiler import CompiledFidelity, compile_fidelity
from flux_engine.concordance.declared import floor_sum, reference_group
from flux_engine.concordance.predicate import expose_from_contract
from flux_engine.generator.declared_distribution import DeclaredDraw
from flux_engine.stages._scorecard import declared_draws
from flux_engine.stages.layout import RunLayout
from flux_engine.stages.verify import _read_json
from flux_stats.definitions import bin_index
from tests.stages.test_declared_scorecard import _CONTRACT, _SIMULATION, EXPOSE, Gym

Point = Tuple[Fraction, Fraction]


def test_floor_sum_matches_a_plain_sum_for_small_inputs_of_either_sign() -> None:
    for n in range(0, 8):
        for m in range(1, 8):
            for a in range(-9, 10):
                for b in range(-9, 10):
                    expected = sum((a * i + b) // m for i in range(n))
                    assert floor_sum(n, m, a, b) == expected, (n, m, a, b)


_BINS = {
    "minutes": ("0", "30", "60", "120"),
    "fee": ("10", "30", "60", "90"),
    "visits": ("1", "3", "7"),
    "lockers": ("1", "2", "4", "5"),
}


#: The columns a histogram property is declared over. A column declared by its range alone takes
#: its bins from its range, so a histogram property would declare bins its column does not carry.
_HISTOGRAMS = ("minutes", "fee", "lockers")


def _contract_with(extra_columns: str) -> str:
    return _CONTRACT.replace("        - { name: fee,", extra_columns + "        - { name: fee,")


def _properties() -> str:
    lines = [""]
    for column, edges in _BINS.items():
        lines.append(
            f"            - property: mean\n              column: {column}\n"
            '              tolerance: { type: absolute, value: "5" }\n'
        )
        if column in _HISTOGRAMS:
            lines.append(
                f"            - property: marginalHistogram\n              column: {column}\n"
                f"              bins: [{', '.join(repr(edge) for edge in edges)}]\n"
                '              tolerance: { type: distance, measure: totalVariation, max: "0.2" }\n'
            )
    return "\n" + "".join(lines)


class Declared:
    """The gym run once, with its compiled fidelity block and the draw of each numeric column."""

    def __init__(self, root: Path) -> None:
        contract = _contract_with(
            "        - { name: visits, type: INT, required: true }\n"
            "        - { name: lockers, type: INT, required: true }\n"
        )
        simulation = _SIMULATION.replace(
            "            plan:\n",
            "            visits:\n"
            "              range: { min: '1', max: '7' }\n"
            "            lockers:\n"
            "              range: { min: '1', max: '5' }\n"
            "              levels: { '1': '0.5', '2': '0.3', '4': '0.2' }\n"
            "            plan:\n",
        )
        gym = Gym(root, _properties(), contract, simulation)
        recorded: Dict[str, Any] = _read_json(
            RunLayout.for_state_dir(gym.state, gym.run_id).fidelity_input_path(EXPOSE)
        )
        expose = expose_from_contract(recorded["contract"], EXPOSE)
        self.compiled: CompiledFidelity = compile_fidelity(
            contract=recorded["contract"], emit=recorded["emit"], expose=expose
        )
        self.draws = declared_draws(recorded, EXPOSE, frozenset(_BINS))
        assert set(self.draws) == set(_BINS)
        self.scale = self.compiled.block.grid.scale

    def property_id(self, kind: str, column: str) -> str:
        return next(
            entry.property_id
            for entry in self.compiled.properties
            if entry.declaration.kind.value == kind and entry.declaration.columns == (column,)
        )

    def group(self, kind: str, column: str) -> Any:
        entry = self.compiled.property_by_id(self.property_id(kind, column))
        group = reference_group(entry, self.compiled, self.draws[column])
        assert group is not None
        return group


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Declared:
    return Declared(tmp_path_factory.mktemp("declared-reference"))


def _grid(low: str, high: str, step: str) -> List[Fraction]:
    unit, top = Fraction(step), Fraction(high)
    points, value = [], Fraction(low)
    while value <= top:
        points.append(value)
        value += unit
    return points


def _spread(weight: Fraction, points: Sequence[Fraction]) -> List[Point]:
    return [(value, weight / len(points)) for value in points]


def _expected(column: str) -> List[Point]:
    """Every grid point a column's declarations let the generator draw, with its share, counted here."""
    step = "0.01" if column == "fee" else "1"
    unit = Fraction(step)
    if column == "lockers":
        return [
            (Fraction(1), Fraction(1, 2)),
            (Fraction(2), Fraction(3, 10)),
            (Fraction(4), Fraction(1, 5)),
        ]
    if column == "visits":
        return _spread(Fraction(1), _grid("1", "7", "1"))
    weights = {
        "minutes": [Fraction(1, 5), Fraction(1, 2), Fraction(3, 10)],
        "fee": [Fraction(1, 2), Fraction(3, 10), Fraction(1, 5)],
    }[column]
    edges = [Fraction(edge) for edge in _BINS[column]]
    found: List[Point] = []
    for index, weight in enumerate(weights):
        last = index == len(weights) - 1
        top = edges[index + 1] if last else edges[index + 1] - unit
        found.extend(_spread(weight, _grid(str(float(edges[index])), str(float(top)), step)))
    return found


def _merged(points: Sequence[Point]) -> Mapping[Fraction, Fraction]:
    total: Dict[Fraction, Fraction] = defaultdict(Fraction)
    for value, weight in points:
        total[value] += weight
    return dict(total)


def _drawn(draw: DeclaredDraw) -> List[Point]:
    found: List[Point] = []
    for piece in draw.pieces:
        found.extend(
            (piece.low + piece.step * i, piece.weight / piece.points) for i in range(piece.points)
        )
    return found


def _units(value: Fraction, scale: int) -> int:
    return (value * scale).__floor__()


@pytest.mark.parametrize("column", sorted(_BINS))
def test_the_pieces_hold_the_grid_points_the_declarations_name(
    world: Declared, column: str
) -> None:
    assert _merged(_drawn(world.draws[column])) == _merged(_expected(column))


@pytest.mark.parametrize("column", sorted(_BINS))
def test_the_mean_is_the_exact_mean_of_the_encoded_points(world: Declared, column: str) -> None:
    group = world.group("mean", column)

    exact = sum(
        (weight * _units(value, world.scale) for value, weight in _expected(column)), Fraction(0)
    )
    assert Fraction(group.sum_x, group.k) == exact


@pytest.mark.parametrize("column", sorted(_BINS))
def test_the_cells_are_the_exact_shares_of_the_encoded_points(world: Declared, column: str) -> None:
    edges = [
        world.compiled.block.grid.quantise(Decimal(edge), subject="bin edge")
        for edge in _BINS[column]
    ]
    shares = [Fraction(0)] * (len(edges) - 1)
    for value, weight in _expected(column):
        shares[bin_index(_units(value, world.scale), edges)] += weight

    assert declared._cell_shares(world.draws[column], edges, world.scale) == shares
    if column in _HISTOGRAMS:
        group = world.group("marginalHistogram", column)
        assert [Fraction(count, group.k) for count in group.bin_counts] == shares


def test_a_point_on_an_inner_edge_is_in_the_bin_above_and_the_last_top_is_in_the_last_bin(
    world: Declared,
) -> None:
    minutes = world.draws["minutes"]
    points = {value for value, _ in _drawn(minutes)}
    assert Fraction(30) in points and Fraction(120) in points and Fraction(29) in points
    edges = [world.scale * edge for edge in (0, 30, 60, 120)]
    assert bin_index(30 * world.scale, edges) == 1
    assert bin_index(29 * world.scale, edges) == 0
    assert bin_index(120 * world.scale, edges) == 2

    shares = declared._cell_shares(minutes, edges, world.scale)

    # Bin 0 holds 0 to 29 (30 points), bin 1 holds 30 to 59, bin 2 holds 60 to 120 (61 points).
    assert shares == [Fraction(1, 5), Fraction(1, 2), Fraction(3, 10)]


@pytest.mark.parametrize("column", sorted(_BINS))
def test_points_below_counts_the_points_that_encode_below_each_edge(
    world: Declared, column: str
) -> None:
    for piece in world.draws[column].pieces:
        values = [piece.low + piece.step * i for i in range(piece.points)]
        reach = {_units(value, world.scale) for value in values}
        edges = sorted({*reach, *(edge + 1 for edge in reach), *(edge - 1 for edge in reach)})
        for edge in edges:
            counted = sum(1 for value in values if _units(value, world.scale) < edge)
            assert declared._points_below(piece, edge, world.scale) == counted, (column, edge)


def test_a_level_histogram_holds_the_declared_shares_exactly(world: Declared) -> None:
    levels = world.draws["lockers"].levels
    assert levels == {"1": Fraction(1, 2), "2": Fraction(3, 10), "4": Fraction(1, 5)}
