# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Property tests over generated contracts: shape, nullability, uniqueness, allowed values,
bounds and nesting hold for every contract and seed."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Dict, List

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from flux_engine.core.canonical import canonical_bytes
from flux_engine.sample import sample_contract
from flux_engine.sample.run import _jcs_bytes
from tests.sample.conftest import AS_OF, contract, rows_of

pytestmark = [pytest.mark.unit, pytest.mark.property]

_NAMES = st.text(alphabet="abcdefghij_", min_size=1, max_size=6)
_SCALARS = st.sampled_from(
    [
        "string",
        "int",
        "bigint",
        "smallint",
        "decimal(9,3)",
        "double",
        "boolean",
        "date",
        "timestamp_ltz(3)",
        "uuid",
        "bytes",
    ]
)


def _scalar_column(draw: Any, name: str) -> Dict[str, Any]:
    declared = draw(_SCALARS)
    column: Dict[str, Any] = {"name": name, "type": declared, "required": draw(st.booleans())}
    if declared in ("int", "bigint", "smallint") and draw(st.booleans()):
        low = draw(st.integers(-1000, 1000))
        column["validationRules"] = [
            {"type": "range", "constraint": f">= {low} and <= {low + draw(st.integers(0, 500))}"}
        ]
    if declared == "string" and draw(st.booleans()):
        levels = draw(
            st.lists(
                st.text(alphabet="xyz, '", min_size=1, max_size=5),
                min_size=1,
                max_size=4,
                unique=True,
            )
        )
        quoted = ", ".join("'" + level.replace("'", "''") + "'" for level in levels)
        column["type"] = f"enum({quoted})"
    return column


@st.composite
def _column(draw: Any, name: str, depth: int = 0) -> Dict[str, Any]:
    kind = draw(
        st.sampled_from(["scalar", "scalar", "struct", "array", "map"] if depth < 3 else ["scalar"])
    )
    if kind == "scalar":
        return _scalar_column(draw, name)
    required = draw(st.booleans())
    if kind == "struct":
        names = draw(st.lists(_NAMES, min_size=1, max_size=3, unique=True))
        return {
            "name": name,
            "type": "struct",
            "required": required,
            "fields": [draw(_column(n, depth + 1)) for n in names],
        }
    if kind == "array":
        element = draw(_column("x", depth + 1))
        element.pop("name")
        return {"name": name, "type": "array", "required": required, "element": element}
    value = draw(_column("x", depth + 1))
    value.pop("name")
    return {
        "name": name,
        "type": "map",
        "required": required,
        "key": {"type": "string"},
        "value": value,
    }


@st.composite
def _contracts(draw: Any) -> List[Dict[str, Any]]:
    names = draw(st.lists(_NAMES, min_size=1, max_size=5, unique=True))
    return [draw(_column(n)) for n in names]


def _check(column: Dict[str, Any], value: Any) -> None:
    if value is None:
        assert not column.get("required"), column
        return
    declared = column["type"]
    if declared == "struct":
        assert list(value) == [f["name"] for f in column["fields"]]
        for field in column["fields"]:
            _check(field, value[field["name"]])
    elif declared == "array":
        assert 1 <= len(value) <= 3
        for item in value:
            _check(column["element"], item)
    elif declared == "map":
        assert 1 <= len(value) <= 3 and len(set(value)) == len(value)
        for item in value.values():
            _check(column["value"], item)
    elif declared.startswith("enum("):
        from flux_stats.fidelity import declared_enum_values

        assert value in declared_enum_values(declared)
    elif declared in ("int", "bigint", "smallint"):
        assert isinstance(value, int) and not isinstance(value, bool)
        for rule in column.get("validationRules", ()):
            low, high = (Decimal(p.split()[-1]) for p in rule["constraint"].split(" and "))
            assert low <= value <= high
        if declared == "smallint":
            assert -32768 <= value <= 32767
    elif declared == "decimal(9,3)":
        assert -Decimal(value).as_tuple().exponent == 3
    elif declared == "double":
        Decimal(value)
    elif declared == "boolean":
        assert isinstance(value, bool)


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(_contracts(), st.text(alphabet="abc123", min_size=1, max_size=8), st.integers(1, 40))
def test_every_row_keeps_every_declaration(
    columns: List[Dict[str, Any]], seed: str, rows: int
) -> None:
    document = sample_contract(contract(columns), rows=rows, seed=seed, as_of=AS_OF)
    made = rows_of(document)
    assert len(made) == rows
    for row in made:
        assert list(row) == [c["name"] for c in columns]
        for column in columns:
            _check(column, row[column["name"]])
    assert _jcs_bytes(made) == canonical_bytes(made)


@settings(max_examples=40, deadline=None)
@given(st.integers(1, 300), st.text(alphabet="abc", min_size=1, max_size=4))
def test_a_key_is_unique_for_any_rows_and_seed(rows: int, seed: str) -> None:
    columns = [{"name": "k", "type": "bigint"}, {"name": "s", "type": "string"}]
    extra = {
        "semantics": {
            "entities": [{"name": "k", "type": "primary"}, {"name": "s", "type": "unique"}]
        }
    }
    made = rows_of(
        sample_contract(contract(columns, extra=extra), rows=rows, seed=seed, as_of=AS_OF)
    )
    for name in ("k", "s"):
        values = [r[name] for r in made]
        assert None not in values and len(set(values)) == rows


_JSON = st.recursive(
    st.none() | st.booleans() | st.integers(-(2**53) + 1, 2**53 - 1) | st.text(max_size=8),
    lambda inner: st.lists(inner, max_size=4)
    | st.dictionaries(st.text(max_size=5), inner, max_size=4),
    max_leaves=20,
)


@settings(max_examples=300, deadline=None)
@given(_JSON)
def test_the_fast_canonical_bytes_are_the_canonicaliser_s(value: Any) -> None:
    assert _jcs_bytes(value) == canonical_bytes(value)


@pytest.mark.parametrize(
    "text", ["\x00\x1f\x7f", "tab\there", 'quote " and \\', "line\nbreak\r\x08\x0c"]
)
def test_the_fast_canonical_bytes_escape_as_rfc_8785_does(text: str) -> None:
    assert _jcs_bytes({text: [text]}) == canonical_bytes({text: [text]})
