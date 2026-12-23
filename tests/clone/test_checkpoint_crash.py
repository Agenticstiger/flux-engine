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
from collections import Counter
from pathlib import Path
from typing import Any, List, Set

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

#: The random kills of one test, and the fsyncs they are drawn from. The child makes START fsyncs
#: before it writes a tick, then 18 for each of its four ticks with the checkpoint after it, and one
#: at the end. One kill in nine is drawn from the start and the others from the ticks. ``_reach``
#: says where they land.
TRIALS = range(90)
START, FSYNCS = 46, 118

#: The child: resume the clone four ticks with a checkpoint after each, and die at one point.
_CHILD = r"""
import json, os, signal, sys
from pathlib import Path

args = json.loads(sys.argv[1])
point, nth = args["point"], args["nth"]
seen = [0]
tick = [0]  # how many ticks the child has begun to write
places = []  # for each fsync, that number


def maybe_die():
    seen[0] += 1
    if seen[0] == nth:
        os.kill(os.getpid(), signal.SIGKILL)


from flux_engine import safeio
from flux_engine.clone import checkpoint as checkpoint_mod
from flux_engine.clone import directory as directory_mod
from flux_engine.clone import resume_clone
from flux_engine.clone import run as run_mod
from flux_engine.store import blobs as blobs_mod
from flux_engine.store.media import NDJSON_GZIP, RECORD_JSON

checkpoint_mod.EVERY_TICKS = 1
# live.json is not refreshed by the clock, so a slow machine makes the same fsyncs as a fast one.
run_mod._PUBLISH_SECONDS = float("inf")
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
        places.append(tick[0])
        maybe_die()

    def sync_file(descriptor, *, to_drive=False):
        real_sync(descriptor, to_drive=to_drive)
        if to_drive and safeio._F_FULLFSYNC is not None:
            places.append(tick[0])
            maybe_die()  # a flush to the drive that did not go through os.fsync

    real_tick = directory_mod.CloneDirectory.write_tick

    def write_tick(self, *args, **kwargs):
        tick[0] += 1
        return real_tick(self, *args, **kwargs)

    directory_mod.CloneDirectory.write_tick = write_tick
    os.fsync = fsync
    safeio.sync_file = sync_file
else:
    raise SystemExit("unknown point " + point)

resume_clone(args["clone"], ticks=4)
print(json.dumps(places))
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


def _trial(recorded: Recorded, honest: str, where: Path, point: str, nth: int) -> int:
    """Kill a child at the *nth* visit to *point*, resume, and return the tick it had committed."""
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
    return committed


def _drawn(seed: int, trial: int) -> int:
    """The fsync that random kill *trial* lands on: the same one on every run."""
    draw = random.Random(seed + trial)
    return draw.randint(1, START) if trial % 9 == 0 else draw.randint(START + 1, FSYNCS)


def _unkilled(recorded: Recorded, where: Path, point: str) -> List[int]:
    """Run the child to its end; for ``fsync``, how many ticks it had begun to write at each one."""
    clone = where / "c"
    start_clone(
        recorded.bundle, run_id=recorded.run_id, state_dir=recorded.state, clone_dir=clone, ticks=3
    )
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            _CHILD,
            json.dumps({"clone": str(clone), "point": point, "nth": 10_000}),
        ],
        capture_output=True,
        timeout=600,
        env={**os.environ, "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"},
    )
    assert done.returncode == 0, done.stderr.decode(errors="replace")[-2000:]
    return list(json.loads(done.stdout.splitlines()[-1]))


def _reach(recorded: Recorded, where: Path, seed: int) -> None:
    """Hold the random kills of *seed* to their aim: 70 of 90 in the ticks, and 10 in each tick.

    A change that adds fsyncs to the start, or takes some from the ticks, moves the kills. When it
    moves too many out of the ticks this fails, and START and FSYNCS need their new values.
    """
    places = _unkilled(recorded, where, "fsync")
    assert len(places) >= FSYNCS
    found = Counter(places[_drawn(seed, trial) - 1] for trial in TRIALS)
    assert sum(found.values()) - found[0] >= 70, found
    assert all(found[tick] >= 10 for tick in (1, 2, 3, 4)), found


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
@pytest.mark.parametrize("trial", TRIALS)
def test_a_kill_at_a_random_fsync_resumes_to_the_uninterrupted_head(
    recorded: Recorded, honest: str, tmp_path: Path, trial: int
) -> None:
    # Seeded: the same trials on every run, with the ten fixed points a hundred kills (ADR 0043's
    # row C10).
    _trial(recorded, honest, tmp_path, "fsync", _drawn(4300, trial))


def test_the_random_kills_reach_every_tick(recorded: Recorded, tmp_path: Path) -> None:
    _reach(recorded, tmp_path, 4300)


def test_the_child_resumes_whole_when_nothing_kills_it(
    recorded: Recorded, honest: str, tmp_path: Path
) -> None:
    # The harness itself: a point past every write lets the child finish, so a trial's kill is real.
    _unkilled(recorded, tmp_path, "body")
    report: Any = resume_clone(tmp_path / "c", ticks=5)
    assert report.head == honest and report.resumed_from == 7
