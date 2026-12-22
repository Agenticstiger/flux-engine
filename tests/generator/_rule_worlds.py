# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A small shop's returns, as plans, for the tests of bounds forms and of shares of violations.

``sale`` is the parent (a quantity, a price, a day, a pair of dates and a pair of timestamps) and
``ret`` a return, which names its sale. :func:`world_plans` plans both on kernel 0.2.0, with the
rules and FLUX settings a test gives ``ret``, and :func:`rows_of` makes a table's rows as dicts.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from flux_engine.core import kernel2
from flux_engine.core.seedtree import SeedTreeRoot, derive_root, digest_bytes
from flux_engine.generator.relations import relate_plans, related_columns
from flux_engine.generator.rows import (
    GENERATOR_VERSION,
    GENERATOR_VERSION_2,
    GeneratorPlan,
    build_plan,
    generate_row_slice,
)
from flux_engine.generator.rules import plan_rules
from flux_engine.seam.contract import compile_expose
from flux_engine.seam.keys import compile_keys, mark_key_columns

from .test_relations import _column, _expose, _h, _primary, _rel

SIM_ID = "sim-returns"
SALES, RETURNS = 80, 600

#: What ``sale`` declares: every column a bounds form reads is drawn, and so is its own spread.
SALE_STATISTICS: Dict[str, Any] = {
    "s_sold": {"range": {"min": "100", "max": "400"}},
    "s_qty": {"range": {"min": "2", "max": "9"}},
    "s_price": {"range": {"min": "5", "max": "50"}, "family": "uniform"},
    "s_from": {"range": {"min": "2026-01-01", "max": "2026-03-31"}},
    "s_to": {"range": {"min": "2026-06-01", "max": "2026-09-30"}},
    "s_open": {"range": {"min": "2026-01-01T00:00:00Z", "max": "2026-02-01T00:00:00Z"}},
    "s_close": {"range": {"min": "2026-03-01T00:00:00Z", "max": "2026-04-01T00:00:00Z"}},
}


def returns_contract(
    invariants: Sequence[Mapping[str, Any]] = (),
    *,
    sale_invariants: Sequence[Mapping[str, Any]] = (),
    extra_columns: Sequence[Mapping[str, Any]] = (),
) -> Dict[str, Any]:
    """The sale and its returns; *invariants* are the contract's rules over ``ret``."""
    sale = _expose(
        "sale",
        [
            _column("s_id", "STRING"),
            _column("s_sold", "INT", False),
            _column("s_qty", "INT", False),
            _column("s_price", "DECIMAL(10,2)", False),
            _column("s_from", "DATE", False),
            _column("s_to", "DATE", False),
            _column("s_open", "TIMESTAMP", False),
            _column("s_close", "TIMESTAMP", False),
        ],
        _primary("sale", "s_id"),
    )
    ret = _expose(
        "ret",
        [
            _column("r_id", "STRING"),
            _column("r_sale", "STRING", False),
            _column("r_day", "INT", False),
            _column("r_qty", "INT", False),
            _column("r_ship", "DECIMAL(10,2)", False),
            _column("r_date", "DATE", False),
            _column("r_at", "TIMESTAMP", False),
            _column("r_lo", "INT", False),
            _column("r_hi", "INT", False),
            _column("r_x", "INT", False),
            _column("r_note", "STRING", False),
            *[dict(column) for column in extra_columns],
        ],
        {
            **_primary("ret", "r_id"),
            "relationships": [_rel("sale", "sale", ["r_sale"], ["s_id"])],
        },
    )
    sale["contract"]["invariants"] = [dict(rule) for rule in sale_invariants]
    ret["contract"]["invariants"] = [dict(rule) for rule in invariants]
    return {
        "fluidVersion": "0.7.7",
        "kind": "DataProduct",
        "id": "test.returns",
        "exposes": [sale, ret],
    }


def return_statistics(**declared: Any) -> Dict[str, Any]:
    """What ``ret`` declares for the columns of its own: a test overrides or adds with *declared*."""
    statistics: Dict[str, Any] = {
        "r_lo": {"range": {"min": "10", "max": "20"}},
        "r_hi": {"range": {"min": "60", "max": "70"}},
        "r_x": {"range": {"min": "0", "max": "100"}},
        "r_note": {"levels": {"a": "0.5", "b": "0.5"}},
        "r_day": {"range": {"min": "1", "max": "1000"}},
        "r_qty": {"range": {"min": "1", "max": "20"}},
        "r_ship": {"range": {"min": "0", "max": "99"}, "family": "uniform"},
        "r_date": {"range": {"min": "2025-01-01", "max": "2027-12-31"}},
        "r_at": {"range": {"min": "2025-01-01T00:00:00Z", "max": "2027-12-31T00:00:00Z"}},
    }
    statistics.update(declared)
    return statistics


def world_plans(
    contract: Mapping[str, Any],
    *,
    settings: Optional[Mapping[str, Any]] = None,
    statistics: Optional[Mapping[str, Any]] = None,
    flux_rules: Any = None,
    counter_based: bool = True,
    strict: bool = False,
    returns: int = RETURNS,
    sale_settings: Optional[Mapping[str, Any]] = None,
) -> Dict[str, GeneratorPlan]:
    """Plan ``sale`` and ``ret`` (``ret`` with *settings*, *statistics* and *flux_rules*) and relate them."""
    keys = compile_keys(contract)
    assert keys is not None
    declared = {
        "sale": (SALE_STATISTICS, SALES, sale_settings, None),
        "ret": (
            return_statistics() if statistics is None else statistics,
            returns,
            settings,
            flux_rules,
        ),
    }
    plans: Dict[str, GeneratorPlan] = {}
    for expose in contract["exposes"]:
        expose_id = expose["exposeId"]
        columns, count, expose_settings, expose_rules = declared[expose_id]
        expose_keys = keys.expose(expose_id)
        related = related_columns(expose_keys)
        rules = plan_rules(
            contract_document=contract,
            expose_id=expose_id,
            settings=expose_settings,
            related=related,
            mapping=None,
            has_fidelity=True,
            strict=strict,
            flux_rules=expose_rules,
            keys=expose_keys,
            rows=count,
            null_fractions={
                name: block["nullFraction"]
                for name, block in columns.items()
                if "nullFraction" in block
            },
            counter_based=counter_based,
        )
        plans[expose_id] = build_plan(
            mark_key_columns(compile_expose(expose), expose_keys),
            sim_id=SIM_ID,
            seam_digest=_h(expose_id),
            rows=count,
            fidelity={"columns": columns},
            related=related,
            rules=rules,
            generator_version=GENERATOR_VERSION_2 if counter_based else GENERATOR_VERSION,
        )
    return relate_plans(plans, keys)


def root_for(seed: int = 5) -> SeedTreeRoot:
    return derive_root(
        digest_bytes("sha256:" + "b" * 64), seed, seed_tree_version=kernel2.SEED_TREE_VERSION
    )


def rows_of(
    plan: GeneratorPlan,
    start: int = 0,
    stop: Optional[int] = None,
    *,
    root: Optional[SeedTreeRoot] = None,
    tally: Any = None,
) -> List[Dict[str, Any]]:
    """Rows ``start`` to ``stop - 1`` of *plan* as dicts."""
    names = [column_plan.column.name for column_plan in plan.columns]
    made = generate_row_slice(
        plan, start, plan.rows if stop is None else stop, root=root or root_for(), tally=tally
    )
    return [dict(zip(names, row, strict=True)) for row in made]


def tables_of(plans: Mapping[str, GeneratorPlan], seed: int = 5) -> Dict[str, List[Dict[str, Any]]]:
    root = root_for(seed)
    return {expose_id: rows_of(plan, root=root) for expose_id, plan in plans.items()}


def parents_of(tables: Mapping[str, List[Dict[str, Any]]]) -> Dict[str, Dict[str, Any]]:
    return {row["s_id"]: row for row in tables["sale"]}


__all__: Tuple[str, ...] = (
    "RETURNS",
    "SALES",
    "SALE_STATISTICS",
    "parents_of",
    "return_statistics",
    "returns_contract",
    "root_for",
    "rows_of",
    "tables_of",
    "world_plans",
)
