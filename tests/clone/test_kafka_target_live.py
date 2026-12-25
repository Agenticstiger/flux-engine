# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A clone's Kafka target against a real broker (ADR 0045 section 2).

One Apache Kafka node (KRaft, the image the sink's own live tests pin by digest) runs on a Docker
network of its own and is removed, with its network, when the module ends or fails. The tests send a
clone's ticks and read every topic back with a read-committed consumer:

* a clone of three ticks leaves each record once on the data topic and one progress record a tick on
  the compacted progress topic, which keeps every record (``retention.ms=-1``);
* a clone stopped after two ticks and resumed sends the other two and no tick twice, and its
  progress names the last;
* a second target for the same clone fences the first, whose next tick fails and leaves nothing
  visible;
* a progress record of another clone under this clone's key is refused on resume and left as it is.

Skipped without confluent-kafka or a working Docker.
"""

from __future__ import annotations

import json
import subprocess
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterator, List, Tuple

import pytest

confluent_kafka = pytest.importorskip("confluent_kafka")

from confluent_kafka import Consumer, KafkaError, Producer, TopicPartition  # noqa: E402
from confluent_kafka.admin import AdminClient  # noqa: E402

from flux_engine.clone._kafka_target import KafkaRowTarget  # noqa: E402
from flux_engine.clone.run import resume_clone, start_clone  # noqa: E402
from flux_engine.clone.targets import TargetRefused  # noqa: E402
from flux_engine.core.errors import FluxError  # noqa: E402
from flux_engine.sinks._kafka_broker import ConfluentBroker, Credentials  # noqa: E402
from flux_engine.sinks.kafka import KafkaSettings  # noqa: E402
from flux_engine.sinks.receipts import RecordedGrade  # noqa: E402
from tests.clone._recorded import EVENTS, Recorded, build  # noqa: E402
from tests.docker_leftovers import labels  # noqa: E402
from tests.sinks.test_kafka_integration import (  # noqa: E402
    KAFKA_IMAGE,
    RETENTION_CHECK_MS,
    _docker,
    _docker_works,
    _free_port,
    _wait,
)

pytestmark = [pytest.mark.integration, pytest.mark.slow]

DAY = 86_400_000


@dataclass(frozen=True)
class Cluster:
    bootstrap: str
    #: The broker's container, and its address for a command that runs in it.
    container: str = ""
    internal: str = ""


@contextmanager
def one_broker(**settings: str) -> Iterator[Cluster]:
    """One Kafka node on a network of its own, with these ``KAFKA_*`` settings beside the tests' own."""
    if not _docker_works():
        pytest.skip("needs Docker to start Kafka")
    tag = uuid.uuid4().hex[:10]
    network, broker = f"flux-clone-net-{tag}", f"flux-clone-kafka-{tag}"
    port = _free_port()
    try:
        _docker("network", "create", *labels(), network)
        _docker(
            "run", "-d", *labels(), "--name", broker, "--network", network, "-p", f"127.0.0.1:{port}:{port}",
            "-e", "KAFKA_NODE_ID=1",
            "-e", "KAFKA_PROCESS_ROLES=broker,controller",
            "-e", f"KAFKA_LISTENERS=INTERNAL://:19092,EXTERNAL://:{port},CONTROLLER://:9093",
            "-e", f"KAFKA_ADVERTISED_LISTENERS=INTERNAL://{broker}:19092,EXTERNAL://127.0.0.1:{port}",
            "-e", "KAFKA_LISTENER_SECURITY_PROTOCOL_MAP=INTERNAL:PLAINTEXT,EXTERNAL:PLAINTEXT,CONTROLLER:PLAINTEXT",
            "-e", "KAFKA_INTER_BROKER_LISTENER_NAME=INTERNAL",
            "-e", "KAFKA_CONTROLLER_LISTENER_NAMES=CONTROLLER",
            "-e", f"KAFKA_CONTROLLER_QUORUM_VOTERS=1@{broker}:9093",
            "-e", "KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR=1",
            "-e", "KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR=1",
            "-e", "KAFKA_TRANSACTION_STATE_LOG_MIN_ISR=1",
            "-e", "KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS=0",
            "-e", "KAFKA_AUTO_CREATE_TOPICS_ENABLE=false",
            "-e", f"KAFKA_LOG_RETENTION_CHECK_INTERVAL_MS={RETENTION_CHECK_MS}",
            *(word for name, value in settings.items() for word in ("-e", f"{name}={value}")),
            KAFKA_IMAGE,
        )  # fmt: skip
        bootstrap = f"127.0.0.1:{port}"
        admin = AdminClient({"bootstrap.servers": bootstrap})
        _wait("Kafka", lambda: admin.list_topics(timeout=3) is not None, 120)
        yield Cluster(bootstrap=bootstrap, container=broker, internal=f"{broker}:19092")
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", broker], capture_output=True)
        subprocess.run(["docker", "network", "rm", network], capture_output=True)


@pytest.fixture(scope="module")
def cluster() -> Iterator[Cluster]:
    with one_broker() as found:
        yield found


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Recorded:
    return build(tmp_path_factory.mktemp("recorded"))


@pytest.fixture(autouse=True)
def grade(monkeypatch: pytest.MonkeyPatch) -> None:
    """The run has a grade an internal audience accepts; the gate itself has its own tests."""
    monkeypatch.setattr(
        "flux_engine.stages.deliver.privacy_grade_of",
        lambda *args, **kwargs: RecordedGrade(grade="P1"),
    )


def target_of(cluster: Cluster, prefix: str) -> KafkaRowTarget:
    settings = KafkaSettings.parse(
        cluster.bootstrap, {"audience": "internal", "timeout": "60", "topic-prefix": prefix}
    )
    broker = ConfluentBroker(settings.client(), lambda: Credentials(), lambda: [])
    return KafkaRowTarget(settings, broker=broker, prefix_given=True)


def read_all(
    cluster: Cluster, topic: str, isolation: str = "read_committed"
) -> List[Tuple[bytes, bytes]]:
    """Every record a consumer of this *isolation* sees on *topic*: ``(key, value)``."""
    consumer = Consumer(
        {
            "bootstrap.servers": cluster.bootstrap,
            "group.id": f"reader-{uuid.uuid4().hex}",
            "enable.auto.commit": False,
            "enable.partition.eof": True,
            "auto.offset.reset": "earliest",
            "isolation.level": isolation,
        }
    )
    try:
        metadata = consumer.list_topics(topic, timeout=30)
        partitions = list(metadata.topics[topic].partitions)
        consumer.assign([TopicPartition(topic, partition, 0) for partition in partitions])
        done, found = set(), []
        while len(done) < len(partitions):
            message = consumer.poll(5)
            if message is None:
                continue
            error = message.error()
            if error is not None:
                if error.code() == KafkaError._PARTITION_EOF:
                    done.add(message.partition())
                    continue
                raise RuntimeError(str(error))
            found.append((message.key(), message.value()))
        return found
    finally:
        consumer.close()


def run_clone(recorded: Recorded, where: Path, target: KafkaRowTarget, ticks: int) -> Path:
    clone = where / "clone"
    try:
        start_clone(
            recorded.bundle,
            run_id=recorded.run_id,
            state_dir=recorded.state,
            clone_dir=clone,
            tick_ms=DAY,
            ticks=ticks,
            relay=target,
        )
    finally:
        target.close()
    return clone


def progress_of(cluster: Cluster, target: KafkaRowTarget) -> List[Dict[str, Any]]:
    return [json.loads(value) for _, value in read_all(cluster, target.progress_topic)]


def test_a_clone_leaves_each_record_once_and_one_progress_record_a_tick(
    cluster: Cluster, recorded: Recorded, tmp_path: Path
) -> None:
    prefix = f"live{uuid.uuid4().hex[:8]}."
    target = target_of(cluster, prefix)
    run_clone(recorded, tmp_path, target, 3)
    topic = f"{prefix}{EVENTS}"
    records = read_all(cluster, topic)
    held = progress_of(cluster, target)
    assert [record["tick"] for record in held] == [1, 2, 3]
    assert sum(record["record"] for record in held) == len(records) > 0
    assert len({value for _, value in records}) == len(records), "no record is sent twice"
    admin = AdminClient({"bootstrap.servers": cluster.bootstrap})
    from confluent_kafka.admin import ConfigResource

    for name, expected in (
        (topic, {"retention.ms": "-1"}),
        (target.progress_topic, {"cleanup.policy": "compact"}),
    ):
        resource = ConfigResource(ConfigResource.Type.TOPIC, name)
        configs = admin.describe_configs([resource])[resource].result()
        for key, value in expected.items():
            assert configs[key].value == value


def test_a_clone_stopped_and_resumed_sends_each_tick_once(
    cluster: Cluster, recorded: Recorded, tmp_path: Path
) -> None:
    prefix = f"live{uuid.uuid4().hex[:8]}."
    whole_target = target_of(cluster, f"{prefix}whole.")
    (tmp_path / "whole").mkdir()
    run_clone(recorded, tmp_path / "whole", whole_target, 4)
    expected = [value for _, value in read_all(cluster, f"{prefix}whole.{EVENTS}")]

    (tmp_path / "cut").mkdir()
    first = target_of(cluster, f"{prefix}cut.")
    clone = run_clone(recorded, tmp_path / "cut", first, 2)
    resumed = target_of(cluster, f"{prefix}cut.")
    resumed.attach(clone)
    resume_clone(clone, ticks=2, relay=resumed)
    resumed.close()
    got = [value for _, value in read_all(cluster, f"{prefix}cut.{EVENTS}")]
    assert got == expected
    assert [record["tick"] for record in progress_of(cluster, resumed)] == [1, 2, 3, 4]


def test_a_second_target_for_the_clone_fences_the_first(
    cluster: Cluster, recorded: Recorded, tmp_path: Path
) -> None:
    prefix = f"live{uuid.uuid4().hex[:8]}."
    clone = run_clone(recorded, tmp_path, target_of(cluster, prefix), 2)
    older = target_of(cluster, prefix)
    older.attach(clone)
    newer = target_of(cluster, prefix)
    newer.attach(clone)
    with pytest.raises(FluxError):
        older.tick(3, {}, b"\x00" * 32)
    older.close()
    newer.close()
    assert [record["tick"] for record in progress_of(cluster, newer)] == [1, 2]
    assert len(read_all(cluster, f"{prefix}{EVENTS}")) == sum(
        record["record"] for record in progress_of(cluster, newer)
    )


def test_a_progress_record_of_another_clone_is_refused_and_left_as_it_is(
    cluster: Cluster, recorded: Recorded, tmp_path: Path
) -> None:
    prefix = f"live{uuid.uuid4().hex[:8]}."
    target = target_of(cluster, prefix)
    clone = run_clone(recorded, tmp_path, target, 2)
    clone_id = json.loads((clone / "clone.json").read_text())["cloneId"]
    forged = {
        "clone": "sha256:" + "0" * 64,
        "head": "sha256:" + "1" * 64,
        "record": 0,
        "settings": "0" * 16,
        "tick": 2,
    }
    producer = Producer({"bootstrap.servers": cluster.bootstrap})
    producer.produce(
        target.progress_topic,
        key=clone_id.encode("ascii"),
        value=json.dumps(forged).encode("ascii"),
    )
    producer.flush(30)
    again = target_of(cluster, prefix)
    with pytest.raises(TargetRefused, match="names another clone"):
        again.attach(clone)
    again.close()
    last = progress_of(cluster, target)[-1]
    assert last == forged, "the foreign record was not written over"


def test_two_clones_of_one_bundle_write_to_topics_of_their_own_by_default(
    cluster: Cluster, recorded: Recorded, tmp_path: Path
) -> None:
    settings = KafkaSettings.parse(cluster.bootstrap, {"audience": "internal", "timeout": "60"})
    topics: List[str] = []
    for name in ("one", "two"):
        (tmp_path / name).mkdir()
        broker = ConfluentBroker(settings.client(), lambda: Credentials(), lambda: [])
        target = KafkaRowTarget(settings, broker=broker)
        run_clone(recorded, tmp_path / name, target, 2)
        made = [
            t
            for t in AdminClient({"bootstrap.servers": cluster.bootstrap})
            .list_topics(timeout=30)
            .topics
        ]
        clone_id = json.loads((tmp_path / name / "clone" / "clone.json").read_text())["cloneId"]
        topics.append(f"flux-clone-{clone_id.split(':', 1)[1][:32]}.{EVENTS}")
        assert topics[-1] in made
    assert topics[0] != topics[1]
    one, two = (read_all(cluster, topic) for topic in topics)
    assert len(one) == len(two) > 0
