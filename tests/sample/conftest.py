# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Helpers for the sample tests: the fixture contracts, and a contract built from columns."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import pytest

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "sample"
AS_OF = "2026-01-31"


def fixture_text(name: str) -> str:
    return (FIXTURES / f"{name}.fluid.yaml").read_text(encoding="utf-8")


def contract(
    columns: Sequence[Dict[str, Any]],
    *,
    version: str = "0.7.7",
    expose_id: str = "shelf",
    extra: Optional[Dict[str, Any]] = None,
    builds: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """A one-port contract holding *columns*, as JSON text (which the YAML read reads)."""
    expose: Dict[str, Any] = {
        "exposeId": expose_id,
        "kind": "table",
        "contract": {"schema": list(columns)},
    }
    if extra:
        expose.update(extra)
    document: Dict[str, Any] = {
        "fluidVersion": version,
        "kind": "DataProduct",
        "id": "library.shelf",
        "name": "Shelf",
        "exposes": [expose],
    }
    if builds is not None:
        document["builds"] = builds
    return json.dumps(document)


def rows_of(document: Dict[str, Any], port: int = 0) -> List[Any]:
    entry = document["ports"][port]
    return entry["rows"] if "rows" in entry else entry["records"]


@pytest.fixture
def sample() -> Any:
    from flux_engine.sample import sample_contract

    def call(text: str, **options: Any) -> Dict[str, Any]:
        options.setdefault("as_of", AS_OF)
        options.setdefault("seed", "t")
        return sample_contract(text, **options)

    return call
