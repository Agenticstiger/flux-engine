# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A stand-in model server on a loopback port, for the probe's tests.

The server records every request it receives (method, path, version and the header names and
values exactly as they arrived), so a test can assert what the probe sent, and it serves one
scripted behaviour per route. It lives here, in the tests, because the package itself must
not import ``http.server`` (``test_no_network_but_loopback.py`` reads every module of the
package and refuses it).
"""

from __future__ import annotations

import json
import socket
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Dict, List, Optional, Tuple

LLAMA_CPP_LIST = {
    "object": "list",
    "data": [
        {
            "id": "olmo-2-1b-instruct-q8_0.gguf",
            "object": "model",
            "created": 1,
            "owned_by": "llamacpp",
            "meta": {
                "vocab_type": 2,
                "n_vocab": 100278,
                "n_ctx_train": 4096,
                "n_embd": 2048,
                "n_params": 1485000000,
                "size": 1580000000,
            },
        }
    ],
}

OLLAMA_LIST = {
    "object": "list",
    "data": [{"id": "olmo2", "object": "model", "created": 1, "owned_by": "library"}],
}


@dataclass
class Received:
    """One request as the server saw it."""

    method: str
    path: str
    version: str
    headers: List[Tuple[str, str]]
    body: bytes = b""


@dataclass
class Script:
    """What a route does: a fixed reply, or a function that writes one."""

    status: int = 200
    headers: Dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    handler: Optional[Callable[[BaseHTTPRequestHandler], None]] = None


class Stub:
    """A running loopback server, its requests and its script."""

    def __init__(self, script: Script, host: str = "127.0.0.1") -> None:
        self.script = script
        self.requests: List[Received] = []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - the name http.server looks for
                self._serve(b"")

            def do_POST(self) -> None:  # noqa: N802 - the name http.server looks for
                length = int(self.headers.get("Content-Length", "0") or "0")
                self._serve(self.rfile.read(length))

            def _serve(self, body: bytes) -> None:
                stub.requests.append(
                    Received(
                        self.command,
                        self.path,
                        self.request_version,
                        list(self.headers.items()),
                        body,
                    )
                )
                self.body = body  # for a scripted handler that answers from the request
                scripted = stub.script
                if scripted.handler is not None:
                    scripted.handler(self)
                    return
                self.send_response(scripted.status)
                for name, value in scripted.headers.items():
                    self.send_header(name, value)
                if "Content-Length" not in scripted.headers:
                    self.send_header("Content-Length", str(len(scripted.body)))
                self.end_headers()
                self.wfile.write(scripted.body)

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                pass

        class Server(ThreadingHTTPServer):
            daemon_threads = True
            address_family = socket.AF_INET6 if ":" in host else socket.AF_INET

            def handle_error(self, request: object, client_address: object) -> None:
                # The probe closes early on purpose in some tests; that is not a failure here.
                pass

        self.server = Server((host, 0), Handler)
        self.port: int = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def json_script(document: object, status: int = 200) -> Script:
    """A reply of *document* as JSON."""
    return Script(
        status=status,
        headers={"Content-Type": "application/json"},
        body=json.dumps(document).encode("utf-8"),
    )


def sleep_past(seconds: float) -> Callable[[BaseHTTPRequestHandler], None]:
    """A handler that waits *seconds* and then answers, for a deadline test."""

    def handle(request: BaseHTTPRequestHandler) -> None:
        time.sleep(seconds)
        try:
            body = b'{"object":"list","data":[]}'
            request.send_response(200)
            request.send_header("Content-Length", str(len(body)))
            request.end_headers()
            request.wfile.write(body)
        except OSError:
            pass

    return handle


def drip(seconds: float, interval: float) -> Callable[[BaseHTTPRequestHandler], None]:
    """A handler that sends its status line one byte at a time for *seconds*, then stops."""

    def handle(request: BaseHTTPRequestHandler) -> None:
        end = time.monotonic() + seconds
        try:
            for byte in b"HTTP/1.1 200 OK\r\nX-Padding: " + b"a" * 10_000:
                if time.monotonic() > end:
                    return
                request.connection.sendall(bytes([byte]))
                time.sleep(interval)
        except OSError:
            pass

    return handle
