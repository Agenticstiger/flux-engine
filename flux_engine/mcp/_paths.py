# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""One project root, and every path a client gives resolved inside it (ADR 0045 section 6).

A path is taken as relative to the root. An absolute path is accepted only when it names a place
inside the root. A ``..`` that leaves the root, an absolute path outside it and a link anywhere
on the way are refused, and no refusal names a path outside the root.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import List, Union

from flux_engine import safeio
from flux_engine.core.errors import FluxError
from flux_engine.mcp._errors import ToolFailure

__all__ = ["ProjectRoot"]

#: The longest path text a client may give.
_MAX_PATH = 1024
#: Where an absolute path starts inside a message: a drive letter, a ``\\`` or ``/`` that begins a
#: name, or a home directory (``~``, ``~/``, ``~user``), not preceded by a word character or a dot.
#: Everything from there to the end of the line is the path, so a name with spaces in it is hidden whole.
_ABSOLUTE = re.compile(r"(?<![\w.])(?:[A-Za-z]:[\\/]|\\+(?=\S)|/(?=\S)|~(?=[/\\A-Za-z_]))[^\r\n]*")


def _homes() -> List[Path]:
    """The user's home directory as ``$HOME`` and the password database each give it."""
    found = [os.path.expanduser("~")]
    try:
        import pwd

        found.append(pwd.getpwuid(os.getuid()).pw_dir)
    except (ImportError, KeyError, OSError):
        pass
    return [Path(os.path.realpath(text)) for text in found if text and text != "~"]


def _too_wide(resolved: Path) -> bool:
    """True for a root that is not one project: the top, a home, a home's parent or a dot directory."""
    if len(resolved.parts) - (1 if resolved.anchor else 0) < 2:
        return True
    for home in _homes():
        if resolved == home or resolved in home.parents:
            return True
        try:
            first = resolved.relative_to(home).parts[0]
        except (ValueError, IndexError):
            continue
        if first.startswith("."):
            return True
    return False


class ProjectRoot:
    """The directory a server serves, as the real directory it is.

    A root that wide is not one project, and is refused: the top of a file system or a drive, a
    directory with fewer than two parts, the home directory or any directory above it, and a
    dot directory under the home directory (``~/.ssh``, ``~/.config``).
    """

    def __init__(self, path: Union[str, "os.PathLike[str]"]) -> None:
        resolved = Path(os.path.realpath(path))
        if not resolved.is_dir():
            raise ToolFailure("the project root is not a directory")
        if _too_wide(resolved):
            raise ToolFailure(
                "the project root is too wide (the top of the file system, a home directory or "
                "a directory above it, or a dot directory in it): "
                "pass the project directory with --root"
            )
        self._root = resolved

    @property
    def path(self) -> Path:
        """The root, resolved once when the server starts."""
        return self._root

    def resolve(self, text: object, *, file: bool = False) -> Path:
        """The path *text* names inside the root; a refusal if it leaves the root or crosses a link.

        With *file* the last part may be a regular file (never a link), and every part before it a
        directory.
        """
        if not isinstance(text, str) or not text or "\x00" in text or len(text) > _MAX_PATH:
            raise ToolFailure("a path is a short, non-empty text")
        joined = os.path.normpath(text if os.path.isabs(text) else os.path.join(self._root, text))
        try:
            relative = Path(joined).relative_to(self._root)
        except ValueError:
            raise ToolFailure("the path leaves the project root") from None
        current = self._root
        for index, part in enumerate(relative.parts):
            current = current / part
            if not os.path.lexists(current):
                break
            if file and index == len(relative.parts) - 1 and safeio.is_regular_file(current):
                break
            try:
                safeio.require_real_directory(current)
            except FluxError:
                raise ToolFailure("the path crosses a link or is not a directory") from None
        return self._root / relative

    def relative(self, path: Union[str, "os.PathLike[str]"]) -> str:
        """*path* as text relative to the root, with forward slashes; ``.`` for the root itself."""
        try:
            relative = Path(path).relative_to(self._root)
        except ValueError:
            return "<outside the project root>"
        return relative.as_posix()

    def scrub(self, text: str) -> str:
        """*text* with the root shown as ``.`` and every other absolute path hidden.

        Any other absolute path (``/``, a drive letter, ``\\``, ``~``) is replaced by ``<path>``
        from where it starts to the end of that line, so a path with spaces in it leaves no part
        of itself behind.
        """
        root = str(self._root)
        shown = text
        if len(root) > 1:
            shown = re.sub(re.escape(root) + r"(?=$|[\\/\s'\",;:)\]])", ".", text)
        return _ABSOLUTE.sub("<path>", shown)
