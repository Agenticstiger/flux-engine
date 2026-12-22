# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The evals are a folder beside the package's source, and no distribution file names them."""

from __future__ import annotations

import tomllib
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[2]


def test_the_distribution_takes_only_the_source_folders_package() -> None:
    document = tomllib.loads((PACKAGE / "pyproject.toml").read_text(encoding="utf-8"))
    find = document["tool"]["setuptools"]["packages"]["find"]
    assert find["where"] == ["src"]
    assert find["include"] == ["flux_engine_agentic*"]
    assert "flux_agentic_evals" not in str(document["tool"]["setuptools"].get("package-data", {}))


def test_nothing_adds_the_evals_to_a_source_archive_or_a_dependency_list() -> None:
    document = tomllib.loads((PACKAGE / "pyproject.toml").read_text(encoding="utf-8"))
    assert not (PACKAGE / "MANIFEST.in").exists()
    assert "inspect" not in " ".join(document["project"]["dependencies"]).lower()
    assert "inspect-ai" not in str(document["project"].get("optional-dependencies", {}))
    assert "inspect-ai" not in str(document.get("dependency-groups", {}))


def test_the_engine_and_the_package_import_nothing_from_the_evals() -> None:
    root = PACKAGE.parents[1]
    for folder in (PACKAGE / "src", root / "flux_engine"):
        for path in folder.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            assert "flux_agentic_evals" not in text, path
            assert "inspect_ai" not in text, path
