# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The lines ``fluxsim verify`` itself prints for a run, counted a second time in DuckDB.

Each bundle is read twice: as the run wrote it, and with cells changed in the rows it wrote. For
the changed rows ``verify`` is told that the run's digests still hold, so that it counts them.
Which relationships and keys there are is read from the contract, never from what ``verify``
prints.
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
    not_scored,
    relationship_checks,
    undecided,
    unique_key,
    unique_key_sets,
)
from .second_count.declared import OTHER_PREFIXES
from .second_count.sql_rows import relationships

duckdb = pytest.importorskip("duckdb")
#: The module, which the package shadows with its ``verify`` function.
verify_stage = importlib.import_module("flux_engine.stages.verify")

pytestmark = pytest.mark.slow

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
#: Each bundle, and its contract.
BUNDLES = {"counts-invoices": "invoice-book.fluid.yml", "library-dependencies": "library.fluid.yml"}
#: A key of each bundle that nothing points to, so repeating a cell of it breaks that key alone.
REPEATED = {
    "counts-invoices": ("invoice_line", "line_id"),
    "library-dependencies": ("visit", "visit_id"),
}
#: The rules rows of the run as written are against: a dependency with a band allows some.
ALLOWED = {"counts-invoices": set(), "library-dependencies": {("visit", "desk_of_group")}}
#: The relationship checks that do not hold once ``_break`` has changed the rows.
FAILING = {
    "counts-invoices": {
        ("invoice", "account", "found"),
        ("invoice", "account", "nulls"),
        ("invoice_line", "invoice", "found"),
    },
    "library-dependencies": {
        ("book", "branch", "found"),
        ("book", "branch", "nulls"),
        ("loan", "desk", "found"),
        ("loan", "branch", "found"),
        ("visit", "desk", "found"),
        ("member_version", "desk", "found"),
    },
}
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


def _break(run: Path, contract: Dict[str, Any], repeated: Tuple[str, str]) -> None:
    """Change the rows the run wrote, so that every line has a row against it.

    Every seventh cell of each column a rule derives, a copy fills or a relationship joins on;
    one key of an inner join set to NULL; and one key of *repeated* written twice.
    """
    nulled = False
    for expose in contract["exposes"]:
        name = expose["exposeId"]
        stream = run / "emits" / f"{name}.ndjson"
        if not stream.exists():
            continue
        derived = {r["derive"] for r in expose["contract"].get("invariants") or [] if "derive" in r}
        links = (expose.get("semantics") or {}).get("relationships") or []
        joined = {column for link in links for column in link["fromColumns"]}
        copied = {column for link in links for column in link.get("sharedColumns") or []}
        rows = [json.loads(line) for line in stream.read_text("utf-8").splitlines()]
        written = _written(run, name)
        for place, column in enumerate(written):
            if column in derived | copied | joined:
                for number in range(place, len(rows), 7):
                    rows[number][place] = _wrong(rows[number][place], column in joined)
        inner = [link for link in links if link.get("joinType", "left") == "inner"]
        if inner and not nulled:
            rows[1][written.index(inner[0]["fromColumns"][0])] = None
            nulled = True
        if name == repeated[0]:
            place = written.index(repeated[1])
            rows[1][place] = rows[0][place]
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
        assert rule.startswith(OTHER_PREFIXES), (expose, rule)
    return {key for key, (_, violating) in counted.items() if violating}


def _integrity_alike(
    con: Any, contract: Dict[str, Any], bundle: Dict[str, Any], found: Dict[str, Any]
) -> Tuple[Set[Tuple[str, str, str]], Set[Tuple[str, Tuple[str, ...]]]]:
    """Hold ``verify``'s relationship and key lines to DuckDB's.

    Give the relationship checks that fail and the keys that are not whole.
    """
    emitted = {item["exposeId"] for item in bundle["spec"]["emits"]}
    integrity = found.get("integrity") or {}
    lines = integrity.get("relationships") or []
    assert sorted((line["child"], line["relationship"]) for line in lines) == sorted(
        (child, link["name"])
        for child in emitted
        for link in relationships(contract, child)
        if link["to"] in emitted
    )
    failed: Set[Tuple[str, str, str]] = set()
    for line in lines:
        child, name = line["child"], line["relationship"]
        counted, open_checks = relationship_checks(con, contract, child, name)
        assert not open_checks, name
        shares = {key: (held["satisfied"], held["total"]) for key, held in line["checks"].items()}
        assert shares == counted, name
        failed |= {(child, name, key) for key, (held, total) in counted.items() if held < total}

    keys = integrity.get("keys") or []
    # A key a relationship line counts, the parent's or a one-to-one child's, has no line of its
    # own; every other declared key has one (ADR 0018, the amendment on declared keys).
    inside = set()
    for child in emitted:
        for link in relationships(contract, child):
            if link["to"] in emitted:
                inside.add((link["to"], tuple(sorted(link["toColumns"]))))
                if link["cardinality"] == "one_to_one":
                    inside.add((child, tuple(sorted(link["fromColumns"]))))
    assert sorted((line["exposeId"], tuple(sorted(line["columns"]))) for line in keys) == sorted(
        (expose, columns)
        for expose, columns in unique_key_sets(contract) - inside
        if expose in emitted
    )
    broken: Set[Tuple[str, Tuple[str, ...]]] = set()
    for line in keys:
        expose, columns = line["exposeId"], line["columns"]
        present = " AND ".join(f'"{column}" IS NOT NULL' for column in columns)
        (total,) = con.execute(f'SELECT count(*) FROM "{expose}" WHERE {present}').fetchone()
        assert line["unique"]["total"] == total, (expose, columns)
        whole = line["unique"]["satisfied"] == total
        assert whole == (unique_key(con, expose, columns) == (1, 1)), (expose, columns)
        if not whole:
            broken.add((expose, tuple(sorted(columns))))
    return failed, broken


@pytest.mark.parametrize("name", sorted(BUNDLES))
def test_a_run_s_rule_lines_are_counted_alike(
    name: str, tmp_path: Path, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = FIXTURES / name
    contract = yaml.safe_load((folder / BUNDLES[name]).read_text("utf-8"))
    bundle = yaml.safe_load((folder / "simulation.flux.yml").read_text("utf-8"))
    run, common = _apply(folder, tmp_path / "state", capsys)
    assert undecided(contract, bundle) == {} == not_scored(contract, bundle)

    code, found = _verify(common, capsys)
    assert code == 0
    con = _load(run, contract)
    assert _rules_alike(con, contract, bundle, found) == ALLOWED[name]
    assert _integrity_alike(con, contract, bundle, found) == (set(), set())

    _break(run, contract, REPEATED[name])
    monkeypatch.setattr(verify_stage, "component_mismatches", lambda *_: ())
    code, found = _verify(common, capsys)
    assert code != 0
    con = _load(run, contract)
    assert _rules_alike(con, contract, bundle, found) == set(declared(contract, bundle))
    expose, column = REPEATED[name]
    assert _integrity_alike(con, contract, bundle, found) == (FAILING[name], {(expose, (column,))})
