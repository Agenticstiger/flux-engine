# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""An offline kit for the tests: small wheels written with ``zipfile``, a requirements file, a build."""

from __future__ import annotations

import hashlib
import importlib.util
import os
import re
import zipfile
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import lockkit
import pytest

from flux_engine.cli import build_parser
from flux_engine_agentic.cli import run_offline_kit

ENGINE = "flux-sim-engine"
AGENTIC = "flux-engine-agentic"
VERSION = "0.14.0"
PYTHON = "3.12"
PLATFORM = "manylinux2014_x86_64"

#: ``make test-agentic`` sets this, which turns a skip for want of pip into a failure.
REQUIRED = os.environ.get("FLUX_MODEL_SIGNING_REQUIRED") == "1"


def need_pip() -> None:
    if importlib.util.find_spec("pip") is not None:
        return
    if REQUIRED:
        pytest.fail("FLUX_MODEL_SIGNING_REQUIRED=1, and pip is not importable here")
    pytest.skip("pip is not installed in this interpreter")


def make_wheel(directory: Path, name: str, version: str, extra: bytes = b"") -> Path:
    """A minimal pure wheel of *name* at *version* in *directory*."""
    directory.mkdir(parents=True, exist_ok=True)
    module = re.sub(r"[-.]+", "_", name)
    path = directory / f"{module}-{version}-py3-none-any.whl"
    info = f"{module}-{version}.dist-info"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"{module}/__init__.py", b"VALUE = 1\n" + extra)
        archive.writestr(
            f"{info}/METADATA",
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
        )
        archive.writestr(
            f"{info}/WHEEL",
            "Wheel-Version: 1.0\nGenerator: tests\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        archive.writestr(f"{info}/RECORD", "")
    return path


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pins(wheels: Iterable[Path], names: Dict[str, str]) -> str:
    """A requirements file pinning each wheel with ``==`` and its sha256; *names* maps file stems."""
    lines: List[str] = []
    for wheel in sorted(wheels):
        stem = wheel.name.split("-")[0]
        version = wheel.name.split("-")[1]
        lines.append(f"{names[stem]}=={version} --hash=sha256:{sha256_of(wheel)}")
    return "\n".join(lines) + "\n"


def wheel_set(find_links: Path) -> Tuple[List[Path], Dict[str, str]]:
    wheels = [
        make_wheel(find_links, ENGINE, VERSION),
        make_wheel(find_links, AGENTIC, VERSION),
        make_wheel(find_links, "example-dep", "1.2.3"),
    ]
    return wheels, {
        "flux_sim_engine": ENGINE,
        "flux_engine_agentic": AGENTIC,
        "example_dep": "example-dep",
    }


def requirements_file(root: Path, find_links: Optional[Path] = None) -> Path:
    """A requirements file for the three test wheels, written below *root*."""
    wheels, names = wheel_set(find_links or root / "links")
    path = root / "requirements.txt"
    path.write_text(pins(wheels, names), encoding="utf-8")
    return path


def lock_directory(root: Path) -> Path:
    """A directory with a lock of one model, one runtime and a signature bundle named by the model."""
    source = root / "source"
    source.mkdir()
    runtime_path = "runtime/server"
    model = lockkit.entry(source, "alpha", {"models/alpha.gguf": b"weights-alpha"}, signed=True)
    (source / "signatures").mkdir()
    (source / "signatures/alpha.sig").write_bytes(b"bundle-bytes")
    server = source / runtime_path
    server.parent.mkdir()
    server.write_bytes(b"server-bytes")
    document = lockkit.document(model)
    document["runtimes"] = [
        {
            "name": "llama-server",
            "version": "b1000",
            "files": [
                {
                    "path": runtime_path,
                    "sha256": hashlib.sha256(b"server-bytes").hexdigest(),
                    "size": len(b"server-bytes"),
                }
            ],
            "source": {"uri": "https://example.org/server", "revision": None},
            "licence": {"terms": "open", "spdx": "MIT", "name": "MIT License"},
        }
    ]
    lockkit.write(source, document)
    return source


def build_argv(
    out: Path,
    requirements: Path,
    *,
    lock: Optional[Path] = None,
    find_links: Optional[Path] = None,
    python: str = PYTHON,
    platform: str = PLATFORM,
) -> List[str]:
    argv = [
        "offline-kit",
        "build",
        str(out),
        "--requirements",
        str(requirements),
        "--python-version",
        python,
        "--platform",
        platform,
    ]
    if lock is not None:
        argv += ["--lock", str(lock)]
    if find_links is not None:
        argv += ["--find-links", str(find_links)]
    return argv


def run(argv: Sequence[str]) -> int:
    return run_offline_kit(build_parser().parse_args(list(argv)))


def _manifest_entry(kit: Path, path: str, role: str) -> Dict[str, object]:
    data = (kit / path).read_bytes()
    return {
        "path": path,
        "role": role,
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data),
    }


def hand_kit(root: Path) -> Path:
    """A valid kit written by hand, with no pip: the checker's tests mutate copies of it."""
    import json
    import shutil

    import flux_engine_agentic.kit_check as kit_check

    kit = root / "kit"
    wheelhouse = kit / "wheelhouse"
    wheels, names = wheel_set(wheelhouse)
    (wheelhouse / "requirements.txt").write_text(
        "".join(
            f"{names[w.name.split('-')[0]]}=={w.name.split('-')[1]} \\\n"
            f"    --hash=sha256:{sha256_of(w)}\n"
            for w in sorted(wheels)
        ),
        encoding="utf-8",
    )
    source = lock_directory(root)
    for path in (
        "flux-model-lock.json",
        "models/alpha.gguf",
        "runtime/server",
        "signatures/alpha.sig",
    ):
        (kit / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / path, kit / path)
    shutil.copyfile(kit_check.__file__, kit / "verify_kit.py")
    roles = {
        "verify_kit.py": "verifier",
        "wheelhouse/requirements.txt": "requirements",
        "flux-model-lock.json": "lock",
        "models/alpha.gguf": "model",
        "runtime/server": "runtime",
        "signatures/alpha.sig": "signature",
        **{f"wheelhouse/{w.name}": "wheel" for w in wheels},
    }
    document = {
        "_schemaURL": "https://agenticstiger.github.io/flux/engine/spec/offline-kit/1-0-0/FluxOfflineKit.json",
        "formatVersion": "1-0-0",
        "distributions": [
            {"distribution": AGENTIC, "version": VERSION},
            {"distribution": ENGINE, "version": VERSION},
        ],
        "python": {"version": PYTHON, "platform": PLATFORM},
        "files": [_manifest_entry(kit, path, roles[path]) for path in sorted(roles)],
    }
    (kit / "KIT.json").write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    return kit
