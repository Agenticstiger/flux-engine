# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A stored weight table is held as its array and read a row at a time (ADR 0021).

Pinned here: the views of a :class:`DenseTable` spell every weight and name every key as the nested
mapping of texts does, for a level table and a binned one, given one column and given several; the
generator reads the same weights from the dense form as from the nested one and refuses the same
tables; an unknown key is a ``KeyError`` and not a guess; a table is pickled at eight bytes a cell
and the joint keys are never built all at once.
"""

from __future__ import annotations

import pickle
from decimal import Decimal
from itertools import product
from pathlib import Path
from typing import Any, List, Tuple

import numpy
import pytest

from flux_engine.core.errors import FluxError
from flux_engine.generator import statistics
from flux_engine.store.dense import DenseNode, DenseRows, DenseTable, _joint
from flux_engine.store.weights import rebuild

pytestmark = pytest.mark.unit

LEVELS = ["north", "south", "east", "west"]


def _table(
    given: Tuple[int, ...], *, binned: bool, scale: int = 3, seed: int = 7
) -> Tuple[DenseTable, List[List[str]], Any]:
    """A table over axes ``a0, a1, ..`` of the sizes in *given*, then four levels or three bins."""
    axes = [[f"g{depth}-{place}" for place in range(size)] for depth, size in enumerate(given)]
    axes.append([str(place) for place in range(3)] if binned else list(LEVELS))
    shape = tuple(len(axis) for axis in axes)
    array = numpy.random.default_rng(seed).integers(0, 5000, size=shape, dtype="int64")
    array[(0,) * (len(shape) - 1)] = [0] * shape[-1]  # a row of no weight
    array.setflags(write=False)
    return DenseTable(axes, scale, array, binned=binned), axes, array


def _plain(node: Any) -> Any:
    """A view or a dict as the plain nested dicts and lists it stands for."""
    if isinstance(node, (str, int)):
        return node
    if hasattr(node, "keys"):
        return {key: _plain(node[key]) for key in node}
    return [_plain(item) for item in node]


@pytest.mark.parametrize("binned", [False, True])
@pytest.mark.parametrize("given", [(5,), (3, 4), (2, 3, 2)])
def test_the_nested_view_spells_the_table_as_the_nested_form_does(
    given: Tuple[int, ...], binned: bool
) -> None:
    table, axes, array = _table(given, binned=binned)
    expected = rebuild(axes, table.scale, array, binned=binned)
    node = table.nested()
    assert isinstance(node, DenseNode)
    assert list(node) == list(expected) and len(node) == len(expected)
    assert _plain(node) == expected
    assert node != {}  # a mapping, though not a dict
    assert not isinstance(node, dict)


@pytest.mark.parametrize("given", [(5,), (3, 4), (2, 3, 2)])
def test_the_generator_reads_a_level_table_as_it_reads_the_nested_one(
    given: Tuple[int, ...],
) -> None:
    table, axes, array = _table(given, binned=False)
    nested = rebuild(axes, table.scale, array, binned=False)
    names = [f"g{place}" for place in range(len(given))]
    columns = (*names, "own")
    block = {"given": names if len(given) > 1 else names[0]}
    # one row has no weight: the nested reader refuses it, and so does the dense one
    block["levelWeightsGiven"] = nested
    with pytest.raises(FluxError, match="sums to zero") as nested_refusal:
        statistics._read_conditional(block, "own", None, None, columns)
    block["levelWeightsGiven"] = table.nested()
    with pytest.raises(FluxError, match="sums to zero") as dense_refusal:
        statistics._read_conditional(block, "own", None, None, columns)
    assert str(dense_refusal.value) == str(nested_refusal.value)
    array.flags.writeable = True
    array[(0,) * (len(given))] = 1
    array.setflags(write=False)
    nested = rebuild(axes, table.scale, array, binned=False)
    expected = statistics._read_conditional(
        {**block, "levelWeightsGiven": nested}, "own", None, None, columns
    )
    block["levelWeightsGiven"] = DenseTable(axes, table.scale, array, binned=False).nested()
    got = statistics._read_conditional(block, "own", None, None, columns)
    assert isinstance(got[4], DenseRows)
    assert got[:4] == expected[:4]
    assert list(got[4]) == list(expected[4])
    assert got[4] == expected[4]
    for key, row in expected[4].items():
        assert list(got[4][key].items()) == list(row.items())
        assert all(isinstance(weight, Decimal) for weight in got[4][key].values())


@pytest.mark.parametrize("given", [(5,), (3, 4)])
def test_the_generator_reads_a_binned_table_as_it_reads_the_nested_one(
    given: Tuple[int, ...],
) -> None:
    table, axes, array = _table(given, binned=True)
    array.flags.writeable = True
    array[(0,) * len(given)] = 2
    array.setflags(write=False)
    nested = rebuild(axes, table.scale, array, binned=True)
    names = [f"g{place}" for place in range(len(given))]
    columns = (*names, "own")
    bins = (Decimal(0), Decimal(10), Decimal(20), Decimal(30))
    block = {"given": names if len(given) > 1 else names[0]}
    expected = statistics._read_conditional(
        {**block, "binWeightsGiven": nested}, "own", bins, None, columns
    )
    dense = DenseTable(axes, table.scale, array, binned=True).nested()
    got = statistics._read_conditional(
        {**block, "binWeightsGiven": dense}, "own", bins, None, columns
    )
    assert isinstance(got[3], DenseRows)
    assert got[:3] == expected[:3]
    assert got[3] == expected[3]
    with pytest.raises(FluxError, match="carries 3") as nested_refusal:
        statistics._read_conditional(
            {**block, "binWeightsGiven": nested}, "own", bins[:-1], None, columns
        )
    with pytest.raises(FluxError) as dense_refusal:
        statistics._read_conditional(
            {**block, "binWeightsGiven": dense}, "own", bins[:-1], None, columns
        )
    assert str(dense_refusal.value) == str(nested_refusal.value)


MISFITS = [
    (stored, declared, binned)
    for stored in (1, 2, 3)
    for declared in (1, 2, 3)
    for binned in (False, True)
    if stored != declared
]


def _refusal(block: Any, bins: Any) -> Tuple[str, str]:
    with pytest.raises(FluxError) as refused:
        statistics._read_conditional(block, "own", bins, None, ("g0", "g1", "g2", "own"))
    return refused.value.code.code, str(refused.value)


@pytest.mark.parametrize("with_bins", [True, False])
@pytest.mark.parametrize(("stored", "declared", "binned"), MISFITS)
def test_a_table_of_the_wrong_depth_is_refused_as_the_nested_one_is(
    stored: int, declared: int, binned: bool, with_bins: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same code and text, in the same order of checks, and no row but the first is spelled."""
    from flux_engine.store import dense, weights

    table, axes, _ = _table((3, 4, 2)[:stored], binned=binned)
    array = numpy.arange(1, table.cells + 1, dtype="int64").reshape([len(axis) for axis in axes])
    table = DenseTable(axes, 3, array, binned=binned)
    names = [f"g{place}" for place in range(declared)]
    given = names if declared > 1 else names[0]
    key = "binWeightsGiven" if binned else "levelWeightsGiven"
    bins = (Decimal(0), Decimal(10), Decimal(20), Decimal(30)) if with_bins else None
    expected = _refusal({"given": given, key: rebuild(axes, 3, array, binned=binned)}, bins)

    spelled: List[int] = []
    spell = weights.decimal_text

    def counted(cell: int, scale: int) -> str:
        spelled.append(cell)
        return spell(cell, scale)

    monkeypatch.setattr(dense, "decimal_text", counted)
    monkeypatch.setattr(weights, "decimal_text", counted)
    assert _refusal({"given": given, key: table.nested()}, bins) == expected
    assert len(spelled) <= len(axes[-1])


@pytest.mark.parametrize("binned", [False, True])
def test_a_table_under_the_other_key_is_refused_as_the_nested_one_is(binned: bool) -> None:
    table, axes, array = _table((3,), binned=binned)
    key = "levelWeightsGiven" if binned else "binWeightsGiven"
    bins = (Decimal(0), Decimal(10), Decimal(20), Decimal(30))
    nested = {"given": "g0", key: rebuild(axes, table.scale, array, binned=binned)}
    assert _refusal({"given": "g0", key: table.nested()}, bins) == _refusal(nested, bins)


@pytest.mark.parametrize("binned", [False, True])
def test_a_view_equals_the_inline_form_by_value(binned: bool) -> None:
    table, axes, array = _table((3, 4), binned=binned)
    inline = rebuild(axes, table.scale, array, binned=binned)
    node = table.nested()
    again = DenseTable(axes, table.scale, array.copy(), binned=binned).nested()
    assert node == inline and inline == node
    assert node == node and node == again
    first, second = node["g0-0"]["g1-0"], node["g0-0"]["g1-1"]
    plain = inline["g0-0"]["g1-0"]
    assert first == plain and plain == first
    assert first != second and second != plain and plain != second
    assert first != "0" and first != tuple(plain)
    with pytest.raises(TypeError, match="unhashable"):
        hash(first)


def test_a_row_of_no_weight_is_named_by_its_first_key() -> None:
    table, axes, array = _table((3, 4), binned=False)
    names = ["g0", "g1"]
    block = {"given": names, "levelWeightsGiven": table.nested()}
    with pytest.raises(FluxError) as refusal:
        statistics._read_conditional(block, "own", None, None, (*names, "own"))
    assert '["g0-0","g1-0"]' in str(refusal.value)


def test_an_unknown_or_unspelled_key_is_not_a_row() -> None:
    table, _, _ = _table((3, 4), binned=False)
    rows = table.rows()
    assert len(rows) == 12 and '["g0-1","g1-2"]' in rows
    for key in ('["g0-1", "g1-2"]', '["g0-1"]', '["g0-9","g1-2"]', "g0-1", '{"a":1}', "[", 3):
        assert key not in rows
        with pytest.raises(KeyError):
            rows[key]  # type: ignore[index]
    assert rows.get("nothing") is None


#: Names whose spelling in a joint key could differ between two writers of it.
ODD_NAMES = [
    'say "hi"',
    "back\\slash",
    "\u00e9t\u00e9",
    "\u6771\u4eac",
    "",
    "a,b",
    "a",
    "b",
    '","',
    "\t",
]


@pytest.mark.parametrize("given", [1, 2, 3])
def test_a_joint_key_is_spelled_as_the_generator_spells_it(given: int) -> None:
    """The store spells a joint key itself, since it does not import the generator: a drift loses rows."""
    combinations = list(product(ODD_NAMES, repeat=given))
    for levels in combinations:
        assert _joint(levels) == statistics.joint_level(levels)
    array = numpy.arange(1, 2 * len(combinations) + 1, dtype="int64")
    array = array.reshape((len(ODD_NAMES),) * given + (2,))
    rows = DenseTable([*[ODD_NAMES] * given, ["x", "y"]], 0, array, binned=False).rows()
    # the key the generator looks a row up under: the level itself for one given column
    keys = [levels[0] if given == 1 else statistics.joint_level(levels) for levels in combinations]
    assert list(rows) == keys
    for place, key in enumerate(keys):
        assert rows[key]["x"] == 2 * place + 1


def test_the_views_keep_their_rows_in_the_order_of_the_axes() -> None:
    table, axes, _ = _table((4,), binned=False)
    assert list(table.rows()) == axes[0]
    assert list(table.rows()[axes[0][2]]) == LEVELS
    assert list(table.nested()[axes[0][2]]) == LEVELS


@pytest.mark.parametrize("binned", [False, True])
def test_a_row_read_again_is_the_same_row(binned: bool) -> None:
    """A row is drawn from once a cell: spelled anew each time, its draw is several times slower."""
    table, axes, array = _table((3, 4), binned=binned)
    rows = table.rows()
    key = '["g0-1","g1-2"]'
    row = rows[key]
    assert rows[key] is row and rows.get(key) is row
    inline = rebuild(axes, table.scale, array, binned=binned)["g0-1"]["g1-2"]
    if binned:
        assert row == tuple(Decimal(text) for text in inline)
    else:
        assert type(row) is dict
        assert list(row.items()) == [(level, Decimal(text)) for level, text in inline.items()]


@pytest.mark.parametrize("binned", [False, True])
def test_the_rows_kept_are_bounded_and_a_pass_over_the_table_keeps_none(binned: bool) -> None:
    from flux_engine.store.dense import MOST_ROWS_KEPT

    count = MOST_ROWS_KEPT + 10
    axes = [[f"g{place}" for place in range(count)], ["0", "1", "2"]]
    array = numpy.arange(1, 3 * count + 1, dtype="int64").reshape(count, 3)
    rows = DenseTable(axes, 0, array, binned=binned).rows()
    assert [key for key, _ in rows.items()] == axes[0]
    assert len(rows._kept) == 0
    for key in axes[0]:
        rows[key]
    assert len(rows._kept) == MOST_ROWS_KEPT
    assert "g0" not in rows._kept and axes[0][-1] in rows._kept
    again = pickle.loads(pickle.dumps(rows))
    assert len(again._kept) == 0 and again == rows


def test_a_table_is_pickled_at_eight_bytes_a_cell() -> None:
    """What a pool worker receives: the array once, and no row, key or text built beforehand."""
    shape = (400, 300, 20)
    array = numpy.zeros(shape, dtype="int64")
    array[..., 0] = 1
    axes = [[f"a{place}" for place in range(size)] for size in shape]
    table = DenseTable(axes, 0, array, binned=False)
    rows = table.rows()
    table.nested()[axes[0][5]][axes[1][6]][axes[2][3]]
    rows[f'["{axes[0][1]}","{axes[1][2]}"]']
    # the plan holds the rows view, which holds the table
    size = len(pickle.dumps(rows, protocol=pickle.HIGHEST_PROTOCOL))
    cells = shape[0] * shape[1] * shape[2]
    assert 8 * cells <= size <= 8 * cells + 64 * 1024
    assert len(pickle.loads(pickle.dumps(rows))) == shape[0] * shape[1]


def _restored(tmp_path: Path, axes: List[List[str]], array: Any) -> Any:
    """The documents of a Simulation with one stored table, read back as the loader reads them."""
    from flux_engine.seam.stored_tables import restore_stored_tables
    from flux_engine.store import CLIQUE_TABLE, encode_clique_table, write_blob

    descriptor = write_blob(
        tmp_path / "store", CLIQUE_TABLE, encode_clique_table(array)
    ).as_document()
    form = {"axes": axes, "scale": 3, "table": descriptor}
    documents = {
        "sim": {"kind": "Simulation", "extensions": {"x": {"c": {"levelWeightsGiven": form}}}}
    }
    restored, _ = restore_stored_tables(documents, tmp_path)
    return restored["sim"]["extensions"]["x"]["c"]["levelWeightsGiven"]


def test_the_loader_hands_a_stored_table_on_as_a_read_only_array(tmp_path: Path) -> None:
    table, axes, array = _table((5,), binned=False)
    node = _restored(tmp_path, [list(axis) for axis in axes], array)
    assert isinstance(node, DenseNode)
    assert not node.table.array.flags.writeable
    assert numpy.array_equal(node.table.array, array)
    assert _plain(node) == rebuild(axes, 3, array, binned=False)


def test_a_name_the_generator_would_normalise_is_rebuilt_as_nested_texts(tmp_path: Path) -> None:
    """A name not in NFC is keyed as its NFC form: that reading stays on the nested path."""
    axes = [["caf\u0065\u0301", "plain"], ["a", "b"]]
    array = numpy.array([[1, 2], [3, 4]], dtype="int64")
    node = _restored(tmp_path, axes, array)
    assert isinstance(node, dict) and list(node) == axes[0]
    assert node == rebuild(axes, 3, array, binned=False)


def test_a_negative_weight_in_a_stored_table_is_refused_by_the_loader(tmp_path: Path) -> None:
    array = numpy.array([[1, 2], [3, -4]], dtype="int64")
    with pytest.raises(FluxError, match="negative") as refused:
        _restored(tmp_path, [["p", "q"], ["a", "b"]], array)
    assert refused.value.code.code == "FLX-3803"
