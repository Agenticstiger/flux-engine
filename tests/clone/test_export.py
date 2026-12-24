# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``export_clone``: a clone as of a tick, written as a run directory that ``fluxsim verify`` takes.

Every test reads a clone of the small continuable fleet (``tests/clone/_recorded.py``) with a tracked
column, so the continued history changes levels. The clone has nine one-day ticks.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from flux_engine.clone import export as export_module
from flux_engine.clone import gc as gc_module
from flux_engine.clone import start_clone
from flux_engine.clone.export import CloneExportError, ExportReport, export_clone
from flux_engine.clone.verify import regenerate
from flux_engine.concordance.rule_shares import stored_rows
from flux_engine.core.digest import build_plan_digest, digest_of_document
from flux_engine.core.errors import FluxError
from flux_engine.safeio import json_lines
from flux_engine.stages.layout import RunLayout, run_id_for
from flux_engine.stages.verify import verify
from tests.clone._open_mode import read_as_open_to_others
from tests.clone._recorded import EVENTS, Recorded, build, tracked_model
from tests.clone._stamp import restamp as _restamp
from tests.clone._stamp import stream_file as _stream
from tests.clone.test_verify import VARIANTS
from tests.stages._fleet import HISTORY

pytestmark = pytest.mark.integration

TICKS = 9


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Recorded:
    return build(tmp_path_factory.mktemp("recorded"), **tracked_model())


@pytest.fixture(scope="module")
def clone(recorded: Recorded, tmp_path_factory: pytest.TempPathFactory) -> Path:
    where = tmp_path_factory.mktemp("clones") / "clone"
    start_clone(
        recorded.bundle,
        run_id=recorded.run_id,
        state_dir=recorded.state,
        clone_dir=where,
        ticks=TICKS,
    )
    return where


@pytest.fixture(scope="module")
def exported(
    recorded: Recorded, clone: Path, tmp_path_factory: pytest.TempPathFactory
) -> ExportReport:
    return export_clone(clone, to=tmp_path_factory.mktemp("export"), state_dir=recorded.state)


def _run_dir(report: ExportReport) -> Path:
    return Path(report.run_dir)


def _document(path: Path) -> Dict[str, Any]:
    loaded: Dict[str, Any] = json.loads(path.read_text("utf-8"))
    return loaded


def _verify(recorded: Recorded, report: ExportReport) -> Any:
    state = _run_dir(report).parent.parent
    return verify(recorded.bundle, run_id=report.run_id, state_dir=state)


def _tree(root: Path) -> Dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_the_export_of_a_clone_with_continued_history_verifies(
    recorded: Recorded, clone: Path, exported: ExportReport
) -> None:
    assert exported.through == TICKS
    changed = exported.rows
    assert set(changed) == {EVENTS, HISTORY}
    result = _verify(recorded, exported)
    assert result.exit_code == 0, result.stderr
    assert "not this run's: a clone export" in result.stdout
    assert result.artifacts["rowConformance"]["ok"] is True


def test_the_events_emit_is_genesis_and_the_stored_ticks_byte_for_byte(
    recorded: Recorded, clone: Path, exported: ExportReport
) -> None:
    genesis = RunLayout.for_state_dir(recorded.state, recorded.run_id).emit_path(EVENTS)
    held = genesis.read_bytes()
    for tick in range(1, TICKS + 1):
        held += _stream(clone, tick).read_bytes()
    written = (_run_dir(exported) / "emits" / f"{EVENTS}.ndjson").read_bytes()
    assert written == held
    assert exported.rows[EVENTS] == len(held.splitlines())


def test_the_history_rendered_from_genesis_alone_is_the_recorded_emit(
    recorded: Recorded, clone: Path
) -> None:
    again = regenerate(clone, state_dir=recorded.state, keep_steps=True)
    assert again.report.ok
    layout = RunLayout.for_state_dir(recorded.state, recorded.run_id)
    recorded_bytes = layout.emit_path(HISTORY).read_bytes()
    stream = again.world.streams[0]
    assert export_module.render_history(stream, export_module.genesis_rows(stream)) == (
        recorded_bytes
    )


def test_the_exported_history_decodes_to_the_regenerated_versions(
    recorded: Recorded, clone: Path, exported: ExportReport
) -> None:
    again = regenerate(clone, state_dir=recorded.state)
    pair = again.pairs[0]
    names = list(_document(_run_dir(exported) / f"seam-attestation-{HISTORY}.json")["columns"])
    lines = (_run_dir(exported) / "emits" / f"{HISTORY}.ndjson").read_text("utf-8")
    raw = [json.loads(line) for line in json_lines(lines) if line]
    decoded = stored_rows(pair.model_history, HISTORY, names, raw)
    expected = [row for key in pair.keys for row in pair.chains[key]]
    # A verify numbers no version the clone added: its key is test_export_keys.py's to check.
    counts = pair.stream.chain.versions.counts
    added = [
        version >= int(counts[entity])
        for entity, key in enumerate(pair.keys)
        for version in range(len(pair.chains[key]))
    ]
    assert len(decoded) == len(expected)
    for made, row, unnumbered in zip(decoded, expected, added, strict=True):
        assert made == ({**row, "vehicle_sk": made["vehicle_sk"]} if unnumbered else row)
    genesis = len(
        (RunLayout.for_state_dir(recorded.state, recorded.run_id).emit_path(HISTORY))
        .read_bytes()
        .splitlines()
    )
    assert len(decoded) > genesis, "the continuation made versions"
    assert exported.rows[HISTORY] == len(decoded)


def test_the_run_id_is_the_new_plans_and_is_stable(
    recorded: Recorded, clone: Path, exported: ExportReport, tmp_path: Path
) -> None:
    assert exported.run_id != recorded.run_id
    plan = _document(_run_dir(exported) / "plan.json")
    assert run_id_for(plan["planDigest"]) == exported.run_id
    assert build_plan_digest(plan).ref.value == plan["planDigest"]
    assert plan["clone"] == {
        "cloneId": exported.clone_id,
        "through": TICKS,
        "head": exported.head,
        "leaf": "flux-clone-leaf/1",
        "genesis": digest_of_document(
            _document(RunLayout.for_state_dir(recorded.state, recorded.run_id).run_digest_path),
            subject="runDigest",
        ).value,
    }
    again = export_clone(clone, to=tmp_path / "again", state_dir=recorded.state)
    assert again.run_id == exported.run_id
    # An earlier test in this module verified the first export, and an unpinned run's verify now
    # leaves the scorecard formed against its declarations; an export never carries that file.
    assert "scorecard.json" not in _tree(_run_dir(again))
    kept = {k: v for k, v in _tree(_run_dir(exported)).items() if k != "scorecard.json"}
    assert _tree(_run_dir(again)) == kept


def test_the_receipt_and_the_run_digest_name_the_new_run(
    recorded: Recorded, exported: ExportReport
) -> None:
    receipt = _document(_run_dir(exported) / "receipt.json")
    digest = _document(_run_dir(exported) / "run-digest.json")
    old = _document(RunLayout.for_state_dir(recorded.state, recorded.run_id).receipt_path)
    assert receipt["runId"] == exported.run_id
    assert receipt["planDigest"] == digest["planDigest"]
    assert receipt["declaredGoldenBaseline"] is None
    assert receipt["runDigest"] == exported.run_digest != old["runDigest"]
    assert receipt["emits"][EVENTS]["rows"] == exported.rows[EVENTS]
    unchanged = set(old["emits"]) - {EVENTS, HISTORY}
    assert unchanged
    for name in unchanged:
        assert receipt["emits"][name] == old["emits"][name]


def test_the_lineage_names_the_new_digests(recorded: Recorded, exported: ExportReport) -> None:
    lines = (_run_dir(exported) / "lineage.ndjson").read_text("utf-8").splitlines()
    assert len(lines) == 2
    for line in lines:
        facet = json.loads(line)["run"]["facets"]["flux.determinism"]
        assert facet["planDigest"] == _document(_run_dir(exported) / "plan.json")["planDigest"]
        assert facet["runDigest"] == exported.run_digest


def test_through_below_the_committed_tick(
    recorded: Recorded, clone: Path, exported: ExportReport, tmp_path: Path
) -> None:
    report = export_clone(clone, to=tmp_path / "early", through=4, state_dir=recorded.state)
    assert report.through == 4 and report.run_id != exported.run_id
    layout = RunLayout.for_state_dir(recorded.state, recorded.run_id)
    held = layout.emit_path(EVENTS).read_bytes()
    for tick in range(1, 5):
        held += _stream(clone, tick).read_bytes()
    assert (_run_dir(report) / "emits" / f"{EVENTS}.ndjson").read_bytes() == held
    result = _verify(recorded, report)
    assert result.exit_code == 0, result.stderr


def test_a_stored_tick_the_bundle_does_not_give_is_refused_and_nothing_is_written(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    held = tmp_path / "held"
    shutil.copytree(clone, held)
    tick = next(k for k in range(1, TICKS + 1) if _stream(held, k).read_bytes())
    original = _stream(held, tick).read_bytes()
    level = next(name for name in (b'"truck"]', b'"van"]', b'"sedan"]') if name in original)
    changed = original.replace(level, b'"zzzz"]', 1)
    assert changed != original
    _restamp(held, tick, changed)
    target = tmp_path / "out"
    with pytest.raises(FluxError) as caught:
        export_clone(held, to=target, state_dir=recorded.state)
    assert caught.value.code.code == "FLX-3407"
    assert f"tick {tick}" in str(caught.value) and "zzzz" not in str(caught.value)
    assert not target.exists() or not any(target.rglob("*"))


def test_an_existing_target_run_dir_is_refused(
    recorded: Recorded, clone: Path, exported: ExportReport
) -> None:
    before = _tree(_run_dir(exported))
    with pytest.raises(CloneExportError):
        export_clone(clone, to=_run_dir(exported).parent.parent, state_dir=recorded.state)
    assert _tree(_run_dir(exported)) == before
    leftovers = [p.name for p in _run_dir(exported).parent.parent.iterdir()]
    assert leftovers == ["runs"], "no staging directory is left"


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_a_link_at_the_target_is_refused(
    recorded: Recorded, clone: Path, exported: ExportReport, tmp_path: Path
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    target = tmp_path / "linked"
    (target / "runs").mkdir(parents=True)
    os.symlink(elsewhere, target / "runs" / exported.run_id)
    with pytest.raises(FluxError):
        export_clone(clone, to=target, state_dir=recorded.state)
    assert list(elsewhere.iterdir()) == []
    assert sorted(p.name for p in target.iterdir()) == ["runs"]
    assert sorted(p.name for p in (target / "runs").iterdir()) == [exported.run_id]

    linked_dir = tmp_path / "linked-dir"
    os.symlink(elsewhere, linked_dir)
    with pytest.raises(FluxError):
        export_clone(clone, to=linked_dir, state_dir=recorded.state)
    assert list(elsewhere.iterdir()) == []


def test_what_ship_wrote_and_a_fidelity_record_are_left_out_and_named(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    state = tmp_path / "state"
    shutil.copytree(recorded.state, state)
    run = RunLayout.for_state_dir(state, recorded.run_id).run_dir
    planted = (
        "scorecard.json",
        "EVIDENCE.md",
        "sink-receipts.json",
        f"fidelity-record-{EVENTS}.json",
    )
    for name in planted:
        (run / name).write_text("{}\n", "utf-8")
    report = export_clone(clone, to=tmp_path / "out", state_dir=state)
    assert set(planted) <= set(report.left_out)
    for name in planted:
        assert not (_run_dir(report) / name).exists()
    assert set(report.as_document()["leftOut"]) == set(report.left_out)
    result = _verify(recorded, report)
    assert result.exit_code == 0, result.stderr


def _with_golden(recorded: Recorded, tmp_path: Path) -> Path:
    """A copy of the recorded run's state directory with the recorded run as its golden baseline."""
    state = tmp_path / "state"
    shutil.copytree(recorded.state, state)
    baseline = verify(
        recorded.bundle,
        run_id=recorded.run_id,
        state_dir=state,
        update_golden=True,
        reason="a clone export is checked against this",
    )
    assert baseline.exit_code == 0, baseline.stderr
    return state


def test_the_golden_leg_without_a_record_says_it_is_not_this_runs_and_is_not_a_failure(
    recorded: Recorded, exported: ExportReport
) -> None:
    result = _verify(recorded, exported)
    assert result.exit_code == 0, result.stderr
    assert result.artifacts["golden"]["reason"].startswith("not this run's: a clone export")
    assert result.artifacts["declaredBaselineDrift"] is False
    assert "golden: not this run's: a clone export" in result.stdout
    refused = verify(
        recorded.bundle,
        run_id=exported.run_id,
        state_dir=_run_dir(exported).parent.parent,
        update_golden=True,
        reason="no",
    )
    assert refused.exit_code == 1
    assert "a clone export" in refused.stderr


def test_an_export_is_held_to_the_golden_record_of_the_run_it_continues(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    state = _with_golden(recorded, tmp_path)
    report = export_clone(clone, to=state, state_dir=state)
    result = verify(recorded.bundle, run_id=report.run_id, state_dir=state)
    assert result.exit_code == 0, result.stderr
    golden = result.artifacts["golden"]
    assert golden["reproducibility"] == "not-checked"
    assert "continued emits" in golden["reason"]
    assert set(golden["movedComponents"]) == {f"emits.{name}" for name in report.rows}
    assert report.run_digest != recorded.run_id
    plan = _document(_run_dir(report) / "plan.json")
    assert (
        plan["clone"]["genesis"]
        == digest_of_document(
            _document(RunLayout.for_state_dir(state, recorded.run_id).run_digest_path),
            subject="runDigest",
        ).value
    )


def test_an_export_whose_golden_record_is_another_runs_is_not_reproducible(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    state = _with_golden(recorded, tmp_path)
    golden = (
        state
        / "golden"
        / f"{_document(RunLayout.for_state_dir(state, recorded.run_id).receipt_path)['simulationId']}.json"
    )
    held = _document(golden)
    held["baselineDigest"] = "sha256:" + "00" * 32
    golden.write_text(json.dumps(held), "utf-8")
    report = export_clone(clone, to=state, state_dir=state)
    result = verify(recorded.bundle, run_id=report.run_id, state_dir=state)
    assert result.exit_code == 1
    assert result.artifacts["golden"]["reproducibility"] == "not-reproducible"


def test_an_export_that_moved_an_emit_its_bundle_does_not_continue_is_not_reproducible(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    state = _with_golden(recorded, tmp_path)
    report = export_clone(clone, to=state, state_dir=state)
    path = _run_dir(report) / "run-digest.json"
    document = _document(path)
    still = sorted(set(document["components"]["emits"]) - set(report.rows))
    assert still, "the recorded run has an emit the bundle does not continue"
    document["components"]["emits"][still[0]] = "sha256:" + "04" * 32
    path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", "utf-8")
    result = verify(recorded.bundle, run_id=report.run_id, state_dir=state)
    assert result.exit_code == 1
    golden = result.artifacts["golden"]
    assert golden["reproducibility"] == "not-reproducible"
    assert golden["movedComponents"] == [f"emits.{still[0]}"]


def test_the_document_has_its_shape(clone: Path, exported: ExportReport) -> None:
    document = exported.as_document()
    assert set(document) == {
        "cloneId",
        "through",
        "head",
        "runId",
        "planDigest",
        "runDigest",
        "runDir",
        "rows",
        "leftOut",
        "eventsLeftOut",
        "statisticalAlarms",
    }
    assert document["rows"] == exported.rows
    json.dumps(document)


# -- a stored tick that moves after it was verified -------------------------------------------------


def _swap_after_regenerate(
    monkeypatch: pytest.MonkeyPatch, held: Path, tick: int, data: bytes
) -> None:
    """Make the clone's tick *tick* another, self-consistent one right after the verification returns."""
    real = export_module.regenerate

    def regenerate_then_swap(*args: Any, **kwargs: Any) -> Any:
        found = real(*args, **kwargs)
        _restamp(held, tick, data)
        return found

    monkeypatch.setattr(export_module, "regenerate", regenerate_then_swap)


@pytest.mark.parametrize("bigger", [False, True])
def test_a_tick_swapped_with_its_manifest_after_the_verification_is_refused(
    recorded: Recorded,
    clone: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bigger: bool,
) -> None:
    held = tmp_path / "held"
    shutil.copytree(clone, held)
    tick = next(k for k in range(1, TICKS + 1) if _stream(held, k).read_bytes())
    original = _stream(held, tick).read_bytes()
    first = original.splitlines(keepends=True)[0]
    changed = original + first if bigger else original.replace(b'"', b"'", 1)
    assert changed != original
    _swap_after_regenerate(monkeypatch, held, tick, changed)
    target = tmp_path / "out"
    with pytest.raises(CloneExportError, match="changed while it was exported"):
        export_clone(held, to=target, state_dir=recorded.state)
    assert not target.exists() or not any(target.rglob("*"))


# -- a target another user could change -------------------------------------------------------------


def test_a_target_others_can_write_to_is_refused_and_nothing_is_written(
    recorded: Recorded, clone: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "open"
    target.mkdir(mode=0o700)
    read_as_open_to_others(monkeypatch, target)
    with pytest.raises(CloneExportError, match="not yours alone"):
        export_clone(clone, to=target, state_dir=recorded.state)
    monkeypatch.undo()
    assert list(target.iterdir()) == []


def test_a_runs_folder_others_can_write_to_is_refused(
    recorded: Recorded, clone: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "out"
    (target / "runs").mkdir(parents=True, mode=0o700)
    read_as_open_to_others(monkeypatch, target / "runs")
    with pytest.raises(CloneExportError, match="not yours alone"):
        export_clone(clone, to=target, state_dir=recorded.state)
    monkeypatch.undo()
    assert list((target / "runs").iterdir()) == []
    assert [p.name for p in target.iterdir()] == ["runs"]


def test_a_target_another_user_owns_is_refused(
    recorded: Recorded, clone: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "theirs"
    target.mkdir()
    monkeypatch.setattr(gc_module, "_user", lambda: os.geteuid() + 1)
    with pytest.raises(CloneExportError, match="not yours alone"):
        export_clone(clone, to=target, state_dir=recorded.state)
    assert list(target.iterdir()) == []


# -- every kind of history, and a tick below the committed one --------------------------------------


@pytest.mark.parametrize("name", sorted(VARIANTS))
def test_the_export_of_each_kind_of_history_verifies_at_each_tick(
    name: str, tmp_path: Path
) -> None:
    held = build(tmp_path, name="variant", **VARIANTS[name])
    where = tmp_path / "clone"
    start_clone(held.bundle, run_id=held.run_id, state_dir=held.state, clone_dir=where, ticks=16)
    for through in (3, 9, 16):
        report = export_clone(
            where, to=tmp_path / f"out-{through}", through=through, state_dir=held.state
        )
        assert report.through == through
        result = verify(
            held.bundle, run_id=report.run_id, state_dir=Path(report.run_dir).parent.parent
        )
        assert result.exit_code == 0, (name, through, result.stderr)


# -- two events streams on one history ------------------------------------------------------------


def test_streams_that_disagree_on_one_history_are_not_exported() -> None:
    """One may be behind the other; two that took other steps, or made other versions of the same, are not of one chain."""

    def pair(steps: List[str], value: int) -> Any:
        chains = {("a",): [{"v": value}]}
        return SimpleNamespace(history_id="h", keys=[("a",)], applied={0: steps}, chains=chains)

    shared = export_module._shared_history([pair(["s", "t"], 2), pair(["s"], 1)])
    assert shared.steps == {0: ["s"]} and shared.chains == {("a",): [{"v": 1}]}
    for other in (pair(["u", "t"], 1), pair(["s"], 2)):
        with pytest.raises(CloneExportError, match="do not agree"):
            export_module._shared_history([pair(["s"], 1), other])


# -- the folders an export makes, whatever the umask --------------------------------------------------


def _mode(path: Path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


def test_the_folders_an_export_makes_are_owner_only_whatever_the_umask(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    before = os.umask(0o002)
    try:
        first = export_clone(clone, to=tmp_path / "a" / "out", state_dir=recorded.state)
        second = export_clone(clone, to=tmp_path / "a" / "out", through=4, state_dir=recorded.state)
    finally:
        os.umask(before)
    assert first.run_id != second.run_id
    for folder in (tmp_path / "a", tmp_path / "a" / "out", tmp_path / "a" / "out" / "runs"):
        assert _mode(folder) & 0o077 == 0, folder
    assert _mode(Path(first.run_dir)) == 0o700


# -- a target inside what the export reads -----------------------------------------------------------


def test_a_target_equal_to_or_inside_the_clone_directory_is_refused(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    held = tmp_path / "held"
    shutil.copytree(clone, held)
    before = _tree(held)
    for target in (held, held / "segments", held / "new" / "deeper"):
        with pytest.raises(CloneExportError, match="inside the clone directory"):
            export_clone(held, to=target, state_dir=recorded.state)
    assert _tree(held) == before
    assert not (held / "new").exists()


def test_a_target_equal_to_or_inside_the_recorded_run_is_refused(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    state = tmp_path / "state"
    shutil.copytree(recorded.state, state)
    run = RunLayout.for_state_dir(state, recorded.run_id).run_dir
    before = _tree(run)
    for target in (run, run / "emits", run / "inner"):
        with pytest.raises(CloneExportError, match="inside the recorded run"):
            export_clone(clone, to=target, state_dir=state)
    assert _tree(run) == before


def test_a_target_the_user_cannot_write_is_a_named_refusal(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root can write anywhere")
    shut = tmp_path / "shut"
    shut.mkdir()
    shut.chmod(0o500)
    try:
        with pytest.raises(CloneExportError, match="cannot be written") as caught:
            export_clone(clone, to=shut / "out", state_dir=recorded.state)
    finally:
        shut.chmod(0o700)
    assert not isinstance(caught.value, OSError)
    assert list(shut.iterdir()) == []


# -- a folder that appears at the create step ---------------------------------------------------------


def test_a_target_another_user_makes_while_the_export_runs_is_refused(
    recorded: Recorded, clone: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "out"
    real = os.mkdir
    real_safe = export_module.safe_folder
    made: List[os.stat_result] = []

    def other_user_wins(path: Any, *args: Any, **kwargs: Any) -> None:
        if Path(path) == target:
            real(path, 0o700)
            made.append(os.lstat(path))
            raise FileExistsError(path)
        real(path, *args, **kwargs)

    def others_can_write(info: os.stat_result) -> bool:
        # The folder the other user made is read as one others can write to; no real folder is
        # opened to them.
        if made and (info.st_dev, info.st_ino) == (made[0].st_dev, made[0].st_ino):
            return False
        return real_safe(info)

    monkeypatch.setattr(os, "mkdir", other_user_wins)
    monkeypatch.setattr(export_module, "safe_folder", others_can_write)
    with pytest.raises(CloneExportError, match="not yours alone"):
        export_clone(clone, to=target, state_dir=recorded.state)
    assert made
    assert list(target.iterdir()) == []


# -- the recorded run is the one that was verified ---------------------------------------------------


@pytest.mark.parametrize("which", ["run-digest.json", "plan.json"])
def test_a_recorded_file_swapped_after_the_verification_is_refused(
    recorded: Recorded,
    clone: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    which: str,
) -> None:
    state = tmp_path / "state"
    shutil.copytree(recorded.state, state)
    layout = RunLayout.for_state_dir(state, recorded.run_id)
    real = export_module.regenerate

    def regenerate_then_swap(*args: Any, **kwargs: Any) -> Any:
        found = real(*args, **kwargs)
        path = layout.run_dir / which
        document = json.loads(path.read_text("utf-8"))
        document["swapped"] = True
        path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", "utf-8")
        return found

    monkeypatch.setattr(export_module, "regenerate", regenerate_then_swap)
    target = tmp_path / "out"
    with pytest.raises(CloneExportError, match="changed while it was exported"):
        export_clone(clone, to=target, state_dir=state)
    assert not target.exists() or not any(target.rglob("*"))


def _on_a_case_insensitive_volume(path: Path) -> bool:
    probe = path / "CaseProbe"
    probe.mkdir()
    try:
        return (path / "caseprobe").exists()
    finally:
        probe.rmdir()


def test_a_target_spelled_in_another_letter_case_is_still_inside_the_clone(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    if not _on_a_case_insensitive_volume(tmp_path):
        pytest.skip("this volume tells letter cases apart")
    held = tmp_path / "Held"
    shutil.copytree(clone, held)
    before = _tree(held)
    spelled = tmp_path / "hELD" / "out"
    with pytest.raises(CloneExportError, match="inside the clone directory"):
        export_clone(held, to=spelled, state_dir=recorded.state)
    assert _tree(held) == before
    assert not (held / "out").exists()
