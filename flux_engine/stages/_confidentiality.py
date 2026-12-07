# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""What a plan records of a profile's ``confidentiality`` block, and what a stream reads back.

PROFILE-SPEC section 5c ("What a run says of the block"): a run planned from a profile that holds
the block says, in each file a Parquet or an Arrow IPC sink writes, the class of the file's table,
the tier, what the owner did to its columns and the sensitivity of each. The plan carries that as
one key, :data:`CONFIDENTIALITY_PLAN_KEY`, present only when the pinned profile holds the block, so
every other plan keeps its bytes and its ``planDigest``. A delivery reads the key back from the
recorded plan and never from the profile, so ``replay`` and ``apply --run-id`` need no profile.

The key holds names and classes only: never a factor, an offset, a permutation or a measured value
(nothing of that is in the block either).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Collection, Dict, Iterable, List, Mapping, Optional, Tuple

from flux_stats.confidentiality import Confidentiality
from flux_stats.profile import Profile

if TYPE_CHECKING:
    from flux_engine.stages.pipeline import EmitOutcome

__all__ = [
    "CONFIDENTIALITY_PLAN_KEY",
    "confidentiality_document",
    "report_lines",
    "stream_confidentiality",
    "verify_report",
    "written_columns",
]

CONFIDENTIALITY_PLAN_KEY = "confidentiality"


def written_columns(emits: Iterable["EmitOutcome"]) -> Dict[str, Tuple[str, ...]]:
    """By expose, the columns each emit writes: every emit, drawn by the generator or by the
    scenario, and its compiled columns without the hidden ones, which no stream writes."""
    return {emit.resolved.expose_id: emit.expose.written.column_names for emit in emits}


def _expose_entry(block: Confidentiality, table: str, written: Collection[str]) -> Dict[str, Any]:
    entry: Dict[str, Any] = {"classification": block.table_classification(table)}
    transforms: List[Dict[str, str]] = [
        {"column": item.column, "family": item.family, "kind": item.kind}
        for item in block.transforms
        if item.table == table and item.column in written
    ]
    if transforms:
        entry["transforms"] = sorted(transforms, key=lambda item: item["column"])
    declared = block.tables.get(table)
    if declared is not None and declared.columns:
        kept = {name: label for name, label in declared.columns.items() if name in written}
        if kept:
            entry["sensitivity"] = dict(sorted(kept.items()))
    return entry


def confidentiality_document(
    profile: Profile, written: Mapping[str, Collection[str]]
) -> Optional[Dict[str, Any]]:
    """The plan's value of the key for *profile*, or ``None`` when it holds no block.

    Every table of the profile has an entry: every file states its class. *written* says, by
    expose, the columns the plan writes; an entry keeps the transforms and the sensitivity of
    those columns only, so the plan names no column that no file holds. A table *written* does
    not hold keeps its class and names no column.
    """
    block = profile.confidentiality
    if block is None:
        return None
    return {
        "classification": block.classification,
        "tier": list(block.tier),
        "exposes": {
            name: _expose_entry(block, name, written.get(name, ()))
            for name in sorted(profile.tables)
        },
    }


def stream_confidentiality(
    plan_document: Mapping[str, Any], expose_id: str
) -> Optional[Dict[str, Any]]:
    """What the recorded plan says of one expose's file, or ``None``.

    ``None`` for a plan without the key. An expose the key does not hold (a table the profile does
    not describe) states at least the block's classification and tier, with no transform and no
    sensitivity.
    """
    held = plan_document.get(CONFIDENTIALITY_PLAN_KEY)
    if not isinstance(held, Mapping):
        return None
    entry = (held.get("exposes") or {}).get(expose_id)
    if not isinstance(entry, Mapping):
        entry = {"classification": held["classification"]}
    return {
        "classification": entry["classification"],
        "tier": list(held["tier"]),
        "transforms": list(entry.get("transforms", ())),
        "sensitivity": dict(entry.get("sensitivity", {})),
    }


def verify_report(profile: Profile) -> Optional[Dict[str, Any]]:
    """What ``verify`` reports of the block of the profile it scores against, or ``None``.

    The classification, the tier, the transforms as table, column, kind and family, and the RFC 6901
    pointers of the perturbed statistics. ``None`` when the profile holds no block, so a verify of
    such a profile has no key and no line for it. Names, classes and pointers only.
    """
    block = profile.confidentiality
    if block is None:
        return None
    return {
        "classification": block.classification,
        "tier": list(block.tier),
        "transforms": [
            {"table": item.table, "column": item.column, "kind": item.kind, "family": item.family}
            for item in block.transforms
        ],
        "perturbed": sorted(block.perturbed_at()),
    }


def report_lines(report: Mapping[str, Any]) -> List[str]:
    """The lines a person reads for :func:`verify_report`, under the stage's legs."""
    from flux_engine.seam.coverage import printable

    lines = [f"  confidentiality: {report['classification']}, tier {','.join(report['tier'])}"]
    for item in report["transforms"]:
        lines.append(
            f"    transform {printable(item['table'])}.{printable(item['column'])}: "
            f"{item['kind']}, family {printable(item['family'])}"
        )
    for pointer in report["perturbed"]:
        lines.append(f"    perturbed statistic {printable(pointer)}")
    return lines
