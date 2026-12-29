# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The lines ``fluxsim verify`` itself prints for a run, counted a second time in DuckDB.

Each bundle is read twice: as the run wrote it, and with cells changed in the rows it wrote. For
the changed rows ``verify`` is told that the run's digests still hold, so that it counts them.
Which relationships and keys there are is read from the contract, never from what ``verify``
prints.

Of the date and link lines, these runs hold ``lifetime:``, ``within:`` on a date, ``link:``,
``sentinel:`` and ``asOf:``. Periods, outer levels of a chain, ``bridge:`` and the ``pairs``
line of an association are compared in ``test_second_count_dates.py``.

More runs hide a table (EXPR-SPEC-2 section 9): the lines that read it are listed as not scored,
with the reason, and every other line is counted as usual.

``verify`` holds a period whose start is after its parent's end, which the second count breaks, so
those rows are added to the second count's numbers wherever a period line is compared.

Uncompared: ``calendar:``, ``exposure:`` and the ``rows:<side>`` lines of an association (their
numbers are distances from a shape of a profile); the lines of a projected history
(``snapshot:``, ``event:``, ``period:``); history lines under a parent that is itself a history;
row rules over a versioned parent, over a path of two steps or with ``previous``; and timestamp
arithmetic.
"""

from __future__ import annotations

import importlib
import json
import shutil
from pathlib import Path
from typing import AbstractSet, Any, Dict, Iterator, List, Optional, Set, Tuple

import pytest
import yaml

from flux_engine.cli import main
from tests.bundles import edit_simulation, repin_contract

from .second_count import (
    check_rows,
    copy_rows,
    counts_lines,
    date_lines,
    declared,
    dependency_rows,
    derive_rows,
    history_lines,
    link_lines,
    not_scored,
    period_start_past_end,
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
BUNDLES = {
    "counts-invoices": "invoice-book.fluid.yml",
    "history-asof": "subscriptions.fluid.yml",
    "history-chain": "subscriptions.fluid.yml",
    "history-natural-key": "ledger.fluid.yml",
    "library-dependencies": "library.fluid.yml",
}
#: The date and link lines.
FORMS = ("lifetime:", "within:", "link:", "sentinel:", "bridge:", "association:", "asOf:")
#: The lines counted as a low and a high number: by history, by parents and the date and link ones.
GROUPED = ("history:", "counts:", *FORMS)
#: The date and link lines of each bundle that declares any, as the declarations call for them.
FORM_LINES = {
    "history-asof": {("invoice", "asOf:subscription.invoice_date")},
    "library-dependencies": {
        ("branch", "lifetime:opened_on.closed_on"),
        ("loan", "within:branch.loaned_on"),
        ("visit", "link:desk"),
        ("visit", "sentinel:desk.desk_label"),
    },
}
#: A rule that reads a versioned parent, which this count leaves out.
UNCOUNTED = {"history-asof": {("invoice", "amount_of_plan")}}
#: A key of each bundle that nothing points to, so repeating a cell of it breaks that key alone.
REPEATED = {
    "counts-invoices": ("invoice_line", "line_id"),
    "history-asof": ("invoice", "invoice_id"),
    "history-chain": ("invoice", "invoice_id"),
    "history-natural-key": ("subscription_change", "event_id"),
    "library-dependencies": ("visit", "visit_id"),
}
#: The rules rows of the run as written are against: a dependency with a band allows some.
ALLOWED = {"counts-invoices": set(), "library-dependencies": {("visit", "desk_of_group")}}
#: The relationship checks that do not hold once ``_break`` has changed the rows.
FAILING = {
    "history-asof": {
        ("invoice", "subscription", "found"),
        ("invoice", "subscription", "nulls"),
        ("subscription_change", "subscription", "found"),
        ("subscription_month", "subscription", "found"),
    },
    "history-chain": {
        ("invoice", "subscription", "found"),
        ("invoice", "subscription", "nulls"),
        ("subscription_change", "subscription", "found"),
        ("subscription_month", "subscription", "found"),
    },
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
_NAMESPACE = "com.agentics.flux/1"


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


def _lines_of(run: Path, expose: str) -> List[List[Any]]:
    stream = run / "emits" / f"{expose}.ndjson"
    return [json.loads(line) for line in stream.read_text("utf-8").splitlines()]


def _write_lines(run: Path, expose: str, rows: List[List[Any]]) -> None:
    text = "".join(json.dumps(row, separators=(",", ":")) + "\n" for row in rows)
    (run / "emits" / f"{expose}.ndjson").write_text(text, "utf-8")


def _held_by(contract: Dict[str, Any], bundle: Dict[str, Any]) -> List[Tuple[str, str, Any]]:
    """Each (child, relationship, natural key) a history or a counts entry counts parents by.

    The natural key is ``None`` for a counts entry, which counts rows.
    """
    namespace = bundle["extensions"][_NAMESPACE]
    found = [(e["emit"], e["relationship"], None) for e in namespace.get("counts") or []]
    for entry in namespace.get("history") or []:
        if entry.get("parent"):
            (held,) = [x for x in contract["exposes"] if x["exposeId"] == entry["emit"]]
            (natural,) = [
                x.get("expr") or x["name"]
                for x in held["semantics"]["entities"]
                if x["type"] == "natural"
            ]
            found.append((entry["emit"], entry["parent"]["relationship"], natural))
    return found


def _move_parents(run: Path, contract: Dict[str, Any], bundle: Dict[str, Any]) -> None:
    """Leave one parent without a child, and give a child to a parent that had none."""
    for child, name, natural in _held_by(contract, bundle):
        (link,) = [x for x in relationships(contract, child) if x["name"] == name]
        written, above = _written(run, child), _written(run, link["to"])
        (at,) = [written.index(column) for column in link["fromColumns"]]
        (key,) = [above.index(column) for column in link["toColumns"]]
        rows = _lines_of(run, child)
        entity = written.index(natural) if natural else None
        first = rows[0][at]
        other = next(row[at] for row in rows if row[at] != first)
        used = {row[at] for row in rows}
        for row in rows:
            if row[at] == first:
                row[at] = other
        childless = [row[key] for row in _lines_of(run, link["to"]) if row[key] not in used]
        if childless:
            moved = rows[-1][entity] if natural else None
            for number, row in enumerate(rows):
                if number == len(rows) - 1 or (natural and row[entity] == moved):
                    row[at] = childless[0]
        _write_lines(run, child, rows)


def _break_histories(run: Path, contract: Dict[str, Any], bundle: Dict[str, Any]) -> None:
    """Give one entity a second open version, and another the end value before its last."""
    for entry in bundle["extensions"][_NAMESPACE].get("history") or []:
        name = entry["emit"]
        (held,) = [x for x in contract["exposes"] if x["exposeId"] == name]
        written = _written(run, name)
        (natural,) = [
            written.index(x.get("expr") or x["name"])
            for x in held["semantics"]["entities"]
            if x["type"] == "natural"
        ]
        window = {}
        for dimension in held["semantics"]["dimensions"]:
            params = (dimension.get("typeParams") or {}).get("validityParams") or {}
            for flag in ("isStart", "isEnd"):
                if params.get(flag):
                    window[flag] = written.index(dimension.get("expr") or dimension["name"])
        rows = _lines_of(run, name)
        versions: Dict[Any, List[List[Any]]] = {}
        for row in sorted(rows, key=lambda row: row[window["isStart"]]):
            versions.setdefault(row[natural], []).append(row)
        long = [group for group in versions.values() if len(group) > 1]
        long[0][0][window["isEnd"]] = None
        end = entry.get("end") or {}
        if end.get("column") and end.get("value") is not None:
            long[1][0][written.index(end["column"])] = end["value"]
        _write_lines(run, name, rows)


def _break(
    run: Path,
    contract: Dict[str, Any],
    bundle: Dict[str, Any],
    repeated: Optional[Tuple[str, str]],
    uncounted: Set[Tuple[str, str]],
) -> None:
    """Change the rows the run wrote, so that every line has a row against it.

    Every seventh cell of each column a rule derives, a copy fills or a relationship joins on;
    one key of an inner join set to NULL; and one key of *repeated* written twice.
    """
    nulled = False
    # The versions of an entity name one parent: a history's link to it is moved by the entity,
    # in ``_move_parents``.
    parents = {(child, name) for child, name, natural in _held_by(contract, bundle) if natural}
    for expose in contract["exposes"]:
        name = expose["exposeId"]
        stream = run / "emits" / f"{name}.ndjson"
        if not stream.exists():
            continue
        derived = {
            r["derive"]
            for r in expose["contract"].get("invariants") or []
            if "derive" in r and (name, r["id"]) not in uncounted
        }
        declared_links = (expose.get("semantics") or {}).get("relationships") or []
        links = [link for link in declared_links if (name, link["name"]) not in parents]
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
        if repeated and name == repeated[0]:
            place = written.index(repeated[1])
            rows[1][place] = rows[0][place]
        text = "".join(json.dumps(row, separators=(",", ":")) + "\n" for row in rows)
        stream.write_text(text, "utf-8")


def _set(run: Path, expose: str, column: str, value: Any, where: Any = None) -> None:
    """Write *value* into *column* of every seventh row that *where* takes."""
    written = _written(run, expose)
    rows = _lines_of(run, expose)
    taken = [row for row in rows if where is None or where(dict(zip(written, row, strict=True)))]
    assert taken, (expose, column)
    for row in taken[::7]:
        row[written.index(column)] = value
    _write_lines(run, expose, rows)


def _end_on_trial(run: Path) -> None:
    """Close one subscription's last version, and date invoices on its start, its end and the day
    before the end.

    Every invoice the run writes is dated after the history, so without this no version's end
    decides what an as-of link finds.
    """
    written = _written(run, "subscription_version")
    natural, start, end = (
        written.index(column) for column in ("subscription_id", "valid_from", "valid_to")
    )
    versions = _lines_of(run, "subscription_version")
    by_entity: Dict[Any, List[List[Any]]] = {}
    for row in sorted(versions, key=lambda row: row[start]):
        by_entity.setdefault(row[natural], []).append(row)
    last = next(
        group[-1]
        for group in by_entity.values()
        if group[-1][end] is None and [row[end] for row in group].count(None) == 1
    )
    last[end] = "2026-06-30"
    _write_lines(run, "subscription_version", versions)
    invoices = _written(run, "invoice")
    rows = _lines_of(run, "invoice")
    for row, date in zip(rows[3:6], (last[start], "2026-06-30", "2026-06-29"), strict=True):
        row[invoices.index("subscription_id")] = last[natural]
        row[invoices.index("invoice_date")] = date
    _write_lines(run, "invoice", rows)


def _break_dates(run: Path, name: str) -> None:
    """Put a row against each date and link line of the bundle."""
    before = "2020-01-01"
    if name == "library-dependencies":
        _set(run, "branch", "closed_on", before)
        _set(run, "loan", "loaned_on", before)
        _set(run, "visit", "age", 1, lambda row: row["desk_id"] is not None)
        _set(run, "visit", "desk_label", 5, lambda row: row["desk_id"] is None)
    if name == "history-asof":
        _set(run, "invoice", "invoice_date", before)


def _part_from_two_open(run: Path) -> None:
    """Move the invoices off a subscription that ``_break_histories`` left with two open versions.

    The second count refuses an as-of link that two versions answer.
    """
    written = _written(run, "subscription_version")
    natural, end = written.index("subscription_id"), written.index("valid_to")
    ended = [row[natural] for row in _lines_of(run, "subscription_version") if row[end] is None]
    two = {value for value in ended if ended.count(value) > 1}
    invoices = _written(run, "invoice")
    place = invoices.index("subscription_id")
    rows = _lines_of(run, "invoice")
    other = next(value for value in ended if value not in two)
    for row in rows:
        row[place] = other if row[place] in two else row[place]
    _write_lines(run, "invoice", rows)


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


def _by_distance(rule: str) -> bool:
    """Whether a line is an association's ``rows:<side>``, which no count here covers."""
    return rule.startswith("association:") and ".rows:" in rule


def _compared(contract: Dict[str, Any], bundle: Dict[str, Any]) -> Set[Tuple[str, str]]:
    """The declared lines that are counted here."""
    return {line for line in declared(contract, bundle) if not _by_distance(line[1])}


def _rules(contract: Dict[str, Any], bundle: Dict[str, Any], expose: str) -> List[Dict[str, Any]]:
    (held,) = [item for item in contract["exposes"] if item["exposeId"] == expose]
    emits = bundle["extensions"]["com.agentics.flux/1"].get("emits") or {}
    own = (emits.get(expose) or {}).get("rules") or []
    return [*(held["contract"].get("invariants") or []), *own]


def _counts(
    con: Any,
    contract: Dict[str, Any],
    bundle: Dict[str, Any],
    uncounted: AbstractSet[Tuple[str, str]],
) -> Iterator[Tuple[Tuple[str, str], Tuple[List[int], List[int]]]]:
    links = bundle["extensions"]["com.agentics.flux/1"].get("links") or []
    rows = [line for line in _compared(contract, bundle) if not line[1].startswith(GROUPED)]
    for expose, name in sorted(set(rows) - uncounted):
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


def _grouped(
    con: Any, contract: Dict[str, Any], bundle: Dict[str, Any], exposes: Set[str]
) -> Dict[Tuple[str, str], Tuple[int, int, int]]:
    out = {}
    for expose in exposes:
        for count in (history_lines, counts_lines, date_lines, link_lines):
            held = count(con, contract, bundle, expose)
            out.update({(expose, name): line for name, line in held.items()})
        # ``verify``'s known excess on a period line.
        for name, past in period_start_past_end(con, contract, bundle, expose).items():
            low, high, total = out[(expose, name)]
            out[(expose, name)] = (low + past, high + past, total)
    return out


def _rules_alike(
    con: Any,
    contract: Dict[str, Any],
    bundle: Dict[str, Any],
    found: Dict[str, Any],
    uncounted: AbstractSet[Tuple[str, str]] = frozenset(),
) -> Set[Tuple[str, str]]:
    """Hold ``verify``'s rule lines to DuckDB's, and give the lines that some row violates."""
    emits = found["rules"]["emits"]
    lines = {
        (expose, line["rule"]): line
        for expose, held in emits.items()
        for line in held
        if not _by_distance(line["rule"])
    }
    exposes = {expose for expose, name in _compared(contract, bundle) if name.startswith(GROUPED)}
    grouped = _grouped(con, contract, bundle, exposes)
    assert set(grouped) == {key for key in lines if key[1].startswith(GROUPED)}
    for key, (low, high, total) in grouped.items():
        satisfied = lines[key]["satisfied"]
        assert lines[key]["total"] == total and low <= satisfied <= high, (key, lines[key])
    counted = dict(_counts(con, contract, bundle, uncounted))
    assert set(counted) | set(grouped) <= set(lines)
    for key, (covered, violating) in counted.items():
        expected = (len(covered) - len(violating), len(covered))
        assert (lines[key]["satisfied"], lines[key]["total"]) == expected, key
    # A rule left out of the count is one ``verify`` prints all the same.
    assert uncounted <= set(lines), uncounted - set(lines)
    # What is left are lines of the forms this count does not cover.
    for expose, rule in set(lines) - set(counted) - set(grouped) - uncounted:
        assert rule.startswith(OTHER_PREFIXES), (expose, rule)
    violated = {key for key, (_, violating) in counted.items() if violating}
    return violated | {key for key, (_, high, total) in grouped.items() if high < total}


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
    assert not_scored(contract, bundle) == {}
    # Without an ``openEnd``, only the rows say whether ``history:open_end`` is there.
    assert {line for _, line in undecided(contract, bundle)} <= {"history:open_end"}

    uncounted = UNCOUNTED.get(name, set())
    called = _compared(contract, bundle)
    assert {line for line in called if line[1].startswith(FORMS)} == FORM_LINES.get(name, set())

    code, found = _verify(common, capsys)
    assert code == 0
    printed = {
        (expose, line["rule"])
        for expose, held in found["rules"]["emits"].items()
        for line in held
        if line["rule"].startswith(FORMS)
    }
    assert printed == FORM_LINES.get(name, set())
    con = _load(run, contract)
    assert _rules_alike(con, contract, bundle, found, uncounted) == ALLOWED.get(name, set())
    assert _integrity_alike(con, contract, bundle, found) == (set(), set())

    repeated = REPEATED.get(name)
    _break(run, contract, bundle, repeated, uncounted)
    _break_histories(run, contract, bundle)
    _move_parents(run, contract, bundle)
    _break_dates(run, name)
    if name == "history-asof":
        _part_from_two_open(run)
        _end_on_trial(run)
    monkeypatch.setattr(verify_stage, "component_mismatches", lambda *_: ())
    code, found = _verify(common, capsys)
    assert code != 0
    con = _load(run, contract)
    assert _rules_alike(con, contract, bundle, found, uncounted) == called - uncounted
    broken = {(repeated[0], (repeated[1],))} if repeated else set()
    assert _integrity_alike(con, contract, bundle, found) == (FAILING.get(name, set()), broken)


def _only_counted(target: Path, case: str) -> str:
    """Copy ``counts-invoices`` with one more rule on ``account``, and give the rule's id.

    The rule only counts an account's invoices: no other rule of ``account`` reads a column of
    ``invoice``.
    """
    shutil.copytree(FIXTURES / "counts-invoices", target)
    path = target / BUNDLES["counts-invoices"]
    if case == "contract aggregate":
        contract = yaml.safe_load(path.read_text("utf-8"))
        (account,) = [x for x in contract["exposes"] if x["exposeId"] == "account"]
        account["contract"]["schema"].append(
            {"name": "invoice_count", "type": "INT", "required": True}
        )
        count = {"function": "count", "from": "invoice", "via": "account"}
        account["contract"]["invariants"] = [
            {"id": "account_invoice_count", "derive": "invoice_count", "aggregate": count}
        ]
        path.write_text(yaml.safe_dump(contract, sort_keys=False), "utf-8")
        repin_contract(path, target / "simulation.flux.yml", "retail.invoice_book")
        return "account_invoice_count"
    rule = {
        "id": "open_has_one",
        "language": "flux-expr/2",
        "check": "status = 'closed' OR COUNT(CHILDREN.invoice) > 0",
        "mustBe": 0,
        "unit": "rows",
    }

    def add(document: Dict[str, Any]) -> None:
        document["extensions"][_NAMESPACE]["emits"]["account"]["rules"] = [rule]

    edit_simulation(target, add)
    return "open_has_one"


@pytest.mark.parametrize("case", ["bundle check", "contract aggregate"])
def test_a_rule_that_only_counts_a_child_s_rows_is_counted_alike(
    case: str, tmp_path: Path, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "bundle"
    name = _only_counted(folder, case)
    contract = yaml.safe_load((folder / BUNDLES["counts-invoices"]).read_text("utf-8"))
    bundle = yaml.safe_load((folder / "simulation.flux.yml").read_text("utf-8"))
    run, common = _apply(folder, tmp_path / "state", capsys)

    code, found = _verify(common, capsys)
    assert _rules_alike(_load(run, contract), contract, bundle, found) == set()
    (line,) = [x for x in found["rules"]["emits"]["account"] if x["rule"] == name]
    assert (code, line["satisfied"], line["total"]) == (0, 300, 300)

    # Give one account's invoices to another: the first then counts none.
    written = _written(run, "invoice")
    place = written.index("account_id")
    rows = _lines_of(run, "invoice")
    one, other = sorted({row[place] for row in rows})[:2]
    for row in rows:
        row[place] = other if row[place] == one else row[place]
    _write_lines(run, "invoice", rows)
    monkeypatch.setattr(verify_stage, "component_mismatches", lambda *_: ())
    code, found = _verify(common, capsys)
    assert code != 0
    assert ("account", name) in _rules_alike(_load(run, contract), contract, bundle, found)


def _beside_a_hidden_table(target: Path) -> None:
    """Copy ``counts-invoices`` with the invoices hidden and more rules beside them.

    The rules read a column of an invoice, only count invoices, follow a path across one, are
    left to by a condition on one, or read nothing of it.
    """
    shutil.copytree(FIXTURES / "counts-invoices", target)
    path = target / BUNDLES["counts-invoices"]
    contract = yaml.safe_load(path.read_text("utf-8"))
    exposes = {expose["exposeId"]: expose["contract"] for expose in contract["exposes"]}
    exposes["account"]["schema"] += [
        {"name": "invoice_count", "type": "INT", "required": True},
        {"name": "billed", "type": "DECIMAL(18,2)", "required": True},
    ]
    over = {"from": "invoice", "via": "account"}
    billed = {"function": "sum", "column": "total", **over, "ifNone": 0}
    exposes["account"]["invariants"] = [
        {"id": "count", "derive": "invoice_count", "aggregate": {"function": "count", **over}},
        {"id": "billed", "derive": "billed", "aggregate": billed},
        {"id": "segment_known", "check": "segment <> 'other'", "mustBe": 0, "unit": "rows"},
    ]
    exposes["invoice_line"]["schema"] += [
        {"name": name, "type": "STRING", "required": False}
        for name in ("invoice_status", "size", "note")
    ]
    size = "CASE WHEN quantity > 5 THEN 'big' ELSE 'small' END"
    exposes["invoice_line"]["invariants"] = [
        {"id": "status_of_invoice", "derive": "invoice_status", "expr": "invoice.status"},
        {"id": "size_of_quantity", "derive": "size", "expr": size},
        {
            "id": "note_of_void",
            "derive": "note",
            "expr": "'void'",
            "when": "invoice.status = 'void'",
        },
        {"id": "note_of_rest", "derive": "note", "expr": "'live'"},
        {"id": "some_quantity", "check": "quantity >= 1", "mustBe": 0, "unit": "rows"},
    ]
    path.write_text(yaml.safe_dump(contract, sort_keys=False), "utf-8")
    repin_contract(path, target / "simulation.flux.yml", "retail.invoice_book")

    def bounded(rule: str, check: str) -> Dict[str, Any]:
        return {"id": rule, "language": "flux-expr/2", "check": check, "mustBe": 0, "unit": "rows"}

    def hide(document: Dict[str, Any]) -> None:
        emits = document["extensions"][_NAMESPACE]["emits"]
        emits["invoice"]["hidden"] = True
        counted = "status = 'closed' OR COUNT(CHILDREN.invoice) > 0"
        emits["account"]["rules"] = [bounded("open_has_invoices", counted)]
        across = "invoice.account.status <> 'gone'"
        emits["invoice_line"]["rules"] = [bounded("account_not_gone", across)]

    edit_simulation(target, hide)


def test_the_lines_beside_a_hidden_table_are_counted_alike(
    tmp_path: Path, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "bundle"
    _beside_a_hidden_table(folder)
    contract = yaml.safe_load((folder / BUNDLES["counts-invoices"]).read_text("utf-8"))
    bundle = yaml.safe_load((folder / "simulation.flux.yml").read_text("utf-8"))
    run, common = _apply(folder, tmp_path / "state", capsys)
    scored = {
        ("account", "segment_known"),
        ("invoice_line", "size_of_quantity"),
        ("invoice_line", "some_quantity"),
    }
    left_out = [
        "account.count",
        "account.billed",
        "account.open_has_invoices",
        "invoice_line.status_of_invoice",
        "invoice_line.note_of_void",
        "invoice_line.note_of_rest",
        "invoice_line.account_not_gone",
        "invoice_line.counts:invoice.minChildren",
    ]
    assert _compared(contract, bundle) == scored
    listed = not_scored(contract, bundle)
    assert listed == {tuple(name.split(".", 1)): ["invoice"] for name in left_out}

    def held(found: Dict[str, Any]) -> None:
        """``verify`` prints the scored lines alone and lists the others with the same names."""
        emits = found["rules"]["emits"]
        assert {(e, x["rule"]) for e, lines in emits.items() for x in lines} == scored
        reasons = {x["rule"]: x["reason"].partition(";")[0] for x in found["rules"]["notScored"]}
        assert reasons == {
            f"{expose}.{rule}": "it reads the hidden table " + " and ".join(names)
            for (expose, rule), names in listed.items()
        }

    code, found = _verify(common, capsys)
    assert code == 0
    held(found)
    assert _rules_alike(_load(run, contract), contract, bundle, found) == set()
    # The hidden table wrote no rows: relationships and keys are read over the others.
    written = [emit for emit in bundle["spec"]["emits"] if emit["exposeId"] != "invoice"]
    others = {**bundle, "spec": {**bundle["spec"], "emits": written}}
    assert _integrity_alike(_load(run, contract), contract, others, found) == (set(), set())

    _set(run, "account", "segment", "other")
    _set(run, "invoice_line", "size", "huge")
    _set(run, "invoice_line", "quantity", 0)
    monkeypatch.setattr(verify_stage, "component_mismatches", lambda *_: ())
    code, found = _verify(common, capsys)
    assert code != 0
    held(found)
    assert _rules_alike(_load(run, contract), contract, bundle, found) == scored


#: For each hidden table of ``library-dependencies``: the date and link lines still scored, the
#: lines listed as not scored, and the hidden table's own lines that are listed with them.
_HIDDEN = {
    "desk": (
        {("branch", "lifetime:opened_on.closed_on"), ("loan", "within:branch.loaned_on")},
        {
            "loan.label_of_desk",
            "member_version.member_desk_label",
            "visit.visit_desk_label",
            "visit.link:desk",
            "visit.sentinel:desk.desk_label",
        },
        set(),
    ),
    "branch": (
        {("visit", "link:desk"), ("visit", "sentinel:desk.desk_label")},
        {
            "loan.within:branch.loaned_on",
            "book.code_of_branch",
            "book.branch.quarter",
            "loan.loan_branch_code",
        },
        {"branch.lifetime:opened_on.closed_on"},
    ),
}


@pytest.mark.parametrize("table", sorted(_HIDDEN))
def test_date_and_link_lines_beside_a_hidden_table_are_counted_alike(
    table: str, tmp_path: Path, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "bundle"
    shutil.copytree(FIXTURES / "library-dependencies", folder)

    def hide(document: Dict[str, Any]) -> None:
        document["extensions"][_NAMESPACE]["emits"][table]["hidden"] = True

    edit_simulation(folder, hide)
    contract = yaml.safe_load((folder / BUNDLES["library-dependencies"]).read_text("utf-8"))
    bundle = yaml.safe_load((folder / "simulation.flux.yml").read_text("utf-8"))
    run, common = _apply(folder, tmp_path / "state", capsys)
    scored, left_out, own = _HIDDEN[table]
    listed = not_scored(contract, bundle)
    assert {f"{expose}.{rule}" for expose, rule in listed} == left_out
    assert {x for x in _compared(contract, bundle) if x[1].startswith(FORMS)} == scored

    def held(found: Dict[str, Any]) -> None:
        """``verify`` prints the scored date and link lines and lists the others."""
        emits = found["rules"]["emits"]
        printed = {(e, x["rule"]) for e, lines in emits.items() for x in lines}
        assert {x for x in printed if x[1].startswith(FORMS)} == scored
        # A date line is listed under ``fact``, every other under ``rule``.
        reasons = {
            x.get("rule") or x["fact"]: x["reason"].partition(";")[0]
            for x in found["rules"]["notScored"]
        }
        assert reasons == dict.fromkeys(left_out | own, f"it reads the hidden table {table}")

    code, found = _verify(common, capsys)
    assert code == 0
    held(found)
    allowed = ALLOWED["library-dependencies"]
    assert _rules_alike(_load(run, contract), contract, bundle, found) == allowed

    if table != "branch":
        _set(run, "branch", "closed_on", "2020-01-01")
    _set(run, "loan", "loaned_on", "2020-01-01")
    _set(run, "visit", "age", 1, lambda row: row["desk_id"] is not None)
    _set(run, "visit", "desk_label", 5, lambda row: row["desk_id"] is None)
    monkeypatch.setattr(verify_stage, "component_mismatches", lambda *_: ())
    code, found = _verify(common, capsys)
    assert code != 0
    held(found)
    violated = _rules_alike(_load(run, contract), contract, bundle, found)
    assert {x for x in violated if x[1].startswith(FORMS)} == scored
