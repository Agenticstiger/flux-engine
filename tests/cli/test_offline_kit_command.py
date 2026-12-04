# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim offline-kit``: a hidden name in the core, with its work in the agentic distribution."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import List

import pytest

from flux_engine.cli import build_parser
from flux_engine.cli._parser import _children

pytestmark = pytest.mark.integration

INSTALL_STEP = "pip install ./packages/flux-engine-agentic"


def test_offline_kit_is_a_command_with_build_and_verify() -> None:
    kit = _children(build_parser())["offline-kit"]
    assert sorted(_children(kit)) == ["build", "verify"]


def test_build_parses_what_it_is_given() -> None:
    args = build_parser().parse_args(
        [
            "offline-kit",
            "build",
            "out",
            "--requirements",
            "r.txt",
            "--python-version",
            "3.12",
            "--platform",
            "manylinux2014_x86_64",
            "--lock",
            "k/lock.json",
            "--find-links",
            "w",
        ]
    )
    assert args.command == "offline-kit"
    assert args.offline_kit_command == "build"
    assert (args.out, args.requirements, args.python_version) == ("out", "r.txt", "3.12")
    assert (args.platform, args.lock, args.find_links) == (
        "manylinux2014_x86_64",
        "k/lock.json",
        "w",
    )
    assert args.stage_name == "offline-kit-build"
    bare = build_parser().parse_args(
        [
            "offline-kit",
            "build",
            "o",
            "--requirements",
            "r",
            "--python-version",
            "3.12",
            "--platform",
            "any",
        ]
    )
    assert bare.lock is None and bare.find_links is None


@pytest.mark.parametrize("missing", ["--requirements", "--python-version", "--platform"])
def test_build_needs_its_requirements_and_the_target(missing: str) -> None:
    given = {"--requirements": "r", "--python-version": "3.12", "--platform": "any"}
    del given[missing]
    argv = ["offline-kit", "build", "o", *[x for pair in given.items() for x in pair]]
    with pytest.raises(SystemExit) as raised:
        build_parser().parse_args(argv)
    assert raised.value.code == 2


def test_verify_takes_a_kit() -> None:
    args = build_parser().parse_args(["offline-kit", "verify", "k"])
    assert args.offline_kit_command == "verify" and args.kit == "k"
    assert args.stage_name == "offline-kit-verify"


def test_the_help_says_it_is_planned_in_no_release_and_needs_an_unpublished_distribution() -> None:
    kit = _children(build_parser())["offline-kit"]
    pages: List[str] = [kit.format_help(), *(c.format_help() for c in _children(kit).values())]
    for page in pages:
        text = " ".join(page.split())
        assert "Planned, and in no release" in text
        assert "is not published" in text
        assert INSTALL_STEP in text


def test_the_top_level_help_does_not_list_the_planned_command() -> None:
    text = build_parser().format_help()
    assert not any(line.split()[:1] == ["offline-kit"] for line in text.splitlines())


def test_help_imports_nothing_of_the_distribution() -> None:
    script = (
        "import sys\n"
        "from flux_engine.cli import main\n"
        "try:\n    main(['offline-kit', '--help'])\n"
        "except SystemExit:\n    pass\n"
        "print(sorted(n for n in sys.modules if n.split('.')[0] == 'flux_engine_agentic'))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=120
    )
    assert result.stdout.strip().splitlines()[-1] == "[]", result.stderr


def test_json_is_refused_as_text_only_once_the_distribution_is_loaded(tmp_path: Path) -> None:
    from importlib import metadata

    try:
        metadata.distribution("flux-engine-agentic")
    except metadata.PackageNotFoundError:
        if os.environ.get("FLUX_AGENTIC_INSTALLED") == "1":
            pytest.fail("FLUX_AGENTIC_INSTALLED=1, and flux-engine-agentic is not installed")
        pytest.skip("flux-engine-agentic is not installed here")
    result = subprocess.run(
        [sys.executable, "-m", "flux_engine.cli", "--json", "offline-kit", "verify", str(tmp_path)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 2
    assert json.loads(result.stdout)["exitCode"] == 2
