# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``kill -9`` while a clone sends a tick to Kafka, and a pause longer than Kafka remembers (ADR 0045).

**The kills.** A tick is committed in the clone directory first and then sent as one transaction: its
records, one progress record, the commit. A child process resumes a clone into a real broker and
kills itself with ``SIGKILL`` at one of five places (:data:`PLACES`). The next child resumes the same
clone and is killed again, ten times in a row, and at the end the clone is resumed to a tick it would
have reached anyway. After each kill the progress names every tick up to the last one Kafka holds
whole, once and in order. At the end a read-committed consumer sees the records of a clone that was
never killed, each once and in the same order for each key, and the clone has the same head.

Ten clones with ten kills each: a hundred kills, twenty at each place, the same ones on every run.

**The pause.** A broker forgets a ``transactional.id`` that nobody used for
``transactional.id.expiration.ms``, seven days by default. A clone that goes on after that is a new
producer to the broker, so nothing it knew of the earlier one fences it any more. The tests take a
broker that forgets after seconds, and wait until it says that the id is gone.

Skipped without confluent-kafka or a working Docker.
"""

from __future__ import annotations

import json
import os
import random
import signal
import subprocess
import sys
import uuid
from collections import Counter
from pathlib import Path
from typing import Dict, Iterator, List, NamedTuple, Tuple

import pytest

pytest.importorskip("confluent_kafka")

from flux_engine.clone import clone_status, resume_clone  # noqa: E402
from flux_engine.clone._kafka_target import KafkaRowTarget  # noqa: E402
from flux_engine.clone.directory import CloneDirectory  # noqa: E402
from flux_engine.core.errors import FluxError  # noqa: E402
from tests.clone._recorded import EVENTS, Recorded  # noqa: E402
from tests.clone.test_kafka_target_live import (  # noqa: E402, F401 - the fixtures are used by name
    Cluster,
    cluster,
    grade,
    one_broker,
    progress_of,
    read_all,
    recorded,
    run_clone,
    target_of,
)
from tests.sinks.test_kafka_integration import _wait  # noqa: E402

pytestmark = [
    pytest.mark.integration,
    pytest.mark.slow,
    pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="needs SIGKILL"),
]

#: Where a child dies while it sends a tick, in the order it gets there.
PLACES = (
    "directory",  # the tick is in the clone directory and no transaction is open
    "records",  # the transaction is open and holds some records of the tick, not all
    "progress",  # it holds every record of the tick, and no progress record
    "uncommitted",  # it holds the progress record too, and is not committed
    "committed",  # it is committed, and the clone does not know yet
)
CLONES, KILLS = range(10), 10
#: A child makes three ticks, and one before them when the last child left one unsent. It dies in one
#: of the first three it sends.
CHILD_TICKS = 3
#: Past every tick the children of one clone can commit.
LAST_TICK = KILLS * CHILD_TICKS + 2

#: The child: resume the clone into Kafka and die at one place of one tick. It says where on its way.
_CHILD = r"""
import json, os, signal, sys
from pathlib import Path

args = json.loads(sys.argv[1])
sent = [0]  # the ticks this child has begun to send
records = [0]  # the records of the tick in hand


def die(place):
    print(place, flush=True)
    os.kill(os.getpid(), signal.SIGKILL)


from flux_engine.clone import resume_clone
from flux_engine.clone._kafka_target import KafkaRowTarget
from flux_engine.sinks import _kafka_broker as broker_mod
from flux_engine.sinks.kafka import KafkaSettings
from flux_engine.sinks.receipts import RecordedGrade
from flux_engine.stages import deliver

deliver.privacy_grade_of = lambda *args, **kwargs: RecordedGrade(grade="P1")
settings = KafkaSettings.parse(
    args["bootstrap"], {"audience": "internal", "timeout": "60", "topic-prefix": args["prefix"]}
)
broker = broker_mod.ConfluentBroker(
    settings.client(), lambda: broker_mod.Credentials(), lambda: []
)
target = KafkaRowTarget(settings, broker=broker, prefix_given=True)

txn = broker_mod._ConfluentTxn
begin, produce, commit = txn.begin, txn.produce, txn.commit_records


def here(place):
    return args["place"] == place and sent[0] == args["nth"]


def begin_(self):
    sent[0] += 1
    records[0] = 0
    if here("directory"):
        die("directory")
    begin(self)


def produce_(self, topic, *rest):
    if topic == target.progress_topic:
        if here("progress"):
            self._flush()  # the broker holds them, so there is something to take back
            die("progress")
        produce(self, topic, *rest)
        if here("uncommitted"):
            self._flush()
            die("uncommitted")
        return
    if here("records") and records[0] == args["records"]:  # one more is about to come
        self._flush()
        die("records")
    produce(self, topic, *rest)
    records[0] += 1


def commit_(self):
    commit(self)
    if here("committed"):
        die("committed")


txn.begin, txn.produce, txn.commit_records = begin_, produce_, commit_
clone = Path(args["clone"])
target.attach(clone)
resume_clone(clone, ticks=args["ticks"], relay=target)
target.close()
print("whole", sent[0], flush=True)
"""


def _child(
    cluster: Cluster,  # noqa: F811
    clone: Path,
    prefix: str,
    place: str,
    nth: int = 1,
    records: int = 1,
) -> Tuple[int, str]:
    """Run the child; its return code and where it says it died."""
    asked = {
        "bootstrap": cluster.bootstrap,
        "clone": str(clone),
        "prefix": prefix,
        "place": place,
        "nth": nth,
        "records": records,
        "ticks": CHILD_TICKS,
    }
    done = subprocess.run(
        [sys.executable, "-c", _CHILD, json.dumps(asked)],
        capture_output=True,
        text=True,
        timeout=300,
        env={**os.environ, "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"},
    )
    assert done.stdout, done.stderr[-2000:]
    return done.returncode, done.stdout.strip().splitlines()[-1]


def _by_key(cluster: Cluster, prefix: str) -> Dict[bytes, List[bytes]]:  # noqa: F811
    """The values a read-committed consumer sees for each key, in the order it sees them."""
    found: Dict[bytes, List[bytes]] = {}
    for key, value in read_all(cluster, f"{prefix}{EVENTS}"):
        found.setdefault(key, []).append(value)
    return found


def _ticks(cluster: Cluster, target: KafkaRowTarget) -> List[int]:  # noqa: F811
    return [record["tick"] for record in progress_of(cluster, target)]


def _wait_for(cluster: Cluster, target: KafkaRowTarget, tick: int) -> None:  # noqa: F811
    """Wait until a reader sees *tick*: a commit can be answered a moment before one does."""
    _wait(f"tick {tick}", lambda: tick in _ticks(cluster, target), 30)


class Whole(NamedTuple):
    """A clone that nothing killed: its head, its records by key, and how many each tick has."""

    head: str
    by_key: Dict[bytes, List[bytes]]
    counts: Dict[int, int]


@pytest.fixture(scope="module")
def whole(
    cluster: Cluster,  # noqa: F811
    recorded: Recorded,  # noqa: F811
    tmp_path_factory: pytest.TempPathFactory,
) -> Whole:
    prefix = f"whole{uuid.uuid4().hex[:8]}."
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            "flux_engine.stages.deliver.privacy_grade_of",
            lambda *args, **kwargs: _p1(),
        )
        target = target_of(cluster, prefix)
        clone = run_clone(recorded, tmp_path_factory.mktemp("whole"), target, LAST_TICK)
    _wait_for(cluster, target, LAST_TICK)
    counts = {record["tick"]: record["record"] for record in progress_of(cluster, target)}
    return Whole(clone_status(clone).head, _by_key(cluster, prefix), counts)


def _p1() -> object:
    from flux_engine.sinks.receipts import RecordedGrade

    return RecordedGrade(grade="P1")


def _drawn(clone: int) -> Iterator[Tuple[str, int, int]]:
    """The kills of one clone: the place, the nth tick the child sends, and after how many records
    of it at most, for the place that needs a number."""
    draw = random.Random(4500 + clone)
    for kill in range(KILLS):
        yield PLACES[(clone + kill) % len(PLACES)], draw.randint(1, 3), draw.randint(1, 3)


def _with_two(counts: Dict[int, int], held: int, nth: int) -> int:
    """The nth tick after *held*, or another one the child sends, that has two records or more."""
    order = [(nth - 1 + step) % CHILD_TICKS + 1 for step in range(CHILD_TICKS)]
    found = [n for n in order if counts[held + n] >= 2]
    assert found, f"no tick from {held + 1} to {held + CHILD_TICKS} has two records"
    return found[0]


@pytest.mark.parametrize("number", CLONES)
def test_a_clone_killed_ten_times_leaves_each_record_once(
    cluster: Cluster,  # noqa: F811
    recorded: Recorded,  # noqa: F811
    whole: Whole,
    tmp_path: Path,
    number: int,
) -> None:
    prefix = f"kill{uuid.uuid4().hex[:8]}."
    first = target_of(cluster, prefix)
    clone = run_clone(recorded, tmp_path, first, 1)
    held = 1  # the last tick Kafka holds whole
    for place, nth, records in _drawn(number):
        if place == "records":  # some of them, so one has to be left to send
            nth = _with_two(whole.counts, held, nth)
            records = min(records, whole.counts[held + nth] - 1)
        assert _child(cluster, clone, prefix, place, nth, records) == (-signal.SIGKILL, place)
        # The tick in hand was in the directory already; Kafka has it only when the commit was through.
        assert clone_status(clone).tick == held + nth
        held += nth if place == "committed" else nth - 1
        _wait_for(cluster, first, held)
        assert _ticks(cluster, first) == list(range(1, held + 1)), (place, nth)

    last = target_of(cluster, prefix)
    last.attach(clone)
    report = resume_clone(clone, ticks=LAST_TICK - clone_status(clone).tick, relay=last)
    last.close()
    _wait_for(cluster, last, LAST_TICK)
    assert report.head == whole.head
    assert _ticks(cluster, last) == list(range(1, LAST_TICK + 1))
    assert _by_key(cluster, prefix) == whole.by_key
    # The kills did leave something: records of ticks that were never committed are in the topic.
    topic = f"{prefix}{EVENTS}"
    assert len(read_all(cluster, topic, "read_uncommitted")) > len(read_all(cluster, topic))


def test_the_kills_are_a_hundred_and_twenty_at_each_place() -> None:
    kills = Counter(place for clone in CLONES for place, _, _ in _drawn(clone))
    assert kills == {place: 20 for place in PLACES}


def test_the_child_sends_every_tick_when_nothing_kills_it(
    cluster: Cluster,  # noqa: F811
    recorded: Recorded,  # noqa: F811
    tmp_path: Path,
) -> None:
    prefix = f"calm{uuid.uuid4().hex[:8]}."
    target = target_of(cluster, prefix)
    clone = run_clone(recorded, tmp_path, target, 1)
    assert _child(cluster, clone, prefix, "nowhere") == (0, f"whole {CHILD_TICKS}")
    assert _ticks(cluster, target) == list(range(1, CHILD_TICKS + 2))


# ------------------------------------------------------------------------------ the long pause
#: How long the forgetful broker remembers an id that nobody uses, and how often it looks.
REMEMBERS_MS, LOOKS_MS = 30_000, 1_000


@pytest.fixture(scope="module")
def forgetful() -> Iterator[Cluster]:
    with one_broker(
        KAFKA_TRANSACTIONAL_ID_EXPIRATION_MS=str(REMEMBERS_MS),
        KAFKA_TRANSACTION_REMOVE_EXPIRED_TRANSACTION_CLEANUP_INTERVAL_MS=str(LOOKS_MS),
        KAFKA_PRODUCER_ID_EXPIRATION_MS=str(REMEMBERS_MS),
    ) as found:
        yield found


def _remembered(cluster: Cluster) -> str:  # noqa: F811
    """What the broker lists of the transactional ids it knows."""
    return subprocess.run(
        ["docker", "exec", cluster.container, "/opt/kafka/bin/kafka-transactions.sh",
         "--bootstrap-server", cluster.internal, "list"],
        capture_output=True, text=True, timeout=120, check=True,
    ).stdout  # fmt: skip


def _forget(cluster: Cluster, target: KafkaRowTarget) -> None:  # noqa: F811
    """Wait until the broker has forgotten the target's id, which it has to know first."""
    name = target._transactional_id()
    assert name in _remembered(cluster)
    _wait("the broker's forgetting", lambda: name not in _remembered(cluster), 120)


def _refused_as_unknown(caplog: pytest.LogCaptureFixture) -> bool:
    """Whether the broker refused a producer as one it does not know for this clone any more.

    The target's error says what became of the records, and the client logs the broker's reason."""
    return "INVALID_PRODUCER_ID_MAPPING" in caplog.text


def test_a_clone_resumed_after_the_broker_forgot_it_sends_each_tick_once(
    forgetful: Cluster,
    recorded: Recorded,  # noqa: F811
    tmp_path: Path,
) -> None:
    (tmp_path / "whole").mkdir()
    (tmp_path / "cut").mkdir()
    prefix = f"pause{uuid.uuid4().hex[:8]}."
    run_clone(recorded, tmp_path / "whole", target_of(forgetful, f"{prefix}whole."), 4)
    first = target_of(forgetful, f"{prefix}cut.")
    clone = run_clone(recorded, tmp_path / "cut", first, 2)
    _forget(forgetful, first)
    resumed = target_of(forgetful, f"{prefix}cut.")
    resume_clone(clone, ticks=2, relay=resumed)
    resumed.close()
    assert _ticks(forgetful, resumed) == [1, 2, 3, 4]
    assert _by_key(forgetful, f"{prefix}cut.") == _by_key(forgetful, f"{prefix}whole.")


def test_an_earlier_process_of_a_forgotten_clone_can_send_nothing_more(
    forgetful: Cluster,
    recorded: Recorded,  # noqa: F811
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The id was forgotten, so the later producer fences nothing. The broker refuses the earlier one
    all the same, since it does not know that producer any more. Here it tries to send a tick again
    that Kafka holds already, and the later one goes on undisturbed."""
    (tmp_path / "whole").mkdir()
    (tmp_path / "cut").mkdir()
    prefix = f"late{uuid.uuid4().hex[:8]}."
    run_clone(recorded, tmp_path / "whole", target_of(forgetful, f"{prefix}whole."), 4)
    clone = run_clone(recorded, tmp_path / "cut", target_of(forgetful, f"{prefix}cut."), 2)
    earlier = target_of(forgetful, f"{prefix}cut.")
    earlier.attach(clone)
    _forget(forgetful, earlier)
    later = target_of(forgetful, f"{prefix}cut.")
    resume_clone(clone, ticks=1, relay=later)
    with CloneDirectory.open(clone) as directory:
        third, leaf = directory.read_stream_tick(EVENTS, 3, limit=1 << 20), directory.leaves()[3]
    assert third
    caplog.clear()
    with pytest.raises(FluxError, match="FLX-3505"):
        earlier.tick(3, {EVENTS: third}, leaf)
    earlier.close()
    assert _refused_as_unknown(caplog), caplog.text
    resume_clone(clone, ticks=1, relay=later)
    later.close()
    assert _ticks(forgetful, later) == [1, 2, 3, 4]
    assert _by_key(forgetful, f"{prefix}cut.") == _by_key(forgetful, f"{prefix}whole.")


def test_a_process_that_paused_until_it_was_forgotten_stops_and_a_resume_sends_the_rest(
    forgetful: Cluster,
    recorded: Recorded,  # noqa: F811
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """No other process took over. Its next tick is in the clone directory and is refused by the
    broker, and a resume sends it."""
    (tmp_path / "whole").mkdir()
    (tmp_path / "cut").mkdir()
    prefix = f"idle{uuid.uuid4().hex[:8]}."
    run_clone(recorded, tmp_path / "whole", target_of(forgetful, f"{prefix}whole."), 4)
    clone = run_clone(recorded, tmp_path / "cut", target_of(forgetful, f"{prefix}cut."), 2)
    paused = target_of(forgetful, f"{prefix}cut.")
    paused.attach(clone)
    _forget(forgetful, paused)
    caplog.clear()
    with pytest.raises(FluxError, match="FLX-3505"):
        resume_clone(clone, ticks=1, relay=paused)
    paused.close()
    assert _refused_as_unknown(caplog), caplog.text
    assert (clone_status(clone).tick, _ticks(forgetful, paused)) == (3, [1, 2])
    again = target_of(forgetful, f"{prefix}cut.")
    resume_clone(clone, ticks=1, relay=again)
    again.close()
    assert _ticks(forgetful, again) == [1, 2, 3, 4]
    assert _by_key(forgetful, f"{prefix}cut.") == _by_key(forgetful, f"{prefix}whole.")
