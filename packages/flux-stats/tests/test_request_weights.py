# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Request format 1-4-0: relative weights for the budget (PROFILE-REQUEST-SPEC.md section 9).

A request may hold ``weights``, a whole number from 1 to 1 000 000 for each class of statistics it
asks something of, and for no other class. A request that holds weights names format 1-4-0, one
that holds none keeps the format it named and its bytes, an earlier format that holds weights is
refused with ``FLX-5038`` naming the addition and the format to name, and what is written is read
back equal.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from flux_stats.errors import FluxError
from flux_stats.request import (
    MOST_WEIGHT,
    NULL_COUNT,
    REQUEST_SCHEMA_URL_1_3_0,
    REQUEST_SCHEMA_URL_1_4_0,
    WEIGHT_CLASSES,
    ProfileRequest,
    RequestColumn,
    RequestDatePair,
    RequestEnd,
    RequestHistory,
    RequestLinked,
    RequestRelationship,
    RequestTable,
    asked_classes,
    check_request,
    load_request_text,
    render_request,
)

pytestmark = pytest.mark.unit

URL_1_4_0 = (
    "https://agenticstiger.github.io/flux/engine/spec/profile-request/1-4-0/FluxProfileRequest.json"
)


def _text(url: str, weights: str) -> str:
    return (
        f'_schemaURL: "{url}"\n'
        "tables:\n"
        "  lease:\n"
        "    rowCount: true\n"
        "    columns:\n"
        "      status: {domain: category, statistics: [levelHistogram/1]}\n"
        "      valid_from: {domain: timestamp}\n"
        "      valid_to: {domain: timestamp}\n"
        "    history: {}\n" + weights
    )


def _refusal(text: str) -> str:
    with pytest.raises(FluxError) as refused:
        load_request_text(text)
    assert refused.value.code.code == "FLX-5038"
    return str(refused.value)


def _request(weights: object = None) -> ProfileRequest:
    return ProfileRequest(
        contract_digest="sha256:" + "0" * 64,
        fractional_bits=16,
        tables=(
            RequestTable(
                expose_id="lease",
                row_count=True,
                columns=(
                    RequestColumn("status", "category", (), ("levelHistogram/1",)),
                    RequestColumn("valid_from", "timestamp", (), ()),
                    RequestColumn("valid_to", "timestamp", (), ()),
                ),
                history=RequestHistory(),
            ),
        ),
        weights=weights,  # type: ignore[arg-type]
    )


def test_the_constant_names_the_published_1_4_0_url() -> None:
    assert REQUEST_SCHEMA_URL_1_4_0 == URL_1_4_0


def test_the_classes_are_the_nine_of_the_specification_in_name_order() -> None:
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
    assert MOST_WEIGHT == 1_000_000


def test_a_request_with_weights_names_1_4_0_and_reads_back_equal() -> None:
    request = _request((("columns", 1), ("history", 1)))
    text = render_request(request)
    assert URL_1_4_0 in text
    assert text.endswith('"weights":\n  "columns": 1\n  "history": 1\n')
    check_request(request)
    assert load_request_text(text) == request


def test_a_request_without_weights_keeps_its_format_and_bytes() -> None:
    text = render_request(_request())
    assert REQUEST_SCHEMA_URL_1_3_0 in text and "weights" not in text


def test_weights_are_read_in_name_order_whatever_the_order_written() -> None:
    read = load_request_text(_text(URL_1_4_0, "weights:\n  history: 3\n  columns: 1\n"))
    assert read.weights == (("columns", 1), ("history", 3))


@pytest.mark.parametrize("url", [REQUEST_SCHEMA_URL_1_3_0])
def test_an_earlier_format_that_holds_weights_is_refused_naming_the_format(url: str) -> None:
    said = _refusal(_text(url, "weights:\n  columns: 1\n  history: 1\n"))
    assert "request.weights" in said and "1-4-0" in said and URL_1_4_0 in said


def test_an_unknown_class_is_refused_naming_it() -> None:
    said = _refusal(_text(URL_1_4_0, "weights:\n  columns: 1\n  history: 1\n  budget: 1\n"))
    assert "request.weights.'budget'" in said


def test_an_unknown_class_with_a_bidi_control_is_quoted_escaped() -> None:
    said = _refusal(
        _text(URL_1_4_0, 'weights:\n  columns: 1\n  history: 1\n  "bu\\u202edget": 1\n')
    )
    assert "\u202e" not in said and "\\u202e" in said


def test_a_class_the_request_asks_nothing_of_is_refused_naming_it() -> None:
    said = _refusal(_text(URL_1_4_0, "weights:\n  columns: 1\n  history: 1\n  queries: 1\n"))
    assert "request.weights.queries" in said


def test_an_asked_class_left_unweighed_is_refused_naming_it() -> None:
    said = _refusal(_text(URL_1_4_0, "weights:\n  columns: 1\n"))
    assert "request.weights" in said and "'history'" in said


@pytest.mark.parametrize("value", ["0", "-1", "1000001", "true", '"2"', "null", "[1]"])
def test_a_weight_that_is_not_a_whole_number_from_1_to_1_000_000_is_refused(value: str) -> None:
    said = _refusal(_text(URL_1_4_0, f"weights:\n  columns: {value}\n  history: 1\n"))
    assert "request.weights.columns" in said


def test_weights_that_are_not_a_mapping_are_refused() -> None:
    said = _refusal(_text(URL_1_4_0, "weights: [columns, history]\n"))
    assert "request.weights" in said


def test_a_weight_at_the_bound_is_read() -> None:
    read = load_request_text(_text(URL_1_4_0, "weights:\n  columns: 1000000\n  history: 1\n"))
    assert read.weights == (("columns", 1_000_000), ("history", 1))


def test_check_refuses_a_built_request_whose_weights_miss_an_asked_class() -> None:
    with pytest.raises(FluxError) as refused:
        check_request(_request((("columns", 1),)))
    assert refused.value.code.code == "FLX-5038"


def test_each_class_is_asked_by_exactly_the_asks_it_covers() -> None:
    empty = ProfileRequest(
        contract_digest=None,
        fractional_bits=16,
        tables=(
            RequestTable(
                "lease",
                False,
                (
                    RequestColumn("status", "category", (), ()),
                    RequestColumn("valid_from", "timestamp", (), ()),
                    RequestColumn("valid_to", "timestamp", (), ()),
                ),
            ),
            RequestTable("tenant", False, (RequestColumn("tenant_id", "category", (), ()),)),
        ),
    )
    assert asked_classes(empty) == ()
    lease, tenant = empty.tables
    nulls = replace(
        lease, columns=(RequestColumn("status", "category", (), (NULL_COUNT,)),) + lease.columns[1:]
    )
    assert asked_classes(replace(empty, tables=(nulls, tenant))) == ("nullCounts",)
    counted = replace(empty, tables=(replace(lease, row_count=True), tenant))
    assert asked_classes(counted) == ("columns",)
    dated = replace(
        lease,
        date_pairs=(RequestDatePair("valid_from", "valid_to"),),
        clique_columns=("status",),
        history=RequestHistory(),
    )
    assert asked_classes(replace(empty, tables=(dated, tenant))) == ("cliques", "dates", "history")
    linked = RequestRelationship(
        parent=RequestEnd("tenant", ("tenant_id",)),
        child=RequestEnd("lease", ("status",)),
        statistics=(),
        linked=(RequestLinked(column="status", parent_column="tenant_id"),),
    )
    assert asked_classes(replace(empty, relationships=(linked,))) == ("linked",)
    counted_children = replace(linked, statistics=("mean/1",), linked=())
    assert asked_classes(replace(empty, relationships=(counted_children,))) == ("relationships",)


def test_weights_are_written_in_name_order_whatever_the_tuple_order() -> None:
    read = load_request_text(_text(URL_1_4_0, "weights:\n  columns: 1\n  history: 3\n"))
    shuffled = replace(read, weights=(("history", 3), ("columns", 1)))
    text = render_request(shuffled)
    assert text.index('"columns": 1') < text.index('"history": 3')
    assert render_request(read) == text
