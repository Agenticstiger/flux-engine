# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The tests' own skill, a fake model client, and the driver over them, for model-assisted clones.

Imported by the tests of this folder and by the child process of the crash trials.
"""

from __future__ import annotations

import json
import os
import time
from typing import Any, List, Optional, Sequence

from flux_engine_agentic.client import Answer, NonAnswer
from flux_engine_agentic.driver import Draft, SkillDriver, SkillSpec
from flux_engine_agentic.outcomes import OutcomeStore
from flux_engine_agentic.runner import Call, Judgement, Runner

PIN = "local/test-model@sha256:" + "ab" * 32
MODEL = "test-model-1b"
SCHEMA = {
    "type": "object",
    "properties": {"pick": {"type": "string", "enum": ["a", "b", "c"]}},
    "required": ["pick"],
    "additionalProperties": False,
}


class FakeClient:
    """Answers each request with a schema-shaped document, and counts what it was asked.

    The answer depends on the chat request's bytes, or, with *vary*, on nothing the clone could repeat:
    a server that never answers the same way twice.
    """

    def __init__(self, *, answers: bool = True, vary: bool = False) -> None:
        self.asked: List[bytes] = []
        self.answers = answers
        self.vary = vary

    def call(self, request: Any, *, prompt_digest: str, deadline: float) -> Any:
        self.asked.append(request.body)
        if not self.answers:
            return NonAnswer("timeout", "deadline")
        if self.vary:
            pick = "abc"[(time.time_ns() + os.getpid() + len(self.asked)) % 3]
        else:
            pick = "abc"[request.body[-3] % 3]
        content = json.dumps({"pick": pick})
        reply = {
            "model": MODEL,
            "choices": [
                {"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 3},
        }
        return Answer(json.dumps(reply).encode("utf-8"))


class NoClient:
    """A client that fails the test when it is asked anything."""

    def call(self, *args: Any, **kwargs: Any) -> Any:  # pragma: no cover - the failure path
        raise AssertionError("a model was asked")


def drafts(cadence: int, tick: int, kernel: Any) -> Sequence[Draft]:
    return [
        Draft(
            ordinal=subject,
            subject=subject,
            system="You propose.",
            user=f"cadence {cadence} subject {subject}",
            schema_name="pick",
            schema=SCHEMA,
        )
        for subject in (0, 1)
    ]


def judge(call: Call, answer: Any, kernel: Any) -> Judgement:
    return Judgement("accepted", json.dumps(answer, sort_keys=True).encode("utf-8"))


def driver(
    client: Optional[Any],
    *,
    store: Optional[OutcomeStore] = None,
    policy_budget: int = 10_000,
    window_ticks: int = 6,
) -> SkillDriver:
    runner = Runner(
        policy={"allowedModels": [PIN], "tokenBudget": policy_budget},
        use_case="clone",
        purpose="propose entries",
        client=client,
    )
    spec = SkillSpec("scenario", every=3, subjects=2, token_budget=100, drafts=drafts, judge=judge)
    return SkillDriver(
        runner=runner,
        skills=[spec],
        sim_id="s",
        model_pin=PIN,
        model=MODEL,
        window_ticks=window_ticks,
        store=store,
    )
