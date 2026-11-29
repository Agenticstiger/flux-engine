# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The generator registry: listing without importing, resolving one entry point, loading it."""

from __future__ import annotations

import importlib
import importlib.metadata
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.generators import registry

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
    registry.load(_resolve(site))
    assert str(site.resolve()) in sys.path
    assert _resolve(site).name == "learned"


def test_a_package_in_the_current_directory_that_shadows_the_plugin_is_refused(
    site: Path, tmp_path: Path
) -> None:
    make_distribution(site)
    cwd = tmp_path / "cwd"
    (cwd / PACKAGE).mkdir(parents=True)
    make_distribution(cwd, dist="fxgen-stray", entry="stray")
    # the plugin directory itself is under the current directory: its module is under a bar
    with pytest.raises(FluxError) as caught:
        _resolve(site, forbidden_roots=[site / PACKAGE])
    assert code_of(caught) == "FLX-3117"
    assert "a directory of this run" in str(caught.value)


def test_a_forbidden_root_that_holds_the_plugin_directory_does_not_refuse(
    site: Path, tmp_path: Path
) -> None:
    """A plugin directory inside the project is the usual layout, and must work."""
    make_distribution(site)
    resolved = _resolve(site, forbidden_roots=[tmp_path, site])
    assert resolved.editable is False


# The interim rule while a plugin loads in the engine's process: the plugin directory is on
# sys.path then, so it may not provide a name the engine uses.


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
        _resolve(site)
    assert code_of(caught) == "FLX-3117"


def test_the_engines_requirements_include_the_extras_normalized() -> None:
    names = registry._engine_requirement_names()
    assert "numpy" in names and "pyarrow" in names
    assert all(name == registry.normalize_distribution(name) for name in names)


def test_top_level_names_come_from_top_level_txt_else_from_the_record(site: Path) -> None:
    make_distribution(site, extra_record=["single.py", "ext.cpython-312-darwin.so"])
    (dist,) = list(importlib.metadata.distributions(path=[str(site)]))
    assert registry._top_level_names(dist) == ["ext", "fxgenpkg", "single"]
    (site / "fxgen_plugin-1.0.dist-info" / "top_level.txt").write_text("one\ntwo\n")
    assert registry._top_level_names(dist) == ["one", "two"]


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
    factory = registry.load(resolved)
    assert factory({"a": "1"}) == ("plugin", {"a": "1"})


def test_load_puts_the_plugin_directory_last_on_sys_path_once(site: Path) -> None:
    make_distribution(site)
    resolved = _resolve(site)
    assert str(site) not in sys.path and str(site.resolve()) not in sys.path
    registry.load(resolved)
    registry.load(resolved)
    assert sys.path[-1] == str(site.resolve())
    assert sys.path.count(str(site.resolve())) == 1


def test_a_module_of_the_environment_with_the_plugins_name_is_refused_at_load(
    site: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_distribution(site)
    resolved = _resolve(site)
    swapped = tmp_path / "swapped"
    make_distribution(swapped, dist="fxgen-swap", entry="swapped")
    monkeypatch.syspath_prepend(str(swapped))
    with pytest.raises(FluxError) as caught:
        registry.load(resolved)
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
        registry.load(resolved)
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
        entry_point=resolved.entry_point,
    )
    with pytest.raises(FluxError) as caught:
        registry.load(trimmed)
    assert code_of(caught) == "FLX-3118"
    assert "RECORD" in str(caught.value)


def test_an_entry_point_that_cannot_be_imported_is_refused(site: Path) -> None:
    make_distribution(site, value=f"{PACKAGE}.plugin:missing")
    resolved = _resolve(site)
    with pytest.raises(FluxError) as caught:
        registry.load(resolved)
    assert code_of(caught) == "FLX-3124"
    assert "AttributeError" in str(caught.value)
