# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""One test per refusal code, and every bound refused before anything is allocated."""

from __future__ import annotations

import json
from typing import Any, Callable

import pytest

from flux_engine.core.errors import FluxError
from tests.sample.conftest import contract, fixture_text, rows_of

pytestmark = pytest.mark.unit


def _refused(sample: Callable[..., Any], text: Any, code: str, **options: Any) -> str:
    with pytest.raises(FluxError) as caught:
        sample(text, **options)
    assert caught.value.code.code == code, str(caught.value)
    return str(caught.value)


@pytest.mark.parametrize(
    "text",
    [
        "a: [unclosed",
        "- a list\n- not a mapping\n",
        "fluidVersion: '0.7.7'\n---\nfluidVersion: '0.7.7'\n",
        json.dumps({"kind": "DataProduct"}),
        contract([{"name": "a", "type": "int"}], version="0.6.0"),
        contract([{"type": "int"}]),
        contract([{"name": "a"}]),
        contract([{"name": "a", "type": "int"}, {"name": "a", "type": "int"}]),
        contract([{"name": "s", "type": "int", "fields": [{"name": "x", "type": "int"}]}]),
        "\xff\xfe".encode("latin-1"),
        "a: &x [*x]\n",
    ],
)
def test_flx_3410_text_that_is_not_a_readable_contract(sample: Any, text: Any) -> None:
    _refused(sample, text, "FLX-3410")


def test_flx_3410_names_the_versions_it_reads(sample: Any) -> None:
    message = _refused(
        sample, contract([{"name": "a", "type": "int"}], version="0.6.0"), "FLX-3410"
    )
    assert "0.7.7" in message


def test_flx_3411_a_port_that_does_not_exist_lists_the_ports(sample: Any) -> None:
    message = _refused(sample, fixture_text("streams"), "FLX-3411", port="nope")
    assert "readings" in message and "ingest-readings/stream" in message


@pytest.mark.parametrize(
    ("declared", "named"),
    [
        ("time", "a time of day"),
        ("interval", "duration"),
        ("geography", "geospatial"),
        ("hll", "sketch"),
        ("decimal", "precision"),
        ("decimal(3,4)", "precision"),
        ("mystery", "not a type"),
        ("ARRAY<INT", "not a type"),
        ("MAP<STRING>", "cannot be read"),
        ("STRUCT<1>", "cannot be read"),
    ],
)
def test_flx_3412_a_type_without_values_names_the_column_and_the_type(
    sample: Any, declared: str, named: str
) -> None:
    message = _refused(sample, contract([{"name": "col", "type": declared}]), "FLX-3412")
    assert "col" in message and named in message


def test_flx_3412_a_map_key_must_be_a_scalar(sample: Any) -> None:
    _refused(sample, contract([{"name": "m", "type": "MAP<ARRAY<INT>, INT>"}]), "FLX-3412")


def test_flx_3412_a_column_name_with_a_control_separator(sample: Any) -> None:
    _refused(sample, contract([{"name": "a\x1fb", "type": "int"}]), "FLX-3412")


@pytest.mark.parametrize(
    "column",
    [
        {
            "name": "c",
            "type": "int",
            "validationRules": [{"type": "custom", "constraint": "is_prime(c)"}],
        },
        {
            "name": "c",
            "type": "string",
            "validationRules": [{"type": "regex", "constraint": "^(?=a)b$"}],
        },
        {
            "name": "c",
            "type": "string",
            "validationRules": [{"type": "regex", "constraint": "^a\\bb$"}],
        },
        {
            "name": "c",
            "type": "string",
            "validationRules": [{"type": "regex", "constraint": "(a)\\1"}],
        },
        {
            "name": "c",
            "type": "int",
            "validationRules": [{"type": "range", "constraint": "roughly ten"}],
        },
        {
            "name": "c",
            "type": "string",
            "validationRules": [{"type": "range", "constraint": ">= 1"}],
        },
        {
            "name": "c",
            "type": "int",
            "validationRules": [{"type": "range", "constraint": ">= 5 and <= 4"}],
        },
        {"name": "c", "type": "int", "validationRules": [{"type": "regex", "constraint": "^1$"}]},
        {
            "name": "c",
            "type": "date",
            "validationRules": [{"type": "range", "constraint": "after lunch"}],
        },
        {
            "name": "c",
            "type": "int",
            "validationRules": [{"type": "enum", "constraint": "'one', 'two'"}],
        },
        {"name": "c", "type": "string", "identifierFormat": [{"mask": "AA-9999"}]},
        {"name": "c", "type": "varchar(3)", "semanticType": "email"},
        {
            "name": "c",
            "type": "varchar(2)",
            "validationRules": [{"type": "regex", "constraint": "^[a-z]{3}$"}],
        },
    ],
)
def test_flx_3413_a_constraint_that_cannot_be_honoured_names_the_column(
    sample: Any, column: dict
) -> None:
    assert "c" in _refused(sample, contract([column]), "FLX-3413")


def test_flx_3413_a_unique_column_with_too_few_values(sample: Any) -> None:
    columns = [{"name": "flag", "type": "boolean"}]
    extra = {"semantics": {"entities": [{"name": "flag", "type": "primary"}]}}
    message = _refused(sample, contract(columns, extra=extra), "FLX-3413", rows=3)
    assert "flag" in message and "fewer than the 3 rows" in message


@pytest.mark.parametrize(
    ("options", "text", "said"),
    [
        ({"rows": 10_001}, None, "10000"),
        ({"seed": "s" * 65}, None, "64"),
        ({}, "x: " + "a" * (1024 * 1024), "1048576"),
        ({"rows": 10_000}, "wide", "1000000"),
        ({}, contract([{"name": "deep", "type": "ARRAY<" * 17 + "INT" + ">" * 17}]), "16"),
    ],
)
def test_flx_3414_a_bound_states_the_value_and_the_limit(
    sample: Any, options: dict, text: Any, said: str
) -> None:
    if text == "wide":
        text = _wide()
    elif text is None:
        text = contract([{"name": "a", "type": "int"}])
    assert said in _refused(sample, text, "FLX-3414", **options)


def _wide() -> str:
    """101 columns: 10,000 rows of it are 1,010,000 cells, past the bound."""
    return contract([{"name": f"c{i}", "type": "int"} for i in range(101)])


def test_flx_3414_a_document_nested_past_its_bound(sample: Any) -> None:
    _refused(sample, "a: " + "[" * 80 + "]" * 80, "FLX-3410")


def test_bounds_are_refused_before_any_value_is_made(
    sample: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import flux_engine.sample.run as run

    def no(*_: Any, **__: Any) -> Any:
        raise AssertionError("a maker was built for a refused request")

    monkeypatch.setattr(run, "maker_for", no)
    _refused(sample, _wide(), "FLX-3414", rows=10_000)
    _refused(sample, fixture_text("nested-0.7.7"), "FLX-3411", port="nope")
    _refused(sample, fixture_text("nested-0.7.7"), "FLX-3419", rows=0)


@pytest.mark.parametrize("where", ["exposes", "column", "nested"])
def test_flx_3416_a_ref_anywhere_is_refused_and_never_followed(sample: Any, where: str) -> None:
    if where == "exposes":
        text = json.dumps(
            {"fluidVersion": "0.7.7", "exposes": [{"$ref": "https://example.test/x.json"}]}
        )
    elif where == "column":
        text = contract([{"name": "a", "type": "int", "$ref": "./other.yaml"}])
    else:
        text = contract(
            [
                {
                    "name": "a",
                    "type": "struct",
                    "fields": [{"name": "b", "type": "int", "x": {"$ref": "#/a"}}],
                }
            ]
        )
    _refused(sample, text, "FLX-3416")


def test_flx_3417_a_deadline_that_passes_between_chunks(sample: Any) -> None:
    ticks = iter([0.0, 0.0] + [100.0] * 1000)
    _refused(
        sample,
        fixture_text("nested-0.7.7"),
        "FLX-3417",
        rows=600,
        deadline=1,
        clock=lambda: next(ticks),
    )


def test_flx_3418_a_contract_with_no_port(sample: Any) -> None:
    text = json.dumps({"fluidVersion": "0.7.7", "exposes": [{"exposeId": "x", "kind": "table"}]})
    _refused(sample, text, "FLX-3418")
    _refused(
        sample,
        fixture_text("streams").replace("exposes:", "unused:"),
        "FLX-3418",
        input_streams=False,
    )


@pytest.mark.parametrize(
    "options",
    [
        {"rows": 0},
        {"rows": "10"},
        {"rows": True},
        {"seed": ""},
        {"seed": "a b"},
        {"seed": "é"},
        {"as_of": "31/01/2026"},
        {"as_of": "2026-02-30"},
        {"deadline": 0},
        {"deadline": "1"},
        {"port": 3},
    ],
)
def test_flx_3419_an_option_that_is_not_usable(sample: Any, options: dict) -> None:
    _refused(sample, contract([{"name": "a", "type": "int"}]), "FLX-3419", **options)


def test_every_sample_code_has_an_explain_page() -> None:
    from flux_engine.core.errors import ensure_core_codes_loaded, get

    ensure_core_codes_loaded()
    for code in (
        "FLX-3410",
        "FLX-3411",
        "FLX-3412",
        "FLX-3413",
        "FLX-3414",
        "FLX-3416",
        "FLX-3417",
        "FLX-3418",
        "FLX-3419",
    ):
        assert get(code).title


@pytest.mark.parametrize("declared", ["decimal(6)", "NUMERIC(4)", "decimal(00006,0)"])
def test_a_decimal_with_a_precision_alone_samples_whole_numbers(sample: Any, declared: str) -> None:
    """``decimal(p)`` is ``decimal(p,0)``, as the engine reads it."""
    document = sample(contract([{"name": "fee", "type": declared}]), rows=5)
    for row in rows_of(document):
        value = row[0] if isinstance(row, list) else row["fee"]
        assert "." not in str(value)
