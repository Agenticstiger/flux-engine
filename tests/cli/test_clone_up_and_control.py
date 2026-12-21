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
    assert "stopped after 3 ticks: the --ticks count" in captured.out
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


def test_up_names_the_clone_directory_from_the_simulation_under_the_state_directory(
    library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["clone", "up", str(library), "--state-dir", str(tmp_path / "state"), "--ticks", "1"]
    assert main([*argv, "-j"]) == 0
    # The bundle directory is `library`; the Simulation in it is named Lending library.
    where = tmp_path / "state" / "clones" / "Lending-library"
    assert _json(capsys)["artifacts"]["cloneDir"] == str(where)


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
    said = capsys.readouterr().err
    assert "--ticks or --until" in said and "--pace x3600" in said and "--ticks N" in said
    assert not (tmp_path / "state").exists()  # refused before the genesis run


def test_up_to_standard_output_with_json_is_a_usage_error(
    library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(_up(library, tmp_path, "--ticks", "1", "--to", "-", "--json")) == 2
    captured = capsys.readouterr()
    assert "--to - and --json" in captured.err and captured.out == ""
    assert not (tmp_path / "clone").exists()


def test_a_kafka_target_with_no_audience_is_refused_before_the_genesis_runs(
    library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(_up(library, tmp_path, "--ticks", "1", "--to", "kafka:localhost:9092")) == 1
    error = capsys.readouterr().err
    assert "FLX-3504" in error and "audience" in error
    assert not (tmp_path / "clone").exists()


def test_a_scheme_target_that_is_not_built_is_a_usage_error_naming_that(
    library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(_up(library, tmp_path, "--ticks", "1", "--to", "s3://bucket/key")) == 2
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
    # G is an instant, as `clone try` prints it, and its milliseconds stay in the JSON.
    assert "G 2025-12-31T00:00:00Z, tick 86400000 ms" in text
    assert "last request: none" in text and "badge: declared numbers only" in text
    assert main(["clone", "status", clone, "-j"]) == 0
    artifacts = _json(capsys)["artifacts"]
    assert artifacts["state"] == "stopped" and artifacts["pace"] is None
    assert (
        artifacts["lastRequest"] is None and artifacts["badge"]["text"] == "declared numbers only"
    )
    assert artifacts["g"] == "1767139200000"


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
    # One full reading at the start, then a line when something changed: a stopped clone, once.
    assert lines[0].startswith("clone sha256:") and "head sha256:" in lines[0]
    assert len(pauses) == 3 and len(lines) == 2
    assert lines[1].startswith("tick 2  head sha256:") and "  stopped" in lines[1]
    head = lines[0].split("head ")[1]
    assert f"head {head[:19]}" in lines[1] and head not in lines[1]


def test_status_watch_prints_a_line_when_the_state_or_the_pace_changes(
    library: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace

    from flux_engine.cli.commands import clone as command
    from flux_engine.clone import stages as stages_module

    assert main(_up(library, tmp_path, "--ticks", "2")) == 0
    capsys.readouterr()
    clone = tmp_path / "clone"
    first = stages_module.glance_at(clone, 2, stages_module.reading_of(clone).view.head)
    steps = [
        first,  # nothing changed
        replace(first, state="running", pace="x60", ticks_per_second="1.000", lag_ms=0),
        replace(first, state="running", pace="x60", ticks_per_second="2.000", lag_ms=7),
        replace(first, state="paused", pace="x60", ticks_per_second="0.000", lag_ms=0),
        replace(first, state="running", pace="x600", ticks_per_second="1.000", lag_ms=0),
    ]
    given = iter(steps)

    def pause() -> None:
        pass

    def glance(path: Any, known: int, head: str) -> Any:
        try:
            return next(given)
        except StopIteration:
            raise KeyboardInterrupt from None

    monkeypatch.setattr(command, "_pause_between_readings", pause)
    monkeypatch.setattr(stages_module, "glance_at", glance)
    assert main(["clone", "status", str(clone), "--watch"]) == 0
    lines = capsys.readouterr().out.splitlines()[1:]
    # The first reading, then the change to running, to paused, to a new pace; a rate or a lag
    # that moves alone is not a change.
    assert [line.split("  ")[2:4] for line in lines] == [
        ["stopped"],
        ["running", "pace x60"],
        ["paused", "pace x60"],
        ["running", "pace x600"],
    ]
    assert all("head sha256:" in line for line in lines)


def test_status_watch_after_its_first_reading_does_not_open_and_audit_the_clone(
    library: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from flux_engine.cli.commands import clone as command
    from flux_engine.clone import resume_clone
    from flux_engine.clone import stages as stages_module

    assert main(_up(library, tmp_path, "--ticks", "2")) == 0
    capsys.readouterr()
    clone = tmp_path / "clone"
    counting = {"on": True}
    opened: List[int] = []
    full: List[int] = []
    real_open = CloneDirectory.open.__func__  # type: ignore[attr-defined]
    real_reading = stages_module.reading_of

    def counting_open(cls: Any, *args: Any, **kwargs: Any) -> Any:
        if counting["on"]:
            opened.append(1)
        return real_open(cls, *args, **kwargs)

    def counting_reading(path: Any) -> Any:
        reading = real_reading(path)
        full.append(len(opened))
        return reading

    monkeypatch.setattr(CloneDirectory, "open", classmethod(counting_open))
    monkeypatch.setattr(stages_module, "reading_of", counting_reading)
    seen: List[int] = []

    def pause() -> None:
        seen.append(len(opened))
        if len(seen) == 1:
            # The clone goes on between two readings; the watch must see the new tick.
            counting["on"] = False
            resume_clone(clone, ticks=1, state_dir=tmp_path / "state")
            counting["on"] = True
        if len(seen) == 3:
            raise KeyboardInterrupt

    monkeypatch.setattr(command, "_pause_between_readings", pause)
    assert main(["clone", "status", str(clone), "--watch"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[1].startswith("tick 2  head sha256:") and lines[2].startswith(
        "tick 3  head sha256:"
    )
    assert lines[1].split("head ")[1][:19] != lines[2].split("head ")[1][:19]
    assert len(lines) == 3
    assert len(full) == 1  # one full reading, at the start
    assert seen == [full[0]] * 3  # and no open of the directory at any later second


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
    assert control["stateNow"] == "paused" and control["state"] == "pause"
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


# -- a wait is a bounded, finite, positive number ------------------------------------------------------


@pytest.mark.parametrize("wait", ["0", "-1", "nan", "inf", "601", "abc"])
@pytest.mark.parametrize("verb", ["pause", "stop", "resume"])
def test_a_wait_that_is_not_finite_above_0_and_at_most_600_is_a_usage_error(
    verb: str, wait: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exited:
        main(["clone", verb, str(tmp_path), "--wait", wait])
    assert exited.value.code == 2
    assert "--wait" in capsys.readouterr().err


def test_a_speed_wait_is_bounded_the_same_way(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exited:
        main(["clone", "speed", str(tmp_path), "max", "--wait", "0"])
    assert exited.value.code == 2


# -- up with no bundle is the built-in world -------------------------------------------------------------


def test_up_with_no_bundle_runs_the_built_in_demo_world(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from flux_engine.clone.demo.sample import try_clone

    argv = ["clone", "up", "--clone-dir", str(tmp_path / "c"), "--state-dir", str(tmp_path / "s")]
    assert main([*argv, "--ticks", "10", "-j"]) == 0
    artifacts = _json(capsys)["artifacts"]
    assert artifacts["head"] == try_clone(None, ticks=10, rows=0).head


def test_up_with_no_bundle_and_no_stop_is_the_usage_error_every_up_gives(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["clone", "up", "--clone-dir", str(tmp_path / "c"), "--state-dir", str(tmp_path / "s")]
    assert main(argv) == 2
    assert "--ticks or --until" in capsys.readouterr().err
    assert not (tmp_path / "s").exists()


def test_up_checks_the_directory_before_the_genesis_run(
    library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "clone").mkdir()
    (tmp_path / "clone" / "x").write_text("1", "utf-8")
    assert main(_up(library, tmp_path, "--ticks", "1")) == 1
    assert "not empty" in capsys.readouterr().err
    assert not (tmp_path / "state").exists()


# -- resume --to - keeps standard output for rows ------------------------------------------------------


def test_resume_to_standard_output_prints_rows_there_and_the_summary_on_standard_error(
    library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(_up(library, tmp_path, "--ticks", "1")) == 0
    capsys.readouterr()
    argv = ["clone", "resume", str(tmp_path / "clone"), "--state-dir", str(tmp_path / "state")]
    assert main([*argv, "--ticks", "2", "--to", "-"]) == 0
    captured = capsys.readouterr()
    lines = [json.loads(line) for line in captured.out.splitlines()]
    assert lines and all(list(held) == ["stream", "tick", "row"] for held in lines)
    assert "tick 3, head sha256:" in captured.err and "stopped after 2 ticks" in captured.err


# -- the words a run says about why it stopped ---------------------------------------------------------


def test_a_run_says_why_it_stopped_in_words(
    library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(_up(library, tmp_path, "--ticks", "3")) == 0
    out = capsys.readouterr().out
    assert "stopped after 3 ticks: the --ticks count" in out
    assert "stopped at" not in out
    assert (
        main(
            ["clone", "step", str(tmp_path / "clone"), "--state-dir", str(tmp_path / "state")]
            + ["--until", "2026-01-05"]
        )
        == 0
    )
    assert "stopped after 2 ticks: the --until date" in capsys.readouterr().out


def test_an_until_at_or_before_the_start_of_the_clone_is_a_usage_error_naming_it(
    library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(_up(library, tmp_path, "--until", "2000-01-01")) == 2
    err = capsys.readouterr().err
    assert "at or before G" in err and "2025-12-31T00:00:00Z" in err
    assert not (tmp_path / "clone").exists()


def test_the_words_for_each_way_a_run_stops() -> None:
    from flux_engine.cli.commands.clone import _stop_words

    assert _stop_words("stopped") == "a stop request"
    assert _stop_words("ticks") == "the --ticks count"
    assert _stop_words("ticks", until=True) == "the --until date"
    assert _stop_words("reach") == "the reach"
    assert _stop_words("signal") == "a signal"


# -- the stop acknowledged is a stop with its checkpoint --------------------------------------------------


@posix_only
def test_a_stop_says_the_directory_is_released_not_that_a_process_has_exited(
    running: "subprocess.Popen[bytes]", tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clone = str(tmp_path / "clone")
    assert main(["clone", "stop", clone]) == 0
    said = capsys.readouterr().out
    assert "process has exited" not in said and "its process" not in said
    assert "the clone directory is released" in said
    # The stop was acknowledged after its checkpoint: it is there the moment the command returns.
    assert main(["clone", "status", clone, "-j"]) == 0
    artifacts = _json(capsys)["artifacts"]
    assert artifacts["checkpoints"][-1] == artifacts["tick"]


def test_a_count_of_one_tick_is_not_plural(
    library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from types import SimpleNamespace

    from flux_engine.cli.commands import clone as command

    assert main(_up(library, tmp_path, "--ticks", "1")) == 0
    assert "stopped after 1 tick: the --ticks count" in capsys.readouterr().out
    assert (
        main(["clone", "resume", str(tmp_path / "clone"), "--from", "genesis", "--ticks", "1"]) == 0
    )
    resumed = capsys.readouterr().out
    assert "resumed from genesis, 1 tick regenerated" in resumed and "ticks" not in resumed.replace(
        "ticks per second", ""
    ).replace("--ticks", "")
    one = SimpleNamespace(record=SimpleNamespace(failing=None, verified_through=1, verified_from=1))
    assert command._record_line(one) == "record: pass, 1 tick equal to the bundle's"
    two = SimpleNamespace(record=SimpleNamespace(failing=None, verified_through=2, verified_from=1))
    assert command._record_line(two) == "record: pass, 2 ticks equal to the bundle's"


def test_up_refuses_what_it_can_know_before_the_genesis_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = ["clone", "up", "--clone-dir", str(tmp_path / "c"), "--state-dir", str(tmp_path / "s")]
    assert main([*base, "--until", "2025-06-01"]) == 2
    assert "at or before G" in capsys.readouterr().err
    assert main([*base, "--ticks", "1", "--profile", "p.json"]) == 2
    assert "demo world pins none" in capsys.readouterr().err
    assert not (tmp_path / "s").exists() and not (tmp_path / "c").exists()
