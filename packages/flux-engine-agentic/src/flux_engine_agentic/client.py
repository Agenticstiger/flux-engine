# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The model client: one ``POST`` to the chat route of one loopback endpoint, and what came back.

ADR 0044 section 7 fixes what this module is. It sends one request to
``/v1/chat/completions`` at a literal loopback address (:mod:`flux_engine_agentic.endpoint`)
and uses the Python standard library for it, so no third-party code stands between the engine
and a model's answer.

* The body is the bytes :func:`flux_engine_agentic.chat.build_chat_request` made, and their
  sha256 must equal the prompt digest the call names, or nothing is sent (``FLX-4118``).
* It opens its own socket to the address the endpoint holds. No name is resolved, no environment
  variable is read for a proxy, and a redirect is an answer that is not followed.
* The whole exchange, connecting and sending and reading, has one deadline, checked before every
  read and write, so a server that dribbles bytes cannot hold a call.
* The reply is read to at most 16 MiB; one byte more is a transport error with the reason
  ``responseTooLarge``.
* An API key, when the person sets ``FLUX_MODEL_API_KEY``, goes in the ``Authorization`` header and
  nowhere else: not in a record, a message, a representation or a log line. It authenticates the
  engine to the server and never the server to the engine, so it must be a key used for nothing
  else (ADR 0044 section 7).

:meth:`ModelClient.call` returns, and never raises for what a server does:

* an :class:`Answer`, the bytes a server returned with status 200, exactly as received. Whether
  they are a usable completion is :func:`flux_engine_agentic.chat.read_completion`'s question, so a
  stored answer is read the way a live one is;
* a :class:`NonAnswer`, a typed record of a timeout or a transport error, which holds a kind and a
  reason and never an elapsed time or a wall-clock time, since a leaf binds it (ADR 0044 section 5).
  A non-answer leaves the law unchanged for its cadence, and nothing is asked again.
"""

from __future__ import annotations

import http.client
import os
import socket
import time
from dataclasses import dataclass, field
from typing import Mapping, Optional, Union

from flux_engine.api.agentic import FLX_4106, FLX_4118
from flux_engine.core.errors import FluxError
from flux_engine_agentic.chat import CHAT_PATH, MAX_RESPONSE_BYTES, ChatRequest, digest_of
from flux_engine_agentic.endpoint import IPV4_LOOPBACK, IPV6_LOOPBACK, Endpoint
from flux_engine_agentic.probe import _DeadlineSocket
from flux_stats.privacy_statement import jcs_bytes

__all__ = [
    "API_KEY_ENVIRONMENT_VARIABLE",
    "DEFAULT_DEADLINE",
    "KIND_TIMEOUT",
    "KIND_TRANSPORT_ERROR",
    "Answer",
    "ModelClient",
    "NonAnswer",
    "api_key_from",
]

#: The environment variable that holds the API key to send, when a server takes one.
API_KEY_ENVIRONMENT_VARIABLE = "FLUX_MODEL_API_KEY"

#: The deadline of one call, in seconds, when the caller gives none: the whole exchange.
DEFAULT_DEADLINE = 30.0

#: The kinds of non-answer a call can produce. A refusal by the model, a failed check and a
#: budget refusal are the skill runner's records, made from an answer's bytes or before a call.
KIND_TIMEOUT = "timeout"
KIND_TRANSPORT_ERROR = "transportError"

_READ_CHUNK = 64 * 1024

_MAX_KEY_CHARACTERS = 4096


@dataclass(frozen=True)
class Answer:
    """The bytes a server returned with status 200, exactly as received."""

    raw: bytes


@dataclass(frozen=True)
class NonAnswer:
    """A typed record of a call that produced no answer: a ``kind`` and a short fixed ``reason``.

    ``timeout`` has the reason ``deadline``. ``transportError`` has one of ``connectFailed``,
    ``connectionLost``, ``incompleteResponse``, ``malformedResponse``, ``redirect``,
    ``responseTooLarge`` or ``http NNN`` for a status other than 200. Nothing else is ever
    recorded: no message the server sent, no address and no time.
    """

    kind: str
    reason: str

    def record(self) -> bytes:
        """The record as RFC 8785 canonical JSON, the bytes an outcome store holds."""
        return jcs_bytes({"kind": self.kind, "reason": self.reason})


CallResult = Union[Answer, NonAnswer]


def api_key_from(environment: Mapping[str, str]) -> Optional[str]:
    """The key ``FLUX_MODEL_API_KEY`` holds in *environment*, or ``None`` when unset or empty."""
    value = environment.get(API_KEY_ENVIRONMENT_VARIABLE, "")
    return value or None


class _Stop(Exception):
    """The end of a call that gave no answer."""

    def __init__(self, result: NonAnswer) -> None:
        super().__init__(result.reason)
        self.result = result


def _transport(reason: str) -> _Stop:
    return _Stop(NonAnswer(KIND_TRANSPORT_ERROR, reason))


def _check_key(key: str) -> None:
    # The key is never quoted: the message says only that it is not usable.
    if not (
        isinstance(key, str)
        and 0 < len(key) <= _MAX_KEY_CHARACTERS
        and key.isascii()
        and key.isprintable()
        and " " not in key
    ):
        raise FluxError(
            FLX_4118,
            "the API key is empty, over 4096 characters, or holds a space or a character "
            "that is not printable ASCII",
        )


def _framed_length(response: http.client.HTTPResponse) -> Optional[int]:
    """The body's length when one ``Content-Length`` frames it, ``None`` when it is chunked.

    A reply must say where its body ends, so a body cut short is never taken for a whole one:
    either plain ``chunked`` transfer coding, which :mod:`http.client` undoes and whose cut is an
    :class:`http.client.IncompleteRead`, or exactly one ``Content-Length`` of ASCII digits. A body
    that ends only when the connection closes, a transfer coding other than ``chunked``, both
    framings at once, two lengths, and a content coding other than ``identity`` (the request asks
    for none) are a ``malformedResponse``.
    """
    headers = response.headers
    encodings = [value.strip().lower() for value in headers.get_all("Content-Encoding") or []]
    if any(value not in ("", "identity") for value in encodings):
        raise _transport("malformedResponse")
    codings = [value.strip().lower() for value in headers.get_all("Transfer-Encoding") or []]
    lengths = [value.strip() for value in headers.get_all("Content-Length") or []]
    if codings:
        if codings != ["chunked"] or lengths or not response.chunked:
            raise _transport("malformedResponse")
        return None
    if len(lengths) != 1 or not (lengths[0].isascii() and lengths[0].isdigit()):
        raise _transport("malformedResponse")
    return int(lengths[0])


@dataclass(frozen=True)
class ModelClient:
    """A client for one endpoint. Hold one per server; a call is independent of any other.

    ``api_key`` is sent as a bearer token when given, and is left out of the representation, so
    printing a client, or an error that names it, never shows it. :meth:`from_environment` reads
    it from ``FLUX_MODEL_API_KEY``. ``max_response_bytes`` may lower the 16 MiB cap, never raise it.
    The endpoint is checked against the loopback rule again (``FLX-4106``).
    """

    endpoint: Endpoint
    api_key: Optional[str] = field(default=None, repr=False, compare=False)
    max_response_bytes: int = MAX_RESPONSE_BYTES

    def __post_init__(self) -> None:
        # An Endpoint is a plain record, so the rule is checked again here: a client is never
        # built around an address that parse_endpoint would have refused.
        host, port = self.endpoint.host, self.endpoint.port
        if (
            type(host) is not str
            or host not in (IPV4_LOOPBACK, IPV6_LOOPBACK)
            or not isinstance(port, int)
            or isinstance(port, bool)
            or not 1 <= port <= 65535
        ):
            raise FluxError(
                FLX_4106,
                "a model client is built only around http://127.0.0.1:PORT or http://[::1]:PORT",
            )
        if self.api_key is not None:
            _check_key(self.api_key)
        cap = self.max_response_bytes
        if not isinstance(cap, int) or isinstance(cap, bool) or not 1 <= cap <= MAX_RESPONSE_BYTES:
            raise FluxError(
                FLX_4118, f"a client's reply cap is a whole number from 1 to {MAX_RESPONSE_BYTES}"
            )

    @classmethod
    def from_environment(
        cls, endpoint: Endpoint, environment: Optional[Mapping[str, str]] = None
    ) -> "ModelClient":
        """A client for *endpoint* that sends the key ``FLUX_MODEL_API_KEY`` holds, if any.

        *environment* is the process environment unless given. This is the one place the key is
        read; a client built directly sends the key it is given, or none.
        """
        env = os.environ if environment is None else environment
        return cls(endpoint, api_key=api_key_from(env))

    def call(
        self,
        request: ChatRequest,
        *,
        prompt_digest: str,
        deadline: float = DEFAULT_DEADLINE,
    ) -> CallResult:
        """Send *request* and return what came back, within *deadline* seconds in all.

        *prompt_digest* is the digest the engine holds for this call; the request's bytes must hash
        to it, or ``FLX-4118`` is raised and nothing is sent. A bad *deadline* is refused the same
        way. Everything a server or the network does is a returned :class:`NonAnswer`.
        """
        if (
            isinstance(deadline, bool)
            or not isinstance(deadline, (int, float))
            or not 0 < deadline <= 3600
        ):
            raise FluxError(
                FLX_4118, "the deadline is not a number of seconds from above 0 to 3600"
            )
        if digest_of(request.body) != prompt_digest or request.digest != prompt_digest:
            raise FluxError(
                FLX_4118, "the request's bytes do not hash to the prompt digest the call names"
            )
        try:
            return Answer(self._exchange(request.body, float(deadline)))
        except _Stop as stopped:
            return stopped.result

    def _exchange(self, body: bytes, timeout: float) -> bytes:
        endpoint = self.endpoint
        deadline = time.monotonic() + timeout
        family = socket.AF_INET6 if endpoint.host == IPV6_LOOPBACK else socket.AF_INET
        sock: Optional[_DeadlineSocket] = None
        connection = http.client.HTTPConnection(endpoint.host, endpoint.port)
        try:
            try:
                # Made inside the guard: a host with no IPv6 cannot make an AF_INET6 socket, and
                # that is an endpoint that gives no answer, not an error for the caller.
                sock = _DeadlineSocket(family, socket.SOCK_STREAM)
                sock.deadline = deadline
                sock.settimeout(timeout)
                # The literal address the endpoint holds: nothing is resolved here.
                sock.connect((endpoint.host, endpoint.port))
            except TimeoutError:
                raise _Stop(NonAnswer(KIND_TIMEOUT, "deadline")) from None
            except OSError:
                raise _transport("connectFailed") from None
            connection.sock = sock
            try:
                connection.putrequest("POST", CHAT_PATH, skip_accept_encoding=True)
                connection.putheader("Accept", "application/json")
                connection.putheader("Content-Type", "application/json")
                connection.putheader("Content-Length", str(len(body)))
                connection.putheader("Connection", "close")
                if self.api_key is not None:
                    connection.putheader("Authorization", f"Bearer {self.api_key}")
                connection.endheaders(body)
                response = connection.getresponse()
                status = response.status
                if 300 <= status < 400:
                    raise _transport("redirect")
                if status != 200:
                    raise _transport(f"http {status}")
                declared = _framed_length(response)
                if declared is not None and declared > self.max_response_bytes:
                    raise _transport("responseTooLarge")
                return self._read(response, declared)
            except TimeoutError:
                raise _Stop(NonAnswer(KIND_TIMEOUT, "deadline")) from None
            except http.client.IncompleteRead:
                raise _transport("incompleteResponse") from None
            except http.client.RemoteDisconnected:
                raise _transport("connectionLost") from None
            except (http.client.HTTPException, ValueError):
                raise _transport("malformedResponse") from None
            except OSError:
                raise _transport("connectionLost") from None
        finally:
            connection.close()
            if sock is not None:
                sock.close()

    def _read(self, response: http.client.HTTPResponse, declared: Optional[int]) -> bytes:
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = response.read(min(_READ_CHUNK, self.max_response_bytes + 1 - total))
            if not chunk:
                # http.client reports a body that ends before its Content-Length as a clean end.
                if declared is not None and total != declared:
                    raise _transport("incompleteResponse")
                return b"".join(chunks)
            total += len(chunk)
            if total > self.max_response_bytes:
                raise _transport("responseTooLarge")
            chunks.append(chunk)
