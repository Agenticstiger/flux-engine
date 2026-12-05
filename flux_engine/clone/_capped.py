# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A file read through a size cap, for the files a clone directory only points to (ADR 0045).

A clone directory names a state directory and a run in its ``source.json``. A reader that follows
the name reads a file the clone's owner chose, so it reads no link and no more than a cap.
"""

from __future__ import annotations

from pathlib import Path
from typing import Union

from flux_engine import safeio

__all__ = ["TooLarge", "read_capped"]


class TooLarge(ValueError):
    """A file above the cap it was read under."""


def read_capped(path: Union[str, Path], limit: int) -> bytes:
    """The bytes of the regular file at *path*, no link followed; :class:`TooLarge` above *limit*.

    At most ``limit + 1`` bytes are read, so a file that grows while it is read is not read whole.
    """
    data = safeio.read_bytes_nofollow(path, limit + 1)
    if len(data) > limit:
        raise TooLarge(f"the file is above {limit} bytes")
    return data
