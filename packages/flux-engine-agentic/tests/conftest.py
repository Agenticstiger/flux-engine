# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Fixtures for the probe's tests: a factory of stub servers, and a port with nothing on it."""

from __future__ import annotations

import socket
from typing import Callable, Iterator, List

import pytest
from stub_server import Script, Stub


@pytest.fixture
def stub() -> Iterator[Callable[[Script], Stub]]:
    """A factory of stub servers, each closed at the end of the test."""
    made: List[Stub] = []

    def make(script: Script) -> Stub:
        server = Stub(script)
        made.append(server)
        return server

    yield make
    for server in made:
        server.close()


@pytest.fixture
def unused_port() -> int:
    """A loopback port with nothing on it: bound, read, and released."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
