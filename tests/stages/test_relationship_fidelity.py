# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A fidelity block that declares statistics over a relationship (ADR 0011, step 3).

``tests/fixtures/related-star`` is copied: ``store_returns`` gains contract invariants and a
``relationships`` entry in its fidelity block over its FLUID relationship ``sale`` (to
``store_sales``). The run is compared with a profile whose joined-row tables DuckDB counted over
the same run's files:

* ``validate`` accepts a well-formed entry and refuses one the contract cannot answer, with
  flux-stats' own code and message;
* ``verify`` counts each declared statistic on the run's joined rows and passes when the profile
  holds the same shares, fails when it holds others, and refuses what it cannot count;
* ``ship`` packs the run that passes, its archive verifies, and withholds the one that fails;
* ``verify`` and ``ship`` against a committed slice refuse the block (``FLX-5039``), since a
  slice holds one table;
* a sampled ``verify`` names them as not estimated, as it names every property it does not
  estimate.
"""

from __future__ import annotations

import copy
import importlib
import json
import pickle
import re
import shutil
from fractions import Fraction
from multiprocessing.reduction import ForkingPickler
from pathlib import Path
from typing import Any, Dict, List, Mapping, Tuple

import pytest

from flux_engine.concordance.compiler import compile_fidelity
from flux_engine.concordance.predicate import expose_from_contract
from flux_engine.core.digest import digest_of_document
from flux_engine.evidence.pack import verify_evidence
from flux_engine.seam.resolve import load_documents_exact
from flux_engine.stages.ship import ship
from flux_engine.stages.validate import validate
from flux_engine.stages.verify import verify
from flux_stats.profile import SCHEMA_URL_1_8_0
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
    "        - id: returned_after_sale\n"
    '          check: "sr_returned_date_sk >= sale.ss_sold_date_sk"\n'
    '          when: "sr_returned_date_sk IS NOT NULL"\n'
)

_TOLERANCE = '{ type: distance, measure: totalVariation, max: "0.05" }'
#: One entry over ``sale``: a rule of the row alone, one that reads the sale, and the days between.
_ENTRY = (
    "            - relationship: sale\n"
    "              rules:\n"
    f"                - {{ rule: amount_is_positive, tolerance: {_TOLERANCE} }}\n"
    f"                - {{ rule: returned_after_sale, tolerance: {_TOLERANCE} }}\n"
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


BINS = ["0", "10", "20", "30", "60", "90", "190"]
RULE_ID = "relationship:sale:rule:amount_is_positive"
AFTER_ID = "relationship:sale:rule:returned_after_sale"
EXPRESSION_ID = "relationship:sale:expression:0"
IDS = {RULE_ID, AFTER_ID, EXPRESSION_ID}


def _rows(run_dir: Path, expose_id: str) -> List[Dict[str, Any]]:
    columns = json.loads((run_dir / f"seam-attestation-{expose_id}.json").read_text())["columns"]
    lines = (run_dir / "emits" / f"{expose_id}.ndjson").read_text().splitlines()
    return [dict(zip(columns, json.loads(line), strict=True)) for line in lines if line]


def _duckdb_counts(run_dir: Path) -> Dict[str, List[int]]:
    """The joined rows of every declared statistic, counted by DuckDB over the run's rows."""
    duckdb = pytest.importorskip("duckdb")
    connection = duckdb.connect()
    connection.execute("CREATE TABLE sale (item BIGINT, ticket BIGINT, sold BIGINT)")
    connection.execute(
        "CREATE TABLE back (item BIGINT, ticket BIGINT, returned BIGINT, amount DECIMAL(7,2))"
    )
    connection.executemany(
        "INSERT INTO sale VALUES (?, ?, ?)",
        [
            (row["ss_item_sk"], row["ss_ticket_number"], row["ss_sold_date_sk"])
            for row in _rows(run_dir, "store_sales")
        ],
    )
    connection.executemany(
        "INSERT INTO back VALUES (?, ?, ?, ?)",
        [
            (
                row["sr_item_sk"],
                row["sr_ticket_number"],
                row["sr_returned_date_sk"],
                row["sr_return_amt"],
            )
            for row in _rows(run_dir, CHILD)
        ],
    )

    def cells(*conditions: str) -> List[int]:
        counts = ", ".join(f"count(*) FILTER (WHERE {condition})" for condition in conditions)
        found = connection.execute(
            f"SELECT {counts} FROM back JOIN sale USING (item, ticket)"
        ).fetchone()
        return [int(count) for count in found]

    after = "returned >= sold"
    days = "returned - sold"
    bins = [
        f"{days} >= {low} AND {days} {'<=' if high == BINS[-1] else '<'} {high}"
        for low, high in zip(BINS, BINS[1:], strict=False)
    ]
    return {
        RULE_ID: cells("(amount > 0) IS NOT TRUE", "amount > 0"),
        AFTER_ID: cells(
            f"returned IS NOT NULL AND ({after}) IS NOT TRUE", f"returned IS NOT NULL AND {after}"
        ),
        EXPRESSION_ID: cells(*bins),
    }


def _statistic(cells: List[int], bins: List[str]) -> Dict[str, Any]:
    return {
        "definition": "marginalHistogram/1" if bins else "levelHistogram/1",
        "sampleSize": {"min": 1, "max": 1000000},
        "disclosure": "none",
        "groups": [
            {
                "group": "",
                "k": sum(cells),
                "binCounts" if bins else "levelCounts": cells,
                "status": "F",
            }
        ],
        **({"bins": bins} if bins else {"levels": ["false", "true"]}),
    }


def with_joined_rows(profile: Dict[str, Any], counts: Mapping[str, List[int]]) -> Dict[str, Any]:
    """*profile* in format 1-8-0 with the joined-row tables of ``sale`` holding *counts*."""
    found = copy.deepcopy(profile)
    found["_schemaURL"] = SCHEMA_URL_1_8_0
    found["withoutNoise"] = ["joinedRows"]
    keys = {
        "store_sales": ["ss_item_sk", "ss_ticket_number"],
        CHILD: ["sr_item_sk", "sr_ticket_number"],
    }
    for table, columns in keys.items():
        for column in columns:
            found["tables"][table]["columns"].setdefault(
                column, {"domain": "number", "statistics": []}
            )
    operands = {"column": "sr_returned_date_sk", "parent": "ss_sold_date_sk"}
    found["relationships"] = [
        {
            "name": "sale",
            "parent": {"table": "store_sales", "columns": keys["store_sales"]},
            "child": {"table": CHILD, "columns": keys[CHILD]},
            "statistics": [],
            "rules": [
                {"rule": name.rpartition(":")[2], "statistics": [_statistic(counts[name], [])]}
                for name in (RULE_ID, AFTER_ID)
            ],
            "expressions": [
                {
                    "expression": {"difference": operands},
                    "statistics": [_statistic(counts[EXPRESSION_ID], BINS)],
                }
            ],
        }
    ]
    return found


def profile_of_the_columns(run_dir: Path) -> Dict[str, Any]:
    """A profile of what the run in *run_dir* wrote: every declared property, and no relationship."""
    merged: Dict[str, Any] = {}
    for record in sorted(run_dir.glob("fidelity-input-*.json")):
        expose_id = record.name[len("fidelity-input-") : -len(".json")]
        fidelity_input = json.loads(record.read_text())
        contract = fidelity_input["contract"]
        compiled = compile_fidelity(
            contract=contract,
            emit=fidelity_input["emit"],
            expose=expose_from_contract(contract, expose_id),
        )
        profile = profile_from_rows(_rows(run_dir, expose_id), compiled)
        if not merged:
            merged = profile
        else:
            merged["tables"].update(profile["tables"])
    return merged


def profile_of_a_run(bundle: Path, root: Path) -> Tuple[Dict[str, Any], Dict[str, List[int]]]:
    """A profile of the columns *bundle*'s own run writes, and DuckDB's joined-row counts of it."""
    run = Unpinned(root, source=bundle)
    return profile_of_the_columns(run.run_dir), _duckdb_counts(run.run_dir)


@pytest.fixture(scope="module")
def own_profile(
    tmp_path_factory: pytest.TempPathFactory,
) -> Tuple[Path, Dict[str, Any], Dict[str, List[int]]]:
    """The bundle, a profile of its own run's columns, and DuckDB's joined-row counts of that run."""
    bundle = relationship_bundle(tmp_path_factory.mktemp("relationship-profile"))
    profile, counts = profile_of_a_run(bundle, tmp_path_factory.mktemp("relationship-run"))
    return bundle, profile, counts


@pytest.fixture(scope="module")
def pinned(own_profile: Any, tmp_path_factory: pytest.TempPathFactory) -> Pinned:
    """A run pinned to a profile that holds the shares the run holds."""
    bundle, profile, counts = own_profile
    return Pinned(
        tmp_path_factory.mktemp("relationship-pinned"),
        with_joined_rows(profile, counts),
        source=bundle,
    )


@pytest.fixture(scope="module")
def missed(own_profile: Any, tmp_path_factory: pytest.TempPathFactory) -> Pinned:
    """The same bundle pinned to a profile in which nearly every return follows its sale."""
    bundle, profile, counts = own_profile
    violating, holding = counts[AFTER_ID]
    assert violating > 20, "the run draws the two dates apart, so the rule is not held by chance"
    changed = {**counts, AFTER_ID: [1, violating + holding - 1]}
    return Pinned(
        tmp_path_factory.mktemp("relationship-missed"),
        with_joined_rows(profile, changed),
        source=bundle,
    )


def test_a_run_that_holds_the_profile_s_joined_rows_passes_verify(
    pinned: Pinned, own_profile: Any
) -> None:
    counts = own_profile[2]
    assert counts == _duckdb_counts(pinned.run_dir), "the pin does not change the rows"
    result = pinned.verify(profile=pinned.profile)
    assert result.exit_code == 0, result.stderr
    leg = result.artifacts["fidelity"][CHILD]
    assert leg["status"] == "passed" and leg["reference"] == "profile"
    assert leg["outside"] == [] and leg["refusals"] == [] and leg["censored"] == []
    assert "4 of 4 declared properties within the margin" in leg["detail"]
    joined = len(_rows(pinned.run_dir, CHILD))
    assert "The profile counts" in leg["notes"][0]
    (left_out,) = [note for note in leg["notes"] if note.startswith(EXPRESSION_ID)]
    assert f"counts {sum(counts[EXPRESSION_ID])} of the run's {joined} rows" in left_out


def test_ship_packs_the_run_and_its_archive_verifies(pinned: Pinned, tmp_path: Path) -> None:
    shipped = pinned.ship(tmp_path / "out", profile=pinned.profile)
    assert shipped.success, shipped.stderr or shipped.stdout
    assert verify_evidence(shipped.artifacts["archive"]) == 0


def test_a_run_that_misses_a_share_fails_verify_and_names_it(missed: Pinned) -> None:
    result = missed.verify(profile=missed.profile)
    assert result.exit_code == 1
    leg = result.artifacts["fidelity"][CHILD]
    assert leg["status"] == "failed" and leg["refusals"] == []
    (entry,) = leg["outside"]
    assert entry["propertyId"] == AFTER_ID and entry["refused"] is False
    assert entry["property"] == "levelHistogram"
    assert entry["subject"] == "relationship sale, rule returned_after_sale"
    assert (
        f"property {AFTER_ID} (relationship sale, rule returned_after_sale): "
        "outside the declared margin" in result.stderr
    )
    assert "1 of 4 declared properties outside the margin" in leg["detail"]
    other = result.artifacts["fidelity"]["store_sales"]
    assert other["status"] == "passed", "a table that declares none is untouched"


def test_ship_withholds_a_run_that_misses_a_share(missed: Pinned, tmp_path: Path) -> None:
    out = tmp_path / "out"
    shipped = missed.ship(out, profile=missed.profile)
    assert shipped.exit_code == 1 and shipped.error_code == "FLX-8001", shipped.stderr
    assert not out.exists() or not any(out.iterdir())
    assert AFTER_ID in shipped.stdout and RULE_ID not in shipped.stdout


def test_a_profile_without_the_tables_refuses_each_statistic(
    own_profile: Any, tmp_path: Path
) -> None:
    bundle, profile, _ = own_profile
    run = Pinned(tmp_path / "plain", profile, source=bundle)
    result = run.verify(profile=run.profile)
    assert result.exit_code == 1
    leg = result.artifacts["fidelity"][CHILD]
    assert {entry["propertyId"] for entry in leg["refusals"]} == IDS
    assert {entry["code"] for entry in leg["refusals"]} == {"FLX-5037"}
    assert all(entry["refused"] for entry in leg["outside"])
    shipped = run.ship(tmp_path / "out", profile=run.profile)
    assert shipped.exit_code == 1 and shipped.error_code == "FLX-8001"
    assert f"{RULE_ID} (relationship sale, rule amount_is_positive): refused" in shipped.stdout


def test_worker_processes_count_what_one_process_counts(
    pinned: Pinned, missed: Pinned, monkeypatch: pytest.MonkeyPatch
) -> None:
    verify_module = importlib.import_module("flux_engine.stages.verify")
    alone = [run.verify(profile=run.profile) for run in (pinned, missed)]
    in_a_pool = verify_module._map_in_pool

    def across_a_process(function: Any, tasks: Any, jobs: int) -> Any:
        """The pool, and its results pickled here too: a machine with one core starts no worker."""
        assert jobs == 2
        return pickle.loads(ForkingPickler.dumps(in_a_pool(function, tasks, jobs)))

    monkeypatch.setattr(verify_module, "_pool_pays", lambda tasks: True)
    monkeypatch.setattr(verify_module, "_map_in_pool", across_a_process)
    pooled = [run.verify(profile=run.profile, jobs=2) for run in (pinned, missed)]
    assert [each.exit_code for each in pooled] == [0, 1]
    assert [each.artifacts["fidelity"] for each in pooled] == [
        each.artifacts["fidelity"] for each in alone
    ]


def test_a_block_with_nothing_but_relationships_is_checked_and_the_scorecard_says_so(
    tmp_path: Path,
) -> None:
    bundle = relationship_bundle(tmp_path)
    simulation = bundle / "simulation.flux.yml"
    head, _, tail = simulation.read_text("utf-8").rpartition("          properties:\n")
    listed, budget, rest = tail.partition("          budget:")
    assert "sr_return_amt" in listed
    simulation.write_text(f"{head}          properties: []\n{budget}{rest}", "utf-8")
    # The block is part of what seeds the run, so this bundle draws rows of its own.
    profile, counts = profile_of_a_run(bundle, tmp_path / "own")
    run = Pinned(tmp_path / "only", with_joined_rows(profile, counts), source=bundle)
    result = run.verify(profile=run.profile)
    assert result.success, result.stderr
    assert "3 of 3 declared properties" in result.artifacts["fidelity"][CHILD]["detail"]
    line = next(line for line in result.stdout.splitlines() if f"table {CHILD}:" in line)
    assert "nothing is verified" not in line


def test_the_scorecard_lists_no_joined_row(pinned: Pinned, tmp_path: Path) -> None:
    target = tmp_path / "scorecard.json"
    assert pinned.verify(profile=pinned.profile, scorecard_out=target).success
    assert "relationship:sale" not in target.read_text("utf-8")


def test_a_sampled_verify_names_them_as_not_estimated(pinned: Pinned) -> None:
    from flux_engine.concordance.sampling import SampleRequest

    result = pinned.verify(
        profile=pinned.profile, sample=SampleRequest(fraction=Fraction(1), seed=1)
    )
    document = result.artifacts["sample"]["emits"][CHILD]
    assert IDS <= set(document["notEstimated"])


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
    tmp_path: Path, own_profile: Any
) -> None:
    bundle = own_profile[0]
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


def test_ship_against_a_committed_slice_refuses_the_block(tmp_path: Path, own_profile: Any) -> None:
    bundle = own_profile[0]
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
