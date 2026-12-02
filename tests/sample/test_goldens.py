# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Pinned digests of every fixture's ports.

A change that moves one bumps ``SAMPLE_MODE_VERSION`` and re-pins here with its reason in
``GOLDEN-CHANGELOG.md``. Regenerate with ``FLUX_SAMPLE_REPIN=1`` and read the diff.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict

import pytest

from flux_engine.sample import SAMPLE_MODE_VERSION
from tests.sample.conftest import fixture_text

pytestmark = pytest.mark.unit

GOLDENS = Path(__file__).with_name("goldens.json")
_REQUEST = {"rows": 50, "seed": "golden", "as_of": "2026-01-31"}


def _current(sample: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "sampleModeVersion": SAMPLE_MODE_VERSION,
        "request": dict(_REQUEST),
        "fixtures": {},
    }
    for name in ("nested-0.7.7", "flat", "streams"):
        document = sample(fixture_text(name), **_REQUEST)
        out["fixtures"][name] = {port["id"]: port["digest"] for port in document["ports"]}
    return out


def test_the_fixture_digests_are_pinned(sample: Any) -> None:
    current = _current(sample)
    if os.environ.get("FLUX_SAMPLE_REPIN") == "1":
        GOLDENS.write_text(json.dumps(current, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    assert json.loads(GOLDENS.read_text(encoding="utf-8")) == current
