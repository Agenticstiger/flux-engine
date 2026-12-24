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

from flux_stats.confidentiality import KIND_DOMAIN, Confidentiality
from flux_stats.profile import Profile

if TYPE_CHECKING:
    from flux_engine.stages.pipeline import EmitOutcome

__all__ = [
    "CONFIDENTIALITY_PLAN_KEY",
    "confidentiality_document",
    "report_lines",
    "scorecard_confidentiality",
    "stream_confidentiality",
    "tier_lines",
    "tier_report",
    "verify_report",
    "written_columns",
]

CONFIDENTIALITY_PLAN_KEY = "confidentiality"

#: The bands of how far a released figure lies from the measured one, the narrowest first.
_BANDS = ("under2", "2to5", "5andOver")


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


def _widest_band(block: Confidentiality, table: str, column: str) -> Dict[str, str]:
    """``distortion``: the widest band of the statistics in the column's own list, or nothing when none has one.

    Only a column with a ``scale`` transform has bands, and a perturbed statistic of it has none.
    """
    table, column = (name.replace("~", "~0").replace("/", "~1") for name in (table, column))
    own = f"/tables/{table}/columns/{column}/"
    bands = [
        item.distortion
        for item in block.sensitive_statistics
        if item.distortion is not None and item.at.startswith(own)
    ]
    return {"distortion": max(bands, key=_BANDS.index)} if bands else {}


def verify_report(profile: Profile) -> Optional[Dict[str, Any]]:
    """What ``verify`` reports of the block of the profile it scores against, or ``None``.

    The classification, the tier, the transforms as table, column, kind and family, with the widest
    distortion band of a scaled column's statistics, and the RFC 6901 pointers of the perturbed
    statistics. ``None`` when the profile holds no block, so a verify of such a profile has no key
    and no line for it. Names, classes, bands and pointers only.
    """
    block = profile.confidentiality
    if block is None:
        return None
    return {
        "classification": block.classification,
        "tier": list(block.tier),
        "transforms": [
            {
                "table": item.table,
                "column": item.column,
                "kind": item.kind,
                "family": item.family,
                **_widest_band(block, item.table, item.column),
            }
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
            + (f", distortion {item['distortion']}" if "distortion" in item else "")
        )
    for pointer in report["perturbed"]:
        lines.append(f"    perturbed statistic {printable(pointer)}")
    return lines


def scorecard_confidentiality(
    plan_document: Mapping[str, Any], profile: Profile, exposes: Collection[str]
) -> Optional[Dict[str, Any]]:
    """The scorecard's ``confidentiality`` member (SCORECARD-SPEC.md section 1), or ``None``.

    The tier and, for each scaled column with a band, its table, its name and the widest band of its
    statistics. The columns are those the plan's record names, in the tables *exposes* the run wrote,
    so a column no file holds is named nowhere and counted nowhere. ``None`` for a tier of ``full``, a
    profile without the block, and a plan recorded without the key.
    """
    held, block = plan_document.get(CONFIDENTIALITY_PLAN_KEY), profile.confidentiality
    if not isinstance(held, Mapping) or block is None or block.tier == ("full",):
        return None
    recorded = held.get("exposes") or {}
    bands = [
        {"exposeId": expose_id, "column": item["column"], "band": band["distortion"]}
        for expose_id in sorted(set(exposes) & set(recorded))
        for item in recorded[expose_id].get("transforms", ())
        if (band := _widest_band(block, expose_id, item["column"]))
    ]
    return {"tier": list(block.tier), **({"distortion": bands} if bands else {})}


def tier_report(profile: Profile) -> Optional[Dict[str, Any]]:
    """:func:`verify_report` with the limits a coarse release kept, when the tier is not ``full``; else ``None``."""
    report = verify_report(profile)
    block = profile.confidentiality
    if report is None or block is None or report["tier"] == ["full"]:
        return None
    if block.coarsening is not None:
        report["coarsening"] = {
            "maxBins": block.coarsening.max_bins,
            "maxLevels": block.coarsening.max_levels,
            "shareStep": f"{block.coarsening.share_step:f}",
        }
    return report


def tier_lines(report: Optional[Dict[str, Any]]) -> List[str]:
    """One line naming the profile's tier and what its release did to the numbers; none for ``full``.

    ``init``, ``plan`` and ``run`` print it, in these words, for the report of :func:`tier_report`.
    """
    if report is None:
        return []
    parts: List[str] = []
    limits = report.get("coarsening")
    if limits is not None:
        parts.append(
            f"sensitive columns held to {limits['maxBins']} bins and {limits['maxLevels']} "
            f"levels, shares in steps of {limits['shareStep']}"
        )
    kinds = {item["kind"] for item in report["transforms"]}
    if kinds:
        moved = len(report["transforms"])
        parts.append(
            f"{moved} column{'s' if moved != 1 else ''} transformed by "
            f"{', '.join(kind for kind in KIND_DOMAIN if kind in kinds)}"
        )
    if report["perturbed"]:
        noisy = len(report["perturbed"])
        parts.append(f"{noisy} statistic{'s' if noisy != 1 else ''} perturbed")
    named = ", ".join(report["tier"])
    return [f"profile tier: {named} ({'; '.join(parts)})" if parts else f"profile tier: {named}"]
