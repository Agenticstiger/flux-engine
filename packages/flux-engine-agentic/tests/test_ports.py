# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The probe list: the default, ``FLUX_MODEL_PROBE_PORTS``, ``--port``, and what is refused."""

from __future__ import annotations

import pytest

from flux_engine.core.errors import FluxError
from flux_engine_agentic.probe import PORTS_ENVIRONMENT_VARIABLE, default_ports, ports_from

pytestmark = pytest.mark.unit

VARIABLE = "FLUX_MODEL_PROBE_PORTS"


def test_the_default_list_is_the_documented_one_in_order() -> None:
    assert default_ports() == (11434, 1234, 9931, 8080, 8000)


def test_the_variable_is_named_as_documented() -> None:
    assert PORTS_ENVIRONMENT_VARIABLE == VARIABLE


def test_with_neither_the_default_list_is_used() -> None:
    assert ports_from(None, {}) == default_ports()
    assert ports_from([], {}) == default_ports()


def test_the_variable_sets_the_list_in_its_order() -> None:
    assert ports_from(None, {VARIABLE: "9931,11434,8080"}) == (9931, 11434, 8080)
    assert ports_from(None, {VARIABLE: "1"}) == (1,)
    assert ports_from(None, {VARIABLE: "65535"}) == (65535,)


def test_an_empty_variable_counts_as_unset() -> None:
    assert ports_from(None, {VARIABLE: ""}) == default_ports()


def test_port_options_win_over_the_variable_and_the_variable_is_then_not_read() -> None:
    assert ports_from([9931, 8080], {VARIABLE: "1,2,3"}) == (9931, 8080)
    assert ports_from(["9931"], {VARIABLE: "not ports"}) == (9931,)


def test_a_port_named_twice_is_kept_once_at_its_first_place() -> None:
    assert ports_from(None, {VARIABLE: "9931,8080,9931,8080,1234"}) == (9931, 8080, 1234)
    assert ports_from([8080, 9931, 8080], {}) == (8080, 9931)


@pytest.mark.parametrize(
    "value",
    [
        "0",
        "65536",
        "99999",
        "100000",
        "-1",
        "+80",
        "080",
        "1,,2",
        ",1",
        "1,",
        ",",
        " 1",
        "1 ",
        "1, 2",
        "1 ,2",
        "1;2",
        "1:2",
        "1.5",
        "0x50",
        "1e3",
        "http",
        "80\n",
        "80\x00",
        "١٢",
        "８０",
        "1_000",
    ],
)
def test_a_variable_that_is_anything_but_ascii_port_numbers_is_refused(value: str) -> None:
    with pytest.raises(FluxError) as refused:
        ports_from(None, {VARIABLE: value})
    assert refused.value.code.code == "FLX-4107"
    assert VARIABLE in str(refused.value)


@pytest.mark.parametrize(
    "port", [0, -1, 65536, 100000, True, False, 1.5, None, "", "0", "080", "+80", " 80", "١", "x"]
)
def test_a_port_option_that_is_not_a_port_is_refused(port: object) -> None:
    with pytest.raises(FluxError) as refused:
        ports_from([port], {})  # type: ignore[list-item]
    assert refused.value.code.code == "FLX-4107"
    assert "--port" in str(refused.value)


def test_a_refusal_quotes_a_hostile_value_safely() -> None:
    with pytest.raises(FluxError) as refused:
        ports_from(None, {VARIABLE: "80\x1b[2J\nFLX-0000: forged"})
    message = str(refused.value)
    assert "\x1b" not in message
    assert "\n" not in message
