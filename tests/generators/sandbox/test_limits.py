# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A plugin's worker is held to its wall clock, its CPU, its memory and its frame bound."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.generators.sandbox import _host, _limits

from .conftest import request, start

pytestmark = pytest.mark.integration

_SPINS = """
import time


class Generator:
    def __init__(self, options):
        self.how = options["how"]

    def statement(self, request):
        if self.how == "sleep":
            time.sleep(60)
        elif self.how == "spin":
            while True:
                pass
        elif self.how == "grow":
            hold = []
            while True:
                hold.append(b"x" * (32 << 20))  # written, so resident, not a lazily mapped zero page
        return {}

    def generate(self, request, start, stop):
        return [["x" * (80 << 20)]]


def factory(options):
    return Generator(options)
"""


@pytest.mark.parametrize(
    ("how", "limits", "needle"),
    [
        ("sleep", _host.Limits(wall_seconds=1.5), "wall-clock limit of 1.5 s"),
        ("spin", _host.Limits(cpu_seconds=1, wall_seconds=30), "CPU limit of 1 s"),
        (
            "grow",
            _host.Limits(memory_bytes=256 << 20, wall_seconds=30),
            "memory limit of 256 MiB",
        ),
    ],
)
def test_a_worker_past_its_limit_is_ended_and_the_call_refused(
    site: Path, how: str, limits: _host.Limits, needle: str
) -> None:
    worker = start(site, _SPINS, options={"how": how}, limits=limits)
    began = time.monotonic()
    try:
        with pytest.raises(FluxError) as refused:
            worker.statement(request())
    finally:
        worker.close()
    assert refused.value.code.code == "FLX-3127"
    message = str(refused.value)
    # The address-space limit may stop the growing worker first on Linux; it then raised.
    assert needle in message or (how == "grow" and "MemoryError" in message), message
    assert time.monotonic() - began < 25


def test_a_value_past_the_frame_bound_is_refused_naming_column_and_row(site: Path) -> None:
    worker = start(site, _SPINS, options={"how": "none"})
    try:
        with pytest.raises(FluxError) as refused:
            worker.generate(request(columns=1, rows=1), 0, 1)
    finally:
        worker.close()
    assert refused.value.code.code == "FLX-3121"
    assert "column 'c0', row 0 is larger than the 64 MiB" in str(refused.value)


def test_the_default_memory_limit_is_a_share_of_the_machine() -> None:
    memory = _host.physical_memory()
    limits = _host.default_limits()
    assert memory is not None and limits.memory_bytes == memory // 2
    assert (limits.wall_seconds, limits.cpu_seconds) == (3600.0, 3600)


def test_a_worker_that_closes_its_pipe_is_refused(site: Path) -> None:
    source = """
import os


class Generator:
    def statement(self, request):
        os._exit(7)

    def generate(self, request, start, stop):
        return []


def factory(options):
    return Generator()
"""
    worker = start(site, source)
    try:
        with pytest.raises(FluxError) as refused:
            worker.statement(request())
    finally:
        worker.close()
    assert refused.value.code.code == "FLX-3127"
    assert "exit status 7" in str(refused.value)


_BOMB = """
import os


class Generator:
    def statement(self, request):
        while True:
            try:
                pid = os.fork()
            except OSError:
                continue
            if pid == 0:
                os._exit(0)
            os.waitpid(pid, 0)

    def generate(self, request, start, stop):
        return []


def factory(options):
    return Generator()
"""


def test_a_fork_bomb_is_refused_its_processes_and_ended_within_its_limit(site: Path) -> None:
    worker = start(site, _BOMB, limits=_host.Limits(wall_seconds=2, cpu_seconds=30))
    began = time.monotonic()
    try:
        with pytest.raises(FluxError) as refused:
            worker.statement(request())
    finally:
        worker.close()
    assert refused.value.code.code == "FLX-3127"
    assert "wall-clock limit of 2 s" in str(refused.value) or "CPU limit" in str(refused.value)
    assert time.monotonic() - began < 25


_ENDLESS = """
import os
import struct
import time


def _write(data):
    for fd in range(3, 32):
        try:
            os.write(fd, data)
        except OSError:
            continue


class Generator:
    def __init__(self, how):
        self.how = how

    def statement(self, request):
        if self.how == "stall":
            # A frame that announces a megabyte, sends ten bytes of it and then nothing.
            _write(struct.pack(">I", 1 << 20) + b"x" * 10)
            time.sleep(60)
        elif self.how == "flood":
            _write(struct.pack(">I", %(bound)d))
            while True:
                _write(b"x" * 65536)
        else:
            # A frame that announces one byte more than the bound, and nothing after it.
            _write(struct.pack(">I", %(bound)d + 1))
            time.sleep(60)
        return {}

    def generate(self, request, start, stop):
        return []


def factory(options):
    return Generator(options["how"])
""" % {"bound": _limits.REPLY_LIMIT}


@pytest.mark.parametrize(
    ("how", "limits", "needle"),
    [
        ("stall", _host.Limits(wall_seconds=1.5), "wall-clock limit of 1.5 s"),
        ("flood", _host.Limits(wall_seconds=30), "broke the protocol"),
        ("announce", _host.Limits(wall_seconds=30), "broke the protocol"),
    ],
)
def test_a_reply_that_never_ends_or_announces_too_much_is_ended(
    site: Path, how: str, limits: _host.Limits, needle: str
) -> None:
    worker = start(site, _ENDLESS, options={"how": how}, limits=limits)
    began = time.monotonic()
    try:
        with pytest.raises(FluxError) as refused:
            worker.statement(request())
    finally:
        worker.close()
    assert refused.value.code.code == "FLX-3127"
    assert needle in str(refused.value), str(refused.value)
    assert time.monotonic() - began < 25


_WAITS = """
import time


class Generator:
    def statement(self, request):
        return {"grade": "P5"}

    def generate(self, request, start, stop):
        time.sleep(60)
        return [[]]


def factory(options):
    return Generator()
"""


def test_a_worker_that_waits_between_requests_is_not_ended_by_its_wall_clock(site: Path) -> None:
    worker = start(site, _WAITS, limits=_host.Limits(wall_seconds=1.0))
    try:
        time.sleep(2.0)
        assert worker.statement(request()) == {"grade": "P5"}
        time.sleep(2.0)
        assert worker.statement(request()) == {"grade": "P5"}
    finally:
        worker.close()


def test_a_request_that_runs_past_the_wall_clock_is_ended_after_an_idle_wait(site: Path) -> None:
    worker = start(site, _WAITS, limits=_host.Limits(wall_seconds=1.0))
    began = time.monotonic()
    try:
        time.sleep(2.0)
        assert worker.statement(request()) == {"grade": "P5"}
        with pytest.raises(FluxError) as refused:
            worker.generate(request(1, 1), 0, 1)
    finally:
        worker.close()
    assert refused.value.code.code == "FLX-3127"
    assert "wall-clock limit of 1 s" in str(refused.value)
    assert time.monotonic() - began < 25
