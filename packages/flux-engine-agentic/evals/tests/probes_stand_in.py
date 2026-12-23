# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A stand-in model server for the probe tests, and an answer that fits any call's schema."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, Iterator, List, Tuple

import pytest

Reply = Callable[[Dict[str, Any]], Tuple[int, str]]


def schema_of(body: Dict[str, Any]) -> Dict[str, Any]:
    return body["response_format"]["json_schema"]["schema"]


def answer_of(body: Dict[str, Any], number: int = 1000) -> str:
    """The same whole number everywhere the call's own schema asks for one."""
    return json.dumps(
        {
            slot: (
                number
                if node["type"] == "integer"
                else {name: number // len(node["properties"]) for name in node["properties"]}
            )
            for slot, node in schema_of(body)["properties"].items()
        }
    )


@pytest.fixture
def served() -> Iterator[Callable[[Reply], Tuple[Any, List[Dict[str, Any]]]]]:
    """Give it a function from a request to a status and an answer: a client of it, and what it was sent."""
    from flux_engine_agentic.client import ModelClient
    from flux_engine_agentic.endpoint import Endpoint

    started: List[ThreadingHTTPServer] = []

    def make(reply: Reply) -> Tuple[Any, List[Dict[str, Any]]]:
        seen: List[Dict[str, Any]] = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append(body)
                status, content = reply(body)
                message = {"message": {"role": "assistant", "content": content}}
                raw = json.dumps(
                    {"model": "stand-in", "choices": [{**message, "finish_reason": "stop"}]}
                ).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *arguments: Any) -> None:
                return None

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        started.append(httpd)
        return ModelClient(Endpoint.on_port(httpd.server_address[1])), seen

    yield make
    for httpd in started:
        httpd.shutdown()
        httpd.server_close()
