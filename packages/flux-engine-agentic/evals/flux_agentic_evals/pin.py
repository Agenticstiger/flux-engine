# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Fetch the model and the server the model lock pins, and check them against the lock.

    python -m flux_agentic_evals.pin show
    python -m flux_agentic_evals.pin cache-key
    python -m flux_agentic_evals.pin path NAME DIRECTORY
    python -m flux_agentic_evals.pin fetch DIRECTORY

The lock, ``flux-model-lock.json``, is the one place the pin lives: the model's files and the
server's archive, each with the revision it was taken at, its size and its sha256. ``fetch``
builds each address from the lock's ``source`` (never from anything else), refuses a source on a
host other than the two that publish these files, or with a port or credentials, sends nothing but a plain GET with no credential, refuses
a redirect that leaves https, stops at the size the lock names, and keeps a file only when its
sha256 is the lock's. Whatever is in DIRECTORY already and matches is not fetched again. After
the fetch the engine's own lock reader checks every file once more, as ``fluxsim models check``
does. Nothing is installed or run here.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import IO, Any, Callable, Dict, List, Optional, Sequence

from flux_engine_agentic.lock import LockedFile, LockedModel, ModelLock, check_files, read_lock

__all__ = [
    "ALLOWED_HOSTS",
    "LOCK_FILE",
    "cache_key",
    "download_url",
    "fetch_pinned",
    "main",
    "path_of",
    "show",
]

LOCK_FILE = Path(__file__).resolve().parent.parent / "flux-model-lock.json"

#: Where each kind of source publishes: a model repository and a release page.
ALLOWED_HOSTS = ("huggingface.co", "github.com")

_CHUNK = 1024 * 1024

#: What fetches an address: it returns a readable, closable reply. Tests give their own.
Opener = Callable[[str], Any]


class PinError(RuntimeError):
    """A file that could not be fetched, or did not match the lock."""


def download_url(entry: LockedModel, item: LockedFile) -> str:
    """The address of one locked file, from the entry's source and the file's name alone."""
    source = urllib.parse.urlsplit(entry.source_uri)
    if (
        source.scheme != "https"
        or source.netloc != source.hostname
        or source.hostname not in ALLOWED_HOSTS
        or source.query
        or source.fragment
    ):
        raise PinError(
            f"{entry.name}: the source {entry.source_uri} is not an https page on {' or '.join(ALLOWED_HOSTS)}"
        )
    if not entry.revision:
        raise PinError(f"{entry.name}: the lock names no revision")
    name = item.path.rsplit("/", 1)[-1]
    base = entry.source_uri.rstrip("/")
    if source.hostname == "huggingface.co":
        return f"{base}/resolve/{urllib.parse.quote(entry.revision)}/{urllib.parse.quote(name)}"
    return (
        f"{base}/releases/download/{urllib.parse.quote(entry.revision)}/{urllib.parse.quote(name)}"
    )


class _HttpsOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> Optional[urllib.request.Request]:
        if not newurl.startswith("https://"):
            raise urllib.error.HTTPError(newurl, code, "a redirect that leaves https", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url: str) -> Any:
    opener = urllib.request.build_opener(_HttpsOnly)
    request = urllib.request.Request(url, headers={"User-Agent": "flux-engine-evals"}, method="GET")
    return opener.open(request, timeout=120)


def _matches(path: Path, item: LockedFile) -> bool:
    if not path.is_file() or path.is_symlink() or path.stat().st_size != item.size:
        return False
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest() == item.sha256


def _download(url: str, target: Path, item: LockedFile, opener: Opener = _open) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    digest = hashlib.sha256()
    received = 0
    try:
        with opener(url) as response, partial.open("wb") as handle:
            while True:
                chunk = response.read(_CHUNK)
                if not chunk:
                    break
                received += len(chunk)
                if received > item.size:
                    raise PinError(f"{item.path}: more than the {item.size} bytes the lock names")
                digest.update(chunk)
                handle.write(chunk)
        if received != item.size or digest.hexdigest() != item.sha256:
            raise PinError(f"{item.path}: the bytes fetched are not the file the lock names")
        os.replace(partial, target)
    finally:
        if partial.exists():
            partial.unlink()


def _entries(lock: ModelLock) -> List[LockedModel]:
    return [*lock.models, *lock.runtimes]


def fetch_pinned(directory: Path, lock_path: Path = LOCK_FILE, opener: Opener = _open) -> ModelLock:
    """Put every file of the lock below *directory*, with a copy of the lock, and check them all."""
    lock = read_lock(lock_path)
    directory.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(lock_path, directory / lock_path.name)
    for entry in _entries(lock):
        for item in entry.files:
            target = directory.joinpath(*item.path.split("/"))
            if _matches(target, item):
                print(f"cached  {item.path}")
                continue
            url = download_url(entry, item)
            print(f"fetch   {url}")
            _download(url, target, item, opener)
    placed = read_lock(directory / lock_path.name)
    check_files(placed)
    return placed


def show(lock_path: Path = LOCK_FILE) -> Dict[str, Any]:
    """What the lock pins, for a log line or a cache key."""
    lock = read_lock(lock_path)
    return {
        entry.name: {
            "digest": entry.digest,
            "revision": entry.revision,
            "files": [
                {
                    "path": item.path,
                    "sha256": item.sha256,
                    "size": item.size,
                    "url": download_url(entry, item),
                }
                for item in entry.files
            ],
        }
        for entry in _entries(lock)
    }


def cache_key(lock_path: Path = LOCK_FILE) -> str:
    """The sha256 of every locked file, in lock order: a cache key that changes with the pin."""
    lock = read_lock(lock_path)
    return "-".join(item.sha256 for entry in _entries(lock) for item in entry.files)


def path_of(name: str, directory: Path, lock_path: Path = LOCK_FILE) -> Path:
    """Where the first file of the locked model or runtime *name* lies below *directory*."""
    for entry in _entries(read_lock(lock_path)):
        if entry.name == name:
            return directory.joinpath(*entry.files[0].path.split("/"))
    raise PinError(f"the lock holds no model or runtime named {name}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m flux_agentic_evals.pin")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("show")
    commands.add_parser("cache-key")
    where = commands.add_parser("path")
    where.add_argument("name")
    where.add_argument("directory", type=Path)
    sub = commands.add_parser("fetch")
    sub.add_argument("directory", type=Path)
    arguments = parser.parse_args(argv)
    if arguments.command == "show":
        print(json.dumps(show(), indent=2))
        return 0
    if arguments.command == "cache-key":
        print(cache_key())
        return 0
    if arguments.command == "path":
        print(path_of(arguments.name, arguments.directory))
        return 0
    fetch_pinned(arguments.directory)
    print("every file matches the lock")
    return 0


if __name__ == "__main__":
    sys.exit(main())
