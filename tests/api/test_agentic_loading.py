# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``load_agentic_distribution``: the core imports ``flux_engine_agentic`` only from where it was installed.

Each case builds a site directory of its own with a ``flux_engine_agentic`` module and a
``.dist-info`` for it, makes the environment name that directory its ``purelib``, and puts it
on ``sys.path``. The module writes a marker file when it is imported, so a test can say that a
refused copy was never imported, and not only that the refusal was raised.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import importlib.util
import json
import sys
import sysconfig
from pathlib import Path
from typing import Callable, Iterator, Optional

import pytest

from flux_engine.api.agentic import (
    AGENTIC_DISTRIBUTION,
    FLX_4105,
    INSTALL_STEP,
    agentic_mode_available,
    load_agentic_distribution,
)
from flux_engine.core.errors import FluxError

pytestmark = pytest.mark.unit

MODULE = "flux_engine_agentic"

SOURCE = (
    "import os\n"
    "from pathlib import Path\n"
    "Path(os.environ['FLUX_AGENTIC_TEST_MARKER']).write_text('imported')\n"
    "WHERE = __file__\n"
)


def write_module(directory: Path) -> Path:
    package = directory / MODULE
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(SOURCE, encoding="utf-8")
    return package / "__init__.py"


def write_dist_info(
    directory: Path,
    *,
    record: Optional[str] = None,
    editable: bool = False,
    entry_points: Optional[str] = None,
) -> Path:
    info = directory / "flux_engine_agentic-0.14.0.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: {AGENTIC_DISTRIBUTION}\nVersion: 0.14.0\n", encoding="utf-8"
    )
    listed = f"{MODULE}/__init__.py,," if record is None else record
    (info / "RECORD").write_text(listed + "\n", encoding="utf-8")
    if entry_points is not None:
        (info / "entry_points.txt").write_text(entry_points, encoding="utf-8")
    if editable:
        (info / "direct_url.json").write_text(
            json.dumps({"url": "file:///x", "dir_info": {"editable": True}}), encoding="utf-8"
        )
    else:
        (info / "direct_url.json").write_text(
            json.dumps({"url": "file:///x", "dir_info": {}}), encoding="utf-8"
        )
    return info


@pytest.fixture
def environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., Path]]:
    """Make *a site* the environment's install directory and put it first on ``sys.path``."""
    marker = tmp_path / "marker"
    monkeypatch.setenv("FLUX_AGENTIC_TEST_MARKER", str(marker))
    saved = {
        name: sys.modules.pop(name) for name in list(sys.modules) if name.split(".")[0] == MODULE
    }

    def prepare(*, path_first: Optional[Path] = None, purelib: Optional[Path] = None) -> Path:
        site = tmp_path / "site"
        site.mkdir(exist_ok=True)
        install = purelib if purelib is not None else site
        monkeypatch.setattr(
            sysconfig,
            "get_paths",
            lambda *args, **kwargs: {"purelib": str(install), "platlib": str(install)},
        )
        first = [str(path_first)] if path_first is not None else []
        monkeypatch.setattr(sys, "path", [*first, str(site), *sys.path])
        importlib.invalidate_caches()
        return site

    yield prepare
    for name in [name for name in sys.modules if name.split(".")[0] == MODULE]:
        del sys.modules[name]
    sys.modules.update(saved)
    importlib.invalidate_caches()


def marker_of(tmp_path: Path) -> Path:
    return tmp_path / "marker"


def refused(why: str) -> FluxError:
    with pytest.raises(FluxError) as caught:
        load_agentic_distribution()
    error = caught.value
    assert error.code is FLX_4105
    assert why in str(error)
    assert INSTALL_STEP in str(error)
    assert "not published yet" in str(error)
    return error


def test_a_module_installed_where_the_environment_keeps_its_packages_is_imported(
    environment: Callable[..., Path], tmp_path: Path
) -> None:
    site = environment()
    file = write_module(site)
    write_dist_info(site)
    module = load_agentic_distribution()
    assert module.__name__ == MODULE
    assert Path(module.WHERE).resolve() == file.resolve()
    assert marker_of(tmp_path).read_text() == "imported"


def test_a_distribution_that_is_not_installed_is_refused_with_the_install_step(
    environment: Callable[..., Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    environment()

    def missing(name: str) -> object:
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "distribution", missing)
    refused("is not installed")
    assert not marker_of(tmp_path).exists()
    assert MODULE not in sys.modules


def test_an_editable_install_is_refused_and_nothing_is_imported(
    environment: Callable[..., Path], tmp_path: Path
) -> None:
    site = environment()
    write_module(site)
    write_dist_info(site, editable=True)
    refused("editable")
    assert not marker_of(tmp_path).exists()
    assert MODULE not in sys.modules


def test_a_module_file_that_the_record_does_not_list_is_refused(
    environment: Callable[..., Path], tmp_path: Path
) -> None:
    site = environment()
    write_module(site)
    write_dist_info(site, record="something_else.py,,")
    refused("not listed in the RECORD")
    assert not marker_of(tmp_path).exists()
    assert MODULE not in sys.modules


def test_a_module_outside_the_installation_directories_is_refused(
    environment: Callable[..., Path], tmp_path: Path
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    site = environment(purelib=elsewhere)
    write_module(site)
    write_dist_info(site)
    refused("outside this environment's installation directories")
    assert not marker_of(tmp_path).exists()
    assert MODULE not in sys.modules


def test_a_directory_of_that_name_that_comes_first_on_the_path_is_refused_and_never_imported(
    environment: Callable[..., Path], tmp_path: Path
) -> None:
    planted = tmp_path / "current-directory"
    planted.mkdir()
    write_module(planted)
    site = environment(path_first=planted)
    write_module(site)
    write_dist_info(site)
    refused("outside this environment's installation directories")
    assert not marker_of(tmp_path).exists()
    assert MODULE not in sys.modules


def test_a_dist_info_planted_beside_the_current_directory_is_refused(
    environment: Callable[..., Path], tmp_path: Path
) -> None:
    planted = tmp_path / "current-directory"
    planted.mkdir()
    write_dist_info(planted)
    site = environment(path_first=planted)
    write_module(site)
    refused("metadata")
    assert not marker_of(tmp_path).exists()
    assert MODULE not in sys.modules


def test_a_module_that_cannot_be_found_is_refused(
    environment: Callable[..., Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    site = environment()
    write_dist_info(site)
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    refused("no file to check")
    assert not marker_of(tmp_path).exists()


def test_the_refusal_is_catalogued_and_explains_itself() -> None:
    assert FLX_4105.code == "FLX-4105"
    assert "flux-engine-agentic" in FLX_4105.title
    assert "RECORD" in FLX_4105.explanation
    assert INSTALL_STEP == "pip install ./packages/flux-engine-agentic"
    assert "is not published" in FLX_4105.explanation
    assert "planned and in no release" in FLX_4105.explanation
    assert "pip install flux-engine-agentic" not in FLX_4105.explanation


def test_the_module_that_is_run_is_the_one_checked_even_if_a_copy_appears_after_the_check(
    environment: Callable[..., Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    site = environment()
    file = write_module(site)
    write_dist_info(site)
    planted = tmp_path / "appears-later"
    planted.mkdir()
    write_module(planted)
    real_find_spec = importlib.util.find_spec

    def find_then_plant(name: str, package: Optional[str] = None):  # type: ignore[no-untyped-def]
        # The check sees the installed copy; right after it, a copy of the same name comes
        # first on the path, where a second lookup of the name would find it.
        spec = real_find_spec(name, package)
        if name == MODULE and str(planted) not in sys.path:
            monkeypatch.setattr(sys, "path", [str(planted), *sys.path])
            importlib.invalidate_caches()
        return spec

    monkeypatch.setattr(importlib.util, "find_spec", find_then_plant)
    module = load_agentic_distribution()
    assert Path(module.WHERE).resolve() == file.resolve()
    assert sys.modules[MODULE] is module
    assert load_agentic_distribution() is module


def test_a_record_that_cannot_be_read_is_a_refusal_and_not_a_traceback(
    environment: Callable[..., Path], tmp_path: Path
) -> None:
    site = environment()
    write_module(site)
    info = write_dist_info(site)
    (info / "RECORD").write_bytes(b"\xff\xfe not text\n")
    refused("RECORD")
    assert not marker_of(tmp_path).exists()
    assert MODULE not in sys.modules


SKILL_RUNNER = "[flux_engine.agentic]\nskill-runner = flux_engine_agentic.runner:factory\n"


def test_the_mode_is_available_only_when_the_installed_distribution_declares_a_skill_runner(
    environment: Callable[..., Path], tmp_path: Path
) -> None:
    site = environment()
    write_module(site)
    write_dist_info(site, entry_points=SKILL_RUNNER)
    assert agentic_mode_available() is True
    # Answering did not import the module, or the runner it names.
    assert not marker_of(tmp_path).exists()
    assert MODULE not in sys.modules


@pytest.mark.parametrize(
    "entry_points",
    [
        None,
        "[flux_engine.agentic]\nother = flux_engine_agentic.runner:factory\n",
        "[flux_engine.other]\nskill-runner = flux_engine_agentic.runner:factory\n",
    ],
)
def test_an_installed_distribution_that_declares_no_skill_runner_does_not_provide_the_mode(
    environment: Callable[..., Path], entry_points: Optional[str]
) -> None:
    site = environment()
    write_module(site)
    write_dist_info(site, entry_points=entry_points)
    assert agentic_mode_available() is False


def test_the_mode_is_not_available_from_a_refused_copy_even_with_a_skill_runner(
    environment: Callable[..., Path], tmp_path: Path
) -> None:
    planted = tmp_path / "current-directory"
    planted.mkdir()
    write_module(planted)
    site = environment(path_first=planted)
    write_module(site)
    write_dist_info(site, entry_points=SKILL_RUNNER)
    assert agentic_mode_available() is False
    assert not marker_of(tmp_path).exists()


def test_the_extension_check_the_fidelity_gate_uses_follows_the_mode_and_not_the_module(
    environment: Callable[..., Path],
) -> None:
    from flux_engine.governance.skills import agentic_extension_available

    site = environment()
    write_module(site)
    write_dist_info(site)
    assert agentic_extension_available() is False
    # A named module is still looked up as before.
    assert agentic_extension_available(module_name="flux_engine.core") is True
    (site / "flux_engine_agentic-0.14.0.dist-info" / "entry_points.txt").write_text(
        SKILL_RUNNER, encoding="utf-8"
    )
    importlib.invalidate_caches()
    assert agentic_extension_available() is True
