# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``ship`` does not write an archive that the archive's own verification refuses.

``flux_spec`` reads an archive only inside two caps: the bytes its members declare together, and how
many members it has. Its packer checks neither, so ``ship`` once reported success for a run past
them. The tests set a cap in both places that read it. At the exact size of an archive that was packed
and at one below, the refusal and the verification have to change their answer together.
"""

from __future__ import annotations

import shutil
import tarfile
from pathlib import Path
from typing import Any, Dict, Tuple

import flux_spec.bundle as flux_spec_bundle
import pytest

from flux_engine.cli import main
from flux_engine.evidence import pack as evidence_pack
from flux_engine.evidence.pack import verify_evidence
from flux_engine.spec import bundle as spec_bundle
from flux_engine.stages.apply import apply
from flux_engine.stages.ship import ship

pytestmark = pytest.mark.integration

STARTER = Path(__file__).resolve().parents[2] / "flux_engine" / "starter" / "bundle"


@pytest.fixture(scope="module")
def applied(tmp_path_factory: pytest.TempPathFactory) -> Dict[str, Any]:
    """The starter bundle's applied run, as ``ship`` is told of it."""
    state = tmp_path_factory.mktemp("state")
    result = apply(STARTER, state_dir=state)
    assert result.success, result.stderr
    return {"state_dir": state, "run_id": str(result.artifacts["run_id"])}


@pytest.fixture(scope="module")
def shipped(applied: Dict[str, Any], tmp_path_factory: pytest.TempPathFactory) -> Path:
    result = ship(STARTER, out_dir=tmp_path_factory.mktemp("whole"), **applied)
    assert result.success, result.stderr
    return Path(str(result.artifacts["archive"]))


def _held(archive: Path) -> Tuple[int, int]:
    """The bytes an archive's members declare together, and how many members it has."""
    with tarfile.open(archive, "r:gz") as tar:
        sizes = [member.size for member in tar]
    return sum(sizes), len(sizes)


def _cap(monkeypatch: pytest.MonkeyPatch, name: str, value: int) -> None:
    for module in (spec_bundle, flux_spec_bundle):
        monkeypatch.setattr(module, name, value)


@pytest.mark.parametrize("cap", ["MAX_BUNDLE_BYTES", "MAX_MEMBERS"])
def test_ship_refuses_exactly_what_verification_refuses(
    applied: Dict[str, Any],
    shipped: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cap: str,
) -> None:
    size, members = _held(shipped)
    held = size if cap == "MAX_BUNDLE_BYTES" else members

    _cap(monkeypatch, cap, held)
    assert verify_evidence(shipped) == 0
    fits = ship(STARTER, out_dir=tmp_path / "fits", **applied)
    assert fits.success, fits.stderr

    _cap(monkeypatch, cap, held - 1)
    assert verify_evidence(shipped) == 1
    refused = ship(STARTER, out_dir=tmp_path / "past", **applied)
    assert refused.exit_code == 1 and not refused.success
    assert "archive" not in refused.artifacts
    # One below is reached only with the manifest, which the packer has written by then: what it
    # printed of its success is not repeated.
    assert "[ok]" not in refused.stderr
    assert not (tmp_path / "past").exists()


def test_the_refusal_states_the_size_the_cap_and_the_largest_files(
    applied: Dict[str, Any], shipped: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    size, _ = _held(shipped)
    _cap(monkeypatch, "MAX_BUNDLE_BYTES", size - 1)
    refused = ship(STARTER, out_dir=tmp_path / "past", **applied)
    (problem,) = refused.artifacts["problems"]
    assert problem in refused.stderr
    assert f"{size:,} bytes, above the {size - 1:,}" in problem
    with tarfile.open(shipped, "r:gz") as tar:
        files = sorted((-member.size, member.name.split("/", 1)[1]) for member in tar)
    named = ", ".join(f"{name} ({-size:,} bytes)" for size, name in files[:3])
    assert problem.endswith(f"its largest files are {named}")


def test_a_run_past_both_caps_is_told_of_both(
    applied: Dict[str, Any], shipped: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, members = _held(shipped)
    for cap in ("MAX_BUNDLE_BYTES", "MAX_MEMBERS"):
        _cap(monkeypatch, cap, 1)
    refused = ship(STARTER, out_dir=tmp_path / "past", **applied)
    number, size = refused.artifacts["problems"]
    # The manifest is not written yet: it is counted as a file, and its size is not known.
    assert f"would hold {members:,} files, above the 1 " in number
    assert "would hold at least " in size and "its largest files are " in size


@pytest.mark.parametrize("cap", ["MAX_BUNDLE_BYTES", "MAX_MEMBERS"])
def test_a_run_far_past_a_cap_is_refused_before_the_packer_reads_it(
    applied: Dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cap: str
) -> None:
    def never(*args: Any) -> int:
        raise AssertionError("the packer read a run past the caps")

    monkeypatch.setattr(evidence_pack, "_spec_pack", never)
    _cap(monkeypatch, cap, 1)
    refused = ship(STARTER, out_dir=tmp_path / "past", **applied)
    assert refused.exit_code == 1
    assert "archive may hold" in refused.stderr


def test_what_the_packer_leaves_out_or_replaces_is_not_counted(
    applied: Dict[str, Any], shipped: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = tmp_path / STARTER.name
    shutil.copytree(STARTER, bundle)
    for name in ("flux-manifest.json", "flux-manifest.json.sig"):
        (bundle / name).write_bytes(b"0" * 100_000)
    _cap(monkeypatch, "MAX_BUNDLE_BYTES", _held(shipped)[0])
    result = ship(bundle, out_dir=tmp_path / "out", **applied)
    assert result.success, result.stderr


def test_a_bundle_named_as_the_packers_output_does_not_count_its_own_archive(
    applied: Dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = tmp_path / "out"
    shutil.copytree(STARTER, bundle)
    first = ship(bundle, out_dir=tmp_path / "first", **applied)
    assert first.success, first.stderr
    _cap(monkeypatch, "MAX_BUNDLE_BYTES", _held(Path(str(first.artifacts["archive"])))[0])
    again = ship(bundle, out_dir=tmp_path / "again", **applied)
    assert again.success, again.stderr


def test_the_command_exits_1_and_says_why(
    applied: Dict[str, Any],
    shipped: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _cap(monkeypatch, "MAX_BUNDLE_BYTES", _held(shipped)[0] - 1)
    arguments = ["ship", str(STARTER), "--run-id", applied["run_id"]]
    arguments += ["--state-dir", str(applied["state_dir"]), "-o", str(tmp_path / "out")]
    assert main(arguments) == 1
    said = capsys.readouterr()
    assert "above the" in said.err and "bytes an archive may hold" in said.err
    assert "shipped" not in said.out
