# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Untrusted contract text at the edges: exact arithmetic, honest bounds, and refusals by name.

Each case here was a sample that broke a declared constraint, crashed with an exception that is
not a ``FluxError``, or spent work or memory past what its bounds state. Every one now makes
values that keep the declaration, or is refused with its code before anything is made.
"""

from __future__ import annotations

import decimal
import json
import re
from datetime import date
from typing import Any, Callable, Dict, List
from unittest import mock

import pytest

from flux_engine.core.errors import FluxError
from tests.sample.conftest import contract, fixture_text, rows_of

pytestmark = pytest.mark.unit

_KEYED = {"semantics": {"entities": [{"name": "a", "type": "primary"}]}}


@pytest.fixture
def before_any_maker(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail the test if a port's makers are built: the refusal must come from the read."""

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a port's makers were built before the refusal")

    monkeypatch.setattr("flux_engine.sample.run._PortMaker", refuse)


@pytest.fixture
def before_any_row(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail the test if any row is made: the refusal must come before the rows."""

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a row was made before the refusal")

    monkeypatch.setattr("flux_engine.sample.run._PortMaker.make", refuse)


def _refused(sample: Callable[..., Any], text: Any, code: str, **options: Any) -> str:
    with pytest.raises(FluxError) as caught:
        sample(text, **options)
    assert caught.value.code.code == code, str(caught.value)
    return str(caught.value)


def _column(sample: Callable[..., Any], column: Dict[str, Any], **options: Any) -> List[Any]:
    extra = options.pop("extra", None)
    document = sample(contract([dict(column, name="a")], extra=extra), **options)
    return [row["a"] for row in rows_of(document)]


def _ranged(kind: str, constraint: str) -> Dict[str, Any]:
    return {
        "type": kind,
        "required": True,
        "validationRules": [{"type": "range", "constraint": constraint}],
    }


# ---------------------------------------------------------------------------
# Decimal arithmetic is exact and never reads the caller's context
# ---------------------------------------------------------------------------


_WIDE = [
    {
        "name": "near",
        **_ranged(
            "decimal(38,0)", ">= 12345678901234567890123456781 and <= 12345678901234567890123456789"
        ),
    },
    {"name": "top", **_ranged("decimal(38,0)", ">= 99999999999999999999999999999999999990")},
    {"name": "fine", "type": "decimal(76,76)", "required": True},
    {
        "name": "huge",
        **_ranged(
            "decimal(76,0)",
            ">= 9999999999999999999999999999999999999999999999999999999999999999999999999990",
        ),
    },
    {"name": "gauge", **_ranged("double", ">= -1e300 and <= 1e300")},
    {"name": "tiny", **_ranged("double", ">= -1e-300 and <= 1e-300")},
]


def test_wide_decimals_stay_inside_their_declared_range(sample: Any) -> None:
    rows = rows_of(sample(contract(_WIDE), rows=40))
    for row in rows:
        near = int(row["near"])
        assert 12345678901234567890123456781 <= near <= 12345678901234567890123456789
        assert int(row["top"]) >= 99999999999999999999999999999999999990
        assert len(row["top"]) == 38
        fine = decimal.Decimal(row["fine"])
        assert fine.as_tuple().exponent == -76 and abs(fine) < 1
        assert len(row["huge"]) == 76
        assert abs(decimal.Decimal(row["gauge"])) <= decimal.Decimal("1e300")
        assert abs(decimal.Decimal(row["tiny"])) <= decimal.Decimal("1e-300")


def test_the_bytes_do_not_depend_on_the_callers_decimal_context(sample: Any) -> None:
    text = contract(_WIDE)
    plain = sample(text, rows=40)
    with decimal.localcontext() as context:
        context.prec = 5
        context.rounding = decimal.ROUND_DOWN
        context.traps[decimal.Inexact] = True
        context.traps[decimal.Rounded] = True
        narrow = sample(text, rows=40)
    with decimal.localcontext() as context:
        context.prec = 200
        wide = sample(text, rows=40)
    assert narrow == plain == wide


def test_unique_wide_decimals_are_distinct(sample: Any) -> None:
    for column in (
        _ranged("decimal(38,0)", ">= 1000000000000000000000000000000"),
        {"type": "decimal(76,76)"},
    ):
        values = _column(sample, column, rows=50, extra=_KEYED)
        assert len(set(values)) == 50


def test_a_range_bound_with_a_huge_exponent_is_refused_at_once(
    sample: Any, before_any_maker: None
) -> None:
    for column in (
        _ranged("bigint", ">= 1e1000000"),
        _ranged("decimal(10,2)", "<= 1e999999999"),
        _ranged("double", "<= 1e999999999"),
        _ranged("double", "<= 1e-999999999 and >= -1e-999999999"),
        _ranged("int", "<= 1" + "0" * 5000),
    ):
        message = _refused(sample, contract([dict(column, name="a")]), "FLX-3413")
        assert "a:" in message


# ---------------------------------------------------------------------------
# Dates, timestamps and the as-of day
# ---------------------------------------------------------------------------


def test_a_strict_low_date_bound_is_kept(sample: Any) -> None:
    values = _column(sample, _ranged("date", "> '2026-01-10' and < '2026-01-12'"), rows=30)
    assert set(values) == {"2026-01-11"}


def test_an_as_of_on_the_first_day_still_samples_timestamps(sample: Any) -> None:
    text = contract([{"name": "a", "type": "timestamp", "required": True}])
    values = [row["a"] for row in rows_of(sample(text, rows=20, as_of="0001-01-01"))]
    assert all(v.startswith("0001-") for v in values)
    sample(fixture_text("streams"), rows=20, as_of="0001-01-01")
    sample(fixture_text("streams"), rows=20, as_of="9999-12-31")


# ---------------------------------------------------------------------------
# Allowed values keep the column's type and range
# ---------------------------------------------------------------------------


def _enum(kind: str, values: str, *rules: Dict[str, str]) -> Dict[str, Any]:
    return {
        "type": kind,
        "required": True,
        "validationRules": [{"type": "enum", "constraint": values}, *rules],
    }


def test_allowed_values_outside_the_range_are_never_made(sample: Any) -> None:
    at_least_ten = {"type": "range", "constraint": ">= 10"}
    assert set(_column(sample, _enum("decimal(5,2)", "('1','50')", at_least_ten), rows=20)) == {
        "50.00"
    }
    assert set(_column(sample, _enum("double", "('1','50')", at_least_ten), rows=20)) == {"50"}
    dates = _enum(
        "date", "('2020-01-01','2026-01-05')", {"type": "range", "constraint": ">= '2026-01-01'"}
    )
    assert set(_column(sample, dates, rows=20)) == {"2026-01-05"}


@pytest.mark.parametrize(
    ("kind", "values"),
    [
        ("decimal(5,2)", "('1.234','2')"),
        ("date", "('2026-02-30','2026-01-01')"),
        ("date", "('2026-13-45')"),
        ("double", "('1e400')"),
    ],
)
def test_an_allowed_value_that_is_not_a_value_of_the_type_is_refused(
    sample: Any, kind: str, values: str
) -> None:
    _refused(sample, contract([dict(_enum(kind, values), name="a")]), "FLX-3413")


def test_allowed_decimals_past_the_precision_are_left_out(sample: Any) -> None:
    assert set(_column(sample, _enum("decimal(5,2)", "('123456','7.5')"), rows=10)) == {"7.50"}


# ---------------------------------------------------------------------------
# Fixed-length text
# ---------------------------------------------------------------------------


def test_a_fixed_length_above_the_longest_text_is_refused(sample: Any) -> None:
    for declared in ("char(2000000000)", "char(65)", "nchar(100)"):
        message = _refused(sample, contract([{"name": "a", "type": declared}]), "FLX-3414")
        assert "64" in message
    assert {len(v) for v in _column(sample, {"type": "char(64)", "required": True}, rows=5)} == {64}


def test_fixed_length_text_is_always_its_length(sample: Any) -> None:
    _refused(sample, contract([dict(_enum("char(4)", "('ab','abcd')"), name="a")]), "FLX-3413")
    _refused(
        sample, contract([{"name": "a", "type": "char(40)", "semanticType": "email"}]), "FLX-3413"
    )
    values = _column(sample, {"type": "char(36)", "semanticType": "uuid", "required": True}, rows=5)
    assert {len(v) for v in values} == {36}
    assert set(_column(sample, _enum("char(4)", "('abcd')"), rows=3)) == {"abcd"}


# ---------------------------------------------------------------------------
# Constraints on nested columns are honoured or refused, never dropped
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "column",
    [
        {"type": "array<int>", "validationRules": [{"type": "range", "constraint": ">= 1000000"}]},
        {"type": "array<int>", "validationRules": [{"type": "custom", "constraint": "x"}]},
        {
            "type": "struct",
            "fields": [{"name": "b", "type": "int"}],
            "validationRules": [{"type": "regex", "constraint": "x"}],
        },
        {"type": "array<string>", "identifierFormat": ["uuid"]},
        {"type": "map<string,int>", "validationRules": [{"type": "enum", "constraint": "('x')"}]},
        {"type": "array", "element": {"type": "string"}, "semanticType": "email"},
        {"type": "object", "validationRules": [{"type": "range", "constraint": ">= 1"}]},
    ],
)
def test_a_constraint_on_a_nested_column_is_refused_by_name(
    sample: Any, column: Dict[str, Any]
) -> None:
    assert "a:" in _refused(sample, contract([dict(column, name="a")]), "FLX-3413")


def test_a_key_on_a_nested_column_is_refused_by_name(sample: Any) -> None:
    text = contract([{"name": "a", "type": "array<int>"}], extra=_KEYED)
    assert "a" in _refused(sample, text, "FLX-3413")


def test_a_rule_on_a_nested_columns_scalar_parts_is_kept(sample: Any) -> None:
    column = {
        "type": "array",
        "element": {
            "type": "string",
            "validationRules": [{"type": "regex", "constraint": "^[a-c]$"}],
        },
    }
    for value in _column(sample, column, rows=20):
        assert value is None or all(re.fullmatch("[a-c]", v) for v in value if v is not None)


# ---------------------------------------------------------------------------
# Regex: bounded work, no lone surrogates, ASCII digits only
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "pattern",
    [
        "((((()){1000}){1000}){1000}){1000}x",
        "(((a{0}){1000}){1000}){1000}",
        "((a?){1000}){1000}",
    ],
)
def test_a_regex_whose_repeats_multiply_past_the_work_bound_is_refused(
    sample: Any, pattern: str, before_any_maker: None
) -> None:
    column = {"type": "string", "validationRules": [{"type": "regex", "constraint": pattern}]}
    message = _refused(sample, contract([dict(column, name="a")]), "FLX-3420")
    assert "a:" in message


def test_a_wide_class_makes_text_and_never_a_lone_surrogate(sample: Any) -> None:
    pattern = "[ -￿]{5}"
    column = {
        "type": "string",
        "required": True,
        "validationRules": [{"type": "regex", "constraint": pattern}],
    }
    for value in _column(sample, column, rows=300):
        assert re.fullmatch(pattern, value)
        assert not any(0xD800 <= ord(c) <= 0xDFFF for c in value)
        value.encode("utf-8")


def test_a_class_across_the_surrogate_block_makes_only_its_text_ends(sample: Any) -> None:
    column = {
        "type": "string",
        "required": True,
        "validationRules": [{"type": "regex", "constraint": "[\ud7ff-\ue000]"}],
    }
    assert set(_column(sample, column, rows=50)) == {"\ud7ff", "\ue000"}
    held = dict(column, validationRules=[{"type": "regex", "constraint": "[\ud800-\udfff]"}])
    _refused(sample, contract([dict(held, name="a")]), "FLX-3410")


@pytest.mark.parametrize(
    ("column", "code"),
    [
        ({"type": "decimal(1²,0)"}, "FLX-3412"),
        ({"type": "decimal(5,²)"}, "FLX-3412"),
        ({"type": "varchar(²)"}, "FLX-3412"),
        ({"type": "char(²)"}, "FLX-3412"),
        ({"type": "timestamp(²)"}, "FLX-3412"),
        (
            {"type": "string", "validationRules": [{"type": "regex", "constraint": "a{²}"}]},
            "FLX-3413",
        ),
        (
            {"type": "string", "validationRules": [{"type": "regex", "constraint": "a{٣}"}]},
            "FLX-3413",
        ),
        ({"type": "int", "validationRules": [{"type": "range", "constraint": ">= ٣"}]}, "FLX-3413"),
    ],
)
def test_digits_outside_ascii_are_refused_not_crashed_on(
    sample: Any, column: Dict[str, Any], code: str
) -> None:
    _refused(sample, contract([dict(column, name="a")]), code)


def test_repeat_counts_and_alternatives_count_distinct_values_exactly(sample: Any) -> None:
    repeat = {"type": "string", "validationRules": [{"type": "regex", "constraint": "a{0,3}"}]}
    assert len(set(_column(sample, repeat, rows=2, extra=_KEYED))) == 2
    assert "at most 4 values" in _refused(
        sample, contract([dict(repeat, name="a")], extra=_KEYED), "FLX-3413", rows=3
    )
    same = {"type": "string", "validationRules": [{"type": "regex", "constraint": "(a|a)"}]}
    assert "at most 1 values" in _refused(
        sample, contract([dict(same, name="a")], extra=_KEYED), "FLX-3413", rows=1
    )


# ---------------------------------------------------------------------------
# Text that is not text, and ids that could forge output lines
# ---------------------------------------------------------------------------


def test_a_lone_surrogate_anywhere_is_refused(sample: Any) -> None:
    escaped = contract([{"name": "a\ud800b", "type": "int"}])
    assert "\\ud800" in escaped
    _refused(sample, escaped, "FLX-3410")
    _refused(sample, contract([dict(_enum("string", "('ok','\ud800')"), name="a")]), "FLX-3410")
    raw = "fluidVersion: '0.7.7'\nexposes:\n  - exposeId: p\n    contract:\n      schema:\n        - {name: \ud800, type: int}\n"
    _refused(sample, raw, "FLX-3410")


@pytest.mark.parametrize("name", ["a\nb", "a\rb", "a\x00b", "a\x7fb", "a\x85b", "a b", "a￾b"])
def test_a_control_character_in_a_name_or_an_id_is_refused(sample: Any, name: str) -> None:
    _refused(sample, contract([{"name": name, "type": "int"}]), "FLX-3412")
    _refused(sample, contract([{"name": "a", "type": "int"}], expose_id=name), "FLX-3412")


def test_the_port_header_line_quotes_the_id() -> None:
    from flux_engine.stages.sample import sample as stage

    text = contract([{"name": "a", "type": "int"}], expose_id='shelf "west": 9 rows')
    result = stage(text, rows=2, seed="t", as_of="2026-01-31")
    assert result.exit_code == 0
    header = result.stdout.splitlines()[0]
    assert header.startswith('# output "shelf \\"west\\": 9 rows": 2 rows, sha256:')


def test_names_and_ids_have_a_length_bound(sample: Any) -> None:
    _refused(sample, contract([{"name": "n" * 2000, "type": "int"}]), "FLX-3414")
    _refused(sample, contract([{"name": "a", "type": "int"}], expose_id="p" * 2000), "FLX-3414")


# ---------------------------------------------------------------------------
# Wide contracts: a columns bound and an output bound, checked before work
# ---------------------------------------------------------------------------


def test_more_columns_than_the_bound_are_refused_before_work(
    sample: Any, before_any_maker: None
) -> None:
    from flux_engine.sample import BOUNDS

    columns = [{"name": f"c{i}", "type": "int"} for i in range(BOUNDS.max_columns + 1)]
    message = _refused(sample, contract(columns), "FLX-3414", rows=1)
    assert str(BOUNDS.max_columns) in message


def test_nested_fields_count_towards_the_columns_bound(sample: Any) -> None:
    from flux_engine.sample import BOUNDS

    members = [{"name": f"m{i}", "type": "int"} for i in range(BOUNDS.max_columns)]
    _refused(
        sample, contract([{"name": "s", "type": "struct", "fields": members}]), "FLX-3414", rows=1
    )


def test_output_past_the_bytes_bound_is_refused_before_work(
    sample: Any, before_any_row: None
) -> None:
    from flux_engine.sample import BOUNDS

    long_values = "(" + ",".join(f"'{c * 8000}'" for c in "abcdefgh") + ")"
    column = dict(_enum("string", long_values), name="a")
    message = _refused(sample, contract([column]), "FLX-3414", rows=BOUNDS.max_rows)
    assert "bytes" in message


def test_a_class_is_held_as_ranges_so_aliased_columns_stay_small(sample: Any) -> None:
    import tracemalloc

    column = {"type": "string", "validationRules": [{"type": "regex", "constraint": "[ -￿]" * 30}]}
    text = contract([dict(column, name=f"c{i}") for i in range(200)])
    tracemalloc.start()
    try:
        sample(text, rows=1)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 64 * 1024 * 1024, f"{peak / 2**20:.1f} MiB for 200 wide classes"


# ---------------------------------------------------------------------------
# Keys, ids and declarations the read holds to
# ---------------------------------------------------------------------------


def test_a_composite_key_needs_only_one_member_unique(sample: Any) -> None:
    text = json.dumps(
        {
            "fluidVersion": "0.7.7",
            "exposes": [
                {
                    "exposeId": "loans",
                    "contract": {
                        "schema": [
                            {"name": "returned", "type": "boolean", "required": True},
                            {"name": "loan_id", "type": "int", "required": True},
                        ]
                    },
                },
                {
                    "exposeId": "members",
                    "contract": {
                        "schema": [
                            {"name": "returned", "type": "boolean", "required": True},
                            {"name": "loan_id", "type": "int", "required": True},
                        ]
                    },
                    "semantics": {
                        "relationships": [
                            {
                                "name": "loan",
                                "cardinality": "one_to_one",
                                "fromColumns": ["returned", "loan_id"],
                                "to": "loans",
                                "toColumns": ["returned", "loan_id"],
                            }
                        ]
                    },
                },
            ],
        }
    )
    document = sample(text, rows=50, port="loans")
    pairs = [(row["returned"], row["loan_id"]) for row in rows_of(document)]
    assert len(set(pairs)) == 50


def test_required_is_true_or_false(sample: Any) -> None:
    for value in ("true", 1, 1.5, "yes"):
        _refused(sample, contract([{"name": "a", "type": "int", "required": value}]), "FLX-3410")


def test_two_ports_with_one_id_are_refused(sample: Any) -> None:
    document = json.loads(contract([{"name": "a", "type": "int"}]))
    document["exposes"].append(dict(document["exposes"][0]))
    _refused(sample, json.dumps(document), "FLX-3410")
    document = json.loads(contract([{"name": "a", "type": "int"}], expose_id="ingest/stream"))
    document["builds"] = [
        {"id": "ingest", "properties": {"stream": {"schema": [{"name": "a", "type": "int"}]}}}
    ]
    _refused(sample, json.dumps(document), "FLX-3410")


def test_a_str_contract_holding_a_lone_surrogate_is_refused_not_crashed_on(sample: Any) -> None:
    _refused(sample, "fluidVersion: '0.7.7'\nx: \udc80\n", "FLX-3410")


def test_every_refusal_of_a_seed_names_the_option() -> None:
    from flux_engine.sample.errors import FLX_3414, FLX_3419

    assert "seed" in FLX_3414.explanation and "64" not in FLX_3419.explanation


def test_today_is_still_the_default_as_of(sample: Any) -> None:
    from flux_engine.sample import sample_contract

    document = sample_contract(
        contract([{"name": "a", "type": "date"}]), rows=2, today=lambda: date(2026, 3, 1)
    )
    assert document["reproducibility"]["asOf"] == "2026-03-01"


# ---------------------------------------------------------------------------
# The bytes written, the read's cost, and the declarations a sample must not drop
# ---------------------------------------------------------------------------


def _astral_columns(count: int) -> str:
    pattern = "[\U00010000-\U0010fffd]{64}"
    column = {"type": "varchar(64)", "required": True}
    column["validationRules"] = [{"type": "regex", "constraint": pattern}]
    return contract([dict(column, name=f"c{i}") for i in range(count)])


def test_the_output_bound_covers_the_indented_escaped_document(sample: Any) -> None:
    _refused(sample, _astral_columns(100), "FLX-3414", rows=2400)


def test_what_a_sample_writes_stays_within_its_estimate(sample: Any) -> None:
    from flux_engine.sample.run import _PortMaker

    seen: List[int] = []
    original = _PortMaker.most_bytes

    def record(self: Any) -> int:
        seen.append(original(self))
        return seen[-1]

    texts = [
        _astral_columns(3),
        fixture_text("nested-0.7.7"),
        fixture_text("streams"),
        contract([{"name": "a", "type": "uuid"}, {"name": "éÿ", "type": "varchar(5)"}]),
    ]
    for text in texts:
        seen.clear()
        with mock.patch.object(_PortMaker, "most_bytes", record):
            document = sample(text, rows=50)
        for port, most in zip(document["ports"], seen, strict=True):
            items = port.get("rows") or port.get("records")
            wrapped = {"artifacts": {"ports": [{"rows": items}]}}
            written = json.dumps(wrapped, indent=2, sort_keys=True)
            compact = json.dumps(items, ensure_ascii=False, separators=(",", ":"))
            assert len(written) <= 50 * most + 200
            assert len(compact.encode("utf-8")) <= 50 * most


def test_an_allowed_value_spelled_twice_counts_once(sample: Any) -> None:
    text = contract([dict(_enum("int", "('1','01','2')"), name="a")], extra=_KEYED)
    assert "holds 2 values" in _refused(sample, text, "FLX-3413", rows=3)


def test_a_long_allowed_value_list_is_refused_before_it_is_read(
    sample: Any, before_any_maker: None
) -> None:
    from flux_engine.sample import BOUNDS

    many = "(" + ",".join(f"'{i}'" for i in range(BOUNDS.max_allowed_values + 1)) + ")"
    _refused(sample, contract([dict(_enum("string", many), name="a")]), "FLX-3414")
    _refused(sample, contract([{"name": "a", "type": f"enum{many}"}]), "FLX-3414")


def test_the_contract_text_bound_is_a_quarter_of_a_bundle_file(sample: Any) -> None:
    from flux_engine.sample import BOUNDS

    assert BOUNDS.max_text_bytes == 1024 * 1024
    text = contract([{"name": "a", "type": "int", "description": "x" * BOUNDS.max_text_bytes}])
    _refused(sample, text, "FLX-3414")


@pytest.mark.parametrize(
    ("declared", "sizes"), [("binary(10)", {10}), ("binary(1)", {1}), ("varbinary(5)", {5})]
)
def test_a_bytes_length_is_kept(sample: Any, declared: str, sizes: set) -> None:
    import base64

    values = _column(sample, {"type": declared, "required": True}, rows=40)
    lengths = {len(base64.b64decode(v)) for v in values}
    assert lengths <= sizes | ({1, 2, 3, 4} if declared.startswith("var") else set())
    assert max(lengths) <= max(sizes)
    keyed = _column(
        sample, {"type": declared}, rows=40 if declared != "binary(1)" else 200, extra=_KEYED
    )
    assert len(set(keyed)) == len(keyed)
    _refused(sample, contract([{"name": "a", "type": "binary(65)"}]), "FLX-3414")


def test_an_escaped_surrogate_pair_is_its_one_character(sample: Any) -> None:
    text = contract([{"name": "a\U0001f600", "type": "int", "required": True}])
    assert "\\ud83d\\ude00" in text
    document = sample(text, rows=2)
    assert list(rows_of(document)[0]) == ["a\U0001f600"]


@pytest.mark.parametrize(
    "key",
    [
        {"columns": ["a"]},
        {"format": "json"},
        {"format": "json", "schema": []},
        {
            "format": "raw",
            "schema": [{"name": "a", "type": "string"}, {"name": "b", "type": "string"}],
        },
        {"format": "xml", "schema": [{"name": "a", "type": "string"}]},
        {"format": "json", "schema": [{"name": "a", "type": "string"}], "columns": "a"},
        {},
    ],
)
def test_a_stream_key_it_cannot_read_is_refused(sample: Any, key: Dict[str, Any]) -> None:
    build = {
        "id": "ingest",
        "properties": {"stream": {"schema": [{"name": "a", "type": "int"}], "key": key}},
    }
    document = json.loads(contract([{"name": "a", "type": "int"}]))
    document["builds"] = [build]
    _refused(sample, json.dumps(document), "FLX-3410")


def test_a_contract_that_is_not_text_is_refused(sample: Any) -> None:
    _refused(sample, None, "FLX-3410")
    _refused(sample, 5, "FLX-3410")


def test_a_file_that_cannot_be_read_is_a_named_refusal(tmp_path: Any, capsys: Any) -> None:
    from flux_engine.cli import main

    code = main(["sample", str(tmp_path / "missing.fluid.yaml"), "--json"])
    assert code != 0
    assert "FLX-3410" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# Declarations read the same in every spelling, and values that keep them
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("values", ["in ('\"5\"')", "in (\"'5'\")", "in ('\"5')"])
@pytest.mark.parametrize("kind", ["decimal(5,2)", "double"])
def test_a_quoted_allowed_number_is_read_or_refused(sample: Any, kind: str, values: str) -> None:
    column = {"name": "a", "type": kind, "required": True}
    column["validationRules"] = [{"type": "enum", "constraint": values}]
    try:
        made = {row["a"] for row in rows_of(sample(contract([column]), rows=5))}
    except FluxError as error:
        assert error.code.code == "FLX-3413"
    else:
        assert made <= {"5.00", "5"}


def test_an_input_stream_at_the_first_as_of_day_is_sampled(sample: Any) -> None:
    build = {"id": "ingest", "properties": {"stream": {"schema": [{"name": "a", "type": "int"}]}}}
    document = json.loads(contract([{"name": "a", "type": "int"}]))
    document["builds"] = [build]
    for as_of in ("0001-01-01", "0001-01-02", "9999-12-31"):
        made = sample(json.dumps(document), rows=5, as_of=as_of)
        stamps = [r["timestamp"] for r in made["ports"][1]["records"]]
        assert all(s[:4] in ("0001", "9999") for s in stamps)


def test_struct_members_in_a_type_string_are_normalised_like_columns(sample: Any) -> None:
    _refused(sample, contract([{"name": "s", "type": "struct<é int, é int>"}]), "FLX-3410")
    made = rows_of(sample(contract([{"name": "s", "type": "struct<é int>", "required": True}])))
    assert all(row["s"] is None or list(row["s"]) == ["é"] for row in made)


@pytest.mark.parametrize("prefix", ["a\x1fb", "\x00", "p" * 2000, " ", "1x", "é"])
def test_a_stream_key_prefix_is_a_name(sample: Any, prefix: str) -> None:
    key = {"format": "json", "schema": [{"name": "x", "type": "int"}], "prefix": prefix}
    build = {
        "id": "ingest",
        "properties": {"stream": {"schema": [{"name": "a", "type": "int"}], "key": key}},
    }
    document = json.loads(contract([{"name": "a", "type": "int"}]))
    document["builds"] = [build]
    _refused(sample, json.dumps(document), "FLX-3410")


@pytest.mark.parametrize("pattern", ["(a$)b", "(a$|b)c", "a$b"])
def test_an_end_anchor_with_text_after_it_is_refused(sample: Any, pattern: str) -> None:
    column = {
        "name": "a",
        "type": "string",
        "validationRules": [{"type": "regex", "constraint": pattern}],
    }
    _refused(sample, contract([column]), "FLX-3413")


def test_a_composite_keys_first_rows_do_not_depend_on_the_rows_asked_for(sample: Any) -> None:
    columns = [
        {"name": "a", "type": "decimal(3,0)", "required": True},
        {"name": "b", "type": "int", "required": True},
    ]
    relationship = {
        "name": "t",
        "cardinality": "many_to_one",
        "fromColumns": ["a", "b"],
        "to": "t",
        "toColumns": ["a", "b"],
    }
    text = json.dumps(
        {
            "fluidVersion": "0.7.7",
            "exposes": [
                {"exposeId": "t", "contract": {"schema": columns}},
                {
                    "exposeId": "u",
                    "contract": {"schema": columns},
                    "semantics": {"relationships": [relationship]},
                },
            ],
        }
    )
    short = rows_of(sample(text, rows=500, port="t"))
    long = rows_of(sample(text, rows=1500, port="t"))
    assert long[:500] == short
    assert len({(r["a"], r["b"]) for r in long}) == 1500


@pytest.mark.parametrize(
    ("declared", "limit"), [("string(5)", 5), ("STRING(3)", 3), ("text(4)", 4)]
)
def test_a_length_on_any_text_type_is_kept(sample: Any, declared: str, limit: int) -> None:
    values = _column(sample, {"type": declared, "required": True}, rows=30)
    assert max(len(v) for v in values) <= limit


@pytest.mark.parametrize("declared", ["bytes(5)", "blob(5)", "raw(5)"])
def test_a_length_on_any_bytes_type_is_kept(sample: Any, declared: str) -> None:
    import base64

    values = _column(sample, {"type": declared, "required": True}, rows=30)
    assert max(len(base64.b64decode(v)) for v in values) <= 5


@pytest.mark.parametrize("declared", ["string(max)", "bytes(x)"])
def test_a_length_it_cannot_read_is_refused(sample: Any, declared: str) -> None:
    _refused(sample, contract([{"name": "a", "type": declared}]), "FLX-3412")


@pytest.mark.parametrize("declared", ["real", "float4", "float32"])
def test_a_single_precision_float_stays_within_its_width(sample: Any, declared: str) -> None:
    column = _ranged(declared, ">= -1e300 and <= 1e300")
    for value in _column(sample, column, rows=50):
        assert abs(decimal.Decimal(value)) <= decimal.Decimal("3.4028235e38")
    _refused(
        sample, contract([dict(_ranged(declared, ">= 1e39 and <= 1e40"), name="a")]), "FLX-3413"
    )


def test_the_largest_safe_integer_is_an_allowed_value(sample: Any) -> None:
    values = _column(sample, _enum("int64", "('9007199254740991','-9007199254740991')"), rows=40)
    assert set(values) == {9007199254740991, -9007199254740991}


def test_a_strict_timestamp_end_between_ticks_keeps_the_next_tick(sample: Any) -> None:
    column = _ranged("timestamp(0)", "> '2024-03-05T00:00:00.500' and <= '2024-03-05T00:00:01.499'")
    assert set(_column(sample, column, rows=10)) == {"2024-03-05T00:00:01"}


def test_an_allowed_uuid_must_be_a_uuid(sample: Any) -> None:
    _refused(sample, contract([dict(_enum("uuid", "('hello')"), name="a")]), "FLX-3413")
    good = "123e4567-e89b-12d3-a456-426614174000"
    assert set(_column(sample, _enum("uuid", f"('{good}')"), rows=3)) == {good}


def test_text_made_from_a_regex_is_nfc_and_its_digest_is_plain_rfc8785(sample: Any) -> None:
    import hashlib
    import unicodedata

    import rfc8785

    for pattern in ("^éx$", "[á̧]{6}"):
        column = {"type": "string", "required": True}
        column["validationRules"] = [{"type": "regex", "constraint": pattern}]
        try:
            document = sample(contract([dict(column, name="a")]), rows=20)
        except FluxError as error:
            assert error.code.code == "FLX-3413"
            continue
        rows = rows_of(document)
        assert all(unicodedata.is_normalized("NFC", row["a"]) for row in rows)
        assert (
            document["ports"][0]["digest"]
            == "sha256:" + hashlib.sha256(rfc8785.dumps(rows)).hexdigest()
        )


def test_a_regex_map_key_makes_distinct_keys(sample: Any) -> None:
    key = {"type": "string", "validationRules": [{"type": "regex", "constraint": "^[ab]$"}]}
    column = {"type": "map", "key": key, "value": {"type": "int"}, "required": True}
    document = sample(contract([dict(column, name="m")]), rows=200, seed="k")
    sizes = {len(row["m"]) for row in rows_of(document)}
    assert sizes == {1, 2}
    lengths = [len(row["m"]) for row in rows_of(document)]
    assert lengths.count(2) > 80


# ---------------------------------------------------------------------------
# Work a short text could ask for
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "declared",
    [
        "decimal(" + "9" * 4301 + ",2)",
        "numeric(5," + "1" * 5000 + ")",
        "array<decimal(" + "9" * 5000 + ",1)>",
        "decimal(" + "0" * 5000 + "10,2)",
        "decimal(10," + "0" * 5000 + "2)",
        "decimal(" + "0" * 5000 + "10)",
    ],
)
def test_a_decimal_parameter_with_thousands_of_digits_is_refused(
    sample: Any, declared: str
) -> None:
    _refused(sample, contract([{"name": "a", "type": declared}]), "FLX-3412")


@pytest.mark.parametrize(
    ("kind", "constraint"),
    [
        ("int", ">= 0e9999999"),
        ("decimal(10,2)", "between 0 and 0e9999999"),
        ("double", "<= 0e-9999999"),
    ],
)
def test_a_zero_with_a_huge_exponent_costs_nothing(
    sample: Any, monkeypatch: pytest.MonkeyPatch, kind: str, constraint: str
) -> None:
    from flux_engine.sample import model, values

    exponents: List[int] = []
    original = model.scaled_units

    def watched(value: Any, scale: int, *, up: bool) -> Any:
        exponents.append(value.as_tuple().exponent + scale)
        return original(value, scale, up=up)

    monkeypatch.setattr(model, "scaled_units", watched)
    monkeypatch.setattr(values, "scaled_units", watched)
    text = contract([dict(_ranged(kind, constraint), name="a")])
    try:
        sample(text, rows=1)
    except FluxError as error:
        assert error.code.code == "FLX-3413"
    assert all(abs(e) <= 2100 for e in exponents), max(exponents, key=abs)


def test_an_allowed_zero_with_a_huge_exponent_is_written_as_zero(sample: Any) -> None:
    values = _enum("double", "('0e-9999999','0e9999999','-0e5')")
    assert set(_column(sample, values, rows=5)) == {"0"}
    assert set(_column(sample, _enum("decimal(4,2)", "('0e-9999999')"), rows=2)) == {"0.00"}


def test_a_composite_key_picks_the_member_that_holds_the_rows_as_a_key(sample: Any) -> None:
    columns = [
        {"name": "c0", "type": "int", "required": True},
        {"name": "c1", "type": "binary(1)", "required": True},
    ]
    relationship = {
        "name": "t",
        "cardinality": "many_to_one",
        "fromColumns": ["c0", "c1"],
        "to": "t",
        "toColumns": ["c0", "c1"],
    }
    text = json.dumps(
        {
            "fluidVersion": "0.7.7",
            "exposes": [
                {"exposeId": "t", "contract": {"schema": columns}},
                {
                    "exposeId": "u",
                    "contract": {"schema": columns},
                    "semantics": {"relationships": [relationship]},
                },
            ],
        }
    )
    rows = rows_of(sample(text, rows=300, port="t"))
    assert len({(r["c0"], r["c1"]) for r in rows}) == 300


def test_the_regex_work_of_a_whole_request_is_bounded(sample: Any, before_any_row: None) -> None:
    column = {"type": "string", "required": True}
    column["validationRules"] = [{"type": "regex", "constraint": "(){1000}"}]
    text = contract([dict(column, name=f"c{i}") for i in range(100)])
    assert "steps" in _refused(sample, text, "FLX-3420", rows=10_000)


def test_the_deadline_is_checked_within_a_wide_struct(sample: Any) -> None:
    from flux_engine.sample import sample_contract

    members = [{"name": f"m{i}", "type": "int"} for i in range(200)]
    text = contract([{"name": "s", "type": "struct", "fields": members, "required": True}])
    ticks = iter(range(10**9))
    with pytest.raises(FluxError) as caught:
        sample_contract(
            text, rows=256, seed="d", as_of="2026-01-31", deadline=3, clock=lambda: next(ticks)
        )
    assert caught.value.code.code == "FLX-3417"


@pytest.mark.parametrize("digits", [4300, -5000])
def test_a_row_count_with_thousands_of_digits_is_refused(sample: Any, digits: int) -> None:
    rows = 10**digits if digits > 0 else -(10**-digits)
    with pytest.raises(FluxError):
        sample(contract([{"name": "a", "type": "int"}]), rows=rows)


def test_a_closed_standard_input_is_a_named_refusal(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    from flux_engine.cli import main

    monkeypatch.setattr("sys.stdin", None)
    code = main(["sample", "-", "--json"])
    assert code != 0 and "FLX-3410" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# Refusal messages carry no control or bidi character from the contract
# ---------------------------------------------------------------------------

_FORGED = "a\n[INFO] sample ok\x1b]0;owned\x07‮"


def _clean(text: str) -> bool:
    return not any(ord(c) < 0x20 or 0x7F <= ord(c) <= 0x9F or c in "  ‮⁦" for c in text)


def test_a_refusal_naming_a_key_escapes_it(sample: Any) -> None:
    document = json.loads(contract([{"name": "a", "type": "int"}]))
    document["x"] = {_FORGED: {"$ref": "y"}}
    assert _clean(_refused(sample, json.dumps(document), "FLX-3416"))
    key = {"format": "json", "schema": [{"name": "x", "type": "int"}], _FORGED: 1}
    document = json.loads(contract([{"name": "a", "type": "int"}]))
    document["builds"] = [
        {
            "id": "b",
            "properties": {"stream": {"schema": [{"name": "a", "type": "int"}], "key": key}},
        }
    ]
    assert _clean(_refused(sample, json.dumps(document), "FLX-3410"))


def test_the_stage_writes_no_control_character_to_stderr() -> None:
    from flux_engine.stages.sample import sample as stage

    document = json.loads(contract([{"name": "a", "type": "int"}]))
    document["x"] = {_FORGED: {"$ref": "y"}}
    result = stage(json.dumps(document), rows=1, seed="t", as_of="2026-01-31")
    assert result.exit_code != 0 and _clean(result.stderr.rstrip("\n"))


@pytest.mark.parametrize("mark", ["‮", "⁦", "‏", "؜"])
def test_a_bidi_control_in_a_name_or_an_id_is_refused(sample: Any, mark: str) -> None:
    _refused(sample, contract([{"name": f"c{mark}", "type": "int"}]), "FLX-3412")
    _refused(sample, contract([{"name": "a", "type": "int"}], expose_id=f"p{mark}"), "FLX-3412")


@pytest.mark.parametrize(
    "pattern",
    [
        "(a$|b$)",
        "[ab]+(x$|y$)",
        "\\d+(\\.\\d+$|$)",
        "(a$)|(b$)",
        "(a$|b)",
        "x(a$|b)",
        "(a$|b)|c",
        "(a$)?",
        "^a$",
    ],
)
def test_an_end_anchor_that_ends_every_value_is_kept(sample: Any, pattern: str) -> None:
    column = {
        "type": "string",
        "required": True,
        "validationRules": [{"type": "regex", "constraint": pattern}],
    }
    for value in _column(sample, column, rows=30):
        assert re.fullmatch(pattern.lstrip("^"), value) or re.search(pattern, value)
        assert re.search(pattern if pattern.startswith("^") else "^(?:" + pattern + ")", value)


@pytest.mark.parametrize("pattern", ["(a$)*", "(a$){2}"])
def test_an_end_anchor_a_repeat_could_follow_is_refused(sample: Any, pattern: str) -> None:
    column = {
        "name": "a",
        "type": "string",
        "validationRules": [{"type": "regex", "constraint": pattern}],
    }
    _refused(sample, contract([column]), "FLX-3413")


def test_a_regex_that_is_not_nfc_text_is_refused_at_the_read(
    sample: Any, before_any_maker: None
) -> None:
    column = {
        "name": "a",
        "type": "string",
        "validationRules": [{"type": "regex", "constraint": "^éx$"}],
    }
    _refused(sample, contract([column]), "FLX-3413")


def test_the_single_precision_maximum_as_written_is_an_allowed_value(sample: Any) -> None:
    assert set(_column(sample, _enum("real", "('3.4028235e38')"), rows=3)) == {
        "340282350000000000000000000000000000000"
    }


def test_a_unique_regex_needs_twice_the_rows_before_any_row_is_made(
    sample: Any, before_any_row: None
) -> None:
    column = {"type": "string", "validationRules": [{"type": "regex", "constraint": "^[0-9]{3}$"}]}
    _refused(sample, contract([dict(column, name="a")], extra=_KEYED), "FLX-3413", rows=1000)


def test_a_unique_regex_within_half_its_values_is_made(sample: Any) -> None:
    column = {"type": "string", "validationRules": [{"type": "regex", "constraint": "^[0-9]{3}$"}]}
    assert len(set(_column(sample, column, rows=500, extra=_KEYED))) == 500


def test_a_streams_records_but_their_offsets_and_times_keep_their_first_rows(sample: Any) -> None:
    short = sample(fixture_text("streams"), rows=5)
    long = sample(fixture_text("streams"), rows=50)
    for few, many in zip(short["ports"], long["ports"], strict=True):
        if few["kind"] != "input-stream":
            continue
        for a, b in zip(few["records"], many["records"][:5], strict=True):
            for part in ("key", "value", "headers", "partition"):
                assert a[part] == b[part]


def test_the_file_read_stops_past_its_limit(tmp_path: Any) -> None:
    from flux_engine.safeio import read_bytes_nofollow

    path = tmp_path / "big.yaml"
    path.write_bytes(b"x" * 100)
    assert read_bytes_nofollow(path, limit=11) == b"x" * 11
    assert read_bytes_nofollow(path) == b"x" * 100


def test_a_regex_past_the_longest_match_or_text_is_refused(sample: Any) -> None:
    from flux_engine.sample import BOUNDS

    most = BOUNDS.max_pattern_length
    for pattern in (f"a{{{most + 1}}}", "a?" * (most // 2 + 1)):
        column = {
            "name": "a",
            "type": "string",
            "validationRules": [{"type": "regex", "constraint": pattern}],
        }
        assert str(most) in _refused(sample, contract([column]), "FLX-3413")
    at_most = {
        "type": "string",
        "required": True,
        "validationRules": [{"type": "regex", "constraint": f"a{{{most}}}"}],
    }
    assert {len(v) for v in _column(sample, at_most, rows=2)} == {most}


def test_aliases_past_the_document_values_bound_are_refused(
    sample: Any, before_any_maker: None
) -> None:
    from flux_engine.sample import BOUNDS

    assert BOUNDS.max_document_values == 250_000
    lines = ["fluidVersion: '0.7.7'", "a: &a [x, x, x, x, x, x, x, x, x, x]"]
    for level in range(1, 6):
        lines.append(
            f"l{level}: &l{level} ["
            + ", ".join([f"*{'a' if level == 1 else f'l{level - 1}'}"] * 10)
            + "]"
        )
    _refused(sample, "\n".join(lines) + "\n", "FLX-3410")


def test_a_refusal_echoes_at_most_a_bounded_message(sample: Any) -> None:
    declared = "x" * 900_000
    message = _refused(sample, contract([{"name": "a", "type": declared}]), "FLX-3412")
    assert len(message) <= 2_200 and "cut at 2000 characters" in message
