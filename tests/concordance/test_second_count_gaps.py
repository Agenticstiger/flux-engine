# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""What no line of ``verify`` counts, each held by a test that fails once the gap is closed."""

from __future__ import annotations

import pytest

from flux_engine.concordance.integrity import link_integrity
from flux_engine.seam.keys import compile_keys

pytestmark = pytest.mark.unit

_PAIR = ["site", "number"]
_SCHEMA = [{"name": name, "type": "INT"} for name in _PAIR]
_CONTRACT = {
    "fluidVersion": "0.7.7",
    "kind": "DataProduct",
    "id": "garden.beds",
    "exposes": [
        {"exposeId": "bed", "contract": {"schema": _SCHEMA}},
        {
            "exposeId": "plant",
            "contract": {"schema": _SCHEMA},
            "semantics": {
                "relationships": [
                    {
                        "name": "bed",
                        "to": "bed",
                        "fromColumns": _PAIR,
                        "toColumns": _PAIR,
                        "cardinality": "many_to_one",
                        "joinType": "left",
                    }
                ]
            },
        },
    ],
}


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="a half filled two-part key under a left join: no check",
)
def test_a_half_filled_key_under_a_left_join_is_counted() -> None:
    (link,) = compile_keys(_CONTRACT).expose("plant").relationships
    found = link_integrity(link, _PAIR, [[1, None]], _PAIR, [[1, 2]])
    assert not found.whole
