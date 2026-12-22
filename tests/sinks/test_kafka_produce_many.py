# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Queueing a chunk of records with one call, and the client's positional ``produce`` (ADR 0038).

The sink hands its transactional producer a chunk of records at a time (``produce_many``), which
queues each one by calling the client's ``produce`` with positional arguments, in the order the
client's C interface parses them: topic, value, key, partition, callback, on_delivery, timestamp,
headers. The tests pin that order on librdkafka's in-process mock cluster, so a client that moves a
slot fails here and not on a stream; and they hold a chunk to what the same records give one at a
time: the same records on the topic, the same drain of delivery reports, the same stop on a failure
or a full queue, and the same counters.
"""

from __future__ import annotations

import uuid
from typing import Any, Callable, List, Optional, Tuple, cast

import pytest

pytest.importorskip("confluent_kafka")

from confluent_kafka import KafkaError, KafkaException, Producer  # noqa: E402

import flux_engine.sinks._kafka_broker as broker_module  # noqa: E402
from flux_engine.core.errors import FluxError  # noqa: E402
from flux_engine.sinks._kafka_broker import (  # noqa: E402
    POLL_EVERY,
    _ConfluentTxn,
)

from .test_kafka_delivery_reports import _producer  # noqa: E402
from .test_kafka_mock_cluster import _read_committed, bootstrap  # noqa: E402
from .test_kafka_txn_errors import _txn as _error_txn  # noqa: E402

pytestmark = pytest.mark.unit

__all__ = ["bootstrap"]  # the mock cluster tests' fixture, used here too

Header = Tuple[str, bytes]


# -- the client's positional order, on the mock cluster -----------------------------------------


def _plain_producer(bootstrap: str, topic: str) -> Producer:
    from confluent_kafka.admin import AdminClient

    AdminClient(
        {
            "bootstrap.servers": bootstrap,
            "allow.auto.create.topics": True,
            "enable.metrics.push": False,
        }
    ).list_topics(topic=topic, timeout=10)
    return Producer({"bootstrap.servers": bootstrap, "enable.metrics.push": False})


def test_the_clients_positional_order_is_topic_value_key_partition_callback_on_delivery_timestamp_headers(
    bootstrap: str,
) -> None:
    """Every slot gets a value of its own, so a client that swaps two of them fails here.

    The fifth slot is the delivery callback and the sixth only its alias: the client takes the
    alias when the fifth is *absent*, and a ``None`` passed there counts as present, so a callback
    in the sixth slot behind a ``None`` in the fifth is never called. The sink puts its callback in
    the fifth.
    """
    topic = f"slots-{uuid.uuid4().hex[:8]}"
    producer = _plain_producer(bootstrap, topic)
    reports: List[Tuple[Any, Any, Any]] = []

    def report(error: Any, message: Any) -> None:
        reports.append((error, message.key(), message.partition()))

    headers: Any = [("first", b"1"), ("second", b"\x00\xff"), ("third", b"")]
    producer.produce(topic, b"the-value", b"the-key", 2, report, None, 1_700_000_123_456, headers)
    producer.produce(topic, None, b"a-tombstone", 3, None, report, 1_700_000_123_457, [])
    producer.flush(20)
    assert reports == [(None, b"the-key", 2)]
    rows = sorted(_read_committed(bootstrap, topic, 2))
    assert rows == [
        (2, b"the-key", b"the-value", 1_700_000_123_456, tuple(headers)),
        (3, b"a-tombstone", None, 1_700_000_123_457, ()),
    ]


def test_the_positional_call_lands_where_the_keyword_call_does(bootstrap: str) -> None:
    topic = f"same-{uuid.uuid4().hex[:8]}"
    producer = _plain_producer(bootstrap, topic)
    headers: Any = [("flux.row", b"7"), ("flux.expose", b"x")]
    producer.produce(
        topic,
        key=b"k1",
        value=b"v1",
        partition=1,
        timestamp=1_700_000_000_001,
        headers=headers,
        on_delivery=None,
    )
    producer.produce(topic, b"v2", b"k2", 1, None, None, 1_700_000_000_002, headers)
    producer.flush(20)
    rows = sorted(_read_committed(bootstrap, topic, 2), key=lambda row: row[3])
    assert [row[1:4] for row in rows] == [
        (b"k1", b"v1", 1_700_000_000_001),
        (b"k2", b"v2", 1_700_000_000_002),
    ]
    assert rows[0][0] == rows[1][0] == 1 and rows[0][4] == rows[1][4] == tuple(headers)


# -- a chunk is what the same records give one at a time ----------------------------------------


def _records(count: int) -> Tuple[List[bytes], List[Optional[bytes]], List[int], List[Any]]:
    keys = [b"key-%d" % (index % 37) for index in range(count)]
    values: List[Optional[bytes]] = [
        None if index % 97 == 0 else b'{"row":%d}' % index for index in range(count)
    ]
    stamps = [1_700_000_000_000 + index * 1000 for index in range(count)]
    headers = [(("flux.synthetic", b"true"), ("flux.row", b"%d" % index)) for index in range(count)]
    return keys, values, stamps, headers


def _delivered(bootstrap: str, *, many: bool, count: int = 2600) -> List[Any]:
    topic = f"{'many' if many else 'each'}-{uuid.uuid4().hex[:8]}"
    producer = _producer(bootstrap, topic)
    keys, values, stamps, headers = _records(count)
    try:
        producer.begin()
        if many:
            for start in range(0, count, 700):
                stop = start + 700
                producer.produce_many(
                    topic,
                    keys[start:stop],
                    values[start:stop],
                    stamps[start:stop],
                    headers[start:stop],
                )
        else:
            for record in zip(keys, values, stamps, headers, strict=True):
                producer.produce(topic, *record)
        producer.commit(topic=topic, records=count, metadata="done")
    finally:
        producer.close()
    return sorted(_read_committed(bootstrap, topic, count), key=lambda row: row[3])


def test_a_chunk_leaves_the_same_records_on_the_topic_as_the_same_records_one_at_a_time(
    bootstrap: str,
) -> None:
    one_by_one = _delivered(bootstrap, many=False)
    chunked = _delivered(bootstrap, many=True)
    assert len(chunked) == 2600 and chunked == one_by_one
    assert sum(1 for row in chunked if row[2] is None) == len(range(0, 2600, 97))


# -- the same, against a client that fails on cue -----------------------------------------------


class _Client:
    """A producer with the real ``produce`` signature that does what a test scripts for it."""

    def __init__(self) -> None:
        self.sent: List[Tuple[Any, ...]] = []
        self.polls: List[Tuple[float, int]] = []
        self.flushed = 0
        self.full_before: List[int] = []  # records (by index) that find the queue full, once
        self.raise_at: dict[int, BaseException] = {}
        self.fail_report_at_poll: Optional[Tuple[int, Any]] = None
        self.callback: Optional[Callable[[Any, Any], None]] = None
        self.alias_used = False
        self.in_flight = 0
        self.peak = 0
        self.committed = False

    def produce(
        self,
        topic: str,
        value: Optional[bytes] = None,
        key: Optional[bytes] = None,
        partition: int = -1,
        callback: Any = None,
        on_delivery: Any = None,
        timestamp: int = 0,
        headers: Any = None,
    ) -> None:
        index = len(self.sent)
        self.alias_used = self.alias_used or on_delivery is not None
        on_delivery = callback if callback is not None else on_delivery
        if index in self.full_before:
            self.full_before.remove(index)
            raise BufferError("full")
        if index in self.raise_at:
            raise self.raise_at.pop(index)
        self.callback = on_delivery
        self.sent.append((topic, value, key, partition, timestamp, headers))
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)

    def poll(self, timeout: float) -> int:
        self.polls.append((timeout, len(self.sent)))
        self.in_flight = 0
        scripted = self.fail_report_at_poll
        if scripted is not None and len(self.polls) == scripted[0]:
            assert self.callback is not None
            self.callback(scripted[1], None)
        return 0

    def flush(self, timeout: float) -> int:
        self.flushed += 1
        self.in_flight = 0
        return 0

    def commit_transaction(self, timeout: float) -> None:
        self.committed = True

    def send_offsets_to_transaction(self, *_args: Any) -> None:
        pass

    def abort_transaction(self, timeout: float) -> None:
        pass


class _Group:
    def consumer_group_metadata(self) -> object:
        return object()

    def close(self) -> None:
        pass


def _txn(client: _Client) -> _ConfluentTxn:
    return _error_txn(cast(Any, client))


def _feed(txn: _ConfluentTxn, count: int, *, many: bool, chunk: int = 700) -> None:
    keys, values, stamps, headers = _records(count)
    if many:
        for start in range(0, count, chunk):
            stop = start + chunk
            txn.produce_many(
                "t", keys[start:stop], values[start:stop], stamps[start:stop], headers[start:stop]
            )
    else:
        for record in zip(keys, values, stamps, headers, strict=True):
            txn.produce("t", *record)


def _delivery_error() -> Any:
    return KafkaError(KafkaError._MSG_TIMED_OUT, "injected for the test")


@pytest.mark.parametrize("many", [False, True], ids=["one at a time", "chunked"])
def test_every_slot_of_the_client_call_is_filled_from_the_record(many: bool) -> None:
    client = _Client()
    txn = _txn(client)
    if many:
        txn.produce_many("topic", [b"k"], [b"v"], [123], [(("h", b"1"),)])
    else:
        txn.produce("topic", b"k", b"v", 123, (("h", b"1"),))
    assert client.sent == [("topic", b"v", b"k", -1, 123, [("h", b"1")])]
    assert client.callback == txn._on_delivery and client.alias_used is False


def test_a_chunk_polls_where_the_same_records_one_at_a_time_would_and_holds_no_more_in_flight() -> (
    None
):
    one, many = _Client(), _Client()
    first, second = _txn(one), _txn(many)
    _feed(first, 4350, many=False)
    _feed(second, 4350, many=True)
    assert [at for _, at in many.polls] == [at for _, at in one.polls] == [1000, 2000, 3000, 4000]
    assert many.peak == one.peak == POLL_EVERY
    assert first._queued == second._queued == 4350
    assert many.sent == one.sent
    second.commit(topic="t", records=4350, metadata="m")
    assert many.flushed == 1 and many.in_flight == 0 and many.committed


@pytest.mark.parametrize("many", [False, True], ids=["one at a time", "chunked"])
def test_a_delivery_that_fails_mid_chunk_stops_the_stream_and_the_commit(many: bool) -> None:
    client = _Client()
    client.fail_report_at_poll = (1, _delivery_error())  # reported when the first 1000 are polled
    txn = _txn(client)
    with pytest.raises(FluxError, match="a record was not acknowledged"):
        _feed(txn, 2600, many=many)
    # The report reached the producer at the 1000th record's poll; the 1001st is never queued.
    assert len(client.sent) == 1000 and txn._queued == 1000
    with pytest.raises(FluxError, match="a record was not acknowledged"):
        txn.commit(topic="t", records=1000, metadata="m")
    assert not client.committed


def test_a_chunk_and_the_same_records_one_at_a_time_fail_with_the_same_error_and_counters() -> None:
    seen = []
    for many in (False, True):
        client = _Client()
        client.fail_report_at_poll = (2, _delivery_error())
        txn = _txn(client)
        with pytest.raises(FluxError) as caught:
            _feed(txn, 3100, many=many, chunk=450)
        seen.append((str(caught.value), len(client.sent), txn._queued, len(client.polls)))
    assert seen[0] == seen[1] and seen[0][1] == 2000


@pytest.mark.parametrize("many", [False, True], ids=["one at a time", "chunked"])
def test_a_full_queue_in_the_middle_of_a_chunk_waits_and_queues_the_record_once(many: bool) -> None:
    client = _Client()
    client.full_before = [3, 3, 7]  # the record at index 3 finds the queue full twice, 7 once
    txn = _txn(client)
    _feed(txn, 10, many=many)
    keys, _, _, _ = _records(10)
    assert [sent[2] for sent in client.sent] == keys
    assert [timeout for timeout, _ in client.polls] == [broker_module.FULL_QUEUE_WAIT] * 3
    assert txn._queued == 10


@pytest.mark.parametrize("many", [False, True], ids=["one at a time", "chunked"])
def test_a_queue_that_stays_full_is_a_failure_of_that_record_and_nothing_after_it_is_queued(
    many: bool,
) -> None:
    client = _Client()
    client.full_before = [4] * 100_000
    txn = _txn(client)
    txn._timeout = 0.05
    with pytest.raises(FluxError, match="could not queue a record"):
        _feed(txn, 10, many=many)
    assert len(client.sent) == 4 and txn._queued == 4


@pytest.mark.parametrize("many", [False, True], ids=["one at a time", "chunked"])
def test_any_other_error_from_the_client_stops_at_that_record_with_its_class(many: bool) -> None:
    client = _Client()
    client.raise_at = {
        5: KafkaException(KafkaError(KafkaError._FATAL, "injected", fatal=True)),
    }
    txn = _txn(client)
    with pytest.raises(FluxError, match="could not queue a record"):
        _feed(txn, 20, many=many)
    assert len(client.sent) == 5 and txn._queued == 5
    with pytest.raises(FluxError, match="cannot be used again"):
        txn.produce("t", b"k", b"v", 0, ())
    with pytest.raises(FluxError, match="cannot be used again"):
        txn.produce_many("t", [b"k"], [b"v"], [0], [()])


def test_records_and_their_fields_must_line_up() -> None:
    txn = _txn(_Client())
    with pytest.raises(ValueError):
        txn.produce_many("t", [b"a", b"b"], [b"v"], [1, 2], [(), ()])


def test_a_chunk_of_nothing_queues_nothing() -> None:
    client = _Client()
    txn = _txn(client)
    txn.produce_many("t", [], [], [], [])
    assert client.sent == [] and txn._queued == 0 and client.polls == []
