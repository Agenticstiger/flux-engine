# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A version row's link reads the row its stored key names (ADR 0017 section 6).

A foreign key of a history that is not its parent's is carried: every version stores the key the
entity's first version picked. What reads through the link on a later version follows the stored key,
whoever reads: a rule of the history, a rule of a child that crosses it, a copy, and a column drawn
``given`` a column of the linked row. Each test compares what was read with a join of the written rows.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Sequence, Tuple

import pytest

from flux_engine.generator import columns
from flux_engine.generator.history import HistoryBinding
from flux_engine.generator.relations import RelationReader, reads_carried_key
from flux_engine.generator.rows import GeneratorPlan, generate_row_slice, generate_rows

from ._history_plans import plans_of
from .test_history_asof import (
    ASOF,
    EMIT,
    ENTITIES,
    INVOICES,
    ROWS,
    contract,
    date_range,
    entry_of,
    rows_of,
    valid_row,
)
from .test_history_layout import _column, _expose, _primary, _rel, root_for
from .test_rules_over_links import _by_both_paths

pytestmark = pytest.mark.unit

AGENTS = 7
OWN = {"id": "code_then", "derive": "code_then", "expr": "agent.a_code"}
CHILD = {
    "id": "agent_then",
    "language": "flux-expr/2",
    "derive": "agent_then",
    "expr": "sub.agent.a_code",
}
#: Sets ``tone`` on some versions only, so it is no carried column: the others draw it on their own row.
TONED = {"id": "toned", "derive": "tone", "expr": "'c'", "when": "plan = 'b'"}
TONES = {
    "given": "agent.a_kind",
    "levelWeightsGiven": {
        "red": {"r": "1", "b": "0", "c": "0"},
        "blue": {"r": "0", "b": "1", "c": "0"},
    },
}


def plans_with(
    *,
    invariants: Sequence[Mapping[str, Any]] = (),
    child: Sequence[Mapping[str, Any]] = (),
    toned: bool = False,
    shared: bool = False,
    dated: bool = False,
    linked_rows: bool = True,
    agent: Mapping[str, Any] = {},
) -> Dict[str, GeneratorPlan]:
    """The history whose versions name an agent, and the invoice that names the history.

    *invariants* are the history's rules and *child* the invoice's. *toned* adds a column drawn given
    the agent's kind, *shared* a copy of the agent's code, *dated* the invoice's as-of entry, and
    *agent* the statistics of the foreign key.
    """
    document = contract(priced=False)
    version, invoice = document["exposes"]
    del invoice["contract"]["invariants"]
    version["contract"]["schema"] += [
        _column("v_agent", "INT", False),
        _column("code_then", "INT", False),
        *([_column("tone", "STRING", False)] if toned else []),
        *([_column("a_code", "INT", False)] if shared else []),
    ]
    version["contract"]["invariants"] = [dict(rule) for rule in invariants]
    rest = {"sharedColumns": ["a_code"]} if shared else {}
    version["semantics"]["relationships"] = [_rel("agent", "agent", ["v_agent"], ["a_id"], **rest)]
    invoice["contract"]["schema"].append(_column("agent_then", "INT", False))
    document["exposes"].append(
        _expose(
            "agent",
            [
                _column("a_id", "INT"),
                _column("a_code", "INT"),
                _column("a_kind", "STRING"),
            ],
            _primary("agent", "a_id"),
        )
    )
    codes = {"range": {"min": "1", "max": "9999"}}
    declared: Dict[str, Tuple[Dict[str, Any], int]] = {
        EMIT: (
            {
                "plan": {"levels": {"a": "1", "b": "0", "c": "0"}},
                "region": {"levels": {"n": "0.5", "s": "0.5"}},
                "price": {"range": {"min": "1", "max": "9"}},
                "code_then": codes,
                **({"v_agent": dict(agent)} if agent else {}),
                **({"tone": TONES} if toned else {}),
            },
            ROWS,
        ),
        "invoice": ({"i_date": date_range("DATE"), "agent_then": codes}, INVOICES),
        "agent": (
            {"a_code": codes, "a_kind": {"levels": {"red": "0.5", "blue": "0.5"}}},
            AGENTS,
        ),
    }
    held = entry_of()

    def rules_for(expose_id: str) -> Dict[str, Any]:
        return {
            "history": (held,) if expose_id == EMIT else (),
            "asof": (ASOF,) if dated and expose_id == "invoice" else (),
            "history_emits": (EMIT,),
            "flux_rules": [dict(rule) for rule in child] if expose_id == "invoice" else None,
            "copies": shared,
        }

    binding = {
        EMIT: HistoryBinding(held, ENTITIES, "valid_from", "valid_to", linked_rows=linked_rows)
    }
    return plans_of(document, declared, binding, emit=EMIT, rules_for=rules_for)


def agents(plans: Mapping[str, GeneratorPlan]) -> Dict[Any, Dict[str, Any]]:
    return {row["a_id"]: row for row in rows_of(plans, "agent")}


def later(plans: Mapping[str, GeneratorPlan]) -> int:
    """How many versions are not their entity's first."""
    versions = rows_of(plans, EMIT)
    return len(versions) - len({row["sub_id"] for row in versions})


def test_every_version_stores_the_key_its_first_version_picked() -> None:
    plans = plans_with(invariants=[OWN])
    assert later(plans) > 0
    keys: Dict[Any, set[Any]] = {}
    for row in rows_of(plans, EMIT):
        keys.setdefault(row["sub_id"], set()).add(row["v_agent"])
    assert all(len(held) == 1 for held in keys.values())
    assert len(set.union(*keys.values())) > 1


DRAWS = {
    "uniform": {},
    "declared": {"range": {"min": "1", "max": str(AGENTS)}},
    "null": {"nullFraction": "0.3"},
}


@pytest.mark.parametrize("draw", sorted(DRAWS))
def test_a_rule_of_the_history_reads_the_agent_the_stored_key_names(draw: str) -> None:
    plans = plans_with(invariants=[OWN], agent=DRAWS[draw])
    held = agents(plans)
    versions = rows_of(plans, EMIT)
    assert any(row["v_agent"] is None for row in versions) == (draw == "null")
    for row in versions:
        expected = None if row["v_agent"] is None else held[row["v_agent"]]["a_code"]
        assert row["code_then"] == expected


@pytest.mark.parametrize("dated", [False, True], ids=["the-key", "as-of"])
def test_a_rule_of_a_child_reads_the_agent_the_versions_stored_key_names(dated: bool) -> None:
    plans = plans_with(child=[CHILD], dated=dated)
    held = agents(plans)
    versions: Dict[Any, List[Dict[str, Any]]] = {}
    for row in rows_of(plans, EMIT):
        versions.setdefault(row["sub_id"], []).append(row)
    read = 0
    for invoice in rows_of(plans, "invoice"):
        chain = versions[invoice["i_sub"]]
        found = valid_row(chain, invoice["i_date"], "nextStart") if dated else chain[0]
        expected = None if found is None else held[found["v_agent"]]["a_code"]
        assert invoice["agent_then"] == expected
        read += found is not None
    assert read > 0


def test_a_copy_through_the_link_is_the_stored_keys() -> None:
    plans = plans_with(shared=True)
    held = agents(plans)
    for row in rows_of(plans, EMIT):
        assert row["a_code"] == held[row["v_agent"]]["a_code"]


def test_a_column_drawn_on_each_version_is_given_the_agent_the_stored_key_names() -> None:
    plans = plans_with(toned=True, invariants=[TONED])
    held = agents(plans)
    drawn = [row for row in rows_of(plans, EMIT) if row["plan"] != "b"]
    assert {row["tone"] for row in drawn} == {"r", "b"}
    for row in drawn:
        assert row["tone"] == {"red": "r", "blue": "b"}[held[row["v_agent"]]["a_kind"]]


# -- one answer, whatever path makes it ------------------------------------------------------------


def _every_reader(**options: Any) -> Dict[str, GeneratorPlan]:
    return plans_with(invariants=[OWN], child=[CHILD], shared=True, dated=True, **options)


@pytest.mark.parametrize("toned", [False, True])
def test_the_column_path_is_the_per_row_path(monkeypatch: pytest.MonkeyPatch, toned: bool) -> None:
    plans = plans_with(
        invariants=[OWN, *([TONED] if toned else [])], child=[CHILD], shared=True, toned=toned
    )
    root = root_for()
    for expose_id in (EMIT, "invoice"):
        plan = plans[expose_id]
        by_columns, by_rows, _ = _by_both_paths(
            monkeypatch, lambda plan=plan: generate_rows(plan, root=root)
        )
        assert by_columns == by_rows, expose_id


@pytest.mark.parametrize("chunk", [5, 4096])
def test_a_slice_is_the_whole_tables_slice(monkeypatch: pytest.MonkeyPatch, chunk: int) -> None:
    plans, root = _every_reader(), root_for()
    whole = {name: generate_rows(plans[name], root=root) for name in (EMIT, "invoice")}
    monkeypatch.setattr(columns, "CHUNK_ROWS", chunk)
    for name, rows in whole.items():
        for start, stop in ((0, 1), (3, 4), (5, 35)):
            made = generate_row_slice(plans[name], start, stop, root=root_for())
            assert made == rows[start:stop], name


def test_the_picks_read_ahead_are_the_picks_read_one_by_one() -> None:
    plan, root = plans_with(invariants=[OWN])[EMIT], root_for()
    rows = [11, 0, 3, 35, 4, 5]
    single, ahead = RelationReader(root), RelationReader(root)
    expected = [single.parent_row(plan, "agent", row) for row in rows]
    taken = ahead.parent_rows_at(plan, "agent", rows)
    assert taken is not None and taken.tolist() == expected
    assert ahead.parents_ahead(plan, "agent", rows) == expected
    assert [ahead.parent_row(plan, "agent", row) for row in rows] == expected


# -- the plan --------------------------------------------------------------------------------------


def test_a_key_nothing_reads_through_leaves_the_plan_as_it_was() -> None:
    plan = plans_with()[EMIT]
    assert not reads_carried_key(plan)
    assert plan.digest() == plans_with(linked_rows=False)[EMIT].digest()


def test_a_carried_column_given_the_agent_leaves_the_plan_as_it_was() -> None:
    # It is drawn on the first version alone, whose pick is the stored key's.
    plans = plans_with(toned=True)
    held = agents(plans)
    assert not reads_carried_key(plans[EMIT])
    for row in rows_of(plans, EMIT):
        assert row["tone"] == {"red": "r", "blue": "b"}[held[row["v_agent"]]["a_kind"]]


def test_a_plan_recorded_before_reads_the_version_rows_own_pick() -> None:
    before, after = _every_reader(linked_rows=False), _every_reader()
    assert not reads_carried_key(before[EMIT]) and reads_carried_key(after[EMIT])
    assert before[EMIT].digest() != after[EMIT].digest()
    held = agents(before)
    versions = rows_of(before, EMIT)
    assert any(row["code_then"] != held[row["v_agent"]]["a_code"] for row in versions)
    # Only what is read through the link moves.
    for mine, theirs in zip(versions, rows_of(after, EMIT), strict=True):
        for name in set(mine) - {"code_then", "a_code"}:
            assert mine[name] == theirs[name], name
