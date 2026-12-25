# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The Kafka sink against a real broker and registry: records and megabytes per second.

Run it from the repository root, with the ``[kafka]`` extra and Docker::

    python -m tests.bench.kafka_real_broker [--rows N] [--compression CODEC] [--runs N]

It starts one Apache Kafka node (KRaft) and one Karapace registry on a Docker network of their own,
scales the devices bundle so its change events number about 200,000 (``--rows`` is the
``device_version`` row count, 190,000 by default), plans and applies it once, and then delivers
at ``pace=max``:

* the events stream alone, as plain JSON and as Avro through the registry, ``--runs`` times each
  on a fresh topic prefix and through the sink's own adapter: records per second and megabytes per
  second of the values, from the first row to the commit that makes the stream readable. One more
  delivery of each case, which is not timed, counts the bytes of the keys and values and keeps the
  records the ceilings send again: counting and keeping every record costs the sink about a
  quarter of its time;
* every stream of the bundle, as plain JSON and as Avro: the wall time of the delivery, and with
  the plan and apply time, of the whole run;
* the ceilings, which show how much of the time is the sink's own: the records the sink sent
  (JSON events, the best run) sent again by a bare confluent-kafka producer under the sink's own
  producer settings (transactional with a delivery callback for every record, transactional
  without one, idempotent with no transaction, and transactional with a callback and reports for
  failed records only, which is how the sink runs), and by Kafka's own
  ``kafka-producer-perf-test`` from the broker container, transactional, with the same values as
  its payloads. It then prints the sink's processor time split into the produce call (the
  last bare client's, which is like the sink) and the rest, which builds the records
  (``--no-ceilings`` skips them);
* a ``read_committed`` read-back of the topic the best run of each case wrote: the record count
  must equal the sink's receipt, no record may arrive twice (a record is its ``flux.row`` header
  and whether it is a tombstone), and no key's event time may go backwards in its partition
  (``--no-readback`` skips it). A failed read-back exits non-zero.

It prints one table and removes the containers, the volumes and the network it started, also when
it fails or is interrupted. ``--compression`` is passed to the sink when given (the sink's
default otherwise), so the same command runs against an older checkout that has no such option.

Run it alone, under the heavy lock (``HEAVY_LOCK_EXCLUSIVE=1``): the figures are those of one
process with the machine to itself.
"""

from __future__ import annotations

import argparse
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from confluent_kafka.admin import AdminClient, NewTopic

from flux_engine.sinks._kafka_broker import (
    PARTITIONER,
    UNPACED_PRODUCER,
    ConfluentBroker,
    Credentials,
)
from flux_engine.sinks._kafka_serdes import ConfluentSerdes
from flux_engine.sinks.kafka import KafkaSettings, KafkaTarget
from flux_engine.stages.deliver import deliver_run
from tests.docker_leftovers import labels

from ._kafka_streams import Prepared, generate

KAFKA_IMAGE = (
    "apache/kafka:4.4.0@sha256:833b867a9585a141da455dc2b57431c65cbccb27f11c91f694444cca9f777e0f"
)
REGISTRY_IMAGE = "ghcr.io/aiven-open/karapace:6.2.4@sha256:005eda40272a09f34e60605ae40b1c205c0a5119164b8a090a51ad7f939f79f3"
EVENTS = "device_change"


def _docker(*args: str, timeout: int = 300) -> None:
    subprocess.run(["docker", *args], check=True, capture_output=True, text=True, timeout=timeout)


def _free_port() -> int:
    with socket.socket() as handle:
        handle.bind(("127.0.0.1", 0))
        return int(handle.getsockname()[1])


def _wait(what: str, ready: Any, seconds: int) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if ready():
                return
        except Exception:  # noqa: BLE001 - a service that is still starting refuses or resets
            pass
        time.sleep(1)
    raise SystemExit(f"{what} did not become ready in {seconds} s")


class Cluster:
    """One Kafka node and one registry in Docker, removed on exit."""

    def __enter__(self) -> "Cluster":
        tag = uuid.uuid4().hex[:10]
        self.network, self.broker, self.registry = (
            f"flux-bench-{kind}-{tag}" for kind in ("net", "kafka", "registry")
        )
        port, registry_port = _free_port(), _free_port()
        self.bootstrap = f"127.0.0.1:{port}"
        self.url = f"http://127.0.0.1:{registry_port}"
        try:
            _docker("network", "create", *labels(), self.network)
            _docker(
                "run", "-d", *labels(), "--name", self.broker, "--network", self.network,
                "-p", f"127.0.0.1:{port}:{port}",
                "-e", "KAFKA_NODE_ID=1",
                "-e", "KAFKA_PROCESS_ROLES=broker,controller",
                "-e", f"KAFKA_LISTENERS=INTERNAL://:19092,EXTERNAL://:{port},CONTROLLER://:9093",
                "-e", f"KAFKA_ADVERTISED_LISTENERS=INTERNAL://{self.broker}:19092,EXTERNAL://127.0.0.1:{port}",
                "-e", "KAFKA_LISTENER_SECURITY_PROTOCOL_MAP=INTERNAL:PLAINTEXT,EXTERNAL:PLAINTEXT,CONTROLLER:PLAINTEXT",
                "-e", "KAFKA_INTER_BROKER_LISTENER_NAME=INTERNAL",
                "-e", "KAFKA_CONTROLLER_LISTENER_NAMES=CONTROLLER",
                "-e", f"KAFKA_CONTROLLER_QUORUM_VOTERS=1@{self.broker}:9093",
                "-e", "KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR=1",
                "-e", "KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR=1",
                "-e", "KAFKA_TRANSACTION_STATE_LOG_MIN_ISR=1",
                "-e", "KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS=0",
                "-e", "KAFKA_NUM_PARTITIONS=3",
                # The streams carry old event times: keep every record until the read-back.
                "-e", "KAFKA_LOG_RETENTION_MS=-1",
                "-e", "KAFKA_AUTO_CREATE_TOPICS_ENABLE=false",
                "-e", "KAFKA_MESSAGE_TIMESTAMP_AFTER_MAX_MS=9223372036854775807",
                KAFKA_IMAGE,
            )  # fmt: skip
            _docker(
                "run", "-d", *labels(), "--name", self.registry, "--network", self.network,
                "-p", f"127.0.0.1:{registry_port}:8081",
                "-e", f"KARAPACE_BOOTSTRAP_URI={self.broker}:19092",
                "-e", "KARAPACE_HOST=0.0.0.0",
                "-e", "KARAPACE_PORT=8081",
                "-e", f"KARAPACE_ADVERTISED_HOSTNAME={self.registry}",
                "-e", "KARAPACE_TOPIC_NAME=_schemas",
                "-e", "KARAPACE_GROUP_ID=karapace",
                "-e", "KARAPACE_MASTER_ELIGIBILITY=true",
                "-e", "KARAPACE_LOG_LEVEL=WARNING",
                REGISTRY_IMAGE, "python3", "-m", "karapace",
            )  # fmt: skip
            admin = AdminClient({"bootstrap.servers": self.bootstrap, "log_level": 0})
            _wait("Kafka", lambda: admin.list_topics(timeout=3) is not None, 120)

            def registry_ready() -> bool:
                with urllib.request.urlopen(f"{self.url}/subjects", timeout=3) as reply:
                    return bool(reply.status == 200)

            _wait("the registry", registry_ready, 180)
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *_: object) -> None:
        subprocess.run(
            ["docker", "rm", "-f", "-v", self.registry, self.broker], capture_output=True
        )
        subprocess.run(["docker", "network", "rm", self.network], capture_output=True)


class _CountingTxn:
    """A producer that counts the bytes of the records it is given, and passes them on."""

    def __init__(self, inner: Any, owner: "CountingBroker") -> None:
        self._inner = inner
        self._owner = owner

    def begin(self) -> None:
        self._inner.begin()

    def produce(
        self,
        topic: str,
        key: bytes,
        value: Optional[bytes],
        timestamp_ms: int,
        headers: Sequence[Tuple[str, bytes]],
    ) -> None:
        owner = self._owner
        owner.key_bytes += len(key)
        owner.value_bytes += 0 if value is None else len(value)
        if owner.keep is not None:
            owner.keep.append((key, value, timestamp_ms, list(headers)))
        self._inner.produce(topic, key, value, timestamp_ms, headers)

    def produce_many(
        self,
        topic: str,
        keys: Sequence[bytes],
        values: Sequence[Optional[bytes]],
        timestamps: Sequence[int],
        headers: Sequence[Sequence[Tuple[str, bytes]]],
    ) -> None:
        owner = self._owner
        owner.key_bytes += sum(map(len, keys))
        owner.value_bytes += sum(len(value) for value in values if value is not None)
        if owner.keep is not None:
            owner.keep.extend(
                (key, value, stamp, list(header))
                for key, value, stamp, header in zip(keys, values, timestamps, headers, strict=True)
            )
        self._inner.produce_many(topic, keys, values, timestamps, headers)

    def commit(self, *, topic: str, records: int, metadata: str) -> None:
        self._inner.commit(topic=topic, records=records, metadata=metadata)

    def abort(self) -> None:
        self._inner.abort()

    def close(self) -> None:
        self._inner.close()


Sent = Tuple[bytes, Optional[bytes], int, List[Tuple[str, bytes]]]


@dataclass
class CountingBroker:
    """The sink's broker adapter, counting the bytes of every key and value it sends.

    With ``keep`` set to a list, it also keeps every record it is given (key, value, event time
    and headers), so the ceilings can send the very same records.
    """

    inner: ConfluentBroker
    keep: Optional[List[Sent]] = None
    key_bytes: int = 0
    value_bytes: int = 0

    def describe(self, topic: str) -> Any:
        return self.inner.describe(topic)

    def create(self, topic: str, **kwargs: Any) -> Any:
        return self.inner.create(topic, **kwargs)

    def progress(self, group: str, topic: str) -> Optional[str]:
        return self.inner.progress(group, topic)

    def transactional_producer(self, transactional_id: str, group: str, **kwargs: Any) -> Any:
        return _CountingTxn(
            self.inner.transactional_producer(transactional_id, group, **kwargs), self
        )

    def versions(self) -> Mapping[str, str]:
        return self.inner.versions()

    def cluster_id(self) -> Optional[str]:
        return self.inner.cluster_id()

    def brokers(self) -> Optional[int]:
        return self.inner.brokers()

    def close(self) -> None:
        self.inner.close()


def _target(
    cluster: Cluster,
    options: Mapping[str, str],
    keep: Optional[List[Sent]] = None,
    *,
    count: bool = True,
) -> Tuple[KafkaTarget, Optional[CountingBroker]]:
    """A target on *cluster*: through a :class:`CountingBroker`, or with *count* off the sink's own
    adapter, which the timed runs use. Records can be kept only while counting."""
    if keep is not None and not count:
        raise ValueError("records are kept by the counting broker, so keep needs count")
    settings = KafkaSettings.parse(
        cluster.bootstrap, {"audience": "internal", "timeout": "120", **options}
    )
    adapter = ConfluentBroker(settings.client(), lambda: Credentials(), lambda: [])
    counted = CountingBroker(adapter, keep) if count else None
    broker = adapter if counted is None else counted
    return KafkaTarget(settings, broker=broker, serdes=ConfluentSerdes()), counted


def events_only(
    cluster: Cluster,
    prepared: Prepared,
    options: Mapping[str, str],
    keep: Optional[List[Sent]] = None,
    *,
    count: bool = True,
) -> Dict[str, Any]:
    """Deliver the events stream through one sink; records, seconds, value bytes and the topic.

    With *count* off the sink has its own adapter and no byte is counted (the bytes are ``0``).
    """
    stream = prepared.stream(EVENTS)
    target, counted = _target(cluster, options, keep, count=count)
    started, cpu_started = time.perf_counter(), time.process_time()
    sink = target.sink_for(stream.context)
    sink.open(stream.header)
    for row in stream.rows:
        sink.write(row)
    sink.close()
    seconds, cpu = time.perf_counter() - started, time.process_time() - cpu_started
    assert sink.receipt is not None
    records = int(sink.receipt.writer["records"])
    return {
        "rows": len(stream.rows),
        "records": records,
        "seconds": seconds,
        "cpu": cpu,
        "bytes": 0 if counted is None else counted.value_bytes,
        "keys": 0 if counted is None else counted.key_bytes,
        "topic": str(sink.receipt.writer["topic"]),
    }


def whole_bundle(
    cluster: Cluster, prepared: Prepared, options: Mapping[str, str]
) -> Dict[str, float]:
    """Deliver every stream of the run through one sink; the records and the seconds."""
    target, _ = _target(cluster, options, count=False)
    started = time.perf_counter()
    receipts = deliver_run(prepared.layout, prepared.bundle, target=target)
    seconds = time.perf_counter() - started
    return {
        "records": float(sum(int(r.writer["records"]) for r in receipts)),
        "seconds": seconds,
    }


def _create_topic(cluster: Cluster, name: str, partitions: int = 3) -> None:
    """Create *name* on the cluster and wait until the brokers have it."""
    admin = AdminClient({"bootstrap.servers": cluster.bootstrap, "log_level": 0})
    for future in admin.create_topics(
        [NewTopic(name, num_partitions=partitions, replication_factor=1)]
    ).values():
        future.result(60)


def raw_client(
    cluster: Cluster,
    sent: Sequence[Sent],
    *,
    transactional: bool,
    callback: bool,
    only_errors: bool = False,
) -> Dict[str, float]:
    """Send *sent* with a bare confluent-kafka producer under the sink's own settings.

    The settings are the sink's unpaced producer (lz4, ``murmur2_random``, 20 ms of linger, batches
    of up to 100,000 records), idempotent, and transactional unless *transactional* is off. The
    seconds run from the first ``produce`` (and the transaction's begin) to the commit, or to the
    flush when there is no transaction; the producer's setup is not counted. Headers are turned
    into lists before the clock starts. It polls once for every 1,000 records, as the sink does.
    With *only_errors* the producer asks for a delivery report only for a failed record
    (``delivery.report.only.error``), as the sink does; without it every record is reported.
    """
    topic = f"raw{uuid.uuid4().hex[:10]}"
    _create_topic(cluster, topic)
    producer = _raw_producer(cluster, transactional=transactional, only_errors=only_errors)
    failures: List[str] = []

    def delivered(error: Any, _message: Any) -> None:
        if error is not None:
            failures.append(str(error))

    records = list(sent)
    started, cpu_started = time.perf_counter(), time.process_time()
    if transactional:
        producer.begin_transaction()
    _queue(producer, topic, records, delivered if callback else None)
    if transactional:
        producer.commit_transaction(120)
    else:
        left = producer.flush(120)
        assert left == 0, f"{left} records were not acknowledged"
    seconds, cpu = time.perf_counter() - started, time.process_time() - cpu_started
    assert not failures, failures[0]
    return {
        "records": len(records),
        "seconds": seconds,
        "cpu": cpu,
        "bytes": sum(0 if value is None else len(value) for _, value, _, _ in records),
    }


def _raw_producer(cluster: Cluster, *, transactional: bool, only_errors: bool) -> Any:
    from confluent_kafka import Producer

    conf: Dict[str, Any] = {
        "bootstrap.servers": cluster.bootstrap,
        "enable.idempotence": True,
        "partitioner": PARTITIONER,
        "compression.type": "lz4",
        **UNPACED_PRODUCER,
    }
    if only_errors:
        conf["delivery.report.only.error"] = True
    if transactional:
        conf["transactional.id"] = f"flux-bench-raw-{uuid.uuid4().hex[:10]}"
        conf["transaction.timeout.ms"] = 900_000
    producer = Producer(conf)
    if transactional:
        producer.init_transactions(60)
    return producer


def _queue(
    producer: Any, topic: str, records: Sequence[Sent], callback: Optional[Callable[..., Any]]
) -> None:
    """Queue every record, waiting for room when the local queue is full.

    The call is the sink's own: positional (topic, value, key, partition, callback, on_delivery,
    timestamp, headers), which the client parses faster than keywords.
    """
    for count, (key, value, timestamp, headers) in enumerate(records, 1):
        while True:
            try:
                producer.produce(topic, value, key, -1, callback, None, timestamp, headers)
                break
            except BufferError:
                producer.poll(0.05)
        if count % 1000 == 0:
            producer.poll(0)


_PERF_LINE = re.compile(r"(\d+) records sent, ([\d.]+) records/sec \(([\d.]+) MB/sec\)")


def java_client(cluster: Cluster, sent: Sequence[Sent]) -> Dict[str, float]:
    """Send the values of *sent* with Kafka's ``kafka-producer-perf-test``, from the broker container.

    The payloads are the sink's own values, one a line (a tombstone has none, so it is not sent;
    the count is of values). The producer is transactional (a commit every 30 s), idempotent, lz4,
    20 ms of linger, with no throttle: the figure the tool prints for the whole run.
    """
    values = [value for _, value, _, _ in sent if value is not None]
    assert all(b"\n" not in value for value in values), "a payload holds a line break"
    topic = f"java{uuid.uuid4().hex[:10]}"
    _create_topic(cluster, topic)
    with tempfile.TemporaryDirectory(prefix="flux-kafka-payloads-") as scratch:
        payloads = Path(scratch) / "payloads.txt"
        payloads.write_bytes(b"\n".join(values) + b"\n")
        _docker("cp", str(payloads), f"{cluster.broker}:/tmp/payloads.txt")
    done = subprocess.run(
        [
            "docker", "exec", cluster.broker, "/opt/kafka/bin/kafka-producer-perf-test.sh",
            "--topic", topic,
            "--num-records", str(len(values)),
            "--payload-file", "/tmp/payloads.txt",
            "--throughput", "-1",
            "--transactional-id", f"flux-bench-java-{uuid.uuid4().hex[:10]}",
            "--transaction-duration-ms", "30000",
            "--producer-props",
            f"bootstrap.servers={cluster.broker}:19092",
            "compression.type=lz4",
            "linger.ms=20",
            "enable.idempotence=true",
        ],
        capture_output=True,
        text=True,
        timeout=900,
    )  # fmt: skip
    found = _PERF_LINE.findall(done.stdout)
    if done.returncode != 0 or not found:
        raise SystemExit(f"kafka-producer-perf-test failed: {(done.stderr or done.stdout)[-400:]}")
    records, rate, megabytes = found[-1]
    return {
        "records": float(records),
        "seconds": int(records) / float(rate),
        "rate": float(rate),
        "bytes": float(megabytes) * 1e6 * int(records) / float(rate),
    }


class _Tally:
    """What a read of one topic found: records by partition, records read twice, the event time
    each key reached in its partition, and how often a key's event time went backwards."""

    def __init__(self, partitions: Sequence[int]) -> None:
        self.sizes = {number: 0 for number in partitions}
        self.seen: Set[Tuple[bytes, bool]] = set()
        self.last: Dict[Tuple[int, bytes], int] = {}
        self.duplicates = 0
        self.backwards = 0

    def add(self, message: Any) -> None:
        number, key = int(message.partition()), bytes(message.key() or b"")
        self.sizes[number] += 1
        row = next((v for k, v in message.headers() or () if k == "flux.row"), b"")
        identity = (bytes(row or b""), message.value() is None)
        if identity in self.seen:
            self.duplicates += 1
        self.seen.add(identity)
        stamp = int(message.timestamp()[1])
        if self.last.get((number, key), stamp) > stamp:
            self.backwards += 1
        self.last[(number, key)] = stamp

    def figures(self, expected: int) -> Dict[str, Any]:
        records = sum(self.sizes.values())
        return {
            "records": records,
            "expected": expected,
            "duplicates": self.duplicates,
            "keys": len({key for _, key in self.last}),
            "backwards": self.backwards,
            "partitions": [self.sizes[number] for number in sorted(self.sizes)],
            "ok": records == expected and self.duplicates == 0 and self.backwards == 0,
        }


def read_back(cluster: Cluster, topic: str, expected: int) -> Dict[str, Any]:
    """Read *topic* from the start under ``read_committed``, and check what the sink promised.

    The records read must be *expected* (the sink's receipt), none may be read twice (a record is
    its ``flux.row`` header with whether it is a tombstone), and the event time of no key may go
    backwards in its partition. Returns the figures and ``ok``.
    """
    from confluent_kafka import OFFSET_BEGINNING, Consumer, KafkaError, TopicPartition

    consumer = Consumer(
        {
            "bootstrap.servers": cluster.bootstrap,
            "group.id": f"flux-bench-readback-{uuid.uuid4().hex[:10]}",
            "enable.auto.commit": False,
            "enable.partition.eof": True,
            "isolation.level": "read_committed",
            "auto.offset.reset": "earliest",
        }
    )
    try:
        partitions = sorted(consumer.list_topics(topic, timeout=30).topics[topic].partitions)
        consumer.assign([TopicPartition(topic, number, OFFSET_BEGINNING) for number in partitions])
        tally, waiting = _Tally(partitions), set(partitions)
        deadline = time.monotonic() + 300
        while waiting:
            if time.monotonic() > deadline:
                raise SystemExit(f"read-back of {topic} did not reach the end in 300 s")
            for message in consumer.consume(10_000, timeout=2):
                error = message.error()
                if error is None:
                    tally.add(message)
                elif error.code() == KafkaError._PARTITION_EOF:
                    waiting.discard(message.partition())
                else:
                    raise SystemExit(f"read-back of {topic} failed: {error}")
    finally:
        consumer.close()
    return tally.figures(expected)


# The label, whether it is transactional, whether it has a delivery callback, and whether the
# producer is told to report only failed records. The sink is the last transactional row: a
# callback, with reports for failures only.
_RAW_CASES = (
    ("raw client, txn, callback", True, True, False),
    ("raw client, txn, no callback", True, False, False),
    ("raw client, idempotent, no txn", False, True, False),
    ("raw client, txn, errors only", True, True, True),
)
_LIKE_THE_SINK = "raw client, txn, errors only"


def _line(label: str, found: Mapping[str, Any], *, cpu: bool = True) -> None:
    seconds = found["seconds"]
    cpu_text = f"{found['cpu']:.2f}" if cpu else ""
    print(
        f"{label:<34}{int(found['records']):>10}{seconds:>9.2f}{cpu_text:>8}"
        f"{found['records'] / seconds:>11,.0f}{found['bytes'] / seconds / 1e6:>12.1f}"
    )


def sink_cases(
    cluster: Cluster,
    prepared: Prepared,
    cases: Sequence[Tuple[str, Mapping[str, str]]],
    runs: int,
    *,
    keep: bool,
) -> Tuple[Dict[str, Dict[str, Any]], List[Sent]]:
    """The best of *runs* timed deliveries of the events stream for each case, with the bytes of
    one more delivery that counts them, and, with *keep*, the records the JSON case sent."""
    results: Dict[str, Dict[str, Any]] = {}
    sent: List[Sent] = []
    for name, options in cases:
        # Not timed: it counts the bytes and keeps the records, which are the same in every run.
        kept: Optional[List[Sent]] = [] if keep and name == "json" else None
        prefix = f"evc{name}{uuid.uuid4().hex[:6]}."
        counted = events_only(cluster, prepared, {**options, "topic-prefix": prefix}, kept)
        sent = kept if kept is not None else sent
        best: Optional[Dict[str, Any]] = None
        for run_number in range(runs):
            prefix = f"ev{run_number}{name}{uuid.uuid4().hex[:6]}."
            found = events_only(cluster, prepared, {**options, "topic-prefix": prefix}, count=False)
            if best is None or found["seconds"] < best["seconds"]:
                best = found
        assert best is not None
        best = {**best, "bytes": counted["bytes"], "keys": counted["keys"]}
        results[name] = best
        _line(f"events, {name} (best of {runs})", best)
    return results, sent


def ceilings(cluster: Cluster, sent: Sequence[Sent], runs: int, sink: Mapping[str, Any]) -> None:
    """The bare clients' figures for the records the sink sent, and the sink's share of each."""
    found: Dict[str, Dict[str, float]] = {}
    for label, transactional, callback, only_errors in _RAW_CASES:
        once = partial(
            raw_client,
            cluster,
            sent,
            transactional=transactional,
            callback=callback,
            only_errors=only_errors,
        )
        found[label] = best_of(runs, once)
        _line(label, found[label])
    found["Java producer, txn"] = best_of(runs, partial(java_client, cluster, sent))
    _line("Java producer, txn (values only)", found["Java producer, txn"], cpu=False)
    rate = sink["records"] / sink["seconds"]
    for label, figures in found.items():
        print(
            f"  sink, events json: {rate / (figures['records'] / figures['seconds']):>6.0%} of {label}"
        )
    like_sink = found[_LIKE_THE_SINK]["cpu"]
    print(
        f"  sink, events json, processor time: {sink['cpu']:.2f} s, of which the produce call is "
        f"{like_sink:.2f} s ({_LIKE_THE_SINK}, same records and settings) and building the "
        f"records is the rest, {sink['cpu'] - like_sink:.2f} s"
    )


def every_stream(
    cluster: Cluster,
    prepared: Prepared,
    cases: Sequence[Tuple[str, Mapping[str, str]]],
    plan_apply: float,
) -> None:
    for name, options in cases:
        prefix = f"all{name}{uuid.uuid4().hex[:6]}."
        whole = whole_bundle(cluster, prepared, {**options, "topic-prefix": prefix})
        print(
            f"{'every stream, ' + name:<34}{int(whole['records']):>10}{whole['seconds']:>9.2f}"
            f"{'':>8}{whole['records'] / whole['seconds']:>11,.0f}"
            f"{'':>12}  plan+apply+deliver {plan_apply + whole['seconds']:.1f} s"
        )


def read_backs(cluster: Cluster, results: Mapping[str, Mapping[str, Any]]) -> bool:
    """Read back the topic of each case's best run; whether every one held what it should."""
    ok = True
    for name, best in results.items():
        got = read_back(cluster, best["topic"], int(best["records"]))
        ok = ok and got["ok"]
        print(
            f"read_committed read-back, {name}: {got['records']} records, receipt "
            f"{got['expected']}, {got['duplicates']} duplicates, {got['keys']} keys, "
            f"{got['backwards']} keys with event time going backwards, partitions "
            f"{got['partitions']}: {'ok' if got['ok'] else 'FAILED'}"
        )
    return ok


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.bench.kafka_real_broker")
    parser.add_argument("--rows", type=int, default=190_000)
    parser.add_argument("--compression", default=None)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--no-ceilings", action="store_true", help="skip the raw and Java clients")
    parser.add_argument("--no-readback", action="store_true", help="skip the read_committed check")
    args = parser.parse_args(argv)
    common: Dict[str, str] = {} if args.compression is None else {"compression": args.compression}
    with tempfile.TemporaryDirectory(prefix="flux-kafka-bench-") as scratch, Cluster() as cluster:
        started = time.perf_counter()
        prepared = generate(Path(scratch), args.rows)
        plan_apply = time.perf_counter() - started
        cases = [("json", {**common}), ("avro", {**common, "registry": cluster.url})]
        print(
            f"compression: {args.compression or 'sink default'}; plan + generate + apply: {plan_apply:.1f} s"
        )
        print(
            f"{'case':<34}{'records':>10}{'seconds':>9}{'cpu s':>8}{'records/s':>11}{'value MB/s':>12}"
        )
        results, sent = sink_cases(cluster, prepared, cases, args.runs, keep=not args.no_ceilings)
        if not args.no_ceilings:
            ceilings(cluster, sent, args.runs, results["json"])
        every_stream(cluster, prepared, cases, plan_apply)
        ok = args.no_readback or read_backs(cluster, results)
    return 0 if ok else 1


def best_of(runs: int, once: Callable[[], Dict[str, float]]) -> Dict[str, float]:
    """The fastest of *runs* calls of *once*, which return the figures of one run."""
    found = [once() for _ in range(runs)]
    return min(found, key=lambda figures: figures["seconds"])


if __name__ == "__main__":
    sys.exit(main())
