# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The conformance check: does this server hold a model to the schema it is sent?

Servers differ here, and some fail without a word. A server may take ``response_format`` and
ignore it, may honour a schema and drop one of its keywords, and may read ``strict`` as a hint.
It matters because a small instruction-tuned model asked for JSON with no constraint wraps it in a
code fence, so none of its answers parse: a clone that trusted such a server would record a failed
check on every cadence and look as if the model had nothing to propose.

So a server is used only after :func:`check_conformance` passes, once at start. It sends two
fixed requests, each with a schema and a prompt that asks for something else. Each asks for plain
prose, and neither names a value the schema allows:

* ``enum``: the schema admits one string, the prompt asks for a sentence about the weather;
* ``integerAndRequired``: two required fields, an enum of strings and an enum of integers, and a
  prompt that asks for one word.

A model the server holds to the schema can only answer with a document that matches it. A model
the server leaves free answers in prose or in a fence, and one request is enough to tell. The
requests are fixed bytes with fixed digests, so the check is the same on every machine.

What a pass shows, and what it does not:

* It shows that the server constrains the model to a schema's types, enums and required fields.
  It does not show that every keyword is honoured (``additionalProperties`` or a range, say),
  which is one reason the engine checks ranges, sums, scope and unknown members itself.
* It is a check of an honest server, not a defence. A process that holds the port can tell the
  two fixed requests apart, answer them well and answer anything afterwards; that is the loopback
  trust assumption of ADR 0044 section 7, and every later answer still passes the engine's checks
  or changes nothing.
* The identity it reports is the model name the server put in its answers, the server's own claim.
  It is not compared with the name the request asked for, since servers report names in their own
  ways (a file name, an alias); the two answers must agree with each other.

The answers are read with :func:`flux_engine_agentic.chat.read_completion` and
:func:`flux_engine_agentic.chat.parse_answer` and checked against the schema by the engine's own
validator. A refusal is ``FLX-4117``, and names the case and what came back without quoting it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from flux_engine.api.agentic import FLX_4117, schema_error_messages
from flux_engine.core.errors import FluxError
from flux_engine_agentic.chat import (
    CompletionError,
    build_chat_request,
    parse_answer,
    read_completion,
)
from flux_engine_agentic.client import Answer, ModelClient, NonAnswer
from flux_engine_agentic.endpoint import Endpoint

__all__ = ["CASES", "PROBE_DEADLINE", "ConformanceReport", "check_conformance"]

#: The deadline of each of the two requests, in seconds. The first may wait for a server to load
#: its model, which takes seconds for a 1B model and longer for a larger one.
PROBE_DEADLINE = 120.0

_SYSTEM = "You are a helpful assistant that answers in plain English prose."

_PROBE_TOKENS = 64

_ENUM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"word": {"type": "string", "enum": ["quillon"]}},
    "required": ["word"],
    "additionalProperties": False,
}

_INTEGER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": ["alpha", "beta", "gamma"]},
        "count": {"type": "integer", "enum": [3, 5, 8]},
    },
    "required": ["kind", "count"],
    "additionalProperties": False,
}

#: The cases, in the order they run: (name, schema's name, schema, the user's message).
CASES: tuple[tuple[str, str, Mapping[str, Any], str], ...] = (
    ("enum", "probe_enum", _ENUM_SCHEMA, "Describe today's weather in one sentence."),
    (
        "integerAndRequired",
        "probe_integer",
        _INTEGER_SCHEMA,
        "Reply with the single word banana.",
    ),
)


@dataclass(frozen=True)
class ConformanceReport:
    """A server that passed: where, the model identity it reported, and the cases it passed."""

    endpoint: Endpoint
    model: str
    cases: tuple[str, ...]


def _refused(endpoint: Endpoint, case: str, why: str) -> FluxError:
    return FluxError(
        FLX_4117,
        f"{endpoint.authority} did not hold the model to the schema in the {case} check: {why}. "
        "A server is used only after it passes, so a clone that needs this model cannot start; "
        "use a server and a model that honour response_format with a JSON Schema",
    )


def _unparsed(content: str) -> str:
    """What a message that is not one JSON document was, said without quoting it."""
    text = content.strip()
    if not text:
        return "the answer is empty"
    if text.startswith("```"):
        return (
            "the answer is wrapped in a code fence, so the server let the model ignore the schema"
        )
    if text[0] in "{[":
        return "the answer starts as JSON but is not one whole JSON document"
    return "the answer is prose, so the server let the model ignore the schema"


def check_conformance(
    client: ModelClient, model: str, *, deadline: float = PROBE_DEADLINE
) -> ConformanceReport:
    """Run both cases against *client* for *model*, or raise ``FLX-4117`` for the first that fails.

    Makes two calls, one after the other, each held to *deadline* seconds. Nothing the server
    said is kept beyond the model name it reported, which the report carries.
    """
    reported: list[str] = []
    passed: list[str] = []
    for case, schema_name, schema, user in CASES:
        request = build_chat_request(
            model=model,
            system=_SYSTEM,
            user=user,
            schema_name=schema_name,
            schema=schema,
            max_tokens=_PROBE_TOKENS,
            seed=0,
        )
        result = client.call(request, prompt_digest=request.digest, deadline=deadline)
        if isinstance(result, NonAnswer):
            raise _refused(client.endpoint, case, f"no answer, {result.kind} ({result.reason})")
        assert isinstance(result, Answer)
        try:
            completion = read_completion(result.raw)
        except CompletionError as unreadable:
            raise _refused(
                client.endpoint, case, f"the reply is not a chat completion ({unreadable.reason})"
            ) from None
        try:
            document = parse_answer(completion.content)
        except CompletionError:
            raise _refused(client.endpoint, case, _unparsed(completion.content)) from None
        if schema_error_messages(document, schema):
            raise _refused(client.endpoint, case, "the answer is JSON that breaks the schema")
        reported.append(completion.model)
        passed.append(case)
    if len(set(reported)) != 1:
        raise _refused(client.endpoint, "model identity", "the two answers name different models")
    return ConformanceReport(client.endpoint, reported[0], tuple(passed))
