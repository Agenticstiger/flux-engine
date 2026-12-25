# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Which test files give ``fluxsim init`` an input: by a call of their own, or through a helper they import."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Set, Tuple

#: Where the tests that call ``init`` live.
FOLDERS = ("author", "cli", "concordance", "governance", "stages", "stats", "store")
#: What a file or a helper that calls it holds. Text, and not calls: ``main(["init", ...])`` counts as well.
CALLS_INIT = ("run_init", "author_bundle", "_init(", '"init"')


def _imported(tree: ast.Module, path: Path, repository: Path) -> Iterator[Tuple[str, Path, str]]:
    """Each name *path* imports from another test module: the name here, the module's file, the name there."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        parts = node.module.split(".") if node.module else []
        if node.level:
            parts = [*path.relative_to(repository).parts[: -node.level], *parts]
        elif parts[:1] != ["tests"]:
            continue
        base = repository.joinpath(*parts)
        for alias in node.names:
            module = base.with_suffix(".py")
            if module.is_file():
                yield alias.asname or alias.name, module, alias.name
            elif (base / f"{alias.name}.py").is_file():
                yield alias.asname or alias.name, base / f"{alias.name}.py", "*"


class _Helpers:
    """The functions, classes and constants of the test modules, and whether one leads to a call of ``init``."""

    def __init__(self, repository: Path) -> None:
        self.repository = repository
        self._modules: Dict[Path, Tuple[str, Dict[str, ast.stmt], Dict[str, Tuple[Path, str]]]] = {}
        self._known: Dict[Tuple[Path, str], bool] = {}

    def module(self, path: Path) -> Tuple[str, Dict[str, ast.stmt], Dict[str, Tuple[Path, str]]]:
        if path not in self._modules:
            text = path.read_text("utf-8")
            tree = ast.parse(text)
            named: Dict[str, ast.stmt] = {}
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                    named[node.name] = node
                elif isinstance(node, ast.Assign):
                    named.update({t.id: node for t in node.targets if isinstance(t, ast.Name)})
            imports = {
                here: (there, name) for here, there, name in _imported(tree, path, self.repository)
            }
            self._modules[path] = text, named, imports
        return self._modules[path]

    def leads(self, path: Path, name: str) -> bool:
        """Whether *name* of the module at *path* calls ``init``, itself or through what it uses."""
        key = (path, name)
        if key not in self._known:
            self._known[key] = False  # what is looked at already adds nothing
            self._known[key] = self._leads(path, name)
        return self._known[key]

    def _leads(self, path: Path, name: str) -> bool:
        text, named, imports = self.module(path)
        if name == "*":  # the module itself was imported, so any of its names can be used
            return any(call in text for call in CALLS_INIT)
        if name not in named:
            return name in imports and self.leads(*imports[name])
        source: Optional[str] = ast.get_source_segment(text, named[name])
        if any(call in (source or "") for call in CALLS_INIT):
            return True
        used: Set[str] = {n.id for n in ast.walk(named[name]) if isinstance(n, ast.Name)} - {name}
        return any(self.leads(path, other) for other in used if other in named or other in imports)


def files_that_call_init(repository: Path) -> List[str]:
    helpers = _Helpers(repository)
    found = []
    for folder in FOLDERS:
        for path in sorted((repository / "tests" / folder).rglob("test_*.py")):
            text, _, imports = helpers.module(path)
            if any(call in text for call in CALLS_INIT) or any(
                helpers.leads(*of) for of in imports.values()
            ):
                found.append(str(path.relative_to(repository)))
    return found
