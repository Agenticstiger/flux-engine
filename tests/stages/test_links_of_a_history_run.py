# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A run whose history carries a foreign key: what reads through it follows the stored key (ADR 0017 section 6).

Each subscription version names an agent, and the agent is not the history's parent, so every version
stores the agent its subscription's first version picked. The history copies the agent's code, an
invoice is dated within the employment of its subscription's agent, and the snapshot and the change
events take the code from the version. A plan recorded before the link followed the stored key has no
``linkedRows`` key and replays its bytes. The readers of one plan are ``tests/generator/test_links_of_a_history.py``'s.
"""

from __future__ import annotations

import copy
import shutil
from datetime import date
from pathlib import Path
from typing import Any, Callable, Dict, List, NamedTuple

import pytest
import yaml

from flux_engine.core.digest import digest_of_document
from flux_engine.stages import _parallel as parallel
from flux_engine.stages import pipeline
from flux_engine.stages.apply import load_recorded_plan
from flux_engine.stages.layout import RunLayout
from flux_engine.stages.replay import replay
from flux_engine.stages.verify import verify

from ._fleet import plan_refused, run_bundle
from ._same_run import assert_same_run_at_one_and_four_jobs, assert_shares_join_to_the_run
from .test_asof_run import NAMESPACE, valid_version
from .test_declared_range_replay import recorded_digest, run_as_before
from .test_history_run import _rows, _subscriptions
from .test_verify_as_of_links import WIDE, _column

pytestmark = pytest.mark.integration

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "history-projections"
KEY = "linkedRows"
VERSION, SNAPSHOT, CHANGE = "subscription_version", "subscription_current", "subscription_change"
AGENTS = 5
Edit = Callable[[Dict[str, Any], Dict[str, Any]], None]
CODES = {"range": {"min": "1", "max": "9999"}}
AGENT_COLUMNS = {
    "agent_id": {"range": {"min": "1", "max": str(AGENTS)}},
    "code": CODES,
    "hired_on": {"range": {"min": "2023-01-01", "max": "2023-06-30"}},
    "left_on": {"range": {"min": "2023-07-01", "max": "2025-12-31"}},
}


def _agents(contract: Dict[str, Any]) -> None:
    by_id = {entry["exposeId"]: entry for entry in contract["exposes"]}
    agent = copy.deepcopy(by_id["customer"])
    agent["exposeId"] = agent["binding"]["location"]["table"] = "agent"
    agent["contract"]["schema"] = [
        _column("agent_id", "INT", True),
        _column("code", "INT", True),
        _column("hired_on", "DATE", True),
        _column("left_on", "DATE", True),
    ]
    agent["semantics"] = {"entities": [{"name": "agent", "type": "primary", "expr": "agent_id"}]}
    contract["exposes"].append(agent)
    for name in (VERSION, SNAPSHOT, CHANGE):
        by_id[name]["contract"]["schema"] += [
            _column("agent_id", "INT"),
            _column("agent_code", "INT"),
        ]
    by_id[VERSION]["semantics"]["relationships"].append(
        {
            "name": "agent",
            "to": "agent",
            "fromColumns": ["agent_id"],
            "toColumns": ["agent_id"],
            "cardinality": "many_to_one",
        }
    )
    by_id[VERSION]["contract"]["invariants"] = [
        {"id": "code_of_agent", "derive": "agent_code", "expr": "agent.code"}
    ]
    by_id["invoice"]["contract"]["schema"].append(_column("served_on", "DATE"))


def _nothing(contract: Dict[str, Any], document: Dict[str, Any]) -> None:
    """No change to the bundle."""


def _case(root: Path, *, read: bool = True, edit: Edit = _nothing) -> Path:
    """The projections bundle with an agent on each version; unless *read*, nothing follows its link.

    *edit* changes the contract and the Simulation last.
    """
    target = root / "bundle"
    shutil.copytree(FIXTURE, target)
    (contract_path,) = target.glob("*.fluid.yml")
    contract = yaml.safe_load(contract_path.read_text("utf-8"))
    _agents(contract)
    path = target / "simulation.flux.yml"
    document = yaml.safe_load(path.read_text("utf-8"))
    namespace = document["extensions"][NAMESPACE]
    emits = namespace["emits"]
    emits["agent"] = copy.deepcopy(emits["customer"])
    emits["agent"]["rows"] = AGENTS
    emits["agent"]["fidelity"]["columns"] = copy.deepcopy(AGENT_COLUMNS)
    emits["agent"]["fidelity"]["properties"][0]["column"] = "agent_id"
    for name in (VERSION, SNAPSHOT, CHANGE):
        emits[name]["fidelity"]["columns"].update(
            agent_id=AGENT_COLUMNS["agent_id"], agent_code=CODES
        )
    emits["invoice"]["fidelity"]["columns"]["served_on"] = WIDE
    if read:
        namespace["lifetimes"] = [{"emit": "agent", "start": "hired_on", "end": "left_on"}]
        namespace["within"] = [
            {"emit": "invoice", "relationship": "subscription.agent", "date": "served_on"}
        ]
    else:
        for entry in contract["exposes"]:
            if entry["exposeId"] == VERSION:
                del entry["contract"]["invariants"]
    document["spec"]["emits"].append({**document["spec"]["emits"][0], "exposeId": "agent"})
    edit(contract, document)
    digest = digest_of_document(contract, subject=f"contractDigest:{contract['id']}").value
    for emit in document["spec"]["emits"]:
        emit["provenance"]["contractDigest"] = digest
    contract_path.write_text(yaml.safe_dump(contract, sort_keys=False), "utf-8")
    path.write_text(yaml.safe_dump(document, sort_keys=False), "utf-8")
    return target


class _Run(NamedTuple):
    bundle: Path
    state: Path
    layout: RunLayout


@pytest.fixture(scope="module")
def made(tmp_path_factory: pytest.TempPathFactory) -> _Run:
    root = tmp_path_factory.mktemp("agents")
    bundle = _case(root)
    return _Run(bundle, root / "state", run_bundle(bundle, root / "state"))


def _agents_of(layout: RunLayout) -> Dict[Any, Dict[str, Any]]:
    return {row["agent_id"]: row for row in _rows(layout, "agent")}


def _miscoded(layout: RunLayout, emit: str) -> List[Dict[str, Any]]:
    """The rows of *emit* whose code is not that of the agent they name."""
    agents = _agents_of(layout)
    rows = _rows(layout, emit)
    assert rows
    return [row for row in rows if row["agent_code"] != agents[row["agent_id"]]["code"]]


@pytest.mark.parametrize("emit", [VERSION, SNAPSHOT, CHANGE])
def test_the_code_is_the_stored_agents_in_the_history_and_its_projections(
    made: _Run, emit: str
) -> None:
    assert _miscoded(made.layout, emit) == []


def test_a_date_lies_within_the_employment_of_the_stored_agent(made: _Run) -> None:
    agents = _agents_of(made.layout)
    named = {row["subscription_id"]: row["agent_id"] for row in _rows(made.layout, VERSION)}
    for invoice in _rows(made.layout, "invoice"):
        agent = agents[named[invoice["subscription_id"]]]
        assert agent["hired_on"] <= invoice["served_on"] <= agent["left_on"]


def test_verify_passes_the_run(made: _Run) -> None:
    verified = verify(made.bundle, run_id=made.layout.run_id, state_dir=made.state)
    assert verified.success, verified.stderr
    emits = verified.artifacts["rules"]["emits"]
    for emit, rule in (
        (VERSION, "code_of_agent"),
        ("invoice", "within:subscription.agent.served_on"),
    ):
        (line,) = [item for item in emits[emit] if item["rule"] == rule]
        assert line["total"] > 0 and line["satisfied"] == line["total"], line


def test_the_run_is_the_same_at_one_and_four_jobs_and_in_shares(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = _case(tmp_path)
    monkeypatch.setattr(parallel, "MIN_ROWS_PER_JOB", 40)
    assert_same_run_at_one_and_four_jobs(bundle)
    assert_shares_join_to_the_run(
        bundle, tmp_path, run_bundle, 3, [VERSION, "invoice", SNAPSHOT, CHANGE]
    )


def test_the_plan_has_the_key_and_the_run_replays(made: _Run) -> None:
    assert load_recorded_plan(made.layout)[KEY] == "named"
    digest = recorded_digest(made.state, made.layout.run_id)
    replayed = replay(
        made.bundle, run_id=made.layout.run_id, assert_digest=digest, state_dir=made.state, jobs=4
    )
    assert replayed.success, replayed.stderr


def test_a_plan_recorded_without_the_key_replays_its_own_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle, state = _case(tmp_path), tmp_path / "state"
    layout, digest = run_as_before(
        bundle,
        state,
        monkeypatch,
        "_planned_with_projections",
        era=pipeline.PlanEra(linked_rows=False),
    )
    assert KEY not in load_recorded_plan(layout)
    assert _miscoded(layout, VERSION)
    recorded = {emit: layout.emit_path(emit).read_bytes() for emit in (VERSION, "invoice")}
    for jobs in (1, 4):
        replayed = replay(
            bundle, run_id=layout.run_id, assert_digest=digest, state_dir=state, jobs=jobs
        )
        assert replayed.success, replayed.stderr
        for emit, lines in recorded.items():
            assert layout.emit_path(emit).read_bytes() == lines


def test_a_carried_key_nothing_reads_through_leaves_the_plan_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = _case(tmp_path, read=False)
    before, _ = run_as_before(
        bundle,
        tmp_path / "before",
        monkeypatch,
        "_planned_with_projections",
        era=pipeline.PlanEra(linked_rows=False),
    )
    after = load_recorded_plan(run_bundle(bundle, tmp_path / "after"))
    assert KEY not in after
    assert after["planDigest"] == load_recorded_plan(before)["planDigest"]


def _version_link(name: str, column: str) -> Dict[str, Any]:
    return {
        "name": name,
        "to": VERSION,
        "fromColumns": [column],
        "toColumns": ["subscription_id"],
        "cardinality": "many_to_one",
    }


def _audited(contract: Dict[str, Any], document: Dict[str, Any], links: List[str]) -> None:
    """Each of *links* of the change events dated by an entry, and read by a table of audits."""
    by_id = {entry["exposeId"]: entry for entry in contract["exposes"]}
    audit = copy.deepcopy(by_id["invoice"])
    audit["exposeId"] = audit["binding"]["location"]["table"] = "audit"
    audit["contract"] = {
        "schema": [
            _column("audit_id", "INT", True),
            _column("event_id", "INT", True),
            *(_column(f"{link}_from", "DATE") for link in links),
        ]
    }
    audit["semantics"] = {
        "entities": [{"name": "audit", "type": "primary", "expr": "audit_id"}],
        "relationships": [
            {
                "name": "change",
                "to": CHANGE,
                "fromColumns": ["event_id"],
                "toColumns": ["event_id"],
                "cardinality": "many_to_one",
            }
        ],
    }
    contract["exposes"].append(audit)
    namespace = document["extensions"][NAMESPACE]
    entry = copy.deepcopy(namespace["emits"]["customer"])
    entry["fidelity"]["columns"] = {"audit_id": {"range": {"min": "1", "max": "50"}}}
    entry["fidelity"]["properties"][0]["column"] = "audit_id"
    entry["rules"] = [
        {
            "id": f"{link}_from",
            "language": "flux-expr/2",
            "derive": f"{link}_from",
            "expr": f"change.{link}.valid_from",
        }
        for link in links
    ]
    namespace["emits"]["audit"] = entry
    namespace["asOf"] = [
        {"emit": CHANGE, "relationship": link, "date": "changed_at"} for link in links
    ]
    document["spec"]["emits"].append({**document["spec"]["emits"][0], "exposeId": "audit"})


def _change(contract: Dict[str, Any], column: str) -> None:
    """A column of the change events, and a relationship of its name to the history."""
    (change,) = [entry for entry in contract["exposes"] if entry["exposeId"] == CHANGE]
    change["contract"]["schema"].append(_column(column, "INT"))
    change["semantics"]["relationships"].append(_version_link(column, column))


def _own_key(contract: Dict[str, Any], document: Dict[str, Any]) -> None:
    _audited(contract, document, ["subscription"])


def _image(contract: Dict[str, Any], document: Dict[str, Any]) -> None:
    """The key is the after image of the history's, under a name the history does not have."""
    _change(contract, "mirror")
    namespace = document["extensions"][NAMESPACE]
    namespace["events"][0]["after"]["mirror"] = "subscription_id"
    namespace["events"][0]["on"] = ["c", "u"]
    namespace["emits"][CHANGE]["fidelity"]["columns"]["mirror"] = {
        "range": {"min": "1", "max": "60"}
    }
    _audited(contract, document, ["mirror"])


def _beside_a_drawn_key(contract: Dict[str, Any], document: Dict[str, Any]) -> None:
    _change(contract, "other")
    _audited(contract, document, ["subscription", "other"])


def _undated(contract: Dict[str, Any], document: Dict[str, Any]) -> None:
    """No entry, and a column every version shares: the read a history allows without a date."""
    _audited(contract, document, ["subscription"])
    namespace = document["extensions"][NAMESPACE]
    del namespace["asOf"]
    namespace["emits"]["audit"]["rules"][0]["expr"] = "change.subscription.started_on"


def _snapshot(contract: Dict[str, Any], document: Dict[str, Any]) -> None:
    """The audit names a row of the snapshot, whose agent is its version's."""
    _undated(contract, document)
    by_id = {entry["exposeId"]: entry for entry in contract["exposes"]}
    agent = copy.deepcopy(by_id[VERSION]["semantics"]["relationships"][-1])
    by_id[SNAPSHOT]["semantics"]["relationships"] = [agent]
    link = by_id["audit"]["semantics"]["relationships"][0]
    link.update(name="current", to=SNAPSHOT, toColumns=["subscription_id"])
    rule = document["extensions"][NAMESPACE]["emits"]["audit"]["rules"][0]
    rule["expr"] = "current.agent.hired_on"


@pytest.mark.parametrize(
    ("edit", "path", "key"),
    [
        (_own_key, "change.subscription", "subscription_id"),
        (_image, "change.mirror", "mirror"),
        (_beside_a_drawn_key, "change.subscription", "subscription_id"),
        (_undated, "change.subscription", "subscription_id"),
        (_snapshot, "current.agent", "agent_id"),
    ],
    ids=["own-key", "after-image", "beside-a-drawn-key", "no-entry", "snapshot"],
)
def test_a_link_whose_key_a_projection_sets_is_not_read_through(
    tmp_path: Path, edit: Edit, path: str, key: str
) -> None:
    """The relationship draws a row, and the projected table stores the version's key.

    The two name different rows, so no other table reads on through the link, dated or not (ADR
    0027). The message names the path and the key, and says what to read instead.
    """
    refused = plan_refused(_case(tmp_path, edit=edit), tmp_path / "state")
    said = " ".join(refused.stderr.split())
    assert "FLX-3403" in said and f"reads through {path}" in said and repr(key) in said
    assert "Read a column" in said and "set one there by a rule" in said


MONTH = "subscription_month"


def _given_plan(contract: Dict[str, Any], document: Dict[str, Any], emit: str) -> None:
    """A column of *emit* drawn given the plan of the subscription its link reaches."""
    by_id = {entry["exposeId"]: entry for entry in contract["exposes"]}
    by_id[emit]["contract"]["schema"].append(_column("note", "STRING"))
    plans = ("basic", "pro", "team")
    document["extensions"][NAMESPACE]["emits"][emit]["fidelity"]["columns"]["note"] = {
        "given": "subscription.plan",
        "levelWeightsGiven": {
            plan: {**{level: str(int(level == plan)) for level in plans}, "set": "0"}
            for plan in plans
        },
    }


def _overridden(contract: Dict[str, Any], document: Dict[str, Any], *, every: bool) -> None:
    """A kind of the periods overrides the column; unless *every*, the other kind's rows draw it."""
    _given_plan(contract, document, MONTH)
    entry = document["extensions"][NAMESPACE]["periods"][0]
    sets = {"count": 1, "overrides": {"note": "set"}}
    entry["kinds"] = [sets, copy.deepcopy(sets) if every else {"count": 1}]


def _copied_key(contract: Dict[str, Any], document: Dict[str, Any]) -> None:
    """The events copy their team through the agent, whose key is the version's."""
    by_id = {entry["exposeId"]: entry for entry in contract["exposes"]}
    team = copy.deepcopy(by_id["customer"])
    team["exposeId"] = team["binding"]["location"]["table"] = "team"
    team["contract"]["schema"] = [_column("team_id", "INT", True)]
    team["semantics"] = {"entities": [{"name": "team", "type": "primary", "expr": "team_id"}]}
    contract["exposes"].append(team)

    def link(name: str, **more: Any) -> Dict[str, Any]:
        columns = [f"{name}_id"]
        ends = {"fromColumns": columns, "toColumns": columns}
        return {"name": name, "to": name, **ends, "cardinality": "many_to_one", **more}

    by_id["agent"]["contract"]["schema"].append(_column("team_id", "INT", True))
    by_id["agent"]["semantics"]["relationships"] = [link("team")]
    by_id[CHANGE]["contract"]["schema"].append(_column("team_id", "INT"))
    by_id[CHANGE]["semantics"]["relationships"] += [
        link("agent", sharedColumns=["team_id"]),
        link("team"),
    ]
    namespace = document["extensions"][NAMESPACE]
    namespace["copies"] = True
    entry = copy.deepcopy(namespace["emits"]["customer"])
    entry["rows"] = 20
    entry["fidelity"]["columns"] = {"team_id": {"range": {"min": "1", "max": "20"}}}
    entry["fidelity"]["properties"][0]["column"] = "team_id"
    namespace["emits"]["team"] = entry
    document["spec"]["emits"].append({**document["spec"]["emits"][0], "exposeId": "team"})


@pytest.mark.parametrize(
    ("edit", "said"),
    [
        (lambda c, d: _given_plan(c, d, CHANGE), "'note' of 'subscription_change' is drawn given"),
        (lambda c, d: _overridden(c, d, every=False), f"'note' of '{MONTH}' is drawn given"),
        (_copied_key, "'team_id' of 'subscription_change' is copied through"),
    ],
    ids=["given", "given-beside-an-override", "copied-key"],
)
def test_a_column_that_follows_a_link_whose_key_the_projection_sets_is_refused(
    tmp_path: Path, edit: Edit, said: str
) -> None:
    refused = plan_refused(_case(tmp_path, edit=edit), tmp_path / "state")
    text = " ".join(refused.stderr.split())
    assert "FLX-3403" in text and said in text


def test_a_given_no_row_keeps_is_not_refused(tmp_path: Path) -> None:
    """Every kind of the periods overrides the column, so no row holds what the link would give it."""
    bundle = _case(tmp_path, edit=lambda c, d: _overridden(c, d, every=True))
    rows = _rows(run_bundle(bundle, tmp_path / "state"), MONTH)
    assert rows and {row["note"] for row in rows} == {"set"}


def test_a_plan_recorded_with_such_a_read_replays_its_own_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle, state = _case(tmp_path, edit=_undated), tmp_path / "state"
    layout, digest = run_as_before(
        bundle,
        state,
        monkeypatch,
        "_planned_with_projections",
        era=pipeline.PlanEra(projected_links=True),
    )
    recorded = layout.emit_path("audit").read_bytes()
    for jobs in (1, 4):
        replayed = replay(
            bundle, run_id=layout.run_id, assert_digest=digest, state_dir=state, jobs=jobs
        )
        assert replayed.success, replayed.stderr
        assert layout.emit_path("audit").read_bytes() == recorded


def test_a_dated_link_whose_key_a_projected_table_draws_is_read_through(tmp_path: Path) -> None:
    def edit(contract: Dict[str, Any], document: Dict[str, Any]) -> None:
        _change(contract, "other")
        _audited(contract, document, ["other"])

    layout = run_bundle(_case(tmp_path, edit=edit), tmp_path / "state")
    assert load_recorded_plan(layout)[KEY] == "named"
    chains = _subscriptions(_rows(layout, VERSION))
    changes = {row["event_id"]: row for row in _rows(layout, CHANGE)}
    read = 0
    for row in _rows(layout, "audit"):
        change = changes[row["event_id"]]
        on = date.fromisoformat(change["changed_at"])
        found = valid_version(chains[change["other"]], on)
        assert row["other_from"] == (None if found is None else found["valid_from"])
        read += found is not None
    assert read > 0
