# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The lines ``fluxsim verify`` itself prints for a run, counted a second time in DuckDB.

Each bundle is read twice: as the run wrote it, and with cells changed in the rows it wrote. For
the changed rows ``verify`` is told that the run's digests still hold, so that it counts them.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any, Dict, Iterator, List, Set, Tuple

import pytest
import yaml

from flux_engine.cli import main

from .second_count import (
    check_rows,
    copy_rows,
    declared,
    dependency_rows,
    derive_rows,
    relationship_checks,
    unique_key,
)

duckdb = pytest.importorskip("duckdb")
#: The module, which the package shadows with its ``verify`` function.
verify_stage = importlib.import_module("flux_engine.stages.verify")

pytestmark = pytest.mark.slow

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
#: Each bundle, and its contract.
BUNDLES = {"counts-invoices": "invoice-book.fluid.yml", "library-dependencies": "library.fluid.yml"}
_DUCK = {"INT": "BIGINT", "STRING": "VARCHAR", "DATE": "DATE", "BOOLEAN": "BOOLEAN"}


def _apply(bundle: Path, state: Path, capsys: Any) -> Tuple[Path, List[str]]:
    """Plan and apply *bundle*: the run's folder and the arguments that name the run."""
    assert main(["plan", str(bundle), "--state-dir", str(state), "-j"]) == 0
    run_id = json.loads(capsys.readouterr().out)["artifacts"]["run_id"]
    common = [str(bundle), "--run-id", run_id, "--state-dir", str(state)]
    assert main(["apply", *common]) == 0
    capsys.readouterr()
    return state / "runs" / run_id, common


def _verify(common: List[str], capsys: Any) -> Tuple[int, Dict[str, Any]]:
    """``verify``'s exit code and what it found."""
    code = main(["verify", *common, "-j"])
    return code, json.loads(capsys.readouterr().out)["artifacts"]


def _written(run: Path, expose: str) -> List[str]:
    """The columns of one emit's rows, in the order the run wrote them."""
    held = (run / f"seam-attestation-{expose}.json").read_text("utf-8")
    return json.loads(held)["columns"]


def _wrong(value: Any, joins: bool) -> Any:
    """A cell that is not *value*; for a key column, one no parent holds."""
    if value is None:
        return None
    if isinstance(value, str):
        return value + "0"
    return 10**9 if joins else value + 1


def _break(run: Path, contract: Dict[str, Any]) -> None:
    """Change every seventh cell of each column a rule derives or a relationship joins on."""
    for expose in contract["exposes"]:
        name = expose["exposeId"]
        stream = run / "emits" / f"{name}.ndjson"
        if not stream.exists():
            continue
        derived = {r["derive"] for r in expose["contract"].get("invariants") or [] if "derive" in r}
        links = (expose.get("semantics") or {}).get("relationships") or []
        joined = {column for link in links for column in link["fromColumns"]}
        rows = [json.loads(line) for line in stream.read_text("utf-8").splitlines()]
        for place, column in enumerate(_written(run, name)):
            if column in derived | joined:
                for number in range(place, len(rows), 7):
                    rows[number][place] = _wrong(rows[number][place], column in joined)
        text = "".join(json.dumps(row, separators=(",", ":")) + "\n" for row in rows)
        stream.write_text(text, "utf-8")


def _load(run: Path, contract: Dict[str, Any]) -> Any:
    """The run's emitted rows in DuckDB, typed as the contract types their columns."""
    con = duckdb.connect()
    for expose in contract["exposes"]:
        name = expose["exposeId"]
        stream = run / "emits" / f"{name}.ndjson"
        if not stream.exists():
            continue
        written = _written(run, name)
        types = {item["name"]: item["type"] for item in expose["contract"]["schema"]}
        named = ", ".join(f'"{c}" {_DUCK.get(types[c], types[c])}' for c in written)
        con.execute(f'CREATE TABLE "{name}" (_row INTEGER, {named})')
        rows = [json.loads(line) for line in stream.read_text("utf-8").splitlines()]
        marks = ", ".join("?" * (len(written) + 1))
        con.executemany(
            f'INSERT INTO "{name}" VALUES ({marks})',
            [[number, *row] for number, row in enumerate(rows)],
        )
    return con


def _rules(contract: Dict[str, Any], bundle: Dict[str, Any], expose: str) -> List[Dict[str, Any]]:
    (held,) = [item for item in contract["exposes"] if item["exposeId"] == expose]
    emits = bundle["extensions"]["com.agentics.flux/1"].get("emits") or {}
    own = (emits.get(expose) or {}).get("rules") or []
    return [*(held["contract"].get("invariants") or []), *own]


def _counts(
    con: Any, contract: Dict[str, Any], bundle: Dict[str, Any]
) -> Iterator[Tuple[Tuple[str, str], Tuple[List[int], List[int]]]]:
    links = bundle["extensions"]["com.agentics.flux/1"].get("links") or []
    for expose, name in sorted(declared(contract, bundle)):
        sentinels = [c for k in links if k["emit"] == expose for c in (k.get("sentinels") or {})]
        rules = _rules(contract, bundle, expose)
        places = [place for place, rule in enumerate(rules) if rule["id"] == name]
        if not places:
            relationship, column = name.split(".")
            yield (expose, name), copy_rows(con, expose, column, [relationship], contract)
            continue
        rule = rules[places[0]]
        if "dependency" in rule:
            yield (expose, name), dependency_rows(con, expose, rule, contract)
        elif "derive" in rule:
            before = [r for r in rules[: places[0]] if r.get("derive") == rule["derive"]]
            found = derive_rows(con, expose, rule, contract, earlier=before, sentinels=sentinels)
            yield (expose, name), found
        else:
            yield (expose, name), check_rows(con, expose, rule, contract)


def _rules_alike(
    con: Any, contract: Dict[str, Any], bundle: Dict[str, Any], found: Dict[str, Any]
) -> Set[Tuple[str, str]]:
    """Hold ``verify``'s rule lines to DuckDB's, and give the lines that some row violates."""
    emits = found["rules"]["emits"]
    lines = {(expose, line["rule"]): line for expose, held in emits.items() for line in held}
    counted = dict(_counts(con, contract, bundle))
    assert counted and set(counted) <= set(lines)
    for key, (covered, violating) in counted.items():
        expected = (len(covered) - len(violating), len(covered))
        assert (lines[key]["satisfied"], lines[key]["total"]) == expected, key
    # What is left are lines of the forms this count does not cover.
    for expose, rule in set(lines) - set(counted):
        assert ":" in rule, (expose, rule)
    return {key for key, (_, violating) in counted.items() if violating}


def _integrity_alike(con: Any, contract: Dict[str, Any], found: Dict[str, Any]) -> Set[str]:
    """Hold ``verify``'s relationship and key lines to DuckDB's; give the checks that fail."""
    integrity = found.get("integrity") or {}
    failed: Set[str] = set()
    for line in integrity.get("relationships") or []:
        counted, undecided = relationship_checks(con, contract, line["child"], line["relationship"])
        assert not undecided, line["relationship"]
        shares = {name: (held["satisfied"], held["total"]) for name, held in line["checks"].items()}
        assert shares == counted, line["relationship"]
        failed |= {name for name, (held, total) in counted.items() if held < total}
    for line in integrity.get("keys") or []:
        whole = line["unique"]["satisfied"] == line["unique"]["total"]
        second = unique_key(con, line["exposeId"], line["columns"])
        assert whole == (second == (1, 1)), (line["exposeId"], line["columns"])
    return failed


@pytest.mark.parametrize("name", sorted(BUNDLES))
def test_a_run_s_rule_lines_are_counted_alike(
    name: str, tmp_path: Path, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = FIXTURES / name
    contract = yaml.safe_load((folder / BUNDLES[name]).read_text("utf-8"))
    bundle = yaml.safe_load((folder / "simulation.flux.yml").read_text("utf-8"))
    run, common = _apply(folder, tmp_path / "state", capsys)

    code, found = _verify(common, capsys)
    assert code == 0
    con = _load(run, contract)
    _rules_alike(con, contract, bundle, found)
    _integrity_alike(con, contract, found)

    _break(run, contract)
    monkeypatch.setattr(verify_stage, "component_mismatches", lambda *_: ())
    code, found = _verify(common, capsys)
    assert code != 0
    con = _load(run, contract)
    violated = _rules_alike(con, contract, bundle, found)
    derives = {
        (expose["exposeId"], rule["id"])
        for expose in contract["exposes"]
        for rule in expose["contract"].get("invariants") or []
        if "derive" in rule
    }
    assert violated & derives
    assert "found" in _integrity_alike(con, contract, found)
