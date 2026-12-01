# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The ``sys.meta_path`` finder that serves one plugin's names from its plugin directory.

The engine's registry installs it before it imports a plugin in this process, and the sandboxed
worker installs the same finder before it imports the plugin there. It is its own module so that
the worker, which loads nothing but the standard library and a few engine modules, does not have to
load the registry and everything the registry imports.

Standard library only.
"""

from __future__ import annotations

import importlib.abc
import importlib.machinery
import sys
from importlib import invalidate_caches, machinery
from pathlib import Path
from typing import Any, FrozenSet, Optional

__all__ = ["PluginFinder", "admit"]


class PluginFinder(importlib.abc.MetaPathFinder):
    """Serves a top-level import of one plugin's names from its plugin directory, and nothing else.

    It sits after the engine's own finders on ``sys.meta_path``, so a module built into the interpreter or
    ``sys.path`` module of the same name is imported instead. It answers only a top-level import
    (*path* is ``None``) of a name in *names*; a submodule is found through its package's
    ``__path__``, which lies in the directory. It has no ``find_distributions``, so the directory's
    metadata never reaches ``importlib.metadata.entry_points()`` or ``distributions()``.
    """

    def __init__(self, directory: Path, plugin: str, names: FrozenSet[str]) -> None:
        self.directory = directory
        self.plugin = plugin
        self.names = names

    def find_spec(
        self, fullname: str, path: Any = None, target: Any = None
    ) -> Optional[importlib.machinery.ModuleSpec]:
        if path is not None or fullname not in self.names:
            return None
        return machinery.PathFinder.find_spec(fullname, [str(self.directory)])

    def __repr__(self) -> str:
        return f"<flux plugin finder for {self.plugin} in {self.directory}>"


def admit(directory: Path, plugin: str, names: FrozenSet[str]) -> None:
    """Let *plugin*, and the distributions it requires, import *names* from *directory*.

    One finder per plugin directory and plugin, appended after the finders already on
    ``sys.meta_path`` and not added twice.
    """
    kept = []
    for finder in sys.meta_path:
        if isinstance(finder, PluginFinder) and (finder.directory, finder.plugin) == (
            directory,
            plugin,
        ):
            if finder.names == names:
                return
            continue
        kept.append(finder)
    sys.meta_path[:] = kept
    sys.meta_path.append(PluginFinder(directory, plugin, names))
    invalidate_caches()
