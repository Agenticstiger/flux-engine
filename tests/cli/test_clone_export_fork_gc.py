# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim clone export | fork | gc`` end to end, through the CLI's own ``main``.

Every test reads a clone of the small continuable fleet (``tests/clone/_recorded.py``) of nine
one-day ticks, started once for the module.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest

from flux_engine.cli import main
from flux_engine.clone import WallClock, start_clone
from flux_engine.clone import gc as gc_module
from tests.clone._recorded import Recorded, build, tracked_model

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


def _now() -> int:
    """A minute from now, in milliseconds: the clock a sweep reads, so a one-second ttl has passed."""
    return int(time.time() * 1000) + 60_000


def _json(capsys: pytest.CaptureFixture[str]) -> Dict[str, Any]:
    document: Dict[str, Any] = json.loads(capsys.readouterr().out)
    return document


def _export(held: Recorded, clone: Path, to: Path, *more: str) -> List[str]:
    return ["clone", "export", str(clone), "--to", str(to), "--state-dir", str(held.state), *more]


def _fork(held: Recorded, clone: Path, new: Path, *more: str) -> List[str]:
    return [
        "clone",
        "fork",
        str(clone),
        "--clone-dir",
        str(new),
        "--state-dir",
        str(held.state),
        *more,
    ]


# -- export -----------------------------------------------------------------------------------------


def test_export_writes_a_run_that_fluxsim_verify_takes(
    recorded: Recorded, clone: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    to = tmp_path / "exported"
    assert main(_export(recorded, clone, to, "-j")) == 0
    envelope = _json(capsys)
    assert envelope["stage"] == "clone-export" and envelope["ok"] is True
    artifacts = envelope["artifacts"]
    assert artifacts["through"] == TICKS
    assert artifacts["runDir"] == str(to / "runs" / artifacts["runId"])
    assert (to / "runs" / artifacts["runId"] / "plan.json").is_file()
    assert artifacts["leftOut"] == sorted(artifacts["leftOut"])

    verified = main(
        [
            "verify",
            str(recorded.bundle),
            "--run-id",
            artifacts["runId"],
            "--state-dir",
            str(to),
        ]
    )
    capsys.readouterr()
    assert verified == 0


def test_export_through_a_tick_and_the_human_report_names_what_to_run_next(
    recorded: Recorded, clone: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    to = tmp_path / "exported"
    assert (
        main(_export(recorded, clone, to, "--through", "4", "--bundle", str(recorded.bundle))) == 0
    )
    out = capsys.readouterr().out
    assert "exported through tick 4" in out
    assert f"fluxsim verify {recorded.bundle} --run-id " in out
    assert f"--state-dir {to}" in out


def test_export_refuses_an_export_target_that_exists_and_a_tick_outside_the_clone(
    recorded: Recorded, clone: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    to = tmp_path / "exported"
    assert main(_export(recorded, clone, to)) == 0
    capsys.readouterr()
    assert main(_export(recorded, clone, to, "-j")) == 1
    assert _json(capsys)["ok"] is False
    assert main(_export(recorded, clone, tmp_path / "other", "--through", "99")) == 2
    assert main(_export(recorded, clone, tmp_path / "other", "--through", "0")) == 2
    capsys.readouterr()
    assert not (tmp_path / "other").exists()


def test_export_of_a_clone_that_does_not_verify_exits_1(
    recorded: Recorded, clone: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "missing-clone"
    assert main(_export(recorded, bad, tmp_path / "exported")) == 1
    assert capsys.readouterr().err
    assert not (tmp_path / "exported").exists()


# -- fork -------------------------------------------------------------------------------------------


def test_fork_makes_a_clone_that_resumes_and_verifies(
    recorded: Recorded, clone: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    new = tmp_path / "what-if"
    assert main(_fork(recorded, clone, new, "--at", "4", "--ttl", "P7D", "-j")) == 0
    envelope = _json(capsys)
    assert envelope["stage"] == "clone-fork" and envelope["ok"] is True
    artifacts = envelope["artifacts"]
    assert artifacts["tick"] == 4 and artifacts["cloneDir"] == str(new)
    assert artifacts["expires"] is not None and artifacts["expiresAt"].endswith("Z")

    assert main(["clone", "verify", str(new), "--state-dir", str(recorded.state)]) == 0
    capsys.readouterr()
    assert main(["clone", "resume", str(new), "--ticks", "2", "-j"]) == 0
    assert _json(capsys)["artifacts"]["tick"] == 6


def test_fork_text_says_how_to_carry_it_on_and_defaults_to_the_committed_tick(
    recorded: Recorded, clone: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    new = tmp_path / "what-if"
    assert main(_fork(recorded, clone, new)) == 0
    out = capsys.readouterr().out
    assert f"at tick {TICKS}" in out and "no expiry" in out
    assert f"fluxsim clone resume {new}" in out


def test_fork_refuses_a_target_that_exists_and_bad_arguments(
    recorded: Recorded, clone: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    new = tmp_path / "what-if"
    assert main(_fork(recorded, clone, new, "--at", "2")) == 0
    capsys.readouterr()
    assert main(_fork(recorded, clone, new, "--at", "2")) == 1
    other = tmp_path / "other"
    assert main(_fork(recorded, clone, other, "--at", "0")) == 2
    assert main(_fork(recorded, clone, other, "--at", str(TICKS + 1))) == 2
    assert main(_fork(recorded, clone, other, "--ttl", "P1M")) == 2
    capsys.readouterr()
    assert not other.exists()


# -- gc ---------------------------------------------------------------------------------------------


def test_gc_lists_with_a_dry_run_then_removes_only_the_expired_fork(
    recorded: Recorded,
    clone: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder = tmp_path / "forks"
    folder.mkdir()
    assert main(_fork(recorded, clone, folder / "short", "--at", "2", "--ttl", "PT1S")) == 0
    assert main(_fork(recorded, clone, folder / "long", "--at", "2", "--ttl", "P3650D")) == 0
    assert main(_fork(recorded, clone, folder / "none", "--at", "2")) == 0
    capsys.readouterr()
    monkeypatch.setattr(
        gc_module,
        "WallClock",
        lambda: WallClock(lambda: 0.0, lambda _: None, _now),
    )

    assert main(["clone", "gc", str(folder), "--dry-run", "-j"]) == 0
    dry = _json(capsys)["artifacts"]
    assert dry["dryRun"] is True
    assert [Path(e["path"]).name for e in dry["removed"]] == ["short"]
    assert (folder / "short").is_dir()

    assert main(["clone", "gc", str(folder)]) == 0
    out = capsys.readouterr().out
    assert "removed 1" in out and "short" in out
    assert not (folder / "short").exists()
    assert (folder / "long").is_dir() and (folder / "none").is_dir()


def test_gc_of_a_path_that_does_not_exist_is_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["clone", "gc", str(tmp_path / "nowhere")]) == 2
    assert capsys.readouterr().err
    with pytest.raises(SystemExit) as error:
        main(["clone", "gc"])
    assert error.value.code == 2


def test_a_statistical_alarm_is_a_warning_line_of_an_export_and_of_a_fork(
    recorded: Recorded,
    clone: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from flux_engine.clone.verify import StatisticalAlarm, VerifyReport

    alarm = StatisticalAlarm("ends", "vehicle_change", 2, "3 ends where 14.2000 are expected")
    monkeypatch.setattr(VerifyReport, "statistical_alarms", property(lambda self: (alarm,)))
    warning = (
        "warning: the statistical line ends of vehicle_change first fails in window 2 "
        "(3 ends where 14.2000 are expected): chance, or draws that do not follow the declared law"
    )
    assert main(_export(recorded, clone, tmp_path / "exported")) == 0
    assert warning in capsys.readouterr().out.splitlines()
    assert main(_fork(recorded, clone, tmp_path / "forked")) == 0
    assert (
        warning + "; the fork's own verify fails on it too" in capsys.readouterr().out.splitlines()
    )
    assert main(["clone", "verify", str(clone), "--state-dir", str(recorded.state)]) == 1
    assert "every row is the bundle's, but a statistical line fails" in capsys.readouterr().out
