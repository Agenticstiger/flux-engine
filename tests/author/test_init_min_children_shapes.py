# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""What ``fluxsim init`` writes for a contract's ``minChildren`` in the shapes around the layout.

Pinned here: a table the minimum would leave with no column of its own keeps its foreign key's
layout and says why; a column a copy sets does not count as one the table declares; the weights
a minimum rewrites, of the whole entry and of each group given a column, rest on an assumption;
and a parent that is a reference expose takes no minimum and says so.
"""

from __future__ import annotations

import collections
import copy
import json
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, List

import pytest
import yaml

from flux_engine.author import bundle
from flux_engine.stages.plan import plan
from flux_engine.stages.run import run
from tests.bundles import init_from_texts

from . import test_init_children_given as given
from .test_association_init import CONTRACT as CLUBS
from .test_association_init import NAMES as CLUB_NAMES
from .test_association_init import _profile as _club_profile
from .test_association_init import _rowless as _club_rowless
from .test_children import BINS, CONTRACT, NAMESPACE, PARENTS, _histogram, _mean, _profile

pytestmark = pytest.mark.integration

_RELATIONSHIP = "          cardinality: many_to_one\n"
SHOP = ("shop.fluid.yaml", "shop.profile.json")

#: A histogram whose class of 1 to 4 children holds the minimum of 2 inside it.
_STRADDLING = (["0", "1", "5", "20"], [100, 600, 300])


def _declaring(value: str) -> str:
    """The shop contract whose relationship declares ``minChildren: <value>``."""
    return CONTRACT.replace(_RELATIONSHIP, f"{_RELATIONSHIP}          minChildren: {value}\n")


def _silent() -> Dict[str, Any]:
    """A profile that publishes nothing of the relationship."""
    found = _profile([_histogram(BINS, PARENTS, 1000)])
    found["relationships"] = []
    return found


def _published() -> Dict[str, Any]:
    """A profile whose histogram of children per parent has a class of none, none structural."""
    return _profile([_histogram(BINS, PARENTS, 1000), _mean(5000, 1000)])


def _written(tmp_path: Path, contract: str, profile: Dict[str, Any]) -> Any:
    return init_from_texts(tmp_path, contract, copy.deepcopy(profile), SHOP)


def _counts(tmp_path: Path) -> List[Dict[str, Any]]:
    text = (tmp_path / "bundle" / "simulation.flux.yml").read_text(encoding="utf-8")
    block: Dict[str, Any] = yaml.safe_load(text)["extensions"][NAMESPACE]
    found: List[Dict[str, Any]] = block.get("counts", [])
    return found


def _planned(tmp_path: Path, profile: str) -> None:
    outcome = plan(
        tmp_path / "bundle",
        state_dir=tmp_path / "state",
        profile=tmp_path / profile,
        kernel="0.2.0",
        stage=False,
    )
    assert outcome.success, outcome.stderr


def _simulation(tmp_path: Path) -> Dict[str, Any]:
    text = (tmp_path / "bundle" / "simulation.flux.yml").read_text(encoding="utf-8")
    found: Dict[str, Any] = yaml.safe_load(text)
    return found


def _straddling() -> Dict[str, Any]:
    edges, counts = _STRADDLING
    return _profile([_histogram(edges, counts, 1000), _mean(5000, 1000)])


def _keyless(contract: str) -> str:
    """*contract* whose ``orders`` has the foreign key alone, no key of its own."""
    keyed = "        - { name: order_id, type: INT, required: true }\n"
    entity = "        - { name: order, type: primary, expr: order_id }\n"
    assert keyed in contract and entity in contract
    text = contract.replace(keyed, "").replace(entity, "")
    return text.replace("      entities:\n      relationships:", "      relationships:")


def _pointers(tmp_path: Path) -> Dict[str, Any]:
    register = _simulation(tmp_path)["extensions"][NAMESPACE]["parameters"]
    return {item["pointer"]: item for item in register}


def _counts_of(tmp_path: Path) -> List[Dict[str, Any]]:
    found: List[Dict[str, Any]] = _simulation(tmp_path)["extensions"][NAMESPACE]["counts"]
    return found


def _public(contract: str, expose: str) -> str:
    """*contract* whose expose *expose* is classified public, as a reference published whole must be."""
    marker = f"  - exposeId: {expose}\n    kind: table\n"
    assert marker in contract
    return contract.replace(marker, f"{marker}    policy: {{ classification: Public }}\n", 1)


def _published_parent(profile: Dict[str, Any], table: str, column: str, rows: int) -> None:
    """Move *table* of *profile* under ``references``, published whole with *rows* rows."""
    from flux_stats.profile import SCHEMA_URL_1_3_0

    profile["_schemaURL"] = SCHEMA_URL_1_3_0
    profile["disclosureRules"]["none"] = {}
    del profile["tables"][table]
    profile.setdefault("references", {})[table] = {
        "disclosure": "none",
        "columns": [column],
        "rows": [[str(key)] for key in range(1, rows + 1)],
    }


def test_a_child_table_the_minimum_would_leave_with_no_column_keeps_its_key_and_says_so(
    tmp_path: Path,
) -> None:
    keyed = "        - { name: order_id, type: INT, required: true }\n"
    entity = "        - { name: order, type: primary, expr: order_id }\n"
    contract = _declaring("1").replace(keyed, "").replace(entity, "")
    contract = contract.replace("      entities:\n      relationships:", "      relationships:")
    profile = _silent()
    del profile["tables"]["orders"]["columns"]["order_id"]
    result = init_from_texts(tmp_path, contract, profile, SHOP)
    assert result.exit_code == 0, result.stderr
    assert _counts(tmp_path) == []
    assert "orders.order_to_customer" in result.stdout
    assert "minChildren 1 is not laid out" in result.stdout
    assert "no column of its own" in result.stdout
    _planned(tmp_path, SHOP[1])


def test_a_link_table_whose_association_is_declined_is_not_written_for_its_minimum(
    tmp_path: Path,
) -> None:
    # Both parents' row counts are assumptions, so no association is written, and the table then
    # declares no column of its own.
    contract = CLUBS.replace(_RELATIONSHIP, f"{_RELATIONSHIP}          minChildren: 1\n")
    profile = _club_rowless(_club_profile(means=False))
    profile["relationships"] = []
    for table, column in (("club", "club_id"), ("member", "member_id")):
        del profile["tables"][table]["rowCount"]
        profile["tables"][table]["columns"][column] = {"domain": "number"}
    result = init_from_texts(tmp_path, contract, profile, CLUB_NAMES)
    assert result.exit_code == 0, result.stderr
    assert "No association is written" in result.stdout
    assert "would not be written" in result.stdout
    # The first side holds the table up; the second would leave it nothing to declare.
    assert [item["relationship"] for item in _counts(tmp_path)] == ["membership_to_member"]


def test_a_column_a_copy_sets_does_not_count_as_one_the_table_declares(tmp_path: Path) -> None:
    from .test_init_copied_pick import CONTRACT as LENDING
    from .test_init_copied_pick import FILES as LENDING_FILES
    from .test_init_copied_pick import _profile as lending_profile

    keyless = LENDING.replace("        - { name: loan_id, type: INT, required: true }\n", "")
    keyless = keyless.replace("        - { name: loan, type: primary, expr: loan_id }\n", "")
    keyless = keyless.replace(
        "      entities:\n      relationships:\n        - name: borrower",
        "      relationships:\n        - name: borrower",
    )
    declared = keyless.replace(
        "          to: member\n          fromColumns: [member_id]\n          toColumns: [member_id]\n          cardinality: many_to_one\n",
        "          to: member\n          fromColumns: [member_id]\n          toColumns: [member_id]\n          cardinality: many_to_one\n          minChildren: 1\n",
    )
    assert declared != keyless
    profile = lending_profile()
    del profile["tables"]["loan"]["columns"]["loan_id"]
    profile["relationships"] = []
    result = init_from_texts(tmp_path, declared, profile, LENDING_FILES)
    assert result.exit_code == 0, result.stderr
    assert "loan.borrower: minChildren 1 is not laid out" in result.stdout
    assert "no column of its own" in result.stdout
    outcome = plan(
        tmp_path / "bundle",
        state_dir=tmp_path / "state",
        profile=tmp_path / LENDING_FILES[1],
        kernel="0.2.0",
        stage=False,
    )
    assert outcome.success, outcome.stderr


def test_an_entry_that_holds_the_minimum_alone_goes_when_its_table_is_not_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Were the table's check to miss that the entry leaves it no column, the entry is still
    # taken back with the table: it is among what the layout wrote.
    monkeypatch.setattr(bundle, "_declares_otherwise", lambda *args: True)
    profile = _silent()
    del profile["tables"]["orders"]["columns"]["order_id"]
    result = init_from_texts(tmp_path, _keyless(_declaring("1")), profile, SHOP)
    assert result.exit_code == 0, result.stderr
    assert _counts(tmp_path) == []
    emits = _simulation(tmp_path)["extensions"][NAMESPACE]["emits"]
    assert "orders" not in emits


def test_the_weights_given_a_column_follow_the_minimum_too(tmp_path: Path) -> None:
    # Customers by their orders: 0, 1 to 2, 3 to 9. The minimum of 1 drops the class of none.
    profile = given._profile([given._ungrouped(), given._by_segment()])
    result = given._init(tmp_path, profile)
    assert result.exit_code == 0, result.stderr
    plain = given._entry(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    declared = given.CONTRACT.replace(_RELATIONSHIP, f"{_RELATIONSHIP}          minChildren: 1\n")
    result = given._init(other, profile, declared)
    assert result.exit_code == 0, result.stderr
    entry = given._entry(other)
    assert entry["minChildren"] == 1
    assert entry["children"]["binWeights"][0] == "0"
    assert plain["children"]["binWeights"][0] != "0"
    for name, weights in entry["childrenGiven"].items():
        shares = [Fraction(text) for text in weights]
        assert shares[0] == 0 and sum(shares) == 1, name
    assert "orders.order_to_customer" in result.stdout
    assert "below it are dropped" in result.stdout
    document = yaml.safe_load((other / "bundle" / "simulation.flux.yml").read_text())
    pointers = {item["pointer"]: item for item in document["extensions"][NAMESPACE]["parameters"]}
    weights_at = "/extensions/com.agentics.flux~11/counts/0/childrenGiven/business"
    assert pointers[weights_at]["source"] == "assumption"


def test_a_group_with_no_weight_above_the_minimum_takes_the_whole_entry_s_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(given.SEGMENTS, "business", (1500, [1500, 0, 0]))
    profile = given._profile([given._ungrouped(), given._by_segment()])
    declared = given.CONTRACT.replace(_RELATIONSHIP, f"{_RELATIONSHIP}          minChildren: 1\n")
    result = given._init(tmp_path, profile, declared)
    assert result.exit_code == 0, result.stderr
    entry = _counts_of(tmp_path)[0]
    assert entry["childrenGiven"]["business"] == entry["children"]["binWeights"]
    register = _pointers(tmp_path)
    base = "/extensions/com.agentics.flux~11/counts/0/childrenGiven/"
    assert register[base + "business"]["source"] == "assumption"
    assert "takes the weights of the whole entry" in register[base + "business"]["reason"]
    assert "takes the weights of the whole entry" not in register[base + "personal"]["reason"]


def test_a_group_that_lost_a_class_the_whole_entry_did_not_is_assumed_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The entry as a whole has no parent of no children; one segment has them all.
    monkeypatch.setitem(given.SEGMENTS, "business", (1500, [1500, 0, 0]))
    profile = given._profile([given._histogram(given.EDGES, [0, 2000, 2000]), given._by_segment()])
    declared = given.CONTRACT.replace(_RELATIONSHIP, f"{_RELATIONSHIP}          minChildren: 1\n")
    result = given._init(tmp_path, profile, declared)
    assert result.exit_code == 0, result.stderr
    register = _pointers(tmp_path)
    base = "/extensions/com.agentics.flux~11/counts/0/childrenGiven/"
    assert register[base + "business"]["source"] == "assumption"
    assert "takes the weights of the whole entry" in register[base + "business"]["reason"]
    assert "classes of children per parent below it are dropped" in result.stdout
    # The entry's own weights lost nothing, so they keep the profile's citation.
    whole = "/extensions/com.agentics.flux~11/counts/0/children/binWeights"
    assert not [
        pointer
        for pointer, item in register.items()
        if pointer.startswith(whole) and item["source"] == "assumption"
    ]


def test_the_weights_the_minimum_rewrote_are_assumed_and_not_the_profile_s(tmp_path: Path) -> None:
    result = _written(tmp_path, _declaring("2"), _straddling())
    assert result.exit_code == 0, result.stderr
    document = yaml.safe_load((tmp_path / "bundle" / "simulation.flux.yml").read_text())
    register = document["extensions"][NAMESPACE]["parameters"]
    by_pointer = {item["pointer"]: item for item in register}
    weights = by_pointer["/extensions/com.agentics.flux~11/counts/0/children/binWeights"]
    assert weights["source"] == "assumption"
    assert "minChildren" in weights["reason"]


def test_a_minimum_inside_a_class_keeps_the_class_and_drops_the_ones_below(tmp_path: Path) -> None:
    result = _written(tmp_path, _declaring("2"), _straddling())
    assert result.exit_code == 0, result.stderr
    (entry,) = _counts(tmp_path)
    weights = [Fraction(text) for text in entry["children"]["binWeights"]]
    assert weights[0] == 0
    assert sum(weights) == 1
    assert abs(weights[1] - Fraction(600, 900)) < Fraction(1, 10**6)
    assert entry["minChildren"] == 2
    # The class of none was populated in the profile: init says the classes below were dropped.
    assert "orders.order_to_customer" in result.stdout
    assert "below it are dropped" in result.stdout
    outcome = run(tmp_path / "bundle", state_dir=tmp_path / "state", profile=tmp_path / SHOP[1])
    assert outcome.success, outcome.stderr
    run_id = outcome.artifacts["plan"]["run_id"]
    rows = (tmp_path / "state" / "runs" / run_id / "emits" / "orders.ndjson").read_text(
        encoding="utf-8"
    )
    seen = collections.Counter(json.loads(line)[1] for line in rows.splitlines() if line)
    assert all(seen.get(key, 0) >= 2 for key in range(1, 1001))


def test_a_parent_that_is_a_reference_expose_takes_no_minimum_and_says_so(tmp_path: Path) -> None:
    profile = _silent()
    _published_parent(profile, "customer", "customer_id", 1000)
    result = _written(tmp_path, _public(_declaring("1"), "customer"), profile)
    assert result.exit_code == 0, result.stderr
    assert _counts(tmp_path) == []
    assert "orders.order_to_customer" in result.stdout
    assert "minChildren 1 is not laid out: its parent is a reference expose" in result.stdout
    # The foreign key keeps the layout it has: no counted layout sets it.
    assert "picking a catalogue row uniformly" in result.stdout
    assert "passed over because the counted layout" not in result.stdout
    _planned(tmp_path, SHOP[1])


def test_a_link_table_with_a_reference_side_takes_no_minimum_on_either_side(
    tmp_path: Path,
) -> None:
    contract = CLUBS.replace(_RELATIONSHIP, f"{_RELATIONSHIP}          minChildren: 1\n")
    profile = _club_profile()
    profile["relationships"] = []
    _published_parent(profile, "club", "club_id", 30)
    result = init_from_texts(tmp_path, _public(contract, "club"), profile, CLUB_NAMES)
    assert result.exit_code == 0, result.stderr
    text = (tmp_path / "bundle" / "simulation.flux.yml").read_text(encoding="utf-8")
    block = yaml.safe_load(text)["extensions"][NAMESPACE]
    assert "counts" not in block and "associations" not in block
    assert "membership.membership_to_club: minChildren 1 is not laid out" in result.stdout
    assert "its parent is a reference expose" in result.stdout
    assert "membership.membership_to_member: minChildren 1 is not laid out" in result.stdout
    assert "no column of its own" in result.stdout
    _planned(tmp_path, CLUB_NAMES[1])


def test_a_history_parent_that_drops_a_populated_class_says_so_and_cites_its_weights(
    tmp_path: Path,
) -> None:
    from .test_history_init import CONTRACT as PLANS
    from .test_history_init import _bins as history_bins
    from .test_history_init import _entries as history_entries
    from .test_history_init import _init as history_init
    from .test_history_parent import _with_accounts

    relationship = "          cardinality: many_to_one\n"
    text = PLANS.read_text(encoding="utf-8").replace(
        relationship, f"{relationship}          minChildren: 1\n", 1
    )
    profile = _with_accounts()
    # 50 of the 400 accounts have no plan, and the contract asks for one each.
    profile["relationships"][0]["statistics"][0] = history_bins(
        ["0", "1", "2", "3", "6"], [50, 150, 120, 80], 400
    )
    result = history_init(tmp_path, profile, text)
    (entry,) = history_entries(tmp_path)
    parent = entry["parent"]
    assert parent["minChildren"] == 1 and parent["children"]["binWeights"][0] == "0"
    assert "the classes of children per parent below it are dropped" in result.stdout
    simulation = (tmp_path / "bundle" / "simulation.flux.yml").read_text(encoding="utf-8")
    register = yaml.safe_load(simulation)["extensions"][NAMESPACE]["parameters"]
    found = {item["pointer"]: item for item in register}
    weights = found["/extensions/com.agentics.flux~11/history/0/parent/children/binWeights"]
    assert weights["source"] == "assumption"
    # Weights the minimum leaves as they were rest on the profile.
    assert "/extensions/com.agentics.flux~11/history/0/parent/children/bins" not in {
        pointer for pointer, item in found.items() if item["source"] == "assumption"
    }
