# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Request format 1-5-0: a tier, coarsening limits and transforms (PROFILE-REQUEST-SPEC.md section 10).

A request may ask for a tier (``full`` or ``coarse``), for limits that tighten a profiler's own
(only beside ``coarse``) and for transforms of columns by kind. The reader refuses with ``FLX-5038``
a request that breaks the rules, names where, and never repeats a value of the document. A request
without the keys reads as it did.
"""

from __future__ import annotations

import copy
from typing import Any, Dict

import pytest

from flux_stats.errors import FluxError
from flux_stats.request import (
    REQUEST_SCHEMA_URL,
    REQUEST_SCHEMA_URL_1_4_0,
    REQUEST_SCHEMA_URL_1_5_0,
    RequestCoarsening,
    RequestTransform,
    load_request_text,
    parse_request,
    render_request,
    request_document,
)

LEAK = "zzLeakzz"


def _document(**extra: Any) -> Dict[str, Any]:
    document: Dict[str, Any] = {
        "_schemaURL": REQUEST_SCHEMA_URL_1_5_0,
        "tables": {
            "dues": {
                "rowCount": True,
                "columns": {
                    "amount": {
                        "domain": "number",
                        "metrics": ["sum"],
                        "statistics": ["marginalHistogram/1"],
                    },
                    "paid_on": {"domain": "timestamp", "metrics": ["min", "max"]},
                    "plan": {"domain": "category", "metrics": ["distinctCount"]},
                },
            }
        },
    }
    document.update(extra)
    return document


def _transform(column: str = "amount", kind: str = "scale", table: str = "dues") -> Dict[str, Any]:
    return {"table": table, "column": column, "kind": kind}


def _refused(document: Any) -> str:
    with pytest.raises(FluxError) as caught:
        parse_request(document)
    assert "FLX-5038" in str(caught.value)
    return str(caught.value)


def test_the_spec_example_reads() -> None:
    request = parse_request(
        _document(
            tier="coarse",
            coarsening={"maxBins": 4},
            transforms=[_transform("amount", "scale"), _transform("paid_on", "shift")],
        )
    )
    assert request.tier == "coarse"
    assert request.coarsening == RequestCoarsening(max_bins=4, max_levels=None, share_step=None)
    assert request.transforms == (
        RequestTransform(table="dues", column="amount", kind="scale"),
        RequestTransform(table="dues", column="paid_on", kind="shift"),
    )


def test_absent_keys_mean_full_and_nothing_else() -> None:
    request = parse_request(_document())
    assert request.tier == "full"
    assert request.coarsening is None
    assert request.transforms == ()


def test_an_earlier_format_without_the_keys_reads_as_before() -> None:
    document = _document()
    document["_schemaURL"] = REQUEST_SCHEMA_URL
    request = parse_request(document)
    assert (request.tier, request.coarsening, request.transforms) == ("full", None, ())


def test_every_limit_reads_with_the_step_exact() -> None:
    request = parse_request(
        _document(
            tier="coarse",
            coarsening={"maxBins": 1000, "maxLevels": 1, "shareStep": "0.25"},
        )
    )
    assert request.coarsening == RequestCoarsening(1000, 1, "0.25")


def test_the_full_tier_and_a_permute_of_a_category_read() -> None:
    request = parse_request(_document(tier="full", transforms=[_transform("plan", "permute")]))
    assert request.tier == "full"
    assert request.transforms[0].kind == "permute"


def test_a_format_1_4_0_request_reads_here_too() -> None:
    document = _document()
    document["_schemaURL"] = REQUEST_SCHEMA_URL_1_4_0
    assert parse_request(document).tier == "full"


@pytest.mark.parametrize(
    "key,value",
    [
        ("tier", "coarse"),
        ("coarsening", {"maxBins": 4}),
        ("transforms", [{"table": "dues", "column": "amount", "kind": "scale"}]),
    ],
)
@pytest.mark.parametrize("url", [REQUEST_SCHEMA_URL, REQUEST_SCHEMA_URL_1_4_0])
def test_the_keys_under_an_earlier_format_are_refused(key: str, value: Any, url: str) -> None:
    document = _document(**{key: value})
    document["_schemaURL"] = url
    message = _refused(document)
    assert key in message


@pytest.mark.parametrize("tier", [LEAK, "distorted", 3, None, ["coarse"], True])
def test_a_tier_that_is_not_full_or_coarse_is_refused(tier: Any) -> None:
    message = _refused(_document(tier=tier))
    assert "request.tier" in message
    assert LEAK not in message and "distorted" not in message


@pytest.mark.parametrize("tier", ["full", None])
def test_coarsening_beside_another_tier_is_refused(tier: Any) -> None:
    document = _document(coarsening={"maxBins": 4})
    if tier is not None:
        document["tier"] = tier
    assert "request.coarsening" in _refused(document)


@pytest.mark.parametrize(
    "limits",
    [
        {"maxBins": 0},
        {"maxBins": 1001},
        {"maxLevels": -1},
        {"maxBins": True},
        {"maxLevels": 2.0},
        {"maxBins": "4"},
        {"shareStep": 0.5},
        {"shareStep": "0"},
        {"shareStep": "1.01"},
        {"shareStep": "-0.1"},
        {"shareStep": f"{LEAK}"},
        {"shareStep": "1e-1"},
        {"shareStep": None},
    ],
)
def test_a_limit_out_of_bounds_or_of_the_wrong_type_is_refused(limits: Dict[str, Any]) -> None:
    message = _refused(_document(tier="coarse", coarsening=limits))
    assert "request.coarsening." + next(iter(limits)) in message
    assert LEAK not in message


def test_an_unknown_key_in_coarsening_is_refused_without_echo() -> None:
    message = _refused(_document(tier="coarse", coarsening={LEAK: 4}))
    assert "request.coarsening" in message and LEAK not in message


def test_a_coarsening_that_is_not_a_mapping_is_refused() -> None:
    assert "request.coarsening" in _refused(_document(tier="coarse", coarsening=[4]))


def test_an_unknown_key_in_a_transform_is_refused_without_echo() -> None:
    entry = _transform()
    entry[LEAK] = 2
    message = _refused(_document(transforms=[entry]))
    assert "request.transforms[0]" in message and LEAK not in message


def test_a_transform_missing_a_key_is_refused() -> None:
    entry = _transform()
    del entry["kind"]
    assert "request.transforms[0]" in _refused(_document(transforms=[entry]))


def test_a_transform_of_a_table_that_is_not_asked_is_refused() -> None:
    message = _refused(_document(transforms=[_transform(table=LEAK)]))
    assert "request.transforms[0].table" in message and LEAK not in message


def test_a_transform_of_a_column_the_table_does_not_name_is_refused() -> None:
    message = _refused(_document(transforms=[_transform(column=LEAK)]))
    assert "request.transforms[0].column" in message and LEAK not in message


@pytest.mark.parametrize(
    "column,kind",
    [
        ("amount", "shift"),
        ("amount", "permute"),
        ("paid_on", "scale"),
        ("plan", "scale"),
        ("plan", "shift"),
    ],
)
def test_a_kind_that_does_not_fit_the_domain_is_refused(column: str, kind: str) -> None:
    assert "request.transforms[0].kind" in _refused(
        _document(transforms=[_transform(column, kind)])
    )


@pytest.mark.parametrize("kind", [LEAK, 3, None])
def test_a_kind_that_is_not_known_is_refused(kind: Any) -> None:
    message = _refused(_document(transforms=[_transform(kind="scale") | {"kind": kind}]))
    assert "request.transforms[0].kind" in message and LEAK not in message


def test_a_column_named_twice_is_refused() -> None:
    message = _refused(_document(transforms=[_transform(), _transform()]))
    assert "request.transforms[1]" in message


@pytest.mark.parametrize("value", [[], {}, "scale", None])
def test_a_transforms_list_that_is_empty_or_not_a_list_is_refused(value: Any) -> None:
    assert "request.transforms" in _refused(_document(transforms=value))


def test_transforms_out_of_order_are_refused() -> None:
    message = _refused(_document(transforms=[_transform("paid_on", "shift"), _transform()]))
    assert "request.transforms[1]" in message


def test_the_order_is_by_table_then_column_by_code_point() -> None:
    document = _document()
    document["tables"]["Zed"] = copy.deepcopy(document["tables"]["dues"])
    ordered = [_transform(table="Zed"), _transform(table="dues")]
    assert [t.table for t in parse_request({**document, "transforms": ordered}).transforms] == [
        "Zed",
        "dues",
    ]
    assert "request.transforms[1]" in _refused({**document, "transforms": ordered[::-1]})


def test_an_unset_request_renders_as_it_did() -> None:
    request = parse_request(_document(_schemaURL=REQUEST_SCHEMA_URL))
    document = request_document(request)
    assert document["_schemaURL"] == REQUEST_SCHEMA_URL
    for key in ("tier", "coarsening", "transforms"):
        assert key not in document
    assert load_request_text(render_request(request)) == request


def test_a_full_tier_alone_is_not_written() -> None:
    request = parse_request(_document(tier="full"))
    assert "tier" not in request_document(request)


def test_a_tier_a_limit_and_transforms_read_back_equal() -> None:
    request = parse_request(
        _document(
            tier="coarse",
            coarsening={"maxBins": 4, "maxLevels": 3, "shareStep": "0.050"},
            transforms=[_transform("amount", "scale"), _transform("paid_on", "shift")],
        )
    )
    document = request_document(request)
    assert document["_schemaURL"] == REQUEST_SCHEMA_URL_1_5_0
    assert document["tier"] == "coarse"
    assert document["coarsening"] == {"maxBins": 4, "maxLevels": 3, "shareStep": "0.050"}
    assert document["transforms"] == [
        {"table": "dues", "column": "amount", "kind": "scale"},
        {"table": "dues", "column": "paid_on", "kind": "shift"},
    ]
    assert load_request_text(render_request(request)) == request


def test_one_limit_alone_is_written_and_read_back() -> None:
    request = parse_request(_document(tier="coarse", coarsening={"shareStep": "1"}))
    assert request_document(request)["coarsening"] == {"shareStep": "1"}
    assert load_request_text(render_request(request)) == request


def test_transforms_alone_choose_the_new_format_and_read_back() -> None:
    request = parse_request(_document(transforms=[_transform("plan", "permute")]))
    assert request_document(request)["_schemaURL"] == REQUEST_SCHEMA_URL_1_5_0
    assert load_request_text(render_request(request)) == request
