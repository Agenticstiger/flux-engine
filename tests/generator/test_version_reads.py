# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The columns every version of an entity holds alike (ADR 0017 section 8).

A column is alike when the rules that set it read only what is alike, so the set is the least one
closed under the rules. It is compared here with repeated passes over every column, on random rule
sets, and a chain of rules is worked out with a number of looks that grows with its length.
"""

from __future__ import annotations

import random
from types import SimpleNamespace
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Set, Tuple

import pytest

from flux_engine.generator import version_reads
from flux_engine.generator.rules import (
    FORM_DEPENDENCY,
    FORM_DERIVE,
    FORM_DURATION,
    PlannedRule,
    RulePlan,
)
from flux_engine.seam.asof import AsOfEntry

pytestmark = pytest.mark.unit


class _Plan:
    """What the comparison reads of a history's emit."""

    def __init__(
        self,
        columns: Sequence[Tuple[str, bool, Optional[str]]],
        rules: Sequence[PlannedRule],
        base: Sequence[str],
        asof: Sequence[AsOfEntry] = (),
        extra: Sequence[str] = (),
    ) -> None:
        self.rows = 10
        self.base = frozenset(base)
        self.columns = tuple(
            SimpleNamespace(
                column=SimpleNamespace(name=name, required=required),
                statistics=SimpleNamespace(null_fraction=nulls),
            )
            for name, required, nulls in columns
        )
        order = [name for rule in rules for name in rule.determines]
        self.rules = RulePlan(
            contract_id=None,
            expose_id="h",
            model=None,  # type: ignore[arg-type]
            rules=tuple(rules),
            order=tuple(dict.fromkeys([*order, *extra])),
            asof=tuple(asof),
        )

    def column_plan(self, name: str) -> Any:
        return next(item for item in self.columns if item.column.name == name)


@pytest.fixture
def carried(monkeypatch: pytest.MonkeyPatch) -> Dict[str, Optional[FrozenSet[str]]]:
    """A history of two versions whose plan is a :class:`_Plan`; what a rule falls back on, by id."""
    found: Dict[str, Optional[FrozenSet[str]]] = {}
    pick = SimpleNamespace(entities=1, entry=SimpleNamespace(versions=None))
    monkeypatch.setattr(version_reads, "history_pick_of", lambda plan: pick)
    monkeypatch.setattr(version_reads, "largest_count", lambda entities, rows, versions: 2)
    monkeypatch.setattr(version_reads, "readable_without_asof", lambda plan, keys: plan.base)
    monkeypatch.setattr(RulePlan, "carried_from", lambda self, rule: found.get(rule.id))
    return found


def _worked_out(plan: _Plan) -> FrozenSet[str]:
    return version_reads._Versions({"h": plan}, None, ()).alike("h")  # type: ignore[arg-type, dict-item]


def _by_passes(plan: _Plan) -> FrozenSet[str]:
    """The same set by passes over every column until one changes nothing."""
    rules = plan.rules

    def never_null(name: str) -> bool:
        column = plan.column_plan(name)
        return column.column.required or (
            column.statistics.null_fraction is None and name not in rules.determined
        )

    def keeps_the_first(rule: PlannedRule) -> bool:
        if rule.form != FORM_DERIVE or not rule.previous or rule.target is not None:
            return False
        names = rules.carried_from(rule)
        return names is not None and any(plan.column_plan(n).column.required for n in names)

    def derived_alike(rule: PlannedRule, held: Set[str]) -> bool:
        if rule.form != FORM_DERIVE or rule.summary is not None or rule.windowed:
            return False
        if rule.previous and rules.carried_from(rule) is None:
            return False
        return all(rules.asof_date(path[0]) in (None, *held) for path in rule.paths)

    def set_alike(column: str, held: Set[str]) -> bool:
        found = [rule for rule in rules.rules_of(column) if not keeps_the_first(rule)]
        if any(rule.target is not None or not set(rule.reads) <= held for rule in found):
            return False
        if any(rule.form == FORM_DEPENDENCY for rule in found):
            return all(rule.null_rows is None for rule in found) and all(
                name in held and never_null(name) for rule in found for name in rule.from_columns
            )
        if column not in rules.covers_every_row:
            return False
        if plan.column_plan(column).statistics.null_fraction is not None and any(
            rule.paths for rule in rules.rules_of(column)
        ):
            return False
        return all(derived_alike(rule, held) for rule in found)

    held = set(plan.base)
    grew = True
    while grew:
        grew = False
        for column in sorted(set(rules.determined) - held):
            if set_alike(column, held):
                held.add(column)
                grew = True
    return frozenset(held)


def _random_plan(rng: random.Random, carried: Dict[str, Optional[FrozenSet[str]]]) -> _Plan:
    names = [f"c{index}" for index in range(rng.randint(3, 9))]
    base = ["key", "date"]
    every = [*names, *base]
    columns = [(name, rng.random() < 0.6, "0.1" if rng.random() < 0.15 else None) for name in every]

    def some(most: int) -> Tuple[str, ...]:
        return tuple(rng.sample(every, rng.randint(0, most)))

    rules: List[PlannedRule] = []
    for index in range(rng.randint(1, 12)):
        rule_id = f"r{index}"
        form = rng.choice([FORM_DERIVE] * 6 + [FORM_DEPENDENCY, FORM_DURATION, "check-other"])
        if form == FORM_DEPENDENCY:
            rules.append(
                PlannedRule(
                    id=rule_id,
                    form=form,
                    text="",
                    from_columns=some(2),
                    to_columns=tuple(rng.sample(names, rng.randint(1, 2))),
                    null_rows=None if rng.random() < 0.85 else 1,  # type: ignore[arg-type]
                    by_layout=rng.random() < 0.05,
                )
            )
            continue
        if rng.random() < 0.3:
            carried[rule_id] = frozenset(some(2))
        else:
            carried.pop(rule_id, None)
        rules.append(
            PlannedRule(
                id=rule_id,
                form=form,
                text="",
                column=None if form == "check-other" else rng.choice(names),
                when="w" if rng.random() < 0.15 else None,
                reads=some(2),
                paths=(
                    tuple((rng.choice(["plain", "dated", "late"]),) for _ in range(2))
                    if rng.random() < 0.25
                    else ()
                ),
                previous=rng.random() < 0.15,
                windowed=rng.random() < 0.04,
                summary=("child", "link") if rng.random() < 0.04 else None,
                target="5" if rng.random() < 0.04 else None,
                duration=object() if form == FORM_DURATION else None,  # type: ignore[arg-type]
            )
        )
    asof = [AsOfEntry("h", "dated", "date"), AsOfEntry("h", "late", rng.choice(every))]
    extra = [name for name in names if rng.random() < 0.05]
    return _Plan(columns, rules, rng.sample(base, rng.randint(1, 2)), asof, extra)


def test_the_alike_columns_are_those_repeated_passes_find(
    carried: Dict[str, Optional[FrozenSet[str]]],
) -> None:
    rng = random.Random(11)
    grown = 0
    for _ in range(600):
        plan = _random_plan(rng, carried)
        expected = _by_passes(plan)
        assert _worked_out(plan) == expected, plan.rules.rules
        grown += len(expected - plan.base) > 1
    assert grown > 50, "the rule sets have to reach past the first step"


def test_a_chain_against_the_order_of_names_takes_looks_in_step_with_its_length(
    carried: Dict[str, Optional[FrozenSet[str]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    length = 400
    names = [f"c{index:03d}" for index in range(length)]
    rules = [
        PlannedRule(id=f"r{name}", form=FORM_DERIVE, text="", column=name, reads=(read,))
        for name, read in zip(names, [*names[1:], "key"], strict=True)
    ]
    plan = _Plan([(name, True, None) for name in [*names, "key"]], rules, ["key"])
    looks: List[str] = []
    set_alike = version_reads._set_alike

    def counted(plan: Any, column: str, *rest: Any) -> bool:
        looks.append(column)
        return set_alike(plan, column, *rest)

    monkeypatch.setattr(version_reads, "_set_alike", counted)

    assert _worked_out(plan) == {*names, "key"}
    assert len(looks) <= 3 * length
