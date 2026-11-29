# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The sandboxed worker's tests run the plugin in the worker, as ``--generator-sandbox auto`` does.

They run where the engine applies a sandbox (macOS, and Linux on x86_64 or aarch64), and fail rather
than skip there when none can be applied, so a runner that lost its sandbox is a red check, not a
quiet one. Elsewhere they skip.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, Optional

import pytest

from flux_engine.generators import registry, sandbox
from flux_engine.generators.request import ColumnRequest, Request
from flux_engine.generators.sandbox import _host

from ..conftest import make_distribution

#: Where the engine applies a sandbox, so where these tests must run.
SANDBOXED_PLATFORM = sys.platform == "darwin" or sys.platform.startswith("linux")

LABEL = "learned (fxgen-plugin 1.0)"


def pytest_collection_modifyitems(items: Any) -> None:
    if SANDBOXED_PLATFORM:
        return
    skip = pytest.mark.skip(reason="the engine applies no sandbox on this platform")
    for item in items:
        if "generators/sandbox" in str(item.fspath).replace("\\", "/"):
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def _in_this_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """Overrides the parent directory's fixture: here the plugin runs in its sandboxed worker."""
    monkeypatch.setattr(sandbox, "DEFAULT_MODE", sandbox.AUTO)


def mechanism() -> str:
    """The sandbox this machine applies; a refusal here fails the test."""
    return _host.choose(["learned"])


def start(
    site: Path,
    source: str,
    *,
    options: Optional[Dict[str, Any]] = None,
    limits: Optional[_host.Limits] = None,
) -> _host.SandboxedGenerator:
    """Install *source* as the test plugin under *site* and start its worker."""
    make_distribution(site, plugin_source=source)
    resolved = registry.resolve("learned", "fxgen-plugin", "1.0")
    return _host.start(
        resolved,
        expose_id="e",
        options=dict(options or {}),
        name=LABEL,
        mechanism=mechanism(),
        limits=limits,
    )


def request(columns: int = 0, rows: int = 0) -> Request:
    """A request for *rows* rows of *columns* text columns ``c0``, ``c1`` ..."""
    return Request(
        expose_id="e",
        columns=tuple(
            ColumnRequest(name=f"c{index}", type="STRING", nullable=True)
            for index in range(columns)
        ),
        n=rows,
        start=0,
        stop=rows,
        seed=b"\x07" * 32,
        options={},
    )
