# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``plan`` refuses a read of a history that names no version, and a recorded plan runs on (ADR 0017 section 8).

The bundle is the as-of fixture with its ``asOf`` entry, and the invoice's rule that needs it, taken
out: an invoice then reads the version its key picked, which no written row says. An asOf entry cures
a path. It cures neither a parent's lifetime nor a linked ``given``, which read the picked version
whatever an entry says. Where every version holds the same, each is accepted, and the run holds.
"""

from __future__ import annotations

import copy
import json
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, Dict, List

import pytest
import yaml

from flux_engine.core.digest import digest_of_contract
from flux_engine.stages import pipeline
from flux_engine.stages.layout import RunLayout
from flux_engine.stages.replay import replay
from flux_engine.stages.run import run
from flux_engine.stages.validate import validate
from flux_engine.stages.verify import verify

from .test_asof_run import FIXTURE, NAMESPACE
from .test_history_run import _rows, _subscriptions

pytestmark = pytest.mark.integration

ROWS = 600
IN_2023 = {"range": {"min": "2023-01-01", "max": "2023-06-30"}}
LATER = {"range": {"min": "2025-01-01", "max": "2026-12-31"}}
LENGTHS = {"bins": ["700", "1200"], "binWeights": ["1"]}
LIFE = {"emit": "subscription_version", "start": "opened_on", "end": "closed_on"}
AS_OF = [{"emit": "invoice", "relationship": "subscription", "date": "invoice_date"}]
Edit = Callable[[Dict[str, Any], Dict[str, Any]], None]


def _column(name: str, kind: str, required: bool = False) -> Dict[str, Any]:
    return {"name": name, "type": kind, "required": required}


def _bundle(tmp_path: Path, edit: Edit) -> Path:
    """The fixture whose subscriptions have a lifetime every version holds, changed by *edit*.

    *edit* takes the contract's exposes by id and the Simulation's document.
    """
    target = tmp_path / "bundle"
    shutil.copytree(FIXTURE, target)
    contract, simulation = target / "subscriptions.fluid.yml", target / "simulation.flux.yml"
    declared = yaml.safe_load(contract.read_text("utf-8"))
    document = yaml.safe_load(simulation.read_text("utf-8"))
    by_id = {entry["exposeId"]: entry for entry in declared["exposes"]}
    by_id["subscription_version"]["contract"]["schema"] += [
        _column("opened_on", "DATE"),
        _column("closed_on", "DATE"),
        _column("grade", "STRING", True),
    ]
    by_id["invoice"]["contract"]["schema"] += [
        _column("paid_on", "DATE"),
        _column("band", "STRING", True),
    ]
    del by_id["invoice"]["contract"]["invariants"]
    namespace = document["extensions"][NAMESPACE]
    del namespace["asOf"]
    halves = {"levels": {"x": "0.5", "y": "0.5"}}
    emits = namespace["emits"]
    emits["subscription_version"]["fidelity"]["columns"].update(
        opened_on=IN_2023, closed_on=LATER, grade=halves
    )
    emits["invoice"]["fidelity"]["columns"].update(
        amount={"range": {"min": "10", "max": "99"}},
        paid_on={"range": {"min": "2023-01-01", "max": "2026-12-31"}},
        band=halves,
    )
    namespace["lifetimes"] = [dict(LIFE)]
    edit(by_id, document)
    declared["exposes"] = list(by_id.values())
    digest = digest_of_contract(declared, subject="the contract").value
    for emit in document["spec"]["emits"]:
        emit["provenance"] = {"contractDigest": digest}
    contract.write_text(yaml.safe_dump(declared, sort_keys=False), "utf-8")
    simulation.write_text(yaml.safe_dump(document, sort_keys=False), "utf-8")
    return target


def _within(by_id: Dict[str, Any], document: Dict[str, Any]) -> None:
    """An invoice is paid within the life of its subscription."""
    document["extensions"][NAMESPACE]["within"] = [
        {"emit": "invoice", "relationship": "subscription", "date": "paid_on"}
    ]


def _band(by_id: Dict[str, Any], document: Dict[str, Any]) -> None:
    """An invoice's band is its subscription's grade, which a dependency sets from the status."""
    by_id["subscription_version"]["contract"]["invariants"] = [
        {"id": "grade_of", "dependency": {"from": ["status"], "to": ["grade"]}}
    ]
    emits = document["extensions"][NAMESPACE]["emits"]
    emits["invoice"]["fidelity"]["columns"]["band"] = {
        "support": {"values": ["x", "y"]},
        "maxCardinality": 2,
        "given": "subscription.grade",
        "levelWeightsGiven": {"x": {"x": "1", "y": "0"}, "y": {"x": "0", "y": "1"}},
    }


def _seats(by_id: Dict[str, Any], document: Dict[str, Any]) -> None:
    """A seat, a history too, whose versions keep to the life of its subscription."""
    seat = copy.deepcopy(by_id["subscription_version"])
    seat["exposeId"] = seat["binding"]["location"]["table"] = "seat"
    seat["contract"]["schema"] = [
        _column("seat_sk", "INT", True),
        _column("seat_id", "INT", True),
        _column("subscription_id", "INT", True),
        _column("valid_from", "DATE", True),
        _column("valid_to", "DATE"),
        _column("grade", "STRING", True),
    ]
    link = by_id["invoice"]["semantics"]["relationships"][0]
    seat["semantics"] = {
        "entities": [
            {"name": "seat_v", "type": "primary", "expr": "seat_sk"},
            {"name": "seat", "type": "natural", "expr": "seat_id"},
        ],
        "dimensions": seat["semantics"]["dimensions"][:2],
        "relationships": [link],
    }
    by_id["seat"] = seat
    document["spec"]["emits"].append({**document["spec"]["emits"][0], "exposeId": "seat"})
    namespace = document["extensions"][NAMESPACE]
    emit = copy.deepcopy(namespace["emits"]["subscription_version"])
    window = {"range": {"min": "2023-01-01", "max": "2025-12-31"}}
    emit["rows"] = 300
    emit["fidelity"]["columns"] = {
        "seat_sk": {"range": {"min": "1", "max": "300"}},
        "seat_id": {"range": {"min": "1", "max": "300"}},
        "valid_from": window,
        "valid_to": dict(window),
        "grade": {"levels": {"g": "0.5", "h": "0.5"}},
    }
    emit["fidelity"]["properties"][0]["column"] = "seat_sk"
    namespace["emits"]["seat"] = emit
    namespace["history"].append(
        {
            "emit": "seat",
            "entities": 150,
            "parent": {"relationship": "subscription", "lifetime": True},
            "versions": {"bins": ["1", "2", "4"], "binWeights": ["0.5", "0.5"]},
            "start": {"bins": ["2023-07-01", "2024-01-01"], "binWeights": ["1"]},
            "length": {"bins": ["30", "200"], "binWeights": ["1"], "closed": "lower"},
            "until": "2025-12-31",
            "tracked": [{"column": "grade", "transitions": {"g": {"h": "1"}, "h": {"g": "1"}}}],
        }
    )


def _drawn_end(by_id: Dict[str, Any], document: Dict[str, Any]) -> None:
    """The lifetime's end is a duration from its start, drawn for each version by itself."""
    document["extensions"][NAMESPACE]["lifetimes"] = [{**LIFE, "duration": dict(LENGTHS)}]


def _by_plan(by_id: Dict[str, Any], document: Dict[str, Any]) -> None:
    """The grade follows the plan, which the history tracks."""
    (rule,) = by_id["subscription_version"]["contract"]["invariants"]
    rule["dependency"]["from"] = ["plan"]


def _final_status(by_id: Dict[str, Any], document: Dict[str, Any]) -> None:
    """Half of the subscriptions are cancelled on their last version, and the band follows the status."""
    namespace = document["extensions"][NAMESPACE]
    namespace["history"][0]["end"] = {
        "mode": "finalVersion",
        "share": "0.5",
        "column": "status",
        "value": "cancelled",
    }
    columns = namespace["emits"]["subscription_version"]["fidelity"]["columns"]
    columns["status"] = {"levels": {"active": "1", "cancelled": "0"}}
    namespace["emits"]["invoice"]["fidelity"]["columns"]["band"].update(
        given="subscription.status",
        levelWeightsGiven={"active": {"x": "1", "y": "0"}, "cancelled": {"x": "0", "y": "1"}},
    )


def _basic(by_id: Dict[str, Any], document: Dict[str, Any]) -> None:
    """The contract says which share of the invoices is for a basic plan; no column is set from it."""
    by_id["invoice"]["contract"]["invariants"] = [
        {
            "id": "basic_only",
            "check": "subscription.plan = 'basic'",
            "mustBeBetween": [0, 100],
            "unit": "percent",
        }
    ]


def _with_entry(by_id: Dict[str, Any], document: Dict[str, Any]) -> None:
    document["extensions"][NAMESPACE]["asOf"] = list(AS_OF)


def _all(*edits: Edit) -> Edit:
    def edit(by_id: Dict[str, Any], document: Dict[str, Any]) -> None:
        for one in edits:
            one(by_id, document)

    return edit


WITHIN = "the within entry of 'invoice' for 'paid_on' follows subscription and reads 'closed_on'"
BOUND = "history (seat).parent.lifetime reads 'closed_on' of 'subscription_version'"
GIVEN = "column 'band' is drawn given subscription."
STATED = "rule 'basic_only' of 'invoice' follows subscription and reads 'plan'"
DIFFERS: List[Any] = [
    pytest.param(_all(_within, _drawn_end), "FLX-6106", WITHIN, id="within"),
    pytest.param(_basic, "FLX-6106", STATED, id="check"),
    pytest.param(_all(_seats, _drawn_end), "FLX-3403", BOUND, id="parent-lifetime"),
    pytest.param(_all(_band, _by_plan), "FLX-3402", GIVEN + "grade", id="given-by-plan"),
    pytest.param(_all(_band, _final_status), "FLX-3402", GIVEN + "status", id="given-final-status"),
]


def _unrefused(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every plan as an engine without the refusal made it."""
    execute = pipeline.execute

    def called(*args: Any, **options: Any) -> Any:
        era = replace(options.get("era", pipeline.PlanEra()), unnamed_versions=True)
        return execute(*args, **{**options, "era": era})

    monkeypatch.setattr(pipeline, "execute", called)


@pytest.mark.parametrize(("edit", "code", "says"), DIFFERS)
def test_a_read_that_differs_by_the_version_is_refused_and_a_recorded_plan_replays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, edit: Edit, code: str, says: str
) -> None:
    bundle, state = _bundle(tmp_path, edit), tmp_path / "state"
    for result in (run(bundle, state_dir=tmp_path / "new"), validate(bundle)):
        assert not result.success and result.error_code == code, result.stderr
        assert says in (result.stderr or "")
    assert not list((tmp_path / "new").rglob("*.ndjson"))
    with monkeypatch.context() as patched:
        _unrefused(patched)
        made = run(bundle, state_dir=state)
    assert made.success, made.stderr
    run_id = made.artifacts["plan"]["run_id"]
    receipt = json.loads(RunLayout.for_state_dir(state, run_id).receipt_path.read_text("utf-8"))
    for jobs in (1, 2):
        again = replay(
            bundle, run_id=run_id, assert_digest=receipt["runDigest"], state_dir=state, jobs=jobs
        )
        assert again.success, again.stderr


@pytest.mark.parametrize(
    ("edit", "accepted"),
    [
        (_all(_within, _drawn_end, _with_entry), True),
        (_all(_basic, _with_entry), True),
        (_all(_seats, _drawn_end, _with_entry), False),
        (_all(_band, _by_plan, _with_entry), False),
        (_all(_band, _final_status, _with_entry), False),
    ],
    ids=["within", "check", "parent-lifetime", "given-by-plan", "given-final-status"],
)
def test_an_asof_entry_helps_a_path_and_no_other_read(
    tmp_path: Path, edit: Edit, accepted: bool
) -> None:
    result = validate(_bundle(tmp_path, edit))
    assert result.success is accepted, result.stderr


def test_a_rule_over_the_versions_own_key_reads_that_version_and_verifies(tmp_path: Path) -> None:
    """Each invoice names one version, and copies the plan the history tracks on it."""

    def edit(by_id: Dict[str, Any], document: Dict[str, Any]) -> None:
        invoice = by_id["invoice"]
        invoice["contract"]["schema"].append(_column("subscription_sk", "INT", True))
        (link,) = invoice["semantics"]["relationships"]
        link["fromColumns"] = link["toColumns"] = ["subscription_sk"]
        invoice["contract"]["invariants"] = [
            {"id": "plan_then", "derive": "band", "expr": "subscription.plan"}
        ]
        columns = document["extensions"][NAMESPACE]["emits"]["invoice"]["fidelity"]["columns"]
        columns["subscription_sk"] = {"range": {"min": "1", "max": "200"}}

    made = run(_bundle(tmp_path, edit), state_dir=tmp_path / "state", verify=True)
    assert made.success, made.stderr
    layout = RunLayout.for_state_dir(tmp_path / "state", made.artifacts["plan"]["run_id"])
    versions = {row["subscription_sk"]: row for row in _rows(layout, "subscription_version")}
    invoices = _rows(layout, "invoice")
    assert len(invoices) == ROWS
    assert all(row["band"] == versions[row["subscription_sk"]]["plan"] for row in invoices)


def test_what_every_version_holds_is_read_alike_and_verifies(tmp_path: Path) -> None:
    """The lifetime, the bound of the seats and the band all read cells that no version changes."""
    bundle = _bundle(tmp_path, _all(_within, _seats, _band))
    made = run(bundle, state_dir=tmp_path / "state", verify=True)
    assert made.success, made.stderr
    layout = RunLayout.for_state_dir(tmp_path / "state", made.artifacts["plan"]["run_id"])
    chains = _subscriptions(_rows(layout, "subscription_version"))
    assert any(len({version["plan"] for version in chain}) > 1 for chain in chains.values())
    invoices = _rows(layout, "invoice")
    assert len(invoices) == ROWS
    for invoice in invoices:
        for version in chains[invoice["subscription_id"]]:
            assert version["opened_on"] <= invoice["paid_on"] <= version["closed_on"]
            assert invoice["band"] == version["grade"]
    for seat in _rows(layout, "seat"):
        for version in chains[seat["subscription_id"]]:
            assert version["opened_on"] <= seat["valid_from"] <= version["closed_on"]


def test_a_check_with_an_asof_entry_counts_the_version_valid_on_the_date(tmp_path: Path) -> None:
    bundle, state = _bundle(tmp_path, _all(_basic, _with_entry)), tmp_path / "state"
    made = run(bundle, state_dir=state)
    assert made.success, made.stderr
    run_id = made.artifacts["plan"]["run_id"]
    layout = RunLayout.for_state_dir(state, run_id)
    chains = _subscriptions(_rows(layout, "subscription_version"))
    first = dated = 0
    for invoice in _rows(layout, "invoice"):
        versions, day = chains[invoice["subscription_id"]], invoice["invoice_date"]
        first += versions[0]["plan"] == "basic"
        dated += any(
            version["valid_from"] <= day
            and (version["valid_to"] is None or day < version["valid_to"])
            and version["plan"] == "basic"
            for version in versions
        )
    assert first != dated
    found = verify(bundle, run_id=run_id, state_dir=state)
    assert found.success, found.stderr
    (line,) = [
        row for row in found.artifacts["rules"]["emits"]["invoice"] if row["rule"] == "basic_only"
    ]
    assert (line["satisfied"], line["total"]) == (dated, ROWS)
