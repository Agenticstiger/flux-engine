# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The CycloneDX ML-BOM entry built from a model lock (``MODEL-LOCK-SPEC.md`` section 5)."""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path
from typing import Any, Dict, List, Tuple

import jsonschema
import lockkit
import pytest
from referencing import Registry, Resource

from flux_engine.cli import build_parser
from flux_engine.core.errors import FluxError
from flux_engine_agentic import lock as model_lock
from flux_engine_agentic import mlbom
from flux_engine_agentic.cli import run_models
from flux_stats.privacy_statement import jcs_bytes

pytestmark = pytest.mark.unit

SCHEMAS = Path(__file__).resolve().parent / "fixtures" / "cyclonedx"
REPOSITORY = Path(__file__).resolve().parents[3]
EXAMPLE = REPOSITORY / "docs" / "spec" / "model-lock-1-0-example.json"


def _validator() -> jsonschema.Draft7Validator:
    documents = {
        path.name: json.loads(path.read_text(encoding="utf-8")) for path in SCHEMAS.glob("*.json")
    }
    registry: Registry = Registry()
    for document in documents.values():
        registry = registry.with_resource(document["$id"], Resource.from_contents(document))
    return jsonschema.Draft7Validator(documents["bom-1.7.schema.json"], registry=registry)


def _assert_valid(bom: Any) -> None:
    errors = [error.message for error in _validator().iter_errors(bom)]
    assert errors == []


def _reference(model: model_lock.LockedModel) -> str:
    return f"local/{model.name}@{model.digest}"


@pytest.fixture
def garden(tmp_path: Path) -> Path:
    """A lock of four models: open, custom with a licence name, one signed, one without a revision."""
    open_model = lockkit.entry(tmp_path, "alpha", {"models/alpha.gguf": b"alpha-weights"})
    open_model["source"]["revision"] = "v1"
    open_model["trainingData"]["uri"] = "https://example.org/data/alpha"
    custom = lockkit.entry(tmp_path, "beta", {"models/beta.gguf": b"beta-weights"}, terms="custom")
    custom["source"]["revision"] = "v2"
    spdx_custom = lockkit.entry(
        tmp_path, "delta", {"models/delta/a.bin": b"a", "models/delta/b.bin": b"b"}, terms="custom"
    )
    spdx_custom["licence"] = {
        "terms": "custom",
        "spdx": "CC-BY-NC-4.0",
        "name": "Creative Commons Attribution Non Commercial 4.0",
        "uri": "https://example.org/licence-delta",
    }
    signed = lockkit.entry(
        tmp_path, "gamma", {"models/gamma.gguf": b"gamma-weights"}, signed=True, disclosure="none"
    )
    signed["source"]["revision"] = "v3"
    document = lockkit.document(open_model, custom, spdx_custom, signed)
    document["runtimes"] = [
        {
            "name": "server",
            "version": "1.2.3",
            "files": [
                {
                    "path": "runtimes/server",
                    "sha256": hashlib.sha256(b"server").hexdigest(),
                    "size": 6,
                }
            ],
            "source": {"uri": "https://example.org/server", "revision": "1.2.3"},
            "licence": {"terms": "open", "spdx": "MIT", "name": "MIT License"},
        }
    ]
    (tmp_path / "runtimes").mkdir()
    (tmp_path / "runtimes" / "server").write_bytes(b"server")
    lockkit.write(tmp_path, document)
    return tmp_path


def _read(root: Path) -> model_lock.ModelLock:
    return model_lock.read_lock(root / "flux-model-lock.json")


def _models(lock: model_lock.ModelLock) -> Dict[str, model_lock.LockedModel]:
    return {model.name: model for model in lock.models}


def _component(bom: Dict[str, Any], ref: str) -> Dict[str, Any]:
    (found,) = [item for item in bom["components"] if item["bom-ref"] == ref]
    return found


def _properties(component: Dict[str, Any]) -> Dict[str, str]:
    return {item["name"]: item["value"] for item in component["modelCard"]["properties"]}


def test_the_example_locks_bom_validates_against_cyclonedx_1_7() -> None:
    lock = model_lock.read_lock(EXAMPLE)
    allowed = [_reference(model) for model in lock.models]
    bom = mlbom.build_bom(lock, allowed)
    _assert_valid(bom)
    assert bom["bomFormat"] == "CycloneDX" and bom["specVersion"] == "1.7" and bom["version"] == 1
    assert [item["bom-ref"] for item in bom["components"]] == sorted(
        item["bom-ref"] for item in bom["components"]
    )
    assert len(bom["components"]) == len(lock.models) + len(lock.runtimes)


def test_the_built_bom_validates_and_the_schema_set_is_strict_enough_to_notice() -> None:
    assert [error for error in _validator().iter_errors({"bomFormat": "CycloneDX"})]


def test_an_open_model_is_one_component_as_section_5_maps_it(garden: Path) -> None:
    lock = _read(garden)
    alpha = _models(lock)["alpha"]
    bom = mlbom.build_bom(lock, [_reference(alpha)])
    _assert_valid(bom)
    component = _component(bom, f"model:alpha@{alpha.digest}")
    assert component == {
        "type": "machine-learning-model",
        "bom-ref": f"model:alpha@{alpha.digest}",
        "name": "alpha",
        "version": "v1",
        "supplier": {"name": "Example Publisher"},
        "hashes": [{"alg": "SHA-256", "content": alpha.files[0].sha256}],
        "licenses": [{"license": {"id": "Apache-2.0"}}],
        "externalReferences": [
            {"type": "distribution", "url": "https://example.org/models/alpha"},
            {"type": "model-card", "url": "https://example.org/data/alpha"},
        ],
        "modelCard": {
            "properties": [
                {"name": "flux:digest", "value": alpha.digest},
                {"name": "flux:trainingDataDisclosure", "value": "full"},
                {"name": "flux:trainedOnRecords", "value": "false"},
                {"name": "flux:format", "value": "gguf"},
                {"name": "flux:signed", "value": "false"},
            ]
        },
    }


def test_custom_terms_name_the_licence_and_its_url(garden: Path) -> None:
    lock = _read(garden)
    beta = _models(lock)["beta"]
    delta = _models(lock)["delta"]
    bom = mlbom.build_bom(lock, [_reference(beta), _reference(delta)])
    _assert_valid(bom)
    assert _component(bom, f"model:beta@{beta.digest}")["licenses"] == [
        {"license": {"name": "Example Community Licence", "url": "https://example.org/licence"}}
    ]
    assert _component(bom, f"model:delta@{delta.digest}")["licenses"] == [
        {"license": {"id": "CC-BY-NC-4.0", "url": "https://example.org/licence-delta"}}
    ]


def test_a_model_of_several_files_has_one_hash_per_file_in_file_order(garden: Path) -> None:
    lock = _read(garden)
    delta = _models(lock)["delta"]
    component = _component(
        mlbom.build_bom(lock, [_reference(delta)]), f"model:delta@{delta.digest}"
    )
    assert component["hashes"] == [
        {"alg": "SHA-256", "content": item.sha256} for item in delta.files
    ]
    assert [item.path for item in delta.files] == ["models/delta/a.bin", "models/delta/b.bin"]


def test_a_model_without_a_revision_has_no_version(garden: Path) -> None:
    lock = _read(garden)
    document = json.loads((garden / "flux-model-lock.json").read_text(encoding="utf-8"))
    document["models"][0]["source"]["revision"] = None
    lockkit.write(garden, document)
    lock = _read(garden)
    alpha = _models(lock)["alpha"]
    bom = mlbom.build_bom(lock, [_reference(alpha)])
    _assert_valid(bom)
    assert "version" not in _component(bom, f"model:alpha@{alpha.digest}")


def test_a_runtime_is_an_application_component(garden: Path) -> None:
    lock = _read(garden)
    bom = mlbom.build_bom(lock, [_reference(_models(lock)["alpha"])])
    _assert_valid(bom)
    server = _component(bom, "runtime:server@1.2.3")
    assert server == {
        "type": "application",
        "bom-ref": "runtime:server@1.2.3",
        "name": "server",
        "version": "1.2.3",
        "hashes": [{"alg": "SHA-256", "content": hashlib.sha256(b"server").hexdigest()}],
        "licenses": [{"license": {"id": "MIT"}}],
        "externalReferences": [{"type": "distribution", "url": "https://example.org/server"}],
    }


def test_a_signed_entry_says_so_and_nothing_about_a_check(garden: Path) -> None:
    lock = _read(garden)
    gamma = _models(lock)["gamma"]
    bom = mlbom.build_bom(lock, [_reference(gamma)])
    _assert_valid(bom)
    properties = _properties(_component(bom, f"model:gamma@{gamma.digest}"))
    assert properties["flux:signed"] == "true"
    assert properties["flux:trainingDataDisclosure"] == "none"
    assert not any("verif" in key for key in properties)


def test_components_are_in_code_point_order_whatever_the_order_asked(garden: Path) -> None:
    lock = _read(garden)
    references = [_reference(model) for model in lock.models]
    forward = mlbom.build_bom(lock, references)
    backward = mlbom.build_bom(lock, list(reversed(references)))
    assert mlbom.bom_bytes(forward) == mlbom.bom_bytes(backward)
    refs = [item["bom-ref"] for item in forward["components"]]
    assert refs == sorted(refs)
    assert len(refs) == len(lock.models) + 1


def test_a_model_named_twice_is_one_component(garden: Path) -> None:
    lock = _read(garden)
    alpha = _reference(_models(lock)["alpha"])
    bom = mlbom.build_bom(lock, [alpha, alpha])
    assert len([c for c in bom["components"] if c["type"] == "machine-learning-model"]) == 1


def test_a_reference_the_lock_lacks_is_refused(garden: Path) -> None:
    lock = _read(garden)
    alpha = _models(lock)["alpha"]
    for reference in (
        "local/missing@" + alpha.digest,
        "local/alpha@sha256:" + "0" * 64,
        "alpha",
    ):
        with pytest.raises(FluxError) as refused:
            mlbom.build_bom(lock, [reference])
        assert refused.value.code.code == "FLX-4111"


def test_there_is_no_timestamp_prompt_token_count_or_server_report(garden: Path) -> None:
    lock = _read(garden)
    text = mlbom.bom_bytes(mlbom.build_bom(lock, [_reference(m) for m in lock.models])).decode()
    for word in ("timestamp", "metadata", "prompt", "token", "reported", "tools"):
        assert word not in text.lower()


def _bits(serial: str) -> Tuple[int, int, int]:
    value = uuid.UUID(serial.removeprefix("urn:uuid:")).int
    free = ((value >> 80) << 74) | (((value >> 64) & 0xFFF) << 62) | (value & ((1 << 62) - 1))
    return (value >> 76) & 0xF, (value >> 62) & 0x3, free


def test_the_serial_number_is_a_version_8_uuid_of_the_digest_of_the_bom(garden: Path) -> None:
    lock = _read(garden)
    bom = mlbom.build_bom(lock, [_reference(m) for m in lock.models])
    serial = bom["serialNumber"]
    assert serial.startswith("urn:uuid:")
    version, variant, free = _bits(serial)
    assert version == 8 and variant == 0b10
    without = {key: value for key, value in bom.items() if key != "serialNumber"}
    digest = hashlib.sha256(jcs_bytes(without)).digest()
    assert free == int.from_bytes(digest[:16], "big") >> 6
    assert uuid.UUID(serial.removeprefix("urn:uuid:")).version == 8


def test_the_bytes_are_canonical_json_and_a_change_changes_the_serial(garden: Path) -> None:
    lock = _read(garden)
    first = mlbom.build_bom(lock, [_reference(_models(lock)["alpha"])])
    data = mlbom.bom_bytes(first)
    assert data == jcs_bytes(json.loads(data))
    second = mlbom.build_bom(lock, [_reference(_models(lock)["beta"])])
    assert first["serialNumber"] != second["serialNumber"]


@pytest.mark.parametrize(
    "value",
    [
        {"b": 1, "a": [True, False, None, "x"], "c": {"z": "é", "y": 0}},
        {"quote": 'a"b\\c', "control": "\x01\n\t", "emoji": "\U0001f600", "bmp": "￿"},
        {"sorted": {"\U0001f600": 1, "￿": 2, "a": 3}},
        [],
        {},
    ],
)
def test_the_core_canonicaliser_gives_the_same_bytes_for_what_a_bom_holds(value: Any) -> None:
    from flux_engine.core.canonical import canonical_bytes

    assert canonical_bytes(value) == jcs_bytes(value)


# ---------------------------------------------------------------------------- the command


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> Tuple[int, str, str]:
    args = build_parser().parse_args(["models", *argv])
    status = run_models(args)
    captured = capsys.readouterr()
    return status, captured.out, captured.err


def bom_command(
    capsys: pytest.CaptureFixture[str], root: Path, models: List[str], out: Path, *extra: str
) -> Tuple[int, str, str]:
    arguments: List[str] = []
    for reference in models:
        arguments += ["--model", reference]
    return run(
        capsys,
        "bom",
        "--lock",
        str(root / "flux-model-lock.json"),
        *arguments,
        "--out",
        str(out),
        *extra,
    )


def test_the_command_writes_the_bom_and_prints_the_path_serial_and_count(
    garden: Path, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    lock = _read(garden)
    alpha = _models(lock)["alpha"]
    out = tmp_path / "out" / "ml-bom.cdx.json"
    status, stdout, stderr = bom_command(capsys, garden, [_reference(alpha)], out)
    assert (status, stderr) == (0, "")
    bom = json.loads(out.read_bytes())
    _assert_valid(bom)
    assert str(out) in stdout and bom["serialNumber"] in stdout
    assert "2 components" in stdout
    assert out.read_bytes() == mlbom.bom_bytes(mlbom.build_bom(lock, [_reference(alpha)]))


def test_the_same_lock_and_models_give_the_same_bytes_in_any_order(
    garden: Path, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    lock = _read(garden)
    references = [_reference(model) for model in lock.models]
    one, two, three = (tmp_path / name for name in ("one.json", "two.json", "three.json"))
    assert bom_command(capsys, garden, references, one)[0] == 0
    assert bom_command(capsys, garden, references, two)[0] == 0
    assert bom_command(capsys, garden, list(reversed(references)), three)[0] == 0
    assert one.read_bytes() == two.read_bytes() == three.read_bytes()


def test_an_existing_file_is_refused_unless_replace_is_given(
    garden: Path, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    lock = _read(garden)
    alpha, beta = (_reference(_models(lock)[name]) for name in ("alpha", "beta"))
    out = tmp_path / "ml-bom.cdx.json"
    assert bom_command(capsys, garden, [alpha], out)[0] == 0
    before = out.read_bytes()
    status, _, stderr = bom_command(capsys, garden, [beta], out)
    assert status == 1 and "--replace" in stderr and str(out) in stderr
    assert out.read_bytes() == before
    assert bom_command(capsys, garden, [beta], out, "--replace")[0] == 0
    assert out.read_bytes() != before


def test_a_model_the_lock_lacks_or_a_file_that_changed_is_refused_and_nothing_is_written(
    garden: Path, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    lock = _read(garden)
    alpha = _models(lock)["alpha"]
    out = tmp_path / "ml-bom.cdx.json"
    status, _, stderr = bom_command(capsys, garden, ["local/missing@" + alpha.digest], out)
    assert status == 1 and "FLX-4111" in stderr and not out.exists()
    (garden / "models" / "alpha.gguf").write_bytes(b"changed-weights")
    status, _, stderr = bom_command(capsys, garden, [_reference(alpha)], out)
    assert status == 1 and "alpha" in stderr and not out.exists()


def test_a_command_with_no_model_is_refused_by_the_parser() -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(["models", "bom", "--out", "x.json"])
