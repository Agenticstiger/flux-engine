# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A link whose key a contract dependency sets reads the row the stored key names (EXPR-SPEC-2 sections 6 and 8).

A dependency draws its ``to`` column once for each key, so the row the relationship would pick for
itself is another one. ``tests/fixtures/library-dependencies`` holds each form: one source column, NULL
on some rows; two source columns; a chain of dependencies; a source a rule sets, with NULL keys, a
condition and a sentinel on the link; and a history whose tracked plan decides the key. Its own rules, a
shared column, a ``within`` date and a change event read the link, and a probe reads every such link from
another table. Every expected value is a join the test makes over the written rows.
"""

from __future__ import annotations

import shutil
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Set, Tuple

import pytest
import yaml

from flux_engine.core.digest import digest_of_document
from flux_engine.generator import relations, rules
from flux_engine.stages import _parallel as parallel
from flux_engine.stages import pipeline
from flux_engine.stages.apply import load_recorded_plan
from flux_engine.stages.layout import RunLayout
from flux_engine.stages.replay import replay
from flux_engine.stages.verify import verify

from ._fleet import plan_refused, run_bundle
from ._same_run import (
    assert_same_emits,
    assert_same_run_at_one_and_four_jobs,
    assert_shares_join_to_the_run,
)
from .test_asof_run import valid_version
from .test_declared_range_replay import recorded_digest, run_as_before
from .test_every_link_of_a_history import _entry, _misread, _primary, _probed, _table
from .test_history_run import _rows

pytestmark = pytest.mark.integration

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "library-dependencies"
KEY = "linkedRows"
TABLES = ["book", "loan", "visit", "member_version", "member_change"]
#: Each column read through such a link: its table, the key's column, the table reached, and the column there.
READS = [
    ("book", "branch_code", "branch_id", "branch", "code"),
    ("book", "quarter", "branch_id", "branch", "quarter"),
    ("loan", "desk_label", "desk_id", "desk", "label"),
    ("loan", "branch_code", "branch_id", "branch", "code"),
    ("member_version", "desk_label", "desk_id", "desk", "label"),
    ("member_change", "desk_label", "desk_id", "desk", "label"),
]


class _Run(NamedTuple):
    bundle: Path
    state: Path
    layout: RunLayout


@pytest.fixture(scope="module")
def made(tmp_path_factory: pytest.TempPathFactory) -> _Run:
    root = tmp_path_factory.mktemp("dependencies")
    shutil.copytree(FIXTURE, root / "bundle")
    return _Run(root / "bundle", root / "state", run_bundle(root / "bundle", root / "state"))


def _by_key(layout: RunLayout, table: str) -> Dict[Any, Dict[str, Any]]:
    return {row[f"{table}_id"]: row for row in _rows(layout, table)}


@pytest.mark.parametrize(
    ("table", "column", "key", "target", "read"), READS, ids=[f"{t}-{c}" for t, c, *_ in READS]
)
def test_a_read_reaches_the_row_the_stored_key_names(
    made: _Run, table: str, column: str, key: str, target: str, read: str
) -> None:
    named = _by_key(made.layout, target)
    rows = _rows(made.layout, table)
    assert len({row[key] for row in rows}) > 1
    assert [row for row in rows if row[column] != named[row[key]][read]] == []


def test_a_row_whose_source_is_null_reads_the_row_of_its_own_draw(made: _Run) -> None:
    named = _by_key(made.layout, "branch")
    rows = [row for row in _rows(made.layout, "book") if row["genre"] is None]
    assert len({row["branch_id"] for row in rows}) > 1, "each such row draws its branch for itself"
    assert all(row["branch_code"] == named[row["branch_id"]]["code"] for row in rows)


def test_a_null_key_reaches_no_row_and_the_copy_holds_the_sentinel(made: _Run) -> None:
    named = _by_key(made.layout, "desk")
    rows = _rows(made.layout, "visit")
    assert all(row["desk_id"] is None for row in rows if row["age"] < 6)
    unlinked = [row for row in rows if row["desk_id"] is None]
    assert any(row["age"] >= 6 for row in unlinked), "the dependency's band leaves NULL keys too"
    assert all(row["desk_label"] == 0 for row in unlinked)
    linked = [row for row in rows if row["desk_id"] is not None]
    assert linked and all(row["desk_label"] == named[row["desk_id"]]["label"] for row in linked)


def test_a_date_lies_within_the_lifetime_of_the_stored_branch(made: _Run) -> None:
    named = _by_key(made.layout, "branch")
    for row in _rows(made.layout, "loan"):
        branch = named[row["branch_id"]]
        assert branch["opened_on"] <= row["loaned_on"] <= branch["closed_on"]


def test_verify_passes_the_run(made: _Run) -> None:
    verified = verify(made.bundle, run_id=made.layout.run_id, state_dir=made.state)
    assert verified.success, verified.stderr


# --- every link whose key a dependency sets, from another table --------------------------------


def _dependency_links(bundle: Path) -> Set[Tuple[str, str]]:
    """The table and name of each relationship whose key a dependency of the contract sets."""
    (path,) = bundle.glob("*.fluid.yml")
    found = set()
    for expose in yaml.safe_load(path.read_text("utf-8"))["exposes"]:
        rules = expose["contract"].get("invariants", [])
        keys = {name for rule in rules for name in rule.get("dependency", {}).get("to", [])}
        for link in expose["semantics"].get("relationships", []):
            if keys & set(link["fromColumns"]):
                found.add((expose["exposeId"], link["name"]))
    return found


def test_every_link_whose_key_a_dependency_sets_reads_the_row_it_names(tmp_path: Path) -> None:
    links = _dependency_links(FIXTURE)
    assert len(links) == 5
    bundle = tmp_path / "bundle"
    probes = _probed(FIXTURE, bundle)
    probed = {(table, link.name) for table, found in probes.items() for link in found}
    assert links <= probed
    layout = run_bundle(bundle, tmp_path / "state")
    (path,) = bundle.glob("*.fluid.yml")
    keys = {
        expose["exposeId"]: _primary(expose)
        for expose in yaml.safe_load(path.read_text("utf-8"))["exposes"]
    }
    assert _misread(layout, probes, keys) == {}


# --- a key the versions of an entity differ in ---------------------------------------------------


def _noted(root: Path, *, dated: bool) -> Path:
    """The fixture with a table of notes, each on a member, that reads ``member.desk.label``.

    The member's plan decides the desk, so the key the path goes on through differs by version. When
    *dated*, an ``asOf`` entry says which version a note reads.
    """
    bundle = root / "bundle"
    shutil.copytree(FIXTURE, bundle)
    contract, path = bundle / "library.fluid.yml", bundle / "simulation.flux.yml"
    declared = yaml.safe_load(contract.read_text("utf-8"))
    (book,) = [entry for entry in declared["exposes"] if entry["exposeId"] == "book"]
    schema = [
        {"name": "note_id", "type": "INT", "required": True},
        {"name": "member_id", "type": "INT", "required": True},
        {"name": "noted_on", "type": "DATE", "required": True},
        {"name": "label_then", "type": "INT"},
    ]
    link = ("member", "member_version", "member_id", "member_id")
    declared["exposes"].append(_table(book, "note", schema, [link]))
    document = yaml.safe_load(path.read_text("utf-8"))
    namespace = document["extensions"]["com.agentics.flux/1"]
    days = {"range": {"min": "2023-01-01", "max": "2025-12-31"}}
    ids = {"range": {"min": "1", "max": "300"}}
    entry = _entry(300, {"note_id": ids, "noted_on": days}, "note_id")
    rule = {"id": "label_then", "derive": "label_then", "expr": "member.desk.label"}
    entry["rules"] = [{**rule, "language": "flux-expr/2"}]
    namespace["emits"]["note"] = entry
    if dated:
        namespace["asOf"] = [{"emit": "note", "relationship": "member", "date": "noted_on"}]
    document["spec"]["emits"].append({**document["spec"]["emits"][0], "exposeId": "note"})
    digest = digest_of_document(declared, subject=f"contractDigest:{declared['id']}").value
    for emit in document["spec"]["emits"]:
        emit["provenance"]["contractDigest"] = digest
    contract.write_text(yaml.safe_dump(declared, sort_keys=False), "utf-8")
    path.write_text(yaml.safe_dump(document, sort_keys=False), "utf-8")
    return bundle


def test_a_path_on_through_a_key_that_differs_by_version_has_to_name_the_version(
    tmp_path: Path,
) -> None:
    """The link reads the row the key names, and nothing says which version's key is meant."""
    refused = plan_refused(_noted(tmp_path, dated=False), tmp_path / "state")
    said = " ".join(refused.stderr.split())
    assert "FLX-6106" in said and "'desk_id' of 'member_version'" in said
    assert "declare asOf for note.member" in said


def test_with_an_as_of_entry_the_path_reads_the_desk_of_the_version_valid_on_the_date(
    tmp_path: Path,
) -> None:
    layout = run_bundle(_noted(tmp_path, dated=True), tmp_path / "state")
    desks = _by_key(layout, "desk")
    chains: Dict[Any, List[Dict[str, Any]]] = {}
    for version in _rows(layout, "member_version"):
        chains.setdefault(version["member_id"], []).append(version)
    read = later = 0
    for note in _rows(layout, "note"):
        chain = chains[note["member_id"]]
        found = valid_version(chain, date.fromisoformat(note["noted_on"]))
        assert note["label_then"] == (None if found is None else desks[found["desk_id"]]["label"])
        read += found is not None
        later += found is not None and found["desk_id"] != chain[0]["desk_id"]
    assert read > 0 and later > 0


# --- one run, however it is cut, and the runs made before ----------------------------------------


def test_the_run_is_the_same_at_one_and_four_jobs_and_in_shares(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = tmp_path / "bundle"
    shutil.copytree(FIXTURE, bundle)
    monkeypatch.setattr(parallel, "MIN_ROWS_PER_JOB", 40)
    assert_same_run_at_one_and_four_jobs(bundle)
    assert_shares_join_to_the_run(bundle, tmp_path, run_bundle, 3, TABLES)


def test_the_rows_made_ahead_are_the_rows_read_one_by_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pass makes the rows its keys name together; leaving that out moves no byte."""
    bundle = tmp_path / "bundle"
    shutil.copytree(FIXTURE, bundle)
    ahead: Set[Tuple[str, str]] = set()
    named_ahead = rules._Pass.named_ahead

    def spy(context: Any, relationship: str, cells: Any) -> List[int]:
        found = named_ahead(context, relationship, cells)
        if found:
            ahead.add((context.plan.expose.expose_id, relationship))
        return found

    with monkeypatch.context() as patched:
        patched.setattr(rules._Pass, "named_ahead", spy)
        together = pipeline.execute(bundle, jobs=1)
    # A chain's second key and an age group's desk wait on a cell a rule sets, so they are read singly.
    assert ahead == {("book", "branch"), ("loan", "desk"), ("member_version", "desk")}
    with monkeypatch.context() as patched:
        patched.setattr(relations, "make_named_ahead", lambda *_: None)
        singly = pipeline.execute(bundle, jobs=1)
    assert_same_emits(together, singly)


def test_the_plan_has_the_key_and_the_run_replays(made: _Run) -> None:
    assert load_recorded_plan(made.layout)[KEY] == "named"
    digest = recorded_digest(made.state, made.layout.run_id)
    replayed = replay(
        made.bundle, run_id=made.layout.run_id, assert_digest=digest, state_dir=made.state, jobs=4
    )
    assert replayed.success, replayed.stderr


def _before(
    bundle: Path, state: Path, monkeypatch: pytest.MonkeyPatch
) -> Tuple[RunLayout, str, Dict[str, List[Dict[str, Any]]]]:
    """The run as an engine made it that read the relationship's own pick, its digest and its rows."""
    era = pipeline.PlanEra(linked_rows=False)
    layout, digest = run_as_before(bundle, state, monkeypatch, "_planned_with_projections", era=era)
    return layout, digest, {table: _rows(layout, table) for table in TABLES}


def test_a_plan_recorded_without_the_key_replays_its_own_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle, state = tmp_path / "bundle", tmp_path / "state"
    shutil.copytree(FIXTURE, bundle)
    layout, digest, recorded = _before(bundle, state, monkeypatch)
    assert KEY not in load_recorded_plan(layout)
    named = _by_key(layout, "branch")
    assert any(row["branch_code"] != named[row["branch_id"]]["code"] for row in recorded["book"])
    for jobs in (1, 4):
        replayed = replay(
            bundle, run_id=layout.run_id, assert_digest=digest, state_dir=state, jobs=jobs
        )
        assert replayed.success, replayed.stderr
        assert {table: _rows(layout, table) for table in TABLES} == recorded


def test_only_what_reads_through_the_link_moves(
    made: _Run, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout, _, before = _before(made.bundle, tmp_path / "state", monkeypatch)
    read = {(table, column) for table, column, *_ in READS}
    read |= {("visit", "desk_label"), ("loan", "loaned_on")}
    moved = {
        (table, name)
        for table, rows in before.items()
        for old, new in zip(rows, _rows(made.layout, table), strict=True)
        for name in old
        if old[name] != new[name]
    }
    assert moved == read


def test_a_key_nothing_reads_through_leaves_the_plan_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = tmp_path / "bundle"
    shutil.copytree(FIXTURE, bundle)
    contract, path = bundle / "library.fluid.yml", bundle / "simulation.flux.yml"
    declared = yaml.safe_load(contract.read_text("utf-8"))
    for expose in declared["exposes"]:
        rules = expose["contract"].get("invariants", [])
        kept = [rule for rule in rules if "." not in rule.get("expr", "")]
        expose["contract"]["invariants"] = kept
    document = yaml.safe_load(path.read_text("utf-8"))
    namespace = document["extensions"]["com.agentics.flux/1"]
    for key in ("copies", "links", "within", "lifetimes"):
        del namespace[key]
    labels = {"range": {"min": "100", "max": "9999"}}
    drawn = {
        "book": {"branch_code": labels, "quarter": {"levels": {"north": "0.5", "south": "0.5"}}},
        "loan": {"desk_label": labels, "branch_code": labels},
        "visit": {"desk_label": labels},
        "member_version": {"desk_label": labels},
    }
    for table, columns in drawn.items():
        namespace["emits"][table]["fidelity"]["columns"].update(columns)
    digest = digest_of_document(declared, subject=f"contractDigest:{declared['id']}").value
    for emit in document["spec"]["emits"]:
        emit["provenance"]["contractDigest"] = digest
    contract.write_text(yaml.safe_dump(declared, sort_keys=False), "utf-8")
    path.write_text(yaml.safe_dump(document, sort_keys=False), "utf-8")
    layout, _, _ = _before(bundle, tmp_path / "before", monkeypatch)
    after = load_recorded_plan(run_bundle(bundle, tmp_path / "after"))
    assert KEY not in after
    assert after["planDigest"] == load_recorded_plan(layout)["planDigest"]
