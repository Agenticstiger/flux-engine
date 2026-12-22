# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The skill runner: one answer per call, stored once, judged the same live and on replay."""

from __future__ import annotations

import hashlib
import json
import socket
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import pytest
from chat_stub import MODEL, completion, honouring
from stub_server import Script, Stub

from flux_engine.core.errors import FluxError
from flux_engine.governance.gate import PolicyDenied
from flux_engine_agentic.client import Answer, ModelClient, NonAnswer
from flux_engine_agentic.endpoint import Endpoint
from flux_engine_agentic.outcomes import INDEX_FILE, OutcomeStore
from flux_engine_agentic.runner import Batch, Call, Judgement, Runner
from flux_stats.privacy_statement import jcs_bytes

pytestmark = pytest.mark.unit

Make = Callable[[Script], Stub]

PIN = "local/test-model@sha256:" + "ab" * 32
SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {"pick": {"type": "string", "enum": ["a", "b", "c"]}},
    "required": ["pick"],
    "additionalProperties": False,
}
PRODUCED = b"what the call produced"


class FakeClient:
    """Answers each call with the next scripted result, and counts what it was asked."""

    def __init__(self, *results: Any) -> None:
        self.results = list(results)
        self.asked: List[bytes] = []

    def call(self, request: Any, *, prompt_digest: str, deadline: float) -> Any:
        self.asked.append(request.body)
        if not self.results:
            raise AssertionError("the client was asked more than it was scripted for")
        return self.results.pop(0) if len(self.results) > 1 else self.results[0]


class Spy:
    """A judge that accepts what it is given and records that it was asked."""

    def __init__(self, verdict: str = "accepted", produced: Optional[bytes] = PRODUCED) -> None:
        self.verdict = verdict
        self.produced = produced
        self.seen: List[Any] = []

    def __call__(self, call: Call, answer: Any) -> Judgement:
        self.seen.append((call.ordinal, answer))
        return Judgement(self.verdict, self.produced)


def _answer(content: Optional[str], finish: str = "stop", **message: Any) -> Answer:
    document = completion(content, **message)
    document["choices"][0]["finish_reason"] = finish
    return Answer(json.dumps(document).encode("utf-8"))


GOOD = '{"pick":"b"}'


def _call(ordinal: int = 0, tick: int = 1, budget: int = 100, user: Optional[str] = None) -> Call:
    return Call(
        skill="scenario",
        ordinal=ordinal,
        tick=tick,
        seed_path=("sim", "s", "agentic", "scenario", "subject", ordinal, tick),
        seed=ordinal + 1,
        model_pin=PIN,
        model=MODEL,
        system="You propose.",
        user=user if user is not None else f"call {ordinal} at tick {tick}",
        schema_name="pick",
        schema=SCHEMA,
        token_budget=budget,
    )


def _policy(budget: int = 10_000, models: Optional[List[str]] = None) -> Dict[str, Any]:
    return {"allowedModels": models if models is not None else [PIN], "tokenBudget": budget}


def _runner(
    client: Any = None, *, policy: Optional[Dict[str, Any]] = None, store: Optional[Any] = None
) -> Runner:
    runner = Runner(
        policy=policy if policy is not None else _policy(),
        use_case="clone",
        purpose="propose entries",
        client=client,
    )
    if store is not None:
        runner.attach(store)
    return runner


def _writer(where: Path) -> OutcomeStore:
    return OutcomeStore.open(where, writer=True)


def _reader(where: Path) -> OutcomeStore:
    return OutcomeStore.open(where, writer=False)


def _run(
    where: Path,
    client: Any,
    calls: List[Call],
    judge: Optional[Spy] = None,
    *,
    spent: int = 0,
    policy: Optional[Dict[str, Any]] = None,
) -> Batch:
    runner = _runner(client, policy=policy, store=_writer(where))
    return runner.run(calls, judge or Spy(), spent=spent)


def _code(error: pytest.ExceptionInfo[FluxError]) -> str:
    return str(error.value.code.code)


# -- live, then replay with no server ---------------------------------------------------------


def test_a_live_call_is_stored_as_an_answer_and_judged(stub: Make, tmp_path: Path) -> None:
    server = stub(honouring())
    client = ModelClient(Endpoint.on_port(server.port))
    batch = _run(tmp_path, client, [_call(0)])
    (done,) = batch.done
    assert len(server.requests) == 1
    assert done.stored.kind == "answer"
    assert done.stored.model == MODEL
    assert (done.stored.requested, done.stored.used) == (100, 9)
    assert done.verdict == "accepted"
    assert done.produced == "sha256:" + hashlib.sha256(PRODUCED).hexdigest()
    assert done.binding().outcome == done.stored.descriptor.digest
    assert batch.spent == 100


def test_replay_with_the_model_server_stopped_gives_the_same_result(
    stub: Make, tmp_path: Path
) -> None:
    server = stub(honouring())
    calls = [_call(0), _call(1), _call(2)]
    live = _run(tmp_path, ModelClient(Endpoint.on_port(server.port)), calls)
    assert len(server.requests) == 3
    port = server.port
    server.close()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(2)
        assert probe.connect_ex(("127.0.0.1", port)) != 0
    judge = Spy()
    replayed = _runner(None, store=_reader(tmp_path)).run(calls, judge, spent=0)
    assert replayed.tick_calls() == live.tick_calls()
    assert replayed.tick_calls().decisions == live.tick_calls().decisions
    assert [item.binding() for item in replayed.done] == [item.binding() for item in live.done]
    assert replayed.spent == live.spent == 300
    assert len(judge.seen) == 3


def test_a_tick_with_no_calls_binds_nothing(tmp_path: Path) -> None:
    batch = _run(tmp_path, FakeClient(), [], spent=40)
    assert batch.spent == 40
    calls = batch.tick_calls()
    assert (calls.calls, calls.decisions) == ((), None)


def test_the_decisions_digest_is_the_hash_of_each_decision_as_a_canonical_line(
    tmp_path: Path,
) -> None:
    batch = _run(tmp_path, FakeClient(_answer(GOOD)), [_call(0), _call(1)])
    lines = b"".join(jcs_bytes(dict(item.decision)) + b"\n" for item in batch.done)
    assert batch.tick_calls().decisions == "sha256:" + hashlib.sha256(lines).hexdigest()
    assert all(item.decision["allow"] for item in batch.done)


def test_nothing_is_asked_twice_when_the_store_already_holds_the_outcome(tmp_path: Path) -> None:
    client = FakeClient(_answer(GOOD))
    first = _run(tmp_path, client, [_call(0)])
    again = _run(tmp_path, client, [_call(0)])
    assert len(client.asked) == 1
    assert again.done[0].stored == first.done[0].stored


# -- no outcome, no model ---------------------------------------------------------------------


def test_a_replay_with_nothing_stored_is_refused_and_names_the_tick_and_the_skill(
    tmp_path: Path,
) -> None:
    runner = _runner(None, store=_writer(tmp_path))
    with pytest.raises(FluxError) as caught:
        runner.run([_call(0, tick=4)], Spy(), spent=0)
    assert _code(caught) == "FLX-4120"
    assert "tick 4, skill 'scenario'" in str(caught.value)
    assert len(runner.store) == 0


def test_a_sealed_tick_refuses_a_call_with_no_outcome_and_never_asks_the_client(
    tmp_path: Path,
) -> None:
    client = FakeClient(_answer(GOOD))
    runner = _runner(client, store=_writer(tmp_path))
    runner.seal(5)
    for tick in (1, 5):
        with pytest.raises(FluxError) as caught:
            runner.run([_call(0, tick=tick)], Spy(), spent=0)
        assert _code(caught) == "FLX-4120"
    assert client.asked == []
    assert len(runner.store) == 0


def test_a_call_after_the_sealed_tick_is_asked_and_a_lower_seal_does_not_unseal(
    tmp_path: Path,
) -> None:
    client = FakeClient(_answer(GOOD))
    runner = _runner(client, store=_writer(tmp_path))
    runner.seal(5)
    runner.seal(2)
    with pytest.raises(FluxError):
        runner.run([_call(0, tick=5)], Spy(), spent=0)
    runner.run([_call(0, tick=6)], Spy(), spent=0)
    assert len(client.asked) == 1


def test_a_sealed_runner_still_reads_what_the_store_holds(tmp_path: Path) -> None:
    client = FakeClient(_answer(GOOD))
    live = _run(tmp_path, client, [_call(0, tick=3)])
    runner = _runner(client, store=_reader(tmp_path))
    runner.seal(10)
    again = runner.run([_call(0, tick=3)], Spy(), spent=0)
    assert again.tick_calls() == live.tick_calls()
    assert len(client.asked) == 1


def test_a_runner_with_no_store_refuses_to_run() -> None:
    with pytest.raises(FluxError) as caught:
        _runner(FakeClient(_answer(GOOD))).run([_call(0)], Spy(), spent=0)
    assert _code(caught) == "FLX-4121"


# -- verdicts ---------------------------------------------------------------------------------


def _verdict_of(tmp_path: Path, result: Any, judge: Optional[Spy] = None) -> Any:
    spy = judge or Spy()
    batch = _run(tmp_path, FakeClient(result), [_call(0)], spy)
    return batch.done[0], spy


def test_a_model_refusal_leaves_the_law_unchanged(tmp_path: Path) -> None:
    done, spy = _verdict_of(tmp_path, _answer(None, refusal="I cannot help with that."))
    assert (done.verdict, done.produced, done.stored.kind) == ("refused", None, "answer")
    assert spy.seen == []


def test_an_answer_cut_at_its_budget_is_refused_even_when_it_would_parse(tmp_path: Path) -> None:
    done, spy = _verdict_of(tmp_path, _answer(GOOD, finish="length"))
    assert (done.verdict, done.produced) == ("refused", None)
    assert spy.seen == []


def test_an_answer_in_a_code_fence_is_refused(tmp_path: Path) -> None:
    done, spy = _verdict_of(tmp_path, _answer("```json\n" + GOOD + "\n```"))
    assert done.verdict == "refused" and spy.seen == []


def test_an_answer_that_breaks_the_schema_is_refused(tmp_path: Path) -> None:
    done, spy = _verdict_of(tmp_path, _answer('{"pick":"z"}'))
    assert done.verdict == "refused" and spy.seen == []
    assert done.stored.kind == "answer"


def test_a_timeout_is_stored_as_one_and_falls_back(tmp_path: Path) -> None:
    done, spy = _verdict_of(tmp_path, NonAnswer("timeout", "deadline"))
    assert (done.stored.kind, done.stored.model, done.verdict) == ("timeout", None, "fallback")
    assert done.produced is None and spy.seen == []
    assert done.stored.charged == 100


def test_a_transport_error_is_stored_as_one_and_falls_back(tmp_path: Path) -> None:
    done, _ = _verdict_of(tmp_path, NonAnswer("transportError", "connectFailed"))
    assert (done.stored.kind, done.verdict) == ("transportError", "fallback")


@pytest.mark.parametrize(
    "raw",
    [
        b"not json at all",
        b"[]",
        b'{"model":"m"}',
        b'{"model":"m","choices":[]}',
        json.dumps({"model": "", "choices": []}).encode(),
        b"\xff\xfe",
    ],
)
def test_a_200_reply_that_is_not_a_chat_completion_is_stored_as_a_malformed_response(
    tmp_path: Path, raw: bytes
) -> None:
    done, spy = _verdict_of(tmp_path, Answer(raw))
    assert (done.stored.kind, done.verdict, done.produced) == ("transportError", "fallback", None)
    assert spy.seen == []
    store = _reader(tmp_path)
    assert store.read(done.stored) == NonAnswer("transportError", "malformedResponse").record()


def test_an_accepted_answer_is_handed_to_the_judge_as_parsed_data(tmp_path: Path) -> None:
    done, spy = _verdict_of(tmp_path, _answer(GOOD))
    assert spy.seen == [(0, {"pick": "b"})]
    assert done.verdict == "accepted"


def test_a_judge_that_pulls_back_or_produces_nothing_is_bound_as_it_says(tmp_path: Path) -> None:
    done, _ = _verdict_of(tmp_path, _answer(GOOD), Spy("pulledBack", PRODUCED))
    assert (done.verdict, done.produced is not None) == ("pulledBack", True)
    none, _ = _verdict_of(tmp_path / "n", _answer(GOOD), Spy("accepted", None))
    assert (none.verdict, none.produced) == ("accepted", None)


@pytest.mark.parametrize("verdict", ["refused", "fallback"])
def test_a_judge_that_refuses_or_falls_back_produces_nothing(tmp_path: Path, verdict: str) -> None:
    done, _ = _verdict_of(tmp_path, _answer(GOOD), Spy(verdict, PRODUCED))
    assert (done.verdict, done.produced) == (verdict, None)


def test_a_judge_with_a_verdict_outside_the_four_is_refused(tmp_path: Path) -> None:
    with pytest.raises(FluxError) as caught:
        _verdict_of(tmp_path, _answer(GOOD), Spy("maybe"))
    assert _code(caught) == "FLX-4121"


# -- the budget -------------------------------------------------------------------------------


def test_a_call_over_the_windows_budget_is_stored_as_a_refusal_and_never_sent(
    tmp_path: Path,
) -> None:
    client = FakeClient(_answer(GOOD))
    judge = Spy()
    batch = _run(tmp_path, client, [_call(0)], judge, spent=950, policy=_policy(1000))
    (done,) = batch.done
    assert client.asked == [] and judge.seen == []
    assert (done.stored.kind, done.verdict, done.produced) == ("budgetRefusal", "fallback", None)
    assert done.stored.charged == 0 and done.stored.requested == 100
    assert done.decision["reasonCode"] == "WINDOW_BUDGET_EXCEEDED"
    assert _reader(tmp_path).read(done.stored) == jcs_bytes(
        {"kind": "budgetRefusal", "reason": "WINDOW_BUDGET_EXCEEDED"}
    )
    assert batch.spent == 950


def test_a_call_over_the_per_call_budget_is_stored_as_a_refusal(tmp_path: Path) -> None:
    client = FakeClient(_answer(GOOD))
    batch = _run(tmp_path, client, [_call(0, budget=200)], policy=_policy(100))
    (done,) = batch.done
    assert client.asked == []
    assert (done.stored.kind, done.decision["reasonCode"]) == (
        "budgetRefusal",
        "TOKEN_BUDGET_EXCEEDED",
    )


def test_a_budget_refusal_replays_the_same_with_no_client(tmp_path: Path) -> None:
    live = _run(tmp_path, FakeClient(_answer(GOOD)), [_call(0)], spent=950, policy=_policy(1000))
    runner = _runner(None, policy=_policy(1000), store=_reader(tmp_path))
    replayed = runner.run([_call(0)], Spy(), spent=950)
    assert replayed.tick_calls() == live.tick_calls()
    assert replayed.spent == live.spent == 950


def test_a_budget_refusal_with_nothing_stored_cannot_be_made_on_replay(tmp_path: Path) -> None:
    runner = _runner(None, policy=_policy(1000), store=_writer(tmp_path))
    with pytest.raises(FluxError) as caught:
        runner.run([_call(0)], Spy(), spent=950)
    assert _code(caught) == "FLX-4120"
    assert len(runner.store) == 0


@pytest.mark.parametrize(
    "policy",
    [
        _policy(models=["local/other@sha256:" + "cd" * 32]),
        {**_policy(), "deniedUseCases": ["clone"]},
        {**_policy(), "allowedUseCases": ["something-else"]},
    ],
)
def test_a_policy_that_does_not_allow_the_call_is_an_error_and_nothing_is_stored(
    tmp_path: Path, policy: Dict[str, Any]
) -> None:
    client = FakeClient(_answer(GOOD))
    runner = _runner(client, policy=policy, store=_writer(tmp_path))
    with pytest.raises(PolicyDenied) as caught:
        runner.run([_call(0)], Spy(), spent=0)
    assert _code(caught) == "FLX-4002"
    assert client.asked == [] and len(runner.store) == 0
    assert not (tmp_path / INDEX_FILE).exists()


def test_a_missing_purpose_is_an_error_and_nothing_is_stored(tmp_path: Path) -> None:
    runner = Runner(
        policy=_policy(), use_case="clone", purpose="", client=FakeClient(_answer(GOOD))
    )
    runner.attach(_writer(tmp_path))
    with pytest.raises(PolicyDenied):
        runner.run([_call(0)], Spy(), spent=0)
    assert len(runner.store) == 0


def test_a_stored_answer_where_the_budget_now_refuses_is_refused(tmp_path: Path) -> None:
    client = FakeClient(_answer(GOOD))
    _run(tmp_path, client, [_call(0)], spent=0)
    runner = _runner(client, store=_writer(tmp_path))
    with pytest.raises(FluxError) as caught:
        runner.run([_call(0)], Spy(), spent=9_950)
    assert _code(caught) == "FLX-4120"
    assert "tick 1, skill 'scenario'" in str(caught.value)
    assert len(client.asked) == 1


def test_a_stored_budget_refusal_where_the_budget_now_allows_is_refused(tmp_path: Path) -> None:
    client = FakeClient(_answer(GOOD))
    _run(tmp_path, client, [_call(0)], spent=9_950)
    runner = _runner(client, store=_writer(tmp_path))
    with pytest.raises(FluxError) as caught:
        runner.run([_call(0)], Spy(), spent=0)
    assert _code(caught) == "FLX-4120"
    assert client.asked == []


# -- canonical order and charging -------------------------------------------------------------


@pytest.mark.parametrize("ordinals", [[1, 0], [0, 0], [0, 2, 1], [-1], [0, 1, 1]])
def test_calls_out_of_order_or_with_a_repeated_or_negative_ordinal_are_refused(
    tmp_path: Path, ordinals: List[int]
) -> None:
    client = FakeClient(_answer(GOOD))
    runner = _runner(client, store=_writer(tmp_path))
    with pytest.raises(FluxError) as caught:
        runner.run([_call(number) for number in ordinals], Spy(), spent=0)
    assert _code(caught) == "FLX-4121"
    assert client.asked == [] and len(runner.store) == 0


@pytest.mark.parametrize("spent", [-1, True, 1.5, "0", 2**53])
def test_a_spent_that_is_not_a_whole_number_of_tokens_is_refused(
    tmp_path: Path, spent: Any
) -> None:
    runner = _runner(FakeClient(_answer(GOOD)), store=_writer(tmp_path))
    with pytest.raises(FluxError) as caught:
        runner.run([_call(0)], Spy(), spent=spent)
    assert _code(caught) == "FLX-4121"


def test_ordinals_with_gaps_are_in_order_and_taken(tmp_path: Path) -> None:
    batch = _run(tmp_path, FakeClient(_answer(GOOD)), [_call(0), _call(3), _call(9)])
    assert [item.call.ordinal for item in batch.done] == [0, 3, 9]


def test_the_window_is_charged_in_canonical_order_with_requested_tokens(tmp_path: Path) -> None:
    # Room for two calls of 100 after 50 spent: the third is refused and charges nothing.
    client = FakeClient(_answer(GOOD))
    calls = [_call(0), _call(1), _call(2)]
    batch = _run(tmp_path, client, calls, spent=50, policy=_policy(300))
    assert [item.stored.kind for item in batch.done] == ["answer", "answer", "budgetRefusal"]
    assert [item.decision["allow"] for item in batch.done] == [True, True, False]
    assert len(client.asked) == 2
    assert batch.spent == 50 + 100 + 100


def test_a_timeout_and_a_refused_answer_are_charged_what_they_requested(tmp_path: Path) -> None:
    client = FakeClient(
        NonAnswer("timeout", "deadline"), _answer("```\n" + GOOD + "\n```"), _answer(GOOD)
    )
    batch = _run(
        tmp_path, client, [_call(0, budget=10), _call(1, budget=20), _call(2, budget=30)], spent=7
    )
    assert [item.verdict for item in batch.done] == ["fallback", "refused", "accepted"]
    assert batch.spent == 7 + 10 + 20 + 30


def test_every_call_of_a_batch_is_stored_before_it_returns_and_in_the_order_made(
    tmp_path: Path,
) -> None:
    batch = _run(tmp_path, FakeClient(_answer(GOOD)), [_call(0), _call(1), _call(2)])
    assert _reader(tmp_path).outcomes() == tuple(item.stored for item in batch.done)


# -- hostile answers --------------------------------------------------------------------------

HOSTILE = [
    "",
    " ",
    "\ufeff" + GOOD,
    "null",
    "true",
    "[]",
    '"b"',
    "7",
    "{}",
    '{"pick":"z"}',
    '{"pick":"B"}',
    '{"pick":"b "}',
    '{"PICK":"b"}',
    '{"pick":"b","extra":1}',
    '{"pick":"b","pick":"b"}',
    '{"pick":1}',
    '{"pick":1.5}',
    '{"pick":true}',
    '{"pick":null}',
    '{"pick":["b"]}',
    '{"pick":{"x":"b"}}',
    '{"pick":NaN}',
    '{"pick":Infinity}',
    '{"pick":1e999}',
    '{"pick":"\\ud800"}',
    '{"pick":"b",}',
    "{'pick':'b'}",
    GOOD + GOOD,
    GOOD + "\n" + GOOD,
    GOOD + " trailing words",
    "Here is the answer: " + GOOD,
    "```json\n" + GOOD + "\n```",
    "```\n" + GOOD + "\n```",
    "It is sunny with a light breeze.",
    '{"a":' * 60 + "1" + "}" * 60,
    "[" * 200 + "]" * 200,
    "[" * 100_000,
    '{"pick":"' + "b" * 1_000_000 + '"}',
    '{"pick":"b","note":"' + "x" * 1_000_000 + '"}',
    "[" + ",".join(["1"] * 70_000) + "]",
    '{"pick":"b","list":[' + ",".join(["[]"] * 70_000) + "]}",
]


def test_a_hostile_answer_is_never_accepted_and_the_judge_is_never_asked(tmp_path: Path) -> None:
    judge = Spy()
    client = FakeClient(*[_answer(content) for content in HOSTILE])
    calls = [_call(number) for number in range(len(HOSTILE))]
    batch = _run(tmp_path, client, calls, judge, policy=_policy(10_000_000))
    assert len(HOSTILE) >= 30
    assert len(client.asked) == len(HOSTILE)
    assert judge.seen == []
    for content, done in zip(HOSTILE, batch.done, strict=True):
        assert done.verdict == "refused", content[:60]
        assert done.produced is None
        assert done.stored.kind == "answer"


def test_the_reply_itself_can_be_hostile_and_still_never_reaches_the_judge(tmp_path: Path) -> None:
    replies = [
        b'{"model":"m","choices":[{"message":{"content":"{}"}},{"message":{"content":"{}"}}]}',
        b'{"model":"m","model":"n","choices":[]}',
        b'{"model":"m","choices":[{"message":{"content":5}}]}',
        b'{"model":"m","choices":[{"message":{"content":null,"refusal":5}}]}',
        b'{"model":"m\\n","choices":[{"message":{"content":"{}"}}]}',
        b'{"model":NaN,"choices":[]}',
        b"[" * 100_000,
    ]
    judge = Spy()
    client = FakeClient(*[Answer(raw) for raw in replies])
    batch = _run(tmp_path, client, [_call(n) for n in range(len(replies))], judge)
    assert judge.seen == []
    assert [item.verdict for item in batch.done] == ["fallback"] * len(replies)


def test_a_well_formed_answer_is_accepted_where_the_hostile_ones_are_not(tmp_path: Path) -> None:
    judge = Spy()
    batch = _run(tmp_path, FakeClient(_answer(GOOD)), [_call(0)], judge)
    assert batch.done[0].verdict == "accepted" and len(judge.seen) == 1


def test_a_hostile_answer_replays_as_it_was_judged(tmp_path: Path) -> None:
    calls = [_call(number) for number in range(3)]
    client = FakeClient(_answer(GOOD + GOOD), _answer(GOOD), _answer(None, refusal="no"))
    live = _run(tmp_path, client, calls)
    replayed = _runner(None, store=_reader(tmp_path)).run(calls, Spy(), spent=0)
    assert [item.verdict for item in replayed.done] == ["refused", "accepted", "refused"]
    assert replayed.tick_calls() == live.tick_calls()
