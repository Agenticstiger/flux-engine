# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The request a call sends and the reader of the reply: bytes in, bytes out, no socket."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict

import pytest

from flux_engine.core.errors import FluxError
from flux_engine_agentic.chat import (
    MAX_ANSWER_DEPTH,
    MAX_ANSWER_VALUES,
    MAX_REQUEST_BYTES,
    MAX_RESPONSE_BYTES,
    MAX_TOKEN_BUDGET,
    CompletionError,
    build_chat_request,
    check_schema_vocabulary,
    parse_answer,
    read_completion,
)

pytestmark = pytest.mark.unit

SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": ["lend", "return"]},
        "count": {"type": "integer", "minimum": 0, "maximum": 1000},
    },
    "required": ["kind", "count"],
    "additionalProperties": False,
}


def _request(**changes: Any) -> Any:
    arguments: Dict[str, Any] = {
        "model": "library-model",
        "system": "You propose loans.",
        "user": '{"books":3}',
        "schema_name": "loan_tilt",
        "schema": SCHEMA,
        "max_tokens": 128,
        "seed": 42,
    }
    arguments.update(changes)
    return build_chat_request(**arguments)


def test_a_request_is_canonical_json_and_its_digest_is_the_sha256_of_its_bytes() -> None:
    request = _request()
    document = json.loads(request.body)
    assert request.body == json.dumps(
        document, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    assert request.digest == "sha256:" + hashlib.sha256(request.body).hexdigest()
    assert request.max_tokens == 128
    assert request.model == "library-model"


def test_the_same_call_is_the_same_bytes_and_any_change_is_not() -> None:
    assert _request().body == _request().body
    for change in (
        {"model": "other-model"},
        {"system": "You propose returns."},
        {"user": '{"books":4}'},
        {"schema_name": "return_tilt"},
        {"max_tokens": 129},
        {"seed": 43},
    ):
        assert _request(**change).digest != _request().digest, change


def test_every_request_carries_the_schema_and_asks_for_no_randomness_and_no_stream() -> None:
    document = json.loads(_request().body)
    assert document["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "loan_tilt", "strict": True, "schema": SCHEMA},
    }
    assert document["temperature"] == 0
    assert document["seed"] == 42
    assert document["stream"] is False
    assert document["max_tokens"] == 128
    assert [message["role"] for message in document["messages"]] == ["system", "user"]


@pytest.mark.parametrize(
    "change",
    [
        {"model": ""},
        {"model": "m" * 513},
        {"model": "modèle"},
        {"model": "two\nlines"},
        {"model": 5},
        {"schema_name": ""},
        {"schema_name": "has space"},
        {"schema_name": "x" * 65},
        {"schema_name": "ünï"},
        {"max_tokens": 0},
        {"max_tokens": -1},
        {"max_tokens": MAX_TOKEN_BUDGET + 1},
        {"max_tokens": True},
        {"max_tokens": 1.5},
        {"seed": -1},
        {"seed": 2**31},
        {"seed": False},
        {"system": 3},
        {"user": None},
        {"schema": {}},
        {"schema": {"type": "array"}},
        {"user": "x" * (MAX_REQUEST_BYTES + 1)},
    ],
)
def test_a_request_that_may_not_be_sent_is_refused_with_the_code_and_nothing_is_built(
    change: Dict[str, Any],
) -> None:
    with pytest.raises(FluxError) as raised:
        _request(**change)
    assert str(raised.value).startswith("FLX-4118: ")


def test_the_budget_and_the_seed_accept_their_limits() -> None:
    assert _request(max_tokens=1).max_tokens == 1
    assert _request(max_tokens=MAX_TOKEN_BUDGET).max_tokens == MAX_TOKEN_BUDGET
    assert json.loads(_request(seed=0).body)["seed"] == 0
    assert json.loads(_request(seed=2**31 - 1).body)["seed"] == 2**31 - 1


def test_a_request_just_under_the_size_cap_is_built() -> None:
    probe = len(_request(user="").body)
    request = _request(user="x" * (MAX_REQUEST_BYTES - probe))
    assert len(request.body) == MAX_REQUEST_BYTES


@pytest.mark.parametrize(
    "schema",
    [
        SCHEMA,
        {
            "type": "object",
            "properties": {"n": {"type": "integer"}},
            "required": ["n"],
            "additionalProperties": False,
        },
        {
            "type": "object",
            "title": "a row",
            "description": "weights",
            "properties": {"a": {"type": "integer", "enum": [1, 2]}},
            "additionalProperties": False,
        },
        {
            "type": "object",
            "properties": {
                "o": {"type": "object", "properties": {}, "additionalProperties": False}
            },
            "additionalProperties": False,
        },
        {
            "type": "object",
            "properties": {"w": {"type": "integer", "minimum": 0, "maximum": 1000000}},
            "additionalProperties": False,
        },
    ],
)
def test_the_schema_vocabulary_accepts_objects_strings_integers_enums_and_required(
    schema: Dict[str, Any],
) -> None:
    check_schema_vocabulary(schema)


def _object(**properties: Any) -> Dict[str, Any]:
    return {"type": "object", "properties": properties, "additionalProperties": False}


@pytest.mark.parametrize(
    "schema",
    [
        _object(a={"type": "array", "items": {"type": "integer"}}),
        _object(a={"$ref": "#/$defs/a"}),
        {**_object(), "oneOf": [_object()]},
        _object(a={"type": "string", "pattern": "^a"}),
        _object(a={"type": "string", "format": "email"}),
        _object(a={"type": "number"}),
        _object(a={"type": "boolean"}),
        _object(a={"type": ["integer", "null"]}),
        _object(a={}),
        _object(a={"enum": ["x", 1]}),
        {"type": "object", "properties": {}, "additionalProperties": True},
        {"type": "object", "properties": {}, "additionalProperties": {"type": "integer"}},
        {"type": "object", "properties": {}},
        {"type": "object", "additionalProperties": False},
        {"type": "object", "properties": [], "additionalProperties": False},
        _object(a={"type": "object"}),
        _object(a={"type": "object", "properties": {}}),
        _object(a={"type": "string", "enum": []}),
        _object(a={"type": "integer", "enum": [1.5]}),
        _object(a={"type": "integer", "enum": [True]}),
        _object(a={"type": "integer", "enum": ["1"]}),
        _object(a={"type": "string", "enum": [1]}),
        _object(a={"type": "string", "enum": ["x", "x"]}),
        _object(a={"type": "integer", "enum": [2**60]}),
        _object(a={"type": "integer", "minimum": 0.5}),
        _object(a={"type": "integer", "minimum": True}),
        _object(a={"type": "integer", "minimum": 5, "maximum": 1}),
        _object(a={"type": "integer", "enum": [10], "maximum": 5}),
        _object(a={"type": "integer", "enum": [1, 2], "minimum": 2}),
        _object(a={"type": "string", "minimum": 0}),
        _object(a={"type": "string", "properties": {}}),
        {**_object(), "enum": ["a"]},
        {**_object(), "minimum": 0},
        {**_object(), "required": "a"},
        {**_object(), "required": [1]},
        {**_object(a={"type": "string"}), "required": ["a", "a"]},
        {**_object(), "required": ["zz"]},
        {**_object(), "title": {"oneOf": [{"type": "array"}], "$ref": "x"}},
        {**_object(), "description": ["a list"]},
        {**_object(), "description": "x" * 1001},
        {**_object(), "$schema": "https://json-schema.org/draft/2020-12/schema"},
    ],
)
def test_the_schema_vocabulary_refuses_anything_a_server_may_ignore(schema: Dict[str, Any]) -> None:
    with pytest.raises(FluxError) as raised:
        check_schema_vocabulary(schema)
    assert str(raised.value).startswith("FLX-4118: ")


def test_a_schema_nested_past_the_limit_is_refused() -> None:
    node: Dict[str, Any] = {"type": "object", "properties": {}, "additionalProperties": False}
    schema = node
    for _ in range(12):
        child: Dict[str, Any] = {"type": "object", "properties": {}, "additionalProperties": False}
        node["properties"]["n"] = child
        node = child
    with pytest.raises(FluxError, match="nests deeper"):
        check_schema_vocabulary(schema)


def _reply(**changes: Any) -> bytes:
    document: Dict[str, Any] = {
        "id": "x",
        "model": "stub-model-1b",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": '{"kind":"lend","count":3}'},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 40, "completion_tokens": 9, "total_tokens": 49},
    }
    document.update(changes)
    return json.dumps(document).encode("utf-8")


def test_a_completion_is_read_as_the_server_wrote_it() -> None:
    completion = read_completion(_reply())
    assert completion.model == "stub-model-1b"
    assert completion.content == '{"kind":"lend","count":3}'
    assert completion.finish_reason == "stop"
    assert completion.refusal is None
    assert (completion.prompt_tokens, completion.completion_tokens) == (40, 9)


def test_a_reply_without_usage_has_no_token_counts() -> None:
    document = json.loads(_reply())
    del document["usage"]
    completion = read_completion(json.dumps(document).encode("utf-8"))
    assert (completion.prompt_tokens, completion.completion_tokens) == (None, None)


@pytest.mark.parametrize(
    "usage", [{"prompt_tokens": -1}, {"prompt_tokens": True}, {"prompt_tokens": 1.5}, []]
)
def test_a_token_count_that_is_not_a_whole_number_is_not_taken(usage: Any) -> None:
    completion = read_completion(_reply(usage=usage))
    assert completion.prompt_tokens is None


def test_a_model_that_refused_is_a_completion_with_a_refusal_and_no_text() -> None:
    choice = {
        "index": 0,
        "message": {"role": "assistant", "content": None, "refusal": "I will not."},
        "finish_reason": "stop",
    }
    completion = read_completion(_reply(choices=[choice]))
    assert completion.content == ""
    assert completion.refusal == "I will not."


def test_a_reply_that_stopped_for_length_says_so() -> None:
    choice = {
        "index": 0,
        "message": {"role": "assistant", "content": '{"kind":"len'},
        "finish_reason": "length",
    }
    assert read_completion(_reply(choices=[choice])).finish_reason == "length"


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"not json",
        b"[]",
        b"\xff\xfe",
        b'{"model":"m","choices":[]}',
        b'{"model":"m","choices":[{"message":{"content":"a"}},{"message":{"content":"b"}}]}',
        b'{"choices":[{"message":{"content":"a"}}]}',
        b'{"model":"","choices":[{"message":{"content":"a"}}]}',
        b'{"model":"m","choices":[{"message":"a"}]}',
        b'{"model":"m","choices":["a"]}',
        b'{"model":"m","choices":[{"message":{"content":5}}]}',
        b'{"model":"m","choices":[{"message":{"content":"a","refusal":5}}]}',
        b'{"model":"m","choices":[{"message":{"content":"a"},"finish_reason":5}]}',
        b'{"model":"m","model":"n","choices":[{"message":{"content":"a"}}]}',
        b'{"model":"m","choices":[{"message":{"content":NaN}}]}',
    ],
)
def test_a_reply_that_is_not_a_single_completion_is_a_completion_error(raw: bytes) -> None:
    with pytest.raises(CompletionError) as raised:
        read_completion(raw)
    assert raised.value.reason


def test_a_reply_over_the_size_cap_is_refused_and_a_deep_one_too() -> None:
    with pytest.raises(CompletionError, match="size cap"):
        read_completion(b" " * (MAX_RESPONSE_BYTES + 1))
    deep = (
        b'{"model":"m","choices":[{"message":{"content":"a"}}],"x":' + b"[" * 40 + b"]" * 40 + b"}"
    )
    with pytest.raises(CompletionError, match="nests deeper"):
        read_completion(deep)
    absurd = b'{"x":' + b"[" * 200_000 + b"]" * 200_000 + b"}"
    with pytest.raises(CompletionError):
        read_completion(absurd)


def test_the_size_cap_is_sixteen_mebibytes() -> None:
    assert MAX_RESPONSE_BYTES == 16 * 1024 * 1024


def test_an_answer_is_one_json_document_and_nothing_else() -> None:
    assert parse_answer('{"kind":"lend","count":3}') == {"kind": "lend", "count": 3}
    assert parse_answer('  {"a":1}\n') == {"a": 1}
    for text in (
        '```json\n{"a":1}\n```',
        'Here you go: {"a":1}',
        '{"a":1} {"b":2}',
        '{"a":1,"a":2}',
        '{"a":NaN}',
        '{"a":Infinity}',
        '{"a":1e999}',
        '{"a":-1e999}',
        '{"a":"\\ud800"}',
        '{"\\udfff":1}',
        '{"a":',
        "",
    ):
        with pytest.raises(CompletionError):
            parse_answer(text)


def test_an_answer_nested_past_the_limit_is_refused() -> None:
    inside = "[" * MAX_ANSWER_DEPTH + "]" * MAX_ANSWER_DEPTH
    assert parse_answer(inside) is not None
    with pytest.raises(CompletionError, match="nests deeper"):
        parse_answer("[" * (MAX_ANSWER_DEPTH + 1) + "]" * (MAX_ANSWER_DEPTH + 1))


def test_an_answer_that_is_not_text_is_refused() -> None:
    with pytest.raises(CompletionError):
        parse_answer(5)  # type: ignore[arg-type]


def test_a_reply_that_holds_more_values_than_the_bound_is_refused_before_it_is_parsed() -> None:
    import time

    many = (
        b'{"model":"m","choices":[{"message":{"content":"a"}}],"x":[' + b"[]," * 5_000_000 + b"[]]}"
    )
    assert len(many) < MAX_RESPONSE_BYTES
    started = time.monotonic()
    with pytest.raises(CompletionError, match="more than 65536 values"):
        read_completion(many)
    assert time.monotonic() - started < 5.0
    with pytest.raises(CompletionError, match="values"):
        parse_answer("[" + "0," * MAX_ANSWER_VALUES + "0]")


def test_the_value_bound_does_not_count_what_is_inside_a_string() -> None:
    text = json.dumps({"note": "[{,}]" * 100_000, "n": [1, 2, 3]})
    assert parse_answer(text)["n"] == [1, 2, 3]
    escaped = json.dumps({"note": '\\"[,' * 50_000})
    assert parse_answer(escaped)["note"].startswith('\\"[,')


def test_a_reply_at_the_bound_is_read_and_one_value_more_is_not() -> None:
    # {"a":[0,...]} counts 1, a comma per value but the first, two openers and one string
    def text(values: int) -> str:
        return '{"a":[' + ",".join("0" * values) + "]}"

    fits = MAX_ANSWER_VALUES - 3
    assert len(parse_answer(text(fits))["a"]) == fits
    with pytest.raises(CompletionError, match="values"):
        parse_answer(text(fits + 1))


def test_many_small_strings_are_refused_after_one_short_pass() -> None:
    import time

    started = time.monotonic()
    with pytest.raises(CompletionError, match="values"):
        parse_answer("[" + '"a",' * 4_000_000 + '"a"]')
    with pytest.raises(CompletionError, match="values"):
        parse_answer('"a"' * 5_000_000)  # adjacent strings, no comma between them
    assert time.monotonic() - started < 30.0


@pytest.mark.parametrize("model", ["\x1b[31mred", "tab\there", "line\nbreak", "\u200e"])
def test_a_model_name_that_is_not_printable_text_is_refused(model: str) -> None:
    with pytest.raises(CompletionError, match="model"):
        read_completion(_reply(model=model))


def test_counting_values_takes_one_pass_whatever_the_strings_hold() -> None:
    import time

    started = time.monotonic()
    big = '{"model":"m","choices":[{"message":{"content":"' + "x" * 15_000_000 + '"}}]}'
    assert read_completion(big.encode("ascii")).content == "x" * 15_000_000
    crafted = '"' + '\\"' * 7_000_000  # a string that never closes, full of escaped quotes
    with pytest.raises(CompletionError, match="not valid JSON"):
        parse_answer(crafted)
    unclosed = '{"a":"' + "y" * 15_000_000
    with pytest.raises(CompletionError, match="not valid JSON"):
        parse_answer(unclosed)
    # one pass is a few seconds on a busy machine; a pass per quote would take hours
    assert time.monotonic() - started < 60.0
