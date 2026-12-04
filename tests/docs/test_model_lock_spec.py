# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The model lock and offline kit formats: their schemas, examples and the digest rule MODEL-LOCK-SPEC.md fixes."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from flux_engine.core.canonical import canonical_bytes

pytestmark = pytest.mark.unit

SPEC = Path(__file__).resolve().parents[2] / "docs" / "spec"
LOCK_SCHEMA = "model-lock-1-0.schema.json"
KIT_SCHEMA = "offline-kit-1-0.schema.json"


def _load(name: str) -> Any:
    return json.loads((SPEC / name).read_text(encoding="utf-8"))


def _validator(name: str) -> jsonschema.Draft202012Validator:
    schema = _load(name)
    jsonschema.Draft202012Validator.check_schema(schema)
    return jsonschema.Draft202012Validator(schema)


def _lock() -> dict[str, Any]:
    return copy.deepcopy(_load("model-lock-1-0-example.json"))


def _kit() -> dict[str, Any]:
    return copy.deepcopy(_load("offline-kit-1-0-example.json"))


def _digest(files: list[dict[str, Any]]) -> str:
    return "sha256:" + hashlib.sha256(canonical_bytes(files)).hexdigest()


def _errors(schema: str, document: Any) -> list[str]:
    return [error.message for error in _validator(schema).iter_errors(document)]


@pytest.mark.parametrize(
    ("schema", "example", "kind"),
    [
        (LOCK_SCHEMA, "model-lock-1-0-example.json", "model-lock"),
        (KIT_SCHEMA, "offline-kit-1-0-example.json", "offline-kit"),
    ],
)
def test_each_schema_is_valid_and_its_example_validates(
    schema: str, example: str, kind: str
) -> None:
    document = _load(example)
    _validator(schema).validate(document)
    assert _load(schema)["$id"] == document["_schemaURL"]
    assert f"/spec/{kind}/1-0-0/" in document["_schemaURL"]


def test_the_example_digests_are_the_sha256_of_the_canonical_files() -> None:
    lock = _lock()
    for model in lock["models"]:
        assert model["digest"] == _digest(model["files"])
        plain = json.dumps(model["files"], sort_keys=True, separators=(",", ":")).encode()
        assert canonical_bytes(model["files"]) == plain


def test_a_one_file_model_digest_is_not_the_file_sha256() -> None:
    (gguf,) = [model for model in _lock()["models"] if model["format"] == "gguf"]
    assert len(gguf["files"]) == 1
    assert gguf["digest"] != "sha256:" + gguf["files"][0]["sha256"]


def test_names_paths_and_lists_are_ordered_in_the_examples() -> None:
    lock = _lock()
    names = [model["name"] for model in lock["models"]]
    assert names == sorted(names)
    for model in lock["models"]:
        paths = [file["path"] for file in model["files"]]
        assert paths == sorted(paths) and len(set(paths)) == len(paths)
    kit_paths = [file["path"] for file in _kit()["files"]]
    assert kit_paths == sorted(kit_paths) and len(set(kit_paths)) == len(kit_paths)


def test_a_model_declared_as_trained_on_the_records_is_refused() -> None:
    lock = _lock()
    lock["models"][0]["trainingData"]["trainedOnRecords"] = True
    assert _errors(LOCK_SCHEMA, lock)
    del lock["models"][0]["trainingData"]["trainedOnRecords"]
    assert _errors(LOCK_SCHEMA, lock)


def test_open_terms_name_a_permissive_spdx_id_and_custom_terms_cite_their_text() -> None:
    lock = _lock()
    lock["models"][0]["licence"] = {"terms": "open", "spdx": "Gemma", "name": "Gemma Terms of Use"}
    assert _errors(LOCK_SCHEMA, lock)
    lock["models"][0]["licence"] = {"terms": "open", "name": "Apache License 2.0"}
    assert _errors(LOCK_SCHEMA, lock)
    lock["models"][0]["licence"] = {"terms": "custom", "name": "Gemma Terms of Use"}
    assert _errors(LOCK_SCHEMA, lock)
    lock["models"][0]["licence"]["uri"] = "https://ai.google.dev/gemma/terms"
    assert not _errors(LOCK_SCHEMA, lock)


@pytest.mark.parametrize(
    "path",
    [
        "../model.gguf",
        "models/../model.gguf",
        "./model.gguf",
        "models/.hidden",
        "/models/model.gguf",
        "models//model.gguf",
        "models\\model.gguf",
        "models/mod el.gguf",
        "",
    ],
)
def test_a_path_that_could_leave_the_directory_or_hide_is_refused(path: str) -> None:
    lock = _lock()
    lock["models"][0]["files"][0]["path"] = path
    assert _errors(LOCK_SCHEMA, lock)
    kit = _kit()
    kit["files"][0]["path"] = path
    assert _errors(KIT_SCHEMA, kit)


@pytest.mark.parametrize(
    ("member", "value"),
    [
        ("digest", "sha256:ABC"),
        ("name", "Upper-Case"),
        ("format", "pickle"),
        ("files", []),
    ],
)
def test_a_model_entry_out_of_shape_is_refused(member: str, value: Any) -> None:
    lock = _lock()
    lock["models"][0][member] = value
    assert _errors(LOCK_SCHEMA, lock)


def test_a_source_names_a_commit_a_tag_or_none_over_https() -> None:
    lock = _lock()
    source = lock["models"][0]["source"]
    for revision in ("a" * 40, "a" * 64, "v1.1.0", None):
        source["revision"] = revision
        assert not _errors(LOCK_SCHEMA, lock), revision
    source["revision"] = "has space"
    assert _errors(LOCK_SCHEMA, lock)
    source["revision"] = "a" * 40
    source["uri"] = "http://example.org/model"
    assert _errors(LOCK_SCHEMA, lock)


def test_a_signature_is_checked_with_a_key_or_a_certificate_only() -> None:
    lock = _lock()
    (signed,) = [model for model in lock["models"] if "signature" in model]
    signed["signature"]["method"] = "sigstore"
    assert _errors(LOCK_SCHEMA, lock)


def test_each_kit_role_lives_at_its_place() -> None:
    kit = _kit()
    for role, path in [
        ("verifier", "tools/verify_kit.py"),
        ("requirements", "requirements.txt"),
        ("wheel", "wheelhouse/engine.tar.gz"),
        ("lock", "models/flux-model-lock.json"),
        ("model", "runtime/model.gguf"),
        ("runtime", "models/llama-server"),
        ("signature", "models/model.sig"),
    ]:
        bad = copy.deepcopy(kit)
        bad["files"][0] = {"path": path, "role": role, "sha256": "0" * 64, "size": 1}
        assert _errors(KIT_SCHEMA, bad), (role, path)


def test_the_kit_example_lists_the_lock_and_every_file_it_names_with_the_same_sha256() -> None:
    kit = _kit()
    listed = {file["path"]: file for file in kit["files"]}
    lock_bytes = (SPEC / "model-lock-1-0-example.json").read_bytes()
    assert listed["flux-model-lock.json"]["sha256"] == hashlib.sha256(lock_bytes).hexdigest()
    assert listed["flux-model-lock.json"]["size"] == len(lock_bytes)
    lock = _lock()
    for entry in [*lock["models"], *lock["runtimes"]]:
        for file in entry["files"]:
            assert listed[file["path"]]["sha256"] == file["sha256"]
            assert listed[file["path"]]["size"] == file["size"]
    for model in lock["models"]:
        if "signature" in model:
            assert listed[model["signature"]["bundle"]]["role"] == "signature"
    assert {file["role"] for file in kit["files"]} >= {"verifier", "requirements", "wheel"}


def test_the_spec_fixes_no_server_port_and_lists_the_page() -> None:
    text = (SPEC / "MODEL-LOCK-SPEC.md").read_text(encoding="utf-8")
    assert "so the engine fixes none" in text
    assert "`11434, 1234, 9931, 8080, 8000`" in text
    assert "`127.0.0.1:9931` in its current documentation; `8080` in older releases" in text
    assert "`FLUX_MODEL_PROBE_PORTS`" in text and "`FLUX_MODEL_PORTS`" not in text
    index = (SPEC / "README.md").read_text(encoding="utf-8")
    for name in ("MODEL-LOCK-SPEC.md", LOCK_SCHEMA, KIT_SCHEMA):
        assert f"(./{name})" in index


def _set(document: dict[str, Any], where: tuple[Any, ...], value: Any) -> None:
    target: Any = document
    for key in where[:-1]:
        target = target[key]
    target[where[-1]] = value


@pytest.mark.parametrize(
    ("schema", "where"),
    [
        (LOCK_SCHEMA, ("models", 0, "name")),
        (LOCK_SCHEMA, ("models", 0, "digest")),
        (LOCK_SCHEMA, ("models", 0, "files", 0, "path")),
        (LOCK_SCHEMA, ("models", 0, "files", 0, "sha256")),
        (LOCK_SCHEMA, ("models", 0, "source", "uri")),
        (LOCK_SCHEMA, ("models", 0, "source", "revision")),
        (LOCK_SCHEMA, ("models", 0, "licence", "spdx")),
        (KIT_SCHEMA, ("files", 0, "path")),
        (KIT_SCHEMA, ("files", 0, "sha256")),
        (KIT_SCHEMA, ("distributions", 0, "version")),
    ],
)
def test_a_trailing_newline_is_refused_by_every_anchored_pattern(
    schema: str, where: tuple[Any, ...]
) -> None:
    document = _lock() if schema == LOCK_SCHEMA else _kit()
    target: Any = document
    for key in where:
        target = target[key]
    _set(document, where, target + "\n")
    assert _errors(schema, document)


def test_every_pattern_is_anchored_at_the_true_end() -> None:
    def patterns(node: Any) -> list[str]:
        if isinstance(node, dict):
            found = [node["pattern"]] if isinstance(node.get("pattern"), str) else []
            return found + [p for value in node.values() for p in patterns(value)]
        if isinstance(node, list):
            return [p for value in node for p in patterns(value)]
        return []

    for name in (LOCK_SCHEMA, KIT_SCHEMA):
        for pattern in patterns(_load(name)):
            assert not pattern.endswith("$"), (name, pattern)


def test_a_signature_bundle_lives_under_signatures() -> None:
    lock = _lock()
    (signed,) = [model for model in lock["models"] if "signature" in model]
    signed["signature"]["bundle"] = "models/olmo.sig"
    assert _errors(LOCK_SCHEMA, lock)


def test_custom_terms_may_name_their_spdx_id_and_still_cite_their_text() -> None:
    lock = _lock()
    lock["models"][0]["licence"] = {
        "terms": "custom",
        "spdx": "GPL-3.0-only",
        "name": "GNU General Public License v3.0 only",
        "uri": "https://www.gnu.org/licenses/gpl-3.0.html",
    }
    assert not _errors(LOCK_SCHEMA, lock)


def test_a_kit_installs_the_engine_and_the_agentic_distribution_together() -> None:
    kit = _kit()
    assert [entry["distribution"] for entry in kit["distributions"]] == [
        "flux-engine-agentic",
        "flux-sim-engine",
    ]
    wheels = [file["path"] for file in kit["files"] if file["role"] == "wheel"]
    assert any(path.startswith("wheelhouse/flux_engine_agentic-") for path in wheels)
    assert any(path.startswith("wheelhouse/flux_sim_engine-") for path in wheels)
    for broken in (kit["distributions"][:1], list(reversed(kit["distributions"]))):
        bad = _kit()
        bad["distributions"] = broken
        assert _errors(KIT_SCHEMA, bad)


def test_the_page_assigns_what_a_schema_cannot_state_to_the_reader() -> None:
    text = " ".join((SPEC / "MODEL-LOCK-SPEC.md").read_text(encoding="utf-8").split())
    for phrase in (
        "the order of names and paths, which refuses a repeated one",
        "two that differ only in case",
        "a `size` written with a fraction or an exponent",
        "`python3 -I <kit>/verify_kit.py <kit>`",
        "Compare the sha256 of `verify_kit.py` with its entry in `KIT.json`",
        "it sends no API key",
        "the probe never prints a server's model as locked",
        "never takes its hashes from what it has just downloaded",
        "a replay calls no model and reads the BOM the clone recorded",
        "be listed in that distribution's `RECORD`",
    ):
        assert phrase in text, phrase


CLAIM_SCHEMA = "model-training-claim-1-0.schema.json"
CLAIM_EXAMPLE = "model-training-claim-1-0-example.json"


def test_the_training_claim_schema_is_valid_and_its_example_validates() -> None:
    claim = _load(CLAIM_EXAMPLE)
    _validator(CLAIM_SCHEMA).validate(claim)
    schema = _load(CLAIM_SCHEMA)
    assert schema["$id"].endswith("/spec/model-training-claim/1-0-0/FluxModelTrainingClaim.json")
    assert schema["properties"]["predicateType"]["const"] == claim["predicateType"]
    assert claim["predicateType"].endswith("/model-training-claim/1-0-0")


def test_the_claim_example_covers_models_of_the_lock_example_by_their_digests() -> None:
    claim = _load(CLAIM_EXAMPLE)
    names = [subject["name"] for subject in claim["subject"]]
    assert names == sorted(set(names))
    digests = {f"local/{model['name']}": model["digest"] for model in _lock()["models"]}
    for subject in claim["subject"]:
        assert "sha256:" + subject["digest"]["sha256"] == digests[subject["name"]]


def test_a_claim_that_the_models_were_trained_on_the_records_is_refused_by_the_schema() -> None:
    claim = copy.deepcopy(_load(CLAIM_EXAMPLE))
    claim["predicate"]["trainedOnRecords"] = True
    assert _errors(CLAIM_SCHEMA, claim)
    del claim["predicate"]["trainedOnRecords"]
    assert _errors(CLAIM_SCHEMA, claim)


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("predicate", "statedAt"), "2026-12-03T09:00:00+01:00"),
        (("predicate", "statedAt"), "2026-12-03T09:00:00.5Z"),
        (("predicate", "owner"), ""),
        (("predicate", "records"), "   "),
        (("predicate", "owner"), "line\nbreak"),
        (("_type",), "https://in-toto.io/Statement/v0.1"),
        (
            ("predicateType",),
            "https://agenticstiger.github.io/flux/engine/spec/model-training-claim/1-1-0",
        ),
        (("subject", 0, "name"), "granite-4.0-micro"),
        (("subject", 0, "digest", "sha256"), "ABC"),
    ],
)
def test_a_claim_out_of_shape_is_refused_by_the_schema(path: tuple[Any, ...], value: Any) -> None:
    claim = copy.deepcopy(_load(CLAIM_EXAMPLE))
    target = claim
    for step in path[:-1]:
        target = target[step]
    target[path[-1]] = value
    assert _errors(CLAIM_SCHEMA, claim)


def test_a_claim_with_a_member_the_schema_does_not_define_is_refused() -> None:
    claim = copy.deepcopy(_load(CLAIM_EXAMPLE))
    claim["predicate"]["rows"] = 12
    assert _errors(CLAIM_SCHEMA, claim)
    claim = copy.deepcopy(_load(CLAIM_EXAMPLE))
    claim["subject"][0]["annotations"] = {}
    assert _errors(CLAIM_SCHEMA, claim)
    claim = copy.deepcopy(_load(CLAIM_EXAMPLE))
    claim["subject"] = []
    assert _errors(CLAIM_SCHEMA, claim)


def test_the_specification_states_the_dsse_worked_example_of_the_encoding() -> None:
    text = (SPEC / "MODEL-LOCK-SPEC.md").read_text(encoding="utf-8")
    assert "DSSEv1 29 http://example.com/HelloWorld 11\nhello world" in text or (
        "DSSEv1 29 http://example.com/HelloWorld 11 hello world" in " ".join(text.split())
    )
