# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The control file of a running clone (ADR 0045 section 4): the documents, the requester, the
writer's reading of it, and what it changes in a drive, all on a fake clock.

A running writer is a ``start_clone`` whose fake clock's ``on_sleep`` hook plays the requesters:
the hook runs inside the writer's own wait, between two reads of the file.
"""

from __future__ import annotations

import json
import logging
import os
import stat
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import pytest

from flux_engine.clone import WallClock, replay_clone, resume_clone, start_clone
from flux_engine.clone import control as control_mod
from flux_engine.clone.control import (
    CONTROL_FORMAT,
    ControlRefused,
    ControlRequest,
    LiveRecord,
    liveness,
    parse_live,
    parse_request,
    rate_text,
    read_live,
    request_control,
)
from flux_engine.clone.directory import CloneDirectory, CloneDirectoryError
from flux_engine.clone.run import CloneUsageError
from tests.clone._recorded import Recorded, build

pytestmark = pytest.mark.integration

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="the control file is POSIX only")

TICK_MS = 2000


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Recorded:
    return build(tmp_path_factory.mktemp("recorded"))


class Fake:
    """A wall clock that only moves when it is slept on; ``on_sleep`` runs after each sleep."""

    def __init__(self) -> None:
        self.now = 0.0
        self.slept: List[float] = []
        self.on_sleep: Optional[Callable[["Fake"], None]] = None

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds
        if self.on_sleep is not None:
            self.on_sleep(self)

    def clock(self) -> WallClock:
        # The world sits far behind the wall clock, so a live pace is never in the way.
        return WallClock(self.monotonic, self.sleep, lambda: 0)


def _start(held: Recorded, where: Path, name: str, **options: Any) -> Any:
    return start_clone(
        held.bundle, run_id=held.run_id, state_dir=held.state, clone_dir=where / name, **options
    )


def _ask(clone: Path, **options: Any) -> Any:
    return request_control(clone, surface="cli", wait_seconds=0, **options)


def _plan(fake: Fake, steps: List[Tuple[float, Callable[[], None]]]) -> None:
    """Run each action once, the first time the fake clock has reached its time."""
    pending = list(steps)

    def hook(clock: Fake) -> None:
        while pending and clock.now >= pending[0][0]:
            pending.pop(0)[1]()

    fake.on_sleep = hook


@pytest.fixture(scope="module")
def baseline(recorded: Recorded, tmp_path_factory: pytest.TempPathFactory) -> Any:
    where = tmp_path_factory.mktemp("baseline")
    return _start(recorded, where, "baseline", tick_ms=TICK_MS, ticks=6)


# -- the documents --------------------------------------------------------------------------------


@pytest.mark.unit
def test_a_request_is_rfc_8785_json_and_reads_back() -> None:
    request = ControlRequest(sequence=3, surface="tui", state="pause", pace="x60")
    data = request.to_bytes()
    assert data == (
        b'{"format":"%s","pace":"x60","sequence":3,"state":"pause","surface":"tui"}\n'
        % CONTROL_FORMAT.encode()
    )
    assert parse_request(data, last=2) == request
    keep = ControlRequest(sequence=1, surface="mcp", state=None, pace="realtime")
    assert parse_request(keep.to_bytes(), last=0) == keep


@pytest.mark.unit
def test_the_request_already_acknowledged_is_nothing_new() -> None:
    data = ControlRequest(sequence=4, surface="cli", state="run").to_bytes()
    assert parse_request(data, last=4) is None


def _document(**changes: Any) -> bytes:
    document: Dict[str, Any] = {
        "format": CONTROL_FORMAT,
        "pace": None,
        "sequence": 1,
        "state": "pause",
        "surface": "cli",
    }
    document.update(changes)
    return json.dumps(document).encode()


@pytest.mark.unit
@pytest.mark.parametrize(
    ("data", "name"),
    [
        (b"\xff\xfe", "not-json"),
        (b"{", "not-json"),
        (b"[]", "not-an-object"),
        (_document(extra=1), "unknown-member"),
        (json.dumps({"format": CONTROL_FORMAT}).encode(), "missing-member"),
        (_document(format="flux-clone-control/2"), "wrong-format"),
        (_document(sequence=2), "wrong-sequence"),
        (_document(sequence=0 + 5), "wrong-sequence"),
        (_document(sequence=True), "bad-number"),
        (_document(sequence="1"), "bad-number"),
        (_document(sequence=-1), "bad-number"),
        (_document(state="restart"), "bad-state"),
        (_document(surface="web"), "bad-surface"),
        (_document(pace="sideways"), "bad-pace"),
        (_document(pace="x" + "9" * 60), "bad-pace"),
        (_document(pace=7), "bad-pace"),
        (_document(state=None, pace=None), "empty-request"),
    ],
)
def test_every_strict_parse_refusal_is_named(data: bytes, name: str) -> None:
    with pytest.raises(ControlRefused) as refused:
        parse_request(data, last=0)
    assert refused.value.name == name


@pytest.mark.unit
def test_a_refusal_never_repeats_a_byte_of_the_file() -> None:
    with pytest.raises(ControlRefused) as refused:
        parse_request(_document(pace="sideways-secret-text"), last=0)
    assert "secret" not in str(refused.value)


@pytest.mark.unit
def test_the_acknowledgement_reads_back_and_is_closed() -> None:
    record = LiveRecord(
        sequence=2, surface="api", state="paused", pace="x2", ticks_per_second="0.000", lag_ms=0
    )
    assert parse_live(record.to_bytes()) == record
    document = json.loads(record.to_bytes())
    document["more"] = 1
    with pytest.raises(ControlRefused) as refused:
        parse_live(json.dumps(document).encode())
    assert refused.value.name == "unknown-member"
    document = json.loads(record.to_bytes())
    document["state"] = "asleep"
    with pytest.raises(ControlRefused):
        parse_live(json.dumps(document).encode())


@pytest.mark.unit
def test_a_rate_is_a_decimal_string_rounded_down() -> None:
    from fractions import Fraction

    assert rate_text(5, Fraction(2)) == "2.500"
    assert rate_text(1, Fraction(3)) == "0.333"
    assert rate_text(0, Fraction(3)) == "0.000"
    assert rate_text(4, Fraction(0)) == "0.000"


# -- the requester --------------------------------------------------------------------------------


@posix_only
def test_a_request_to_a_clone_nobody_runs_is_a_usage_error(
    recorded: Recorded, tmp_path: Path
) -> None:
    _start(recorded, tmp_path, "c", tick_ms=TICK_MS, ticks=1)
    with pytest.raises(CloneUsageError, match="not running"):
        _ask(tmp_path / "c", state="pause")
    assert not (tmp_path / "c" / "control.json").exists()


@posix_only
def test_a_requester_never_overwrites_a_request_the_writer_has_not_acknowledged(
    recorded: Recorded, tmp_path: Path
) -> None:
    _start(recorded, tmp_path, "c", tick_ms=TICK_MS, ticks=1)
    clone = tmp_path / "c"
    with CloneDirectory.open(clone, writer=True):  # a process holds the writer lock
        assert liveness(clone) == "running"
        first = _ask(clone, state="pause")
        assert (first.sequence, first.acknowledged, first.surface) == (1, False, "cli")
        written = (clone / "control.json").read_bytes()
        with pytest.raises(CloneUsageError, match="still waiting"):
            _ask(clone, state="stop")
        assert (clone / "control.json").read_bytes() == written
        # The writer acknowledges; the next request is number 2.
        live = LiveRecord(1, "cli", "paused", "max", "0.000", 0)
        control_mod._write_owner_only(clone / "live.json", live.to_bytes())
        assert liveness(clone) == "paused"
        second = _ask(clone, state="run")
        assert second.sequence == 2
        assert json.loads((clone / "control.json").read_bytes())["state"] == "run"


@posix_only
def test_a_request_is_written_owner_only_through_a_staged_name(
    recorded: Recorded, tmp_path: Path
) -> None:
    _start(recorded, tmp_path, "c", tick_ms=TICK_MS, ticks=1)
    clone = tmp_path / "c"
    with CloneDirectory.open(clone, writer=True):
        _ask(clone, pace="x4")
    for name in ("control.json", "control.lock"):
        assert stat.S_IMODE((clone / name).stat().st_mode) == 0o600
    assert [n for n in os.listdir(clone) if n.endswith(".tmp")] == []


@posix_only
def test_a_request_needs_a_state_or_a_pace_and_a_known_surface(
    recorded: Recorded, tmp_path: Path
) -> None:
    _start(recorded, tmp_path, "c", tick_ms=TICK_MS, ticks=1)
    clone = tmp_path / "c"
    with pytest.raises(CloneUsageError):
        _ask(clone)
    with pytest.raises(CloneUsageError):
        _ask(clone, state="restart")
    with pytest.raises(CloneUsageError):
        _ask(clone, pace="sideways")
    with pytest.raises(CloneUsageError):
        request_control(clone, surface="web", state="stop")


def test_on_windows_a_request_is_a_usage_error(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(control_mod.sys, "platform", "win32")
    with pytest.raises(CloneUsageError, match="Windows"):
        _ask(tmp_path, state="stop")


# -- the writer: what a request changes ------------------------------------------------------------


@posix_only
def test_a_pause_a_resume_and_a_new_pace_leave_the_head_of_a_run_without_them(
    recorded: Recorded, tmp_path: Path, baseline: Any
) -> None:
    clone = tmp_path / "steered"
    fake = Fake()
    seen: List[Optional[LiveRecord]] = []
    _plan(
        fake,
        [
            (3.0, lambda: _ask(clone, state="pause")),
            (3.4, lambda: seen.append(read_live(clone))),
            (30.0, lambda: _ask(clone, state="run", pace="x8")),
            (30.4, lambda: seen.append(read_live(clone))),
        ],
    )
    report = _start(
        recorded, tmp_path, "steered", tick_ms=TICK_MS, ticks=6, pace="realtime",
        behind="fail", clock=fake.clock(),
    )  # fmt: skip
    assert report.stopped == "ticks" and report.tick == 6
    assert report.head == baseline.head and report.rows == baseline.rows
    paused, running = seen
    assert paused is not None and (paused.state, paused.sequence) == ("paused", 1)
    assert paused.surface == "cli" and paused.pace == "realtime"
    assert running is not None and (running.state, running.pace, running.sequence) == (
        "running",
        "x8",
        2,
    )
    # Nobody waited a whole second for a request, and the clone was held for the pause.
    assert max(fake.slept) <= 0.2 + 1e-9
    assert fake.now >= 30.0
    final = read_live(clone)
    assert final is not None and final.state == "stopped" and final.sequence == 2


@posix_only
def test_a_pause_writes_a_checkpoint_before_it_waits(recorded: Recorded, tmp_path: Path) -> None:
    clone = tmp_path / "paused"
    fake = Fake()
    held: List[Any] = []

    def look() -> None:
        from flux_engine.clone.run import clone_status

        held.append(clone_status(clone).checkpoints)

    _plan(
        fake,
        [
            (5.0, lambda: _ask(clone, state="pause")),
            (6.0, look),
            (7.0, lambda: _ask(clone, state="stop")),
        ],
    )
    report = _start(
        recorded, tmp_path, "paused", tick_ms=TICK_MS, pace="realtime", ticks=50,
        clock=fake.clock(),
    )  # fmt: skip
    assert report.stopped == "stopped"
    # The ticks committed when the pause was read are in a checkpoint taken at the pause.
    assert held and held[0][-1] == report.tick


@posix_only
def test_a_stop_commits_the_tick_in_hand_writes_a_checkpoint_and_resumes_to_the_same_head(
    recorded: Recorded, tmp_path: Path, baseline: Any
) -> None:
    clone = tmp_path / "stopped"
    fake = Fake()
    _plan(fake, [(5.0, lambda: _ask(clone, state="stop"))])
    first = _start(
        recorded, tmp_path, "stopped", tick_ms=TICK_MS, ticks=6, pace="realtime",
        clock=fake.clock(),
    )  # fmt: skip
    assert first.stopped == "stopped" and 0 < first.tick < 6
    from flux_engine.clone.run import clone_status

    assert clone_status(clone).checkpoints[-1] == first.tick
    assert liveness(clone) == "stopped"
    rest = resume_clone(clone, ticks=6 - first.tick)
    assert rest.tick == 6 and rest.head == baseline.head


@posix_only
def test_a_new_pace_is_taken_within_200_ms_and_sets_a_new_anchor(
    recorded: Recorded, tmp_path: Path
) -> None:
    clone = tmp_path / "speed"
    fake = Fake()
    changes: List[Tuple[float, int]] = []

    def ask() -> None:
        changes.append((fake.now, len(fake.slept)))
        _ask(clone, pace="x1000")

    _plan(fake, [(3.0, ask)])
    report = _start(
        recorded, tmp_path, "speed", tick_ms=TICK_MS, pace="realtime", ticks=8, behind="fail",
        clock=fake.clock(),
    )  # fmt: skip
    assert report.stopped == "ticks"
    ((asked_at, index),) = changes
    after = fake.slept[index:]
    # From the request on, a tick's wait is 2 ms of wall time, not 2 s: the new anchor, no lateness.
    assert all(wait <= 0.2 + 1e-9 for wait in fake.slept)
    assert sum(after) < 0.1
    live = read_live(clone)
    assert live is not None and live.pace == "x1000" and live.sequence == 1
    assert asked_at >= 3.0


@posix_only
def test_a_resume_sets_a_new_anchor_so_a_long_pause_is_not_lateness(
    recorded: Recorded, tmp_path: Path
) -> None:
    clone = tmp_path / "late"
    fake = Fake()
    _plan(
        fake,
        [(3.0, lambda: _ask(clone, state="pause")), (1000.0, lambda: _ask(clone, state="run"))],
    )
    report = _start(
        recorded, tmp_path, "late", tick_ms=TICK_MS, pace="realtime", ticks=5, behind="fail",
        clock=fake.clock(),
    )  # fmt: skip
    assert report.stopped == "ticks" and report.tick == 5


@posix_only
def test_a_resume_of_a_running_clone_leaves_it_as_it_is(
    recorded: Recorded, tmp_path: Path, baseline: Any
) -> None:
    clone = tmp_path / "run"
    fake = Fake()
    _plan(fake, [(3.0, lambda: _ask(clone, state="run"))])
    report = _start(
        recorded, tmp_path, "run", tick_ms=TICK_MS, pace="realtime", ticks=6, clock=fake.clock()
    )
    live = read_live(clone)
    assert report.head == baseline.head and live is not None and live.sequence == 1


@posix_only
def test_the_acknowledgement_names_each_request_and_its_surface(
    recorded: Recorded, tmp_path: Path
) -> None:
    clone = tmp_path / "ack"
    fake = Fake()
    seen: List[Tuple[int, Optional[str], str]] = []

    def watch() -> None:
        live = read_live(clone)
        assert live is not None
        seen.append((live.sequence, live.surface, live.state))

    def ask(surface: str, **options: Any) -> Callable[[], None]:
        def go() -> None:
            request_control(clone, surface=surface, wait_seconds=0, **options)

        return go

    _plan(
        fake,
        [
            (1.0, ask("api", pace="x2")),
            (1.2, watch),
            (2.0, ask("tui", state="pause")),
            (2.2, watch),
            (3.0, ask("mcp", state="run")),
            (3.2, watch),
        ],
    )
    _start(recorded, tmp_path, "ack", tick_ms=TICK_MS, pace="realtime", ticks=4, clock=fake.clock())
    assert seen == [(1, "api", "running"), (2, "tui", "paused"), (3, "mcp", "running")]


# -- the writer: what it refuses --------------------------------------------------------------------


def _plant(clone: Path, kind: str) -> None:
    """A stop request in ``control.json``, wrong in the way *kind* names."""
    path = clone / "control.json"
    body = ControlRequest(sequence=1, surface="cli", state="stop").to_bytes()
    if kind == "fifo":
        os.mkfifo(path)
        return
    if kind == "link":
        target = clone.parent / "elsewhere.json"
        target.write_bytes(body)
        target.chmod(0o600)
        os.symlink(target, path)
        return
    if kind == "oversized":
        body = body[:-1] + b" " * control_mod.MAX_BYTES + b"\n"
    path.write_bytes(body)
    path.chmod(0o640 if kind == "group-readable" else 0o600)


@posix_only
@pytest.mark.parametrize(
    ("kind", "name"),
    [
        ("group-readable", "group-or-other-permission"),
        ("oversized", "too-large"),
        ("fifo", "not-a-regular-file"),
        ("link", "link"),
        ("other-owner", "other-owner"),
    ],
)
def test_a_running_writer_refuses_a_bad_file_by_name_and_runs_on(
    recorded: Recorded,
    tmp_path: Path,
    baseline: Any,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    kind: str,
    name: str,
) -> None:
    clone = tmp_path / "bad"
    fake = Fake()
    if kind == "other-owner":
        # A file of another owner: the clone's owner is looked up in one place.
        monkeypatch.setattr(control_mod, "_owner_of", lambda _path: os.getuid() + 1)
    _plan(fake, [(1.0, lambda: _plant(clone, "group-readable" if kind == "other-owner" else kind))])
    with caplog.at_level(logging.WARNING, logger=control_mod.__name__):
        report = _start(
            recorded, tmp_path, "bad", tick_ms=TICK_MS, pace="realtime", ticks=6,
            clock=fake.clock(),
        )  # fmt: skip
    assert report.stopped == "ticks" and report.tick == 6 and report.head == baseline.head
    assert name in caplog.text
    assert "control.json refused" in caplog.text
    assert caplog.text.count("control.json refused") == 1  # named once, not at every read


@posix_only
def test_a_good_file_of_the_owner_is_read_where_the_bad_ones_were_not(
    recorded: Recorded, tmp_path: Path
) -> None:
    clone = tmp_path / "good"
    fake = Fake()
    _plan(fake, [(1.0, lambda: _plant(clone, "plain"))])
    report = _start(
        recorded, tmp_path, "good", tick_ms=TICK_MS, pace="realtime", ticks=6, clock=fake.clock()
    )
    assert report.stopped == "stopped"


@posix_only
def test_a_request_left_by_an_earlier_writer_is_not_acted_on_by_a_new_one(
    recorded: Recorded, tmp_path: Path
) -> None:
    first = _start(recorded, tmp_path, "left", tick_ms=TICK_MS, ticks=2)
    clone = tmp_path / "left"
    _plant(clone, "plain")  # a stop nobody acted on
    rest = resume_clone(clone, ticks=2)
    assert rest.stopped == "ticks" and rest.tick == first.tick + 2
    live = read_live(clone)
    assert live is not None and live.sequence == 1


# -- who is alive -----------------------------------------------------------------------------------


@posix_only
def test_after_the_writer_process_is_killed_the_clone_reads_stopped(
    recorded: Recorded, tmp_path: Path
) -> None:
    _start(recorded, tmp_path, "killed", tick_ms=TICK_MS, ticks=1)
    clone = tmp_path / "killed"
    script = textwrap.dedent("""
        import os, signal, sys
        from flux_engine.clone.control import ControlChannel
        from flux_engine.clone.directory import CloneDirectory
        directory = CloneDirectory.open(sys.argv[1], writer=True)
        ControlChannel(sys.argv[1]).publish(
            state="running", pace="max", ticks_per_second="1.000", lag_ms=0
        )
        print("ready", flush=True)
        os.kill(os.getpid(), signal.SIGKILL)
        """)
    child = subprocess.Popen(
        [sys.executable, "-c", script, str(clone)], stdout=subprocess.PIPE, text=True
    )
    assert child.stdout is not None and child.stdout.readline().strip() == "ready"
    child.wait(timeout=30)
    live = read_live(clone)
    assert live is not None and live.state == "running"  # what the dead writer last said
    assert liveness(clone) == "stopped"  # what the lock says


@posix_only
def test_a_probe_while_a_writer_runs_leaves_its_next_tick_and_head_unchanged(
    recorded: Recorded, tmp_path: Path, baseline: Any
) -> None:
    clone = tmp_path / "probed"
    fake = Fake()
    states: List[str] = []

    def probe(_clock: Fake) -> None:
        states.append(liveness(clone))

    fake.on_sleep = probe
    report = _start(
        recorded, tmp_path, "probed", tick_ms=TICK_MS, pace="realtime", ticks=6, clock=fake.clock()
    )
    assert states and set(states) == {"running"}
    assert report.head == baseline.head and report.tick == 6
    assert liveness(clone) == "stopped"


@posix_only
def test_a_writer_that_starts_retries_the_lock_while_a_probe_holds_it(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fcntl
    import threading
    import time

    from flux_engine.clone import directory as directory_module

    _start(recorded, tmp_path, "retry", tick_ms=TICK_MS, ticks=1)
    clone = tmp_path / "retry"
    probe = os.open(clone, os.O_RDONLY)
    fcntl.flock(probe, fcntl.LOCK_SH)
    release = threading.Timer(0.15, lambda: os.close(probe))
    release.start()
    started = time.monotonic()
    with CloneDirectory.open(clone, writer=True):
        waited = time.monotonic() - started
    release.join()
    assert 0.1 <= waited < 1.0
    # A second writer that finds the lock held for good is still refused.
    monkeypatch.setattr(directory_module, "_LOCK_RETRY_SECONDS", 0.05)
    with CloneDirectory.open(clone, writer=True):
        with pytest.raises(CloneDirectoryError, match="another writer"):
            CloneDirectory.open(clone, writer=True)


# -- the layout, and what never reads the files -----------------------------------------------------


@posix_only
def test_the_layout_admits_the_three_files_and_binds_none_of_them(
    recorded: Recorded, tmp_path: Path
) -> None:
    clone = tmp_path / "layout"
    fake = Fake()
    _plan(fake, [(1.0, lambda: _ask(clone, state="run"))])
    report = _start(
        recorded, tmp_path, "layout", tick_ms=TICK_MS, pace="realtime", ticks=3, clock=fake.clock()
    )
    assert {"control.json", "control.lock", "live.json"} <= set(os.listdir(clone))
    with CloneDirectory.open(clone) as directory:
        assert directory.check() == report.head
    # The same clone without the files has the same head: they are in no leaf.
    for name in ("control.json", "control.lock", "live.json"):
        (clone / name).unlink()
    with CloneDirectory.open(clone) as directory:
        assert directory.check() == report.head


@posix_only
@pytest.mark.parametrize("name", ["control.json", "live.json", "control.lock"])
@pytest.mark.parametrize("kind", ["link", "fifo"])
def test_a_link_or_a_pipe_under_a_control_name_is_refused_when_the_clone_is_opened(
    recorded: Recorded, tmp_path: Path, name: str, kind: str
) -> None:
    _start(recorded, tmp_path, "planted", tick_ms=TICK_MS, ticks=1)
    clone = tmp_path / "planted"
    (clone / name).unlink(missing_ok=True)
    if kind == "fifo":
        os.mkfifo(clone / name)
    else:
        target = tmp_path / "outside"
        target.write_text("x")
        os.symlink(target, clone / name)
    with pytest.raises(CloneDirectoryError) as refused:
        CloneDirectory.open(clone)
    assert name in refused.value.detail or "not a plain file" in refused.value.detail
    with pytest.raises(CloneDirectoryError):
        CloneDirectory.open(clone, writer=True)


@posix_only
def test_replay_and_verify_never_open_the_control_files(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.clone.verify import verify_clone

    clone = tmp_path / "unread"
    fake = Fake()
    _plan(fake, [(1.0, lambda: _ask(clone, pace="x4"))])
    report = _start(
        recorded, tmp_path, "unread", tick_ms=TICK_MS, pace="realtime", ticks=3, clock=fake.clock()
    )
    opened: List[str] = []
    real_os_open, real_open = os.open, open

    def spy_os_open(path: Any, *args: Any, **kwargs: Any) -> int:
        opened.append(os.fsdecode(path))
        return real_os_open(path, *args, **kwargs)

    def spy_open(path: Any, *args: Any, **kwargs: Any) -> Any:
        opened.append(os.fsdecode(path) if not isinstance(path, int) else str(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", spy_os_open)
    monkeypatch.setattr("builtins.open", spy_open)
    replay_clone(
        recorded.bundle,
        run_id=recorded.run_id,
        state_dir=recorded.state,
        through=3,
        assert_head=report.head,
        tick_ms=TICK_MS,
    )
    assert verify_clone(clone, through=3).ok
    names = {Path(item).name for item in opened}
    assert opened and not names & {"control.json", "control.lock", "live.json"}


# -- a flood --------------------------------------------------------------------------------------


@posix_only
def test_a_thousand_requests_between_two_ticks_leave_the_tick_rate_within_bound(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, baseline: Any
) -> None:
    quiet = Fake()
    _start(
        recorded, tmp_path, "quiet", tick_ms=TICK_MS, pace="realtime", ticks=6, clock=quiet.clock()
    )

    clone = tmp_path / "flood"
    flooded = Fake()
    polls: List[int] = []
    real_poll = control_mod.ControlChannel.poll

    def counting(self: control_mod.ControlChannel) -> Any:
        polls.append(1)
        return real_poll(self)

    monkeypatch.setattr(control_mod.ControlChannel, "poll", counting)
    outcomes = {"written": 0, "refused": 0}

    def flood() -> None:
        for _ in range(1000):
            try:
                _ask(clone, state="run")
                outcomes["written"] += 1
            except CloneUsageError:
                outcomes["refused"] += 1

    _plan(flooded, [(3.0, flood)])
    report = _start(
        recorded, tmp_path, "flood", tick_ms=TICK_MS, pace="realtime", ticks=6,
        clock=flooded.clock(),
    )  # fmt: skip
    assert report.head == baseline.head and report.tick == 6
    # One request got in; the other 999 found it not yet acknowledged and wrote nothing.
    assert outcomes == {"written": 1, "refused": 999}
    # The writer read the file between ticks and at most every 200 ms of waiting: its reads and
    # its waits are what a run with no flood makes, within one acknowledgement.
    assert abs(sum(flooded.slept) - sum(quiet.slept)) < 1e-6
    assert len(polls) <= len(quiet.slept) + 6 + 2
