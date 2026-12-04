# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The kit's own checker, ``verify_kit.py``: each way a kit can fail, and the order it checks in."""

from __future__ import annotations

import copy
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict

import kitkit
import pytest

from flux_engine_agentic import kit_check

pytestmark = pytest.mark.unit

Mutation = Callable[[Dict[str, Any]], None]


@pytest.fixture
def kit(tmp_path: Path) -> Path:
    return kitkit.hand_kit(tmp_path)


def manifest(kit: Path) -> Dict[str, Any]:
    loaded = json.loads((kit / "KIT.json").read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def save(kit: Path, document: Dict[str, Any]) -> None:
    (kit / "KIT.json").write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")


def refresh(kit: Path, *paths: str) -> None:
    """Make the manifest's size and sha256 of *paths* the files' own, so one fault stands alone."""
    document = manifest(kit)
    for entry in document["files"]:
        if entry["path"] in paths:
            data = (kit / entry["path"]).read_bytes()
            entry["size"] = len(data)
            entry["sha256"] = hashlib.sha256(data).hexdigest()
    save(kit, document)


def failures(kit: Path) -> str:
    return "\n".join(kit_check.check_kit(str(kit)))


def test_the_hand_made_kit_passes(kit: Path) -> None:
    assert kit_check.check_kit(str(kit)) == []


def test_the_checker_runs_alone_from_outside_the_kit_with_an_isolated_interpreter(
    kit: Path, tmp_path: Path
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    done = subprocess.run(
        [sys.executable, "-I", str(kit / "verify_kit.py"), str(kit)],
        cwd=elsewhere,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "every check passed" in done.stdout


def test_the_checker_prints_each_failure_by_path_and_exits_non_zero(kit: Path) -> None:
    (kit / "models/alpha.gguf").write_bytes(b"weights-other")
    (kit / "stray.txt").write_text("x", encoding="utf-8")
    done = subprocess.run(
        [sys.executable, "-I", str(kit / "verify_kit.py"), str(kit)],
        cwd=kit.parent,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 1
    assert "models/alpha.gguf" in done.stdout + done.stderr
    assert "stray.txt" in done.stdout + done.stderr


def test_the_checker_needs_a_kit_directory_argument() -> None:
    assert kit_check.main([]) == 2
    assert kit_check.main(["a", "b"]) == 2


def test_an_unlisted_file_is_refused(kit: Path) -> None:
    (kit / "models/extra.bin").write_bytes(b"x")
    text = failures(kit)
    assert "models/extra.bin" in text and "not listed" in text


def test_an_unlisted_file_at_the_root_and_in_a_new_directory_is_refused(kit: Path) -> None:
    (kit / "notes.txt").write_text("x", encoding="utf-8")
    (kit / "tools").mkdir()
    (kit / "tools/run.py").write_text("x", encoding="utf-8")
    text = failures(kit)
    assert "notes.txt" in text and "tools/run.py" in text


def test_a_listed_file_that_is_a_link_is_refused(kit: Path, tmp_path: Path) -> None:
    target = tmp_path / "outside.gguf"
    shutil.copyfile(kit / "models/alpha.gguf", target)
    (kit / "models/alpha.gguf").unlink()
    (kit / "models/alpha.gguf").symlink_to(target)
    text = failures(kit)
    assert "models/alpha.gguf" in text and "link" in text


def test_a_listed_file_below_a_directory_that_is_a_link_is_refused(
    kit: Path, tmp_path: Path
) -> None:
    moved = tmp_path / "moved-models"
    shutil.copytree(kit / "models", moved)
    shutil.rmtree(kit / "models")
    (kit / "models").symlink_to(moved, target_is_directory=True)
    text = failures(kit)
    assert "models" in text and "link" in text


def test_an_unlisted_link_is_refused_even_when_it_points_inside_the_kit(kit: Path) -> None:
    (kit / "alias.gguf").symlink_to(kit / "models/alpha.gguf")
    text = failures(kit)
    assert "alias.gguf" in text and "link" in text


def test_a_link_to_a_directory_is_refused(kit: Path, tmp_path: Path) -> None:
    (kit / "spare").symlink_to(tmp_path, target_is_directory=True)
    text = failures(kit)
    assert "spare" in text and "link" in text


def test_a_missing_file_is_refused(kit: Path) -> None:
    (kit / "runtime/server").unlink()
    text = failures(kit)
    assert "runtime/server" in text and "missing" in text


def test_a_wrong_size_is_refused(kit: Path) -> None:
    with (kit / "models/alpha.gguf").open("ab") as stream:
        stream.write(b"+")
    text = failures(kit)
    assert "models/alpha.gguf" in text and "bytes" in text


def test_a_wrong_sha256_is_refused(kit: Path) -> None:
    data = (kit / "models/alpha.gguf").read_bytes()
    (kit / "models/alpha.gguf").write_bytes(bytes([data[0] ^ 1]) + data[1:])
    text = failures(kit)
    assert "models/alpha.gguf" in text and "sha256" in text


def test_a_file_that_is_a_directory_is_refused(kit: Path) -> None:
    (kit / "runtime/server").unlink()
    (kit / "runtime/server").mkdir()
    text = failures(kit)
    assert "runtime/server" in text


def test_paths_out_of_order_are_refused(kit: Path) -> None:
    document = manifest(kit)
    files = document["files"]
    files[1], files[2] = files[2], files[1]
    save(kit, document)
    text = failures(kit)
    assert "code point order" in text


def test_a_repeated_path_is_refused(kit: Path) -> None:
    document = manifest(kit)
    document["files"].insert(1, copy.deepcopy(document["files"][1]))
    save(kit, document)
    assert "more than once" in failures(kit)


def test_two_paths_that_differ_only_in_letter_case_are_refused(kit: Path) -> None:
    document = manifest(kit)
    entry = copy.deepcopy(
        next(item for item in document["files"] if item["path"] == "models/alpha.gguf")
    )
    entry["path"] = "models/Alpha.gguf"
    document["files"].append(entry)
    document["files"].sort(key=lambda item: item["path"])
    save(kit, document)
    assert "letter case" in failures(kit)


@pytest.mark.parametrize(
    "path",
    [
        "../outside.gguf",
        "models/../../outside.gguf",
        "/etc/passwd",
        "models//alpha.gguf",
        "models/./alpha.gguf",
        "models\\alpha.gguf",
        ".hidden/x",
        "models/.hidden",
        "models/" + "a" * 129,
        "a/b/c/d/e/f/g/h/i",
    ],
)
def test_a_path_the_rule_does_not_allow_or_that_leaves_the_kit_is_refused_before_a_file_is_opened(
    kit: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    document = manifest(kit)
    document["files"][2]["path"] = path
    save(kit, document)

    def opened(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("a file was opened before the manifest was checked")

    monkeypatch.setattr(kit_check, "_hash_below", opened)
    monkeypatch.setattr(kit_check, "_scan", opened)
    text = failures(kit)
    assert "path" in text


@pytest.mark.parametrize(
    ("path", "role"),
    [
        ("models/alpha.gguf", "runtime"),
        ("models/alpha.gguf", "signature"),
        ("runtime/server", "model"),
        ("signatures/alpha.sig", "model"),
        ("flux-model-lock.json", "model"),
        ("verify_kit.py", "lock"),
        ("wheelhouse/requirements.txt", "wheel"),
        ("models/alpha.gguf", "verifier"),
        ("models/alpha.gguf", "requirements"),
        ("models/alpha.gguf", "lock"),
        ("models/alpha.gguf", "wheel"),
    ],
)
def test_a_role_in_the_wrong_place_is_refused(kit: Path, path: str, role: str) -> None:
    document = manifest(kit)
    next(item for item in document["files"] if item["path"] == path)["role"] = role
    save(kit, document)
    text = failures(kit)
    assert path in text and role in text


def test_a_wheel_that_requirements_do_not_name_is_refused(kit: Path) -> None:
    requirements = kit / "wheelhouse/requirements.txt"
    text = requirements.read_text(encoding="utf-8")
    start = text.index("example-dep")
    end = text.index("flux-engine-agentic")
    requirements.write_text(text[:start] + text[end:], encoding="utf-8")
    refresh(kit, "wheelhouse/requirements.txt")
    found = failures(kit)
    assert "example_dep-1.2.3-py3-none-any.whl" in found and "requirements.txt" in found


def test_a_wheel_whose_hash_is_not_the_pinned_one_is_refused(kit: Path) -> None:
    requirements = kit / "wheelhouse/requirements.txt"
    text = requirements.read_text(encoding="utf-8")
    first = text.index("--hash=sha256:") + len("--hash=sha256:")
    other = "0" if text[first] != "0" else "1"
    requirements.write_text(text[:first] + other + text[first + 1 :], encoding="utf-8")
    refresh(kit, "wheelhouse/requirements.txt")
    assert "pinned" in failures(kit)


def test_a_requirement_without_a_hash_or_a_pin_is_refused(kit: Path) -> None:
    requirements = kit / "wheelhouse/requirements.txt"
    requirements.write_text(
        requirements.read_text(encoding="utf-8") + "left-over\n", encoding="utf-8"
    )
    refresh(kit, "wheelhouse/requirements.txt")
    assert "requirements.txt" in failures(kit)


def test_a_requirement_with_no_wheel_is_refused(kit: Path) -> None:
    requirements = kit / "wheelhouse/requirements.txt"
    requirements.write_text(
        requirements.read_text(encoding="utf-8")
        + "unlisted-dep==1.0.0 --hash=sha256:"
        + "a" * 64
        + "\n",
        encoding="utf-8",
    )
    refresh(kit, "wheelhouse/requirements.txt")
    assert "unlisted-dep" in failures(kit)


def test_a_lock_file_listed_with_another_sha256_is_refused(kit: Path) -> None:
    document = manifest(kit)
    entry = next(item for item in document["files"] if item["path"] == "models/alpha.gguf")
    (kit / "models/alpha.gguf").write_bytes(b"weights-other")
    entry["size"] = len(b"weights-other")
    entry["sha256"] = hashlib.sha256(b"weights-other").hexdigest()
    save(kit, document)
    text = failures(kit)
    assert "models/alpha.gguf" in text and "lock" in text


def test_a_file_the_lock_names_that_the_manifest_does_not_list_is_refused(kit: Path) -> None:
    document = manifest(kit)
    document["files"] = [i for i in document["files"] if i["path"] != "signatures/alpha.sig"]
    save(kit, document)
    text = failures(kit)
    assert "signatures/alpha.sig" in text


def test_a_model_listed_where_there_is_no_lock_is_refused(kit: Path) -> None:
    document = manifest(kit)
    document["files"] = [i for i in document["files"] if i["role"] != "lock"]
    save(kit, document)
    (kit / "flux-model-lock.json").unlink()
    text = failures(kit)
    assert "lock" in text


def test_a_lock_that_is_not_json_is_refused(kit: Path) -> None:
    (kit / "flux-model-lock.json").write_text("{", encoding="utf-8")
    refresh(kit, "flux-model-lock.json")
    assert "flux-model-lock.json" in failures(kit)


@pytest.mark.parametrize(
    "text", ["", "[]", "{", '{"a": 1, "a": 2}', "NaN", '{"files": 1.5}', "﻿{}"]
)
def test_a_manifest_that_is_not_strict_json_is_refused(kit: Path, text: str) -> None:
    (kit / "KIT.json").write_text(text, encoding="utf-8")
    assert "KIT.json" in failures(kit)


def test_a_manifest_that_is_not_there_or_is_a_link_is_refused(kit: Path, tmp_path: Path) -> None:
    moved = tmp_path / "moved.json"
    shutil.move(str(kit / "KIT.json"), moved)
    assert "KIT.json" in failures(kit)
    (kit / "KIT.json").symlink_to(moved)
    assert "link" in failures(kit)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(extra=1),
        lambda d: d.update(formatVersion="2-0-0"),
        lambda d: d.update(_schemaURL="https://example.org/x"),
        lambda d: d["distributions"].reverse(),
        lambda d: d["distributions"].pop(),
        lambda d: d["distributions"][0].update(version="x"),
        lambda d: d["python"].update(version="2.7"),
        lambda d: d["python"].update(platform="Linux"),
        lambda d: d["files"][0].update(size=True),
        lambda d: d["files"][0].update(size=0),
        lambda d: d["files"][0].update(sha256="ABC"),
        lambda d: d["files"][0].update(role="other"),
        lambda d: d["files"][0].update(extra=1),
        lambda d: d["files"][0].pop("sha256"),
        lambda d: d.update(files=d["files"][:2]),
    ],
)
def test_a_manifest_that_does_not_follow_the_format_is_refused(kit: Path, mutate: Mutation) -> None:
    document = manifest(kit)
    mutate(document)
    save(kit, document)
    assert "KIT.json" in failures(kit)


def test_a_distribution_without_its_wheel_is_refused(kit: Path) -> None:
    document = manifest(kit)
    document["distributions"][0]["version"] = "9.9.9"
    save(kit, document)
    assert "flux-engine-agentic" in failures(kit)


def test_a_wheel_file_may_not_be_named_in_a_directory_below_wheelhouse(kit: Path) -> None:
    document = manifest(kit)
    entry = next(i for i in document["files"] if i["role"] == "wheel")
    entry["path"] = "wheelhouse/sub/" + entry["path"].split("/")[-1]
    document["files"].sort(key=lambda item: item["path"])
    save(kit, document)
    assert "wheel" in failures(kit)


def test_a_file_listed_as_a_directory_of_another_is_refused(kit: Path) -> None:
    document = manifest(kit)
    entry = copy.deepcopy(
        next(item for item in document["files"] if item["path"] == "models/alpha.gguf")
    )
    entry["path"] = "models/alpha.gguf/inner"
    document["files"].append(entry)
    document["files"].sort(key=lambda item: item["path"])
    save(kit, document)
    assert "alpha.gguf" in failures(kit)


def test_a_file_is_read_in_chunks_and_never_past_its_size(
    kit: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(kit_check, "_CHUNK", 4)
    assert kit_check.check_kit(str(kit)) == []
    with (kit / "models/alpha.gguf").open("ab") as stream:
        stream.write(b"+" * 50)
    assert "models/alpha.gguf" in failures(kit)
