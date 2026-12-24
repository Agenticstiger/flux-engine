# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim verify`` holds a run to the ``minChildren`` its contract declares (FLUID 0.7.7).

A relationship's ``minChildren`` is the contract's, and a bundle's counts entry holds it only where
its author wrote it there. A bundle that lays the children out as the foreign key's spread leaves
parents with no child, so ``verify`` reads the contract's own minimum and fails the run.
Pinned here, through ``init``, ``run`` and ``verify``:

* a relationship laid out as the foreign key's spread, whose bundle holds no minimum, fails with
  ``FLX-2124``, naming the child expose and the relationship and the contract's minimum, and
  printing no count: not the parents short of it, not a key, not a row;
* the same contract with a counted layout whose entry holds the minimum passes, and so does a run
  of a contract that declares none, which prints nothing of the check;
* the check reads the output as a child's rows per parent key: several key columns make one key,
  and a child row with a NULL key belongs to no parent;
* a parent with no child at all counts as 0 children.
"""

from __future__ import annotations

import collections
import copy
import importlib
import json
import re
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from flux_engine.concordance.integrity import link_integrity
from flux_engine.seam.keys import Relationship
from flux_engine.stages._module_checks import ModuleChecks
from flux_engine.stages.layout import RunLayout
from flux_engine.stages.run import run
from flux_engine.stages.verify import verify
from tests.author.test_children import (
    BINS,
    CONTRACT,
    NULLABLE,
    PARENTS,
    _histogram,
    _mean,
    _profile,
    _uncounted,
)
from tests.bundles import edit_flux, init_from_texts

pytestmark = pytest.mark.integration

_RELATIONSHIP = "          cardinality: many_to_one\n"
CODE = "FLX-2124"
SHOP = ("shop.fluid.yaml", "shop.profile.json")


def _published() -> Dict[str, Any]:
    """A profile whose histogram of children per parent has a class of none."""
    return _profile([_histogram(BINS, PARENTS, 1000), _mean(5000, 1000)])


def _declaring_required(value: str) -> str:
    """The shop contract whose relationship declares ``minChildren: <value>``."""
    return CONTRACT.replace(_RELATIONSHIP, f"{_RELATIONSHIP}          minChildren: {value}\n")


def _with_minimum_counted(bundle: Path, minimum: int) -> None:
    """Write *minimum* into the bundle's counts entry, the class of none left with no weight.

    The entry is the one ``init`` wrote from the profile; what its author adds is the floor and
    the weights with the childless class's share moved to the next class.
    """

    def edit(block: Dict[str, Any]) -> None:
        (entry,) = block["counts"]
        weights = [Decimal(weight) for weight in entry["children"]["binWeights"]]
        weights[1] += weights[0]
        weights[0] = Decimal(0)
        entry["children"]["binWeights"] = [str(weight) for weight in weights]
        entry["minChildren"] = minimum

    edit_flux(bundle, edit)


def _declaring_nullable(value: str) -> str:
    """The shop contract whose foreign key may be NULL and whose relationship declares ``minChildren``."""
    return NULLABLE.replace(_RELATIONSHIP, f"{_RELATIONSHIP}          minChildren: {value}\n")


def _ran(
    tmp_path: Path, contract: str, profile: Dict[str, Any], counted: int = 0
) -> Tuple[Path, str]:
    """``init`` and ``run`` *contract* over *profile* in *tmp_path*; the bundle and the run's id.

    With *counted* above 0 the bundle's counts entry is given that minimum before the run.
    """
    result = init_from_texts(tmp_path, contract, copy.deepcopy(profile), SHOP)
    assert result.exit_code == 0, result.stderr
    if counted:
        _with_minimum_counted(tmp_path / "bundle", counted)
    outcome = run(tmp_path / "bundle", state_dir=tmp_path / "state", profile=tmp_path / SHOP[1])
    assert outcome.success, outcome.stderr
    return tmp_path / "bundle", str(outcome.artifacts["plan"]["run_id"])


def _verified(tmp_path: Path, bundle: Path, run_id: str, **more: Any) -> Any:
    return verify(
        bundle,
        run_id=run_id,
        state_dir=tmp_path / "state",
        allow_declared_baseline_drift=True,
        profile=tmp_path / SHOP[1],
        **more,
    )


def _orders(tmp_path: Path, run_id: str) -> List[str]:
    path = tmp_path / "state" / "runs" / run_id / "emits" / "orders.ndjson"
    return [line for line in path.read_text(encoding="utf-8").splitlines() if line]


def _check_lines(result: Any) -> List[str]:
    return [line for line in result.stdout.splitlines() if "minChildren" in line]


def _spread_run(tmp_path: Path, minimum: str = "1") -> Tuple[Path, str]:
    """A run whose relationship ``init`` lays out as the foreign key's spread, with no minimum written."""
    profile = _uncounted(_published())
    return _ran(tmp_path, _declaring_nullable(minimum), profile)


def test_a_spread_layout_that_leaves_a_parent_childless_fails_verify(tmp_path: Path) -> None:
    bundle, run_id = _spread_run(tmp_path)
    result = _verified(tmp_path, bundle, run_id)
    assert result.exit_code == 1
    assert result.error_code == CODE
    assert result.artifacts["minChildrenConformance"]["ok"] is False
    assert result.artifacts["minChildrenConformance"]["code"] == CODE
    (problem,) = result.artifacts["minChildrenConformance"]["problems"]
    assert problem == (
        "orders.order_to_customer: the output leaves a parent with fewer children than "
        "the contract's minChildren 1"
    )
    assert problem in result.stderr
    assert f"  minChildren: {problem}" in result.stdout.splitlines()
    # Some parent of the output has no order, and the number of them is said nowhere.
    seen = collections.Counter(json.loads(line)[1] for line in _orders(tmp_path, run_id))
    short = sum(1 for key in range(1, 1001) if seen.get(key, 0) < 1)
    assert short > 0
    assert not re.search(rf"(?<![0-9]){short}(?![0-9])", result.stderr)
    assert not re.search(rf"(?<![0-9]){short}(?![0-9])", "\n".join(_check_lines(result)))


def test_the_failure_names_the_relationship_and_the_minimum_and_no_count(tmp_path: Path) -> None:
    bundle, run_id = _spread_run(tmp_path, "2")
    result = _verified(tmp_path, bundle, run_id)
    assert result.error_code == CODE
    (problem,) = result.artifacts["minChildrenConformance"]["problems"]
    # Every digit the message holds is the contract's minimum.
    assert re.findall(r"\d+", problem) == ["2"]
    # Nothing of the run's counts is added: the one line the check prints holds only that digit.
    lines = _check_lines(result)
    assert len(lines) == 1 and re.findall(r"\d+", lines[0]) == ["2"]
    assert set(result.artifacts["minChildrenConformance"]) == {"ok", "code", "problems"}


def test_a_counted_layout_that_holds_the_minimum_passes(tmp_path: Path) -> None:
    bundle, run_id = _ran(tmp_path, _declaring_required("1"), _published(), counted=1)
    result = _verified(tmp_path, bundle, run_id)
    assert result.exit_code == 0, result.stderr
    assert result.error_code is None
    # The counts entry's own rule line reads the minimum; the contract check adds nothing.
    assert "  minChildren: " not in result.stdout
    assert "minChildrenConformance" not in result.artifacts


def test_a_contract_with_no_minimum_prints_nothing_of_the_check(tmp_path: Path) -> None:
    bundle, run_id = _ran(tmp_path, NULLABLE, _uncounted(_published()))
    result = _verified(tmp_path, bundle, run_id)
    assert result.exit_code == 0, result.stderr
    assert result.error_code is None
    assert "minChildren" not in result.stdout + result.stderr
    assert "minChildrenConformance" not in result.artifacts


def test_a_minimum_of_zero_prints_nothing_of_the_check(tmp_path: Path) -> None:
    bundle, run_id = _ran(tmp_path, _declaring_nullable("0"), _uncounted(_published()))
    result = _verified(tmp_path, bundle, run_id)
    assert result.exit_code == 0, result.stderr
    assert "minChildrenConformance" not in result.artifacts


# ---------------------------------------------------------------------------
# What the check counts: whole keys, NULLs apart, a parent with no child as 0
# ---------------------------------------------------------------------------


def _link(minimum: int, columns: Tuple[str, ...] = ("a",)) -> Relationship:
    return Relationship(
        name="child_to_parent",
        source="child",
        target="parent",
        from_columns=columns,
        to_columns=columns,
        cardinality="many_to_one",
        join_type="inner",
        min_children=minimum,
    )


def _checks(link: Relationship, child: List[List[Any]], parent: List[List[Any]]) -> ModuleChecks:
    names = list(link.from_columns)
    return ModuleChecks(links=(link_integrity(link, names, child, names, parent),))


def _short(checks: ModuleChecks) -> List[Tuple[str, str]]:
    return [(each.child, each.name) for each in checks.below_minimum()]


def test_a_parent_with_no_child_counts_as_none() -> None:
    checks = _checks(_link(1), [[1], [1], [2]], [[1], [2], [3]])
    assert _short(checks) == [("child", "child_to_parent")]


def test_every_parent_at_the_minimum_holds() -> None:
    checks = _checks(_link(2), [[1], [1], [2], [2], [3], [3], [3]], [[1], [2], [3]])
    assert _short(checks) == []


def test_a_minimum_of_none_is_never_short() -> None:
    assert _short(_checks(_link(0), [[1]], [[1], [2]])) == []


def test_a_child_row_with_a_null_key_belongs_to_no_parent() -> None:
    # Two rows of the child hold NULL: the one parent still has a single child, not three.
    checks = _checks(_link(2), [[1], [None], [None]], [[1]])
    assert _short(checks) == [("child", "child_to_parent")]


def test_several_key_columns_are_one_key() -> None:
    link = _link(1, ("a", "b"))
    child = [[1, "x"], [1, "y"], [2, "x"]]
    # Parent (2, "y") has no child, though both its columns appear in the child rows.
    short = _checks(link, child, [[1, "x"], [1, "y"], [2, "x"], [2, "y"]])
    assert _short(short) == [("child", "child_to_parent")]
    whole = _checks(link, child, [[1, "x"], [1, "y"], [2, "x"]])
    assert _short(whole) == []


def test_a_parent_that_repeats_its_key_by_version_is_not_counted() -> None:
    link = _link(1)
    names = ["a"]
    found = link_integrity(link, names, [[1]], names, [[1], [2]], parent_versioned=True)
    assert ModuleChecks(links=(found,)).below_minimum() == []


def test_the_integrity_document_does_not_carry_the_minimum() -> None:
    checks = _checks(_link(3), [[1]], [[1]])
    assert checks.links[0].min_children == 3
    assert "minChildren" not in json.dumps(checks.artifact())


# ---------------------------------------------------------------------------
# A run that breaks the minimum fails wherever a run is judged
# ---------------------------------------------------------------------------


def _ship_lines(tmp_path: Path, bundle: Path, run_id: str) -> List[Any]:
    """The lines ``ship`` fails the run on: the module checks it forms, through ``line_failures``.

    A full ``ship`` commits every emit's rows to a Merkle tree before it gates, which takes minutes
    for this shop, so the test takes ``ship``'s own two steps after the decisions: the failed lines
    (:func:`~flux_engine.stages._scorecard.line_failures`) and the gate they feed
    (:func:`~flux_engine.stages.ship._gate_on_lines`).
    """
    from flux_engine.stages._module_checks import module_checks
    from flux_engine.stages._scorecard import line_failures

    layout = RunLayout.for_state_dir(tmp_path / "state", run_id)
    receipt = json.loads(layout.receipt_path.read_text(encoding="utf-8"))
    plan = json.loads(layout.plan_path.read_text(encoding="utf-8"))
    module = module_checks(bundle, layout, receipt, plan, artifacts_ok=True)
    return line_failures(module, None, None)


def test_a_spread_layout_that_leaves_a_parent_childless_is_not_met(tmp_path: Path) -> None:
    bundle, run_id = _spread_run(tmp_path)
    result = _verified(tmp_path, bundle, run_id)
    assert result.exit_code == 1
    assert result.artifacts["scorecard"]["met"] is False
    # The same line is printed once: the scorecard's own failure lines, not a second leg.
    problem = result.artifacts["minChildrenConformance"]["problems"][0]
    assert result.stderr.splitlines().count(problem) == 1
    assert result.stdout.splitlines().count(f"  minChildren: {problem}") == 1


def test_a_run_that_holds_the_minimum_is_met(tmp_path: Path) -> None:
    bundle, run_id = _ran(tmp_path, _declaring_required("1"), _published(), counted=1)
    result = _verified(tmp_path, bundle, run_id)
    assert result.exit_code == 0, result.stderr
    assert result.artifacts["scorecard"]["met"] is True
    assert _ship_lines(tmp_path, bundle, run_id) == []


def test_a_run_below_the_minimum_is_withheld_by_ship(tmp_path: Path) -> None:
    from flux_engine.stages.ship import GateAction, GateDecision, _gate_on_lines

    bundle, run_id = _spread_run(tmp_path)
    failed = _ship_lines(tmp_path, bundle, run_id)
    (each,) = failed
    assert (each.kind, each.expose_id) == ("rules", "orders")
    assert each.line == (
        "orders.order_to_customer: the output leaves a parent with fewer children than "
        "the contract's minChildren 1"
    )
    decisions = {
        name: GateDecision(action=GateAction.EMIT, expose_id=name, checks=())
        for name in ("customer", "orders")
    }
    gated = _gate_on_lines(decisions, failed)
    assert gated["orders"].withheld
    assert not gated["customer"].withheld


def test_update_golden_refuses_a_run_below_the_minimum_and_says_why(tmp_path: Path) -> None:
    bundle, run_id = _spread_run(tmp_path)
    result = verify(
        bundle,
        run_id=run_id,
        state_dir=tmp_path / "state",
        allow_declared_baseline_drift=True,
        profile=tmp_path / SHOP[1],
        update_golden=True,
        reason="x",
    )
    assert result.exit_code == 1
    assert result.error_code == CODE
    problem = (
        "orders.order_to_customer: the output leaves a parent with fewer children than "
        "the contract's minChildren 1"
    )
    assert problem in result.artifacts["golden"]["problems"]
    assert result.artifacts["golden"]["updated"] is False
    assert result.artifacts["minChildrenConformance"]["code"] == CODE
    assert problem in result.stderr


def test_the_code_is_reported_only_when_the_minimum_is_the_only_failing_leg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle, run_id = _spread_run(tmp_path)
    verify_module = importlib.import_module("flux_engine.stages.verify")

    monkeypatch.setattr(
        verify_module, "run_conformance_vectors", lambda *_a, **_k: (1, ["vector failed"])
    )
    result = _verified(tmp_path, bundle, run_id)
    assert result.exit_code == 1
    assert result.error_code is None
    # The check still says what it found.
    assert result.artifacts["minChildrenConformance"]["ok"] is False


# ---------------------------------------------------------------------------
# A relationship the check cannot read is said, never failed
# ---------------------------------------------------------------------------


def test_a_parent_that_repeats_its_key_by_version_is_said_not_to_be_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import flux_engine.stages._module_checks as module_checks

    planned = module_checks.PlannedLink
    monkeypatch.setattr(module_checks, "PlannedLink", lambda link, _versioned: planned(link, True))
    bundle, run_id = _spread_run(tmp_path)
    result = _verified(tmp_path, bundle, run_id)
    assert result.exit_code == 0, result.stderr
    assert result.error_code is None
    assert "minChildrenConformance" not in result.artifacts
    (sentence,) = result.artifacts["minChildrenNotChecked"]
    assert sentence == (
        "orders.order_to_customer: minChildren 1 not checked: its parent customer "
        "repeats its key by version"
    )
    assert f"  minChildren: {sentence}" in result.stdout.splitlines()


def test_a_relationship_whose_rows_cannot_be_read_fails_and_its_minimum_is_said_unchecked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import flux_engine.stages._module_checks as module_checks

    def unreadable(layout: Any, expose_id: str) -> Any:
        raise OSError("gone")

    monkeypatch.setattr(module_checks, "link_integrity_columns", lambda *_a, **_k: None)
    monkeypatch.setattr(module_checks, "_read_rows", unreadable)
    bundle, run_id = _spread_run(tmp_path)
    result = _verified(tmp_path, bundle, run_id)
    assert (result.exit_code, result.error_code) == (1, "FLX-8001")
    assert "orders.order_to_customer: the rows of orders" in result.stderr
    (sentence,) = result.artifacts["minChildrenNotChecked"]
    assert sentence == (
        "orders.order_to_customer: minChildren 1 not checked: its rows cannot be read"
    )


def test_a_contract_with_no_minimum_says_nothing_of_a_check_it_did_not_make(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import flux_engine.stages._module_checks as module_checks

    planned = module_checks.PlannedLink
    monkeypatch.setattr(module_checks, "PlannedLink", lambda link, _versioned: planned(link, True))
    bundle, run_id = _ran(tmp_path, NULLABLE, _uncounted(_published()))
    result = _verified(tmp_path, bundle, run_id)
    assert "minChildrenNotChecked" not in result.artifacts


def test_a_fidelity_refusal_keeps_its_code_when_a_parent_is_short_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refusal's code is the one verify gave before this check existed, so it outranks FLX-2124."""
    verify_module = importlib.import_module("flux_engine.stages.verify")

    bundle, run_id = _spread_run(tmp_path)
    monkeypatch.setattr(verify_module, "_refusal_code", lambda *_a, **_k: "FLX-5037")
    result = _verified(tmp_path, bundle, run_id)
    assert result.exit_code == 1
    assert result.artifacts["minChildrenConformance"]["code"] == CODE
    assert result.error_code == "FLX-5037"


def test_the_golden_path_ranks_a_refusal_above_a_short_parent_as_verify_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    verify_module = importlib.import_module("flux_engine.stages.verify")

    bundle, run_id = _spread_run(tmp_path)
    monkeypatch.setattr(verify_module, "_refusal_code", lambda *_a, **_k: "FLX-5037")
    result = _verified(tmp_path, bundle, run_id, update_golden=True, reason="intended")
    assert result.exit_code == 1
    assert result.artifacts["minChildrenConformance"]["code"] == CODE
    assert result.error_code == "FLX-5037"


def test_a_fidelity_leg_that_fails_without_refusing_leaves_no_code_for_a_short_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fidelity failure is another failing leg: the run gets the code it had before this check."""
    verify_module = importlib.import_module("flux_engine.stages.verify")

    bundle, run_id = _spread_run(tmp_path)
    failed = {
        "status": "failed",
        "reference": "profile",
        "detail": "a property is outside its margin",
        "refusals": [],
    }
    monkeypatch.setattr(verify_module, "_fidelity_leg", lambda *_a, **_k: {"orders": failed})
    result = _verified(tmp_path, bundle, run_id)
    assert result.exit_code == 1
    assert result.artifacts["minChildrenConformance"]["code"] == CODE
    assert result.error_code is None


def test_the_verdict_code_ranks_a_refusal_above_a_short_parent() -> None:
    from flux_engine.stages.verify import _verdict_code

    assert _verdict_code(None, False, "FLX-5037", CODE) == "FLX-5037"
    assert _verdict_code(None, False, None, CODE) == CODE
    assert _verdict_code(None, True, "FLX-5037", CODE) == "FLX-2114"
    assert _verdict_code("FLX-2110", True, "FLX-5037", CODE) == "FLX-2110"
