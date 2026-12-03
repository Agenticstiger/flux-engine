# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim offline-kit build`` and ``verify``: a kit built against a local directory of wheels."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import jsonschema
import kitkit
import pytest

from flux_engine_agentic import kit_check

pytestmark = pytest.mark.unit

SPEC = Path(__file__).resolve().parents[3] / "docs" / "spec"


#: Tests that read files and run no build, so they need no pip.
NEEDS_NO_PIP = {
    "test_the_packaged_schema_is_the_specifications_schema",
    "test_the_verifier_needs_only_the_standard_library_and_the_engine_not_at_all",
}


@pytest.fixture(autouse=True)
def pip_is_there(request: pytest.FixtureRequest) -> None:
    if request.node.name not in NEEDS_NO_PIP:
        kitkit.need_pip()


def build(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    *,
    with_lock: bool = True,
    requirements_text: Optional[str] = None,
    name: str = "kit",
) -> Tuple[int, Path, str, str]:
    links = tmp_path / "links"
    requirements = kitkit.requirements_file(tmp_path, links)
    if requirements_text is not None:
        requirements.write_text(requirements_text, encoding="utf-8")
    lock = None
    if with_lock:
        lock = kitkit.lock_directory(tmp_path) / "flux-model-lock.json"
    out = tmp_path / name
    status = kitkit.run(kitkit.build_argv(out, requirements, lock=lock, find_links=links))
    captured = capsys.readouterr()
    return status, out, captured.out, captured.err


def manifest(kit: Path) -> Dict[str, Any]:
    loaded = json.loads((kit / "KIT.json").read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def test_the_packaged_schema_is_the_specifications_schema() -> None:
    packaged = Path(kit_check.__file__).with_name("offline-kit-1-0.schema.json")
    assert packaged.read_bytes() == (SPEC / "offline-kit-1-0.schema.json").read_bytes()


def test_a_kit_is_built_end_to_end_and_both_checkers_pass_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    status, kit, out, err = build(tmp_path, capsys)
    assert status == 0, err
    document = manifest(kit)
    schema = json.loads((SPEC / "offline-kit-1-0.schema.json").read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(schema).validate(document)
    listed = {entry["path"]: entry for entry in document["files"]}
    assert [entry["path"] for entry in document["files"]] == sorted(listed)
    assert {path for path in listed if path.endswith(".whl")} == {
        f"wheelhouse/{p.name}" for p in (tmp_path / "links").glob("*.whl")
    }
    assert listed["flux-model-lock.json"]["role"] == "lock"
    assert listed["models/alpha.gguf"]["role"] == "model"
    assert listed["runtime/server"]["role"] == "runtime"
    assert listed["signatures/alpha.sig"]["role"] == "signature"
    assert listed["verify_kit.py"]["role"] == "verifier"
    assert listed["wheelhouse/requirements.txt"]["role"] == "requirements"
    assert document["python"] == {"version": kitkit.PYTHON, "platform": kitkit.PLATFORM}
    assert document["distributions"] == [
        {"distribution": kitkit.AGENTIC, "version": kitkit.VERSION},
        {"distribution": kitkit.ENGINE, "version": kitkit.VERSION},
    ]
    on_disk = {path.relative_to(kit).as_posix() for path in kit.rglob("*") if path.is_file()} - {
        "KIT.json"
    }
    assert on_disk == set(listed)
    digest = hashlib.sha256((kit / "KIT.json").read_bytes()).hexdigest()
    assert digest in out
    absolute = str(kit.resolve())
    assert f"-I {absolute}/verify_kit.py {absolute}" in out
    assert "pip install --no-index --find-links" in out
    assert "--require-hashes" in out
    isolated = subprocess.run(
        [sys.executable, "-I", str(kit / "verify_kit.py"), str(kit)],
        cwd=tmp_path.parent,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert isolated.returncode == 0, isolated.stdout + isolated.stderr
    assert kitkit.run(["offline-kit", "verify", str(kit)]) == 0
    verified = capsys.readouterr()
    assert verified.err == ""
    assert "every check passed" in verified.out


def test_a_kit_without_a_lock_holds_no_model_runtime_or_signature(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    status, kit, _, err = build(tmp_path, capsys, with_lock=False)
    assert status == 0, err
    roles = {entry["role"] for entry in manifest(kit)["files"]}
    assert roles == {"verifier", "requirements", "wheel"}
    assert not (kit / "models").exists()
    assert kit_check.check_kit(str(kit)) == []
    assert kitkit.run(["offline-kit", "verify", str(kit)]) == 0


def test_the_kits_verifier_is_a_byte_copy_of_the_module(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    status, kit, _, _ = build(tmp_path, capsys)
    assert status == 0
    assert (kit / "verify_kit.py").read_bytes() == Path(kit_check.__file__).read_bytes()


def test_the_verifier_needs_only_the_standard_library_and_the_engine_not_at_all() -> None:
    import ast

    tree = ast.parse(Path(kit_check.__file__).read_text(encoding="utf-8"))
    names: List[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "a relative import"
            names.append(node.module or "")
    assert names
    for name in names:
        assert name.split(".")[0] in sys.stdlib_module_names, name


def test_the_requirements_are_written_in_a_fixed_form_with_every_hash(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    status, kit, _, _ = build(tmp_path, capsys)
    assert status == 0
    text = (kit / "wheelhouse/requirements.txt").read_text(encoding="utf-8")
    assert re.search(
        r"^flux-engine-agentic==0\.14\.0 \\\n    --hash=sha256:[0-9a-f]{64}$", text, re.M
    )
    assert text.endswith("\n")
    assert (
        text.index("example-dep")
        < text.index("flux-engine-agentic")
        < text.index("flux-sim-engine")
    )


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("flux-sim-engine --hash=sha256:" + "0" * 64 + "\n", "=="),
        ("flux-sim-engine==0.14.0\n", "hash"),
        ("flux-sim-engine==0.14.0 --hash=sha256:abc\n", "hash"),
        ("--index-url https://example.org/simple\n", "option"),
        ("flux-sim-engine==0.14.0 --hash=sha256:" + "0" * 64 + " ; python_version>'3'\n", "marker"),
        ("flux-sim-engine>=0.14 --hash=sha256:" + "0" * 64 + "\n", "=="),
        ("flux-sim-engine[x]==0.14.0 --hash=sha256:" + "0" * 64 + "\n", "extra"),
    ],
)
def test_a_requirements_line_without_a_pin_or_a_hash_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], text: str, why: str
) -> None:
    status, kit, _, err = build(tmp_path, capsys, requirements_text=text)
    assert status == 1
    assert "FLX-4115" in err
    assert why in err
    assert not kit.exists()


def _pins_without(tmp_path: Path, drop: str) -> str:
    links = tmp_path / "links"
    wheels, names = kitkit.wheel_set(links)
    kept = [w for w in wheels if not w.name.startswith(drop)]
    return kitkit.pins(kept, names)


@pytest.mark.parametrize(
    ("drop", "named"),
    [("flux_sim_engine", "flux-sim-engine"), ("flux_engine_agentic", "flux-engine-agentic")],
)
def test_a_kit_without_the_engine_or_the_agentic_distribution_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], drop: str, named: str
) -> None:
    text = _pins_without(tmp_path, drop)
    status, kit, _, err = build(tmp_path, capsys, requirements_text=text)
    assert status == 1
    assert "FLX-4115" in err and named in err
    assert not kit.exists()


def test_an_output_that_exists_is_refused_and_left_alone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "kit").mkdir()
    (tmp_path / "kit/keep.txt").write_text("mine", encoding="utf-8")
    status, kit, _, err = build(tmp_path, capsys)
    assert status == 1
    assert "FLX-4115" in err and "exists" in err
    assert (kit / "keep.txt").read_text(encoding="utf-8") == "mine"


def test_a_lock_whose_file_does_not_match_is_refused_and_no_kit_is_left(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = kitkit.lock_directory(tmp_path)
    (source / "models/alpha.gguf").write_bytes(b"weights-other")
    links = tmp_path / "links"
    requirements = kitkit.requirements_file(tmp_path, links)
    out = tmp_path / "kit"
    status = kitkit.run(
        kitkit.build_argv(out, requirements, lock=source / "flux-model-lock.json", find_links=links)
    )
    err = capsys.readouterr().err
    assert status == 1
    assert "FLX-4109" in err and "alpha" in err
    assert not out.exists()


def test_a_file_the_lock_names_outside_the_kits_places_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import lockkit

    source = tmp_path / "outside-places"
    source.mkdir()

    model = lockkit.entry(source, "alpha", {"weights/alpha.gguf": b"w"})
    lockkit.write(source, lockkit.document(model))
    links = tmp_path / "links"
    requirements = kitkit.requirements_file(tmp_path, links)
    out = tmp_path / "kit"
    status = kitkit.run(
        kitkit.build_argv(out, requirements, lock=source / "flux-model-lock.json", find_links=links)
    )
    err = capsys.readouterr().err
    assert status == 1
    assert "FLX-4115" in err and "models/" in err
    assert not out.exists()


def test_a_wheel_whose_bytes_differ_from_its_pinned_hash_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    links = tmp_path / "links"
    requirements = kitkit.requirements_file(tmp_path, links)
    # The same name and version with other bytes: the pin no longer matches the wheel.
    kitkit.make_wheel(links, "example-dep", "1.2.3", extra=b"# changed\n")
    out = tmp_path / "kit"
    status = kitkit.run(kitkit.build_argv(out, requirements, find_links=links))
    err = capsys.readouterr().err
    assert status == 1
    assert "FLX-4115" in err
    assert not out.exists()


def test_a_version_the_directory_does_not_hold_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    links = tmp_path / "links"
    requirements = kitkit.requirements_file(tmp_path, links)
    requirements.write_text(
        requirements.read_text(encoding="utf-8").replace(
            "example-dep==1.2.3", "example-dep==9.9.9"
        ),
        encoding="utf-8",
    )
    out = tmp_path / "kit"
    status = kitkit.run(kitkit.build_argv(out, requirements, find_links=links))
    err = capsys.readouterr().err
    assert status == 1 and "FLX-4115" in err
    assert not out.exists()


def test_the_python_version_and_platform_are_checked_before_pip_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    links = tmp_path / "links"
    requirements = kitkit.requirements_file(tmp_path, links)
    for python, platform in (("3", "linux_x86_64"), ("3.12", "Linux x86;rm"), ("3.12", "")):
        out = tmp_path / "kit"
        argv = kitkit.build_argv(
            out, requirements, find_links=links, python=python, platform=platform
        )
        assert kitkit.run(argv) == 1
        assert "FLX-4115" in capsys.readouterr().err
        assert not out.exists()


def test_pip_is_run_as_a_list_without_a_shell_and_with_the_documented_arguments(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine_agentic import kit

    seen: List[Any] = []
    real = subprocess.run

    def spy(command: Any, **kwargs: Any) -> Any:
        seen.append((command, kwargs))
        return real(command, **kwargs)

    monkeypatch.setattr(kit.subprocess, "run", spy)
    status, _, _, err = build(tmp_path, capsys)
    assert status == 0, err
    ((command, kwargs),) = seen
    assert isinstance(command, list)
    assert command[:5] == [sys.executable, "-I", "-m", "pip", "download"]
    for flag in ("--require-hashes", "--no-deps", "--only-binary=:all:", "--no-index"):
        assert flag in command
    assert command[command.index("--python-version") + 1] == kitkit.PYTHON
    assert command[command.index("--platform") + 1] == kitkit.PLATFORM
    assert command[command.index("--implementation") + 1] == "cp"
    assert command[command.index("--find-links") + 1] == str(tmp_path / "links")
    assert kwargs.get("shell") is not True
    assert kwargs["timeout"] > 0


def test_a_pip_setting_in_the_environment_is_named_in_the_output_and_never_its_value(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PIP_EXTRA_INDEX_URL", "https://user:secret@example.org/simple")
    status, _, out, err = build(tmp_path, capsys)
    assert status == 0, err
    assert "PIP_EXTRA_INDEX_URL" in out
    assert "secret" not in out + err
    assert "the hashes you pinned" in out


def test_a_failed_build_leaves_no_partial_kit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = kitkit.lock_directory(tmp_path)
    (source / "signatures/alpha.sig").unlink()
    links = tmp_path / "links"
    requirements = kitkit.requirements_file(tmp_path, links)
    out = tmp_path / "kit"
    status = kitkit.run(
        kitkit.build_argv(out, requirements, lock=source / "flux-model-lock.json", find_links=links)
    )
    err = capsys.readouterr().err
    assert status == 1 and "signatures/alpha.sig" in err
    assert not out.exists()


def test_verify_refuses_a_kit_that_fails_a_check_with_its_own_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    status, kit, _, _ = build(tmp_path, capsys)
    assert status == 0
    (kit / "models/alpha.gguf").write_bytes(b"weights-other")
    assert kitkit.run(["offline-kit", "verify", str(kit)]) == 1
    err = capsys.readouterr().err
    assert "FLX-4116" in err
    assert "models/alpha.gguf" in err


def test_verify_of_something_that_is_not_a_kit_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "empty").mkdir()
    assert kitkit.run(["offline-kit", "verify", str(tmp_path / "empty")]) == 1
    err = capsys.readouterr().err
    assert "FLX-4116" in err and "KIT.json" in err


def test_the_build_downloads_no_model_and_opens_no_connection(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import socket

    opened: List[Any] = []
    real = socket.socket.connect

    def watch(self: socket.socket, address: Any) -> None:
        opened.append(address)
        real(self, address)

    monkeypatch.setattr(socket.socket, "connect", watch)
    status, _, _, err = build(tmp_path, capsys)
    assert status == 0, err
    assert opened == []
    assert os.environ.get("PIP_NO_INDEX") is None
