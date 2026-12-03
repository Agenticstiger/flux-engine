# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The requests ``init`` writes ask the history of a table whose contract declares a validity window.

Such a table declares exactly one natural entity, and a start and an end of its validity window that
are two columns of one ``DATE`` or ``TIMESTAMP`` type (PROFILE-REQUEST-SPEC.md section 8). The first
request, from a contract alone, asks ``history: {}`` of every such table and holds the default
weights of section 9: 1 for each other asked class, and for ``history`` the number of those classes,
or 1 when it is the only one. A request beside a bundle asks it of the tables it holds: for an exact
release, of those whose profile publishes no history, with no weights (format 1-3-0); for a private
release, of every such table, with the weights (format 1-4-0). A contract that declares no window
keeps the request it had.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Dict, Mapping

import pytest
import yaml

from flux_engine.author.replace import ask_for_history, ask_for_private_release
from flux_engine.cli._request import run_request
from flux_engine.seam.profile_request import column_domains, init_weights, request_for_contract
from flux_stats.request import (
    REQUEST_SCHEMA_URL_1_3_0,
    REQUEST_SCHEMA_URL_1_4_0,
    ProfileRequest,
    RequestColumn,
    RequestHistory,
    RequestTable,
    asked_classes,
    check_request,
    load_request_text,
    render_request,
)
from tests.overlays import ORDERS_CONTRACT

pytestmark = pytest.mark.integration

DIGEST = "sha256:" + "0" * 64
VERSIONED = Path(__file__).resolve().parents[1] / "fixtures" / "noisy-history" / "tiers.fluid.yaml"


def _versioned() -> Dict[str, Any]:
    return yaml.safe_load(VERSIONED.read_text(encoding="utf-8"))


def _expose(contract: Mapping[str, Any], expose_id: str) -> Dict[str, Any]:
    return next(entry for entry in contract["exposes"] if entry["exposeId"] == expose_id)


def _histories(request: ProfileRequest) -> Dict[str, Any]:
    return {table.expose_id: table.history for table in request.tables}


def test_the_first_request_asks_the_history_of_the_versioned_table_and_weighs_it() -> None:
    asked = request_for_contract(_versioned(), contract_digest=DIGEST)
    histories = _histories(asked)
    assert histories.pop("tier_version") == RequestHistory()
    assert set(histories.values()) == {None}
    others = [name for name in asked_classes(asked) if name != "history"]
    assert others and asked.weights == tuple(
        sorted([(name, 1) for name in others] + [("history", len(others))])
    )
    check_request(asked)
    text = render_request(asked)
    assert REQUEST_SCHEMA_URL_1_4_0 in text
    assert load_request_text(text) == asked


def test_a_contract_with_no_validity_window_keeps_its_first_request() -> None:
    contract = yaml.safe_load(ORDERS_CONTRACT.read_text(encoding="utf-8"))
    asked = request_for_contract(contract, contract_digest=DIGEST)
    assert set(_histories(asked).values()) == {None}
    assert asked.weights is None
    assert REQUEST_SCHEMA_URL_1_4_0 not in render_request(asked)


def test_a_window_without_one_natural_entity_asks_no_history() -> None:
    contract = _versioned()
    semantics = _expose(contract, "tier_version")["semantics"]
    semantics["entities"] = [e for e in semantics["entities"] if e.get("type") != "natural"]
    asked = request_for_contract(contract, contract_digest=DIGEST)
    assert set(_histories(asked).values()) == {None}
    assert asked.weights is None


def test_a_window_whose_ends_differ_in_type_asks_no_history() -> None:
    contract = _versioned()
    schema = _expose(contract, "tier_version")["contract"]["schema"]
    next(column for column in schema if column["name"] == "valid_to")["type"] = "TIMESTAMP"
    asked = request_for_contract(contract, contract_digest=DIGEST)
    assert set(_histories(asked).values()) == {None}


def test_init_request_writes_the_history_ask_from_the_contract_alone(tmp_path: Path) -> None:
    target = tmp_path / "asked.profile-request.yml"
    result = run_request(str(tmp_path / "bundle"), str(VERSIONED), str(target))
    assert result.exit_code == 0, result.stderr
    read = load_request_text(target.read_text(encoding="utf-8"))
    assert read.table("tier_version").history == RequestHistory()  # type: ignore[union-attr]
    assert dict(read.weights or ())["history"] >= 1


def _only(*classes: str) -> ProfileRequest:
    table = RequestTable(
        "lease",
        "columns" in classes,
        (
            RequestColumn("status", "category", (), ()),
            RequestColumn("valid_from", "timestamp", (), ()),
        ),
        clique_columns=("status",) if "cliques" in classes else (),
        history=RequestHistory() if "history" in classes else None,
    )
    return ProfileRequest(contract_digest=DIGEST, fractional_bits=16, tables=(table,))


def test_the_default_weights_give_the_history_at_least_half() -> None:
    assert init_weights(_only("history")) == (("history", 1),)
    assert init_weights(_only("history", "columns")) == (("columns", 1), ("history", 1))
    assert init_weights(_only("cliques", "columns", "history")) == (
        ("cliques", 1),
        ("columns", 1),
        ("history", 2),
    )
    assert init_weights(_only("columns")) is None


def _beside() -> ProfileRequest:
    """A request beside a bundle: the tables whose statistics would replace an assumption."""
    return ProfileRequest(
        contract_digest=DIGEST,
        fractional_bits=16,
        tables=(
            RequestTable("gym_member", False, (RequestColumn("member_id", "number", (), ()),)),
            RequestTable(
                "tier_version",
                False,
                (RequestColumn("tier", "category", (), ("levelHistogram/1",)),),
            ),
        ),
    )


def test_beside_an_exact_bundle_the_history_is_asked_where_the_profile_has_none() -> None:
    contract = _versioned()
    asked = ask_for_history(_beside(), contract, {"tables": {"tier_version": {}}})
    assert _histories(asked) == {"gym_member": None, "tier_version": RequestHistory()}
    assert asked.weights is None
    text = render_request(asked)
    assert REQUEST_SCHEMA_URL_1_3_0 in text and "nullCount/2" not in text
    assert load_request_text(text) == asked


def test_beside_an_exact_bundle_a_published_history_is_not_asked_again() -> None:
    profile = {"tables": {"tier_version": {"history": {"entity": ["pass_id"]}}}}
    asked = ask_for_history(_beside(), _versioned(), profile)
    assert asked == _beside()


def test_beside_a_private_bundle_the_history_ask_holds_the_weights() -> None:
    contract = _versioned()
    asked = ask_for_private_release(_beside(), contract, column_domains(contract))
    assert _histories(asked)["tier_version"] == RequestHistory()
    assert asked.weights == init_weights(asked)
    assert asked.weights is not None and dict(asked.weights)["history"] >= 1
    assert REQUEST_SCHEMA_URL_1_4_0 in render_request(asked)


def test_beside_a_private_bundle_with_no_versioned_table_no_weights_are_written() -> None:
    contract = _versioned()
    only_members = ProfileRequest(
        contract_digest=DIGEST, fractional_bits=16, tables=(_beside().tables[0],)
    )
    asked = ask_for_private_release(only_members, contract, column_domains(contract))
    assert asked.weights is None
    assert REQUEST_SCHEMA_URL_1_4_0 not in render_request(asked)


def test_beside_a_private_bundle_the_validity_test_is_the_history_s_own() -> None:
    contract = copy.deepcopy(_versioned())
    semantics = _expose(contract, "tier_version")["semantics"]
    semantics["entities"] = [e for e in semantics["entities"] if e.get("type") != "natural"]
    asked = ask_for_private_release(_beside(), contract, column_domains(contract))
    assert set(_histories(asked).values()) == {None}
    assert asked.weights is None
