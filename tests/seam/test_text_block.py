# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The ``text`` key: which columns a pinned Faker writes, under which formatter and locales."""

from __future__ import annotations

import copy
from decimal import Decimal
from typing import Any, Dict, List

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.seam.resolve import FLX_3105
from flux_engine.seam.text import (
    FORMATTERS,
    LOCALES,
    TEXT_KEY,
    TextColumn,
    allowed_locales,
    bound_into_h,
    read_text_block,
    text_columns_bound,
    text_columns_of,
)

pytestmark = pytest.mark.unit

NAME = {"formatter": "name", "locales": {"en_GB": "0.7", "de_DE": "0.30"}}
BLOCK: Dict[str, Any] = {"faker": "40.54.0", "columns": {"reader": {"full_name": NAME}}}
EXPOSE = {
    "exposeId": "reader",
    "contract": {
        "schema": [
            {"name": "full_name", "type": "STRING"},
            {"name": "shelf", "type": "STRING", "validationRules": [{"type": "regex"}]},
        ]
    },
}


def _read(block: Any) -> Any:
    return read_text_block(block, emits=frozenset({"reader"}), where="text", code=FLX_3105)


def _columns(entry: Any, column: str = "full_name") -> Any:
    listed = _read({**BLOCK, "columns": {"reader": {column: entry}}})
    return text_columns_of(listed, "reader", EXPOSE, where="text", code=FLX_3105)


# --- what is read ---------------------------------------------------------------------------------


def test_an_entry_is_its_pin_its_formatter_and_its_locales_in_order() -> None:
    assert _columns(NAME) == {
        "full_name": TextColumn(
            "40.54.0", "name", (("de_DE", Decimal("0.3")), ("en_GB", Decimal("0.7")))
        )
    }


def test_the_bound_member_reads_back_and_one_share_has_one_spelling() -> None:
    columns = _columns(NAME)
    member = bound_into_h(columns)
    assert member == {
        "faker": "40.54.0",
        "columns": {
            "full_name": {"formatter": "name", "locales": {"de_DE": "0.3", "en_GB": "0.7"}}
        },
    }
    assert text_columns_bound({TEXT_KEY: member}) == columns
    assert bound_into_h({}) is None and text_columns_bound(None) == {}


def test_an_emit_with_no_listed_column_has_none() -> None:
    assert text_columns_of(_read(BLOCK), "loan", EXPOSE, where="text", code=FLX_3105) == {}


# --- what is refused ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (lambda block: block.pop("faker"), "faker is the exact version"),
        (lambda block: block.update(faker=40.54), "faker is the exact version"),
        (lambda block: block.update(faker=">=40"), "faker is the exact version"),
        (lambda block: block.update(faker="9" * 4000), "faker is the exact version"),
        (lambda block: block.pop("columns"), "columns is a mapping"),
        (lambda block: block.update(columns={}), "columns is a mapping"),
        (lambda block: block.update(seed=3), "'seed'"),
        (lambda block: block["columns"].update(ghost={"a": NAME}), "does not emit"),
        (lambda block: block["columns"].update(reader={}), "one column or more"),
        (lambda block: block["columns"].update(reader=[]), "one column or more"),
        (
            lambda block: block["columns"]["reader"].update({"Zo\u00eb": NAME, "Zoe\u0308": NAME}),
            "two spellings of one name",
        ),
    ],
)
def test_a_block_that_cannot_be_read_is_refused(change: Any, said: str) -> None:
    block = copy.deepcopy(BLOCK)
    change(block)
    with pytest.raises(FluxError, match="FLX-3105") as refused:
        _read(block)
    assert said in str(refused.value)


@pytest.mark.parametrize(
    ("entry", "said"),
    [
        ("name", "is a mapping of formatter and locales"),
        ({**NAME, "unique": True}, "'unique'"),
        ({"locales": {"en_GB": "1"}}, "formatter is one of"),
        ({"formatter": "ssn", "locales": {"en_GB": "1"}}, "'ssn'"),
        ({"formatter": ["name"], "locales": {"en_GB": "1"}}, "formatter is one of"),
        ({"formatter": "name"}, "locales is a mapping"),
        ({"formatter": "name", "locales": {}}, "locales is a mapping"),
        ({"formatter": "name", "locales": {"xx_XX": "1"}}, "'xx_XX'"),
        ({"formatter": "name", "locales": {3: "1"}}, "'3'"),
        ({"formatter": "name", "locales": {"en_GB": "0.9"}}, "add up to exactly 1"),
        ({"formatter": "name", "locales": {"en_GB": 0.5, "de_DE": 0.5}}, "exact decimal"),
        ({"formatter": "city", "locales": {"it_IT": "1"}}, "'it_IT'"),
        ({"formatter": "company", "locales": {"es_CL": "1"}}, "'es_CL'"),
        ({"formatter": "suffix", "locales": {"en_GB": "1"}}, "'en_GB'"),
        ({"formatter": "catch_phrase", "locales": {"tl_PH": "1"}}, "'tl_PH'"),
        ({"formatter": "name", "locales": {"fr_QC": "1"}}, "'fr_QC'"),
        ({"formatter": "country", "locales": {"pl_PL": "1"}}, "'pl_PL'"),
    ],
)
def test_an_entry_that_cannot_be_drawn_is_refused(entry: Any, said: str) -> None:
    with pytest.raises(FluxError, match="FLX-3105") as refused:
        _columns(entry)
    assert said in str(refused.value)


def test_a_column_the_contract_lacks_or_holds_to_a_rule_is_refused_by_name() -> None:
    with pytest.raises(FluxError, match="'nickname'.*no column"):
        _columns(NAME, "nickname")
    with pytest.raises(FluxError, match="'shelf'.*'regex' rule"):
        _columns(NAME, "shelf")


class _Unread(Dict[str, str]):
    """A mapping that cannot be walked."""

    __iter__ = None  # type: ignore[assignment]


def test_a_list_of_too_many_locales_is_refused_by_its_length_alone() -> None:
    locales = _Unread({f"x{number}": "0" for number in range(5_000)})
    with pytest.raises(FluxError, match="more than the 110 locales"):
        _columns({"formatter": "name", "locales": locales})


# --- the table ------------------------------------------------------------------------------------


def test_the_table_allows_the_pairs_the_record_counts() -> None:
    assert len(FORMATTERS) == len(set(FORMATTERS)) == 25
    assert list(LOCALES) == sorted(set(LOCALES)) and len(LOCALES) == 110
    pairs: List[int] = [len(allowed_locales(formatter)) for formatter in FORMATTERS]
    assert sum(pairs) == 2_589
    assert "it_IT" not in allowed_locales("city") and "it_IT" in allowed_locales("name")
    assert not {"email", "free_email", "ssn", "date", "password"} & set(FORMATTERS)
