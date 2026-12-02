# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Every value keeps its column's declared type, nullability, uniqueness and constraints."""

from __future__ import annotations

import base64
import re
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import pytest

from tests.sample.conftest import contract, fixture_text, rows_of

pytestmark = pytest.mark.unit


def _column(sample: Any, column: dict, rows: int = 200) -> list:
    document = sample(contract([column]), rows=rows)
    return [row[column["name"]] for row in rows_of(document)]


def test_a_required_column_is_never_null_and_a_nullable_one_sometimes_is(sample: Any) -> None:
    required = _column(sample, {"name": "a", "type": "int", "required": True}, 500)
    nullable = _column(sample, {"name": "a", "type": "int"}, 500)
    assert None not in required
    assert 0 < nullable.count(None) < 120


def test_every_declared_column_is_in_every_row_in_declared_order(sample: Any) -> None:
    columns = [{"name": n, "type": "string"} for n in ("zeta", "alpha", "mid")]
    for row in rows_of(sample(contract(columns), rows=20)):
        assert list(row) == ["zeta", "alpha", "mid"]


@pytest.mark.parametrize(
    ("declared", "precision", "scale"),
    [("decimal(18,2)", 18, 2), ("numeric(5,0)", 5, 0), ("decimal(38,10)", 38, 10)],
)
def test_a_decimal_keeps_its_precision_and_scale(
    sample: Any, declared: str, precision: int, scale: int
) -> None:
    for text in _column(sample, {"name": "d", "type": declared, "required": True}):
        value = Decimal(text)
        assert -value.as_tuple().exponent == scale
        assert len(value.as_tuple().digits) <= precision


def test_a_decimal_range_is_honoured_with_strict_ends(sample: Any) -> None:
    column = {
        "name": "d",
        "type": "decimal(6,2)",
        "required": True,
        "validationRules": [{"type": "range", "constraint": "> 1.5 and < 2"}],
    }
    values = [Decimal(v) for v in _column(sample, column, 500)]
    assert all(Decimal("1.5") < v < 2 for v in values)
    assert Decimal("1.51") in values or Decimal("1.99") in values


def test_a_float_column_is_decimal_text_on_a_seven_digit_grid(sample: Any) -> None:
    column = {
        "name": "f",
        "type": "double",
        "required": True,
        "validationRules": [{"type": "range", "constraint": "between -90 and 90"}],
    }
    for text in _column(sample, column):
        assert isinstance(text, str)
        value = Decimal(text)
        assert -90 <= value <= 90
        assert -value.as_tuple().exponent == 5


def test_integers_keep_their_type_width_and_range(sample: Any) -> None:
    tiny = _column(sample, {"name": "i", "type": "tinyint", "required": True})
    assert all(-128 <= v <= 127 for v in tiny)
    ranged = _column(
        sample,
        {
            "name": "i",
            "type": "int",
            "required": True,
            "validationRules": [{"type": "range", "constraint": ">= 10 and <= 12"}],
        },
    )
    assert set(ranged) == {10, 11, 12}


def test_allowed_values_hold_a_comma_and_a_quote(sample: Any) -> None:
    column = {"name": "b", "type": "enum('Main, Old Town', 'O''Connell Street')", "required": True}
    assert set(_column(sample, column)) == {"Main, Old Town", "O'Connell Street"}


def test_allowed_values_from_a_rule_are_honoured(sample: Any) -> None:
    column = {
        "name": "s",
        "type": "string",
        "required": True,
        "validationRules": [{"type": "enum", "constraint": "'open', 'closed'"}],
    }
    assert set(_column(sample, column)) == {"open", "closed"}


def test_text_lengths_are_honoured(sample: Any) -> None:
    assert all(
        len(v) <= 5 for v in _column(sample, {"name": "v", "type": "varchar(5)", "required": True})
    )
    assert all(
        len(v) == 3 for v in _column(sample, {"name": "c", "type": "char(3)", "required": True})
    )


@pytest.mark.parametrize(
    "regex",
    [
        "^[A-Z]{3}-[0-9]{4}$",
        "^(GB|IE)[0-9]{2}$",
        "^\\d+\\.\\d{2}$",
        "[a-f0-9]{8}",
        "^x?y*z+$",
        "^[^,]{1,4}$",
        "^(?:ab|cd){2,3}$",
    ],
)
def test_a_regex_in_the_subset_is_matched(sample: Any, regex: str) -> None:
    column = {
        "name": "r",
        "type": "string",
        "required": True,
        "validationRules": [{"type": "regex", "constraint": regex}],
    }
    compiled = re.compile(regex)
    for value in _column(sample, column):
        assert compiled.fullmatch(value) or compiled.search(value), value


def test_semantic_values_are_synthetic_by_construction(sample: Any) -> None:
    columns = [
        {"name": "e", "type": "string", "required": True, "semanticType": "email"},
        {"name": "p", "type": "string", "required": True, "semanticType": "phone"},
        {"name": "u", "type": "string", "required": True, "semanticType": "url"},
        {"name": "ip", "type": "string", "required": True, "semanticType": "ipv4"},
    ]
    for row in rows_of(sample(contract(columns), rows=100)):
        assert row["e"].endswith("@example.com")
        assert re.fullmatch(r"\+1-555-01[0-9]{2}", row["p"])
        assert row["u"].startswith("https://example.com/")
        assert row["ip"].rsplit(".", 1)[0] in ("192.0.2", "198.51.100", "203.0.113")


def test_dates_and_timestamps_count_back_from_the_as_of_day_and_keep_their_precision(
    sample: Any,
) -> None:
    columns = [
        {"name": "d", "type": "date", "required": True},
        {"name": "t", "type": "timestamp_ltz(3)", "required": True},
        {"name": "n", "type": "timestamp_ntz", "required": True},
        {"name": "s", "type": "timestamp(0)", "required": True},
    ]
    for row in rows_of(sample(contract(columns), rows=100)):
        assert date.fromisoformat(row["d"]) <= date(2026, 1, 31)
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z", row["t"])
        assert datetime.fromisoformat(row["t"][:-1]) < datetime(2026, 1, 31)
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}", row["n"])
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", row["s"])


def test_a_date_range_is_honoured(sample: Any) -> None:
    column = {
        "name": "d",
        "type": "date",
        "required": True,
        "validationRules": [{"type": "range", "constraint": ">= '2025-01-01' and <= '2025-01-03'"}],
    }
    assert set(_column(sample, column)) == {"2025-01-01", "2025-01-02", "2025-01-03"}


def test_uuids_bytes_and_booleans_have_their_shape(sample: Any) -> None:
    columns = [
        {"name": "u", "type": "uuid", "required": True},
        {"name": "b", "type": "bytes", "required": True},
        {"name": "f", "type": "boolean", "required": True},
    ]
    for row in rows_of(sample(contract(columns), rows=50)):
        assert uuid.UUID(row["u"]).version == 4
        assert 8 <= len(base64.b64decode(row["b"])) <= 16
        assert isinstance(row["f"], bool)


def test_a_key_column_is_unique_and_never_null(sample: Any) -> None:
    columns = [
        {"name": "id", "type": "string"},
        {"name": "n", "type": "int"},
        {"name": "u", "type": "uuid"},
    ]
    extra = {
        "semantics": {
            "entities": [
                {"name": "id", "type": "primary"},
                {"name": "n", "type": "unique"},
                {"name": "u", "type": "unique"},
            ]
        }
    }
    rows = rows_of(sample(contract(columns, extra=extra), rows=2000))
    for name in ("id", "n", "u"):
        values = [row[name] for row in rows]
        assert None not in values and len(set(values)) == len(values), name


def test_a_unique_regex_column_is_unique(sample: Any) -> None:
    columns = [
        {
            "name": "code",
            "type": "string",
            "validationRules": [{"type": "regex", "constraint": "^[A-Z]{2}[0-9]{3}$"}],
        }
    ]
    extra = {"semantics": {"entities": [{"name": "code", "type": "primary"}]}}
    values = [row["code"] for row in rows_of(sample(contract(columns, extra=extra), rows=3000))]
    assert len(set(values)) == len(values)


def test_nested_values_follow_both_notations(sample: Any) -> None:
    document = sample(fixture_text("nested-0.7.7"), rows=300)
    for row in rows_of(document):
        if row["items"] is not None:
            assert 1 <= len(row["items"]) <= 3
            assert all(item is None or set(item) == {"sku", "price"} for item in row["items"])
        if row["attributes"] is not None:
            assert 1 <= len(row["attributes"]) <= 3
    streams = sample(fixture_text("streams"), rows=300, port="ingest-readings/stream")
    for record in rows_of(streams):
        value = record["value"]
        if value["tags"] is not None:
            assert all(tag is None or set(tag) == {"name", "weight"} for tag in value["tags"])
        if value["extras"] is not None:
            assert all(isinstance(v, int) or v is None for v in value["extras"].values())


def test_a_map_has_distinct_keys_bounded_by_its_key_domain(sample: Any) -> None:
    column = {
        "name": "m",
        "type": "map",
        "required": True,
        "key": {"type": "boolean"},
        "value": {"type": "int"},
    }
    for value in _column(sample, column):
        assert 1 <= len(value) <= 2 and set(value) <= {"true", "false"}


def test_an_undeclared_nested_column_is_an_empty_container_and_flagged(sample: Any) -> None:
    columns = [
        {"name": "s", "type": "struct", "required": True},
        {"name": "a", "type": "array", "required": True},
        {"name": "j", "type": "json", "required": True},
    ]
    document = sample(contract(columns), rows=5)
    assert all(row == {"s": {}, "a": [], "j": {}} for row in rows_of(document))
    assert [c.get("undeclared") for c in document["ports"][0]["columns"]] == [True, True, True]


def test_a_quality_block_is_reported_as_not_evaluated(sample: Any) -> None:
    columns = [
        {
            "name": "q",
            "type": "int",
            "quality": [{"type": "library", "metric": "nullValues", "mustBe": 0}],
        }
    ]
    assert sample(contract(columns), rows=1)["ports"][0]["columns"][0]["notEvaluated"] == [
        "quality"
    ]
