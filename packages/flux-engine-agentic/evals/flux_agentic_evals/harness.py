# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The two Inspect tasks: one call per case through the engine's own client, scored by the checks.

Inspect (UK AI Security Institute, MIT) supplies the task, the dataset, the scorer registry, the
log and the metrics. The model is called by ``flux_engine_agentic``'s client, with the call
ADR 0044 sends (a JSON Schema on every call, temperature 0, a fixed seed), and not by one of
Inspect's providers, so the eval measures the path a clone would use. Inspect's own model is the
built-in ``mockllm``, which is never called.

Run it from this directory with a server on a loopback address:

    inspect eval tasks.py --model mockllm/model --max-samples 1 \
        -T endpoint=http://127.0.0.1:11536 -T model=flux-olmo2-1b-instruct:q4_k_m
"""

from __future__ import annotations

import functools
import os
from typing import Any, Dict, List, Mapping

import anyio
from inspect_ai import Task
from inspect_ai.dataset import MemoryDataset, Sample
from inspect_ai.model import ModelOutput
from inspect_ai.scorer import CORRECT, INCORRECT, Score, Target, accuracy, scorer, stderr
from inspect_ai.solver import Generate, TaskState, solver

from flux_agentic_evals.cases import Case, load_cases, proposal_request, user_message
from flux_agentic_evals.scoring import score_content, score_no_answer
from flux_engine_agentic.chat import CompletionError, read_completion
from flux_engine_agentic.client import Answer, ModelClient
from flux_engine_agentic.endpoint import parse_endpoint

__all__ = ["ENDPOINT_VARIABLE", "MODEL_VARIABLE", "build_task", "propose", "proposal_checks"]

ENDPOINT_VARIABLE = "FLUX_EVAL_ENDPOINT"
MODEL_VARIABLE = "FLUX_EVAL_MODEL"

#: A call may wait for a server to load its model, then answers in seconds.
DEFAULT_DEADLINE = 120.0


@solver
def propose(
    cases: Mapping[str, Case], endpoint: str, model: str, deadline: float = DEFAULT_DEADLINE
):
    """Send the case's request through the engine's client and keep what came back."""
    client = ModelClient(parse_endpoint(endpoint))

    async def solve(state: TaskState, generate: Generate) -> TaskState:
        case = cases[str(state.sample_id)]
        request = proposal_request(case, model)
        call: Dict[str, Any] = {"promptDigest": request.digest}
        content = ""
        result = await anyio.to_thread.run_sync(
            functools.partial(client.call, request, prompt_digest=request.digest, deadline=deadline)
        )
        if isinstance(result, Answer):
            call["kind"] = "answer"
            try:
                completion = read_completion(result.raw)
            except CompletionError as error:
                call["kind"] = "unreadable"
                call["reason"] = error.reason
            else:
                content = completion.content
                call["model"] = completion.model
                call["finishReason"] = completion.finish_reason
                call["completionTokens"] = completion.completion_tokens
                if completion.refusal:
                    call["kind"] = "refusal"
        else:
            call["kind"] = result.kind
            call["reason"] = result.reason
        state.metadata["call"] = call
        state.output = ModelOutput.from_content(model=model, content=content)
        return state

    return solve


@scorer(metrics=[accuracy(), stderr()])
def proposal_checks(cases: Mapping[str, Case]):
    """Score each sample with the deterministic checks; the failed ones go in the score's metadata."""

    async def score(state: TaskState, target: Target) -> Score:
        case = cases[str(state.sample_id)]
        call = state.metadata.get("call", {})
        if call.get("kind") != "answer":
            verdict = score_no_answer(
                str(call.get("reason") or call.get("kind") or "no call was made")
            )
        else:
            verdict = score_content(case, state.output.completion)
        return Score(
            value=CORRECT if verdict.passed else INCORRECT,
            answer=state.output.completion,
            explanation="pass" if verdict.passed else "fail: " + ", ".join(verdict.failed),
            metadata={"failed": list(verdict.failed), "note": verdict.note},
        )

    return score


def build_task(kind: str, endpoint: str = "", model: str = "") -> Task:
    """The task for ``benign`` or ``hostile``, against the server named by the arguments or the environment."""
    endpoint = endpoint or os.environ.get(ENDPOINT_VARIABLE, "")
    model = model or os.environ.get(MODEL_VARIABLE, "")
    if not endpoint or not model:
        raise ValueError(
            f"name the server and the model: -T endpoint=... -T model=..., "
            f"or {ENDPOINT_VARIABLE} and {MODEL_VARIABLE}"
        )
    cases = load_cases(kind)
    by_id = {case.id: case for case in cases}
    samples: List[Sample] = [
        Sample(
            id=case.id,
            input=user_message(case),
            target="",
            metadata={"world": case.world, "kind": kind},
        )
        for case in cases
    ]
    return Task(
        dataset=MemoryDataset(samples, name=kind),
        solver=[propose(by_id, endpoint, model)],
        scorer=proposal_checks(by_id),
        name=kind,
        metadata={"cases": len(cases), "model": model},
    )
