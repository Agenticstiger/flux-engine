# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""How format 1-7-0 grades: as 1-6-0 does, and the ``confidentiality`` block adds no reason.

Format 1-7-0 is 1-6-0 plus an optional ``confidentiality`` block. A 1-6-0 document read as 1-7-0
grades exactly as before, and the block carries no statistic, so it is no reason of its own.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Dict

import pytest

from flux_engine.evidence.grades import grade_profile
from flux_stats.profile import SCHEMA_URL_1_7_0

pytestmark = pytest.mark.unit

SPEC = Path(__file__).resolve().parents[2] / "docs" / "spec"


def _load(name: str) -> Dict[str, Any]:
    return json.loads((SPEC / name).read_text(encoding="utf-8"))


def test_a_1_6_0_document_read_as_1_7_0_grades_as_before() -> None:
    older = _load("profile-1-6-history-example.json")
    newer = copy.deepcopy(older)
    newer["_schemaURL"] = SCHEMA_URL_1_7_0
    assert grade_profile(newer, pinned=True) == grade_profile(older, pinned=True)


def test_the_confidentiality_block_is_no_reason_of_its_own() -> None:
    graded = grade_profile(_load("profile-1-7-confidentiality-example.json"), pinned=True)
    assert not [reason for reason in graded.reasons if "confidentiality" in reason], graded.reasons
