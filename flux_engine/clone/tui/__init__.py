# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim clone tui``: a terminal view of the living clones under a root (ADR 0045 section 5).

A thin client of the clone stage functions: it lists the clones, shows one, and sends pause,
resume, speed and stop through the control file as the ``tui`` surface. Textual is a ``[tui]`` extra
and is imported only by :func:`run_tui`, after it has found it installed, so importing this package
loads none of it.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Union

__all__ = ["DISTRIBUTION", "TuiUnavailable", "install_hint", "run_tui"]

#: The name of the distribution that carries the extra.
DISTRIBUTION = "flux-sim-engine"


class TuiUnavailable(RuntimeError):
    """The terminal view cannot start: Textual is not installed."""


def install_hint() -> str:
    """The command that installs the extra."""
    return f"pip install '{DISTRIBUTION}[tui]'"


def run_tui(root: Union[str, Path], *, read_only: bool = False) -> int:
    """Run the terminal view over the clones under *root* until the person quits; the exit code.

    Raises :class:`TuiUnavailable`, naming the install command, when Textual is not installed.
    """
    try:
        found = importlib.util.find_spec("textual") is not None
    except (ImportError, ValueError):
        found = False
    if not found:
        raise TuiUnavailable(
            f"fluxsim clone tui needs the [tui] extra, which is not installed: {install_hint()}"
        )
    try:
        from flux_engine.clone.tui._app import CloneApp
    except ImportError as error:
        raise TuiUnavailable(
            f"fluxsim clone tui cannot load Textual ({error}); reinstall the extra: {install_hint()}"
        ) from error

    CloneApp(Path(root), read_only=read_only).run()
    return 0
