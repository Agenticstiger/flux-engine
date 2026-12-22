# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The model client against stand-in servers: what it sends, what it records, what it never does."""

from __future__ import annotations

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler
from typing import Any, Callable, Dict, Optional

import pytest
from chat_stub import MODEL, honouring, slow
from stub_server import Script, Stub, drip

from flux_engine.core.errors import FluxError
from flux_engine_agentic.chat import CHAT_PATH, MAX_RESPONSE_BYTES, build_chat_request
from flux_engine_agentic.client import (
    API_KEY_ENVIRONMENT_VARIABLE,
    DEFAULT_DEADLINE,
    Answer,
    ModelClient,
    NonAnswer,
    api_key_from,
)
from flux_engine_agentic.endpoint import Endpoint

pytestmark = pytest.mark.unit

Make = Callable[[Script], Stub]

SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {"word": {"type": "string", "enum": ["quillon"]}},
    "required": ["word"],
    "additionalProperties": False,
}

CANARY = "sk-canary-7f3a9c1e-never-written-anywhere"


def _request() -> Any:
    return build_chat_request(
        model=MODEL,
        system="You are a clerk.",
        user="How many books are out?",
        schema_name="probe_word",
        schema=SCHEMA,
        max_tokens=64,
        seed=7,
    )


def _call(server: Stub, *, key: Optional[str] = None, deadline: float = 5.0, **client: Any) -> Any:
    request = _request()
    model_client = ModelClient(Endpoint.on_port(server.port), api_key=key, **client)
    return model_client.call(request, prompt_digest=request.digest, deadline=deadline)


def _raw(reply: bytes) -> Script:
    """A server that writes *reply* to the socket as it is, and closes it."""

    def handle(request: BaseHTTPRequestHandler) -> None:
        try:
            request.connection.sendall(reply)
        except OSError:
            pass
        request.close_connection = True

    return Script(handler=handle)


def test_a_call_sends_one_post_with_the_requests_bytes_and_five_headers_and_no_more(
    stub: Make,
) -> None:
    server = stub(honouring())
    request = _request()
    result = _call(server)
    assert isinstance(result, Answer)
    assert len(server.requests) == 1
    seen = server.requests[0]
    assert (seen.method, seen.path, seen.version) == ("POST", CHAT_PATH, "HTTP/1.1")
    assert seen.body == request.body
    assert {name.lower(): value for name, value in seen.headers} == {
        "host": f"127.0.0.1:{server.port}",
        "accept": "application/json",
        "content-type": "application/json",
        "content-length": str(len(request.body)),
        "connection": "close",
    }


def test_an_answer_is_the_bytes_the_server_sent_exactly_as_received(stub: Make) -> None:
    body = b' \n{"model":"x",\t"choices":[],  "extra":"\xc3\xa9"}\n\n'
    server = stub(Script(headers={"Content-Type": "application/json"}, body=body))
    result = _call(server)
    assert result == Answer(body)


def test_a_status_200_body_that_is_not_a_completion_is_still_an_answer_to_be_checked_later(
    stub: Make,
) -> None:
    server = stub(Script(body=b"not json at all"))
    assert _call(server) == Answer(b"not json at all")


def test_the_key_is_sent_as_a_bearer_token_and_only_when_given(stub: Make) -> None:
    server = stub(honouring())
    _call(server)
    _call(server, key=CANARY)
    without, with_key = server.requests
    assert "authorization" not in {name.lower() for name, _ in without.headers}
    assert dict(with_key.headers)["Authorization"] == f"Bearer {CANARY}"


def test_the_key_appears_nowhere_a_person_or_a_record_could_read_it(stub: Make) -> None:
    server = stub(
        Script(status=401, body=json.dumps({"error": f"bad key {CANARY}"}).encode("utf-8"))
    )
    client = ModelClient(Endpoint.on_port(server.port), api_key=CANARY)
    request = _request()
    result = client.call(request, prompt_digest=request.digest, deadline=5.0)
    assert result == NonAnswer("transportError", "http 401")
    for text in (repr(client), str(client), repr(result), result.record().decode("utf-8")):
        assert CANARY not in text
    assert client == ModelClient(Endpoint.on_port(server.port))  # the key takes no part in equality
    with pytest.raises(FluxError) as raised:
        client.call(request, prompt_digest="sha256:" + "0" * 64)
    assert CANARY not in str(raised.value)


@pytest.mark.parametrize(
    "key",
    ["", "two words", "line\r\nbreak", "tab\there", "clé", "x" * 5000, "\x00"],
)
def test_a_key_that_could_split_a_header_or_is_not_printable_ascii_is_refused_unquoted(
    key: str,
) -> None:
    with pytest.raises(FluxError) as raised:
        ModelClient(Endpoint.on_port(9931), api_key=key)
    assert str(raised.value).startswith("FLX-4118: ")
    assert key == "" or key not in str(raised.value)


def _forged(host: Any, port: Any) -> Endpoint:
    """An endpoint record that skipped its own check, as a caller could build with object.__new__."""
    record = object.__new__(Endpoint)
    object.__setattr__(record, "host", host)
    object.__setattr__(record, "port", port)
    return record


@pytest.mark.parametrize(
    ("host", "port"),
    [
        ("example.com", 80),
        ("localhost", 9931),
        ("127.0.0.2", 9931),
        ("::ffff:127.0.0.1", 9931),
        ("127.0.0.1", 0),
        ("127.0.0.1", 65536),
        ("127.0.0.1", True),
        ("127.0.0.1", "9931"),
        (
            type("Loose", (str,), {"__eq__": lambda self, other: True, "__hash__": str.__hash__})(
                "x"
            ),
            9931,
        ),
    ],
)
def test_a_client_is_never_built_around_an_address_the_loopback_rule_would_refuse(
    host: Any, port: Any
) -> None:
    with pytest.raises(FluxError, match="FLX-4106"):
        ModelClient(_forged(host, port))


def test_the_key_comes_from_the_environment_variable_and_an_empty_one_is_unset() -> None:
    assert API_KEY_ENVIRONMENT_VARIABLE == "FLUX_MODEL_API_KEY"
    assert api_key_from({API_KEY_ENVIRONMENT_VARIABLE: CANARY}) == CANARY
    assert api_key_from({API_KEY_ENVIRONMENT_VARIABLE: ""}) is None
    assert api_key_from({}) is None


def test_a_client_from_the_environment_sends_the_key_and_shows_it_nowhere(
    stub: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = stub(Script(status=401, body=CANARY.encode("ascii")))
    monkeypatch.setenv(API_KEY_ENVIRONMENT_VARIABLE, CANARY)
    client = ModelClient.from_environment(Endpoint.on_port(server.port))
    request = _request()
    result = client.call(request, prompt_digest=request.digest, deadline=5.0)
    assert dict(server.requests[0].headers)["Authorization"] == f"Bearer {CANARY}"
    assert result == NonAnswer("transportError", "http 401")
    for text in (repr(client), str(client), repr(result), result.record().decode("utf-8")):
        assert CANARY not in text
    monkeypatch.delenv(API_KEY_ENVIRONMENT_VARIABLE)
    assert ModelClient.from_environment(Endpoint.on_port(server.port)).api_key is None
    assert ModelClient.from_environment(Endpoint.on_port(server.port), {}).api_key is None


def test_a_request_whose_bytes_do_not_hash_to_the_prompt_digest_is_refused_and_nothing_is_sent(
    stub: Make,
) -> None:
    server = stub(honouring())
    client = ModelClient(Endpoint.on_port(server.port))
    request = _request()
    other = build_chat_request(
        model=MODEL,
        system="You are a clerk.",
        user="Something else.",
        schema_name="probe_word",
        schema=SCHEMA,
        max_tokens=64,
        seed=7,
    )
    with pytest.raises(FluxError, match="FLX-4118: .*prompt digest"):
        client.call(request, prompt_digest=other.digest)
    forged = type(request)(other.body, request.digest, 64, MODEL)
    with pytest.raises(FluxError, match="FLX-4118"):
        client.call(forged, prompt_digest=request.digest)
    assert server.requests == []


@pytest.mark.parametrize("deadline", [0, -1, 3601, True, "5", None, float("nan")])
def test_a_deadline_that_is_not_a_number_of_seconds_is_refused_and_nothing_is_sent(
    stub: Make, deadline: Any
) -> None:
    server = stub(honouring())
    client = ModelClient(Endpoint.on_port(server.port))
    request = _request()
    with pytest.raises(FluxError, match="FLX-4118: .*deadline"):
        client.call(request, prompt_digest=request.digest, deadline=deadline)
    assert server.requests == []


def test_the_default_deadline_is_thirty_seconds() -> None:
    assert DEFAULT_DEADLINE == 30.0


@pytest.mark.parametrize("status", [400, 401, 404, 429, 500, 503])
def test_a_status_other_than_200_is_a_transport_error_with_the_status_and_nothing_else(
    stub: Make, status: int
) -> None:
    server = stub(Script(status=status, body=b'{"error":"secret detail"}'))
    result = _call(server)
    assert result == NonAnswer("transportError", f"http {status}")
    assert b"secret" not in result.record()


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_a_redirect_is_not_followed_and_is_a_transport_error(stub: Make, status: int) -> None:
    elsewhere = stub(honouring())
    server = stub(
        Script(status=status, headers={"Location": f"http://127.0.0.1:{elsewhere.port}/v1/x"})
    )
    assert _call(server) == NonAnswer("transportError", "redirect")
    assert elsewhere.requests == []
    assert len(server.requests) == 1


def test_a_slow_call_is_a_timeout_and_returns_at_the_deadline(stub: Make) -> None:
    server = stub(slow(2.0))
    started = time.monotonic()
    result = _call(server, deadline=0.3)
    assert result == NonAnswer("timeout", "deadline")
    assert time.monotonic() - started < 1.5


def test_a_server_that_sends_a_byte_at_a_time_cannot_hold_the_call_past_its_deadline(
    stub: Make,
) -> None:
    server = stub(Script(handler=drip(10.0, 0.02)))
    started = time.monotonic()
    assert _call(server, deadline=0.5) == NonAnswer("timeout", "deadline")
    assert time.monotonic() - started < 2.0


def _large_request() -> Any:
    return build_chat_request(
        model=MODEL,
        system="You are a clerk.",
        user="x" * 900_000,
        schema_name="probe_word",
        schema=SCHEMA,
        max_tokens=64,
        seed=7,
    )


class _SilentReader:
    """A loopback listener that takes a connection and reads *per_read* bytes every *pause* seconds."""

    def __init__(self, per_read: int, pause: float) -> None:
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 2048)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(1)
        self.port = self.listener.getsockname()[1]
        self.per_read, self.pause = per_read, pause
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        try:
            connection, _ = self.listener.accept()
        except OSError:
            return
        with connection:
            while self.per_read:
                time.sleep(self.pause)
                try:
                    if not connection.recv(self.per_read):
                        return
                except OSError:
                    return
            time.sleep(30)

    def close(self) -> None:
        self.listener.close()


@pytest.mark.parametrize("per_read", [0, 1024])
def test_a_server_that_does_not_read_the_request_cannot_hold_the_send_past_the_deadline(
    per_read: int,
) -> None:
    """Writing is held to the one deadline: a reader that never reads, or reads a trickle, times out."""
    reader = _SilentReader(per_read, 0.05)
    try:
        request = _large_request()
        model_client = ModelClient(Endpoint.on_port(reader.port))
        started = time.monotonic()
        result = model_client.call(request, prompt_digest=request.digest, deadline=0.6)
        assert result == NonAnswer("timeout", "deadline")
        assert time.monotonic() - started < 3.0
    finally:
        reader.close()


def test_a_body_that_dribbles_in_after_the_headers_is_held_to_the_same_deadline(
    stub: Make,
) -> None:
    def handle(request: BaseHTTPRequestHandler) -> None:
        try:
            request.connection.sendall(
                b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\nConnection: close\r\n\r\n"
            )
            for _ in range(500):
                request.connection.sendall(b"x")
                time.sleep(0.02)
        except OSError:
            pass

    server = stub(Script(handler=handle))
    started = time.monotonic()
    assert _call(server, deadline=0.5) == NonAnswer("timeout", "deadline")
    assert time.monotonic() - started < 2.0


def test_a_timeout_record_holds_a_kind_and_a_reason_and_no_time() -> None:
    record = NonAnswer("timeout", "deadline").record()
    assert record == b'{"kind":"timeout","reason":"deadline"}'
    assert json.loads(record).keys() == {"kind", "reason"}
    assert NonAnswer("transportError", "http 503").record() == (
        b'{"kind":"transportError","reason":"http 503"}'
    )


def test_a_port_with_nothing_on_it_is_a_transport_error_and_not_an_exception(
    unused_port: int,
) -> None:
    client = ModelClient(Endpoint.on_port(unused_port))
    request = _request()
    result = client.call(request, prompt_digest=request.digest, deadline=2.0)
    assert result == NonAnswer("transportError", "connectFailed")


def _chunked(size: int) -> Script:
    """A server that sends *size* bytes of body in chunks of at most 300."""

    def handle(request: BaseHTTPRequestHandler) -> None:
        body = b"x" * size
        frames = b"".join(
            b"%x\r\n" % len(body[at : at + 300]) + body[at : at + 300] + b"\r\n"
            for at in range(0, size, 300)
        )
        try:
            request.connection.sendall(
                b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
                + frames
                + b"0\r\n\r\n"
            )
        except OSError:
            pass
        request.close_connection = True

    return Script(handler=handle)


def test_a_reply_whose_length_is_over_the_cap_is_refused_before_it_is_read(stub: Make) -> None:
    declared = stub(Script(body=b"x" * 5000))
    assert _call(declared, max_response_bytes=1000) == NonAnswer(
        "transportError", "responseTooLarge"
    )


def test_a_chunked_reply_of_exactly_the_cap_is_taken_and_one_byte_more_is_not(
    stub: Make,
) -> None:
    assert _call(stub(_chunked(1000)), max_response_bytes=1000) == Answer(b"x" * 1000)
    assert _call(stub(_chunked(1001)), max_response_bytes=1000) == NonAnswer(
        "transportError", "responseTooLarge"
    )
    assert _call(stub(Script(body=b"x" * 1000)), max_response_bytes=1000) == Answer(b"x" * 1000)


@pytest.mark.parametrize(
    "head",
    [
        # no framing: the body ends when the connection closes, so a cut one looks whole
        b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n",
        b"HTTP/1.0 200 OK\r\n\r\n",
        # two framings at once, which a server must not send
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nContent-Length: 3\r\n\r\n",
        # a transfer coding http.client would not undo
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: gzip, chunked\r\n\r\n",
        # a content coding the request did not ask for
        b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: 5\r\n\r\n",
        # two lengths, or one that is not plain digits
        b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\nContent-Length: 7\r\n\r\n",
        b"HTTP/1.1 200 OK\r\nContent-Length: 5, 5\r\n\r\n",
        b"HTTP/1.1 200 OK\r\nContent-Length: -5\r\n\r\n",
        b"HTTP/1.1 200 OK\r\nContent-Length: five\r\n\r\n",
    ],
)
def test_a_reply_that_does_not_say_where_its_body_ends_is_malformed(
    stub: Make, head: bytes
) -> None:
    server = stub(_raw(head + b"5\r\nhello\r\n0\r\n\r\n"))
    assert _call(server) == NonAnswer("transportError", "malformedResponse")


def test_a_reply_framed_by_its_length_over_http_1_0_is_an_answer(stub: Make) -> None:
    server = stub(_raw(b"HTTP/1.0 200 OK\r\nContent-Length: 5\r\n\r\nhello"))
    assert _call(server) == Answer(b"hello")


@pytest.mark.parametrize("cap", [0, -1, MAX_RESPONSE_BYTES + 1, True, 1.5])
def test_the_cap_may_be_lowered_and_never_raised(cap: Any) -> None:
    with pytest.raises(FluxError, match="FLX-4118: .*reply cap"):
        ModelClient(Endpoint.on_port(9931), max_response_bytes=cap)
    assert ModelClient(Endpoint.on_port(9931), max_response_bytes=1).max_response_bytes == 1


def test_the_default_cap_is_sixteen_mebibytes_and_a_chunked_reply_over_it_is_refused(
    stub: Make,
) -> None:
    assert ModelClient(Endpoint.on_port(9931)).max_response_bytes == MAX_RESPONSE_BYTES

    def chunked(request: BaseHTTPRequestHandler) -> None:
        piece = b"y" * 65536
        try:
            request.connection.sendall(
                b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
            )
            for _ in range(MAX_RESPONSE_BYTES // 65536 + 2):
                request.connection.sendall(b"10000\r\n" + piece + b"\r\n")
            request.connection.sendall(b"0\r\n\r\n")
        except OSError:
            pass
        request.close_connection = True

    assert _call(stub(Script(handler=chunked)), deadline=30.0) == NonAnswer(
        "transportError", "responseTooLarge"
    )


def test_a_body_that_ends_before_its_content_length_is_an_incomplete_response(
    stub: Make,
) -> None:
    server = stub(_raw(b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n0123456789"))
    assert _call(server) == NonAnswer("transportError", "incompleteResponse")


def test_a_chunked_body_cut_short_is_an_incomplete_response(stub: Make) -> None:
    server = stub(_raw(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n20\r\n0123456789"))
    assert _call(server) == NonAnswer("transportError", "incompleteResponse")


def test_text_that_is_not_http_is_a_malformed_response(stub: Make) -> None:
    server = stub(_raw(b"this is not a status line\r\n\r\n"))
    assert _call(server) == NonAnswer("transportError", "malformedResponse")


def test_a_server_that_closes_without_a_reply_is_a_lost_connection(stub: Make) -> None:
    server = stub(_raw(b""))
    assert _call(server) == NonAnswer("transportError", "connectionLost")


def test_environment_proxies_are_not_read(stub: Make, monkeypatch: pytest.MonkeyPatch) -> None:
    proxy = stub(honouring())
    server = stub(honouring())
    for name in (
        "http_proxy",
        "HTTP_PROXY",
        "https_proxy",
        "HTTPS_PROXY",
        "all_proxy",
        "ALL_PROXY",
    ):
        monkeypatch.setenv(name, f"http://127.0.0.1:{proxy.port}")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    assert isinstance(_call(server), Answer)
    assert proxy.requests == []
    assert len(server.requests) == 1


def test_a_call_connects_to_the_literal_address_and_resolves_no_name(
    stub: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = stub(honouring())
    lookups: list[Any] = []
    real = socket.getaddrinfo

    def watching(host: Any, *args: Any, **kwargs: Any) -> Any:
        lookups.append(host)
        return real(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", watching)
    assert isinstance(_call(server), Answer)
    assert lookups == []


def _ipv6_stub(script: Script) -> Stub:
    try:
        return Stub(script, host="::1")
    except OSError:
        pytest.skip("this machine has no IPv6 loopback")


def test_a_call_to_an_ipv6_loopback_endpoint_names_the_host_in_brackets() -> None:
    server = _ipv6_stub(honouring())
    try:
        request = _request()
        client = ModelClient(Endpoint("::1", server.port))
        assert isinstance(client.call(request, prompt_digest=request.digest, deadline=5.0), Answer)
        assert dict(server.requests[0].headers)["Host"] == f"[::1]:{server.port}"
    finally:
        server.close()


def test_a_completion_the_client_returns_reads_back_through_the_reader(stub: Make) -> None:
    from flux_engine_agentic.chat import parse_answer, read_completion

    server = stub(honouring())
    result = _call(server)
    assert isinstance(result, Answer)
    completion_ = read_completion(result.raw)
    assert completion_.model == MODEL
    assert parse_answer(completion_.content) == {"word": "quillon"}
