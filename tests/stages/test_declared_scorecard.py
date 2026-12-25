# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A run whose plan pins no profile is scored against what its bundle declares (SCORECARD-SPEC.md section 5a).

The world is a gym: a log of visits whose fee, length and plan each declare a distribution.
``verify`` forms the scorecard from the run's rows and the bundle's fidelity block alone, leaves
it beside the run, and ``ship`` forms and packs the same bytes.
"""

from __future__ import annotations

import importlib
import json
import os
import tarfile
from pathlib import Path
from typing import Any, Dict

import pytest

from flux_engine.concordance.scorecard import SCORECARD_FILE
from flux_engine.stages.run import run
from flux_engine.stages.ship import ship
from flux_engine.stages.verify import verify

pytestmark = pytest.mark.integration

EXPOSE = "visit"

_WORLD = """fluxVersion: "0.5.0"
kind: World
id: world-gym
name: World for the gym
metadata:
  owner:
    team: gym
spec:
  seed: 42
  vertical: towers
  population: { size: 1, lifecycleMix: { active: 1 } }
"""

_PERSONA = """fluxVersion: "0.5.0"
kind: Persona
id: persona-gym
name: Persona for the gym
metadata:
  owner:
    team: gym
spec:
  traits: { digitalFluency: 0.5 }
"""

_CONTRACT = """fluidVersion: "0.7.7"
kind: DataProduct
id: gym.visit_log
name: Visit log
metadata:
  owner:
    team: gym
exposes:
  - exposeId: visit
    kind: table
    binding:
      platform: aws
      format: glue_table
      location: { database: gym, table: visit, region: eu-west-1 }
    contract:
      schema:
        - { name: visit_ref, type: STRING, required: true, tags: [identifier] }
        - { name: plan, type: STRING, required: true }
        - { name: minutes, type: INT, required: true }
        - { name: fee, type: "DECIMAL(8,2)", required: true }
"""

#: Two properties the declarations fix, a histogram and a level count, and one they do not (a quantile).
_PROPERTIES = """
            - property: mean
              column: fee
              tolerance: { type: absolute, value: "5" }
            - property: marginalHistogram
              column: minutes
              bins: ['0', '30', '60', '120']
              tolerance: { type: distance, measure: totalVariation, max: "0.2" }
            - property: levelHistogram
              column: plan
              tolerance: { type: distance, measure: totalVariation, max: "0.2" }
            - property: quantile
              column: fee
              level: "0.5"
              tolerance: { type: absolute, value: "5" }
"""

_SIMULATION = """fluxVersion: "0.5.0"
kind: Simulation
id: sim-gym
name: Gym visits
metadata:
  owner:
    team: gym
spec:
  worldRef: world-gym
  fidelity: deterministic
  seed: 42
  timeBounds:
    start: "2026-07-01T00:00:00Z"
    end: "2026-09-30T23:59:59Z"
  personaRefs: [persona-gym]
  emits:
    - productRef: gym.visit_log
      exposeId: visit
      fluidVersion: "0.7.7"
      provenance: { contractDigest: "sha256:0000000000000000000000000000000000000000000000000000000000000000" }
extensions:
  com.agentics.flux/1:
    emits:
      visit:
        rows: 400
        fidelity:
          encoding: { fractionalBits: 16, rounding: floor }
          records: { min: 1, max: 1000000 }
          columns:
            fee:
              range: { min: '10', max: '90' }
              bins: ['10', '30', '60', '90']
              binWeights: ['0.5', '0.3', '0.2']
            minutes:
              range: { min: '0', max: '120' }
              bins: ['0', '30', '60', '120']
              binWeights: ['0.2', '0.5', '0.3']
            plan:
              support: { values: [basic, plus, premium] }
              maxCardinality: 8
              levels: { basic: '0.5', plus: '0.3', premium: '0.2' }
          properties:%PROPERTIES%          budget: { maxChecksPerState: 20, maxStateAge: P30D }
          failureAction: withholdBundle
"""


def write_gym(
    root: Path,
    properties: str = _PROPERTIES,
    contract: str = _CONTRACT,
    simulation_text: str = _SIMULATION,
) -> Path:
    """A gym bundle in *root*, its simulation pinned to its contract, declaring *properties*."""
    from tests.bundles import repin_contract

    bundle = root / "gym"
    bundle.mkdir(parents=True)
    (bundle / "world.flux.yml").write_text(_WORLD, "utf-8")
    (bundle / "persona.flux.yml").write_text(_PERSONA, "utf-8")
    (bundle / "visit-log.fluid.yml").write_text(contract, "utf-8")
    simulation = bundle / "simulation.flux.yml"
    simulation.write_text(simulation_text.replace("%PROPERTIES%", properties), "utf-8")
    repin_contract(bundle / "visit-log.fluid.yml", simulation, "gym.visit_log")
    return bundle


class Gym:
    """A gym bundle, planned and applied, which pins no profile."""

    def __init__(
        self,
        root: Path,
        properties: str = _PROPERTIES,
        contract: str = _CONTRACT,
        simulation_text: str = _SIMULATION,
    ) -> None:
        self.bundle = write_gym(root, properties, contract, simulation_text)
        self.state = root / "state"
        applied = run(self.bundle, state_dir=self.state)
        assert applied.success, applied.stderr
        self.run_id: str = applied.artifacts["plan"]["run_id"]
        self.run_dir = self.state / "runs" / self.run_id

    def verify(self, **kwargs: Any) -> Any:
        return verify(self.bundle, run_id=self.run_id, state_dir=self.state, **kwargs)

    def ship(self, out: Path, **kwargs: Any) -> Any:
        return ship(self.bundle, run_id=self.run_id, out_dir=out, state_dir=self.state, **kwargs)


def _document(verified: Any) -> Dict[str, Any]:
    document: Dict[str, Any] = verified.artifacts["scorecard"]["document"]
    return document


def _row(document: Dict[str, Any], property_id: str) -> Dict[str, Any]:
    (table,) = document["tables"]
    return next(row for row in table["properties"] if row["propertyId"] == property_id)


def _text_of(document: Dict[str, Any]) -> bytes:
    return (json.dumps(document, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _packed(archive: Path, name: str) -> bytes:
    with tarfile.open(archive) as packed:
        member = next(item for item in packed.getmembers() if item.name.endswith(f"/run/{name}"))
        extracted = packed.extractfile(member)
        assert extracted is not None
        return extracted.read()


@pytest.fixture
def gym(tmp_path: Path) -> Gym:
    return Gym(tmp_path)


def test_a_declared_bundle_gets_a_scorecard_that_names_its_declarations(gym: Gym) -> None:
    verified = gym.verify()

    assert verified.success, verified.stderr
    document = _document(verified)
    assert document["reference"] == {"kind": "declarations"}
    assert "profile" not in document
    assert document["_schemaURL"].endswith("/scorecard/1-6-0/FluxScorecard.json")
    assert document["thresholds"] == []
    assert document["shapeFlags"] == {"status": "not checked"}
    assert "against what the bundle declares" in verified.stdout


def test_the_properties_the_declarations_fix_are_scored_and_the_others_are_censored(
    gym: Gym,
) -> None:
    document = _document(gym.verify())

    for scored in ("000:mean:fee", "001:marginalHistogram:minutes", "002:levelHistogram:plan"):
        assert _row(document, scored)["outcome"] == "within", scored
    assert _row(document, "003:quantile:fee")["outcome"] == "censored"
    (table,) = document["tables"]
    assert table["counts"] == {"properties": 4, "scored": 3, "censored": 1, "refused": 0}


def test_the_coverage_counts_the_columns_the_declarations_let_it_score(gym: Gym) -> None:
    document = _document(gym.verify())

    assert document["coverage"]["columns"] == {"covered": 3, "of": 4, "share": "0.75"}
    assert document["coverage"]["relationships"]["of"] == 0


def test_rows_that_depart_from_the_declarations_score_outside(gym: Gym) -> None:
    from flux_engine.concordance.compiler import compile_fidelity
    from flux_engine.concordance.declared import ClearDeclarations
    from flux_engine.concordance.predicate import expose_from_contract
    from flux_engine.stages._scorecard import declared_draws
    from flux_engine.stages.layout import RunLayout
    from flux_engine.stages.verify import _read_json, _synthetic_rows

    layout = RunLayout.for_state_dir(gym.state, gym.run_id)
    recorded = _read_json(layout.fidelity_input_path(EXPOSE))
    rows, problem = _synthetic_rows(layout, EXPOSE)
    assert problem is None
    expose = expose_from_contract(recorded["contract"], EXPOSE)
    compiled = compile_fidelity(contract=recorded["contract"], emit=recorded["emit"], expose=expose)
    draws = declared_draws(recorded, EXPOSE, frozenset({"fee", "minutes", "plan"}))
    assert set(draws) == {"fee", "minutes", "plan"}

    held = ClearDeclarations(compiled, draws, rows).evaluate()
    assert {each.outcome for each in held.outcomes} == {"within", "censored"}

    departed = [{**dict(row), "plan": "basic", "fee": "10", "minutes": 5} for row in rows]
    found = ClearDeclarations(compiled, draws, departed).evaluate()
    outcomes = {each.property_id: each.outcome for each in found.outcomes}
    assert outcomes["000:mean:fee"] == "outside"
    assert outcomes["001:marginalHistogram:minutes"] == "outside"
    assert outcomes["002:levelHistogram:plan"] == "outside"
    assert outcomes["003:quantile:fee"] == "censored"


def _committed_slice(gym: Gym, path: Path) -> str:
    """A committed slice that holds the run's own rows, so the slice gate finds the emit within."""
    from flux_engine.stages.layout import RunLayout
    from flux_engine.stages.verify import _synthetic_rows

    rows, problem = _synthetic_rows(RunLayout.for_state_dir(gym.state, gym.run_id), EXPOSE)
    assert problem is None
    path.write_text("".join(json.dumps(dict(row), default=str) + "\n" for row in rows), "utf-8")
    return f"file://{path}"


def test_verify_leaves_the_scorecard_that_ship_packs(gym: Gym, tmp_path: Path) -> None:
    verified = gym.verify()
    assert verified.success, verified.stderr
    written = (gym.run_dir / SCORECARD_FILE).read_bytes()
    document = _document(verified)
    assert json.loads(written) == document
    assert written == _text_of(document)

    uri = _committed_slice(gym, tmp_path / "slice.ndjson")
    shipped = gym.ship(tmp_path / "out", committed_slice={EXPOSE: uri})

    assert shipped.success, shipped.stderr
    assert (gym.run_dir / SCORECARD_FILE).read_bytes() == written, "ship writes the same bytes"
    assert _packed(Path(shipped.artifacts["archive"]), SCORECARD_FILE) == written


def test_the_report_of_a_run_checked_against_records_does_not_say_that_none_were_read(
    gym: Gym, tmp_path: Path
) -> None:
    uri = _committed_slice(gym, tmp_path / "slice.ndjson")
    shipped = gym.ship(tmp_path / "out", committed_slice={EXPOSE: uri})
    assert shipped.success, shipped.stderr
    text = " ".join((gym.run_dir / "EVIDENCE.md").read_text("utf-8").split())
    assert "Run grade: **P0 (assumed)**" in text
    assert "generated the rows without reading any data" in text
    assert "`--committed-slice`" in text.split("## Privacy Grade")[1].split("## ")[0]
    assert "read no data;" not in text and "no data was read" not in text


def test_a_declared_fidelity_block_with_no_committed_slice_still_withholds_the_ship(
    gym: Gym, tmp_path: Path
) -> None:
    verified = gym.verify()
    assert verified.success, verified.stderr

    shipped = gym.ship(tmp_path / "out")

    assert shipped.exit_code == 1 and shipped.error_code == "FLX-8001", shipped.stderr
    assert shipped.artifacts["scorecard"] == _document(verified)
    assert not (tmp_path / "out").exists()


def _two_visit_logs() -> Dict[str, str]:
    """The gym's contract and simulation with a second table, ``pass``, declaring the same fidelity."""
    marker = "  - exposeId: visit"
    second = _CONTRACT[_CONTRACT.index(marker) :].replace("visit", "pass")
    entry_start = _SIMULATION.index("    - productRef:")
    entry_end = _SIMULATION.index("extensions:")
    entry = _SIMULATION[entry_start:entry_end]
    block_start = _SIMULATION.index("      visit:\n")
    block = _SIMULATION[block_start:]
    simulation = (
        _SIMULATION[:entry_end].rstrip("\n")
        + "\n"
        + entry.replace("exposeId: visit", "exposeId: pass")
        + _SIMULATION[entry_end:].rstrip("\n")
        + "\n"
        + block.replace("      visit:", "      pass:", 1)
    )
    return {"contract": _CONTRACT + second, "simulation": simulation}


@pytest.mark.parametrize("jobs", [1, 4])
def test_the_file_holds_the_same_bytes_whatever_the_jobs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, jobs: int
) -> None:
    verify_module = importlib.import_module("flux_engine.stages.verify")

    two = _two_visit_logs()
    gym = Gym(tmp_path, contract=two["contract"], simulation_text=two["simulation"])
    assert gym.verify(jobs=1).success
    one = (gym.run_dir / SCORECARD_FILE).read_bytes()
    (gym.run_dir / SCORECARD_FILE).unlink()
    assert len(json.loads(one)["tables"]) == 2

    pooled = []
    real = verify_module._map_in_pool

    def spy(function: Any, tasks: Any, workers: int) -> Any:
        pooled.append((len(tasks), workers))
        return real(function, tasks, workers)

    monkeypatch.setattr(verify_module, "_pool_pays", lambda tasks: True)
    monkeypatch.setattr(verify_module, "_map_in_pool", spy)

    assert gym.verify(jobs=jobs).success

    assert pooled == [(2, jobs)]
    assert (gym.run_dir / SCORECARD_FILE).read_bytes() == one


def test_scorecard_out_writes_a_declared_scorecard_where_it_says(gym: Gym, tmp_path: Path) -> None:
    target = tmp_path / "cards" / "card.json"

    verified = gym.verify(scorecard_out=target)

    assert verified.success, verified.stderr
    assert target.read_bytes() == _text_of(_document(verified))
    assert not (gym.run_dir / SCORECARD_FILE).exists()


def test_profile_is_still_refused_for_a_run_that_pins_none(gym: Gym, tmp_path: Path) -> None:
    profile = tmp_path / "some.profile.json"
    profile.write_text(json.dumps({"_producer": "urn:x"}), "utf-8")

    refused = gym.verify(profile=profile)

    assert refused.exit_code == 1 and refused.error_code == "FLX-3109", refused.stderr


def test_a_bundle_with_no_property_to_score_has_no_scorecard(tmp_path: Path) -> None:
    gym = Gym(tmp_path, properties=" []\n")
    verified = gym.verify()

    assert verified.success, verified.stderr
    assert "scorecard" not in verified.artifacts
    assert not (gym.run_dir / SCORECARD_FILE).exists()


def test_a_stray_file_with_the_scorecard_bytes_is_accepted_and_any_other_is_refused(
    gym: Gym, tmp_path: Path
) -> None:
    verified = gym.verify()
    assert verified.success, verified.stderr
    planted = gym.run_dir / SCORECARD_FILE
    assert planted.read_bytes() == _text_of(_document(verified))
    uri = _committed_slice(gym, tmp_path / "slice.ndjson")

    accepted = gym.ship(tmp_path / "out", committed_slice={EXPOSE: uri})
    assert accepted.success, accepted.stderr

    planted.write_text('{"met": true}\n', encoding="utf-8")
    refused = gym.ship(tmp_path / "out2", committed_slice={EXPOSE: uri})
    assert refused.error_code == "FLX-8001", refused.stderr
    assert "not the scorecard formed for this run" in refused.stderr
    assert not (tmp_path / "out2").exists()


def test_a_numeric_column_declared_by_levels_is_scored_on_its_mean_and_histogram(
    tmp_path: Path,
) -> None:
    """Lockers per room take 1, 2 or 4 with declared weights, so a mean and a histogram over them are scored."""
    contract = _CONTRACT.replace(
        "        - { name: fee,",
        "        - { name: lockers, type: INT, required: true }\n        - { name: fee,",
    )
    simulation = _SIMULATION.replace(
        "            plan:\n",
        "            lockers:\n"
        "              range: { min: '1', max: '5' }\n"
        "              levels: { '1': '0.5', '2': '0.3', '4': '0.2' }\n"
        "            plan:\n",
    )
    properties = """
            - property: mean
              column: lockers
              tolerance: { type: absolute, value: "5" }
            - property: marginalHistogram
              column: lockers
              bins: ['1', '2', '4', '5']
              tolerance: { type: distance, measure: totalVariation, max: "0.2" }
"""
    gym = Gym(tmp_path, properties=properties, contract=contract, simulation_text=simulation)

    document = _document(gym.verify())

    mean = _row(document, "000:mean:lockers")
    histogram = _row(document, "001:marginalHistogram:lockers")
    assert mean["outcome"] != "censored" and histogram["outcome"] != "censored"
    assert mean["outcome"] == "within", mean
    assert histogram["outcome"] == "within", histogram
    (table,) = document["tables"]
    assert table["counts"] == {"properties": 2, "scored": 2, "censored": 0, "refused": 0}

    from fractions import Fraction

    from flux_engine.concordance.compiler import compile_fidelity
    from flux_engine.concordance.declared import reference_group
    from flux_engine.concordance.predicate import expose_from_contract
    from flux_engine.stages._scorecard import declared_draws
    from flux_engine.stages.layout import RunLayout
    from flux_engine.stages.verify import _read_json

    recorded = _read_json(
        RunLayout.for_state_dir(gym.state, gym.run_id).fidelity_input_path(EXPOSE)
    )
    expose = expose_from_contract(recorded["contract"], EXPOSE)
    compiled = compile_fidelity(contract=recorded["contract"], emit=recorded["emit"], expose=expose)
    draws = declared_draws(recorded, EXPOSE, frozenset({"lockers"}))
    reference = reference_group(
        compiled.property_by_id("000:mean:lockers"), compiled, draws["lockers"]
    )
    assert reference is not None and reference.sum_x is not None
    scale = compiled.block.grid.scale
    exact = (
        Fraction(1) * Fraction(1, 2) + Fraction(2) * Fraction(3, 10) + Fraction(4) * Fraction(1, 5)
    )
    assert Fraction(reference.sum_x, reference.k) == exact * scale
    assert exact == Fraction(19, 10)


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs a user the mode applies to"
)
def test_a_run_directory_that_cannot_be_written_is_skipped_with_one_note(gym: Gym) -> None:
    gym.run_dir.chmod(0o500)
    try:
        refused = gym.verify()
    finally:
        gym.run_dir.chmod(0o700)

    assert refused.success, refused.stderr
    assert refused.stderr.count("note:") == 1
    assert "carries on" in refused.stderr and "--scorecard-out" in refused.stderr
    assert not (gym.run_dir / SCORECARD_FILE).exists()


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs a user the mode applies to"
)
def test_a_bundle_with_no_property_still_verifies_from_a_read_only_run_directory(
    tmp_path: Path,
) -> None:
    gym = Gym(tmp_path, properties=" []\n")
    gym.run_dir.chmod(0o500)
    try:
        verified = gym.verify()
    finally:
        gym.run_dir.chmod(0o700)

    assert verified.success, verified.stderr
    assert "scorecard" not in verified.artifacts


def test_an_emit_whose_extension_shapes_its_rows_has_every_property_censored(
    tmp_path: Path,
) -> None:
    """Visits split into two groups by plan hold values their own columns' declarations do not decide."""
    conditions = (
        "    conditions:\n"
        "      visit:\n"
        "        - { values: { plan: premium }, count: 150 }\n"
        "        - { values: { plan: basic }, count: 250 }\n"
    )
    simulation = _SIMULATION.replace(
        "  com.agentics.flux/1:\n", "  com.agentics.flux/1:\n" + conditions, 1
    )
    gym = Gym(tmp_path, simulation_text=simulation)

    verified = gym.verify()

    assert verified.success, verified.stderr
    (table,) = _document(verified)["tables"]
    assert table["counts"] == {"properties": 4, "scored": 0, "censored": 4, "refused": 0}


def test_a_column_a_rule_decides_is_censored(tmp_path: Path) -> None:
    """The fee is the visit's minutes times a rate, so no declaration of the fee describes it."""
    contract = _CONTRACT + (
        "      invariants:\n"
        "        - id: fee_of_minutes\n"
        "          derive: fee\n"
        '          expr: "minutes * 2"\n'
    )
    gym = Gym(tmp_path, contract=contract)

    verified = gym.verify()

    assert verified.success, verified.stderr
    document = _document(verified)
    assert _row(document, "000:mean:fee")["outcome"] == "censored"
    assert _row(document, "001:marginalHistogram:minutes")["outcome"] == "within"


def test_ship_refuses_a_scorecard_file_where_no_scorecard_is_formed(tmp_path: Path) -> None:
    gym = Gym(tmp_path, properties=" []\n")
    (gym.run_dir / SCORECARD_FILE).write_text('{"met": true}\n', encoding="utf-8")

    refused = gym.ship(tmp_path / "out")

    assert refused.exit_code == 1 and refused.error_code == "FLX-8001", refused.stderr
    assert not (tmp_path / "out").exists()


def test_ship_refuses_a_directory_where_the_scorecard_file_goes(gym: Gym, tmp_path: Path) -> None:
    (gym.run_dir / SCORECARD_FILE).mkdir()

    refused = gym.ship(tmp_path / "out")

    assert refused.exit_code == 1 and refused.error_code == "FLX-2123", refused.stderr
    assert SCORECARD_FILE in refused.stderr
    assert not (tmp_path / "out").exists()


def test_a_refusal_while_forming_a_declared_reference_is_a_refused_property(
    gym: Gym, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.concordance import declared
    from flux_engine.concordance.errors import FLX_8001
    from flux_engine.core.errors import FluxError

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise FluxError(FLX_8001, "the gym's declarations cannot be read")

    monkeypatch.setattr(declared, "reference_group", refuse)

    refused = gym.verify()

    document = _document(refused)
    (table,) = document["tables"]
    assert table["counts"]["refused"] >= 1
    assert (gym.run_dir / SCORECARD_FILE).is_file()


def test_a_refusal_from_the_declared_evaluation_is_a_refused_leg(
    gym: Gym, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.concordance import declared
    from flux_engine.concordance.errors import FLX_8001
    from flux_engine.core.errors import FluxError

    def refuse(self: Any) -> Any:
        raise FluxError(FLX_8001, "the gym's rows cannot be compared")

    monkeypatch.setattr(declared.ClearDeclarations, "evaluate", refuse)

    refused = gym.verify()

    document = _document(refused)
    (table,) = document["tables"]
    assert table["counts"]["refused"] >= 1
    assert (gym.run_dir / SCORECARD_FILE).is_file()


#: A rule of the contract that the declared minutes break: most visits last longer than ten minutes,
#: and the rule allows one visit in a hundred to.
_SHORT_VISITS = (
    "      invariants:\n"
    "        - id: short_visit\n"
    '          check: "minutes < 10"\n'
    "          mustBeLessOrEqualTo: 1\n"
    "          unit: percent\n"
)


def _gym_with_a_failing_rule(root: Path) -> Gym:
    return Gym(root, contract=_CONTRACT + _SHORT_VISITS)


def test_a_failing_rule_line_makes_the_declared_scorecard_unmet_in_verify_and_in_ship(
    tmp_path: Path,
) -> None:
    gym = _gym_with_a_failing_rule(tmp_path)
    verified = gym.verify()
    assert not verified.success
    assert "rule visit" in verified.stderr
    document = _document(verified)
    assert document["met"] is False
    written = (gym.run_dir / SCORECARD_FILE).read_bytes()
    assert json.loads(written)["met"] is False
    assert written == _text_of(document)

    uri = _committed_slice(gym, tmp_path / "slice.ndjson")
    shipped = gym.ship(tmp_path / "out", committed_slice={EXPOSE: uri})

    assert shipped.artifacts["scorecard"]["met"] is False
    assert shipped.error_code == "FLX-8001", shipped.stderr
    assert (gym.run_dir / SCORECARD_FILE).read_bytes() == written, "ship forms the same bytes"


def test_a_declared_scorecard_is_met_when_no_line_fails_the_run(gym: Gym) -> None:
    assert _document(gym.verify())["met"] is True


def test_a_longer_file_that_starts_with_the_scorecard_bytes_is_refused_and_read_only_to_its_size(
    gym: Gym, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ship_module = importlib.import_module("flux_engine.stages.ship")
    verified = gym.verify()
    assert verified.success, verified.stderr
    planted = gym.run_dir / SCORECARD_FILE
    formed = planted.read_bytes()
    planted.write_bytes(formed + b" " * 4096)
    limits = []
    real = ship_module.read_bytes_nofollow

    def spy(path: Any, limit: Any = None) -> bytes:
        limits.append(limit)
        return real(path, limit=limit)

    monkeypatch.setattr(ship_module, "read_bytes_nofollow", spy)

    refused = gym.ship(tmp_path / "out")

    assert refused.exit_code == 1 and refused.error_code == "FLX-8001", refused.stderr
    assert "not the scorecard formed for this run" in refused.stderr
    assert limits == [len(formed) + 1]
    assert not (tmp_path / "out").exists()


def test_a_scorecard_file_that_is_a_link_is_refused(gym: Gym, tmp_path: Path) -> None:
    verified = gym.verify()
    assert verified.success, verified.stderr
    planted = gym.run_dir / SCORECARD_FILE
    kept = tmp_path / "kept.json"
    kept.write_bytes(planted.read_bytes())
    planted.unlink()
    planted.symlink_to(kept)

    refused = gym.ship(tmp_path / "out")

    assert refused.exit_code == 1 and refused.error_code == "FLX-8001", refused.stderr
    assert not (tmp_path / "out").exists()


def test_scorecard_out_is_refused_before_any_leg_when_no_scorecard_would_be_formed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gym = Gym(tmp_path, properties=" []\n")
    target = tmp_path / "card.json"
    verify_module = importlib.import_module("flux_engine.stages.verify")

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a leg ran")

    monkeypatch.setattr(verify_module, "_run_legs", refuse)

    refused = gym.verify(scorecard_out=target)

    assert refused.exit_code == 1 and refused.error_code == "FLX-3109", refused.stderr
    assert "no profile" in refused.stderr
    assert not target.exists()


def test_the_evidence_report_of_a_declared_run_says_no_population_chart_is_drawn(
    gym: Gym, tmp_path: Path
) -> None:
    assert gym.verify().success
    uri = _committed_slice(gym, tmp_path / "slice.ndjson")
    shipped = gym.ship(tmp_path / "out", committed_slice={EXPOSE: uri})
    assert shipped.success, shipped.stderr

    with tarfile.open(Path(shipped.artifacts["archive"])) as packed:
        member = next(item for item in packed.getmembers() if item.name.endswith("/EVIDENCE.md"))
        extracted = packed.extractfile(member)
        assert extracted is not None
        report = extracted.read().decode("utf-8")

    population = report.split("## Population", 1)[1].split("\n## ", 1)[0]
    assert "scored against what its bundle declares" in population
    assert "no population chart is drawn" in population
    assert "against the profile" not in population


#: A mean the rows cannot meet to this many decimal places, so the property comes out outside.
_TIGHT_MEAN = """
            - property: mean
              column: fee
              tolerance: { type: absolute, value: "0.0001" }
"""


def _outcomes(document: Dict[str, Any]) -> Dict[str, str]:
    (table,) = document["tables"]
    return {row["propertyId"]: row["outcome"] for row in table["properties"]}


def test_a_property_that_comes_out_outside_leaves_verify_and_ship_passing(
    tmp_path: Path,
) -> None:
    gym = Gym(tmp_path, properties=_TIGHT_MEAN)

    verified = gym.verify()

    assert verified.success, verified.stderr
    assert set(_outcomes(_document(verified)).values()) == {"outside"}
    uri = _committed_slice(gym, tmp_path / "slice.ndjson")
    shipped = gym.ship(tmp_path / "out", committed_slice={EXPOSE: uri})
    assert shipped.success, shipped.stderr


def test_a_property_that_is_refused_leaves_verify_and_ship_passing(
    gym: Gym, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.concordance import declared
    from flux_engine.concordance.errors import FLX_8001
    from flux_engine.core.errors import FluxError

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise FluxError(FLX_8001, "the gym's declarations cannot be read")

    monkeypatch.setattr(declared, "reference_group", refuse)

    verified = gym.verify()

    assert verified.success, verified.stderr
    assert _document(verified)["tables"][0]["counts"]["refused"] >= 1
    uri = _committed_slice(gym, tmp_path / "slice.ndjson")
    shipped = gym.ship(tmp_path / "out", committed_slice={EXPOSE: uri})
    assert shipped.success, shipped.stderr


_PLAYBACK = """fluxVersion: "0.5.0"
kind: Playback
id: pb-gym
name: Gym history
metadata:
  owner:
    team: gym
spec:
  worldRef: world-gym
  sourceStream: kafka://gym.visits.v1
  personaMapping:
    - behaviorPattern: "visits >= 2"
      mapToPersona: persona-gym
  calibration:
    targets: [population.lifecycleMix]
    window: P90D
    method: mle
  drift: { metric: psi, threshold: 0.2, onBreach: warn }
  scorecard:
    backtestWindow: P90D
    grade: B
    intervalCoverage: 0.92
    credibility: 0.995
"""

#: Tolerances so tight that the properties come out outside, which leaves the score a little below 1.
_TIGHT_PROPERTIES = """
            - property: mean
              column: fee
              tolerance: { type: absolute, value: "0.0001" }
            - property: marginalHistogram
              column: minutes
              bins: ['0', '30', '60', '120']
              tolerance: { type: distance, measure: totalVariation, max: "0.0001" }
"""


def _gym_with_a_floor(root: Path, floor: str) -> Gym:
    """A gym that declares *floor* and pins no profile, with a Playback whose credibility allows it."""
    simulation = _SIMULATION.replace(
        "      exposeId: visit\n", f"      exposeId: visit\n      minCredibility: {floor}\n"
    )
    bundle = write_gym(root, _TIGHT_PROPERTIES, simulation_text=simulation)
    (bundle / "playback.flux.yml").write_text(_PLAYBACK, "utf-8")
    state = root / "state"
    applied = run(bundle, state_dir=state)
    assert applied.success, applied.stderr
    made = Gym.__new__(Gym)
    made.bundle, made.state = bundle, state
    made.run_id = applied.artifacts["plan"]["run_id"]
    made.run_dir = state / "runs" / made.run_id
    return made


def test_a_declared_floor_the_measured_score_misses_fails_a_run_that_pins_no_profile(
    tmp_path: Path,
) -> None:
    """The floor is read against the score the run measures, not only against the Playback's claim."""
    missed = _gym_with_a_floor(tmp_path / "missed", "0.99")
    met = _gym_with_a_floor(tmp_path / "met", "0.95")

    failed = missed.verify()
    passed = met.verify()

    assert failed.exit_code == 1, failed.stderr
    assert "is below minCredibility 0.99" in failed.stderr
    assert _document(failed)["met"] is False
    assert json.loads((missed.run_dir / SCORECARD_FILE).read_bytes())["met"] is False
    assert passed.success, passed.stderr
    assert "meets minCredibility 0.95" in passed.stdout
    assert _document(passed)["met"] is True
