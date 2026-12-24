# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``verify`` checks every rule on the run's rows and reports the share that holds (ADR 0018)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
import yaml

from flux_engine.stages.apply import apply
from flux_engine.stages.layout import RunLayout
from flux_engine.stages.verify import verify as run_verify
from tests.bundles import repin_contract

from .test_rules_run import FIXTURE, _bundle

pytestmark = pytest.mark.integration

#: A rule no row of the run can satisfy: every date_dim year is 2026.
_BEFORE_2000 = '        - id: before_2000\n          check: "d_year < 2000"\n'
_BANDED = (
    '        - id: before_2000\n          check: "d_year < 2000"\n' "          mustBeLessThan: 1\n"
)


def _run(bundle: Path, state: Path) -> Any:
    applied = apply(bundle, state_dir=state)
    assert applied.success, applied.stderr
    layout = RunLayout.for_state_dir(state, str(applied.artifacts["run_id"]))
    return run_verify(
        bundle, run_id=layout.run_id, state_dir=state, allow_declared_baseline_drift=True
    )


def _rules(result: Any) -> Dict[str, Dict[str, Any]]:
    document = result.artifacts["rules"]["emits"]["date_dim"]
    return {entry["rule"]: entry for entry in document}


def test_every_rule_of_the_contract_is_reported_with_its_share(tmp_path: Path) -> None:
    result = _run(_bundle(tmp_path), tmp_path / ".flux")
    assert result.success, result.stderr
    rules = _rules(result)
    assert set(rules) == {"date_of_key", "year_of_date"}
    for entry in rules.values():
        assert (entry["satisfied"], entry["total"], entry["share"]) == (365, 365, "1")
        assert entry["enforced"] and entry["met"] is True
    assert result.artifacts["rules"]["ok"] is True
    assert "  rules date_dim: date_of_key 365 of 365 (100.00%); year_of_date 365 of 365" in (
        result.stdout
    )


def test_a_rule_the_engine_does_not_enforce_is_a_share_and_not_a_failure(tmp_path: Path) -> None:
    result = _run(_bundle(tmp_path, invariants=_BEFORE_2000), tmp_path / ".flux")
    assert result.success, result.stderr
    entry = _rules(result)["before_2000"]
    assert (entry["satisfied"], entry["total"], entry["share"]) == (0, 365, "0")
    assert entry["enforced"] is False and entry["met"] is None
    assert "before_2000 0 of 365 (0.00%) (not enforced)" in result.stdout


def test_a_rule_off_its_declared_band_fails_the_run(tmp_path: Path) -> None:
    result = _run(_bundle(tmp_path, invariants=_BANDED), tmp_path / ".flux")
    assert result.exit_code == 1
    assert _rules(result)["before_2000"]["met"] is False
    assert result.artifacts["rules"]["ok"] is False
    assert "rule date_dim.before_2000: 0 of 365 (0.00%)" in result.stderr
    assert "(outside its band)" in result.stdout


def test_a_bundle_that_declares_no_rule_adds_nothing_to_verify(tmp_path: Path) -> None:
    result = _run(FIXTURE, tmp_path / ".flux")
    assert result.success, result.stderr
    assert "rules" not in result.artifacts
    assert "rules" not in result.stdout.replace("rules:", "")
    assert all("  rules" not in line for line in result.stdout.splitlines())


def test_a_run_whose_artifacts_moved_is_not_checked_against_its_rows(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    state = tmp_path / ".flux"
    applied = apply(bundle, state_dir=state)
    layout = RunLayout.for_state_dir(state, str(applied.artifacts["run_id"]))
    path = layout.emit_path("date_dim")
    path.write_text(path.read_text("utf-8").replace("2026", "2027", 1), "utf-8")
    result = run_verify(
        bundle, run_id=layout.run_id, state_dir=state, allow_declared_baseline_drift=True
    )
    assert result.exit_code == 1
    assert "rules and integrity: not checked" in result.stdout
    assert result.artifacts["rules"]["skipped"]


def test_every_declared_relationship_is_scored_and_whole_on_a_run(tmp_path: Path) -> None:
    result = _run(FIXTURE, tmp_path / ".flux")
    assert result.success, result.stderr
    links = {
        (entry["child"], entry["relationship"]): entry
        for entry in result.artifacts["integrity"]["relationships"]
    }
    assert ("store_sales", "item") in links and ("store_returns", "sale") in links
    assert result.artifacts["integrity"]["ok"] is True
    for entry in links.values():
        for check in entry["checks"].values():
            assert check["satisfied"] == check["total"] and check["total"] > 0
    sale = links[("store_returns", "sale")]
    assert set(sale["checks"]) == {"found", "unique", "oneToOne"}
    assert any(
        line.startswith("  integrity store_sales.item -> item: found 4000 of 4000 (100.00%)")
        for line in result.stdout.splitlines()
    )


def test_a_broken_key_in_the_rows_is_a_share_under_one_hundred_per_cent(tmp_path: Path) -> None:
    """The check reads the rows back: a parent that lost a row leaves a child key unfound."""
    from flux_engine.stages._module_checks import module_checks

    bundle, state = FIXTURE, tmp_path / ".flux"
    applied = apply(bundle, state_dir=state)
    layout = RunLayout.for_state_dir(state, str(applied.artifacts["run_id"]))
    receipt = json.loads(layout.receipt_path.read_text("utf-8"))
    plan = json.loads(layout.plan_path.read_text("utf-8"))
    whole = module_checks(bundle, layout, receipt, plan, artifacts_ok=True)
    assert all(link.whole for link in whole.links) and not whole.failures()
    path = layout.emit_path("item")
    lines = path.read_text("utf-8").splitlines()
    path.write_text("\n".join(lines[:150]) + "\n", "utf-8")  # 200 items become 150
    broken = module_checks(bundle, layout, receipt, plan, artifacts_ok=True)
    (item,) = (link for link in broken.links if (link.child, link.name) == ("store_sales", "item"))
    assert item.found.total == 4000 and 0 < item.found.satisfied < 4000
    assert not item.whole
    assert any(
        line.startswith("integrity store_sales.item -> item: found") for line in broken.failures()
    )


def test_every_declared_key_of_every_table_is_counted_once(tmp_path: Path) -> None:
    """In the relationship that targets it, or on its own: a table nothing points to is not left out."""
    from flux_engine.seam.keys import compile_keys
    from flux_engine.stages._module_checks import module_checks
    from tests.stages._fleet import CONTRACT
    from tests.stages._fleet import bundle as fleet

    bundle, state = fleet(tmp_path), tmp_path / ".flux"
    applied = apply(bundle, state_dir=state)
    layout = RunLayout.for_state_dir(state, str(applied.artifacts["run_id"]))
    receipt = json.loads(layout.receipt_path.read_text("utf-8"))
    plan = json.loads(layout.plan_path.read_text("utf-8"))
    whole = module_checks(bundle, layout, receipt, plan, artifacts_ok=True)
    assert not whole.failures()
    declared = compile_keys(yaml.safe_load((bundle / CONTRACT).read_text("utf-8")))
    assert declared is not None
    wanted = {(name, key) for name, keys in declared.exposes.items() for key in keys.keys}
    in_links = {(link.parent, link.to_columns) for link in whole.links if link.unique is not None}
    alone = [(key.expose_id, key.columns) for key in whole.keys]
    assert len(set(alone)) == len(alone) and not in_links & set(alone)
    assert in_links | set(alone) == wanted
    # The surrogate key of a table with versions, and the key of a table nothing points to.
    assert {("vehicle_version", ("vehicle_sk",)), ("service_visit", ("visit_id",))} <= set(alone)
    for expose_id, column in (("vehicle_version", "vehicle_sk"), ("service_visit", "visit_id")):
        path = layout.emit_path(expose_id)
        before = path.read_text("utf-8")
        lines = before.splitlines()
        names = json.loads(layout.seam_attestation_path(expose_id).read_text("utf-8"))["columns"]
        first, second = json.loads(lines[0]), json.loads(lines[1])
        second[names.index(column)] = first[names.index(column)]
        path.write_text("\n".join([lines[0], json.dumps(second), *lines[2:]]) + "\n", "utf-8")
        broken = module_checks(bundle, layout, receipt, plan, artifacts_ok=True)
        repeated = [line for line in broken.failures() if " key (" in line]
        assert len(repeated) == 1 and f"integrity {expose_id} key ({column})" in repeated[0]
        path.write_text(before, "utf-8")


def _with_keys(tmp_path: Path, keys: Dict[str, str], change: Any = None, **options: Any) -> Any:
    """The fleet run with one more unique key on a column of each table of *keys*, and its checks."""
    from flux_engine.stages._module_checks import module_checks
    from tests.stages._fleet import CONTRACT, repin
    from tests.stages._fleet import bundle as fleet

    bundle, state = fleet(tmp_path, **options), tmp_path / ".flux"
    contract = yaml.safe_load((bundle / CONTRACT).read_text("utf-8"))
    simulation = yaml.safe_load((bundle / "simulation.flux.yml").read_text("utf-8"))
    by_id = {entry["exposeId"]: entry for entry in contract["exposes"]}
    if change is not None:
        change(by_id, simulation["extensions"]["com.agentics.flux/1"])
        text = yaml.safe_dump(simulation, sort_keys=False)
        (bundle / "simulation.flux.yml").write_text(text, "utf-8")
    for expose_id, column in keys.items():
        entity = {"name": "second", "type": "unique", "expr": column}
        by_id[expose_id]["semantics"]["entities"].append(entity)
    repin(bundle, contract)
    applied = apply(bundle, state_dir=state)
    assert applied.success, applied.stderr
    layout = RunLayout.for_state_dir(state, str(applied.artifacts["run_id"]))
    receipt = json.loads(layout.receipt_path.read_text("utf-8"))
    plan = json.loads(layout.plan_path.read_text("utf-8"))

    def checks() -> Any:
        return module_checks(bundle, layout, receipt, plan, artifacts_ok=True)

    return layout, checks


def _enforced(checks: Any) -> Dict[Any, bool]:
    return {(key.expose_id, *key.columns): key.enforced for key in checks.keys}


def test_a_key_a_history_or_its_projection_sets_is_said_and_fails_nothing(tmp_path: Path) -> None:
    """Each table still holds the key that is laid out for it, and the snapshot has one row for each entity."""
    from flux_engine.stages._module_checks import FOLLOWS_A_HISTORY

    written = {
        "vehicle_version": "valid_from",
        "vehicle_change": "changed_at",
        "vehicle_current": "commissioned_on",
    }
    layout, checks = _with_keys(tmp_path, written, entities=150)
    found = checks()
    assert not found.failures()
    loose = {(key.expose_id, *key.columns): key for key in found.keys if not key.enforced}
    assert set(loose) == set(written.items())
    assert not any(key.unique.whole for key in loose.values())
    (line,) = [line for line in found.lines() if "integrity keys" in line]
    assert line.count(f"(not enforced: {FOLLOWS_A_HISTORY})") == len(written)
    path = layout.emit_path("vehicle_current")
    lines = path.read_text("utf-8").splitlines()
    path.write_text("\n".join([lines[0], lines[0], *lines[2:]]) + "\n", "utf-8")
    assert any("vehicle_current key (vehicle_id)" in line for line in checks().failures())


@pytest.mark.parametrize("column", ["vehicle_id", "depot_id"])
def test_a_value_every_version_of_an_entity_has_is_no_key_of_the_versions(
    column: str, tmp_path: Path
) -> None:
    """The natural key, and the parent a relationship that is not the history's picks for the entity."""

    def change(_exposes: Any, namespace: Any) -> None:
        namespace["history"][0].pop("parent")

    _, checks = _with_keys(tmp_path, {"vehicle_version": column}, change, depots=250)
    found = checks()
    assert not found.failures()
    held = _enforced(found)
    assert not held["vehicle_version", column] and held["vehicle_version", "vehicle_sk"]


def test_a_snapshot_holds_its_entity_whatever_else_it_relates_to_its_history(
    tmp_path: Path,
) -> None:
    """A snapshot copies by name, so a second reference to the history, as in a hierarchy, is no entity of it."""

    def change(exposes: Any, namespace: Any) -> None:
        for name in ("vehicle_version", "vehicle_current"):
            added = {"name": "replaced_id", "type": "INT", "required": True}
            exposes[name]["contract"]["schema"].append(added)
            columns = namespace["emits"][name]["fidelity"]["columns"]
            columns["replaced_id"] = {"range": {"min": "1", "max": "200"}}
        exposes["vehicle_current"]["semantics"]["relationships"] = [
            {
                "name": "replaced",
                "to": "vehicle_version",
                "fromColumns": ["replaced_id"],
                "toColumns": ["vehicle_id"],
                "cardinality": "many_to_one",
                "joinType": "left",
            }
        ]

    _, checks = _with_keys(tmp_path, {}, change)
    assert _enforced(checks())["vehicle_current", "vehicle_id"]


def test_the_end_of_a_lifetime_with_no_duration_is_laid_out_as_a_key(tmp_path: Path) -> None:
    def change(_exposes: Any, namespace: Any) -> None:
        namespace["lifetimes"] = [{"emit": "depot", "start": "opened_on", "end": "closed_on"}]

    _, checks = _with_keys(tmp_path, {"depot": "closed_on"}, change)
    found = checks()
    assert _enforced(found)["depot", "closed_on"]
    assert not [line for line in found.failures() if " key (" in line]


@pytest.mark.parametrize(
    ("expose_id", "column", "keys"),
    [
        (
            "account",
            "a_open",
            "lifetimes:\n  - { emit: customer, start: cu_start, end: cu_end }\n"
            "within:\n  - { emit: account, relationship: customer, date: a_open }\n",
        ),
        (
            "customer",
            "cu_end",
            "lifetimes:\n  - { emit: customer, start: cu_start, end: cu_end, "
            "duration: { bins: ['0', '200', '900'], binWeights: ['3', '1'] } }\n",
        ),
    ],
    ids=["within", "duration"],
)
def test_a_date_a_rule_draws_is_refused_as_a_key(
    expose_id: str, column: str, keys: str, tmp_path: Path
) -> None:
    """No run holds such a key, so the check of the keys names neither among what nothing holds."""
    from flux_engine.stages.plan import plan
    from tests.fixtures.temporal.bundle import copy_uncut

    bundle = copy_uncut(tmp_path, "bundle", keys)
    contract = bundle / "billing.fluid.yml"
    declared = yaml.safe_load(contract.read_text("utf-8"))
    (expose,) = [entry for entry in declared["exposes"] if entry["exposeId"] == expose_id]
    expose["semantics"]["entities"].append({"name": "second", "type": "unique", "expr": column})
    contract.write_text(yaml.safe_dump(declared, sort_keys=False), "utf-8")
    repin_contract(contract, bundle / "simulation.flux.yml", "retail.billing_dates")
    refused = plan(bundle, state_dir=tmp_path / "state")
    assert refused.exit_code == 1 and "FLX-6210" in refused.stderr
    assert f"determines {column!r}, a key or foreign key" in refused.stderr


def _planned(cardinality: str, second: List[str]) -> Any:
    """What is left to count of a parent keyed by (a, b), whose child ``c1`` is emitted and ``c2`` is not."""
    from flux_engine.seam.keys import compile_keys
    from flux_engine.stages._module_checks import PlannedLink, _plan_unique

    def expose(expose_id: str, on: List[str], kind: str) -> Dict[str, Any]:
        link = {"name": "r", "to": "p", "fromColumns": on, "toColumns": on, "cardinality": kind}
        schema = [{"name": "a", "type": "INT"}, {"name": "b", "type": "INT"}]
        entry: Dict[str, Any] = {"exposeId": expose_id, "contract": {"schema": schema}}
        return {**entry, "semantics": {"relationships": [link]}} if on else entry

    contract = {
        "fluidVersion": "0.7.7",
        "exposes": [
            expose("p", [], ""),
            expose("c1", ["a", "b"], cardinality),
            expose("c2", second, "many_to_one"),
        ],
    }
    keys = compile_keys(contract)
    assert keys is not None
    emits = [
        SimpleNamespace(
            expose_id=name,
            contract_document=contract,
            is_hidden_table=False,
            fidelity=None,
            generated_by_plugin=False,
            is_reference=False,
        )
        for name in ("p", "c1")
    ]
    links = [PlannedLink(keys.expose("c1").relationships[0], False)]
    assert ("a", "b") in keys.expose("p").keys
    return _plan_unique(emits, {"p": {}, "c1": {}}, links)


def test_a_key_named_in_two_orders_is_counted_once() -> None:
    assert _planned("many_to_one", ["b", "a"]) == {}
    # Another set of columns is another key.
    assert [key for key, _ in _planned("many_to_one", ["a"])["p"]] == [("a",)]


def test_the_key_of_a_one_to_one_child_is_counted_in_its_relationship() -> None:
    assert _planned("one_to_one", ["a", "b"]) == {}


@pytest.mark.parametrize("holder", ["fidelity", "generated_by_plugin", "is_reference", None])
def test_what_makes_a_tables_rows_hold_its_key(holder: Any) -> None:
    from flux_engine.stages._module_checks import FOLLOWS_THE_SCENARIO, _unheld

    held: Dict[str, Any] = {"fidelity": None, "generated_by_plugin": False, "is_reference": False}
    if holder is not None:
        held[holder] = True
    emit = SimpleNamespace(expose_id="p", extension=None, **held)
    assert _unheld(emit, ("a",), [emit]) == ("" if holder else FOLLOWS_THE_SCENARIO)


def _keyed(bundle: Path) -> Path:
    """The payment-recovery bundle at *bundle* with ``subscriber_id`` the contract's primary key."""
    contract, simulation = bundle / "payment-recovery.fluid.yml", bundle / "simulation.flux.yml"
    text = contract.read_text("utf-8")
    assert text.count('fluidVersion: "0.7.5"') == 1 and text.count("    binding:\n") == 1
    text = text.replace('fluidVersion: "0.7.5"', 'fluidVersion: "0.7.7"').replace(
        "    binding:\n",
        "    semantics:\n      entities:\n"
        "        - { name: subscriber, type: primary, expr: subscriber_id }\n    binding:\n",
    )
    contract.write_text(text, "utf-8")
    declared = simulation.read_text("utf-8")
    assert declared.count('fluidVersion: "^0.7.3"') == 1
    simulation.write_text(
        declared.replace('fluidVersion: "^0.7.3"', 'fluidVersion: "0.7.7"'), "utf-8"
    )
    repin_contract(contract, simulation, "telco.gold.payment_recovery_moment")
    return bundle


def test_a_scenario_tables_repeated_key_is_said_and_fails_nothing(tmp_path: Path) -> None:
    """The starter's rows are the run's moments: a subscriber has one for each, and nothing holds the key."""
    from flux_engine.starter import scaffold

    scaffold(tmp_path / "bundle")
    result = _run(_keyed(tmp_path / "bundle"), tmp_path / ".flux")
    assert result.success, result.stderr
    integrity = result.artifacts["integrity"]
    (key,) = integrity["keys"]
    assert integrity["ok"] is True and key["enforced"] is False
    assert key["exposeId"] == "payment_recovery_moment" and key["columns"] == ["subscriber_id"]
    unique, total = key["unique"]["satisfied"], key["unique"]["total"]
    assert 0 < unique < total
    (line,) = [found for found in result.stdout.splitlines() if "integrity keys" in found]
    assert line.startswith("  integrity keys: 0 of 1 unique; payment_recovery_moment key")
    assert f"unique {unique} of {total}" in line
    assert "(not enforced: its rows follow the scenario, which holds no key)" in line


def test_the_same_table_generated_from_statistics_is_held_to_its_key(tmp_path: Path) -> None:
    from flux_engine.stages._module_checks import module_checks

    fixture = FIXTURE.parent / "telco-fidelity-small"
    shutil.copytree(fixture, tmp_path / "bundle")
    bundle, state = _keyed(tmp_path / "bundle"), tmp_path / ".flux"
    result = _run(bundle, state)
    assert result.success, result.stderr
    (key,) = result.artifacts["integrity"]["keys"]
    assert key["enforced"] is True and key["unique"]["satisfied"] == key["unique"]["total"] > 1
    assert "  integrity keys: 1 of 1 unique" in result.stdout.splitlines()
    (run,) = (state / "runs").iterdir()
    layout = RunLayout.for_state_dir(state, run.name)
    path = layout.emit_path("payment_recovery_moment")
    lines = path.read_text("utf-8").splitlines()
    path.write_text("\n".join([lines[0], lines[0], *lines[2:]]) + "\n", "utf-8")
    broken = module_checks(
        bundle,
        layout,
        json.loads(layout.receipt_path.read_text("utf-8")),
        json.loads(layout.plan_path.read_text("utf-8")),
        artifacts_ok=True,
    )
    (failure,) = [line for line in broken.failures() if " key (" in line]
    assert failure.startswith("integrity payment_recovery_moment key (subscriber_id): unique")


def test_the_checks_are_the_same_for_any_number_of_jobs(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    state = tmp_path / ".flux"
    applied = apply(bundle, state_dir=state)
    run_id = str(applied.artifacts["run_id"])
    results = [
        run_verify(
            bundle,
            run_id=run_id,
            state_dir=state,
            allow_declared_baseline_drift=True,
            jobs=jobs,
        )
        for jobs in (1, 2)
    ]
    assert results[0].artifacts["rules"] == results[1].artifacts["rules"]
    assert results[0].artifacts["integrity"] == results[1].artifacts["integrity"]
    assert results[0].stdout == results[1].stdout
