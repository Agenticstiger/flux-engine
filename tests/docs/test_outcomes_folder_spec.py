# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The outcomes folder's format: its schema, its example and the numbers OUTCOMES-FOLDER-SPEC.md states."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from flux_engine.core.canonical import canonical_bytes

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
SPEC = ROOT / "docs" / "spec"
SCHEMA = "outcomes-folder-1-0.schema.json"
EXAMPLE = "outcomes-folder-1-0-example.json"
PAGE = "OUTCOMES-FOLDER-SPEC.md"
PACKAGE = ROOT / "packages" / "flux-engine-agentic"


def _load(name: str) -> Any:
    return json.loads((SPEC / name).read_text(encoding="utf-8"))


def test_the_schema_is_valid_and_the_example_is_the_recorded_folders_manifest() -> None:
    schema, example = _load(SCHEMA), _load(EXAMPLE)
    jsonschema.Draft202012Validator.check_schema(schema)
    jsonschema.Draft202012Validator(schema).validate(example)
    assert schema["$id"] == example["_schemaURL"]
    recorded = ROOT / "tests" / "fixtures" / "outcomes-folder" / "folder" / "OUTCOMES.json"
    assert canonical_bytes(example) + b"\n" == recorded.read_bytes()
    rest = {key: value for key, value in example.items() if key != "digest"}
    assert example["digest"] == "sha256:" + hashlib.sha256(canonical_bytes(rest)).hexdigest()


def test_the_package_carries_the_schema_as_it_is() -> None:
    packaged = PACKAGE / "src" / "flux_engine_agentic" / SCHEMA
    assert packaged.read_bytes() == (SPEC / SCHEMA).read_bytes()
    assert f'"{SCHEMA}"' in (PACKAGE / "pyproject.toml").read_text(encoding="utf-8")


def test_every_object_of_the_schema_is_closed() -> None:
    pending = [_load(SCHEMA)]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node["additionalProperties"] is False
                assert sorted(node["required"]) == sorted(node["properties"])
            pending.extend(node.values())


def test_the_page_states_the_caps_the_code_holds_and_the_fields_the_result_has() -> None:
    folder = pytest.importorskip("flux_engine_agentic.outcomes_folder")
    outcomes = pytest.importorskip("flux_engine_agentic.outcomes")
    from flux_engine.clone.entries import MAX_LINE_BYTES, MAX_LOG_BYTES

    sizes = _load(SCHEMA)["properties"]["files"]["properties"]
    assert {name: file["properties"]["size"]["maximum"] for name, file in sizes.items()} == (
        folder._CAPS
    )
    kib, mib = 1024, 1024 * 1024
    assert folder.MAX_MANIFEST_BYTES == 64 * kib
    assert (MAX_LOG_BYTES, MAX_LINE_BYTES) == (64 * mib, 64 * kib)
    assert (outcomes.MAX_INDEX_BYTES, outcomes.MAX_LINE_BYTES) == (64 * mib, 8 * kib)
    assert (folder.MAX_LEAVES_BYTES, folder.MAX_LEAF_BYTES) == (256 * mib, mib)
    assert (outcomes.MAX_OUTCOME_BYTES, folder.MAX_STORE_BYTES) == (16 * mib, 4096 * mib)
    text = (SPEC / PAGE).read_text(encoding="utf-8")
    for row in (
        "| `OUTCOMES.json` | 64 KiB |",
        "| `entries.ndjson`, `outcomes.ndjson` | 64 MiB each; a line 64 KiB and 8 KiB |",
        "| `leaves.ndjson` | 256 MiB; a line 1 MiB |",
        "| One outcome | 16 MiB |",
        "| All outcomes together | 4 GiB |",
    ):
        assert row in text
    section = text.split("## 5.")[1]
    for field in folder.MayBePrivate.__dataclass_fields__:
        assert f"`{field}`" in section


def test_the_page_says_what_an_import_cannot_prove_and_the_index_lists_it() -> None:
    text = " ".join((SPEC / PAGE).read_text(encoding="utf-8").split())
    section = text.split("## 4. What an import cannot prove")[1].split("## 5.")[0]
    for words in (
        "Who made the folder",
        "That a model answered",
        "How long a tick was",
        "That the replay will hold",
    ):
        assert words in section
    assert "`assert_head` is therefore required" in section
    index = (SPEC / "README.md").read_text(encoding="utf-8")
    for name in (PAGE, SCHEMA, EXAMPLE):
        assert f"(./{name})" in index
