# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Identifiers that follow their contract's format, through plan, apply, verify and replay.

``tests/fixtures/library-formats`` lists a branch code, a member number and a card code that is no
key. The tests change its text, or that of the subscriptions fixtures, for the shapes it lacks.
"""

from __future__ import annotations

import re
import shutil
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Set

import pytest
import yaml

from flux_engine.core.digest import digest_of_contract
from flux_engine.core.errors import FluxError
from flux_engine.core.kernels import KERNEL_V1, KERNEL_V2
from flux_engine.seam.emit import seam_digests
from flux_engine.seam.identifiers import format_expression, patterns_of
from flux_engine.seam.resolve import FLX_3105, load_bundle, resolve_all_emits
from flux_engine.stages import pipeline
from flux_engine.stages.apply import load_recorded_plan
from flux_engine.stages.plan import plan
from flux_engine.stages.replay import replay
from flux_engine.stages.validate import validate
from flux_engine.stages.verify import verify

from ._fleet import run_bundle
from ._same_run import (
    assert_same_run_at_one_and_four_jobs,
    assert_shares_join_to_the_run,
    plan_naming,
)
from .test_conditional_links_run import _tables
from .test_declared_range_replay import recorded_digest

pytestmark = pytest.mark.integration

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
LIBRARY = FIXTURES / "library-formats"
PROJECTIONS = FIXTURES / "history-projections"
NAMESPACE = "com.agentics.flux/1"

Edit = Callable[[Dict[str, Any]], None]


def _edited(
    source: Path, target: Path, contract: Optional[Edit] = None, simulation: Optional[Edit] = None
) -> Path:
    """A copy of the bundle *source* with its contract and its simulation edited, pins renewed."""
    shutil.copytree(source, target)
    (fluid,) = target.glob("*.fluid.yml")
    document = yaml.safe_load(fluid.read_text(encoding="utf-8"))
    if contract is not None:
        contract(document)
    fluid.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    pin = digest_of_contract(document, subject="contract").value
    path = target / "simulation.flux.yml"
    declared = yaml.safe_load(path.read_text(encoding="utf-8"))
    for emit in declared["spec"]["emits"]:
        emit["provenance"]["contractDigest"] = pin
    if simulation is not None:
        simulation(declared["extensions"][NAMESPACE])
    path.write_text(yaml.safe_dump(declared, sort_keys=False), encoding="utf-8")
    return target


def _column(document: Mapping[str, Any], expose: str, column: str) -> Dict[str, Any]:
    held = next(e for e in document["exposes"] if e["exposeId"] == expose)
    return next(c for c in held["contract"]["schema"] if c["name"] == column)


def _expression(document: Mapping[str, Any], expose: str, column: str) -> "re.Pattern[str]":
    declared = _column(document, expose, column)["identifierFormat"]
    return format_expression(patterns_of(declared, where=column, code=FLX_3105))


LIBRARY_CONTRACT = yaml.safe_load((LIBRARY / "library.fluid.yml").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def library() -> Dict[str, List[Dict[str, Any]]]:
    return _tables(pipeline.execute(LIBRARY, kernel=KERNEL_V2))


# --- what a run holds ---------------------------------------------------------------------------


def test_every_listed_column_is_unique_and_in_its_format(library: Any) -> None:
    for expose, column in (
        ("branch", "branch_id"),
        ("member", "member_id"),
        ("member", "card_code"),
    ):
        values = [row[column] for row in library[expose]]
        expression = _expression(LIBRARY_CONTRACT, expose, column)
        assert len(set(values)) == len(values)
        assert all(expression.fullmatch(value) for value in values)


def test_the_patterns_take_their_shares_exactly(library: Any) -> None:
    assert Counter(row["branch_id"][:3] for row in library["branch"]) == {"LIB": 30, "ANX": 10}
    assert Counter(row["member_id"][:2] for row in library["member"]) == {"M-": 450, "LE": 50}


def test_every_foreign_key_holds_a_formatted_key_of_its_parent(library: Any) -> None:
    branches = {row["branch_id"] for row in library["branch"]}
    members = {row["member_id"] for row in library["member"]}
    assert {row["branch_id"] for row in library["member"]} <= branches
    assert {row["member_id"] for row in library["loan"]} <= members


@pytest.fixture(scope="module")
def applied(tmp_path_factory: pytest.TempPathFactory) -> Any:
    state = tmp_path_factory.mktemp("library") / ".flux"
    return state, run_bundle(LIBRARY, state)


def test_four_jobs_write_what_one_job_writes() -> None:
    """At ten times the rows, so that the tables are shared out among worker processes."""
    one, _four = assert_same_run_at_one_and_four_jobs(LIBRARY, kernel=KERNEL_V2, scale=Decimal(10))
    assert {emit.resolved.expose_id: len(emit.rows) for emit in one.emits}["loan"] == 12_000


@pytest.mark.parametrize("count", [2, 5])
def test_the_shards_join_into_the_run(tmp_path: Path, count: int) -> None:
    assert_shares_join_to_the_run(
        LIBRARY, tmp_path, run_bundle, count, ("branch", "member", "loan")
    )


@pytest.mark.parametrize("scale", ["0.5", "3"])
def test_a_scaled_run_keeps_the_shares_the_format_and_the_links(scale: str) -> None:
    tables = _tables(pipeline.execute(LIBRARY, kernel=KERNEL_V2, scale=Decimal(scale)))
    rows = int(40 * float(scale))
    branches = [row["branch_id"] for row in tables["branch"]]
    assert len(set(branches)) == rows
    assert Counter(b[:3] for b in branches) == {"LIB": rows * 3 // 4, "ANX": rows // 4}
    assert {row["branch_id"] for row in tables["member"]} <= set(branches)


def test_the_seed_moves_the_links_and_not_the_identifiers(library: Any, tmp_path: Path) -> None:
    bundle = _edited(LIBRARY, tmp_path / "seeded")
    path = bundle / "simulation.flux.yml"
    path.write_text(path.read_text(encoding="utf-8").replace("seed: 42", "seed: 43"), "utf-8")
    other = _tables(pipeline.execute(bundle, kernel=KERNEL_V2))
    for expose, column in (
        ("branch", "branch_id"),
        ("member", "member_id"),
        ("member", "card_code"),
    ):
        assert [r[column] for r in other[expose]] == [r[column] for r in library[expose]]
    assert [r["member_id"] for r in other["loan"]] != [r["member_id"] for r in library["loan"]]


def test_a_pattern_past_its_capacity_is_refused_at_plan(tmp_path: Path) -> None:
    refused = plan(LIBRARY, state_dir=tmp_path, kernel="0.2.0", scale="50")
    assert not refused.success
    assert "FLX-3422" in refused.stderr and "'LIB999' takes 1500 of the 2000 rows" in refused.stderr


def test_replay_reproduces_the_run(applied: Any) -> None:
    state, layout = applied
    again = replay(
        LIBRARY,
        run_id=layout.run_id,
        assert_digest=recorded_digest(state, layout.run_id),
        state_dir=state,
        jobs=4,
    )
    assert again.success, again.stderr


# --- what the plan records ----------------------------------------------------------------------


def test_the_plan_says_how_its_formats_are_laid_out_only_when_it_has_one(
    applied: Any, tmp_path: Path
) -> None:
    _state, layout = applied
    assert load_recorded_plan(layout)["identifierFormats"] == "permuted"
    unlisted = _edited(LIBRARY, tmp_path / "b", simulation=lambda space: space.pop("identifiers"))
    assert "identifierFormats" not in load_recorded_plan(run_bundle(unlisted, tmp_path / "c"))


def test_a_plan_that_lays_its_formats_out_another_way_is_refused(applied: Any) -> None:
    state, layout = applied
    moved = plan_naming(state, layout, "identifierFormats", "shuffled")
    with pytest.raises(FluxError, match="FLX-2102.*identifierFormats 'shuffled'.*'permuted'"):
        load_recorded_plan(moved)


def _digests(bundle: Path) -> Dict[str, Any]:
    emits = resolve_all_emits(load_bundle(bundle), simulation_id="sim-library")
    return {
        emit.expose_id: seam_digests(
            emit.contract_document, emit.emit, emit.compile().column_names, emit.extension
        )
        for emit in emits
    }


def assert_h_moves_and_g_holds(
    bundle: Path, folder: Path, *, change: Edit, remove: Edit, changed: Set[str], listed: Set[str]
) -> None:
    """``H`` moves for *changed* under *change*, for *listed* under *remove*, and ``G`` for none."""
    held = _digests(bundle)
    moved = _digests(_edited(bundle, folder / "moved", simulation=change))
    unlisted = _digests(_edited(bundle, folder / "unlisted", simulation=remove))
    assert {name for name in held if held[name].h != moved[name].h} == changed
    assert {name for name in held if held[name].h != unlisted[name].h} == listed
    for name in held:
        assert held[name].g == moved[name].g == unlisted[name].g


def test_h_moves_with_the_shares_of_its_own_emit_and_g_never_does(tmp_path: Path) -> None:
    def shares(space: Dict[str, Any]) -> None:
        space["identifiers"]["branch"]["branch_id"]["shares"] = {
            "LIB999": "0.5",
            "\\AN\\X999": "0.5",
        }

    assert_h_moves_and_g_holds(
        LIBRARY,
        tmp_path,
        change=shares,
        remove=lambda space: space.pop("identifiers"),
        changed={"branch"},
        listed={"branch", "member"},
    )


# --- histories and their projections --------------------------------------------------------------


def _texts(document: Dict[str, Any]) -> None:
    """The subscription's natural key and the event's key as strings that declare a format."""
    for expose in ("subscription_version", "invoice", "subscription_current"):
        _column(document, expose, "subscription_id")["type"] = "STRING"
    for expose in ("subscription_change", "subscription_month"):
        _column(document, expose, "subscription_id")["type"] = "STRING"
    natural = _column(document, "subscription_version", "subscription_id")
    natural["identifierFormat"] = [{"prefixes": ["SUB-"], "mask": "99"}, {"mask": "A999"}]
    event = _column(document, "subscription_change", "event_id")
    event.update({"type": "STRING", "identifierFormat": [{"prefixes": ["EV"], "mask": "9999999"}]})


#: A date column of each projected emit, for the mean its fidelity block scores.
DATED = {"subscription_current": "started_on", "subscription_change": "changed_at"}


def _list_texts(space: Dict[str, Any]) -> None:
    for expose, column in (
        ("subscription_version", "subscription_id"),
        ("invoice", "subscription_id"),
        ("subscription_current", "subscription_id"),
        ("subscription_change", "subscription_id"),
        ("subscription_change", "event_id"),
        ("subscription_month", "subscription_id"),
    ):
        fidelity = space["emits"][expose]["fidelity"]
        fidelity["columns"].pop(column, None)
        for item in fidelity["properties"]:
            if item["column"] == column:
                item["column"] = DATED[expose]
    space["identifiers"] = {
        "subscription_version": {"subscription_id": {"shares": {"SUB-99": "0.75", "A999": "0.25"}}},
        "subscription_change": {"event_id": {}},
    }


@pytest.fixture(scope="module")
def history(tmp_path_factory: pytest.TempPathFactory) -> Dict[str, List[Dict[str, Any]]]:
    bundle = _edited(
        PROJECTIONS, tmp_path_factory.mktemp("history") / "bundle", _texts, _list_texts
    )
    return _tables(pipeline.execute(bundle, kernel=KERNEL_V2))


def test_a_natural_key_is_laid_out_over_its_entities(history: Any) -> None:
    entities = {row["subscription_id"] for row in history["subscription_version"]}
    assert len(entities) == 60
    assert Counter(value[:4] == "SUB-" for value in entities) == {True: 45, False: 15}


def test_what_a_history_projects_holds_its_entities_keys(history: Any) -> None:
    entities = {row["subscription_id"] for row in history["subscription_version"]}
    for expose in ("subscription_current", "subscription_change", "subscription_month", "invoice"):
        assert {row["subscription_id"] for row in history[expose]} <= entities
    events = [row["event_id"] for row in history["subscription_change"]]
    assert len(set(events)) == len(events) > 60
    assert all(re.fullmatch("EV[0-9]{7}", value) for value in events)


# --- refusals -------------------------------------------------------------------------------------


def _member(space: Dict[str, Any], column: str, entry: Any) -> None:
    space["identifiers"]["member"][column] = entry


def _format(column: str, expose: str = "member") -> Edit:
    def declare(document: Dict[str, Any]) -> None:
        _column(document, expose, column)["identifierFormat"] = [{"mask": "XX-9999"}]

    return declare


@pytest.mark.parametrize(
    ("contract", "simulation", "said"),
    [
        (
            _format("branch_id"),
            lambda space: _member(space, "branch_id", {}),
            "takes its values elsewhere (relationship)",
        ),
        (_format("joined_on"), lambda space: _member(space, "joined_on", {}), "is DATE"),
        (
            _format("city", "branch"),
            lambda space: space["identifiers"]["branch"].update({"city": {}}),
            "is no identifier",
        ),
        (
            lambda document: _column(document, "member", "card_code").update({"type": "uuid"}),
            None,
            "is a UUID",
        ),
        (
            None,
            lambda space: space["emits"]["member"]["fidelity"]["columns"].update(
                {"card_code": {"identifierLength": 7}}
            ),
            "identifierLength",
        ),
        (
            None,
            lambda space: space["identifiers"]["member"].update(
                {"card_code": {"prefixFrom": "branch.branch_id"}}
            ),
            "prefixFrom, which this version",
        ),
    ],
    ids=["foreign key", "date", "no identifier", "uuid", "length", "prefixFrom"],
)
def test_validate_and_plan_refuse_what_no_format_can_set(
    tmp_path: Path, contract: Any, simulation: Any, said: str
) -> None:
    bundle = _edited(LIBRARY, tmp_path / "bundle", contract, simulation)
    refused = plan(bundle, state_dir=tmp_path / "state", kernel="0.2.0")
    assert not refused.success and "FLX-3105" in refused.stderr and said in refused.stderr
    checked = validate(bundle)
    assert not checked.success and said in str(checked.artifacts.get("problems") or checked.stderr)


def _also(expose: str, column: str, declared: Any) -> Any:
    """The history's bundle with one more column that declares a format, and its listing."""
    shares = {"shares": {"SUB-99": "0.75", "A999": "0.25"}} if len(declared) > 1 else {}

    def contract(document: Dict[str, Any]) -> None:
        _texts(document)
        schema = next(e for e in document["exposes"] if e["exposeId"] == expose)["contract"]
        if column == "ticket":
            schema["schema"].append(
                {"name": column, "type": "STRING", "required": True, "semanticType": "identifier"}
            )
        _column(document, expose, column)["identifierFormat"] = declared

    def lists(space: Dict[str, Any]) -> None:
        _list_texts(space)
        space["identifiers"].setdefault(expose, {})[column] = shares

    return contract, lists


_SUBSCRIPTION = [{"prefixes": ["SUB-"], "mask": "99"}, {"mask": "A999"}]


@pytest.mark.parametrize(
    ("expose", "column", "declared", "said"),
    [
        ("subscription_current", "subscription_id", _SUBSCRIPTION, "elsewhere (version)"),
        ("subscription_change", "subscription_id", _SUBSCRIPTION, "elsewhere (version)"),
        ("invoice", "subscription_id", _SUBSCRIPTION, "elsewhere (relationship)"),
        ("subscription_version", "ticket", [{"mask": "9999"}], "every version of an entity"),
        ("subscription_version", "subscription_id", [{"mask": "X" * 64}], "more than 2^256"),
    ],
    ids=["snapshot copy", "event copy", "foreign key", "carried by a history", "past 2^256"],
)
def test_validate_and_plan_refuse_alike_beside_a_history(
    tmp_path: Path, expose: str, column: str, declared: Any, said: str
) -> None:
    """``validate`` lays no table out here, since a projected emit's rows follow from the run."""
    bundle = _edited(PROJECTIONS, tmp_path / "bundle", *_also(expose, column, declared))
    refused = plan(bundle, state_dir=tmp_path / "state", kernel="0.2.0")
    assert not refused.success and said in refused.stderr
    checked = validate(bundle)
    assert not checked.success and said in str(checked.artifacts.get("problems") or checked.stderr)


def test_an_identifier_a_projected_emit_makes_itself_is_unique_over_its_rows(
    tmp_path: Path,
) -> None:
    bundle = _edited(
        PROJECTIONS,
        tmp_path / "bundle",
        *_also("subscription_change", "ticket", [{"prefixes": ["T-"], "mask": "9999"}]),
    )
    rows = _tables(pipeline.execute(bundle, kernel=KERNEL_V2))["subscription_change"]
    assert len({row["ticket"] for row in rows}) == len(rows) > 60


def test_validate_refuses_a_listing_wherever_the_emit_stands(tmp_path: Path) -> None:
    """``subscription_change`` follows an emit whose rows its history gives, so no table is laid out."""

    def contract(document: Dict[str, Any]) -> None:
        _column(document, "subscription_change", "event_id")["identifierFormat"] = [
            {"mask": "9999999"}
        ]

    def lists(space: Dict[str, Any]) -> None:
        space["identifiers"] = {"subscription_change": {"event_id": {}}}

    checked = validate(_edited(PROJECTIONS, tmp_path / "bundle", contract, lists))
    assert not checked.success
    assert "is INT; a format" in str(checked.artifacts.get("problems") or checked.stderr)


def test_validate_refuses_a_listing_of_an_emit_nothing_is_drawn_for(tmp_path: Path) -> None:
    bundle = _edited(
        LIBRARY, tmp_path / "b", simulation=lambda space: space["emits"]["branch"].pop("fidelity")
    )
    checked = validate(bundle)
    assert not checked.success
    assert "declares no fidelity block" in str(checked.artifacts.get("problems") or checked.stderr)


def test_a_projected_emit_is_held_to_the_rows_it_derives_and_not_to_a_guess(
    tmp_path: Path,
) -> None:
    """Only ending entities write a ``d``: fewer rows than the entities it is first planned at."""

    def contract(document: Dict[str, Any]) -> None:
        _texts(document)
        _column(document, "subscription_change", "event_id")["identifierFormat"] = [{"mask": "99"}]

    def lists(space: Dict[str, Any]) -> None:
        _list_texts(space)
        (entry,) = space["history"]
        entry.update({"entities": 180, "end": {"mode": "closeLast", "share": "0.2"}})
        entry["versions"] = {"bins": ["1", "2"], "binWeights": ["1"]}
        space["emits"]["subscription_version"]["rows"] = 180
        space["identifiers"].pop("subscription_version")
        (events,) = space["events"]
        events.update({"on": ["d"]})
        events.pop("after")

    bundle = _edited(PROJECTIONS, tmp_path / "bundle", contract, lists)
    rows = _tables(pipeline.execute(bundle, kernel=KERNEL_V2))["subscription_change"]
    assert 0 < len(rows) <= 100
    assert len({row["event_id"] for row in rows}) == len(rows)


def test_kernel_0_1_0_refuses_the_key_by_name(tmp_path: Path) -> None:
    refused = plan(LIBRARY, state_dir=tmp_path, kernel="0.1.0")
    assert not refused.success
    assert "FLX-3105" in refused.stderr
    assert "declares identifiers, which kernel 0.2.0 generates" in refused.stderr


# --- verify ---------------------------------------------------------------------------------------


def _formats_of(result: Any) -> Dict[str, Any]:
    return {
        f"{expose}.{row['rule']}": row
        for expose, rows in result.artifacts["rules"]["emits"].items()
        for row in rows
        if row["form"] == "identifierFormat"
    }


def test_verify_holds_each_listed_column_to_its_format(applied: Any) -> None:
    state, layout = applied
    result = verify(LIBRARY, run_id=layout.run_id, state_dir=state)
    assert result.success, result.stderr
    found = _formats_of(result)
    assert set(found) == {
        "branch.branch_id.identifierFormat",
        "member.member_id.identifierFormat",
        "member.card_code.identifierFormat",
    }
    assert all(row["enforced"] and row["met"] and row["share"] == "1" for row in found.values())


def test_a_declared_format_the_simulation_does_not_list_is_reported_and_fails_nothing(
    tmp_path: Path,
) -> None:
    bundle = _edited(LIBRARY, tmp_path / "b", simulation=lambda space: space.pop("identifiers"))
    layout = run_bundle(bundle, tmp_path / "s")
    result = verify(bundle, run_id=layout.run_id, state_dir=tmp_path / "s")
    assert result.success, result.stderr
    row = _formats_of(result)["branch.branch_id.identifierFormat"]
    assert (row["enforced"], row["met"], row["satisfied"], row["total"]) == (False, None, 0, 40)


def test_a_bundle_without_the_key_runs_on_either_kernel_as_it_did(tmp_path: Path) -> None:
    """The contract's format alone moves nothing but the contract's own digest."""
    bundle = _edited(LIBRARY, tmp_path / "b", simulation=lambda space: space.pop("identifiers"))
    for kernel in (KERNEL_V1, KERNEL_V2):
        tables = _tables(pipeline.execute(bundle, kernel=kernel))
        assert all(re.fullmatch("[0-9a-f]{32}", row["branch_id"]) for row in tables["branch"])


def test_a_format_that_cannot_be_read_costs_its_own_column_and_no_listed_one(
    tmp_path: Path,
) -> None:
    """The unlisted column's two patterns share a value; the listed key beside it is still held."""

    def overlapping(document: Dict[str, Any]) -> None:
        _column(document, "branch", "city")["identifierFormat"] = [
            {"prefixes": ["A"], "mask": "99"},
            {"mask": "A99"},
        ]

    bundle, state = _edited(LIBRARY, tmp_path / "bundle", overlapping), tmp_path / "state"
    layout = run_bundle(bundle, state)
    result = verify(bundle, run_id=layout.run_id, state_dir=state)
    assert result.success, result.stderr
    held = _formats_of(result)["branch.branch_id.identifierFormat"]
    assert (held["enforced"], held["met"], held["total"]) == (True, True, 40)
    (note,) = result.artifacts["rules"]["notChecked"]
    assert note == "branch.city: its identifier format cannot be read (FLX-3105)"
