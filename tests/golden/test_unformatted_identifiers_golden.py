# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A bundle that lists no identifier format keeps every byte it had (ADR 0030 section 10).

``unformatted-identifiers.json`` holds the plan digest, the run id and the digest of every emit of
each bundle below, computed with the code before formats existed (commit e95d6e8d) under both
kernels. ``library-formats`` is run without its ``identifiers`` key, so its contract declares
formats that nothing lists. The pins are never regenerated: a digest that moves is a defect.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Dict

import pytest
import yaml

from flux_engine.stages.apply import apply
from flux_engine.stages.layout import RunLayout
from flux_engine.stages.plan import plan

pytestmark = pytest.mark.integration

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
PINS: Dict[str, Dict[str, Any]] = json.loads(
    (Path(__file__).resolve().parent / "unformatted-identifiers.json").read_text(encoding="utf-8")
)


def _bundle(name: str, target: Path) -> Path:
    """The fixture *name*, with its ``identifiers`` key taken out when it declares one."""
    shutil.copytree(FIXTURES / name, target)
    path = target / "simulation.flux.yml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    if document["extensions"]["com.agentics.flux/1"].pop("identifiers", None) is not None:
        path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return target


def found_for(name: str, kernel: str, root: Path) -> Dict[str, Any]:
    """The digests of one run of the fixture *name* under *kernel*, in the pins' form."""
    bundle, state = _bundle(name, root / "bundle"), root / "state"
    planned = plan(bundle, state_dir=state, kernel=kernel)
    assert planned.success, planned.stderr
    run_id = str(planned.artifacts["run_id"])
    applied = apply(bundle, run_id=run_id, state_dir=state, auto_plan=False)
    assert applied.success, applied.stderr
    layout = RunLayout.for_state_dir(state, run_id)
    document = json.loads(layout.plan_path.read_text(encoding="utf-8"))
    digests = json.loads(layout.run_digest_path.read_text(encoding="utf-8"))
    return {
        "planDigest": document["planDigest"],
        "runId": run_id,
        "emits": digests["components"]["emits"],
    }


@pytest.mark.parametrize("case", sorted(PINS))
def test_the_bundle_keeps_the_digests_it_had(case: str, tmp_path: Path) -> None:
    name, _, kernel = case.partition("@")
    assert found_for(name, kernel, tmp_path) == PINS[case]
