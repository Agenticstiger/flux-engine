# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Input a lock, a claim or a command line can hold that must be refused with the right code.

Nesting too deep to walk, a string no encoding can write, a directory that cannot be written
to, and the check a link gets on a platform whose ``os.path`` has no ``isjunction``.
"""

from __future__ import annotations

import base64
import json
import os
import stat
from pathlib import Path
from typing import Any, Tuple

import lockkit
import pytest

from flux_engine.cli import build_parser
from flux_engine.concordance.record import Ed25519Signer
from flux_engine.core.errors import FluxError
from flux_engine_agentic import claim as training_claim
from flux_engine_agentic import lock as model_lock
from flux_engine_agentic import mlbom
from flux_engine_agentic.cli import run_models

pytestmark = pytest.mark.unit

DEPTHS = [1100, 3000, 10000]
SEED = bytes(range(32))


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> Tuple[int, str, str]:
    status = run_models(build_parser().parse_args(["models", *argv]))
    captured = capsys.readouterr()
    return status, captured.out, captured.err


def _nested(depth: int) -> str:
    return "[" * depth + "0" + "]" * depth


def _refusal_code(call: Any) -> Tuple[str, str]:
    with pytest.raises(FluxError) as raised:
        call()
    return raised.value.code.code, str(raised.value)


# ------------------------------------------------------------------------ deep nesting


@pytest.mark.parametrize("depth", DEPTHS)
def test_a_lock_nested_too_deep_is_refused_as_a_lock(tmp_path: Path, depth: int) -> None:
    lockkit.one_model_lock(tmp_path)
    text = (tmp_path / "flux-model-lock.json").read_text(encoding="utf-8")
    deep = text.rstrip().rstrip("}") + ',"extra":' + _nested(depth) + "}"
    (tmp_path / "flux-model-lock.json").write_text(deep, encoding="utf-8")
    code, _ = _refusal_code(lambda: model_lock.read_lock(tmp_path / "flux-model-lock.json"))
    assert code == "FLX-4108"


@pytest.mark.parametrize("depth", DEPTHS)
def test_the_fraction_walk_does_not_recurse(depth: int) -> None:
    document: Any = 0
    for _ in range(depth):
        document = [document]
    assert model_lock.fraction_problems(document) == []


@pytest.mark.parametrize("depth", DEPTHS)
def test_a_claim_envelope_nested_too_deep_is_refused_as_a_claim(tmp_path: Path, depth: int) -> None:
    lockkit.one_model_lock(tmp_path)
    lock = model_lock.read_lock(tmp_path / "flux-model-lock.json")
    path = tmp_path / "claim.json"
    path.write_text('{"payloadType":' + _nested(depth) + "}", encoding="utf-8")
    code, _ = _refusal_code(lambda: training_claim.read_claim(path, lock, [b"k" * 32]))
    assert code == "FLX-4114"


@pytest.mark.parametrize("depth", DEPTHS)
def test_a_signed_payload_nested_too_deep_is_refused_as_a_claim(tmp_path: Path, depth: int) -> None:
    lockkit.one_model_lock(tmp_path)
    lock = model_lock.read_lock(tmp_path / "flux-model-lock.json")
    signer = Ed25519Signer(private_key=SEED, key_id="owner")
    body = ('{"deep":' + _nested(depth) + "}").encode()
    envelope = {
        "payloadType": training_claim.PAYLOAD_TYPE,
        "payload": base64.b64encode(body).decode("ascii"),
        "signatures": [
            {
                "keyid": "owner",
                "sig": signer.sign(training_claim.pae(training_claim.PAYLOAD_TYPE, body)),
            }
        ],
    }
    path = tmp_path / "claim.json"
    path.write_text(json.dumps(envelope), encoding="utf-8")
    code, _ = _refusal_code(lambda: training_claim.read_claim(path, lock, [signer.public_key]))
    assert code == "FLX-4114"


# ------------------------------------------------------------ strings no encoding can write


def test_a_lock_holding_a_lone_surrogate_is_refused(tmp_path: Path) -> None:
    lockkit.one_model_lock(tmp_path)
    path = tmp_path / "flux-model-lock.json"
    text = path.read_text(encoding="utf-8").replace("Example Publisher", "\\ud800x")
    path.write_text(text, encoding="utf-8")
    code, message = _refusal_code(lambda: model_lock.read_lock(path))
    assert code == "FLX-4108" and "surrogate" in message


def test_models_lock_refuses_an_argument_no_encoding_can_write(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "m.gguf").write_bytes(b"w")
    status, out, err = run(
        capsys,
        "lock",
        str(tmp_path / "m.gguf"),
        "--lock",
        str(tmp_path / "flux-model-lock.json"),
        "--name",
        "m",
        "--source-uri",
        "https://example.org/m",
        "--no-revision",
        "--provider",
        "\udcff",
        "--licence",
        "open",
        "--spdx",
        "MIT",
        "--disclosure",
        "full",
        "--not-trained-on-records",
    )
    assert status == 2 and out == ""
    assert "FLX-4112" in err and "--provider" in err
    assert not (tmp_path / "flux-model-lock.json").exists()


def test_a_claim_statement_with_a_lone_surrogate_is_refused_not_raised(tmp_path: Path) -> None:
    lockkit.one_model_lock(tmp_path)
    lock = model_lock.read_lock(tmp_path / "flux-model-lock.json")
    code, _ = _refusal_code(
        lambda: training_claim.build_statement(
            list(lock.models), owner="\udcff", records="r", stated_at="2026-12-03T09:00:00Z"
        )
    )
    assert code == "FLX-4114"


def test_the_bom_writer_refuses_a_document_it_cannot_encode(tmp_path: Path) -> None:
    bom = {"bomFormat": "CycloneDX", "components": [{"name": "\udcff"}]}
    code, _ = _refusal_code(lambda: mlbom.write_bom(tmp_path / "bom.json", bom, replace=False))
    assert code == "FLX-4112"
    assert not (tmp_path / "bom.json").exists()


# ----------------------------------------------------------------- writers and the OS


def _read_only_directory(tmp_path: Path) -> Path:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("a directory is writable by root whatever its mode")
    directory = tmp_path / "locked"
    directory.mkdir()
    directory.chmod(0o500)
    return directory


def _restore(directory: Path) -> None:
    directory.chmod(stat.S_IRWXU)


def test_write_lock_names_the_path_when_the_directory_cannot_be_written(tmp_path: Path) -> None:
    directory = _read_only_directory(tmp_path)
    try:
        entry = lockkit.entry(tmp_path, "alpha", {"models/alpha.gguf": b"w"})
        code, message = _refusal_code(
            lambda: model_lock.write_lock(directory / "flux-model-lock.json", entry, replace=False)
        )
    finally:
        _restore(directory)
    assert code == "FLX-4112" and "flux-model-lock.json" in message


def test_write_bom_names_the_path_when_the_directory_cannot_be_written(tmp_path: Path) -> None:
    directory = _read_only_directory(tmp_path)
    try:
        code, message = _refusal_code(
            lambda: mlbom.write_bom(directory / "bom.json", {"a": 1}, replace=False)
        )
    finally:
        _restore(directory)
    assert code == "FLX-4112" and "bom.json" in message


def test_write_claim_names_the_path_when_the_directory_cannot_be_written(tmp_path: Path) -> None:
    directory = _read_only_directory(tmp_path)
    try:
        code, message = _refusal_code(
            lambda: training_claim.write_claim(directory / "claim.json", {"a": 1})
        )
    finally:
        _restore(directory)
    assert code == "FLX-4114" and "claim.json" in message


def test_the_commands_report_an_unwritable_directory_and_not_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = _read_only_directory(tmp_path)
    source = tmp_path / "src"
    source.mkdir()
    lockkit.one_model_lock(source)
    lock = str(source / "flux-model-lock.json")
    digest = model_lock.read_lock(lock).models[0].digest
    try:
        status, _, err = run(
            capsys,
            "bom",
            "--lock",
            lock,
            "--model",
            f"local/alpha@{digest}",
            "--out",
            str(directory / "bom.json"),
        )
        assert status == 1 and "FLX-4112" in err and "bom.json" in err
        (tmp_path / "owner.key").write_bytes(SEED)
        status, _, err = run(
            capsys,
            "claim",
            "--lock",
            lock,
            "--model",
            f"local/alpha@{digest}",
            "--owner",
            "o",
            "--records",
            "r",
            "--signing-key",
            str(tmp_path / "owner.key"),
            "--key-id",
            "k",
            "--out",
            str(directory / "claim.json"),
        )
        assert status == 1 and "FLX-4114" in err and "claim.json" in err
    finally:
        _restore(directory)


# --------------------------------------------------------------------- junctions on 3.11


class _Info:
    def __init__(self, mode: int, attributes: int) -> None:
        self.st_mode = mode
        self.st_file_attributes = attributes


def test_a_reparse_point_is_a_link_whatever_os_path_offers() -> None:
    plain = _Info(stat.S_IFDIR, 0x10)
    point = _Info(stat.S_IFDIR, 0x10 | 0x400)
    assert model_lock.is_reparse_point(plain) is False
    assert model_lock.is_reparse_point(point) is True
    assert model_lock.is_reparse_point(object()) is False
    from flux_engine_agentic import kit_check

    assert kit_check.is_reparse_point(plain) is False
    assert kit_check.is_reparse_point(point) is True
    assert kit_check.is_reparse_point(object()) is False


def test_the_lstat_walk_refuses_a_reparse_point(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "models").mkdir()
    (tmp_path / "models/a.gguf").write_bytes(b"w")
    real = os.lstat

    def lstat(path: Any, *args: Any, **kwargs: Any) -> Any:
        info = real(path, *args, **kwargs)
        if str(path).endswith("models"):
            return _Info(info.st_mode, 0x400)
        return info

    monkeypatch.setattr(os, "lstat", lstat)
    with pytest.raises(model_lock._Unsafe) as raised:
        model_lock._open_below_lstat(tmp_path, ["models", "a.gguf"])
    assert "is a link" in str(raised.value)


@pytest.mark.parametrize("constant", ["Infinity", "-Infinity", "NaN"])
def test_a_signed_payload_holding_a_non_finite_number_is_refused(
    tmp_path: Path, constant: str
) -> None:
    lockkit.one_model_lock(tmp_path)
    lock = model_lock.read_lock(tmp_path / "flux-model-lock.json")
    signer = Ed25519Signer(private_key=SEED, key_id="owner")
    body = ('{"predicate":{"trainedOnRecords":false,"x":' + constant + "}}").encode()
    envelope = {
        "payloadType": training_claim.PAYLOAD_TYPE,
        "payload": base64.b64encode(body).decode("ascii"),
        "signatures": [
            {
                "keyid": "owner",
                "sig": signer.sign(training_claim.pae(training_claim.PAYLOAD_TYPE, body)),
            }
        ],
    }
    path = tmp_path / "claim.json"
    path.write_text(json.dumps(envelope), encoding="utf-8")
    code, message = _refusal_code(
        lambda: training_claim.read_claim(path, lock, [signer.public_key])
    )
    assert code == "FLX-4114" and constant in message
