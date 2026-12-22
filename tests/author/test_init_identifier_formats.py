# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim init`` lists the identifier columns whose contract declares a format (ADR 0030)."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Dict, List

import pytest
import yaml

from flux_engine.author.identifier_formats import equal_shares
from flux_engine.cli._init import run_init
from flux_engine.seam.identifiers import patterns_of
from flux_engine.seam.resolve import FLX_3105
from flux_engine.stages.run import run

pytestmark = pytest.mark.integration

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "library-formats-init"
CONTRACT = FIXTURE / "library.fluid.yml"
PROFILE = FIXTURE / "library.profile.json"
NAMESPACE = "com.agentics.flux/1"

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


def _space(bundle: Path) -> Dict[str, Any]:
    text = (bundle / "simulation.flux.yml").read_text(encoding="utf-8")
    found: Dict[str, Any] = yaml.safe_load(text)["extensions"][NAMESPACE]
    return found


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
    found = {
        str(path.relative_to(bundle)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(bundle.rglob("*"))
        if path.is_file()
    }
    assert found == WRITTEN


def test_every_identifier_that_declares_a_format_is_listed_at_equal_shares(bundle: Path) -> None:
    assert _space(bundle)["identifiers"] == {
        "branch": {"branch_id": {"shares": {"LIB999": "0.5", "\\AN\\X999": "0.5"}}},
        "member": {
            "member_id": {"shares": {"M-A9999X": "0.5", "LEG\\ACY-A9-99AA": "0.5"}},
            "card_code": {"shares": {"XX-9999": "1"}},
        },
    }


def test_every_share_is_registered_as_a_default(bundle: Path) -> None:
    entries = [e for e in _space(bundle)["parameters"] if "/identifiers/" in e["pointer"]]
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
    space = _space(tmp_path / "b")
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
    listed = _space(tmp_path / "b")["identifiers"]
    assert {name: set(columns) for name, columns in listed.items()} == {
        "branch": {"branch_id"},
        "member": {"card_code"},
    }


def _shares(masks: List[str], rows: Any) -> Any:
    declared = [{"mask": mask} for mask in masks]
    return equal_shares(patterns_of(declared, where="f", code=FLX_3105), rows)


def test_equal_shares_add_up_to_one_and_leave_no_pattern_past_its_room() -> None:
    assert _shares(["D9", "B9", "C9"], None) == {
        "D9": "0.333334",
        "B9": "0.333333",
        "C9": "0.333333",
    }
    assert _shares(["K9", "L999", "M999"], 100) == {"K9": "0.1", "L999": "0.45", "M999": "0.45"}
    assert _shares(["K9", "L9"], 20) == {"K9": "0.5", "L9": "0.5"}
    assert _shares(["K9", "L9"], 21) is None
