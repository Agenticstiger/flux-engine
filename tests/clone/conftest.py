# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Each test works out its histories afresh: no layout is held over from another test."""

from __future__ import annotations

import pytest

from flux_engine.generator import history


@pytest.fixture(autouse=True)
def fresh_chains(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(history, "_PLANS", {})
    monkeypatch.setattr(history, "_OUTERS", {})
