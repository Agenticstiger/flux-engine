# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``clone up`` reads the YAML of a bundle through the bounded reader, before it names the clone."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

from flux_engine import engine
from flux_engine.clone import stages as stages_module


def _bundle(tmp_path: Path, text: str) -> Path:
    bundle = tmp_path / "library"
    bundle.mkdir()
    (bundle / "simulation.yml").write_text(text, encoding="utf-8")
    return bundle


def test_a_deeply_nested_document_names_nothing_and_does_not_crash(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path, "[" * 100_000)
    assert stages_module._name_of(bundle) == "library"


def test_clone_up_of_a_deeply_nested_document_is_a_clean_failed_result(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path, "[" * 100_000)
    result = asyncio.run(engine.clone_up(bundle, ticks=1, state_dir=tmp_path / "state"))
    assert result.exit_code != 0
    assert "RecursionError" not in (result.stderr or "")
    assert "FLX-" in (result.stderr or "")
    assert not (tmp_path / "state").exists()


def test_a_document_that_does_not_read_is_left_to_the_run_to_refuse(tmp_path: Path) -> None:
    bundle = tmp_path / "bundle"
    shutil.copytree(
        Path(__file__).parent.parent / "fixtures" / "end-share-run-0.11.1" / "bundle", bundle
    )
    (bundle / "junk.yml").write_text("foo: [a", encoding="utf-8")
    result = asyncio.run(
        engine.clone_up(bundle, clone_dir=tmp_path / "clone", ticks=1, state_dir=tmp_path / "state")
    )
    assert result.exit_code != 0
    assert "FLX-3108" in (result.stderr or "")
    assert "FLX-3105" not in (result.stderr or "")


def test_the_name_of_a_simulation_is_still_read(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path, "kind: Simulation\nname: branch-loans\n")
    assert stages_module._name_of(bundle) == "branch-loans"
