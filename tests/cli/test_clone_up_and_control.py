# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim clone up | pause | resume | speed | stop | status`` through the CLI's own ``main``.

The clone is the built-in demo world, saved as a bundle. The steering tests run a real
``fluxsim clone up`` as a child process, at one world hour per wall second, and end it.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List

import pytest

from flux_engine.cli import main
from flux_engine.clone.control import liveness, read_live
from flux_engine.clone.demo import save_demo
from flux_engine.clone.directory import CloneDirectory

pytestmark = pytest.mark.integration

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="the control file is POSIX only")


@pytest.fixture(autouse=True)
def _hints_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """A captured stderr is not a terminal; the ``next:`` lines are asked for."""
    from flux_engine.cli import _output

    monkeypatch.setattr(_output, "progress_enabled", lambda **_kw: True)


@pytest.fixture(scope="module")
def library(tmp_path_factory: pytest.TempPathFactory) -> Path:
    where = tmp_path_factory.mktemp("demo") / "library"
    save_demo(where)
    return where


def _up(library: Path, where: Path, *more: str) -> List[str]:
    return [
        "clone",
        "up",
        str(library),
        "--clone-dir",
        str(where / "clone"),
        "--state-dir",
        str(where / "state"),
        *more,
    ]


def _json(capsys: pytest.CaptureFixture[str]) -> Dict[str, Any]:
    document: Dict[str, Any] = json.loads(capsys.readouterr().out)
    return document


# -- up ---------------------------------------------------------------------------------------------


def test_up_runs_the_genesis_and_the_clone_and_prints_where_it_stopped(
    library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(_up(library, tmp_path, "--ticks", "3")) == 0
    captured = capsys.readouterr()
    assert "genesis run " in captured.out and "tick 3, head sha256:" in captured.out
    assert "stopped at ticks after 3 ticks" in captured.out
    assert "next: fluxsim clone resume" in captured.err


def test_up_json_is_the_envelope_with_the_run_id_and_the_clone_directory(
    library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(_up(library, tmp_path, "--ticks", "2", "-j")) == 0
    document = _json(capsys)
    assert document["stage"] == "clone-up" and document["ok"] is True
    artifacts = document["artifacts"]
    assert artifacts["tick"] == 2 and artifacts["stopped"] == "ticks"
    assert artifacts["cloneDir"] == str(tmp_path / "clone") and len(artifacts["runId"]) == 16
    with CloneDirectory.open(tmp_path / "clone") as directory:
        assert directory.read_source()["runId"] == artifacts["runId"]


def test_up_names_the_clone_directory_from_the_bundle_under_the_state_directory(
    library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["clone", "up", str(library), "--state-dir", str(tmp_path / "state"), "--ticks", "1"]
    assert main([*argv, "-j"]) == 0
    assert _json(capsys)["artifacts"]["cloneDir"] == str(tmp_path / "state" / "clones" / "library")


def test_up_with_until_stops_at_a_date(
    library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(_up(library, tmp_path, "--until", "2026-01-04", "-j")) == 0
    assert _json(capsys)["artifacts"]["tick"] == 4


def test_up_ticks_and_until_exclude_each_other(
    library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exited:
        main(_up(library, tmp_path, "--ticks", "1", "--until", "2026-01-04"))
    assert exited.value.code == 2
    assert "not allowed with argument" in capsys.readouterr().err


def test_up_with_no_stop_and_no_reach_at_pace_max_is_a_usage_error(
    library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(_up(library, tmp_path)) == 2
    assert "--ticks or --until" in capsys.readouterr().err


def test_up_to_standard_output_with_json_is_a_usage_error(
    library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(_up(library, tmp_path, "--ticks", "1", "--to", "-", "--json")) == 2
    captured = capsys.readouterr()
    assert "--to - and --json" in captured.err and captured.out == ""
    assert not (tmp_path / "clone").exists()


def test_a_kafka_target_is_a_usage_error_naming_that_it_is_not_built(
    library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(_up(library, tmp_path, "--ticks", "1", "--to", "kafka:localhost:9092")) == 2
    assert "not built yet" in capsys.readouterr().err
    assert not (tmp_path / "clone").exists()


def test_up_to_standard_output_prints_the_committed_rows_and_nothing_else(
    library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(_up(library, tmp_path, "--ticks", "3", "--to", "-")) == 0
    captured = capsys.readouterr()
    lines = [json.loads(line) for line in captured.out.splitlines()]
    assert lines and all(list(held) == ["stream", "tick", "row"] for held in lines)
    assert {held["stream"] for held in lines} == {"membership_change"}
    assert [held["tick"] for held in lines] == sorted(held["tick"] for held in lines)
    assert list(lines[0]["row"])[:2] == ["event_id", "member_id"]
    with CloneDirectory.open(tmp_path / "clone") as directory:
        stored = sum(
            len(
                (
                    directory.read_stream_tick("membership_change", k, limit=1 << 30) or b""
                ).splitlines()
            )
            for k in (1, 2, 3)
        )
    assert len(lines) == stored
    assert "genesis run " in captured.err and "tick 3" in captured.err


def test_up_to_a_file_ends_in_a_progress_line_and_resume_to_it_goes_on(
    library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = tmp_path / "rows.ndjson"
    assert main(_up(library, tmp_path, "--ticks", "2", "--to", str(rows), "-j")) == 0
    head = _json(capsys)["artifacts"]["head"]
    assert json.loads(rows.read_bytes().splitlines()[-1]) == {"progress": {"head": head, "tick": 2}}

    argv = ["clone", "resume", str(tmp_path / "clone"), "--state-dir", str(tmp_path / "state")]
    assert main([*argv, "--ticks", "2", "--to", str(rows), "-j"]) == 0
    resumed = _json(capsys)["artifacts"]
    last = json.loads(rows.read_bytes().splitlines()[-1])
    assert last == {"progress": {"head": resumed["head"], "tick": 4}}


def test_resume_refuses_a_file_the_clones_leaves_do_not_match(
    library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rows, other = tmp_path / "rows.ndjson", tmp_path / "other"
    other.mkdir()
    assert main(_up(library, tmp_path, "--ticks", "2", "--to", str(rows))) == 0
    elsewhere = _up(library, other, "--ticks", "2", "--tick", "PT12H", "--to", str(other / "r"))
    assert main(elsewhere) == 0
    shutil.copy(other / "r", rows)
    capsys.readouterr()
    before = rows.read_bytes()
    argv = ["clone", "resume", str(tmp_path / "clone"), "--state-dir", str(tmp_path / "state")]
    assert main([*argv, "--ticks", "1", "--to", str(rows)]) == 2
    assert "does not match the clone's leaves" in capsys.readouterr().err
    assert rows.read_bytes() == before


def test_resume_to_standard_output_with_json_is_a_usage_error(
    library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(_up(library, tmp_path, "--ticks", "1")) == 0
    capsys.readouterr()
    assert main(["clone", "resume", str(tmp_path / "clone"), "--to", "-", "--json"]) == 2
    assert "--to - and --json" in capsys.readouterr().err


# -- the stop flag ------------------------------------------------------------------------------------


@pytest.mark.parametrize("verb", ["start", "step"])
def test_to_is_gone_from_start_and_step_where_it_was_a_date(
    verb: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["clone", verb, str(tmp_path), "--to", "2026-01-05"]
    if verb == "start":
        argv += ["--run-id", "0" * 16, "--clone-dir", str(tmp_path / "c")]
    with pytest.raises(SystemExit) as exited:
        main(argv)
    assert exited.value.code == 2
    assert "--to" in capsys.readouterr().err


def test_resume_takes_to_as_a_target_and_until_as_the_date(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        main(["clone", "resume", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert "--until T" in text and "--to TARGET" in text


def test_until_stops_start_step_and_resume_at_a_date(
    library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(_up(library, tmp_path, "--ticks", "1")) == 0
    capsys.readouterr()
    clone, state = str(tmp_path / "clone"), str(tmp_path / "state")
    assert main(["clone", "step", clone, "--state-dir", state, "--until", "2026-01-03", "-j"]) == 0
    assert _json(capsys)["artifacts"]["tick"] == 3
    argv = ["clone", "resume", clone, "--state-dir", state, "--until", "2026-01-05", "-j"]
    assert main(argv) == 0
    assert _json(capsys)["artifacts"]["tick"] == 5
    with pytest.raises(SystemExit) as exited:
        main(["clone", "step", clone, "--to", "2026-01-05"])
    assert exited.value.code == 2


# -- status -------------------------------------------------------------------------------------------


def test_status_of_a_stopped_clone_says_so_and_shows_the_badge(
    library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(_up(library, tmp_path, "--ticks", "2")) == 0
    capsys.readouterr()
    clone = str(tmp_path / "clone")
    assert main(["clone", "status", clone]) == 0
    text = capsys.readouterr().out
    assert "state stopped: no process runs it" in text
    assert "last request: none" in text and "badge: declared numbers only" in text
    assert main(["clone", "status", clone, "-j"]) == 0
    artifacts = _json(capsys)["artifacts"]
    assert artifacts["state"] == "stopped" and artifacts["pace"] is None
    assert (
        artifacts["lastRequest"] is None and artifacts["badge"]["text"] == "declared numbers only"
    )


def test_status_watch_with_json_is_a_usage_error(
    library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["clone", "status", str(tmp_path), "--watch", "--json"]) == 2
    assert "--watch and --json" in capsys.readouterr().err


def test_status_watch_reads_again_until_interrupted(
    library: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from flux_engine.cli.commands import clone as command

    assert main(_up(library, tmp_path, "--ticks", "2")) == 0
    capsys.readouterr()
    pauses: List[int] = []

    def pause() -> None:
        pauses.append(1)
        if len(pauses) == 3:
            raise KeyboardInterrupt

    monkeypatch.setattr(command, "_pause_between_readings", pause)
    assert main(["clone", "status", str(tmp_path / "clone"), "--watch"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 3 and all(
        line.startswith("tick 2  stopped  head sha256:") for line in lines
    )


# -- a clone that runs ----------------------------------------------------------------------------------


def _spawn(library: Path, where: Path) -> "subprocess.Popen[bytes]":
    fluxsim = shutil.which("fluxsim", path=os.path.dirname(sys.executable))
    assert fluxsim is not None
    argv = _up(library, where, "--tick", "PT1H", "--pace", "x3600")
    return subprocess.Popen(
        [fluxsim, *argv],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def _await_live(clone: Path, process: "subprocess.Popen[bytes]") -> None:
    deadline = time.monotonic() + 90
    while read_live(clone) is None:
        assert process.poll() is None, "the clone process ended before it started"
        assert time.monotonic() < deadline, "the clone process did not start"
        time.sleep(0.05)


@pytest.fixture
def running(library: Path, tmp_path: Path) -> Iterator["subprocess.Popen[bytes]"]:
    process = _spawn(library, tmp_path)
    try:
        _await_live(tmp_path / "clone", process)
        yield process
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()


@posix_only
def test_pause_resume_speed_and_stop_steer_a_running_clone(
    running: "subprocess.Popen[bytes]", tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clone = str(tmp_path / "clone")
    assert main(["clone", "status", clone]) == 0
    assert "state running: x3600" in capsys.readouterr().out

    assert main(["clone", "pause", clone, "-j"]) == 0
    control = _json(capsys)["artifacts"]["control"]
    assert control["surface"] == "cli" and control["acknowledged"] is True
    assert control["state_now"] == "paused" and control["state"] == "pause"
    assert liveness(clone) == "paused"
    assert main(["clone", "status", clone]) == 0
    text = capsys.readouterr().out
    assert "state paused" in text and "last request: number 1 from cli" in text

    assert main(["clone", "speed", clone, "x7200"]) == 0
    assert "the clone is paused, pace x7200 (request 2 from cli)" in capsys.readouterr().out

    assert main(["clone", "resume", clone]) == 0
    captured = capsys.readouterr()
    assert "the clone runs on: running, pace x7200 (request 3 from cli)" in captured.out
    assert "next: fluxsim clone status" in captured.err
    assert liveness(clone) == "running"

    assert main(["clone", "resume", clone]) == 0
    assert capsys.readouterr().out.strip() == "the clone is running"

    assert main(["clone", "stop", clone]) == 0
    assert "the clone is stopped" in capsys.readouterr().out
    assert running.wait(timeout=30) == 0
    assert liveness(clone) == "stopped"
    assert main(["clone", "status", clone, "-j"]) == 0
    artifacts = _json(capsys)["artifacts"]
    assert artifacts["state"] == "stopped" and artifacts["lastRequest"]["surface"] == "cli"
    assert artifacts["checkpoints"][-1] == artifacts["tick"]


@posix_only
def test_resume_of_a_running_clone_refuses_the_flags_that_step_a_clone(
    running: "subprocess.Popen[bytes]", tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clone = str(tmp_path / "clone")
    assert main(["clone", "resume", clone, "--ticks", "3"]) == 2
    assert "the clone is running" in capsys.readouterr().err
    assert main(["clone", "resume", clone, "--to", "-"]) == 2
    assert "to is for a clone no process runs" in capsys.readouterr().err
    assert main(["clone", "stop", clone]) == 0


@posix_only
def test_a_request_the_clone_does_not_acknowledge_is_exit_1(
    running: "subprocess.Popen[bytes]", tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clone = str(tmp_path / "clone")
    running.send_signal(signal.SIGSTOP)
    try:
        assert main(["clone", "pause", clone, "--wait", "0.3"]) == 1
        assert "did not acknowledge" in capsys.readouterr().err
        assert main(["clone", "speed", clone, "max", "--wait", "0.2", "-j"]) == 2
        assert "earlier request is still waiting" in capsys.readouterr().err
    finally:
        running.send_signal(signal.SIGCONT)
    assert main(["clone", "stop", clone]) == 0


@posix_only
def test_after_kill_9_the_status_reads_stopped_and_the_clone_resumes(
    running: "subprocess.Popen[bytes]",
    library: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    clone = str(tmp_path / "clone")
    assert main(["clone", "pause", clone]) == 0
    capsys.readouterr()
    running.kill()
    running.wait()
    assert read_live(clone) is not None and read_live(clone).state == "paused"  # type: ignore[union-attr]
    assert main(["clone", "status", clone, "-j"]) == 0
    artifacts = _json(capsys)["artifacts"]
    assert artifacts["state"] == "stopped" and artifacts["ticksPerSecond"] is None
    assert main(["clone", "pause", clone]) == 2
    assert "not running" in capsys.readouterr().err
    argv = ["clone", "resume", clone, "--state-dir", str(tmp_path / "state"), "--ticks", "1", "-j"]
    assert main(argv) == 0
    assert _json(capsys)["artifacts"]["stepped"] == 1


@pytest.mark.parametrize("verb", ["pause", "stop"])
def test_a_control_verb_on_a_clone_nobody_runs_is_a_usage_error(
    library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], verb: str
) -> None:
    assert main(_up(library, tmp_path, "--ticks", "1")) == 0
    capsys.readouterr()
    assert main(["clone", verb, str(tmp_path / "clone")]) == 2
    assert "not running" in capsys.readouterr().err


def test_a_control_verb_is_refused_where_there_is_no_file_lock(
    library: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from flux_engine.clone import control as control_mod

    monkeypatch.setattr(control_mod.sys, "platform", "win32")
    assert main(["clone", "speed", str(tmp_path), "max"]) == 2
    assert "Windows" in capsys.readouterr().err


def test_every_new_verb_has_json_examples_and_no_example_joins_two_commands() -> None:
    from flux_engine.cli.commands.clone import EXAMPLES

    for verb in ("up", "pause", "speed", "stop", "resume", "status"):
        assert EXAMPLES[f"clone {verb}"]
    assert not any("&&" in e.command for items in EXAMPLES.values() for e in items)
