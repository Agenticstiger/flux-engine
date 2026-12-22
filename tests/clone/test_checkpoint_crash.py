# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``kill -9`` while a clone writes a tick or a checkpoint (ADR 0043 threat row C10).

A child process resumes a clone and kills itself with ``SIGKILL`` at one write point: after a
checkpoint's body blob, after its header blob, with the receipt staged but not renamed, after the
receipt and before the prune, half-way through the prune, between a tick's stream files and its
manifest, and between the manifest and the leaf line. The parent then resumes the clone to tick
12, and the head must be the head of a clone that was never interrupted, with nothing in the
checkpoints' store but the blobs the kept checkpoints cite.
"""

from __future__ import annotations

import gzip
import json
import os
import random
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any, Set

import pytest

from flux_engine.clone import clone_status, resume_clone, start_clone
from flux_engine.clone.checkpoint import decode_receipt
from flux_engine.clone.directory import CloneDirectory
from flux_engine.store import read_blob
from tests.clone._recorded import Recorded, build

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="needs SIGKILL"),
]

#: The child: resume the clone four ticks with a checkpoint after each, and die at one point.
_CHILD = r"""
import json, os, signal, sys
from pathlib import Path

args = json.loads(sys.argv[1])
point, nth = args["point"], args["nth"]
seen = [0]


def maybe_die():
    seen[0] += 1
    if seen[0] == nth:
        os.kill(os.getpid(), signal.SIGKILL)


from flux_engine import safeio
from flux_engine.clone import checkpoint as checkpoint_mod
from flux_engine.clone import directory as directory_mod
from flux_engine.clone import resume_clone
from flux_engine.store import blobs as blobs_mod
from flux_engine.store.media import NDJSON_GZIP, RECORD_JSON

checkpoint_mod.EVERY_TICKS = 1
real_write_blob = blobs_mod.write_blob
real_replace = os.replace
real_prune = blobs_mod.prune_blobs
real_remove = blobs_mod._Directory.remove
real_atomic = safeio.write_bytes_atomic
real_append = directory_mod.CloneDirectory._append_leaf
real_fsync = os.fsync
real_sync = safeio.sync_file

if point in ("body", "header"):
    wanted = NDJSON_GZIP if point == "body" else RECORD_JSON

    def write_blob(root, media_type, data, annotations=None):
        found = real_write_blob(root, media_type, data, annotations)
        if media_type == wanted:
            maybe_die()
        return found

    blobs_mod.write_blob = write_blob
elif point == "receipt-staged":

    def replace(source, target, **kwargs):
        if os.fsdecode(target).endswith("checkpoints.json"):
            maybe_die()
        return real_replace(source, target, **kwargs)

    os.replace = replace
elif point == "receipt":

    def prune_blobs(root, keep):
        maybe_die()
        return real_prune(root, keep)

    blobs_mod.prune_blobs = prune_blobs
elif point == "prune":

    def remove(self, name):
        real_remove(self, name)
        maybe_die()

    blobs_mod._Directory.remove = remove
elif point == "tick":

    def atomic(path, data, **kwargs):
        if os.fsdecode(path).endswith(".manifest.json"):
            maybe_die()
        return real_atomic(path, data, **kwargs)

    safeio.write_bytes_atomic = atomic
elif point == "leaf":

    def append(self, leaf):
        maybe_die()
        return real_append(self, leaf)

    directory_mod.CloneDirectory._append_leaf = append
elif point == "fsync":

    def fsync(descriptor):
        real_fsync(descriptor)
        maybe_die()

    def sync_file(descriptor, *, to_drive=False):
        real_sync(descriptor, to_drive=to_drive)
        if to_drive and safeio._F_FULLFSYNC is not None:
            maybe_die()  # a flush to the drive that did not go through os.fsync

    os.fsync = fsync
    safeio.sync_file = sync_file
else:
    raise SystemExit("unknown point " + point)

resume_clone(args["clone"], ticks=4)
"""


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Recorded:
    return build(tmp_path_factory.mktemp("recorded"))


@pytest.fixture(scope="module")
def honest(recorded: Recorded, tmp_path_factory: pytest.TempPathFactory) -> str:
    where = tmp_path_factory.mktemp("honest")
    return str(
        start_clone(
            recorded.bundle,
            run_id=recorded.run_id,
            state_dir=recorded.state,
            clone_dir=where / "c",
            ticks=12,
        ).head
    )


def _cited(clone: Path) -> Set[str]:
    store = clone / "checkpoints"
    cited: Set[str] = set()
    for entry in decode_receipt((clone / "checkpoints.json").read_bytes()):
        header = json.loads(read_blob(store, entry.header))
        cited |= {entry.header.hex, header["body"]["digest"][len("sha256:") :]}
        gzip.decompress(read_blob(store, header["body"]))
    return cited


def _trial(recorded: Recorded, honest: str, where: Path, point: str, nth: int) -> None:
    clone = where / "c"
    start_clone(
        recorded.bundle,
        run_id=recorded.run_id,
        state_dir=recorded.state,
        clone_dir=clone,
        ticks=3,
    )
    killed = subprocess.run(
        [
            sys.executable,
            "-c",
            _CHILD,
            json.dumps({"clone": str(clone), "point": point, "nth": nth}),
        ],
        capture_output=True,
        timeout=600,
        env={**os.environ, "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"},
    )
    assert killed.returncode == -signal.SIGKILL, killed.stderr.decode(errors="replace")[-2000:]
    committed = clone_status(clone).tick
    report = resume_clone(clone, ticks=12 - committed)
    assert report.tick == 12 and report.head == honest, (point, nth)
    assert set(os.listdir(clone / "checkpoints" / "blobs" / "sha256")) == _cited(clone)
    with CloneDirectory.open(clone) as reader:
        assert reader.check() == honest


@pytest.mark.parametrize(
    ("point", "nth"),
    [
        ("body", 1),
        ("body", 2),
        ("header", 1),
        ("header", 2),
        ("receipt-staged", 1),
        ("receipt", 1),
        ("receipt", 2),
        ("prune", 1),
        ("tick", 2),
        ("leaf", 3),
    ],
)
def test_a_kill_at_each_write_point_resumes_to_the_uninterrupted_head(
    recorded: Recorded, honest: str, tmp_path: Path, point: str, nth: int
) -> None:
    _trial(recorded, honest, tmp_path, point, nth)


@pytest.mark.slow
@pytest.mark.parametrize("trial", range(90))
def test_a_kill_at_a_random_fsync_resumes_to_the_uninterrupted_head(
    recorded: Recorded, honest: str, tmp_path: Path, trial: int
) -> None:
    # Seeded: the same trials on every run, with the ten fixed points a hundred kills (ADR 0043's
    # row C10). Four ticks and four checkpoints sync well over 40 times.
    nth = random.Random(4300 + trial).randint(1, 40)
    _trial(recorded, honest, tmp_path, "fsync", nth)


def test_the_child_resumes_whole_when_nothing_kills_it(
    recorded: Recorded, honest: str, tmp_path: Path
) -> None:
    # The harness itself: a point past every write lets the child finish, so a trial's kill is real.
    clone = tmp_path / "c"
    start_clone(
        recorded.bundle, run_id=recorded.run_id, state_dir=recorded.state, clone_dir=clone, ticks=3
    )
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            _CHILD,
            json.dumps({"clone": str(clone), "point": "body", "nth": 10_000}),
        ],
        capture_output=True,
        timeout=600,
    )
    assert done.returncode == 0, done.stderr.decode(errors="replace")[-2000:]
    report: Any = resume_clone(clone, ticks=5)
    assert report.head == honest and report.resumed_from == 7
