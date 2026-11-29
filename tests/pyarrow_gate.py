# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The pyarrow gate shared by every test package."""

from __future__ import annotations

from types import ModuleType

import numpy
import pytest


def pyarrow_or_skip() -> ModuleType:
    """pyarrow, or a skip of the calling module or test where this NumPy is too old for it.

    pyarrow 26 raises ``ImportError`` at import on NumPy 1.x, and its wheel does
    not declare the requirement, so pip installs the pair without a word. The
    nightly's determinism cells pin NumPy 1.26.0 over an install that carries
    pyarrow and collect the whole tree; pytest 9.1 skips only on
    ``ModuleNotFoundError``, so these modules errored at collection and the
    step that holds the pinned digest set exited non-zero.

    Below NumPy 2 any ``ImportError`` is a skip. From NumPy 2 on, only a missing
    pyarrow is: one that is installed and will not import there is a broken
    environment, and a skip would read as a pass. Both calls name ``exc_type``,
    because before pytest 9.1 the default skipped any ``ImportError`` too, with
    a warning.
    """
    too_old = int(numpy.__version__.partition(".")[0]) < 2
    return pytest.importorskip("pyarrow", exc_type=ImportError if too_old else ModuleNotFoundError)
