# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A stored weight table past the cells the parameter register lists one by one (ADR 0021).

Such a table is a block of the register (format 1-5-0). The tests lower the threshold under a table
of ten thousand cells and run it through every stage; one slow test loads a table of 4,198,400 cells,
past the threshold as it is. ``tests/evidence/test_register_1_5.py`` holds the register itself.
"""

from __future__ import annotations

import json
import tracemalloc
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Tuple

import pytest
import yaml

from flux_engine.calibrate.parameters import resolve_parameters
from flux_engine.core.errors import FluxError
from flux_engine.evidence.pack import verify_evidence
from flux_engine.evidence.register import REGISTER_SCHEMA_URL_1_5
from flux_engine.runtime import resolve_cast
from flux_engine.seam import parameters, store_reader, stored_tables
from flux_engine.seam.parameters import BLOCK_CELLS
from flux_engine.seam.resolve import load_bundle
from flux_engine.stages import _parallel as parallel
from flux_engine.stages import pipeline
from flux_engine.stages.apply import apply
from flux_engine.stages.pipeline import parameter_register_of
from flux_engine.stages.ship import ship
from flux_engine.stages.validate import validate
from flux_engine.stages.verify import verify
from tests.store.wide_table import (
    EXPOSE,
    NAMESPACE,
    SIMULATION,
    TABLE,
    axes_of,
    wide_bundle,
)

pytestmark = pytest.mark.integration

SHAPE = (8, 8, 164)
CELLS = 8 * 8 * 164
ENTRIES: List[Dict[str, Any]] = [
    {
        "document": SIMULATION,
        "pointer": TABLE,
        "source": "assumption",
        "reason": "Weights written for the test.",
    },
    {
        "document": SIMULATION,
        "pointer": f"{TABLE}/p003/c007",
        "source": "default",
        "reason": "The template's row.",
    },
]
KEY = bytes(range(32))


def _threshold(monkeypatch: pytest.MonkeyPatch, cells: int) -> None:
    monkeypatch.setattr(parameters, "BLOCK_CELLS", cells)
    monkeypatch.setattr(stored_tables, "BLOCK_CELLS", cells)


def _run_dir(result: Any) -> Path:
    assert result.success, result.stderr
    return Path(str(result.artifacts["run_dir"]))


def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.skipif(parallel.cpu_jobs() < 2, reason="one CPU: every emit stays in one process")
def test_a_run_with_a_block_has_the_same_bytes_at_one_job_and_at_four(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _threshold(monkeypatch, CELLS - 1)
    bundle = wide_bundle(tmp_path / "bundle", SHAPE, rows=12000, parameters=ENTRIES)
    checked = validate(bundle)
    assert checked.success, checked.stderr
    assert checked.artifacts["simulations"][SIMULATION]["parameters"]["declared"] > CELLS
    one = apply(bundle, state_dir=tmp_path / "one", jobs=1)
    four = apply(bundle, state_dir=tmp_path / "four", jobs=4)
    first, second = _run_dir(one), _run_dir(four)
    assert pipeline.execute(bundle, jobs=4).emit(EXPOSE).processes > 1
    assert one.artifacts["run_digest"] == four.artifacts["run_digest"]
    for name in ("parameter-register.json", f"emits/{EXPOSE}.ndjson"):
        assert (first / name).read_bytes() == (second / name).read_bytes()
    record = _json(first / "parameter-register.json")
    assert record["_schemaURL"] == REGISTER_SCHEMA_URL_1_5
    (descriptor,) = _json(first / "plan.json")["storeBlobs"]
    blocks = [row for row in record["parameters"] if "count" in row]
    assert [(row["pointer"], row["count"], row["source"], row["entry"]) for row in blocks] == [
        (TABLE, CELLS - 164, "assumption", 0),
        (f"{TABLE}/p003/c007", 164, "default", 1),
    ]
    assert {row["table"] for row in blocks} == {descriptor["digest"]}


def test_only_the_register_differs_between_the_two_forms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = wide_bundle(tmp_path / "bundle", SHAPE, parameters=ENTRIES)
    with monkeypatch.context() as listed:
        _threshold(listed, CELLS)
        cells = _run_dir(apply(bundle, state_dir=tmp_path / "cells"))
    with monkeypatch.context() as grouped:
        _threshold(grouped, CELLS - 1)
        blocks = _run_dir(apply(bundle, state_dir=tmp_path / "blocks"))
    rows = f"emits/{EXPOSE}.ndjson"
    assert (cells / rows).read_bytes() == (blocks / rows).read_bytes()
    before, after = _json(cells / "plan.json"), _json(blocks / "plan.json")
    moved = {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)}
    assert moved - {"generated_at"} == {"parameterRegisterDigest", "planDigest"}
    listed_record = _json(cells / "parameter-register.json")
    block_record = _json(blocks / "parameter-register.json")
    assert listed_record["declared"] == block_record["declared"]
    shares = {source: count for source, count in block_record["counts"].items() if count}
    assert shares == {source: n for source, n in listed_record["counts"].items() if n}


def _applied(tmp_path: Path) -> Tuple[Path, Dict[str, Any], Dict[str, Any]]:
    """A bundle with a register, what names its applied run, and what ships it: its rows as the slice."""
    bundle = wide_bundle(tmp_path / "bundle", SHAPE, parameters=ENTRIES)
    result = apply(bundle, state_dir=tmp_path / "state")
    lines = (_run_dir(result) / "emits" / f"{EXPOSE}.ndjson").read_text("utf-8").splitlines()
    names = ["sub_id", "plan", "region", "channel", "tier", "spend", "note"]
    rows = [dict(zip(names, json.loads(line), strict=True)) for line in lines if line[0] == "["]
    committed = tmp_path / "slice.ndjson"
    committed.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    run = {"state_dir": tmp_path / "state", "run_id": str(result.artifacts["run_id"])}
    return bundle, run, {"committed_slice": {EXPOSE: committed.as_uri()}, "signing_key": KEY}


def test_a_run_with_a_block_verifies_and_ships(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _threshold(monkeypatch, CELLS - 1)
    bundle, run, evidence = _applied(tmp_path)
    checked = verify(bundle, **run)
    assert checked.artifacts["parameterRegister"]["declared"] > CELLS
    shipped = ship(bundle, out_dir=tmp_path / "out", **run, **evidence)
    assert shipped.success, shipped.stderr
    assert verify_evidence(shipped.artifacts["archive"]) == 0


def _never_read(store: Path, descriptor: Any) -> bytes:
    raise AssertionError("the store was read")


@pytest.mark.parametrize("name", ["cafe\u0301", "nul\x00"], ids=["not-nfc", "nul"])
def test_a_large_table_with_a_name_the_array_cannot_be_read_under_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    bundle = wide_bundle(tmp_path / "bundle", SHAPE)

    document = yaml.safe_load((bundle / "simulation.flux.yml").read_text("utf-8"))
    columns = document["extensions"][NAMESPACE]["emits"][EXPOSE]["fidelity"]["columns"]
    columns["tier"]["levelWeightsGiven"]["axes"][2][0] = name
    documents = {"s": document}
    with monkeypatch.context() as listed:
        _threshold(listed, CELLS)
        stored_tables.restore_stored_tables(documents, bundle)
    _threshold(monkeypatch, CELLS - 1)
    monkeypatch.setattr(store_reader, "_READER", _never_read)
    with pytest.raises(FluxError) as refused:
        stored_tables.restore_stored_tables(documents, bundle)
    assert refused.value.code.code == "FLX-3105"
    assert "not in Unicode NFC or holds a NUL" in str(refused.value)


def test_the_tables_listed_cell_by_cell_keep_the_total_one_load_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two tables that are each listed are refused together past the threshold; a block is not counted."""
    bundle = wide_bundle(tmp_path / "bundle", SHAPE)
    document = yaml.safe_load((bundle / "simulation.flux.yml").read_text("utf-8"))
    form = document["extensions"][NAMESPACE]["emits"][EXPOSE]["fidelity"]["columns"]["tier"]
    document["extensions"]["x-again"] = {"levelWeightsGiven": form["levelWeightsGiven"]}

    def restore(threshold: int, listed: int) -> Any:
        with monkeypatch.context() as patch:
            _threshold(patch, threshold)
            budget = stored_tables._Budget
            patch.setattr(stored_tables, "_Budget", lambda cells: budget(cells, listed))
            return stored_tables.restore_stored_tables({"s": document}, bundle)

    restore(CELLS, 2 * CELLS)
    with pytest.raises(FluxError) as refused:
        restore(CELLS, 2 * CELLS - 1)
    assert refused.value.code.code == "FLX-3105"
    assert "lists cell by cell past" in str(refused.value)
    restore(CELLS - 1, 0)


def test_one_load_lists_no_more_cells_than_it_did() -> None:
    assert stored_tables._Budget(10**9).listed == BLOCK_CELLS == 4_194_304


def _resolved(bundle: Path, pointer: str) -> Any:
    loaded = load_bundle(bundle)
    register = parameter_register_of(loaded, resolve_cast(loaded.flux_documents))
    assert register is not None
    declared = SimpleNamespace(
        document="simulation.flux.yml",
        pointer=pointer,
        minimum=Fraction(0),
        maximum=Fraction(10**6),
        step=Fraction(1, 1000),
    )
    files = {"simulation.flux.yml": [loaded.flux_documents[SIMULATION]]}
    return resolve_parameters([declared], register=register, flux_files=files)  # type: ignore[list-item]


@pytest.mark.parametrize("tail", ["", "/p001", "/p001/c002", "/p001/c002/t003"])
def test_a_calibration_parameter_in_a_block_is_refused_by_the_table_and_the_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tail: str
) -> None:
    bundle = wide_bundle(tmp_path / "bundle", SHAPE, parameters=ENTRIES)
    _threshold(monkeypatch, CELLS - 1)
    with pytest.raises(FluxError) as refused:
        _resolved(bundle, TABLE + tail)
    assert refused.value.code.code == "FLX-3717"
    said = str(refused.value)
    assert "calibration.parameters[0].pointer" in said and TABLE in said
    row = {"": "", "/p001": "/p001 in "}.get(tail, "/p001/c002 in ")
    assert f"names {row}the stored table" in said


def test_a_calibration_parameter_in_a_table_at_the_threshold_is_read_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = wide_bundle(tmp_path / "bundle", SHAPE, parameters=ENTRIES)
    _threshold(monkeypatch, CELLS)
    (found,) = _resolved(bundle, f"{TABLE}/p001/c002/t003")
    assert found.pointer == f"{TABLE}/p001/c002/t003"
    with pytest.raises(FluxError) as refused:
        _resolved(bundle, f"{TABLE}/p001/c002")
    assert refused.value.code.code == "FLX-3706"


@pytest.mark.slow
def test_a_table_past_the_threshold_is_loaded_and_registered_within_sixteen_bytes_a_cell(
    tmp_path: Path,
) -> None:
    shape = (160, 160, 164)
    cells = 160 * 160 * 164
    assert BLOCK_CELLS < cells < BLOCK_CELLS + 10_000
    assert [len(axis) for axis in axes_of(shape)] == list(shape)
    bundle = wide_bundle(tmp_path / "bundle", shape, parameters=ENTRIES)
    tracemalloc.start()
    try:
        loaded = load_bundle(bundle)
        register = parameter_register_of(loaded, resolve_cast(loaded.flux_documents))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert register is not None
    assert [block.count for block in register.blocks] == [cells - 164, 164]
    assert peak < 16 * cells, f"{peak / cells:.1f} bytes a cell"
