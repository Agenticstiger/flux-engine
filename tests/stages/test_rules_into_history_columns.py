# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""No rule may determine a column a history sets (EXPR-SPEC-2 section 8).

The engine lays a history out: a value of the natural entity for each entity, and a start and an end
for each version. A rule that writes one of them gives two entities one key, or a version that ends
before it starts, and nothing said so. The devices history is used without the relationships that
reach it, which make the entity a key that is refused already.
"""

from __future__ import annotations

import itertools
import json
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, Dict, List

import pytest
import yaml

from flux_engine.core.digest import digest_of_contract
from flux_engine.stages import pipeline
from flux_engine.stages.layout import RunLayout
from flux_engine.stages.replay import replay
from flux_engine.stages.run import run
from flux_engine.stages.validate import validate

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
PROFILE = FIXTURES / "kafka-devices.profile.json"


def _onto(column: str, source: str) -> Dict[str, Any]:
    """A contract dependency that determines *column*."""
    return {"id": "ruled", "dependency": {"from": [source], "to": [column]}}


Exposes = Dict[str, Dict[str, Any]]
Edit = Callable[[Exposes, Dict[str, Any]], None]


def _nothing(exposes: Exposes, settings: Dict[str, Any]) -> None:
    return None


def _contract_rule(rule: Dict[str, Any]) -> Edit:
    def edit(exposes: Exposes, settings: Dict[str, Any]) -> None:
        exposes["device_version"]["contract"]["invariants"] = [rule]

    return edit


def _flux_derive(column: str) -> Edit:
    def edit(exposes: Exposes, settings: Dict[str, Any]) -> None:
        text = "COALESCE(previous.installed_on, installed_on)"
        rule = {"id": "ruled", "language": "flux-expr/2", "derive": column, "expr": text}
        settings["emits"]["device_version"]["rules"] = [rule]

    return edit


def _tracked(edit: Edit) -> Edit:
    """*edit* on the history with ``firmware`` tracked, each change moving it to the next level."""

    def both(exposes: Exposes, settings: Dict[str, Any]) -> None:
        rows = {"v1": {"v2": "1"}, "v2": {"v3": "1"}, "v3": {"v1": "1"}}
        settings["history"][0]["tracked"] = [{"column": "firmware", "transitions": rows}]
        edit(exposes, settings)

    return both


def _generated_end(exposes: Exposes, settings: Dict[str, Any]) -> None:
    rule = {"id": "ruled", "check": "valid_to >= valid_from"}
    exposes["device_version"]["contract"]["invariants"] = [rule]
    settings["emits"]["device_version"]["invariants"] = {"ruled": {"generates": "valid_to"}}


def _bundle(root: Path, edit: Edit) -> Path:
    """The devices bundle, no relationship reaching the history, with *edit* applied to it."""
    bundle = root / "bundle"
    shutil.copytree(FIXTURES / "kafka-devices", bundle)
    contract = yaml.safe_load((bundle / "devices.fluid.yml").read_text(encoding="utf-8"))
    simulation = yaml.safe_load((bundle / "simulation.flux.yml").read_text(encoding="utf-8"))
    exposes = {expose["exposeId"]: expose for expose in contract["exposes"]}
    for expose in contract["exposes"]:
        links = expose["semantics"].pop("relationships", [])
        kept = [link for link in links if link["to"] != "device_version"]
        if kept:
            expose["semantics"]["relationships"] = kept
    edit(exposes, simulation["extensions"]["com.agentics.flux/1"])
    digest = digest_of_contract(contract, subject="the contract").value
    for emit in simulation["spec"]["emits"]:
        emit["provenance"] = {"contractDigest": digest}
    for name, document in (("devices.fluid.yml", contract), ("simulation.flux.yml", simulation)):
        (bundle / name).write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return bundle


def _rows(state: Path, expose: str) -> List[Dict[str, Any]]:
    """The rows of *expose* the run under *state* wrote, by column."""
    contract = yaml.safe_load((FIXTURES / "kafka-devices" / "devices.fluid.yml").read_text("utf-8"))
    (declared,) = [item for item in contract["exposes"] if item["exposeId"] == expose]
    names = [column["name"] for column in declared["contract"]["schema"]]
    (found,) = state.rglob(f"{expose}.ndjson")
    lines = found.read_text(encoding="utf-8").splitlines()
    return [dict(zip(names, json.loads(line), strict=True)) for line in lines]


def _shared_ids(state: Path) -> int:
    """How many rows of the snapshot, one for each entity, repeat another's entity."""
    held = [row["device_id"] for row in _rows(state, "device_current")]
    assert len(held) == 60
    return len(held) - len(set(held))


def _backwards(state: Path) -> int:
    """How many versions end on the day they start or before it."""
    rows = _rows(state, "device_version")
    return sum(1 for row in rows if row["valid_to"] and row["valid_to"] <= row["valid_from"])


def _still(state: Path) -> int:
    """How many changes between two versions of an entity leave ``firmware`` as it was."""
    rows = sorted(
        _rows(state, "device_version"), key=lambda row: (row["device_id"], row["valid_from"])
    )
    return sum(
        1
        for before, after in itertools.pairwise(rows)
        if before["device_id"] == after["device_id"] and before["firmware"] == after["firmware"]
    )


def _unrefused(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every plan as an engine without the refusal made it."""
    execute = pipeline.execute

    def called(*args: Any, **options: Any) -> Any:
        era = replace(options.get("era", pipeline.PlanEra()), history_targets=True)
        return execute(*args, **{**options, "era": era})

    monkeypatch.setattr(pipeline, "execute", called)


def test_a_history_no_rule_writes_over_holds_its_entities_and_its_intervals(tmp_path: Path) -> None:
    result = run(_bundle(tmp_path, _nothing), state_dir=tmp_path / "state", profile=PROFILE)
    assert result.success, result.stderr
    assert _shared_ids(tmp_path / "state") == _backwards(tmp_path / "state") == 0


@pytest.mark.parametrize(
    ("edit", "column", "role"),
    [
        (_contract_rule(_onto("device_id", "site_id")), "device_id", "natural entity"),
        (_contract_rule(_onto("valid_from", "installed_on")), "valid_from", "validity start"),
        (_contract_rule(_onto("valid_to", "installed_on")), "valid_to", "validity end"),
        (
            _contract_rule({"id": "ruled", "derive": "valid_from", "expr": "installed_on"}),
            "valid_from",
            "validity start",
        ),
        (_flux_derive("valid_to"), "valid_to", "validity end"),
        (_generated_end, "valid_to", "validity end"),
    ],
)
def test_validate_and_run_refuse_a_rule_that_sets_a_column_of_the_history(
    tmp_path: Path, edit: Edit, column: str, role: str
) -> None:
    bundle = _bundle(tmp_path, edit)
    for result in (
        run(bundle, state_dir=tmp_path / "state", profile=PROFILE),
        validate(bundle),
    ):
        assert not result.success and result.error_code == "FLX-6210", result.stderr
        text = result.stderr or ""
        assert f"rule 'ruled' determines {column!r}, the {role} of the emit's history" in text


def test_two_rules_on_one_column_are_told_so_first(tmp_path: Path) -> None:
    """A refusal that says more of the rules themselves keeps its code."""

    def edit(exposes: Exposes, settings: Dict[str, Any]) -> None:
        exposes["device_version"]["contract"]["invariants"] = [
            _onto("valid_to", "installed_on"),
            {"id": "second", "derive": "valid_to", "expr": "installed_on"},
        ]

    assert validate(_bundle(tmp_path, edit)).error_code == "FLX-6203"


def test_a_check_that_only_states_something_of_the_columns_is_counted_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It sets no column, so it is no second source: the same rows and the same record of the rule."""

    def edit(exposes: Exposes, settings: Dict[str, Any]) -> None:
        exposes["device_version"]["contract"]["invariants"] = [
            {"id": "in_order", "check": "valid_to IS NULL OR valid_from < valid_to"},
            {"id": "later", "check": "valid_from >= installed_on"},
            {"id": "known", "check": "device_id > 0"},
        ]

    bundle = _bundle(tmp_path, edit)
    result = run(bundle, state_dir=tmp_path / "state", profile=PROFILE)
    assert result.success and validate(bundle).success, result.stderr
    assert _shared_ids(tmp_path / "state") == _backwards(tmp_path / "state") == 0
    with monkeypatch.context() as patched:
        _unrefused(patched)
        before = run(bundle, state_dir=tmp_path / "before", profile=PROFILE)
    plans = [item.artifacts["plan"]["run_id"] for item in (result, before)]
    assert plans[0] == plans[1], "the plan, its rules and its digest are the same"
    assert _rows(tmp_path / "state", "device_version") == _rows(
        tmp_path / "before", "device_version"
    )


@pytest.mark.parametrize(
    "rule",
    [
        _onto("firmware", "installed_on"),
        {
            "id": "ruled",
            "derive": "firmware",
            "expr": "CASE WHEN site_id > 25 THEN 'v1' ELSE 'v2' END",
        },
        {"id": "ruled", "derive": "firmware", "expr": "'v1'", "when": "site_id > 25"},
    ],
    ids=["dependency", "derive", "derive-when"],
)
def test_a_rule_on_a_tracked_column_is_refused_and_a_recorded_plan_replays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rule: Dict[str, Any]
) -> None:
    (tmp_path / "control").mkdir()
    control = _bundle(tmp_path / "control", _tracked(_nothing))
    drawn = run(control, state_dir=tmp_path / "drawn", profile=PROFILE)
    assert drawn.success, drawn.stderr
    bundle, state = _bundle(tmp_path, _tracked(_contract_rule(rule))), tmp_path / "state"
    refused = run(bundle, state_dir=tmp_path / "new", profile=PROFILE)
    assert refused.error_code == validate(bundle).error_code == "FLX-6210"
    assert "determines 'firmware', a tracked column of the emit's history" in (refused.stderr or "")
    with monkeypatch.context() as patched:
        _unrefused(patched)
        made = run(bundle, state_dir=state, profile=PROFILE)
    assert made.success, made.stderr
    assert _still(state) > _still(tmp_path / "drawn"), "what the refusal is for"
    run_id = made.artifacts["plan"]["run_id"]
    receipt = json.loads(RunLayout.for_state_dir(state, run_id).receipt_path.read_text())
    again = replay(bundle, run_id=run_id, assert_digest=receipt["runDigest"], state_dir=state)
    assert again.success, again.stderr


def test_a_rule_on_a_tracked_end_column_keeps_the_refusal_that_names_the_end(
    tmp_path: Path,
) -> None:
    """To stop tracking the column would not help: a rule on the end column is refused as well."""

    def ended(exposes: Exposes, settings: Dict[str, Any]) -> None:
        settings["history"][0]["tracked"] = [
            {
                "column": "firmware",
                "initial": {"levels": ["v1", "v2"], "levelWeights": ["1", "1"]},
                "transitions": {"v1": {"v2": "1"}, "v2": {"v1": "1"}},
            }
        ]
        settings["history"][0]["end"] = {
            "mode": "closeLast",
            "share": "0.2",
            "column": "firmware",
            "value": "v3",
        }
        _contract_rule(_onto("firmware", "installed_on"))(exposes, settings)

    refused = run(_bundle(tmp_path, ended), state_dir=tmp_path / "s", profile=PROFILE)
    assert refused.error_code == "FLX-6203", refused.stderr
    assert "sets it as its end column" in (refused.stderr or "")


def test_a_rule_that_reads_a_tracked_column_is_taken(tmp_path: Path) -> None:
    rule = {
        "id": "ruled",
        "derive": "status",
        "expr": "CASE WHEN firmware = 'v1' THEN 'active' ELSE 'retired' END",
    }
    bundle = _bundle(tmp_path, _tracked(_contract_rule(rule)))
    assert validate(bundle).success


@pytest.mark.parametrize(
    ("rule", "wrong"),
    [
        (_onto("device_id", "site_id"), _shared_ids),
        (_onto("valid_from", "installed_on"), _backwards),
        ({"id": "ruled", "derive": "valid_from", "expr": "installed_on"}, _backwards),
    ],
)
def test_a_recorded_plan_that_holds_such_a_rule_replays_as_it_was(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    rule: Dict[str, Any],
    wrong: Callable[[Path], int],
) -> None:
    bundle, state = _bundle(tmp_path, _contract_rule(rule)), tmp_path / "state"
    with monkeypatch.context() as patched:
        _unrefused(patched)
        made = run(bundle, state_dir=state, profile=PROFILE)
    assert made.success, made.stderr
    assert wrong(state) > 0, "what the refusal is for"
    run_id = made.artifacts["plan"]["run_id"]
    receipt = json.loads(RunLayout.for_state_dir(state, run_id).receipt_path.read_text())
    for jobs in (1, 2):
        again = replay(
            bundle,
            run_id=run_id,
            assert_digest=receipt["runDigest"],
            state_dir=state,
            jobs=jobs,
        )
        assert again.success, again.stderr
    assert not run(bundle, state_dir=tmp_path / "new", profile=PROFILE).success


def test_a_natural_entity_without_a_history_stays_a_target(tmp_path: Path) -> None:
    """Nothing is laid out for it there, so a dependency may set it as any other column."""

    def edit(exposes: Exposes, settings: Dict[str, Any]) -> None:
        reading = exposes["reading"]
        reading["semantics"]["entities"].append(
            {"name": "device", "type": "natural", "expr": "device_id"}
        )
        reading["contract"]["invariants"] = [
            {"id": "one_device", "dependency": {"from": ["read_on"], "to": ["device_id"]}}
        ]

    bundle = _bundle(tmp_path, edit)
    result = run(bundle, state_dir=tmp_path / "state", profile=PROFILE)
    assert result.success, result.stderr
