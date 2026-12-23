# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Several ``derive`` rules on one column are one source: the first that covers a row sets it.

``tests/fixtures/related-star`` is copied and ``store_returns`` gains two contract rules on its
amount, the first on a low ticket number and the second on any. A row with a low number is the first
rule's alone (EXPR-SPEC-2 section 6), so ``verify`` and ``ship`` count it under that rule and under
no other. The expected counts come from the written rows, never from the engine, and no run is
edited:

* a right run, 5 on a low number and 7 elsewhere, passes: no row counts against the second rule
  for holding what the first one sets;
* a wrong run fails: both rules set 5, the second may break on 5 % of its rows and aims at 4.9 %,
  and on its 45 rows the draws come to 5 broken ones. The 255 rows of the first rule hold 5 too, and
  counted with them the share would read under 2 %.
"""

from __future__ import annotations

import json
import shutil
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from flux_engine.evidence.pack import verify_evidence
from flux_engine.stages.run import run
from flux_engine.stages.ship import ship
from flux_engine.stages.verify import verify
from tests.bundles import repin_contract

from .conftest import REPO_ROOT

pytestmark = pytest.mark.integration

FIXTURE = REPO_ROOT / "tests" / "fixtures" / "related-star"
CHILD = "store_returns"
_LAST_COLUMN = '        - { name: sr_return_amt, type: "DECIMAL(7,2)", required: true }\n'
_RIGHT = """\
      invariants:
        - { id: low_ticket, derive: sr_return_amt, expr: "5", when: "sr_ticket_number <= 500" }
        - { id: any_ticket, derive: sr_return_amt, expr: "7" }
"""
_WRONG = """\
      invariants:
        - { id: strict, derive: sr_return_amt, expr: "5", when: "sr_ticket_number <= 900" }
        - { id: tolerant, derive: sr_return_amt, expr: "5", mustBeLessOrEqualTo: 5, unit: percent }
"""


def _bundle(root: Path, rules: str) -> Path:
    target = root / "bundle"
    shutil.copytree(FIXTURE, target)
    contract = target / "store-star.fluid.yml"
    text = contract.read_text("utf-8")
    assert text.count(_LAST_COLUMN) == 1
    contract.write_text(text.replace(_LAST_COLUMN, _LAST_COLUMN + rules), "utf-8")
    repin_contract(contract, target / "simulation.flux.yml", "retail.store_star")
    return target


def _change(path: Path, old: str, new: str) -> None:
    text = path.read_text("utf-8")
    assert text.count(old) == 1
    path.write_text(text.replace(old, new), "utf-8")


def _rows(run_dir: Path, expose_id: str) -> List[Dict[str, Any]]:
    names = json.loads((run_dir / f"seam-attestation-{expose_id}.json").read_text())["columns"]
    lines = (run_dir / "emits" / f"{expose_id}.ndjson").read_text().splitlines()
    return [dict(zip(names, json.loads(line), strict=True)) for line in lines if line]


def _ran(bundle: Path, state: Path) -> Tuple[str, Path]:
    applied = run(bundle, state_dir=state)
    assert applied.success, applied.stderr
    run_id = applied.artifacts["plan"]["run_id"]
    return run_id, state / "runs" / run_id


def _counted(verified: Any) -> Dict[str, Tuple[int, int, bool]]:
    return {
        found["rule"]: (found["satisfied"], found["total"], found["met"])
        for found in verified.artifacts["rules"]["emits"][CHILD]
    }


def _shipped(root: Path, bundle: Path, run_id: str, run_dir: Path) -> Any:
    """``ship`` against slices that are the run's own rows, so only the rules can withhold it."""
    slices = {}
    for path in sorted((run_dir / "emits").glob("*.ndjson")):
        held = root / path.name
        held.write_text("".join(json.dumps(row) + "\n" for row in _rows(run_dir, path.stem)))
        slices[path.stem] = held.as_uri()
    return ship(
        bundle,
        run_id=run_id,
        out_dir=root / "out",
        state_dir=root / "state",
        committed_slice=slices,
    )


def test_a_right_run_passes_and_each_row_is_counted_under_one_rule(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path, _RIGHT)
    run_id, run_dir = _ran(bundle, tmp_path / "state")
    rows = _rows(run_dir, CHILD)
    low = [row for row in rows if row["sr_ticket_number"] <= 500]
    assert 0 < len(low) < len(rows)
    for row in rows:
        assert Decimal(row["sr_return_amt"]) == (5 if row["sr_ticket_number"] <= 500 else 7)

    verified = verify(bundle, run_id=run_id, state_dir=tmp_path / "state")
    assert verified.success, verified.stderr
    rest = len(rows) - len(low)
    assert _counted(verified) == {
        "low_ticket": (len(low), len(low), True),
        "any_ticket": (rest, rest, True),
    }
    shipped = _shipped(tmp_path, bundle, run_id, run_dir)
    assert shipped.success, shipped.stderr
    assert verify_evidence(shipped.artifacts["archive"]) == 0


def test_a_run_that_breaks_the_later_rules_band_fails(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path, _WRONG)
    simulation = bundle / "simulation.flux.yml"
    _change(simulation, "  seed: 42\n", "  seed: 1\n")
    entry = "      store_returns:\n"
    target = f'{entry}        invariants:\n          tolerant: {{ target: "4.9" }}\n'
    _change(simulation, entry, target)
    run_id, run_dir = _ran(bundle, tmp_path / "state")
    rows = _rows(run_dir, CHILD)
    own = [row for row in rows if row["sr_ticket_number"] > 900]
    broken = [row for row in own if Decimal(row["sr_return_amt"]) != 5]
    first = [row for row in rows if row["sr_ticket_number"] <= 900]
    assert all(Decimal(row["sr_return_amt"]) == 5 for row in first)
    assert 100 * len(broken) > 5 * len(own), "the second rule's own rows leave its band"
    assert 100 * len(broken) <= 5 * len(rows), "and would not, counted with the first rule's"

    verified = verify(bundle, run_id=run_id, state_dir=tmp_path / "state")
    assert _counted(verified) == {
        "strict": (len(first), len(first), True),
        "tolerant": (len(own) - len(broken), len(own), False),
    }
    assert verified.exit_code == 1 and "tolerant" in verified.stderr
    shipped = _shipped(tmp_path, bundle, run_id, run_dir)
    assert shipped.exit_code == 1 and "tolerant" in shipped.stderr + shipped.stdout
    assert not list((tmp_path / "out").glob("*.tgz"))
