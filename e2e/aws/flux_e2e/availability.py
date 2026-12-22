# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Whether the owner's joined-row tables are published, by the size of the data and its NULLs.

The check that decides whether a child's joined-row tables leave the owner
(``flux_stats.relationship_tables.check_relationships``) withholds every table when one
class of rows is small, or empty for no reason the declarations give. So whether the tables are
published depends on how many returns there are and on how many NULLs sit in the columns the
tables read. This module measures that, on the owner's side and without AWS:

1. DuckDB's tpcds extension generates the source at a scale factor;
2. for each slice size ``N`` and each NULL share, ``N`` returns are taken by a seeded hash,
   with the sales of their tickets, and the share of the cells of the columns the tables read
   is made NULL, by the same hash;
3. the owner's step (:func:`flux_e2e.joined_rows.decide`) judges the slice with every link
   rule written, and says whether the tables are published and, if not, the check's reason.

The same slices can be judged by a second ``relationship_tables.py`` (``check_module``), to see
what a change of the check does to them. A module from before ``keys``, ``parent_domains`` or
``without_noise`` is called without them, and its tables are built without the fields it lacks;
a module that still cannot be called is reported as such, never skipped.

The result is one JSON document and one markdown table, written where the caller says. It
holds sizes, shares and the check's words, which name a set and never a count.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
from pathlib import Path
from types import ModuleType
from typing import Any, Dict, List, Mapping, Optional, Sequence

from flux_e2e import joined_rows, link_rules, owner
from flux_e2e.rules import ROUND_BASE, _quoted

#: The returns in each slice, and the share of NULLs in the columns the tables read.
SIZES = (1500, 30000)
NULL_SHARES = (0.0, 0.04)
#: The disclosure rule of ``fluid profile``'s default (ACRO), as the owner applies it.
DISCLOSURE = joined_rows.Disclosure("acro-default", owner.MINIMUM_CELL, ROUND_BASE, True)
_MODULE_NAME = "flux_e2e_check_module"


def load_check_module(path: Path) -> ModuleType:
    """Load a ``relationship_tables.py`` by its path, under a name of its own."""
    joined_rows.checkout_flux_stats()
    spec = importlib.util.spec_from_file_location(_MODULE_NAME, path)
    if spec is None or spec.loader is None:
        raise ValueError(f"{path} is not a Python module")
    module = importlib.util.module_from_spec(spec)
    sys.modules[_MODULE_NAME] = module  # dataclasses look their module up by name
    try:
        spec.loader.exec_module(module)
    except BaseException:
        del sys.modules[_MODULE_NAME]
        raise
    if not hasattr(module, "check_relationships"):
        raise ValueError(f"{path} defines no check_relationships")
    return module


def _nulled() -> Dict[str, List[str]]:
    """The non-key columns the tables read, by table: the ones NULLs are injected into."""
    specs = joined_rows.table_specs(rule.id for rule in link_rules.LINK_RULES)
    keys = set(link_rules._links_of(joined_rows.CHILD)[joined_rows.RELATIONSHIP].columns)
    keys |= set(link_rules._links_of(joined_rows.CHILD)[joined_rows.RELATIONSHIP].target_columns)
    found: Dict[str, List[str]] = {joined_rows.CHILD: [], joined_rows.PARENT: []}
    for spec in specs:
        for kind, name in spec.reads:
            table = joined_rows.CHILD if kind == "child" else joined_rows.PARENT
            if name not in keys and name not in found[table]:
                found[table].append(name)
    return found


def _replaced(table: str, columns: Sequence[str], share: float, seed: int) -> str:
    """``* REPLACE (...)``: each cell of *columns* NULL with probability *share*, by a hash."""
    if not share:
        return "*"
    keys = link_rules._links_of(joined_rows.CHILD)[joined_rows.RELATIONSHIP]
    key_columns = keys.columns if table == joined_rows.CHILD else keys.target_columns
    row = ", ".join(_quoted(name) for name in key_columns)
    threshold = round(share * 1_000_000)
    parts = [
        f"CASE WHEN hash({row}, '{name}:{seed}') % 1000000 < {threshold} THEN NULL "
        f"ELSE {_quoted(name)} END AS {_quoted(name)}"
        for name in columns
    ]
    return "* REPLACE (" + ", ".join(parts) + ")"


def slice_tables(
    con: Any, size: int, share: float, seed: int, clean: bool = False
) -> Dict[str, int]:
    """Make ``store_returns`` and ``store_sales`` of one slice in *con*, from its ``src`` source.

    The slice is *size* returns picked by a seeded hash of their keys, and the sales of their
    tickets. With *clean*, only returns that join their sale and hold no NULL in a column the
    tables read, on either side, are picked, so the NULLs a slice holds are the injected ones.
    Returns the rows each table holds.
    """
    keys = link_rules._links_of(joined_rows.CHILD)[joined_rows.RELATIONSHIP]
    nulled = _nulled()
    row = ", ".join(_quoted(name) for name in keys.columns)
    if clean:
        on = " AND ".join(
            f"r.{_quoted(a)} = s.{_quoted(b)}"
            for a, b in zip(keys.columns, keys.target_columns, strict=True)
        )
        known = " AND ".join(
            [f"r.{_quoted(name)} IS NOT NULL" for name in nulled[joined_rows.CHILD]]
            + [f"s.{_quoted(name)} IS NOT NULL" for name in nulled[joined_rows.PARENT]]
        )
        picked = ", ".join(f"r.{_quoted(name)}" for name in keys.columns)
        con.execute(
            f"CREATE OR REPLACE TEMP TABLE picked AS SELECT {picked} FROM src.store_returns r "
            f"JOIN src.store_sales s ON {on} WHERE {known or 'TRUE'} "
            f"ORDER BY hash({picked}, 'slice:{seed}') LIMIT {int(size)}"
        )
    else:
        con.execute(
            f"CREATE OR REPLACE TEMP TABLE picked AS SELECT {row} FROM src.store_returns "
            f"ORDER BY hash({row}, 'slice:{seed}') LIMIT {int(size)}"
        )
    child_select = _replaced(joined_rows.CHILD, nulled[joined_rows.CHILD], share, seed)
    parent_select = _replaced(joined_rows.PARENT, nulled[joined_rows.PARENT], share, seed)
    con.execute("DROP TABLE IF EXISTS store_returns; DROP TABLE IF EXISTS store_sales")
    con.execute(
        f"CREATE TABLE store_returns AS SELECT {child_select} FROM src.store_returns "
        f"WHERE ({row}) IN (SELECT ({row}) FROM picked)"
    )
    con.execute(
        f"CREATE TABLE store_sales AS SELECT {parent_select} FROM src.store_sales "
        f"WHERE ss_ticket_number IN (SELECT sr_ticket_number FROM src.store_returns "
        f"WHERE ({row}) IN (SELECT ({row}) FROM picked))"
    )
    return {
        table: int(con.execute(f"SELECT count(*) FROM {table}").fetchone()[0])
        for table in (joined_rows.CHILD, joined_rows.PARENT)
    }


def _judge(
    con: Any,
    schemas: Mapping[str, Sequence[Mapping[str, Any]]],
    module: Optional[ModuleType],
    disclosure: "joined_rows.Disclosure" = DISCLOSURE,
) -> Dict[str, Any]:
    written = [rule.id for rule in link_rules.LINK_RULES]
    try:
        # Whether the tables are published once the owner chose to release them as exact counts.
        outcome = joined_rows.decide(
            con, schemas, written, disclosure, module=module, without_noise=True
        )
    except (ValueError, TypeError, AttributeError, KeyError) as failure:
        return {"published": None, "reason": f"the check refused the call: {failure}"}
    return {"published": outcome.published, "reason": outcome.reason}


def measure(
    scale_factor: float,
    sizes: Sequence[int] = SIZES,
    null_shares: Sequence[float] = NULL_SHARES,
    *,
    seed: int = 7,
    check_module: Optional[Path] = None,
    source: Optional[Path] = None,
    clean: bool = False,
    zeros_disclosive: bool = True,
) -> Dict[str, Any]:
    """Judge a slice for each size and each NULL share, with the current check and optionally another.

    *source* is a DuckDB file that already holds the source's tables; without one, dsdgen
    generates them at *scale_factor* in a temporary directory that is removed afterwards.
    """
    import duckdb

    disclosure = joined_rows.Disclosure(
        DISCLOSURE.name, DISCLOSURE.minimum_cell, DISCLOSURE.rounding_base, zeros_disclosive
    )
    older = load_check_module(check_module) if check_module is not None else None
    with tempfile.TemporaryDirectory(prefix="flux-e2e-availability-") as scratch:
        database = source
        if database is None:
            database = Path(scratch) / "source.duckdb"
            owner.generate_source(database, scale_factor)
        with duckdb.connect(str(database), read_only=True) as source_con:
            schemas = {
                table: owner._schema(source_con, table)[0]
                for table in (joined_rows.CHILD, joined_rows.PARENT)
            }
            (returns,) = source_con.execute("SELECT count(*) FROM store_returns").fetchone()
        slices: List[Dict[str, Any]] = []
        with duckdb.connect() as con:
            con.execute(f"ATTACH '{database}' AS src (READ_ONLY)")
            for share in null_shares:
                for size in sizes:
                    held = slice_tables(con, size, share, seed, clean)
                    entry: Dict[str, Any] = {
                        "returns": int(size),
                        "returnsHeld": held[joined_rows.CHILD],
                        "salesHeld": held[joined_rows.PARENT],
                        "nullShare": share,
                        "current": _judge(con, schemas, None, disclosure),
                    }
                    if older is not None:
                        entry["checkModule"] = _judge(con, schemas, older, disclosure)
                    slices.append(entry)
    return {
        "scaleFactor": scale_factor,
        "sourceReturns": int(returns),
        "seed": seed,
        "disclosure": {
            "rule": disclosure.name,
            "minimumCell": disclosure.minimum_cell,
            "roundingBase": disclosure.rounding_base,
            "zerosDisclosive": disclosure.zeros_disclosive,
        },
        "rules": [rule.id for rule in link_rules.LINK_RULES],
        "nulled": _nulled(),
        "checkModule": str(check_module) if check_module is not None else None,
        "cleanSource": clean,
        "slices": slices,
    }


def _verdict(entry: Mapping[str, Any]) -> str:
    if entry["published"]:
        return "published"
    return f"withheld: {entry['reason']}" if entry["published"] is False else entry["reason"]


def markdown(result: Mapping[str, Any]) -> str:
    """The result as a markdown table, one row per slice."""
    older = result["checkModule"] is not None
    lines = [
        "# Availability of the joined-row tables",
        "",
        f"Scale factor {result['scaleFactor']}, seed {result['seed']}. The tables read "
        f"{', '.join(result['nulled'][joined_rows.CHILD])} of the returns and "
        f"{', '.join(result['nulled'][joined_rows.PARENT])} of the sales; the NULL share is "
        "the share of those cells made NULL.",
        "",
    ]
    if older:
        lines += [f"Second check: `{result['checkModule']}`.", ""]
    header = ["returns", "NULL share", "current check"] + (["second check"] if older else [])
    lines += [
        "| " + " | ".join(header) + " |",
        "|" + "|".join(" --- " for _ in header) + "|",
    ]
    for entry in result["slices"]:
        cells = [str(entry["returns"]), str(entry["nullShare"]), _verdict(entry["current"])]
        if older:
            cells.append(_verdict(entry["checkModule"]))
        lines.append("| " + " | ".join(cell.replace("|", "\\|") for cell in cells) + " |")
    return "\n".join(lines) + "\n"


def write(result: Mapping[str, Any], out: Path) -> List[Path]:
    """Write ``availability.json`` and ``availability.md`` into the directory *out*."""
    out.mkdir(parents=True, exist_ok=True)
    paths = [out / "availability.json", out / "availability.md"]
    paths[0].write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    paths[1].write_text(markdown(result), encoding="utf-8")
    for path in paths:
        path.chmod(0o600)
    return paths


__all__ = [
    "DISCLOSURE",
    "NULL_SHARES",
    "SIZES",
    "load_check_module",
    "markdown",
    "measure",
    "write",
]
