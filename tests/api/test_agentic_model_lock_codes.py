# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The refusals of the model lock reader, and the schema helper the distribution leans on."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict

import pytest

from flux_engine.api.agentic import (
    FLX_4108,
    FLX_4109,
    FLX_4111,
    FLX_4112,
    FLX_4113,
    FLX_4114,
    FLX_4115,
    FLX_4116,
    ed25519_verifies,
    schema_error_messages,
)
from flux_engine.core.canonical import canonical_bytes
from flux_engine.core.errors import FluxError, ensure_core_codes_loaded, explain, get
from flux_stats.privacy_statement import jcs_bytes

pytestmark = pytest.mark.unit

SPEC = Path(__file__).resolve().parents[2] / "docs" / "spec"


@pytest.mark.parametrize(
    ("code", "entry", "words"),
    [
        ("FLX-4108", FLX_4108, ["trainedOnRecords", "fraction", "16 MiB", "code point order"]),
        ("FLX-4109", FLX_4109, ["link", "sha256", "size", "digest"]),
        ("FLX-4111", FLX_4111, ["local/<name>@<digest>", "digest"]),
        ("FLX-4112", FLX_4112, ["--not-trained-on-records", "--format", "--replace"]),
        (
            "FLX-4113",
            FLX_4113,
            ["--verify-signatures", "model-signing", "transparency log", "does not name"],
        ),
        ("FLX-4114", FLX_4114, ["trainedOnRecords", "payloadType", "not that it is true"]),
        ("FLX-4115", FLX_4115, ["--hash", "flux-engine-agentic", "No model", "pip"]),
        ("FLX-4116", FLX_4116, ["verify_kit.py", "standard library", "letter case", "link"]),
    ],
)
def test_the_codes_are_registered_and_say_the_mode_is_planned_and_in_no_release(
    code: str, entry: Any, words: list[str]
) -> None:
    ensure_core_codes_loaded()
    assert entry.code == code
    assert get(code) is entry
    assert explain(code)
    for word in words:
        assert word in entry.explanation
    assert "in no release" in entry.explanation


def test_an_error_of_these_codes_is_a_flux_error_with_the_code_in_its_text() -> None:
    error = FluxError(FLX_4109, "model 'alpha', file models/a.gguf: is a link")
    assert str(error).startswith("FLX-4109: ")
    assert "model 'alpha'" in str(error)


def _schema() -> Dict[str, Any]:
    loaded = json.loads((SPEC / "model-lock-1-0.schema.json").read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def test_the_schema_helper_passes_the_specifications_example() -> None:
    example = json.loads((SPEC / "model-lock-1-0-example.json").read_text(encoding="utf-8"))
    assert schema_error_messages(example, _schema()) == []


def test_the_schema_helper_names_where_a_document_breaks_the_schema() -> None:
    example = json.loads((SPEC / "model-lock-1-0-example.json").read_text(encoding="utf-8"))
    example["models"][1]["format"] = "onnx"
    example["models"][0]["trainingData"]["trainedOnRecords"] = True
    messages = schema_error_messages(example, _schema())
    assert any(m.startswith("/models/1/format: ") and "onnx" in m for m in messages)
    assert any(m.startswith("/models/0/trainingData/trainedOnRecords: ") for m in messages)
    assert messages == sorted(messages, key=lambda m: m.split(": ")[0])


def test_the_helper_reports_an_error_at_the_root_as_a_slash() -> None:
    assert schema_error_messages([], _schema())[0].startswith("/: ")


def test_the_digest_rule_of_the_distribution_is_rfc_8785_for_the_paths_a_lock_may_hold() -> None:
    example = json.loads((SPEC / "model-lock-1-0-example.json").read_text(encoding="utf-8"))
    for model in example["models"]:
        plain = json.dumps(model["files"], sort_keys=True, separators=(",", ":"))
        assert plain.encode("ascii") == jcs_bytes(model["files"])
        assert hashlib.sha256(jcs_bytes(model["files"])).hexdigest() == model["digest"][7:]
        assert canonical_bytes(model["files"]) == plain.encode("ascii")


def test_the_ed25519_helper_accepts_a_signature_of_a_trusted_key_and_nothing_else() -> None:
    import base64

    from flux_engine.concordance.record import Ed25519Signer

    one = Ed25519Signer(private_key=bytes(range(32)), key_id="one")
    two = Ed25519Signer(private_key=bytes(range(1, 33)), key_id="two")
    signature = base64.b64decode(one.sign(b"garden"))
    assert ed25519_verifies([two.public_key, one.public_key], signature, b"garden")
    assert not ed25519_verifies([two.public_key], signature, b"garden")
    assert not ed25519_verifies([one.public_key], signature, b"gardens")
    assert not ed25519_verifies([one.public_key[:31]], signature, b"garden")
    assert not ed25519_verifies([], signature, b"garden")
    assert not ed25519_verifies([one.public_key], signature[:-1], b"garden")
