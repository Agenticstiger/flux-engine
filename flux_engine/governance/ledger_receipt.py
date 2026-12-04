# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A run's privacy receipt: its ledgers, written out so a reader can recompute them (ADR 0041).

The receipt is ``privacy-receipt.json`` in the run directory, and ``plan.json`` names its digest
(``privacyReceipt``), so the plan digest, the run digest and every artefact bound to them bind it
too. It holds the run's budget and, per set of records, the ledger in the form a privacy statement
carries (PRIVACY-STATEMENT-SPEC.md section 3.4): the unit, each release's event in dp-accounting's
vocabulary, what it covers, and the full-cover total as an epsilon at the ledger's delta. A reader
recomputes the total with :func:`flux_engine.governance.ledger.compose`; nothing in the receipt
depends on the records beyond what the releases already publish.

The ledger's events keep Google dp-accounting's class and field names (Apache-2.0); the receipt's
ledger is the block an in-toto Statement's privacy predicate carries unchanged.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from typing import Any, Dict, List, Mapping, Optional, Sequence

from flux_engine.core.digest import digest_of_document
from flux_engine.governance import ledger as L
from flux_engine.governance.ledger_ceiling import (
    LIFETIME_RHO,
    Ceiling,
    shown,
    spent_rho,
    statement_entries,
)

__all__ = [
    "RECEIPT_FORMAT",
    "RECEIPT_KEY",
    "event_document",
    "ledger_document",
    "mechanisms_of",
    "receipt_digest",
    "receipt_document",
]

#: The receipt's own format version.
RECEIPT_FORMAT = "1-0-0"
#: ``plan.json``'s key for the receipt's digest: present only when the run has a ledger.
RECEIPT_KEY = "privacyReceipt"
#: The program that composes the ledger, named by the arithmetic's version, not the engine's.
ACCOUNTANT = {"name": "flux_engine.governance.ledger", "version": L.LEDGER_VERSION}

_MECHANISMS = {
    L.GaussianDpEvent: "gaussian",
    L.DiscreteGaussianDpEvent: "discreteGaussian",
    L.LaplaceDpEvent: "laplace",
}


def _number(value: Decimal) -> str:
    """A decimal string with no exponent, the form the ledger's reader reads back to *value*."""
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def event_document(event: L.Event) -> Dict[str, Any]:
    """*event* as ``{"class_name": ..., <fields>}``: :func:`ledger.parse_event` reads it back."""
    name = type(event).__name__
    if isinstance(event, L.ZCDpEvent):
        return {"class_name": name, "rho": _number(event.rho)}
    if isinstance(event, (L.GaussianDpEvent, L.LaplaceDpEvent)):
        return {"class_name": name, "noise_multiplier": _number(event.noise_multiplier)}
    if isinstance(event, L.DiscreteGaussianDpEvent):
        return {
            "class_name": name,
            "sigma": _number(event.sigma),
            "sensitivity": _number(event.sensitivity),
        }
    if isinstance(event, L.EpsilonDeltaDpEvent):
        return {
            "class_name": name,
            "epsilon": _number(event.epsilon),
            "delta": _number(event.delta),
        }
    if isinstance(event, L.PoissonSampledDpEvent):
        return {
            "class_name": name,
            "sampling_probability": _number(event.sampling_probability),
            "event": event_document(event.event),
        }
    if isinstance(event, L.SelfComposedDpEvent):
        return {"class_name": name, "event": event_document(event.event), "count": str(event.count)}
    return {"class_name": name, "events": [event_document(member) for member in event.events]}


def mechanisms_of(event: L.Event) -> List[str]:
    """The noise mechanisms *event* names, each once, in name order."""
    found: set = set()

    def walk(node: L.Event) -> None:
        if type(node) in _MECHANISMS:
            found.add(_MECHANISMS[type(node)])
        for child in (getattr(node, "event", None), *getattr(node, "events", ())):
            if child is not None:
                walk(child)

    walk(event)
    return sorted(found)


def _unit(unit: L.Unit) -> Dict[str, Any]:
    return {"expose": unit.expose, "relationships": list(unit.relationships)}


def _entry(entry: L.Entry) -> Dict[str, Any]:
    written: Dict[str, Any] = {
        "release": entry.release,
        "event": event_document(entry.event),
        "covers": entry.covers,
        "unit": _unit(entry.unit),
    }
    if entry.leaves_out:
        written["leavesOut"] = list(entry.leaves_out)
    if entry.group_size is not None:
        written["groupSize"] = entry.group_size
    if entry.stated is not None:
        written["stated"] = {
            "epsilon": _number(entry.stated.epsilon),
            "delta": _number(entry.stated.delta),
        }
    return written


def ledger_document(entries: Sequence[L.Entry], unit: L.Unit, total: L.Total) -> Dict[str, Any]:
    """The ledger of one set of records, as PRIVACY-STATEMENT-SPEC.md section 3.4 writes it.

    The total's epsilon is rounded up to six places, so a reader's recomputation never exceeds it;
    the deltas are written exactly.
    """
    return {
        "version": L.LEDGER_VERSION,
        "accountant": dict(ACCOUNTANT),
        "unit": _unit(unit),
        "entries": [_entry(entry) for entry in entries],
        "total": {
            "epsilon": shown(total.epsilon),
            "delta": _number(total.delta),
            "deltaConverted": _number(total.delta_c),
        },
        "complete": total.complete,
    }


def receipt_document(
    ledgers: Sequence[Any],
    ceiling: Ceiling,
    stated: Optional[Mapping[str, L.Event]] = None,
) -> Optional[Dict[str, Any]]:
    """The receipt of a run's ledgers (:class:`ledger_wiring.RunLedger`), or ``None`` for none.

    A release in *stated* (the pinned profile, by its digest) is entered with the event its stated
    loss defines, as a privacy statement's ledger writes it (PRIVACY-STATEMENT-SPEC.md section 3.4),
    so a statement can carry the ledger unchanged. Each set of records states what it spends of the
    budget in rho (:func:`ledger_ceiling.spent_rho`). A set with no entry that covers in full has no
    full-cover total, so it is written under ``uncovered``, with its entries and no total.
    """
    if not ledgers:
        return None
    claims = dict(stated or {})
    written: List[Dict[str, Any]] = []
    mechanisms: set = set()
    for ledger in ledgers:
        entries = [
            replace(entry, event=claims[entry.release]) if entry.release in claims else entry
            for entry in ledger.entries
        ]
        for entry in ledger.entries:
            mechanisms.update(mechanisms_of(entry.event))
        item: Dict[str, Any] = {}
        if any(entry.covers == "full" for entry in entries):
            entries, total = statement_entries(ledger.entries, ledger.unit, ceiling.delta, claims)
            item["ledger"] = ledger_document(entries, ledger.unit, total)
        else:
            item["uncovered"] = {
                "version": L.LEDGER_VERSION,
                "accountant": dict(ACCOUNTANT),
                "unit": _unit(ledger.unit),
                "entries": [_entry(entry) for entry in entries],
                "complete": False,
            }
        item["spent"] = {"rho": shown(spent_rho(ledger.entries, ledger.unit, ceiling, claims))}
        if any(entry.covers == "partial" for entry in ledger.entries):
            # A partial entry's event bounds only what it covers: what it leaves out is not counted.
            item["spent"]["atLeast"] = True
        if ledger.records is not None:
            item["records"] = ledger.records
        if ledger.listed:
            item["chargedElsewhere"] = list(ledger.listed)
        written.append(item)
    return {
        "receiptFormat": RECEIPT_FORMAT,
        "budget": {
            "rho": shown(LIFETIME_RHO),
            "epsilon": shown(ceiling.epsilon),
            "delta": _number(ceiling.delta),
            "source": ceiling.source,
        },
        "mechanisms": sorted(mechanisms),
        "ledgers": written,
    }


def receipt_digest(receipt: Dict[str, Any]) -> str:
    """The receipt's ``jcs-document`` digest, the value of ``plan.json``'s ``privacyReceipt``."""
    return digest_of_document(receipt, subject=RECEIPT_KEY).value
