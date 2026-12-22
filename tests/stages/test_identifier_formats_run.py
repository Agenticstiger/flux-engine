# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Identifiers that follow their contract's format, through plan, apply, verify and replay.

``tests/fixtures/library-formats`` lists a branch code, a member number and a card code that is no
key. The tests change its text, or that of the subscriptions fixtures, for the shapes it lacks.
"""

from __future__ import annotations

import json
import re
import shutil
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional

import pytest
import yaml

from flux_engine.core.digest import digest_of_contract
from flux_engine.core.errors import FluxError
from flux_engine.core.kernels import KERNEL_V1, KERNEL_V2
from flux_engine.seam.emit import seam_digests
from flux_engine.seam.identifiers import format_expression, patterns_of
from flux_engine.seam.resolve import FLX_3105, load_bundle, resolve_all_emits
from flux_engine.stages import pipeline
from flux_engine.stages.apply import apply, load_recorded_plan
from flux_engine.stages.layout import RunLayout
from flux_engine.stages.plan import plan
from flux_engine.stages.replay import replay
from flux_engine.stages.validate import validate
from flux_engine.stages.verify import verify

from ._fleet import run_bundle
from ._same_run import assert_shares_join_to_the_run, plan_naming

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


def _tables(outcome: pipeline.PipelineResult) -> Dict[str, List[Dict[str, Any]]]:
    return {
        emit.resolved.expose_id: [
            dict(zip(emit.expose.column_names, row, strict=True)) for row in emit.rows
        ]
        for emit in outcome.emits
    }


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


def _bytes_of(state: Path, run_id: str) -> Dict[str, bytes]:
    folder = RunLayout.for_state_dir(state, run_id).emit_path("branch").parent
    return {path.name: path.read_bytes() for path in sorted(folder.iterdir())}


@pytest.fixture(scope="module")
def applied(tmp_path_factory: pytest.TempPathFactory) -> Any:
    state = tmp_path_factory.mktemp("library") / ".flux"
    planned = plan(LIBRARY, state_dir=state, kernel="0.2.0")
    assert planned.success, planned.stderr
    run_id = str(planned.artifacts["run_id"])
    done = apply(LIBRARY, run_id=run_id, state_dir=state, auto_plan=False)
    assert done.success, done.stderr
    return state, run_id, done


def test_the_jobs_and_the_seed_move_no_identifier(applied: Any, tmp_path: Path) -> None:
    state, run_id, _done = applied
    four = plan(LIBRARY, state_dir=tmp_path / "four", kernel="0.2.0", jobs=4)
    assert four.success and four.artifacts["run_id"] == run_id
    assert apply(
        LIBRARY, run_id=run_id, state_dir=tmp_path / "four", auto_plan=False, jobs=4
    ).success
    assert _bytes_of(tmp_path / "four", run_id) == _bytes_of(state, run_id)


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
    state, run_id, done = applied
    again = replay(
        LIBRARY,
        run_id=run_id,
        assert_digest=str(done.artifacts["run_digest"]),
        state_dir=state,
        jobs=4,
    )
    assert again.success, again.stderr


# --- what the plan records ----------------------------------------------------------------------


def _plan_document(bundle: Path, state: Path) -> Dict[str, Any]:
    planned = plan(bundle, state_dir=state, kernel="0.2.0", stage=False)
    assert planned.success, planned.stderr
    layout = RunLayout.for_state_dir(state, str(planned.artifacts["run_id"]))
    document: Dict[str, Any] = json.loads(layout.plan_path.read_text(encoding="utf-8"))
    return document


def test_the_plan_says_how_its_formats_are_laid_out_only_when_it_has_one(tmp_path: Path) -> None:
    assert _plan_document(LIBRARY, tmp_path / "a")["identifierFormats"] == "permuted"
    unlisted = _edited(LIBRARY, tmp_path / "b", simulation=lambda space: space.pop("identifiers"))
    assert "identifierFormats" not in _plan_document(unlisted, tmp_path / "c")


def test_a_plan_that_lays_its_formats_out_another_way_is_refused(applied: Any) -> None:
    state, run_id, _done = applied
    recorded = RunLayout.for_state_dir(state, run_id)
    moved = plan_naming(state, recorded, "identifierFormats", "shuffled")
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


def test_h_moves_with_the_shares_of_its_own_emit_and_g_never_does(tmp_path: Path) -> None:
    def shares(space: Dict[str, Any]) -> None:
        space["identifiers"]["branch"]["branch_id"]["shares"] = {
            "LIB999": "0.5",
            "\\AN\\X999": "0.5",
        }

    listed = _digests(LIBRARY)
    moved = _digests(_edited(LIBRARY, tmp_path / "moved", simulation=shares))
    unlisted = _digests(
        _edited(LIBRARY, tmp_path / "unlisted", simulation=lambda space: space.pop("identifiers"))
    )
    assert {name for name in listed if listed[name].h != moved[name].h} == {"branch"}
    assert {name for name in listed if listed[name].h != unlisted[name].h} == {"branch", "member"}
    for name in listed:
        assert listed[name].g == moved[name].g == unlisted[name].g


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


def test_a_column_copied_from_a_history_is_listed_on_the_history(tmp_path: Path) -> None:
    def also(document: Dict[str, Any]) -> None:
        _texts(document)
        _column(document, "subscription_current", "subscription_id")["identifierFormat"] = [
            {"prefixes": ["SUB-"], "mask": "99"},
            {"mask": "A999"},
        ]

    def lists(space: Dict[str, Any]) -> None:
        _list_texts(space)
        space["identifiers"]["subscription_current"] = {
            "subscription_id": {"shares": {"SUB-99": "0.75", "A999": "0.25"}}
        }

    bundle = _edited(PROJECTIONS, tmp_path / "bundle", also, lists)
    refused = plan(bundle, state_dir=tmp_path / "state", kernel="0.2.0")
    assert not refused.success and "takes its values elsewhere (version)" in refused.stderr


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
    state, run_id, _done = applied
    result = verify(LIBRARY, run_id=run_id, state_dir=state)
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
    planned = plan(bundle, state_dir=tmp_path / "s", kernel="0.2.0")
    run_id = str(planned.artifacts["run_id"])
    assert apply(bundle, run_id=run_id, state_dir=tmp_path / "s", auto_plan=False).success
    result = verify(bundle, run_id=run_id, state_dir=tmp_path / "s")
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
