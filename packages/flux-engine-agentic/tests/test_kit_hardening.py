# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The kit builder and checker where pip is a stand-in: what is asked of pip, and of what it leaves."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import kitkit
import lockkit
import pytest

from flux_engine_agentic import kit, kit_check
from flux_engine_agentic import lock as model_lock

pytestmark = pytest.mark.unit

Behaviour = Callable[[List[str], Dict[str, Any]], "subprocess.CompletedProcess[str]"]


class FakePip:
    """Stands where ``subprocess.run`` does for the one ``pip download`` a build makes."""

    def __init__(self, links: Path, behaviour: Optional[Behaviour] = None) -> None:
        self.links = links
        self.behaviour = behaviour
        self.calls: List[List[str]] = []
        self.kwargs: List[Dict[str, Any]] = []

    def __call__(self, command: List[str], **kwargs: Any) -> "subprocess.CompletedProcess[str]":
        self.calls.append(list(command))
        self.kwargs.append(kwargs)
        if self.behaviour is not None:
            return self.behaviour(command, kwargs)
        wheelhouse = Path(command[command.index("-d") + 1])
        for wheel in self.links.glob("*.whl"):
            shutil.copyfile(wheel, wheelhouse / wheel.name)
        return subprocess.CompletedProcess(command, 0, "", "")


def _install(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, behaviour: Optional[Behaviour] = None
) -> FakePip:
    links = tmp_path / "links"
    kitkit.requirements_file(tmp_path, links)
    fake = FakePip(links, behaviour)
    monkeypatch.setattr(kit.subprocess, "run", fake)
    return fake


def _build(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    *,
    lock: Optional[Path] = None,
    find_links: bool = True,
) -> Any:
    requirements = tmp_path / "requirements.txt"
    out = tmp_path / "kit"
    argv = kitkit.build_argv(
        out, requirements, lock=lock, find_links=tmp_path / "links" if find_links else None
    )
    status = kitkit.run(argv)
    captured = capsys.readouterr()
    return status, out, captured.out, captured.err


# ------------------------------------------------------------------ PEP 440 equality


@pytest.mark.parametrize(
    ("left", "right", "equal"),
    [
        ("0.14", "0.14.0", True),
        ("2.0", "2.0.0", True),
        ("1.0rc1", "1.0RC1", True),
        ("1.0rc1", "1.0-rc.1", True),
        ("1.0c1", "1.0rc1", True),
        ("v1.0", "1.0", True),
        ("1.0.post1", "1.0-1", True),
        ("1.0+Local.1", "1.0+local_1", True),
        ("1.0", "1.0.post1", False),
        ("1!1.0", "1.0", False),
        ("1.0", "1.0+local", False),
        ("1.0a1", "1.0b1", False),
        ("1.0", "1.0.1", False),
    ],
)
def test_versions_are_compared_as_pep_440_does(left: str, right: str, equal: bool) -> None:
    assert (kit_check.version_key(left) == kit_check.version_key(right)) is equal


def test_the_checker_takes_a_pin_that_is_a_shorter_spelling_of_the_wheels_version(
    tmp_path: Path,
) -> None:
    root = kitkit.hand_kit(tmp_path)
    path = root / "wheelhouse/requirements.txt"
    path.write_text(path.read_text(encoding="utf-8").replace("==0.14.0", "==0.14"), "utf-8")
    _refresh(root, "wheelhouse/requirements.txt")
    assert kit_check.check_kit(str(root)) == []


def test_the_builder_takes_a_pin_that_is_a_shorter_spelling_of_the_wheels_version(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(monkeypatch, tmp_path)
    requirements = tmp_path / "requirements.txt"
    requirements.write_text(
        requirements.read_text(encoding="utf-8").replace("==0.14.0", "==0.14"), "utf-8"
    )
    status, out, _, err = _build(tmp_path, capsys)
    assert status == 0, err
    assert kit_check.check_kit(str(out)) == []


# ------------------------------------------------------------------ what pip is asked


def test_pip_receives_the_environment_of_the_caller_unchanged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _install(monkeypatch, tmp_path)
    assert _build(tmp_path, capsys)[0] == 0
    assert "env" not in fake.kwargs[0] and fake.kwargs[0]["stdin"] == subprocess.DEVNULL


def test_without_find_links_pip_is_told_neither_to_skip_the_index_nor_where_to_look(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _install(monkeypatch, tmp_path)
    assert _build(tmp_path, capsys, find_links=False)[0] == 0
    assert "--no-index" not in fake.calls[0] and "--find-links" not in fake.calls[0]
    assert "--require-hashes" in fake.calls[0]
    fake_with = _install(monkeypatch, tmp_path)
    shutil.rmtree(tmp_path / "kit")
    assert _build(tmp_path, capsys)[0] == 0
    assert "--no-index" in fake_with.calls[0] and "--find-links" in fake_with.calls[0]


def test_a_pip_that_times_out_is_a_refusal_and_leaves_no_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def expire(command: List[str], kwargs: Dict[str, Any]) -> Any:
        raise subprocess.TimeoutExpired(command, 1)

    _install(monkeypatch, tmp_path, expire)
    status, out, _, err = _build(tmp_path, capsys)
    assert status == 1 and "FLX-4115" in err and "did not finish" in err
    assert not out.exists()


def test_a_wheel_pip_leaves_with_other_bytes_than_the_pinned_hash_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def other_bytes(command: List[str], kwargs: Dict[str, Any]) -> Any:
        wheelhouse = Path(command[command.index("-d") + 1])
        for wheel in (tmp_path / "links").glob("*.whl"):
            (wheelhouse / wheel.name).write_bytes(wheel.read_bytes() + b"tampered")
        return subprocess.CompletedProcess(command, 0, "", "")

    _install(monkeypatch, tmp_path, other_bytes)
    status, out, _, err = _build(tmp_path, capsys)
    assert status == 1 and "FLX-4115" in err and "not one the requirements file pins" in err
    assert not out.exists()


def test_a_failed_pip_shows_its_output_without_the_credentials_in_a_url(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(command: List[str], kwargs: Dict[str, Any]) -> Any:
        text = "Looking in indexes: https://u:secret@host.example/simple?token=abc&x=1\nERROR: no"
        return subprocess.CompletedProcess(command, 1, "", text)

    _install(monkeypatch, tmp_path, fail)
    status, out, _, err = _build(tmp_path, capsys)
    assert status == 1 and "FLX-4115" in err and "host.example/simple" in err
    assert "secret" not in err and "token=abc" not in err and "u:" not in err
    assert not out.exists()


def test_a_failed_build_still_names_the_pip_variables_that_were_set(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(command: List[str], kwargs: Dict[str, Any]) -> Any:
        return subprocess.CompletedProcess(command, 1, "", "ERROR")

    _install(monkeypatch, tmp_path, fail)
    monkeypatch.setenv("PIP_INDEX_URL", "https://example.org/simple")
    status, _, _, err = _build(tmp_path, capsys)
    assert status == 1 and "PIP_INDEX_URL" in err and "example.org" not in err


def test_a_file_the_hash_walk_cannot_read_is_a_refusal_and_not_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(monkeypatch, tmp_path)

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise ValueError("cannot be opened: boom")

    monkeypatch.setattr(model_lock, "hash_file_below", boom)
    status, out, _, err = _build(tmp_path, capsys)
    assert status == 1 and "FLX-4115" in err and "boom" in err
    assert not out.exists()


def test_the_lock_is_placed_before_pip_is_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def never(command: List[str], kwargs: Dict[str, Any]) -> Any:
        raise AssertionError("pip was run")

    _install(monkeypatch, tmp_path, never)
    source = tmp_path / "outside-places"
    source.mkdir()
    lockkit.write(
        source, lockkit.document(lockkit.entry(source, "alpha", {"weights/a.gguf": b"w"}))
    )
    status, out, _, err = _build(tmp_path, capsys, lock=source / "flux-model-lock.json")
    assert status == 1 and "FLX-4115" in err and "models/" in err
    assert not out.exists()


# --------------------------------------------------------------------------- verify


def _refresh(root: Path, *paths: str) -> None:
    document = json.loads((root / "KIT.json").read_text(encoding="utf-8"))
    for entry in document["files"]:
        if entry["path"] in paths:
            data = (root / entry["path"]).read_bytes()
            entry["size"], entry["sha256"] = len(data), hashlib.sha256(data).hexdigest()
    (root / "KIT.json").write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")


def _lock_with(root: Path, change: Callable[[Dict[str, Any]], None]) -> None:
    path = root / "flux-model-lock.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    change(document)
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    _refresh(root, "flux-model-lock.json")


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda d: d["models"][0].update(digest="sha256:" + "0" * 64), "FLX-4109"),
        (lambda d: d["models"][0]["trainingData"].update(trainedOnRecords=True), "FLX-4108"),
    ],
)
def test_verify_refuses_a_lock_that_fails_the_locks_own_checks_though_the_manifest_matches(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    change: Callable[[Dict[str, Any]], None],
    code: str,
) -> None:
    root = kitkit.hand_kit(tmp_path)
    _lock_with(root, change)
    assert kit_check.check_kit(str(root)) == []
    assert kitkit.run(["offline-kit", "verify", str(root)]) == 1
    assert code in capsys.readouterr().err


def test_verify_refuses_a_manifest_that_fails_its_schema(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = kitkit.hand_kit(tmp_path)
    monkeypatch.setattr(kit, "_schema", lambda: {"type": "array"})
    assert kitkit.run(["offline-kit", "verify", str(root)]) == 1
    err = capsys.readouterr().err
    assert "FLX-4116" in err and "KIT.json" in err


def test_verify_reads_the_manifest_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = kitkit.hand_kit(tmp_path)
    real = kit_check.load_manifest
    reads: List[str] = []

    def counted(path: str) -> Any:
        reads.append(path)
        return real(path)

    monkeypatch.setattr(kit_check, "load_manifest", counted)
    problems, lock, _ = kit.verify_kit(str(root))
    assert problems == [] and lock is not None and len(reads) == 1


def test_an_empty_directory_in_a_kit_is_refused(tmp_path: Path) -> None:
    root = kitkit.hand_kit(tmp_path)
    (root / "models/empty").mkdir()
    (root / "spare/inner").mkdir(parents=True)
    text = "\n".join(kit_check.check_kit(str(root)))
    assert "models/empty" in text and "spare" in text and "holds no listed file" in text


def test_a_file_removed_during_the_scan_is_a_problem_not_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = kitkit.hand_kit(tmp_path)
    real = kit_check.os.scandir

    class _Gone:
        def __init__(self, entry: Any) -> None:
            self._entry = entry
            self.name = entry.name
            self.path = entry.path

        def stat(self, follow_symlinks: bool = True) -> Any:
            raise FileNotFoundError(2, "No such file or directory", self.path)

        def __getattr__(self, name: str) -> Any:
            return getattr(self._entry, name)

    def scandir(path: Any) -> Any:
        return [_Gone(item) for item in real(path)]

    monkeypatch.setattr(kit_check.os, "scandir", scandir)
    problems = kit_check._scan(str(root), set())
    assert problems and all("cannot be read" in item for item in problems)


def test_a_reparse_point_in_a_kit_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = kitkit.hand_kit(tmp_path)
    monkeypatch.setattr(kit_check, "is_reparse_point", lambda info: True)
    text = "\n".join(kit_check._scan(str(root), set()))
    assert "is a link; a kit holds none" in text


def test_many_empty_directories_are_each_refused(tmp_path: Path) -> None:
    root = kitkit.hand_kit(tmp_path)
    for number in range(20):
        (root / f"spare{number}" / "inner").mkdir(parents=True)
    problems = kit_check.check_kit(str(root))
    empties = [item for item in problems if "holds no listed file" in item]
    assert len(empties) >= 40


def test_a_password_with_an_at_sign_is_redacted_up_to_the_host() -> None:
    text = kit._redacted("failed: https://user:p@ss@host.example/simple/x")
    assert "p@ss" not in text and "ss@" not in text
    assert text == "failed: https://<redacted>@host.example/simple/x"
