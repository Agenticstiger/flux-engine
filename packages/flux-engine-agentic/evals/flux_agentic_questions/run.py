# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Ask whether a model finds the verified answer with the contract alone, and write a report.

    python -m flux_agentic_questions.run --bundle DIR --statements FILE \
        --endpoint http://127.0.0.1:11434 --model NAME --out report.json

Three steps for each statement. **Allowed**: the verified query passes the engine's check of
consumer SQL. **Right**: it gives the true answer on data the engine made, where the engine knows
one. **Found**: a model that gets only the contract and the question writes a query with the same
rows. A statement that fails a step goes no further.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from inspect_ai import eval as run_eval

from flux_agentic_questions import data, harness, inputs, query
from flux_engine.seam.coverage import printable
from flux_engine_agentic.endpoint import parse_endpoint

__all__ = ["VARIANTS", "evaluate", "main", "render"]

#: The contract as it is, and the control: the same contract without any description.
VARIANTS = ("contract", "bare")


def _verify(
    statements: Sequence[inputs.Statement],
    contract: inputs.Contract,
    schema: Any,
    database: query.Database,
    facts: data.RunFacts,
) -> tuple:
    """Steps 1 and 2. Returns a row per statement and the rows each verified query gave."""
    rows: Dict[str, Dict[str, Any]] = {}
    expected: Dict[str, harness.Expected] = {}
    for item in statements:
        row: Dict[str, Any] = {
            "id": item.id,
            "question": item.question,
            "factLeftOut": item.fact_left_out,
            "allowed": False,
            "right": "not reached",
            "reason": "",
        }
        rows[item.id] = row
        try:
            checked = query.allowed(item.sql, schema)
            row["allowed"] = True
            result = database.run(checked.text)
        except query.QueryError as error:
            row["reason"] = str(error)
            continue
        if all(value is None for line in result for value in line):
            row["right"] = "empty"
            row["reason"] = "the verified query returns nothing, which any empty answer would match"
            continue
        ordered = query.is_ordered(checked)
        truth = data.known_truth(checked, contract.document, schema, facts)
        if truth is None:
            row["right"] = "not known"
        elif query.same_rows([(truth,)], result, ordered):
            row["right"] = "right"
        else:
            row["right"] = "wrong"
            row["reason"] = f"the engine knows the answer is {truth}"
            continue
        expected[item.id] = harness.Expected(result, ordered)
    return rows, expected


def _listed(schema: Any, names: Sequence[tuple]) -> str:
    """The names a query may use, as the prompt lists them."""
    return "; ".join(
        " or ".join([e.expose_id, *(name for name, expose in names if expose == e.expose_id)])
        for e in schema.exposes
    )


def _summary(answers: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    return {
        "found": sum(1 for answer in answers if answer["found"]),
        "asked": len(answers),
        "failedCalls": sum(1 for answer in answers if answer["outcome"] == "no answer"),
        "unreadable": sum(1 for answer in answers if answer["outcome"] == "unreadable"),
        "refused": sum(1 for answer in answers if answer["outcome"] == "refused"),
        "byBindingName": sum(1 for answer in answers if answer["byBindingName"]),
        "foundByBindingName": sum(
            1 for answer in answers if answer["byBindingName"] and answer["found"]
        ),
        "repeatsDiffer": len({answer["outcome"] for answer in answers}) > 1,
        "answers": list(answers),
    }


def _answered(summaries: Sequence[Mapping[str, Any]]) -> bool:
    """Whether the model wrote at least one query that could be read."""
    return any(s["failedCalls"] + s["unreadable"] < s["asked"] for s in summaries)


def _controls(rows: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """Whether the two controls behaved. ``None`` says a control tells nothing: it was not run, a
    call got no answer, no answer of it could be read, or the model found nothing even with the
    descriptions. The bare control behaves when at least one question's worth of answers is lost."""
    asked = [row for row in rows if "contract" in row]
    plain = [row for row in asked if not row["factLeftOut"]]
    left_out = [row for row in asked if row["factLeftOut"]]
    with_text = sum(row["contract"]["found"] for row in plain)
    without = sum(row["bare"]["found"] for row in plain)
    failed = sum(row[variant]["failedCalls"] for row in asked for variant in VARIANTS)
    tells = not failed and with_text > 0
    return {
        "failedCalls": failed,
        "bareContract": {
            "foundWithDescriptions": with_text,
            "foundWithout": without,
            "behaves": (
                without <= with_text - plain[0]["contract"]["asked"]
                if tells and _answered([row["bare"] for row in plain])
                else None
            ),
        },
        "factLeftOut": {
            "found": {row["id"]: row["contract"]["found"] for row in left_out},
            "behaves": (
                all(row["contract"]["found"] == 0 for row in left_out)
                if tells and left_out and _answered([row["contract"] for row in left_out])
                else None
            ),
        },
    }


def evaluate(
    bundle: Path,
    statements_path: Path,
    endpoint: str,
    model: str,
    *,
    repeats: int = 3,
    temperature: float = 0.7,
    deadline: float = 300.0,
    log_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """The report. The data and Inspect's log go to a temporary directory unless *log_dir* is given."""
    if not 1 <= repeats <= 20 or not 0 <= temperature <= 2:
        raise ValueError("repeats are 1 to 20 and the temperature 0 to 2")
    parse_endpoint(endpoint)  # refused here, before any data is made
    contract = inputs.load_contract(bundle)
    statements = inputs.load_statements(statements_path)
    schema = query.schema_of(contract.document)
    names = inputs.binding_names(contract.document)
    texts = {
        "contract": inputs.contract_text(contract.document),
        "bare": inputs.contract_text(inputs.without_descriptions(contract.document)),
    }
    with tempfile.TemporaryDirectory(prefix="flux-questions-") as work:
        facts = data.make_data(bundle, Path(work))
        database = query.Database.from_emits(schema, facts.emits)
        rows, expected = _verify(statements, contract, schema, database, facts)
        samples: Dict[str, Dict[str, Any]] = {}
        requests = {}
        for item in statements:
            if item.id not in expected:
                continue
            for variant in VARIANTS:
                for seed in range(1, repeats + 1):
                    key = f"{variant}/{item.id}/{seed}"
                    samples[key] = {"statement": item.id, "variant": variant, "seed": seed}
                    requests[key] = harness.build_request(
                        model,
                        texts[variant],
                        _listed(schema, names),
                        item.question,
                        seed,
                        temperature,
                    )
        if samples:
            task = harness.build_task(
                samples, requests, expected, schema, database, names, endpoint, deadline
            )
            log = run_eval(
                task,
                model="mockllm/model",
                log_dir=str(log_dir or Path(work) / "logs"),
                max_samples=1,
                display="none",
            )[0]
            if log.status != "success" or len(log.samples or []) != len(samples):
                raise RuntimeError(f"Inspect did not finish every call: {log.status}")
            answers: Dict[tuple, List[Dict[str, Any]]] = {}
            for sample in sorted(log.samples, key=lambda s: s.metadata["seed"]):
                meta = sample.metadata
                verdict = {"seed": meta["seed"], **next(iter(sample.scores.values())).metadata}
                answers.setdefault((meta["statement"], meta["variant"]), []).append(verdict)
            for (statement, variant), found in answers.items():
                rows[statement][variant] = _summary(found)
    ordered = [rows[item.id] for item in statements]
    for row in ordered:
        row["reached"] = _reached(row)
    return {
        "model": model,
        "repeats": repeats,
        "temperature": temperature,
        "rows": {name: facts.rows[name] for name in sorted(facts.rows)},
        "runDigest": facts.run_digest,
        "statements": ordered,
        "controls": _controls(ordered),
    }


def _reached(row: Mapping[str, Any]) -> str:
    """``refused`` or ``wrong`` where steps 1 and 2 stop, else ``found`` when every repeat found it."""
    if not row["allowed"]:
        return "refused"
    if row["right"] == "wrong":
        return "wrong"
    if "contract" not in row:
        return "did not run" if row["right"] == "not reached" else "not asked"
    asked = row["contract"]
    return "found" if asked["found"] == asked["asked"] else "not found"


def render(report: Mapping[str, Any]) -> str:
    """The short text of a report."""
    lines = [
        f"model {printable(report['model'])}, {report['repeats']} repeats, "
        f"temperature {report['temperature']:g}",
        f"{'statement':<22} {'reached':<11} {'right':<11} {'found':<7} {'bare':<7} differ",
    ]
    for row in report["statements"]:
        found = differ = bare = "-"
        if "contract" in row:
            found = f"{row['contract']['found']}/{row['contract']['asked']}"
            bare = f"{row['bare']['found']}/{row['bare']['asked']}"
            differ = "yes" if row["contract"]["repeatsDiffer"] else "no"
        name = row["id"] + (" *" if row["factLeftOut"] else "")
        lines.append(
            f"{name:<22} {row['reached']:<11} {row['right']:<11} {found:<7} {bare:<7} {differ}"
        )
        if "contract" in row:
            counts = {k: row["contract"][k] + row["bare"][k] for k in ("refused", "unreadable")}
            if any(counts.values()):
                lines.append(
                    f"    answers: {counts['refused']} refused, {counts['unreadable']} unreadable"
                )
        if "contract" in row:
            by_name, found_by_name = (
                row["contract"][key] + row["bare"][key]
                for key in ("byBindingName", "foundByBindingName")
            )
            if by_name:
                lines.append(f"    {by_name} by binding name ({found_by_name} found)")
        if row["reason"]:
            lines.append(f"    {printable(row['reason'])}")
    controls = report["controls"]
    words = {True: "behaves", False: "DOES NOT BEHAVE", None: "tells nothing"}
    bare_control = controls["bareContract"]
    if controls["failedCalls"]:
        lines.append(f"{controls['failedCalls']} calls got no answer from the model server")
    lines.append(
        f"control, contract without descriptions: {bare_control['foundWithout']} found, "
        f"{bare_control['foundWithDescriptions']} with them: {words[bare_control['behaves']]}"
    )
    lines.append(f"control, fact left out (*): {words[controls['factLeftOut']['behaves']]}")
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m flux_agentic_questions.run")
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--statements", type=Path, required=True)
    parser.add_argument("--endpoint", required=True, help="http://127.0.0.1:PORT")
    parser.add_argument("--model", required=True)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--temperature", type=float, default=0.7)
    parser.add_argument("--deadline", type=float, default=300.0)
    parser.add_argument("--log-dir", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    options = parser.parse_args(argv)
    report = evaluate(
        options.bundle,
        options.statements,
        options.endpoint,
        options.model,
        repeats=options.repeats,
        temperature=options.temperature,
        deadline=options.deadline,
        log_dir=options.log_dir,
    )
    options.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(render(report))
    return 1 if report["controls"]["failedCalls"] else 0


if __name__ == "__main__":
    sys.exit(main())
