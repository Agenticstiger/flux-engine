# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Real results of every facade stage, validated against their schemas (docs/spec/RESULT-SPEC.md).

One small bundle, the one ``fluxsim init`` writes, through each stage of the loop, so a
stage that stops reporting what its schema requires fails here and not in a host.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict

import pytest
from jsonschema import Draft202012Validator

from flux_engine import engine
from flux_engine.api.stages import StageResult
from flux_engine.result_format import FORMAT_VERSION, result_schema
from flux_engine.starter import scaffold

pytestmark = pytest.mark.integration


def _check(result: StageResult) -> Dict[str, Any]:
    document = engine.envelope(result)
    assert document["formatVersion"] == FORMAT_VERSION
    schema = result_schema(result.stage)
    # The whole schema is a oneOf, whose error names no key. The branch this result takes
    # does, so it is checked first and a failure says which key is missing or wrong.
    shape = "succeeded" if result.success else "failed"
    branch = {"$schema": schema["$schema"], "$defs": schema["$defs"], "$ref": f"#/$defs/{shape}"}
    errors = [
        f"{'/'.join(map(str, error.absolute_path))}: {error.message}"
        for error in Draft202012Validator(branch).iter_errors(document)
    ]
    assert errors == [], errors
    Draft202012Validator(schema).validate(document)
    return document


@pytest.fixture(scope="module")
def loop(tmp_path_factory: pytest.TempPathFactory) -> Dict[str, Any]:
    """The results of one pass through the loop, and the paths they used."""
    root = tmp_path_factory.mktemp("loop")
    bundle = root / "bundle"
    scaffold(bundle)
    state = root / ".flux"

    async def go() -> Dict[str, Any]:
        results: Dict[str, Any] = {"bundle": bundle, "state": state, "root": root}
        results["validate"] = await engine.validate(bundle)
        results["plan"] = await engine.plan(bundle, state_dir=state)
        run_id = results["plan"].artifacts["run_id"]
        results["apply"] = await engine.apply(bundle, run_id=run_id, state_dir=state)
        results["verify"] = await engine.verify(bundle, run_id=run_id, state_dir=state)
        results["ship"] = await engine.ship(
            bundle, run_id=run_id, state_dir=state, out_dir=root / "dist"
        )
        results["replay"] = await engine.replay(
            bundle,
            run_id=run_id,
            assert_digest=results["apply"].artifacts["run_digest"],
            state_dir=state,
        )
        results["run"] = await engine.run(
            bundle, state_dir=root / ".flux-run", verify=True, ship=True, out_dir=root / "dist-run"
        )
        results["replay_mismatch"] = await engine.replay(
            bundle, run_id=run_id, assert_digest="sha256:" + "0" * 64, state_dir=state
        )
        results["verify_no_run"] = await engine.verify(
            bundle, run_id="0123456789abcdef", state_dir=state
        )
        results["apply_no_plan"] = await engine.apply(
            bundle, run_id="0123456789abcdef", state_dir=state, auto_plan=False
        )
        return results

    return asyncio.run(go())


@pytest.mark.parametrize("stage", ["validate", "plan", "apply", "verify", "ship", "replay", "run"])
def test_a_stage_that_succeeds_matches_its_schema(loop: Dict[str, Any], stage: str) -> None:
    result = loop[stage]
    assert result.success, result.stderr
    document = _check(result)
    assert document["ok"] is True and document["error"] is None


def test_run_reports_each_stage_it_ran(loop: Dict[str, Any]) -> None:
    artifacts = engine.envelope(loop["run"])["artifacts"]
    assert {"plan", "apply", "verify", "ship"} <= set(artifacts)


@pytest.mark.parametrize(
    ("name", "code"),
    [("replay_mismatch", "FLX-2106"), ("verify_no_run", "FLX-2109"), ("apply_no_plan", "FLX-2107")],
)
def test_a_stage_that_fails_matches_its_schema(loop: Dict[str, Any], name: str, code: str) -> None:
    result = loop[name]
    assert not result.success
    document = _check(result)
    assert document["error"]["code"] == code
    assert document["error"]["message"]


def test_the_command_prints_the_document_the_facade_returns(loop: Dict[str, Any]) -> None:
    """Byte for byte, for a real stage, through the real binary."""
    printed = subprocess.run(
        [sys.executable, "-m", "flux_engine.cli", "--json", "validate", str(loop["bundle"])],
        capture_output=True,
        text=True,
        check=True,
        cwd=loop["root"],
    ).stdout
    expected = json.dumps(engine.envelope(loop["validate"]), indent=2, sort_keys=True)
    assert printed == expected + "\n"


def test_a_withheld_ship_matches_its_schema(tmp_path: Path) -> None:
    """A ship the gate withholds is a failure with artifacts of its own: the envelope still holds."""
    from tests.cli.conftest import FIXTURE_BUNDLE

    async def go() -> StageResult:
        planned = await engine.run(FIXTURE_BUNDLE, state_dir=tmp_path / ".flux")
        assert planned.success, planned.stderr
        return await engine.ship(
            FIXTURE_BUNDLE,
            run_id=planned.artifacts["plan"]["run_id"],
            state_dir=tmp_path / ".flux",
            out_dir=tmp_path / "dist",
        )

    document = _check(asyncio.run(go()))
    assert document["error"]["code"] == "FLX-8001"
