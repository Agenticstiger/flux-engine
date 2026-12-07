# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A scorecard that holds no skipped query row keeps the bytes and the format it had before.

The digest below is the sha256 of the canonical document (sorted keys, two-space indent, a final
newline) of ``verify --held-out`` on the consumers fixture bundle, taken with the engine before the
``skipped`` status existed. A run from a profile without a ``confidentiality`` block must write
the same bytes, and name format 1-4-0 as it did.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from tests.pyarrow_gate import pyarrow_or_skip

pytest.importorskip("sqlglot")
pytest.importorskip("duckdb")
pyarrow_or_skip()

from tests.stages.test_verify_queries import HELD_OUT, Built  # noqa: E402

pytestmark = pytest.mark.integration

BEFORE = "eab531746383ac5d70b983c8447742f434e311b1794702bc1b55ff09cd1556d4"


def test_an_old_profile_run_writes_the_scorecard_bytes_it_wrote_before(tmp_path: Path) -> None:
    built = Built(tmp_path, consumers={"calibration": {"heldOutTolerance": "0.5"}})
    document = built.verify(held_out=HELD_OUT).artifacts["scorecard"]["document"]
    assert document["_schemaURL"].endswith("/scorecard/1-4-0/FluxScorecard.json")
    text = json.dumps(document, indent=2, sort_keys=True) + "\n"
    assert hashlib.sha256(text.encode("utf-8")).hexdigest() == BEFORE
