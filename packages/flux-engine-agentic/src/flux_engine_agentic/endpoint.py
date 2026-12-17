# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The loopback rule: the one place the address of a model server is read.

An endpoint is ``http://``, a literal loopback address, ``127.0.0.1`` or ``[::1]``, and a
port. Nothing else is accepted, and there is no setting that allows another address
(MODEL-LOCK-SPEC section 2.2, ADR 0044 section 7):

* a host name, ``localhost`` included, is refused, so name resolution cannot move the
  endpoint off this machine;
* so are user information, a zone id, an IPv4-mapped form such as ``[::ffff:127.0.0.1]``,
  any other address (``127.0.0.2``, ``127.1``, ``[0:0:0:0:0:0:0:1]``) and ``https://``;
* a path other than none or ``/``, a query and a fragment are refused;
* the port is required, and is plain ASCII digits from 1 to 65535: no sign, no space, no
  leading zero and no digit of another script.

An :class:`Endpoint` checks the same rule when it is made, so a record built directly, without
:func:`parse_endpoint`, cannot hold a name or another address either.

The text is read once, here, by a strict reader of its own. ``urllib.parse`` is not used:
it is lenient about exactly the forms above, and a parser that accepts what a client then
reads differently is how an endpoint moves. The result is two values, a host that is one of
two literals and a port, and the client connects to those values and to nothing parsed again.

Every refusal is ``FLX-4106``, and its message quotes the text through
:func:`flux_engine.seam.coverage.printable`, since it came from a command line or a file.
"""

from __future__ import annotations

from dataclasses import dataclass

from flux_engine.api.agentic import FLX_4106
from flux_engine.core.errors import FluxError
from flux_engine.seam.coverage import printable

__all__ = ["IPV4_LOOPBACK", "IPV6_LOOPBACK", "Endpoint", "parse_endpoint", "parse_port"]

#: The two literal hosts an endpoint may name.
IPV4_LOOPBACK = "127.0.0.1"
IPV6_LOOPBACK = "::1"

_SCHEME = "http://"

#: What a refusal quotes of the text: enough to recognise it, never a whole file's worth.
_QUOTED = 80

_FORM = "an endpoint is http://127.0.0.1:PORT or http://[::1]:PORT"

_DIGITS = frozenset("0123456789")


@dataclass(frozen=True)
class Endpoint:
    """A model server's address: a literal loopback host and a port.

    ``host`` is ``"127.0.0.1"`` or ``"::1"``; ``port`` is 1 to 65535. Build one with
    :func:`parse_endpoint`, or from a port alone with :meth:`on_port`.
    """

    host: str
    port: int

    def __post_init__(self) -> None:
        # The record checks itself too, so one built directly, not through parse_endpoint, can
        # never hold a name or another address that a socket would resolve or reach.
        port = self.port
        if (
            type(self.host) is not str
            or self.host not in (IPV4_LOOPBACK, IPV6_LOOPBACK)
            or not isinstance(port, int)
            or isinstance(port, bool)
            or not 1 <= port <= 65535
        ):
            raise FluxError(
                FLX_4106,
                "an endpoint holds the literal address 127.0.0.1 or ::1 and a port from 1 to "
                f"65535; {_FORM}",
            )

    @classmethod
    def on_port(cls, port: int) -> "Endpoint":
        """The endpoint of *port* on ``127.0.0.1``."""
        return cls(IPV4_LOOPBACK, port)

    @property
    def authority(self) -> str:
        """``host:port`` as a ``Host`` header and a URL write it, the IPv6 host in brackets."""
        host = f"[{self.host}]" if self.host == IPV6_LOOPBACK else self.host
        return f"{host}:{self.port}"

    @property
    def url(self) -> str:
        """The endpoint as a URL, without a path."""
        return f"{_SCHEME}{self.authority}"


def _refuse(text: object, reason: str) -> FluxError:
    shown = text if isinstance(text, str) else repr(text)
    cut = "..." if len(shown) > _QUOTED else ""
    return FluxError(FLX_4106, f"{printable(shown[:_QUOTED])}{cut}: {reason}; {_FORM}")


def parse_port(text: str) -> int:
    """The port *text* spells, or raise ``ValueError`` when it is not plain ASCII digits 1 to 65535."""
    if not text or len(text) > 5 or not all(char in _DIGITS for char in text) or text[0] == "0":
        raise ValueError("not a port number")
    port = int(text)
    if port > 65535:
        raise ValueError("not a port number")
    return port


def _host_and_port(authority: str, text: str) -> tuple[str, str]:
    """Split *authority* into the literal host and the text of its port, or refuse."""
    if "@" in authority:
        raise _refuse(text, "user information is refused")
    if authority.startswith("["):
        close = authority.find("]")
        if close < 0:
            raise _refuse(text, "an IPv6 address is not closed by a bracket")
        inner, rest = authority[1:close], authority[close + 1 :]
        if "%" in inner:
            raise _refuse(text, "a zone id is refused")
        if inner.lower().startswith("::ffff:") or "." in inner:
            raise _refuse(text, "an IPv4-mapped address is refused")
        if inner != IPV6_LOOPBACK:
            raise _refuse(text, "only the literal address [::1] is accepted among IPv6 addresses")
        if not rest:
            raise _refuse(text, "the port is missing")
        if not rest.startswith(":"):
            raise _refuse(text, "there is text between the address and the port")
        return IPV6_LOOPBACK, rest[1:]
    host, colon, port = authority.rpartition(":")
    if not colon:
        if authority == IPV4_LOOPBACK:
            raise _refuse(text, "the port is missing")
        raise _refuse(text, "a host name or an address other than 127.0.0.1 and [::1] is refused")
    if host != IPV4_LOOPBACK:
        if "[" in host or "]" in host or ":" in host:
            raise _refuse(text, "the address is not a literal 127.0.0.1 or [::1]")
        raise _refuse(
            text,
            "a host name, or an address other than 127.0.0.1 and [::1], is refused; "
            "name resolution could move it off this machine",
        )
    return IPV4_LOOPBACK, port


def parse_endpoint(text: str) -> Endpoint:
    """Read *text* as an endpoint, or raise ``FluxError`` ``FLX-4106`` naming what is wrong.

    Accepts ``http://127.0.0.1:PORT`` and ``http://[::1]:PORT``, each with one optional final
    ``/``. Nothing is resolved, connected to or sent.
    """
    if not isinstance(text, str):
        raise _refuse(text, "an endpoint is text")
    if not text.isascii() or not text.isprintable() or any(char.isspace() for char in text):
        raise _refuse(text, "only printable ASCII characters without spaces are accepted")
    if not text.startswith(_SCHEME):
        if text.startswith("https://"):
            raise _refuse(
                text, "https is refused: on loopback it protects nothing the rule does not"
            )
        raise _refuse(text, "the scheme is http, written in lower case")
    rest = text[len(_SCHEME) :]
    end = len(rest)
    for mark in "/?#":
        found = rest.find(mark)
        if found != -1:
            end = min(end, found)
    authority, tail = rest[:end], rest[end:]
    if tail not in ("", "/"):
        if "?" in tail:
            raise _refuse(text, "a query is refused")
        if "#" in tail:
            raise _refuse(text, "a fragment is refused")
        raise _refuse(text, "a path is refused")
    host, port_text = _host_and_port(authority, text)
    try:
        port = parse_port(port_text)
    except ValueError:
        raise _refuse(
            text,
            "the port is not plain ASCII digits from 1 to 65535 (no sign, space or leading zero)",
        ) from None
    return Endpoint(host, port)
