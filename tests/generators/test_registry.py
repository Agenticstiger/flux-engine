# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The generator registry: listing without importing, resolving one entry point, loading it."""

from __future__ import annotations

import builtins
import importlib
import importlib.metadata
import sys
import types
from importlib import machinery
from pathlib import Path
from typing import Any, Callable

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.generators import registry

from ._inprocess import load as load_in_process
from .conftest import PACKAGE, make_distribution

pytestmark = pytest.mark.unit

DIST = "fxgen-plugin"


def code_of(caught: pytest.ExceptionInfo[FluxError]) -> str:
    return caught.value.code.code


# ---------------------------------------------------------------------------
# available(): everything is listed, nothing is imported
# ---------------------------------------------------------------------------


def test_available_lists_an_entry_point_without_importing_it(site: Path) -> None:
    make_distribution(site)
    found = [info for info in registry.available(site) if info.name == "learned"]
    assert len(found) == 1
    info = found[0]
    assert info.value == f"{PACKAGE}.plugin:factory"
    assert (info.distribution, info.version) == (DIST, "1.0")
    assert info.refusal == ""
    assert PACKAGE not in sys.modules
    assert f"{PACKAGE}.plugin" not in sys.modules
    assert str(site) not in sys.path


def test_available_without_a_plugin_directory_lists_nothing_of_it() -> None:
    assert [info for info in registry.available() if info.name == "learned"] == []


def test_available_is_sorted_by_name(site: Path) -> None:
    make_distribution(site, entry="zeta")
    make_distribution(site, dist="fxgen-other", entry="alpha")
    names = [info.name for info in registry.available(site)]
    assert names == sorted(names)
    assert {"alpha", "zeta"} <= set(names)


def test_available_marks_a_distribution_the_directory_may_not_hold(site: Path) -> None:
    make_distribution(site, editable=True)
    (info,) = [info for info in registry.available(site) if info.name == "learned"]
    assert "editable" in info.refusal
    assert info.as_document()["refusal"] == info.refusal


def test_available_marks_an_entry_point_of_the_engines_own_environment(
    site: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stray = _in_environment(tmp_path, monkeypatch, entry="stray")
    (info,) = [info for info in registry.available(site) if info.name == "stray"]
    assert "own environment" in info.refusal
    assert str(stray) not in str(site)
    assert PACKAGE not in sys.modules


# ---------------------------------------------------------------------------
# resolve(): exactly one entry point of the plugin directory, the declared distribution
# ---------------------------------------------------------------------------


def _resolve(site: Path, **kwargs: Any) -> registry.ResolvedGenerator:
    return registry.resolve(
        kwargs.pop("name", "learned"),
        kwargs.pop("distribution", DIST),
        kwargs.pop("version", "1.0"),
        generator_path=site,
        forbidden_roots=kwargs.pop("forbidden_roots", []),
    )


def _in_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, entry: str = "learned", dist: str = DIST
) -> Path:
    """Install a fake distribution in a directory that is on ``sys.path``, as the environment."""
    environment = tmp_path / "environment"
    environment.mkdir(exist_ok=True)
    make_distribution(environment, dist=dist, entry=entry, package="fxenvpkg")
    monkeypatch.syspath_prepend(str(environment))
    importlib.invalidate_caches()
    return environment


def _plant_in_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A real ``fxgenpkg`` in the current directory, which ``python -m`` puts first on ``sys.path``."""
    cwd = tmp_path / "cwd"
    (cwd / PACKAGE).mkdir(parents=True)
    (cwd / PACKAGE / "__init__.py").write_text(
        "import builtins\nbuiltins.FX_PLANTED = True\n", encoding="utf-8"
    )
    monkeypatch.chdir(cwd)
    monkeypatch.syspath_prepend("")
    importlib.invalidate_caches()
    return cwd


def _environment_lacks(monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    """Make the engine's own finders miss *names*, as an environment without them would."""
    real: Callable[[str], bool] = registry._importable_by_engine
    monkeypatch.setattr(
        registry, "_importable_by_engine", lambda name: False if name in names else real(name)
    )


def test_resolve_returns_the_one_entry_point_of_the_plugin_directory(site: Path) -> None:
    make_distribution(site)
    resolved = _resolve(site)
    assert resolved.name == "learned"
    assert resolved.value == f"{PACKAGE}.plugin:factory"
    assert (resolved.distribution, resolved.version) == (DIST, "1.0")
    assert resolved.editable is False
    assert resolved.install_root == site.resolve()
    assert resolved.package_root == (site / PACKAGE).resolve()
    assert (site / PACKAGE / "plugin.py").resolve() in resolved.record
    assert PACKAGE not in sys.modules
    assert str(site) not in sys.path


def test_resolve_normalizes_the_declared_distribution_name(site: Path) -> None:
    make_distribution(site, dist="Fxgen_Plugin")
    resolved = _resolve(site, distribution="fxgen.plugin")
    assert resolved.distribution == "Fxgen_Plugin"


def test_a_name_that_is_not_an_entry_point_name_is_refused(site: Path) -> None:
    make_distribution(site)
    for name in ("", "9lives", "pkg.plugin:factory", "a b", "_x", "../x"):
        with pytest.raises(FluxError) as caught:
            _resolve(site, name=name)
        assert code_of(caught) == "FLX-3114"
    assert PACKAGE not in sys.modules


def test_an_unknown_name_is_refused_and_lists_what_the_directory_has(site: Path) -> None:
    make_distribution(site)
    with pytest.raises(FluxError) as caught:
        _resolve(site, name="missing")
    assert code_of(caught) == "FLX-3114"
    assert "learned" in str(caught.value)
    assert "--generator-path" in str(caught.value)


def test_without_a_plugin_directory_a_name_is_refused_as_unknown() -> None:
    with pytest.raises(FluxError) as caught:
        registry.resolve("learned", DIST, "1.0")
    assert code_of(caught) == "FLX-3114"
    assert "only in the directory --generator-path names" in str(caught.value)


def test_a_plugin_directory_that_is_not_a_directory_is_refused(tmp_path: Path) -> None:
    with pytest.raises(FluxError) as caught:
        registry.resolve("learned", DIST, "1.0", generator_path=tmp_path / "nothing")
    assert code_of(caught) == "FLX-3114"


def test_a_different_version_is_refused_naming_both(site: Path) -> None:
    make_distribution(site)
    with pytest.raises(FluxError) as caught:
        _resolve(site, version="2.0")
    assert code_of(caught) == "FLX-3116"
    assert f"{DIST} 1.0" in str(caught.value)
    assert f"{DIST} 2.0" in str(caught.value)
    assert PACKAGE not in sys.modules


def test_a_different_distribution_is_refused(site: Path) -> None:
    make_distribution(site)
    with pytest.raises(FluxError) as caught:
        _resolve(site, distribution="another-plugin")
    assert code_of(caught) == "FLX-3116"
    assert "another-plugin" in str(caught.value)


def test_two_distributions_with_one_name_are_refused_naming_each(site: Path) -> None:
    make_distribution(site)
    make_distribution(site, dist="fxgen-rival", version="3.1", package="fxrivalpkg")
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    assert code_of(caught) == "FLX-3115"
    message = str(caught.value)
    assert f"{DIST} 1.0" in message
    assert "fxgen-rival 3.1" in message
    assert PACKAGE not in sys.modules


def test_an_origin_missing_from_record_is_refused(site: Path) -> None:
    make_distribution(site, record_skips=[f"{PACKAGE}/__init__.py"])
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    assert code_of(caught) == "FLX-3117"
    assert "RECORD" in str(caught.value)


def test_a_distribution_with_no_record_is_refused(site: Path) -> None:
    make_distribution(site, record=False)
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    assert code_of(caught) == "FLX-3117"
    assert "no RECORD" in str(caught.value)


def test_an_editable_distribution_is_refused(site: Path, tmp_path: Path) -> None:
    make_distribution(site, editable=True)
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    assert code_of(caught) == "FLX-3117"
    assert "editable" in str(caught.value)


@pytest.mark.parametrize(
    "listed",
    [
        "fxgenpkg.pth",
        "evil/inner/evil.pth",
        "EVIL.PTH",
        "sitecustomize.py",
        "sitecustomize/__init__.py",
        "sitecustomize.cpython-312-darwin.so",
        "nested/pkg/sitecustomize.py",
        "nested/sitecustomize/data.txt",
        "usercustomize.py",
        "usercustomize/__init__.py",
        "usercustomize.abi3.so",
        "nested/usercustomize.py",
    ],
)
def test_a_record_that_lists_a_start_up_file_is_refused(site: Path, listed: str) -> None:
    make_distribution(site, extra_record=[listed])
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    assert code_of(caught) == "FLX-3117"
    assert "start-up" in str(caught.value)
    assert PACKAGE not in sys.modules


@pytest.mark.parametrize(
    "listed", ["../outside.txt", "pkg/../../outside.txt", "/etc/passwd", "C:/Windows/x.dll"]
)
def test_a_record_path_that_is_absolute_or_leaves_the_directory_is_refused(
    site: Path, listed: str
) -> None:
    make_distribution(site, extra_record=[listed])
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    assert code_of(caught) == "FLX-3117"
    assert PACKAGE not in sys.modules


@pytest.mark.parametrize("listed", ["../../bin/fxgen", "bin/fxgen"])
def test_a_console_script_as_pip_or_uv_lists_it_is_accepted(site: Path, listed: str) -> None:
    # pip install --target lists a script as ../../bin/NAME and puts it at bin/NAME.
    (site / "bin").mkdir()
    (site / "bin" / "fxgen").write_text("#!/bin/sh\n", encoding="utf-8")
    make_distribution(site, extra_record=[listed])
    assert _resolve(site).name == "learned"


@pytest.mark.parametrize("listed", ["../../bin/x.pth", "../../bin/../x", "../../../bin/x"])
def test_a_script_entry_does_not_open_another_way_out(site: Path, listed: str) -> None:
    make_distribution(site, extra_record=[listed])
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    assert code_of(caught) == "FLX-3117"


def test_a_record_path_through_a_link_that_leaves_the_directory_is_refused(
    site: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (site / "link").symlink_to(outside, target_is_directory=True)
    make_distribution(site, extra_record=["link/file.txt"])
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    assert code_of(caught) == "FLX-3117"
    assert "leaves the plugin directory" in str(caught.value)


def test_every_distribution_of_the_directory_is_checked_not_only_the_plugins(site: Path) -> None:
    make_distribution(site)
    make_distribution(
        site, dist="fxgen-other", entry="other", package="fxotherpkg", extra_record=["x.pth"]
    )
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    assert code_of(caught) == "FLX-3117"
    assert "fxgen-other" in str(caught.value) and ".pth" in str(caught.value)


def test_a_plugin_in_the_engines_own_environment_is_refused(
    site: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _in_environment(tmp_path, monkeypatch)
    for directory in (None, site):
        with pytest.raises(FluxError) as caught:
            registry.resolve("learned", DIST, "1.0", generator_path=directory)
        assert code_of(caught) == "FLX-3117"
        message = str(caught.value)
        assert "own environment" in message and ".pth" in message and "--generator-path" in message
    assert "fxenvpkg" not in sys.modules


def test_a_plugin_in_the_environment_is_refused_even_when_the_directory_holds_it_too(
    site: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_distribution(site)
    _in_environment(tmp_path, monkeypatch)
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    assert code_of(caught) == "FLX-3117"
    assert "own environment" in str(caught.value)


def test_the_plugin_directory_after_a_load_is_not_the_environment(site: Path) -> None:
    make_distribution(site)
    load_in_process(_resolve(site))
    assert str(site.resolve()) not in sys.path
    assert _resolve(site).name == "learned"
    assert [info.refusal for info in registry.available(site) if info.name == "learned"] == [""]


def test_a_package_in_the_current_directory_that_shadows_the_plugin_is_refused(
    site: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_distribution(site)
    cwd = _plant_in_cwd(tmp_path, monkeypatch)
    with pytest.raises(FluxError) as caught:
        _resolve(site, forbidden_roots=[cwd])
    assert code_of(caught) == "FLX-3117"
    assert repr(PACKAGE) in str(caught.value) and "environment" in str(caught.value)
    assert PACKAGE not in sys.modules
    assert not hasattr(builtins, "FX_PLANTED")


def test_a_plugin_whose_metadata_omits_its_entry_point_module_is_still_checked(
    site: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_distribution(
        site,
        top_level="harmless",
        record_skips=[f"{PACKAGE}/__init__.py", f"{PACKAGE}/plugin.py"],
    )
    _plant_in_cwd(tmp_path, monkeypatch)
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    assert code_of(caught) == "FLX-3117"
    assert repr(PACKAGE) in str(caught.value) and "environment" in str(caught.value)
    assert not hasattr(builtins, "FX_PLANTED")


def test_a_forbidden_root_that_strictly_holds_the_plugin_directory_does_not_refuse(
    site: Path, tmp_path: Path
) -> None:
    """A plugin directory inside the project is the usual layout, and must work."""
    make_distribution(site)
    resolved = _resolve(site, forbidden_roots=[tmp_path])
    assert resolved.editable is False


def test_a_forbidden_root_equal_to_the_plugin_directory_refuses(site: Path) -> None:
    """Run from the plugin directory itself, the current directory is the directory."""
    make_distribution(site)
    with pytest.raises(FluxError) as caught:
        _resolve(site, forbidden_roots=[site])
    assert code_of(caught) == "FLX-3117"
    assert "a directory of this run" in str(caught.value)


# ---------------------------------------------------------------------------
# The plugin directory's place: never on sys.path, never a site directory
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("where", ["directory", "inside", "cwd", "cwd-inside"])
def test_a_plugin_directory_that_python_would_import_from_is_refused(
    site: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    make_distribution(site)
    (site / "inner").mkdir()
    if where == "directory":
        monkeypatch.syspath_prepend(str(site))
    elif where == "inside":
        monkeypatch.syspath_prepend(str(site / "inner"))
    else:
        monkeypatch.chdir(site if where == "cwd" else site / "inner")
        monkeypatch.syspath_prepend("")
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    assert code_of(caught) == "FLX-3117"
    assert "sys.path" in str(caught.value)
    (info,) = [info for info in registry.available(site) if info.name == "learned"]
    assert "sys.path" in info.refusal
    assert PACKAGE not in sys.modules


def test_a_sys_path_entry_above_the_plugin_directory_does_not_refuse(
    site: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_distribution(site)
    monkeypatch.syspath_prepend(str(tmp_path))
    assert _resolve(site).name == "learned"


@pytest.mark.parametrize("relation", ["same", "under", "holds"])
@pytest.mark.parametrize("source", ["site", "sysconfig"])
def test_a_plugin_directory_that_is_a_site_directory_is_refused(
    site: Path, monkeypatch: pytest.MonkeyPatch, relation: str, source: str
) -> None:
    make_distribution(site)
    (site / "inner").mkdir()
    named = {"same": site, "under": site.parent, "holds": site / "inner"}[relation]
    if source == "site":
        monkeypatch.setattr(registry.site, "getsitepackages", lambda: [str(named)])
    else:
        monkeypatch.setattr(
            registry.sysconfig,
            "get_paths",
            lambda: {"purelib": str(named), "platlib": str(named)},
        )
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    assert code_of(caught) == "FLX-3117"
    assert "site directory" in str(caught.value)
    (info,) = [info for info in registry.available(site) if info.name == "learned"]
    assert "site directory" in info.refusal
    assert PACKAGE not in sys.modules


# The directory is never on sys.path: a finder serves the plugin and its declared dependencies.


def test_load_installs_one_finder_after_the_engines_own_and_no_sys_path_entry(site: Path) -> None:
    make_distribution(site)
    resolved = _resolve(site)
    before = list(sys.meta_path)
    load_in_process(resolved)
    load_in_process(resolved)
    added = [finder for finder in sys.meta_path if finder not in before]
    assert len(added) == 1
    assert sys.meta_path[: len(before)] == before and sys.meta_path[-1] is added[0]
    assert sys.meta_path.index(machinery.PathFinder) < sys.meta_path.index(added[0])
    assert not hasattr(added[0], "find_distributions")
    assert str(site) not in sys.path and str(site.resolve()) not in sys.path


def test_the_directorys_metadata_never_reaches_importlib_metadata(site: Path) -> None:
    make_distribution(site)
    entry_points = site / "fxgen_plugin-1.0.dist-info" / "entry_points.txt"
    entry_points.write_text(
        entry_points.read_text(encoding="utf-8")
        + "[flux_engine.sinks]\nplugged = fxgenpkg.plugin:factory\n",
        encoding="utf-8",
    )
    load_in_process(_resolve(site))
    sinks = importlib.metadata.entry_points(group="flux_engine.sinks")
    assert "plugged" not in {point.name for point in sinks}
    assert "learned" not in {
        point.name for point in importlib.metadata.entry_points(group=registry.ENTRY_POINT_GROUP)
    }
    assert "fxgen-plugin" not in {
        registry.normalize_distribution(registry._distribution_name(dist))
        for dist in importlib.metadata.distributions()
    }


_USING_DEPENDENCY = (
    "import fxdeppkg\n\n\ndef factory(options):\n    return ('plugin', fxdeppkg.WHERE)\n"
)


def _plugin_with_dependency(site: Path, *, requirement: str = "fxdep") -> Path:
    make_distribution(site, requires=[requirement], plugin_source=_USING_DEPENDENCY)
    package = make_distribution(site, dist="fxdep", package="fxdeppkg", entry=None)
    (package / "__init__.py").write_text('WHERE = "directory"\n', encoding="utf-8")
    return package


def test_a_plugin_and_its_declared_dependencies_import_from_the_directory_and_nothing_else(
    site: Path,
) -> None:
    _plugin_with_dependency(site, requirement="fxdep[extra] (>=1) ; python_version >= '3.8'")
    make_distribution(site, dist="fxunrelated-dist", package="fxunrelated", entry=None)
    resolved = _resolve(site)
    assert {PACKAGE, "fxdeppkg"} <= resolved.import_names
    assert "fxunrelated" not in resolved.import_names
    assert load_in_process(resolved)({}) == ("plugin", "directory")
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("fxunrelated")


def test_the_dependencies_of_a_dependency_are_declared_too(site: Path) -> None:
    make_distribution(site, requires=["fxdep"])
    make_distribution(site, dist="fxdep", package="fxdeppkg", entry=None, requires=["fx_deep"])
    make_distribution(site, dist="Fx.Deep", package="fxdeeppkg", entry=None)
    assert {PACKAGE, "fxdeppkg", "fxdeeppkg"} <= _resolve(site).import_names


def test_a_dependency_the_environment_also_provides_is_served_by_the_environment(
    site: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _plugin_with_dependency(site)
    environment = tmp_path / "env"
    (environment / "fxdeppkg").mkdir(parents=True)
    (environment / "fxdeppkg" / "__init__.py").write_text('WHERE = "environment"\n')
    monkeypatch.syspath_prepend(str(environment))
    importlib.invalidate_caches()
    assert load_in_process(_resolve(site))({}) == ("plugin", "environment")


# While a plugin loads in the engine's process, what it and its dependencies may provide is
# limited: they may not stand in for a module the engine uses.


@pytest.mark.parametrize("top", ["json", "sys", "os", "importlib"])
def test_a_top_level_name_of_the_standard_library_is_refused(site: Path, top: str) -> None:
    make_distribution(site, package=top, extra_record=[])
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    assert code_of(caught) == "FLX-3117"
    assert repr(top) in str(caught.value)


def test_a_top_level_name_the_environment_can_import_is_refused(site: Path) -> None:
    make_distribution(site, package="yaml")
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    assert code_of(caught) == "FLX-3117"
    assert "'yaml'" in str(caught.value)


def test_a_top_level_name_of_an_installed_engine_dependency_is_refused(site: Path) -> None:
    make_distribution(site, package="numpy")
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    assert code_of(caught) == "FLX-3117"


def test_a_top_level_name_of_an_engine_dependency_that_is_not_installed_is_refused(
    site: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(registry, "_engine_requirement_names", lambda: frozenset({"fxgenpkg"}))
    make_distribution(site)
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    assert code_of(caught) == "FLX-3117"
    assert "dependency of the engine" in str(caught.value)


def test_a_distribution_named_like_an_engine_dependency_is_refused(
    site: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(registry, "_engine_requirement_names", lambda: frozenset({"fx-gen-plugin"}))
    make_distribution(site, dist="fx_gen-plugin")
    with pytest.raises(FluxError) as caught:
        _resolve(site, distribution="fx-gen-plugin")
    assert code_of(caught) == "FLX-3117"


def test_the_engines_requirements_include_the_extras_normalized() -> None:
    names = registry._engine_requirement_names()
    assert "numpy" in names and "pyarrow" in names
    assert all(name == registry.normalize_distribution(name) for name in names)


def test_a_dependency_with_a_standard_library_name_is_refused_but_an_unrelated_one_is_not(
    site: Path,
) -> None:
    make_distribution(site, dist="fxunrelated-dist", package="json", entry=None)
    make_distribution(site, requires=["fxdep"])
    assert _resolve(site).name == "learned"  # json is no part of the closure
    make_distribution(site, dist="fxdep", package="json", entry=None)
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    assert code_of(caught) == "FLX-3117"
    assert "needs fxdep 1.0" in str(caught.value) and "'json'" in str(caught.value)


@pytest.mark.parametrize("engine_names", [{"fxdeppkg"}, {"fxdep"}])
def test_a_dependency_that_stands_in_for_an_engine_dependency_is_refused(
    site: Path, monkeypatch: pytest.MonkeyPatch, engine_names: set[str]
) -> None:
    # as a dependency named pyarrow is, in an environment without the arrow extra
    monkeypatch.setattr(registry, "_engine_requirement_names", lambda: frozenset(engine_names))
    _plugin_with_dependency(site)
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    assert code_of(caught) == "FLX-3117"
    message = str(caught.value)
    assert "needs fxdep 1.0" in message and "dependency of the engine" in message
    assert "--no-deps" in message and "--only-binary :all:" in message


def test_a_dependency_that_provides_the_name_of_an_optional_dependency_is_refused(
    site: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _environment_lacks(monkeypatch, "openlineage")
    make_distribution(site, requires=["fxdep"])
    make_distribution(site, dist="fxdep", package="openlineage", entry=None)
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    assert code_of(caught) == "FLX-3117"
    assert "'openlineage'" in str(caught.value)


def test_a_dependency_that_provides_a_module_of_the_engine_itself_is_refused(site: Path) -> None:
    make_distribution(site, requires=["fxdep"])
    make_distribution(site, dist="fxdep", package="flux_engine_agentic", entry=None)
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    assert code_of(caught) == "FLX-3117"
    assert "needs fxdep 1.0" in str(caught.value) and "'flux_engine_agentic'" in str(caught.value)
    (info,) = [info for info in registry.available(site) if info.name == "learned"]
    assert info.refusal and info.refusal in str(caught.value)


@pytest.mark.parametrize(
    "module", ["fastavro", "pyabc", "adbc_driver_sqlite", "confluent_kafka", "deltalake"]
)
def test_a_dependency_that_provides_a_module_the_engine_imports_when_present_is_refused(
    site: Path, monkeypatch: pytest.MonkeyPatch, module: str
) -> None:
    _environment_lacks(monkeypatch, module)
    make_distribution(site, requires=["fxdep"])
    make_distribution(site, dist="fxdep", package=module, entry=None)
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    assert code_of(caught) == "FLX-3117"
    assert "needs fxdep 1.0" in str(caught.value) and repr(module) in str(caught.value)
    assert "--no-deps" in str(caught.value)


def test_the_modules_the_engine_imports_when_present_come_from_the_engines_own_tables() -> None:
    names = registry._engine_optional_names()
    assert {"fastavro", "pyabc", "flux_engine_agentic", "openlineage", "pyiceberg"} <= names
    assert {"adbc_driver_manager", "confluent_kafka", "duckdb"} <= names


def test_a_dependency_that_duplicates_a_module_of_the_environment_is_accepted(site: Path) -> None:
    make_distribution(site, requires=["fxdep"])
    make_distribution(site, dist="fxdep", package="yaml", entry=None)
    assert "yaml" in _resolve(site).import_names


def test_top_level_names_join_top_level_txt_and_the_record(site: Path) -> None:
    make_distribution(site, extra_record=["single.py", "ext.cpython-312-darwin.so"])
    (dist,) = list(importlib.metadata.distributions(path=[str(site)]))
    assert registry._top_level_names(dist) == ["ext", "fxgenpkg", "single"]
    (site / "fxgen_plugin-1.0.dist-info" / "top_level.txt").write_text("one\ntwo\n")
    assert registry._top_level_names(dist) == ["ext", "fxgenpkg", "one", "single", "two"]


def test_a_top_level_txt_does_not_hide_what_the_record_lists(site: Path) -> None:
    make_distribution(site, top_level="harmless\n", extra_record=["yaml/__init__.py"])
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    assert code_of(caught) == "FLX-3117"
    assert "'yaml'" in str(caught.value)


def test_the_bin_directory_of_console_scripts_is_not_a_top_level_name(site: Path) -> None:
    make_distribution(site, extra_record=["../../bin/fxgen", "bin/other"])
    (dist,) = list(importlib.metadata.distributions(path=[str(site)]))
    assert "bin" not in registry._top_level_names(dist)
    make_distribution(site, extra_record=["bin/__init__.py"])
    assert "bin" in registry._top_level_names(dist)


def test_a_directory_beside_a_package_that_is_no_module_name_is_not_a_top_level_name(
    site: Path,
) -> None:
    # the shared-library directory of a manylinux or delvewheel wheel
    make_distribution(site, requires=["numpy"])
    make_distribution(
        site, dist="numpy", package="numpy", entry=None, extra_record=["numpy.libs/libx.so"]
    )
    resolved = _resolve(site)
    assert "numpy" in resolved.import_names
    assert not any(name.endswith(".libs") for name in resolved.import_names)
    (dist,) = [d for d in importlib.metadata.distributions(path=[str(site)]) if d.name == "numpy"]
    assert registry._top_level_names(dist) == ["numpy"]


# ---------------------------------------------------------------------------
# available() agrees with resolve(); metadata that cannot be read refuses and never crashes
# ---------------------------------------------------------------------------


def test_a_clean_plugin_beside_a_distribution_that_lists_a_pth_file_is_listed_as_refused(
    site: Path,
) -> None:
    make_distribution(site)
    make_distribution(
        site, dist="fxgen-other", entry="other", package="fxotherpkg", extra_record=["dep.pth"]
    )
    listed = {
        info.name: info for info in registry.available(site) if info.name in ("learned", "other")
    }
    assert set(listed) == {"learned", "other"}
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    for info in listed.values():
        assert ".pth" in info.refusal and "fxgen-other" in info.refusal
        assert info.refusal in str(caught.value)


def test_available_gives_the_reason_resolve_gives_for_a_shadowed_plugin(
    site: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_distribution(site)
    _plant_in_cwd(tmp_path, monkeypatch)
    (info,) = [info for info in registry.available(site) if info.name == "learned"]
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    assert info.refusal and info.refusal in str(caught.value)
    assert not hasattr(builtins, "FX_PLANTED")


def _namespace_package(site: Path) -> None:
    make_distribution(site)
    (site / PACKAGE / "__init__.py").unlink()


def _unlisted_module(site: Path) -> None:
    make_distribution(site, record_skips=[f"{PACKAGE}/__init__.py"])


def _two_entry_points_of_one_name(site: Path) -> None:
    make_distribution(site)
    make_distribution(site, dist="fxgen-rival", version="3.1", package="fxrivalpkg")


@pytest.mark.parametrize(
    ("build", "code", "reason"),
    [
        (_namespace_package, "FLX-3117", "no single file to check"),
        (_unlisted_module, "FLX-3117", "is not listed in its RECORD"),
        (_two_entry_points_of_one_name, "FLX-3115", "2 generator entry points"),
    ],
)
def test_available_marks_what_resolve_refuses_about_the_plugins_files_and_name(
    site: Path, build: Callable[[Path], None], code: str, reason: str
) -> None:
    build(site)
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    assert code_of(caught) == code and reason in str(caught.value)
    listed = [info for info in registry.available(site) if info.name == "learned"]
    assert listed and all(info.refusal and info.refusal in str(caught.value) for info in listed)


def test_a_record_that_lists_a_path_with_a_nul_byte_is_refused(site: Path) -> None:
    make_distribution(site, extra_record=["x\x00.txt"])
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    assert code_of(caught) == "FLX-3117"
    assert "RECORD" in str(caught.value)
    (info,) = [info for info in registry.available(site) if info.name == "learned"]
    assert info.refusal


_BAD_ENTRY_LINES = [
    "learned = fxgenpkg:fac\x00tory",
    "learned = fxgen pkg:factory",
    "learned = fxgenpkg.:factory",
    "learned = 1pkg:factory",
    "learned = fxgen\u00b2pkg:factory",
    "learned = fxgenpkg:fac\u00b2tory",
    "learned",
]


def _write_entry_points(info: Path, line: str) -> None:
    (info / "entry_points.txt").write_text(f"[{registry.ENTRY_POINT_GROUP}]\n{line}\n")


@pytest.mark.parametrize("line", _BAD_ENTRY_LINES)
def test_an_entry_point_value_that_is_not_a_module_path_is_refused_and_does_not_crash(
    site: Path, line: str
) -> None:
    make_distribution(site)
    _write_entry_points(site / "fxgen_plugin-1.0.dist-info", line)
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    assert code_of(caught) == "FLX-3117"
    assert "entry_points.txt" in str(caught.value) and "cannot be read" in str(caught.value)
    infos = [info for info in registry.available(site) if info.refusal]
    assert infos and all("entry_points.txt" in info.refusal for info in infos)
    assert PACKAGE not in sys.modules


@pytest.mark.parametrize(
    "line",
    [
        "learned = fxgenpkg.plugin : factory",
        "learned = fxgenpkg.plugin:factory [extra]",
        "learned = fxgenpkg.plugin:factory",
    ],
)
def test_an_entry_point_value_importlib_reads_is_read_alike(site: Path, line: str) -> None:
    make_distribution(site)
    _write_entry_points(site / "fxgen_plugin-1.0.dist-info", line)
    assert _resolve(site).name == "learned"
    assert [info.refusal for info in registry.available(site) if info.name == "learned"] == [""]


@pytest.mark.parametrize("line", _BAD_ENTRY_LINES)
def test_a_broken_distribution_of_the_environment_does_not_stop_a_good_plugin(
    site: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, line: str
) -> None:
    make_distribution(site)
    environment = tmp_path / "broken-environment"
    environment.mkdir()
    make_distribution(environment, dist="fxgen-broken", package="fxenvpkg")
    _write_entry_points(environment / "fxgen_broken-1.0.dist-info", line)
    monkeypatch.syspath_prepend(str(environment))
    importlib.invalidate_caches()
    assert _resolve(site).name == "learned"
    assert [info.name for info in registry.available(site) if not info.refusal] == ["learned"]


@pytest.mark.parametrize("filename", ["RECORD", "entry_points.txt", "METADATA", "top_level.txt"])
def test_a_distribution_file_that_is_not_text_is_refused_and_does_not_crash(
    site: Path, filename: str
) -> None:
    make_distribution(site, top_level="fxgenpkg\n")
    (site / "fxgen_plugin-1.0.dist-info" / filename).write_bytes(b"\xff\xfe\x00bad\n")
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    assert code_of(caught) == "FLX-3117"
    assert "cannot be read" in str(caught.value)
    infos = [info for info in registry.available(site) if info.refusal]
    assert infos and all("cannot be read" in info.refusal for info in infos)
    assert PACKAGE not in sys.modules


def test_a_dependency_whose_metadata_cannot_be_read_is_refused_naming_it(site: Path) -> None:
    make_distribution(site, requires=["fxdep"])
    make_distribution(site, dist="fxdep", package="fxdeppkg", entry=None)
    (site / "fxdep-1.0.dist-info" / "top_level.txt").write_bytes(b"\xff\xfe")
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    assert code_of(caught) == "FLX-3117"
    assert "needs fxdep 1.0" in str(caught.value) and "cannot be read" in str(caught.value)


# ---------------------------------------------------------------------------
# What a refusal quotes is text from a bundle or an environment: it never prints raw
# ---------------------------------------------------------------------------

_HOSTILE = "x\x1b[2J\nFLX-0000: forged\u202e"


def _assert_inert(message: str) -> None:
    assert "\x1b" not in message
    assert "\u202e" not in message
    assert "\n" not in message


def test_a_pin_with_control_characters_is_quoted_not_printed(site: Path) -> None:
    make_distribution(site)
    for distribution, version in ((_HOSTILE, "1.0"), (DIST, _HOSTILE), (_HOSTILE, _HOSTILE)):
        with pytest.raises(FluxError) as caught:
            _resolve(site, distribution=distribution, version=version)
        assert code_of(caught) == "FLX-3116"
        _assert_inert(str(caught.value))
        assert "forged" in str(caught.value)


def test_an_installed_name_and_version_with_control_characters_are_quoted(site: Path) -> None:
    make_distribution(site, dist="fxgen-plugin\x1b[2J", version="1.0")
    make_distribution(site, dist="fxgen-rival\u202e", version="3.1", package="fxrivalpkg")
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    assert code_of(caught) == "FLX-3115"
    _assert_inert(str(caught.value))


def test_the_known_names_of_the_environment_are_quoted(site: Path) -> None:
    make_distribution(site, entry="odd\x1b[2J")
    with pytest.raises(FluxError) as caught:
        _resolve(site, name="missing")
    assert code_of(caught) == "FLX-3114"
    _assert_inert(str(caught.value))


def test_a_plugin_directory_with_control_characters_is_quoted(tmp_path: Path) -> None:
    hostile = tmp_path / "e\x1b[2Jlsewhere\u202e"
    hostile.mkdir()
    make_distribution(hostile, extra_record=["x.pth"])
    with pytest.raises(FluxError) as caught:
        _resolve(hostile)
    assert code_of(caught) == "FLX-3117"
    _assert_inert(str(caught.value))


def test_a_record_path_with_control_characters_is_quoted(site: Path) -> None:
    make_distribution(site, extra_record=["a\x1b[2J\u202e.pth"])
    with pytest.raises(FluxError) as caught:
        _resolve(site)
    _assert_inert(str(caught.value))


# ---------------------------------------------------------------------------
# load(): what loads is what was checked
# ---------------------------------------------------------------------------


def test_load_returns_the_entry_point_object(site: Path) -> None:
    make_distribution(site)
    resolved = _resolve(site)
    factory = load_in_process(resolved)
    assert factory({"a": "1"}) == ("plugin", {"a": "1"})


def test_a_module_of_the_environment_with_the_plugins_name_is_refused_at_load(
    site: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_distribution(site)
    resolved = _resolve(site)
    swapped = tmp_path / "swapped"
    make_distribution(swapped, dist="fxgen-swap", entry="swapped")
    monkeypatch.syspath_prepend(str(swapped))
    with pytest.raises(FluxError) as caught:
        load_in_process(resolved)
    assert code_of(caught) == "FLX-3118"
    assert str(swapped.resolve()) in str(caught.value)


def test_a_module_swapped_in_sys_modules_after_resolve_is_refused(
    site: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_distribution(site)
    resolved = _resolve(site)
    fake_file = tmp_path / "fake" / "plugin.py"
    fake_file.parent.mkdir()
    fake_file.write_text("", encoding="utf-8")
    fake = types.ModuleType(f"{PACKAGE}.plugin")
    fake.__file__ = str(fake_file)
    fake.factory = lambda options: ("fake", options)  # type: ignore[attr-defined]
    fake.factory.__module__ = f"{PACKAGE}.plugin"
    monkeypatch.setitem(sys.modules, f"{PACKAGE}.plugin", fake)
    with pytest.raises(FluxError) as caught:
        load_in_process(resolved)
    assert code_of(caught) == "FLX-3118"


def test_a_file_dropped_from_record_after_resolve_is_refused(site: Path) -> None:
    make_distribution(site)
    resolved = _resolve(site)
    plugin = (site / PACKAGE / "plugin.py").resolve()
    trimmed = registry.ResolvedGenerator(
        name=resolved.name,
        value=resolved.value,
        distribution=resolved.distribution,
        version=resolved.version,
        install_root=resolved.install_root,
        package_root=resolved.package_root,
        record=resolved.record - {plugin},
        import_names=resolved.import_names,
        entry_point=resolved.entry_point,
    )
    with pytest.raises(FluxError) as caught:
        load_in_process(trimmed)
    assert code_of(caught) == "FLX-3118"
    assert "RECORD" in str(caught.value)


def test_an_entry_point_that_cannot_be_imported_is_refused(site: Path) -> None:
    make_distribution(site, value=f"{PACKAGE}.plugin:missing")
    resolved = _resolve(site)
    with pytest.raises(FluxError) as caught:
        load_in_process(resolved)
    assert code_of(caught) == "FLX-3124"
    assert "AttributeError" in str(caught.value)
