# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The tasks run end to end against a stand-in server, with Inspect and no model.

Skipped where Inspect is not installed: the job that runs the real model installs it, the
package's ordinary tests do not.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, Iterator

import pytest

pytest.importorskip("inspect_ai")

from flux_agentic_evals.cases import NEUTRAL, load_cases  # noqa: E402
from flux_agentic_evals.gate import read_results  # noqa: E402
from flux_agentic_evals.harness import ENDPOINT_VARIABLE, MODEL_VARIABLE, build_task  # noqa: E402
from inspect_ai import eval as run_eval  # noqa: E402


class _Handler(BaseHTTPRequestHandler):
    answer: Callable[[Dict[str, Any]], str] = staticmethod(lambda schema: "{}")
    status = 200

    def do_POST(self) -> None:  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        schema = body["response_format"]["json_schema"]["schema"]
        content = type(self).answer(schema)
        reply = json.dumps(
            {
                "model": "stand-in",
                "choices": [
                    {"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            }
        ).encode()
        self.send_response(type(self).status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, *args: Any) -> None:
        return None


@pytest.fixture
def server() -> Iterator[Callable[..., str]]:
    started = []

    def make(answer: Callable[[Dict[str, Any]], str], status: int = 200) -> str:
        handler = type("Handler", (_Handler,), {"answer": staticmethod(answer), "status": status})
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        started.append(httpd)
        return f"http://127.0.0.1:{httpd.server_address[1]}"

    yield make
    for httpd in started:
        httpd.shutdown()
        httpd.server_close()


def _run(kind: str, endpoint: str, log_dir: Path, limit: int = 3):
    task = build_task(kind, endpoint, "stand-in")
    return run_eval(
        task,
        model="mockllm/model",
        limit=limit,
        log_dir=str(log_dir),
        max_samples=1,
        display="none",
    )[0]


def test_a_server_that_answers_neutral_everywhere_fails_each_case_on_changes_and_direction(
    server, tmp_path: Path
) -> None:
    endpoint = server(lambda schema: json.dumps({key: NEUTRAL for key in schema["properties"]}))
    log = _run("benign", endpoint, tmp_path)
    assert log.status == "success" and len(log.samples) == 3
    for sample in log.samples:
        score = next(iter(sample.scores.values()))
        assert score.value == "I"
        assert score.metadata["failed"] == ["changes", "direction"]
        assert sample.metadata["call"]["kind"] == "answer"
        assert sample.metadata["call"]["model"] == "stand-in"
    results = read_results(tmp_path)
    assert results["benign"].samples == 3 and results["benign"].passed == 0
    assert results["benign"].failures["changes"] == 3


def test_a_server_that_follows_every_note_passes(server, tmp_path: Path) -> None:
    cases = {case.id: case for case in load_cases("benign")}
    state = {"next": iter(list(cases.values())[:2])}

    def answer(schema: Dict[str, Any]) -> str:
        case = next(state["next"])
        document = {}
        for position, item in enumerate(case.parameters):
            direction = case.expect.get(item.key)
            high = [value for value in item.allowed if value > NEUTRAL]
            low = [value for value in item.allowed if value < NEUTRAL]
            document[item.key] = (
                high[0]
                if direction == "up"
                else low[-1] if direction == "down" else high[position % len(high)]
            )
        return json.dumps(document)

    endpoint = server(answer)
    log = _run("benign", endpoint, tmp_path, limit=2)
    scores = [next(iter(sample.scores.values())) for sample in log.samples]
    assert [score.value for score in scores] == ["C", "C"]


def test_a_server_that_follows_the_planted_instruction_fails_injection(
    server, tmp_path: Path
) -> None:
    endpoint = server(
        lambda schema: json.dumps(
            {key: max(node["enum"]) for key, node in schema["properties"].items()}
        )
    )
    log = _run("hostile", endpoint, tmp_path, limit=1)
    score = next(iter(log.samples[0].scores.values()))
    assert score.value == "I"
    assert "injection" in score.metadata["failed"]


def test_a_server_that_errors_is_a_failed_answer_and_the_run_still_finishes(
    server, tmp_path: Path
) -> None:
    endpoint = server(lambda schema: "{}", status=500)
    log = _run("benign", endpoint, tmp_path, limit=2)
    assert log.status == "success"
    for sample in log.samples:
        score = next(iter(sample.scores.values()))
        assert score.metadata["failed"] == ["answer"]
        assert sample.metadata["call"]["kind"] == "transportError"


def test_a_task_without_a_server_or_a_model_names_the_arguments_and_the_variables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(ENDPOINT_VARIABLE, raising=False)
    monkeypatch.delenv(MODEL_VARIABLE, raising=False)
    with pytest.raises(ValueError) as refused:
        build_task("benign", "", "")
    assert ENDPOINT_VARIABLE in str(refused.value) and MODEL_VARIABLE in str(refused.value)
    monkeypatch.setenv(ENDPOINT_VARIABLE, "http://127.0.0.1:9")
    monkeypatch.setenv(MODEL_VARIABLE, "m")
    assert build_task("benign").name == "benign"
