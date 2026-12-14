# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Schema-driven properties of ``spec.clock`` and ``spec.clone``: a block the schema accepts never crashes the validator.

``hypothesis-jsonschema`` generates a ``clock`` and a ``clone`` block from the FLUX schema's own sub-schemas (the
Simulation branch's ``spec.clock`` and ``spec.clone``, with the schema's ``$defs`` attached). The blocks go into the
small bundle's Simulation, pinned to FLUX 0.6.0 for them, and the reference validator's clone check
(``Bundle.check_clone``, RFC-11) reads it. The engine does not read these members itself yet, so the validator is
the code under test. **Pass criterion:** the check reports a message or reports nothing; any exception from it is a
failure, and so is a Simulation that the full schema refuses, which would mean the strategy and not the validator
is wrong.

What is generated, and what was narrowed (every narrowing is a place the property is weaker than the schema):

* ``test_clone_blocks_as_generated`` takes the blocks as the schema allows them. A random string is no emit and no
  skill of the document, so half of the draws put the Simulation's own emit in ``streams`` and in the open keys, and
  half put its own skill in each role: without that the check would never read the emit's columns or do the budget
  sum. Nearly every block is still refused (a window that is not a whole number of ticks, a ``by`` that names no
  column), so this half pins that no block the schema allows makes the check raise, and says nothing about which
  blocks are accepted. The Simulation's fidelity is set to ``agentic`` when a block has an ``agentic`` member,
  since the schema requires it beside one.
* ``test_clone_blocks_built_to_rfc_11`` builds blocks from the Simulation's own emit, columns and skill, so that a
  useful share is accepted: a window and every cadence are whole numbers of ticks, an open key starts with the emit's
  exposeId, a ``times`` range holds 1, a ``by`` names a column the emit's contract declares, and the calls an
  ``agentic`` budget window schedules stay within the policy's tokens (the policy's token budget divided by the
  skill's: four in the small bundle). The check must then say nothing. An ``agentic`` member carries no ``notes``
  here, and a role's ``by`` is a subset of the emit's columns.
* ``test_clone_blocks_that_break_one_rule`` runs once for each of eight rules, so that none goes untested: it breaks
  that rule in a built block and requires the message to name it.
"""

from __future__ import annotations

import json
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import flux_spec.validate as spec_validate
import pytest
from flux_spec import enforce
from hypothesis import given
from hypothesis import strategies as st

from tests.accuracy.harness.deps import require

require("scipy", "hypothesis_jsonschema")

from hypothesis_jsonschema import from_schema  # noqa: E402

from tests.accuracy.harness.record import ResultLog  # noqa: E402
from tests.accuracy.harness.tier import Tier  # noqa: E402
from tests.accuracy.properties import _support as support  # noqa: E402
from tests.accuracy.properties.checks import check_clone_spec  # noqa: E402
from tests.accuracy.properties.counterexamples import saving_counterexample  # noqa: E402

FAMILY = "properties"

FLUX_SCHEMA_PATH = Path(spec_validate.FLUX_SCHEMA_PATH)

#: The ticks a clock may set, in seconds: P1D, PT6H, P1DT12H, PT30M and PT45S.
TICKS = (86400, 21600, 129600, 1800, 45)
#: The tick, and so the length of P7D, when a clone has no clock.
DEFAULT_TICK = 86400
DEFAULT_WINDOW = 7 * 86400
#: The roles an ``agentic`` member may give a model, and the rules a built block may be made to break.
ROLES = ("scenario", "archetype", "text")
RULES = ("stream", "window", "open key", "times", "by", "tick", "skill", "budget")


@lru_cache(maxsize=1)
def simulation_spec() -> Dict[str, Any]:
    """The FLUX schema's ``spec`` properties for ``kind: Simulation``, and the ``$defs`` they point into."""
    schema = json.loads(FLUX_SCHEMA_PATH.read_text(encoding="utf-8"))
    for branch in schema["allOf"]:
        condition = branch.get("if", {}).get("properties", {}).get("kind", {})
        if condition.get("const") == "Simulation":
            return {
                "properties": branch["then"]["properties"]["spec"]["properties"],
                "$defs": schema["$defs"],
            }
    raise AssertionError("the FLUX schema has no Simulation branch")


def member_schema(name: str) -> Dict[str, Any]:
    spec = simulation_spec()
    return {**spec["properties"][name], "$defs": spec["$defs"]}


@lru_cache(maxsize=1)
def facts() -> Tuple[str, Tuple[str, ...], str, int]:
    """The small bundle's emit, the columns of its FLUID expose, its skill, and the calls of it the policy covers.

    The last is the policy's token budget divided by the tokens one call of the skill may spend, which is what the
    validator's budget sum compares against: more calls than that in a budget window are refused, and that many are
    not.
    """
    small = support.small_world()
    simulation = small.cast.simulation
    emit = simulation["spec"]["emits"][0]
    _, contract = small.bundle.fluid_docs[emit["productRef"]]
    expose = next(each for each in contract["exposes"] if each["exposeId"] == emit["exposeId"])
    columns = tuple(sorted(column["name"] for column in expose["contract"]["schema"]))
    skill, policy = simulation["skills"][0], simulation["agentPolicy"]
    cap = enforce.effective_budget(policy, skill)
    room = policy["tokenBudget"] // cap if cap else 0
    if room < len(ROLES):
        raise support.HarnessError(
            f"the small bundle's skill and policy cover {room} calls in a budget window, "
            f"and a built block schedules one for each of its {len(ROLES)} roles at least"
        )
    return emit["exposeId"], columns, skill["name"], room


def iso(seconds: int) -> str:
    """A duration of whole days, hours, minutes and seconds, as a clock's tick is written."""
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    clock = "".join(f"{n}{unit}" for n, unit in ((hours, "H"), (minutes, "M"), (secs, "S")) if n)
    return "P" + (f"{days}D" if days else "") + (f"T{clock}" if clock else "")


def anchored(
    clock: Optional[Dict[str, Any]], clone: Dict[str, Any], own_emit: bool, own_skill: bool
) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
    """A generated block with the Simulation's own emit and skill put in, where the draws say so."""
    emit, _, skill, _ = facts()
    clone = deepcopy(clone)
    if own_emit:
        clone["streams"] = [emit]
        if "open" in clone:
            clone["open"] = {
                f"{emit}.{key.split('.', 1)[1]}": bound for key, bound in clone["open"].items()
            }
    if own_skill:
        for role in ROLES:
            if role in clone.get("agentic", {}):
                clone["agentic"][role]["skill"] = skill
    return clock, clone


raw_blocks = st.builds(
    anchored,
    st.one_of(st.none(), from_schema(member_schema("clock"))),
    from_schema(member_schema("clone"), allow_x00=False, codec="utf-8"),
    st.booleans(),
    st.booleans(),
)

decimals = st.builds(
    lambda whole, fraction: f"{whole}.{fraction}" if fraction else str(whole),
    st.integers(0, 50),
    st.one_of(st.just(""), st.text("0123456789", min_size=1, max_size=3)),
)
below_one = st.integers(0, 9).map(lambda n: f"0.{n}" if n else "0")
above_one = st.integers(1, 9).map(lambda n: f"1.{n}" if n % 2 else str(n))
paths = st.lists(st.text("abcdefghij_", min_size=1, max_size=6), min_size=1, max_size=3).map(
    ".".join
)


@st.composite
def open_bounds(draw: Any, columns: Tuple[str, ...]) -> Dict[str, Any]:
    """One ``open`` parameter's bound: a ``times`` range that holds 1, or caps, and a ``by`` of the emit's columns."""
    bound: Dict[str, Any] = {}
    if draw(st.booleans()):
        bound["times"] = [draw(below_one), draw(above_one)]
        if draw(st.booleans()):
            bound["klPerWindow"] = draw(decimals)
    else:
        if draw(st.booleans()):
            bound["klPerDecision"] = draw(decimals)
        if "klPerDecision" not in bound or draw(st.booleans()):
            bound["klPerWindow"] = draw(decimals)
    by = draw(st.lists(st.sampled_from(columns), unique=True, max_size=3))
    if by:
        bound["by"] = by
    return bound


@st.composite
def built_blocks(draw: Any) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any], int]:
    """A ``clock`` (or none), a ``clone``, and the length of one tick in seconds, built to state what RFC-11 requires."""
    emit, columns, skill, room = facts()
    tick = draw(st.sampled_from(TICKS))
    clock = draw(st.sampled_from((None, {"tick": iso(tick)})))
    length = tick if clock else DEFAULT_TICK
    clone: Dict[str, Any] = {"streams": [emit]}
    needs_window = DEFAULT_WINDOW % length  # an absent window is P7D, which must be whole ticks
    if needs_window or draw(st.booleans()):
        clone["window"] = iso(length * draw(st.integers(1, 40)))
    opened = {
        f"{emit}.{draw(paths)}": draw(open_bounds(columns)) for _ in range(draw(st.integers(0, 3)))
    }
    if opened:
        clone["open"] = opened
    if draw(st.booleans()):
        clone["agentic"] = draw(agentic_blocks(length, columns, skill, room))
    return clock, clone, length


@st.composite
def agentic_blocks(
    draw: Any, length: int, columns: Tuple[str, ...], skill: str, room: int
) -> Dict[str, Any]:
    """An ``agentic`` member whose budget window schedules at most ``room`` calls over its roles."""
    window = length * 2 * draw(st.integers(1, 6))  # even, so half of it is whole ticks too
    block: Dict[str, Any] = {
        "endpoint": f"http://{draw(st.sampled_from(('127.0.0.1', '[::1]')))}:{draw(st.integers(1, 65535))}",
        "budgetWindow": iso(window),
    }
    roles = draw(st.lists(st.sampled_from(ROLES), unique=True, min_size=1, max_size=len(ROLES)))
    calls = 0
    for index, role in enumerate(roles):
        left = len(roles) - 1 - index  # the roles still to come, each of which needs one call
        twice = calls + 2 + left <= room
        per_window = draw(st.sampled_from((1, 2))) if twice else 1
        calls += per_window
        block[role] = {"skill": skill, "every": iso(window // per_window)}
        by = draw(st.lists(st.sampled_from(columns), unique=True, max_size=2))
        if by:
            block[role]["by"] = by
    assert calls <= room
    return block


@st.composite
def broken_blocks(draw: Any, rule: str) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any], str]:
    """A built block with ``rule`` broken, and the words its refusal must carry."""
    emit, _, skill, room = facts()
    clock, clone, length = draw(built_blocks())
    clone = deepcopy(clone)
    clone.pop("agentic", None)
    path = draw(paths)
    if rule == "stream":
        clone["streams"] = ["ghost_stream"]
        return clock, clone, "is not an exposeId of spec.emits[]"
    if rule == "window":
        clone["window"] = iso(length * draw(st.integers(1, 40)) + draw(st.integers(1, length - 1)))
        return clock, clone, "is not a whole number of ticks"
    if rule == "open key":
        clone["open"] = {f"ghost.{path}": {"times": ["0", "2"]}}
        return clock, clone, "does not start with the exposeId of an emit"
    if rule == "times":
        clone["open"] = {f"{emit}.{path}": {"times": ["2", "3"]}}
        return clock, clone, 'that holds "1"'
    if rule == "by":
        clone["open"] = {f"{emit}.{path}": {"klPerWindow": "1", "by": ["ghost_column"]}}
        return clock, clone, "is not a column the emit's FLUID expose declares"
    if rule == "tick":
        zero = draw(st.sampled_from(("P0D", "PT0S", "PT0M", "PT0H")))
        return {"tick": zero}, clone, "greater than zero"
    # one call a tick over a window of room + 1 ticks is one call more than the policy covers
    agentic = {
        "endpoint": "http://127.0.0.1:8080",
        "budgetWindow": iso(length * (room + 1)),
        "scenario": {"skill": skill, "every": iso(length)},
    }
    clone["agentic"] = agentic
    if rule == "skill":
        agentic["scenario"]["skill"] = "ghost-skill"
        return clock, clone, "is not the name of any skills[] entry"
    return clock, clone, "above agentPolicy.tokenBudget"


def payload_of(
    clock: Optional[Dict[str, Any]], clone: Dict[str, Any], expect: Any = None
) -> Dict[str, Any]:
    return {"clock": clock, "clone": clone, **({"expect": expect} if expect is not None else {})}


def test_clone_blocks_as_generated(tier: Tier, accuracy_log: ResultLog) -> None:
    outcomes = {"ok": 0, "refused": 0}

    @tier.property_settings(pr=60, nightly=600, label="schema-flux-clone-raw")
    @given(blocks=raw_blocks)
    def prop(blocks: Tuple[Optional[Dict[str, Any]], Dict[str, Any]]) -> None:
        payload = payload_of(*blocks)
        with saving_counterexample("schema_flux_clone", payload):
            outcomes[check_clone_spec(payload)] += 1

    prop()
    accuracy_log.record(
        family=FAMILY,
        case="schema-flux-clone-as-generated",
        criterion="a message or nothing, never an exception",
        passed=True,
        metrics=outcomes,
    )


def test_clone_blocks_built_to_rfc_11(tier: Tier, accuracy_log: ResultLog) -> None:
    outcomes = {"ok": 0, "refused": 0, "agentic": 0}

    @tier.property_settings(pr=60, nightly=800, label="schema-flux-clone-built")
    @given(blocks=built_blocks())
    def prop(blocks: Tuple[Optional[Dict[str, Any]], Dict[str, Any], int]) -> None:
        clock, clone, _ = blocks
        payload = payload_of(clock, clone, "accepted")
        with saving_counterexample("schema_flux_clone", payload):
            outcomes[check_clone_spec(payload)] += 1
        outcomes["agentic"] += "agentic" in clone

    prop()
    assert outcomes["ok"] > 0 and outcomes["refused"] == 0, outcomes
    assert (
        outcomes["agentic"] > 0
    ), "no built block carried an agentic member, so its budget went unchecked"
    accuracy_log.record(
        family=FAMILY,
        case="schema-flux-clone-built-to-rfc-11",
        criterion="a block that states what RFC-11 requires is accepted",
        passed=True,
        metrics=outcomes,
    )


@pytest.mark.parametrize("rule", RULES)
def test_clone_blocks_that_break_one_rule(rule: str, tier: Tier, accuracy_log: ResultLog) -> None:
    slug = rule.replace(" ", "-")
    examples = {"refused": 0}

    @tier.property_settings(pr=20, nightly=100, label=f"schema-flux-clone-broken-{slug}")
    @given(blocks=broken_blocks(rule))
    def prop(blocks: Tuple[Optional[Dict[str, Any]], Dict[str, Any], str]) -> None:
        clock, clone, words = blocks
        payload = payload_of(clock, clone, {"refused": words})
        with saving_counterexample("schema_flux_clone", payload):
            examples[check_clone_spec(payload)] += 1

    prop()
    assert examples["refused"] > 0, f"no example of the {rule!r} rule was drawn"
    accuracy_log.record(
        family=FAMILY,
        case=f"schema-flux-clone-broken-{slug}",
        criterion="a block that breaks the rule is refused, and the message names it",
        passed=True,
        metrics=examples,
    )
