# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A history file's entry gains the contract's lifecycle where it sets none.

The natural entity of a versioned table can declare ``lifecycle.activation`` and
``lifecycle.endMarker``. ``fluxsim init`` writes them as the ``activation`` and the ``end`` of the
entry it writes from a profile. An entry a ``--history`` file declares takes the same members from
the contract when it sets none, with the end share the marker's column gives, and keeps any it
sets.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Dict

import pytest
import yaml

from flux_engine.seam.history import HISTORY_KEY

from .test_history_init import _namespace
from .test_init_history_file import HISTORY_FILE, _contract, _init, _inputs, _write

pytestmark = pytest.mark.integration


def _lifecycle_contract() -> str:
    """The contract of the history file tests, whose natural entity declares a lifecycle."""
    document = yaml.safe_load(_contract())
    for expose in document["exposes"]:
        if expose["exposeId"] != "plan_version":
            continue
        for entity in expose["semantics"]["entities"]:
            if entity["type"] == "natural":
                entity["lifecycle"] = {
                    "activation": "signed_on",
                    "endMarker": {"column": "status", "value": "ended"},
                }
    return yaml.safe_dump(document, sort_keys=False)


def _file(**entry: Any) -> Dict[str, Any]:
    """A history file with the one entry of the shared file, without its ``end``, and *entry* set."""
    given = copy.deepcopy(HISTORY_FILE["history"][0])
    del given["end"]
    given.update(entry)
    return {"timeBounds": HISTORY_FILE["timeBounds"], "history": [given]}


def _written(tmp_path: Path, document: Dict[str, Any]) -> Dict[str, Any]:
    (tmp_path / "plans.fluid.yml").write_text(_lifecycle_contract(), encoding="utf-8")
    _inputs(tmp_path)
    (tmp_path / "plans.fluid.yml").write_text(_lifecycle_contract(), encoding="utf-8")
    result = _init(tmp_path, _write(tmp_path, document))
    assert result.exit_code == 0, result.stderr
    (entry,) = _namespace(tmp_path)[HISTORY_KEY]
    return dict(entry)


def test_an_entry_with_no_end_gains_the_contracts_end_marker(tmp_path: Path) -> None:
    entry = _written(tmp_path, _file())
    end = entry["end"]
    assert (end["mode"], end["column"], end["value"]) == ("finalVersion", "status", "ended")
    # The rows on the marker, 350 of 1850, over the 1000 entities, as a share of the entities.
    assert float(end["share"]) == pytest.approx(0.35, abs=0.001)
    assert entry["activation"] == "signed_on"


def test_an_entry_that_sets_its_own_end_keeps_it(tmp_path: Path) -> None:
    own = {"mode": "closeLast", "share": "0.5"}
    entry = _written(tmp_path, _file(end=own))
    assert entry["end"] == own
    assert entry["activation"] == "signed_on"


def test_a_contract_with_no_lifecycle_leaves_the_entry_as_the_file_gives_it(
    tmp_path: Path,
) -> None:
    _inputs(tmp_path)
    result = _init(tmp_path, _write(tmp_path, _file()))
    assert result.exit_code == 0, result.stderr
    (entry,) = _namespace(tmp_path)[HISTORY_KEY]
    assert "end" not in entry and "activation" not in entry
