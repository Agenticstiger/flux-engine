# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``--events PATH``: progress events as JSON lines, and the refusals that keep it honest."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any, Dict, List

import pytest
from jsonschema import Draft202012Validator

from flux_engine.cli import main
from flux_engine.result_format import progress_event_schema
from tests.stages.test_progress_events import _files

BUNDLE = Path(__file__).resolve().parents[1] / "fixtures" / "telco-fidelity-small"

pytestmark = pytest.mark.integration


def _lines(text: str) -> List[Dict[str, Any]]:
    validator = Draft202012Validator(progress_event_schema())
    events = [json.loads(line) for line in text.splitlines() if line.startswith("{")]
    for position, event in enumerate(events, start=1):
        validator.validate(event)
        assert event["sequence"] == str(position)
    return events


@pytest.mark.parametrize("command", ["plan", "run"])
def test_a_file_gets_one_valid_event_per_line_and_mode_0600(tmp_path: Path, command: str) -> None:
    log = tmp_path / "events.jsonl"
    assert (
        main([command, str(BUNDLE), "--state-dir", str(tmp_path / "s"), "--events", str(log)]) == 0
    )
    events = _lines(log.read_text(encoding="utf-8"))
    assert events[0]["type"] == "flux.stage.started"
    assert events[-1]["type"] == "flux.stage.finished"
    assert events[-1]["data"]["outcome"] == "succeeded"
    assert {event["source"] for event in events} == {f"fluxsim/{command}"}
    if os.name == "posix":
        assert stat.S_IMODE(log.stat().st_mode) == 0o600


def test_apply_and_replay_take_the_flag_too(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = str(tmp_path / "s")
    assert main(["--json", "run", str(BUNDLE), "--state-dir", state]) == 0
    artifacts = json.loads(capsys.readouterr().out)["artifacts"]
    run_id, digest = artifacts["plan"]["run_id"], artifacts["apply"]["run_digest"]
    applied, replayed = tmp_path / "apply.jsonl", tmp_path / "replay.jsonl"
    apply_argv = ["apply", str(BUNDLE), "--run-id", run_id, "--state-dir", state]
    assert main([*apply_argv, "--events", str(applied)]) == 0
    assert _lines(applied.read_text(encoding="utf-8"))[0]["source"] == "fluxsim/apply"
    replay_argv = ["replay", str(BUNDLE), "--run-id", run_id, "--assert-digest", digest]
    assert main([*replay_argv, "--state-dir", state, "--events", str(replayed)]) == 0
    assert _lines(replayed.read_text(encoding="utf-8"))[0]["source"] == "fluxsim/replay"


def test_a_dash_writes_standard_error_and_leaves_json_on_standard_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(
        ["--json", "plan", str(BUNDLE), "--state-dir", str(tmp_path / "s"), "--events", "-"]
    )
    assert code == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["stage"] == "plan"
    events = _lines(captured.err)
    assert events and events[-1]["data"]["stage"] == "plan"


def _refused(argv: List[str], capsys: pytest.CaptureFixture[str], state: Path) -> None:
    assert main(["plan", str(BUNDLE), "--state-dir", str(state), *argv]) == 1
    assert "FLX-3421" in capsys.readouterr().err
    assert not state.exists()  # refused before any work


def test_an_existing_file_is_refused_untouched_and_before_any_work(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    log = tmp_path / "events.jsonl"
    log.write_text("keep\n", encoding="utf-8")
    _refused(["--events", str(log)], capsys, tmp_path / "s")
    assert log.read_text(encoding="utf-8") == "keep\n"


@pytest.mark.skipif(os.name != "posix", reason="symbolic links")
def test_a_symlink_is_refused_and_its_target_is_not_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "elsewhere"
    link = tmp_path / "events.jsonl"
    link.symlink_to(target)
    _refused(["--events", str(link)], capsys, tmp_path / "s")
    assert not target.exists()


def test_a_directory_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _refused(["--events", str(tmp_path)], capsys, tmp_path / "s")


def test_a_directory_that_is_missing_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _refused(["--events", str(tmp_path / "no" / "events.jsonl")], capsys, tmp_path / "s")


def test_a_line_that_cannot_be_written_stops_the_stage_with_the_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import io

    class Full(io.StringIO):
        def write(self, text: str) -> int:
            if text.startswith("{"):  # an event line; the error report still gets through
                raise OSError(28, "no space")
            return super().write(text)

    monkeypatch.setattr("sys.stderr", Full())
    code = main(
        ["--json", "plan", str(BUNDLE), "--state-dir", str(tmp_path / "s"), "--events", "-"]
    )
    assert code == 1
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "FLX-3421"


def test_the_flag_changes_no_run_id(tmp_path: Path) -> None:
    """The plan of a run is named by its digest, and the name is the same with the flag."""
    digests = []
    for name, extra in (("a", []), ("b", ["--events", str(tmp_path / "e.jsonl")])):
        state = tmp_path / name
        assert main(["plan", str(BUNDLE), "--state-dir", str(state), *extra]) == 0
        (run_dir,) = (state / "runs").iterdir()
        digests.append(run_dir.name)
    assert digests[0] == digests[1]


@pytest.mark.parametrize("jobs", ["1", "4"])
def test_the_file_sink_changes_no_byte_a_run_writes(tmp_path: Path, jobs: str) -> None:
    plain, listened = tmp_path / "plain", tmp_path / "listened"
    log = tmp_path / "events.jsonl"
    assert main(["run", str(BUNDLE), "--state-dir", str(plain), "--jobs", jobs]) == 0
    argv = ["run", str(BUNDLE), "--state-dir", str(listened), "--jobs", jobs, "--events", str(log)]
    assert main(argv) == 0
    assert _lines(log.read_text(encoding="utf-8"))
    assert _files(plain) == _files(listened)


def test_a_refusal_after_the_file_is_open_still_ends_the_log(tmp_path: Path) -> None:
    log = tmp_path / "events.jsonl"
    argv = ["apply", str(BUNDLE), "--run-id", "x", "--state-dir", str(tmp_path / "s")]
    assert main([*argv, "--sink-opt", "a=b", "--events", str(log)]) == 2
    events = _lines(log.read_text(encoding="utf-8"))
    assert [e["type"] for e in events] == ["flux.stage.started", "flux.stage.finished"]
    assert events[-1]["data"]["outcome"] == "failed"


def test_a_log_inside_the_state_or_output_directory_is_never_read_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tarfile

    from flux_engine.starter import scaffold

    demo = tmp_path / "demo"
    scaffold(demo)
    monkeypatch.chdir(tmp_path)
    state, out = tmp_path / "state", tmp_path / "out"
    state.mkdir()
    out.mkdir()
    in_state, in_out = state / "events.jsonl", out / "events.jsonl"
    common = [str(demo), "--state-dir", str(state)]
    assert main(["run", *common, "--events", str(in_state)]) == 0
    assert main(["run", *common, "-o", str(out), "--ship", "--events", str(in_out)]) == 0
    assert _lines(in_state.read_text(encoding="utf-8"))
    assert _lines(in_out.read_text(encoding="utf-8"))
    (archive,) = out.glob("*.flux.tgz")
    with tarfile.open(archive) as packed:
        assert not [name for name in packed.getnames() if name.endswith("events.jsonl")]
    runs = list((state / "runs").glob("*"))
    assert runs and not list(runs[0].rglob("events.jsonl"))
