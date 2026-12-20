# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The addresses a Kafka login that must stay on this machine is given (ADR 0038 section 12).

A password over ``SASL_PLAINTEXT`` goes only to brokers on this machine. The target's names are judged
local when the options are read, and the client library resolves them again when it connects, so the
client is given the addresses that were judged. The check of the brokers a cluster advertises comes
after the client has the metadata: it stops the run and cannot stop the first exchange with a broker
it refuses, and its message and these tests say so and do not claim more.
"""

from __future__ import annotations

from typing import Dict, List, Optional

import pytest

pytest.importorskip("confluent_kafka")

from flux_engine.core.errors import FluxError  # noqa: E402
from flux_engine.sinks import _kafka_broker  # noqa: E402
from flux_engine.sinks._kafka_broker import ConfluentBroker, Credentials, pin_loopback  # noqa: E402
from flux_engine.sinks.kafka import KafkaSettings  # noqa: E402

pytestmark = pytest.mark.unit

PASSWORD = "pw-value-0123456789"
LOCAL_LOGIN: Dict[str, str] = {
    "audience": "internal",
    "security-protocol": "SASL_PLAINTEXT",
    "sasl-mechanism": "SCRAM-SHA-256",
    "sasl-username-env": "LIB_USER",
    "sasl-password-env": "LIB_PASSWORD",
}


def _broker(target: str) -> ConfluentBroker:
    settings = KafkaSettings.parse(target, LOCAL_LOGIN)
    assert settings.client().loopback_only
    return ConfluentBroker(
        settings.client(), lambda: Credentials(sasl_password=PASSWORD), lambda: []
    )


def test_a_local_name_is_given_to_the_client_as_the_addresses_judged(
    _fixed_resolver: Dict[str, List[str]],
) -> None:
    _fixed_resolver["localhost"] = ["127.0.0.1", "::1", "127.0.0.1"]
    assert pin_loopback("localhost:9092") == "127.0.0.1:9092,[::1]:9092"


def test_literal_addresses_are_kept_and_a_zone_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: List[str] = []
    monkeypatch.setattr(_kafka_broker, "_resolve", lambda name: asked.append(name) or [])
    assert pin_loopback("127.0.0.2:9092,[::1]:9093") == "127.0.0.2:9092,[::1]:9093"
    assert pin_loopback("[::1%lo0]:9094") == "[::1]:9094"
    assert asked == []


def test_a_name_that_answers_otherwise_the_second_time_is_refused(
    _fixed_resolver: Dict[str, List[str]],
) -> None:
    """The target was judged local when its options were read; the client resolves it again."""
    _fixed_resolver["broker.example.org"] = ["127.0.0.1"]
    broker = _broker("broker.example.org:9093")
    assert broker._conf()["bootstrap.servers"] == "127.0.0.1:9093"
    _fixed_resolver["broker.example.org"] = ["203.0.113.9"]
    with pytest.raises(FluxError) as caught:
        broker._conf()
    assert caught.value.code.code == "FLX-3504"
    assert "203.0.113.9" not in str(caught.value)


def test_a_name_that_is_not_wholly_local_is_refused(_fixed_resolver: Dict[str, List[str]]) -> None:
    """A name that does not resolve, resolves to nothing, or has one address that is not local."""
    _fixed_resolver["empty.example.org"] = []
    _fixed_resolver["mixed.example.org"] = ["127.0.0.1", "203.0.113.9"]
    refused = []
    for name in ("unresolved.example.org", "empty.example.org", "mixed.example.org"):
        try:
            pin_loopback(f"{name}:9092")
        except FluxError as error:
            refused.append(str(error))
    assert len(refused) == 3
    assert all("FLX-3504" in text and "not this machine" in text for text in refused)


def test_a_target_that_may_leave_this_machine_is_handed_over_as_written() -> None:
    settings = KafkaSettings.parse("broker.example.org:9093", {"audience": "internal"})
    broker = ConfluentBroker(settings.client(), lambda: Credentials(), lambda: [])
    assert broker._conf()["bootstrap.servers"] == "broker.example.org:9093"


class _Metadata:
    cluster_id: Optional[str] = "cluster"

    def __init__(self, host: str) -> None:
        self.brokers = {1: type("Broker", (), {"host": host})()}


def test_the_brokers_a_cluster_names_are_judged_from_its_metadata_and_the_message_says_when() -> (
    None
):
    """Pinning settles where the client starts. It does not cover an advertised address, and the
    message of the check does not say it does: the check runs after the metadata is read."""
    broker = _broker("localhost:9092")
    broker._check_brokers(_Metadata("localhost"))
    try:
        broker._check_brokers(_Metadata("203.0.113.9"))
    except FluxError as error:
        message = str(error)
    else:
        raise AssertionError("an advertised host that is not this machine was accepted")
    assert message.startswith("FLX-3504")
    assert "203.0.113.9" in message and "security-protocol=SASL_SSL" in message
    assert "may have begun" in message


class _Producer:
    """A producer whose metadata names a broker on this machine, until a test makes it name another."""

    instances: List["_Producer"] = []

    def __init__(self, conf: Dict[str, object]) -> None:
        self.metadata_reads = 0
        self.host = "localhost"
        _Producer.instances.append(self)

    def list_topics(self, timeout: float = -1) -> _Metadata:
        self.metadata_reads += 1
        return _Metadata(self.host)

    def init_transactions(self, timeout: float = -1) -> None:
        return None

    def begin_transaction(self) -> None:
        return None

    def produce(
        self,
        topic: str,
        value: object = None,
        key: object = None,
        partition: int = -1,
        callback: object = None,
        on_delivery: object = None,
        timestamp: int = 0,
        headers: object = None,
    ) -> None:
        return None

    def poll(self, timeout: float = 0) -> int:
        return 0


class _Consumer:
    def __init__(self, conf: Dict[str, object]) -> None:
        self.conf = conf

    def close(self) -> None:
        return None


def test_a_broker_the_cluster_names_after_the_client_opened_is_not_judged_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The documented limit: the advertised brokers are judged from the metadata read when a client
    opens, and not again when the cluster's metadata changes while it works. A producer that opened
    on a local cluster goes on without another look, whichever brokers its library learns later."""
    import confluent_kafka

    _Producer.instances = []
    monkeypatch.setattr(confluent_kafka, "Producer", _Producer)
    monkeypatch.setattr(confluent_kafka, "Consumer", _Consumer)
    producer = _broker("localhost:9092").transactional_producer("tx", "group")
    (library,) = _Producer.instances
    assert library.metadata_reads == 1
    library.host = "203.0.113.9"  # the cluster now names a broker that is not this machine
    producer.begin()
    producer.produce("t", b"k", b"v", 1, [])
    assert library.metadata_reads == 1  # no second look: nothing refuses the new broker


def test_what_an_error_of_the_local_login_may_echo_is_scrubbed(
    _fixed_resolver: Dict[str, List[str]],
) -> None:
    """The password, and the addresses the client was pinned to, are masked like the target."""
    _fixed_resolver["broker.example.org"] = ["127.0.0.1", "::1"]
    settings = KafkaSettings.parse("broker.example.org:9093", LOCAL_LOGIN)
    broker = ConfluentBroker(
        settings.client(),
        lambda: Credentials(sasl_password=PASSWORD),
        lambda: [settings.target, (PASSWORD, "$LIB_PASSWORD")],
    )
    assert broker._conf()["bootstrap.servers"] == "127.0.0.1:9093,[::1]:9093"
    failure = broker._fail(
        RuntimeError(
            f"Connect to ipv6#[::1]:9093 failed; login {PASSWORD} refused by 127.0.0.1:9093"
        ),
        "could not read the topic",
    )
    shown = str(failure)
    assert PASSWORD not in shown and "[::1]:9093" not in shown and "127.0.0.1:9093" not in shown
    assert PASSWORD not in repr(Credentials(sasl_password=PASSWORD))
    _fixed_resolver["broker.example.org"] = ["203.0.113.9"]
    with pytest.raises(FluxError) as caught:
        broker._conf()
    assert PASSWORD not in str(caught.value) and "203.0.113.9" not in str(caught.value)
