# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Shared readers for the privacy ledger's tests: the vectors, the oracle, entry builders and refusals."""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.governance import ledger as L

VECTORS_DIR = Path(__file__).resolve().parents[1] / "vectors"
VECTORS: Dict[str, Any] = json.loads((VECTORS_DIR / "privacy-ledger-vectors.json").read_text())
ORACLE: Dict[str, Any] = json.loads((VECTORS_DIR / "privacy-ledger-oracle.json").read_text())
ORACLE_BY_NAME: Dict[str, Any] = {case["name"]: case for case in ORACLE["cases"]}

LEDGER_UNIT = L.Unit("customers", ("orders",))
FINER_UNIT = L.Unit("customers", ())


def rel(name: str) -> str:
    """The release digest a test names by a short label: ``sha256:`` and the label's hash."""
    return "sha256:" + hashlib.sha256(name.encode()).hexdigest()


def zc(rho: str) -> Dict[str, Any]:
    return {"class_name": "ZCDpEvent", "rho": rho}


def gaussian(sigma: str) -> Dict[str, Any]:
    return {"class_name": "GaussianDpEvent", "noise_multiplier": sigma}


def repeated(event: Dict[str, Any], count: str) -> Dict[str, Any]:
    return {"class_name": "SelfComposedDpEvent", "event": event, "count": count}


def entry(
    event: Any,
    release: str = "release-1",
    *,
    covers: str = "full",
    unit: Optional[L.Unit] = None,
    leaves_out: tuple = (),
    group_size: Optional[int] = None,
    stated: Optional[L.Stated] = None,
) -> L.Entry:
    parsed = L.parse_event(event) if isinstance(event, dict) else event
    return L.Entry(
        release if release.startswith("sha256:") else rel(release),
        parsed,
        covers,
        unit or LEDGER_UNIT,
        leaves_out=leaves_out,
        group_size=group_size,
        stated=stated,
    )


def entries_of(document: Dict[str, Any]) -> List[L.Entry]:
    """A ledger of one entry for each member of a top-level ``ComposedDpEvent``, else one entry."""
    members = document["events"] if document["class_name"] == "ComposedDpEvent" else [document]
    return [entry(member, f"release-{index}") for index, member in enumerate(members)]


def code_of(exc: FluxError) -> str:
    return exc.code.code


def decimal(text: str) -> Decimal:
    return Decimal(text)


def refused(call: Callable[[], Any], code: str = "FLX-4006") -> FluxError:
    """The call raises a ``FluxError`` with *code*, which is returned for its message."""
    with pytest.raises(FluxError) as caught:
        call()
    assert code_of(caught.value) == code
    return caught.value


def parse_refused(document: Any, code: str = "FLX-4006") -> FluxError:
    """Reading *document* as an event is refused with *code*."""
    return refused(lambda: L.parse_event(document), code)


def compose_refused(entries: List[L.Entry], code: str, delta: str = "1e-5") -> FluxError:
    """Composing *entries* at *delta* under the ledger's unit is refused with *code*."""
    return refused(lambda: L.compose(entries, delta, LEDGER_UNIT), code)
