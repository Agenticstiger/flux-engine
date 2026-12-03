# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim models lock`` and ``fluxsim models check``, through the engine's own parser."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from flux_engine.cli import build_parser
from flux_engine_agentic import lock as model_lock
from flux_engine_agentic.cli import run_models

pytestmark = pytest.mark.unit

DECLARATION: List[Tuple[str, str]] = [
    ("--source-uri", "https://example.org/models/alpha"),
    ("--revision", "v1"),
    ("--provider", "Example Publisher"),
    ("--licence", "open"),
    ("--spdx", "Apache-2.0"),
    ("--disclosure", "full"),
]


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> Tuple[int, str, str]:
    args = build_parser().parse_args(["models", *argv])
    status = run_models(args)
    captured = capsys.readouterr()
    return status, captured.out, captured.err


def lock_command(
    capsys: pytest.CaptureFixture[str], root: Path, files: List[str], *extra: str
) -> Tuple[int, str, str]:
    """``models lock`` with a full declaration; a flag in *extra* replaces the one it names."""
    given = set(extra)
    base = [item for pair in DECLARATION if pair[0] not in given for item in pair]
    return run(
        capsys,
        "lock",
        *files,
        "--lock",
        str(root / "flux-model-lock.json"),
        *extra,
        *base,
        "--not-trained-on-records",
    )


def put(root: Path, path: str, content: bytes) -> None:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)


def test_lock_then_check_passes_and_the_digest_is_the_specifications_rule(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    put(tmp_path, "models/alpha.gguf", b"alpha-weights")
    status, out, err = lock_command(
        capsys, tmp_path, [str(tmp_path / "models" / "alpha.gguf")], "--name", "alpha",
        "--parameters", "1B", "--quantization", "Q4_K_M",
    )  # fmt: skip
    assert (status, err) == (0, "")
    files = [
        {
            "path": "models/alpha.gguf",
            "sha256": hashlib.sha256(b"alpha-weights").hexdigest(),
            "size": 13,
        }
    ]
    digest = (
        "sha256:"
        + hashlib.sha256(
            json.dumps(files, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
    )
    assert out.startswith(f"alpha  {digest}\n")
    status, out, err = run(capsys, "check", "--lock", str(tmp_path / "flux-model-lock.json"))
    assert (status, err) == (0, "")
    assert "every check passed" in out
    assert "alpha" in out and digest in out and "unsigned" in out


def test_the_written_lock_has_the_specifications_order_indent_and_final_newline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    put(tmp_path, "models/b.gguf", b"bbb")
    put(tmp_path, "models/a.gguf", b"aaa")
    status = lock_command(
        capsys, tmp_path, [str(tmp_path / "models" / "b.gguf")], "--name", "beta"
    )[0]
    assert status == 0
    status = lock_command(
        capsys, tmp_path, [str(tmp_path / "models" / "a.gguf")], "--name", "alpha"
    )[0]
    assert status == 0
    text = (tmp_path / "flux-model-lock.json").read_text(encoding="utf-8")
    assert text.endswith("}\n") and not text.endswith("\n\n")
    document = json.loads(text)
    assert list(document) == ["_schemaURL", "formatVersion", "models"]
    assert [m["name"] for m in document["models"]] == ["alpha", "beta"]
    assert list(document["models"][0]) == [
        "name", "digest", "format", "files", "source", "provider", "licence", "trainingData",
    ]  # fmt: skip
    assert list(document["models"][0]["licence"]) == ["terms", "spdx", "name"]
    assert document["models"][0]["source"] == {
        "uri": "https://example.org/models/alpha",
        "revision": "v1",
    }
    assert '\n  "models": [\n    {\n      "name"' in text
    model_lock.read_lock(tmp_path / "flux-model-lock.json")


def test_two_files_need_a_format_and_a_gguf_file_alone_infers_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    put(tmp_path, "m/config.json", b"{}")
    put(tmp_path, "m/model.safetensors", b"tensors")
    files = [str(tmp_path / "m" / "config.json"), str(tmp_path / "m" / "model.safetensors")]
    status, _, err = lock_command(capsys, tmp_path, files, "--name", "st")
    assert status == 2 and "FLX-4112" in err and "cannot be inferred" in err
    assert not (tmp_path / "flux-model-lock.json").exists()
    status, _, err = lock_command(
        capsys, tmp_path, files, "--name", "st", "--format", "safetensors"
    )
    assert (status, err) == (0, "")
    lock = model_lock.read_lock(tmp_path / "flux-model-lock.json")
    assert lock.models[0].format == "safetensors"
    assert [f.path for f in lock.models[0].files] == ["m/config.json", "m/model.safetensors"]


@pytest.mark.parametrize(
    ("extra", "words"),
    [
        (["--licence", "open", "--spdx", "GPL-3.0-only"], ["--spdx"]),
        (["--licence", "custom"], ["--licence-uri"]),
    ],
)
def test_a_licence_that_does_not_agree_with_its_terms_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], extra: List[str], words: List[str]
) -> None:
    put(tmp_path, "m/a.gguf", b"a")
    status, _, err = run(
        capsys, "lock", str(tmp_path / "m" / "a.gguf"), "--lock", str(tmp_path / "l.json"),
        "--name", "a", "--source-uri", "https://example.org/a", "--no-revision",
        "--provider", "P", "--disclosure", "none", "--not-trained-on-records", *extra,
    )  # fmt: skip
    assert status == 2 and "FLX-4112" in err
    for word in words:
        assert word in err
    assert not (tmp_path / "l.json").exists()


def test_the_declaration_that_the_model_was_not_trained_on_the_records_is_required(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    put(tmp_path, "m/a.gguf", b"a")
    status, _, err = run(
        capsys, "lock", str(tmp_path / "m" / "a.gguf"), "--lock", str(tmp_path / "l.json"),
        "--name", "a", "--source-uri", "https://example.org/a", "--no-revision",
        "--provider", "P", "--licence", "open", "--spdx", "MIT", "--disclosure", "none",
    )  # fmt: skip
    assert status == 2 and "FLX-4112" in err
    assert "--not-trained-on-records" in err and "owner's declaration" in err
    assert not (tmp_path / "l.json").exists()


def test_a_file_outside_the_locks_directory_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    inside = tmp_path / "kit"
    put(inside, "m/a.gguf", b"a")
    put(tmp_path, "outside.gguf", b"o")
    for name in (str(tmp_path / "outside.gguf"), str(inside / ".." / "outside.gguf")):
        status, _, err = lock_command(capsys, inside, [name], "--name", "a")
        assert status == 2 and "FLX-4112" in err and "outside the lock's directory" in err
    assert not (inside / "flux-model-lock.json").exists()


def test_a_link_as_an_input_file_is_refused_and_nothing_is_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    put(tmp_path, "real.gguf", b"a")
    (tmp_path / "m").mkdir()
    (tmp_path / "m" / "a.gguf").symlink_to(tmp_path / "real.gguf")
    status, _, err = lock_command(capsys, tmp_path, [str(tmp_path / "m" / "a.gguf")], "--name", "a")
    assert status == 1 and "FLX-4109" in err and "model 'a'" in err and "is a link" in err
    assert not (tmp_path / "flux-model-lock.json").exists()


def test_a_name_already_in_the_lock_needs_replace(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    put(tmp_path, "m/a.gguf", b"first")
    file = str(tmp_path / "m" / "a.gguf")
    assert lock_command(capsys, tmp_path, [file], "--name", "alpha")[0] == 0
    before = (tmp_path / "flux-model-lock.json").read_text(encoding="utf-8")
    put(tmp_path, "m/a.gguf", b"second")
    status, _, err = lock_command(capsys, tmp_path, [file], "--name", "alpha")
    assert status == 2 and "FLX-4112" in err and "--replace" in err
    assert (tmp_path / "flux-model-lock.json").read_text(encoding="utf-8") == before
    status, out, _ = lock_command(capsys, tmp_path, [file], "--name", "alpha", "--replace")
    assert status == 0
    lock = model_lock.read_lock(tmp_path / "flux-model-lock.json")
    assert len(lock.models) == 1
    assert lock.models[0].files[0].sha256 == hashlib.sha256(b"second").hexdigest()
    assert lock.models[0].digest in out


def test_a_path_the_lock_already_names_is_refused_for_a_second_model(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    put(tmp_path, "m/a.gguf", b"a")
    file = str(tmp_path / "m" / "a.gguf")
    assert lock_command(capsys, tmp_path, [file], "--name", "alpha")[0] == 0
    status, _, err = lock_command(capsys, tmp_path, [file], "--name", "beta")
    assert status == 2 and "FLX-4112" in err and "named once in the whole lock" in err


def test_an_existing_lock_that_is_not_valid_is_not_added_to(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    put(tmp_path, "m/a.gguf", b"a")
    (tmp_path / "flux-model-lock.json").write_text("{}", encoding="utf-8")
    status, _, err = lock_command(capsys, tmp_path, [str(tmp_path / "m" / "a.gguf")], "--name", "a")
    assert status == 1 and "FLX-4108" in err
    assert (tmp_path / "flux-model-lock.json").read_text(encoding="utf-8") == "{}"


def _custom_and_open(root: Path, capsys: pytest.CaptureFixture[str]) -> Path:
    put(root, "m/open.gguf", b"o" * 40)
    put(root, "m/custom.gguf", b"c")
    assert lock_command(capsys, root, [str(root / "m" / "open.gguf")], "--name", "open-model",
                        "--disclosure", "partial")[0] == 0  # fmt: skip
    status, _, err = run(
        capsys, "lock", str(root / "m" / "custom.gguf"), "--lock", str(root / "flux-model-lock.json"),
        "--name", "custom-model", "--source-uri", "https://example.org/c", "--no-revision",
        "--provider", "P", "--licence", "custom", "--licence-uri", "https://example.org/terms",
        "--disclosure", "full", "--not-trained-on-records",
    )  # fmt: skip
    assert (status, err) == (0, "")
    return root / "flux-model-lock.json"


def test_check_orders_by_terms_first_and_labels_custom_terms_with_their_address(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lock = _custom_and_open(tmp_path, capsys)
    status, out, err = run(capsys, "check", "--lock", str(lock))
    assert (status, err) == (0, "")
    lines = [
        line for line in out.splitlines() if line.startswith("  1.") or line.startswith("  2.")
    ]
    assert "open-model" in lines[0] and "terms open (Apache-2.0)" in lines[0]
    assert "custom-model" in lines[1]
    assert "custom, labelled so and never the default" in lines[1]
    assert "terms at https://example.org/terms" in lines[1]
    assert "default: open-model" in out


def test_a_lock_with_only_custom_terms_names_no_default(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    put(tmp_path, "m/c.gguf", b"c")
    status, _, err = run(
        capsys, "lock", str(tmp_path / "m" / "c.gguf"), "--lock", str(tmp_path / "flux-model-lock.json"),
        "--name", "c", "--source-uri", "https://example.org/c", "--no-revision", "--provider", "P",
        "--licence", "custom", "--licence-uri", "https://example.org/terms", "--disclosure", "full",
        "--not-trained-on-records",
    )  # fmt: skip
    assert (status, err) == (0, "")
    _, out, _ = run(capsys, "check", "--lock", str(tmp_path / "flux-model-lock.json"))
    assert "default: none; a model with custom terms is never the default" in out


def test_check_with_a_model_prints_that_model_or_refuses_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lock = _custom_and_open(tmp_path, capsys)
    chosen = model_lock.read_lock(lock).models[0]
    status, out, _ = run(
        capsys, "check", "--lock", str(lock), "--model", f"local/{chosen.name}@{chosen.digest}"
    )
    assert status == 0 and f"resolved local/{chosen.name}@{chosen.digest}" in out
    status, out, err = run(
        capsys, "check", "--lock", str(lock), "--model", "local/nothing@sha256:" + "0" * 64
    )
    assert status == 1 and out == "" and "FLX-4111" in err


def test_check_refuses_with_exit_one_and_names_the_model_and_the_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lock = _custom_and_open(tmp_path, capsys)
    (tmp_path / "m" / "open.gguf").write_bytes(b"p" * 40)
    status, out, err = run(capsys, "check", "--lock", str(lock))
    assert status == 1 and out == ""
    assert "FLX-4109" in err and "model 'open-model'" in err and "m/open.gguf" in err


def test_check_without_a_lock_refuses(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    status, _, err = run(capsys, "check", "--lock", str(tmp_path / "absent.json"))
    assert status == 1 and "FLX-4108" in err


def test_check_in_json_is_a_document_and_a_refusal_is_one_too(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lock = _custom_and_open(tmp_path, capsys)
    status, out, _ = run(capsys, "check", "--lock", str(lock), "--json")
    envelope: Dict[str, Any] = json.loads(out)
    document = envelope["artifacts"]
    assert status == 0 and envelope["ok"] is True and envelope["error"] is None
    assert [m["name"] for m in document["models"]] == ["open-model", "custom-model"]
    assert document["models"][1]["terms"] == "custom"
    assert document["models"][1]["licenceUri"] == "https://example.org/terms"
    assert document["default"] == "open-model"
    assert document["signatures"] == "not checked"
    (tmp_path / "m" / "custom.gguf").unlink()
    status, out, err = run(capsys, "check", "--lock", str(lock), "--json")
    refused = json.loads(out)
    assert status == 1 and refused["ok"] is False and refused["error"]["code"] == "FLX-4109"
    assert refused["exitCode"] == 1 and "FLX-4109" in err


def test_check_in_json_has_the_envelope_every_other_command_has(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from flux_engine.cli import main

    lock = _custom_and_open(tmp_path, capsys)
    _, out, _ = run(capsys, "check", "--lock", str(lock), "--json")
    mine = json.loads(out)
    main(["--json", "plugins"])
    other = json.loads(capsys.readouterr().out)
    assert sorted(mine) == sorted(other)
    assert mine["stage"] == "models-check" and mine["formatVersion"] == other["formatVersion"]


def test_the_signature_of_a_locked_model_is_reported_and_not_checked(
    capsys: pytest.CaptureFixture[str],
) -> None:
    spec = Path(__file__).resolve().parents[3] / "docs" / "spec"
    status, out, err = run(capsys, "check", "--lock", str(spec / "model-lock-1-0-example.json"))
    # the example names files that do not exist here: refused, never reported as a pass
    assert status == 1 and "FLX-4109" in err and out == ""
    lock = model_lock.read_lock(spec / "model-lock-1-0-example.json")
    assert {m.name: model_lock.signature_status(m) for m in lock.models} == {
        "granite-4.0-micro": "unsigned",
        "olmo-2-1b-instruct": "signed, signature not checked",
    }
