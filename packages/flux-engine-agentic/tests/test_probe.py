# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The probe against a server of its own: what it sends, and every reply it can get."""

from __future__ import annotations

import json
import socket
import time
from typing import Callable

import pytest
from stub_server import LLAMA_CPP_LIST, OLLAMA_LIST, Script, Stub, drip, json_script, sleep_past

from flux_engine_agentic.endpoint import Endpoint
from flux_engine_agentic.probe import (
    MAX_BODY_BYTES,
    MAX_ID_CHARACTERS,
    MAX_MODELS,
    ModelReport,
    _DeadlineSocket,
    probe,
    probe_endpoint,
)

pytestmark = pytest.mark.unit

Make = Callable[[Script], Stub]


def ask(server: Stub, timeout: float = 5.0):  # type: ignore[no-untyped-def]
    return probe_endpoint(Endpoint.on_port(server.port), timeout=timeout)


def test_a_llama_cpp_list_is_read_with_the_size_and_parameters_it_states(stub: Make) -> None:
    server = stub(json_script(LLAMA_CPP_LIST))
    report = ask(server)
    assert report.answered
    assert report.listening
    assert report.reason == ""
    assert report.models == (ModelReport("olmo-2-1b-instruct-q8_0.gguf", 1580000000, 1485000000),)


def test_an_ollama_list_has_ids_and_no_sizes(stub: Make) -> None:
    server = stub(json_script(OLLAMA_LIST))
    report = ask(server)
    assert report.answered
    assert report.models == (ModelReport("olmo2", None, None),)


def test_an_empty_list_is_an_answer(stub: Make) -> None:
    server = stub(json_script({"object": "list", "data": []}))
    report = ask(server)
    assert report.answered
    assert report.models == ()


def test_the_request_is_one_get_with_a_host_and_an_accept_header_and_nothing_else(
    stub: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("OPENAI_API_KEY", "LLAMA_API_KEY", "FLUX_MODEL_API_KEY", "FLUX_SECRET_KEY"):
        monkeypatch.setenv(name, "canary-key-must-never-be-sent")
    server = stub(json_script(LLAMA_CPP_LIST))
    ask(server)
    assert len(server.requests) == 1
    request = server.requests[0]
    assert request.method == "GET"
    assert request.path == "/v1/models"
    assert [name for name, _ in request.headers] == ["Host", "Accept"]
    assert dict(request.headers) == {
        "Host": f"127.0.0.1:{server.port}",
        "Accept": "application/json",
    }
    assert "canary-key-must-never-be-sent" not in repr(request)


def test_one_request_is_sent_per_port_and_to_no_other_route(stub: Make) -> None:
    first = stub(json_script(LLAMA_CPP_LIST))
    second = stub(json_script(OLLAMA_LIST))
    reports = probe([first.port, second.port])
    assert [report.answered for report in reports] == [True, True]
    assert [request.path for request in first.requests + second.requests] == ["/v1/models"] * 2


def test_environment_proxy_settings_are_ignored(
    stub: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")
    monkeypatch.setenv("no_proxy", "")
    server = stub(json_script(OLLAMA_LIST))
    assert ask(server).answered
    assert len(server.requests) == 1


def test_a_redirect_is_no_answer_and_is_not_followed(stub: Make) -> None:
    target = stub(json_script(OLLAMA_LIST))
    server = stub(
        Script(
            status=302,
            headers={"Location": f"http://127.0.0.1:{target.port}/v1/models"},
            body=b"moved",
        )
    )
    report = ask(server)
    assert not report.answered
    assert report.listening
    assert "redirect" in report.reason
    assert target.requests == []
    assert len(server.requests) == 1


@pytest.mark.parametrize("status", [301, 303, 307, 308])
def test_every_redirect_status_is_refused(stub: Make, status: int) -> None:
    server = stub(Script(status=status, headers={"Location": "http://127.0.0.1:1/"}))
    report = ask(server)
    assert not report.answered
    assert "redirect" in report.reason


@pytest.mark.parametrize("status", [204, 401, 404, 500, 503])
def test_a_status_other_than_200_is_no_answer(stub: Make, status: int) -> None:
    server = stub(Script(status=status, body=b"{}"))
    report = ask(server)
    assert not report.answered
    assert report.listening
    assert str(status) in report.reason


def test_a_body_over_one_mebibyte_is_refused_before_it_is_read(stub: Make) -> None:
    body = b'{"object":"list","data":[]}' + b" " * (2 * 1024 * 1024)
    server = stub(Script(body=body))
    report = ask(server)
    assert not report.answered
    assert "1 MiB" in report.reason


def test_a_body_over_one_mebibyte_with_no_length_is_refused_after_one_mebibyte(stub: Make) -> None:
    filler = b" " * (2 * 1024 * 1024)

    def handle(request) -> None:  # type: ignore[no-untyped-def]
        request.send_response(200)
        request.end_headers()
        try:
            request.wfile.write(b'{"object":"list","data":[]}' + filler)
        except OSError:
            pass
        request.close_connection = True

    server = stub(Script(handler=handle))
    report = ask(server)
    assert not report.answered
    assert "1 MiB" in report.reason


def test_a_body_of_exactly_one_mebibyte_is_read(stub: Make) -> None:
    head = b'{"object":"list","data":[]}'
    server = stub(Script(body=head + b" " * (MAX_BODY_BYTES - len(head))))
    assert ask(server).answered


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"not json",
        b"{",
        b'{"object":"list","data":[}',
        b"\xff\xfe\x00",
        b"[" * 100000,
        b'{"data":NaN}',
        b'{"data":[],"x":Infinity}',
    ],
)
def test_a_body_that_is_not_json_is_no_answer(stub: Make, body: bytes) -> None:
    server = stub(Script(body=body))
    report = ask(server)
    assert not report.answered
    assert report.listening
    assert "JSON" in report.reason


@pytest.mark.parametrize(
    "document",
    [
        [],
        "list",
        3,
        None,
        {},
        {"data": None},
        {"data": {"id": "x"}},
        {"data": "x"},
        {"data": [1]},
        {"data": [{}]},
        {"data": [{"id": 3}]},
        {"data": [{"id": ""}]},
        {"data": [{"id": None}]},
        {"data": [{"id": ["a"]}]},
    ],
)
def test_a_document_that_is_not_a_model_list_is_no_answer(stub: Make, document: object) -> None:
    server = stub(json_script(document))
    report = ask(server)
    assert not report.answered
    assert report.models == ()


def test_more_than_a_thousand_models_is_refused_and_a_thousand_is_not(stub: Make) -> None:
    many = {"data": [{"id": f"m{index}"} for index in range(MAX_MODELS + 1)]}
    assert not ask(stub(json_script(many))).answered
    some = {"data": [{"id": f"m{index}"} for index in range(MAX_MODELS)]}
    report = ask(stub(json_script(some)))
    assert report.answered
    assert len(report.models) == MAX_MODELS


def test_an_id_over_512_characters_is_refused_and_one_of_512_is_not(stub: Make) -> None:
    assert not ask(stub(json_script({"data": [{"id": "a" * (MAX_ID_CHARACTERS + 1)}]}))).answered
    report = ask(stub(json_script({"data": [{"id": "a" * MAX_ID_CHARACTERS}]})))
    assert report.answered


@pytest.mark.parametrize(
    "meta",
    [
        {"size": "big", "n_params": 1.5},
        {"size": True, "n_params": False},
        {"size": -1, "n_params": -5},
        {"size": None, "n_params": [1]},
        "meta",
        ["size"],
        None,
    ],
)
def test_a_size_or_parameter_count_of_the_wrong_type_is_not_kept(stub: Make, meta: object) -> None:
    server = stub(json_script({"data": [{"id": "m", "meta": meta}]}))
    report = ask(server)
    assert report.answered
    assert report.models == (ModelReport("m", None, None),)


def test_only_the_id_and_two_sizes_are_kept_of_what_a_server_says(stub: Make) -> None:
    server = stub(
        json_script(
            {
                "data": [
                    {
                        "id": "m",
                        "owned_by": "someone",
                        "license": "apache-2.0",
                        "meta": {"size": 5, "n_params": 7, "path": "/etc/passwd"},
                    }
                ]
            }
        )
    )
    report = ask(server)
    assert report.models == (ModelReport("m", 5, 7),)
    assert set(vars(report.models[0])) == {"id", "size", "parameters"}


def test_a_control_character_in_an_id_is_kept_as_sent_for_the_printer_to_escape(stub: Make) -> None:
    server = stub(json_script({"data": [{"id": "a\x1b[31mred\nb"}]}))
    report = ask(server)
    assert report.models[0].id == "a\x1b[31mred\nb"


def test_a_slow_server_is_given_up_on_at_the_deadline(stub: Make) -> None:
    server = stub(Script(handler=sleep_past(8.0)))
    started = time.monotonic()
    report = ask(server, timeout=0.4)
    elapsed = time.monotonic() - started
    assert not report.answered
    assert report.listening
    assert "timed out" in report.reason
    # Far under the 8 seconds the server waits, with room for a machine that is busy.
    assert elapsed < 6.0


def test_a_server_that_sends_a_byte_at_a_time_cannot_hold_the_deadline(stub: Make) -> None:
    server = stub(Script(handler=drip(seconds=20.0, interval=0.05)))
    started = time.monotonic()
    report = ask(server, timeout=0.5)
    elapsed = time.monotonic() - started
    assert not report.answered
    assert "timed out" in report.reason
    assert elapsed < 10.0


def test_a_port_with_nothing_on_it_is_no_answer_and_not_listening(unused_port: int) -> None:
    report = probe_endpoint(Endpoint.on_port(unused_port), timeout=10.0)
    assert not report.answered
    assert not report.listening
    assert report.reason


def test_a_server_that_closes_without_replying_is_no_answer(stub: Make) -> None:
    def handle(request) -> None:  # type: ignore[no-untyped-def]
        request.close_connection = True

    report = ask(stub(Script(handler=handle)))
    assert not report.answered
    assert report.listening


def test_a_reply_that_is_not_http_is_no_answer(stub: Make) -> None:
    def handle(request) -> None:  # type: ignore[no-untyped-def]
        request.connection.sendall(b"SSH-2.0-OpenSSH_9.9\r\n")
        request.close_connection = True

    report = ask(stub(Script(handler=handle)))
    assert not report.answered
    assert report.listening


def test_probe_never_raises_for_a_server_whatever_it_does(stub: Make, unused_port: int) -> None:
    served = stub(json_script(LLAMA_CPP_LIST))
    broken = stub(Script(status=500))
    reports = probe([unused_port, broken.port, served.port], timeout=10.0)
    assert [report.answered for report in reports] == [False, False, True]
    assert [report.endpoint.port for report in reports] == [unused_port, broken.port, served.port]


def test_the_result_is_plain_data_a_caller_can_serialise(stub: Make) -> None:
    server = stub(json_script(LLAMA_CPP_LIST))
    report = ask(server)
    assert json.dumps([vars(model) for model in report.models])


@pytest.mark.parametrize("host", ["127.0.0.1", "::1"])
def test_a_socket_that_cannot_be_made_is_no_answer_and_not_an_error(
    monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    import flux_engine_agentic.probe as probe_module

    def refuse(*args: object, **kwargs: object) -> None:
        raise OSError(97, "Address family not supported by protocol")

    monkeypatch.setattr(probe_module, "_DeadlineSocket", refuse)
    report = probe_endpoint(Endpoint(host, 9931), timeout=1.0)
    assert not report.answered
    assert not report.listening
    assert "no connection" in report.reason


def _blocked_pair(deadline: float) -> tuple[socket.socket, _DeadlineSocket]:
    """A deadline socket joined to a listener that never reads, with buffers too small to hide a write."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 2048)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    sock = _DeadlineSocket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 2048)
    sock.deadline = time.monotonic() + deadline
    sock.connect(listener.getsockname())
    return listener, sock


@pytest.mark.parametrize("method", ["send", "sendall"])
def test_a_write_to_a_peer_that_never_reads_gives_up_at_the_deadline(method: str) -> None:
    """Both write calls are held to the one deadline, as the reads are."""
    listener, sock = _blocked_pair(0.4)
    try:
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            for _ in range(10_000):
                getattr(sock, method)(b"x" * 65536)
        assert time.monotonic() - started < 3.0
    finally:
        sock.close()
        listener.close()


@pytest.mark.parametrize("method", ["send", "sendall", "recv", "recv_into"])
def test_every_call_after_the_deadline_fails_at_once_without_touching_the_wire(method: str) -> None:
    listener, sock = _blocked_pair(0.0)
    try:
        time.sleep(0.01)
        arguments = {
            "send": (b"x",),
            "sendall": (b"x",),
            "recv": (1,),
            "recv_into": (bytearray(1),),
        }
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            getattr(sock, method)(*arguments[method])
        assert time.monotonic() - started < 0.5
    finally:
        sock.close()
        listener.close()


@pytest.mark.parametrize("method", ["recv", "recv_into"])
def test_a_read_from_a_peer_that_never_sends_gives_up_at_the_deadline(method: str) -> None:
    """The reads are held to the time that is left, not only refused after it."""
    listener, sock = _blocked_pair(0.3)
    try:
        arguments = {"recv": (1,), "recv_into": (bytearray(1),)}
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            getattr(sock, method)(*arguments[method])
        elapsed = time.monotonic() - started
        assert 0.1 < elapsed < 2.0
    finally:
        sock.close()
        listener.close()
