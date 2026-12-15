# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""One project root: every path a client gives resolves inside it, never through a link."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import List, Union

from flux_engine import safeio
from flux_engine.core.errors import FluxError
from flux_engine.mcp._errors import ToolFailure

__all__ = ["ProjectRoot"]

# An absolute path runs to the end of its line, so a name with spaces is hidden whole.
_ABSOLUTE = re.compile(r"(?<![\w.])(?:[A-Za-z]:[\\/]|\\+(?=\S)|/(?=\S)|~(?=[\\/A-Za-z_]))[^\r\n]*")


def _homes() -> List[Path]:
    texts = [os.path.expanduser("~")]
    try:
        import pwd

        texts.append(pwd.getpwuid(os.getuid()).pw_dir)
    except (ImportError, KeyError, OSError):
        pass
    return [Path(os.path.realpath(t)) for t in texts if t and t != "~"]


def _too_wide(path: Path) -> bool:
    if len(path.parts) - bool(path.anchor) < 2:
        return True
    for home in _homes():
        if path == home or path in home.parents:
            return True
        if home in path.parents and path.relative_to(home).parts[0].startswith("."):
            return True
    return False


class ProjectRoot:
    def __init__(self, path: Union[str, "os.PathLike[str]"]) -> None:
        root = Path(os.path.realpath(path))
        if not root.is_dir():
            raise ToolFailure("the project root is not a directory")
        if _too_wide(root):
            raise ToolFailure(
                "the project root is too wide (the top of the file system, a home directory or "
                "a directory above it, or a dot directory in it): pass the project directory with --root"
            )
        self._root = root

    @property
    def path(self) -> Path:
        return self._root

    def resolve(self, text: object, *, file: bool = False) -> Path:
        """With file=True the last part may be a regular file; a missing tail is accepted."""
        if not isinstance(text, str) or not text or "\0" in text or len(text) > 1024:
            raise ToolFailure("a path is a short, non-empty text")
        try:
            parts = (
                Path(
                    os.path.normpath(
                        text if os.path.isabs(text) else os.path.join(self._root, text)
                    )
                )
                .relative_to(self._root)
                .parts
            )
        except ValueError:
            raise ToolFailure("the path leaves the project root") from None
        current = self._root
        for index, part in enumerate(parts, 1):
            current /= part
            if not os.path.lexists(current) or (
                file and index == len(parts) and safeio.is_regular_file(current)
            ):
                break
            try:
                safeio.require_real_directory(current)
            except FluxError:
                raise ToolFailure("the path crosses a link or is not a directory") from None
        return self._root.joinpath(*parts)

    def relative(self, path: Union[str, "os.PathLike[str]"]) -> str:
        try:
            return Path(path).relative_to(self._root).as_posix()
        except ValueError:
            return "<outside the project root>"

    def scrub(self, text: str) -> str:
        root = str(self._root)
        if len(root) > 1:
            text = re.sub(re.escape(root) + r"(?=$|[\\/\s'\",;:)\]])", ".", text)
        return _ABSOLUTE.sub("<path>", text)
