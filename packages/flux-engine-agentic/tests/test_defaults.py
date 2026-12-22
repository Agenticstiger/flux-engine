# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The default model's values, and that they are the evals' lock entry's: one set, never two."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

import pytest

from flux_engine.core.digest import DIGEST_PATTERN
from flux_engine_agentic import defaults

#: The lock the evals of the default model pin their model by. A source distribution holds no evals.
EVALS = Path(__file__).resolve().parents[1] / "evals"
EVALS_LOCK = EVALS / "flux-model-lock.json"


def test_the_pin_of_a_call_is_local_name_at_the_digest_of_the_lock_entry() -> None:
    assert defaults.DEFAULT_MODEL_PIN == (
        f"local/{defaults.DEFAULT_MODEL_NAME}@{defaults.DEFAULT_MODEL_DIGEST}"
    )
    for digest in (defaults.DEFAULT_MODEL_DIGEST, f"sha256:{defaults.DEFAULT_GGUF_SHA256}"):
        assert DIGEST_PATTERN.fullmatch(digest)
    assert defaults.DEFAULT_GGUF_SIZE > 0
    assert defaults.DEFAULT_SOURCE_URI.startswith("https://huggingface.co/")
    assert len(defaults.DEFAULT_SOURCE_REVISION) == 40


@pytest.mark.skipif(not EVALS.is_dir(), reason="this tree ships no evals")
def test_the_defaults_are_the_entry_the_evals_lock_holds() -> None:
    lock: Dict[str, Any] = json.loads(EVALS_LOCK.read_text("utf-8"))
    entries = [item for item in lock["models"] if item["name"] == defaults.DEFAULT_MODEL_NAME]
    assert len(entries) == 1
    (entry,) = entries
    (held,) = entry["files"]
    assert entry["digest"] == defaults.DEFAULT_MODEL_DIGEST
    assert (held["path"], held["sha256"], held["size"]) == (
        defaults.DEFAULT_GGUF_PATH,
        defaults.DEFAULT_GGUF_SHA256,
        defaults.DEFAULT_GGUF_SIZE,
    )
    assert (entry["source"]["uri"], entry["source"]["revision"]) == (
        defaults.DEFAULT_SOURCE_URI,
        defaults.DEFAULT_SOURCE_REVISION,
    )
