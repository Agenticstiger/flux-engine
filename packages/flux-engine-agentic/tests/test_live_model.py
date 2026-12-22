# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The client against a real model server on this machine. Skipped unless one is named.

Set ``FLUX_LIVE_MODEL_ENDPOINT`` (``http://127.0.0.1:PORT``) and ``FLUX_LIVE_MODEL`` (the name the
server knows the model by) to run it. It sends a handful of small constrained calls and downloads
nothing; the server and the model are the person's own. Nothing in the continuous integration run
sets the variables, so there it is skipped.
"""

from __future__ import annotations

import os
import threading
from typing import Any, Dict, List

import pytest

from flux_engine.api.agentic import schema_error_messages
from flux_engine_agentic.chat import build_chat_request, parse_answer, read_completion
from flux_engine_agentic.client import Answer, ModelClient, NonAnswer
from flux_engine_agentic.conformance import CASES, check_conformance
from flux_engine_agentic.endpoint import parse_endpoint

ENDPOINT = os.environ.get("FLUX_LIVE_MODEL_ENDPOINT", "")
MODEL = os.environ.get("FLUX_LIVE_MODEL", "")

pytestmark = pytest.mark.skipif(
    not ENDPOINT or not MODEL, reason="FLUX_LIVE_MODEL_ENDPOINT and FLUX_LIVE_MODEL are not set"
)


def _client() -> ModelClient:
    return ModelClient(parse_endpoint(ENDPOINT))


def test_the_server_passes_the_conformance_check_and_reports_a_model() -> None:
    report = check_conformance(_client(), MODEL)
    assert report.cases == tuple(case[0] for case in CASES)
    assert report.model


def test_a_burst_of_four_constrained_calls_each_gives_a_document_that_matches_its_schema() -> None:
    _case, name, schema, user = CASES[1]
    request = build_chat_request(
        model=MODEL,
        system="You answer in plain English prose.",
        user=user,
        schema_name=name,
        schema=schema,
        max_tokens=64,
        seed=0,
    )
    results: List[Any] = []
    lock = threading.Lock()

    def one() -> None:
        outcome = _client().call(request, prompt_digest=request.digest, deadline=120.0)
        with lock:
            results.append(outcome)

    threads = [threading.Thread(target=one) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(results) == 4
    documents: List[Dict[str, Any]] = []
    for outcome in results:
        assert isinstance(outcome, Answer)
        completion = read_completion(outcome.raw)
        document = parse_answer(completion.content)
        assert schema_error_messages(document, schema) == []
        documents.append(document)
    assert all(document == documents[0] for document in documents)  # temperature 0, one seed


def test_a_deadline_the_model_cannot_meet_is_a_recorded_timeout_and_changes_nothing() -> None:
    _case, name, schema, user = CASES[0]
    request = build_chat_request(
        model=MODEL,
        system="You answer in plain English prose.",
        user=user,
        schema_name=name,
        schema=schema,
        max_tokens=64,
        seed=0,
    )
    outcome = _client().call(request, prompt_digest=request.digest, deadline=0.001)
    assert outcome == NonAnswer("timeout", "deadline")
