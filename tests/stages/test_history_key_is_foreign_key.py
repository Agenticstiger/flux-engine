# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A history whose key is a foreign key too is refused, since its versions would share the key (ADR 0017 section 6).

A history picks a foreign key on an entity's first version and copies it on the others. Where the same
column is the primary key, or a ``unique`` one, two versions of an entity then hold one key. ``plan``
refuses that, and ``verify`` fails a run recorded before it did. A history of one version for each entity
repeats nothing.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from flux_engine.stages.layout import RunLayout
from flux_engine.stages.replay import replay
from flux_engine.stages.run import run
from flux_engine.stages.validate import validate
from flux_engine.stages.verify import verify

from .test_asof_run import NAMESPACE
from .test_history_run import _rows
from .test_unnamed_version_run import Edit, _all, _bundle, _column, _unrefused

pytestmark = pytest.mark.integration

VERSIONS, ENTITIES = 200, 60


def _signed(kind: str, column: str) -> Edit:
    """Each version names a signed paper by *column*, which the contract calls a *kind* key as well."""

    def edit(by_id: Dict[str, Any], document: Dict[str, Any]) -> None:
        paper = copy.deepcopy(by_id["customer"])
        paper["exposeId"] = paper["binding"]["location"]["table"] = "paper"
        paper["contract"]["schema"] = [_column("paper_id", "INT", True)]
        paper["semantics"] = {
            "entities": [{"name": "paper", "type": "primary", "expr": "paper_id"}]
        }
        by_id["paper"] = paper
        version = by_id["subscription_version"]
        entities: List[Dict[str, Any]] = version["semantics"]["entities"]
        if kind == "unique":
            version["contract"]["schema"].append(_column(column, "INT", True))
            entities.append({"name": "signed", "type": "unique", "expr": column})
        version["semantics"]["relationships"].append(
            {
                "name": "paper",
                "to": "paper",
                "fromColumns": [column],
                "toColumns": ["paper_id"],
                "cardinality": "many_to_one",
                "joinType": "inner",
            }
        )
        emits = document["extensions"][NAMESPACE]["emits"]
        document["spec"]["emits"].append({**document["spec"]["emits"][0], "exposeId": "paper"})
        emits["paper"] = copy.deepcopy(emits["customer"])
        emits["paper"]["rows"] = VERSIONS
        fidelity = emits["paper"]["fidelity"]
        fidelity["columns"] = {"paper_id": {"range": {"min": "1", "max": str(VERSIONS)}}}
        fidelity["properties"][0]["column"] = "paper_id"
        declared = emits["subscription_version"]["fidelity"]
        declared["columns"].pop("subscription_sk" if kind == "primary" else column, None)
        declared["properties"][0]["column"] = "subscription_id"

    return edit


def _one_version_each(by_id: Dict[str, Any], document: Dict[str, Any]) -> None:
    namespace = document["extensions"][NAMESPACE]
    namespace["emits"]["subscription_version"]["rows"] = ENTITIES
    namespace["history"][0]["versions"] = {"bins": ["1", "2"], "binWeights": ["1"]}


KEYS = [("primary", "subscription_sk"), ("unique", "paper_ref")]


@pytest.mark.parametrize(("kind", "column"), KEYS)
def test_a_key_the_versions_would_share_is_refused_and_a_run_recorded_before_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, column: str
) -> None:
    bundle, state = _bundle(tmp_path, _signed(kind, column)), tmp_path / "state"
    for result in (run(bundle, state_dir=tmp_path / "new"), validate(bundle)):
        assert not result.success and result.error_code == "FLX-3403", result.stderr
        text = result.stderr or ""
        assert f"the {kind} entity" in text and f"{column!r}, which is the foreign key" in text
        assert "relationship 'paper'" in text and "a column of the version's own" in text
        assert "the relationship as many_to_one" in text
    with monkeypatch.context() as patched:
        _unrefused(patched)
        made = run(bundle, state_dir=state)
    assert made.success, made.stderr
    run_id = made.artifacts["plan"]["run_id"]
    layout = RunLayout.for_state_dir(state, run_id)
    held = [row[column] for row in _rows(layout, "subscription_version")]
    assert (len(held), len(set(held))) == (VERSIONS, ENTITIES)
    digest = json.loads(layout.receipt_path.read_text("utf-8"))["runDigest"]
    again = replay(bundle, run_id=run_id, assert_digest=digest, state_dir=state, jobs=1)
    assert again.success, again.stderr
    found = verify(bundle, run_id=run_id, state_dir=state)
    assert not found.success
    line = f"subscription_version key ({column}): unique {ENTITIES} of {VERSIONS} (30.00%)"
    assert line in (found.stderr or "") + (found.stdout or "")
    assert f"{line} (not enforced" not in (found.stdout or "")


@pytest.mark.parametrize(("kind", "column"), KEYS)
def test_a_history_of_one_version_for_each_entity_keeps_such_a_key(
    tmp_path: Path, kind: str, column: str
) -> None:
    bundle = _bundle(tmp_path, _all(_signed(kind, column), _one_version_each))
    made = run(bundle, state_dir=tmp_path / "state", verify=True)
    assert made.success, made.stderr
    layout = RunLayout.for_state_dir(tmp_path / "state", made.artifacts["plan"]["run_id"])
    held = [row[column] for row in _rows(layout, "subscription_version")]
    assert len(held) == len(set(held)) == ENTITIES
