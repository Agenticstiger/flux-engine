# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Reading a model lock: the format's rules, the digest, the schema copy and the byte cap."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Dict

import lockkit
import pytest

from flux_engine.core.errors import FluxError
from flux_engine_agentic import lock as model_lock

pytestmark = pytest.mark.unit

REPOSITORY = Path(__file__).resolve().parents[3]
SPEC = REPOSITORY / "docs" / "spec"


def _refused(path: Path, code: str) -> str:
    with pytest.raises(FluxError) as raised:
        model_lock.read_lock(path)
    assert raised.value.code.code == code
    return str(raised.value)


def test_the_schema_the_package_carries_is_the_specifications_byte_for_byte() -> None:
    packaged = Path(model_lock.__file__).with_name("model-lock-1-0.schema.json")
    assert packaged.read_bytes() == (SPEC / "model-lock-1-0.schema.json").read_bytes()


def test_the_example_lock_of_the_specification_reads() -> None:
    lock = model_lock.read_lock(SPEC / "model-lock-1-0-example.json")
    assert [model.name for model in lock.models] == ["granite-4.0-micro", "olmo-2-1b-instruct"]
    assert [runtime.name for runtime in lock.runtimes] == ["llama.cpp"]
    stated = json.loads((SPEC / "model-lock-1-0-example.json").read_text(encoding="utf-8"))
    for model in stated["models"]:
        assert model_lock.files_digest(model["files"]) == model["digest"]


def test_a_lock_that_is_written_by_the_tests_reads(tmp_path: Path) -> None:
    lockkit.one_model_lock(tmp_path)
    lock = model_lock.read_lock(tmp_path / "flux-model-lock.json")
    assert lock.models[0].name == "alpha"
    assert lock.directory == tmp_path.resolve() or lock.directory == tmp_path


Mutate = Callable[[Dict[str, Any], Path], None]


def _two(root: Path) -> Dict[str, Any]:
    return lockkit.document(
        lockkit.entry(root, "alpha", {"models/a.gguf": b"aa"}),
        lockkit.entry(root, "beta", {"models/b.gguf": b"bb"}),
    )


def _repeat_name(doc: Dict[str, Any], root: Path) -> None:
    doc["models"][1] = dict(doc["models"][0])


def _name_order(doc: Dict[str, Any], root: Path) -> None:
    doc["models"].reverse()


def _path_twice(doc: Dict[str, Any], root: Path) -> None:
    doc["models"][1]["files"][0] = dict(doc["models"][0]["files"][0])
    lockkit.restate(doc["models"][1])


def _case_twin(doc: Dict[str, Any], root: Path) -> None:
    twin = dict(doc["models"][0]["files"][0])
    twin["path"] = "models/A.gguf"
    doc["models"][1]["files"][0] = twin
    lockkit.restate(doc["models"][1])


def _file_order(doc: Dict[str, Any], root: Path) -> None:
    extra = dict(doc["models"][0]["files"][0])
    extra["path"] = "models/0.gguf"
    doc["models"][0]["files"].append(extra)
    lockkit.restate(doc["models"][0])


def _dot_segment(doc: Dict[str, Any], root: Path) -> None:
    doc["models"][0]["files"][0]["path"] = "models/./a.gguf"
    lockkit.restate(doc["models"][0])


def _parent_segment(doc: Dict[str, Any], root: Path) -> None:
    doc["models"][0]["files"][0]["path"] = "models/../a.gguf"
    lockkit.restate(doc["models"][0])


def _hidden_segment(doc: Dict[str, Any], root: Path) -> None:
    doc["models"][0]["files"][0]["path"] = "models/.a.gguf"
    lockkit.restate(doc["models"][0])


def _trained(doc: Dict[str, Any], root: Path) -> None:
    doc["models"][1]["trainingData"]["trainedOnRecords"] = True


@pytest.mark.parametrize(
    ("mutate", "words"),
    [
        (_repeat_name, ["model 'alpha' is named twice"]),
        (_name_order, ["model 'alpha' comes after 'beta'", "code point order"]),
        (_path_twice, ["model 'beta'", "models/a.gguf", "named once in the whole lock"]),
        (_case_twin, ["model 'beta'", "models/A.gguf", "letter case"]),
        (_file_order, ["model 'alpha'", "models/0.gguf", "code point order"]),
        (_dot_segment, ["model 'alpha'", "models/./a.gguf"]),
        (_parent_segment, ["model 'alpha'", "models/../a.gguf"]),
        (_hidden_segment, ["model 'alpha'", "models/.a.gguf"]),
        (_trained, ["model 'beta'", "trainedOnRecords is true", "refused"]),
    ],
    ids=lambda value: value.__name__ if callable(value) else "words",
)
def test_a_lock_that_breaks_a_rule_is_refused_naming_the_model_and_the_path(
    tmp_path: Path, mutate: Mutate, words: list[str]
) -> None:
    doc = _two(tmp_path)
    mutate(doc, tmp_path)
    message = _refused(lockkit.write(tmp_path, doc), "FLX-4108")
    for word in words:
        assert word in message, message


@pytest.mark.parametrize("written", ["1.0", "1e3", "2E+2", "10.5"])
def test_a_size_written_with_a_fraction_or_an_exponent_is_refused(
    tmp_path: Path, written: str
) -> None:
    doc = lockkit.document(lockkit.entry(tmp_path, "alpha", {"models/a.gguf": b"aa"}))
    text = json.dumps(doc, indent=2).replace('"size": 2', f'"size": {written}')
    path = tmp_path / "flux-model-lock.json"
    path.write_text(text, encoding="utf-8")
    message = _refused(path, "FLX-4108")
    assert "model 'alpha'" in message
    assert "models/0/files/0/size" in message
    assert written in message
    assert "plain integer" in message


@pytest.mark.parametrize(
    "text",
    [
        '{"formatVersion": "1-0-0", "formatVersion": "1-0-0"}',
        '{"formatVersion": NaN}',
        '{"formatVersion": Infinity}',
        "not json",
        "",
        "[]",
    ],
)
def test_a_lock_that_is_not_json_or_repeats_a_key_or_holds_nan_is_refused(
    tmp_path: Path, text: str
) -> None:
    path = tmp_path / "flux-model-lock.json"
    path.write_text(text, encoding="utf-8")
    _refused(path, "FLX-4108")


def test_a_repeated_key_inside_a_model_is_refused_and_named(tmp_path: Path) -> None:
    doc = lockkit.document(lockkit.entry(tmp_path, "alpha", {"models/a.gguf": b"aa"}))
    text = json.dumps(doc, indent=2).replace(
        '"provider": "Example Publisher"', '"provider": "a", "provider": "b"'
    )
    path = tmp_path / "flux-model-lock.json"
    path.write_text(text, encoding="utf-8")
    assert "'provider' is given twice" in _refused(path, "FLX-4108")


def test_a_lock_over_the_byte_cap_is_refused_unparsed(tmp_path: Path) -> None:
    path = tmp_path / "flux-model-lock.json"
    path.write_bytes(b" " * (model_lock.MAX_LOCK_BYTES + 1))
    assert "larger than" in _refused(path, "FLX-4108")


def test_a_missing_lock_is_refused_and_a_link_as_the_lock_is_refused(tmp_path: Path) -> None:
    assert "cannot be read" in _refused(tmp_path / "absent.json", "FLX-4108")
    lockkit.one_model_lock(tmp_path)
    (tmp_path / "link.json").symlink_to(tmp_path / "flux-model-lock.json")
    assert "cannot be read" in _refused(tmp_path / "link.json", "FLX-4108")


def test_a_wrong_digest_is_refused_naming_the_model(tmp_path: Path) -> None:
    doc = _two(tmp_path)
    doc["models"][1]["digest"] = "sha256:" + "0" * 64
    message = _refused(lockkit.write(tmp_path, doc), "FLX-4109")
    assert "model 'beta'" in message
    assert "digest of its files" in message


def test_a_schema_error_names_the_model_it_falls_in(tmp_path: Path) -> None:
    doc = _two(tmp_path)
    doc["models"][1]["format"] = "onnx"
    message = _refused(lockkit.write(tmp_path, doc), "FLX-4108")
    assert "model 'beta'" in message
    assert "/models/1/format" in message


def test_the_digest_of_a_model_is_the_sha256_of_its_canonical_files_and_not_its_files_own() -> None:
    files = [{"path": "models/a.gguf", "sha256": "ab" * 32, "size": 3}]
    digest = model_lock.files_digest(files)
    import hashlib

    expected = hashlib.sha256(
        b'[{"path":"models/a.gguf","sha256":"' + b"ab" * 32 + b'","size":3}]'
    ).hexdigest()
    assert digest == "sha256:" + expected
    assert digest != "sha256:" + "ab" * 32


def test_the_order_of_keys_in_a_file_entry_does_not_change_the_digest() -> None:
    one = [{"path": "a", "sha256": "0" * 64, "size": 1}]
    other = [{"size": 1, "sha256": "0" * 64, "path": "a"}]
    assert model_lock.files_digest(one) == model_lock.files_digest(other)
