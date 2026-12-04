# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A tool that only reads a clone never creates a file in it (ADR 0045 sections 4 and 6).

On Windows the liveness probe takes the writer lock by opening ``.lock`` with create, so a reading
there does not probe: the state is the writer's last report, and the reading says so.
"""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List

import pytest

from flux_engine.clone import control as control_mod
from flux_engine.clone import stages
from flux_engine.clone.control import NOT_PROBED, LiveRecord

pytestmark = pytest.mark.integration

TICKS = 2


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("world")
    result = stages.up_stage(None, ticks=TICKS, clone_dir=root / "one", state_dir=root / ".flux")
    assert result.success, result.stderr
    return root


@pytest.fixture
def clone(world: Path, tmp_path: Path) -> Path:
    shutil.copytree(world, tmp_path / "w")
    return tmp_path / "w" / "one"


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """The control module sees Windows, and the lock probe would fail the test if it ran."""
    monkeypatch.setattr(control_mod, "sys", SimpleNamespace(platform="win32"))

    def probe(path: Any) -> bool:
        raise AssertionError("a read tool asked for the writer lock on Windows")

    monkeypatch.setattr(control_mod, "writer_lock_held", probe)


def _files(clone: Path) -> List[str]:
    return sorted(str(path.relative_to(clone)) for path in clone.rglob("*"))


def _live(clone: Path, state: str) -> None:
    record = LiveRecord(1, "api", state, "x60", "1.000", 0, "ab" * 8, os.getpid())
    control_mod._write_owner_only(clone / "live.json", record.to_bytes())


def test_a_reading_on_windows_creates_no_file_and_says_the_lock_was_not_probed(
    clone: Path, windows: None
) -> None:
    before = _files(clone)
    reading = stages.reading_of(clone)
    assert reading.view.state == "stopped" and reading.note == NOT_PROBED
    assert _files(clone) == before and not (clone / ".lock").exists()
    document = stages.status_artifacts(reading)
    assert document["livenessNote"] == NOT_PROBED and "not probed" in document["livenessNote"]


def test_on_windows_the_state_is_the_one_the_writer_last_reported(
    clone: Path, windows: None
) -> None:
    _live(clone, "paused")
    reading = stages.reading_of(clone)
    assert reading.view.state == "paused" and reading.view.pace == "x60"
    _live(clone, "stopped")
    assert stages.reading_of(clone).view.state == "stopped"


def test_on_windows_a_report_of_a_process_that_is_gone_reads_as_stopped(
    clone: Path, windows: None
) -> None:
    import subprocess
    import sys

    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    record = LiveRecord(1, "api", "running", "x60", "1.000", 0, "ab" * 8, gone.pid)
    control_mod._write_owner_only(clone / "live.json", record.to_bytes())
    reading = stages.reading_of(clone)
    assert reading.view.state == "stopped" and reading.note == NOT_PROBED
    _live(clone, "running")
    assert stages.reading_of(clone).view.state == "running"


def test_on_windows_a_report_that_is_not_refreshed_reads_as_stopped(
    clone: Path, windows: None
) -> None:
    _live(clone, "paused")
    assert stages.reading_of(clone).view.state == "paused"
    old = time.time() - 60
    os.utime(clone / "live.json", (old, old))
    reading = stages.reading_of(clone)
    assert reading.view.state == "stopped" and reading.note == NOT_PROBED
    assert stages.glance_at(clone, TICKS, reading.view.head).state == "stopped"


def test_a_glance_on_windows_does_not_probe_either(clone: Path, windows: None) -> None:
    before = _files(clone)
    glance = stages.glance_at(clone, TICKS, stages.reading_of(clone).view.head)
    assert glance.state == "stopped" and _files(clone) == before


def test_elsewhere_the_state_is_told_by_the_lock_and_carries_no_note(clone: Path) -> None:
    reading = stages.reading_of(clone)
    assert reading.note is None and "livenessNote" not in stages.status_artifacts(reading)


def test_the_list_and_the_status_tool_on_windows_create_no_file(
    world: Path, tmp_path: Path, windows: None
) -> None:
    import asyncio

    from flux_engine.mcp._paths import ProjectRoot
    from flux_engine.mcp._tokens import TokenStore
    from flux_engine.mcp.tools import ToolSet

    shutil.copytree(world, tmp_path / "w")
    root = tmp_path / "w"
    before = _files(root / "one")
    tools = ToolSet(ProjectRoot(root), TokenStore())
    listed = asyncio.run(tools.clone_list())
    status = asyncio.run(tools.clone_status("one"))
    assert [item["path"] for item in listed["clones"]] == ["one"]
    assert status["livenessNote"] == NOT_PROBED
    assert _files(root / "one") == before
