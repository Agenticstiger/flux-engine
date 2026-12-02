# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A module of the extension's name does not turn ``fidelity: agentic`` on.

``fidelity: agentic`` is accepted only when the model-assisted mode can run it. A directory
named ``flux_engine_agentic`` on ``PYTHONPATH`` or the current directory, and the installed
distribution while it declares no skill runner, used to be enough: the bundle then ran
deterministically under a declaration that said otherwise, and ``fluxsim describe`` reported the
capability. The tests that need the distribution installed skip where it is not, and fail
rather than skip under ``FLUX_AGENTIC_INSTALLED=1``, as in ``test_models_command.py``.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from importlib import metadata
from pathlib import Path
from typing import Dict, Optional, Sequence

import pytest

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE = REPO_ROOT / "tests" / "fixtures" / "temporal"


def _installed() -> bool:
    try:
        metadata.distribution("flux-engine-agentic")
    except metadata.PackageNotFoundError:
        return False
    return True


@pytest.fixture
def distribution_installed() -> None:
    if _installed():
        return
    if os.environ.get("FLUX_AGENTIC_INSTALLED") == "1":
        pytest.fail("FLUX_AGENTIC_INSTALLED=1, and flux-engine-agentic is not installed")
    pytest.skip("flux-engine-agentic is not installed here")


def run(
    args: Sequence[str], *, cwd: Path, pythonpath: Optional[Path] = None
) -> subprocess.CompletedProcess[str]:
    environment: Dict[str, str] = {
        name: value
        for name, value in os.environ.items()
        if name not in ("PYTHONSAFEPATH", "PYTHONPATH")
    }
    if pythonpath is not None:
        environment["PYTHONPATH"] = str(pythonpath)
    return subprocess.run(
        [sys.executable, "-m", "flux_engine.cli", *args],
        cwd=cwd,
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
    )


def agentic_bundle(tmp_path: Path) -> Path:
    """A small bundle whose Simulation declares ``fidelity: agentic``."""
    bundle = tmp_path / "bundle"
    shutil.copytree(FIXTURE, bundle, ignore=shutil.ignore_patterns("bundle.py", "__pycache__"))
    simulation = bundle / "simulation.flux.yml"
    text = simulation.read_text(encoding="utf-8")
    assert "\n  fidelity: deterministic\n" in text
    simulation.write_text(
        text.replace("\n  fidelity: deterministic\n", "\n  fidelity: agentic\n", 1),
        encoding="utf-8",
    )
    return bundle


def planted(tmp_path: Path) -> Path:
    """A directory holding an empty package of the extension's name."""
    root = tmp_path / "planted"
    (root / "flux_engine_agentic").mkdir(parents=True)
    (root / "flux_engine_agentic" / "__init__.py").write_text("", encoding="utf-8")
    return root


def capability(tmp_path: Path, *, pythonpath: Optional[Path] = None) -> object:
    result = run(["describe", "--self", "--json"], cwd=tmp_path, pythonpath=pythonpath)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)["artifacts"]["capabilities"]["agentic"]


def test_an_empty_package_of_that_name_on_the_path_does_not_let_agentic_fidelity_pass(
    tmp_path: Path,
) -> None:
    bundle = agentic_bundle(tmp_path)
    result = run(["validate", str(bundle)], cwd=tmp_path, pythonpath=planted(tmp_path))
    assert result.returncode == 1, result.stdout
    assert "FLX-4101" in result.stderr


def test_an_empty_package_of_that_name_on_the_path_does_not_make_describe_report_agentic(
    tmp_path: Path,
) -> None:
    assert capability(tmp_path, pythonpath=planted(tmp_path)) is False


def test_an_empty_package_of_that_name_in_the_current_directory_does_not_let_agentic_pass(
    tmp_path: Path,
) -> None:
    bundle = agentic_bundle(tmp_path)
    here = tmp_path / "here"
    here.mkdir()
    shutil.copytree(planted(tmp_path) / "flux_engine_agentic", here / "flux_engine_agentic")
    result = run(["validate", str(bundle)], cwd=here)
    assert result.returncode == 1, result.stdout
    assert "FLX-4101" in result.stderr
    assert capability(here) is False


def test_the_installed_distribution_does_not_let_agentic_pass_while_it_provides_no_mode(
    tmp_path: Path, distribution_installed: None
) -> None:
    bundle = agentic_bundle(tmp_path)
    result = run(["validate", str(bundle)], cwd=tmp_path)
    assert result.returncode == 1, result.stdout
    assert "FLX-4101" in result.stderr
    assert "does not provide the mode yet" in result.stderr


def test_the_installed_distribution_does_not_make_describe_report_agentic(
    tmp_path: Path, distribution_installed: None
) -> None:
    assert capability(tmp_path) is False
