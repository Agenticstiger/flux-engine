# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``kill -9`` while a model-assisted clone stores an outcome or makes a tick (ADR 0044 threat row M4).

A child process resumes a clone whose model never answers the same way twice, and kills itself
with ``SIGKILL`` at one write point: after an outcome's blob and before its index line, half-way
through an index line, after the line and before the tick is made, before a tick's manifest, and,
in the slow trials, after a random sync. The parent resumes the clone to tick 12 with another such
model and checks what row M4 asks: every outcome the child indexed is still there and was reused,
not asked again; every leaf binds exactly the outcomes the index holds for its tick; and a replay
with no model at all reaches the resumed head, so no row rests on an answer that was not recorded.
"""

from __future__ import annotations

import json
import os
import random
import signal
import subprocess
import sys
from pathlib import Path
from typing import Dict, List

import pytest

if not os.environ.get("FLUX_AGENTIC_INSTALLED"):
    pytest.importorskip("flux_engine_agentic")

from flux_engine.clone import clone_status, replay_clone, resume_clone, start_clone  # noqa: E402
from flux_engine.clone import leaf as leaf_mod  # noqa: E402
from flux_engine.clone.directory import CloneDirectory  # noqa: E402
from flux_engine_agentic.outcomes import OutcomeStore  # noqa: E402
from tests.agentic._skills import FakeClient, driver  # noqa: E402
from tests.clone._recorded import Recorded, build  # noqa: E402

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="needs SIGKILL"),
]

#: The child: resume the clone nine ticks (cadences at 4, 7 and 10, two calls each) and die at one point.
_CHILD = r"""
import json, os, signal, sys

args = json.loads(sys.argv[1])
point, nth = args["point"], args["nth"]
seen = [0]


def maybe_die():
    seen[0] += 1
    if seen[0] == nth:
        os.kill(os.getpid(), signal.SIGKILL)


from flux_engine import safeio
from flux_engine.clone import resume_clone
from flux_engine_agentic import outcomes as outcomes_mod
from tests.agentic._skills import FakeClient, driver

real_write_blob = outcomes_mod.write_blob
real_append = outcomes_mod.append_line
real_atomic = safeio.write_bytes_atomic
real_sync = safeio.sync_file

if point == "outcome-blob":

    def write_blob(root, media_type, data, annotations=None):
        found = real_write_blob(root, media_type, data, annotations)
        maybe_die()
        return found

    outcomes_mod.write_blob = write_blob
elif point == "index-half":

    def append(path, line):
        seen[0] += 1
        if seen[0] == nth:
            with safeio.open_append(path) as stream:
                stream.write(line[: len(line) // 2])
                stream.flush()
                os.fsync(stream.fileno())
            os.kill(os.getpid(), signal.SIGKILL)
        real_append(path, line)

    outcomes_mod.append_line = append
elif point == "index":

    def append(path, line):
        real_append(path, line)
        maybe_die()

    outcomes_mod.append_line = append
elif point == "tick":

    def atomic(path, data, **kwargs):
        if os.fsdecode(path).endswith(".manifest.json"):
            maybe_die()
        return real_atomic(path, data, **kwargs)

    safeio.write_bytes_atomic = atomic
elif point == "fsync":

    def sync_file(descriptor, *, to_drive=False):
        real_sync(descriptor, to_drive=to_drive)
        maybe_die()

    safeio.sync_file = sync_file
else:
    raise SystemExit("unknown point " + point)

resume_clone(args["clone"], ticks=9, agentic=driver(FakeClient(vary=True)))
"""


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Recorded:
    return build(tmp_path_factory.mktemp("recorded"))


def _by_tick(store: OutcomeStore) -> Dict[int, List[str]]:
    found: Dict[int, List[str]] = {}
    for item in store:
        tick = item.key.seed_path[-1] * 3 + 1
        found.setdefault(tick, []).append(item.descriptor.digest)
    return found


def _trial(recorded: Recorded, where: Path, point: str, nth: int) -> None:
    clone = where / "c"
    start_clone(
        recorded.bundle,
        run_id=recorded.run_id,
        state_dir=recorded.state,
        clone_dir=clone,
        ticks=3,
        agentic=driver(FakeClient(vary=True)),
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
    indexed = OutcomeStore.open(clone, writer=False).outcomes()
    committed = clone_status(clone).tick
    client = FakeClient(vary=True)
    report = resume_clone(clone, ticks=12 - committed, agentic=driver(client))
    assert report.tick == 12, (point, nth)
    store = OutcomeStore.open(clone, writer=False)
    # Every outcome the child indexed was kept and reused; only the calls it never indexed were asked.
    assert store.outcomes()[: len(indexed)] == indexed, (point, nth)
    assert len(client.asked) == 8 - len(indexed), (point, nth)
    # Each leaf binds exactly the outcomes the index holds for its tick, in order.
    held = _by_tick(store)
    with CloneDirectory.open(clone) as reader:
        for tick, data in enumerate(reader.leaves()[1:], start=1):
            called = leaf_mod.tick_calls_of(leaf_mod.read_leaf(data))
            assert called is not None
            assert [call.outcome for call in called.calls] == held.get(tick, []), (point, nth)
    # And the stored outcomes alone, with no model, give the head.
    assert (
        replay_clone(
            recorded.bundle,
            run_id=recorded.run_id,
            state_dir=recorded.state,
            through=12,
            assert_head=report.head,
            agentic=driver(None, store=OutcomeStore.open(clone, writer=False)),
        )
        == report.head
    )


@pytest.mark.parametrize(
    ("point", "nth"),
    [
        ("outcome-blob", 1),
        ("outcome-blob", 2),
        ("outcome-blob", 5),
        ("index-half", 1),
        ("index-half", 4),
        ("index", 1),
        ("index", 2),
        ("index", 6),
        ("tick", 1),
        ("tick", 4),
    ],
)
def test_a_kill_at_each_write_point_keeps_every_indexed_outcome_and_replays(
    recorded: Recorded, tmp_path: Path, point: str, nth: int
) -> None:
    _trial(recorded, tmp_path, point, nth)


@pytest.mark.slow
@pytest.mark.parametrize("trial", range(90))
def test_a_kill_at_a_random_sync_keeps_every_indexed_outcome_and_replays(
    recorded: Recorded, tmp_path: Path, trial: int
) -> None:
    # Seeded: the same trials on every run, with the ten fixed points a hundred kills (row M4).
    # Nine ticks, six outcomes and their index lines sync well over 40 times.
    nth = random.Random(4400 + trial).randint(1, 40)
    _trial(recorded, tmp_path, "fsync", nth)
