# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Every broken copy the specification tests build is refused by ``parse_profile`` (format 1-7-0).

``tests/docs/test_confidentiality_spec.py`` holds the schema and checker mutators. Each one, applied
to the example, must give ``FLX-5036`` naming where, and the refusal never quotes a value the mutation
put into the document.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Set, Tuple

import pytest

from flux_stats.errors import FluxError
from flux_stats.profile import parse_profile
from tests.docs import test_confidentiality_spec as spec

pytestmark = pytest.mark.unit

SPEC = Path(__file__).resolve().parents[2] / "docs" / "spec"
EXAMPLE: Dict[str, Any] = json.loads(
    (SPEC / "profile-1-7-confidentiality-example.json").read_text("utf-8")
)


#: Words the format itself defines. A refusal may name the rule it applies with one of them; what it
#: never names is a table, a column, a pointer or a family the document chose.
VOCABULARY = frozenset(
    {"full", "coarse", "distorted", "cliques", "columnPairs", "distinctCount", "quantiles"}
)


def _strings(node: Any) -> Set[str]:
    """Every string a document holds, as a key or as a value."""
    found: Set[str] = set()
    if isinstance(node, dict):
        for key, value in node.items():
            found.add(str(key))
            found |= _strings(value)
    elif isinstance(node, list):
        for value in node:
            found |= _strings(value)
    elif isinstance(node, str):
        found.add(node)
    return found


def _cases() -> List[Tuple[str, Callable[[Dict[str, Any]], None]]]:
    cases: List[Tuple[str, Callable[[Dict[str, Any]], None]]] = []
    cases.extend((f"schema:{name}", mutator) for name, mutator in sorted(spec.SCHEMA_CASES.items()))
    cases.extend(
        (f"checker:{name}", mutator) for name, (_, mutator) in sorted(spec.CHECKER_CASES.items())
    )
    return cases


CASES = _cases()


@pytest.mark.parametrize("name,mutator", CASES, ids=[name for name, _ in CASES])
def test_each_broken_copy_of_the_spec_tests_is_refused(
    name: str, mutator: Callable[[Dict[str, Any]], None]
) -> None:
    document = copy.deepcopy(EXAMPLE)
    mutator(document)
    added = {
        text
        for text in _strings(document) - _strings(EXAMPLE)
        if len(text) >= 4 and text not in VOCABULARY
    }
    with pytest.raises(FluxError) as caught:
        parse_profile(document)
    assert caught.value.code.code == "FLX-5036"
    message = str(caught.value)
    assert not [text for text in added if text in message]


def test_the_spec_tests_hold_cases_to_port() -> None:
    assert len(CASES) > 60
