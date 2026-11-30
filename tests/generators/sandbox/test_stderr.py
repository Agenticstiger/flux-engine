# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A worker's standard error goes to a file the engine opened, held to a cap, and is quoted once.

The tail of that file, scrubbed and escaped, is quoted in a refusal that says the worker failed
(``FLX-3127``) and appears nowhere else: not in the engine's output, not in any other file.
"""

from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path
from typing import Any, List

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.generators.sandbox import _host, _limits

from .conftest import request, start

pytestmark = pytest.mark.integration

CANARY = "canary-7f3a91c2-e45b-4d0c"

_WRITES_THEN_ENDS = """
import os


class Generator:
    def __init__(self, options):
        self.options = options

    def statement(self, request):
        os.write(2, self.options["text"].encode("utf-8"))
        os._exit(7)

    def generate(self, request, start, stop):
        return []


def factory(options):
    return Generator(options)
"""


def _files_holding(root: Path, text: str) -> List[Path]:
    return [
        path for path in root.rglob("*") if path.is_file() and text.encode() in path.read_bytes()
    ]


def _fails(site: Path, text: str) -> str:
    worker = start(site, _WRITES_THEN_ENDS, options={"text": text})
    try:
        with pytest.raises(FluxError) as refused:
            worker.statement(request())
    finally:
        worker.close()
    assert refused.value.code.code == "FLX-3127"
    return str(refused.value)


@pytest.fixture
def scratch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty temporary directory the engine makes its error directories in."""
    place = tmp_path / "scratch"
    place.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(place))
    return place


def test_what_a_plugin_writes_to_stderr_is_quoted_in_the_refusal_and_nowhere_else(
    site: Path, tmp_path: Path, scratch: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    message = _fails(site, CANARY)
    assert CANARY in message
    seen = capfd.readouterr()
    assert CANARY not in seen.out + seen.err
    # The one file that held it was the error file, and it is gone with its directory.
    assert _files_holding(tmp_path, CANARY) == []


def test_no_directory_is_left_after_a_worker_that_dies_on_its_own(
    site: Path, scratch: Path
) -> None:
    message = _fails(site, CANARY)
    assert CANARY in message
    assert list(scratch.iterdir()) == []


def test_the_directory_is_gone_while_the_worker_lives_and_after_a_normal_stop(
    site: Path, scratch: Path
) -> None:
    worker = start(site, _WRITES_THEN_ENDS, options={"text": "x"})
    # Removed once the worker runs: the open descriptors hold the file, so an engine that is
    # killed leaves nothing on disk.
    assert list(scratch.iterdir()) == []
    worker.close()
    assert list(scratch.iterdir()) == []


def _at_start(monkeypatch: pytest.MonkeyPatch, scratch: Path) -> List[Any]:
    """What the scratch directory holds when the worker process is started, and the open flags."""
    seen: List[Any] = []
    real_popen = _host.subprocess.Popen
    real_open = _host.os.open

    def opened(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if str(path).endswith(".err"):
            seen.append(("open", flags, args))
        return real_open(path, flags, *args, **kwargs)

    def popen(argv: Any, **kwargs: Any) -> Any:
        for directory in scratch.iterdir():
            seen.append(("dir", directory, stat.S_IMODE(directory.stat().st_mode)))
            for file in directory.iterdir():
                seen.append(("file", file, stat.S_IMODE(file.stat().st_mode)))
        seen.append(("argv", repr((argv, kwargs.get("env")))))
        return real_popen(argv, **kwargs)

    monkeypatch.setattr(_host.os, "open", opened)
    monkeypatch.setattr(_host.subprocess, "Popen", popen)
    return seen


def test_no_directory_is_left_after_a_worker_ended_at_its_wall_clock(
    site: Path, scratch: Path
) -> None:
    source = """
import time


class Generator:
    def statement(self, request):
        time.sleep(60)

    def generate(self, request, start, stop):
        return []


def factory(options):
    return Generator()
"""
    worker = start(site, source, limits=_host.Limits(wall_seconds=1.5))
    try:
        with pytest.raises(FluxError) as refused:
            worker.statement(request())
    finally:
        worker.close()
    assert "wall-clock limit" in str(refused.value)
    assert list(scratch.iterdir()) == []


def test_no_directory_is_left_after_a_start_that_fails(
    scratch: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def popen(argv: Any, **kwargs: Any) -> None:
        raise OSError("no such interpreter")

    monkeypatch.setattr(_host.subprocess, "Popen", popen)
    with pytest.raises(OSError):
        _host._Worker(["python"], _host.Limits())
    assert list(scratch.iterdir()) == []


def test_no_directory_is_left_when_the_error_file_cannot_be_made(
    scratch: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_open = os.open

    def refuse(path: Any, *args: Any, **kwargs: Any) -> int:
        if str(path).endswith(".err"):
            raise OSError("read-only")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(_host.os, "open", refuse)
    with pytest.raises(OSError):
        _host._Worker(["python"], _host.Limits())
    assert list(scratch.iterdir()) == []


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_the_directory_is_private_and_the_file_is_owner_only(
    site: Path, scratch: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _at_start(monkeypatch, scratch)
    worker = start(site, _WRITES_THEN_ENDS, options={"text": "x"})
    worker.close()
    modes = {kind: mode for kind, _, mode in (item for item in seen if item[0] in ("dir", "file"))}
    assert modes == {"dir": 0o700, "file": 0o600}
    created = [flags for kind, flags, _ in (item for item in seen if item[0] == "open")]
    assert created and created[0] & os.O_CREAT and created[0] & os.O_EXCL
    assert created[0] & os.O_NOFOLLOW and ("open", created[0], (0o600,)) in seen


def test_the_worker_is_given_no_path_of_its_error_file(
    site: Path, scratch: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    at_start = _at_start(monkeypatch, scratch)
    seen: List[str] = []
    real_put = _host._Worker.put

    def put(self: Any, document: Any) -> None:
        seen.append(repr(document))
        real_put(self, document)

    monkeypatch.setattr(_host._Worker, "put", put)
    worker = start(site, _WRITES_THEN_ENDS, options={"text": "x"})
    worker.close()
    (directory,) = [item[1] for item in at_start if item[0] == "dir"]
    seen += [item[1] for item in at_start if item[0] == "argv"]
    assert len(seen) >= 2
    for text in seen:
        assert directory.name not in text and str(scratch) not in text


def test_only_the_last_two_kib_are_quoted(site: Path) -> None:
    text = "HEAD-MARKER" + "x" * 5000 + "TAIL-MARKER"
    message = _fails(site, text)
    assert "TAIL-MARKER" in message and "HEAD-MARKER" not in message
    assert len(message) < 2048 + 1024


def test_the_tail_is_escaped_so_it_cannot_rewrite_the_lines_around_it(site: Path) -> None:
    message = _fails(site, "first\n\x1b[31mred\x07")
    assert "\x1b" not in message and "\x07" not in message and "\n" not in message
    assert "\\x1b[31mred" in message


def test_a_worker_that_ends_before_ready_quotes_its_error_output(site: Path) -> None:
    source = """
import os

os.write(2, b"canary-before-ready")
os._exit(1)
"""
    with pytest.raises(FluxError) as refused:
        start(site, source)
    assert refused.value.code.code == "FLX-3127"
    assert "canary-before-ready" in str(refused.value)


def test_the_error_file_stops_at_its_cap_and_the_worker_goes_on(site: Path, scratch: Path) -> None:
    source = """
import os


class Generator:
    def statement(self, request):
        failed = 0
        for _ in range(6):
            try:
                os.write(2, b"x" * (1 << 19))
            except OSError:
                failed += 1
        return {"failed": failed}

    def generate(self, request, start, stop):
        return []


def factory(options):
    return Generator()
"""
    worker = start(site, source)
    try:
        found = worker.statement(request())
        assert isinstance(found, dict) and found["failed"] >= 1
        assert worker.statement(request())["failed"] >= 1  # still answering
        reader = worker._worker._reader
        assert reader is not None
        size = os.fstat(reader).st_size
    finally:
        worker.close()
    assert 0 < size <= _limits.STDERR_CAP
