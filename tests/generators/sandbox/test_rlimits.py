# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The resource limits the worker lowers before any plugin code runs, as the pairs it sets."""

from __future__ import annotations

import sys
from typing import Dict, List, Tuple

import pytest

from flux_engine.generators.sandbox import _limits

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="no resource module")


def _record(
    monkeypatch: pytest.MonkeyPatch, current: Tuple[int, int]
) -> Dict[int, Tuple[int, int]]:
    import resource

    set_to: Dict[int, Tuple[int, int]] = {}
    monkeypatch.setattr(resource, "getrlimit", lambda which: current)
    monkeypatch.setattr(
        resource, "setrlimit", lambda which, pair: set_to.__setitem__(which, tuple(pair))
    )
    return set_to


def test_the_cpu_hard_limit_is_two_seconds_past_the_soft_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import resource

    set_to = _record(monkeypatch, (resource.RLIM_INFINITY, resource.RLIM_INFINITY))
    done = _limits.apply({"cpu": 7, "nofile": 64})
    assert set_to[resource.RLIMIT_CPU] == (7, 9)
    assert done["cpu"] == 7
    # The others keep soft equal to hard.
    assert set_to[resource.RLIMIT_NOFILE] == (64, 64)
    assert set_to[resource.RLIMIT_CORE] == (0, 0)


def test_a_lower_hard_cpu_limit_already_in_force_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    import resource

    set_to = _record(monkeypatch, (100, 8))
    _limits.apply({"cpu": 7})
    assert set_to[resource.RLIMIT_CPU] == (7, 8)


def test_the_file_size_limit_is_the_stderr_cap_and_sigxfsz_is_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import resource
    import signal

    set_to = _record(monkeypatch, (resource.RLIM_INFINITY, resource.RLIM_INFINITY))
    seen: List[Tuple[int, object]] = []
    monkeypatch.setattr(signal, "signal", lambda number, handler: seen.append((number, handler)))
    done = _limits.apply({})
    assert set_to[resource.RLIMIT_FSIZE] == (_limits.STDERR_CAP, _limits.STDERR_CAP)
    assert done["fsize"] == _limits.STDERR_CAP == 1 << 20
    assert seen == [(signal.SIGXFSZ, signal.SIG_IGN)]
