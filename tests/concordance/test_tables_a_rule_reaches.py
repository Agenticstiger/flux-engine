# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The tables ``verify`` loads for a rule are the tables the rule reaches.

``verify`` reads the rows of :func:`tables_needed` and scores a rule on them. A table that a rule reaches
and that is not loaded has no rows, so the rule is scored against nothing: a count of a parent's children
is 0. Two witnesses that do not use the checker's own list say what a rule reaches:

* the evaluator, over every value of the extension vectors: the tables it opens;
* the syntax tree, over every rule in the bundles of ``tests/fixtures``, each rule on its own, so that no
  other rule of the table loads what one of them needs.
"""

from __future__ import annotations

import copy
from dataclasses import fields, is_dataclass
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Optional, Set, Tuple

import pytest

from flux_engine.concordance.rule_shares import tables_needed
from flux_engine.expr2 import Model, Rows, Side, check, parse
from flux_engine.expr2.ast import Children, Column
from flux_engine.expr2.ast import Path as LinkPath
from flux_engine.expr2.rules import aggregate_tree
from flux_engine.generator.rules import model_from_contract
from flux_engine.seam.resolve import load_documents_exact
from tests.expr2.support import EXTENSION_VECTORS, load, models_of, normal, rows_of

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
NAMESPACE = "com.agentics.flux/1"
VECTORS = load(EXTENSION_VECTORS)
MODELS = models_of(VECTORS)


class _Opened(Dict[str, Any]):
    """The rows by table, and the names of the tables that were opened."""

    def __init__(self, tables: Mapping[str, Any]) -> None:
        super().__init__(tables)
        self.names: Set[str] = set()

    def __getitem__(self, name: str) -> Any:
        self.names.add(name)
        return super().__getitem__(name)


def _evaluated() -> List[Dict[str, Any]]:
    return [each for each in map(normal, VECTORS["vectors"]) if each.get("eval")]


@pytest.mark.parametrize("vector", _evaluated(), ids=lambda each: str(each["id"]))
def test_an_evaluation_opens_no_table_the_checker_does_not_name(vector: Dict[str, Any]) -> None:
    model = MODELS[vector["model"]]
    parsed = parse(vector["text"], side=vector["side"])
    checked = check(
        parsed,
        model,
        vector["expose"],
        position=vector["position"],
        target=vector["target"],
    )
    for case in vector["eval"]:
        rows: Rows = rows_of(VECTORS, MODELS, case["data"])
        rows.tables = opened = _Opened(rows.tables)
        checked.evaluate(rows.row(vector["expose"], int(case["row"])))
        assert opened.names <= checked.exposes


def test_the_vectors_open_a_table_no_column_of_which_is_read() -> None:
    """Without one, the test above would pass on a list made from the columns a text reads."""
    found = 0
    for vector in _evaluated():
        parsed = parse(vector["text"], side=vector["side"])
        place = {"position": vector["position"], "target": vector["target"]}
        checked = check(parsed, MODELS[vector["model"]], vector["expose"], **place)
        read = {vector["expose"], *(each.expose for each in checked.reads)}
        rows: Rows = rows_of(VECTORS, MODELS, vector["eval"][0]["data"])
        rows.tables = opened = _Opened(rows.tables)
        checked.evaluate(rows.row(vector["expose"], int(vector["eval"][0]["row"])))
        found += bool(opened.names - read)
    assert found


def _reached(node: Any, model: Model, scope: str) -> Set[str]:
    """The tables the syntax tree *node*, read on a row of *scope*, leads to."""
    found: Set[str] = set()
    if isinstance(node, (Column, LinkPath)):
        steps = node.parts[:-1] if isinstance(node, LinkPath) else (node.relationship,)
        current = scope
        for step in steps:
            if step is not None:
                current = model.exposes[current].links[step].target
                found.add(current)
        return found
    inner = scope
    if is_dataclass(node):
        parts = [getattr(node, each.name) for each in fields(node)]
        collection = next((each for each in parts if isinstance(each, Children)), None)
        if collection is not None:
            inner = collection.expose
            found.add(inner)
    else:
        parts = list(node) if isinstance(node, tuple) else []
    for part in parts:
        found |= _reached(part, model, inner)
    return found


def _bundles() -> Iterator[Tuple[Path, Dict[str, Any], Dict[str, Any]]]:
    """Each contract of the fixtures with the extension of the simulation beside it."""
    for path in sorted(FIXTURES.rglob("*.fluid.yml")):
        simulation = path.parent / "simulation.flux.yml"
        if simulation.is_file():
            (document,) = load_documents_exact(simulation)
            for contract in load_documents_exact(path):
                yield path, contract, document.get("extensions", {}).get(NAMESPACE, {})


def _alone(contract: Dict[str, Any], expose_id: str, rule: Optional[Any]) -> Dict[str, Any]:
    """The contract whose *expose_id* has *rule* and no other."""
    single = copy.deepcopy(contract)
    for expose in single["exposes"]:
        if expose["exposeId"] == expose_id:
            expose["contract"]["invariants"] = [] if rule is None else [rule]
    return single


def _rules() -> Iterator[Tuple[str, Any]]:
    """Every rule of the fixtures: what the test hands to ``verify``'s list, and the tables it reaches."""
    for path, contract, flux in _bundles():
        folder = path.parent.relative_to(FIXTURES)
        histories = [entry["emit"] for entry in flux.get("history", ())]
        for expose in contract.get("exposes", ()):
            name = expose["exposeId"]
            model = model_from_contract(contract, open_to=frozenset(histories) - {name})
            for rule in expose["contract"].get("invariants") or ():
                texts = [str(rule[key]) for key in ("check", "expr", "when") if key in rule]
                trees = [parse(text, side=Side.CORE).tree for text in texts]
                counted: Set[Tuple[str, str]] = set()
                if "aggregate" in rule:
                    trees.append(aggregate_tree(rule["aggregate"]).tree)
                    counted.add((rule["aggregate"]["from"], rule["aggregate"]["via"]))
                reached = {name}.union(*(_reached(tree, model, name) for tree in trees))
                given = (_alone(contract, name, rule), name, None, frozenset(counted), histories)
                yield f"{folder}:{name}.{rule['id']}", (given, reached)
            for rule in (flux.get("emits", {}).get(name) or {}).get("rules") or ():
                texts = [str(rule[key]) for key in ("check", "expr", "when") if key in rule]
                language = rule["language"]
                trees = [parse(text, side=Side.FLUX, language=language).tree for text in texts]
                reached = {name}.union(*(_reached(tree, model, name) for tree in trees))
                given = (
                    _alone(contract, name, None),
                    name,
                    {"rules": [rule]},
                    frozenset(),
                    histories,
                )
                yield f"{folder}:{name}.{rule['id']}", (given, reached)


RULES = dict(_rules())


@pytest.mark.parametrize("rule", sorted(RULES))
def test_a_rule_alone_loads_the_tables_it_reaches(rule: str) -> None:
    (contract, expose_id, extension, counted, histories), reached = RULES[rule]
    needed = tables_needed(contract, expose_id, extension, counted=counted, histories=histories)
    assert needed == reached


def test_the_fixtures_hold_a_rule_of_each_way_to_reach_a_table() -> None:
    """Without a count that reads no column, the test above would not have found the fault it is for."""
    forms = {"aggregate": 0, "count": 0, "path": 0}
    for (contract, expose_id, _, counted, _), reached in RULES.values():
        (expose,) = [each for each in contract["exposes"] if each["exposeId"] == expose_id]
        rules = expose["contract"]["invariants"]
        forms["aggregate"] += bool(counted)
        forms["count"] += any(
            each.get("aggregate", {}).get("function") == "count"
            and "filter" not in each["aggregate"]
            for each in rules
        )
        forms["path"] += not counted and len(reached) > 1
    assert all(forms.values()), forms
