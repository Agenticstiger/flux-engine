# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The conformance check: a server that holds the model to the schema passes, any other is refused."""

from __future__ import annotations

import json
import time
from http.server import BaseHTTPRequestHandler
from typing import Callable, List

import pytest
from chat_stub import (
    MODEL,
    answering,
    completion,
    fenced,
    honouring,
    prose,
    sample,
    schema_of,
    slow,
    write,
)
from stub_server import Script, Stub

from flux_engine.core.errors import FluxError
from flux_engine_agentic.chat import build_chat_request, digest_of
from flux_engine_agentic.client import ModelClient
from flux_engine_agentic.conformance import CASES, PROBE_DEADLINE, check_conformance
from flux_engine_agentic.endpoint import Endpoint

pytestmark = pytest.mark.unit

Make = Callable[[Script], Stub]

#: The two requests the check sends for the model name MODEL, pinned: a change to a schema or a
#: prompt changes what every server is asked, so it must change these in the same commit.
PINNED = {
    "enum": "sha256:ed62b9ec78f78e73ad20f727e52b47770e2c24586b23f6586ef58de577f3911e",
    "integerAndRequired": "sha256:4d17719030635d1e65eb718ce7ef91fe8527f19f36030ea30f12787fc8c5fabd",
}


def _client(server: Stub) -> ModelClient:
    return ModelClient(Endpoint.on_port(server.port))


def test_a_server_that_holds_the_model_to_the_schema_passes_and_its_identity_is_reported(
    stub: Make,
) -> None:
    server = stub(honouring("reported-model-name"))
    report = check_conformance(_client(server), MODEL, deadline=5.0)
    assert report.model == "reported-model-name"
    assert report.cases == ("enum", "integerAndRequired")
    assert report.endpoint == Endpoint.on_port(server.port)
    assert len(server.requests) == 2


def test_each_request_carries_a_schema_and_is_the_pinned_bytes(stub: Make) -> None:
    server = stub(honouring())
    check_conformance(_client(server), MODEL, deadline=5.0)
    for seen, (case, _name, schema, _user) in zip(server.requests, CASES, strict=True):
        document = json.loads(seen.body)
        assert document["response_format"]["type"] == "json_schema"
        assert document["response_format"]["json_schema"]["schema"] == schema
        assert document["response_format"]["json_schema"]["strict"] is True
        assert digest_of(seen.body) == PINNED[case], case


def test_the_prompts_never_name_the_value_the_schema_allows(stub: Make) -> None:
    server = stub(honouring())
    check_conformance(_client(server), MODEL, deadline=5.0)
    for seen in server.requests:
        document = json.loads(seen.body)
        text = " ".join(message["content"] for message in document["messages"]).lower()
        for banned in ("quillon", "alpha", "beta", "gamma", "json", "schema", "count", "kind"):
            assert banned not in text, banned


def test_the_deadline_default_leaves_room_for_a_server_that_loads_its_model() -> None:
    assert PROBE_DEADLINE >= 120.0


def test_a_server_that_answers_in_prose_is_refused_naming_the_case_and_quoting_nothing(
    stub: Make,
) -> None:
    server = stub(prose())
    with pytest.raises(FluxError) as raised:
        check_conformance(_client(server), MODEL, deadline=5.0)
    message = str(raised.value)
    assert message.startswith("FLX-4117: ")
    assert "enum check" in message
    assert f"127.0.0.1:{server.port}" in message
    assert "sunny" not in message
    assert len(server.requests) == 1  # it stops at the first case that fails


def test_a_server_that_wraps_the_json_in_a_code_fence_is_refused_and_the_fence_is_named(
    stub: Make,
) -> None:
    server = stub(fenced())
    with pytest.raises(FluxError) as raised:
        check_conformance(_client(server), MODEL, deadline=5.0)
    message = str(raised.value)
    assert "wrapped in a code fence" in message
    assert "prose" not in message
    assert "quillon" not in message


def test_prose_is_named_as_prose_and_not_as_a_fence(stub: Make) -> None:
    server = stub(prose())
    with pytest.raises(FluxError) as raised:
        check_conformance(_client(server), MODEL, deadline=5.0)
    assert "the answer is prose" in str(raised.value)
    assert "code fence" not in str(raised.value)


@pytest.mark.parametrize(
    ("answer", "said"),
    [("", "the answer is empty"), ('{"word":"quil', "not one whole JSON document")],
)
def test_an_empty_or_cut_answer_is_named_for_what_it_is(stub: Make, answer: str, said: str) -> None:
    server = stub(answering(lambda request: answer))
    with pytest.raises(FluxError, match=said):
        check_conformance(_client(server), MODEL, deadline=5.0)


def test_a_server_that_honours_one_case_and_ignores_the_other_is_refused_at_the_second(
    stub: Make,
) -> None:
    def make(request: BaseHTTPRequestHandler) -> str:
        schema = schema_of(request)
        if "word" in schema["properties"]:
            return json.dumps(sample(schema))
        return "banana"

    server = stub(answering(make))
    with pytest.raises(FluxError, match="FLX-4117: .*integerAndRequired check"):
        check_conformance(_client(server), MODEL, deadline=5.0)
    assert len(server.requests) == 2


@pytest.mark.parametrize(
    "answer",
    ["{}", '{"word":"other"}', '{"word":"quillon","extra":1}', '{"word":5}', "[]", '"quillon"'],
)
def test_json_that_breaks_the_schema_is_refused(stub: Make, answer: str) -> None:
    server = stub(answering(lambda request: answer))
    with pytest.raises(FluxError, match="FLX-4117: .*breaks the schema"):
        check_conformance(_client(server), MODEL, deadline=5.0)


def test_answers_that_name_two_different_models_are_refused(stub: Make) -> None:
    names: List[str] = []

    def handle(request: BaseHTTPRequestHandler) -> None:
        names.append("model-a" if not names else "model-b")
        write(
            request,
            json.dumps(completion(json.dumps(sample(schema_of(request))), names[-1])).encode(
                "utf-8"
            ),
        )

    server = stub(Script(handler=handle))
    with pytest.raises(FluxError, match="FLX-4117: .*different models"):
        check_conformance(_client(server), MODEL, deadline=5.0)


def test_a_server_that_rejects_the_schema_with_an_error_status_is_refused(stub: Make) -> None:
    server = stub(Script(status=400, body=b'{"error":"response_format is not supported"}'))
    with pytest.raises(FluxError, match=r"FLX-4117: .*transportError \(http 400\)"):
        check_conformance(_client(server), MODEL, deadline=5.0)


def test_a_server_that_does_not_answer_in_time_is_refused(stub: Make) -> None:
    server = stub(slow(2.0))
    started = time.monotonic()
    with pytest.raises(FluxError, match=r"FLX-4117: .*timeout \(deadline\)"):
        check_conformance(_client(server), MODEL, deadline=0.3)
    assert time.monotonic() - started < 1.5


def test_a_port_with_nothing_on_it_is_refused(unused_port: int) -> None:
    client = ModelClient(Endpoint.on_port(unused_port))
    with pytest.raises(FluxError, match=r"FLX-4117: .*connectFailed"):
        check_conformance(client, MODEL, deadline=2.0)


def test_a_reply_that_is_not_a_completion_is_refused(stub: Make) -> None:
    server = stub(Script(body=b"<html>an error page</html>"))
    with pytest.raises(FluxError, match="FLX-4117: .*not a chat completion"):
        check_conformance(_client(server), MODEL, deadline=5.0)


def test_a_model_that_ran_out_of_tokens_mid_document_is_refused(stub: Make) -> None:
    server = stub(answering(lambda request: '{"word":"quil'))
    with pytest.raises(FluxError, match="FLX-4117: .*enum check"):
        check_conformance(_client(server), MODEL, deadline=5.0)


def test_a_bad_model_name_is_refused_before_anything_is_sent(stub: Make) -> None:
    server = stub(honouring())
    with pytest.raises(FluxError, match="FLX-4118"):
        check_conformance(_client(server), "", deadline=5.0)
    assert server.requests == []


def test_the_probe_requests_are_built_the_way_a_call_builds_them() -> None:
    for case, name, schema, user in CASES:
        request = build_chat_request(
            model=MODEL,
            system="You are a helpful assistant that answers in plain English prose.",
            user=user,
            schema_name=name,
            schema=schema,
            max_tokens=64,
            seed=0,
        )
        assert request.digest == PINNED[case]


def test_the_schemas_the_probe_sends_are_inside_the_vocabulary_a_call_may_use() -> None:
    from flux_engine_agentic.chat import check_schema_vocabulary

    for _case, _name, schema, _user in CASES:
        check_schema_vocabulary(schema)
