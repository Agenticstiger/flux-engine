# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Read one directory as open to group and other writes, without opening a real one to them.

A test of a folder another user could change makes the folder owner-only and has every ``stat``,
``lstat`` and ``fstat`` of that one directory report the group and other write bits as well, so the
code under test runs its own mode checks on the mode a shared folder would have.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

import pytest

_WIDE = stat.S_IWGRP | stat.S_IWOTH


def read_as_open_to_others(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    """Have the status of the directory at *path*, however it is reached, carry group and other write."""
    held = os.lstat(path)
    key = (held.st_dev, held.st_ino)

    def widened(info: os.stat_result) -> os.stat_result:
        if (info.st_dev, info.st_ino) != key:
            return info
        fields = list(info)
        fields[0] = info.st_mode | _WIDE
        return os.stat_result(fields)

    for name in ("stat", "lstat", "fstat"):
        real = getattr(os, name)

        def wrapped(*args: Any, _real: Any = real, **kwargs: Any) -> os.stat_result:
            return widened(_real(*args, **kwargs))

        monkeypatch.setattr(os, name, wrapped)
