# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A worker's standard error goes to a file the engine opened, held to a cap, and is quoted once.

The tail of that file, scrubbed and escaped, is quoted in a refusal that says the worker failed
(``FLX-3127``) and appears nowhere else: not in the engine's output, not in any other file.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import List

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.generators.sandbox import _limits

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


def _fails(site: Path, text: str, staging: Path) -> str:
    worker = start(site, _WRITES_THEN_ENDS, options={"text": text}, error_dir=staging)
    try:
        with pytest.raises(FluxError) as refused:
            worker.statement(request())
    finally:
        worker.close()
    assert refused.value.code.code == "FLX-3127"
    return str(refused.value)


def test_what_a_plugin_writes_to_stderr_is_quoted_in_the_refusal_and_nowhere_else(
    site: Path, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    staging = tmp_path / "staging"
    message = _fails(site, CANARY, staging)
    assert CANARY in message
    seen = capfd.readouterr()
    assert CANARY not in seen.out + seen.err
    # The one file that holds it is the error file, in the directory the caller named.
    assert [path.parent for path in _files_holding(tmp_path, CANARY)] == [staging]


def test_without_a_directory_the_error_file_is_made_and_removed(
    site: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    worker = start(site, _WRITES_THEN_ENDS, options={"text": CANARY})
    try:
        assert len(list(scratch.iterdir())) == 1  # the worker's own directory, while it lives
        with pytest.raises(FluxError) as refused:
            worker.statement(request())
    finally:
        worker.close()
    assert CANARY in str(refused.value)
    assert list(scratch.iterdir()) == []


def test_only_the_last_two_kib_are_quoted(site: Path, tmp_path: Path) -> None:
    text = "HEAD-MARKER" + "x" * 5000 + "TAIL-MARKER"
    message = _fails(site, text, tmp_path / "staging")
    assert "TAIL-MARKER" in message and "HEAD-MARKER" not in message
    assert len(message) < 2048 + 1024


def test_the_tail_is_escaped_so_it_cannot_rewrite_the_lines_around_it(
    site: Path, tmp_path: Path
) -> None:
    message = _fails(site, "first\n\x1b[31mred\x07", tmp_path / "staging")
    assert "\x1b" not in message and "\x07" not in message and "\n" not in message
    assert "\\x1b[31mred" in message


def test_a_worker_that_ends_before_ready_quotes_its_error_output(
    site: Path, tmp_path: Path
) -> None:
    source = """
import os

os.write(2, b"canary-before-ready")
os._exit(1)
"""
    with pytest.raises(FluxError) as refused:
        start(site, source, error_dir=tmp_path / "staging")
    assert refused.value.code.code == "FLX-3127"
    assert "canary-before-ready" in str(refused.value)


def test_the_error_file_stops_at_its_cap_and_the_worker_goes_on(site: Path, tmp_path: Path) -> None:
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
    staging = tmp_path / "staging"
    worker = start(site, source, error_dir=staging)
    try:
        found = worker.statement(request())
        assert isinstance(found, dict) and found["failed"] >= 1
        assert worker.statement(request())["failed"] >= 1  # still answering
    finally:
        worker.close()
    sizes = [path.stat().st_size for path in staging.iterdir()]
    assert sizes and max(sizes) <= _limits.STDERR_CAP
