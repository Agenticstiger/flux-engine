# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The Kafka sink when the cluster fails under it (ADR 0038).

The tests start a real three-node Apache Kafka cluster (KRaft, replication factor 3, two in-sync
replicas) with a Toxiproxy in front of each node, and deliver the devices bundle through the sink
while something goes wrong in the middle of the stream. After each one the topics are read back
with a read-committed consumer, and the stream must be there exactly once, in each key's order,
whether the delivery rode the fault out or stopped on it and a second run sent the rest:

* a node killed outright (the one that leads partitions, the one that holds the transaction state,
  each in turn), and the one that coordinates the open transaction, which another node takes over;
* a producer that was idle for so long that the brokers forgot its transactional id;
* latency on every client connection, the connections reset for a few seconds, the cluster
  unreachable for a while, and its connections held open without a byte moving;
* one node with a TLS listener and SCRAM-SHA-512: a delivery over it reads back whole, and a wrong
  password stops the run before any topic exists and without the secret in the message.

Skipped without confluent-kafka or a working Docker.
"""

from __future__ import annotations

import shutil
import threading
import time
import uuid
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

import pytest

confluent_kafka = pytest.importorskip("confluent_kafka")

from confluent_kafka import Consumer, KafkaError  # noqa: E402
from confluent_kafka.admin import AdminClient  # noqa: E402

import flux_engine.sinks._kafka_broker as broker_module  # noqa: E402
from flux_engine.core.errors import FluxError  # noqa: E402
from flux_engine.sinks._kafka_broker import (  # noqa: E402
    Broker,
    TopicInfo,
    TxnProducer,
)
from flux_engine.sinks._kafka_shape import ShapeSettings, stream_shapes  # noqa: E402
from flux_engine.sinks.kafka import KafkaTarget, target  # noqa: E402
from flux_engine.sinks.receipts import SinkReceipt  # noqa: E402
from flux_engine.stages.deliver import deliver_run  # noqa: E402
from flux_engine.stages.layout import RunLayout  # noqa: E402
from flux_engine.stages.run import run  # noqa: E402
from tests.clone.test_kafka_target_live import one_broker  # noqa: E402

from ._kafka_cluster import (  # noqa: E402
    BrokerCluster,
    SecureBroker,
    coordinators,
    docker_works,
    wait_for,
)
from .test_kafka_integration import (  # noqa: E402
    EXPOSES,
    FIXTURES,
    PROFILE,
    SIMULATION,
    Cluster,
    Kept,
    Message,
    _check_topic,
    _send,
    _txn_pair,
    read_back,
)

pytestmark = [pytest.mark.integration, pytest.mark.slow]

#: Seconds a stream's records take to send, so a fault lands among them and not after them.
STREAM_SECONDS = 12.0


@pytest.fixture(scope="module", name="kept")
def _kept(tmp_path_factory: pytest.TempPathFactory) -> Kept:
    """The devices bundle, run once: the files a delivery reads and the records it should send."""
    root = tmp_path_factory.mktemp("kafka-run")
    bundle = root / "bundle"
    shutil.copytree(FIXTURES / "kafka-devices", bundle)
    result = run(bundle, state_dir=root / "state", profile=PROFILE)
    assert result.success, result.stderr
    layout = RunLayout.for_state_dir(root / "state", result.artifacts["plan"]["run_id"])
    return Kept(bundle, layout, stream_shapes(bundle, SIMULATION, ShapeSettings()))


# -- the clusters ------------------------------------------------------------------------


@pytest.fixture(scope="module")
def brokers() -> Iterator[BrokerCluster]:
    if not docker_works():
        pytest.skip("needs Docker to start a three-node Kafka cluster")
    with BrokerCluster() as running:
        yield running


# -- a fault in the middle of a stream ---------------------------------------------------


class _Fuse:
    """Fires *fault* once, when the run has queued *after* records, and slows each record.

    With *redirect*, the record that fires it goes to that topic instead of its own. With
    *between*, it waits for the first record after a commit, when no transaction is open on the
    brokers.
    """

    def __init__(
        self,
        after: int,
        fault: Callable[[], None],
        pause: float,
        redirect: Optional[str] = None,
        between: bool = False,
    ) -> None:
        self.after, self.fault, self.pause, self.redirect = after, fault, pause, redirect
        self.between = between
        #: Whether nothing was sent since the last commit, and the id of the newest producer.
        self.just_committed = False
        self.transactional_id = ""
        self.sent = 0
        self.fired = False


class _Fused:
    """A producer that counts its records into a :class:`_Fuse` and sets the fault off."""

    def __init__(self, inner: TxnProducer, fuse: _Fuse) -> None:
        self.inner, self.fuse = inner, fuse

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
        fuse = self.fuse
        fuse.sent += 1
        due = fuse.sent >= fuse.after and (fuse.just_committed or not fuse.between)
        fuse.just_committed = False
        if due and not fuse.fired:
            fuse.fired = True
            fuse.fault()
            topic = fuse.redirect or topic
        time.sleep(fuse.pause)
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
        self.fuse.just_committed = True

    def abort(self) -> None:
        self.inner.abort()

    def close(self) -> None:
        self.inner.close()


class _FusedBroker:
    """The real broker adapter whose producers all count into one fuse."""

    def __init__(self, inner: Broker, fuse: _Fuse) -> None:
        self.inner, self.fuse = inner, fuse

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
        self.fuse.transactional_id = transactional_id
        self.fuse.just_committed = False
        return _Fused(producer, self.fuse)

    def versions(self) -> Mapping[str, str]:
        return self.inner.versions()

    def cluster_id(self) -> Optional[str]:
        return self.inner.cluster_id()

    def brokers(self) -> Optional[int]:
        return self.inner.brokers()

    def close(self) -> None:
        self.inner.close()


def _options(prefix: str, **more: str) -> Dict[str, str]:
    return {
        "audience": "internal",
        "timeout": "120",
        "partitions": "3",
        "replication-factor": "3",
        "topic-prefix": prefix,
        **more,
    }


def _target(
    bootstrap: str, options: Mapping[str, str], fuse: Optional[_Fuse] = None
) -> KafkaTarget:
    built = target(bootstrap, options)
    if fuse is None:
        return built
    return KafkaTarget(built.settings, broker=_FusedBroker(built.broker, fuse), serdes=built.serdes)


def _expected(kept: Kept, prefix: str) -> Tuple[Dict[str, Any], Dict[str, int]]:
    records = {f"{prefix}{expose}": kept.expected(expose) for expose in EXPOSES}
    return records, {topic: len(found) for topic, found in records.items()}


def _fuse(counts: Mapping[str, int], fault: Callable[[], None]) -> _Fuse:
    total = sum(counts.values())
    return _Fuse(total // 3, fault, max(0.001, min(0.05, STREAM_SECONDS / total)))


def _deliver_until_done(
    kept: Kept, target: KafkaTarget, attempts: int = 4
) -> Tuple[List[FluxError], Sequence[SinkReceipt]]:
    """Run the delivery until it finishes; the errors of the runs that stopped on the fault."""
    stopped: List[FluxError] = []
    for _ in range(attempts):
        try:
            return stopped, deliver_run(kept.layout, kept.bundle, target=target)
        except FluxError as error:
            stopped.append(error)
    raise AssertionError(f"{attempts} runs did not finish: {[str(e) for e in stopped]}")


def _every_record_once(
    cluster: BrokerCluster, records: Mapping[str, Any], counts: Mapping[str, int]
) -> None:
    found = read_back(Cluster(cluster.bootstrap, ""), counts)
    for topic, expected in records.items():
        _check_topic(found[topic], expected)


def _said(stopped: Sequence[FluxError]) -> str:
    return "; ".join(f"{error.code.code} {error}" for error in stopped)


# -- (1) a node dies ----------------------------------------------------------------------


@pytest.mark.parametrize("node", [1, 2, 3])
def test_a_node_killed_in_the_middle_of_a_stream_leaves_each_record_once(
    brokers: BrokerCluster, kept: Kept, node: int
) -> None:
    """The nodes are killed one at a time over three runs, so each of them, whichever leads the
    partitions or holds the transaction state of the run's producers, goes down mid-stream."""
    prefix = f"kill{node}."
    records, counts = _expected(kept, prefix)
    try:
        target = _target(
            brokers.bootstrap, _options(prefix), _fuse(counts, lambda: brokers.kill(node))
        )
        stopped, receipts = _deliver_until_done(kept, target)
        assert len(stopped) <= 1, _said(stopped)
        assert all(error.code.code.startswith("FLX-35") for error in stopped), _said(stopped)
        brokers.heal(list(counts))
        _every_record_once(brokers, records, counts)
        assert {r.table: r.writer["skipped"] + r.writer["records"] for r in receipts} == counts
    finally:
        brokers.heal([topic for topic in counts if _exists(brokers, topic)])


def test_the_coordinator_of_an_open_transaction_dies_and_another_node_takes_over(
    brokers: BrokerCluster, kept: Kept
) -> None:
    """The node that coordinates the stream's own transaction goes down while it is open, and stays
    down until every record was read back."""
    prefix = "moved."
    records, counts = _expected(kept, prefix)
    was: Dict[str, int] = {}

    def fault() -> None:
        node = brokers.coordinator(fuse.transactional_id, asking=1)
        assert node is not None, "the brokers know the open transaction's id"
        was[fuse.transactional_id] = node
        brokers.kill(node)

    fuse = _fuse(counts, fault)
    try:
        stopped, receipts = _deliver_until_done(
            kept, _target(brokers.bootstrap, _options(prefix), fuse)
        )
        assert len(stopped) <= 1, _said(stopped)
        assert all(error.code.code.startswith("FLX-35") for error in stopped), _said(stopped)
        # The stream has finished with the node still down, so another one settled its transaction.
        ((moved, dead),) = was.items()
        alive = next(number for number in brokers.names if number != dead)
        now = brokers.coordinator(moved, asking=alive)
        assert now is not None and now != dead
        _every_record_once(brokers, records, counts)
        assert {r.table: r.writer["skipped"] + r.writer["records"] for r in receipts} == counts
    finally:
        brokers.heal([topic for topic in counts if _exists(brokers, topic)])


@pytest.fixture(scope="module")
def forgetful() -> Iterator[Any]:
    """A broker that forgets a transactional id idle for four seconds, a week by default
    (``transactional.id.expiration.ms``). It keeps the id while its transaction is open, so only
    the first call of the next transaction can meet it."""
    with one_broker(
        KAFKA_TRANSACTIONAL_ID_EXPIRATION_MS="4000",
        KAFKA_TRANSACTION_REMOVE_EXPIRED_TRANSACTION_CLEANUP_INTERVAL_MS="1000",
    ) as cluster:
        yield cluster


def _until_forgotten(cluster: Any, transactional_id: str) -> None:
    wait_for(
        "the brokers to forget the id",
        lambda: transactional_id not in coordinators(cluster.container, cluster.internal),
        60,
    )


def _says_why_and_what_is_left(text: str) -> None:
    # INVALID_PRODUCER_ID_MAPPING, in the client's words.
    assert "not currently assigned to its transactional id" in text, text
    assert "had already failed" in text, text
    assert "the transaction was aborted" in text, text
    assert "a new delivery resumes after the last commit" in text, text


def test_a_producer_whose_id_the_brokers_forgot_aborts_and_a_new_run_sends_the_rest_once(
    forgetful: Any, kept: Kept
) -> None:
    """The client meets it while the sink still queues records."""
    prefix = "idle."
    records, counts = _expected(kept, prefix)
    fuse = _fuse(counts, lambda: _until_forgotten(forgetful, fuse.transactional_id))
    fuse.between = True
    options = _options(prefix, **{"replication-factor": "1", "commit-every": "0.5"})
    stopped, receipts = _deliver_until_done(kept, _target(forgetful.bootstrap, options, fuse))
    assert fuse.fired and len(stopped) == 1, _said(stopped)
    assert stopped[0].code.code == "FLX-3505"
    _says_why_and_what_is_left(str(stopped[0]))
    found = read_back(Cluster(forgetful.bootstrap, ""), counts)
    for topic, expected in records.items():
        _check_topic(found[topic], expected)
    assert {r.table: r.writer["skipped"] + r.writer["records"] for r in receipts} == counts


def test_a_short_transaction_that_meets_a_forgotten_id_says_the_same_and_leaves_nothing(
    forgetful: Any,
) -> None:
    """All its records are queued before the brokers answer, as in a tick of a clone, whose commit
    this is: the client drops them, and the flush reports it."""
    cluster = Cluster(forgetful.bootstrap, "")
    broker, topic, transactional_id = _txn_pair(cluster)
    txn = broker.transactional_producer(transactional_id, transactional_id)
    try:
        _send(txn, topic, 5)
        txn.commit_records()
        _until_forgotten(forgetful, transactional_id)
        with pytest.raises(FluxError) as caught:
            _send(txn, topic, 20)
            txn.commit_records()
        _says_why_and_what_is_left(str(caught.value))
    finally:
        txn.close()
    assert len(read_back(cluster, {topic: 5})[topic]) == 5, "only the first transaction's records"


def _exists(brokers: BrokerCluster, topic: str) -> bool:
    try:
        return bool(brokers.metadata(topic).partitions)
    except Exception:  # noqa: BLE001 - a cluster that is down answers nothing
        return False


# -- (1b) the brokers refuse one record ---------------------------------------------------


def test_a_record_refused_after_others_were_taken_leaves_none_and_the_retry_sends_each_once(
    brokers: BrokerCluster, kept: Kept, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A third of the way in, one record goes to a topic that does not exist, after the brokers
    took the records before it in its transaction. The brokers refuse it, the transaction is
    aborted, and the next delivery sends every record once: what a read_committed reader sees
    is each record once, and it is what the receipts count."""
    # How long a record waits for its topic to appear before it is refused (30 s by default).
    monkeypatch.setattr(
        broker_module,
        "UNPACED_PRODUCER",
        {**broker_module.UNPACED_PRODUCER, "topic.metadata.propagation.max.ms": 1000},
    )
    prefix = "refused."
    records, counts = _expected(kept, prefix)
    fuse = _Fuse(sum(counts.values()) // 3, lambda: None, 0.0, redirect=f"{prefix}no-such-topic")
    with pytest.raises(FluxError) as caught:
        deliver_run(
            kept.layout, kept.bundle, target=_target(brokers.bootstrap, _options(prefix), fuse)
        )
    assert fuse.fired and caught.value.code.code.startswith("FLX-35"), str(caught.value)
    receipts = deliver_run(
        kept.layout, kept.bundle, target=_target(brokers.bootstrap, _options(prefix))
    )
    _every_record_once(brokers, records, counts)
    assert {r.table: r.writer["skipped"] + r.writer["records"] for r in receipts} == counts


# -- (2) the network breaks ---------------------------------------------------------------


def _for_a_while(
    brokers: BrokerCluster, seconds: float, apply: Callable[[str], str]
) -> Callable[[], None]:
    """A fault that sets *apply* on every proxy, and takes it off again after *seconds*.

    *apply* sets the fault on the named proxy and returns what removes it (a toxic's name, or
    ``""`` for a proxy it switched off).
    """
    assert brokers.toxiproxy is not None
    proxy = brokers.toxiproxy

    def fire() -> None:
        names = {
            brokers.proxy_of(number): apply(brokers.proxy_of(number)) for number in brokers.names
        }

        def lift() -> None:
            for name, toxic in names.items():
                if toxic:
                    proxy.untoxic(name, toxic)
                else:
                    proxy.enable(name, True)

        timer = threading.Timer(seconds, lift)
        timer.daemon = True
        timer.start()

    return fire


def _faults(brokers: BrokerCluster) -> Mapping[str, Callable[[], None]]:
    assert brokers.toxiproxy is not None
    proxy = brokers.toxiproxy

    def toxic(kind: str, **attributes: Any) -> Callable[[str], str]:
        def apply(name: str) -> str:
            proxy.toxic(name, kind, attributes=attributes)
            return f"{kind}-downstream"

        return apply

    def down(name: str) -> str:
        proxy.enable(name, False)
        return ""

    return {
        "latency": _for_a_while(brokers, 20, toxic("latency", latency=300, jitter=100)),
        "reset": _for_a_while(brokers, 6, toxic("reset_peer", timeout=0)),
        "unreachable": _for_a_while(brokers, 12, down),
        "held-open": _for_a_while(brokers, 35, toxic("timeout", timeout=0)),
    }


@pytest.mark.parametrize("fault", ["latency", "reset", "unreachable", "held-open"])
def test_a_broken_network_in_the_middle_of_a_stream_leaves_each_record_once(
    brokers: BrokerCluster, kept: Kept, fault: str
) -> None:
    prefix = f"net-{fault}."
    records, counts = _expected(kept, prefix)
    target = _target(brokers.bootstrap, _options(prefix), _fuse(counts, _faults(brokers)[fault]))
    stopped, receipts = _deliver_until_done(kept, target)
    assert len(stopped) <= (0 if fault == "latency" else 1), _said(stopped)
    assert all(error.code.code.startswith("FLX-35") for error in stopped), _said(stopped)
    _every_record_once(brokers, records, counts)
    assert {r.table: r.writer["skipped"] + r.writer["records"] for r in receipts} == counts


# -- (3) TLS and SCRAM -----------------------------------------------------------------------


def _read_all(conf: Mapping[str, Any], counts: Mapping[str, int]) -> Dict[str, List[Message]]:
    """Every record of *counts*' topics for a read-committed consumer built from *conf*."""
    consumer = Consumer(
        {
            **conf,
            "group.id": f"flux-sink-reader-{uuid.uuid4().hex}",
            "auto.offset.reset": "earliest",
            "isolation.level": "read_committed",
            "enable.auto.commit": False,
        }
    )
    found: Dict[str, List[Message]] = {topic: [] for topic in counts}
    try:
        consumer.subscribe(list(counts))
        deadline = time.monotonic() + 90
        settled: Optional[float] = None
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
                settled = None
            elif message is not None and message.error().code() != KafkaError.UNKNOWN_TOPIC_OR_PART:
                raise AssertionError(str(message.error()))
            if all(len(found[topic]) >= count for topic, count in counts.items()):
                settled = settled if settled is not None else time.monotonic()
                if time.monotonic() - settled >= 4:
                    break
    finally:
        consumer.close()
    return found


def delivered_whole(
    kept: Kept, bootstrap: str, read_conf: Mapping[str, Any], prefix: str, **more: str
) -> None:
    """Deliver the sample run to *bootstrap* with the sink's options, then read every topic back
    with *read_conf* and check each record against what the run holds."""
    records, counts = _expected(kept, prefix)
    options = _options(prefix, **{"replication-factor": "1"}, **more)
    receipts = deliver_run(kept.layout, kept.bundle, target=_target(bootstrap, options))
    assert {r.table: r.writer["records"] for r in receipts} == counts
    found = _read_all(read_conf, counts)
    for topic, expected in records.items():
        _check_topic(found[topic], expected)


@pytest.fixture(scope="module")
def secure(tmp_path_factory: pytest.TempPathFactory) -> Iterator[SecureBroker]:
    if not docker_works():
        pytest.skip("needs Docker to start a Kafka broker")
    with SecureBroker(tmp_path_factory.mktemp("kafka-tls")) as running:
        yield running


def test_a_delivery_over_tls_with_scram_reads_back_whole(
    secure: SecureBroker, kept: Kept, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLUX_TEST_KAFKA_USER", secure.user)
    monkeypatch.setenv("FLUX_TEST_KAFKA_PASSWORD", secure.password)
    delivered_whole(
        kept,
        secure.bootstrap,
        secure.client_conf(),
        "tls.",
        **secure.sink_options("FLUX_TEST_KAFKA_USER", "FLUX_TEST_KAFKA_PASSWORD"),
    )


def test_a_wrong_password_stops_the_run_before_any_topic_exists_and_is_not_repeated(
    secure: SecureBroker, kept: Kept, monkeypatch: pytest.MonkeyPatch
) -> None:
    wrong = f"wrong-{uuid.uuid4().hex}"
    monkeypatch.setenv("FLUX_TEST_KAFKA_USER", secure.user)
    monkeypatch.setenv("FLUX_TEST_KAFKA_PASSWORD", wrong)
    prefix = "badpass."
    options = _options(
        prefix,
        **{"replication-factor": "1", "timeout": "20"},
        **secure.sink_options("FLUX_TEST_KAFKA_USER", "FLUX_TEST_KAFKA_PASSWORD"),
    )
    with pytest.raises(FluxError) as caught:
        deliver_run(kept.layout, kept.bundle, target=_target(secure.bootstrap, options))
    assert caught.value.code.code.startswith("FLX-35")
    assert wrong not in str(caught.value) and secure.password not in str(caught.value)
    names = AdminClient(secure.client_conf()).list_topics(timeout=20).topics
    assert not [name for name in names if name.startswith(prefix)]


def test_a_plain_client_of_a_tls_listener_is_refused_and_says_so(
    secure: SecureBroker, kept: Kept
) -> None:
    options = _options("plain.", **{"replication-factor": "1", "timeout": "15"})
    with pytest.raises(FluxError) as caught:
        deliver_run(kept.layout, kept.bundle, target=_target(secure.bootstrap, options))
    assert caught.value.code.code.startswith("FLX-35")
    names = AdminClient(secure.client_conf()).list_topics(timeout=20).topics
    assert not [name for name in names if name.startswith("plain.")]
