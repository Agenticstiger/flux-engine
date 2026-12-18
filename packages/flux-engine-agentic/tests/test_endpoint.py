# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The loopback rule: what an endpoint may be, and every form that is refused."""

from __future__ import annotations

import random
import re

import pytest

from flux_engine.core.errors import FluxError
from flux_engine_agentic.endpoint import Endpoint, parse_endpoint, parse_port

pytestmark = pytest.mark.unit

ACCEPTED = [
    ("http://127.0.0.1:9931", "127.0.0.1", 9931),
    ("http://127.0.0.1:9931/", "127.0.0.1", 9931),
    ("http://127.0.0.1:1", "127.0.0.1", 1),
    ("http://127.0.0.1:65535", "127.0.0.1", 65535),
    ("http://127.0.0.1:80", "127.0.0.1", 80),
    ("http://[::1]:11434", "::1", 11434),
    ("http://[::1]:11434/", "::1", 11434),
    ("http://[::1]:65535/", "::1", 65535),
]

REFUSED = [
    # host names, localhost included
    "http://localhost:9931",
    "http://LOCALHOST:9931",
    "http://localhost.:9931",
    "http://example.com:9931",
    "http://127.0.0.1.example.com:9931",
    "http://ip6-localhost:9931",
    "http://0.0.0.0:9931",
    # other addresses, in any spelling of loopback but the literal
    "http://127.0.0.2:9931",
    "http://127.1:9931",
    "http://127.000.000.001:9931",
    "http://0x7f.0.0.1:9931",
    "http://2130706433:9931",
    "http://0177.0.0.1:9931",
    "http://10.0.0.1:9931",
    "http://[::2]:9931",
    "http://[0:0:0:0:0:0:0:1]:9931",
    "http://[0::1]:9931",
    "http://[::0001]:9931",
    "http://[::]:9931",
    # IPv4-mapped and embedded forms
    "http://[::ffff:127.0.0.1]:9931",
    "http://[::FFFF:127.0.0.1]:9931",
    "http://[::ffff:7f00:1]:9931",
    "http://[::127.0.0.1]:9931",
    # zone ids
    "http://[::1%25lo0]:9931",
    "http://[::1%lo0]:9931",
    "http://[fe80::1%25en0]:9931",
    # user information
    "http://user@127.0.0.1:9931",
    "http://user:secret@127.0.0.1:9931",
    "http://:@127.0.0.1:9931",
    "http://127.0.0.1@evil.example:9931",
    "http://evil.example@127.0.0.1:9931",
    "http://user@[::1]:9931",
    # scheme
    "https://127.0.0.1:9931",
    "https://[::1]:9931",
    "HTTP://127.0.0.1:9931",
    "Http://127.0.0.1:9931",
    "ftp://127.0.0.1:9931",
    "127.0.0.1:9931",
    "//127.0.0.1:9931",
    "http:127.0.0.1:9931",
    "http:/127.0.0.1:9931",
    "http:///127.0.0.1:9931",
    "",
    "http://",
    # path, query, fragment
    "http://127.0.0.1:9931/v1",
    "http://127.0.0.1:9931/v1/models",
    "http://127.0.0.1:9931//",
    "http://127.0.0.1:9931?x=1",
    "http://127.0.0.1:9931/?x=1",
    "http://127.0.0.1:9931#frag",
    "http://127.0.0.1:9931/#frag",
    "http://127.0.0.1:9931?",
    "http://127.0.0.1:9931#",
    "http://[::1]:9931/v1",
    "http://127.0.0.1:9931/.",
    "http://127.0.0.1:9931/%2e",
    "http://127.0.0.1:9931\\",
    # the port: missing, out of range, malformed
    "http://127.0.0.1",
    "http://127.0.0.1/",
    "http://127.0.0.1:",
    "http://127.0.0.1:/",
    "http://[::1]",
    "http://[::1]/",
    "http://[::1]:",
    "http://127.0.0.1:0",
    "http://127.0.0.1:65536",
    "http://127.0.0.1:99999",
    "http://127.0.0.1:100000",
    "http://127.0.0.1:-1",
    "http://127.0.0.1:+80",
    "http://127.0.0.1:080",
    "http://127.0.0.1:0080",
    "http://127.0.0.1:00",
    "http://127.0.0.1:8 0",
    "http://127.0.0.1:80:80",
    "http://127.0.0.1:80.0",
    "http://127.0.0.1:0x50",
    "http://127.0.0.1:1e3",
    "http://127.0.0.1:http",
    "http://[::1]:080",
    "http://[::1]:0",
    "http://[::1]:65536",
    "http://[::1]x:9931",
    "http://[::1:9931",
    "http://::1:9931",
    "http://[::1]]:9931",
    "http://[[::1]]:9931",
    "http://127.0.0.1]:9931",
    "http://[127.0.0.1]:9931",
    # white space, controls and characters that are not ASCII
    " http://127.0.0.1:9931",
    "http://127.0.0.1:9931 ",
    "http://127.0.0.1:9931\n",
    "http://127.0.0.1:9931\r\n",
    "http://127.0.0.1:9931\t",
    "http://127.0.0.1: 9931",
    "http://127.0.0.1 :9931",
    "http://127.0.0.1:9931\x00",
    "http://127.0.0.1:9931\x7f",
    "http://127.0.0.1:٩٩٣١",
    "http://127.0.0.1:９９３１",
    "http://127.0.0.1:9931​",
    "http://127.0.0.١:9931",
    "http://１２７.0.0.1:9931",
    "http://127.0.0.1。:9931",
    "http://127。0。0。1:9931",
    "http://127.0.0.1:9931 ",
    "http://‮127.0.0.1:9931",
]


@pytest.mark.parametrize(("text", "host", "port"), ACCEPTED)
def test_a_literal_loopback_address_and_a_port_is_accepted(text: str, host: str, port: int) -> None:
    assert parse_endpoint(text) == Endpoint(host, port)


@pytest.mark.parametrize("text", REFUSED)
def test_every_other_form_is_refused_with_the_endpoint_code(text: str) -> None:
    with pytest.raises(FluxError) as refused:
        parse_endpoint(text)
    assert refused.value.code.code == "FLX-4106"


@pytest.mark.parametrize("value", [None, 9931, b"http://127.0.0.1:9931", ["http://127.0.0.1:1"]])
def test_a_value_that_is_not_text_is_refused(value: object) -> None:
    with pytest.raises(FluxError) as refused:
        parse_endpoint(value)  # type: ignore[arg-type]
    assert refused.value.code.code == "FLX-4106"


def test_a_refusal_names_what_is_wrong_and_what_an_endpoint_looks_like() -> None:
    with pytest.raises(FluxError) as refused:
        parse_endpoint("http://localhost:9931")
    message = str(refused.value)
    assert "FLX-4106" in message
    assert "host name" in message
    assert "http://127.0.0.1:PORT" in message


def test_a_refusal_quotes_a_hostile_text_safely_and_cuts_it() -> None:
    with pytest.raises(FluxError) as refused:
        parse_endpoint("http://127.0.0.1:9931\x1b[2J\nFLX-0000: forged" + "x" * 500)
    message = str(refused.value)
    assert "\x1b" not in message
    assert "\n" not in message
    assert len(message) < 600


@pytest.mark.parametrize(
    ("endpoint", "authority", "url"),
    [
        (Endpoint("127.0.0.1", 9931), "127.0.0.1:9931", "http://127.0.0.1:9931"),
        (Endpoint("::1", 11434), "[::1]:11434", "http://[::1]:11434"),
    ],
)
def test_an_endpoint_writes_itself_as_a_host_header_and_a_url(
    endpoint: Endpoint, authority: str, url: str
) -> None:
    assert endpoint.authority == authority
    assert endpoint.url == url
    assert parse_endpoint(url) == endpoint


def test_an_endpoint_on_a_port_is_on_the_ipv4_literal() -> None:
    assert Endpoint.on_port(8080) == Endpoint("127.0.0.1", 8080)


@pytest.mark.parametrize("text", ["1", "80", "9931", "65535", "11434"])
def test_a_port_is_plain_ascii_digits_from_one_to_65535(text: str) -> None:
    assert parse_port(text) == int(text)


@pytest.mark.parametrize(
    "text", ["", "0", "00", "01", "65536", "100000", "-1", "+1", " 1", "1 ", "1_0", "١", "1.0"]
)
def test_a_port_that_is_anything_else_is_not_a_port(text: str) -> None:
    with pytest.raises(ValueError):
        parse_port(text)


_ORACLE = re.compile(r"http://(127\.0\.0\.1|\[::1\]):([1-9][0-9]{0,4})/?", re.ASCII)

_PIECES = [
    "http://",
    "https://",
    "127.0.0.1",
    "[::1]",
    "::1",
    "localhost",
    ":",
    "9931",
    "0",
    "65535",
    "65536",
    "/",
    "?",
    "#",
    "@",
    "%",
    "[",
    "]",
    ".",
    " ",
    "\n",
    "\x00",
    "١",
    "１",
    "ffff",
    "x",
    "-",
    "+",
]


def test_the_parser_accepts_exactly_what_an_independent_reading_of_the_rule_accepts() -> None:
    """A seeded sweep of pieces glued together: accepted if and only if the rule says so."""
    generator = random.Random(44)
    accepted = 0
    for _ in range(20000):
        text = "".join(generator.choice(_PIECES) for _ in range(generator.randint(0, 9)))
        # Half the cases start from a valid endpoint and are damaged, so the sweep reaches
        # the neighbourhood of what is accepted and not only noise.
        if generator.random() < 0.5:
            base = generator.choice(
                ["http://127.0.0.1:9931", "http://[::1]:80/", "http://127.0.0.1:1"]
            )
            cut = generator.randint(0, len(base))
            text = base[:cut] + generator.choice(_PIECES) + base[cut:]
        expected = _ORACLE.fullmatch(text)
        allowed = expected is not None and int(expected.group(2)) <= 65535
        try:
            parsed = parse_endpoint(text)
        except FluxError as refused:
            assert not allowed, text
            assert refused.code.code == "FLX-4106"
            continue
        accepted += 1
        assert allowed, text
        assert expected is not None
        assert parsed.port == int(expected.group(2))
        assert parsed.host == ("::1" if expected.group(1) == "[::1]" else "127.0.0.1")
    assert accepted > 0


@pytest.mark.parametrize(
    ("host", "port"),
    [
        ("localhost", 9931),
        ("example.com", 80),
        ("127.0.0.2", 9931),
        ("0.0.0.0", 9931),
        ("::ffff:127.0.0.1", 9931),
        ("[::1]", 9931),
        ("127.0.0.1\r\nX: y", 9931),
        ("127.0.0.1", 0),
        ("127.0.0.1", 65536),
        ("127.0.0.1", True),
        ("127.0.0.1", "9931"),
    ],
)
def test_an_endpoint_built_directly_is_held_to_the_same_rule(host: str, port: object) -> None:
    with pytest.raises(FluxError) as raised:
        Endpoint(host, port)  # type: ignore[arg-type]
    assert str(raised.value).startswith("FLX-4106: ")
