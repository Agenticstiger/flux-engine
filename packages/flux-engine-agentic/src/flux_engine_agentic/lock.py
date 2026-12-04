# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The model lock: read it, check what it pins, choose among its models, and write an entry.

The format and the rules are ``docs/spec/MODEL-LOCK-SPEC.md`` section 3 and section 4. A lock
names model files below its own directory with the sha256 of each, and a digest of the model
over them. This module is the reader a model-assisted mode would use before any model is
touched, in the order the specification gives:

1. :func:`read_lock` parses the lock (a byte cap, no repeated key, no ``NaN``, no number with a
   fraction or an exponent), validates it against its schema, and checks what a schema cannot
   state: the order of names and paths, a path named twice, two paths that differ only in
   letter case. It then recomputes each model's digest and refuses a stated one that differs.
2. :func:`check_files` opens each file below the lock's directory without following a link at
   any step of its path, and refuses a file whose size or sha256 differs.
3. :func:`resolve` finds ``local/<name>@<digest>`` in the lock, or refuses it.
4. :func:`signature_status` reports a signature as named and not checked, or as absent.

Nothing here fetches anything, and a failed check is a refusal and never a pass. The check
shows which files are on disk, not which weights a running server loaded.

:func:`order` is section 4's ordering, and :func:`default_model` the model it would pick by
default, which is never one whose terms are ``custom``.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from flux_engine import safeio
from flux_engine.api.agentic import (
    FLX_4108,
    FLX_4109,
    FLX_4111,
    FLX_4112,
    schema_error_messages,
)
from flux_engine.core.errors import ErrorCode, FluxError

__all__ = [
    "DEFAULT_LOCK_NAME",
    "LockedFile",
    "LockedModel",
    "ModelLock",
    "build_entry",
    "check_files",
    "copy_below",
    "default_model",
    "files_digest",
    "hash_file_below",
    "fraction_problems",
    "has_surrogate",
    "is_reparse_point",
    "order",
    "parse_strict",
    "read_below",
    "read_lock",
    "resolve",
    "signature_status",
    "split_relative",
    "structure_problem",
    "validate_document",
    "write_lock",
]

#: The lock's conventional name.
DEFAULT_LOCK_NAME = "flux-model-lock.json"

#: A lock larger than this is refused unread.
MAX_LOCK_BYTES = 16 * 1024 * 1024

_CHUNK = 1024 * 1024
_SCHEMA_NAME = "model-lock-1-0.schema.json"
_SCHEMA_URL = "https://agenticstiger.github.io/flux/engine/spec/model-lock/1-0-0/FluxModelLock.json"
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_REFERENCE = re.compile(r"local/([^@/]+)@(.+)")
_DISCLOSURE_RANK = {"full": 0, "partial": 1, "none": 2}

_O_BINARY = getattr(os, "O_BINARY", 0)
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)


@dataclass(frozen=True)
class LockedFile:
    """One file a lock names: its path below the lock's directory, sha256 and size."""

    path: str
    sha256: str
    size: int


@dataclass(frozen=True)
class LockedModel:
    """One model of a lock, or one runtime (which has a version, no format and no training data)."""

    name: str
    digest: Optional[str]
    format: Optional[str]
    files: Tuple[LockedFile, ...]
    parameters: Optional[str]
    quantization: Optional[str]
    version: Optional[str]
    source_uri: str
    revision: Optional[str]
    provider: Optional[str]
    terms: str
    spdx: Optional[str]
    licence_name: str
    licence_uri: Optional[str]
    disclosure: Optional[str]
    training_data_uri: Optional[str]
    signature: Optional[Mapping[str, str]]

    @property
    def total_size(self) -> int:
        """The sum of the sizes of its files."""
        return sum(item.size for item in self.files)


@dataclass(frozen=True)
class ModelLock:
    """A lock that was read and whose own checks passed, not yet checked against the files."""

    path: Path
    directory: Path
    models: Tuple[LockedModel, ...]
    runtimes: Tuple[LockedModel, ...]
    document: Dict[str, Any]


def _refuse(code: ErrorCode, message: str) -> FluxError:
    return FluxError(code, message)


# ----------------------------------------------------------------------------- reading


class _NotAnInteger:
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
    raise ValueError(f"{name} is not a number a lock may hold")


def _parse(text: str) -> Any:
    return json.loads(
        text,
        object_pairs_hook=_no_duplicates,
        parse_constant=_no_constant,
        parse_float=_NotAnInteger,
    )


def parse_strict(text: str) -> Any:
    """Parse JSON as a lock is parsed: no repeated key, no ``NaN``, a fraction marked.

    A number written with a fraction or an exponent parses to a marker that
    :func:`fraction_problems` finds. Raises ``ValueError`` for text that is not JSON, a repeated
    key or a constant such as ``NaN``, and ``RecursionError`` for nesting that is too deep.
    """
    return _parse(text)


def fraction_problems(document: Any) -> List[str]:
    """One message for each number of *document* written with a fraction or an exponent."""
    return _fractions(document, [], document)


def _pointer_of(parts: Sequence[Any]) -> str:
    return "".join("/" + str(part) for part in parts) or "/"


def _locate(document: Any, pointer: str) -> str:
    """Where *pointer* is, with the name of the model or runtime it falls in."""
    parts = [part for part in pointer.split("/") if part]
    if len(parts) >= 2 and parts[0] in ("models", "runtimes") and parts[1].isdigit():
        entries = document.get(parts[0]) if isinstance(document, dict) else None
        index = int(parts[1])
        if isinstance(entries, list) and index < len(entries) and isinstance(entries[index], dict):
            kind = "model" if parts[0] == "models" else "runtime"
            name = entries[index].get("name")
            if isinstance(name, str):
                return f"{kind} {name!r} ({pointer})"
    return pointer


def _fractions(value: Any, where: List[Any], document: Any) -> List[str]:
    """One message for each marked number, in document order, walked without recursion."""
    found: List[str] = []
    stack: List[Tuple[Any, List[Any]]] = [(value, where)]
    while stack:
        current, path = stack.pop()
        if isinstance(current, _NotAnInteger):
            found.append(
                f"{_locate(document, _pointer_of(path))} is written as {current.text}, with a "
                "fraction or an exponent; give a plain integer"
            )
        elif isinstance(current, dict):
            stack.extend((member, [*path, key]) for key, member in reversed(list(current.items())))
        elif isinstance(current, list):
            stack.extend(
                (member, [*path, index]) for index, member in reversed(list(enumerate(current)))
            )
    return found


#: A document of a lock, a claim or a manifest nests far less than this.
MAX_DEPTH = 32

_SURROGATE = re.compile(r"[\ud800-\udfff]")


def structure_problem(document: Any) -> Optional[str]:
    """What is wrong with how *document* is built, found without recursion, or ``None``.

    A document nested deeper than :data:`MAX_DEPTH` is one, and so is a string (a key or a
    value) that holds a lone surrogate, which no encoding can write.
    """
    stack: List[Tuple[Any, int]] = [(document, 1)]
    while stack:
        current, depth = stack.pop()
        if isinstance(current, (dict, list)):
            if depth > MAX_DEPTH:
                return f"is nested more than {MAX_DEPTH} levels deep"
            if isinstance(current, dict):
                for key, member in current.items():
                    if _SURROGATE.search(key):
                        return "holds a key with a lone surrogate, which cannot be written as text"
                    stack.append((member, depth + 1))
            else:
                stack.extend((member, depth + 1) for member in current)
        elif isinstance(current, str) and _SURROGATE.search(current):
            return "holds a string with a lone surrogate, which cannot be written as text"
    return None


def has_surrogate(text: str) -> bool:
    """Whether *text* holds a lone surrogate, which no encoding can write."""
    return _SURROGATE.search(text) is not None


def _schema() -> Mapping[str, Any]:
    text = resources.files("flux_engine_agentic").joinpath(_SCHEMA_NAME).read_text("utf-8")
    loaded = json.loads(text)
    assert isinstance(loaded, dict)
    return loaded


def split_relative(path: str) -> List[str]:
    """The segments of a path below the lock's directory, or a ``ValueError`` saying why not."""
    if not path or path.startswith("/") or "\\" in path or "\x00" in path:
        raise ValueError("is not a relative path with forward slashes")
    parts = path.split("/")
    for part in parts:
        if part in ("", ".", ".."):
            raise ValueError(f"has the segment {part!r}")
        if part.startswith("."):
            raise ValueError(f"has the segment {part!r}, which starts with a dot")
    return parts


def files_digest(files: Sequence[Mapping[str, Any]]) -> str:
    """``sha256:`` and the hex sha256 of the canonical JSON of *files* (specification section 3.2).

    The paths a lock may hold are ASCII (the schema's path rule), and for ASCII text this
    serialisation is RFC 8785's, so a verifier that canonicalises another way agrees.
    """
    text = json.dumps(list(files), sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(text.encode("ascii")).hexdigest()


def _order_problems(document: Mapping[str, Any]) -> List[str]:
    """What the schema cannot state: order, repeats, and the paths of the whole lock."""
    problems: List[str] = []
    seen: Dict[str, Tuple[str, str]] = {}
    for kind, key in (("model", "models"), ("runtime", "runtimes")):
        previous: Optional[str] = None
        for entry in document.get(key) or []:
            name = entry["name"]
            if previous is not None and name == previous:
                problems.append(f"{kind} {name!r} is named twice")
            elif previous is not None and name < previous:
                problems.append(
                    f"{kind} {name!r} comes after {previous!r}; names are in code point order"
                )
            previous = name
            last: Optional[str] = None
            for item in entry["files"]:
                path = item["path"]
                where = f"{kind} {name!r}, file {path}"
                if last is not None and path <= last:
                    problems.append(
                        f"{where}: paths are in code point order, and this one is not after {last}"
                    )
                last = path
                try:
                    split_relative(path)
                except ValueError as why:
                    problems.append(f"{where}: the path {why}")
                owner = seen.get(path.casefold())
                if owner is None:
                    seen[path.casefold()] = (f"{kind} {name!r}", path)
                elif owner[1] == path:
                    problems.append(
                        f"{where}: the path is already named by {owner[0]}; a path is named "
                        "once in the whole lock"
                    )
                else:
                    problems.append(
                        f"{where}: differs only in letter case from {owner[1]}, which "
                        f"{owner[0]} names"
                    )
    return problems


def _model_of(entry: Mapping[str, Any], *, runtime: bool) -> LockedModel:
    licence = entry["licence"]
    training = entry.get("trainingData")
    source = entry["source"]
    signature = entry.get("signature")
    return LockedModel(
        name=entry["name"],
        digest=None if runtime else entry["digest"],
        format=None if runtime else entry["format"],
        files=tuple(LockedFile(i["path"], i["sha256"], i["size"]) for i in entry["files"]),
        parameters=entry.get("parameters"),
        quantization=entry.get("quantization"),
        version=entry.get("version") if runtime else None,
        source_uri=source["uri"],
        revision=source["revision"],
        provider=None if runtime else entry["provider"],
        terms=licence["terms"],
        spdx=licence.get("spdx"),
        licence_name=licence["name"],
        licence_uri=licence.get("uri"),
        disclosure=None if training is None else training["disclosure"],
        training_data_uri=None if training is None else training.get("uri"),
        signature=None if signature is None else dict(signature),
    )


def validate_document(document: Any) -> None:
    """Steps 1 and 2 on a parsed lock: the schema, the hand checks and each model's digest.

    Raises ``FLX-4108`` for a lock that is not valid (every problem found in one step is in the
    message) and ``FLX-4109`` for a model whose stated digest is not the digest of its files.
    """
    broken = structure_problem(document)
    if broken is not None:
        raise _refuse(FLX_4108, f"the lock {broken}")
    marked = _fractions(document, [], document)
    if marked:
        raise _refuse(FLX_4108, "; ".join(marked))
    models = document.get("models") if isinstance(document, dict) else None
    for index, entry in enumerate(models if isinstance(models, list) else []):
        training = entry.get("trainingData") if isinstance(entry, dict) else None
        if isinstance(training, dict) and training.get("trainedOnRecords") is True:
            where = _locate(document, f"/models/{index}/trainingData/trainedOnRecords")
            raise _refuse(
                FLX_4108,
                f"{where}: trainedOnRecords is true; a model declared as trained or tuned on "
                "the records is refused, and the only value a lock may hold is false",
            )
    problems: List[str] = []
    for message in schema_error_messages(document, _schema()):
        pointer, _, text = message.partition(": ")
        problems.append(f"{_locate(document, pointer)}: {text}")
    if problems:
        raise _refuse(FLX_4108, "; ".join(problems))
    problems = _order_problems(document)
    if problems:
        raise _refuse(FLX_4108, "; ".join(problems))
    for entry in document["models"]:
        computed = files_digest(entry["files"])
        if entry["digest"] != computed:
            raise _refuse(
                FLX_4109,
                f"model {entry['name']!r}: the stated digest {entry['digest']} is not the "
                f"digest of its files, {computed}",
            )


def read_lock(path: "os.PathLike[str] | str") -> ModelLock:
    """Read and validate the lock at *path*: steps 1 and 2 of the specification's section 3.3.

    Raises ``FLX-4108`` for a lock that cannot be read or is not valid, and ``FLX-4109`` for a
    model whose digest is not the one of its files. A lock that is itself a link is refused.
    """
    where = Path(path)
    try:
        data = safeio.read_bytes_nofollow(where, MAX_LOCK_BYTES + 1)
    except safeio.UnsafeFileError as error:
        raise _refuse(FLX_4108, f"{where}: cannot be read: {error}") from error
    except OSError as error:
        raise _refuse(FLX_4108, f"{where}: cannot be read: {error.strerror or error}") from error
    if len(data) > MAX_LOCK_BYTES:
        raise _refuse(FLX_4108, f"{where}: is larger than {MAX_LOCK_BYTES} bytes")
    try:
        document = _parse(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as error:
        raise _refuse(FLX_4108, f"{where}: is not valid JSON: {error}") from error
    try:
        validate_document(document)
    except FluxError as error:
        raise FluxError(error.code, f"{where}: {error.detail}") from error
    absolute = Path(os.path.abspath(where))
    return ModelLock(
        path=absolute,
        directory=absolute.parent,
        models=tuple(_model_of(entry, runtime=False) for entry in document["models"]),
        runtimes=tuple(_model_of(entry, runtime=True) for entry in document.get("runtimes") or []),
        document=document,
    )


# ------------------------------------------------------------------------- the files


class _Unsafe(Exception):
    """Why a path cannot be used, in words that follow the path."""


def _classify(name: str, parent: int, error: OSError) -> _Unsafe:
    """What an ``open`` of one path segment that failed means, told by an ``lstat`` of the name."""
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


def _open_below_posix(directory: Path, parts: Sequence[str]) -> int:
    base = _O_CLOEXEC | _O_BINARY
    descriptor = os.open(directory, os.O_RDONLY | _O_DIRECTORY | base)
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


def _open_below_lstat(directory: Path, parts: Sequence[str]) -> int:
    """The same walk where ``os.open`` takes no ``dir_fd``: ``lstat`` each step, open, compare."""
    current = str(directory)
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


def _open_below(directory: Path, parts: Sequence[str]) -> int:
    if os.open in os.supports_dir_fd:
        return _open_below_posix(directory, parts)
    return _open_below_lstat(directory, parts)


def hash_file_below(
    directory: "os.PathLike[str] | str", path: str, *, expected_size: Optional[int] = None
) -> Tuple[str, int]:
    """The sha256 and size of the regular file at *path* below *directory*, never through a link.

    Every component of *path* is opened without following a link, the opened file must be a
    regular file, its size must be *expected_size* when that is given, and at most one byte more
    than that is read, in 1 MiB chunks, so a file that grows is seen and refused. Raises
    ``ValueError`` with the reason, which the caller puts after the model and the path.
    """
    try:
        parts = split_relative(path)
    except ValueError as why:
        raise ValueError(f"the path {why}") from None
    try:
        descriptor = _open_below(Path(directory), parts)
    except _Unsafe as why:
        raise ValueError(str(why)) from None
    except OSError as error:
        raise ValueError(f"cannot be opened: {error.strerror or error}") from error
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("is not a regular file")
        size = info.st_size if expected_size is None else expected_size
        if info.st_size != size:
            raise ValueError(f"has {info.st_size} bytes, and the lock says {size}")
    except BaseException:
        os.close(descriptor)
        raise
    with os.fdopen(descriptor, "rb", buffering=0) as stream:
        digest = hashlib.sha256()
        remaining = size + 1
        total = 0
        while remaining > 0:
            block = stream.read(min(_CHUNK, remaining))
            if not block:
                break
            digest.update(block)
            total += len(block)
            remaining -= len(block)
    if total > size:
        raise ValueError(f"grew past the {size} bytes the lock says while it was read")
    if total < size:
        raise ValueError(f"gave {total} bytes, and the lock says {size}")
    return digest.hexdigest(), total


def read_below(directory: "os.PathLike[str] | str", path: str, limit: int) -> bytes:
    """At most *limit* bytes of the regular file at *path* below *directory*, never through a link.

    The walk is the one :func:`hash_file_below` makes. Raises ``ValueError`` with the reason.
    """
    try:
        parts = split_relative(path)
    except ValueError as why:
        raise ValueError(f"the path {why}") from None
    try:
        descriptor = _open_below(Path(directory), parts)
    except _Unsafe as why:
        raise ValueError(str(why)) from None
    except OSError as error:
        raise ValueError(f"cannot be opened: {error.strerror or error}") from error
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ValueError("is not a regular file")
    except BaseException:
        os.close(descriptor)
        raise
    with os.fdopen(descriptor, "rb", buffering=0) as stream:
        return stream.read(limit)


def copy_below(
    directory: "os.PathLike[str] | str",
    path: str,
    destination: "os.PathLike[str] | str",
    *,
    expected_size: Optional[int] = None,
    max_size: Optional[int] = None,
) -> Tuple[str, int]:
    """Copy the regular file at *path* below *directory* to a new file, never through a link.

    The walk is the one :func:`hash_file_below` makes. The file is streamed in 1 MiB chunks to
    *destination*, which must not exist, and hashed as it goes; at most one byte more than its
    size is read, so a file that grows is seen. The size must be *expected_size* when that is
    given, and at most *max_size* when that is given. Returns the sha256 and the size of what was
    written. On any failure *destination* is removed and ``ValueError`` says why, in words that
    follow the path.
    """
    try:
        parts = split_relative(path)
    except ValueError as why:
        raise ValueError(f"the path {why}") from None
    try:
        source = _open_below(Path(directory), parts)
    except _Unsafe as why:
        raise ValueError(str(why)) from None
    except OSError as error:
        raise ValueError(f"cannot be opened: {error.strerror or error}") from error
    try:
        info = os.fstat(source)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("is not a regular file")
        size = info.st_size
        if expected_size is not None and size != expected_size:
            raise ValueError(f"has {size} bytes, and the lock says {expected_size}")
        if max_size is not None and size > max_size:
            raise ValueError(f"has {size} bytes, more than the {max_size} allowed")
    except BaseException:
        os.close(source)
        raise
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW | _O_BINARY | _O_CLOEXEC
    try:
        target = os.open(destination, flags, 0o600)
    except OSError as error:
        os.close(source)
        raise ValueError(f"cannot be copied to {destination}: {error.strerror or error}") from error
    digest = hashlib.sha256()
    total = 0
    try:
        with (
            os.fdopen(source, "rb", buffering=0) as reader,
            os.fdopen(target, "wb", buffering=0) as writer,
        ):
            while total <= size:
                block = reader.read(min(_CHUNK, size + 1 - total))
                if not block:
                    break
                digest.update(block)
                writer.write(block)
                total += len(block)
        if total > size:
            raise ValueError(f"grew past the {size} bytes it had while it was read")
        if total < size:
            raise ValueError(f"gave {total} bytes, and it had {size}")
    except BaseException:
        try:
            os.unlink(destination)
        except OSError:
            pass
        raise
    return digest.hexdigest(), total


def check_files(lock: ModelLock) -> None:
    """Step 3: every file of every model and runtime is on disk as the lock says.

    Raises ``FLX-4109`` naming the model and the path of the first that is not.
    """
    for kind, entries in (("model", lock.models), ("runtime", lock.runtimes)):
        for entry in entries:
            for item in entry.files:
                where = f"{kind} {entry.name!r}, file {item.path}"
                try:
                    found, _ = hash_file_below(lock.directory, item.path, expected_size=item.size)
                except ValueError as why:
                    raise _refuse(FLX_4109, f"{where}: {why}") from None
                if found != item.sha256:
                    raise _refuse(
                        FLX_4109,
                        f"{where}: the sha256 is {found}, and the lock says {item.sha256}",
                    )


# ---------------------------------------------------------------------- resolving, choosing


def resolve(lock: ModelLock, reference: str) -> LockedModel:
    """Step 4: the model that ``local/<name>@<digest>`` names, or ``FLX-4111``."""
    found = _REFERENCE.fullmatch(reference)
    if found is None:
        raise _refuse(
            FLX_4111, f"{reference!r} is not of the form local/<name>@sha256:<64 hex digits>"
        )
    name, digest = found.groups()
    if _DIGEST.fullmatch(digest) is None:
        raise _refuse(FLX_4111, f"{reference!r}: {digest!r} is not sha256: and 64 hex digits")
    for entry in lock.models:
        if entry.name == name:
            if entry.digest != digest:
                raise _refuse(
                    FLX_4111,
                    f"{reference!r}: the lock's {name!r} has the digest {entry.digest}, "
                    "which is not the one asked for",
                )
            return entry
    raise _refuse(FLX_4111, f"{reference!r}: the lock holds no model named {name!r}")


def signature_status(model: LockedModel) -> str:
    """A named signature is reported as not checked, never as verified; none as unsigned."""
    if model.signature is None:
        return "unsigned"
    return "signed, signature not checked"


def order(models: Sequence[LockedModel]) -> List[LockedModel]:
    """Section 4: ``open`` terms before ``custom``, then disclosure, smaller size, then name."""

    def key(model: LockedModel) -> Tuple[int, int, int, str]:
        return (
            0 if model.terms == "open" else 1,
            _DISCLOSURE_RANK.get(model.disclosure or "none", 2),
            model.total_size,
            model.name,
        )

    return sorted(models, key=key)


def default_model(lock: ModelLock) -> Optional[LockedModel]:
    """The model the ordering puts first, unless its terms are ``custom``: then there is none."""
    ranked = order(lock.models)
    if ranked and ranked[0].terms == "open":
        return ranked[0]
    return None


# --------------------------------------------------------------------------- writing

_OPEN_NAMES = {
    "Apache-2.0": "Apache License 2.0",
    "MIT": "MIT License",
    "BSD-2-Clause": "BSD 2-Clause License",
    "BSD-3-Clause": "BSD 3-Clause License",
    "ISC": "ISC License",
}

_MODEL_KEYS = (
    "name",
    "digest",
    "format",
    "files",
    "parameters",
    "quantization",
    "source",
    "provider",
    "licence",
    "trainingData",
    "signature",
)
_RUNTIME_KEYS = ("name", "version", "files", "source", "licence")
_NESTED_KEYS = {
    "source": ("uri", "revision"),
    "licence": ("terms", "spdx", "name", "uri"),
    "trainingData": ("disclosure", "uri", "trainedOnRecords"),
    "signature": ("bundle", "method"),
    "file": ("path", "sha256", "size"),
}


def _pick(value: Mapping[str, Any], keys: Sequence[str]) -> Dict[str, Any]:
    return {key: value[key] for key in keys if key in value}


def _arranged(entry: Mapping[str, Any], keys: Sequence[str]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for key in keys:
        if key not in entry:
            continue
        value = entry[key]
        if key == "files":
            value = [_pick(item, _NESTED_KEYS["file"]) for item in value]
        elif key in _NESTED_KEYS:
            value = _pick(value, _NESTED_KEYS[key])
        result[key] = value
    return result


def _lock_text(models: Sequence[Mapping[str, Any]], runtimes: Sequence[Mapping[str, Any]]) -> str:
    document: Dict[str, Any] = {
        "_schemaURL": _SCHEMA_URL,
        "formatVersion": "1-0-0",
        "models": [
            _arranged(entry, _MODEL_KEYS) for entry in sorted(models, key=lambda e: e["name"])
        ],
    }
    if runtimes:
        document["runtimes"] = [
            _arranged(entry, _RUNTIME_KEYS) for entry in sorted(runtimes, key=lambda e: e["name"])
        ]
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


def _licence_of(terms: str, spdx: Optional[str], uri: Optional[str]) -> Dict[str, Any]:
    if terms == "open":
        if spdx not in _OPEN_NAMES:
            raise _refuse(
                FLX_4112, "--licence open needs --spdx, one of " + ", ".join(sorted(_OPEN_NAMES))
            )
        licence: Dict[str, Any] = {"terms": "open", "spdx": spdx, "name": _OPEN_NAMES[spdx]}
        if uri:
            licence["uri"] = uri
        return licence
    if terms != "custom":
        raise _refuse(FLX_4112, "--licence is open or custom")
    if not uri:
        raise _refuse(
            FLX_4112, "--licence custom needs --licence-uri, where the terms are published"
        )
    licence = {"terms": "custom"}
    if spdx:
        licence["spdx"] = spdx
    licence["name"] = spdx or "Custom terms"
    licence["uri"] = uri
    return licence


def build_entry(
    *,
    lock_directory: "os.PathLike[str] | str",
    paths: Sequence[str],
    name: str,
    file_format: Optional[str],
    source_uri: str,
    revision: Optional[str],
    provider: str,
    terms: str,
    spdx: Optional[str],
    licence_uri: Optional[str],
    disclosure: str,
    training_data_uri: Optional[str],
    not_trained_on_records: bool,
    parameters: Optional[str] = None,
    quantization: Optional[str] = None,
) -> Dict[str, Any]:
    """A model entry for files below *lock_directory*, which are hashed here.

    *paths* are relative to the directory and are opened by the walk the reader uses, so a
    link at any step is refused (``FLX-4109``). A declaration that cannot be made, a format
    that cannot be inferred or a licence that does not agree with its terms is ``FLX-4112``.
    """
    if not not_trained_on_records:
        raise _refuse(
            FLX_4112,
            "--not-trained-on-records is required: it is the owner's declaration that the model "
            "was not trained or tuned on the records a profile was made from, and the engine "
            "cannot check it",
        )
    licence = _licence_of(terms, spdx, licence_uri)
    if file_format is None:
        if len(paths) == 1 and paths[0].lower().endswith(".gguf"):
            file_format = "gguf"
        else:
            raise _refuse(
                FLX_4112,
                "the format cannot be inferred: one .gguf file is gguf, and anything else "
                "needs --format gguf or --format safetensors",
            )
    files: List[Dict[str, Any]] = []
    for path in sorted(set(paths)):
        try:
            found, size = hash_file_below(lock_directory, path)
        except ValueError as why:
            raise _refuse(FLX_4109, f"model {name!r}, file {path}: {why}") from None
        files.append({"path": path, "sha256": found, "size": size})
    entry: Dict[str, Any] = {
        "name": name,
        "digest": files_digest(files),
        "format": file_format,
        "files": files,
    }
    if parameters:
        entry["parameters"] = parameters
    if quantization:
        entry["quantization"] = quantization
    entry["source"] = {"uri": source_uri, "revision": revision}
    entry["provider"] = provider
    entry["licence"] = licence
    training: Dict[str, Any] = {"disclosure": disclosure}
    if training_data_uri:
        training["uri"] = training_data_uri
    training["trainedOnRecords"] = False
    entry["trainingData"] = training
    return entry


def write_lock(path: "os.PathLike[str] | str", entry: Mapping[str, Any], *, replace: bool) -> Path:
    """Add *entry* to the lock at *path* (a new lock when there is none) and write it atomically.

    An existing lock is read and validated first. A name already in it is refused unless
    *replace*; the lock that would result is validated as a reader would, and anything wrong
    with it is ``FLX-4112``, before a byte is written. Models and paths are written sorted.
    """
    target = Path(os.path.abspath(path))
    if not target.parent.is_dir():
        raise _refuse(FLX_4112, f"{target.parent}: the lock's directory does not exist")
    models: List[Mapping[str, Any]] = []
    runtimes: List[Mapping[str, Any]] = []
    if os.path.lexists(target):
        existing = read_lock(target)
        models = list(existing.document["models"])
        runtimes = list(existing.document.get("runtimes") or [])
    if any(model["name"] == entry["name"] for model in models):
        if not replace:
            raise _refuse(
                FLX_4112,
                f"model {entry['name']!r} is already in {target}; give --replace to replace it",
            )
        models = [model for model in models if model["name"] != entry["name"]]
    models.append(entry)
    text = _lock_text(models, runtimes)
    try:
        validate_document(_parse(text))
    except FluxError as error:
        raise _refuse(
            FLX_4112, f"the lock that would result is not valid: {error.detail}"
        ) from error
    try:
        return safeio.write_text_atomic(target, text)
    except (OSError, UnicodeError) as error:
        raise _refuse(
            FLX_4112, f"{target}: cannot be written: {getattr(error, 'strerror', None) or error}"
        ) from error
