# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The statistics a block declares over a relationship: counted on the run's rows and compared.

The counts are held to DuckDB's, cell by cell, over rows with every case a joined row can be. The
comparison then passes on a profile of those counts and fails when one link moves, one value moves
or the profile states another share.
"""

from __future__ import annotations

import copy
from typing import Any, Callable, Dict, List, Mapping

import pytest

from flux_engine.concordance.decoded import DecodedRows
from flux_engine.concordance.joined import JoinedCount, coverage_notes, refused_before_a_run
from flux_engine.concordance.verifier import (
    CENSORED,
    OUTSIDE,
    WITHIN,
    ClearProfile,
    FidelityEvaluation,
    Refusal,
)
from flux_stats.errors import FluxError
from flux_stats.profile import parse_profile

from . import joined_world as garden

pytest.importorskip("duckdb")

pytestmark = pytest.mark.unit

RULE = "relationship:plot:rule:within_price"
GUIDED = "relationship:plot:rule:guided_within_price"
SOIL = "relationship:plot:rule:soil_follows_plot"
RATIO = "relationship:plot:expression:0"
DAYS = "relationship:plot:expression:1"
MONEY = "relationship:plot:expression:2"


def _cells(found: Any) -> Dict[str, Any]:
    cells = {}
    for name, entry in found.counts.items():
        assert isinstance(entry, JoinedCount), entry
        cells[name] = entry.statistic.level_counts or entry.statistic.bin_counts
        assert entry.statistic.k == sum(cells[name])
        assert entry.statistic.k + sum(count for _, count in entry.left_out) == entry.rows
    return cells


def _decoded(rows: garden.Rows) -> DecodedRows:
    names = list(rows[0])
    return DecodedRows(names, [[row[name] for name in names] for row in rows])


@pytest.mark.parametrize("seed", range(12))
def test_every_cell_is_the_one_duckdb_counts(seed: int) -> None:
    visits, plots = garden.world(seed)
    expected = garden.oracle(visits, plots)
    held = garden.compiled()
    assert _cells(garden.counted(held, visits, plots)) == expected
    assert _cells(garden.counted(held, _decoded(visits), _decoded(plots))) == expected


@pytest.mark.parametrize("seed", range(4))
def test_where_every_row_joins_a_rule_counts_what_its_share_counts(seed: int) -> None:
    """The share ``verify`` reports covers every row, so the two agree on the rows that join."""
    from flux_engine.concordance.rule_shares import rule_shares, stored_rows_of
    from flux_engine.generator.rules import model_from_contract

    visits, plots = garden.world(seed)
    keys = {(row["garden"], row["plot_no"]) for row in plots}
    joining = [row for row in visits if (row["garden"], row["plot_no"]) in keys]
    model = model_from_contract(garden.contract())
    shares = rule_shares(
        garden.contract(),
        "visit",
        {
            name: stored_rows_of(model, name, _decoded(rows))
            for name, rows in (("visit", joining), ("plot", plots))
        },
    )
    held = {share.rule_id: (share.holds.violating, share.holds.satisfied) for share in shares}
    cells = _cells(garden.counted(garden.compiled(), joining, plots))
    for name in (RULE, GUIDED, SOIL):
        assert cells[name] == held[name.rpartition(":")[2]]


def test_the_random_tables_hold_every_case() -> None:
    """The oracle compares nothing it never meets, so the tables must hold each case."""
    visits, plots = garden.world(0)
    keys = {(row["garden"], row["plot_no"]) for row in plots}
    child = [(row["garden"], row["plot_no"]) for row in visits]
    assert any(None in key for key in child), "a NULL key"
    assert any(None not in key and key not in keys for key in child), "an orphan"
    found = garden.counted(garden.compiled(), visits, plots)
    reasons = {name: dict(entry.left_out) for name, entry in found.counts.items()}
    assert reasons[GUIDED]["not covered by the rule"] > 0
    assert set(reasons[RATIO]) == {
        "that join no parent row",
        "with an unknown operand",
        "with a zero divisor",
        "outside the bins",
    }
    assert set(reasons[RULE]) == {"that join no parent row"}
    assert all(count > 0 for cells in _cells(found).values() for count in cells)


# ---------------------------------------------------------------------------
# By hand: one row, one case
# ---------------------------------------------------------------------------

_PLOT = {
    "garden": "north",
    "plot_no": 1,
    "soil": "clay",
    "price": "10.00",
    "opened_at": "2026-05-01T00:00:00.000Z",
}
_VISIT = {
    "garden": "north",
    "plot_no": 1,
    "kind": "guided",
    "soil": "clay",
    "paid": "5.00",
    "visited_at": "2026-05-03T00:00:00.000Z",
}


@pytest.mark.parametrize(
    ("visit", "plot", "name", "cells"),
    [
        pytest.param({}, {}, RULE, (0, 1), id="a-row-that-holds"),
        pytest.param({"paid": "10.01"}, {}, RULE, (1, 0), id="a-row-that-violates"),
        pytest.param({"paid": None}, {}, RULE, (1, 0), id="a-null-in-a-check-violates"),
        pytest.param({"garden": None}, {}, RULE, (0, 0), id="a-null-key-joins-nothing"),
        pytest.param({"plot_no": 2}, {}, RULE, (0, 0), id="an-orphan-joins-nothing"),
        pytest.param({"kind": "free"}, {}, GUIDED, (0, 0), id="when-false-is-not-covered"),
        pytest.param({"kind": None}, {}, GUIDED, (0, 0), id="when-unknown-is-not-covered"),
        pytest.param({"soil": None}, {"soil": None}, SOIL, (0, 1), id="a-null-copied-from-a-null"),
        pytest.param({"soil": None}, {}, SOIL, (1, 0), id="a-null-that-is-no-copy"),
        pytest.param({}, {"price": "0.00"}, RATIO, (0, 0, 0, 0), id="a-zero-divisor"),
        pytest.param({}, {"price": None}, RATIO, (0, 0, 0, 0), id="an-unknown-parent"),
        pytest.param({}, {}, RATIO, (0, 0, 1, 0), id="an-inner-edge-opens-its-bin"),
        pytest.param({"paid": "15.00"}, {}, RATIO, (0, 0, 0, 1), id="the-top-edge-is-inside"),
        pytest.param({"paid": "15.01"}, {}, RATIO, (0, 0, 0, 0), id="above-the-top-edge"),
        pytest.param({"paid": "-10.01"}, {}, RATIO, (0, 0, 0, 0), id="below-the-first-edge"),
        pytest.param({}, {}, DAYS, (0, 1, 0), id="two-days-in-milliseconds"),
    ],
)
def test_one_row(visit: Dict[str, Any], plot: Dict[str, Any], name: str, cells: Any) -> None:
    found = garden.counted(garden.compiled(), [{**_VISIT, **visit}], [{**_PLOT, **plot}])
    assert _cells(found)[name] == cells


# ---------------------------------------------------------------------------
# The comparison
# ---------------------------------------------------------------------------


def _evaluate(
    held: Any, profile: Mapping[str, Any], visits: Any, plots: Any, document: Any = None
) -> FidelityEvaluation:
    return ClearProfile(
        compiled=held,
        profile=parse_profile(profile),
        synthetic_rows=visits,
        joined={"plot": garden.counted(held, visits, plots, document)},
    ).evaluate()


@pytest.fixture
def tables() -> Any:
    return garden.world(3)


#: One row in about 330 joined rows is 0.003 of the total variation.
TIGHT = "0.001"


def test_a_run_that_holds_what_the_profile_holds_is_within(tables: Any) -> None:
    visits, plots = tables
    held = garden.compiled(garden.declared(TIGHT))
    found = _evaluate(held, garden.profile(garden.oracle(*tables), len(visits)), visits, plots)
    assert found.within and found.refusals == ()
    assert [outcome.outcome for outcome in found.outcomes] == [WITHIN] * 6
    assert all(outcome.groups[0].score == 1 for outcome in found.outcomes)
    first = found.outcomes[0]
    assert first.property_id == RULE and first.margin is not None
    assert [cell.label for cell in first.groups[0].cells] == ["false", "true"]


def _outside(found: FidelityEvaluation) -> List[str]:
    assert not found.within and found.refusals == ()
    return [outcome.property_id for outcome in found.outside]


def test_one_link_moved_is_outside(tables: Any) -> None:
    visits, plots = tables
    profile = garden.profile(garden.oracle(*tables), len(visits))
    prices = {(row["garden"], row["plot_no"]): row["price"] for row in plots}
    held = garden.compiled(garden.declared(TIGHT))
    dear = next(key for key, price in prices.items() if price == "20.00")
    free = next(key for key, price in prices.items() if price == "0.00")
    moved = copy.deepcopy(visits)
    row = next(
        row
        for row in moved
        if (row["garden"], row["plot_no"]) == dear and row["paid"] and 0 < float(row["paid"]) < 20
    )
    row["garden"], row["plot_no"] = free
    assert RULE in _outside(_evaluate(held, profile, moved, plots))


def test_one_value_moved_is_outside(tables: Any) -> None:
    visits, plots = tables
    profile = garden.profile(garden.oracle(*tables), len(visits))
    held = garden.compiled(garden.declared(TIGHT))
    before = garden.counted(held, visits, plots)
    moved = copy.deepcopy(plots)
    row = next(row for row in moved if row["price"] == "20.00")
    row["price"] = "0.01"
    assert _cells(garden.counted(held, visits, moved)) != _cells(before)
    assert {RULE, RATIO, MONEY} <= set(_outside(_evaluate(held, profile, visits, moved)))


@pytest.mark.parametrize("name", [RULE, GUIDED, SOIL, RATIO, DAYS, MONEY])
def test_another_target_in_the_profile_is_outside_alone(tables: Any, name: str) -> None:
    visits, plots = tables
    cells = garden.oracle(*tables)
    cells[name] = (cells[name][0] + 100, *cells[name][1:])
    found = _evaluate(garden.compiled(), garden.profile(cells, len(visits)), visits, plots)
    assert _outside(found) == [name]


def test_a_tolerance_that_samples_is_widened_by_the_joined_rows(tables: Any) -> None:
    visits, plots = tables
    cells = garden.oracle(*tables)
    violating, holding = cells[RULE]
    cells[RULE] = (violating + 6, holding)
    profile = garden.profile(cells, len(visits))
    strict = _evaluate(garden.compiled(garden.declared(TIGHT)), profile, visits, plots)
    assert _outside(strict) == [RULE]
    sampled = _evaluate(
        garden.compiled(garden.declared(TIGHT, sampling=True)), profile, visits, plots
    )
    assert sampled.within
    assert sampled.outcomes[0].sampling is not None and strict.outcomes[0].sampling is None


# ---------------------------------------------------------------------------
# What is refused, and what is censored
# ---------------------------------------------------------------------------


def _refusal(found: FidelityEvaluation, name: str) -> Refusal:
    assert not found.within
    outcome = next(entry for entry in found.outcomes if entry.property_id == name)
    assert outcome.outcome == OUTSIDE and outcome.groups == ()
    (refusal,) = [entry for entry in found.refusals if entry.property_id == name]
    return refusal


def _withheld(profile: Dict[str, Any]) -> None:
    (entry,) = profile["relationships"]
    for held in (*entry["rules"], *entry["expressions"]):
        held["statistics"][0]["groups"] = [{"group": "", "status": "C"}]


def test_a_table_the_profile_withheld_is_censored(tables: Any) -> None:
    visits, plots = tables
    profile = garden.profile(garden.oracle(*tables), len(visits))
    _withheld(profile)
    found = _evaluate(garden.compiled(), profile, visits, plots)
    assert {outcome.outcome for outcome in found.outcomes} == {CENSORED}
    assert found.refusals == () and not found.within, "nothing was scored, so nothing is verified"


def _drop_relationship(profile: Dict[str, Any]) -> None:
    profile["relationships"] = []


def _drop_rule(profile: Dict[str, Any]) -> None:
    del profile["relationships"][0]["rules"][0]


def _other_bins(profile: Dict[str, Any]) -> None:
    statistic = profile["relationships"][0]["expressions"][0]["statistics"][0]
    statistic["bins"] = ["-1", "0", "0.5", "1", "2"]


def _other_keys(profile: Dict[str, Any]) -> None:
    for side in ("parent", "child"):
        profile["relationships"][0][side]["columns"] = ["garden"]


def _other_grid(profile: Dict[str, Any]) -> None:
    profile["encoding"]["fractionalBits"] = 8


@pytest.mark.parametrize(
    ("damage", "name", "phrase"),
    [
        (_drop_relationship, RULE, "holds no statistics over the relationship 'plot'"),
        (_drop_rule, RULE, "holds no statistic for relationship plot, rule within_price"),
        (_other_bins, RATIO, "but not with its bins"),
        (_other_keys, RULE, "on other columns than the contract"),
        (_other_grid, RATIO, "fractionalBits 8, the block declares 16"),
    ],
)
def test_a_profile_that_does_not_answer_refuses_the_statistic(
    tables: Any, damage: Callable[[Dict[str, Any]], None], name: str, phrase: str
) -> None:
    visits, plots = tables
    profile = garden.profile(garden.oracle(*tables), len(visits))
    damage(profile)
    refusal = _refusal(_evaluate(garden.compiled(), profile, visits, plots), name)
    assert refusal.code == "FLX-5037" and phrase in refusal.reason


def test_a_run_with_no_joined_row_is_refused_where_the_profile_published_one(tables: Any) -> None:
    visits, plots = tables
    profile = garden.profile(garden.oracle(*tables), len(visits))
    orphans = [{**row, "plot_no": 13} for row in visits]
    refusal = _refusal(_evaluate(garden.compiled(), profile, orphans, plots), RULE)
    assert refusal.code == "FLX-5005"
    _withheld(profile)
    found = _evaluate(garden.compiled(), profile, orphans, plots)
    assert {outcome.outcome for outcome in found.outcomes} == {CENSORED} and not found.within


def test_a_statistic_nobody_counted_is_refused(tables: Any) -> None:
    visits, _ = tables
    held = garden.compiled()
    profile = parse_profile(garden.profile(garden.oracle(*tables), len(visits)))
    found = ClearProfile(compiled=held, profile=profile, synthetic_rows=visits).evaluate()
    assert _refusal(found, RULE).code == "FLX-8001"
    assert len(found.refusals) == 6 and not found.within


def _count_refusals(found: Any) -> Dict[str, Refusal]:
    return {name: entry for name, entry in found.counts.items() if isinstance(entry, Refusal)}


def test_a_parent_that_repeats_a_key_is_refused(tables: Any) -> None:
    visits, plots = tables
    found = garden.counted(garden.compiled(), visits, [*plots, dict(plots[0])])
    refused = _count_refusals(found)
    assert len(refused) == 6
    assert {entry.code for entry in refused.values()} == {"FLX-5005"}
    assert "repeats a key" in refused[RULE].reason


def test_a_parent_key_that_is_null_twice_joins_nothing_and_is_not_repeated(tables: Any) -> None:
    visits, plots = tables
    nulls = [{**plots[0], "plot_no": None}, {**plots[1], "plot_no": None}]
    held = garden.compiled()
    assert _cells(garden.counted(held, visits, [*plots, *nulls])) == garden.oracle(*tables)


def _versioned(document: Dict[str, Any], key: str) -> None:
    """The parent keeps versions of each ``plot_no``, and the child joins it on *key*."""
    visit, plot = document["exposes"]
    visit["contract"]["schema"].append({"name": "plot_sk", "type": "INT", "required": False})
    (link,) = visit["semantics"]["relationships"]
    link.update(fromColumns=[key], toColumns=[key])
    plot["contract"]["schema"] += [
        {"name": "plot_sk", "type": "INT", "required": True},
        {"name": "closed_at", "type": "TIMESTAMP", "required": False},
    ]
    plot["semantics"] = {
        "entities": [
            {"name": "version", "type": "primary", "expr": "plot_sk"},
            {"name": "plot", "type": "natural", "expr": "plot_no"},
        ],
        "dimensions": [
            {"name": name, "type": "time", "typeParams": {"validityParams": {side: True}}}
            for name, side in (("opened_at", "isStart"), ("closed_at", "isEnd"))
        ],
    }


def test_a_parent_that_keeps_versions_under_the_key_is_refused() -> None:
    """Even where no key repeats yet: which version a row joins is not the key's to say."""
    document = garden.contract()
    _versioned(document, "plot_no")
    plots = [{**_PLOT, "plot_sk": 1, "closed_at": None}]
    held = garden.compiled(document=document)
    refused = _count_refusals(garden.counted(held, [{**_VISIT, "plot_sk": 1}], plots, document))
    assert len(refused) == 6 and {entry.code for entry in refused.values()} == {"FLX-5005"}
    assert "keeps versions" in refused[RULE].reason


def test_a_version_joined_by_its_own_key_is_one_parent_row() -> None:
    document = garden.contract()
    _versioned(document, "plot_sk")
    cheap = {**_PLOT, "plot_sk": 1, "closed_at": "2026-05-02T00:00:00.000Z"}
    dear = {**_PLOT, "plot_sk": 2, "price": "20.00", "closed_at": None}
    visits = [{**_VISIT, "paid": "15.00", "plot_sk": key} for key in (1, 2)]
    held = garden.compiled(document=document)
    assert _cells(garden.counted(held, visits, [cheap, dear], document))[RULE] == (1, 1)


# ---------------------------------------------------------------------------
# Other shapes of a join
# ---------------------------------------------------------------------------


def _one(relationship: str, rule: str) -> List[Dict[str, Any]]:
    """A block's entry with one rule."""
    return [
        {"relationship": relationship, "rules": [{"rule": rule, "tolerance": garden.tolerance()}]}
    ]


def test_a_rule_may_read_through_another_link_than_the_one_it_is_counted_over() -> None:
    document = garden.contract()
    visit, _ = document["exposes"]
    visit["semantics"]["relationships"].append(
        {
            "name": "ground",
            "to": "ground",
            "fromColumns": ["soil"],
            "toColumns": ["soil"],
            "cardinality": "many_to_one",
        }
    )
    visit["contract"]["invariants"].append({"id": "within_most", "check": "paid <= ground.most"})
    document["exposes"].append(
        {
            "exposeId": "ground",
            "kind": "table",
            "contract": {
                "schema": [
                    {"name": "soil", "type": "STRING", "required": True},
                    {"name": "most", "type": "DECIMAL(9,2)", "required": True},
                ]
            },
        }
    )
    entries = _one("plot", "within_most")
    entries[0]["rules"].append({"rule": "within_price", "tolerance": garden.tolerance()})
    held = garden.compiled(entries, document)
    ground = [{"soil": "clay", "most": "4.00"}, {"soil": "loam", "most": "9.00"}]
    visits = [
        _VISIT,  # clay takes 4.00 at most
        {**_VISIT, "soil": "loam"},  # holds
        {**_VISIT, "soil": "sand"},  # no such ground: unknown, so it does not hold
        {**_VISIT, "soil": "loam", "plot_no": 9},  # joins no plot, so it is not counted
    ]

    def cells(grounds: Any) -> Any:
        return garden.counted_all(held, document, visits, plot=[_PLOT], ground=grounds)["plot"]

    name = "relationship:plot:rule:within_most"
    assert _cells(cells(ground)) == {name: (2, 1), RULE: (0, 3)}
    refused = _count_refusals(cells([*ground, ground[0]]))
    assert set(refused) == {name}, "the other rule does not read the table that repeats a key"
    assert refused[name].code == "FLX-5005" and "'ground' repeats a key" in refused[name].reason


def test_a_row_an_earlier_rule_on_the_column_covers_is_not_the_later_rules() -> None:
    """The first ``derive`` that covers a row sets its column, so the later one says nothing of it."""
    document = garden.contract()
    invariants = document["exposes"][0]["contract"]["invariants"]
    invariants.insert(
        0, {"id": "free_soil", "derive": "soil", "expr": "'none'", "when": "kind = 'free'"}
    )
    held = garden.compiled(document=document)
    free = {**_VISIT, "kind": "free", "soil": "none"}
    visits = [free, free, _VISIT, {**_VISIT, "soil": "sand"}]
    found = garden.counted(held, visits, [_PLOT], document)
    counted = found.counts[SOIL]
    assert isinstance(counted, JoinedCount)
    assert counted.statistic.level_counts == (1, 1)
    assert dict(counted.left_out) == {"not covered by the rule": 2}
    entries = _one("plot", "free_soil")
    entries[0]["rules"].append({"rule": "soil_follows_plot", "tolerance": garden.tolerance()})
    both = garden.counted(garden.compiled(entries, document), visits, [_PLOT], document)
    first = "relationship:plot:rule:free_soil"
    assert _cells(both) == {first: (0, 2), SOIL: (1, 1)}, "four joined rows, each under one rule"
    del invariants[0]["when"]
    none_left = garden.counted(held, visits, [_PLOT], document).counts[SOIL]
    assert isinstance(none_left, JoinedCount) and none_left.statistic.k == 0


def test_a_table_joined_to_itself() -> None:
    document = garden.contract()
    visit, _ = document["exposes"]
    visit["contract"]["schema"] += [
        {"name": "visit_no", "type": "INT", "required": True},
        {"name": "after_no", "type": "INT", "required": False},
    ]
    visit["semantics"]["relationships"].append(
        {
            "name": "earlier",
            "to": "visit",
            "fromColumns": ["after_no"],
            "toColumns": ["visit_no"],
            "cardinality": "many_to_one",
        }
    )
    visit["contract"]["invariants"].append({"id": "pays_more", "check": "paid >= earlier.paid"})
    entries = _one("earlier", "pays_more")
    entries[0]["expressions"] = [
        {
            "expression": {"difference": {"column": "paid", "parent": "paid"}},
            "bins": ["-10", "0", "10"],
            "tolerance": garden.tolerance(),
        }
    ]
    held = garden.compiled(entries, document)
    visits = [
        {**_VISIT, "visit_no": number, "after_no": after, "paid": paid}
        for number, after, paid in ((1, None, "5.00"), (2, 1, "7.00"), (3, 2, "1.00"), (4, 9, "1"))
    ]
    found = garden.counted_all(held, document, visits)["earlier"]
    assert _cells(found) == {
        "relationship:earlier:rule:pays_more": (1, 1),
        "relationship:earlier:expression:0": (1, 1),
    }
    assert found.parent_table == "visit" and found.parent_columns == ("visit_no",)


def test_two_relationships_to_one_parent_each_join_their_own_rows() -> None:
    document = garden.contract()
    visit, _ = document["exposes"]
    visit["contract"]["schema"].append({"name": "next_no", "type": "INT", "required": False})
    visit["semantics"]["relationships"].append(
        {
            "name": "next_plot",
            "to": "plot",
            "fromColumns": ["garden", "next_no"],
            "toColumns": ["garden", "plot_no"],
            "cardinality": "many_to_one",
        }
    )
    visit["contract"]["invariants"].append(
        {"id": "within_next", "check": "paid <= next_plot.price"}
    )
    held = garden.compiled(
        [*_one("plot", "within_price"), *_one("next_plot", "within_next")], document
    )
    plots = [_PLOT, {**_PLOT, "plot_no": 2, "price": "1.00"}]
    visits = [{**_VISIT, "next_no": 2}, {**_VISIT, "next_no": None}]
    found = garden.counted_all(held, document, visits, plot=plots)
    assert _cells(found["plot"]) == {RULE: (0, 2)}
    assert _cells(found["next_plot"]) == {"relationship:next_plot:rule:within_next": (1, 0)}
    assert found["next_plot"].child_columns == ("garden", "next_no")


# ---------------------------------------------------------------------------
# What the run cannot answer for
# ---------------------------------------------------------------------------


def test_a_column_the_run_did_not_write_refuses_only_what_reads_it(tables: Any) -> None:
    visits, plots = tables
    without = [{name: cell for name, cell in row.items() if name != "price"} for row in plots]
    refused = _count_refusals(garden.counted(garden.compiled(), visits, without))
    assert set(refused) == {RULE, GUIDED, RATIO, MONEY}
    assert {entry.code for entry in refused.values()} == {"FLX-5031"}


def test_a_parent_the_run_did_not_write_is_refused(tables: Any) -> None:
    from flux_engine.concordance.joined import count_joined_rows

    visits, _ = tables
    asked = []

    def parents(name: str) -> Any:
        asked.append(name)
        return [], ("FLX-8001", "no emit file")

    found = count_joined_rows(garden.contract(), garden.compiled().block, visits, parents)["plot"]
    assert asked == ["plot"], "a table that cannot be read is read once"
    refused = _count_refusals(found)
    assert len(refused) == 6 and {entry.code for entry in refused.values()} == {"FLX-8001"}


def test_a_dependency_has_no_share_of_joined_rows(tables: Any) -> None:
    visits, plots = tables
    relationships = garden.declared()
    relationships[0]["rules"].append({"rule": "paid_by_kind", "tolerance": garden.tolerance()})
    refused = _count_refusals(garden.counted(garden.compiled(relationships), visits, plots))
    (refusal,) = refused.values()
    assert refusal.property_id == "relationship:plot:rule:paid_by_kind"
    assert refusal.code == "FLX-5030" and "no single joined row a verdict" in refusal.reason


def test_a_cell_that_is_not_its_type_refuses_what_reads_it_and_is_not_quoted(tables: Any) -> None:
    visits, plots = tables
    broken = copy.deepcopy(plots)
    broken[0]["price"] = "a secret price"
    refused = _count_refusals(garden.counted(garden.compiled(), visits, broken))
    assert set(refused) == {RULE, GUIDED, RATIO, MONEY}
    assert all("secret" not in entry.reason for entry in refused.values())


@pytest.mark.parametrize("side", ["visit", "plot"])
def test_a_key_that_is_not_its_type_is_a_refusal_and_no_exception(tables: Any, side: str) -> None:
    visits, plots = copy.deepcopy(tables[0]), copy.deepcopy(tables[1])
    (visits if side == "visit" else plots)[0]["garden"] = 5
    refused = _count_refusals(garden.counted(garden.compiled(), visits, plots))
    assert len(refused) == 6 and {entry.code for entry in refused.values()} == {"FLX-8001"}


def test_a_rule_that_names_a_column_the_contract_lacks_is_refused_alone(tables: Any) -> None:
    """A hidden column is in no contract, so a rule that reads one cannot be judged on the run's rows."""
    visits, plots = tables
    document = garden.contract()
    held = garden.compiled(document=document)
    document["exposes"][0]["contract"]["invariants"][0]["check"] = "paid <= hidden_cap"
    refused = _count_refusals(garden.counted(held, visits, plots, document))
    assert set(refused) == {RULE} and refused[RULE].code == "FLX-6113"


def test_a_contract_whose_version_has_no_relationships_refuses_the_block(tables: Any) -> None:
    visits, plots = tables
    document = garden.contract()
    held = garden.compiled(document=document)
    document["fluidVersion"] = "0.7.4"
    with pytest.raises(FluxError) as caught:
        garden.counted(held, visits, plots, document)
    assert caught.value.code.code == "FLX-5034"


def test_a_tolerance_the_grid_rounds_to_zero_is_refused(tables: Any) -> None:
    visits, plots = tables
    profile = garden.profile(garden.oracle(*tables), len(visits))
    held = garden.compiled(garden.declared("0.00001"))
    assert _refusal(_evaluate(held, profile, visits, plots), RULE).code == "FLX-5002"


def test_what_no_run_can_answer_is_refused_before_one(tables: Any) -> None:
    """The refusals the contract, the block and the profile decide are the ones a run meets."""
    visits, _ = tables
    profile = parse_profile(garden.profile(garden.oracle(*tables), len(visits)))
    document = garden.contract()
    assert refused_before_a_run(document, garden.compiled().block, profile) == {}
    relationships = garden.declared()
    relationships[0]["rules"].append({"rule": "paid_by_kind", "tolerance": garden.tolerance()})
    dependency = refused_before_a_run(document, garden.compiled(relationships).block, profile)
    assert {name: entry.code for name, entry in dependency.items()} == {
        "relationship:plot:rule:paid_by_kind": "FLX-5030"
    }
    narrow = garden.compiled(garden.declared("0.00001")).block
    found = refused_before_a_run(document, narrow, profile)
    assert len(found) == 6 and {entry.code for entry in found.values()} == {"FLX-5002"}


def _notes(held: Any, profile: Dict[str, Any], visits: Any, plots: Any) -> Any:
    joined = {"plot": garden.counted(held, visits, plots)}
    found = ClearProfile(
        compiled=held, profile=parse_profile(profile), synthetic_rows=visits, joined=joined
    ).evaluate()
    return found, coverage_notes(joined, found, profile["tables"]["visit"]["rowCount"])


def _shares(cells: Dict[str, Any]) -> Dict[str, Any]:
    """Cells for every statistic, with those of *cells* in place of a table's own."""
    return {**garden.oracle(*garden.world(3)), **cells}


def test_a_run_that_joins_almost_nothing_says_so_beside_what_the_profile_counted() -> None:
    visits = [_VISIT, *({**_VISIT, "plot_no": None} for _ in range(399))]
    held = garden.compiled(_one("plot", "within_price"))
    found, notes = _notes(held, garden.profile(_shares({RULE: (0, 297)}), 400), visits, [_PLOT])
    assert found.within, "the one row that joins holds the rule, as every row of the source does"
    assert notes == (
        f"{RULE} counts 1 of the run's 400 rows; left out: 399 that join no parent row. "
        "The profile counts 297 of its 400 rows",
    )


def test_a_note_is_for_a_side_that_leaves_rows_out() -> None:
    held = garden.compiled(_one("plot", "within_price"))
    profile = garden.profile(_shares({RULE: (0, 297)}), 297)
    assert _notes(held, profile, [_VISIT] * 5, [_PLOT])[1] == ()
    profile["tables"]["visit"]["rowCount"] = 40000
    assert _notes(held, profile, [_VISIT] * 5, [_PLOT])[1] == (
        f"{RULE} counts 5 of the run's 5 rows. The profile counts 297 of its 40000 rows",
    )


@pytest.mark.parametrize(
    ("rows", "cells", "vacuous"),
    [
        pytest.param(40, (3, 297), True, id="few-rows"),
        # The furthest a run can be from (200, 100) is two thirds, not one.
        pytest.param(40, (200, 100), True, id="few-rows-and-a-nearer-furthest-run"),
        pytest.param(4000, (3, 297), False, id="many-rows"),
    ],
)
def test_a_tolerance_widened_past_every_distance_says_it_could_not_fail(
    rows: int, cells: Any, vacuous: bool
) -> None:
    entries = _one("plot", "within_price")
    entries[0]["rules"][0]["tolerance"] = garden.tolerance(sampling=True)
    visits = [{**_VISIT, "paid": "11.00"}] * rows
    profile = garden.profile(_shares({RULE: cells}), 400)
    found, notes = _notes(garden.compiled(entries), profile, visits, [_PLOT])
    assert found.within is vacuous, "every row violates the rule"
    assert any("could not fail" in note for note in notes) is vacuous


def _other_domain(profile: Dict[str, Any]) -> None:
    profile["tables"]["visit"]["columns"]["visited_at"] = {"domain": "number", "statistics": []}


def _other_parent_domain(profile: Dict[str, Any]) -> None:
    profile["tables"]["plot"]["columns"]["opened_at"] = {"domain": "number", "statistics": []}


@pytest.mark.parametrize("damage", [_other_domain, _other_parent_domain])
def test_an_operand_the_profile_reads_in_another_domain_is_refused(
    tables: Any, damage: Callable[[Dict[str, Any]], None]
) -> None:
    visits, plots = tables
    profile = garden.profile(garden.oracle(*tables), len(visits))
    damage(profile)
    found = _evaluate(garden.compiled(), profile, visits, plots)
    refusal = _refusal(found, DAYS)
    assert refusal.code == "FLX-5037" and "as number, the run as timestamp" in refusal.reason
    assert len(found.refusals) == 1


def test_an_operand_a_profile_reads_as_a_category_is_compared() -> None:
    """A whole-number column declared by its values is a category to a profile, and still a number."""
    entries = _one("plot", "within_price")
    entries[0]["expressions"] = [
        {
            "expression": {"difference": {"column": "plot_no", "parent": "plot_no"}},
            "bins": ["-1", "0", "1"],
            "tolerance": garden.tolerance(),
        }
    ]
    held = garden.compiled(entries)
    profile = garden.profile(_shares({RULE: (0, 5)}), 5)
    for table in ("visit", "plot"):
        profile["tables"][table]["columns"]["plot_no"] = {"domain": "category", "statistics": []}
    (relationship,) = profile["relationships"]
    first, *_ = relationship["expressions"]
    first["expression"] = entries[0]["expressions"][0]["expression"]
    first["statistics"][0].update(bins=["-1", "0", "1"])
    first["statistics"][0]["groups"][0].update(k=5, binCounts=[0, 5])
    found, _ = _notes(held, profile, [_VISIT] * 5, [_PLOT])
    assert found.within and found.refusals == ()


def test_two_entries_for_one_relationship_are_refused_whichever_comes_first(tables: Any) -> None:
    visits, plots = tables
    profile = garden.profile(garden.oracle(*tables), len(visits))
    (entry,) = profile["relationships"]
    bare = {key: entry[key] for key in ("name", "parent", "child", "statistics")}
    for entries in ([entry, bare], [bare, entry]):
        profile["relationships"] = entries
        refusal = _refusal(_evaluate(garden.compiled(), profile, visits, plots), RULE)
        assert refusal.code == "FLX-5037" and "two entries" in refusal.reason
