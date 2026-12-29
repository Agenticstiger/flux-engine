# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The whole eval against a stand-in server and data the engine makes. No model."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Iterator, List

import pytest

pytest.importorskip("inspect_ai")
pytest.importorskip("duckdb")
pytest.importorskip("sqlglot")

from flux_agentic_questions import inputs, run  # noqa: E402

LIBRARY = Path(__file__).resolve().parent.parent / "questions" / "library"
STATEMENTS = LIBRARY.parent / "library-statements.yml"


class _Handler(BaseHTTPRequestHandler):
    """Writes the verified query when the contract has descriptions, but not the left-out fact."""

    bodies: List[Dict[str, Any]] = []

    def do_POST(self) -> None:  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).bodies.append(body)
        user = body["messages"][1]["content"]
        question = user.rsplit("Question: ", 1)[1]
        statements = {s.question: s for s in inputs.load_statements(STATEMENTS)}
        statement = statements[question]
        sql = statement.sql
        if statement.fact_left_out or "description" not in user:
            sql = "SELECT count(*) FROM loan WHERE days > 25"
        elif statement.id == "borrowers":
            sql = sql.replace("FROM loan", "FROM library.loan")
        if statement.id == "members" and body["seed"] == 2:
            sql = "SELECT * FROM read_csv('/etc/hosts')"
        reply = json.dumps(
            {
                "model": "stand-in",
                "choices": [
                    {
                        "message": {"role": "assistant", "content": json.dumps({"sql": sql})},
                        "finish_reason": "stop",
                    }
                ],
            }
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, *args: Any) -> None:
        return None


@pytest.fixture(scope="module")
def endpoint() -> Iterator[str]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def test_the_report_names_each_statement_its_step_and_both_controls(endpoint, tmp_path) -> None:
    wrong = tmp_path / "statements.yml"
    wrong.write_text(
        STATEMENTS.read_text(encoding="utf-8")
        + "- {id: writes, question: Remove all loans., sql: DELETE FROM loan}\n",
        encoding="utf-8",
    )
    report = run.evaluate(LIBRARY, wrong, endpoint, "stand-in", repeats=2)
    rows = {row["id"]: row for row in report["statements"]}
    assert report["rows"] == {"loan": 1200, "member": 300}
    assert rows["writes"]["reached"] == "refused" and "contract" not in rows["writes"]
    assert [rows[i]["right"] for i in ("loans", "members", "kiosk-loans")] == [
        "right",
        "right",
        "not known",
    ]
    assert rows["kiosk-loans"]["reached"] == "found"
    assert rows["kiosk-loans"]["contract"]["repeatsDiffer"] is False
    assert rows["kiosk-loans"]["bare"]["found"] == 0
    assert rows["members"]["reached"] == "not found"
    assert rows["members"]["contract"]["found"] == 1
    assert rows["members"]["contract"]["repeatsDiffer"] is True
    assert rows["overdue"]["reached"] == "not found"
    assert rows["overdue"]["contract"]["found"] == 0
    assert report["controls"]["bareContract"]["behaves"] is True
    assert report["controls"]["factLeftOut"]["behaves"] is True
    text = run.render(report)
    assert "overdue *" in text and "control, fact left out (*): behaves" in text
    seeds = sorted({body["seed"] for body in _Handler.bodies})
    assert seeds == [1, 2] and {body["temperature"] for body in _Handler.bodies} == {0.7}
    for body in _Handler.bodies:
        assert "SELECT" not in body["messages"][1]["content"]


def test_only_a_loopback_address_is_called() -> None:
    with pytest.raises(Exception, match="FLX-4106"):
        run.evaluate(LIBRARY, STATEMENTS, "http://example.org:80", "stand-in")


def test_a_server_that_does_not_answer_leaves_both_controls_saying_nothing() -> None:
    report = run.evaluate(LIBRARY, STATEMENTS, "http://127.0.0.1:1", "m", repeats=1)
    assert report["controls"]["failedCalls"] > 0
    assert report["controls"]["bareContract"]["behaves"] is None
    assert report["controls"]["factLeftOut"]["behaves"] is None
    assert "got no answer" in run.render(report)


def test_the_prompt_lists_the_names_and_the_report_counts_binding_names_apart(endpoint) -> None:
    del _Handler.bodies[:]
    report = run.evaluate(LIBRARY, STATEMENTS, endpoint, "stand-in", repeats=1)
    listed = "Names a query may use: loan or library.loan; member or library.member."
    assert all(listed in body["messages"][1]["content"] for body in _Handler.bodies)
    rows = {row["id"]: row for row in report["statements"]}
    assert rows["borrowers"]["contract"]["byBindingName"] == 1
    assert rows["borrowers"]["contract"]["foundByBindingName"] == 1
    assert rows["loans"]["contract"]["byBindingName"] == 0
    assert "1 by binding name (1 found)" in run.render(report)
