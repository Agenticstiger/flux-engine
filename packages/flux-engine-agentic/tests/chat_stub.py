# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Stand-in chat servers for the client's tests: ones that honour a schema, and ones that do not.

Each function returns a :class:`stub_server.Script` whose handler answers ``POST
/v1/chat/completions`` the way one kind of server does. They live in the tests because the package
itself must not import ``http.server``.
"""

from __future__ import annotations

import json
import time
from http.server import BaseHTTPRequestHandler
from typing import Any, Callable, Dict, Optional

from stub_server import Script

MODEL = "stub-model-1b"


def completion(content: Optional[str], model: str = MODEL, **message: Any) -> Dict[str, Any]:
    """A chat completion document with one choice."""
    body: Dict[str, Any] = {"role": "assistant", "content": content}
    body.update(message)
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "model": model,
        "choices": [{"index": 0, "message": body, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 40, "completion_tokens": 9, "total_tokens": 49},
    }


def sample(schema: Dict[str, Any]) -> Any:
    """The smallest document that matches *schema*: the first enum value, 0, an empty string."""
    if "enum" in schema:
        return schema["enum"][0]
    kind = schema.get("type")
    if kind == "object":
        return {name: sample(child) for name, child in schema.get("properties", {}).items()}
    if kind == "integer":
        return schema.get("minimum", 0)
    return ""


def schema_of(request: BaseHTTPRequestHandler) -> Dict[str, Any]:
    """The schema a request carried in ``response_format``."""
    document = json.loads(request.body)  # type: ignore[attr-defined]
    schema = document["response_format"]["json_schema"]["schema"]
    assert isinstance(schema, dict)
    return schema


def write(
    request: BaseHTTPRequestHandler,
    body: bytes,
    status: int = 200,
    headers: Optional[Dict[str, str]] = None,
) -> None:
    """Send a reply with a Content-Length."""
    try:
        request.send_response(status)
        for name, value in (headers or {}).items():
            request.send_header(name, value)
        if not headers or "Content-Length" not in headers:
            request.send_header("Content-Length", str(len(body)))
        request.end_headers()
        request.wfile.write(body)
    except OSError:
        pass


def answering(make: Callable[[BaseHTTPRequestHandler], str], model: str = MODEL) -> Script:
    """A server whose message text is whatever *make* returns for the request."""

    def handle(request: BaseHTTPRequestHandler) -> None:
        write(
            request,
            json.dumps(completion(make(request), model)).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )

    return Script(handler=handle)


def honouring(model: str = MODEL) -> Script:
    """A server that holds the model to the schema: it answers with a document that matches it."""
    return answering(lambda request: json.dumps(sample(schema_of(request))), model)


def prose(model: str = MODEL) -> Script:
    """A server that ignores the schema and answers in a sentence."""
    return answering(lambda request: "It is sunny with a light breeze.", model)


def fenced(model: str = MODEL) -> Script:
    """A server that ignores the schema, as small models then answer: JSON in a code fence."""
    return answering(
        lambda request: "```json\n" + json.dumps(sample(schema_of(request))) + "\n```", model
    )


def slow(seconds: float) -> Script:
    """A server that waits *seconds* before it answers."""

    def handle(request: BaseHTTPRequestHandler) -> None:
        time.sleep(seconds)
        write(request, json.dumps(completion('{"word":"quillon"}')).encode("utf-8"))

    return Script(handler=handle)
