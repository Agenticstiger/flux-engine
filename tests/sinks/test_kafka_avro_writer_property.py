# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The Avro writer against fastavro over generated schemas and values.

``test_kafka_avro_writer.py`` holds the writer to fastavro's bytes on schemas chosen by hand. This
module lets Hypothesis choose the schema (fields of every covered type, plain or in a union with
null in either place, nested records, a null default) and then the rows: values that fit, values
that do not, nulls and missing fields. For each row the writer and the converter with fastavro
must give the same bytes, or the same refusal.
"""

from __future__ import annotations

import base64
import datetime as dt
from typing import Any, Dict, List, Tuple

import pytest

pytest.importorskip("confluent_kafka")
hypothesis = pytest.importorskip("hypothesis")

from hypothesis import HealthCheck, given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402

from .test_kafka_avro_writer import _same  # noqa: E402

pytestmark = [pytest.mark.unit, pytest.mark.property]

_JUNK = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(-(2**70), 2**70),
    st.text(max_size=8),
    st.just({}),
    st.just("1e400"),
    st.just("NaN"),
)


def _stamp(moment: dt.datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def _fits(kind: str, scale: int) -> st.SearchStrategy[Any]:
    """Values the converter takes for *kind*, with a tail of ones it refuses."""
    good: Dict[str, st.SearchStrategy[Any]] = {
        "string": st.one_of(st.text(max_size=90), st.integers(), st.booleans()),
        "int": st.integers(-(2**31) - 3, 2**31 + 2),
        "long": st.integers(-(2**63) - 3, 2**63 + 2),
        "boolean": st.booleans(),
        "bytes": st.binary(max_size=80).map(lambda raw: base64.b64encode(raw).decode()),
        "date": st.dates().map(lambda day: day.isoformat()),
        "timestamp": st.datetimes(dt.datetime(1970, 1, 1), dt.datetime(2200, 1, 1)).map(_stamp),
        "decimal": st.decimals(
            min_value=-(10**8), max_value=10**8, places=scale, allow_nan=False, allow_infinity=False
        ).map(str),
    }
    return st.one_of(good[kind], good[kind], good[kind], _JUNK)


_KINDS = ("string", "int", "long", "boolean", "bytes", "date", "timestamp", "decimal")


@st.composite
def _record(
    draw: st.DrawFn, name: str, depth: int
) -> Tuple[Dict[str, Any], st.SearchStrategy[Any]]:
    """A record schema and a strategy for rows of it."""
    fields: List[Dict[str, Any]] = []
    values: Dict[str, st.SearchStrategy[Any]] = {}
    for position in range(draw(st.integers(1, 6))):
        field_name = f"f{position}"
        nested = depth > 0 and draw(st.integers(0, 4)) == 0
        if nested:
            inner_schema, inner_values = draw(_record(f"{name}_{position}", depth - 1))
            type_: Any = inner_schema
            fit: st.SearchStrategy[Any] = st.one_of(inner_values, _JUNK)
        else:
            kind = draw(st.sampled_from(_KINDS))
            scale = draw(st.integers(0, 6))
            type_ = {
                "string": "string",
                "int": "int",
                "long": "long",
                "boolean": "boolean",
                "bytes": "bytes",
                "date": {"type": "int", "logicalType": "date"},
                "timestamp": {
                    "type": "long",
                    "logicalType": draw(
                        st.sampled_from(
                            ["timestamp-millis", "timestamp-micros", "local-timestamp-millis"]
                        )
                    ),
                },
                "decimal": {
                    "type": "bytes",
                    "logicalType": "decimal",
                    "precision": scale + 9,
                    "scale": scale,
                },
            }[kind]
            fit = _fits(kind, scale)
        field: Dict[str, Any] = {"name": field_name}
        placing = draw(st.sampled_from(["plain", "null first", "null last", "null default"]))
        if placing == "null first":
            field["type"] = ["null", type_]
        elif placing == "null last":
            field["type"] = [type_, "null"]
        elif placing == "null default":
            field["type"], field["default"] = ["null", type_], None
        else:
            field["type"] = type_
        fields.append(field)
        values[field_name] = fit
    schema = {"type": "record", "name": name, "fields": fields}
    return schema, st.fixed_dictionaries(values).flatmap(_dropping)


def _dropping(row: Dict[str, Any]) -> st.SearchStrategy[Dict[str, Any]]:
    """The row, or the row without some of its fields."""
    return st.one_of(
        st.just(row),
        st.just(row),
        st.sets(st.sampled_from(sorted(row))).map(
            lambda gone: {k: v for k, v in row.items() if k not in gone}
        ),
    )


@pytest.mark.property
@settings(
    max_examples=400,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)
@given(data=st.data())
def test_the_writer_matches_fastavro_on_generated_schemas_and_rows(data: st.DataObject) -> None:
    schema, rows = data.draw(_record("Gen", 2))
    for _ in range(4):
        _same(schema, data.draw(rows))
