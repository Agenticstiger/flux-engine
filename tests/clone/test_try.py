# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim clone try``: a clone's first ticks in seconds, with no data, sink or container.

The built-in demo world (a lending library) runs once for the module, through the CLI's own
``main``; the other tests read that one run or refuse before any run starts.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from flux_engine.cli import main
from flux_engine.clone.demo import DEMO_PURPOSES, demo_files
from flux_engine.clone.demo.sample import try_clone, watch_clone

pytestmark = pytest.mark.integration

#: The demo world's genesis run digest and its head after ten one-day ticks. A change that moves
#: either names the new value here and in a GOLDEN-CHANGELOG.md row, as the starter bundle's does.
DEMO_RUN_DIGEST = "sha256:e7ee920a33d683dee3b729d59cf69b5255eca4fc81c88897d9cf1549495ea83b"
DEMO_HEAD_10 = "sha256:7f4361587a8a4781ff478354602d0527a0b5282d565deacac79f11c649e84af5"


def _run(argv: List[str], capsys: pytest.CaptureFixture[str]) -> Tuple[int, str, str]:
    code = main(argv)
    out, err = capsys.readouterr()
    return code, out, err


@pytest.fixture(scope="module")
def demo_document(tmp_path_factory: pytest.TempPathFactory) -> Dict[str, Any]:
    where = tmp_path_factory.mktemp("cwd")
    before = os.getcwd()
    os.chdir(where)
    try:
        report = try_clone(None, ticks=10, rows=2)
    finally:
        os.chdir(before)
    assert not any(where.iterdir()), "try leaves nothing behind in the working directory"
    return report.as_document()


def test_the_demo_runs_ten_ticks_and_pins_its_genesis_and_head(
    demo_document: Dict[str, Any],
) -> None:
    assert [tick["tick"] for tick in demo_document["ticks"]] == list(range(1, 11))
    assert demo_document["genesis"] == DEMO_RUN_DIGEST
    assert demo_document["head"] == DEMO_HEAD_10
    assert demo_document["world"] == "demo" and demo_document["bundle"] is None
    assert demo_document["streams"] == ["membership_change"]
    assert demo_document["kind"] == "try"


def test_the_document_names_each_streams_columns_in_their_order(
    demo_document: Dict[str, Any],
) -> None:
    # The --json envelope sorts keys, so a sample row alone cannot say the stream's column order.
    assert demo_document["columns"] == {
        "membership_change": [
            "event_id",
            "member_id",
            "op",
            "changed_at",
            "recorded_at",
            "before_plan",
            "after_plan",
        ]
    }


def test_each_tick_names_its_window_its_rows_and_at_most_the_sample_asked_for(
    demo_document: Dict[str, Any],
) -> None:
    total = 0
    for tick in demo_document["ticks"]:
        assert tick["from"] < tick["to"]
        count = tick["counts"]["membership_change"]
        total += count
        sample = tick["sample"]["membership_change"]
        assert len(sample) == min(count, 2)
        for row in sample:
            assert set(row) == {
                "event_id",
                "member_id",
                "op",
                "changed_at",
                "recorded_at",
                "before_plan",
                "after_plan",
            }
            assert row["op"] in {"c", "u", "d"}
    assert total > 0, "ten days of a lending library move some memberships"


def test_the_command_prints_one_line_per_tick_and_a_next_step(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("flux_engine.cli._output.progress_enabled", lambda **_: True)
    code, out, err = _run(["clone", "try", "--ticks", "3", "--rows", "1"], capsys)
    assert code == 0, err
    lines = [line for line in out.splitlines() if line.startswith("tick ")]
    assert [line.split()[1] for line in lines] == ["1", "2", "3"]
    assert "membership_change" in lines[0]
    assert "next: fluxsim clone try --save" in err
    assert not any(tmp_path.iterdir())


def test_the_json_document_is_the_envelope_of_clone_try(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    code, out, err = _run(["clone", "try", "--ticks", "2", "--rows", "0", "--json"], capsys)
    assert code == 0, err
    document = json.loads(out)
    assert document["stage"] == "clone-try" and document["ok"] is True
    ticks = document["artifacts"]["ticks"]
    assert [tick["tick"] for tick in ticks] == [1, 2]
    assert all(tick["sample"]["membership_change"] == [] for tick in ticks)


def test_save_writes_the_demo_bundle_and_a_try_of_it_gives_the_demo_head(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], demo_document: Dict[str, Any]
) -> None:
    target = tmp_path / "library"
    code, out, err = _run(["clone", "try", "--save", str(target), "--json"], capsys)
    assert code == 0, err
    assert json.loads(out)["artifacts"]["kind"] == "save"
    assert sorted(path.name for path in target.iterdir()) == sorted(DEMO_PURPOSES)
    for held in demo_files():
        assert (target / held.name).read_bytes() == held.data
    again = try_clone(target, ticks=10, rows=0).as_document()
    assert again["world"] == "bundle" and again["bundle"] == str(target)
    assert again["head"] == demo_document["head"]


def test_save_refuses_a_directory_that_is_not_empty(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "held.txt").write_text("mine", "utf-8")
    code, _, err = _run(["clone", "try", "--save", str(tmp_path)], capsys)
    assert code == 2
    assert "is not empty" in err
    assert sorted(path.name for path in tmp_path.iterdir()) == ["held.txt"]


@pytest.mark.parametrize(
    "argv, said",
    [
        (["clone", "try", "BUNDLE", "--save", "OUT"], "--save writes the demo world"),
        (["clone", "try", "--watch"], "--watch needs a bundle"),
        (["clone", "try", "--save", "OUT", "--watch"], "--save writes the demo world and runs"),
        (["clone", "try", "BUNDLE", "--watch", "--json"], "--watch and --json"),
        (["clone", "try", "--ticks", "0"], "--ticks"),
        (["clone", "try", "--rows", "-1"], "--rows"),
        (["clone", "try", ""], "the bundle is an empty path"),
        (["clone", "try", "--save", ""], "--save is an empty path"),
        (["clone", "try", "--save", "OUT", "--ticks", "10"], "--save writes the demo world and"),
        (["clone", "try", "--save", "OUT", "--rows", "3"], "--save writes the demo world and"),
        (["clone", "try", "--save", "OUT", "--tick", "P1D"], "--save writes the demo world and"),
        (["clone", "try", "--save", "OUT", "--scale", "2"], "--save writes the demo world and"),
        (
            ["clone", "start", "BUNDLE", "--run-id", "x", "--clone-dir", "OUT", "--scale", "2"],
            "the run records its size",
        ),
    ],
)
def test_usage_errors_exit_2_before_anything_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], argv: List[str], said: str
) -> None:
    argv = [str(tmp_path / part) if part in ("BUNDLE", "OUT") else part for part in argv]
    code, _, err = _run(argv, capsys)
    assert code == 2
    assert said in err
    assert not any(tmp_path.iterdir())


def test_a_bundle_without_a_continuation_block_is_refused_by_its_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from flux_engine.starter import scaffold

    scaffold(tmp_path / "starter")
    code, _, err = _run(["clone", "try", str(tmp_path / "starter")], capsys)
    assert code == 1
    assert "FLX-" in err


def test_watch_runs_again_when_a_file_of_the_bundle_changes(tmp_path: Path) -> None:
    target = tmp_path / "library"
    from flux_engine.clone.demo import save_demo

    save_demo(target)
    seen: List[str] = []
    rounds = iter(range(4))

    def sleep(_seconds: float) -> None:
        step = next(rounds)
        if step == 1:
            path = target / "simulation.flux.yml"
            path.write_text(path.read_text("utf-8").replace("mean: '180'", "mean: '90'"), "utf-8")
            os.utime(path, (1, 1))
        if step == 3:
            raise KeyboardInterrupt

    runs = watch_clone(
        target,
        ticks=2,
        rows=0,
        show=lambda report: seen.append(report.head),
        sleep=sleep,
    )
    assert runs == 2
    assert len(seen) == 2 and seen[0] != seen[1]


def test_every_demo_file_has_a_purpose() -> None:
    assert [held.name for held in demo_files()] == list(DEMO_PURPOSES)
    assert all(held.purpose for held in demo_files())


@pytest.mark.unit
def test_pyproject_ships_every_demo_file_in_the_wheel() -> None:
    import fnmatch
    import tomllib

    root = Path(__file__).resolve().parents[2]
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    patterns = project["tool"]["setuptools"]["package-data"]["flux_engine.clone.demo"]
    for name in DEMO_PURPOSES:
        assert any(fnmatch.fnmatch(f"bundle/{name}", pattern) for pattern in patterns), name


def test_a_refused_try_leaves_no_temporary_directory_and_says_its_code_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import tempfile

    scratch = tmp_path / "tmp"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    code, _, err = _run(["clone", "try", str(tmp_path / "missing")], capsys)
    assert code == 1
    assert err.count("FLX-3107: bundle directory not found") == 1
    assert not any(scratch.iterdir())


def test_watch_of_a_missing_bundle_is_refused_by_its_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, err = _run(["clone", "try", str(tmp_path / "missing"), "--watch"], capsys)
    assert code == 1
    assert "FLX-3107" in err


def test_watch_reports_a_refusal_and_keeps_watching(tmp_path: Path) -> None:
    from flux_engine.clone.demo import save_demo

    target = tmp_path / "library"
    save_demo(target)
    path = target / "simulation.flux.yml"
    good = path.read_text("utf-8")
    path.write_text(good.replace("kind: Simulation", "kind: Simulation\n  : broken"), "utf-8")
    shown: List[str] = []
    refused: List[str] = []
    rounds = iter(range(4))

    def sleep(_seconds: float) -> None:
        step = next(rounds)
        if step == 0:
            path.write_text(good, "utf-8")
            os.utime(path, (2, 2))
        if step == 2:
            raise KeyboardInterrupt

    runs = watch_clone(
        target,
        ticks=1,
        rows=0,
        show=lambda report: shown.append(report.head),
        refused=lambda error: refused.append(str(error)),
        sleep=sleep,
    )
    assert runs == 2
    assert len(refused) == 1 and "FLX-" in refused[0]
    assert len(shown) == 1


def test_a_row_reaches_the_terminal_with_no_control_or_bidi_character() -> None:
    from flux_engine.cli.commands.clone import _row_text

    text = _row_text({"note": "a‮b\x1b[2Jc d"})
    assert text.isascii()
    assert "\\u202e" in text and "\\u001b" in text


def test_a_signal_while_the_clone_steps_ends_the_try_instead_of_reporting_fewer_ticks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import flux_engine.clone.run as clone_run

    started = clone_run.start_clone

    def interrupted(*args: Any, **kwargs: Any) -> Any:
        from dataclasses import replace

        return replace(started(*args, **{**kwargs, "ticks": 1}), stopped="signal")

    monkeypatch.setattr(clone_run, "start_clone", interrupted)
    with pytest.raises(KeyboardInterrupt):
        try_clone(None, ticks=3, rows=0)


def test_ticks_past_year_9999_are_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    code, _, err = _run(["clone", "try", "--ticks", "5", "--tick", "P700000D"], capsys)
    assert code == 2
    assert "year 9999" in err


def test_a_genesis_above_the_try_ceiling_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("flux_engine.clone.demo.sample.MOST_GENESIS_ROWS", 100)
    code, _, err = _run(["clone", "try"], capsys)
    assert code == 1
    assert "above the 100 a try runs" in err


def test_a_tick_larger_than_a_try_reads_is_named_as_too_large(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from flux_engine.clone.run import CloneError

    monkeypatch.setattr("flux_engine.clone.demo.sample._MOST_TICK_BYTES", 10)
    with pytest.raises(CloneError, match="larger than"):
        try_clone(None, ticks=10, rows=0)


def test_rows_of_several_streams_are_printed_under_their_stream() -> None:
    from flux_engine.cli.commands.clone import _try_text
    from flux_engine.clone.demo.sample import TriedTick, TryReport

    tick = TriedTick(
        1,
        "2026-01-01T00:00:00Z",
        "2026-01-02T00:00:00Z",
        {"a": 1, "b": 1},
        {"a": ({"x": 1},), "b": ({"y": 2},)},
    )
    text = _try_text(
        TryReport(
            "demo",
            None,
            "sha256:0",
            "sha256:1",
            "2026-01-01T00:00:00Z",
            ("a", "b"),
            {"a": ("x",), "b": ("y",)},
            (tick,),
        )
    )
    lines = text.splitlines()
    assert lines[2:6] == ["  a", '    {"x": 1}', "  b", '    {"y": 2}']
    assert lines[-1].startswith("1 tick, head")


def test_a_bundle_named_demo_is_reported_as_a_bundle(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.clone.demo import save_demo

    save_demo(tmp_path / "demo")
    monkeypatch.chdir(tmp_path)
    code, out, err = _run(["clone", "try", "demo", "--ticks", "1", "--rows", "0"], capsys)
    assert code == 0, err
    assert out.splitlines()[0].startswith("bundle demo; genesis ")
    code, out, err = _run(["clone", "try", "demo", "--ticks", "1", "--rows", "0", "--json"], capsys)
    artifacts = json.loads(out)["artifacts"]
    assert (artifacts["world"], artifacts["bundle"]) == ("bundle", "demo")


def test_an_interrupted_try_on_the_command_line_exits_130_with_one_line(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupted(*_: Any, **__: Any) -> Any:
        raise KeyboardInterrupt

    monkeypatch.setattr("flux_engine.clone.demo.sample.try_clone", interrupted)
    code, out, err = _run(["clone", "try", "--ticks", "1"], capsys)
    assert code == 130
    assert out == "" and err == "clone: interrupted; the try's temporary directory is removed\n"


def test_a_saved_path_reaches_the_terminal_escaped(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "lib\x1b[31mred"
    code, out, err = _run(["clone", "try", "--save", str(target)], capsys)
    assert code == 0, err
    assert "\x1b" not in out and "wrote the demo world to " in out
    (target / "held.txt").write_text("mine", "utf-8")
    code, _, err = _run(["clone", "try", "--save", str(target)], capsys)
    assert code == 2 and "\x1b" not in err


def test_a_refusal_said_twice_by_the_stage_names_its_code_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib
    from types import SimpleNamespace

    from flux_engine.clone.demo import sample
    from flux_engine.core.errors import FluxError

    said = "FLX-3107: bundle directory not found -- "
    monkeypatch.setattr(
        importlib.import_module("flux_engine.stages.run"),
        "run",
        lambda *_, **__: SimpleNamespace(
            success=False, error_code="FLX-3107", stderr=f"{said}{said}{tmp_path} is gone\n"
        ),
    )
    with pytest.raises(FluxError) as raised:
        sample._genesis(tmp_path, tmp_path / "state")
    assert str(raised.value).count("FLX-3107") == 1
    assert str(raised.value).endswith(f"{tmp_path} is gone")


def test_a_scaled_try_sizes_the_genesis_and_says_the_size(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    code, out, _ = _run(["clone", "try", "--scale", "3", "--ticks", "2", "--rows", "1"], capsys)
    assert code == 0 and ", --scale 3\n" in out
    code, out, _ = _run(
        ["clone", "try", "--scale", "3.0", "--ticks", "2", "--rows", "1", "--json"], capsys
    )
    document = json.loads(out)["artifacts"]
    assert code == 0 and document["scale"] == "3", "the size is as the plan records it"
    assert document["genesis"] != DEMO_RUN_DIGEST


def test_a_try_with_no_scale_has_the_document_it_had(demo_document: Dict[str, Any]) -> None:
    assert "scale" not in demo_document


def test_a_scale_of_one_changes_nothing_a_clone_reads(demo_document: Dict[str, Any]) -> None:
    sized = try_clone(None, ticks=10, rows=2, scale="1").as_document()
    assert sized.pop("scale") == "1"
    assert sized == demo_document


@pytest.mark.parametrize("scale", ["0", "-1", "nan", "inf", "1e3", "2x", "1000001", "", True])
def test_a_scale_that_is_no_size_is_refused_by_its_code_before_anything_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scale: Any
) -> None:
    from flux_engine.core.errors import FluxError

    monkeypatch.chdir(tmp_path)
    with pytest.raises(FluxError) as caught:
        try_clone(None, ticks=1, rows=1, scale=scale)
    assert caught.value.code.code == "FLX-3405"
    assert not any(tmp_path.iterdir())


def test_the_command_refuses_a_scale_that_is_no_size_at_parse_time(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as caught:
        main(["clone", "try", "--scale", "0"])
    assert caught.value.code == 2
    assert "FLX-3405" in capsys.readouterr().err


def test_a_scaled_genesis_above_the_try_ceiling_names_the_scale_and_the_way_out(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("flux_engine.clone.demo.sample.MOST_GENESIS_ROWS", 100)
    code, _, err = _run(["clone", "try", "--scale", "2"], capsys)
    assert code == 1
    assert "at --scale 2, above the 100 a try runs" in err
    assert "fluxsim clone up, or give a smaller --scale" in err


def test_watch_sizes_each_try(tmp_path: Path) -> None:
    from flux_engine.clone.demo import save_demo

    bundle = tmp_path / "world"
    save_demo(bundle)
    shown: List[Any] = []

    def stop(_: float) -> None:
        raise KeyboardInterrupt

    watch_clone(bundle, ticks=1, rows=1, scale="2", show=shown.append, sleep=stop)
    assert [report.scale for report in shown] == ["2"]


def test_a_scale_far_above_the_ceiling_is_refused_before_any_emit_is_planned(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Planning a world of 146 million rows takes minutes; the declared rows already say no."""
    import flux_engine.stages.pipeline as pipeline

    def planning(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the emits were planned")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(pipeline, "_planned_with_projections", planning)
    code, _, err = _run(["clone", "try", "--scale", "10000"], capsys)
    assert code == 1
    assert "plans at least 6,500,000 rows at --scale 10000" in err
    assert "fluxsim clone up, or give a smaller --scale" in err


def test_the_early_look_never_counts_more_rows_than_the_plans_hold(tmp_path: Path) -> None:
    import flux_engine.stages.pipeline as pipeline
    from flux_engine.clone.demo import save_demo
    from flux_engine.stages.run import run

    seen: Dict[str, int] = {}
    early, late = pipeline._require_declared_rows_within, pipeline._require_rows_within

    def floor(emits: Any, most: Any) -> None:
        seen["floor"] = sum(
            e.declared_row_count
            for e in emits
            if e.declared_row_count is not None
            and not e.is_reference
            and (e.fidelity is not None or e.generated_by_plugin)
        )
        early(emits, most)

    def counted(planned: Any, most: Any) -> None:
        seen["plans"] = sum(p.plan.rows for p in planned if p.plan is not None)
        late(planned, most)

    save_demo(tmp_path / "bundle")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(pipeline, "_require_declared_rows_within", floor)
        patch.setattr(pipeline, "_require_rows_within", counted)
        for scale in ("0.5", "2"):
            result = run(tmp_path / "bundle", state_dir=tmp_path / f"s{scale}", scale=scale)
            assert result.success, result.stderr
            assert 0 < seen["floor"] <= seen["plans"], (scale, seen)
