# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A fidelity block's ``relationships`` against the contract, and what the verifier says of them.

ADR 0011, amendment of 2026-11-18, decisions 1 and 9. The contract answers a ``relationships``
entry (its FLUID relationships, its invariants, the parent's columns) through
:func:`~flux_engine.concordance.relations.relations_from_contract`. The statistics themselves
need the parent's synthetic rows, so the profile path records each as outside with its reason,
and the slice path refuses the block (``FLX-5039``). A block that declares none is untouched.
"""

from __future__ import annotations

import copy
from typing import Any, Dict, List, Mapping

import pytest

from flux_engine.concordance.compiler import CompiledFidelity, compile_fidelity
from flux_engine.concordance.errors import FLX_5039
from flux_engine.concordance.relations import ContractRelations, relations_from_contract
from flux_engine.concordance.verifier import (
    OUTSIDE,
    RELATIONSHIP_NOT_COMPARED,
    ClearProfile,
    ClearStatistic,
    relationship_outcomes,
    relationship_statistic_ids,
    slice_refusal,
)
from flux_stats.fidelity import RelationsSchema
from flux_stats.profile import parse_profile
from tests.stats.profiles import profile_from_rows

from .conftest import build_committed, build_expose

pytestmark = pytest.mark.unit

TOLERANCE = {"type": "distance", "measure": "totalVariation", "max": "0.1"}
ENTRY: Dict[str, Any] = {
    "relationship": "market",
    "rules": [
        {"rule": "amount_is_positive", "tolerance": TOLERANCE},
        {"rule": "amount_is_small", "tolerance": TOLERANCE},
    ],
    "expressions": [
        {
            "expression": {"ratio": {"column": "amount", "parent": "base_amount"}},
            "bins": ["0", "1", "2", "4"],
            "tolerance": TOLERANCE,
        },
        {
            "expression": {"difference": {"column": "aborted_at", "parent": "opened_at"}},
            "bins": ["0", "86400000", "864000000"],
            "tolerance": TOLERANCE,
        },
    ],
}


def _contract(vectors: Mapping[str, Any]) -> Dict[str, Any]:
    """The vectors' contract with a parent expose, a relationship to it and two invariants."""
    contract = copy.deepcopy(dict(vectors["contract"]))
    (child,) = contract["exposes"]
    child["contract"]["invariants"] = [
        {"id": "amount_is_positive", "check": "amount > 0"},
        {"id": "amount_is_small", "check": "amount <= 8"},
    ]
    child["semantics"] = {
        "relationships": [
            {
                "name": "market",
                "to": "market_dim",
                "fromColumns": ["market"],
                "toColumns": ["code"],
                "cardinality": "many_to_one",
            }
        ]
    }
    contract["exposes"].append(
        {
            "exposeId": "market_dim",
            "kind": "table",
            "contract": {
                "schema": [
                    {"name": "code", "type": "STRING", "required": True},
                    {"name": "base_amount", "type": "DECIMAL(18,4)"},
                    {"name": "opened_at", "type": "TIMESTAMP"},
                ]
            },
        }
    )
    return contract


def _compiled(vectors: Mapping[str, Any], document: Mapping[str, Any]) -> CompiledFidelity:
    """The vectors' block with ``ENTRY`` added, compiled against the contract that answers it."""
    declared = copy.deepcopy(dict(document))
    declared["contract"] = _contract(vectors)
    declared["extension"]["fidelity"]["relationships"] = [copy.deepcopy(ENTRY)]
    return compile_fidelity(
        contract=declared["contract"],
        emit=declared["emit"],
        extension=declared["extension"],
        expose=build_expose(declared),
    )


# ---------------------------------------------------------------------------
# The contract's side
# ---------------------------------------------------------------------------


def test_the_contract_answers_a_relationship_and_its_invariants(
    vectors: Mapping[str, Any],
) -> None:
    relations = relations_from_contract(_contract(vectors), "recovery_moment")
    assert isinstance(relations, RelationsSchema)
    assert relations.invariant_ids == {"amount_is_positive", "amount_is_small"}
    found = relations.relationship("market")
    assert found is not None and found.to == "market_dim"
    assert dict(found.parent_column_types) == {
        "base_amount": "DECIMAL(18,4)",
        "code": "STRING",
        "opened_at": "TIMESTAMP",
    }
    assert relations.relationship("nowhere") is None


def test_an_expose_the_contract_lacks_answers_nothing(vectors: Mapping[str, Any]) -> None:
    relations = relations_from_contract(_contract(vectors), "nowhere")
    assert relations == ContractRelations()
    assert relations.relationship("market") is None and relations.invariant_ids == frozenset()


@pytest.mark.parametrize(
    "damage",
    [
        pytest.param(lambda child: child.pop("semantics"), id="no-semantics"),
        pytest.param(lambda child: child["semantics"].update(relationships="x"), id="not-a-list"),
        pytest.param(
            lambda child: child["semantics"].update(relationships=[{"name": "market", "to": "no"}]),
            id="a-parent-the-contract-lacks",
        ),
        pytest.param(
            lambda child: child["semantics"].update(relationships=["x", {"to": "market_dim"}]),
            id="entries-that-are-no-relationship",
        ),
    ],
)
def test_a_contract_that_cannot_answer_a_relationship_does_not_raise(
    vectors: Mapping[str, Any], damage: Any
) -> None:
    contract = _contract(vectors)
    damage(contract["exposes"][0])
    relations = relations_from_contract(contract, "recovery_moment")
    assert relations.relationship("market") is None


# ---------------------------------------------------------------------------
# The verifier's side
# ---------------------------------------------------------------------------


def test_every_declared_statistic_has_its_own_stable_row(
    vectors: Mapping[str, Any], document: Mapping[str, Any]
) -> None:
    compiled = _compiled(vectors, document)
    rows = relationship_outcomes(compiled.block)
    assert [row.property_id for row in rows] == [
        "relationship:market:rule:amount_is_positive",
        "relationship:market:rule:amount_is_small",
        "relationship:market:expression:0",
        "relationship:market:expression:1",
    ]
    assert relationship_statistic_ids(compiled.block) == tuple(row.property_id for row in rows)
    for row in rows:
        assert (row.outcome, row.reason, row.margin, row.epsilon) == (
            OUTSIDE,
            RELATIONSHIP_NOT_COMPARED,
            None,
            None,
        )
        assert row.groups == () and not row.within and not row.censored
        assert dict(row.tolerance) == TOLERANCE
    assert [row.kind.value for row in rows] == [
        "levelHistogram",
        "levelHistogram",
        "marginalHistogram",
        "marginalHistogram",
    ]
    assert rows[0].described == "relationship market, rule amount_is_positive"
    assert rows[2].described == "relationship market, ratio of amount and base_amount"
    assert rows[3].columns == ("aborted_at", "opened_at")


def test_a_block_without_relationships_has_no_such_row(
    compiled: CompiledFidelity, committed_rows: List[Dict[str, Any]]
) -> None:
    assert relationship_outcomes(compiled.block) == ()
    assert slice_refusal(compiled.block) is None
    evaluation = ClearProfile(
        compiled=compiled,
        profile=parse_profile(profile_from_rows(committed_rows, compiled)),
        synthetic_rows=committed_rows,
    ).evaluate()
    assert len(evaluation.outcomes) == len(compiled.properties)
    assert evaluation.within


def test_the_profile_path_fails_the_run_as_any_property_outside_does(
    vectors: Mapping[str, Any],
    document: Mapping[str, Any],
    committed_rows: List[Dict[str, Any]],
) -> None:
    compiled = _compiled(vectors, document)
    profile = parse_profile(profile_from_rows(committed_rows, compiled))
    evaluation = ClearProfile(
        compiled=compiled, profile=profile, synthetic_rows=committed_rows
    ).evaluate()
    declared = [outcome.property_id for outcome in evaluation.outcomes[: len(compiled.properties)]]
    assert all(outcome.within for outcome in evaluation.outcomes[: len(compiled.properties)])
    assert declared == [entry.property_id for entry in compiled.properties]
    assert [outcome.property_id for outcome in evaluation.outside] == list(
        relationship_statistic_ids(compiled.block)
    )
    assert not evaluation.within, "four statistics left uncompared make the run fail"
    assert evaluation.refusals == (), "outside is a verdict, not a refusal"
    assert evaluation.censored == ()


def test_the_slice_path_refuses_the_block_before_it_compares_anything(
    vectors: Mapping[str, Any],
    document: Mapping[str, Any],
    committed_rows: List[Dict[str, Any]],
) -> None:
    compiled = _compiled(vectors, document)
    refusal = slice_refusal(compiled.block)
    assert refusal is not None and refusal.code == FLX_5039.code == "FLX-5039"
    assert "a committed slice holds one table" in refusal.reason
    assert "market" in refusal.reason
    committed = build_committed(document, compiled)
    evaluation = ClearStatistic(
        compiled=compiled, committed=committed, synthetic_rows=committed_rows
    ).evaluate()
    assert evaluation.refusals == (refusal,)
    assert evaluation.outcomes == () and evaluation.refused and not evaluation.within


def test_the_digests_do_not_depend_on_who_hands_over_the_relations(
    vectors: Mapping[str, Any], document: Mapping[str, Any], compiled: CompiledFidelity
) -> None:
    """A block that declares none is parsed, and digested, as it was."""
    explicit = compile_fidelity(
        contract=document["contract"],
        emit=document["emit"],
        extension=document["extension"],
        expose=build_expose(document),
        relations=ContractRelations(),
    )
    assert (explicit.h, explicit.g) == (compiled.h, compiled.g)
    assert explicit.block == compiled.block
    assert compiled.block.relationships == ()
