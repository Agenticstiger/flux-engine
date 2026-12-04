# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Check an offline kit with the standard library alone: ``python3 -I verify_kit.py <kit>``.

This file is the checker of ``docs/spec/MODEL-LOCK-SPEC.md`` section 6.3, step 2. The kit carries
a byte copy of it as ``verify_kit.py``, so it imports nothing but the standard library, and not
this package or the engine: it runs as a lone file on a machine that has neither. Keep it so.

It checks, in this order, and prints every failure it finds by path:

1. ``KIT.json`` as a schema cannot: it is read without following a link, as strict JSON (a size
   cap, no repeated key, no ``NaN``, no number with a fraction or an exponent), has the members
   and types of the format, and every path of it follows the path rule and the place of its role,
   is in code point order, is not repeated, has no twin that differs only in letter case, is not
   a file and also a directory of another path, and cannot resolve outside the kit. Nothing is
   opened until this passes.
2. Every listed file is a regular file reached through no link at any step, with the size and the
   sha256 listed. A file is read in chunks and never past its size.
3. The kit holds no unlisted file, no unlisted directory and no symbolic link or junction.
4. Every wheel is named in ``wheelhouse/requirements.txt`` with its hash, every requirement has
   its wheel, and the two releases the manifest names have theirs.
5. Every file the model lock names is listed with the lock's sha256 and size, and every model,
   runtime and signature file the kit lists is named by the lock.

A pass shows that the kit is the one its manifest describes. It says nothing about who made the
manifest: compare the sha256 of ``KIT.json`` with the one the builder printed, through a channel
you trust, before anything else.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import stat
import sys
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

__all__ = [
    "check_kit",
    "check_kit_with_manifest",
    "check_manifest",
    "is_kit_path",
    "is_reparse_point",
    "load_manifest",
    "main",
    "normalize",
    "parse_requirements",
    "version_key",
    "wheel_name",
]

_CHUNK = 1024 * 1024
MAX_MANIFEST_BYTES = 16 * 1024 * 1024
MAX_REQUIREMENTS_BYTES = 8 * 1024 * 1024
MAX_LOCK_BYTES = 16 * 1024 * 1024
MAX_ENTRIES = 1_000_000

_SCHEMA_URL = (
    "https://agenticstiger.github.io/flux/engine/spec/offline-kit/1-0-0/FluxOfflineKit.json"
)
_ENGINE = "flux-sim-engine"
_AGENTIC = "flux-engine-agentic"
_MANIFEST = "KIT.json"
_LOCK = "flux-model-lock.json"
_REQUIREMENTS = "wheelhouse/requirements.txt"
_ROLES = ("verifier", "requirements", "wheel", "lock", "model", "runtime", "signature")

_PATH = re.compile(
    r"[A-Za-z0-9_+-][A-Za-z0-9._+-]{0,127}(/[A-Za-z0-9_+-][A-Za-z0-9._+-]{0,127}){0,7}"
)
_SHA256 = re.compile(r"[0-9a-f]{64}")
_RELEASE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+([a-z0-9.+-]{0,32})?")
_PYTHON_VERSION = re.compile(r"3\.[0-9]{1,2}")
_PLATFORM = re.compile(r"[a-z0-9_.]{1,64}")
_WHEEL_PATH = re.compile(r"wheelhouse/[A-Za-z0-9_.+-]+\.whl")
_WHEEL_FILE = re.compile(
    r"(?P<name>[A-Za-z0-9_.]+)-(?P<version>[A-Za-z0-9_.!+]+)(-[0-9][A-Za-z0-9_.]*)?"
    r"-[A-Za-z0-9_.]+-[A-Za-z0-9_.]+-[A-Za-z0-9_.]+\.whl"
)
_PIN = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)==([A-Za-z0-9][A-Za-z0-9._+!*-]*)")
_HASH = re.compile(r"--hash=sha256:([0-9a-f]{64})")

_O_BINARY = getattr(os, "O_BINARY", 0)
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)


def is_kit_path(path: str) -> bool:
    """Whether *path* follows the manifest's path rule."""
    return len(path) <= 255 and _PATH.fullmatch(path) is not None


def normalize(name: str) -> str:
    """A distribution name as pip compares it: lower case, runs of ``-``, ``_`` and ``.`` as ``-``."""
    return re.sub(r"[-_.]+", "-", name).lower()


def wheel_name(file_name: str) -> Optional[Tuple[str, str]]:
    """The normalized distribution name and the version a wheel's file name states, or ``None``."""
    found = _WHEEL_FILE.fullmatch(file_name)
    if found is None:
        return None
    return normalize(found.group("name")), found.group("version").lower()


_VERSION = re.compile(
    r"v?(?:(?P<epoch>[0-9]+)!)?(?P<release>[0-9]+(?:\.[0-9]+)*)"
    r"(?:[-_.]?(?P<pre>alpha|a|beta|b|preview|pre|c|rc)[-_.]?(?P<pre_n>[0-9]+)?)?"
    r"(?:-(?P<post_n>[0-9]+)|[-_.]?(?P<post>post|rev|r)[-_.]?(?P<post_m>[0-9]+)?)?"
    r"(?:[-_.]?(?P<dev>dev)[-_.]?(?P<dev_n>[0-9]+)?)?"
    r"(?:\+(?P<local>[a-z0-9]+(?:[-_.][a-z0-9]+)*))?"
)
_PRE = {
    "alpha": "a",
    "a": "a",
    "beta": "b",
    "b": "b",
    "c": "rc",
    "rc": "rc",
    "pre": "rc",
    "preview": "rc",
}


def version_key(version: str) -> str:
    """*version* in the one spelling PEP 440 says equal versions share, for comparing two.

    Case and a leading ``v`` do not matter, ``alpha``, ``beta``, ``c``, ``pre`` and ``preview``
    are ``a``, ``b`` and ``rc``, the separators and the missing numbers of a pre-release, a
    post-release and a development release are filled in, trailing zeros of the release are
    dropped (``0.14`` is ``0.14.0``), and the epoch and the local part are kept. Text that is
    not a version is returned lower-cased, so only an identical text equals it.
    """
    text = version.strip().lower()
    found = _VERSION.fullmatch(text)
    if found is None:
        return text
    release = [int(part) for part in found.group("release").split(".")]
    while len(release) > 1 and release[-1] == 0:
        release.pop()
    key = f"{int(found.group('epoch') or 0)}!" + ".".join(map(str, release))
    if found.group("pre"):
        key += f"{_PRE[found.group('pre')]}{int(found.group('pre_n') or 0)}"
    if found.group("post_n") is not None or found.group("post"):
        number = found.group("post_n") or found.group("post_m") or 0
        key += f".post{int(number)}"
    if found.group("dev"):
        key += f".dev{int(found.group('dev_n') or 0)}"
    if found.group("local"):
        key += "+" + re.sub(r"[-_.]", ".", found.group("local"))
    return key


# ------------------------------------------------------------------------- strict JSON


class _Fraction:
    """What a number written with a fraction or an exponent parses to, so it can be refused."""

    def __init__(self, text: str) -> None:
        self.text = text


def _no_duplicates(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    found: Dict[str, Any] = {}
    for key, value in pairs:
        if key in found:
            raise ValueError(f"the key {key!r} is given twice")
        found[key] = value
    return found


def _no_constant(name: str) -> Any:
    raise ValueError(f"{name} is not a number a manifest may hold")


def _fractions(value: Any, where: str) -> List[str]:
    if isinstance(value, _Fraction):
        return [f"{where} is written as {value.text}, with a fraction or an exponent"]
    found: List[str] = []
    if isinstance(value, dict):
        for key, member in value.items():
            found.extend(_fractions(member, f"{where}/{key}"))
    elif isinstance(value, list):
        for index, member in enumerate(value):
            found.extend(_fractions(member, f"{where}/{index}"))
    return found


def _parse(data: bytes, name: str) -> Tuple[Any, List[str]]:
    """The strict parse of *data*: the document, or a list of problems that name *name*."""
    try:
        document = json.loads(
            data.decode("utf-8"),
            object_pairs_hook=_no_duplicates,
            parse_constant=_no_constant,
            parse_float=_Fraction,
        )
    except (UnicodeDecodeError, ValueError, RecursionError) as error:
        return None, [f"{name}: is not valid JSON: {error}"]
    problems = [f"{name}: {text}" for text in _fractions(document, "")]
    return document, problems


# ------------------------------------------------------------- opening without a link


class _Unsafe(Exception):
    """Why a path cannot be used, in words that follow the path."""


def _classify(name: str, parent: int, error: OSError) -> _Unsafe:
    try:
        info = os.lstat(name, dir_fd=parent)
    except FileNotFoundError:
        return _Unsafe(f"{name!r} is missing")
    except OSError:
        return _Unsafe(f"{name!r} cannot be opened: {error.strerror or error}")
    if stat.S_ISLNK(info.st_mode):
        return _Unsafe(f"{name!r} is a link")
    if error.errno in (errno.ENOTDIR, errno.EISDIR):
        return _Unsafe(f"{name!r} is not the kind of file or directory the path needs")
    return _Unsafe(f"{name!r} cannot be opened: {error.strerror or error}")


def is_reparse_point(info: Any) -> bool:
    """Whether a stat result is a Windows reparse point (a junction or a link), from its attributes.

    Python 3.11 has no ``os.path.isjunction``, so a junction is told by the attribute the file
    system sets; where the result has none (every other platform) this is ``False``.
    """
    mask = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(getattr(info, "st_file_attributes", 0) & mask)


def _is_link(info: "os.stat_result", path: str) -> bool:
    isjunction = getattr(os.path, "isjunction", None)
    return (
        stat.S_ISLNK(info.st_mode)
        or is_reparse_point(info)
        or bool(isjunction is not None and isjunction(path))
    )


def _open_below_posix(root: str, parts: Sequence[str]) -> int:
    base = _O_CLOEXEC | _O_BINARY
    descriptor = os.open(root, os.O_RDONLY | _O_DIRECTORY | base)
    try:
        for part in parts[:-1]:
            try:
                following = os.open(
                    part, os.O_RDONLY | _O_NOFOLLOW | _O_DIRECTORY | base, dir_fd=descriptor
                )
            except OSError as error:
                raise _classify(part, descriptor, error) from error
            os.close(descriptor)
            descriptor = following
        try:
            return os.open(
                parts[-1], os.O_RDONLY | _O_NOFOLLOW | _O_NONBLOCK | base, dir_fd=descriptor
            )
        except OSError as error:
            raise _classify(parts[-1], descriptor, error) from error
    finally:
        os.close(descriptor)


def _open_below_lstat(root: str, parts: Sequence[str]) -> int:
    """The same walk where ``os.open`` takes no ``dir_fd``: ``lstat`` each step, open, compare."""
    current = root
    info: Optional["os.stat_result"] = None
    for part in parts:
        current = os.path.join(current, part)
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            raise _Unsafe(f"{part!r} is missing") from None
        except OSError as error:
            raise _Unsafe(f"{part!r} cannot be inspected: {error.strerror or error}") from error
        if _is_link(info, current):
            raise _Unsafe(f"{part!r} is a link")
    try:
        descriptor = os.open(current, os.O_RDONLY | _O_NOFOLLOW | _O_NONBLOCK | _O_BINARY)
    except OSError as error:
        raise _Unsafe(f"{parts[-1]!r} cannot be opened: {error.strerror or error}") from error
    opened = os.fstat(descriptor)
    if info is None or (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
        os.close(descriptor)
        raise _Unsafe(f"{parts[-1]!r} was replaced while it was opened")
    return descriptor


def _open_below(root: str, relative: str) -> int:
    """A descriptor for the file at *relative* below *root*, through no link at any step."""
    parts = relative.split("/")
    try:
        if os.open in os.supports_dir_fd:
            return _open_below_posix(root, parts)
        return _open_below_lstat(root, parts)
    except _Unsafe:
        raise
    except OSError as error:
        raise _Unsafe(f"cannot be opened: {error.strerror or error}") from error


def _read(root: str, relative: str, limit: int) -> bytes:
    """At most *limit* bytes of the regular file at *relative*; ``_Unsafe`` says why not."""
    descriptor = _open_below(root, relative)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise _Unsafe("is not a regular file")
    except BaseException:
        os.close(descriptor)
        raise
    with os.fdopen(descriptor, "rb", buffering=0) as stream:
        return stream.read(limit)


def _hash_below(root: str, relative: str, size: int) -> str:
    """The sha256 of the regular file at *relative*, which must be *size* bytes and stay so."""
    descriptor = _open_below(root, relative)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise _Unsafe("is not a regular file")
        if info.st_size != size:
            raise _Unsafe(f"has {info.st_size} bytes, and KIT.json says {size}")
    except BaseException:
        os.close(descriptor)
        raise
    digest = hashlib.sha256()
    total = 0
    with os.fdopen(descriptor, "rb", buffering=0) as stream:
        while total <= size:
            block = stream.read(min(_CHUNK, size + 1 - total))
            if not block:
                break
            digest.update(block)
            total += len(block)
    if total > size:
        raise _Unsafe(f"grew past the {size} bytes KIT.json says while it was read")
    if total < size:
        raise _Unsafe(f"gave {total} bytes, and KIT.json says {size}")
    return digest.hexdigest()


# ------------------------------------------------------------------------ the manifest


def load_manifest(root: str) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """``KIT.json`` of the kit at *root*, parsed strictly, or the problems that stop it."""
    if not os.path.isdir(root):
        return None, [f"{root}: is not a directory"]
    try:
        data = _read(root, _MANIFEST, MAX_MANIFEST_BYTES + 1)
    except _Unsafe as why:
        return None, [f"{_MANIFEST}: {why}"]
    if len(data) > MAX_MANIFEST_BYTES:
        return None, [f"{_MANIFEST}: is larger than {MAX_MANIFEST_BYTES} bytes"]
    document, problems = _parse(data, _MANIFEST)
    if problems:
        return None, problems
    if not isinstance(document, dict):
        return None, [f"{_MANIFEST}: is not a JSON object"]
    return document, []


def _place_problem(path: str, role: str) -> Optional[str]:
    """Why *path* is not where *role* belongs, or ``None``."""
    if role == "verifier":
        ok, place = path == "verify_kit.py", "verify_kit.py"
    elif role == "requirements":
        ok, place = path == _REQUIREMENTS, _REQUIREMENTS
    elif role == "wheel":
        ok, place = _WHEEL_PATH.fullmatch(path) is not None, "wheelhouse/<name>.whl"
    elif role == "lock":
        ok, place = path == _LOCK, _LOCK
    else:
        folder = {"model": "models/", "runtime": "runtime/", "signature": "signatures/"}[role]
        ok, place = path.startswith(folder), folder
    if ok:
        return None
    return f"{path}: the role {role} is for {place}, and this path is not there"


def _check_entry(index: int, entry: Any, problems: List[str]) -> Optional[Tuple[str, str]]:
    """One entry of ``files``; its path and role when both are usable."""
    where = f"{_MANIFEST}: files[{index}]"
    if not isinstance(entry, dict):
        problems.append(f"{where}: is not an object")
        return None
    for key in sorted(set(entry) - {"path", "role", "sha256", "size"}):
        problems.append(f"{where}: has the member {key!r}, which the format does not have")
    for key in ("path", "role", "sha256", "size"):
        if key not in entry:
            problems.append(f"{where}: lacks {key}")
    path, role = entry.get("path"), entry.get("role")
    usable = True
    if not isinstance(path, str) or not is_kit_path(path):
        problems.append(
            f"{where}: the path {path!r} breaks the path rule: segments of letters, digits, dot, "
            "underscore, plus and hyphen joined by a slash, at most 8 of them, none starting with "
            "a dot, none '.' or '..', and nothing that leaves the kit"
        )
        usable = False
    if role not in _ROLES:
        problems.append(f"{where}: the role {role!r} is not one of {', '.join(_ROLES)}")
        usable = False
    sha = entry.get("sha256")
    if not isinstance(sha, str) or _SHA256.fullmatch(sha) is None:
        problems.append(f"{where}: sha256 is not 64 lower case hex digits")
    size = entry.get("size")
    if type(size) is not int or not 1 <= size <= 1 << 40:
        problems.append(f"{where}: size is not an integer from 1 to {1 << 40}")
    if not usable:
        return None
    assert isinstance(path, str) and isinstance(role, str)
    why = _place_problem(path, role)
    if why is not None:
        problems.append(why)
        return None
    return path, role


def _distributions_problems(document: Mapping[str, Any]) -> List[str]:
    problems: List[str] = []
    listed = document.get("distributions")
    if not isinstance(listed, list) or len(listed) != 2:
        return [
            f"{_MANIFEST}: distributions holds two entries, {_AGENTIC} and {_ENGINE}, in that order"
        ]
    for entry, expected in zip(listed, (_AGENTIC, _ENGINE), strict=True):
        if (
            not isinstance(entry, dict)
            or set(entry) != {"distribution", "version"}
            or entry["distribution"] != expected
            or not isinstance(entry["version"], str)
            or _RELEASE.fullmatch(entry["version"]) is None
        ):
            problems.append(
                f"{_MANIFEST}: distributions holds {expected} and its release, in code point "
                "order of distribution, with nothing else"
            )
    return problems


def _python_problems(document: Mapping[str, Any]) -> List[str]:
    if "python" not in document:
        return []
    python = document["python"]
    if (
        not isinstance(python, dict)
        or set(python) != {"version", "platform"}
        or not isinstance(python["version"], str)
        or _PYTHON_VERSION.fullmatch(python["version"]) is None
        or not isinstance(python["platform"], str)
        or _PLATFORM.fullmatch(python["platform"]) is None
    ):
        return [
            f"{_MANIFEST}: python holds a version such as 3.12 and a platform tag, and nothing else"
        ]
    return []


def _order_problems(paths: Sequence[str]) -> List[str]:
    """Order, repeats, case twins and a path that is a file and also a directory of another."""
    problems: List[str] = []
    seen: Dict[str, str] = {}
    previous: Optional[str] = None
    for path in paths:
        if previous is not None and path == previous:
            problems.append(f"{path}: is listed more than once")
        elif previous is not None and path < previous:
            problems.append(f"{path}: comes after {previous}; paths are in code point order")
        previous = path
        twin = seen.get(path.casefold())
        if twin is None:
            seen[path.casefold()] = path
        elif twin != path:
            problems.append(f"{path}: differs only in letter case from {twin}")
    names = set(paths)
    for path in paths:
        parts = path.split("/")
        for count in range(1, len(parts)):
            parent = "/".join(parts[:count])
            if parent in names:
                problems.append(f"{path}: lies below {parent}, which is listed as a file")
    return problems


def check_manifest(document: Mapping[str, Any]) -> List[str]:
    """What a schema cannot state about a parsed ``KIT.json``; every problem found."""
    problems: List[str] = []
    allowed = {"_schemaURL", "formatVersion", "distributions", "python", "files"}
    for key in sorted(set(document) - allowed):
        problems.append(f"{_MANIFEST}: has the member {key!r}, which the format does not have")
    if document.get("_schemaURL") != _SCHEMA_URL:
        problems.append(f"{_MANIFEST}: _schemaURL is not {_SCHEMA_URL}")
    if document.get("formatVersion") != "1-0-0":
        problems.append(f"{_MANIFEST}: formatVersion is not 1-0-0")
    problems.extend(_distributions_problems(document))
    problems.extend(_python_problems(document))
    files = document.get("files")
    if not isinstance(files, list) or not 3 <= len(files) <= 4096:
        problems.append(f"{_MANIFEST}: files is a list of 3 to 4096 entries")
        return problems
    usable: List[str] = []
    roles: Dict[str, int] = {}
    for index, entry in enumerate(files):
        found = _check_entry(index, entry, problems)
        if found is not None:
            usable.append(found[0])
            roles[found[1]] = roles.get(found[1], 0) + 1
    problems.extend(_order_problems(usable))
    for role in ("verifier", "requirements"):
        if roles.get(role, 0) == 0:
            problems.append(f"{_MANIFEST}: lists no file of the role {role}")
    if roles.get("wheel", 0) == 0:
        problems.append(f"{_MANIFEST}: lists no wheel")
    return problems


# ------------------------------------------------------------------- the requirements


def parse_requirements(text: str) -> Tuple[Dict[str, Tuple[str, Set[str]]], List[str]]:
    """``wheelhouse/requirements.txt`` as pins: normalized name to version and hashes, and problems.

    Every logical line is ``NAME==VERSION`` and one or more ``--hash=sha256:HEX``, joined by
    backslash continuations; blank lines and ``#`` comments are skipped. An option, an
    environment marker, an extra, a pin that is not ``==``, a line without a hash and a name
    given twice are problems.
    """
    pins: Dict[str, Tuple[str, Set[str]]] = {}
    problems: List[str] = []
    logical: List[Tuple[int, str]] = []
    pending, start = "", 0
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.split(" #", 1)[0] if not raw.lstrip().startswith("#") else ""
        if not pending:
            start = number
        if line.rstrip().endswith("\\"):
            pending += line.rstrip()[:-1] + " "
            continue
        pending += line
        if pending.strip():
            logical.append((start, pending))
        pending = ""
    if pending.strip():
        logical.append((start, pending))
    for number, line in logical:
        where = f"{_REQUIREMENTS}: line {number}"
        tokens = line.split()
        first = tokens[0]
        if first.startswith("-"):
            problems.append(
                f"{where}: {first!r} is an option; a kit's requirements hold pins and hashes only"
            )
        elif ";" in line:
            problems.append(
                f"{where}: an environment marker is not taken; pin the wheel for one platform"
            )
        elif "[" in first:
            problems.append(
                f"{where}: {first!r} has an extra, which a kit does not take; pin each wheel"
            )
        elif _PIN.fullmatch(first) is None:
            problems.append(f"{where}: {first!r} is not pinned with ==, as NAME==VERSION")
        else:
            hashes: Set[str] = set()
            bad = False
            for token in tokens[1:]:
                found = _HASH.fullmatch(token)
                if found is None:
                    problems.append(
                        f"{where}: {token!r} is not --hash=sha256: and 64 lower case hex digits"
                    )
                    bad = True
                else:
                    hashes.add(found.group(1))
            if not bad and not hashes:
                problems.append(f"{where}: {first} has no --hash=sha256:, and every line needs one")
            elif not bad:
                name, version = first.split("==", 1)
                key = normalize(name)
                if key in pins:
                    problems.append(f"{where}: {key} is given twice")
                else:
                    pins[key] = (version.lower(), hashes)
    return pins, problems


def _wheel_problems(
    root: str, files: Mapping[str, Mapping[str, Any]], document: Mapping[str, Any]
) -> List[str]:
    try:
        data = _read(root, _REQUIREMENTS, MAX_REQUIREMENTS_BYTES + 1)
        text = data.decode("utf-8")
    except _Unsafe as why:
        return [f"{_REQUIREMENTS}: {why}"]
    except UnicodeDecodeError:
        return [f"{_REQUIREMENTS}: is not UTF-8 text"]
    if len(data) > MAX_REQUIREMENTS_BYTES:
        return [f"{_REQUIREMENTS}: is larger than {MAX_REQUIREMENTS_BYTES} bytes"]
    pins, problems = parse_requirements(text)
    named: Dict[str, str] = {}
    for path, entry in sorted(files.items()):
        if entry["role"] != "wheel":
            continue
        parsed = wheel_name(path.split("/")[-1])
        if parsed is None:
            problems.append(f"{path}: is not named as a wheel is, NAME-VERSION-TAGS.whl")
            continue
        name, version = parsed
        named[name] = version
        pinned = pins.get(name)
        if pinned is None:
            problems.append(f"{path}: the wheel is not named in {_REQUIREMENTS}")
        elif version_key(pinned[0]) != version_key(version):
            problems.append(f"{path}: {_REQUIREMENTS} pins {name}=={pinned[0]}, not {version}")
        elif entry["sha256"] not in pinned[1]:
            problems.append(f"{path}: its sha256 is not the sha256 pinned in {_REQUIREMENTS}")
    for name, (version, _) in sorted(pins.items()):
        if name not in named:
            problems.append(f"{_REQUIREMENTS}: {name}=={version} has no wheel in the kit")
    for entry in document.get("distributions") or []:
        name, version = normalize(entry["distribution"]), entry["version"].lower()
        held = named.get(name)
        if held is None or version_key(held) != version_key(version):
            problems.append(
                f"{_MANIFEST}: distributions lists {entry['distribution']} {entry['version']}, "
                "and the kit holds no wheel of that release"
            )
    return problems


# ----------------------------------------------------------------------------- the lock


def _lock_names(
    document: Any,
) -> Tuple[List[Tuple[str, str, Optional[str], Optional[int]]], List[str]]:
    """What a lock names: ``(path, role, sha256, size)`` for each file, and what is unreadable."""
    problems: List[str] = []
    names: List[Tuple[str, str, Optional[str], Optional[int]]] = []
    if not isinstance(document, dict):
        return names, [f"{_LOCK}: is not a JSON object"]
    for key, role in (("models", "model"), ("runtimes", "runtime")):
        entries = document.get(key, [])
        if not isinstance(entries, list):
            problems.append(f"{_LOCK}: {key} is not a list")
            continue
        for entry in entries:
            label = f"{role} {entry.get('name')!r}" if isinstance(entry, dict) else role
            files = entry.get("files") if isinstance(entry, dict) else None
            if not isinstance(files, list):
                problems.append(f"{_LOCK}: {label} names no files")
                continue
            for item in files:
                if (
                    isinstance(item, dict)
                    and isinstance(item.get("path"), str)
                    and isinstance(item.get("sha256"), str)
                    and type(item.get("size")) is int
                ):
                    names.append((item["path"], role, item["sha256"], item["size"]))
                else:
                    problems.append(
                        f"{_LOCK}: {label} has a file entry without a path, sha256 and size"
                    )
            signature = entry.get("signature") if isinstance(entry, dict) else None
            if signature is not None:
                bundle = signature.get("bundle") if isinstance(signature, dict) else None
                if isinstance(bundle, str):
                    names.append((bundle, "signature", None, None))
                else:
                    problems.append(f"{_LOCK}: {label} has a signature without a bundle path")
    return names, problems


def _lock_problems(root: str, files: Mapping[str, Mapping[str, Any]]) -> List[str]:
    lock_listed = _LOCK in files and files[_LOCK]["role"] == "lock"
    others = sorted(p for p, e in files.items() if e["role"] in ("model", "runtime", "signature"))
    if not lock_listed:
        return [
            f"{path}: is listed as a {files[path]['role']} file, and the kit lists no model lock "
            f"({_LOCK}), which would name it"
            for path in others
        ]
    try:
        data = _read(root, _LOCK, MAX_LOCK_BYTES + 1)
    except _Unsafe as why:
        return [f"{_LOCK}: {why}"]
    if len(data) > MAX_LOCK_BYTES:
        return [f"{_LOCK}: is larger than {MAX_LOCK_BYTES} bytes"]
    document, problems = _parse(data, _LOCK)
    if problems:
        return problems
    names, problems = _lock_names(document)
    named: Set[str] = set()
    for path, role, sha, size in names:
        named.add(path)
        listed = files.get(path)
        if listed is None:
            problems.append(
                f"{path}: the lock names it as a {role} file, and KIT.json does not list it"
            )
        elif listed["role"] != role:
            problems.append(
                f"{path}: the lock names it as a {role} file, and KIT.json lists it as "
                f"{listed['role']}"
            )
        elif sha is not None and listed["sha256"] != sha:
            problems.append(
                f"{path}: KIT.json lists the sha256 {listed['sha256']}, and the lock says {sha}"
            )
        elif size is not None and listed["size"] != size:
            problems.append(
                f"{path}: KIT.json lists {listed['size']} bytes, and the lock says {size}"
            )
    for path in others:
        if path not in named:
            problems.append(
                f"{path}: is listed as a {files[path]['role']} file, and the lock does not name it"
            )
    return problems


# ------------------------------------------------------------------------ the whole kit


def _scan(root: str, listed: Set[str]) -> List[str]:
    """Every link, every file that is not listed, every directory that holds no listed file, and
    everything that is neither a file nor a directory."""
    problems: List[str] = []
    pending: List[Tuple[str, str]] = [(root, "")]
    directories: List[str] = []
    count = 0
    isjunction = getattr(os.path, "isjunction", None)
    while pending:
        directory, prefix = pending.pop()
        try:
            entries = sorted(os.scandir(directory), key=lambda item: item.name)
        except OSError as error:
            problems.append(
                f"{prefix.rstrip('/') or '.'}: cannot be listed: {error.strerror or error}"
            )
            continue
        for entry in entries:
            count += 1
            if count > MAX_ENTRIES:
                problems.append(f"the kit holds more than {MAX_ENTRIES} entries; the scan stopped")
                return problems
            relative = prefix + entry.name
            try:
                if (
                    entry.is_symlink()
                    or (isjunction is not None and isjunction(entry.path))
                    or is_reparse_point(entry.stat(follow_symlinks=False))
                ):
                    problems.append(f"{relative}: is a link; a kit holds none")
                elif entry.is_dir(follow_symlinks=False):
                    pending.append((entry.path, relative + "/"))
                    directories.append(relative + "/")
                elif entry.is_file(follow_symlinks=False):
                    if relative not in listed and relative != _MANIFEST:
                        problems.append(f"{relative}: is not listed in {_MANIFEST}")
                else:
                    problems.append(f"{relative}: is neither a regular file nor a directory")
            except OSError as error:
                problems.append(f"{relative}: cannot be read: {error.strerror or error}")
    # Every directory prefix of a listed path, built once, so each directory is one lookup.
    held: Set[str] = set()
    for path in listed:
        cut = path.find("/")
        while cut != -1:
            held.add(path[: cut + 1])
            cut = path.find("/", cut + 1)
    for directory_name in sorted(directories):
        if directory_name not in held:
            problems.append(
                f"{directory_name.rstrip('/')}: is a directory that holds no listed file"
            )
    return problems


def check_kit_with_manifest(root: str) -> Tuple[List[str], Optional[Dict[str, Any]]]:
    """Every failure of the kit at *root*, and the manifest that was read, from one read of it."""
    document, problems = load_manifest(root)
    if document is None:
        return problems, None
    problems = check_manifest(document)
    if problems:
        return problems, document
    files = {entry["path"]: entry for entry in document["files"]}
    for path, entry in files.items():
        try:
            found = _hash_below(root, path, entry["size"])
        except _Unsafe as why:
            problems.append(f"{path}: {why}")
            continue
        if found != entry["sha256"]:
            problems.append(
                f"{path}: the sha256 is {found}, and {_MANIFEST} says {entry['sha256']}"
            )
    problems.extend(_scan(root, set(files)))
    problems.extend(_wheel_problems(root, files, document))
    problems.extend(_lock_problems(root, files))
    return problems, document


def check_kit(root: str) -> List[str]:
    """Every failure of the kit at *root*, each starting with the path it is about; none is a pass."""
    return check_kit_with_manifest(root)[0]


def main(argv: Sequence[str]) -> int:
    """Check the kit named by the one argument; print each failure; exit 0 on a pass."""
    if len(argv) != 1:
        print("usage: python3 -I verify_kit.py <kit directory>", file=sys.stderr)
        return 2
    root = argv[0]
    problems, document = check_kit_with_manifest(root)
    if problems:
        for problem in problems:
            print(problem, file=sys.stderr)
        print(f"the kit at {root} fails {len(problems)} check(s)", file=sys.stderr)
        return 1
    count = len(document["files"]) if document else 0
    print(f"offline kit {root}: every check passed, {count} files listed and found, none unlisted")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
