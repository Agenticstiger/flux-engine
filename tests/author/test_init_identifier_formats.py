# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim init`` lists the identifier columns whose contract declares a format (ADR 0030)."""

from __future__ import annotations

import json
import re
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
import yaml

from flux_engine.author.identifier_formats import equal_shares, identifiers_block
from flux_engine.cli._init import run_init
from flux_engine.generator.identifier_formats import pattern_counts
from flux_engine.seam.contract import LogicalKind
from flux_engine.seam.identifiers import patterns_of
from flux_engine.seam.resolve import FLX_3105
from flux_engine.stages.run import run

from .test_init_copula import _block
from .test_noisy_history_fixture import _digests

pytestmark = pytest.mark.integration

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "library-formats-init"
CONTRACT = FIXTURE / "library.fluid.yml"
PROFILE = FIXTURE / "library.profile.json"

#: The sha256 of each file ``init`` writes for the fixture. A change here changes new bundles whose
#: contract declares an ``identifierFormat``, and no other.
WRITTEN: Dict[str, str] = {
    "library.fluid.yml": "88563c14e9aed569c67aa032e8bac49e6b075da66531cbfde27dbe1bfa515445",
    "persona.flux.yml": "75db98c861b8e465f017d6b74a299d7c50a74762e1b5568fefcb45d14c118a13",
    "requests/assumptions.profile-request.yml": "1780ec3aa06f380b669f860319c30dfa49fcdbc9c095e2edb18560e91d554850",
    "simulation.flux.yml": "4ff9c469a2b0df3492dad0491b98639223a2dc5c3406595fc99f88973c33b9cc",
    "world.flux.yml": "de1f8895ea8426353f1a30bbe4155e3105d56d169d776f6368c62eb9f42137f0",
}


def _init(target: Path, contract: Path = CONTRACT) -> Any:
    return run_init(str(target), contract=str(contract), profile=str(PROFILE))


@pytest.fixture(scope="module")
def bundle(tmp_path_factory: pytest.TempPathFactory) -> Path:
    target = tmp_path_factory.mktemp("formats") / "bundle"
    written = _init(target)
    assert written.exit_code == 0, written.stderr
    return target


def _edited(tmp_path: Path, change: Any) -> Path:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    change(
        {
            (e["exposeId"], c["name"]): c
            for e in document["exposes"]
            for c in e["contract"]["schema"]
        }
    )
    path = tmp_path / "library.fluid.yml"
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return path


def test_the_files_init_writes_are_the_pinned_ones(bundle: Path) -> None:
    assert _digests(bundle) == WRITTEN


def test_every_identifier_that_declares_a_format_is_listed_at_equal_shares(bundle: Path) -> None:
    assert _block(bundle.parent)["identifiers"] == {
        "branch": {"branch_id": {"shares": {"LIB999": "0.5", "\\AN\\X999": "0.5"}}},
        "member": {
            "member_id": {"shares": {"M-A9999X": "0.5", "LEG\\ACY-A9-99AA": "0.5"}},
            "card_code": {"shares": {"XX-9999": "1"}},
        },
    }


def test_every_share_is_registered_as_a_default(bundle: Path) -> None:
    entries = [e for e in _block(bundle.parent)["parameters"] if "/identifiers/" in e["pointer"]]
    assert [entry["pointer"].rpartition("/identifiers/")[2] for entry in entries] == [
        "branch/branch_id/shares",
        "member/member_id/shares",
        "member/card_code/shares",
    ]
    assert {entry["source"] for entry in entries} == {"default"}


def test_the_bundle_runs_and_its_keys_follow_their_formats(bundle: Path, tmp_path: Path) -> None:
    outcome = run(bundle, state_dir=tmp_path, profile=PROFILE)
    assert outcome.success, outcome.stderr
    (folder,) = (tmp_path / "runs").iterdir()

    def rows(name: str) -> List[List[Any]]:
        lines = (folder / "emits" / f"{name}.ndjson").read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines]

    members = {row[0] for row in rows("member")}
    assert len(members) == 500
    assert all(
        re.fullmatch("M-[A-Z][0-9]{4}[0-9A-Z]|LEGACY-[A-Z][0-9]-[0-9]{2}[A-Z]{2}", m)
        for m in members
    )
    assert {row[1] for row in rows("loan")} <= members


def test_a_contract_without_a_format_writes_no_key(tmp_path: Path) -> None:
    def drop(columns: Any) -> None:
        for column in columns.values():
            column.pop("identifierFormat", None)

    assert _init(tmp_path / "b", _edited(tmp_path, drop)).exit_code == 0
    space = _block(tmp_path, "b")
    assert "identifiers" not in space
    assert not [entry for entry in space["parameters"] if "/identifiers/" in entry["pointer"]]


def test_a_foreign_key_a_plain_column_and_a_format_too_small_are_not_listed(tmp_path: Path) -> None:
    def change(columns: Any) -> None:
        columns["member", "branch_id"]["identifierFormat"] = columns["branch", "branch_id"][
            "identifierFormat"
        ]
        columns["branch", "city"]["identifierFormat"] = [{"mask": "AAA"}]
        columns["member", "member_id"]["identifierFormat"] = [{"mask": "99"}]

    written = _init(tmp_path / "b", _edited(tmp_path, change))
    assert written.exit_code == 0, written.stderr
    listed = _block(tmp_path, "b")["identifiers"]
    assert {name: set(columns) for name, columns in listed.items()} == {
        "branch": {"branch_id"},
        "member": {"card_code"},
    }


def _shares(masks: List[str], rows: Any) -> Any:
    declared = [{"mask": mask} for mask in masks]
    return equal_shares(patterns_of(declared, where="f", code=FLX_3105), rows)


def _format(expose: str, name: str, declared: Any, **others: Any) -> Any:
    def change(columns: Any) -> None:
        columns[expose, name].update({"identifierFormat": declared, **others})

    return change


@pytest.mark.parametrize(
    ("left", "declared", "others", "said"),
    [
        (("loan", "loan_id"), [{"mask": "999999"}], {}, "the column is no string"),
        (("branch", "branch_id"), [{"mask": "999"}], {"type": "uuid"}, "the column is a UUID"),
        (("branch", "city"), [{"mask": "AAA"}], {}, "the column is no identifier"),
        (("member", "card_code"), [{"mask": "---"}], {}, "holds no symbol"),
        (("member", "card_code"), [{"mask": "XX"}, {"mask": "99"}], {}, "share a value"),
        (("member", "card_code"), [{"mask": "X" * 64}], {}, "more than 2^256 values"),
        (("member", "card_code"), [{"mask": "99"}], {}, "hold 100 values and the column may need"),
    ],
    ids=["INT", "UUID", "no identifier", "no symbol", "overlapping", "past 2^256", "too few"],
)
def test_a_format_the_engine_cannot_use_never_stops_init_and_the_report_says_why(
    tmp_path: Path, left: Any, declared: Any, others: Any, said: str
) -> None:
    """Each of these contracts gave a bundle before the engine read formats, and still does."""
    expose, column = left
    written = _init(tmp_path / "b", _edited(tmp_path, _format(expose, column, declared, **others)))
    assert written.exit_code == 0, written.stderr
    (line,) = [item for item in written.stdout.splitlines() if "that is not generated:" in item]
    assert line.startswith(f"  - {column}: The contract declares an identifierFormat")
    assert said in line
    listed = _block(tmp_path, "b")["identifiers"]
    assert column not in listed.get(expose, {})
    assert listed["member"].keys() >= {"member_id"}


def test_a_foreign_key_is_named_only_when_its_format_is_not_its_parents(tmp_path: Path) -> None:
    def change(columns: Any) -> None:
        columns["member", "branch_id"]["identifierFormat"] = columns["branch", "branch_id"][
            "identifierFormat"
        ]
        columns["loan", "member_id"]["identifierFormat"] = [{"mask": "XXX-9"}]

    written = _init(tmp_path / "b", _edited(tmp_path, change))
    assert written.exit_code == 0, written.stderr
    (line,) = [item for item in written.stdout.splitlines() if "that is not generated:" in item]
    assert line.startswith("  - member_id: ")
    assert "takes its values from another row, a rule or a several-column key" in line


def _listed(
    rows: int, entities: int, published: int, column: Dict[str, Any], *, history: bool
) -> Any:
    """What a history ``log`` or its events ``change`` lists for *column*, and what is left out."""
    expose = SimpleNamespace(
        expose_id="log" if history else "change",
        kinds={"ticket": LogicalKind.STRING},
        columns=[],
        assumptions=[],
        **{name: {} for name in ("derives", "copies", "dependents", "aggregated", "guarded")},
    )
    contract = {
        "exposes": [
            {"exposeId": "log", "contract": {"schema": [column] if history else []}},
            {"exposeId": "change", "contract": {"schema": [column]}},
        ]
    }
    namespace = {
        "emits": {"log": {"rows": rows, "fidelity": {}}, "change": {"fidelity": {}}},
        "history": [{"emit": "log", "entities": entities}],
        "events": [{"emit": "change", "of": "log"}],
    }
    profile = {"tables": {"change": {"rowCount": published}}}
    block = identifiers_block(contract, None, namespace, [expose], profile, code=FLX_3105)
    return block.get("identifiers", {}), [sentence for _, sentence in expose.assumptions]


TICKET = {"name": "ticket", "type": "STRING", "tags": ["identifier"]}


@pytest.mark.parametrize(("mask", "fits"), [("A99", True), ("999", False)])
def test_an_events_column_has_room_for_every_version_and_every_end(mask: str, fits: bool) -> None:
    """The profile publishes 400 rows, and the history may give 1,500 versions and 500 ends."""
    column = {**TICKET, "identifierFormat": [{"mask": mask}]}
    listed, left_out = _listed(1_500, 500, 400, column, history=False)
    assert listed == ({"change": {"ticket": {"shares": {mask: "1"}}}} if fits else {})
    assert len(left_out) == (0 if fits else 1)
    assert fits or "the column may need 2000" in left_out[0]


def test_an_identifier_every_version_repeats_is_not_listed() -> None:
    column = {**TICKET, "identifierFormat": [{"mask": "XXXXXX"}]}
    listed, (said,) = _listed(1_500, 500, 0, column, history=True)
    assert listed == {}
    assert "every version of an entity repeats the column's value" in said


def test_a_format_left_out_is_no_gap_of_the_profile(tmp_path: Path) -> None:
    """``--strict`` refuses for what the profile lacks, so it counts what it counted before."""
    plain = _edited(tmp_path, lambda columns: None)
    before = run_init(
        str(tmp_path / "a"), contract=str(plain), profile=str(PROFILE), strict=True
    ).stderr

    def change(columns: Any) -> None:
        for name in (("branch", "city"), ("loan", "member_id")):
            columns[name]["identifierFormat"] = [{"mask": "AAA"}]

    formatted = _edited(tmp_path, change)
    after = run_init(
        str(tmp_path / "b"), contract=str(formatted), profile=str(PROFILE), strict=True
    ).stderr
    assert "assumptions standing in" in before
    assert after == before


def test_a_natural_entity_with_no_history_is_left_as_it_was(tmp_path: Path) -> None:
    """A plan lays a natural key out over a history's entities, so without one it is no key."""
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    branch = next(e for e in document["exposes"] if e["exposeId"] == "branch")
    city = next(c for c in branch["contract"]["schema"] if c["name"] == "city")
    city["identifierFormat"] = [{"mask": "AAA"}]
    branch["semantics"]["entities"].append({"name": "city", "type": "natural", "expr": "city"})
    path = tmp_path / "library.fluid.yml"
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    written = _init(tmp_path / "b", path)
    assert written.exit_code == 0, written.stderr
    assert "city" not in _block(tmp_path, "b")["identifiers"]["branch"]
    assert "  - city: The contract declares an identifierFormat that is not" in written.stdout


def test_equal_shares_add_up_to_one_and_leave_no_pattern_past_its_room() -> None:
    assert _shares(["D9", "B9", "C9"], None) == {
        "D9": "0.333334",
        "B9": "0.333333",
        "C9": "0.333333",
    }
    assert _shares(["K9", "L999", "M999"], 100) == {"K9": "0.1", "L999": "0.45", "M999": "0.45"}
    assert _shares(["K9", "L9"], 20) == {"K9": "0.5", "L9": "0.5"}


@pytest.mark.parametrize("rows", [11, 109, 110, 1_110, 1_109, 987_654])
def test_dealing_the_rows_by_the_shares_overfills_no_pattern(rows: int) -> None:
    masks = ["K9", "L99", "M999", "N999999"]
    capacities = [10, 100, 1_000, 1_000_000]
    for count in range(1, len(masks) + 1):
        if sum(capacities[:count]) >= rows:
            exact = [Fraction(share) for share in _shares(masks[:count], rows).values()]
            dealt = pattern_counts(rows, exact)
            assert sum(exact) == 1 and sum(dealt) == rows
            assert all(d <= c for d, c in zip(dealt, capacities, strict=False))
