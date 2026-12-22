# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The palette's fork, export and collect in ``fluxsim clone tui`` (ADR 0045 section 5).

The command line is parsed without Textual; the app runs headless through Textual's pilot on a real
clone of the demo world, and forks, exports and collects it for real once.
"""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest

pytest.importorskip("textual")

from flux_engine.api.stages import StageResult  # noqa: E402
from flux_engine.cli import main  # noqa: E402
from flux_engine.clone import stages  # noqa: E402
from flux_engine.clone.tui import _model  # noqa: E402
from flux_engine.clone.tui._app import CloneApp  # noqa: E402
from tests.clone.tui.test_tui import _drive, _workers_done  # noqa: E402

pytestmark = pytest.mark.integration


# -- the command line -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "line, action",
    [
        ("fork copy", _model.Action("fork", place="copy")),
        ("fork copy 2", _model.Action("fork", place="copy", tick=2)),
        ("fork copy 2 p7d", _model.Action("fork", place="copy", tick=2, ttl="P7D")),
        ("FORK forks/copy PT6H 1", _model.Action("fork", place="forks/copy", tick=1, ttl="PT6H")),
        ("export out", _model.Action("export", place="out")),
        ("export out 3", _model.Action("export", place="out", tick=3)),
        ("collect", _model.Action("collect")),
        ("collect dry-run", _model.Action("collect", dry_run=True)),
    ],
)
def test_the_palette_reads_fork_export_and_collect(line: str, action: _model.Action) -> None:
    assert _model.parse_command(line) == action


@pytest.mark.parametrize(
    "line, said",
    [
        ("fork", "fork takes the new clone's name or path"),
        ("fork copy 1 2", "is neither a tick nor a ttl"),
        ("fork copy P7D P1D", "is neither a tick nor a ttl"),
        ("fork copy soon", "is neither a tick nor a ttl"),
        ("export", "export takes the folder to write the run under"),
        ("export out soon", "export takes the folder to write the run under"),
        ("export out 1 2", "export takes the folder to write the run under"),
        ("collect now", "collect takes nothing, or dry-run"),
    ],
)
def test_a_line_the_palette_cannot_read_says_how_to_write_it(line: str, said: str) -> None:
    with pytest.raises(_model.CommandError, match=said):
        _model.parse_command(line)


def test_the_usage_names_every_command() -> None:
    with pytest.raises(_model.CommandError) as caught:
        _model.parse_command("frob")
    for verb in ("pause", "resume", "speed PACE", "stop", "fork NAME", "export DIR", "collect"):
        assert verb in str(caught.value)


# -- what runs ------------------------------------------------------------------------------------


class _Stages:
    """Stands in for the fork, export and gc stages and records what each was asked."""

    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []

    def fork(self, clone_dir: Any, **arguments: Any) -> StageResult:
        self.calls.append({"verb": "fork", "clone": clone_dir, **arguments})
        document = {
            "tick": arguments["at"] or 2,
            "cloneDir": str(arguments["clone_dir_new"]),
            "expiresAt": None,
        }
        return StageResult(stage="clone-fork", exit_code=0, _artifacts=document)

    def export(self, clone_dir: Any, **arguments: Any) -> StageResult:
        self.calls.append({"verb": "export", "clone": clone_dir, **arguments})
        run_dir = Path(arguments["to"]) / "runs" / "0123456789abcdef"
        document = {"runId": "0123456789abcdef", "runDir": str(run_dir)}
        return StageResult(stage="clone-export", exit_code=0, _artifacts=document)

    def gc(self, paths: Any, *, dry_run: bool) -> StageResult:
        self.calls.append({"verb": "gc", "paths": list(paths), "dry_run": dry_run})
        document = {
            "dryRun": dry_run,
            "removed": [],
            "kept": [{"path": str(paths[0]), "reason": "a process holds its writer lock"}],
            "notExpired": [],
        }
        return StageResult(stage="clone-gc", exit_code=0, _artifacts=document)


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> _Stages:
    recorded = _Stages()
    monkeypatch.setattr(stages, "fork_stage", recorded.fork)
    monkeypatch.setattr(stages, "export_stage", recorded.export)
    monkeypatch.setattr(stages, "gc_stage", recorded.gc)
    return recorded


def test_a_bare_fork_name_goes_where_clone_up_puts_a_clone(tmp_path: Path, fake: _Stages) -> None:
    clone = tmp_path / "library"
    said = _model.run_action(
        _model.parse_command("fork copy 1 P7D"), clone, read_only=False, root=tmp_path
    )
    assert fake.calls == [
        {
            "verb": "fork",
            "clone": clone,
            "clone_dir_new": tmp_path / ".flux" / "clones" / "copy",
            "at": 1,
            "ttl": "P7D",
        }
    ]
    assert said == "fork: made .flux/clones/copy at tick 1, no expiry"


def test_a_fork_path_and_an_export_folder_are_taken_under_the_root(
    tmp_path: Path, fake: _Stages
) -> None:
    clone = tmp_path / "library"
    _model.run_action(
        _model.parse_command("fork forks/copy"), clone, read_only=False, root=tmp_path
    )
    said = _model.run_action(
        _model.parse_command("export out 2"), clone, read_only=False, root=tmp_path
    )
    assert fake.calls[0]["clone_dir_new"] == tmp_path / "forks" / "copy"
    assert fake.calls[1]["to"] == tmp_path / "out" and fake.calls[1]["through"] == 2
    assert said == (
        "export: run 0123456789abcdef written to out/runs/0123456789abcdef; "
        "next: fluxsim verify BUNDLE --run-id 0123456789abcdef --state-dir out"
    )


def _refused(fake: _Stages, root: Path, line: str, clone: str = "library") -> str:
    """What the palette says to *line* for the clone *root*/*clone*, which must run no stage."""
    said = _model.run_action(_model.parse_command(line), root / clone, read_only=False, root=root)
    assert fake.calls == [], said
    return said


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symbolic links")
@pytest.mark.parametrize(
    "link, line, named",
    [
        ("out", "fork out/copy", "out/copy"),
        ("out", "export out", "out"),
        ("out", "export out/inner", "out/inner"),
        ("deep/out", "export deep/out/inner", "deep/out/inner"),
        (".flux", "fork copy", ".flux/clones/copy"),
        (".flux/clones", "fork copy", ".flux/clones/copy"),
    ],
)
def test_a_place_that_crosses_a_link_is_refused_before_anything_runs(
    tmp_path: Path, fake: _Stages, link: str, line: str, named: str
) -> None:
    root = tmp_path / "project"
    outside = tmp_path / "outside"
    outside.mkdir()
    linked = root / link
    linked.parent.mkdir(parents=True)
    # A relative link out of the root: out -> ../outside (one more .. for each folder it is in).
    os.symlink(Path(*[".."] * len(Path(link).parts)) / "outside", linked)
    assert linked.resolve() == outside.resolve()
    assert f"{named} crosses a link or a file" in _refused(fake, root, line)
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize(
    "line",
    ["export notes.txt", "export notes.txt/inner", "fork notes.txt/copy", "export gone/inner"],
)
def test_a_place_through_a_file_or_a_dangling_link_is_refused_before_anything_runs(
    tmp_path: Path, fake: _Stages, line: str
) -> None:
    (tmp_path / "notes.txt").write_text("a file, not a folder")
    if hasattr(os, "symlink"):
        os.symlink("not-there", tmp_path / "gone")
    elif "gone" in line:
        pytest.skip("needs symbolic links")
    assert "crosses a link or a file" in _refused(fake, tmp_path, line)
    assert not (tmp_path / "not-there").exists()


def test_a_place_through_real_folders_is_taken_as_before(tmp_path: Path, fake: _Stages) -> None:
    (tmp_path / "out" / "inner").mkdir(parents=True)
    said = _model.run_action(
        _model.parse_command("export out/inner/runs 2"),
        tmp_path / "library",
        read_only=False,
        root=tmp_path,
    )
    assert fake.calls[0]["to"] == tmp_path / "out" / "inner" / "runs", said


@pytest.mark.parametrize("line", ["fork /tmp/copy", "fork ../copy", "export ../out", "export /out"])
def test_a_place_outside_the_root_is_refused_before_anything_runs(
    tmp_path: Path, fake: _Stages, line: str
) -> None:
    assert "give a path under the root" in _refused(fake, tmp_path, line)


@pytest.mark.parametrize("line", ["export library", "export library/out", "fork library/inner"])
def test_a_place_that_is_a_clone_or_lies_inside_one_is_refused_before_anything_runs(
    tmp_path: Path, fake: _Stages, line: str
) -> None:
    clone = tmp_path / "library"
    clone.mkdir()
    (clone / "clone.json").write_text("{}")
    assert "is a clone or lies inside one" in _refused(fake, tmp_path, line)


def test_collect_sweeps_the_selected_clone_alone_and_says_why_it_was_kept(
    tmp_path: Path, fake: _Stages
) -> None:
    clone = tmp_path / "library"
    said = _model.run_action(
        _model.parse_command("collect dry-run"), clone, read_only=False, root=tmp_path
    )
    assert fake.calls == [{"verb": "gc", "paths": [clone], "dry_run": True}]
    assert said == (
        "collect: would remove 0, kept 1, not expired 0; kept: a process holds its writer lock; "
        "dry run: nothing was removed"
    )


@pytest.mark.parametrize("line", ["fork copy", "export out", "collect"])
def test_read_only_refuses_fork_export_and_collect_before_anything_runs(
    tmp_path: Path, fake: _Stages, line: str
) -> None:
    said = _model.run_action(
        _model.parse_command(line), tmp_path / "library", read_only=True, root=tmp_path
    )
    assert said == _model.READ_ONLY_REFUSAL
    assert fake.calls == []


def test_a_refused_fork_is_said_not_raised(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(clone_dir: Any, **_: Any) -> StageResult:
        return StageResult(stage="clone-fork", exit_code=1, stderr="FLX-3407: the record fails")

    monkeypatch.setattr(stages, "fork_stage", refused)
    said = _model.run_action(
        _model.parse_command("fork copy"), tmp_path / "library", read_only=False, root=tmp_path
    )
    assert said == "fork: FLX-3407: the record fails"


# -- in the app, for real -------------------------------------------------------------------------


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A root holding one stopped clone of the demo world, two ticks in, named ``library``."""
    root = tmp_path_factory.mktemp("clones")
    state = tmp_path_factory.mktemp("state")
    argv = ["clone", "up", "--clone-dir", str(root / "library"), "--state-dir", str(state)]
    assert main([*argv, "--ticks", "2"]) == 0
    return root


@pytest.fixture
def root(world: Path, tmp_path: Path) -> Path:
    where = tmp_path / "root"
    shutil.copytree(world, where)
    return where


async def _command(pilot: Any, text: str) -> None:
    names = {" ": "space", ":": "colon", "?": "question_mark", "-": "minus", "/": "slash"}
    await pilot.press(*(names.get(letter, letter) for letter in ":" + text))
    await pilot.press("enter")


async def _said(pilot: Any, prefix: str, seconds: float = 90.0) -> str:
    """The message line once it starts with *prefix*, after at most *seconds*; else as it stands."""
    deadline = time.monotonic() + seconds
    while not pilot.app.last_message.startswith(prefix) and time.monotonic() < deadline:
        await pilot.pause(0.05)
    await _workers_done(pilot.app)
    await pilot.pause()
    return str(pilot.app.last_message)


def _labels(app: CloneApp) -> List[str]:
    return [entry.label for entry in app.model.ordered()]


def test_the_palette_forks_collects_and_exports_a_clone(root: Path) -> None:
    app = CloneApp(root)
    said: List[str] = []
    seen: List[List[str]] = []

    async def script(pilot: Any) -> None:
        await _command(pilot, "fork copy 1 PT1S")
        said.append(await _said(pilot, "fork: made"))
        seen.append(_labels(app))
        await pilot.press("up")  # the fork sorts above the library
        await pilot.pause()
        time.sleep(1.1)  # the fork's ttl runs out
        await _command(pilot, "collect dry-run")
        said.append(await _said(pilot, "collect: would"))
        await _command(pilot, "collect")
        said.append(await _said(pilot, "collect: removed"))
        seen.append(_labels(app))
        await _command(pilot, "export out 2")
        said.append(await _said(pilot, "export: run"))

    _drive(app, script)
    assert said[0].startswith("fork: made .flux/clones/copy at tick 1, expires "), said[0]
    assert seen[0] == [".flux/clones/copy", "library"]
    assert said[1].startswith("collect: would remove 1, kept 0"), said[1]
    assert said[2].startswith("collect: removed 1, kept 0"), said[2]
    assert seen[1] == ["library"]
    assert not (root / ".flux" / "clones" / "copy").exists()
    assert said[3].startswith("export: run "), said[3]
    runs = list((root / "out" / "runs").iterdir())
    assert len(runs) == 1 and (runs[0] / "plan.json").is_file()


def test_read_only_refuses_a_fork_typed_through_the_app(root: Path) -> None:
    app = CloneApp(root, read_only=True)

    async def script(pilot: Any) -> None:
        app.command("fork copy")
        await _workers_done(app)
        await pilot.pause()

    _drive(app, script)
    assert app.last_message == _model.READ_ONLY_REFUSAL
    assert not (root / ".flux").exists()


def test_the_keys_in_force_name_fork_export_and_collect(root: Path) -> None:
    app = CloneApp(root)
    keys: List[str] = []

    async def script(pilot: Any) -> None:
        await pilot.press("question_mark")
        keys.append(app.last_message)

    _drive(app, script)
    assert f": command ({_model.PALETTE_HINT})" in keys[0]
    for verb in ("fork NAME [AT] [TTL]", "export DIR [THROUGH]", "collect [dry-run]"):
        assert verb in keys[0]
