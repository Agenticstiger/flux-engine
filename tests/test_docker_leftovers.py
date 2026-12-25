# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The watcher that removes a stopped test run's containers, with a stand-in for Docker.

``tests/sinks/test_kafka_leftovers.py`` does the same with a real Docker.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

import pytest

from tests import docker_leftovers
from tests.docker_leftovers import LABEL, LIMIT, PAUSE, remove_run

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
RUN = "0123456789abcdef" * 2
MINE = ["--filter", f"label={LABEL}={RUN}"]


class _Docker:
    """Answers each listing with the next of its answers, and the last one from then on."""

    def __init__(self, **answers: List[Optional[List[str]]]) -> None:
        self.answers: Dict[str, List[Optional[List[str]]]] = answers
        self.calls: List[List[str]] = []
        self.time = 0.0

    def __call__(self, *args: str) -> Optional[List[str]]:
        self.calls.append(list(args))
        if args[0] == "rm" or args[:2] == ("network", "rm"):
            return []
        left = self.answers.get(args[0], [[]])
        return left.pop(0) if len(left) > 1 else left[0]

    def remove(self, run: str = RUN) -> None:
        remove_run(run, self, self.sleep, lambda: self.time)

    def sleep(self, seconds: float) -> None:
        self.time += seconds

    def removals(self) -> List[List[str]]:
        return [call for call in self.calls if "rm" in call[:2]]


def test_what_carries_the_runs_id_is_removed_containers_first() -> None:
    docker = _Docker(ps=[["c1", "c2"], []], network=[["n1"], []])
    docker.remove()
    assert docker.removals() == [["rm", "-f", "-v", "c1", "c2"], ["network", "rm", "n1"]]
    listings = [call for call in docker.calls if call not in docker.removals()]
    assert all(call[-2:] == MINE for call in listings), "only ever this run's label"


def test_a_run_that_cleaned_up_is_looked_at_twice_and_left() -> None:
    docker = _Docker()
    docker.remove()
    assert docker.removals() == [] and len(docker.calls) == 4 and docker.time == PAUSE


def test_a_container_that_comes_after_the_first_look_is_removed() -> None:
    docker = _Docker(ps=[[], ["late"], []])
    docker.remove()
    assert docker.removals() == [["rm", "-f", "-v", "late"]]


def test_a_docker_that_does_not_answer_is_asked_again_and_not_for_ever() -> None:
    back = _Docker(ps=[None, None, ["c1"], []])
    back.remove()
    assert back.removals() == [["rm", "-f", "-v", "c1"]]
    gone = _Docker(ps=[None], network=[None])
    gone.remove()
    assert gone.removals() == [] and LIMIT <= gone.time <= LIMIT + PAUSE


@pytest.mark.parametrize("run", ["", "abc", RUN + "0", RUN.upper(), "x" * 32])
def test_a_text_that_is_no_run_id_reaches_no_docker(run: str) -> None:
    docker = _Docker()
    with pytest.raises(ValueError, match="not the id of a test run"):
        docker.remove(run)
    assert docker.calls == []


def test_one_process_has_one_id_and_starts_one_watcher(monkeypatch: pytest.MonkeyPatch) -> None:
    started: List[str] = []
    monkeypatch.setattr(docker_leftovers, "_run", None)
    monkeypatch.setattr(docker_leftovers, "_start_watcher", started.append)
    first = docker_leftovers.labels()
    assert first == ("--label", f"{LABEL}={started[0]}")
    assert docker_leftovers.labels() == first and len(started) == 1


# -- a real process that is stopped, and a `docker` command that writes down what it is asked ----

_FAKE = """#!/bin/sh
while [ ! -e "$FAKE_DOCKER/go" ]; do sleep 0.05; done
echo "$*" >> "$FAKE_DOCKER/calls"
case "$1" in
  ps) [ -e "$FAKE_DOCKER/removed" ] || echo c1 ;;
  rm) touch "$FAKE_DOCKER/removed" ;;
esac
"""
_CHILD = """
import os, sys, time
from tests.docker_leftovers import labels
print(labels()[1].partition("=")[2], flush=True)
if "fork" in sys.argv:
    child = os.fork()
    if not child:
        # Its output is not this test's subject: it must not hold the pipe the test reads.
        nowhere = os.open(os.devnull, os.O_WRONLY)
        os.dup2(nowhere, 1)
        os.dup2(nowhere, 2)
        time.sleep(60)
        os._exit(0)
    print(child, flush=True)
time.sleep(60)
"""
Start = Callable[..., Tuple["subprocess.Popen[str]", str, Path]]


def _until(what: str, ready: Callable[[], Any]) -> None:
    deadline = time.monotonic() + 30
    while not ready():
        assert time.monotonic() < deadline, f"{what} did not happen in 30 s"
        time.sleep(0.05)


@pytest.fixture
def start(tmp_path: Path) -> Iterator[Start]:
    """Starts a process that has asked for its labels: the process, its id, the calls' folder."""
    fake = tmp_path / "bin" / "docker"
    fake.parent.mkdir()
    fake.write_text(_FAKE, encoding="utf-8")
    fake.chmod(0o755)
    path = f"{fake.parent}{os.pathsep}{os.environ['PATH']}"
    env = {**os.environ, "PATH": path, "FAKE_DOCKER": str(tmp_path)}
    children: List["subprocess.Popen[str]"] = []

    def _start(*args: str) -> Tuple["subprocess.Popen[str]", str, Path]:
        child = subprocess.Popen(
            [sys.executable, "-c", _CHILD, *args],
            cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            start_new_session=True,
        )  # fmt: skip
        children.append(child)
        assert child.stdout is not None
        return child, child.stdout.readline().strip(), tmp_path

    yield _start
    (tmp_path / "go").touch()
    for child in children:
        child.kill()
        child.communicate(timeout=30)


def _removed(run: str, folder: Path) -> bool:
    calls = folder / "calls"
    lines = calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []
    assert all(line.endswith(f"label={LABEL}={run}") for line in lines if line != "rm -f -v c1")
    return "rm -f -v c1" in lines


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX signals and a shell")
@pytest.mark.parametrize("name", ["SIGTERM", "SIGKILL"])
def test_a_stopped_process_is_cleaned_up_after_and_nobody_waits_for_the_watcher(
    start: Start, name: str
) -> None:
    number = getattr(signal, name)
    child, run, folder = start()
    go = folder / "go"
    go.touch()
    time.sleep(1)
    assert child.poll() is None and not (folder / "calls").exists(), "nothing goes while it lives"
    go.unlink()
    # The whole process group, as a terminal does it: the watcher is not in it.
    os.killpg(child.pid, number)
    # The stand-in for Docker answers nothing yet, so the watcher is still there, and the process's
    # output is closed all the same.
    child.communicate(timeout=30)
    assert child.returncode == -number and not (folder / "calls").exists()
    go.touch()
    _until("the removal", lambda: _removed(run, folder))


@pytest.mark.skipif(sys.platform == "win32", reason="needs fork")
def test_a_forked_child_that_lives_on_does_not_hold_the_watcher_back(start: Start) -> None:
    child, run, folder = start("fork")
    assert child.stdout is not None
    forked = int(child.stdout.readline())
    try:
        (folder / "go").touch()
        child.kill()
        _until("the removal", lambda: _removed(run, folder))
        os.kill(forked, 0)  # it is still there
    finally:
        os.kill(forked, signal.SIGKILL)
