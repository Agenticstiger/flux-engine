# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A key range of one value, and a decimal that declares a precision alone, end to end.

Pinned here, through ``fluxsim init`` and a real plan, apply and verify:

* a one-row table whose profile publishes its key's ``min`` and ``max`` as one value is
  declared over that one key (a key's range is closed, SEAM-FIDELITY-SPEC section 1): its
  row takes the value, every child points at it, and verify passes;
* ``--scale`` keeps such a key's range closed: below 1 it keeps the one key, above 1 it grows
  the range from that key;
* a ``decimal(6)`` column validates and lands in Parquet as ``decimal128(6, 0)``, and the
  contract is copied as it is written;
* the expose ``flux_stats`` reads from a contract names the same whole keys as the engine's
  own key compiler, for every contract in ``tests/fixtures``.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List

import pytest
import yaml

from flux_engine.seam.keys import compile_keys
from flux_engine.stages.apply import apply as apply_stage
from flux_engine.stages.plan import plan as plan_stage
from flux_engine.stages.verify import verify as verify_stage
from flux_stats.fidelity import expose_from_contract
from tests.cli.test_init_dates import Written
from tests.pyarrow_gate import pyarrow_or_skip

pytestmark = pytest.mark.integration

NAMESPACE = "com.agentics.flux/1"
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"

CONTRACT = """\
fluidVersion: "0.7.7"
kind: DataProduct
id: fitness.one_gym
name: One gym
metadata:
  owner:
    team: fitness
exposes:
  - exposeId: gym
    kind: table
    binding: { platform: local, format: parquet, location: { path: ./out/gym.parquet } }
    contract:
      schema:
        - { name: gym_id, type: INT, required: true }
        - { name: city, type: STRING, required: true }
    semantics:
      entities:
        - { name: gym, type: primary, expr: gym_id }
  - exposeId: member
    kind: table
    binding: { platform: local, format: parquet, location: { path: ./out/member.parquet } }
    contract:
      schema:
        - { name: member_id, type: INT, required: true }
        - { name: gym_id, type: INT, required: true }
        - { name: joining_fee, type: "decimal(6)", required: true }
    semantics:
      entities:
        - { name: member, type: primary, expr: member_id }
      relationships:
        - name: gym
          to: gym
          fromColumns: [gym_id]
          toColumns: [gym_id]
          cardinality: many_to_one
          joinType: inner
"""

MEMBERS = 40


def _metric(definition: str, value: Any, size: int) -> Dict[str, Any]:
    return {
        "definition": definition,
        "disclosure": "none",
        "sampleSize": {"min": size, "max": size},
        "status": "F",
        "value": value,
    }


def _profile() -> Dict[str, Any]:
    def number(low: str, high: str, size: int) -> Dict[str, Any]:
        return {
            "domain": "number",
            "metrics": {
                "count": _metric("count/1", size, size),
                "min": _metric("min/1", low, size),
                "max": _metric("max/1", high, size),
            },
        }

    return {
        "_producer": "urn:example:gym",
        "_schemaURL": "https://agenticstiger.github.io/flux/engine/spec/profile/1-3-0/FluxProfile.json",
        "encoding": {"fractionalBits": 16, "rounding": "floor"},
        "disclosureRules": {"none": {}},
        "tables": {
            "gym": {
                "rowCount": 1,
                "columns": {
                    "gym_id": number("7", "7", 1),
                    "city": {"domain": "category", "metrics": {"count": _metric("count/1", 1, 1)}},
                },
            },
            "member": {
                "rowCount": MEMBERS,
                "columns": {
                    "member_id": number("1", str(MEMBERS), MEMBERS),
                    "gym_id": {"domain": "number", "metrics": {}},
                    "joining_fee": number("10", "90", MEMBERS),
                },
            },
        },
        "relationships": [
            {
                "parent": {"table": "gym", "columns": ["gym_id"]},
                "child": {"table": "member", "columns": ["gym_id"]},
                "statistics": [
                    {
                        "definition": "marginalHistogram/1",
                        "bins": [str(MEMBERS), str(MEMBERS + 1)],
                        "sampleSize": {"min": MEMBERS, "max": MEMBERS},
                        "disclosure": "none",
                        "groups": [{"group": "", "k": 1, "binCounts": [1], "status": "F"}],
                    }
                ],
            }
        ],
    }


@pytest.fixture(scope="module")
def written(tmp_path_factory: pytest.TempPathFactory) -> Written:
    return Written(tmp_path_factory.mktemp("one-gym"), CONTRACT, _profile())


def _rows(state: Path, run_id: str, expose_id: str) -> List[List[Any]]:
    path = state / "runs" / run_id / "emits" / f"{expose_id}.ndjson"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _planned(written: Written, state: Path, **options: Any) -> str:
    planned = plan_stage(
        str(written.directory), state_dir=str(state), profile=str(written.profile_path), **options
    )
    assert planned.exit_code == 0, planned.stderr
    return str(planned.artifacts["run_id"])


def test_init_declares_a_one_value_key_over_that_one_key(written: Written) -> None:
    declared = written.simulation["extensions"][NAMESPACE]["emits"]["gym"]["fidelity"]["columns"]
    assert declared["gym_id"] == {"range": {"min": "7", "max": "7"}}
    copied = (written.directory / "dated.fluid.yaml").read_text(encoding="utf-8")
    assert copied == CONTRACT


def test_the_one_key_generates_and_every_child_points_at_it(
    written: Written, tmp_path: Path
) -> None:
    pyarrow_or_skip()
    import pyarrow.parquet as pq

    state, out = tmp_path / "state", tmp_path / "pq"
    run_id = _planned(written, state)
    applied = apply_stage(written.directory, state_dir=state, run_id=run_id, sink=f"parquet:{out}")
    assert applied.success, applied.stderr
    assert [row[0] for row in _rows(state, run_id, "gym")] == [7]
    members = _rows(state, run_id, "member")
    assert len(members) == MEMBERS
    assert {row[1] for row in members} == {7}
    verified = verify_stage(
        written.directory,
        run_id=run_id,
        state_dir=state,
        profile=str(written.profile_path),
    )
    assert verified.exit_code == 0, verified.stderr
    [fees] = [
        pq.read_table(path).column("joining_fee")
        for path in sorted(out.rglob("*.parquet"))
        if "joining_fee" in pq.read_schema(path).names
    ]
    assert str(fees.type) == "decimal128(6, 0)"
    assert all(Decimal(10) <= value <= Decimal(90) for value in fees.to_pylist())
    assert all(value == value.to_integral_value() for value in fees.to_pylist())


@pytest.mark.parametrize(("scale", "keys"), [("0.01", [7]), ("0.5", [7]), ("2", [7, 8])])
def test_scale_keeps_a_one_value_key_range_closed(
    written: Written, tmp_path: Path, scale: str, keys: List[int]
) -> None:
    state = tmp_path / "state"
    run_id = _planned(written, state, scale=scale)
    applied = apply_stage(written.directory, state_dir=state, run_id=run_id)
    assert applied.success, applied.stderr
    assert [row[0] for row in _rows(state, run_id, "gym")] == keys
    assert {row[1] for row in _rows(state, run_id, "member")} <= set(keys)


@pytest.mark.parametrize(
    "contract", sorted(FIXTURES.rglob("*.fluid.y*ml")), ids=lambda path: path.parent.name
)
def test_the_whole_keys_flux_stats_reads_are_the_key_compilers(contract: Path) -> None:
    document = yaml.safe_load(contract.read_text(encoding="utf-8"))
    compiled = compile_keys(document)
    if compiled is None:
        pytest.skip("a FLUID version that declares no keys")
    for expose_id, keys in compiled.exposes.items():
        read = expose_from_contract(document, expose_id).key_columns
        assert read == tuple(sorted(keys.one_column_keys)), expose_id


def test_the_one_key_run_replays_its_digest_at_four_jobs(written: Written, tmp_path: Path) -> None:
    from flux_engine.stages.replay import replay

    state = tmp_path / "state"
    run_id = _planned(written, state)
    applied = apply_stage(written.directory, state_dir=state, run_id=run_id)
    assert applied.success, applied.stderr
    digest = str(applied.artifacts["run_digest"])
    replayed = replay(
        written.directory, run_id=run_id, assert_digest=digest, state_dir=state, jobs=4
    )
    assert replayed.exit_code == 0, replayed.stderr


def test_flux_stats_reads_keys_for_the_fluid_versions_the_key_compiler_does() -> None:
    from flux_engine.seam.keys import KEYED_FLUID_VERSIONS
    from flux_stats.fidelity import KEYED_FLUID_VERSIONS as READ

    assert frozenset(READ) == KEYED_FLUID_VERSIONS


#: The gym's key is also a foreign key, onto a region's key.
_REFERENCES = """\
  - exposeId: region
    kind: table
    binding: { platform: local, format: parquet, location: { path: ./out/region.parquet } }
    contract:
      schema:
        - { name: region_id, type: INT, required: true }
    semantics:
      entities:
        - { name: region, type: primary, expr: region_id }
"""


def _number(low: str, high: str, size: int) -> Dict[str, Any]:
    return {
        "domain": "number",
        "metrics": {
            "count": _metric("count/1", size, size),
            "min": _metric("min/1", low, size),
            "max": _metric("max/1", high, size),
        },
    }


def _gym_id(written: Written) -> Dict[str, Any]:
    emits = written.simulation["extensions"][NAMESPACE]["emits"]
    declared: Dict[str, Any] = emits["gym"]["fidelity"]["columns"]["gym_id"]
    return declared


def test_a_one_value_key_that_is_also_a_foreign_key_keeps_its_parents_span(
    tmp_path: Path,
) -> None:
    """Its value is a parent's key, so a range of the published value would not hold it."""
    contract = CONTRACT.replace("exposes:\n", "exposes:\n" + _REFERENCES, 1).replace(
        "        - { name: gym, type: primary, expr: gym_id }\n",
        "        - { name: gym, type: primary, expr: gym_id }\n"
        "      relationships:\n"
        "        - { name: region, to: region, fromColumns: [gym_id], toColumns: [region_id],"
        " cardinality: one_to_one, joinType: inner }\n",
        1,
    )
    profile = _profile()
    profile["tables"]["region"] = {"rowCount": 10, "columns": {"region_id": _number("1", "10", 10)}}
    written = Written(tmp_path, contract, profile)
    assert "bins" in _gym_id(written)


def test_a_one_value_column_of_a_key_of_several_columns_keeps_the_assumed_span(
    tmp_path: Path,
) -> None:
    contract = (
        CONTRACT.replace(
            "        - { name: gym_id, type: INT, required: true }\n        - { name: city",
            "        - { name: region_id, type: INT, required: true }\n"
            "        - { name: gym_id, type: INT, required: true }\n        - { name: city",
        )
        .replace("        - { name: gym, type: primary, expr: gym_id }\n", "")
        .replace("    semantics:\n      entities:\n  - exposeId: member", "  - exposeId: member")
        .replace(
            "        - { name: gym_id, type: INT, required: true }\n        - { name: joining_fee",
            "        - { name: region_id, type: INT, required: true }\n"
            "        - { name: gym_id, type: INT, required: true }\n        - { name: joining_fee",
        )
        .replace(
            "fromColumns: [gym_id]\n          toColumns: [gym_id]",
            "fromColumns: [region_id, gym_id]\n          toColumns: [region_id, gym_id]",
        )
    )
    profile = _profile()
    profile["tables"]["gym"]["columns"]["region_id"] = _number("3", "3", 1)
    profile["tables"]["member"]["columns"]["region_id"] = {"domain": "number", "metrics": {}}
    for end in ("parent", "child"):
        profile["relationships"][0][end]["columns"] = ["region_id", "gym_id"]
    written = Written(tmp_path, contract, profile)
    assert "bins" in _gym_id(written)


def test_a_one_value_decimal_key_grows_by_whole_steps_under_scale(tmp_path: Path) -> None:
    contract = CONTRACT.replace(
        "{ name: gym_id, type: INT, required: true }",
        '{ name: gym_id, type: "decimal(10)", required: true }',
    )
    written = Written(tmp_path, contract, _profile())
    state = tmp_path / "state"
    run_id = _planned(written, state, scale="3")
    applied = apply_stage(written.directory, state_dir=state, run_id=run_id)
    assert applied.success, applied.stderr
    assert [row[0] for row in _rows(state, run_id, "gym")] == ["7", "8", "9"]


def test_a_one_value_key_checks_the_published_mean(tmp_path: Path) -> None:
    profile = _profile()
    profile["tables"]["gym"]["columns"]["gym_id"]["metrics"]["sum"] = _metric("sum/1", "99", 1)
    written = Written(tmp_path, CONTRACT, profile)
    unused = json.dumps(written.block["unused"])
    assert "the published mean is 99" in unused


def test_a_one_value_key_reads_its_ends_as_numbers(tmp_path: Path) -> None:
    """``7.5`` and ``7.50`` are one value: the published mean is checked against it."""
    contract = CONTRACT.replace(
        "{ name: gym_id, type: INT, required: true }",
        '{ name: gym_id, type: "decimal(8,2)", required: true }',
    )
    profile = _profile()
    metrics = profile["tables"]["gym"]["columns"]["gym_id"]["metrics"]
    metrics["min"], metrics["max"] = _metric("min/1", "7.5", 1), _metric("max/1", "7.50", 1)
    metrics["sum"] = _metric("sum/1", "7.5", 1)
    written = Written(tmp_path, contract, profile)
    assert not [entry for entry in written.block["unused"] if "gym_id" in json.dumps(entry)]
