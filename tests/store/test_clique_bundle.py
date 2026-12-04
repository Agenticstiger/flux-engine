# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A large conditional weight table goes to the bundle's store at init and is read back at load.

Pinned here: a table of at least ``STORE_MIN_CELLS`` cells is written as axes, a scale and a
descriptor, its blob is in ``<bundle>/store/``, and a run of that bundle draws the rows, and carries
the generator digest, of the same profile written with the table inline; the digests do not depend
on ``--jobs`` or on where the bundle is; a changed blob or a changed descriptor is refused or moves
the input digest; a table that cannot be stored exactly stays in the file.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy
import pytest
import yaml

from flux_engine.author import stored
from flux_engine.cli._init import run_init
from flux_engine.core.errors import FluxError
from flux_engine.seam.resolve import load_bundle
from flux_engine.stages.apply import apply
from flux_engine.store import CLIQUE_TABLE, decode_clique_table, encode_clique_table, write_blob
from flux_engine.store.weights import decimal_text, flatten, rebuild, shape_of
from tests.author import rank_profile as rp

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("beyond_the_lifetime_budget")]

NAMESPACE = "com.agentics.flux/1"
ROWS = 2000
EDGES = [str(edge) for edge in range(0, 2401, 6)]


def _written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, inline: bool) -> Path:
    """The bundle init writes for a clique of 400 bins by 3 levels, with its table inline or stored."""
    if inline:
        monkeypatch.setattr(stored, "STORE_MIN_CELLS", 10**9)
    data = rp.rows(3000)
    document = rp.profile(data, {}, rows=ROWS)
    rp.add_clique(document, data, ["balance", "region"], edges={"balance": EDGES})
    (tmp_path / "ledger.fluid.yaml").write_text(rp.CONTRACT, encoding="utf-8")
    (tmp_path / "ledger.profile.json").write_text(json.dumps(document), encoding="utf-8")
    result = run_init(
        str(tmp_path / "bundle"),
        contract=str(tmp_path / "ledger.fluid.yaml"),
        profile=str(tmp_path / "ledger.profile.json"),
    )
    assert result.exit_code == 0, result.stderr
    return tmp_path / "bundle"


def _simulation(bundle: Path) -> Dict[str, Any]:
    loaded = yaml.safe_load((bundle / "simulation.flux.yml").read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _column(bundle: Path) -> Dict[str, Any]:
    block = _simulation(bundle)["extensions"][NAMESPACE]
    column: Dict[str, Any] = block["emits"]["account"]["fidelity"]["columns"]["region"]
    return column


def _applied(
    bundle: Path, state: Path, jobs: int = 1, profile: Path | None = None
) -> Tuple[Any, bytes]:
    result = apply(bundle, state_dir=state, profile=profile, jobs=jobs)
    assert result.success, result.stderr
    run_dir = Path(str(result.artifacts["run_dir"]))
    return result, (run_dir / "emits" / "account.ndjson").read_bytes()


@pytest.fixture
def stored_bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "stored").mkdir()
    return _written(tmp_path / "stored", monkeypatch, inline=False)


def test_a_large_table_is_written_as_a_descriptor_and_a_blob(stored_bundle: Path) -> None:
    table = _column(stored_bundle)["levelWeightsGiven"]
    assert set(table) == {"axes", "scale", "table"}
    assert table["axes"][0] == EDGES[:-1] and table["axes"][1] == ["east", "north", "west"]
    descriptor = table["table"]
    assert descriptor["mediaType"] == CLIQUE_TABLE
    blob = stored_bundle / "store" / "blobs" / "sha256" / descriptor["digest"].split(":")[1]
    assert blob.stat().st_size == descriptor["size"]
    assert (stored_bundle / "store" / "oci-layout").is_file()
    assert (stored_bundle / "store" / "index.json").is_file()
    assert len((stored_bundle / "simulation.flux.yml").read_bytes()) < 1024 * 1024


def test_a_run_of_the_stored_bundle_draws_the_rows_of_the_inline_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    on_disk = _written(tmp_path / "a", monkeypatch, inline=False)
    with monkeypatch.context() as inline_context:
        inline = _written(tmp_path / "b", inline_context, inline=True)
    assert "axes" not in _column(inline)["levelWeightsGiven"]
    first, rows = _applied(
        on_disk, tmp_path / "state-a", profile=tmp_path / "a" / "ledger.profile.json"
    )
    second, same = _applied(
        inline, tmp_path / "state-b", profile=tmp_path / "b" / "ledger.profile.json"
    )
    assert rows == same and rows
    plans = [
        json.loads((Path(str(r.artifacts["run_dir"])) / "plan.json").read_text(encoding="utf-8"))
        for r in (first, second)
    ]
    assert plans[0]["emits"]["account"]["G"] == plans[1]["emits"]["account"]["G"]
    assert [blob["mediaType"] for blob in plans[0]["storeBlobs"]] == [CLIQUE_TABLE]
    assert "storeBlobs" not in plans[1]


def test_the_run_digest_does_not_depend_on_jobs(tmp_path: Path, stored_bundle: Path) -> None:
    profile = stored_bundle.parent / "ledger.profile.json"
    one, rows_one = _applied(stored_bundle, tmp_path / "s1", 1, profile)
    four, rows_four = _applied(stored_bundle, tmp_path / "s4", 4, profile)
    assert one.artifacts["run_digest"] == four.artifacts["run_digest"]
    assert rows_one == rows_four


def test_a_copy_of_the_bundle_elsewhere_has_the_same_digests(
    tmp_path: Path, stored_bundle: Path
) -> None:
    profile = stored_bundle.parent / "ledger.profile.json"
    elsewhere = tmp_path / "elsewhere" / "copy"
    shutil.copytree(stored_bundle, elsewhere)
    here, rows = _applied(stored_bundle, tmp_path / "s1", profile=profile)
    there, copied = _applied(elsewhere, tmp_path / "s2", profile=profile)
    assert here.artifacts["run_digest"] == there.artifacts["run_digest"]
    assert here.artifacts["pipeline"].input_digest == there.artifacts["pipeline"].input_digest
    assert rows == copied


def test_a_flipped_byte_in_the_blob_is_refused(stored_bundle: Path) -> None:
    descriptor = _column(stored_bundle)["levelWeightsGiven"]["table"]
    blob = stored_bundle / "store" / "blobs" / "sha256" / descriptor["digest"].split(":")[1]
    data = bytearray(blob.read_bytes())
    data[-1] ^= 1
    blob.write_bytes(bytes(data))
    with pytest.raises(FluxError) as refused:
        load_bundle(stored_bundle)
    assert refused.value.code.code == "FLX-3801"


def test_a_stored_table_is_refused_when_no_store_reader_is_registered(
    stored_bundle: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.seam import store_reader

    monkeypatch.setattr(store_reader, "_READER", None)
    with pytest.raises(FluxError) as refused:
        load_bundle(stored_bundle)
    assert refused.value.code.code == "FLX-3105"
    assert "no store reader is available" in str(refused.value)


def test_another_blob_in_the_descriptor_is_another_input_digest(
    tmp_path: Path, stored_bundle: Path
) -> None:
    profile = stored_bundle.parent / "ledger.profile.json"
    before, _ = _applied(stored_bundle, tmp_path / "s1", profile=profile)
    path = stored_bundle / "simulation.flux.yml"
    document = _simulation(stored_bundle)
    form = document["extensions"][NAMESPACE]["emits"]["account"]["fidelity"]["columns"]["region"][
        "levelWeightsGiven"
    ]
    store = stored_bundle / "store"
    from flux_engine.store import read_blob

    cells = numpy.array(
        decode_clique_table(read_blob(store, form["table"]), [len(axis) for axis in form["axes"]])
    )
    cells[5, [0, 1]] = cells[5, [1, 0]]
    form["table"] = write_blob(store, CLIQUE_TABLE, encode_clique_table(cells)).as_document()
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    after, _ = _applied(stored_bundle, tmp_path / "s2", profile=profile)
    assert before.artifacts["pipeline"].input_digest != after.artifacts["pipeline"].input_digest


@pytest.mark.parametrize(
    "change",
    [
        lambda form: form.update(scale=19),
        lambda form: form.update(scale=True),
        lambda form: form["axes"][1].__setitem__(1, "east"),
        lambda form: form["axes"].pop(),
        lambda form: form["table"].update(mediaType="text/markdown"),
    ],
)
def test_a_malformed_stored_form_is_refused(stored_bundle: Path, change: Any) -> None:
    document = _simulation(stored_bundle)
    column = document["extensions"][NAMESPACE]["emits"]["account"]["fidelity"]["columns"]["region"]
    change(column["levelWeightsGiven"])
    (stored_bundle / "simulation.flux.yml").write_text(
        yaml.safe_dump(document, sort_keys=False), encoding="utf-8"
    )
    with pytest.raises(FluxError):
        load_bundle(stored_bundle)


# ---------------------------------------------------------------------------
# What is stored, and what stays in the file
# ---------------------------------------------------------------------------


def _levels(parents: int, size: int, text: str = "0.25") -> Dict[str, Any]:
    leaf = {f"l{n}": text for n in range(size)}
    if parents == 1:
        return {f"p{n}": dict(leaf) for n in range(size * 4)}
    return {f"p{n}": {f"q{m}": dict(leaf) for m in range(size)} for n in range(size * 4)}


def test_a_table_over_the_floor_is_stored_and_reads_back_as_it_was() -> None:
    table = _levels(2, 16, "0.0625")
    simulation = {
        "extensions": {
            "x": {"emits": {"a": {"fidelity": {"columns": {"c": {"levelWeightsGiven": table}}}}}}
        }
    }
    rewritten, files = stored.externalise_tables(simulation)
    form = rewritten["extensions"]["x"]["emits"]["a"]["fidelity"]["columns"]["c"][
        "levelWeightsGiven"
    ]
    assert form["scale"] == 4 and len(form["axes"]) == 3
    assert [entry.name.split("/")[0] for entry in files] == ["store"] * 3
    axes = form["axes"]
    shape = shape_of(table, binned=False)
    assert shape == axes
    scale, array = flatten(table, axes, binned=False) or (0, None)
    assert rebuild(axes, scale, array, binned=False) == table  # type: ignore[arg-type]


def test_a_table_with_more_than_eighteen_places_stays_inline() -> None:
    table = _levels(1, 16, "0." + "1" * 19)
    simulation = {"extensions": {"x": {"c": {"levelWeightsGiven": table}}}}
    rewritten, files = stored.externalise_tables(simulation)
    assert rewritten == simulation and files == ()


@pytest.mark.parametrize("text", ["0.50", "+0.5", "1e-3", "-1", ".5", 1])
def test_a_text_that_is_not_the_canonical_spelling_keeps_the_table_inline(text: Any) -> None:
    table = _levels(1, 16)
    table["p0"]["l0"] = text
    simulation = {"extensions": {"x": {"c": {"levelWeightsGiven": table}}}}
    rewritten, files = stored.externalise_tables(simulation)
    assert rewritten == simulation and files == ()


def test_a_table_below_the_floor_stays_inline() -> None:
    table = _levels(1, 4)
    simulation = {"extensions": {"x": {"c": {"levelWeightsGiven": table}}}}
    rewritten, files = stored.externalise_tables(simulation)
    assert rewritten == simulation and files == ()


def test_a_table_that_is_not_dense_stays_inline() -> None:
    table = _levels(1, 16)
    del table["p3"]["l2"]
    simulation = {"extensions": {"x": {"c": {"levelWeightsGiven": table}}}}
    rewritten, files = stored.externalise_tables(simulation)
    assert rewritten == simulation and files == ()


def test_a_binned_table_reads_back_as_a_list_of_texts_per_row() -> None:
    table = {f"{n}": ["0.5", "0.25", "0.25"] * 20 for n in range(30)}
    axes = shape_of(table, binned=True)
    assert axes is not None and axes[-1][-1] == "59"
    flat = flatten(table, axes, binned=True)
    assert flat is not None
    assert rebuild(axes, flat[0], flat[1], binned=True) == table


def test_a_weight_is_spelled_as_the_inline_form_spells_it() -> None:
    assert [decimal_text(cell, 3) for cell in (0, 5, 50, 1000, 1234)] == [
        "0",
        "0.005",
        "0.05",
        "1",
        "1.234",
    ]
    assert decimal_text(7, 0) == "7"


def test_the_seam_loads_neither_the_store_reader_nor_secrets() -> None:
    """Importing the seam's stored-table module leaves the file reader, the writer and secrets unloaded."""
    import subprocess
    import sys

    script = (
        "import sys; import flux_engine.seam.stored_tables; "
        "print(sorted(m for m in ('flux_engine.store.blobs', 'secrets') if m in sys.modules))"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "[]"


def test_loading_a_bundle_with_no_stored_table_does_not_import_numpy() -> None:
    import subprocess
    import sys

    fixture = Path(__file__).resolve().parents[1] / "fixtures" / "consumers" / "bundle"
    script = (
        "import sys; from flux_engine.seam.resolve import load_bundle; "
        f"load_bundle({str(fixture)!r}); print('numpy' in sys.modules)"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "False"


def _evidence_of(bundle: Path, state: Path, tmp_path: Path) -> Tuple[str, Dict[str, Any]]:
    """EVIDENCE.md of a shipped run of *bundle*, and the plan that run recorded."""
    from flux_engine.stages.layout import RunLayout
    from flux_engine.stages.ship import ship
    from tests.stages.test_ship_conditions_evidence import _KEY, _slice_of

    # The committed state is padded to records.max, so a bound of a billion would make ship hash a
    # billion leaves a column.
    simulation = bundle / "simulation.flux.yml"
    text = simulation.read_text(encoding="utf-8")
    assert text.count("max: 1000000000") == 1
    simulation.write_text(text.replace("max: 1000000000", "max: 4096"), encoding="utf-8")
    profile = bundle.parent / "ledger.profile.json"
    applied = apply(bundle, state_dir=state, profile=profile)
    assert applied.success, applied.stderr
    run_id = str(applied.artifacts["run_id"])
    layout = RunLayout.for_state_dir(state, run_id)
    shipped = ship(
        bundle,
        run_id=run_id,
        out_dir=tmp_path / "dist",
        state_dir=state,
        profile=profile,
        committed_slice={"account": _slice_of(layout, "account", tmp_path / "slice.ndjson")},
        signing_key=_KEY,
    )
    assert shipped.success, shipped.stderr
    plan = json.loads((layout.run_dir / "plan.json").read_text(encoding="utf-8"))
    return (layout.run_dir / "EVIDENCE.md").read_text(encoding="utf-8"), plan


@pytest.mark.slow
def test_the_evidence_names_every_blob_the_run_read(tmp_path: Path, stored_bundle: Path) -> None:
    text, plan = _evidence_of(stored_bundle, tmp_path / "state", tmp_path)
    assert plan["storeBlobs"]
    for blob in plan["storeBlobs"]:
        assert blob["digest"] in text
        assert blob["mediaType"] in text
        assert f"`{blob['size']}` bytes" in text
    assert "Read from the bundle's store" in text


def test_the_reproducibility_section_names_each_blob_and_is_unchanged_without_one() -> None:
    from flux_engine.api.verdict import Reproducibility
    from flux_engine.evidence.report import render_reproducibility_section

    blob = {"mediaType": CLIQUE_TABLE, "digest": "sha256:" + "ab" * 32, "size": 9728}
    plain = render_reproducibility_section(Reproducibility.REPRODUCIBLE)
    assert render_reproducibility_section(Reproducibility.REPRODUCIBLE, (), ()) == plain
    named = render_reproducibility_section(Reproducibility.REPRODUCIBLE, (), (blob,))
    assert named.startswith(plain + "\n\n")
    assert "Read from the bundle's store" in named
    assert f"`{CLIQUE_TABLE}`, `{blob['digest']}`, `9728` bytes" in named


def _store_files(bundle: Path) -> Dict[str, bytes]:
    root = bundle / "store"
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_a_calibrated_bundle_keeps_the_store_of_its_input(
    tmp_path: Path, stored_bundle: Path
) -> None:
    pytest.importorskip("sqlglot")
    pytest.importorskip("duckdb")
    from flux_engine.calibrate.bundle import HeldOutEvidence, write_calibrated_bundle
    from flux_engine.seam.profile import load_profile

    profile = load_profile(stored_bundle.parent / "ledger.profile.json")
    written = write_calibrated_bundle(
        stored_bundle,
        tmp_path / "calibrated",
        parameters=[],
        operations=[],
        queries=[],
        patch="sha256:" + "1" * 64,
        targets=profile.digest.value,
        held_out=HeldOutEvidence(
            profile="sha256:" + "3" * 64, largest_gap="0.011", tolerance="0.02"
        ),
        versions={},
        profile_document=profile.document,
    )
    assert _store_files(written.path) == _store_files(stored_bundle) != {}
    load_bundle(written.path)


def test_a_candidate_bundle_of_a_fit_holds_the_store_of_its_input(
    tmp_path: Path, stored_bundle: Path
) -> None:
    pytest.importorskip("sqlglot")
    pytest.importorskip("duckdb")
    from types import SimpleNamespace

    from flux_engine.calibrate.fit import _candidate_files, _Evaluator

    files = _candidate_files(SimpleNamespace(loaded=load_bundle(stored_bundle)), stored_bundle)  # type: ignore[arg-type]
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    _Evaluator._write_candidate(
        SimpleNamespace(bundle_files=files, locations={}, parameters=()),  # type: ignore[arg-type]
        candidate,
        (),
    )
    assert _store_files(candidate) == _store_files(stored_bundle) != {}
    load_bundle(candidate)


def _with_cap(monkeypatch: pytest.MonkeyPatch, module: Any, cap: int) -> None:
    import dataclasses

    from flux_engine.store import MEDIA_TYPES

    row = dataclasses.replace(MEDIA_TYPES[CLIQUE_TABLE], cap=cap)
    monkeypatch.setattr(module, "MEDIA_TYPES", {CLIQUE_TABLE: row})


def test_a_table_whose_blob_would_pass_the_cap_stays_inline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table = _levels(2, 16, "0.0625")  # 16384 cells, a blob of a little over 131072 bytes
    simulation = {"extensions": {"x": {"c": {"levelWeightsGiven": table}}}}
    with monkeypatch.context() as small:
        _with_cap(small, stored, 131_072)
        rewritten, files = stored.externalise_tables(simulation)
    assert rewritten == simulation and files == ()
    with monkeypatch.context() as roomy:
        _with_cap(roomy, stored, 131_072 + 1024)
        rewritten, files = stored.externalise_tables(simulation)
    assert rewritten != simulation and files


def test_a_stored_form_with_more_cells_than_the_cap_holds_is_refused_before_the_store_is_read(
    stored_bundle: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.seam import store_reader, stored_tables

    reads = []

    def reader(store: Path, descriptor: Any) -> bytes:
        reads.append(descriptor)
        raise AssertionError("the store was read")

    _with_cap(monkeypatch, stored_tables, 9700)  # the cells are 9600 bytes, the blob 9728
    monkeypatch.setattr(store_reader, "_READER", reader)
    with pytest.raises(FluxError) as refused:
        load_bundle(stored_bundle)
    assert refused.value.code.code == "FLX-3105"
    assert "more cells than the store holds" in str(refused.value)
    assert reads == []


def test_a_refused_overlay_leaves_no_store_in_a_directory_that_was_there(
    tmp_path: Path,
) -> None:
    data = rp.rows(3000)
    document = rp.profile(data, {}, rows=ROWS)
    rp.add_clique(document, data, ["balance", "region"], edges={"balance": EDGES})
    contract = tmp_path / "ledger.fluid.yaml"
    contract.write_text(rp.CONTRACT, encoding="utf-8")
    profile = tmp_path / "ledger.profile.json"
    profile.write_text(json.dumps(document), encoding="utf-8")
    overlays = []
    for name in ("first", "second"):
        path = tmp_path / f"{name}.yml"
        path.write_text(
            f"name: {name}\npatch:\n  tables:\n    account:\n      rowCount: 1500\n",
            encoding="utf-8",
        )
        overlays.append(str(path))
    root = tmp_path / "bundles"
    (root / "first").mkdir(parents=True)
    (root / "second").mkdir()
    (root / "second" / "held.txt").write_text("mine", encoding="utf-8")

    def init() -> Any:
        return run_init(
            str(root),
            contract=str(contract),
            profile=str(profile),
            overlays=tuple(overlays),
        )

    refused = init()
    assert refused.exit_code == 1 and "is not empty" in refused.stderr
    assert list((root / "first").iterdir()) == []
    (root / "second" / "held.txt").unlink()
    again = init()
    assert again.exit_code == 0, again.stderr
    assert (root / "first" / "store" / "oci-layout").is_file()


def test_a_candidate_bundle_holds_only_the_blobs_its_documents_cite(
    tmp_path: Path, stored_bundle: Path
) -> None:
    from types import SimpleNamespace

    from flux_engine.calibrate.fit import _candidate_files

    loaded = load_bundle(stored_bundle)
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"not part of the bundle")
    (stored_bundle / "store" / "extra.txt").write_bytes(b"a stray file")
    (stored_bundle / "store" / "blobs" / "sha256" / ("0" * 64)).symlink_to(outside)
    files = _candidate_files(SimpleNamespace(loaded=loaded), stored_bundle)  # type: ignore[arg-type]
    stored = sorted(name for name in files if name.startswith("store/"))
    cited = sorted(f"store/blobs/sha256/{blob['digest'][7:]}" for blob in loaded.store_blobs)
    assert stored == sorted(["store/index.json", "store/oci-layout", *cited])
    assert b"not part of the bundle" not in b"".join(files.values())


def test_a_candidate_bundle_is_refused_when_a_cited_blob_is_a_link(
    tmp_path: Path, stored_bundle: Path
) -> None:
    from types import SimpleNamespace

    from flux_engine.calibrate.fit import _candidate_files

    loaded = load_bundle(stored_bundle)
    blob = stored_bundle / "store" / "blobs" / "sha256" / loaded.store_blobs[0]["digest"][7:]
    moved = tmp_path / "moved"
    blob.rename(moved)
    blob.symlink_to(moved)
    with pytest.raises(FluxError) as caught:
        _candidate_files(SimpleNamespace(loaded=loaded), stored_bundle)  # type: ignore[arg-type]
    assert caught.value.code.code == "FLX-3801"


def _stored_form(node: Any) -> Any:
    """The first ``(key, form)`` of a stored table under *node*, or ``None``."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("levelWeightsGiven", "binWeightsGiven") and isinstance(value, dict):
                if set(value) == {"axes", "scale", "table"}:
                    return key, value
            found = _stored_form(value)
            if found is not None:
                return found
    if isinstance(node, list):
        for item in node:
            found = _stored_form(item)
            if found is not None:
                return found
    return None


def test_a_blob_cited_again_past_the_cells_one_load_holds_is_refused_before_it_is_read_again(
    stored_bundle: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.seam import store_reader, stored_tables

    simulation = stored_bundle / "simulation.flux.yml"
    document = yaml.safe_load(simulation.read_text(encoding="utf-8"))
    found = _stored_form(document["extensions"])
    assert found is not None
    key, form = found
    document["extensions"]["x-again"] = {key: form}
    simulation.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    read, decode = store_reader.registered()  # type: ignore[misc]
    reads: List[Any] = []

    def counted(store: Path, descriptor: Any) -> bytes:
        reads.append(descriptor)
        return read(store, descriptor)

    # One table is 1200 cells in a blob of 9728 bytes; a cap of 12000 bytes holds 1500 cells a load.
    _with_cap(monkeypatch, stored_tables, 12000)
    monkeypatch.setattr(store_reader, "_READER", counted)
    with pytest.raises(FluxError) as refused:
        load_bundle(stored_bundle)
    assert refused.value.code.code == "FLX-3105"
    assert "past the cells one load holds" in str(refused.value)
    assert len(reads) == 1
