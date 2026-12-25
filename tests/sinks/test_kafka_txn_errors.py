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

import logging
from typing import Any, List, Optional, Tuple

import pytest

confluent_kafka = pytest.importorskip("confluent_kafka")

from confluent_kafka import KafkaError, KafkaException  # noqa: E402

import flux_engine.sinks._kafka_broker as broker_module  # noqa: E402
from flux_engine.core.errors import FluxError  # noqa: E402
from flux_engine.sinks._kafka_broker import (  # noqa: E402
    ClientSettings,
    ConfluentBroker,
    Credentials,
    _ConfluentTxn,
    _TxnLog,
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


def _txn(producer: _Producer, log: Optional[_TxnLog] = None) -> _ConfluentTxn:
    owner = ConfluentBroker(
        ClientSettings(bootstrap="127.0.0.1:1"), lambda: Credentials(), lambda: []
    )
    return _ConfluentTxn(producer, _Consumer(), owner, log)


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


class _FailedMeanwhile(_Producer):
    """A producer whose transaction failed while records were queued.

    It refuses the next record as librdkafka does, for its state and with no class, and what it has
    to say comes out of its next poll or, with *late*, of the abort.
    """

    def __init__(
        self, log: _TxnLog, reason: Optional[str], *, late: bool = False, **script: Any
    ) -> None:
        refused = _error(KafkaError._STATE)
        super().__init__(**{"produce": [None, refused], **script})
        self.log, self.reason, self.late = log, reason, late

    def _say(self) -> None:
        if self.reason is not None:
            # The call the client's binding makes: a level, a format, and its three parts.
            self.log.log(
                logging.ERROR, "%s [%s] %s", "TXNERR", "rdkafka#producer-1",
                f"[thrd:main]: Current transaction failed in state InTransaction: {self.reason}",
            )  # fmt: skip

    def poll(self, _timeout: float) -> int:
        if self.calls.count("produce") > 1 and not self.late:
            self._say()
        return 0

    def abort_transaction(self, timeout: float) -> None:
        if self.late:
            self._say()
        super().abort_transaction(timeout)


def _refused_record(producer: _Producer, log: _TxnLog) -> Tuple[_ConfluentTxn, str]:
    """The message of the second record, which the client refuses."""
    txn = _txn(producer, log)
    txn.begin()
    txn.produce("t", b"k", b"v", 0, [])
    with pytest.raises(FluxError) as caught:
        txn.produce("t", b"k", b"v", 0, [])
    assert caught.value.code.code == "FLX-3505"
    asked = {"commit", "offsets"} & set(producer.calls)
    assert not asked, "a healthy transaction would have been committed by the question"
    return txn, str(caught.value)


_FORGOTTEN = (
    "Failed to add partition(s) to transaction on broker TxnCoordinator/1: Broker: Producer "
    "attempted to use a producer id which is not currently assigned to its transactional id"
)
_NOT_ALLOWED = (
    "Failed to add partition(s) to transaction on broker TxnCoordinator/2: Broker: Topic "
    "authorization failed"
)


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize("reason", [_FORGOTTEN, _NOT_ALLOWED])
def test_a_transaction_that_failed_between_two_records_is_aborted_and_gives_the_clients_reason(
    reason: str, late: bool
) -> None:
    log = _TxnLog()
    producer = _FailedMeanwhile(log, reason, late=late)
    txn, text = _refused_record(producer, log)
    assert "because its transaction had already failed" in text and reason in text, text
    assert "[thrd:" not in text and "Erroneous" not in text and "_STATE" not in text, text
    assert "the transaction was aborted, so none of its records is visible" in text, text
    assert "a new delivery resumes after the last commit" in text, text
    assert producer.calls.count("abort") == 1
    txn.abort()  # the stream's own clean-up finds nothing left to do
    assert producer.calls.count("abort") == 1


def test_a_record_that_finds_the_queue_full_and_then_a_failed_transaction_says_the_same() -> None:
    log = _TxnLog()
    script = {"produce": [None, BufferError("full"), _error(KafkaError._STATE)]}
    producer = _FailedMeanwhile(log, _FORGOTTEN, **script)
    _, text = _refused_record(producer, log)
    assert _FORGOTTEN in text and "the transaction was aborted" in text, text


def test_a_failed_transaction_the_client_said_nothing_about_still_says_what_it_leaves() -> None:
    log = _TxnLog()
    producer = _FailedMeanwhile(log, None)
    _, text = _refused_record(producer, log)
    assert "because its transaction had already failed" in text, text
    assert "the transaction was aborted" in text and "resumes after the last commit" in text, text


def test_a_record_that_was_not_delivered_is_the_reason_when_the_log_gave_none() -> None:
    log = _TxnLog()

    class _Undelivered(_FailedMeanwhile):
        def poll(self, _timeout: float) -> int:
            if self.calls.count("produce") > 1:
                txn._delivered(KafkaError(KafkaError.MSG_SIZE_TOO_LARGE, "too large"), None)
            return 0

        def abort_transaction(self, timeout: float) -> None:
            txn._delivered(KafkaError(KafkaError._PURGE_QUEUE, "purged"), None)
            super().abort_transaction(timeout)

    producer = _Undelivered(log, None)
    txn = _txn(producer, log)
    txn.begin()
    txn.produce("t", b"k", b"v", 0, [])
    with pytest.raises(FluxError) as caught:
        txn.produce("t", b"k", b"v", 0, [])
    text = str(caught.value)
    assert "MSG_SIZE_TOO_LARGE" in text and "purged" not in text, text


def test_a_failed_transaction_that_cannot_be_aborted_shows_the_first_error_and_says_so() -> None:
    log = _TxnLog()
    producer = _FailedMeanwhile(log, _FORGOTTEN, abort=[_error(KafkaError._TRANSPORT)])
    _, text = _refused_record(producer, log)
    assert _FORGOTTEN in text and "_TRANSPORT" not in text, text
    assert "could not be aborted" in text and "the transaction was aborted" not in text, text
    assert "resumes after the last commit" in text, text


def test_the_reason_an_earlier_transaction_failed_is_not_given_for_a_later_one() -> None:
    log = _TxnLog()
    log.failure = "of the transaction before"
    _, text = _refused_record(_FailedMeanwhile(log, None), log)
    assert "of the transaction before" not in text, text


def test_a_fatal_error_that_comes_out_of_a_poll_is_shown_by_its_class() -> None:
    """The client's binding raises a fatal error out of whichever call polls next."""
    fenced = _error(KafkaError._FENCED, fatal=True)

    class _Fenced(_Producer):
        def poll(self, _timeout: float) -> int:
            raise fenced

    for refused in (_error(KafkaError._STATE), BufferError("full")):
        producer = _Fenced(produce=[refused])
        txn = _txn(producer)
        txn.begin()
        with pytest.raises(FluxError) as caught:
            txn.produce("t", b"k", b"v", 0, [])
        text = str(caught.value)
        assert "_FENCED" in text and "the error is fatal" in text, text
        txn.abort()
        assert "abort" not in producer.calls


@pytest.mark.parametrize("reason", [None, "Transactional ID authorization failed"])
def test_a_fatal_error_that_a_record_meets_is_known_by_its_code(reason: Optional[str]) -> None:
    log = _TxnLog()
    refused = _error(KafkaError._FATAL)  # the client sets no flag here, and gives no reason
    producer = _FailedMeanwhile(log, reason, produce=[None, refused])
    txn, text = _refused_record(producer, log)
    assert "the error is fatal" in text and (reason or "_FATAL") in text, text
    txn.abort()
    assert "abort" not in producer.calls


@pytest.mark.parametrize("records_only", [False, True])
@pytest.mark.parametrize("said", [True, False])
def test_a_transaction_that_fails_during_the_flush_gives_the_clients_reason(
    said: bool, records_only: bool
) -> None:
    """All records are queued before the answer comes: the usual way for a short stream and for a
    clone's tick. The client drops the records it holds and reports each as purged."""
    log = _TxnLog()

    class _Dropped(_Producer):
        def flush(self, _timeout: float) -> int:
            self.calls.append("flush")
            if said:
                log.log(logging.ERROR, "%s [%s] %s", "TXNERR", "p", f"[thrd:main]: {_FORGOTTEN}")
            txn._delivered(KafkaError(KafkaError._PURGE_QUEUE, "purged"), None)
            return 0

    producer = _Dropped()
    txn = _txn(producer, log)
    txn.begin()
    txn.produce("t", b"k", b"v", 0, [])
    with pytest.raises(FluxError) as caught:
        txn.commit_records() if records_only else _commit(txn)
    text = str(caught.value)
    assert "a record was not acknowledged, because its transaction had already failed" in text, text
    assert (_FORGOTTEN in text) is said and ("purged" in text) is not said, text
    assert "the transaction was aborted" in text and "resumes after the last commit" in text, text
    assert producer.calls.count("abort") == 1 and "commit" not in producer.calls


def test_a_dropped_record_is_not_the_reason_when_another_has_one() -> None:
    txn = _txn(_Producer())
    txn.begin()
    txn._delivered(KafkaError(KafkaError._PURGE_QUEUE, "purged"), None)
    txn._delivered(KafkaError(KafkaError._MSG_TIMED_OUT, "timed out"), None)
    with pytest.raises(FluxError) as caught:
        _commit(txn)
    assert "_MSG_TIMED_OUT" in str(caught.value) and "purged" not in str(caught.value)


def test_a_record_that_made_the_transaction_fail_is_not_called_its_victim() -> None:
    log = _TxnLog()
    producer = _Producer()
    txn = _txn(producer, log)
    txn.begin()
    log.log(logging.ERROR, "%s [%s] %s", "TXNERR", "p", "[thrd:main]: 1 message(s) timed out")
    txn._delivered(KafkaError(KafkaError._MSG_TIMED_OUT, "timed out"), None)
    with pytest.raises(FluxError) as caught:
        _commit(txn)
    text = str(caught.value)
    assert "a record was not acknowledged, and its transaction failed" in text, text
    assert "1 message(s) timed out" in text and "because" not in text, text
    assert producer.calls.count("abort") == 1 and "commit" not in producer.calls


@pytest.mark.parametrize("records_only", [False, True])
def test_a_flush_held_up_in_a_failed_transaction_gives_the_reason_it_failed(
    records_only: bool,
) -> None:
    log = _TxnLog()

    class _HeldUp(_Producer):
        def flush(self, _timeout: float) -> int:
            log.log(logging.ERROR, "%s [%s] %s", "TXNERR", "p", f"[thrd:main]: {_FORGOTTEN}")
            return 4

    producer = _HeldUp()
    txn = _txn(producer, log)
    txn.begin()
    with pytest.raises(FluxError) as caught:
        txn.commit_records() if records_only else _commit(txn)
    text = str(caught.value)
    assert "which had already failed" in text and _FORGOTTEN in text, text
    assert "resumes after the last commit" in text and "TimeoutError" not in text, text
    assert producer.calls.count("abort") == 1


def test_an_exception_that_is_not_the_clients_does_not_cost_the_abort() -> None:
    class _Odd(_Producer):
        def poll(self, _timeout: float) -> int:
            raise ValueError("a logging handler failed")

    producer = _Odd(produce=[_error(KafkaError._STATE)])
    txn = _txn(producer)
    with pytest.raises(FluxError) as caught:
        txn.produce("t", b"k", b"v", 0, [])
    assert "ValueError" in str(caught.value) and "fatal" not in str(caught.value)
    txn.abort()  # the stream's own clean-up
    assert producer.calls.count("abort") == 1


def test_an_abort_against_unreachable_brokers_takes_one_timeout_in_all(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [100.0]
    monkeypatch.setattr(broker_module.time, "monotonic", lambda: now[0])
    given: List[float] = []

    class _Unreachable(_FailedMeanwhile):
        def abort_transaction(self, timeout: float) -> None:
            given.append(timeout)
            now[0] += timeout
            raise _error(RETRIABLE, retriable=True)

    log = _TxnLog()
    producer = _Unreachable(log, _FORGOTTEN)
    txn, _ = _refused_record(producer, log)
    txn.abort()  # the stream's own clean-up, and a clone's when it closes
    txn.abort()
    assert given == [txn._timeout] and now[0] == 100.0 + txn._timeout
    # A transaction begun later has a timeout of its own.
    txn.begin()
    with pytest.raises(FluxError, match="could not abort"):
        txn.abort()
    assert given == [txn._timeout] * 2


def test_the_log_of_a_producer_goes_on_to_the_sinks_logger(
    caplog: pytest.LogCaptureFixture,
) -> None:
    log = _TxnLog()
    with caplog.at_level(logging.WARNING, logger="flux_engine.sinks.kafka"):
        log.log(logging.WARNING, "%s [%s] %s", "FAIL", "rdkafka#producer-1", "[thrd:x]: a line")
    assert [r.getMessage() for r in caplog.records] == [
        "FAIL [rdkafka#producer-1] [thrd:x]: a line"
    ]
    assert log.failure is None, "only the line of a failed transaction is kept"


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
