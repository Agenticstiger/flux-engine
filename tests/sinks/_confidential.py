# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A gym bundle whose profile holds, or does not hold, a ``confidentiality`` block (format 1-7-0)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

from flux_engine.cli._init import run_init

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = ROOT / "tests" / "fixtures" / "confidential-init" / "gym.fluid.yml"
EXAMPLE = ROOT / "docs" / "spec" / "profile-1-7-confidentiality-example.json"
PROFILE = "plans.profile.json"


def profile_document(*, block: bool) -> Dict[str, Any]:
    """The example 1-7-0 profile, with its block or without it."""
    document: Dict[str, Any] = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    if not block:
        del document["confidentiality"]
    return document


def contract_without_club() -> str:
    """The gym contract with the ``club`` column left out of the dues table."""
    kept = [
        line
        for line in CONTRACT.read_text(encoding="utf-8").splitlines()
        if "name: club" not in line
    ]
    return "\n".join(kept) + "\n"


def written(tmp_path: Path, *, block: bool, without_club: bool = False) -> Path:
    """Write the bundle ``fluxsim init`` makes from the gym contract and that profile; its path.

    With *without_club* the contract leaves the dues ``club`` column out, though the profile still
    names it.
    """
    tmp_path.mkdir(parents=True, exist_ok=True)
    text = contract_without_club() if without_club else CONTRACT.read_text(encoding="utf-8")
    (tmp_path / "gym.fluid.yml").write_text(text, encoding="utf-8")
    (tmp_path / PROFILE).write_text(json.dumps(profile_document(block=block)), encoding="utf-8")
    run_init(
        str(tmp_path / "bundle"),
        contract=str(tmp_path / "gym.fluid.yml"),
        profile=str(tmp_path / PROFILE),
    )
    return tmp_path / "bundle"
