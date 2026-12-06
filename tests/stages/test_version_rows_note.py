# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``plan`` and ``run`` say when a history's rows cannot be laid out within its declared versions per entity.

The versions per entity follow ``versions`` class for class, and the counted layout scales the declared counts to
the rows it is given (KERNEL-SPEC-2 section 8.1). Rows that no counts inside the declared classes add up to leave
an entity with a count outside its bin (a count above the top bin, or a class that no entity holds), and nothing
said so. The stage now prints one note on stderr that names the table and the rows the declared counts can add up to. The note is advice
only: it is in no plan document, digest or receipt, and a bundle plans to the same digests with or without it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from flux_engine.cli import main
from flux_engine.stages import pipeline
from tests.stages import _fleet

pytestmark = pytest.mark.integration

#: 60 entities: 30 hold one version, 18 hold two and 12 hold three or four, so 102 to 114 rows can add up from them.
VERSIONS: Dict[str, Any] = {
    "versions": {"bins": ["1", "2", "3", "4"], "binWeights": ["0.5", "0.3", "0.2"]}
}
HOLDS = "which can add up to 102 to 114 rows"
SAID = (
    "version rows cannot be laid out over its 60 entities within the declared versions per entity"
)


def _plan(rows: int, tmp_path: Path, capsys: pytest.CaptureFixture[str], *flags: str) -> Any:
    target = _fleet.bundle(tmp_path, versions=rows, history=VERSIONS)
    state = tmp_path / ".flux"
    argv: List[str] = [*flags, "plan", str(target), "--state-dir", str(state), "--kernel", "0.2.0"]
    assert main(argv) == 0
    return capsys.readouterr()


@pytest.mark.parametrize("rows", [102, 108, 114])
def test_rows_inside_what_the_versions_can_add_up_to_plan_without_a_note(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], rows: int
) -> None:
    assert SAID not in _plan(rows, tmp_path, capsys).err


@pytest.mark.parametrize("rows", [70, 101, 115, 200])
def test_rows_outside_it_get_one_note_that_names_the_table_and_the_rows_that_fit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], rows: int
) -> None:
    err = _plan(rows, tmp_path, capsys).err
    assert err.count(f"note: history (vehicle_version): the {rows} {SAID}") == 1
    assert HOLDS in err


def test_plan_json_carries_the_note_beside_the_others_and_not_in_plan_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    captured = _plan(200, tmp_path, capsys, "-j")
    envelope = json.loads(captured.out)
    notes = [n for n in envelope["artifacts"]["period_end_notes"] if "version rows" in n]
    assert len(notes) == 1 and HOLDS in notes[0]
    assert HOLDS in captured.err
    plan_text = Path(envelope["artifacts"]["plan_path"]).read_text("utf-8")
    assert "which can add up to" not in plan_text and "version rows cannot" not in plan_text


def test_the_note_moves_no_digest(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    with_note = json.loads(_plan(200, tmp_path / "with", capsys, "-j").out)["artifacts"]
    monkeypatch.setattr(pipeline, "version_rows_notes", lambda plans: ())
    without = json.loads(_plan(200, tmp_path / "without", capsys, "-j").out)["artifacts"]
    assert with_note["plan_digest"] == without["plan_digest"]
    assert "period_end_notes" not in without  # no other note applies, so the key is absent


def test_run_gives_the_note_too(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    target = _fleet.bundle(tmp_path, versions=200, history=VERSIONS)
    assert main(["run", str(target), "--state-dir", str(tmp_path / ".flux")]) == 0
    assert HOLDS in capsys.readouterr().err
