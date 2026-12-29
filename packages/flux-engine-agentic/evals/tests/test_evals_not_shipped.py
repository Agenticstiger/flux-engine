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
    packed = str(document["tool"]["setuptools"].get("package-data", {}))
    assert "flux_agentic_evals" not in packed and "flux_agentic_probes" not in packed
    assert "flux_agentic_questions" not in packed


def test_nothing_adds_the_evals_to_a_source_archive_or_a_dependency_list() -> None:
    document = tomllib.loads((PACKAGE / "pyproject.toml").read_text(encoding="utf-8"))
    assert not (PACKAGE / "MANIFEST.in").exists()
    assert "inspect" not in " ".join(document["project"]["dependencies"]).lower()
    assert "garak" not in " ".join(document["project"]["dependencies"]).lower()
    for tool in ("inspect-ai", "garak"):
        assert tool not in str(document["project"].get("optional-dependencies", {}))
        assert tool not in str(document.get("dependency-groups", {}))


def test_no_dependency_list_or_lock_of_the_engine_names_the_probes_tool() -> None:
    for name in ("pyproject.toml", "uv.lock"):
        assert "garak" not in (PACKAGE.parents[1] / name).read_text(encoding="utf-8").lower(), name


def test_the_engine_and_the_package_import_nothing_from_the_evals() -> None:
    root = PACKAGE.parents[1]
    for folder in (PACKAGE / "src", root / "flux_engine"):
        for path in folder.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            names = ("flux_agentic_evals", "flux_agentic_probes", "flux_agentic_questions")
            for name in (*names, "inspect_ai", "garak"):
                assert name not in text, (path, name)
