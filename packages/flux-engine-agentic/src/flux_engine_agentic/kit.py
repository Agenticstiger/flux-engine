# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim offline-kit build`` and ``verify``: the offline kit of ``MODEL-LOCK-SPEC.md`` section 6.

All of it is planned and in no release. ``build`` packs, into a directory that did not exist, a
wheelhouse made by one ``pip download --require-hashes`` for the Python version and platform
named, from a requirements file the person supplies with ``==`` and a ``--hash=sha256:`` on every
line, and, when a model lock is given, the model, server and signature files it names, each
opened below the lock's directory without following a link and checked against the lock as it is
copied. It writes ``KIT.json`` last, after validating it against its schema, and downloads no
model and no server. ``verify`` runs the standard-library checker the kit carries
(:mod:`flux_engine_agentic.kit_check`, whose bytes are the kit's ``verify_kit.py``) with the
installed engine, then validates the manifest against its schema and checks the lock as
section 3.3 does.

pip is the one subprocess: a list argv, never a shell, run by the interpreter that runs this
command, isolated with ``-I``, under a timeout. The environment goes to pip unchanged, so a
mirror the person configured with a ``PIP_`` variable or a pip configuration file still works;
a variable that could name another index is listed in the output by name, never by value, and
what makes the kit safe is not where a wheel came from but that every wheel is compared with a
hash the person pinned, and a hash is never taken from what was downloaded.

A build that fails leaves no directory behind.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from flux_engine import safeio
from flux_engine.api.agentic import (
    FLX_4109,
    FLX_4115,
    FLX_4116,
    schema_error_messages,
)
from flux_engine.core.errors import FluxError
from flux_engine_agentic import kit_check
from flux_engine_agentic import lock as model_lock

__all__ = [
    "PIP_INDEX_SETTINGS",
    "PIP_TIMEOUT_SECONDS",
    "KitBuilt",
    "build_kit",
    "pip_notes",
    "run_offline_kit_build",
    "run_offline_kit_verify",
    "verify_kit",
]

#: How long the one ``pip download`` may run.
PIP_TIMEOUT_SECONDS = 3600

#: The environment variables of pip that can name where wheels come from; they are listed by
#: name in the output of a build that finds one set.
PIP_INDEX_SETTINGS = (
    "PIP_CONFIG_FILE",
    "PIP_EXTRA_INDEX_URL",
    "PIP_FIND_LINKS",
    "PIP_INDEX_URL",
    "PIP_NO_INDEX",
)

_SCHEMA_NAME = "offline-kit-1-0.schema.json"
_SCHEMA_URL = (
    "https://agenticstiger.github.io/flux/engine/spec/offline-kit/1-0-0/FluxOfflineKit.json"
)
_PYTHON_VERSION = re.compile(r"3\.[0-9]{1,2}")
_PLATFORM = re.compile(r"[a-z0-9_.]{1,64}")
_PLACES = {"model": "models/", "runtime": "runtime/", "signature": "signatures/"}
_MAX_BUNDLE_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True)
class KitBuilt:
    """What a build made: where, the sha256 of its ``KIT.json``, and what it noted on the way."""

    path: Path
    manifest_sha256: str
    wheels: int
    files: int
    carries_lock: bool
    notes: Tuple[str, ...]


def _refuse(message: str) -> FluxError:
    return FluxError(FLX_4115, message)


def _schema() -> Mapping[str, Any]:
    text = resources.files("flux_engine_agentic").joinpath(_SCHEMA_NAME).read_text("utf-8")
    loaded = json.loads(text)
    assert isinstance(loaded, dict)
    return loaded


def _requirements(path: str) -> Dict[str, Tuple[str, Any]]:
    """The pins of the requirements file at *path*, or ``FLX-4115`` for a line a kit cannot use."""
    try:
        data = safeio.read_bytes_nofollow(path, kit_check.MAX_REQUIREMENTS_BYTES + 1)
        text = data.decode("utf-8")
    except safeio.UnsafeFileError as error:
        raise _refuse(f"{path}: cannot be read: {error}") from error
    except OSError as error:
        raise _refuse(f"{path}: cannot be read: {error.strerror or error}") from error
    except UnicodeDecodeError:
        raise _refuse(f"{path}: is not UTF-8 text") from None
    if len(data) > kit_check.MAX_REQUIREMENTS_BYTES:
        raise _refuse(f"{path}: is larger than {kit_check.MAX_REQUIREMENTS_BYTES} bytes")
    pins, problems = kit_check.parse_requirements(text)
    if problems:
        raise _refuse(f"{path}: " + "; ".join(problems))
    for distribution in ("flux-sim-engine", "flux-engine-agentic"):
        if distribution not in pins:
            raise _refuse(
                f"{path}: does not pin {distribution}; a kit installs the engine and "
                "flux-engine-agentic together, so both must be in it"
            )
    return pins


def _lock_plan(lock: model_lock.ModelLock) -> List[Tuple[str, str]]:
    """Each file a lock names, as ``(path, role)``, or ``FLX-4115`` for one a kit cannot place."""
    plan: List[Tuple[str, str]] = []
    for role, entries in (("model", lock.models), ("runtime", lock.runtimes)):
        for entry in entries:
            for item in entry.files:
                plan.append((item.path, role))
    for model in lock.models:
        if model.signature is not None:
            plan.append((model.signature["bundle"], "signature"))
    seen = set()
    result: List[Tuple[str, str]] = []
    for path, role in plan:
        if (path, role) in seen:
            continue
        seen.add((path, role))
        if not path.startswith(_PLACES[role]):
            raise _refuse(
                f"{path}: the lock names it as a {role} file, and a kit holds those only under "
                f"{_PLACES[role]}; put it there, below the lock's directory, and lock it again"
            )
        if not kit_check.is_kit_path(path):
            raise _refuse(f"{path}: is not a path an offline kit may hold")
        result.append((path, role))
    return result


_USERINFO = re.compile(r"(\b[A-Za-z][A-Za-z0-9+.-]*://)[^/@\s]*@")
_QUERY = re.compile(r"(\b[A-Za-z][A-Za-z0-9+.-]*://[^\s?#]*)\?[^\s#]*")


def _redacted(text: str) -> str:
    """*text* without the credentials of a URL in it: ``user:pass@`` and the query string."""
    return _QUERY.sub(r"\1?<redacted>", _USERINFO.sub(r"\1<redacted>@", text))


def pip_notes() -> Tuple[str, ...]:
    """One line for each ``PIP_`` variable set that can name another index, by name only."""
    return tuple(
        f"{name} is set in the environment and pip reads it; what protects this kit is the "
        "hashes you pinned, which every downloaded wheel is compared with"
        for name in PIP_INDEX_SETTINGS
        if name in os.environ
    )


def _tail(text: str, lines: int = 20) -> str:
    kept = _redacted(text).strip().splitlines()[-lines:]
    return "\n".join(kept)


def _download(
    wheelhouse: Path,
    requirements: str,
    python_version: str,
    platform: str,
    find_links: Optional[str],
    timeout: float,
) -> None:
    command = [
        sys.executable,
        "-I",
        "-m",
        "pip",
        "download",
        "--require-hashes",
        "--no-deps",
        "--only-binary=:all:",
        "--python-version",
        python_version,
        "--platform",
        platform,
        "--implementation",
        "cp",
        "-d",
        str(wheelhouse),
        "-r",
        requirements,
    ]
    if find_links is not None:
        command += ["--no-index", "--find-links", find_links]
    try:
        done = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        raise _refuse(f"pip download did not finish in {timeout:g} seconds") from None
    except OSError as error:
        raise _refuse(f"pip download could not be run: {error.strerror or error}") from error
    if done.returncode != 0:
        raise _refuse(
            f"pip download failed with status {done.returncode}:\n{_tail(done.stderr + done.stdout)}"
        )


def _check_wheels(wheelhouse: Path, pins: Mapping[str, Tuple[str, Any]]) -> List[Dict[str, Any]]:
    """Every downloaded wheel against the pins and their hashes; the entries for the manifest."""
    entries: List[Dict[str, Any]] = []
    found: Dict[str, str] = {}
    for item in sorted(os.scandir(wheelhouse), key=lambda entry: entry.name):
        name = item.name
        if (
            item.is_symlink()
            or not item.is_file(follow_symlinks=False)
            or not name.endswith(".whl")
        ):
            raise _refuse(f"pip left {name!r} in the wheelhouse, which is not a wheel")
        parsed = kit_check.wheel_name(name)
        if parsed is None:
            raise _refuse(f"{name}: is not named as a wheel is, NAME-VERSION-TAGS.whl")
        distribution, version = parsed
        pinned = pins.get(distribution)
        if pinned is None or kit_check.version_key(pinned[0]) != kit_check.version_key(version):
            raise _refuse(f"{name}: is not one of the wheels the requirements file pins")
        if distribution in found:
            raise _refuse(f"{name}: is a second wheel of {distribution}")
        try:
            digest, size = model_lock.hash_file_below(wheelhouse, name)
        except ValueError as why:
            raise _refuse(f"{name}: {why}") from None
        if digest not in pinned[1]:
            raise _refuse(
                f"{name}: its sha256 is {digest}, which is not one the requirements file pins for "
                f"{distribution}=={version}"
            )
        found[distribution] = name
        entries.append(
            {"path": f"wheelhouse/{name}", "role": "wheel", "sha256": digest, "size": size}
        )
    for distribution, (version, _) in sorted(pins.items()):
        if distribution not in found:
            raise _refuse(f"pip downloaded no wheel of {distribution}=={version}")
    return entries


def _requirements_text(pins: Mapping[str, Tuple[str, Any]]) -> str:
    blocks: List[str] = []
    for distribution in sorted(pins):
        version, hashes = pins[distribution]
        lines = [f"{distribution}=={version}"]
        lines.extend(f"    --hash=sha256:{value}" for value in sorted(hashes))
        blocks.append(" \\\n".join(lines))
    return "\n".join(blocks) + "\n"


def _entry(root: Path, path: str, role: str) -> Dict[str, Any]:
    data = (root / path).read_bytes()
    return {
        "path": path,
        "role": role,
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data),
    }


def _copy_lock_files(lock_path: str, out: Path, entries: List[Dict[str, Any]]) -> None:
    """Copy the lock and the files it names into *out*, each checked against the lock."""
    source = model_lock.read_lock(lock_path)
    plan = _lock_plan(source)
    try:
        model_lock.copy_below(
            source.directory,
            source.path.name,
            out / model_lock.DEFAULT_LOCK_NAME,
            max_size=model_lock.MAX_LOCK_BYTES,
        )
    except ValueError as why:
        raise _refuse(f"{lock_path}: cannot be copied: {why}") from None
    copied = model_lock.read_lock(out / model_lock.DEFAULT_LOCK_NAME)
    if copied.document != source.document:
        raise _refuse(f"{lock_path}: changed while it was copied")
    entries.append(_entry(out, model_lock.DEFAULT_LOCK_NAME, "lock"))
    expected = {
        item.path: item
        for group in (copied.models, copied.runtimes)
        for entry in group
        for item in entry.files
    }
    for path, role in plan:
        destination = out / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        locked = expected.get(path)
        try:
            digest, size = model_lock.copy_below(
                source.directory,
                path,
                destination,
                expected_size=None if locked is None else locked.size,
                max_size=_MAX_BUNDLE_BYTES if locked is None else None,
            )
        except ValueError as why:
            message = f"{role} file {path}: {why}"
            raise (_refuse(message) if locked is None else FluxError(FLX_4109, message)) from None
        if locked is not None and digest != locked.sha256:
            raise FluxError(
                FLX_4109,
                f"{role} file {path}: the sha256 is {digest}, and the lock says {locked.sha256}",
            )
        entries.append({"path": path, "role": role, "sha256": digest, "size": size})


def build_kit(
    *,
    out: str,
    requirements: str,
    python_version: str,
    platform: str,
    lock: Optional[str] = None,
    find_links: Optional[str] = None,
    pip_timeout: float = PIP_TIMEOUT_SECONDS,
) -> KitBuilt:
    """Build the kit at *out*. Raises ``FLX-4115``, or the lock's own refusal, and leaves nothing."""
    if _PYTHON_VERSION.fullmatch(python_version) is None:
        raise _refuse(f"--python-version {python_version!r} is not a version such as 3.12")
    if _PLATFORM.fullmatch(platform) is None:
        raise _refuse(f"--platform {platform!r} is not a platform tag such as manylinux2014_x86_64")
    target = Path(os.path.abspath(out))
    if os.path.lexists(target):
        raise _refuse(f"{target}: exists; a kit is built into a directory that does not")
    if not target.parent.is_dir():
        raise _refuse(f"{target.parent}: the directory to build in does not exist")
    requirements_path = os.path.abspath(requirements)
    pins = _requirements(requirements_path)
    links = None if find_links is None else os.path.abspath(find_links)
    if links is not None and not os.path.isdir(links):
        raise _refuse(f"--find-links {find_links}: is not a directory")
    if lock is not None:
        _lock_plan(model_lock.read_lock(lock))
    notes = pip_notes()
    try:
        os.mkdir(target)
    except FileExistsError:
        raise _refuse(f"{target}: exists; a kit is built into a directory that does not") from None
    except OSError as error:
        raise _refuse(f"{target}: cannot be created: {error.strerror or error}") from error
    try:
        wheelhouse = target / "wheelhouse"
        wheelhouse.mkdir()
        _download(wheelhouse, requirements_path, python_version, platform, links, pip_timeout)
        entries = _check_wheels(wheelhouse, pins)
        wheels = len(entries)
        released = {
            parsed[0]: parsed[1]
            for parsed in (kit_check.wheel_name(e["path"].split("/")[-1]) for e in entries)
            if parsed is not None
        }
        safeio.write_text_atomic(wheelhouse / "requirements.txt", _requirements_text(pins))
        entries.append(_entry(target, "wheelhouse/requirements.txt", "requirements"))
        if lock is not None:
            _copy_lock_files(lock, target, entries)
        verifier = resources.files("flux_engine_agentic").joinpath("kit_check.py").read_bytes()
        safeio.write_bytes_atomic(target / "verify_kit.py", verifier)
        entries.append(_entry(target, "verify_kit.py", "verifier"))
        document: Dict[str, Any] = {
            "_schemaURL": _SCHEMA_URL,
            "formatVersion": "1-0-0",
            "distributions": [
                {"distribution": name, "version": released[name]}
                for name in ("flux-engine-agentic", "flux-sim-engine")
            ],
            "python": {"version": python_version, "platform": platform},
            "files": sorted(entries, key=lambda item: item["path"]),
        }
        problems = [
            *schema_error_messages(document, _schema()),
            *kit_check.check_manifest(document),
        ]
        if problems:
            raise _refuse("the manifest that would result is not valid: " + "; ".join(problems))
        text = json.dumps(document, indent=2) + "\n"
        safeio.write_text_atomic(target / "KIT.json", text)
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    except (ValueError, OSError) as error:
        shutil.rmtree(target, ignore_errors=True)
        if isinstance(error, FluxError):
            raise
        raise _refuse(f"the kit could not be built: {error}") from error
    except BaseException:
        shutil.rmtree(target, ignore_errors=True)
        raise
    return KitBuilt(
        path=target,
        manifest_sha256=digest,
        wheels=wheels,
        files=len(entries),
        carries_lock=lock is not None,
        notes=notes,
    )


def run_offline_kit_build(args: Any) -> int:
    """Run ``fluxsim offline-kit build`` for the parsed arguments; return the exit status."""
    try:
        built = build_kit(
            out=args.out,
            requirements=args.requirements,
            python_version=args.python_version,
            platform=args.platform,
            lock=args.lock,
            find_links=args.find_links,
        )
    except FluxError as refused:
        print(str(refused), file=sys.stderr)
        for note in pip_notes():
            print(f"note: {note}", file=sys.stderr)
        return 1
    kit = shlex.quote(str(built.path))
    for note in built.notes:
        print(f"note: {note}")
    print(f"offline kit written to {built.path}")
    print(
        f"  {built.wheels} wheels and {built.files - built.wheels} other files listed in KIT.json"
        + ("; it carries a model lock" if built.carries_lock else "; it carries no model")
    )
    print(f"  sha256 of KIT.json: {built.manifest_sha256}")
    print(
        "Give that sha256 to whoever receives the kit through a channel they trust, and have them "
        "compare it with the sha256 of the KIT.json they hold before anything else."
    )
    print("On the machine the kit goes to, run from outside the kit:")
    print(
        "  1. compare the sha256 of verify_kit.py (shasum -a 256 or sha256sum) with its entry "
        "in KIT.json, then:"
    )
    print(f"     python3 -I {kit}/verify_kit.py {kit}")
    print(
        f"  2. python3 -I -m pip install --no-index --find-links {kit}/wheelhouse "
        f"--require-hashes -r {kit}/wheelhouse/requirements.txt"
    )
    print(f"  3. fluxsim offline-kit verify {kit}")
    return 0


def verify_kit(path: str) -> Tuple[List[str], Optional[model_lock.ModelLock], int]:
    """Every failure of the kit at *path*, its lock when it carries one, and how many files it lists.

    The lock's own refusal is raised as the ``FluxError`` it is.
    """
    problems, document = kit_check.check_kit_with_manifest(path)
    if problems or document is None:
        return problems, None, 0
    problems = list(schema_error_messages(document, _schema()))
    if problems:
        return [f"{kit_check._MANIFEST}: {message}" for message in problems], None, 0
    lock: Optional[model_lock.ModelLock] = None
    if any(entry["role"] == "lock" for entry in document["files"]):
        lock = model_lock.read_lock(os.path.join(path, model_lock.DEFAULT_LOCK_NAME))
        model_lock.check_files(lock)
    return [], lock, len(document["files"])


def run_offline_kit_verify(args: Any) -> int:
    """Run ``fluxsim offline-kit verify`` for the parsed arguments; return the exit status."""
    try:
        problems, lock, count = verify_kit(args.kit)
    except FluxError as refused:
        print(str(refused), file=sys.stderr)
        return 1
    if problems:
        print(
            str(FluxError(FLX_4116, f"the kit at {args.kit} fails {len(problems)} check(s)")),
            file=sys.stderr,
        )
        for problem in problems:
            print(f"  {problem}", file=sys.stderr)
        return 1
    print(f"offline kit {args.kit}: every check passed")
    print(
        f"  {count} files listed and found with their sizes and sha256, none unlisted, no symbolic link or junction"
    )
    if lock is None:
        print("  the kit carries no model lock")
    else:
        print(
            f"  the model lock is valid and every file it names is the lock's "
            f"({len(lock.models)} models, {len(lock.runtimes)} runtimes)"
        )
    return 0
