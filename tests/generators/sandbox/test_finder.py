# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The worker imports a plugin from its plugin directory through a finder, and the engine checks it.

The directory is never on the worker's ``sys.path``. A finder after the standard library's serves
the names of the plugin and of the distributions it requires, and nothing else. What the worker
loaded is then checked by the engine against the ``RECORD`` it read before the worker started.
"""

from __future__ import annotations

import ast
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.generators import _finder, registry
from flux_engine.generators.sandbox import _host

from .._inprocess import load as load_in_process
from ..conftest import PACKAGE, make_distribution
from .conftest import LABEL, mechanism, request, start

_REPORTS = """
import os
import sys


class Plugin:
    def __init__(self, options):
        self.where = options["directory"]

    def statement(self, request):
        import fxgenpkg

        inside = [
            entry
            for entry in sys.path
            if os.path.realpath(entry or ".").startswith(self.where)
        ]
        return {
            "on_path": inside,
            "finders": [type(finder).__name__ for finder in sys.meta_path],
            "registry_loaded": "flux_engine.generators.registry" in sys.modules,
            "file": fxgenpkg.__file__,
        }


def factory(options):
    return Plugin(options)
"""


def _directory(site: Path) -> Dict[str, Any]:
    return {"directory": str(site.resolve())}


def test_the_worker_imports_the_plugin_through_the_finder_and_never_through_sys_path(
    site: Path,
) -> None:
    worker = start(site, _REPORTS, options=_directory(site))
    try:
        reported = worker.statement(request())
    finally:
        worker.close()
    assert reported["on_path"] == []
    assert reported["finders"][-1] == "PluginFinder"
    assert Path(reported["file"]).is_relative_to(site.resolve())


def test_the_worker_never_loads_the_registry(site: Path) -> None:
    worker = start(site, _REPORTS, options=_directory(site))
    try:
        reported = worker.statement(request())
    finally:
        worker.close()
    assert reported["registry_loaded"] is False


_IMPORTS_OTHERS = """
import sys


class Plugin:
    def statement(self, request):
        found = {}
        for name in ("fxunrelated", "fxdeppkg"):
            try:
                module = __import__(name)
            except ImportError as error:
                found[name] = type(error).__name__
            else:
                found[name] = module.WHERE
        return found


def factory(options):
    return Plugin()
"""


def test_a_distribution_outside_the_closure_cannot_be_imported_in_the_worker(
    site: Path,
) -> None:
    make_distribution(site, dist="fxunrelated", package="fxunrelated", entry=None)
    dependency = make_distribution(site, dist="fxdep", package="fxdeppkg", entry=None)
    (dependency / "__init__.py").write_text('WHERE = "directory"\n', encoding="utf-8")
    # Only fxdeppkg is declared: fxunrelated sits in the same directory and is not required.
    make_distribution(site, dist="fxgen-plugin", requires=["fxdep"], plugin_source=_IMPORTS_OTHERS)
    resolved = registry.resolve("learned", "fxgen-plugin", "1.0", generator_path=site)
    worker = _host.start(resolved, expose_id="e", options={}, name=LABEL, mechanism=mechanism())
    try:
        reported = worker.statement(request())
    finally:
        worker.close()
    assert reported == {"fxunrelated": "ModuleNotFoundError", "fxdeppkg": "directory"}


def test_the_hello_names_the_directory_and_the_names_and_holds_no_path_to_import_from(
    site: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: List[Dict[str, Any]] = []
    put = _host._Worker.put

    def recording(self: Any, document: Dict[str, Any]) -> None:
        sent.append(document)
        put(self, document)

    monkeypatch.setattr(_host._Worker, "put", recording)
    make_distribution(
        site, requires=["fxdep"], plugin_source="def factory(options):\n    return 1\n"
    )
    make_distribution(site, dist="fxdep", package="fxdeppkg", entry=None)
    resolved = registry.resolve("learned", "fxgen-plugin", "1.0", generator_path=site)
    _host.start(resolved, expose_id="e", options={}, name=LABEL, mechanism=mechanism()).close()
    hello = sent[0]
    assert hello["op"] == "init" and "path" not in hello
    assert hello["plugin"] == {
        "module": f"{PACKAGE}.plugin",
        "attr": "factory",
        "directory": str(site.resolve()),
        "plugin": "fxgen-plugin",
        "names": sorted({PACKAGE, "fxdeppkg"}),
    }
    assert str(site.resolve()) in hello["read"]


_READS = """
import os


class Plugin:
    def __init__(self, options):
        self.parent = options["parent"]

    def statement(self, request):
        import fxgenpkg

        with open(fxgenpkg.__file__, "rb") as own:
            own.read(1)
        try:
            os.listdir(self.parent)
        except OSError as error:
            return {"parent": type(error).__name__}
        return {"parent": "listed"}


def factory(options):
    return Plugin(options)
"""


def test_the_plugin_directory_is_readable_and_its_parent_is_not(site: Path) -> None:
    worker = start(site, _READS, options={"parent": str(site.resolve().parent)})
    try:
        assert worker.statement(request()) == {"parent": "PermissionError"}
    finally:
        worker.close()


# ----------------------------------------------------------------------------- the origin check

_FOREIGN = """
def factory(options):
    return object()


factory.__module__ = "json"
"""


def _resolved(site: Path) -> registry.ResolvedGenerator:
    return registry.resolve("learned", "fxgen-plugin", "1.0", generator_path=site)


def test_the_parent_refuses_a_module_file_outside_the_plugin_directory_as_load_does(
    site: Path,
) -> None:
    make_distribution(site, plugin_source=_FOREIGN)
    with pytest.raises(FluxError) as in_process:
        load_in_process(_resolved(site))
    with pytest.raises(FluxError) as in_worker:
        _host.start(_resolved(site), expose_id="e", options={}, name=LABEL, mechanism=mechanism())
    assert in_worker.value.code.code == in_process.value.code.code == "FLX-3118"
    assert str(in_worker.value) == str(in_process.value)
    assert "not from" in str(in_worker.value) and "which was checked" in str(in_worker.value)


def test_the_parent_refuses_a_module_file_missing_from_the_record_as_load_does(
    site: Path,
) -> None:
    make_distribution(site, plugin_source=f"from {PACKAGE}.extra import factory\n")
    (site / PACKAGE / "extra.py").write_text(
        "def factory(options):\n    return object()\n", encoding="utf-8"
    )
    with pytest.raises(FluxError) as in_process:
        load_in_process(_resolved(site))
    with pytest.raises(FluxError) as in_worker:
        _host.start(_resolved(site), expose_id="e", options={}, name=LABEL, mechanism=mechanism())
    assert in_worker.value.code.code == in_process.value.code.code == "FLX-3118"
    assert str(in_worker.value) == str(in_process.value)
    assert "is not listed in its RECORD" in str(in_worker.value)


def test_check_origin_refuses_no_file_with_the_words_load_uses(site: Path) -> None:
    make_distribution(site)
    with pytest.raises(FluxError) as refused:
        registry.check_origin(_resolved(site), None)
    assert refused.value.code.code == "FLX-3118"
    assert "has no module file" in str(refused.value)


def test_check_origin_accepts_a_file_the_record_lists(site: Path) -> None:
    make_distribution(site)
    resolved = _resolved(site)
    registry.check_origin(resolved, (site / PACKAGE / "plugin.py").resolve())


def test_an_import_failure_names_the_missing_module_as_the_plugins_own_or_a_dependency(
    site: Path,
) -> None:
    make_distribution(
        site, plugin_source="import fxabsent\n\n\ndef factory(options):\n    return 1\n"
    )
    with pytest.raises(FluxError) as refused:
        _host.start(_resolved(site), expose_id="e", options={}, name=LABEL, mechanism=mechanism())
    assert refused.value.code.code == "FLX-3124"
    assert "the module fxabsent is missing, and it is a module it imports" in str(refused.value)


# ----------------------------------------------------------------------------- the shared finder


def test_the_finder_module_imports_the_standard_library_only() -> None:
    tree = ast.parse(Path(_finder.__file__).read_text(encoding="utf-8"))
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            roots.add((node.module or "").split(".")[0])
    assert roots and roots <= set(sys.stdlib_module_names) | {"__future__"}


def test_the_registry_serves_the_directory_through_the_shared_finder(site: Path) -> None:
    make_distribution(site)
    load_in_process(_resolved(site))
    served = [finder for finder in sys.meta_path if isinstance(finder, _finder.PluginFinder)]
    assert len(served) == 1 and served[0].plugin == "fxgen-plugin"
    assert served[0].directory == site.resolve() and served[0].names == frozenset({PACKAGE})
    assert str(site) not in sys.path and os.fspath(site.resolve()) not in sys.path


def test_no_entry_point_of_a_generator_is_loaded_in_the_engine_s_process() -> None:
    """Only the sink registry loads an entry point in the engine's process; a generator's is loaded
    in its worker alone, by module and attribute, never through ``EntryPoint.load``."""
    import ast

    import flux_engine

    root = Path(flux_engine.__file__).parent
    loaders = set()
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "load"
            ):
                continue
            target = node.func.value
            name = target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", "")
            if "entry_point" in name or "entrypoint" in name.lower():
                loaders.add(path.relative_to(root).as_posix())
    assert loaders == {"sinks/registry.py"}


def test_nothing_in_the_engine_loads_a_plugin_in_its_own_process() -> None:
    """The registry has no import of a plugin in the engine's process; only the worker imports one."""
    import ast

    assert not hasattr(registry, "load") and not hasattr(registry, "_admit")

    import flux_engine

    root = Path(flux_engine.__file__).parent
    callers = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "load"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "registry"
            ):
                callers.append(f"{path.relative_to(root)}:{node.lineno}")
            if (
                isinstance(node, ast.ImportFrom)
                and node.module == "flux_engine.generators.registry"
            ):
                if any(alias.name == "load" for alias in node.names):
                    callers.append(f"{path.relative_to(root)}:{node.lineno}")
    assert callers == []


def test_only_the_worker_admits_the_plugin_directory_to_its_path() -> None:
    """Admitting the finder makes the plugin directory importable: only the worker may do it."""
    import ast

    import flux_engine

    root = Path(flux_engine.__file__).parent
    callers = set()
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "admit"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "_finder"
            ):
                callers.add(path.relative_to(root).as_posix())
    assert callers == {"generators/sandbox/_worker.py"}
