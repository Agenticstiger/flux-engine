# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Which parents hold the entities of a history: ``parentWhen`` and ``minChildren`` of its ``parent``.

``tests/fixtures/parent-when-run-0.21.0`` is a history of subscriptions under customers that are a
history too, with a condition on the customer's region, which changes between versions. The engine that
wrote it read the condition on each version and took a customer with one that met it, and ``verify`` had
no line about either key. Pinned here:

* ``plan`` and ``validate`` refuse the bundle, naming the column and the two ways out, and both work;
* ``verify`` counts the eligible parents that have the minimum and the others that have none, over
  entities, for a parent with versions and for one without, and fails the run where one is broken;
* the plan recorded by 0.21.0 replays to its digest and verifies, and its lines say how they counted.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any, Callable, Dict, List

import pytest
import yaml

from flux_engine.concordance.rule_shares import RuleSource, score_rules
from flux_engine.core.digest import digest_of_contract
from flux_engine.seam.history import history_entries_of
from flux_engine.seam.resolve import load_documents_exact
from flux_engine.stages.replay import replay
from flux_engine.stages.validate import validate
from flux_engine.stages.verify import verify
from tests.bundles import edit_flux

from ._fleet import apply_module, plan_refused, rows, run_bundle

pytestmark = pytest.mark.integration

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
RECORDED = FIXTURES / "parent-when-run-0.21.0"
RUN_ID = "7c1c59ea2a4b4ea5"
RUN_DIGEST = "sha256:9ad86e10e859ce5e9da2bdad4f9419fb51b78371cd2060f2414365b0773913b7"
CONTRACT = "subscriptions.fluid.yml"
PARENT, CHILD = "customer", "subscription_version"
MINIMUM, CONDITION = "history:min_children", "history:parent_when"
NOTE = "any one of its versions"


def _bundle(tmp_path: Path, edit: Callable[[Dict[str, Any]], None]) -> Path:
    target = tmp_path / "bundle"
    shutil.copytree(RECORDED / "bundle", target)
    edit_flux(target, edit)
    return target


def _held_alike(flux: Dict[str, Any]) -> None:
    """Every version of a customer holds one region."""
    del flux["history"][0]["tracked"]


def _by_version(target: Path) -> None:
    """The subscriptions name one version of a customer: the relationship references its primary key."""
    path = target / CONTRACT
    contract = yaml.safe_load(path.read_text("utf-8"))
    (child,) = [each for each in contract["exposes"] if each["exposeId"] == CHILD]
    (link,) = child["semantics"]["relationships"]
    link["toColumns"] = ["customer_sk"]
    _write_contract(target, contract)


def _write_contract(target: Path, contract: Dict[str, Any]) -> None:
    """Write *contract* and pin the simulation to it again."""
    path = target / CONTRACT
    path.write_text(yaml.safe_dump(contract, sort_keys=False), "utf-8")
    (exact,) = load_documents_exact(path)
    digest = digest_of_contract(exact, subject="contractDigest").value
    path = target / "simulation.flux.yml"
    document = yaml.safe_load(path.read_text("utf-8"))
    for emit in document["spec"]["emits"]:
        emit["provenance"]["contractDigest"] = digest
    path.write_text(yaml.safe_dump(document, sort_keys=False), "utf-8")


def _lines(target: Path, state: Path, run_id: str) -> Dict[str, Dict[str, Any]]:
    result = verify(target, run_id=run_id, state_dir=state)
    assert result.success, result.stdout + result.stderr
    return {line["rule"]: line for line in result.artifacts["rules"]["emits"][CHILD]}


def _entities(found: List[Dict[str, Any]], key: str) -> Dict[Any, set]:
    held: Dict[Any, set] = {}
    for row in found:
        held.setdefault(row[key], set()).add(row["subscription_id"])
    return held


def test_a_condition_on_a_column_the_versions_differ_in_is_refused(tmp_path: Path) -> None:
    target = _bundle(tmp_path, lambda flux: None)
    refused = plan_refused(target, tmp_path / "state")
    text = " ".join(refused.stderr.split())
    assert "FLX-3403" in text
    assert f"history ({CHILD}).parent.parentWhen reads 'region' of '{PARENT}'" in text
    assert f"a column that every version of '{PARENT}' holds alike" in text
    assert f"let the relationship '{PARENT}' reference the key of one version" in text
    assert "FLX-3403" in validate(target).stderr


@pytest.mark.parametrize("by_version", [False, True])
def test_each_way_out_plans_and_keeps_the_other_parents_empty(
    tmp_path: Path, by_version: bool
) -> None:
    target = _bundle(tmp_path, (lambda flux: None) if by_version else _held_alike)
    if by_version:
        _by_version(target)
    layout = run_bundle(target, tmp_path / "state")
    key = "customer_sk" if by_version else "customer_id"
    regions: Dict[Any, set] = {}
    for row in rows(layout, PARENT):
        regions.setdefault(row[key], set()).add(row["region"])
    assert all(len(found) == 1 for found in regions.values())
    holders = _entities(rows(layout, CHILD), "customer_id")
    inside = {point for point, found in regions.items() if found == {"eu"}}
    assert set(holders) == inside and len(inside) < len(regions)
    lines = _lines(target, tmp_path / "state", layout.run_id)
    for rule, parents in ((MINIMUM, inside), (CONDITION, set(regions) - inside)):
        line = lines[rule]
        assert (line["satisfied"], line["total"]) == (len(parents), len(parents))
        assert line["enforced"] and line["met"] and "note" not in line


def test_a_parent_without_a_history_is_counted_too(tmp_path: Path) -> None:
    target = tmp_path / "bundle"
    shutil.copytree(FIXTURES / "history-chain", target)

    def edit(flux: Dict[str, Any]) -> None:
        flux["history"][0]["parent"]["parentWhen"] = "region = 'eu'"

    edit_flux(target, edit)
    layout = run_bundle(target, tmp_path / "state")
    inside = sum(1 for row in rows(layout, PARENT) if row["region"] == "eu")
    lines = _lines(target, tmp_path / "state", layout.run_id)
    assert (lines[MINIMUM]["satisfied"], lines[MINIMUM]["total"]) == (inside, inside)
    assert (lines[CONDITION]["satisfied"], lines[CONDITION]["total"]) == (50 - inside, 50 - inside)


def test_a_broken_row_fails_the_line_it_breaks() -> None:
    contract = yaml.safe_load((RECORDED / "bundle" / CONTRACT).read_text("utf-8"))
    simulation = yaml.safe_load((RECORDED / "bundle" / "simulation.flux.yml").read_text("utf-8"))
    entries = simulation["extensions"]["com.agentics.flux/1"]["history"]
    # As an emit's extension holds it: the entry itself, without the emit's name.
    bound = {
        entry["emit"]: {"history": {key: value for key, value in entry.items() if key != "emit"}}
        for entry in entries
    }
    source = RuleSource(
        extension=bound[CHILD],
        histories=tuple(
            entry for emit in (PARENT, CHILD) for entry in history_entries_of(bound[emit], emit)
        ),
    )

    def customer(sk: int, point: int, region: str) -> Dict[str, Any]:
        return {"customer_sk": sk, "customer_id": point, "region": region}

    def subscription(point: int, parent: int) -> Dict[str, Any]:
        return {"subscription_id": point, "customer_id": parent}

    def found(children: List[Dict[str, Any]], *more: Dict[str, Any]) -> Dict[str, Any]:
        parents = [customer(1, 1, "eu"), customer(2, 2, "eu"), customer(3, 3, "us"), *more]
        tables = {PARENT: parents, CHILD: children}
        shares = score_rules(contract, CHILD, tables, source).shares
        return {s.rule_id: s for s in shares if s.rule_id in (MINIMUM, CONDITION)}

    def counted(share: Any) -> Any:
        return share.holds.satisfied, share.holds.total, share.met, share.note is not None

    right = [subscription(1, 1), subscription(1, 1), subscription(2, 2)]
    lines = found(right)
    assert counted(lines[MINIMUM]) == (2, 2, True, False)
    assert counted(lines[CONDITION]) == (1, 1, True, False)
    # The second customer is left with none, and the third has one.
    lines = found([subscription(1, 1), subscription(2, 3)])
    assert counted(lines[MINIMUM]) == (1, 2, False, False)
    assert counted(lines[CONDITION]) == (0, 1, False, False)
    # A subscription without a customer fills none.
    lines = found([subscription(1, 1), {"subscription_id": 2, "customer_id": None}])
    assert counted(lines[MINIMUM]) == (1, 2, False, False)
    # One version of the third customer meets the condition, so it may hold a subscription.
    lines = found([*right, subscription(3, 3)], customer(4, 3, "eu"))
    assert counted(lines[MINIMUM]) == (3, 3, True, True)
    assert counted(lines[CONDITION]) == (0, 0, True, True)


def test_a_hidden_parent_leaves_out_these_two_lines_and_no_other(tmp_path: Path) -> None:
    target = _bundle(tmp_path, _held_alike)

    def hide(flux: Dict[str, Any]) -> None:
        flux["emits"][PARENT]["hidden"] = True

    edit_flux(target, hide)
    contract = yaml.safe_load((target / CONTRACT).read_text("utf-8"))
    (child,) = [each for each in contract["exposes"] if each["exposeId"] == CHILD]
    child["contract"]["invariants"] = [
        {"id": "only_basic", "check": "plan = 'basic'", "mustBe": 0, "unit": "rows"}
    ]
    _write_contract(target, contract)
    layout = run_bundle(target, tmp_path / "state")
    result = verify(target, run_id=layout.run_id, state_dir=tmp_path / "state")
    scored = {line["rule"]: line["met"] for line in result.artifacts["rules"]["emits"][CHILD]}
    assert scored == {
        "only_basic": False,
        "history:no_gaps_no_overlap": True,
        "history:one_current": True,
    }
    assert result.exit_code == 1 and f"rule {CHILD}.only_basic" in result.stderr + result.stdout
    left_out = {line["rule"]: line["reason"] for line in result.artifacts["rules"]["notScored"]}
    assert set(left_out) == {f"{CHILD}.{MINIMUM}", f"{CHILD}.{CONDITION}"}
    assert all(f"the hidden table {PARENT};" in reason for reason in left_out.values())


@pytest.mark.parametrize("jobs", [1, 4])
def test_the_recorded_plan_replays_and_its_lines_say_how_they_counted(
    tmp_path: Path, jobs: int
) -> None:
    shutil.copytree(RECORDED, tmp_path / "run")
    target, state = tmp_path / "run" / "bundle", tmp_path / "run" / "state"
    applied = apply_module.apply(target, run_id=RUN_ID, state_dir=state, jobs=jobs)
    assert applied.success, applied.stderr
    again = replay(target, run_id=RUN_ID, assert_digest=RUN_DIGEST, state_dir=state, jobs=jobs)
    assert again.success, again.stderr
    result = verify(target, run_id=RUN_ID, state_dir=state)
    assert result.success, result.stdout + result.stderr
    lines = {line["rule"]: line for line in result.artifacts["rules"]["emits"][CHILD]}
    assert (lines[MINIMUM]["satisfied"], lines[MINIMUM]["total"]) == (35, 35)
    assert (lines[CONDITION]["satisfied"], lines[CONDITION]["total"]) == (15, 15)
    assert NOTE in lines[MINIMUM]["note"] and NOTE in lines[CONDITION]["note"]
    assert f"{CONDITION} 15 of 15 (100.00%) (" in " ".join(result.stdout.split())
