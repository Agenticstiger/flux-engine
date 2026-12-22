# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The skill driver: what is due at a tick, the seed paths it states, and the window it restores."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path
from typing import Any, List, Optional, Sequence

import pytest
from chat_stub import MODEL, completion

from flux_engine.clone.calls import CallBinding
from flux_engine.core.errors import FluxError
from flux_engine_agentic.client import Answer
from flux_engine_agentic.driver import Draft, SkillDriver, SkillSpec, default_seed
from flux_engine_agentic.outcomes import CallKey, OutcomeStore
from flux_engine_agentic.runner import Call, Judgement, Runner
from flux_stats.privacy_statement import jcs_bytes

pytestmark = pytest.mark.unit

PIN = "local/test-model@sha256:" + "ab" * 32
#: A skill that proposes nothing reads nothing from the kernel.
KERNEL: Any = object()
SCHEMA = {
    "type": "object",
    "properties": {"pick": {"type": "string", "enum": ["a", "b"]}},
    "required": ["pick"],
    "additionalProperties": False,
}


class FakeClient:
    """Answers every request with a schema-shaped document, and keeps what it was asked."""

    def __init__(self) -> None:
        self.asked: List[Any] = []

    def call(self, request: Any, *, prompt_digest: str, deadline: float) -> Any:
        self.asked.append(json.loads(request.body))
        return Answer(json.dumps(completion('{"pick":"a"}')).encode("utf-8"))


def _judge(call: Call, answer: Any, kernel: Any) -> Judgement:
    return Judgement("accepted", json.dumps(answer).encode("utf-8"))


def _skill(
    name: str = "scenario",
    *,
    every: int = 3,
    subjects: int = 2,
    ordinals: Optional[Sequence[int]] = None,
    budget: int = 100,
    seen: Optional[List[Any]] = None,
    stated: Optional[int] = None,
) -> SkillSpec:
    places = list(ordinals) if ordinals is not None else list(range(subjects))

    def drafts(cadence: int, tick: int, kernel: Any) -> Sequence[Draft]:
        if seen is not None:
            seen.append((name, cadence, tick))
        made = [
            Draft(
                ordinal=places[subject],
                subject=subject,
                system="You propose.",
                user=f"{name} cadence {cadence} subject {subject}",
                schema_name="pick",
                schema=SCHEMA,
            )
            for subject in range(subjects)
        ]
        return made if stated is None else made[:stated]

    return SkillSpec(name, every, subjects, budget, drafts, _judge)


def _driver(
    where: Optional[Path] = None,
    *,
    client: Any = None,
    skills: Optional[List[SkillSpec]] = None,
    store: Optional[OutcomeStore] = None,
    budget: int = 10_000,
    window_ticks: int = 6,
    **options: Any,
) -> SkillDriver:
    runner = Runner(
        policy={"allowedModels": [PIN], "tokenBudget": budget},
        use_case="clone",
        purpose="propose entries",
        client=client,
    )
    driver = SkillDriver(
        runner=runner,
        skills=skills if skills is not None else [_skill()],
        sim_id="s",
        model_pin=PIN,
        model=MODEL,
        window_ticks=window_ticks,
        store=store,
        **options,
    )
    if where is not None and store is None:
        driver.bind(where)
    return driver


def _code(error: pytest.ExceptionInfo[FluxError]) -> str:
    return str(error.value.code.code)


def _path(skill: str, subject: int, cadence: int, sim: str = "s") -> Any:
    return ("sim", sim, "agentic", skill, "subject", subject, cadence)


def _key(path: Any) -> CallKey:
    return CallKey(tuple(path), PIN, "sha256:" + "11" * 32, "sha256:" + "22" * 32)


def _plant(store: OutcomeStore, path: Any) -> None:
    store.record(
        _key(path),
        "timeout",
        b'{"kind":"timeout","reason":"deadline"}',
        model=None,
        requested=100,
        used=None,
    )


# -- what is due and what is stated -----------------------------------------------------------


def test_a_skill_is_due_on_its_cadence_ticks_and_on_no_other(tmp_path: Path) -> None:
    seen: List[Any] = []
    driver = _driver(tmp_path, client=FakeClient(), skills=[_skill(every=3, seen=seen)])
    results = {tick: driver.before_tick(tick, KERNEL) for tick in range(1, 8)}
    assert [tick for tick, got in results.items() if got.calls] == [1, 4, 7]
    assert [tick for tick, got in results.items() if got.decisions is not None] == [1, 4, 7]
    assert all(len(got.calls) == 2 for got in results.values() if got.calls)
    assert [(cadence, tick) for _, cadence, tick in seen] == [(0, 1), (1, 4), (2, 7)]
    empty = results[2]
    assert (empty.calls, empty.decisions) == ((), None)


def test_a_skill_with_every_one_is_due_at_each_tick(tmp_path: Path) -> None:
    client = FakeClient()
    driver = _driver(tmp_path, client=client, skills=[_skill(every=1, subjects=1)])
    for tick in (1, 2, 3):
        assert len(driver.before_tick(tick, KERNEL).calls) == 1
    assert len(client.asked) == 3


def test_the_seed_path_of_a_call_names_the_sim_the_skill_the_subject_and_the_cadence(
    tmp_path: Path,
) -> None:
    driver = _driver(tmp_path, client=FakeClient())
    for tick in (1, 4, 7):
        driver.before_tick(tick, KERNEL)
    paths = [stored.key.seed_path for stored in driver.store]
    assert paths == [
        _path("scenario", subject, cadence) for cadence in (0, 1, 2) for subject in (0, 1)
    ]


def test_the_bindings_state_the_key_document_of_each_call(tmp_path: Path) -> None:
    driver = _driver(tmp_path, client=FakeClient())
    got = driver.before_tick(4, KERNEL)
    assert [binding.key["seedPath"] for binding in got.calls] == [
        list(_path("scenario", 0, 1)),
        list(_path("scenario", 1, 1)),
    ]
    assert {binding.key["modelPin"] for binding in got.calls} == {PIN}
    assert all(binding.verdict == "accepted" and binding.produced for binding in got.calls)


def test_the_calls_of_two_skills_are_merged_in_ordinal_order(tmp_path: Path) -> None:
    client = FakeClient()
    first = _skill("alpha", every=3, subjects=2, ordinals=[0, 2])
    second = _skill("beta", every=1, subjects=2, ordinals=[1, 3])
    driver = _driver(tmp_path, client=client, skills=[second, first])
    got = driver.before_tick(1, KERNEL)
    assert [binding.key["seedPath"][3] for binding in got.calls] == [
        "alpha",
        "beta",
        "alpha",
        "beta",
    ]
    assert [item["messages"][1]["content"] for item in client.asked] == [
        "alpha cadence 0 subject 0",
        "beta cadence 0 subject 0",
        "alpha cadence 0 subject 1",
        "beta cadence 0 subject 1",
    ]
    assert [stored.key.seed_path[3] for stored in driver.store] == ["alpha", "beta"] * 2


def test_a_skill_not_due_adds_nothing_to_the_merge(tmp_path: Path) -> None:
    first = _skill("alpha", every=3, subjects=1, ordinals=[0])
    second = _skill("beta", every=1, subjects=1, ordinals=[1])
    driver = _driver(tmp_path, client=FakeClient(), skills=[first, second])
    assert [b.key["seedPath"][3] for b in driver.before_tick(2, KERNEL).calls] == ["beta"]
    assert [b.key["seedPath"][3] for b in driver.before_tick(4, KERNEL).calls] == ["alpha", "beta"]


def test_a_skill_that_states_a_different_number_of_calls_than_its_subjects_is_refused(
    tmp_path: Path,
) -> None:
    client = FakeClient()
    driver = _driver(tmp_path, client=client, skills=[_skill(subjects=2, stated=1)])
    with pytest.raises(FluxError) as caught:
        driver.before_tick(1, KERNEL)
    assert _code(caught) == "FLX-4121"
    assert "tick 1" in str(caught.value) and "'scenario'" in str(caught.value)
    assert client.asked == [] and len(driver.store) == 0


def test_two_calls_with_one_ordinal_are_refused(tmp_path: Path) -> None:
    driver = _driver(tmp_path, client=FakeClient(), skills=[_skill(ordinals=[0, 0])])
    with pytest.raises(FluxError) as caught:
        driver.before_tick(1, KERNEL)
    assert _code(caught) == "FLX-4121"


def test_a_call_is_made_with_the_seed_the_driver_draws_from_its_path(tmp_path: Path) -> None:
    client = FakeClient()
    driver = _driver(tmp_path, client=client)
    driver.before_tick(1, KERNEL)
    assert [item["seed"] for item in client.asked] == [
        default_seed(_path("scenario", 0, 0)),
        default_seed(_path("scenario", 1, 0)),
    ]
    assert client.asked[0]["model"] == MODEL
    assert client.asked[0]["max_tokens"] == 100


def test_a_seed_function_the_caller_gives_replaces_the_default(tmp_path: Path) -> None:
    client = FakeClient()
    driver = _driver(tmp_path, client=client, seed_of=lambda path: 42)
    driver.before_tick(1, KERNEL)
    assert [item["seed"] for item in client.asked] == [42, 42]


# -- the constructor and the specs ------------------------------------------------------------


def test_a_driver_with_no_skills_or_a_repeated_name_or_a_bad_window_is_refused() -> None:
    for options in (
        {"skills": []},
        {"skills": [_skill("same"), _skill("same")]},
        {"window_ticks": 0},
        {"window_ticks": True},
        {"window_ticks": 1.5},
    ):
        with pytest.raises(FluxError) as caught:
            _driver(**options)
        assert _code(caught) == "FLX-4121"


@pytest.mark.parametrize(
    "options",
    [
        {"every": 0},
        {"every": -1},
        {"every": True},
        {"every": 1.5},
        {"subjects": 0},
        {"subjects": "2"},
        {"name": ""},
        {"name": "two\nlines"},
        {"name": 7},
    ],
)
def test_a_skill_spec_with_a_bad_cadence_subject_count_or_name_is_refused(options: Any) -> None:
    fields: Any = {"name": "scenario", "every": 3, "subjects": 2, **options}
    with pytest.raises(FluxError) as caught:
        SkillSpec(
            fields["name"],
            fields["every"],
            fields["subjects"],
            100,
            lambda cadence, tick: [],
            _judge,
        )
    assert _code(caught) == "FLX-4121"


def test_a_driver_with_no_store_refuses_until_it_is_bound(tmp_path: Path) -> None:
    driver = _driver()
    with pytest.raises(FluxError) as caught:
        _ = driver.store
    assert _code(caught) == "FLX-4121"
    driver.bind(tmp_path)
    assert len(driver.store) == 0


def test_bind_keeps_the_store_a_driver_was_given(tmp_path: Path) -> None:
    given = OutcomeStore.open(tmp_path / "given", writer=True)
    driver = _driver(store=given)
    driver.bind(tmp_path / "other")
    assert driver.store is given
    assert not (tmp_path / "other").exists()


# -- what the index holds ---------------------------------------------------------------------


def test_held_through_counts_the_outcomes_of_the_calls_due_by_a_tick(tmp_path: Path) -> None:
    driver = _driver(tmp_path, client=FakeClient())
    for tick in (1, 4, 7):
        driver.before_tick(tick, KERNEL)
    assert [driver.held_through(tick) for tick in (0, 1, 3, 4, 6, 7, 20)] == [0, 2, 2, 4, 4, 6, 6]


def test_require_held_accepts_exactly_the_calls_due_by_the_tick(tmp_path: Path) -> None:
    driver = _driver(tmp_path, client=FakeClient())
    for tick in (1, 4, 7):
        driver.before_tick(tick, KERNEL)
    for tick in (1, 3, 4, 6, 7):
        driver.require_held(tick)
    driver.require_held(0)


def test_require_held_refuses_a_missing_line(tmp_path: Path) -> None:
    driver = _driver(tmp_path, client=FakeClient())
    driver.before_tick(1, KERNEL)
    driver.before_tick(4, KERNEL)
    _keep_first(driver, 3)
    driver.require_held(1)
    with pytest.raises(FluxError) as caught:
        driver.require_held(4)
    assert _code(caught) == "FLX-4120"
    assert "3 outcomes" in str(caught.value) and "make 4" in str(caught.value)


def test_require_held_refuses_an_extra_line(tmp_path: Path) -> None:
    driver = _driver(tmp_path, client=FakeClient())
    driver.before_tick(1, KERNEL)
    _plant(driver.store, _path("scenario", 5, 0))
    with pytest.raises(FluxError) as caught:
        driver.require_held(1)
    assert _code(caught) == "FLX-4120"
    assert driver.held_through(1) == 3


def test_require_held_on_an_empty_store_refuses_the_first_cadence(tmp_path: Path) -> None:
    driver = _driver(tmp_path)
    with pytest.raises(FluxError) as caught:
        driver.require_held(1)
    assert _code(caught) == "FLX-4120"


@pytest.mark.parametrize(
    "path",
    [
        _path("scenario", 0, 0, sim="another"),
        _path("stranger", 0, 0),
        ("sim", "s", "agentic", "scenario", "subject", 0),
        ("sim", "s", "agentic", "scenario", "subject", 0, 0, 0),
        ("sim", "s", "agentic", "scenario", "subject", 0, "0"),
        ("sim", "s", "other", "scenario", "subject", 0, 0),
        ("sim", "s", "agentic", "scenario", "object", 0, 0),
        ("run", "s", "agentic", "scenario", "subject", 0, 0),
        ("sim", "s", "agentic", 3, "subject", 0, 0),
    ],
)
def test_an_index_line_of_no_skill_of_this_clone_is_refused(tmp_path: Path, path: Any) -> None:
    driver = _driver(tmp_path)
    _plant(driver.store, path)
    for action in (lambda: driver.held_through(1), lambda: driver.require_held(1)):
        with pytest.raises(FluxError) as caught:
            action()
        assert _code(caught) == "FLX-4120"
    assert len(driver.store) == 1


def test_a_driver_built_over_a_store_with_a_foreign_line_is_refused_at_once(
    tmp_path: Path,
) -> None:
    store = OutcomeStore.open(tmp_path, writer=True)
    _plant(store, _path("scenario", 0, 0, sim="another"))
    with pytest.raises(FluxError) as caught:
        _driver(store=store)
    assert _code(caught) == "FLX-4120"


def test_require_held_seals_the_runner_through_that_tick(tmp_path: Path) -> None:
    client = FakeClient()
    driver = _driver(tmp_path, client=client)
    driver.before_tick(1, KERNEL)
    _keep_first(driver, 1)
    # One line short of the first cadence: not held, so not sealed either.
    with pytest.raises(FluxError):
        driver.require_held(1)
    driver.before_tick(1, KERNEL)
    assert len(client.asked) == 3
    driver.require_held(1)
    _keep_first(driver, 0)
    with pytest.raises(FluxError) as caught:
        driver.before_tick(1, KERNEL)
    assert _code(caught) == "FLX-4120"
    assert len(client.asked) == 3


# -- the budget window ------------------------------------------------------------------------


def _kinds(driver: SkillDriver, first: int = 0) -> List[str]:
    return [stored.kind for stored in driver.store.outcomes()[first:]]


def test_the_spend_of_a_window_is_restored_from_the_index_for_a_fresh_driver(
    tmp_path: Path,
) -> None:
    # Window of 6 ticks, 350 tokens: tick 1 spends 200, so tick 4 has room for one call of 100.
    whole = tmp_path / "whole"
    one = _driver(whole, client=FakeClient(), budget=350)
    one.before_tick(1, KERNEL)
    expected = one.before_tick(4, KERNEL)
    assert _kinds(one, 2) == ["answer", "budgetRefusal"]

    split = tmp_path / "split"
    first = _driver(split, client=FakeClient(), budget=350)
    first.before_tick(1, KERNEL)
    fresh = _driver(split, client=FakeClient(), budget=350)
    assert fresh.before_tick(4, KERNEL) == expected
    assert _kinds(fresh, 2) == ["answer", "budgetRefusal"]


def test_a_new_window_starts_from_nothing(tmp_path: Path) -> None:
    driver = _driver(tmp_path, client=FakeClient(), budget=350)
    for tick in (1, 4, 7):
        driver.before_tick(tick, KERNEL)
    # Tick 7 opens the second window of 6 ticks, so both of its calls are allowed.
    assert _kinds(driver, 4) == ["answer", "answer"]


def test_a_window_of_one_tick_spends_each_tick_on_its_own(tmp_path: Path) -> None:
    driver = _driver(tmp_path, client=FakeClient(), budget=200, window_ticks=1)
    for tick in (1, 4, 7):
        driver.before_tick(tick, KERNEL)
    assert set(_kinds(driver)) == {"answer"}


def test_a_refused_call_charges_nothing_to_the_windows_later_ticks(tmp_path: Path) -> None:
    driver = _driver(tmp_path, client=FakeClient(), budget=250, window_ticks=9)
    for tick in (1, 4, 7):
        driver.before_tick(tick, KERNEL)
    # 250 tokens in the window: tick 1 takes 200, tick 4 one call more (refused: 300 > 250).
    assert _kinds(driver) == ["answer", "answer", "budgetRefusal", "budgetRefusal"] + [
        "budgetRefusal",
        "budgetRefusal",
    ]


def test_a_replay_with_no_client_gives_the_same_bindings_as_the_recording(tmp_path: Path) -> None:
    recorded = _driver(tmp_path, client=FakeClient(), budget=350)
    live = [recorded.before_tick(tick, KERNEL) for tick in (1, 4, 7)]
    reader = OutcomeStore.open(tmp_path, writer=False)
    replayer = _driver(store=reader, budget=350)
    replayer.require_held(7)
    assert [replayer.before_tick(tick, KERNEL) for tick in (1, 4, 7)] == live


# -- the longest request -----------------------------------------------------------------------


def _long(longest: str) -> SkillSpec:
    held = _skill(subjects=1)

    def drafts(cadence: int, tick: int, kernel: Any) -> Sequence[Draft]:
        return [replace(draft, longest=longest) for draft in held.drafts(cadence, tick, kernel)]

    return replace(held, drafts=drafts)


def test_a_call_that_could_outgrow_a_request_is_refused_before_anything_is_sent(
    tmp_path: Path,
) -> None:
    client = FakeClient()
    driver = _driver(tmp_path, client=client, skills=[_skill("alpha"), _long("x" * 2**20)])
    with pytest.raises(FluxError, match="longest prompt") as caught:
        driver.before_tick(1, KERNEL)
    assert _code(caught) == "FLX-4118" and client.asked == [] and len(driver.store) == 0
    fits = _driver(tmp_path, client=client, skills=[_long("x" * 1000)])
    assert len(fits.before_tick(1, KERNEL).calls) == 1


# -- require_bound ----------------------------------------------------------------------------


def test_require_bound_takes_exactly_the_calls_due_by_the_tick_and_writes_nothing(
    tmp_path: Path,
) -> None:
    driver = _driver(tmp_path, client=FakeClient())
    for tick in (1, 4, 7):
        driver.before_tick(tick, KERNEL)
    index = driver.store.index_path.read_bytes()
    bound = [_binding(stored) for stored in driver.store]
    driver.require_bound(bound[:4], 6)
    driver.require_bound([], 0)
    wrong = [
        (bound[:3], 6),
        (bound[:6], 6),
        ([*bound[:3], bound[0]], 6),
        ([*bound[:3], bound[4]], 6),
        ([*bound[:3], _binding(driver.store.outcomes()[3], outcome="sha256:" + "00" * 32)], 6),
    ]
    for given, tick in wrong:
        with pytest.raises(FluxError) as caught:
            driver.require_bound(given, tick)
        assert _code(caught) == "FLX-4120"
    assert driver.store.index_path.read_bytes() == index and len(driver.store) == 6


# -- keep_bound -------------------------------------------------------------------------------


def _binding(stored: Any, *, outcome: Optional[str] = None) -> CallBinding:
    return CallBinding(
        key=stored.key.document(),
        outcome=outcome or stored.descriptor.digest,
        verdict="accepted",
        produced=None,
    )


def _keep_first(driver: SkillDriver, count: int) -> None:
    driver.keep_bound([_binding(stored) for stored in driver.store.outcomes()[:count]])


def test_keep_bound_cuts_the_index_to_the_outcomes_a_leaf_binds(tmp_path: Path) -> None:
    driver = _driver(tmp_path, client=FakeClient())
    for tick in (1, 4):
        driver.before_tick(tick, KERNEL)
    first = driver.store.outcomes()[:2]
    _keep_first(driver, 2)
    assert driver.store.outcomes() == first
    assert len(OutcomeStore.open(tmp_path, writer=False)) == 2


def test_keep_bound_matches_keys_and_not_positions(tmp_path: Path) -> None:
    driver = _driver(tmp_path, client=FakeClient())
    for tick in (1, 4):
        driver.before_tick(tick, KERNEL)
    held = driver.store.outcomes()
    # A leaf binds the third and fourth outcomes: the first two are cut, whatever their place.
    driver.keep_bound([_binding(held[2]), _binding(held[3])])
    assert driver.store.outcomes() == held[2:]


def test_keep_bound_gives_the_window_back_what_the_cut_calls_had_spent(tmp_path: Path) -> None:
    client = FakeClient()
    driver = _driver(tmp_path, client=client, budget=350)
    driver.before_tick(1, KERNEL)
    driver.before_tick(4, KERNEL)
    expected = [stored.kind for stored in driver.store]
    _keep_first(driver, 2)
    again = driver.before_tick(4, KERNEL)
    assert [stored.kind for stored in driver.store] == expected
    assert len(again.calls) == 2
    # Of the two tick-4 calls only the answered one reaches the client, and it does so again.
    assert len(client.asked) == 4


def test_keep_bound_refuses_a_binding_the_index_does_not_hold(tmp_path: Path) -> None:
    driver = _driver(tmp_path, client=FakeClient())
    driver.before_tick(1, KERNEL)
    held = driver.store.outcomes()
    stranger = CallKey(
        ("sim", "s", "agentic", "scenario", "subject", 0, 9),
        held[0].key.model_pin,
        held[0].key.prompt_digest,
        held[0].key.policy_digest,
    )
    with pytest.raises(FluxError) as caught:
        driver.keep_bound(
            [
                _binding(held[0]),
                CallBinding(stranger.document(), held[0].descriptor.digest, "accepted", None),
            ]
        )
    assert _code(caught) == "FLX-4120"
    assert len(driver.store) == 2


def test_keep_bound_refuses_a_binding_whose_outcome_is_not_the_stored_one(tmp_path: Path) -> None:
    driver = _driver(tmp_path, client=FakeClient())
    driver.before_tick(1, KERNEL)
    held = driver.store.outcomes()
    with pytest.raises(FluxError) as caught:
        driver.keep_bound([_binding(held[0], outcome="sha256:" + "00" * 32)])
    assert _code(caught) == "FLX-4120"
    assert len(driver.store) == 2


# -- the default seed -------------------------------------------------------------------------


def test_the_default_seed_is_the_first_four_bytes_of_the_hash_of_the_path_in_range() -> None:
    path = _path("scenario", 0, 0)
    digest = hashlib.sha256(jcs_bytes(list(path))).digest()
    assert default_seed(path) == int.from_bytes(digest[:4], "big") % 2**31
    for cadence in range(200):
        assert 0 <= default_seed(_path("scenario", cadence, cadence)) <= 2**31 - 1


def test_the_default_seed_differs_between_two_paths_and_repeats_for_one() -> None:
    first, second = _path("scenario", 0, 0), _path("scenario", 1, 0)
    assert default_seed(first) != default_seed(second)
    assert default_seed(first) != default_seed(_path("scenario", 0, 1))
    assert default_seed(first) != default_seed(_path("scenario", 0, 0, sim="another"))
    assert default_seed(first) == default_seed(list(first))
