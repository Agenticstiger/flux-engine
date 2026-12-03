# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``--events PATH``: the progress events of a stage as JSON lines, outside every digest.

One event per line, each a CloudEvents 1.0 object (:mod:`flux_engine.stages.progress`), flushed
as it is written so a reader that follows the file sees it at once. ``-`` is standard error:
standard output stays for the result and for ``--json``. A file is created new, mode ``0600``,
exclusively, its last path component never a link; a name already taken, a link and a directory are refused
(``FLX-3421``) before the command does any work, and a line that cannot be written while the stage
runs stops the stage with the same code. Nothing here is imported until a command is given
``--events``, so building the parser pulls in none of it.
"""

from __future__ import annotations

import argparse
import errno
import json
import os
import sys
from contextlib import contextmanager
from typing import IO, Any, Iterator, Mapping, Optional

__all__ = ["event_log"]

#: ``--events`` names standard error with this.
STDERR_NAME = "-"


@contextmanager
def event_log(args: argparse.Namespace) -> Iterator[Optional[Any]]:
    """The ``on_event`` sink of ``--events``, or ``None`` without it; closed when the block ends."""
    path = getattr(args, "events", None)
    if path is None:
        yield None
        return
    from flux_engine.core.errors import FluxError
    from flux_engine.stages.progress import FLX_3421

    stream: IO[str]
    owned = path != STDERR_NAME
    if owned:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(path, flags, 0o600)
        except OSError as failure:
            why = errno.errorcode.get(failure.errno or 0, "OSError")
            raise FluxError(
                FLX_3421, f"{path}: not created as a new file ({why}); nothing was run"
            ) from None
        stream = os.fdopen(descriptor, "w", encoding="utf-8", newline="\n")
    else:
        stream = sys.stderr

    def write(event: Mapping[str, Any]) -> None:
        line = json.dumps(event, separators=(",", ":"), sort_keys=False)
        try:
            stream.write(line + "\n")
            stream.flush()
        except (OSError, ValueError) as failure:
            why = errno.errorcode.get(getattr(failure, "errno", None) or 0, "OSError")
            raise FluxError(FLX_3421, f"a progress line could not be written ({why})") from None

    try:
        yield write
    finally:
        if owned:
            try:
                stream.close()
            except OSError:
                pass
