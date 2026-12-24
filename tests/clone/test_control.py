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
WRITER = "a1" * 8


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
    request = ControlRequest(sequence=3, surface="tui", writer=WRITER, state="pause", pace="x60")
    data = request.to_bytes()
    assert data == (
        b'{"format":"%s","pace":"x60","sequence":3,"state":"pause","surface":"tui","writer":"%s"}\n'
        % (CONTROL_FORMAT.encode(), WRITER.encode())
    )
    assert parse_request(data, last=2) == request
    keep = ControlRequest(sequence=1, surface="mcp", writer=WRITER, state=None, pace="realtime")
    assert parse_request(keep.to_bytes(), last=0) == keep


@pytest.mark.unit
def test_the_request_already_acknowledged_is_nothing_new() -> None:
    data = ControlRequest(sequence=4, surface="cli", writer=WRITER, state="run").to_bytes()
    assert parse_request(data, last=4) is None


def _document(**changes: Any) -> bytes:
    document: Dict[str, Any] = {
        "format": CONTROL_FORMAT,
        "pace": None,
        "sequence": 1,
        "state": "pause",
        "surface": "cli",
        "writer": WRITER,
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
        (_document(writer="nobody"), "bad-writer"),
        (_document(writer=None), "bad-writer"),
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
        sequence=2,
        surface="api",
        state="paused",
        pace="x2",
        ticks_per_second="0.000",
        lag_ms=0,
        writer=WRITER,
        pid=4242,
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
        _announce(clone)
        assert liveness(clone) == "running"
        first = _ask(clone, state="pause")
        assert (first.sequence, first.acknowledged, first.surface) == (1, False, "cli")
        written = (clone / "control.json").read_bytes()
        with pytest.raises(CloneUsageError, match="still waiting"):
            _ask(clone, state="stop")
        assert (clone / "control.json").read_bytes() == written
        # The writer acknowledges; the next request is number 2.
        _announce(clone, sequence=1, surface="cli", state="paused")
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
def test_a_paused_writer_refreshes_live_json_every_second(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone = tmp_path / "idle"
    fake = Fake()
    published: List[float] = []
    real = control_mod.ControlChannel.publish

    def counting(self: Any, **report: Any) -> None:
        published.append(fake.now)
        real(self, **report)

    monkeypatch.setattr(control_mod.ControlChannel, "publish", counting)
    _plan(
        fake,
        [
            (5.0, lambda: _ask(clone, state="pause")),
            (16.0, lambda: _ask(clone, state="stop")),
        ],
    )
    _start(
        recorded, tmp_path, "idle", tick_ms=TICK_MS, pace="realtime", ticks=50, clock=fake.clock()
    )
    idle = [moment for moment in published if 7.0 <= moment <= 15.0]
    assert len(idle) >= 6
    assert all(
        later - earlier >= 1.0 - 1e-9 for earlier, later in zip(idle, idle[1:], strict=False)
    )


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
    # Asked at 5 s, with ticks 1 and 2 committed (at 2 s and 4 s) and tick 3 not due until 6 s:
    # the stop comes after the tick in hand and before the next one.
    assert first.stopped == "stopped" and first.tick == 2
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

    taken: List[float] = []
    _plan(fake, [(3.0, ask)])
    planned = fake.on_sleep

    def watch(clock: Fake) -> None:
        held = read_live(clone)
        if changes and not taken and held is not None and held.pace == "x1000":
            taken.append(clock.now)

    def both(clock: Fake) -> None:
        assert planned is not None
        planned(clock)
        watch(clock)

    fake.on_sleep = both
    report = _start(
        recorded, tmp_path, "speed", tick_ms=TICK_MS, pace="realtime", ticks=8, behind="fail",
        clock=fake.clock(),
    )  # fmt: skip
    assert report.stopped == "ticks"
    ((asked_at, index),) = changes
    # The reaction latency, on the fake clock: asked at t, the pace is taken by t + 200 ms.
    assert taken and taken[0] - asked_at <= 0.2 + 1e-9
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
    held = read_live(clone)
    body = ControlRequest(
        sequence=1, surface="cli", writer="0" * 16 if held is None else held.writer, state="stop"
    ).to_bytes()
    if kind == "fifo":
        os.mkfifo(path)
        return
    if kind == "link":
        target = clone.parent / "elsewhere.json"
        target.write_bytes(body)
        target.chmod(0o600)
        os.symlink(target, path)
        return
    if kind == "hardlink":
        target = clone.parent / "elsewhere.json"
        target.write_bytes(body)
        target.chmod(0o600)
        os.link(target, path)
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

    def plant() -> None:
        _plant(clone, "plain" if kind == "other-owner" else kind)
        if kind == "other-owner":
            # The file is the running user's no more: the user the process runs as is another one.
            real = os.geteuid()
            monkeypatch.setattr(os, "geteuid", lambda: real + 1)

    _plan(fake, [(1.0, plant)])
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


# -- who may steer a clone ---------------------------------------------------------------------------


def _announce(clone: Path, **changes: Any) -> None:
    """What a writer says in ``live.json`` as it starts, by hand."""
    fields: Dict[str, Any] = {
        "sequence": 0,
        "surface": None,
        "state": "running",
        "pace": "max",
        "ticks_per_second": "0.000",
        "lag_ms": 0,
        "writer": WRITER,
        "pid": os.getpid(),
    }
    fields.update(changes)
    control_mod._write_owner_only(clone / "live.json", LiveRecord(**fields).to_bytes())


@posix_only
@pytest.mark.parametrize("mode", [0o770, 0o707, 0o777])
def test_a_directory_others_can_write_to_is_refused_by_every_part_of_the_control_file(
    recorded: Recorded, tmp_path: Path, mode: int
) -> None:
    _start(recorded, tmp_path, "c", tick_ms=TICK_MS, ticks=1)
    clone = tmp_path / "c"
    with CloneDirectory.open(clone, writer=True):
        _announce(clone)
        clone.chmod(mode)
        try:
            with pytest.raises(CloneUsageError, match="group or other"):
                _ask(clone, state="pause")
            with pytest.raises(CloneUsageError, match="group or other"):
                control_mod.ControlChannel(clone)
        finally:
            clone.chmod(0o700)
    clone.chmod(mode)
    try:
        with pytest.raises(CloneUsageError, match="group or other"):
            resume_clone(clone, ticks=1)
    finally:
        clone.chmod(0o700)
    assert not (clone / "control.json").exists()


@posix_only
def test_a_directory_another_user_owns_is_refused_by_every_part_of_the_control_file(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _start(recorded, tmp_path, "c", tick_ms=TICK_MS, ticks=1)
    clone = tmp_path / "c"
    owner = clone.stat().st_uid
    with CloneDirectory.open(clone, writer=True):
        _announce(clone)
        monkeypatch.setattr(os, "geteuid", lambda: owner + 1)
        with pytest.raises(CloneUsageError, match="not owned by you"):
            _ask(clone, state="pause")
        with pytest.raises(CloneUsageError, match="not owned by you"):
            control_mod.ControlChannel(clone)
    with pytest.raises(CloneUsageError, match="not owned by you"):
        resume_clone(clone, ticks=1)
    assert not (clone / "control.json").exists()


@posix_only
def test_a_control_file_with_two_names_is_refused_by_name(
    recorded: Recorded, tmp_path: Path, baseline: Any, caplog: pytest.LogCaptureFixture
) -> None:
    clone = tmp_path / "linked"
    fake = Fake()
    _plan(fake, [(1.0, lambda: _plant(clone, "hardlink"))])
    with caplog.at_level(logging.WARNING, logger=control_mod.__name__):
        report = _start(
            recorded, tmp_path, "linked", tick_ms=TICK_MS, pace="realtime", ticks=6,
            clock=fake.clock(),
        )  # fmt: skip
    assert report.stopped == "ticks" and report.head == baseline.head
    assert "more-than-one-name" in caplog.text


# -- a file that is replaced while it is being read ---------------------------------------------------


def _after_each_open(
    monkeypatch: pytest.MonkeyPatch, path: Path, act: Callable[[int], None]
) -> List[int]:
    """Run *act* right after each read-only open of *path*, before the reader checks what it opened.

    *act* is given how many opens there were; the list returned holds one entry for each.
    """
    opens: List[int] = []
    real = os.open

    def opened(name: Any, flags: int, *rest: Any, **options: Any) -> int:
        descriptor = real(name, flags, *rest, **options)
        if Path(name) == path and not flags & os.O_WRONLY:
            opens.append(descriptor)
            act(len(opens))
        return descriptor

    monkeypatch.setattr(os, "open", opened)
    return opens


@posix_only
@pytest.mark.unit
@pytest.mark.parametrize("replacements", [1, 4])
def test_a_file_replaced_between_its_open_and_its_check_is_read_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replacements: int
) -> None:
    path = tmp_path / "live.json"
    control_mod._write_owner_only(path, b"0")

    def replace(count: int) -> None:
        if count <= replacements:
            control_mod._write_owner_only(path, str(count).encode())

    opens = _after_each_open(monkeypatch, path, replace)
    assert control_mod._read_owned(path, os.geteuid()) == str(replacements).encode()
    assert len(opens) == replacements + 1


@posix_only
@pytest.mark.unit
def test_a_file_replaced_at_every_open_is_refused_as_replaced_after_five(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "live.json"
    control_mod._write_owner_only(path, b"0")
    opens = _after_each_open(
        monkeypatch, path, lambda count: control_mod._write_owner_only(path, b"1")
    )
    with pytest.raises(ControlRefused, match="live.json was replaced each time") as refused:
        control_mod._read_owned(path, os.geteuid())
    assert refused.value.name == "replaced"
    assert len(opens) == 5


@posix_only
@pytest.mark.unit
def test_a_replacement_is_judged_by_every_check_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the first open passed says nothing of the file that took its name."""
    path = tmp_path / "live.json"

    def loosened() -> None:
        path.chmod(0o644)

    def linked() -> None:
        os.link(path, tmp_path / "second")

    def grown() -> None:
        control_mod._write_owner_only(path, b"x" * (control_mod.MAX_BYTES + 1))

    def symlinked() -> None:
        path.unlink()
        path.symlink_to(tmp_path / "elsewhere")

    def piped() -> None:
        path.unlink()
        os.mkfifo(path, 0o600)

    for spoil, name in (
        (loosened, "group-or-other-permission"),
        (linked, "more-than-one-name"),
        (grown, "too-large"),
        (symlinked, "link"),
        (piped, "not-a-regular-file"),
    ):
        path.unlink(missing_ok=True)
        control_mod._write_owner_only(path, b"0")

        def replace(count: int, spoil: Callable[[], None] = spoil) -> None:
            if count == 1:
                control_mod._write_owner_only(path, b"1")
                spoil()

        with monkeypatch.context() as patched:
            opens = _after_each_open(patched, path, replace)
            with pytest.raises(ControlRefused) as refused:
                control_mod._read_owned(path, os.geteuid())
        assert refused.value.name == name
        # A link is refused by the open itself, so the second open is not counted.
        assert len(opens) == (1 if name == "link" else 2)


@posix_only
@pytest.mark.unit
def test_a_file_with_two_names_is_refused_at_the_first_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "live.json"
    control_mod._write_owner_only(path, b"0")
    os.link(path, tmp_path / "second")
    opens = _after_each_open(monkeypatch, path, lambda count: None)
    with pytest.raises(ControlRefused) as refused:
        control_mod._read_owned(path, os.geteuid())
    assert refused.value.name == "more-than-one-name"
    assert len(opens) == 1


@posix_only
@pytest.mark.unit
def test_a_file_that_is_gone_is_none_also_when_it_goes_while_it_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "live.json"
    assert control_mod._read_owned(path, os.geteuid()) is None
    control_mod._write_owner_only(path, b"0")
    _after_each_open(monkeypatch, path, lambda count: path.unlink())
    assert control_mod._read_owned(path, os.geteuid()) is None


@posix_only
def test_a_paused_clone_is_paused_to_a_reader_that_meets_a_replacement(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _start(recorded, tmp_path, "c", tick_ms=TICK_MS, ticks=1)
    clone = tmp_path / "c"
    paused = LiveRecord(1, "cli", "paused", "x60", "0.000", 0, WRITER, os.getpid()).to_bytes()
    with CloneDirectory.open(clone, writer=True):
        control_mod._write_owner_only(clone / "live.json", paused)

        def replace(count: int) -> None:
            if count == 1:
                control_mod._write_owner_only(clone / "live.json", paused)

        opens = _after_each_open(monkeypatch, clone / "live.json", replace)
        assert liveness(clone) == "paused"
        assert len(opens) == 2


# -- a live file is closed in what it may say ----------------------------------------------------------


def _live_document(**changes: Any) -> bytes:
    document: Dict[str, Any] = json.loads(
        LiveRecord(1, "cli", "running", "x60", "2.500", 0, WRITER, 4242).to_bytes()
    )
    document.update(changes)
    return json.dumps(document).encode()


@pytest.mark.unit
@pytest.mark.parametrize(
    "changes",
    [
        {"pace": "sideways-secret-text"},
        {"pace": "x" + "9" * 60},
        {"ticksPerSecond": "fast"},
        {"ticksPerSecond": "1e9"},
        {"ticksPerSecond": "2.5"},
        {"ticksPerSecond": "-1.000"},
        {"ticksPerSecond": "\x1b[31m2.500"},
        {"writer": "not-hex"},
        {"writer": "A1" * 8},
        {"pid": -1},
        {"pid": True},
        {"ignored": 7},
    ],
)
def test_a_live_file_that_says_something_a_reader_would_print_raw_is_refused(
    changes: Dict[str, Any],
) -> None:
    with pytest.raises(ControlRefused) as refused:
        parse_live(_live_document(**changes))
    assert "secret" not in str(refused.value) and "\x1b" not in str(refused.value)


@posix_only
def test_a_live_file_that_is_refused_reads_as_none(recorded: Recorded, tmp_path: Path) -> None:
    _start(recorded, tmp_path, "c", tick_ms=TICK_MS, ticks=1)
    clone = tmp_path / "c"
    control_mod._write_owner_only(clone / "live.json", _live_document(pace="sideways"))
    assert read_live(clone) is None
    control_mod._write_owner_only(clone / "live.json", _live_document())
    held = read_live(clone)
    assert held is not None and (held.pace, held.ticks_per_second) == ("x60", "2.500")


# -- a writer is told apart from the one before it ------------------------------------------------------


@posix_only
def test_each_writer_start_has_its_own_identity_and_says_it_before_its_first_tick(
    recorded: Recorded, tmp_path: Path
) -> None:
    import re

    clone = tmp_path / "ident"
    seen: List[Any] = []
    fake = Fake()
    first_sleep = []

    def hook(clock: Fake) -> None:
        if not first_sleep:
            first_sleep.append(read_live(clone))

    fake.on_sleep = hook
    _start(
        recorded, tmp_path, "ident", tick_ms=TICK_MS, pace="realtime", ticks=2, clock=fake.clock()
    )
    started = first_sleep[0]
    assert started is not None
    assert re.fullmatch(r"[0-9a-f]{16}", started.writer) and started.pid == os.getpid()
    final = read_live(clone)
    assert final is not None and final.writer == started.writer and final.state == "stopped"
    seen.append(final.writer)
    resume_clone(clone, ticks=1, pace="max")
    again = read_live(clone)
    assert again is not None and again.writer != seen[0]


@posix_only
def test_a_request_names_the_writer_it_read_and_the_writer_answers_with_that_name(
    recorded: Recorded, tmp_path: Path
) -> None:
    clone = tmp_path / "named"
    fake = Fake()
    asked: List[Any] = []
    answers: List[Any] = []

    def ask() -> None:
        asked.append(_ask(clone, pace="x4"))
        answers.append(json.loads((clone / "control.json").read_bytes()))

    _plan(fake, [(1.0, ask), (1.4, lambda: answers.append(read_live(clone)))])
    _start(
        recorded, tmp_path, "named", tick_ms=TICK_MS, pace="realtime", ticks=4, clock=fake.clock()
    )
    written, answer = answers
    assert answer is not None and answer.writer == written["writer"] and answer.sequence == 1


@posix_only
def test_a_request_for_another_writer_is_acknowledged_as_ignored_and_changes_nothing(
    recorded: Recorded, tmp_path: Path, baseline: Any
) -> None:
    clone = tmp_path / "other"
    fake = Fake()
    seen: List[Any] = []

    def plant() -> None:
        request = ControlRequest(sequence=1, surface="cli", state="stop", writer="ff" * 8)
        control_mod._write_owner_only(clone / "control.json", request.to_bytes())

    _plan(fake, [(1.0, plant), (1.4, lambda: seen.append(read_live(clone)))])
    report = _start(
        recorded, tmp_path, "other", tick_ms=TICK_MS, pace="realtime", ticks=6, clock=fake.clock()
    )
    assert report.stopped == "ticks" and report.tick == 6 and report.head == baseline.head
    (held,) = seen
    assert held is not None and held.sequence == 1 and held.state == "running"
    assert held.ignored == "for another writer"


@posix_only
def test_a_requester_that_finds_the_lock_held_and_no_writer_report_says_the_clone_is_starting(
    recorded: Recorded, tmp_path: Path
) -> None:
    _start(recorded, tmp_path, "c", tick_ms=TICK_MS, ticks=1)
    clone = tmp_path / "c"
    with CloneDirectory.open(clone, writer=True):
        (clone / "live.json").unlink()  # the writer holds the directory and has said nothing yet
        with pytest.raises(CloneUsageError, match="starting; try again"):
            _ask(clone, state="pause")
    assert not (clone / "control.json").exists()


@posix_only
def test_an_answer_of_another_writer_is_a_clone_that_restarted(
    recorded: Recorded, tmp_path: Path
) -> None:
    from flux_engine.clone.run import CloneError

    _start(recorded, tmp_path, "c", tick_ms=TICK_MS, ticks=1)
    clone = tmp_path / "c"
    with CloneDirectory.open(clone, writer=True):
        _announce(clone)
        with pytest.raises(CloneError, match="restarted before it took the request") as refused:
            request_control(
                clone,
                surface="cli",
                state="pause",
                wait_seconds=0,
                after_write=lambda: _announce(
                    clone, sequence=1, surface="cli", writer="bb" * 8, ignored="for another writer"
                ),
            )
        assert not isinstance(refused.value, CloneUsageError)


@posix_only
def test_a_writer_that_took_the_directory_but_has_not_acknowledged_is_a_restart_at_the_deadline(
    recorded: Recorded, tmp_path: Path
) -> None:
    from flux_engine.clone.run import CloneError

    _start(recorded, tmp_path, "c", tick_ms=TICK_MS, ticks=1)
    clone = tmp_path / "c"
    with CloneDirectory.open(clone, writer=True):
        _announce(clone)
        with pytest.raises(CloneError, match="restarted before it took the request"):
            request_control(
                clone,
                surface="cli",
                state="pause",
                wait_seconds=0,
                # A new writer publishes its own identity at the sequence it adopted, which is
                # below the request's: it has not read the request.
                after_write=lambda: _announce(clone, sequence=0, writer="bb" * 8),
            )


@posix_only
def test_an_answer_for_another_surface_is_not_this_requests_acknowledgement(
    recorded: Recorded, tmp_path: Path
) -> None:
    _start(recorded, tmp_path, "c", tick_ms=TICK_MS, ticks=1)
    clone = tmp_path / "c"
    with CloneDirectory.open(clone, writer=True):
        _announce(clone)
        result = request_control(
            clone,
            surface="cli",
            state="pause",
            wait_seconds=0,
            after_write=lambda: _announce(clone, sequence=1, surface="api", state="paused"),
        )
        assert result.acknowledged is False
        same = request_control(
            clone,
            surface="cli",
            state="run",
            wait_seconds=0,
            after_write=lambda: _announce(clone, sequence=2, surface="cli", state="running"),
        )
        assert same.acknowledged is True and same.state_now == "running"


# -- a stop is acknowledged once its checkpoint is written ---------------------------------------------


@posix_only
def test_a_stop_is_acknowledged_after_its_checkpoint_not_before(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.clone import run as run_module

    clone = tmp_path / "ordered"
    fake = Fake()
    at_checkpoint: List[Any] = []
    real = run_module._Checkpoints.at_stop

    def spy(self: Any) -> None:
        at_checkpoint.append(read_live(clone))
        real(self)
        at_checkpoint.append(read_live(clone))

    monkeypatch.setattr(run_module._Checkpoints, "at_stop", spy)
    _plan(fake, [(5.0, lambda: _ask(clone, state="stop"))])
    report = _start(
        recorded, tmp_path, "ordered", tick_ms=TICK_MS, ticks=6, pace="realtime", clock=fake.clock()
    )
    assert report.stopped == "stopped"
    before, after = at_checkpoint
    assert before is not None and before.sequence == 0  # the request is not acknowledged yet
    assert after is not None and after.sequence == 0
    final = read_live(clone)
    assert final is not None and (final.sequence, final.state, final.surface) == (
        1,
        "stopped",
        "cli",
    )
    from flux_engine.clone.run import clone_status

    assert clone_status(clone).checkpoints[-1] == report.tick


@posix_only
def test_a_stop_whose_checkpoint_is_not_written_is_never_acknowledged(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.clone import run as run_module

    clone = tmp_path / "unwritten"
    fake = Fake()

    def broken(self: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(run_module._Checkpoints, "at_stop", broken)
    _plan(fake, [(5.0, lambda: _ask(clone, state="stop"))])
    with pytest.raises(OSError, match="disk full"):
        _start(
            recorded, tmp_path, "unwritten", tick_ms=TICK_MS, ticks=6, pace="realtime",
            clock=fake.clock(),
        )  # fmt: skip
    final = read_live(clone)
    assert final is not None and final.sequence == 0 and final.state == "stopped"
