# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A fidelity block that declares statistics over a relationship (ADR 0011, step 3).

``tests/fixtures/related-star`` is copied: ``store_returns`` gains two contract invariants and a
``relationships`` entry in its fidelity block over its FLUID relationship ``sale`` (to
``store_sales``). The statistics describe joined rows, which need the parent's rows beside the
child's, and FLUX does not generate across relationships yet, so the engine reads the block
against the contract and never compares it:

* ``validate`` accepts a well-formed entry and refuses one the contract cannot answer, with
  flux-stats' own code and message;
* ``verify`` against the pinned profile records every declared statistic as outside, with the
  reason, each under its own stable id, and the run fails as it does for any property outside;
* ``verify`` and ``ship`` against a committed slice refuse the block (``FLX-5039``), since a
  slice holds one table;
* a sampled ``verify`` names them as not estimated, as it names every property it does not
  estimate.
"""

from __future__ import annotations

import json
import re
import shutil
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, Tuple

import pytest

from flux_engine.concordance.compiler import compile_fidelity
from flux_engine.concordance.predicate import expose_from_contract
from flux_engine.core.digest import digest_of_document
from flux_engine.seam.resolve import load_documents_exact
from flux_engine.stages.ship import ship
from flux_engine.stages.validate import validate
from flux_engine.stages.verify import verify
from tests.stats.profiles import profile_from_rows

from .conftest import REPO_ROOT
from .test_scorecard_stages import Pinned, Unpinned

FIXTURE = REPO_ROOT / "tests" / "fixtures" / "related-star"
CHILD = "store_returns"
_CONTRACT = "store-star.fluid.yml"

#: The child's schema line the invariants follow, and the two invariants (EXPR-SPEC-2).
_LAST_COLUMN = '        - { name: sr_return_amt, type: "DECIMAL(7,2)", required: true }\n'
_INVARIANTS = (
    "      invariants:\n"
    "        - id: amount_is_positive\n"
    '          check: "sr_return_amt > 0"\n'
    "        - id: amount_is_small\n"
    '          check: "sr_return_amt <= 100"\n'
)

_TOLERANCE = '{ type: distance, measure: totalVariation, max: "0.05" }'
#: One entry over ``sale``: a rule, and the days between the sale and its return.
_ENTRY = (
    "            - relationship: sale\n"
    "              rules:\n"
    f"                - {{ rule: amount_is_positive, tolerance: {_TOLERANCE} }}\n"
    "              expressions:\n"
    "                - expression: { difference: { column: sr_returned_date_sk, parent: ss_sold_date_sk } }\n"
    '                  bins: ["0", "10", "20", "30", "60", "90", "190"]\n'
    f"                  tolerance: {_TOLERANCE}\n"
)
_BLOCK_END = "          failureAction: withholdBundle\n"


def relationship_bundle(
    root: Path, *, entry: str = _ENTRY, invariants: bool = True, name: str = "bundle"
) -> Path:
    """A copy of related-star whose ``store_returns`` declares *entry* under ``relationships``."""
    target = root / name
    shutil.copytree(FIXTURE, target)
    contract = target / _CONTRACT
    text = contract.read_text("utf-8")
    assert text.count(_LAST_COLUMN) == 1
    if invariants:
        contract.write_text(text.replace(_LAST_COLUMN, _LAST_COLUMN + _INVARIANTS, 1), "utf-8")
    (document,) = [d for d in load_documents_exact(contract) if d.get("id") == "retail.store_star"]
    digest = digest_of_document(document, subject="contractDigest:retail.store_star").value
    simulation = target / "simulation.flux.yml"
    text = simulation.read_text("utf-8")
    pinned = set(re.findall(r'contractDigest: "(sha256:[0-9a-f]{64})"', text))
    assert len(pinned) == 1
    text = text.replace(pinned.pop(), digest)
    # The child's block is the last one in the document.
    head, last, tail = text.rpartition(_BLOCK_END)
    assert last and not tail.strip()
    simulation.write_text(f"{head}          relationships:\n{entry}{last}", "utf-8")
    return target


def _checked(bundle: Path) -> Any:
    return validate(bundle)


# ---------------------------------------------------------------------------
# validate
# ---------------------------------------------------------------------------


def test_validate_accepts_a_relationship_the_contract_answers(tmp_path: Path) -> None:
    result = _checked(relationship_bundle(tmp_path))
    assert result.success, result.stderr


@pytest.mark.parametrize(
    ("entry", "code", "phrase"),
    [
        pytest.param(
            _ENTRY.replace("relationship: sale", "relationship: nowhere"),
            "FLX-5034",
            "relationship 'nowhere' is not a relationship of the expose",
            id="a-relationship-the-contract-lacks",
        ),
        pytest.param(
            _ENTRY.replace("rule: amount_is_positive", "rule: not_an_invariant"),
            "FLX-5034",
            "rule 'not_an_invariant' is not an invariant of the expose's contract",
            id="a-rule-that-is-no-invariant",
        ),
        pytest.param(
            _ENTRY.replace("parent: ss_sold_date_sk", "parent: ss_nothing"),
            "FLX-5031",
            "parent 'ss_nothing' is not a member of the parent expose",
            id="an-expression-column-the-parent-lacks",
        ),
    ],
)
def test_validate_refuses_what_the_contract_cannot_answer(
    tmp_path: Path, entry: str, code: str, phrase: str
) -> None:
    result = _checked(relationship_bundle(tmp_path, entry=entry))
    assert not result.success
    assert result.error_code == code or code in result.stderr, result.stderr
    assert phrase in result.stderr


# ---------------------------------------------------------------------------
# verify against the pinned profile
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def own_profile(tmp_path_factory: pytest.TempPathFactory) -> Tuple[Path, Dict[str, Any]]:
    """The bundle, and a profile of the rows its own run emits for every table."""
    bundle = relationship_bundle(tmp_path_factory.mktemp("relationship-profile"))
    run = Unpinned(tmp_path_factory.mktemp("relationship-run"), source=bundle)
    merged: Dict[str, Any] = {}
    for record in sorted(run.run_dir.glob("fidelity-input-*.json")):
        expose_id = record.name[len("fidelity-input-") : -len(".json")]
        fidelity_input = json.loads(record.read_text())
        contract = fidelity_input["contract"]
        compiled = compile_fidelity(
            contract=contract,
            emit=fidelity_input["emit"],
            expose=expose_from_contract(contract, expose_id),
        )
        columns = json.loads((run.run_dir / f"seam-attestation-{expose_id}.json").read_text())[
            "columns"
        ]
        lines = (run.run_dir / "emits" / f"{expose_id}.ndjson").read_text().splitlines()
        rows = [dict(zip(columns, json.loads(line), strict=True)) for line in lines if line]
        profile = profile_from_rows(rows, compiled)
        if not merged:
            merged = profile
        else:
            merged["tables"].update(profile["tables"])
    return bundle, merged


@pytest.fixture(scope="module")
def pinned(
    own_profile: Tuple[Path, Dict[str, Any]], tmp_path_factory: pytest.TempPathFactory
) -> Pinned:
    bundle, profile = own_profile
    return Pinned(tmp_path_factory.mktemp("relationship-pinned"), profile, source=bundle)


RULE_ID = "relationship:sale:rule:amount_is_positive"
EXPRESSION_ID = "relationship:sale:expression:0"
REASON = "needs the parent's synthetic rows, which FLUX does not generate across relationships yet"


def test_every_declared_relationship_statistic_is_a_row_outside_with_its_reason(
    pinned: Pinned,
) -> None:
    result = pinned.verify(profile=pinned.profile)
    assert result.exit_code == 1, "a statistic that is not compared fails the run"
    leg = result.artifacts["fidelity"][CHILD]
    assert leg["status"] == "failed" and leg["reference"] == "profile"
    named = {entry["propertyId"]: entry for entry in leg["outside"]}
    assert set(named) == {RULE_ID, EXPRESSION_ID}, "the column properties are within"
    for entry in named.values():
        assert entry["reason"] == REASON
        assert entry["refused"] is False
    assert named[RULE_ID]["property"] == "levelHistogram"
    assert named[EXPRESSION_ID]["property"] == "marginalHistogram"
    assert leg["refusals"] == [], "outside is a finding, not a refusal"
    assert leg["censored"] == []
    assert f"property {RULE_ID}" in result.stderr and REASON in result.stderr
    assert "2 of 3 declared properties outside the margin" in leg["detail"]
    other = result.artifacts["fidelity"]["store_sales"]
    assert other["status"] == "passed", "a table that declares none is untouched"


def test_ship_withholds_a_run_that_declares_a_relationship_statistic(
    pinned: Pinned, tmp_path: Path
) -> None:
    out = tmp_path / "out"
    shipped = pinned.ship(out, profile=pinned.profile)
    assert shipped.exit_code == 1 and shipped.error_code == "FLX-8001", shipped.stderr
    assert not out.exists() or not any(out.iterdir())
    assert RULE_ID in shipped.stdout and EXPRESSION_ID in shipped.stdout
    assert REASON in shipped.stdout


def test_a_sampled_verify_names_them_as_not_estimated(pinned: Pinned) -> None:
    from flux_engine.concordance.sampling import SampleRequest

    result = pinned.verify(
        profile=pinned.profile, sample=SampleRequest(fraction=Fraction(1), seed=1)
    )
    document = result.artifacts["sample"]["emits"][CHILD]
    assert {RULE_ID, EXPRESSION_ID} <= set(document["notEstimated"])


# ---------------------------------------------------------------------------
# the slice path
# ---------------------------------------------------------------------------


def _slice(run_dir: Path, path: Path) -> str:
    columns = json.loads((run_dir / f"seam-attestation-{CHILD}.json").read_text())["columns"]
    lines = (run_dir / "emits" / f"{CHILD}.ndjson").read_text().splitlines()
    rows = [dict(zip(columns, json.loads(line), strict=True)) for line in lines if line]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path.as_uri()


def test_verify_against_a_committed_slice_refuses_the_block(
    tmp_path: Path, own_profile: Tuple[Path, Dict[str, Any]]
) -> None:
    bundle, _ = own_profile
    run = Unpinned(tmp_path / "slice-run", source=bundle)
    uri = _slice(run.run_dir, tmp_path / "child.ndjson")
    result = verify(bundle, run_id=run.run_id, state_dir=run.state, committed_slice={CHILD: uri})
    assert result.exit_code == 1
    leg = result.artifacts["fidelity"][CHILD]
    assert leg["status"] == "failed"
    assert [entry["code"] for entry in leg["refusals"]] == ["FLX-5039"]
    assert "a committed slice holds one table" in leg["refusals"][0]["reason"]
    assert "FLX-5039" in result.stderr
    assert not (run.state / "boundary").exists(), "a refused block commits no state"


def test_ship_against_a_committed_slice_refuses_the_block(
    tmp_path: Path, own_profile: Tuple[Path, Dict[str, Any]]
) -> None:
    bundle, _ = own_profile
    run = Unpinned(tmp_path / "slice-ship", source=bundle)
    uri = _slice(run.run_dir, tmp_path / "child.ndjson")
    out = tmp_path / "out"
    shipped = ship(
        bundle,
        run_id=run.run_id,
        out_dir=out,
        state_dir=run.state,
        committed_slice={CHILD: uri},
    )
    assert shipped.exit_code == 1 and shipped.error_code == "FLX-8001", shipped.stderr
    assert "FLX-5039" in shipped.stdout + shipped.stderr
    assert not out.exists() or not any(out.iterdir())


def test_a_block_without_relationships_is_untouched(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    shutil.copytree(FIXTURE, plain)
    result = validate(plain)
    assert result.success, result.stderr
