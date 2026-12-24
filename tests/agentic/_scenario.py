# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The scenario and archetype skills over the small fleet clone, and a model that answers by its schema.

Imported by the tests of this folder and by the child process of the crash trials. The fleet has
two open parameters: the rate of the exponential dwell by model (a multiplier) and the model's
transitions (a row), so the scenario skill's calls have slots for both and the archetype skill's for
the row alone.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Dict, List, Optional

from flux_engine_agentic.client import Answer, NonAnswer
from flux_engine_agentic.driver import SkillDriver
from flux_engine_agentic.outcomes import OutcomeStore
from flux_engine_agentic.runner import Runner
from flux_engine_agentic.skills import archetype_skill, scenario_skill
from tests.agentic._skills import MODEL, PIN
from tests.clone._recorded import HISTORY, tracked_model  # noqa: F401  (re-exported for the tests)

DWELL = f"{HISTORY}.dwell.rate"
ROW = f"{HISTORY}.transitions.model"
OPEN: Dict[str, Dict[str, Any]] = {
    DWELL: {"times": ["0.5", "3"], "klPerWindow": "2", "by": ["model"]},
    ROW: {"klPerDecision": "0.2", "klPerWindow": "1", "by": ["model"]},
}

#: The first call is at tick 1 and each later one every three ticks: 1, 4, 7, 10.
EVERY = 3
BUDGET = 400

Pick = Callable[[str, Dict[str, Any], int, int], Any]


def push(name: str, node: Dict[str, Any], index: int, cadence: int) -> Any:
    """A bold answer: a multiplier at the top of its range, a row that all but names its first state."""
    if node["type"] == "integer":
        return node["maximum"]
    names = sorted(node["properties"])
    return {state: (1000 if place == 0 else 1) for place, state in enumerate(names)}


def gentle(name: str, node: Dict[str, Any], index: int, cadence: int) -> Any:
    """A small answer: a multiplier a tenth above the rate, a row weighting the first state a little."""
    if node["type"] == "integer":
        return max(node["minimum"], min(node["maximum"], 1100))
    names = sorted(node["properties"])
    return {state: (300 if place == 0 else 250) for place, state in enumerate(names)}


def keep(name: str, node: Dict[str, Any], index: int, cadence: int) -> Any:
    """The answer that changes nothing: the rate as it is, the same weight on every state."""
    if node["type"] == "integer":
        return 1000
    return {state: 500 for state in sorted(node["properties"])}


def drift(name: str, node: Dict[str, Any], index: int, cadence: int) -> Any:
    """An answer that moves each cadence: a rate a tenth higher than the last, a row leaning a little more."""
    if node["type"] == "integer":
        return max(node["minimum"], min(node["maximum"], 1000 + 50 * (cadence + 1) + 10 * index))
    names = sorted(node["properties"])
    return {state: (250 + 40 * cadence if place == 0 else 250) for place, state in enumerate(names)}


def stumble(name: str, node: Dict[str, Any], index: int, cadence: int) -> Any:
    """Two cadences that end in refusals, then an answer the kernel takes.

    Every rate at the top of its range: the first group's fits ``klPerWindow`` and the other two are
    refused, so the first cadence ends in refusals and every proposal of the second is refused. The
    rows keep the bundle's. From the third cadence on it drifts.
    """
    if cadence > 1:
        return drift(name, node, index, cadence)
    return node["maximum"] if node["type"] == "integer" else keep(name, node, index, cadence)


def decimals(name: str, node: Dict[str, Any], index: int, cadence: int) -> Any:
    """Whole numbers written as decimals (``1100.0``), which JSON Schema counts as integers."""
    given = gentle(name, node, index, cadence)
    if isinstance(given, dict):
        return {state: float(weight) for state, weight in given.items()}
    return float(given)


class Scripted:
    """A model that answers each request from its own schema, the same way every time.

    ``pick(slot, node, index, cadence)`` gives one slot's value, where *index* counts the slots of the call. The
    answer depends on the chat request alone, so two clones asked the same questions get the same
    answers, which is what a comparison of a resumed clone with an uninterrupted one needs.
    """

    def __init__(self, pick: Pick = gentle, *, extra: Optional[Dict[str, Any]] = None) -> None:
        self.asked: List[Dict[str, Any]] = []
        self.pick = pick
        self.extra = extra

    def call(self, request: Any, *, prompt_digest: str, deadline: float) -> Any:
        body = json.loads(request.body)
        self.asked.append(body)
        schema = body["response_format"]["json_schema"]["schema"]
        cadence = json.loads(body["messages"][1]["content"])["cadence"]
        answer = {
            name: self.pick(name, node, index, cadence)
            for index, (name, node) in enumerate(sorted(schema["properties"].items()))
        }
        if self.extra is not None:
            answer.update(self.extra)
        reply = {
            "model": MODEL,
            "choices": [
                {
                    "message": {"role": "assistant", "content": json.dumps(answer)},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 100, "completion_tokens": 30},
        }
        return Answer(json.dumps(reply).encode("utf-8"))


class Down:
    """A model server that is not there: every call times out."""

    def call(self, request: Any, *, prompt_digest: str, deadline: float) -> Any:
        return NonAnswer("timeout", "deadline")


def open_simulation(document: Dict[str, Any]) -> None:
    """The edit that opens the fleet's two parameters: pass as ``build(..., simulation=...)``."""
    from tests.clone._recorded import EVENTS

    document["fluxVersion"] = "0.6.1"
    document["spec"]["clone"] = {"streams": [EVENTS], "open": OPEN}


def opened(tmp_path_factory: Any) -> Any:
    """The fleet with its two parameters open, planned and applied: a module's ``recorded`` fixture."""
    from tests.clone._recorded import build

    return build(tmp_path_factory.mktemp("recorded"), simulation=open_simulation, **tracked_model())


def skills_driver(
    client: Optional[Any],
    *,
    store: Optional[OutcomeStore] = None,
    notes: Optional[str] = None,
    scenario: bool = True,
    archetypes: bool = True,
    policy_budget: int = 100_000,
    window_ticks: int = 12,
    every: int = EVERY,
) -> SkillDriver:
    """A driver for the fleet's skills: with a client to record, or with none to replay a store."""
    skills = []
    if scenario:
        skills.append(scenario_skill(every=every, token_budget=BUDGET, notes=notes))
    if archetypes:
        skills.append(archetype_skill(every=every, token_budget=BUDGET, parameters=[ROW]))
    runner = Runner(
        policy={"allowedModels": [PIN], "tokenBudget": policy_budget},
        use_case="clone",
        purpose="propose entries",
        client=client,
    )
    return SkillDriver(
        runner=runner,
        skills=skills,
        sim_id="s",
        model_pin=PIN,
        model=MODEL,
        window_ticks=window_ticks,
        store=store,
    )
