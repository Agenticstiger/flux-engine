# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Saving the inputs and running them, on made-up files and with no engine."""

from __future__ import annotations

import importlib
import json
import signal
import sys
import time
import types
from pathlib import Path
from typing import Any, List, Optional, Tuple

import pytest

from flux_last_release import selection, worker

REPOSITORY = Path(__file__).resolve().parents[3]


class Inputs(types.SimpleNamespace):
    """What ``author_bundle`` is given, with nothing optional set."""

    overlay: Any = None
    consumers_path: Optional[Path] = None
    history: Any = None
    window: Optional[Tuple[str, str]] = None


@pytest.fixture
def capture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    cases = tmp_path / "cases"
    cases.mkdir()
    monkeypatch.setenv("LAST_RELEASE_CASES", str(cases))
    sys.modules.pop("flux_last_release.capture", None)
    return importlib.import_module("flux_last_release.capture")


def _inputs(tmp_path: Path, **given: Any) -> Inputs:
    (tmp_path / "a.fluid.yml").write_text("a: 1\n", "utf-8")
    (tmp_path / "p.json").write_text("{}", "utf-8")
    return Inputs(contract_path=tmp_path / "a.fluid.yml", profile_path=tmp_path / "p.json", **given)


def _saved(capture: Any) -> List[Any]:
    return [
        json.loads(path.read_text("utf-8")) for path in sorted(capture.CASES.glob("*/case.json"))
    ]


def test_an_input_is_saved_once_with_every_option_it_was_given(
    capture: Any, tmp_path: Path
) -> None:
    (tmp_path / "c.yml").write_text("consumers: []\n", "utf-8")
    given = _inputs(
        tmp_path, consumers_path=tmp_path / "c.yml", window=("2026-01-01", "2026-02-01")
    )
    for _ in range(2):
        capture.save(given, ("--clone",))
    (case,) = _saved(capture)
    assert case["test"].endswith("::test_an_input_is_saved_once_with_every_option_it_was_given")
    assert case["init"] == [
        *("--contract", "a.fluid.yml", "--profile", "profile.json"),
        *("--consumers", "consumers.yml", "--window", "2026-01-01", "2026-02-01", "--clone"),
    ]
    capture.save(given)  # without --clone it is another input
    assert len(_saved(capture)) == 2


def test_what_the_command_line_cannot_be_given_again_is_written_down(
    capture: Any, tmp_path: Path
) -> None:
    capture.save(_inputs(tmp_path, overlay=object()))
    capture.save(_inputs(tmp_path, history=object()))
    assert _saved(capture) == []
    said = (capture.CASES / "skipped.txt").read_text("utf-8").splitlines()
    assert [line.split("\t")[0] for line in said] == ["an overlay", "a history that no file holds"]


def test_a_test_that_gives_a_file_that_is_not_there_loses_no_input(
    capture: Any, tmp_path: Path
) -> None:
    capture.save(_inputs(tmp_path, consumers_path=tmp_path / "none.yml"))
    capture.save(Inputs(contract_path=Path("contract"), profile_path=Path("profile")))
    said = (capture.CASES / "skipped.txt").read_text("utf-8")
    assert said.count("a file that does not exist") == 2
    assert _saved(capture) == [] and not (capture.CASES / "errors.txt").exists()


def test_the_plugin_stops_init_keeps_its_later_options_and_writes_down_what_goes_wrong(
    capture: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The four places it wraps, on stand-ins with the engine's names."""
    modules = {
        name: types.ModuleType(f"flux_engine.{name}")
        for name in ("author", "author.bundle", "author.declared_history", "cli", "cli._init")
    }
    monkeypatch.setitem(sys.modules, "flux_engine", types.ModuleType("flux_engine"))
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, f"flux_engine.{name}", module)
    author, bundle = modules["author"], modules["author.bundle"]
    history, init = modules["author.declared_history"], modules["cli._init"]
    author.AuthorError = type("AuthorError", (Exception,), {})  # type: ignore[attr-defined]
    author.bundle, author.declared_history = bundle, history  # type: ignore[attr-defined]
    modules["cli"]._init = init  # type: ignore[attr-defined]
    history.read_history_file = lambda path: object()  # type: ignore[attr-defined]
    given = _inputs(tmp_path)
    init.run_init = lambda directory, **_: bundle.author_bundle(given)  # type: ignore[attr-defined]
    capture.pytest_configure(None)
    with pytest.raises(author.AuthorError):
        init.run_init("x", clone=True, strict=True, allow=("/a", "/b"))
    (case,) = _saved(capture)
    assert case["init"][4:] == ["--clone", "--strict", "--allow", "/a", "--allow", "/b"]
    with pytest.raises(author.AuthorError):
        bundle.author_bundle(object())  # nothing that can be saved
    assert "AttributeError" in (capture.CASES / "errors.txt").read_text("utf-8")


def test_a_file_that_cannot_be_collected_is_written_down_as_lost(capture: Any) -> None:
    capture.pytest_collectreport(types.SimpleNamespace(failed=False, nodeid="tests/a.py"))
    assert not (capture.CASES / "errors.txt").exists()
    capture.pytest_collectreport(types.SimpleNamespace(failed=True, nodeid="tests/b.py"))
    assert "tests/b.py cannot be collected" in (capture.CASES / "errors.txt").read_text("utf-8")


def _command(monkeypatch: pytest.MonkeyPatch, main: Any) -> None:
    monkeypatch.setitem(sys.modules, "flux_engine", types.ModuleType("flux_engine"))
    cli = types.ModuleType("flux_engine.cli")
    cli.main = main  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "flux_engine.cli", cli)


def test_a_command_is_its_exit_code_its_error_and_its_artifacts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def main(argv: List[str]) -> int:
        assert argv == ["-j", "run"]
        print(json.dumps({"error": {"code": "FLX-1", "message": "no"}, "artifacts": {"a": 1}}))
        return 1

    _command(monkeypatch, main)
    assert worker.call(["run"], 5) == {
        "exit": 1,
        "code": "FLX-1",
        "error": "no",
        "artifacts": {"a": 1},
    }


def test_a_crash_and_a_command_that_does_not_end_are_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def crash(argv: List[str]) -> int:
        raise KeyError("x")

    _command(monkeypatch, crash)
    assert worker.call(["run"], 5)["exit"] == "crash"
    held = signal.signal(signal.SIGALRM, worker._stop)
    try:
        _command(monkeypatch, lambda argv: time.sleep(30))
        found = worker.call(["run"], 1)
    finally:
        signal.signal(signal.SIGALRM, held)
    assert found["exit"] == "timeout" and found["error"] == "no answer in 1 s"


def test_the_seed_of_a_bundle_is_replaced_and_no_other_number() -> None:
    text = "spec:\n  seed: 42\n  rows: 42\n  note: a seed: 42\n"
    assert worker.SEED.subn(r"\g<1>7", text) == (text.replace("  seed: 42\n", "  seed: 7\n", 1), 1)


def test_a_test_file_that_reaches_init_through_a_helper_is_run_too(tmp_path: Path) -> None:
    author = tmp_path / "tests" / "author"
    author.mkdir(parents=True)
    (author / "helpers.py").write_text(
        "def _run():\n    return run_init('x')\n\ndef written():\n    return _run()\n\ndef other():\n    return 1\n",
        "utf-8",
    )
    (author / "test_a.py").write_text("from .helpers import written\n", "utf-8")
    (author / "test_b.py").write_text("from tests.author.helpers import other\n", "utf-8")
    (author / "test_c.py").write_text("from tests.author import helpers\n", "utf-8")
    (author / "test_d.py").write_text("author_bundle(1)\n", "utf-8")
    found = selection.files_that_call_init(tmp_path)
    assert found == [f"tests/author/test_{name}.py" for name in "acd"]


def test_the_files_of_this_repository_are_found() -> None:
    found = selection.files_that_call_init(REPOSITORY)
    assert "tests/author/test_association_parent_rows.py" in found  # through a helper alone
    assert len(found) > 100
