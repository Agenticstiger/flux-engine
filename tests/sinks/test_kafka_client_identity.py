# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""What a Kafka client says about itself, and how the sink waits for a group coordinator.

A client is named for the run and slice it works for, so a broker's logs and quotas tell one
delivery from another. Its statistics are read through a callback that keeps numbers only. And the
read of a stream's progress waits out the errors a cluster that has just started answers with,
because its group coordinator does not exist until the first group asks for it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import pytest

confluent_kafka = pytest.importorskip("confluent_kafka")

from confluent_kafka import KafkaError, KafkaException, TopicPartition  # noqa: E402

from flux_engine.core.errors import FluxError  # noqa: E402
from flux_engine.sinks import _kafka_broker  # noqa: E402
from flux_engine.sinks._kafka_broker import (  # noqa: E402
    ClientSettings,
    ConfluentBroker,
    Credentials,
)


def _broker(**settings: Any) -> ConfluentBroker:
    client = ClientSettings(bootstrap="127.0.0.1:1", **settings)
    return ConfluentBroker(client, lambda: Credentials(), lambda: [])


# -- the wait for a group coordinator ----------------------------------------------------------


class _Consumer:
    """A consumer whose ``committed`` answers what a test queues for it, in order."""

    instances: List["_Consumer"] = []
    script: List[Any] = []
    #: What every call after the script answers; a success when it is ``None``.
    after: Any = None
    #: A test's clock: when set, the time of every call is kept.
    clock: Any = None

    def __init__(self, conf: Dict[str, Any]) -> None:
        self.conf = conf
        self.calls = 0
        self.times: List[float] = []
        self.closed = False
        _Consumer.instances.append(self)

    def committed(self, partitions: List[TopicPartition], timeout: float = -1) -> List[Any]:
        self.calls += 1
        if _Consumer.clock is not None:
            self.times.append(_Consumer.clock.now)
        answer = _Consumer.script.pop(0) if _Consumer.script else _Consumer.after
        if answer is None:
            answer = _partition(7, "a:b")
        if isinstance(answer, BaseException):
            raise answer
        return [answer]

    def close(self) -> None:
        self.closed = True


@dataclass
class _Found:
    """What one partition of ``committed`` carries: the client's own type has read-only fields."""

    offset: int
    metadata: Optional[str]
    error: Optional[KafkaError] = None
    topic: str = "sim.progress"
    partition: int = 0


def _partition(offset: int, metadata: Optional[str], error: Optional[KafkaError] = None) -> Any:
    return _Found(offset, metadata, error)


def _coordinator_error(code: int) -> KafkaException:
    # What the client raises for a failed offset fetch: a plain code, with no retriable flag.
    return KafkaException(KafkaError(code, "Failed to get committed offsets: Broker error"))


@pytest.fixture
def consumers(monkeypatch: pytest.MonkeyPatch) -> Any:
    _Consumer.instances, _Consumer.script, _Consumer.after = [], [], None
    _Consumer.clock = None
    monkeypatch.setattr(confluent_kafka, "Consumer", _Consumer)
    monkeypatch.setattr(_kafka_broker, "_METADATA_WAIT", 0.0)
    return _Consumer


COORDINATOR_CODES = [
    KafkaError.COORDINATOR_LOAD_IN_PROGRESS,
    KafkaError.COORDINATOR_NOT_AVAILABLE,
    KafkaError.NOT_COORDINATOR,
]


def test_the_plain_code_of_a_coordinator_error_carries_no_retriable_flag() -> None:
    """The reason the wait matches the three codes and does not ask the flag."""
    for code in COORDINATOR_CODES:
        assert _coordinator_error(code).args[0].retriable() is False


@pytest.mark.parametrize("code", COORDINATOR_CODES)
def test_the_progress_read_waits_out_a_coordinator_that_is_not_there_yet(
    consumers: Any, code: int
) -> None:
    consumers.script = [_coordinator_error(code), _coordinator_error(code)]
    assert _broker(timeout=5.0).progress("g", "sim.progress") == "a:b"
    assert consumers.instances[0].calls == 3
    assert consumers.instances[0].closed


@pytest.mark.parametrize("code", COORDINATOR_CODES)
def test_the_progress_read_waits_out_a_coordinator_error_the_partition_carries(
    consumers: Any, code: int
) -> None:
    consumers.script = [_partition(-1001, None, KafkaError(code, "coordinator"))]
    assert _broker(timeout=5.0).progress("g", "sim.progress") == "a:b"
    assert consumers.instances[0].calls == 2


class _Clock:
    """The time the wait reads and sleeps on, so a test sees the time of every call."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def test_the_progress_read_gives_up_at_the_timeout_and_says_what_the_brokers_said(
    consumers: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _Clock()
    monkeypatch.setattr(_kafka_broker, "time", clock)
    monkeypatch.setattr(_kafka_broker, "_METADATA_WAIT", 0.2)
    consumers.clock = clock
    consumers.after = _coordinator_error(KafkaError.NOT_COORDINATOR)
    with pytest.raises(FluxError) as caught:
        _broker(timeout=1.0).progress("g", "sim.progress")
    assert caught.value.code.code == "FLX-3505"
    assert "could not read the stream's progress" in str(caught.value)
    # What the brokers said last, not a timeout of a call made when the time was already up.
    assert "NOT_COORDINATOR" in str(caught.value)
    assert "Failed to get committed offsets" in str(caught.value)
    assert consumers.instances[0].times == pytest.approx([0.0, 0.2, 0.4, 0.6, 0.8])
    assert consumers.instances[0].closed


def test_a_partition_that_still_carries_a_coordinator_error_at_the_timeout_is_refused(
    consumers: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _Clock()
    monkeypatch.setattr(_kafka_broker, "time", clock)
    monkeypatch.setattr(_kafka_broker, "_METADATA_WAIT", 0.5)
    consumers.clock = clock
    consumers.after = _partition(
        -1001, None, KafkaError(KafkaError.COORDINATOR_NOT_AVAILABLE, "coordinator")
    )
    with pytest.raises(FluxError) as caught:
        _broker(timeout=1.0).progress("g", "sim.progress")
    assert "COORDINATOR_NOT_AVAILABLE" in str(caught.value)
    assert consumers.instances[0].times == pytest.approx([0.0, 0.5])


def test_the_progress_read_does_not_wait_for_an_error_that_will_not_clear(
    consumers: Any,
) -> None:
    refused = KafkaException(KafkaError(KafkaError.GROUP_AUTHORIZATION_FAILED, "not allowed"))
    consumers.script = [refused, _partition(7, "a:b")]
    with pytest.raises(FluxError) as caught:
        _broker(timeout=5.0).progress("g", "sim.progress")
    assert caught.value.code.code == "FLX-3505"
    assert consumers.instances[0].calls == 1


def test_a_group_with_no_committed_offset_reads_as_no_progress_after_the_wait(
    consumers: Any,
) -> None:
    consumers.script = [
        _coordinator_error(KafkaError.COORDINATOR_NOT_AVAILABLE),
        _partition(-1001, None),
    ]
    assert _broker(timeout=5.0).progress("g", "sim.progress") is None


# -- the name of a client ----------------------------------------------------------------------


def test_a_client_has_the_library_default_name_until_it_is_told_the_run_and_slice() -> None:
    assert "client.id" not in _broker()._conf()


def test_a_client_is_named_for_the_run_and_slice() -> None:
    broker = _broker()
    broker.identify("flux-sink.run-1.3f9a")
    assert broker._conf()["client.id"] == "flux-sink.run-1.3f9a"


def test_a_name_holds_only_what_a_broker_log_and_a_quota_can_carry() -> None:
    broker = _broker()
    broker.identify("flux-sink.run 1/\u00e9.3f9a\n")
    name = broker._conf()["client.id"]
    assert name.startswith("flux-sink.run_1__.3f9a_-")
    assert len(name) <= 200
    assert all(c.isalnum() and c.isascii() or c in "._-" for c in name)


def test_two_names_that_clean_to_one_text_stay_two_names() -> None:
    broker = _broker()
    broker.identify("flux-sink.a b.0123")
    first = broker._conf()["client.id"]
    broker.identify("flux-sink.a_b.0123")
    second = broker._conf()["client.id"]
    assert second == "flux-sink.a_b.0123" and first != second


def test_a_long_name_keeps_what_tells_one_stream_from_another() -> None:
    broker = _broker()
    run = "r" * 300
    broker.identify(f"flux-sink.{run}.aaaaaaaaaaaaaaaa")
    one = broker._conf()["client.id"]
    broker.identify(f"flux-sink.{run}.bbbbbbbbbbbbbbbb")
    other = broker._conf()["client.id"]
    assert one != other and len(one) <= 200 and len(other) <= 200


def test_a_new_name_replaces_the_admin_client_that_carried_the_old_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker = _broker()
    broker._admin = object()
    broker.identify("flux-sink.run-1.aaaa")
    assert broker._admin is None
    broker._admin = sentinel = object()
    broker.identify("flux-sink.run-1.aaaa")
    assert broker._admin is sentinel


# -- the client's statistics --------------------------------------------------------------------

SAMPLE = {
    "name": "flux-sink.run-1#producer-1",
    "client_id": "flux-sink.run-1",
    "type": "producer",
    "ts": 5016483227792,
    "msg_cnt": 120,
    "msg_size": 9000,
    "tx": 40,
    "tx_bytes": 51200,
    "txmsgs": 10_000,
    "txmsg_bytes": 800_000,
    "brokers": {
        "kafka-1.internal:9092/1": {
            "name": "kafka-1.internal:9092/1",
            "nodename": "user:s3cret@kafka-1.internal:9092",
            "txretries": 2,
            "txerrs": 1,
            "req_timeouts": 0,
            "rtt": {"p99": 4_500_000, "avg": 1_000_000},
            "throttle": {"p99": 250},
        },
        "kafka-2.internal:9092/2": {
            "name": "kafka-2.internal:9092/2",
            "nodename": "kafka-2.internal:9092",
            "txretries": 3,
            "txerrs": 0,
            "req_timeouts": 1,
            "rtt": {"p99": 2_000_000},
            "throttle": {"p99": 0},
        },
    },
    "topics": {"sim.progress": {"topic": "sim.progress", "partitions": {}}},
}


def test_no_statistics_are_known_until_the_client_reports_some() -> None:
    assert _broker().statistics() == {}


def test_the_statistics_the_client_reports_are_kept_as_numbers_only() -> None:
    broker = _broker()
    broker._on_stats(json.dumps(SAMPLE))
    assert broker.statistics() == {
        "queuedRecords": 120,
        "queuedBytes": 9000,
        "requests": 40,
        "requestBytes": 51200,
        "records": 10_000,
        "recordBytes": 800_000,
        "retries": 5,
        "errors": 1,
        "timeouts": 1,
        "roundTripP99Ms": 4500.0,
        "throttleP99Ms": 250.0,
    }
    # Nothing a broker is called, and nothing a credential could ride in, is kept.
    assert "s3cret" not in json.dumps(broker.statistics())
    assert all(isinstance(v, (int, float)) for v in broker.statistics().values())


@pytest.mark.parametrize("text", ["", "not json", "[]", "null", "42", "[1, 2", "\u00ff"])
def test_a_report_that_is_not_an_object_leaves_the_last_numbers_as_they_were(text: str) -> None:
    broker = _broker()
    broker._on_stats(json.dumps(SAMPLE))
    before = broker.statistics()
    broker._on_stats(text)
    assert broker.statistics() == before and before["records"] == 10_000


@pytest.mark.parametrize(
    "report",
    [
        {"brokers": 3},
        {"brokers": {"a": None}},
        {"tx": "x", "msg_cnt": True},
        {"tx": float("nan"), "txmsgs": float("inf"), "brokers": {"a": {"txretries": float("inf")}}},
    ],
)
def test_a_field_that_is_not_a_finite_number_counts_as_zero(report: Dict[str, Any]) -> None:
    broker = _broker()
    broker._on_stats(json.dumps(report))
    stats = broker.statistics()
    assert stats["requests"] == stats["records"] == stats["retries"] == stats["queuedRecords"] == 0
    assert "retries" not in str(broker._fail(RuntimeError("boom"), "could not commit"))


def test_a_statistics_callback_handed_something_that_is_not_text_does_not_raise() -> None:
    broker = _broker()
    broker._on_stats(object())  # type: ignore[arg-type]
    broker._on_stats(b"\xff\xfe")  # type: ignore[arg-type]
    assert broker.statistics() == {}


def test_a_failure_says_what_the_client_saw_when_it_counted_trouble() -> None:
    broker = _broker()
    broker._on_stats(json.dumps(SAMPLE))
    text = str(broker._fail(RuntimeError("boom"), "could not commit"))
    assert "5 retries" in text and "1 timeout" in text and "p99 round trip 4500 ms" in text


def test_a_failure_adds_nothing_when_the_client_counted_no_trouble() -> None:
    broker = _broker()
    broker._on_stats(json.dumps({**SAMPLE, "brokers": {}}))
    assert "retries" not in str(broker._fail(RuntimeError("boom"), "could not commit"))
    assert "retries" not in str(_broker()._fail(RuntimeError("boom"), "could not commit"))


class _CapturingProducer:
    conf: Dict[str, Any] = {}

    def __init__(self, conf: Dict[str, Any]) -> None:
        _CapturingProducer.conf = conf

    def init_transactions(self, timeout: float) -> None:
        raise RuntimeError("stop here: the configuration is what the test reads")


def test_the_producer_reports_its_statistics_to_the_broker_object(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(confluent_kafka, "Producer", _CapturingProducer)
    broker = _broker()
    broker.identify("flux-sink.run-1.aaaa")
    with pytest.raises(FluxError):
        broker.transactional_producer("flux-sink.run-1.aaaa.t", "g")
    conf = _CapturingProducer.conf
    assert conf["statistics.interval.ms"] == _kafka_broker.STATISTICS_INTERVAL_MS > 0
    assert conf["stats_cb"] == broker._on_stats
    assert conf["client.id"] == "flux-sink.run-1.aaaa"


def test_no_client_but_the_producer_is_asked_for_statistics() -> None:
    conf = _broker()._conf()
    assert "statistics.interval.ms" not in conf and "stats_cb" not in conf


def test_a_paced_producer_is_not_asked_for_statistics_it_would_not_be_polled_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A paced stream can sleep between two records without polling, and the reports would queue."""
    monkeypatch.setattr(confluent_kafka, "Producer", _CapturingProducer)
    broker = _broker()
    with pytest.raises(FluxError):
        broker.transactional_producer("flux-sink.run-1.aaaa.t", "g", paced=True)
    conf = _CapturingProducer.conf
    assert "statistics.interval.ms" not in conf and "stats_cb" not in conf


def test_the_counts_of_an_earlier_producer_are_not_a_later_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(confluent_kafka, "Producer", _CapturingProducer)
    broker = _broker()
    broker._on_stats(json.dumps(SAMPLE))
    assert broker.statistics()["retries"] == 5
    with pytest.raises(FluxError) as caught:
        broker.transactional_producer("flux-sink.run-1.bbbb.t", "g")
    assert broker.statistics() == {}
    assert "retries" not in str(caught.value)
