# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The published schemas and examples of the counts document and the event log declaration.

A schema is a promise to a reader in another language, so it must say what this reader reads: the
same format name, the same closed members, and the same refusals wherever a schema can state them.
The examples are the documents the code renders and reads, byte for byte.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Dict

import pytest

from flux_engine.concordance.boundary import counts_document as counts_module
from flux_engine.concordance.boundary import event_declaration as declaration_module
from flux_engine.concordance.boundary.counts_document import (
    COUNTS_DOCUMENT_SCHEMA_URL,
    load_counts_document,
    render_counts_document,
)
from flux_engine.concordance.boundary.event_declaration import (
    EVENT_LOG_DECLARATION_SCHEMA_URL,
    read_event_log_declaration,
)
from flux_engine.concordance.boundary.ocel import DirectlyFollowsCounts
from flux_engine.core.errors import FluxError

pytestmark = pytest.mark.unit

SPEC = Path(__file__).resolve().parents[2] / "docs" / "spec"


def _load(name: str) -> Dict[str, Any]:
    return json.loads((SPEC / name).read_text(encoding="utf-8"))


COUNTS_SCHEMA = _load("boundary-counts-1-0.schema.json")
DECLARATION_SCHEMA = _load("event-log-declaration-1-0.schema.json")
COUNTS_EXAMPLE = _load("boundary-counts-1-0-example.json")
DECLARATION_EXAMPLE = _load("event-log-declaration-1-0-example.json")


def _validator(schema: Dict[str, Any]) -> Any:
    jsonschema = pytest.importorskip("jsonschema")
    return jsonschema.Draft202012Validator(schema, format_checker=jsonschema.FormatChecker())


def test_the_schemas_name_the_formats_the_readers_know() -> None:
    assert COUNTS_SCHEMA["$id"] == COUNTS_DOCUMENT_SCHEMA_URL
    assert COUNTS_SCHEMA["properties"]["_schemaURL"]["const"] == COUNTS_DOCUMENT_SCHEMA_URL
    assert DECLARATION_SCHEMA["$id"] == EVENT_LOG_DECLARATION_SCHEMA_URL
    assert (
        DECLARATION_SCHEMA["properties"]["_schemaURL"]["const"] == EVENT_LOG_DECLARATION_SCHEMA_URL
    )


def test_the_schemas_close_the_members_the_readers_close() -> None:
    assert set(COUNTS_SCHEMA["required"]) == set(counts_module._ENVELOPE)
    inner = COUNTS_SCHEMA["properties"]["counts"]
    assert set(inner["required"]) == set(counts_module._COUNTS)
    assert set(inner["properties"]["declaration"]["required"]) == set(counts_module._DECLARATION)
    row = inner["properties"]["directlyFollows"]["items"]
    assert set(row["required"]) == set(counts_module._ROW)
    assert set(DECLARATION_SCHEMA["required"]) == set(declaration_module._ENVELOPE)
    entry = DECLARATION_SCHEMA["properties"]["objectTypes"]["items"]
    assert set(entry["required"]) == set(declaration_module._OBJECT_TYPE)
    assert set(entry["properties"]["edges"]["items"]["required"]) == set(declaration_module._EDGE)
    for node in (
        COUNTS_SCHEMA,
        inner,
        inner["properties"]["declaration"],
        row,
        DECLARATION_SCHEMA,
        entry,
    ):
        assert node["additionalProperties"] is False


def test_the_schemas_hold_the_bounds_the_readers_hold() -> None:
    limits = declaration_module.DeclarationLimits()
    types = DECLARATION_SCHEMA["properties"]["objectTypes"]
    assert (types["minItems"], types["maxItems"]) == (1, limits.max_object_types)
    edges = types["items"]["properties"]["edges"]
    assert (edges["minItems"], edges["maxItems"]) == (1, limits.max_edges)
    assert types["items"]["properties"]["name"]["maxLength"] == limits.max_string_chars
    inner = COUNTS_SCHEMA["properties"]["counts"]["properties"]
    assert inner["directlyFollows"]["maxItems"] == counts_module.MAX_ROWS
    assert inner["minCount"]["maximum"] == counts_module.MAX_MIN_COUNT


def test_the_published_examples_validate() -> None:
    _validator(COUNTS_SCHEMA).validate(COUNTS_EXAMPLE)
    _validator(DECLARATION_SCHEMA).validate(DECLARATION_EXAMPLE)


def test_the_counts_example_is_the_document_the_code_renders_for_the_declaration_example() -> None:
    declaration = read_event_log_declaration(SPEC / "event-log-declaration-1-0-example.json")
    counts = DirectlyFollowsCounts(
        counts=MappingProxyType(
            {
                ("loan", "request", "approve"): 6,
                ("loan", "approve", "return"): 5,
                ("loan", "return", "request"): 0,
            }
        )
    )
    text = (SPEC / "boundary-counts-1-0-example.json").read_text(encoding="utf-8")
    assert text == render_counts_document(counts, min_count=5)
    assert load_counts_document(text.encode("utf-8")).declaration_digest == declaration.digest


# --------------------------------------------------- what the schema refuses as the reader does


def _set(path: Any, value: Any) -> Callable[[Dict[str, Any]], None]:
    def apply(document: Dict[str, Any]) -> None:
        node: Any = document
        for step in path[:-1]:
            node = node[step]
        node[path[-1]] = value

    return apply


def _drop(path: Any) -> Callable[[Dict[str, Any]], None]:
    def apply(document: Dict[str, Any]) -> None:
        node: Any = document
        for step in path[:-1]:
            node = node[step]
        del node[path[-1]]

    return apply


COUNTS_MUTATIONS: Dict[str, Callable[[Dict[str, Any]], None]] = {
    "an unknown member": _set(["x"], 1),
    "no counts": _drop(["counts"]),
    "another format": _set(["_schemaURL"], "https://example.com/other"),
    "no minCount": _drop(["counts", "minCount"]),
    "minCount 0": _set(["counts", "minCount"], 0),
    "minCount past the bound": _set(["counts", "minCount"], 1_001),
    "minCount as text": _set(["counts", "minCount"], "5"),
    "a digest that is not one": _set(["counts", "declaration", "digest"], "sha256:xyz"),
    "no rows": _set(["counts", "directlyFollows"], []),
    "a negative count": _set(["counts", "directlyFollows", 0, "count"], -1),
    "a count as text": _set(["counts", "directlyFollows", 0, "count"], "9"),
    "a count past 2^53 - 1": _set(["counts", "directlyFollows", 0, "count"], 2**53),
    "an empty name": _set(["counts", "directlyFollows", 0, "objectType"], ""),
    "an unknown member of a row": _set(["counts", "directlyFollows", 0, "x"], 1),
    "a row without count": _drop(["counts", "directlyFollows", 0, "count"]),
}


@pytest.mark.parametrize("name", sorted(COUNTS_MUTATIONS))
def test_a_counts_document_the_reader_refuses_for_its_shape_the_schema_refuses_too(
    name: str,
) -> None:
    document = copy.deepcopy(COUNTS_EXAMPLE)
    COUNTS_MUTATIONS[name](document)
    assert not _validator(COUNTS_SCHEMA).is_valid(document), name
    with pytest.raises(FluxError):
        load_counts_document(json.dumps(document).encode("utf-8"))


DECLARATION_MUTATIONS: Dict[str, Callable[[Dict[str, Any]], None]] = {
    "an unknown member": _set(["x"], 1),
    "another format": _set(["_schemaURL"], "https://example.com/other"),
    "no object types": _set(["objectTypes"], []),
    "an object type with no edges": _set(["objectTypes", 0, "edges"], []),
    "an empty name": _set(["objectTypes", 0, "name"], ""),
    "a name that is not text": _set(["objectTypes", 0, "name"], 3),
    "an edge without to": _drop(["objectTypes", 0, "edges", 0, "to"]),
    "an unknown member of an edge": _set(["objectTypes", 0, "edges", 0, "n"], "x"),
    "a name past the bound": _set(["objectTypes", 0, "edges", 0, "to"], "a" * 257),
}


@pytest.mark.parametrize("name", sorted(DECLARATION_MUTATIONS))
def test_a_declaration_the_reader_refuses_for_its_shape_the_schema_refuses_too(
    tmp_path: Path, name: str
) -> None:
    document = copy.deepcopy(DECLARATION_EXAMPLE)
    DECLARATION_MUTATIONS[name](document)
    assert not _validator(DECLARATION_SCHEMA).is_valid(document), name
    path = tmp_path / "declaration.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(FluxError):
        read_event_log_declaration(path)
