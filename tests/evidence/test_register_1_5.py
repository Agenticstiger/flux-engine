# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Register format 1-5-0: the cells of a large stored weight table are listed as blocks.

docs/spec/PARAMETER-REGISTER-SPEC.md sections 4 and 7. The record that lists every cell is the
reference: with the threshold lowered under a small table, the block form must count the same
numbers, share them out the same and give every cell the source the cell-by-cell form gives it.
"""

from __future__ import annotations

import copy
import itertools
import json
import random
import tracemalloc
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

import numpy
import pytest
from jsonschema import Draft202012Validator

from flux_engine.core.errors import FluxError
from flux_engine.evidence.register import (
    REGISTER_SCHEMA_URL_1_4,
    REGISTER_SCHEMA_URL_1_5,
    build_register_document,
    parse_register,
    render_register,
    render_register_note,
)
from flux_engine.seam import parameters
from flux_engine.seam.parameters import (
    BLOCK_CELLS,
    ParameterRegister,
    RegisterIndex,
    build_parameter_register,
    read_parameters_block,
    render_pointer,
)
from flux_engine.seam.resolve import FLX_3105
from flux_engine.store.dense import DenseTable

pytestmark = pytest.mark.unit

SPEC = Path(__file__).resolve().parents[2] / "docs" / "spec"
SCHEMA_1_5 = json.loads((SPEC / "parameter-register-1-5.schema.json").read_text(encoding="utf-8"))
SCHEMA_1_4 = json.loads((SPEC / "parameter-register-1-4.schema.json").read_text(encoding="utf-8"))

NAMESPACE = "com.agentics.flux/1"
DIGEST = "sha256:" + "ab" * 32
COLUMN = ("extensions", NAMESPACE, "emits", "visits", "fidelity", "columns", "room")
TABLE = {False: (*COLUMN, "levelWeightsGiven"), True: (*COLUMN, "binWeightsGiven")}
SHAPE = (3, 4, 12)


def _table(binned: bool, shape: Sequence[int] = SHAPE) -> DenseTable:
    """A table given a floor and a wing. A bin axis is its positions, 0 up, past 9 on purpose."""
    names = [
        [f"{letter}~/{place}" for place in range(size)]
        for letter, size in zip("fw", shape[:2], strict=True)
    ]
    last = [str(place) if binned else f"r{place:02d}" for place in range(shape[-1])]
    array = numpy.arange(1, 1 + int(numpy.prod(shape)), dtype="int64").reshape(tuple(shape))
    return DenseTable([*names, last], 2, array, binned=binned, digest=DIGEST)


def _documents(binned: bool, table: DenseTable) -> Dict[str, Any]:
    column = {
        "given": ["floor", "wing"],
        TABLE[binned][-1]: table.nested(),
        "nullFraction": "0.1",
    }
    fidelity = {"columns": {"a": {"levels": {"x": "1"}}, "room": column, "z": {"rate": "2"}}}
    return {
        "library": {"kind": "World", "spec": {"population": {"size": 7}}},
        "sim": {
            "kind": "Simulation",
            "spec": {},
            "extensions": {NAMESPACE: {"emits": {"visits": {"rows": 9, "fidelity": fidelity}}}},
        },
    }


def _assumed(tokens: Sequence[str], source: str = "assumption") -> Dict[str, Any]:
    return {
        "document": "sim",
        "pointer": render_pointer(tokens),
        "source": source,
        "reason": f"Assumed for the test at depth {len(tokens)}.",
    }


def _built(
    monkeypatch: pytest.MonkeyPatch,
    threshold: int,
    entries: List[Dict[str, Any]],
    *,
    binned: bool = False,
    table: DenseTable | None = None,
) -> ParameterRegister:
    monkeypatch.setattr(parameters, "BLOCK_CELLS", threshold)
    return build_parameter_register(
        simulation_id="sim",
        documents=_documents(binned, table or _table(binned)),
        namespace=NAMESPACE,
        entries=read_parameters_block(entries, pinned=True, where="sim", code=FLX_3105),
        profile_digest=None,
        code=FLX_3105,
    )


def _places(table: DenseTable) -> List[Tuple[str, ...]]:
    """Every place in *table*: the table, a level of the first column, a row and a cell."""
    return [
        names
        for depth in range(len(table.axes) + 1)
        for names in itertools.product(*table.axes[:depth])
    ]


def _entry_sets(binned: bool) -> List[List[Dict[str, Any]]]:
    at = TABLE[binned]
    table = _table(binned)
    floor, wing, room = table.axes
    fixed = [
        [],
        [_assumed(at)],
        [_assumed(COLUMN)],
        [_assumed(at, "default"), _assumed((*at, floor[1], wing[2]))],
        [_assumed((*at, floor[0])), _assumed((*at, floor[0], wing[1], room[11]))],
        [_assumed((*at, floor[2])), _assumed((*at, floor[2], wing[0]), "default")],
        # Every cell has an entry below the table's own, which is left with none.
        [_assumed(at), *(_assumed((*at, name), "default") for name in floor)],
    ]
    draw = random.Random(11)
    places = _places(table)
    for _ in range(12):
        picked = draw.sample(places, 9)
        fixed.append(
            [_assumed((*at, *names), draw.choice(["assumption", "default"])) for names in picked]
        )
    return fixed


@pytest.mark.parametrize("binned", [False, True], ids=["levels", "bins"])
@pytest.mark.parametrize("case", range(19))
def test_a_block_gives_every_cell_what_the_cell_by_cell_form_gives_it(
    monkeypatch: pytest.MonkeyPatch, binned: bool, case: int
) -> None:
    entries = _entry_sets(binned)[case]
    cells = _built(monkeypatch, 144, entries, binned=binned)
    blocks = _built(monkeypatch, 143, entries, binned=binned)
    assert not cells.blocks and blocks.blocks
    assert blocks.declared == cells.declared == len(cells.numbers)
    # Format 1-5-0 names every source, those no number rests on too.
    assert {source: count for source, count in blocks.counts().items() if count} == {
        source: count for source, count in cells.counts().items() if count
    }
    decided = Counter(item.entry.index for item in cells.numbers if item.entry is not None)
    regrouped = Counter(item.entry.index for item in blocks.numbers if item.entry is not None)
    for block in blocks.blocks:
        if block.entry is not None:
            regrouped[block.entry.index] += block.count
    assert regrouped == decided
    by_cell, by_block = RegisterIndex(cells), RegisterIndex(blocks)
    for item in cells.numbers:
        place = (item.number.document, item.number.tokens)
        assert by_block.source_of(*place) is by_cell.source_of(*place) is item.source
    # A place that is no single number has no source in either form.
    for names in _places(_table(binned)):
        if len(names) < len(SHAPE):
            place = ("sim", (*TABLE[binned], *names))
            assert by_block.source_of(*place) is None and by_cell.source_of(*place) is None


@pytest.mark.parametrize("binned", [False, True], ids=["levels", "bins"])
@pytest.mark.parametrize("case", range(19))
def test_the_blocks_stand_where_the_cells_stood(
    monkeypatch: pytest.MonkeyPatch, binned: bool, case: int
) -> None:
    entries = _entry_sets(binned)[case]
    listed = build_register_document(_built(monkeypatch, 144, entries, binned=binned))
    record = build_register_document(_built(monkeypatch, 143, entries, binned=binned))
    table = render_pointer(TABLE[binned])
    outside = [row for row in listed["parameters"] if not row["pointer"].startswith(table + "/")]
    assert [row for row in record["parameters"] if "value" in row] == outside
    kinds = ["count" in row for row in record["parameters"]]
    first, last = kinds.index(True), len(kinds) - kinds[::-1].index(True)
    assert all(kinds[first:last])
    assert first == next(
        place for place, row in enumerate(listed["parameters"]) if row["pointer"].startswith(table)
    )


def test_a_record_with_a_block_is_format_1_5_0_validates_and_reads_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    at = TABLE[False]
    entries = [_assumed(at), _assumed((*at, "f~/1", "w~/2"))]
    register = _built(monkeypatch, 143, entries)
    document = build_register_document(register)
    assert document["_schemaURL"] == REGISTER_SCHEMA_URL_1_5
    Draft202012Validator.check_schema(SCHEMA_1_5)
    Draft202012Validator(SCHEMA_1_5).validate(document)
    blocks = [row for row in document["parameters"] if "count" in row]
    assert blocks == [
        {
            "document": "sim",
            "kind": "Simulation",
            "pointer": render_pointer(at),
            "count": 132,
            "table": DIGEST,
            "source": "assumption",
            "entry": 0,
        },
        {
            "document": "sim",
            "kind": "Simulation",
            "pointer": render_pointer((*at, "f~/1", "w~/2")),
            "count": 12,
            "table": DIGEST,
            "source": "assumption",
            "entry": 1,
        },
    ]
    summary = parse_register(render_register(register))
    assert summary.declared == document["declared"] == register.declared
    assert [item.numbers for item in summary.assumptions] == [132, 12]
    assert summary.block_cells == 144
    assert summary.counts_namespace_keys


def test_the_note_says_where_the_values_of_a_block_are(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = [_assumed(TABLE[False])]
    with_block = render_register_note(
        parse_register(render_register(_built(monkeypatch, 143, entries)))
    )
    without = render_register_note(
        parse_register(render_register(_built(monkeypatch, 144, entries)))
    )
    assert "144 of the numbers are cells of stored tables" in with_block
    assert "`store/`" in with_block
    assert "stored table" not in without


def test_the_threshold_is_the_most_cells_that_could_be_stored_before_blocks() -> None:
    """A table of exactly BLOCK_CELLS cells is listed cell by cell, and one more cell makes a block."""
    assert BLOCK_CELLS == 32 * 1024 * 1024 // 8

    def shaped(cells: int) -> Any:
        array = numpy.broadcast_to(numpy.int64(1), (1, cells))
        axes = [["only"], [str(place) for place in range(cells)]]
        return DenseTable(axes, 0, array, binned=True).nested()

    assert parameters._large_table(shaped(BLOCK_CELLS)) is None
    assert parameters._large_table(shaped(BLOCK_CELLS + 1)) is not None


def test_a_table_at_the_threshold_keeps_the_format_it_had(monkeypatch: pytest.MonkeyPatch) -> None:
    register = _built(monkeypatch, 144, [_assumed(TABLE[False])])
    document = build_register_document(register)
    assert document["_schemaURL"] != REGISTER_SCHEMA_URL_1_5
    assert not [row for row in document["parameters"] if "count" in row]
    assert document["declared"] == len(document["parameters"])


def _record(monkeypatch: pytest.MonkeyPatch) -> Dict[str, Any]:
    return build_register_document(_built(monkeypatch, 143, [_assumed(TABLE[False])]))


@pytest.mark.parametrize(
    "change",
    [
        lambda block: block.update(count=143),
        lambda block: block.update(count=145),
        lambda block: block.update(count=0),
        lambda block: block.update(count=True),
        lambda block: block.update(count="144"),
        lambda block: block.pop("count"),
        lambda block: block.pop("table"),
        lambda block: block.update(table="sha256:ab"),
        lambda block: block.update(value="1"),
        lambda block: block.update(source="default"),
        lambda block: block.update(entry=None),
    ],
)
def test_a_changed_block_is_refused(monkeypatch: pytest.MonkeyPatch, change: Any) -> None:
    document = _record(monkeypatch)
    parse_register(json.dumps(document))
    change(next(row for row in document["parameters"] if "count" in row))
    with pytest.raises(ValueError):
        parse_register(json.dumps(document))


@pytest.mark.parametrize("count", [0, -1, False])
def test_a_block_of_no_cells_is_refused_when_the_totals_still_add_up(
    monkeypatch: pytest.MonkeyPatch, count: Any
) -> None:
    document = _record(monkeypatch)
    block = next(row for row in document["parameters"] if "count" in row)
    if count == -1:
        block["count"] += 1
    document["parameters"].append({**block, "count": count})
    with pytest.raises(ValueError, match="a block states its count"):
        parse_register(json.dumps(document))


def test_a_record_with_a_block_may_list_what_formats_1_2_0_and_1_3_0_added(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    document = _record(monkeypatch)
    document["unused"] = []
    assert parse_register(json.dumps(document)).unused == ()


def test_a_record_of_an_earlier_format_holds_no_block(monkeypatch: pytest.MonkeyPatch) -> None:
    document = _record(monkeypatch)
    document["_schemaURL"] = REGISTER_SCHEMA_URL_1_4
    with pytest.raises(ValueError, match="only a record of format 1-5-0"):
        parse_register(json.dumps(document))
    assert list(Draft202012Validator(SCHEMA_1_4).iter_errors(document))


def test_the_schema_of_1_5_0_adds_the_block_to_1_4_0_and_nothing_else() -> None:
    changed = copy.deepcopy(SCHEMA_1_5)
    del changed["$defs"]["block"]
    changed["properties"]["parameters"]["items"] = {"$ref": "#/$defs/parameter"}
    for key in ("$id", "title", "description"):
        changed[key] = SCHEMA_1_4[key]
    for name in ("declared", "parameters"):
        described = SCHEMA_1_4["properties"][name]["description"]
        changed["properties"][name]["description"] = described
    changed["properties"]["_schemaURL"] = SCHEMA_1_4["properties"]["_schemaURL"]
    assert changed == SCHEMA_1_4
    assert SCHEMA_1_5["$id"] == REGISTER_SCHEMA_URL_1_5
    assert SCHEMA_1_5["properties"]["_schemaURL"]["const"] == REGISTER_SCHEMA_URL_1_5


def test_the_1_5_0_example_beside_the_spec_validates_and_reads_back() -> None:
    text = (SPEC / "parameter-register-1-5-example.json").read_text(encoding="utf-8")
    Draft202012Validator(SCHEMA_1_5).validate(json.loads(text))
    summary = parse_register(text)
    assert summary.block_cells > BLOCK_CELLS


def test_an_entry_that_names_nothing_of_the_table_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for tail in (("nowhere",), ("f~/0", "w~/0", "r00", "deeper")):
        with pytest.raises(FluxError) as refused:
            _built(monkeypatch, 143, [_assumed((*TABLE[False], *tail))])
        assert refused.value.code.code == "FLX-3105"


@pytest.mark.parametrize("tail", [(), ("f~/1",), ("f~/1", "w~/2"), ("f~/1", "w~/2", "r03")])
def test_a_calibrated_entry_in_a_block_is_refused_by_the_table_and_the_row(
    monkeypatch: pytest.MonkeyPatch, tail: Tuple[str, ...]
) -> None:
    digest = "sha256:" + "0" * 64
    entry = {
        "document": "sim",
        "pointer": render_pointer((*TABLE[False], *tail)),
        "source": "calibrated",
        "calibration": {
            "queries": ["q"],
            "before": "0.5",
            "after": "0.76",
            "patch": digest,
            "targets": digest,
            "heldOut": {"profile": digest, "largestGap": "0.01", "tolerance": "0.02"},
            "versions": {"cma": "4.0.0", "sqlglot": "27.0.0", "duckdb": "1.4.0"},
        },
    }
    with pytest.raises(FluxError) as refused:
        _built(monkeypatch, 143, [entry])
    assert refused.value.code.code == "FLX-3717"
    said = str(refused.value)
    assert "levelWeightsGiven" in said and "144" in said
    row = ("", "/f~0~11 in ", "/f~0~11/w~0~12 in ")[min(len(tail), 2)]
    assert f"names {row}the stored table" in said


def test_the_register_of_a_large_table_takes_no_memory_a_cell(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shape = (40, 50, 100)
    table = _table(False, shape)
    at = TABLE[False]
    entries = [_assumed(at), *(_assumed((*at, "f~/3", name)) for name in table.axes[1])]
    tracemalloc.start()
    try:
        register = _built(monkeypatch, 143, entries, table=table)
        text = render_register(register)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert register.declared == 200_000 + 5
    assert len(register.blocks) == 51
    # Listed one by one the cells take about 500 bytes each, a hundred million in all.
    assert peak < 2_000_000, peak
    assert len(text) < 60_000
