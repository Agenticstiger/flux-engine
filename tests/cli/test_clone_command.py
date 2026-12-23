# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim clone start | step | resume | status | replay`` end to end, through the CLI's own ``main``.

Every test starts from a recorded run of the small continuable fleet
(``tests/clone/_recorded.py``), planned and applied once for the module.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from flux_engine.cli import main
from flux_engine.clone.plan_lines import _instant
from tests.clone._recorded import Recorded, build
from tests.clone._stamp import restamp, stream_file
from tests.stages._fleet import plan_outcome

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Recorded:
    return build(tmp_path_factory.mktemp("recorded"))


def _start_argv(held: Recorded, where: Path, *more: str) -> List[str]:
    return [
        "clone",
        "start",
        str(held.bundle),
        "--run-id",
        held.run_id,
        "--state-dir",
        str(held.state),
        "--clone-dir",
        str(where),
        "-j",
        *more,
    ]


def _artifacts(capsys: pytest.CaptureFixture[str]) -> Dict[str, Any]:
    document = json.loads(capsys.readouterr().out)
    assert document["ok"] is True
    artifacts: Dict[str, Any] = document["artifacts"]
    return artifacts


def _started(
    held: Recorded, where: Path, capsys: pytest.CaptureFixture[str], ticks: int
) -> Tuple[Dict[str, Any], Path]:
    assert main(_start_argv(held, where, "--ticks", str(ticks))) == 0
    return _artifacts(capsys), where


def test_start_step_and_status_agree_on_the_tick_and_the_head(
    recorded: Recorded, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    begun, clone = _started(recorded, tmp_path / "clone", capsys, 2)
    assert begun["tick"] == 2 and begun["stopped"] == "ticks"

    assert (
        main(
            ["clone", "step", str(clone), "--state-dir", str(recorded.state), "--ticks", "3", "-j"]
        )
        == 0
    )
    stepped = _artifacts(capsys)
    assert stepped["tick"] == 5 and stepped["head"] != begun["head"]

    assert main(["clone", "status", str(clone), "-j"]) == 0
    held = _artifacts(capsys)
    assert held["tick"] == 5 and held["head"] == stepped["head"]
    assert held["cloneId"] == stepped["cloneId"]


def test_replay_passes_with_the_true_head_and_refuses_a_wrong_one(
    recorded: Recorded, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    begun, _ = _started(recorded, tmp_path / "clone", capsys, 4)
    head = begun["head"]
    replay = [
        "clone",
        "replay",
        str(recorded.bundle),
        "--run-id",
        recorded.run_id,
        "--state-dir",
        str(recorded.state),
        "--through",
        "4",
    ]
    assert main([*replay, "--assert-head", head, "-j"]) == 0
    assert _artifacts(capsys)["head"] == head

    wrong = head[:-1] + ("0" if head[-1] != "0" else "1")
    assert main([*replay, "--assert-head", wrong]) == 1
    refusal = capsys.readouterr().err
    assert "FLX-3407" in refusal and wrong in refusal and head in refusal
    assert "fluxsim explain FLX-3407" in refusal


def test_a_bundle_with_no_continuation_block_is_refused_with_the_explain_pointer(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plain = build(tmp_path, name="plain", block=None)
    assert main(_start_argv(plain, tmp_path / "clone", "--ticks", "1")) == 1
    document = json.loads(capsys.readouterr().out)
    assert document["ok"] is False and document["error"]["code"] == "FLX-3403"
    assert "continuation" in document["error"]["message"]
    assert not (tmp_path / "clone").exists()

    human = [a for a in _start_argv(plain, tmp_path / "clone", "--ticks", "1") if a != "-j"]
    assert main(human) == 1
    assert "fluxsim explain FLX-3403" in capsys.readouterr().err


def test_ticks_and_until_cannot_be_given_together(
    recorded: Recorded, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for argv in (
        _start_argv(recorded, tmp_path / "a", "--ticks", "1", "--until", "2026-01-05"),
        ["clone", "step", str(tmp_path / "a"), "--ticks", "1", "--until", "2026-01-05"],
    ):
        with pytest.raises(SystemExit) as exited:
            main(argv)
        assert exited.value.code == 2
        assert "not allowed with argument" in capsys.readouterr().err


def test_a_clone_directory_that_cannot_be_used_names_its_code_and_where_to_read_more(
    recorded: Recorded, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    taken = tmp_path / "taken"
    taken.mkdir()
    (taken / "x").write_bytes(b"1")
    assert main(_start_argv(recorded, taken, "--ticks", "1")) == 1
    document = json.loads(capsys.readouterr().out)
    assert document["error"]["code"] == "FLX-3408" and "not empty" in document["error"]["message"]

    human = [a for a in _start_argv(recorded, taken, "--ticks", "1") if a != "-j"]
    assert main(human) == 1
    assert "fluxsim explain FLX-3408" in capsys.readouterr().err
    assert main(["clone", "status", str(tmp_path / "missing"), "-j"]) == 1
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "FLX-3408"


def test_a_bad_argument_is_a_usage_error_with_exit_code_2(
    recorded: Recorded, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(_start_argv(recorded, tmp_path / "pace", "--pace", "sideways", "--ticks", "1")) == 2
    refusal = capsys.readouterr()
    assert "pace" in refusal.err and "explain" not in refusal.err
    assert not (tmp_path / "pace").exists()
    replay = [
        "clone",
        "replay",
        str(recorded.bundle),
        "--run-id",
        recorded.run_id,
        "--state-dir",
        str(recorded.state),
        "--through",
        "-1",
        "--assert-head",
        "sha256:" + "0" * 64,
    ]
    assert main(replay) == 2
    assert "--through" in capsys.readouterr().err


def test_the_help_lists_the_five_subcommands(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exited:
        main(["clone", "--help"])
    assert exited.value.code == 0
    words = capsys.readouterr().out.split()
    assert all(name in words for name in ("start", "step", "resume", "status", "replay"))


def test_resume_from_a_checkpoint_and_from_genesis_and_status_lists_the_checkpoints(
    recorded: Recorded, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    begun, clone = _started(recorded, tmp_path / "clone", capsys, 4)
    state = ["--state-dir", str(recorded.state)]
    assert main(["clone", "resume", str(clone), *state, "--ticks", "2", "-j"]) == 0
    resumed = _artifacts(capsys)
    assert resumed["tick"] == 6 and resumed["resumedFrom"] == 4 and resumed["regenerated"] == 0
    assert main(["clone", "resume", str(clone), *state, "--from", "genesis", "--ticks", "0"]) == 0
    text = capsys.readouterr().out
    assert "resumed from genesis, 6 ticks regenerated" in text
    assert main(["clone", "status", str(clone)]) == 0
    assert "checkpoints: 0, 6" in capsys.readouterr().out
    assert main(["clone", "status", str(clone), "-j"]) == 0
    assert _artifacts(capsys)["checkpoints"] == [0, 6]


def test_a_refused_checkpoint_names_its_code_and_the_way_past_it(
    recorded: Recorded, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _, clone = _started(recorded, tmp_path / "clone", capsys, 3)
    receipt = json.loads((clone / "checkpoints.json").read_bytes())
    receipt["checkpoints"][-1]["head"] = "sha256:" + "00" * 32
    (clone / "checkpoints.json").write_bytes(
        json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode() + b"\n"
    )
    assert main(["clone", "resume", str(clone), "--state-dir", str(recorded.state)]) == 1
    err = capsys.readouterr().err
    assert "FLX-3409" in err and "tick 3" in err
    assert main(["explain", "FLX-3409"]) == 0
    assert "--from genesis" in capsys.readouterr().out


def test_plan_and_the_driver_report_one_reach(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    held = build(tmp_path, name="reach", last_day="2026-01-10")
    planned = plan_outcome(held.bundle, tmp_path / "state-plan")
    assert planned.success, planned.stderr
    line = planned.stdout.splitlines()[-1]

    assert main(_start_argv(held, tmp_path / "clone")) == 0
    assert _artifacts(capsys)["stopped"] == "reach"
    assert main(["clone", "status", str(tmp_path / "clone"), "-j"]) == 0
    reach = _artifacts(capsys)["reach"]
    assert reach is not None
    assert (
        f"reach {_instant(int(reach['until']))} (range end of {reach['emit']}.{reach['column']})"
        in line
    )


def test_every_example_digest_is_a_whole_digest() -> None:
    import re

    from flux_engine.cli.commands.clone import EXAMPLES

    found = [
        token
        for examples in EXAMPLES.values()
        for example in examples
        for token in re.findall(r"sha256:[0-9a-f]+", example.command)
    ]
    assert found and all(len(token) == len("sha256:") + 64 for token in found)


def test_a_bad_head_names_its_own_flag(
    recorded: Recorded, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = [
        "clone",
        "replay",
        str(recorded.bundle),
        "--run-id",
        recorded.run_id,
        "--through",
        "1",
        "--assert-head",
        "sha256:abc",
    ]
    with pytest.raises(SystemExit) as exited:
        main(argv)
    assert exited.value.code == 2
    message = capsys.readouterr().err
    assert "--assert-head must be" in message and "--assert-digest" not in message


def test_the_tick_size_claim_is_that_no_row_depends_on_it_but_the_head_does(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        main(["clone", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert "No row depends on the tick size, but the head does" in text
    assert "the tick size or where a run paused is in a digest" not in text


def test_status_escapes_every_name_it_prints(
    recorded: Recorded,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from flux_engine.clone import run

    _, clone = _started(recorded, tmp_path / "clone", capsys, 1)

    held = run.CloneStatus(
        clone_id="sha256:" + "0" * 64,
        tick=1,
        head="sha256:" + "1" * 64,
        g_ms=0,
        tick_ms=1,
        reach={"until": "5\x1b[2J", "emit": "e\nFAKE", "column": "c\x07"},
        rows={"s\x1b[31m": 2},
        streams=("s\x1b[31m",),
    )
    monkeypatch.setattr(run, "clone_status", lambda _path: held)
    assert main(["clone", "status", str(clone)]) == 0
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\x07" not in out and "\nFAKE" not in out
    assert "'e\\nFAKE'" in out


def test_an_os_error_inside_the_clone_directory_is_flx_3408(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from flux_engine.clone import run

    clone = tmp_path / "clone"

    def inside(_path: object) -> None:
        raise PermissionError(13, "Permission denied", str(clone / "leaves.ndjson"))

    monkeypatch.setattr(run, "clone_status", inside)
    assert main(["clone", "status", str(clone), "-j"]) == 1
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == "FLX-3408" and "leaves.ndjson" in error["message"]


def test_an_os_error_elsewhere_reaches_the_generic_handler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from flux_engine.clone import run

    def elsewhere(_path: object) -> None:
        raise PermissionError(13, "Permission denied", str(tmp_path / "other" / "file"))

    monkeypatch.setattr(run, "clone_status", elsewhere)
    assert main(["clone", "status", str(tmp_path / "clone"), "-j"]) == 1
    error = json.loads(capsys.readouterr().out)["error"]
    assert error.get("code") != "FLX-3408" and "PermissionError" in json.dumps(error)


# -- clone verify -----------------------------------------------------------------------------


def _verify_argv(held: Recorded, clone: Path, *more: str) -> List[str]:
    return ["clone", "verify", str(clone), "--state-dir", str(held.state), *more]


def test_verify_exits_0_for_a_clean_clone_and_reports_its_windows(
    recorded: Recorded, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _started(recorded, tmp_path / "clone", capsys, 9)
    assert main(_verify_argv(recorded, tmp_path / "clone", "-j")) == 0
    envelope = json.loads(capsys.readouterr().out)
    assert envelope["stage"] == "clone-verify" and envelope["ok"] is True
    report = envelope["artifacts"]
    assert report["ok"] is True and report["through"] == 9
    assert [w["ticks"] for w in report["windows"]] == [[1, 7], [8, 9]]
    assert report["privacyReceipt"]["status"] == "not-applicable"
    assert report["badge"]["text"] == "declared numbers only"
    assert report["notYetChecked"]
    assert report["bundle"]["from"] == "clone" and report["stateDir"]["from"] == "flag"
    assert report["runId"] == recorded.run_id

    assert main(_verify_argv(recorded, tmp_path / "clone", "--through", "3")) == 0
    text = capsys.readouterr().out
    assert f"state dir {recorded.state} (from the flag)" in text
    assert "(from the clone's source.json)" in text and f"run {recorded.run_id}" in text
    assert "record: pass" in text and "order: pass" in text
    assert "through tick 3 of P1D, head sha256:" in text
    assert "window 1 (ticks 1-3, partial): pass" in text
    assert "privacy receipt: the run pins no profile" in text and "entries: no entries" in text
    assert "not yet checked: the statistical lines" in text
    assert "the ends of entities that came after" not in text, "no entity comes to this clone"
    assert "the clone holds" in text
    assert "badge: declared numbers only" in text and "badge: verified" not in text


def test_verify_exits_1_for_a_receipt_that_does_not_hold_and_says_so(
    recorded: Recorded,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from flux_engine.clone import verify as verify_module
    from flux_engine.clone.receipt_check import ReceiptLine

    _started(recorded, tmp_path / "clone", capsys, 3)
    for status, detail, code in (("fail", "a link broke", 1), ("not-checked", "a file", 0)):
        line = ReceiptLine(status, detail)
        monkeypatch.setattr(verify_module, "check_receipt", lambda *args, line=line: line)
        assert main(_verify_argv(recorded, tmp_path / "clone")) == code
        text = capsys.readouterr().out
        shown = (
            "privacy receipt: FAIL: a link broke"
            if code
            else "privacy receipt: not checked: a file"
        )
        assert shown in text
        assert ("the clone does not hold" in text) is bool(code)


def test_verify_exits_1_for_a_tick_the_bundle_does_not_give(
    recorded: Recorded, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _started(recorded, tmp_path / "clone", capsys, 4)
    original = stream_file(tmp_path / "clone", 2).read_bytes()
    assert original
    restamp(tmp_path / "clone", 2, original.replace(b'"u"', b'"d"', 1))
    assert main(_verify_argv(recorded, tmp_path / "clone", "-j")) == 1
    envelope = json.loads(capsys.readouterr().out)
    assert envelope["ok"] is False and envelope["artifacts"]["record"]["failing"]["tick"] == 2
    assert envelope["error"]["message"] == "the clone does not hold"
    assert envelope["artifacts"]["checkedThrough"] == 1
    assert envelope["artifacts"]["notChecked"] == {"ticks": [2, 4], "windows": [1, 1]}

    assert main(_verify_argv(recorded, tmp_path / "clone")) == 1
    text = capsys.readouterr().out
    assert "record: FAIL, tick 2" in text and "the clone does not hold" in text
    assert "stored head sha256:" in text and "not the bundle's" in text
    assert ", head sha256:" not in text
    assert "order: pass through tick 1" in text
    assert "window 1 (ticks 2-4): not checked, the record does not hold from tick 2" in text


def test_verify_exits_1_when_the_recorded_run_does_not_generate_again(
    recorded: Recorded,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import dataclasses
    import importlib

    apply_module = importlib.import_module("flux_engine.stages.apply")

    _started(recorded, tmp_path / "clone", capsys, 2)
    real = apply_module.apply

    def other_digest(*args: Any, **kwargs: Any) -> Any:
        result = real(*args, **kwargs)
        artifacts = dict(result.artifacts)
        artifacts["run_digest"] = "sha256:" + "0" * 64
        return dataclasses.replace(result, _artifacts=artifacts)

    monkeypatch.setattr(apply_module, "apply", other_digest)
    assert main(_verify_argv(recorded, tmp_path / "clone", "-j")) == 1
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == "FLX-3407"


def test_verify_says_no_tick_checked_for_the_order_when_the_record_fails_at_tick_1(
    recorded: Recorded, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _started(recorded, tmp_path / "clone", capsys, 3)
    original = stream_file(tmp_path / "clone", 1).read_bytes()
    assert original
    restamp(tmp_path / "clone", 1, original.replace(b'"u"', b'"d"', 1))
    assert main(_verify_argv(recorded, tmp_path / "clone", "-j")) == 1
    artifacts = json.loads(capsys.readouterr().out)["artifacts"]
    assert artifacts["checkedThrough"] == 0 and artifacts["ok"] is False
    assert artifacts["order"]["status"] == "not-checked"
    assert main(_verify_argv(recorded, tmp_path / "clone")) == 1
    assert "order: no tick checked" in capsys.readouterr().out


def test_verify_refuses_a_tick_outside_the_clone_and_a_directory_that_does_not_hold(
    recorded: Recorded, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _started(recorded, tmp_path / "clone", capsys, 2)
    assert main(_verify_argv(recorded, tmp_path / "clone", "--through", "3")) == 2
    assert "committed tick" in capsys.readouterr().err
    assert main(_verify_argv(recorded, tmp_path / "clone", "--through", "0")) == 2
    capsys.readouterr()

    (tmp_path / "clone" / "stray").write_text("x", "utf-8")
    assert main(_verify_argv(recorded, tmp_path / "clone", "-j")) == 1
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == "FLX-3408" and "does not hold" in error["message"]


def test_verify_exits_2_for_a_bundle_that_is_not_a_directory(
    recorded: Recorded, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _started(recorded, tmp_path / "clone", capsys, 1)
    typo = tmp_path / "typo"
    assert main(_verify_argv(recorded, tmp_path / "clone", "--bundle", str(typo))) == 2
    assert f"clone: the bundle {typo} is not a directory; give --bundle" in capsys.readouterr().err


def test_verify_refuses_a_clone_with_no_committed_tick(
    recorded: Recorded, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _started(recorded, tmp_path / "clone", capsys, 0)
    assert main(_verify_argv(recorded, tmp_path / "clone")) == 2
    assert "nothing to verify: the clone has committed no tick" in capsys.readouterr().err
    assert main(_verify_argv(recorded, tmp_path / "clone", "--through", "1")) == 2
    assert "nothing to verify" in capsys.readouterr().err


def test_verify_text_names_a_failing_entity_by_ordinal_and_a_leaf_failure() -> None:
    from flux_engine.cli.commands.clone import _verify_text
    from flux_engine.clone import verify as v

    failing = v.FailingRow("events", 12, "event:matches_transition", 7)
    window = v.WindowReport(
        1, 1, 3, False, {"event:matches_transition": v.LineResult("fail", 4, failing)}
    )
    report = v.VerifyReport(
        clone_id="sha256:" + "0" * 64,
        through=3,
        head="sha256:" + "1" * 64,
        record=v.RecordReport(2, (3, None)),
        order=v.OrderReport(checked_through=2),
        windows=(window,),
        bundle=("/b\x1b[31m", "flag"),
        state_dir=(".flux", "default"),
        run_id="0" * 16,
        input_digest="sha256:" + "2" * 64,
        genesis="sha256:" + "3" * 64,
        tick_ms=6 * 3_600_000,
    )
    text = _verify_text(report)
    assert "through tick 3 of PT6H, stored head sha256:" in text
    assert "first failing: entity 7 of stream events, its first row in the window: 12" in text
    assert "record: FAIL, tick 3, the leaf, is not what the bundle gives" in text
    assert "\x1b" not in text and "(from the flag)" in text and "(the default)" in text
    assert (
        report.as_document()["windows"][0]["lines"]["event:matches_transition"]["failing"]["entity"]
        == 7
    )
