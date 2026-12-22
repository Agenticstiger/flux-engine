# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim clone tui`` (ADR 0045 section 5), driven headless through Textual's pilot.

The clones are real ones made by ``fluxsim clone up`` on the built-in demo world. Actions are checked
against a patched request function; one test steers a real running clone and ends it.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import signal
import subprocess
import sys
import time
import tomllib
from dataclasses import replace
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterator, List, Tuple

import pytest

pytest.importorskip("textual")

from textual.widgets import DataTable  # noqa: E402

from flux_engine.api.stages import StageResult  # noqa: E402
from flux_engine.cli import main  # noqa: E402
from flux_engine.clone import stages  # noqa: E402
from flux_engine.clone.tui import _model  # noqa: E402
from flux_engine.clone.tui._app import CloneApp, DetailScreen  # noqa: E402

pytestmark = pytest.mark.integration

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="the control file is POSIX only")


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
    """A copy of the world, so a test that adds or changes a directory leaves the others alone."""
    where = tmp_path / "root"
    shutil.copytree(world, where)
    return where


async def _workers_done(app: CloneApp) -> None:
    """Wait for every worker; a refresh that the next one cancelled is not a failure."""
    await asyncio.gather(*(worker.wait() for worker in list(app.workers)), return_exceptions=True)


def _drive(app: CloneApp, script: Callable[[Any], Awaitable[None]]) -> None:
    async def run() -> None:
        async with app.run_test(size=(140, 40)) as pilot:
            await _workers_done(app)
            await pilot.pause()
            await script(pilot)

    asyncio.run(run())


async def _keys(pilot: Any, text: str) -> None:
    names = {" ": "space", ":": "colon", "?": "question_mark"}
    await pilot.press(*(names.get(letter, letter) for letter in text))


async def _settle(pilot: Any) -> None:
    await _workers_done(pilot.app)
    await pilot.pause()


async def _command(pilot: Any, text: str) -> None:
    await _keys(pilot, ":" + text)
    await pilot.press("enter")
    await _settle(pilot)


async def _until(pilot: Any, ready: Callable[[], bool], seconds: float = 30.0) -> bool:
    """Let the app run until *ready()* holds, for at most *seconds*; whether it held.

    A palette command runs in a worker thread that waits for the clone to answer, and ``_settle`` can
    look before that worker has started, so a read straight after ``_command`` may see the state from
    before it. The caller asserts on what it waited for, so a timeout fails there with the value in hand.
    """
    deadline = time.monotonic() + seconds
    while not ready():
        if time.monotonic() >= deadline:
            return False
        await pilot.pause(0.05)
    return True


async def _said(pilot: Any, prefix: str) -> str:
    """The message line once it starts with *prefix*, after at most 30 seconds; else as it stands."""
    await _until(pilot, lambda: bool(pilot.app.last_message.startswith(prefix)))
    return str(pilot.app.last_message)


def _clone_ready(directory: Path, seconds: float = 90.0) -> None:
    """Wait until the clone in *directory* can be steered: its writer holds it, it reads as a clone the list
    shows, and its writer has said who it is.

    A writer takes the directory's lock as it starts to make the directory, before it is a clone the list can
    read. A list read in that moment is empty, so the palette answers "no clone to act on" and writes no
    request: the lock alone does not say the clone is ready.
    """
    from flux_engine.clone import browse
    from flux_engine.clone.control import liveness, read_live

    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if liveness(directory) != "stopped" and read_live(directory) is not None:
                found = browse.find_clones(directory.parent, include_root=True)
                if Path(directory.name) in found.clones:
                    browse.read_clone(directory)
                    return
        except Exception:
            pass
        time.sleep(0.05)
    pytest.fail(f"the clone in {directory} was not ready in {seconds:g} s")


async def _live(pilot: Any, directory: Path, surface: str) -> Any:
    """The live record of the clone in *directory* once it names *surface* as the one that asked, after at
    most 30 seconds; else as it stands."""
    from flux_engine.clone.control import read_live

    def named() -> bool:
        held = read_live(directory)
        return held is not None and held.surface == surface

    await _until(pilot, named)
    return read_live(directory)


def _cells(app: CloneApp) -> List[Tuple[str, ...]]:
    from textual.widgets import DataTable

    table = app.query_one(DataTable)
    return [tuple(str(cell) for cell in table.get_row_at(i)) for i in range(table.row_count)]


def _everything(app: CloneApp) -> str:
    """All the text on the list and the message line."""
    message = app.last_message
    return "\n".join(" | ".join(row) for row in _cells(app)) + "\n" + message


# -- the list ------------------------------------------------------------------------------------


def test_the_list_shows_a_stopped_clone_with_its_tick_rows_and_badge(root: Path) -> None:
    app = CloneApp(root)
    seen: List[Tuple[str, ...]] = []

    async def script(pilot: Any) -> None:
        seen.extend(_cells(app))

    _drive(app, script)
    assert len(seen) == 1
    name, state, tick, rate, lag, rows, badge = seen[0]
    assert (name, state, tick) == ("library", "stopped", "2")
    assert rate == "-" and lag == "-" and rows == "membership_change 15"
    assert badge == "declared numbers only"


def test_a_directory_that_is_not_a_clone_and_a_link_are_not_listed(
    root: Path, tmp_path: Path
) -> None:
    (root / "notes").mkdir()
    (root / "empty").mkdir()
    elsewhere = tmp_path / "elsewhere"
    shutil.copytree(root / "library", elsewhere)
    (root / "linked").symlink_to(elsewhere, target_is_directory=True)
    model = _model.ClonesModel(root)
    model.scan()
    assert [entry.label for entry in model.ordered()] == ["library"]
    assert not any((root / "notes").iterdir()) and not any((root / "empty").iterdir())


def test_the_root_may_itself_be_a_clone(root: Path) -> None:
    model = _model.ClonesModel(root / "library")
    model.scan()
    assert [entry.label for entry in model.ordered()] == ["."]


def test_a_clone_in_the_default_directory_of_up_is_listed(tmp_path: Path) -> None:
    result = stages.up_stage(None, ticks=1, state_dir=tmp_path / ".flux")
    assert result.success, result.stderr
    model = _model.ClonesModel(tmp_path)
    model.scan()
    (entry,) = model.ordered()
    assert entry.label.startswith(".flux/clones/") and entry.tick == 1


def test_the_list_holds_the_clones_every_other_surface_lists(root: Path) -> None:
    for name in ("deep/er/one", "x/two"):
        shutil.copytree(root / "library", root / name)
    for number in range(300):
        (root / f"file-{number:03d}").write_text("not a clone")
    (root / "zzz").mkdir()
    shutil.copytree(root / "library", root / "zzz" / "last")
    model = _model.ClonesModel(root)
    model.scan()
    listed = stages.list_stage(root).artifacts["clones"]
    assert sorted(entry.label for entry in model.ordered()) == sorted(
        item["path"].as_posix() for item in listed
    )
    assert "zzz/last" in [entry.label for entry in model.ordered()]


def test_a_scan_that_a_bound_cut_short_says_so(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from flux_engine.clone import browse

    real = browse.find_clones
    monkeypatch.setattr(browse, "find_clones", lambda where, **kw: real(where, max_entries=1, **kw))
    shutil.copytree(root / "library", root / "other")
    app = CloneApp(root)
    seen: List[str] = []

    async def script(pilot: Any) -> None:
        await _settle(pilot)
        seen.append(app.last_message)

    _drive(app, script)
    assert "the list is cut short" in seen[0] and "entry limit (1)" in seen[0]


def test_a_rescan_that_a_bound_cut_short_keeps_the_clones_it_knew(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.clone import browse

    shutil.copytree(root / "library", root / "other")
    model = _model.ClonesModel(root)
    model.scan()
    assert [entry.label for entry in model.ordered()] == ["library", "other"]
    real = browse.find_clones
    monkeypatch.setattr(browse, "find_clones", lambda where, **kw: real(where, max_entries=1, **kw))
    model.scan()
    assert model.reasons
    assert [entry.label for entry in model.ordered()] == ["library", "other"]
    monkeypatch.setattr(browse, "find_clones", real)
    shutil.rmtree(root / "other")
    model.scan()
    assert model.reasons == ()
    assert [entry.label for entry in model.ordered()] == ["library"]


def test_a_periodic_rescan_says_the_list_is_cut_short_too(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.clone import browse

    monkeypatch.setattr(_model, "RESCAN_EVERY", 1)
    shutil.copytree(root / "library", root / "other")
    app = CloneApp(root)
    seen: List[str] = []

    async def script(pilot: Any) -> None:
        await _settle(pilot)
        real = browse.find_clones
        monkeypatch.setattr(
            browse, "find_clones", lambda where, **kw: real(where, max_entries=1, **kw)
        )
        app.say("something else")
        app._tick()
        await _settle(pilot)
        seen.append(app.last_message)

    _drive(app, script)
    assert "the list is cut short" in seen[0] and "entry limit (1)" in seen[0]


def test_a_refresh_glances_and_reads_in_full_only_when_something_moved(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = _model.ClonesModel(root)
    model.scan()
    glances: List[int] = []
    readings: List[int] = []
    real_glance, real_reading = stages.glance_at, stages.reading_of
    monkeypatch.setattr(stages, "glance_at", lambda *a: glances.append(1) or real_glance(*a))
    monkeypatch.setattr(stages, "reading_of", lambda *a: readings.append(1) or real_reading(*a))
    model.refresh()
    model.refresh()
    assert len(glances) == 2 and readings == []


def test_a_clone_whose_tick_moves_every_refresh_is_read_in_full_once_per_period(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.clone import browse

    model = _model.ClonesModel(root)
    model.scan()
    clock = [1000.0]
    monkeypatch.setattr(_model.time, "monotonic", lambda: clock[0])
    held = next(iter(model.entries.values()))
    model.entries[held.path] = replace(held, read_at=clock[0])
    moves = [held.tick]
    real_glance = stages.glance_at

    def moving(path: Any, known: int, head: str) -> Any:
        moves.append(moves[-1] + 1)
        return replace(real_glance(path, known, head), tick=moves[-1])

    monkeypatch.setattr(stages, "glance_at", moving)
    reads: List[int] = []
    real_read = browse.read_clone
    monkeypatch.setattr(browse, "read_clone", lambda *a, **k: reads.append(1) or real_read(*a, **k))
    for _ in range(4):
        clock[0] += 1.0
        model.refresh()
    assert reads == []
    assert next(iter(model.entries.values())).tick == moves[-1]
    clock[0] += _model.FULL_READING_SECONDS
    model.refresh()
    assert reads == [1]


def test_a_clone_that_changed_state_is_read_in_full_again(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = _model.ClonesModel(root)
    model.scan()
    real_glance = stages.glance_at
    monkeypatch.setattr(stages, "glance_at", lambda *a: replace(real_glance(*a), state="running"))
    readings: List[int] = []
    real_reading = stages.reading_of
    monkeypatch.setattr(stages, "reading_of", lambda *a: readings.append(1) or real_reading(*a))
    model.refresh()
    assert readings == [1]


def test_the_periodic_full_reading_takes_the_cheap_look_before_it_opens(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.clone.directory import CloneDirectory

    model = _model.ClonesModel(root)
    model.scan()
    monkeypatch.setattr(_model, "FULL_READING_SECONDS", 0.0)
    (root / "library" / "clone.json").write_text(" " * (64 * 1024 + 1))
    opened: List[Any] = []
    real = CloneDirectory.open.__func__  # type: ignore[attr-defined]

    def counting(cls: Any, path: Any, **options: Any) -> Any:
        opened.append(path)
        return real(cls, path, **options)

    monkeypatch.setattr(CloneDirectory, "open", classmethod(counting))
    model.refresh()
    assert opened == []
    assert next(iter(model.entries.values())).error


def test_the_timer_redraws_the_list_about_once_a_second(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = CloneApp(root)
    steps: List[int] = []
    real = _model.ClonesModel.refresh
    monkeypatch.setattr(_model.ClonesModel, "refresh", lambda self: steps.append(1) or real(self))

    async def script(pilot: Any) -> None:
        await pilot.pause(2.3)
        await _settle(pilot)

    _drive(app, script)
    assert 1 <= len(steps) <= 3


# -- the detail ----------------------------------------------------------------------------------


def test_enter_opens_the_detail_with_the_view_the_last_request_and_the_badge(root: Path) -> None:
    app = CloneApp(root)
    shown: List[str] = []

    async def script(pilot: Any) -> None:
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, DetailScreen)
        from textual.widgets import Static

        shown.append(str(app.screen.query_one("#detail", Static).render()))
        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, DetailScreen)

    _drive(app, script)
    text = shown[0]
    assert "state stopped: no process runs it" in text
    assert "last request: none" in text
    assert "tick 2, head sha256:" in text
    assert "rows: membership_change 15" in text
    assert "badge: declared numbers only" in text
    assert "bundle pins no profile" in text
    assert "receipt digest" not in text


def test_the_detail_says_when_the_lock_was_not_probed(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from flux_engine.clone import control

    monkeypatch.setattr(control, "sys", SimpleNamespace(platform="win32"))
    model = _model.ClonesModel(root)
    model.scan()
    entry = next(iter(model.entries.values()))
    assert f"note: {control.NOT_PROBED}" in _model.detail_lines(entry)
    assert not (root / "library" / ".lock").exists()


def test_a_receipt_digest_is_shown_as_the_reading_holds_it(root: Path) -> None:
    model = _model.ClonesModel(root)
    model.scan()
    entry = next(iter(model.entries.values()))
    badge = replace(entry.view.badge, receipt_digest="sha256:" + "ab" * 32)
    held = replace(entry.reading, view=replace(entry.view, badge=badge))
    lines = _model.detail_lines(replace(entry, reading=held))
    assert "receipt digest: sha256:" + "ab" * 32 in lines


# -- the palette ---------------------------------------------------------------------------------


class _Requests:
    """A stand-in for the control stage that records what the view asked."""

    def __init__(self) -> None:
        self.calls: List[Tuple[str, Path, Any, str]] = []

    def __call__(
        self,
        verb: str,
        clone_dir: Any,
        *,
        pace: Any = None,
        surface: str = "api",
        wait: float = 5.0,
    ) -> StageResult:
        from flux_engine.api.clone import CloneControlResult

        self.calls.append((verb, Path(clone_dir), pace, surface))
        control = CloneControlResult(
            sequence=len(self.calls),
            surface=surface,
            acknowledged=True,
            state_now={"pause": "paused", "resume": "running", "stop": "stopped"}.get(
                verb, "running"
            ),
            pace_now=pace,
        )
        return StageResult(stage=f"clone-{verb}", exit_code=0, _artifacts={"control": control})


def test_the_palette_sends_each_verb_as_the_tui_surface(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    requests = _Requests()
    monkeypatch.setattr(stages, "control_stage", requests)
    app = CloneApp(root)
    said: List[str] = []

    async def script(pilot: Any) -> None:
        for line in ("pause", "resume", "speed x60", "stop"):
            await _command(pilot, line)
            said.append(app.last_message)

    _drive(app, script)
    assert requests.calls == [
        ("pause", root / "library", None, "tui"),
        ("resume", root / "library", None, "tui"),
        ("speed", root / "library", "x60", "tui"),
        ("stop", root / "library", None, "tui"),
    ]
    assert said[0] == "pause: the clone is paused (request 1)"
    assert said[2] == "speed: the clone is running, pace x60 (request 3)"


def test_the_palette_also_acts_from_the_detail(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    requests = _Requests()
    monkeypatch.setattr(stages, "control_stage", requests)
    app = CloneApp(root)

    async def script(pilot: Any) -> None:
        await pilot.press("enter")
        await pilot.pause()
        await _command(pilot, "pause")

    _drive(app, script)
    assert [call[0] for call in requests.calls] == ["pause"]


def test_escape_closes_the_command_line_before_it_leaves_the_detail(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    requests = _Requests()
    monkeypatch.setattr(stages, "control_stage", requests)
    app = CloneApp(root)

    async def script(pilot: Any) -> None:
        await pilot.press("enter")
        await pilot.pause()
        await _keys(pilot, ":pa")
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, DetailScreen)
        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, DetailScreen)

    _drive(app, script)
    assert requests.calls == []


def test_a_refused_request_is_said_not_raised(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(verb: str, clone_dir: Any, **_: Any) -> StageResult:
        return StageResult(stage="clone-pause", exit_code=1, stderr="clone: no process runs it")

    monkeypatch.setattr(stages, "control_stage", refused)
    app = CloneApp(root)

    async def script(pilot: Any) -> None:
        await _command(pilot, "pause")

    _drive(app, script)
    assert app.last_message == "pause: clone: no process runs it"


def test_a_line_that_is_no_command_is_said_and_sends_nothing(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    requests = _Requests()
    monkeypatch.setattr(stages, "control_stage", requests)
    app = CloneApp(root)
    said: List[str] = []

    async def script(pilot: Any) -> None:
        for line in ("frob", "speed", "pause now", "x\x1b[2J"):
            await _command(pilot, line)
            said.append(app.last_message)

    _drive(app, script)
    assert requests.calls == []
    assert said[0].startswith("unknown command frob;") and "speed PACE" in said[0]
    assert said[1] == "speed takes one pace: max, realtime, live or xN"
    assert said[2] == "pause takes no argument"
    assert "\x1b" not in said[3]


def test_a_pace_the_clone_refuses_is_said(root: Path) -> None:
    app = CloneApp(root)

    async def script(pilot: Any) -> None:
        await _command(pilot, "speed sideways")

    _drive(app, script)
    assert app.last_message.startswith("speed: ")
    assert "\x1b" not in app.last_message


# -- read-only -----------------------------------------------------------------------------------


def test_read_only_refuses_every_action_and_hides_the_command_key(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    requests = _Requests()
    monkeypatch.setattr(stages, "control_stage", requests)
    app = CloneApp(root, read_only=True)
    keys: List[str] = []

    async def script(pilot: Any) -> None:
        await _keys(pilot, ":")
        await pilot.pause()
        assert app.last_message == _model.READ_ONLY_REFUSAL
        app.command("pause")
        await _settle(pilot)
        assert app.last_message == _model.READ_ONLY_REFUSAL
        assert app.check_action("palette", ()) is False
        await _keys(pilot, "?")
        keys.append(app.last_message)

    _drive(app, script)
    assert requests.calls == []
    assert "command" not in keys[0] and "read-only" in keys[0]


def test_the_keys_in_force_name_the_palette_when_actions_are_on(root: Path) -> None:
    app = CloneApp(root)
    keys: List[str] = []

    async def script(pilot: Any) -> None:
        await _keys(pilot, "?")
        keys.append(app.last_message)

    _drive(app, script)
    assert f": command ({_model.PALETTE_HINT})" in keys[0] and "q quit" in keys[0]


def test_on_windows_actions_are_refused_and_the_view_runs_read_only(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    requests = _Requests()
    monkeypatch.setattr(stages, "control_stage", requests)
    monkeypatch.setattr(_model, "_is_windows", lambda: True)
    app = CloneApp(root)
    assert app.read_only
    assert _model.run_action(_model.Action("pause"), root / "library", read_only=False) == (
        _model.READ_ONLY_REFUSAL
    )

    async def script(pilot: Any) -> None:
        assert "Windows" in app.last_message
        await _keys(pilot, ":")
        assert app.last_message == _model.READ_ONLY_REFUSAL

    _drive(app, script)
    assert requests.calls == []


# -- hostile names -------------------------------------------------------------------------------


_HOSTILE = "bad\x1b[2J\u202egnp.exe\x07[red]x"


def test_a_hostile_clone_name_is_shown_escaped(root: Path) -> None:
    shutil.copytree(root / "library", root / _HOSTILE)
    app = CloneApp(root)
    seen: List[str] = []

    async def script(pilot: Any) -> None:
        seen.append(_everything(app))
        await pilot.press("down", "enter")
        await pilot.pause()
        from textual.widgets import Static

        seen.append(str(app.screen.query_one("#detail", Static).render()))

    _drive(app, script)
    for text in seen:
        for bad in ("\x1b", "\u202e", "\x07"):
            assert bad not in text
    assert "\\x1b" in seen[0] and "\\u202e" in seen[0]
    assert "[red]x" in seen[0]


def test_a_hostile_stream_name_is_shown_escaped(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.api.clone import StreamRows

    real = stages.reading_of

    def hostile(where: Any) -> Any:
        held = real(where)
        view = replace(held.view, rows=(StreamRows(_HOSTILE, 3),), clone_id="id\x1b]0;x\x07")
        return replace(held, view=view)

    monkeypatch.setattr(stages, "reading_of", hostile)
    app = CloneApp(root)
    seen: List[str] = []

    async def script(pilot: Any) -> None:
        seen.append(_everything(app))
        await pilot.press("enter")
        await pilot.pause()
        from textual.widgets import Static

        seen.append(str(app.screen.query_one("#detail", Static).render()))

    _drive(app, script)
    for text in seen:
        for bad in ("\x1b", "\u202e", "\x07"):
            assert bad not in text
    assert "\\x1b" in seen[0] and "\\x1b" in seen[1]


# -- a real running clone ------------------------------------------------------------------------


@posix_only
def test_the_palette_steers_a_running_detached_clone(
    world: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The palette waits 3 seconds for the clone to acknowledge a request and then shows the state it has
    # seen. A clone on a runner shared with other jobs can take longer, so the wait is a deadline here.
    monkeypatch.setattr(_model, "ACTION_WAIT_SECONDS", 30.0)
    bundle = tmp_path / "bundle"
    from flux_engine.clone.demo import save_demo

    save_demo(bundle)
    root = tmp_path / "live"
    root.mkdir()
    fluxsim = [sys.executable, "-m", "flux_engine.cli"]
    child = subprocess.Popen(
        [
            *fluxsim,
            "clone",
            "up",
            str(bundle),
            "--clone-dir",
            str(root / "running"),
            "--state-dir",
            str(tmp_path / "state"),
            "--pace",
            "x3600",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        _clone_ready(root / "running")
        app = CloneApp(root)
        states: List[str] = []

        async def script(pilot: Any) -> None:
            await _command(pilot, "pause")
            states.append(await _said(pilot, "pause: the clone is paused"))
            live = await _live(pilot, root / "running", "tui")
            assert live is not None and live.surface == "tui", (live, app.last_message)
            await _command(pilot, "speed x60")
            states.append(await _said(pilot, "speed: the clone is"))
            await _command(pilot, "stop")
            states.append(await _said(pilot, "stop: the clone is stopped"))

        _drive(app, script)
        assert states[0].startswith("pause: the clone is paused")
        assert states[1].startswith("speed: the clone is")
        assert states[2].startswith("stop: the clone is stopped")
        child.wait(timeout=30)
    finally:
        if child.poll() is None:
            os.killpg(child.pid, signal.SIGKILL)
            child.wait()


# -- a clone whose writer has the directory and has not finished making it ----------------------------


@pytest.fixture
def unfinished(world: Path, tmp_path: Path) -> Iterator[Tuple[Path, Path, Path]]:
    """A root holding a clone whose writer lock is held while its ``clone.json`` is not there yet.

    That is the moment a starting writer takes the directory's lock, before the directory is a clone the
    list can read. The fixture yields the root, the clone's directory and where ``clone.json`` waits;
    the test puts it back when the writer is to be done.
    """
    import fcntl

    root = tmp_path / "unfinished"
    shutil.copytree(world, root)
    clone = root / "library"
    waiting = tmp_path / "clone.json.waiting"
    shutil.move(str(clone / "clone.json"), str(waiting))
    descriptor = os.open(clone, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    fcntl.flock(descriptor, fcntl.LOCK_EX)
    try:
        yield root, clone, waiting
    finally:
        os.close(descriptor)


@posix_only
def test_a_clone_whose_writer_holds_its_directory_but_is_not_readable_yet_is_not_to_act_on(
    unfinished: Tuple[Path, Path, Path],
) -> None:
    """The lock says running, the list is empty, and the palette writes no request.

    This is what a steering test sees when it starts as soon as the lock is held, so it must wait for more.
    """
    from flux_engine.clone.control import liveness

    root, clone, _ = unfinished
    assert liveness(clone) == "running"
    seen: dict = {}

    async def script(pilot: Any) -> None:
        await _command(pilot, "pause")
        seen["message"] = pilot.app.last_message
        seen["rows"] = pilot.app.query_one(DataTable).row_count

    _drive(CloneApp(root), script)
    assert seen == {"message": "no clone to act on", "rows": 0}


@posix_only
def test_the_wait_for_a_clone_holds_until_it_is_readable_and_has_said_who_its_writer_is(
    unfinished: Tuple[Path, Path, Path],
) -> None:
    root, clone, waiting = unfinished
    with pytest.raises(pytest.fail.Exception, match="was not ready"):
        _clone_ready(clone, seconds=0.5)
    shutil.move(str(waiting), str(clone / "clone.json"))
    _clone_ready(clone, seconds=5)
    seen: dict = {}

    async def script(pilot: Any) -> None:
        await _command(pilot, "pause")
        seen["listed"] = pilot.app.query_one(DataTable).row_count
        seen["message"] = pilot.app.last_message

    _drive(CloneApp(root), script)
    assert seen["listed"] == 1 and seen["message"] != "no clone to act on", seen


# -- cold path and the extra ---------------------------------------------------------------------


def _modules_after(statement: str) -> str:
    code = f"import sys; {statement}; print(sorted(m for m in sys.modules if m.split('.')[0] in ('textual', 'rich')))"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    return done.stdout.strip()


def test_the_cli_and_the_tui_package_load_no_textual() -> None:
    assert _modules_after("import flux_engine.cli") == "[]"
    assert _modules_after("import flux_engine.cli, flux_engine.clone.tui") == "[]"


def test_a_missing_extra_is_a_usage_error_naming_the_install_command(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "textual", None)
    assert main(["clone", "tui"]) == 2
    said = capsys.readouterr().err
    name = tomllib.loads(Path("pyproject.toml").read_text())["project"]["name"]
    assert f"pip install '{name}[tui]'" in said and "[tui] extra" in said


def test_the_extra_is_declared_for_textual() -> None:
    document = tomllib.loads(Path("pyproject.toml").read_text())
    assert any(
        line.startswith("textual") for line in document["project"]["optional-dependencies"]["tui"]
    )
