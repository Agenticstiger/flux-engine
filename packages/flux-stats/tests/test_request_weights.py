# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Request format 1-4-0: relative weights for the budget (PROFILE-REQUEST-SPEC.md section 9).

A request may weigh the classes of statistics it asks against each other. ``weights`` names every
asked class and no other, each with a whole number from 1 to 1 000 000; a request of an earlier
format that holds it, an unknown class, a class that is not asked and an asked class it does not
weigh are each refused with ``FLX-5038``. A request without weights keeps the format it named and
its bytes, and what is written is read back equal.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from flux_stats.errors import FluxError
from flux_stats.request import (
    MOST_CLASS_WEIGHT,
    REQUEST_SCHEMA_URL,
    REQUEST_SCHEMA_URL_1_3_0,
    REQUEST_SCHEMA_URL_1_4_0,
    WEIGHT_CLASSES,
    ProfileRequest,
    RequestColumn,
    RequestHistory,
    RequestTable,
    asked_classes,
    check_request,
    load_request_text,
    render_request,
)

pytestmark = pytest.mark.unit

URL_1_3_0 = (
    "https://agenticstiger.github.io/flux/engine/spec/profile-request/1-3-0/FluxProfileRequest.json"
)
URL_1_4_0 = (
    "https://agenticstiger.github.io/flux/engine/spec/profile-request/1-4-0/FluxProfileRequest.json"
)

#: The example of section 9, as written there.
SPEC_EXAMPLE = f"""\
_schemaURL: {URL_1_4_0}
tables:
  leases:
    rowCount: true
    columns:
      status: {{ domain: category, statistics: [levelHistogram/1] }}
    history: {{}}
weights:
  columns: 1
  history: 1
"""


def _refusal(text: str) -> str:
    with pytest.raises(FluxError) as refused:
        load_request_text(text)
    assert refused.value.code.code == "FLX-5038"
    return str(refused.value)


def _leases(weights: str, url: str = URL_1_4_0) -> str:
    return SPEC_EXAMPLE.replace(URL_1_4_0, url).split("weights:")[0] + weights


def _request(weights: tuple = ()) -> ProfileRequest:
    return ProfileRequest(
        contract_digest="sha256:" + "0" * 64,
        fractional_bits=16,
        tables=(
            RequestTable(
                expose_id="leases",
                row_count=True,
                columns=(RequestColumn("status", "category", (), ("levelHistogram/1",)),),
                history=RequestHistory(),
            ),
        ),
        weights=weights,
    )


def test_the_constant_names_the_published_1_4_0_url() -> None:
    assert REQUEST_SCHEMA_URL_1_4_0 == URL_1_4_0
    assert MOST_CLASS_WEIGHT == 1_000_000


def test_the_classes_are_the_nine_of_the_spec_in_name_order() -> None:
    assert WEIGHT_CLASSES == (
        "cliques",
        "columns",
        "dates",
        "history",
        "linked",
        "nullCounts",
        "queries",
        "rankCorrelations",
        "relationships",
    )
    assert list(WEIGHT_CLASSES) == sorted(WEIGHT_CLASSES)


def test_the_example_of_the_spec_is_read_with_its_weights() -> None:
    request = load_request_text(SPEC_EXAMPLE)
    assert request.weights == (("columns", 1), ("history", 1))
    assert asked_classes(request) == ("columns", "history")
    assert request.table("leases").history == RequestHistory()


def test_weights_are_written_in_name_order_under_1_4_0_and_read_back_equal() -> None:
    request = _request(weights=(("history", 6), ("columns", 2)))
    check_request(request)
    text = render_request(request)
    assert f'"_schemaURL": "{URL_1_4_0}"' in text
    assert text.endswith('"weights":\n  "columns": 2\n  "history": 6\n')
    assert load_request_text(text) == replace(request, weights=(("columns", 2), ("history", 6)))


def test_a_request_without_weights_keeps_its_format_and_bytes() -> None:
    with_history = _request()
    assert REQUEST_SCHEMA_URL_1_3_0 in render_request(with_history)
    assert URL_1_4_0 not in render_request(with_history)
    plain = replace(with_history, tables=(replace(with_history.tables[0], history=None),))
    assert REQUEST_SCHEMA_URL in render_request(plain)
    assert load_request_text(render_request(with_history)).weights == ()


def test_a_1_4_0_document_reads_every_addition_of_1_3_0() -> None:
    text = _leases("weights: {columns: 1, history: 1, nullCounts: 1}\n").replace(
        "statistics: [levelHistogram/1]", "statistics: [levelHistogram/1, nullCount/2]"
    )
    request = load_request_text(text)
    assert asked_classes(request) == ("columns", "history", "nullCounts")


def test_weights_in_a_document_of_an_earlier_format_are_refused() -> None:
    said = _refusal(_leases("weights: {columns: 1, history: 1}\n", url=URL_1_3_0))
    assert "request.weights" in said
    assert "1-4-0" in said and URL_1_4_0 in said


@pytest.mark.parametrize(
    ("weights", "named"),
    [
        ("weights: {columns: 1, history: 1, budget: 1}\n", "not one of"),
        ("weights: {columns: 1, history: 1, facts: 1}\n", "not one of"),
        ("weights: {columns: 1, history: 1, queries: 1}\n", "queries"),
        ("weights: {columns: 1}\n", "history"),
        ("weights: {history: 1}\n", "columns"),
        ("weights: {}\n", "columns"),
    ],
    ids=["unknown", "no-class", "not-asked", "unweighed-history", "unweighed-columns", "empty"],
)
def test_a_class_that_is_unknown_not_asked_or_not_weighed_is_refused(
    weights: str, named: str
) -> None:
    said = _refusal(_leases(weights))
    assert "request.weights" in said and named in said


@pytest.mark.parametrize(
    "value",
    ["0", "-1", str(MOST_CLASS_WEIGHT + 1), "1.5", "true", "'1'", "null", "[1]"],
)
def test_a_weight_that_is_not_a_whole_number_from_1_to_a_million_is_refused(value: str) -> None:
    said = _refusal(_leases(f"weights: {{columns: {value}, history: 1}}\n"))
    assert "request.weights.columns" in said


def test_the_largest_weight_is_read() -> None:
    request = load_request_text(_leases(f"weights: {{columns: {MOST_CLASS_WEIGHT}, history: 1}}\n"))
    assert dict(request.weights)["columns"] == MOST_CLASS_WEIGHT


def test_weights_that_are_not_a_mapping_are_refused() -> None:
    assert "request.weights" in _refusal(_leases("weights: [columns, history]\n"))


def test_check_request_refuses_a_built_request_with_weights_the_reader_refuses() -> None:
    for weights in (
        (("columns", 1),),
        (("columns", 1), ("history", 1), ("dates", 1)),
        (("columns", 0), ("history", 1)),
        (("columns", 1), ("history", 1), ("columns", 2)),
    ):
        with pytest.raises(FluxError) as refused:
            check_request(_request(weights=weights))
        assert refused.value.code.code == "FLX-5038"


def _asked(table: str = "", relationship: str = "", tail: str = "") -> tuple:
    """The classes a 1-3-0 document asks: a plots table under a gardens parent, plus the asks."""
    text = (
        f'_schemaURL: "{URL_1_3_0}"\n'
        "tables:\n"
        "  gardens:\n"
        "    columns:\n"
        "      id: {domain: category}\n"
        "      region: {domain: category}\n"
        "  plots:\n"
        "    columns:\n"
        "      garden: {domain: category}\n"
        "      kind: {domain: category}\n"
        "      size: {domain: number}\n"
        "      planted: {domain: timestamp}\n"
        "      dug: {domain: timestamp}\n" + table + "relationships:\n"
        "  - parent: {table: gardens, columns: [id]}\n"
        "    child: {table: plots, columns: [garden]}\n"
        "    statistics: []\n" + relationship + tail
    )
    return asked_classes(load_request_text(text))


def test_no_ask_is_no_class() -> None:
    assert _asked() == ()


@pytest.mark.parametrize(
    ("asks", "cls"),
    [
        ({"table": "    cliqueColumns: [size, kind]\n"}, "cliques"),
        ({"table": "    rowCount: true\n"}, "columns"),
        ({"table": "    datePairs: [{start: planted, end: dug}]\n"}, "dates"),
        ({"table": "    calendar: [planted]\n"}, "dates"),
        ({"table": "    history: {}\n"}, "history"),
        ({"relationship": "    linked: [{column: kind, parentColumn: region}]\n"}, "linked"),
        (
            {
                "table": "    rankCorrelations: [{definition: kendallTau/1, columns: [size, planted]}]\n"
            },
            "rankCorrelations",
        ),
        ({"relationship": "    groupBy: [region]\n"}, "relationships"),
        ({"tail": "queries: [{name: q, sql: SELECT 1, unit: {table: plots}}]\n"}, "queries"),
    ],
)
def test_each_ask_names_its_class(asks: dict, cls: str) -> None:
    assert _asked(**asks) == (cls,)


def test_a_relationship_statistic_and_a_column_metric_each_name_their_class() -> None:
    request = load_request_text(
        _leases("weights: {columns: 1, history: 1}\n").replace(
            "weights: {columns: 1, history: 1}\n", ""
        )
    )
    assert asked_classes(request) == ("columns", "history")
    columns_only = replace(
        request,
        tables=(replace(request.tables[0], row_count=False, history=None),),
    )
    # A column's statistic other than nullCount/2 alone asks the columns class.
    assert asked_classes(columns_only) == ("columns",)


def test_an_unknown_class_is_refused_without_quoting_it() -> None:
    long_key = "x" * 600
    said = _refusal(_leases(f"weights: {{columns: 1, history: 1, {long_key}: 1}}\n"))
    assert "request.weights" in said and long_key not in said
    assert "cliques" in said  # names the classes it reads instead


def test_check_request_refuses_a_class_that_is_not_a_string_with_flx_5038() -> None:
    for weights in ((("columns", 1), ("history", 1), (1, 1)), (("columns", "1"), ("history", 1))):
        with pytest.raises(FluxError) as refused:
            check_request(_request(weights=weights))  # type: ignore[arg-type]
        assert refused.value.code.code == "FLX-5038"


def test_the_new_names_are_exported() -> None:
    import flux_stats.request as module

    for name in (
        "REQUEST_SCHEMA_URL_1_4_0",
        "WEIGHT_CLASSES",
        "MOST_CLASS_WEIGHT",
        "asked_classes",
    ):
        assert name in module.__all__
