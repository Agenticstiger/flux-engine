# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The probe: which servers on this machine answer ``GET /v1/models``, and what they report.

One request per port, to a literal loopback address, and nothing else (MODEL-LOCK-SPEC
section 2.3). The probe is not a model client:

* it sends no API key, no body and no header but ``Host`` and ``Accept``, so a process that
  happens to hold the port learns only that it was asked, and no request reaches a route that
  loads, pulls or deletes a model;
* it uses no proxy: it opens its own socket to the address it was given, and no environment
  variable is read;
* it follows no redirect: any 3xx is no answer;
* it reads at most 1 MiB, and the whole exchange, connecting included, has one deadline
  that is checked before every read, so a server that sends a byte at a time cannot hold it;
* it never raises for what a server does: a refused connection, a timeout, a bad status, a
  body that is not the expected JSON and a body over a bound are each a
  :class:`ServerReport` that says why it is no answer.

What a server reports about a model is its own claim. The probe keeps the model id and, where
the server states them with the right type, the size in bytes and the parameter count (the
llama.cpp shape, ``meta.size`` and ``meta.n_params``), and nothing else. None of it is checked
against any file, and a model id that happens to equal a locked model's name proves nothing
about the weights a server runs.

Standard library only: :mod:`http.client` for one GET over a socket this module opens,
:mod:`json` for the body.
"""

from __future__ import annotations

import http.client
import json
import socket
import time
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Optional, Sequence, Union

from flux_engine.api.agentic import FLX_4107
from flux_engine.core.errors import FluxError
from flux_engine.seam.coverage import printable
from flux_engine_agentic.endpoint import IPV6_LOOPBACK, Endpoint, parse_port

__all__ = [
    "DEFAULT_TIMEOUT",
    "MAX_BODY_BYTES",
    "MAX_ID_CHARACTERS",
    "MAX_MODELS",
    "PORTS_ENVIRONMENT_VARIABLE",
    "ModelReport",
    "ServerReport",
    "default_ports",
    "ports_from",
    "probe",
    "probe_endpoint",
]

#: What the probe reads of a reply: 1 MiB.
MAX_BODY_BYTES = 1024 * 1024

#: Models in one reply, and characters in one model id, past which the reply is refused.
MAX_MODELS = 1000
MAX_ID_CHARACTERS = 512

#: The deadline of one port, in seconds, for the connection and the whole exchange.
DEFAULT_TIMEOUT = 2.0

_PATH = "/v1/models"

#: The environment variable that sets the probe list: comma-separated port numbers.
PORTS_ENVIRONMENT_VARIABLE = "FLUX_MODEL_PROBE_PORTS"


def default_ports() -> tuple[int, ...]:
    """The probe list when neither ``--port`` nor ``FLUX_MODEL_PROBE_PORTS`` names one.

    A server's default port is the server's own and changes between its releases, so this is
    a list of ports that are commonly used, nothing more: Ollama, LM Studio, llama.cpp's
    ``llama-server`` now and in older releases, and vLLM.
    """
    return (11434, 1234, 9931, 8080, 8000)


def _port(value: Union[int, str], where: str) -> int:
    """One port, from an integer or from text of plain ASCII digits, or ``FLX-4107``."""
    if isinstance(value, bool):
        raise FluxError(FLX_4107, f"{where}: a port is a number from 1 to 65535")
    if isinstance(value, int):
        text = str(value)
    elif isinstance(value, str):
        text = value
    else:
        raise FluxError(FLX_4107, f"{where}: a port is a number from 1 to 65535")
    try:
        return parse_port(text)
    except ValueError:
        shown = printable(text[:40])
        raise FluxError(
            FLX_4107,
            f"{where}: {shown} is not a port: plain ASCII digits from 1 to 65535, "
            "with no sign, space or leading zero",
        ) from None


def ports_from(
    cli_ports: Optional[Sequence[Union[int, str]]], environment: Mapping[str, str]
) -> tuple[int, ...]:
    """The probe list: ``--port`` if any was given, else the environment variable, else the default.

    *cli_ports* are the values of ``--port``, each an integer or its text. They win over
    ``FLUX_MODEL_PROBE_PORTS`` in *environment*, which is then not read at all. The variable
    is comma-separated port numbers, each plain ASCII digits from 1 to 65535; a space, a sign,
    a leading zero or an empty item is refused with ``FLX-4107``, and so is a bad ``--port``.
    An empty variable counts as unset, as it does for every other variable the engine reads.
    A port named twice is probed once, at its first place.
    """
    if cli_ports:
        wanted = [_port(value, "--port") for value in cli_ports]
    else:
        raw = environment.get(PORTS_ENVIRONMENT_VARIABLE, "")
        if not raw:
            return default_ports()
        wanted = [_port(item, PORTS_ENVIRONMENT_VARIABLE) for item in raw.split(",")]
    return tuple(dict.fromkeys(wanted))


@dataclass(frozen=True)
class ModelReport:
    """One model a server listed: its id, and the sizes it states, all the server's claim.

    ``size`` is ``meta.size`` in bytes and ``parameters`` is ``meta.n_params``, each ``None``
    when the server gave none or gave it with another type.
    """

    id: str
    size: Optional[int] = None
    parameters: Optional[int] = None


@dataclass(frozen=True)
class ServerReport:
    """What asking one endpoint came to.

    ``answered`` is true only for a usable model list. ``listening`` is true when something
    accepted the connection, whatever it then said, so a caller can tell a port with nothing on
    it from one held by a process that gave no list. ``reason`` is empty when ``answered`` and
    a short statement of why not otherwise. ``models`` is empty unless ``answered``.
    """

    endpoint: Endpoint
    answered: bool
    listening: bool
    reason: str
    models: tuple[ModelReport, ...] = ()


class _DeadlineSocket(socket.socket):
    """A socket whose every read and write is held to one deadline, however the caller asks.

    :mod:`http.client` reads the status line and the headers a line at a time through the
    socket's own file object, so a per-read timeout lets a server that sends a byte at a time
    keep the connection for as long as it likes. Here the timeout of the socket is set to what
    is left of the deadline before each read, and a read after the deadline fails at once.
    """

    deadline: float = 0.0

    def _remaining(self) -> float:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("the deadline passed")
        return left

    def recv_into(self, buffer: Any, nbytes: int = 0, flags: int = 0) -> int:
        self.settimeout(self._remaining())
        return super().recv_into(buffer, nbytes, flags)

    def recv(self, bufsize: int, flags: int = 0) -> bytes:
        self.settimeout(self._remaining())
        return super().recv(bufsize, flags)

    def send(self, data: Any, flags: int = 0) -> int:
        self.settimeout(self._remaining())
        return super().send(data, flags)

    def sendall(self, data: Any, flags: int = 0) -> None:
        self.settimeout(self._remaining())
        super().sendall(data, flags)


class _NoAnswer(Exception):
    """The reason an endpoint gave no usable list; ``listening`` says whether it was reached."""

    def __init__(self, reason: str, *, listening: bool = True) -> None:
        super().__init__(reason)
        self.reason = reason
        self.listening = listening


def _int_claim(value: Any) -> Optional[int]:
    """*value* when it is a whole number that is not a boolean and not negative, else ``None``."""
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _models_from(document: Any) -> tuple[ModelReport, ...]:
    """The models a ``/v1/models`` document lists, or :class:`_NoAnswer` when it is not one."""
    if not isinstance(document, dict):
        raise _NoAnswer("the reply is not a JSON object")
    data = document.get("data")
    if not isinstance(data, list):
        raise _NoAnswer("the reply has no list under data")
    if len(data) > MAX_MODELS:
        raise _NoAnswer(f"the reply lists more than {MAX_MODELS} models")
    models = []
    for entry in data:
        if not isinstance(entry, dict):
            raise _NoAnswer("a model entry is not a JSON object")
        model_id = entry.get("id")
        if not isinstance(model_id, str) or not model_id:
            raise _NoAnswer("a model entry has no id")
        if len(model_id) > MAX_ID_CHARACTERS:
            raise _NoAnswer(f"a model id is longer than {MAX_ID_CHARACTERS} characters")
        meta = entry.get("meta")
        size = parameters = None
        if isinstance(meta, dict):
            size = _int_claim(meta.get("size"))
            parameters = _int_claim(meta.get("n_params"))
        models.append(ModelReport(model_id, size, parameters))
    return tuple(models)


def _refuse_constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def _fetch(endpoint: Endpoint, timeout: float) -> bytes:
    """The body of ``GET /v1/models`` at *endpoint*, or :class:`_NoAnswer`."""
    deadline = time.monotonic() + timeout
    family = socket.AF_INET6 if endpoint.host == IPV6_LOOPBACK else socket.AF_INET
    sock: Optional[_DeadlineSocket] = None
    connection = http.client.HTTPConnection(endpoint.host, endpoint.port)
    try:
        try:
            # Made here, inside the guard: a host with no IPv6 cannot make an AF_INET6 socket,
            # and that is an endpoint that gives no answer, not an error for the caller.
            sock = _DeadlineSocket(family, socket.SOCK_STREAM)
            sock.deadline = deadline
            sock.settimeout(timeout)
            # The address is the literal the endpoint holds: nothing is resolved, and the
            # connection goes where the rule checked.
            sock.connect((endpoint.host, endpoint.port))
        except TimeoutError:
            raise _NoAnswer("timed out connecting", listening=False) from None
        except OSError as error:
            raise _NoAnswer(
                f"no connection ({error.__class__.__name__})", listening=False
            ) from None
        connection.sock = sock
        try:
            # Exactly two headers: Host, which http.client writes from the endpoint, and Accept.
            connection.putrequest("GET", _PATH, skip_accept_encoding=True)
            connection.putheader("Accept", "application/json")
            connection.endheaders()
            response = connection.getresponse()
            status = response.status
            if 300 <= status < 400:
                raise _NoAnswer("answered with a redirect, which is not followed")
            if status != 200:
                raise _NoAnswer(f"answered with HTTP status {status}")
            declared = response.getheader("Content-Length")
            if (
                declared is not None
                and declared.strip().isdigit()
                and int(declared) > MAX_BODY_BYTES
            ):
                raise _NoAnswer("the reply is larger than 1 MiB")
            body = response.read(MAX_BODY_BYTES + 1)
        except TimeoutError:
            raise _NoAnswer("timed out waiting for the reply") from None
        except (http.client.HTTPException, OSError, ValueError) as error:
            raise _NoAnswer(f"no usable reply ({error.__class__.__name__})") from None
        if len(body) > MAX_BODY_BYTES:
            raise _NoAnswer("the reply is larger than 1 MiB")
        return body
    finally:
        connection.close()
        if sock is not None:
            sock.close()


def probe_endpoint(endpoint: Endpoint, *, timeout: float = DEFAULT_TIMEOUT) -> ServerReport:
    """Ask one endpoint for its models. Never raises for what the server does."""
    try:
        body = _fetch(endpoint, timeout)
        try:
            document = json.loads(body.decode("utf-8"), parse_constant=_refuse_constant)
        except (ValueError, RecursionError):
            raise _NoAnswer("the reply is not valid JSON") from None
        models = _models_from(document)
    except _NoAnswer as refused:
        return ServerReport(endpoint, False, refused.listening, refused.reason)
    return ServerReport(endpoint, True, True, "", models)


def probe(ports: Iterable[int], *, timeout: float = DEFAULT_TIMEOUT) -> list[ServerReport]:
    """Ask each port on ``127.0.0.1`` in turn, one request and one deadline each."""
    return [probe_endpoint(Endpoint.on_port(port), timeout=timeout) for port in ports]
