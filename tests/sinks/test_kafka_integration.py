# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The Kafka sink against a real broker and a real registry (ADR 0038).

A module fixture starts one Apache Kafka node (KRaft) and one Karapace registry on a Docker network
of their own, and removes both, and the network, when the module ends or fails. The tests deliver
the devices bundle and read every topic back with a read-committed consumer:

* every record arrives, in each key's order, on the partition Java's murmur2 chooses, with the event
  time as its timestamp and a tombstone after each delete; an external audience is refused before a
  topic is created;
* a delivery whose producer dies mid-transaction, and one that is aborted on an error, leave nothing
  visible, the next clean delivery leaves each record exactly once, and the one after sends nothing;
* every value decodes through the registry, Avro and JSON Schema, to what was sent;
* once the brokers drop a stream's progress (its group deleted, as the retention would), a stream
  the run's record says reached the topic, whole or in part, is refused with nothing sent, and the
  same cluster without the topics takes the run again;
* a delivered history keeps every record past the brokers' retention check (every 5 s here) that
  empties a topic with the default retention of the same old records, and an existing topic whose
  retention would delete the stream, or one record late in it, is refused before a record of it is
  sent;
* on a cluster of three brokers, a topic the sink creates keeps three replicas and needs two in
  sync, and a topic that keeps fewer or acknowledges with one is refused before anything is sent.

Skipped without confluent-kafka or a working Docker.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import re
import shutil
import socket
import subprocess
import time
import urllib.request
import uuid
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

import pytest

confluent_kafka = pytest.importorskip("confluent_kafka")

from confluent_kafka import Consumer, KafkaError, Producer, TopicPartition  # noqa: E402
from confluent_kafka.admin import (  # noqa: E402
    AdminClient,
    AlterConfigOpType,
    ConfigEntry,
    ConfigResource,
    ConfigSource,
    NewTopic,
)
from confluent_kafka.schema_registry import SchemaRegistryClient  # noqa: E402
from confluent_kafka.schema_registry.avro import AvroDeserializer  # noqa: E402
from confluent_kafka.schema_registry.json_schema import JSONDeserializer  # noqa: E402
from confluent_kafka.serialization import MessageField, SerializationContext  # noqa: E402

import flux_engine  # noqa: E402
from flux_engine.core.errors import FluxError  # noqa: E402
from flux_engine.sinks._kafka_broker import (  # noqa: E402
    Broker,
    ConfluentBroker,
    Credentials,
    TopicInfo,
    TxnProducer,
)
from flux_engine.sinks._kafka_records import KafkaRecord, RecordBuilder  # noqa: E402
from flux_engine.sinks._kafka_serdes import ConfluentSerdes  # noqa: E402
from flux_engine.sinks._kafka_shape import ShapeSettings, StreamShape, stream_shapes  # noqa: E402
from flux_engine.sinks.errors import FLX_3505  # noqa: E402
from flux_engine.sinks.kafka import KafkaSettings, KafkaTarget  # noqa: E402
from flux_engine.sinks.receipts import SinkReceipt  # noqa: E402
from flux_engine.stages.deliver import deliver_run, write_progress, write_receipts  # noqa: E402
from flux_engine.stages.layout import RunLayout  # noqa: E402
from flux_engine.stages.run import run  # noqa: E402
from tests.docker_leftovers import labels  # noqa: E402

from ._kafka_fakes import java_partition, plain_broker  # noqa: E402

pytestmark = [pytest.mark.integration, pytest.mark.slow]

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
PROFILE = FIXTURES / "kafka-devices.profile.json"
SIMULATION = "sim-devices"
EXPOSES = ("site", "device_version", "reading", "device_current", "device_change", "device_month")
KAFKA_IMAGE = (
    "apache/kafka:4.4.0@sha256:833b867a9585a141da455dc2b57431c65cbccb27f11c91f694444cca9f777e0f"
)
REGISTRY_IMAGE = "ghcr.io/aiven-open/karapace:6.2.4@sha256:005eda40272a09f34e60605ae40b1c205c0a5119164b8a090a51ad7f939f79f3"
PARTITIONS = 3
#: How often the broker deletes what its topics' retention no longer covers (300000 by default).
RETENTION_CHECK_MS = 5000


# -- the cluster ------------------------------------------------------------------------


def _docker_works() -> bool:
    import shutil as _shutil

    if _shutil.which("docker") is None:
        return False
    probe = subprocess.run(["docker", "info"], capture_output=True, text=True, timeout=30)
    return probe.returncode == 0


def _free_port() -> int:
    with socket.socket() as handle:
        handle.bind(("127.0.0.1", 0))
        return int(handle.getsockname()[1])


@dataclass(frozen=True)
class Cluster:
    bootstrap: str
    registry: str


def _docker(*args: str, timeout: int = 300) -> None:
    subprocess.run(["docker", *args], check=True, capture_output=True, text=True, timeout=timeout)


def _wait(what: str, ready: Any, seconds: int) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if ready():
                return
        except Exception:  # noqa: BLE001 - a service that is still starting refuses or resets
            pass
        time.sleep(1)
    pytest.fail(f"{what} did not become ready in {seconds} s")


@pytest.fixture(scope="module")
def cluster() -> Iterator[Cluster]:
    if not _docker_works():
        pytest.skip("needs Docker to start Kafka and a registry")
    tag = uuid.uuid4().hex[:10]
    network, broker, registry = (f"flux-sink-{kind}-{tag}" for kind in ("net", "kafka", "registry"))
    port, registry_port = _free_port(), _free_port()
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
            "-e", f"KAFKA_NUM_PARTITIONS={PARTITIONS}",
            "-e", "KAFKA_AUTO_CREATE_TOPICS_ENABLE=true",
            "-e", f"KAFKA_LOG_RETENTION_CHECK_INTERVAL_MS={RETENTION_CHECK_MS}",
            KAFKA_IMAGE,
        )  # fmt: skip
        _docker(
            "run", "-d", *labels(), "--name", registry, "--network", network,
            "-p", f"127.0.0.1:{registry_port}:8081",
            "-e", f"KARAPACE_BOOTSTRAP_URI={broker}:19092",
            "-e", "KARAPACE_HOST=0.0.0.0",
            "-e", "KARAPACE_PORT=8081",
            "-e", f"KARAPACE_ADVERTISED_HOSTNAME={registry}",
            "-e", "KARAPACE_TOPIC_NAME=_schemas",
            "-e", "KARAPACE_GROUP_ID=karapace",
            "-e", "KARAPACE_MASTER_ELIGIBILITY=true",
            "-e", "KARAPACE_LOG_LEVEL=WARNING",
            REGISTRY_IMAGE, "python3", "-m", "karapace",
        )  # fmt: skip
        bootstrap = f"127.0.0.1:{port}"
        url = f"http://127.0.0.1:{registry_port}"
        admin = AdminClient({"bootstrap.servers": bootstrap})
        _wait("Kafka", lambda: admin.list_topics(timeout=3) is not None, 120)

        def registry_ready() -> bool:
            with urllib.request.urlopen(f"{url}/subjects", timeout=3) as reply:
                return bool(reply.status == 200)

        _wait("the registry", registry_ready, 180)
        yield Cluster(bootstrap=bootstrap, registry=url)
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", registry, broker], capture_output=True)
        subprocess.run(["docker", "network", "rm", network], capture_output=True)


# -- the run, and what it should have produced -------------------------------------------


@dataclass(frozen=True)
class Kept:
    bundle: Path
    layout: RunLayout
    shapes: Mapping[str, StreamShape]

    def expected(self, expose_id: str, prefix: str = "sim.") -> List[KafkaRecord]:
        """The records the sink should send for *expose_id*, built from the run's own stream."""
        receipt = json.loads(self.layout.receipt_path.read_text(encoding="utf-8"))
        digest = receipt["emits"][expose_id]["outputDigest"]
        shape = self.shapes[expose_id]
        builder = RecordBuilder(
            shape,
            run_id=self.layout.run_id,
            output_digest=digest,
            engine_version=str(flux_engine.__version__),
        )
        text = self.layout.emit_path(expose_id).read_text(encoding="utf-8")
        rows = [json.loads(line) for line in text.splitlines()]
        return [
            record
            for index, row in enumerate(rows)
            for record in builder.records(row, index, last=index == len(rows) - 1)
        ]


@pytest.fixture(scope="module")
def kept(tmp_path_factory: pytest.TempPathFactory) -> Kept:
    root = tmp_path_factory.mktemp("kafka-run")
    bundle = root / "bundle"
    shutil.copytree(FIXTURES / "kafka-devices", bundle)
    result = run(bundle, state_dir=root / "state", profile=PROFILE)
    assert result.success, result.stderr
    layout = RunLayout.for_state_dir(root / "state", result.artifacts["plan"]["run_id"])
    return Kept(bundle, layout, stream_shapes(bundle, SIMULATION, ShapeSettings()))


def _options(cluster: Cluster, **more: str) -> Dict[str, str]:
    return {"audience": "internal", "registry": cluster.registry, "timeout": "60", **more}


# -- reading back ------------------------------------------------------------------------


@dataclass(frozen=True)
class Message:
    partition: int
    key: bytes
    value: Optional[bytes]
    timestamp: int
    headers: Tuple[Tuple[str, bytes], ...]


def read_back(
    cluster: Cluster, counts: Mapping[str, int], *, settle: float = 4.0, patience: float = 90.0
) -> Dict[str, List[Message]]:
    """Every record the topics hold for a read-committed consumer.

    Waits until each topic has at least its count (when it is not zero), then *settle* seconds more
    for anything extra, so a duplicate is seen.
    """
    consumer = Consumer(
        {
            "bootstrap.servers": cluster.bootstrap,
            "group.id": f"flux-sink-reader-{uuid.uuid4().hex}",
            "auto.offset.reset": "earliest",
            "isolation.level": "read_committed",
            "enable.auto.commit": False,
        }
    )
    found: Dict[str, List[Message]] = {topic: [] for topic in counts}
    try:
        consumer.subscribe(list(counts))
        deadline = time.monotonic() + patience
        satisfied: Optional[float] = None
        while time.monotonic() < deadline:
            message = consumer.poll(1.0)
            if message is not None and message.error() is None:
                found[message.topic()].append(
                    Message(
                        message.partition(),
                        message.key(),
                        message.value(),
                        message.timestamp()[1],
                        tuple((name, bytes(value)) for name, value in message.headers() or ()),
                    )
                )
                satisfied = None
            elif message is not None and message.error().code() != KafkaError.UNKNOWN_TOPIC_OR_PART:
                raise AssertionError(str(message.error()))
            if all(len(found[topic]) >= count for topic, count in counts.items()):
                satisfied = satisfied if satisfied is not None else time.monotonic()
                if time.monotonic() - satisfied >= settle:
                    break
    finally:
        consumer.close()
    return found


def _plain(value: Any) -> Any:
    if isinstance(value, dt.datetime):
        return (
            value.astimezone(dt.timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )
    if isinstance(value, dt.date):
        return value.isoformat()
    return value


def _same(decoded: Mapping[str, Any], sent: Mapping[str, Any]) -> None:
    for name, value in sent.items():
        got = decoded[name]
        if isinstance(value, Mapping):
            _same(got, value)
        elif isinstance(got, Decimal):
            assert got == Decimal(value), name
        else:
            assert _plain(got) == value, name


def _check_topic(
    messages: Sequence[Message], expected: Sequence[KafkaRecord], partitions: int = PARTITIONS
) -> None:
    """Every expected record is there once: key, partition, timestamp, headers, per-key order."""
    assert len(messages) == len(expected)
    by_key: Dict[bytes, List[Message]] = {}
    for message in messages:
        by_key.setdefault(message.key, []).append(message)
    want: Dict[bytes, List[KafkaRecord]] = {}
    for record in expected:
        want.setdefault(record.key, []).append(record)
    assert set(by_key) == set(want)
    for key, records in want.items():
        got = by_key[key]
        assert [(m.timestamp, m.headers, m.value is None) for m in got] == [
            (r.timestamp_ms, r.headers, r.value is None) for r in records
        ], "each key's records arrive in the stream's order"
        assert {m.partition for m in got} == {java_partition(key, partitions)}


# -- (1) delivery, order, partitions, time, tombstones -----------------------------------


def test_a_delivery_reads_back_in_order_on_javas_partitions_with_event_time(
    cluster: Cluster, kept: Kept, tmp_path: Path
) -> None:
    bundle = tmp_path / "bundle"
    shutil.copytree(kept.bundle, bundle)
    result = run(
        bundle,
        state_dir=tmp_path / "state",
        profile=PROFILE,
        sink=f"kafka:{cluster.bootstrap}",
        sink_options=_options(cluster),
    )
    assert result.success, result.stderr
    expected = {f"sim.{expose}": kept.expected(expose) for expose in EXPOSES}
    # The run id is the same for the same bundle, so the topics hold what `kept` expects.
    assert result.artifacts["plan"]["run_id"] == kept.layout.run_id
    found = read_back(cluster, {topic: len(records) for topic, records in expected.items()})
    for topic, records in expected.items():
        _check_topic(found[topic], records)
    changes = found["sim.device_change"]
    decode = AvroDeserializer(SchemaRegistryClient({"url": cluster.registry}))
    assert any(m.value is None for m in changes), "the history ends some entities"
    for index, message in enumerate(changes):
        if message.value is None:
            before = changes[index - 1]
            assert before.key == message.key and before.timestamp == message.timestamp
            assert before.value is not None
            decoded = decode(
                before.value, SerializationContext("sim.device_change", MessageField.VALUE)
            )
            assert decoded["op"] == "d" and decoded["after"] is None
    receipts = result.artifacts["sinks"]["receipts"]
    assert {r["writer"]["partitions"] for r in receipts} == {PARTITIONS}
    assert all(r["writer"]["transactions"] == 1 and r["writer"]["skipped"] == 0 for r in receipts)


def test_an_external_audience_is_refused_before_any_topic_is_created(
    cluster: Cluster, kept: Kept, tmp_path: Path
) -> None:
    bundle = tmp_path / "bundle"
    shutil.copytree(kept.bundle, bundle)
    result = run(
        bundle,
        state_dir=tmp_path / "state",
        profile=PROFILE,
        sink=f"kafka:{cluster.bootstrap}",
        sink_options=_options(cluster, audience="external", **{"topic-prefix": "refused."}),
    )
    assert result.exit_code == 1 and result.error_code == "FLX-3512"
    topics = AdminClient({"bootstrap.servers": cluster.bootstrap}).list_topics(timeout=10).topics
    assert not [name for name in topics if name.startswith("refused.")]


# -- (2) exactly once --------------------------------------------------------------------


class _Faulty:
    """A producer that fails after *after* records: it dies silently (a zombie) or raises."""

    def __init__(self, inner: TxnProducer, after: int, *, zombie: bool, pause: float = 0.0) -> None:
        self.inner, self.after, self.zombie, self.pause = inner, after, zombie, pause
        self.sent = 0
        self.dead = False

    def begin(self) -> None:
        self.inner.begin()

    def produce(
        self,
        topic: str,
        key: bytes,
        value: Optional[bytes],
        timestamp_ms: int,
        headers: Sequence[Tuple[str, bytes]],
    ) -> None:
        if self.pause:
            time.sleep(self.pause)
        if self.sent >= self.after:
            self.dead = self.zombie
            raise FluxError(FLX_3505, "kafka: an injected failure")
        self.sent += 1
        self.inner.produce(topic, key, value, timestamp_ms, headers)

    def produce_many(
        self,
        topic: str,
        keys: Sequence[bytes],
        values: Sequence[Optional[bytes]],
        timestamps: Sequence[int],
        headers: Sequence[Sequence[Tuple[str, bytes]]],
    ) -> None:
        for record in zip(keys, values, timestamps, headers, strict=True):
            self.produce(topic, *record)

    def commit(self, *, topic: str, records: int, metadata: str) -> None:
        self.inner.commit(topic=topic, records=records, metadata=metadata)

    def abort(self) -> None:
        if not self.dead:
            self.inner.abort()

    def close(self) -> None:
        if not self.dead:
            self.inner.close()


class _FaultyBroker:
    """The real broker adapter, with a fault for the first producer it hands out."""

    def __init__(self, inner: Broker) -> None:
        self.inner = inner
        self.faults: List[Tuple[int, bool]] = []
        self.zombies: List[_Faulty] = []
        #: Seconds each record of a faulty producer waits before it is sent.
        self.pause = 0.0

    def describe(self, topic: str) -> Optional[TopicInfo]:
        return self.inner.describe(topic)

    def create(self, topic: str, **more: Any) -> TopicInfo:
        return self.inner.create(topic, **more)

    def progress(self, group: str, topic: str) -> Optional[str]:
        return self.inner.progress(group, topic)

    def transactional_producer(
        self, transactional_id: str, group: str, *, compression: str = "none", paced: bool = False
    ) -> TxnProducer:
        producer = self.inner.transactional_producer(
            transactional_id, group, compression=compression, paced=paced
        )
        if not self.faults:
            return producer
        after, zombie = self.faults.pop(0)
        faulty = _Faulty(producer, after, zombie=zombie, pause=self.pause)
        self.zombies.append(faulty)
        return faulty

    def versions(self) -> Mapping[str, str]:
        return self.inner.versions()

    def cluster_id(self) -> Optional[str]:
        return self.inner.cluster_id()

    def brokers(self) -> Optional[int]:
        return self.inner.brokers()

    def close(self) -> None:
        self.inner.close()


def _target(cluster: Cluster, **more: str) -> Tuple[KafkaTarget, _FaultyBroker]:
    settings = KafkaSettings.parse(cluster.bootstrap, _options(cluster, **more))
    real = ConfluentBroker(settings.client(), lambda: Credentials(), lambda: [])
    broker = _FaultyBroker(real)
    return KafkaTarget(settings, broker=broker, serdes=ConfluentSerdes()), broker  # type: ignore[arg-type]


def test_a_dead_producer_and_an_aborted_one_leave_nothing_and_a_clean_delivery_leaves_each_record_once(
    cluster: Cluster, kept: Kept
) -> None:
    prefix = {"topic-prefix": "once."}
    expected = {f"once.{expose}": kept.expected(expose) for expose in EXPOSES}
    counts = {topic: len(records) for topic, records in expected.items()}
    target, broker = _target(cluster, **prefix)

    broker.faults = [(50, True)]
    with pytest.raises(FluxError):
        deliver_run(kept.layout, kept.bundle, target=target)
    assert broker.zombies[0].dead, "the producer died with its transaction open"
    assert all(not found for found in read_back(cluster, counts, settle=0, patience=8).values())

    broker.faults = [(70, False)]
    with pytest.raises(FluxError):
        deliver_run(kept.layout, kept.bundle, target=target)
    assert all(not found for found in read_back(cluster, counts, settle=0, patience=8).values())

    receipts = deliver_run(kept.layout, kept.bundle, target=target)
    found = read_back(cluster, counts)
    for topic, records in expected.items():
        _check_topic(found[topic], records)
    assert all(r.writer["skipped"] == 0 and r.writer["transactions"] == 1 for r in receipts)

    again = deliver_run(kept.layout, kept.bundle, target=target)
    assert all(r.writer["records"] == 0 and r.writer["transactions"] == 0 for r in again)
    assert {r.table: r.writer["skipped"] for r in again} == counts
    after = read_back(cluster, counts)
    assert {topic: len(messages) for topic, messages in after.items()} == counts


def test_a_paced_delivery_commits_as_it_goes_and_a_resume_sends_the_rest_once(
    cluster: Cluster, kept: Kept
) -> None:
    expected = kept.expected("site")
    counts = {"paced.site": len(expected)}
    target, broker = _target(
        cluster, **{"topic-prefix": "paced.", "pace": "x50000000", "commit-every": "0.1"}
    )
    # The first producer of the run belongs to device_change; the site stream is the last one, so
    # fail the sixth producer: it is the one for `site`.
    broker.faults = [(1_000_000, False)] * 5 + [(30, False)]
    with pytest.raises(FluxError):
        deliver_run(kept.layout, kept.bundle, target=target)
    partial = read_back(cluster, counts, settle=0, patience=15)["paced.site"]
    assert 0 < len(partial) < len(expected), "a paced stream commits before it is finished"
    broker.faults = []
    receipts = deliver_run(kept.layout, kept.bundle, target=target)
    site = next(r for r in receipts if r.expose_id == "site")
    assert site.writer["skipped"] == len(partial)
    _check_topic(read_back(cluster, counts)["paced.site"], expected)


# -- (3) progress the brokers dropped ---------------------------------------------------


def _copy_of(kept: Kept, root: Path) -> RunLayout:
    """The kept run under a state directory of its own, so the record a test keeps is its own."""
    state = root / "state"
    shutil.copytree(kept.layout.run_dir.parents[1], state)
    return RunLayout.for_state_dir(state, kept.layout.run_id)


def _keeping(layout: RunLayout, kept: Kept, target: KafkaTarget) -> Sequence[SinkReceipt]:
    """A delivery that keeps what ``run --sink`` keeps: each receipt, and how far each stream got."""
    return deliver_run(
        layout,
        kept.bundle,
        target=target,
        record=lambda receipt: write_receipts(layout, [receipt]),
        record_committed=lambda receipt: write_progress(layout, receipt),
    )


def _drop_progress(cluster: Cluster, run_id: str, prefix: str) -> List[str]:
    """Delete the progress groups of the run's streams on *prefix* topics, as the retention would.

    A group is named like the stream's transactional id: ``flux-sink.<run>.<digest>.<topic>``.
    """
    admin = AdminClient({"bootstrap.servers": cluster.bootstrap})
    listed = admin.list_consumer_groups(request_timeout=30).result()
    groups = [
        listing.group_id
        for listing in listed.valid
        if listing.group_id.startswith(f"flux-sink.{run_id}.")
        and listing.group_id.split(".", 3)[-1].startswith(prefix)
    ]
    assert groups, "the delivery left no progress group"
    for future in admin.delete_consumer_groups(groups, request_timeout=30).values():
        future.result()
    return groups


def _delete_topics(cluster: Cluster, topics: Sequence[str]) -> None:
    admin = AdminClient({"bootstrap.servers": cluster.bootstrap})
    for future in admin.delete_topics(list(topics), operation_timeout=30).values():
        future.result()
    _wait(
        "the topics to be deleted",
        lambda: not set(topics) & set(admin.list_topics(timeout=5).topics),
        60,
    )


def test_progress_the_brokers_dropped_refuses_a_delivered_stream_and_a_new_topic_takes_it(
    cluster: Cluster, kept: Kept, tmp_path: Path
) -> None:
    prefix = "dropped."
    layout = _copy_of(kept, tmp_path)
    expected = {f"{prefix}{expose}": kept.expected(expose) for expose in EXPOSES}
    counts = {topic: len(records) for topic, records in expected.items()}
    target, _ = _target(cluster, **{"topic-prefix": prefix})
    _keeping(layout, kept, target)
    assert len(_drop_progress(cluster, layout.run_id, prefix)) == len(EXPOSES)
    with pytest.raises(FluxError) as caught:
        _keeping(layout, kept, target)
    assert caught.value.code.code == "FLX-3514"
    assert "offsets.retention.minutes" in str(caught.value)
    after = read_back(cluster, counts)
    assert {topic: len(messages) for topic, messages in after.items()} == counts
    # The same cluster, its id unchanged, without the topics: nothing there could be sent twice.
    _delete_topics(cluster, list(counts))
    receipts = _keeping(layout, kept, target)
    assert all(r.writer["skipped"] == 0 and r.writer["records"] > 0 for r in receipts)
    found = read_back(cluster, counts)
    for topic, records in expected.items():
        _check_topic(found[topic], records)


def test_a_partly_committed_stream_whose_progress_the_brokers_dropped_is_refused(
    cluster: Cluster, kept: Kept, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.sinks import kafka

    monkeypatch.setattr(kafka, "_AGE_EVERY", 1)
    prefix = "partial."
    topic = f"{prefix}device_change"
    layout = _copy_of(kept, tmp_path)
    target, broker = _target(cluster, **{"topic-prefix": prefix, "commit-every": "0.1"})
    # device_change is the run's first stream. Its producer fails after 40 records, sent slowly
    # enough that the stream commits every tenth of a second before it fails.
    broker.pause = 0.01
    broker.faults = [(40, False)]
    with pytest.raises(FluxError):
        _keeping(layout, kept, target)
    [entry] = json.loads(layout.sink_receipts_path.read_text(encoding="utf-8"))["progress"]
    committed = entry["writer"]["committed"]
    assert entry["table"] == topic and 0 < committed <= 40
    assert len(read_back(cluster, {topic: committed})[topic]) == committed
    _drop_progress(cluster, layout.run_id, prefix)
    broker.pause = 0.0
    with pytest.raises(FluxError) as caught:
        _keeping(layout, kept, target)
    assert caught.value.code.code == "FLX-3514"
    assert f"{committed} record" in str(caught.value)
    assert len(read_back(cluster, {topic: committed})[topic]) == committed


# -- (4) values decode through the registry ----------------------------------------------


def test_every_avro_value_decodes_through_the_registry_to_what_was_sent(
    cluster: Cluster, kept: Kept
) -> None:
    prefix = "avro."
    target, _ = _target(cluster, **{"topic-prefix": prefix})
    deliver_run(kept.layout, kept.bundle, target=target)
    expected = {f"{prefix}{expose}": kept.expected(expose) for expose in EXPOSES}
    found = read_back(cluster, {topic: len(records) for topic, records in expected.items()})
    decode = AvroDeserializer(SchemaRegistryClient({"url": cluster.registry}))
    registry = SchemaRegistryClient({"url": cluster.registry})
    for topic, records in expected.items():
        assert registry.get_latest_version(f"{topic}-value").schema.schema_type == "AVRO"
        by_key: Dict[bytes, List[Message]] = {}
        for message in found[topic]:
            by_key.setdefault(message.key, []).append(message)
        sent: Dict[bytes, List[KafkaRecord]] = {}
        for record in records:
            sent.setdefault(record.key, []).append(record)
        for key, chain in sent.items():
            for message, record in zip(by_key[key], chain, strict=True):
                if record.value is None:
                    assert message.value is None
                    continue
                assert message.value is not None and message.value[0] == 0
                decoded = decode(message.value, SerializationContext(topic, MessageField.VALUE))
                assert decoded is not None
                _same(decoded, record.value)


def test_a_json_schema_topic_decodes_through_the_registry_to_what_was_sent(
    cluster: Cluster, kept: Kept
) -> None:
    prefix = "jsonschema."
    target, _ = _target(cluster, **{"topic-prefix": prefix, "value-format": "json"})
    deliver_run(kept.layout, kept.bundle, target=target)
    expected = {
        f"{prefix}{expose}": kept.expected(expose) for expose in ("device_current", "reading")
    }
    found = read_back(cluster, {topic: len(records) for topic, records in expected.items()})
    registry = SchemaRegistryClient({"url": cluster.registry})
    for topic, records in expected.items():
        registered = registry.get_latest_version(f"{topic}-value")
        assert registered.schema.schema_type == "JSON"
        decode = JSONDeserializer(registered.schema.schema_str, schema_registry_client=registry)
        by_key: Dict[bytes, List[Message]] = {}
        for message in found[topic]:
            by_key.setdefault(message.key, []).append(message)
        sent: Dict[bytes, List[KafkaRecord]] = {}
        for record in records:
            sent.setdefault(record.key, []).append(record)
        for key, chain in sent.items():
            for message, record in zip(by_key[key], chain, strict=True):
                assert record.value is not None and message.value is not None
                assert decode(message.value, SerializationContext(topic, MessageField.VALUE))
                body = json.loads(message.value[5:], parse_float=Decimal)
                _same(body, record.value)


# -- (5) retention -------------------------------------------------------------------------

#: 2024-01-01T00:00:00Z: an event time well past a topic's default retention of seven days.
OLD_EVENT_MS = 1_704_067_200_000


def _create_topic(cluster: Cluster, topic: str, **configs: str) -> None:
    """*topic* with one partition and *configs* over the broker's defaults (retention included)."""
    admin = AdminClient({"bootstrap.servers": cluster.bootstrap})
    wanted = NewTopic(topic, num_partitions=1, replication_factor=1, config=dict(configs))
    admin.create_topics([wanted], operation_timeout=30)[topic].result()
    _wait("the topic", lambda: topic in admin.list_topics(timeout=5).topics, 60)


def _offsets(cluster: Cluster, topic: str) -> Tuple[int, int]:
    """The first and next offsets of partition 0: equal once retention deleted every record."""
    consumer = Consumer({"bootstrap.servers": cluster.bootstrap, "group.id": uuid.uuid4().hex})
    try:
        low, high = consumer.get_watermark_offsets(TopicPartition(topic, 0), timeout=10)
        return int(low), int(high)
    finally:
        consumer.close()


def test_a_delivered_history_outlives_the_retention_check_that_empties_a_default_topic(
    cluster: Cluster, kept: Kept, tmp_path: Path
) -> None:
    prefix = "kept."
    bundle = tmp_path / "bundle"
    shutil.copytree(kept.bundle, bundle)
    result = run(
        bundle,
        state_dir=tmp_path / "state",
        profile=PROFILE,
        sink=f"kafka:{cluster.bootstrap}",
        sink_options=_options(cluster, **{"topic-prefix": prefix}),
    )
    assert result.success, result.stderr
    expected = {f"{prefix}{expose}": kept.expected(expose) for expose in EXPOSES}
    assert min(r.timestamp_ms for records in expected.values() for r in records) < OLD_EVENT_MS
    # The same kind of history on a topic with the broker's default retention, sent after it.
    control = f"control.{uuid.uuid4().hex[:8]}"
    _create_topic(cluster, control)
    producer = Producer({"bootstrap.servers": cluster.bootstrap, "enable.idempotence": True})
    for index in range(1000):
        producer.produce(control, key=b"k%d" % index, value=b"{}", timestamp=OLD_EVENT_MS)
    assert producer.flush(30) == 0
    assert _offsets(cluster, control)[1] == 1000
    # Once the control topic is empty, a retention check has run since the run's last commit.
    _wait("the retention check", lambda: len(set(_offsets(cluster, control))) == 1, 120)
    found = read_back(cluster, {topic: len(records) for topic, records in expected.items()})
    for topic, records in expected.items():
        _check_topic(found[topic], records)


@pytest.mark.parametrize(
    ("configs", "limit"),
    [({}, "retention.ms=604800000"), ({"retention.bytes": "1048576"}, "retention.bytes=1048576")],
)
def test_an_existing_topic_whose_retention_would_delete_the_stream_is_refused_before_sending(
    cluster: Cluster, kept: Kept, tmp_path: Path, configs: Mapping[str, str], limit: str
) -> None:
    prefix = f"held{uuid.uuid4().hex[:6]}."
    _create_topic(cluster, f"{prefix}reading", **configs)
    bundle = tmp_path / "bundle"
    shutil.copytree(kept.bundle, bundle)
    result = run(
        bundle,
        state_dir=tmp_path / "state",
        profile=PROFILE,
        sink=f"kafka:{cluster.bootstrap}",
        sink_options=_options(cluster, **{"topic-prefix": prefix}),
    )
    assert result.exit_code == 1 and result.error_code == "FLX-3514", result.stderr
    assert limit in result.stderr and f"{prefix}reading" in result.stderr
    assert _offsets(cluster, f"{prefix}reading") == (0, 0)


def test_a_retention_too_short_for_one_late_record_refuses_the_stream_before_its_first_part(
    cluster: Cluster, kept: Kept, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.sinks import kafka

    monkeypatch.setattr(kafka, "_AGE_EVERY", 1)
    prefix = f"late{uuid.uuid4().hex[:6]}."
    topic = f"{prefix}device_change"
    records = kept.expected("device_change")
    stamps = [record.timestamp_ms for record in records]
    late = stamps.index(min(stamps))
    # At a hundredth of a second for each record and a commit each tenth, the records before the
    # oldest would be committed in parts by the time it comes.
    assert late > 20
    assert min(stamps[:late]) - min(stamps) > 3_600_000, "time enough for the test itself"
    between = (min(stamps[:late]) + min(stamps)) // 2
    keep = int(time.time() * 1000) - between + kafka.RETENTION_MARGIN_MS
    _create_topic(cluster, topic, **{"retention.ms": str(keep), "retention.bytes": "-1"})
    layout = _copy_of(kept, tmp_path)
    target, broker = _target(cluster, **{"topic-prefix": prefix, "commit-every": "0.1"})
    broker.pause = 0.01
    with pytest.raises(FluxError) as caught:
        _keeping(layout, kept, target)
    assert _offsets(cluster, topic) == (0, 0), "no record of the stream reached the topic"
    text = str(caught.value)
    assert caught.value.code.code == "FLX-3514" and f"retention.ms={keep}" in text
    assert f"row {records[late].row} " in text and "nothing of this stream was sent" in text
    assert not layout.sink_receipts_path.exists()

    # The remedy the message names, on the same topic: the whole stream arrives.
    entry = ConfigEntry("retention.ms", "-1", incremental_operation=AlterConfigOpType.SET)
    resource = ConfigResource(ConfigResource.Type.TOPIC, topic, incremental_configs=[entry])
    admin = AdminClient({"bootstrap.servers": cluster.bootstrap})
    admin.incremental_alter_configs([resource])[resource].result(30)
    _wait("the setting", lambda: _topic_configs(cluster, topic)["retention.ms"] == "-1", 30)
    broker.pause = 0.0
    _keeping(layout, kept, target)
    _check_topic(read_back(cluster, {topic: len(records)})[topic], records, partitions=1)


def test_a_topic_the_sink_created_with_a_finite_retention_holds_the_stream_to_it(
    cluster: Cluster, kept: Kept, tmp_path: Path
) -> None:
    prefix = f"short{uuid.uuid4().hex[:6]}."
    bundle = tmp_path / "bundle"
    shutil.copytree(kept.bundle, bundle)
    result = run(
        bundle,
        state_dir=tmp_path / "state",
        profile=PROFILE,
        sink=f"kafka:{cluster.bootstrap}",
        sink_options=_options(cluster, **{"topic-prefix": prefix, "retention": "7200"}),
    )
    assert result.exit_code == 1 and result.error_code == "FLX-3514", result.stderr
    assert "retention.ms=7200000" in result.stderr
    # The first stream refused is the only topic the run created, and its error names it.
    named = re.search(rf"topic '({re.escape(prefix)}[a-z_]+)'", result.stderr)
    assert named is not None, result.stderr
    topic = named.group(1)
    admin = AdminClient({"bootstrap.servers": cluster.bootstrap})
    resource = ConfigResource(ConfigResource.Type.TOPIC, topic)
    entries = admin.describe_configs([resource])[resource].result(30)
    assert entries["retention.ms"].value == "7200000"
    assert entries["retention.bytes"].value == "-1"
    assert _offsets(cluster, topic) == (0, 0)


# -- stream options: compaction, lineage headers, one partition (2026-12-22) -------------------


def _topic_configs(cluster: Cluster, topic: str) -> Dict[str, str]:
    admin = AdminClient({"bootstrap.servers": cluster.bootstrap})
    resource = ConfigResource(ConfigResource.Type.TOPIC, topic)
    entries = admin.describe_configs([resource])[resource].result(30)
    return {name: entry.value for name, entry in entries.items()}


def test_a_compacted_entity_stream_with_lineage_headers_reads_back_whole(
    cluster: Cluster, kept: Kept, tmp_path: Path
) -> None:
    prefix = f"opts{uuid.uuid4().hex[:6]}."
    bundle = tmp_path / "bundle"
    shutil.copytree(kept.bundle, bundle)
    result = run(
        bundle,
        state_dir=tmp_path / "state",
        profile=PROFILE,
        sink=f"kafka:{cluster.bootstrap}",
        sink_options=_options(
            cluster, **{"topic-prefix": prefix, "compact.site": "true", "lineage-headers": "true"}
        ),
    )
    assert result.success, result.stderr
    configs = _topic_configs(cluster, f"{prefix}site")
    assert configs["cleanup.policy"] == "compact"
    assert (configs["retention.ms"], configs["retention.bytes"]) == ("-1", "-1")
    assert _topic_configs(cluster, f"{prefix}reading")["cleanup.policy"] == "delete"
    expected = kept.expected("site")
    found = read_back(cluster, {f"{prefix}site": len(expected)})[f"{prefix}site"]
    assert len(found) == len(expected)
    for message in found:
        names = [name for name, _ in message.headers]
        assert names[-5:] == [
            "flux.lineage.job-namespace",
            "flux.lineage.job-name",
            "flux.lineage.dataset-namespace",
            "flux.lineage.dataset-name",
            "flux.row",
        ]
        assert (
            dict(message.headers)["flux.lineage.job-namespace"] == f"flux://{SIMULATION}".encode()
        )
    receipts = {r["exposeId"]: r["writer"] for r in result.artifacts["sinks"]["receipts"]}
    assert receipts["site"]["cleanupPolicy"] == "compact"
    assert all(writer["lineageHeaders"] is True for writer in receipts.values())


def test_an_event_history_on_a_compacted_topic_is_refused_before_sending(
    cluster: Cluster, kept: Kept, tmp_path: Path
) -> None:
    prefix = f"cmp{uuid.uuid4().hex[:6]}."
    _create_topic(cluster, f"{prefix}device_version", **{"cleanup.policy": "compact"})
    bundle = tmp_path / "bundle"
    shutil.copytree(kept.bundle, bundle)
    result = run(
        bundle,
        state_dir=tmp_path / "state",
        profile=PROFILE,
        sink=f"kafka:{cluster.bootstrap}",
        sink_options=_options(cluster, **{"topic-prefix": prefix}),
    )
    assert result.exit_code == 1 and result.error_code == "FLX-3514", result.stderr
    assert "is compacted" in result.stderr and "event history (history)" in result.stderr
    assert _offsets(cluster, f"{prefix}device_version") == (0, 0)


def test_a_table_whose_keys_repeat_on_a_compacted_topic_is_refused_before_sending(
    cluster: Cluster, kept: Kept, tmp_path: Path
) -> None:
    prefix = f"rep{uuid.uuid4().hex[:6]}."
    _create_topic(cluster, f"{prefix}reading", **{"cleanup.policy": "compact"})
    bundle = tmp_path / "bundle"
    shutil.copytree(kept.bundle, bundle)
    result = run(
        bundle,
        state_dir=tmp_path / "state",
        profile=PROFILE,
        sink=f"kafka:{cluster.bootstrap}",
        sink_options=_options(cluster, **{"topic-prefix": prefix, "key.reading": "device_id"}),
    )
    assert result.exit_code == 1 and result.error_code == "FLX-3514", result.stderr
    assert "not its whole primary entity (reading_id)" in result.stderr
    assert _offsets(cluster, f"{prefix}reading") == (0, 0)


def test_retention_is_not_applied_to_a_compacted_topic_and_the_receipt_says_so(
    cluster: Cluster, kept: Kept, tmp_path: Path
) -> None:
    prefix = f"ret{uuid.uuid4().hex[:6]}."
    bundle = tmp_path / "bundle"
    shutil.copytree(kept.bundle, bundle)
    result = run(
        bundle,
        state_dir=tmp_path / "state",
        profile=PROFILE,
        sink=f"kafka:{cluster.bootstrap}",
        sink_options=_options(
            cluster, **{"topic-prefix": prefix, "retention": "315360000", "compact.site": "true"}
        ),
    )
    assert result.success, result.stderr
    for expose in ("site", "device_current"):
        configs = _topic_configs(cluster, f"{prefix}{expose}")
        assert (configs["cleanup.policy"], configs["retention.ms"]) == ("compact", "-1"), expose
    assert _topic_configs(cluster, f"{prefix}reading")["retention.ms"] == "315360000000"
    receipts = {r["exposeId"]: r["writer"] for r in result.artifacts["sinks"]["receipts"]}
    assert receipts["site"]["retention"] == {
        "option": 315360000000,
        "topicMs": "-1",
        "applied": False,
    }
    assert receipts["reading"]["retention"]["applied"] is True


def test_a_large_stream_on_one_partition_is_logged_and_delivered(
    cluster: Cluster,
    kept: Kept,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from flux_engine.sinks import kafka as kafka_sink

    monkeypatch.setattr(kafka_sink, "LARGE_STREAM_ROWS", 50)
    prefix = f"part{uuid.uuid4().hex[:6]}."
    bundle = tmp_path / "bundle"
    shutil.copytree(kept.bundle, bundle)
    with caplog.at_level("WARNING", logger="flux_engine.sinks.kafka"):
        result = run(
            bundle,
            state_dir=tmp_path / "state",
            profile=PROFILE,
            sink=f"kafka:{cluster.bootstrap}",
            sink_options=_options(cluster, **{"topic-prefix": prefix, "partitions": "1"}),
        )
    assert result.success, result.stderr
    assert any(
        f"'{prefix}site' has 1 partition" in record.getMessage() for record in caplog.records
    )
    expected = kept.expected("site")
    found = read_back(cluster, {f"{prefix}site": len(expected)})[f"{prefix}site"]
    _check_topic(found, expected, partitions=1)


def test_a_topic_the_sink_created_on_one_broker_sets_no_in_sync_minimum_and_delivers(
    cluster: Cluster, kept: Kept, tmp_path: Path
) -> None:
    prefix = f"one{uuid.uuid4().hex[:6]}."
    bundle = tmp_path / "bundle"
    shutil.copytree(kept.bundle, bundle)
    result = run(
        bundle,
        state_dir=tmp_path / "state",
        profile=PROFILE,
        sink=f"kafka:{cluster.bootstrap}",
        sink_options=_options(cluster, **{"topic-prefix": prefix}),
    )
    assert result.success, result.stderr
    admin = AdminClient({"bootstrap.servers": cluster.bootstrap})
    for expose in EXPOSES:
        resource = ConfigResource(ConfigResource.Type.TOPIC, f"{prefix}{expose}")
        entries = admin.describe_configs([resource])[resource].result(30)
        # One broker cannot keep two in sync, so the topic takes the broker's own value (1).
        assert entries["min.insync.replicas"].value == "1", expose
        assert entries["min.insync.replicas"].source != ConfigSource.DYNAMIC_TOPIC_CONFIG, expose
    counts = {f"{prefix}{expose}": len(kept.expected(expose)) for expose in EXPOSES}
    found = read_back(cluster, counts)
    assert {topic: len(messages) for topic, messages in found.items()} == counts


# -- (6) durability on three brokers ---------------------------------------------------------


@pytest.fixture(scope="module")
def three_brokers() -> Iterator[str]:
    """The bootstrap servers of a KRaft cluster of three nodes, each a broker and a controller."""
    if not _docker_works():
        pytest.skip("needs Docker to start Kafka")
    tag = uuid.uuid4().hex[:10]
    network = f"flux-sink-net3-{tag}"
    names = [f"flux-sink-kafka{node}-{tag}" for node in (1, 2, 3)]
    ports = [_free_port() for _ in names]
    cluster_id = base64.urlsafe_b64encode(uuid.uuid4().bytes).decode().rstrip("=")
    voters = ",".join(f"{node}@{name}:9093" for node, name in enumerate(names, 1))
    try:
        _docker("network", "create", *labels(), network)
        for node, (name, port) in enumerate(zip(names, ports, strict=True), 1):
            _docker(
                "run", "-d", *labels(), "--name", name, "--network", network, "-p", f"127.0.0.1:{port}:{port}",
                "-e", f"KAFKA_NODE_ID={node}",
                "-e", "KAFKA_PROCESS_ROLES=broker,controller",
                "-e", f"CLUSTER_ID={cluster_id}",
                "-e", f"KAFKA_LISTENERS=INTERNAL://:19092,EXTERNAL://:{port},CONTROLLER://:9093",
                "-e", f"KAFKA_ADVERTISED_LISTENERS=INTERNAL://{name}:19092,EXTERNAL://127.0.0.1:{port}",
                "-e", "KAFKA_LISTENER_SECURITY_PROTOCOL_MAP=INTERNAL:PLAINTEXT,EXTERNAL:PLAINTEXT,CONTROLLER:PLAINTEXT",
                "-e", "KAFKA_INTER_BROKER_LISTENER_NAME=INTERNAL",
                "-e", "KAFKA_CONTROLLER_LISTENER_NAMES=CONTROLLER",
                "-e", f"KAFKA_CONTROLLER_QUORUM_VOTERS={voters}",
                "-e", "KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS=0",
                "-e", f"KAFKA_NUM_PARTITIONS={PARTITIONS}",
                "-e", "KAFKA_AUTO_CREATE_TOPICS_ENABLE=false",
                "-e", "KAFKA_HEAP_OPTS=-Xmx512m -Xms512m",
                KAFKA_IMAGE,
            )  # fmt: skip
        bootstrap = ",".join(f"127.0.0.1:{port}" for port in ports)
        admin = AdminClient({"bootstrap.servers": bootstrap})
        _wait("three brokers", lambda: len(admin.list_topics(timeout=3).brokers) == 3, 240)
        # The brokers list before the group coordinator has loaded: a read of a stream's progress
        # fails with NOT_COORDINATOR until it has.
        probe = Consumer({"bootstrap.servers": bootstrap, "group.id": "flux-sink-ready"})
        try:
            _wait(
                "the group coordinator",
                lambda: bool(probe.committed([TopicPartition("flux-sink-ready", 0)], timeout=3)),
                120,
            )
        finally:
            probe.close()
        yield bootstrap
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", *names], capture_output=True)
        subprocess.run(["docker", "network", "rm", network], capture_output=True)


def _run_into(bootstrap: str, kept: Kept, root: Path, **options: str) -> Any:
    bundle = root / "bundle"
    shutil.copytree(kept.bundle, bundle)
    return run(
        bundle,
        state_dir=root / "state",
        profile=PROFILE,
        sink=f"kafka:{bootstrap}",
        sink_options={"audience": "internal", "timeout": "60", **options},
    )


def test_on_three_brokers_a_created_topic_keeps_three_replicas_and_needs_two_in_sync(
    three_brokers: str, kept: Kept, tmp_path: Path
) -> None:
    prefix = "three."
    result = _run_into(three_brokers, kept, tmp_path, **{"topic-prefix": prefix})
    assert result.success, result.stderr
    topics = [f"{prefix}{expose}" for expose in EXPOSES]
    admin = AdminClient({"bootstrap.servers": three_brokers})
    metadata = admin.list_topics(timeout=30)
    for topic in topics:
        replicas = {len(p.replicas) for p in metadata.topics[topic].partitions.values()}
        assert replicas == {3}, topic
        resource = ConfigResource(ConfigResource.Type.TOPIC, topic)
        entries = admin.describe_configs([resource])[resource].result(30)
        assert entries["min.insync.replicas"].value == "2", topic
    counts = {f"{prefix}{expose}": len(kept.expected(expose)) for expose in EXPOSES}
    found = read_back(Cluster(three_brokers, ""), counts)
    assert {topic: len(messages) for topic, messages in found.items()} == counts


@pytest.mark.parametrize(
    ("replicas", "configs", "fragment"),
    [
        (1, {}, "keeps 1 replica of a partition"),
        (3, {"min.insync.replicas": "1"}, "min.insync.replicas=1"),
    ],
)
def test_on_three_brokers_a_topic_that_could_lose_a_commit_is_refused_before_sending(
    three_brokers: str,
    kept: Kept,
    tmp_path: Path,
    replicas: int,
    configs: Mapping[str, str],
    fragment: str,
) -> None:
    prefix = f"weak{uuid.uuid4().hex[:6]}."
    topic = f"{prefix}reading"
    admin = AdminClient({"bootstrap.servers": three_brokers})
    wanted = NewTopic(topic, num_partitions=1, replication_factor=replicas, config=dict(configs))
    admin.create_topics([wanted], operation_timeout=30)[topic].result()
    _wait("the topic", lambda: topic in admin.list_topics(timeout=5).topics, 60)
    result = _run_into(three_brokers, kept, tmp_path, **{"topic-prefix": prefix})
    assert result.exit_code == 1 and result.error_code == "FLX-3514", result.stderr
    assert fragment in result.stderr and topic in result.stderr
    assert _offsets(Cluster(three_brokers, ""), topic) == (0, 0)


def test_on_three_brokers_a_replication_factor_below_three_is_refused_before_creating(
    three_brokers: str, kept: Kept, tmp_path: Path
) -> None:
    prefix = f"rf{uuid.uuid4().hex[:6]}."
    result = _run_into(
        three_brokers, kept, tmp_path, **{"topic-prefix": prefix, "replication-factor": "2"}
    )
    assert result.exit_code == 1 and result.error_code == "FLX-3504", result.stderr
    assert "replication-factor=2" in result.stderr
    topics = AdminClient({"bootstrap.servers": three_brokers}).list_topics(timeout=10).topics
    assert not [name for name in topics if name.startswith(prefix)]


# -- (7) transaction faults, one per class of error ---------------------------------------


def _txn_pair(
    cluster: Cluster, *, transaction_timeout: str = "60"
) -> Tuple[ConfluentBroker, str, str]:
    """A broker adapter, a one-partition topic it created, and a transactional id for it.

    The records :func:`_send` sends are years old, so the topic keeps them for ever: the brokers
    would delete them at their next look, every five seconds here.
    """
    settings = KafkaSettings.parse(
        cluster.bootstrap,
        {"audience": "internal", "timeout": "30", "transaction-timeout": transaction_timeout},
    )
    broker = ConfluentBroker(settings.client(), lambda: Credentials(), lambda: [])
    topic = f"fault.{uuid.uuid4().hex[:8]}"
    broker.create(topic, partitions=1, replication_factor=None, configs={"retention.ms": "-1"})
    return broker, topic, f"flux-sink-fault-{uuid.uuid4().hex[:8]}"


def _send(txn: TxnProducer, topic: str, count: int) -> None:
    txn.begin()
    for index in range(count):
        txn.produce(topic, f"k{index}".encode(), b"v", 1_700_000_000_000 + index, [])


def test_a_producer_that_a_newer_one_fenced_ends_with_a_fatal_error_and_leaves_nothing(
    cluster: Cluster,
) -> None:
    broker, topic, tid = _txn_pair(cluster)
    first = broker.transactional_producer(tid, tid)
    _send(first, topic, 20)
    second = broker.transactional_producer(tid, tid)  # the same id: it fences the first
    with pytest.raises(FluxError) as caught:
        first.commit(topic=topic, records=20, metadata="{}")
    text = str(caught.value)
    assert caught.value.code.code == "FLX-3505" and "fatal" in text, (
        text,
        repr(caught.value.__context__),
    )
    first.abort()  # a fatal producer is not asked to abort: nothing is raised
    with pytest.raises(FluxError):
        first.produce(topic, b"k", b"v", 1_700_000_000_000, [])
    _send(second, topic, 5)
    second.commit(topic=topic, records=5, metadata="{}")
    found = read_back(cluster, {topic: 5})
    assert [m.key for m in found[topic]] == [f"k{i}".encode() for i in range(5)]
    first.close()
    second.close()


def test_a_transaction_the_brokers_timed_out_is_aborted_and_the_stream_resumes(
    cluster: Cluster,
) -> None:
    broker, topic, tid = _txn_pair(cluster, transaction_timeout="1")
    txn = broker.transactional_producer(tid, tid)
    _send(txn, topic, 20)
    time.sleep(14)  # past the timeout and the brokers' 10 s sweep for transactions past it
    with pytest.raises(FluxError) as caught:
        txn.commit(topic=topic, records=20, metadata="{}")
    text = str(caught.value)
    assert caught.value.code.code == "FLX-3505", text
    assert "aborted" in text or "fatal" in text, text
    txn.abort()
    assert not read_back(cluster, {topic: 0}, settle=0, patience=6)[topic]
    txn.close()
    again = broker.transactional_producer(tid, tid)
    _send(again, topic, 5)
    again.commit(topic=topic, records=5, metadata="{}")
    assert len(read_back(cluster, {topic: 5})[topic]) == 5
    again.close()


def test_a_killed_producer_holds_back_a_read_committed_reader_for_no_longer_than_its_timeout(
    cluster: Cluster, kept: Kept
) -> None:
    prefix = "stall."
    topic = f"{prefix}device_change"
    target, broker = _target(cluster, **{"topic-prefix": prefix, "transaction-timeout": "10"})
    broker.faults = [(50, True)]
    with pytest.raises(FluxError):
        deliver_run(kept.layout, kept.bundle, target=target)
    assert broker.zombies[0].dead, "the producer died with its transaction open"
    killed = time.monotonic()
    # A record committed after the dead producer's records is not visible to a read committed
    # reader until the dead producer's transaction is settled: the reader stops at the first
    # open transaction. Commit one to each partition and time how long it stays out of sight.
    probe = Producer(
        {
            "bootstrap.servers": cluster.bootstrap,
            "transactional.id": f"flux-sink-probe-{uuid.uuid4().hex[:8]}",
            "enable.idempotence": True,
        }
    )
    probe.init_transactions(30)
    probe.begin_transaction()
    partitions = sorted(probe.list_topics(topic, timeout=30).topics[topic].partitions)
    for number in partitions:
        probe.produce(topic, key=b"probe", value=b"probe", partition=number)
    probe.commit_transaction(30)
    reader = Consumer(
        {
            "bootstrap.servers": cluster.bootstrap,
            "group.id": f"flux-sink-reader-{uuid.uuid4().hex}",
            "auto.offset.reset": "earliest",
            "isolation.level": "read_committed",
            "enable.auto.commit": False,
        }
    )
    try:
        reader.assign([TopicPartition(topic, number, 0) for number in partitions])
        visible: Dict[int, float] = {}
        while len(visible) < len(partitions) and time.monotonic() - killed < 90:
            message = reader.poll(0.5)
            if message is None or message.error() is not None:
                continue
            if message.key() == b"probe":
                visible[message.partition()] = time.monotonic() - killed
            else:
                raise AssertionError("a record of the dead producer became visible")
    finally:
        reader.close()
    assert len(visible) == len(partitions), "a partition stayed blocked past 90 s"
    # The dead producer wrote to at least one partition, and its transaction runs for 10 s; the
    # brokers abort one past its timeout at their next sweep, which runs every 10 s.
    assert max(visible.values()) > 3, f"the reader was not held back at all: {visible}"
    assert max(visible.values()) < 45, f"the reader waited {max(visible.values()):.0f} s for 10 s"


# -- (8) a fresh cluster, the name of a client, and its statistics -----------------------


@pytest.fixture
def fresh_broker() -> Iterator[str]:
    """A single node that is asked for its first group the moment it answers metadata.

    Nothing waits for the group coordinator: a cluster that has just started has no offsets
    topic until the first group asks for one.
    """
    if not _docker_works():
        pytest.skip("needs Docker to start Kafka")
    tag = uuid.uuid4().hex[:10]
    network, name = f"flux-sink-netf-{tag}", f"flux-sink-kafkaf-{tag}"
    port = _free_port()
    try:
        _docker("network", "create", *labels(), network)
        _docker(
            "run", "-d", *labels(), "--name", name, "--network", network, "-p", f"127.0.0.1:{port}:{port}",
            "-e", "KAFKA_NODE_ID=1",
            "-e", "KAFKA_PROCESS_ROLES=broker,controller",
            "-e", f"KAFKA_LISTENERS=INTERNAL://:19092,EXTERNAL://:{port},CONTROLLER://:9093",
            "-e", f"KAFKA_ADVERTISED_LISTENERS=INTERNAL://{name}:19092,EXTERNAL://127.0.0.1:{port}",
            "-e", "KAFKA_LISTENER_SECURITY_PROTOCOL_MAP=INTERNAL:PLAINTEXT,EXTERNAL:PLAINTEXT,CONTROLLER:PLAINTEXT",
            "-e", "KAFKA_INTER_BROKER_LISTENER_NAME=INTERNAL",
            "-e", "KAFKA_CONTROLLER_LISTENER_NAMES=CONTROLLER",
            "-e", f"KAFKA_CONTROLLER_QUORUM_VOTERS=1@{name}:9093",
            "-e", "KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR=1",
            "-e", "KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR=1",
            "-e", "KAFKA_TRANSACTION_STATE_LOG_MIN_ISR=1",
            "-e", "KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS=0",
            "-e", "KAFKA_AUTO_CREATE_TOPICS_ENABLE=false",
            KAFKA_IMAGE,
        )  # fmt: skip
        bootstrap = f"127.0.0.1:{port}"
        admin = AdminClient({"bootstrap.servers": bootstrap})
        _wait("Kafka", lambda: len(admin.list_topics(timeout=3).brokers) == 1, 120)
        yield bootstrap
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True)
        subprocess.run(["docker", "network", "rm", network], capture_output=True)


def test_the_first_progress_read_on_a_cluster_that_just_started_waits_for_its_coordinator(
    fresh_broker: str,
) -> None:
    broker = plain_broker(fresh_broker, "60")
    started = time.monotonic()
    assert broker.progress("flux-sink.fresh.group", "fresh.topic") is None
    # The read after it finds the coordinator at once.
    again = time.monotonic()
    assert broker.progress("flux-sink.fresh.group", "fresh.topic") is None
    assert time.monotonic() - again < 15, f"the first read took {again - started:.1f} s"


def test_the_brokers_see_a_clients_name_and_the_producer_reports_its_statistics(
    cluster: Cluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.sinks import _kafka_broker

    monkeypatch.setattr(_kafka_broker, "STATISTICS_INTERVAL_MS", 1000)
    broker, topic, tid = _txn_pair(cluster)
    name = f"flux-sink.run-{uuid.uuid4().hex[:6]}.0123456789abcdef"
    broker.identify(name)
    group = f"flux-sink-names-{uuid.uuid4().hex[:8]}"
    member = Consumer({**broker._conf(), "group.id": group, "auto.offset.reset": "earliest"})
    try:
        member.subscribe([topic])
        admin = AdminClient({"bootstrap.servers": cluster.bootstrap})
        seen: List[str] = []

        def joined() -> bool:
            member.poll(0.5)
            described = admin.describe_consumer_groups([group])[group].result(timeout=10)
            seen[:] = [m.client_id for m in described.members]
            return bool(seen)

        _wait("the consumer to join its group", joined, 60)
        assert seen == [name], "the brokers know the client by the name it was given"
    finally:
        member.close()
    txn = broker.transactional_producer(tid, tid)
    try:
        _send(txn, topic, 3000)
        time.sleep(2.5)
        txn.commit(topic=topic, records=3000, metadata="{}")
    finally:
        txn.close()
    stats = broker.statistics()
    assert stats["records"] >= 3000 and stats["requests"] > 0 and stats["errors"] == 0, stats
