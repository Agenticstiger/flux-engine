# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Data the engine makes from a bundle, and the facts the engine knows about it."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional

from sqlglot import exp

from flux_engine.consumers.check import CheckedQuery
from flux_engine.consumers.schema import BundleSchema

__all__ = ["RunFacts", "known_truth", "make_data"]

RUN_SECONDS = 600


@dataclass(frozen=True)
class RunFacts:
    """What the run's receipt says: the rows of each output, and where their files are."""

    rows: Mapping[str, int]
    emits: Path
    run_digest: str


def make_data(bundle: Path, work: Path) -> RunFacts:
    """``fluxsim run`` of *bundle* in *work*, which must be a directory of its own."""
    environment = {**os.environ, "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1"}
    done = subprocess.run(
        [sys.executable, "-m", "flux_engine.cli", "run", str(bundle.resolve()), "--json"],
        cwd=work,
        env=environment,
        capture_output=True,
        text=True,
        timeout=RUN_SECONDS,
        check=False,
    )
    try:
        document = json.loads(done.stdout)
        applied = document["artifacts"]["apply"]
        receipt = applied["receipt"]
        rows = {name: int(emit["rows"]) for name, emit in receipt["emits"].items()}
        run_dir = work / applied["run_dir"]
        return RunFacts(rows, run_dir / "emits", receipt["runDigest"])
    except (ValueError, KeyError, TypeError):
        reason = (done.stdout or done.stderr).strip()[-600:]
        raise RuntimeError(
            f"the engine did not make the data (exit {done.returncode}): {reason}"
        ) from None


_PLAIN_COUNT = ("expressions", "from_", "joins")


def _count_of(tree: exp.Expr) -> Optional[exp.Count]:
    """The count of a SELECT that is one count over its tables and nothing else."""
    if not isinstance(tree, exp.Select) or len(tree.expressions) != 1:
        return None
    if any(value for key, value in tree.args.items() if key not in _PLAIN_COUNT):
        return None
    node = tree.expressions[0].unalias()
    return node if isinstance(node, exp.Count) else None


def _key_columns(schema: BundleSchema, expose_id: str) -> set:
    expose = schema.expose(expose_id)
    return {key[0] for key in expose.unique if len(key) == 1} if expose else set()


def _is_inner_reference(
    document: Mapping[str, Any], schema: BundleSchema, child: str, parent: str, pair: set
) -> bool:
    """Whether *child* declares a required reference to *parent* on the columns of *pair*."""
    for expose in document["exposes"]:
        if expose["exposeId"] != child:
            continue
        required = {c["name"] for c in expose["contract"]["schema"] if c.get("required")}
        for link in (expose.get("semantics") or {}).get("relationships") or []:
            sources, targets = link.get("fromColumns"), link.get("toColumns")
            if (
                link.get("to") == parent
                and link.get("cardinality") == "many_to_one"
                and len(sources or []) == 1
                and len(targets or []) == 1
                and sources[0] in required
                and targets[0] in _key_columns(schema, parent)
                and pair == {(child, sources[0]), (parent, targets[0])}
            ):
                return True
    return False


def known_truth(
    checked: CheckedQuery,
    document: Mapping[str, Any],
    schema: BundleSchema,
    facts: RunFacts,
) -> Optional[int]:
    """The one number the engine knows to be the answer, or ``None`` when it knows none.

    It knows three: the rows of an output (the run's receipt), the distinct values of a declared
    key (the engine never repeats one), and the rows of a join along a required many-to-one
    reference (every row of the child finds its one parent). Anything else is not known, also a
    query that only looks like one of these.
    """
    tree = checked.tree
    count = _count_of(tree)
    if count is None or tree.args.get("from_") is None:
        return None
    source = tree.args["from_"].this
    joins = tree.args.get("joins") or []
    if not isinstance(source, exp.Table) or source.name not in facts.rows:
        return None
    counted = count.this
    if not joins:
        if isinstance(counted, exp.Star):
            return facts.rows[source.name]
        if isinstance(counted, exp.Distinct) and len(counted.expressions) == 1:
            column = counted.expressions[0]
            if isinstance(column, exp.Column) and column.name in _key_columns(schema, source.name):
                return facts.rows[source.name]
        return None
    if len(joins) != 1 or not isinstance(counted, exp.Star):
        return None
    join = joins[0]
    other, on = join.this, join.args.get("on")
    if not isinstance(other, exp.Table) or join.side or not isinstance(on, exp.EQ):
        return None
    names = {source.alias_or_name: source.name, other.alias_or_name: other.name}
    sides = (on.this, on.expression)
    if len(names) != 2 or not all(isinstance(s, exp.Column) and s.table in names for s in sides):
        return None
    pair = {(names[s.table], s.name) for s in sides}
    for child, parent in ((source.name, other.name), (other.name, source.name)):
        if child != parent and _is_inner_reference(document, schema, child, parent, pair):
            return facts.rows[child]
    return None
