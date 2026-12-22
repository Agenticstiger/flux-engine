# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""What a transactional producer of the Kafka sink hears back from the brokers (ADR 0038).

librdkafka reports each delivery to a callback. The sink needs only the failures: an acknowledged
record needs no word back, since a commit flushes until every record is acknowledged or has
failed. So its producers ask for reports of failed deliveries only (librdkafka's
``delivery.report.only.error``), which spares a Python call and a message object for every record.

The tests run the real adapter on librdkafka's in-process mock cluster: no Docker, no broker
process.
"""

from __future__ import annotations

import uuid
from typing import Any, Iterator, List

import pytest

pytest.importorskip("confluent_kafka")

from confluent_kafka import Producer  # noqa: E402
from confluent_kafka.admin import AdminClient  # noqa: E402

import flux_engine.sinks._kafka_broker as broker_module  # noqa: E402
from flux_engine.core.errors import FluxError  # noqa: E402
from flux_engine.sinks._kafka_broker import ConfluentBroker, Credentials  # noqa: E402
from flux_engine.sinks.kafka import KafkaSettings  # noqa: E402
from flux_engine.stages.deliver import deliver_run  # noqa: E402

from ._kafka_fakes import FakeBroker  # noqa: E402
from .test_kafka_mock_cluster import (  # noqa: E402
    PARTITIONS,
    _read_committed,
    _target,
    bootstrap,
    kept,
)
from .test_kafka_sink import TOPICS, Kept, deliver  # noqa: E402

pytestmark = pytest.mark.unit

__all__ = ["bootstrap", "kept"]  # the mock cluster tests' fixtures, used here too

HEADERS = (("flux.synthetic", b"true"), ("flux.row", b"0"))


@pytest.fixture(scope="module")
def slow_bootstrap() -> Iterator[str]:
    """A cluster that answers every request a quarter of a second late."""
    holder = Producer(
        {"test.mock.num.brokers": 1, "test.mock.broker.rtt": 250, "enable.metrics.push": False}
    )
    brokers = holder.list_topics(timeout=10).brokers.values()
    yield ",".join(f"{broker.host}:{broker.port}" for broker in brokers)
    del holder


def _producer(bootstrap: str, topic: str, *, paced: bool = False) -> Any:
    AdminClient(
        {
            "bootstrap.servers": bootstrap,
            "allow.auto.create.topics": True,
            "enable.metrics.push": False,
        }
    ).list_topics(topic=topic, timeout=10)
    settings = KafkaSettings.parse(bootstrap, {"audience": "internal", "timeout": "20"})
    adapter = ConfluentBroker(settings.client(), lambda: Credentials(), lambda: [])
    name = f"reports-{uuid.uuid4().hex[:8]}"
    return adapter.transactional_producer(name, name, compression="lz4", paced=paced)


@pytest.mark.parametrize("paced", [False, True], ids=["unpaced", "paced"])
def test_an_acknowledged_record_calls_back_nothing(
    bootstrap: str, monkeypatch: pytest.MonkeyPatch, paced: bool
) -> None:
    reports: List[Any] = []
    monkeypatch.setattr(
        broker_module._ConfluentTxn,
        "_delivered",
        lambda self, error, message: reports.append(error),
    )
    topic = f"acked-{uuid.uuid4().hex[:8]}"
    producer = _producer(bootstrap, topic, paced=paced)
    try:
        producer.begin()
        for row in range(50):
            producer.produce(topic, b"key-%d" % row, b"{}", 1_790_000_000_000 + row, HEADERS)
        producer.commit(topic=topic, records=50, metadata="done")
    finally:
        producer.close()
    assert reports == []


def test_a_record_the_brokers_never_acknowledge_still_stops_the_commit(
    slow_bootstrap: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A record waits longer for the late cluster than it may: it fails, and that is reported.
    monkeypatch.setattr(
        broker_module,
        "UNPACED_PRODUCER",
        {**broker_module.UNPACED_PRODUCER, "message.timeout.ms": 50},
    )
    topic = f"lost-{uuid.uuid4().hex[:8]}"
    producer = _producer(slow_bootstrap, topic)
    try:
        producer.begin()
        for row in range(3):
            producer.produce(topic, b"key-%d" % row, b"{}", 1_790_000_000_000 + row, HEADERS)
        with pytest.raises(FluxError, match="a record was not acknowledged"):
            producer.commit(topic=topic, records=3, metadata="done")
    finally:
        producer.close()


def test_a_run_whose_taken_records_report_nothing_has_receipts_that_count_what_reads_back(
    kept: Kept, bootstrap: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The receipts and the progress come from what the sink queued and committed, never from a
    report of a record taken: with no such report at all, each receipt still counts every record
    a read_committed reader finds, and they are the records the in-memory broker holds."""
    reports: List[Any] = []
    monkeypatch.setattr(
        broker_module._ConfluentTxn,
        "_delivered",
        lambda self, error, message: reports.append(error),
    )
    receipts = deliver_run(kept.layout, kept.bundle, target=_target(bootstrap))
    reference = FakeBroker(partitions=PARTITIONS)
    deliver(kept, reference)
    assert reports == []
    assert {receipt.table for receipt in receipts} == set(TOPICS)
    for receipt in receipts:
        wanted = reference.read(receipt.table or "")
        got = _read_committed(bootstrap, receipt.table or "", len(wanted))
        assert receipt.writer["records"] == len(got) == len(wanted), receipt.table


def test_a_record_refused_after_others_were_taken_stops_the_commit(
    bootstrap: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The records before it were taken and said nothing; the refused one is reported, and the
    transaction does not commit. (The mock cluster shows aborted records to read_committed
    readers, so what a reader sees after the abort needs real brokers.)"""
    # How long a record waits for its topic to appear before it is refused (30 s by default).
    monkeypatch.setattr(
        broker_module,
        "UNPACED_PRODUCER",
        {**broker_module.UNPACED_PRODUCER, "topic.metadata.propagation.max.ms": 200},
    )
    topic = f"taken-{uuid.uuid4().hex[:8]}"
    producer = _producer(bootstrap, topic)
    try:
        producer.begin()
        for row in range(20):
            producer.produce(topic, b"key-%d" % row, b"{}", 1_790_000_000_000 + row, HEADERS)
        producer.produce(f"missing-{topic}", b"key-20", b"{}", 1_790_000_000_020, HEADERS)
        with pytest.raises(FluxError) as caught:
            producer.commit(topic=topic, records=21, metadata="done")
        assert caught.value.code.code.startswith("FLX-35"), str(caught.value)
        assert "Unknown topic" in str(caught.value)
        producer.abort()
    finally:
        producer.close()
