# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Genesis is the run of the bundle without the block (ADR 0043 section 2, KERNEL-SPEC-2 section 12).

The continuation block is no part of ``H``. ``plan`` refuses it today (``FLX-3105``, an unknown key
of the namespace), and the document :func:`~flux_engine.clone.without_continuation` returns plans to
the digest of the fixture that never declared it.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any, Dict

import pytest
import yaml

from flux_engine.clone import CONTINUATION_KEY, NAMESPACE, without_continuation
from tests.stages._fleet import plan_outcome

pytestmark = pytest.mark.integration

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "history-fleet"
BLOCK = {"histories": [{"emit": "vehicle_version", "dwell": {"mean": "90", "open": "0.1"}}]}


def _write(target: Path, document: Dict[str, Any]) -> None:
    (target / "simulation.flux.yml").write_text(yaml.safe_dump(document, sort_keys=False), "utf-8")


def _copy(tmp_path: Path, name: str) -> Path:
    target = tmp_path / name
    shutil.copytree(FIXTURE, target)
    return target


def test_a_bundle_without_the_block_plans_to_the_digest_without_it(tmp_path: Path) -> None:
    plain = _copy(tmp_path, "plain")
    document = yaml.safe_load((plain / "simulation.flux.yml").read_text("utf-8"))
    assert CONTINUATION_KEY not in document["extensions"][NAMESPACE]
    # Written back the way the other two are, so the digests differ only by what the block does.
    _write(plain, document)

    base = plan_outcome(plain, tmp_path / "state-plain")
    assert base.success, base.stderr

    declared = _copy(tmp_path, "declared")
    with_block = {**document, "extensions": {NAMESPACE: dict(document["extensions"][NAMESPACE])}}
    with_block["extensions"][NAMESPACE][CONTINUATION_KEY] = BLOCK
    _write(declared, with_block)
    refused = plan_outcome(declared, tmp_path / "state-declared")
    # The block is accepted now; this history has a snapshot, which a continued one cannot have.
    assert not refused.success and refused.error_code == "FLX-3403"
    assert "snapshots" in refused.stderr

    stripped = without_continuation(with_block)
    assert CONTINUATION_KEY not in stripped["extensions"][NAMESPACE]
    assert stripped == document
    _write(declared, stripped)
    again = plan_outcome(declared, tmp_path / "state-stripped")
    assert again.success, again.stderr
    assert again.artifacts["plan_digest"] == base.artifacts["plan_digest"]
    assert again.artifacts["run_id"] == base.artifacts["run_id"]
