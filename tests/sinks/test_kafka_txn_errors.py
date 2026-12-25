# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""How the Kafka sink treats the three kinds of transaction error the client reports.

librdkafka's transactional API sorts an error into one of three classes, and the application is to
act on the class: a *retriable* error is answered by calling the API again, an error that *requires
abort* by aborting the transaction (and starting a new one), and a *fatal* error by dropping the
producer, which cannot be used again. Each class is tested here against a producer that raises it,
at each call a transaction makes, so that no class depends on the brokers misbehaving on cue.
"""

from __future__ import annotations

from typing import Any, List, Optional

import pytest

confluent_kafka = pytest.importorskip("confluent_kafka")

from confluent_kafka import KafkaError, KafkaException  # noqa: E402

from flux_engine.core.errors import FluxError  # noqa: E402
from flux_engine.sinks._kafka_broker import (  # noqa: E402
    ClientSettings,
    ConfluentBroker,
    Credentials,
    _ConfluentTxn,
)


def _error(
    code: int, *, retriable: bool = False, abortable: bool = False, fatal: bool = False
) -> KafkaException:
    return KafkaException(
        KafkaError(
            code,
            "injected for the test",
            fatal=fatal,
            retriable=retriable,
            txn_requires_abort=abortable,
        )
    )


class _Producer:
    """A producer whose calls raise what a test queues for them, in order, and then succeed."""

    def __init__(self, **script: List[Optional[BaseException]]) -> None:
        self.script = script
        self.calls: List[str] = []

    def _call(self, name: str) -> None:
        self.calls.append(name)
        queue = self.script.get(name, [])
        if queue:
            raised = queue.pop(0)
            if raised is not None:
                raise raised

    def begin_transaction(self) -> None:
        self._call("begin")

    def produce(self, *_args: Any, **_kwargs: Any) -> None:
        self._call("produce")

    def poll(self, _timeout: float) -> int:
        return 0

    def flush(self, _timeout: float) -> int:
        self._call("flush")
        return 0

    def send_offsets_to_transaction(self, *_args: Any) -> None:
        self._call("offsets")

    def commit_transaction(self, _timeout: float) -> None:
        self._call("commit")

    def abort_transaction(self, _timeout: float) -> None:
        self._call("abort")


class _Consumer:
    def consumer_group_metadata(self) -> object:
        return object()

    def close(self) -> None:
        pass


def _txn(producer: _Producer) -> _ConfluentTxn:
    owner = ConfluentBroker(
        ClientSettings(bootstrap="127.0.0.1:1"), lambda: Credentials(), lambda: []
    )
    return _ConfluentTxn(producer, _Consumer(), owner)


def _commit(txn: _ConfluentTxn) -> None:
    txn.commit(topic="t", records=3, metadata="{}")


RETRIABLE = KafkaError._TIMED_OUT


def test_a_retriable_error_on_the_commit_is_answered_by_calling_it_again() -> None:
    producer = _Producer(
        commit=[_error(RETRIABLE, retriable=True), _error(RETRIABLE, retriable=True)]
    )
    txn = _txn(producer)
    _commit(txn)
    assert producer.calls.count("commit") == 3 and "abort" not in producer.calls


def test_a_retriable_error_on_the_offsets_is_answered_by_calling_it_again() -> None:
    producer = _Producer(offsets=[_error(RETRIABLE, retriable=True)])
    txn = _txn(producer)
    _commit(txn)
    assert producer.calls.count("offsets") == 2 and producer.calls.count("commit") == 1


def test_a_retriable_error_that_does_not_clear_ends_the_stream_and_the_transaction_is_aborted() -> (
    None
):
    producer = _Producer(commit=[_error(RETRIABLE, retriable=True) for _ in range(9)])
    txn = _txn(producer)
    with pytest.raises(FluxError) as caught:
        _commit(txn)
    assert caught.value.code.code == "FLX-3505"
    text = str(caught.value)
    assert "retriable" in text and "3 tries" in text
    assert producer.calls.count("commit") == 3
    txn.abort()
    assert producer.calls.count("abort") == 1


def test_an_error_that_requires_abort_aborts_the_transaction_and_says_it_can_be_resumed() -> None:
    producer = _Producer(commit=[_error(KafkaError._STATE, abortable=True)])
    txn = _txn(producer)
    with pytest.raises(FluxError) as caught:
        _commit(txn)
    assert caught.value.code.code == "FLX-3505"
    text = str(caught.value)
    assert "aborted" in text and "none of its records is visible" in text
    assert "resumes after the last commit" in text
    assert producer.calls.count("commit") == 1 and producer.calls.count("abort") == 1
    txn.abort()  # the stream's own clean-up: the transaction is already aborted, so nothing more
    assert producer.calls.count("abort") == 1


def test_an_error_that_requires_abort_on_the_offsets_is_treated_the_same() -> None:
    producer = _Producer(offsets=[_error(KafkaError._STATE, abortable=True)])
    txn = _txn(producer)
    with pytest.raises(FluxError) as caught:
        _commit(txn)
    assert "aborted" in str(caught.value)
    assert "commit" not in producer.calls and producer.calls.count("abort") == 1


@pytest.mark.parametrize(
    ("call", "kind", "said"),
    [
        ("offsets", "abortable", "resumes after the last commit"),
        ("commit", "abortable", "resumes after the last commit"),
        ("offsets", "fatal", "sends only what is missing"),
    ],
)
def test_an_id_the_brokers_do_not_know_is_acted_on_by_the_class_the_client_gives_it(
    call: str, kind: str, said: str
) -> None:
    """``INVALID_PRODUCER_ID_MAPPING``: librdkafka asks for an abort when the brokers answer it to
    the group being added to the transaction or to the transaction's end, and calls it fatal for the
    offsets themselves. Adding the group and sending its offsets are one call of the client, so
    ``offsets`` has both classes. A broker does not forget an id while its transaction is open, so
    these come from a stand-in; ``test_kafka_failures.py`` has the case a real broker gives.
    """
    error = _error(
        KafkaError.INVALID_PRODUCER_ID_MAPPING,
        abortable=kind == "abortable",
        fatal=kind == "fatal",
    )
    producer = _Producer(**{call: [error]})
    txn = _txn(producer)
    with pytest.raises(FluxError) as caught:
        _commit(txn)
    text = str(caught.value)
    assert caught.value.code.code == "FLX-3505" and said in text, text
    assert "INVALID_PRODUCER_ID_MAPPING" in text
    assert producer.calls.count("abort") == (1 if kind == "abortable" else 0)
    assert producer.calls.count(call) == 1, "neither class is answered by calling again"


def test_an_error_that_requires_abort_on_a_record_aborts_the_transaction() -> None:
    producer = _Producer(produce=[_error(KafkaError._STATE, abortable=True)])
    txn = _txn(producer)
    with pytest.raises(FluxError) as caught:
        txn.produce("t", b"k", b"v", 0, [])
    assert "aborted" in str(caught.value) and producer.calls.count("abort") == 1


def test_a_fatal_error_drops_the_producer_without_trying_to_abort_with_it() -> None:
    producer = _Producer(commit=[_error(KafkaError._FATAL, fatal=True)])
    txn = _txn(producer)
    with pytest.raises(FluxError) as caught:
        _commit(txn)
    assert caught.value.code.code == "FLX-3505"
    text = str(caught.value)
    assert "fatal" in text and "cannot be used again" in text
    assert "committed progress" in text
    txn.abort()
    assert "abort" not in producer.calls
    with pytest.raises(FluxError):
        txn.produce("t", b"k", b"v", 0, [])
    assert producer.calls.count("produce") == 0


def test_a_fatal_error_on_begin_is_reported_as_fatal() -> None:
    producer = _Producer(begin=[_error(KafkaError._FATAL, fatal=True)])
    txn = _txn(producer)
    with pytest.raises(FluxError) as caught:
        txn.begin()
    assert "fatal" in str(caught.value)


def test_an_abort_that_is_retriable_is_called_again() -> None:
    producer = _Producer(abort=[_error(RETRIABLE, retriable=True)])
    txn = _txn(producer)
    txn.abort()
    assert producer.calls.count("abort") == 2


def test_a_transaction_error_of_no_class_is_treated_as_fatal_as_librdkafka_advises() -> None:
    producer = _Producer(commit=[_error(KafkaError._TRANSPORT)])
    txn = _txn(producer)
    with pytest.raises(FluxError) as caught:
        _commit(txn)
    text = str(caught.value)
    assert "could not commit the transaction" in text and "fatal" in text
    txn.abort()
    assert "abort" not in producer.calls


def test_a_flush_that_does_not_finish_is_shown_as_before_and_the_transaction_is_aborted() -> None:
    class _Stuck(_Producer):
        def flush(self, _timeout: float) -> int:
            return 4

    producer = _Stuck()
    txn = _txn(producer)
    with pytest.raises(FluxError) as caught:
        _commit(txn)
    text = str(caught.value)
    assert "could not commit the transaction" in text and "TimeoutError" in text
    assert "fatal" not in text and "aborted" not in text
    assert "commit" not in producer.calls
    txn.abort()
    assert producer.calls.count("abort") == 1


def test_a_record_the_brokers_did_not_acknowledge_is_classed_by_its_error() -> None:
    producer = _Producer()
    txn = _txn(producer)
    txn._delivered(KafkaError(KafkaError._STATE, "refused", txn_requires_abort=True), None)
    with pytest.raises(FluxError) as caught:
        _commit(txn)
    assert "aborted" in str(caught.value)
    assert "commit" not in producer.calls and producer.calls.count("abort") == 1


def test_a_record_the_brokers_did_not_acknowledge_with_a_fatal_error_ends_the_producer() -> None:
    producer = _Producer()
    txn = _txn(producer)
    txn._delivered(KafkaError(KafkaError._FATAL, "fenced", fatal=True), None)
    with pytest.raises(FluxError) as caught:
        _commit(txn)
    assert "fatal" in str(caught.value) and "abort" not in producer.calls


def test_a_producer_that_committed_is_not_asked_to_abort() -> None:
    producer = _Producer()
    txn = _txn(producer)
    txn.begin()
    _commit(txn)
    txn.abort()
    assert "abort" not in producer.calls
    txn.begin()
    txn.abort()
    assert producer.calls.count("abort") == 1


def test_a_group_metadata_that_cannot_be_read_is_shown_as_a_sink_error() -> None:
    class _Closed(_Consumer):
        def consumer_group_metadata(self) -> object:
            raise _error(KafkaError._STATE)

    producer = _Producer()
    txn = _txn(producer)
    txn._consumer = _Closed()
    with pytest.raises(FluxError) as caught:
        _commit(txn)
    assert caught.value.code.code == "FLX-3505" and "commit" not in producer.calls


def test_a_retriable_error_that_was_not_retried_says_so() -> None:
    producer = _Producer(produce=[_error(RETRIABLE, retriable=True)])
    txn = _txn(producer)
    with pytest.raises(FluxError) as caught:
        txn.produce("t", b"k", b"v", 0, [])
    text = str(caught.value)
    assert "was not made again" in text and "tries" not in text


def test_an_error_callback_that_cannot_describe_its_error_does_not_raise() -> None:
    class _Odd:
        def fatal(self) -> bool:
            return True

        def __str__(self) -> str:
            raise SystemError("returned a result with an exception set")

    owner = ConfluentBroker(
        ClientSettings(bootstrap="127.0.0.1:1"), lambda: Credentials(), lambda: []
    )
    owner._on_error(_Odd())
    assert owner._fatal_seen is True and owner._errors == ["_Odd"]


def test_a_call_that_fails_oddly_after_a_fatal_client_error_is_treated_as_fatal() -> None:
    producer = _Producer(commit=[SystemError("returned a result with an exception set")])
    txn = _txn(producer)
    txn._owner._fatal_seen = True
    with pytest.raises(FluxError) as caught:
        _commit(txn)
    assert "fatal" in str(caught.value)
    txn.abort()
    assert "abort" not in producer.calls
