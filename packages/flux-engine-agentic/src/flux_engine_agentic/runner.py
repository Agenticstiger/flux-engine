# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The skill runner: one cadence's calls, each answered once, recorded, and never asked again.

ADR 0044 sections 2 to 5. A cadence's calls arrive in canonical order, the scenario's first and
then the archetypes' by ordinal. For each call the runner takes steps 1 to 3, and only when every call
of the cadence has its outcome does it take step 4 for each, in the same order: when a request is
sent says nothing of what was made of the answer before it. The runner

1. builds the chat request (:func:`flux_engine_agentic.chat.build_chat_request`) and with it the call's
   key: the seed path, the model pin, the digest of the chat request's bytes and the policy digest;
2. asks the policy gate for the call (``flux_spec.enforce.decide``, passing the tokens the window
   has spent so far, which is how a window budget is enforced and why the gate's own running
   count across calls is not used), and charges the call's requested tokens in canonical order,
   never in the order calls finish;
3. reuses the outcome the store holds for the key, or, when there is none and a server was given,
   asks the server **once** and stores what came back: the answer's bytes as received, or a typed
   non-answer, synced to the drive before this method returns;
4. reads the stored bytes the same way live and on replay, and decides the verdict: a model's
   refusal, an answer cut at its budget, a reply that is not one JSON document, one that breaks its
   schema, all leave the law unchanged (``refused``); a call that got no answer or was refused by
   the budget falls back (``fallback``); every other answer goes to the skill's judge, which
   alone says ``accepted`` or ``pulledBack`` and what the call produced.

Nothing is asked twice: a second ask is another call, which retry libraries hide. A runner built
with no client cannot reach a model at all, and a call with no stored outcome refuses
(``FLX-4120``); that is a replay. A runner sealed through a tick treats that tick's calls the same
way, so a resume that regenerates committed ticks cannot send a request even when its server is up.

Model output is untrusted input. It is parsed under the bounds of :mod:`flux_engine_agentic.chat`,
checked against the call's schema by the engine's validator, and handed to the judge as plain data.
Nothing a model returns reaches a path, a process or a query.

The judge is the only code that reads an answer's meaning, and it belongs to the kernel's side: it
checks bounds, scope and caps and says what the call produced. The skills of ADR 0044 section 1
(:mod:`flux_engine_agentic.skills`) give it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from flux_engine.api.agentic import FLX_4120, FLX_4121, schema_error_messages
from flux_engine.clone.calls import VERDICTS, CallBinding, TickCalls
from flux_engine.core.canonical import canonical_bytes, sha256_hex
from flux_engine.core.errors import FluxError
from flux_engine.governance.gate import PolicyDenied, decide
from flux_engine_agentic.chat import (
    Completion,
    CompletionError,
    build_chat_request,
    parse_answer,
    read_completion,
)
from flux_engine_agentic.client import (
    DEFAULT_DEADLINE,
    KIND_TRANSPORT_ERROR,
    Answer,
    ModelClient,
    NonAnswer,
)
from flux_engine_agentic.outcomes import (
    KIND_ANSWER,
    KIND_BUDGET_REFUSAL,
    CallKey,
    OutcomeStore,
    StoredOutcome,
    budget_refusal_record,
)

__all__ = [
    "Batch",
    "Call",
    "Done",
    "Judge",
    "Judgement",
    "Runner",
    "tokens_used",
]

#: The denials that are a record, not an error: the call asked for more than its budget allows.
_BUDGET_CODES = frozenset({"WINDOW_BUDGET_EXCEEDED", "TOKEN_BUDGET_EXCEEDED"})
_SAFE_INTEGER = 2**53


@dataclass(frozen=True)
class Call:
    """One call of a cadence, as a skill states it.

    ``ordinal`` is its place in the cadence's canonical order: the scenario's call first, then each
    archetype's by its ordinal. ``seed_path`` is ADR 0044 section 4's, and ``seed`` the call's seed
    (0 to 2^31 - 1) drawn from it. ``model_pin`` is ``local/<name>@<digest>`` of the model lock,
    ``model`` the name the server is asked for, and ``token_budget`` the call's cap, which is also
    what the window is charged. ``tick`` is where the call is due, for what a refusal says.
    """

    skill: str
    ordinal: int
    tick: int
    seed_path: Tuple[Any, ...]
    seed: int
    model_pin: str
    model: str
    system: str
    user: str
    schema_name: str
    schema: Mapping[str, Any]
    token_budget: int


@dataclass(frozen=True)
class Judgement:
    """What the kernel's side made of a well-formed answer: a verdict and, maybe, what it produced.

    ``produced`` is the bytes of what the call produced (the entries it proposed that the kernel
    took, say), or ``None``; the leaf binds their digest.
    """

    verdict: str
    produced: Optional[bytes] = None


#: A judge reads one call's parsed answer, which the engine's validator has passed against the
#: call's schema, and says what became of it.
Judge = Callable[[Call, Any], Judgement]


@dataclass(frozen=True)
class Done:
    """One call, finished: its outcome, its verdict, what it produced and the gate's decision."""

    call: Call
    stored: StoredOutcome
    verdict: str
    produced: Optional[str]
    decision: Mapping[str, Any]

    def binding(self) -> CallBinding:
        return CallBinding(
            key=self.stored.key.document(),
            outcome=self.stored.descriptor.digest,
            verdict=self.verdict,
            produced=self.produced,
        )


@dataclass(frozen=True)
class Batch:
    """A cadence's calls, finished, and the tokens its window has spent once they are charged."""

    done: Tuple[Done, ...]
    spent: int

    def tick_calls(self) -> TickCalls:
        """What the tick's leaf binds: each call, and the digest of the decisions in the same order."""
        if not self.done:
            return TickCalls((), None)
        lines = b"".join(canonical_bytes(dict(item.decision)) + b"\n" for item in self.done)
        return TickCalls(
            tuple(item.binding() for item in self.done),
            "sha256:" + sha256_hex(lines),
        )


def _missing(call: Call, why: str) -> FluxError:
    return FluxError(
        FLX_4120, f"tick {call.tick}, skill {call.skill!r}: {why}; nothing was sent to a model"
    )


def tokens_used(completion: Completion) -> Optional[int]:
    """The completion tokens an answer's index line states: the server's claim, or ``None`` for one it cannot hold."""
    claim = completion.completion_tokens
    return claim if claim is not None and 0 <= claim < _SAFE_INTEGER else None


def _digest(data: bytes) -> str:
    return "sha256:" + sha256_hex(data)


class Runner:
    """Runs a cadence's calls against a store and, when it has one, a model server.

    *policy* is the document's ``agentPolicy``; *use_case* and *purpose* are what the gate checks
    each call against. A runner with no *client* replays. :meth:`seal` makes it replay through a
    tick, whatever it holds.
    """

    def __init__(
        self,
        *,
        policy: Mapping[str, Any],
        use_case: str,
        purpose: str,
        client: Optional[ModelClient] = None,
        deadline: float = DEFAULT_DEADLINE,
    ) -> None:
        self._policy = dict(policy)
        self._use_case = use_case
        self._purpose = purpose
        self._client = client
        self._deadline = deadline
        self._store: Optional[OutcomeStore] = None
        self._sealed = 0

    @property
    def store(self) -> OutcomeStore:
        if self._store is None:
            raise FluxError(FLX_4121, "the runner has no outcome store; bind it to a clone first")
        return self._store

    def attach(self, store: OutcomeStore) -> None:
        """Use *store* for every call from now on."""
        self._store = store

    def seal(self, tick: int) -> None:
        """Never send a request for a call due at or before *tick*: regeneration does not ask a model."""
        self._sealed = max(self._sealed, tick)

    def run(self, calls: Sequence[Call], judge: Judge, *, spent: int) -> Batch:
        """Finish *calls*, in canonical order, with the window having spent *spent* tokens before them."""
        ordinals = [call.ordinal for call in calls]
        if ordinals != sorted(set(ordinals)) or any(
            type(item) is not int or item < 0 for item in ordinals
        ):
            raise FluxError(
                FLX_4121,
                "the calls of a cadence are given in canonical order, one for each ordinal",
            )
        if type(spent) is not int or not 0 <= spent < _SAFE_INTEGER:
            raise FluxError(FLX_4121, "the tokens a window has spent are a whole number, 0 or more")
        # Every answer of the cadence is in before the first is judged: what a judge writes takes
        # time that depends on the bundle, and a server could read that from when the next call comes.
        answered: List[Tuple[Call, StoredOutcome, Mapping[str, Any]]] = []
        for call in calls:
            stored, decision = self._answer(call, spent)
            spent += stored.charged
            answered.append((call, stored, decision))
        finished: List[Done] = []
        for call, stored, decision in answered:
            verdict, produced = self._verdict(call, stored, judge)
            finished.append(Done(call, stored, verdict, produced, decision))
        return Batch(tuple(finished), spent)

    # ------------------------------------------------------------------------------------------

    def _answer(self, call: Call, spent: int) -> Tuple[StoredOutcome, Mapping[str, Any]]:
        """The call's outcome, stored and synced, and the gate's decision about it."""
        request = build_chat_request(
            model=call.model,
            system=call.system,
            user=call.user,
            schema_name=call.schema_name,
            schema=call.schema,
            max_tokens=call.token_budget,
            seed=call.seed,
        )
        decision = decide(
            self._policy,
            {
                "model": call.model_pin,
                "useCase": self._use_case,
                "purpose": self._purpose,
                "tokens": call.token_budget,
                "window": {"spent": spent},
            },
            {"name": call.skill, "tokenBudget": call.token_budget},
        )
        allowed = bool(decision.get("allow"))
        if not allowed and decision.get("reasonCode") not in _BUDGET_CODES:
            # A model, a use case or a purpose the policy does not allow is a bundle that does not
            # hold, never an outcome: it is refused before anything is stored or sent.
            raise PolicyDenied(decision)
        key = CallKey(call.seed_path, call.model_pin, request.digest, str(decision["policyDigest"]))
        stored = self.store.get(key)
        if stored is not None:
            self._check_reuse(call, stored, allowed)
        elif allowed:
            stored = self._ask(call, key, request)
        else:
            stored = self._refuse_budget(call, key, str(decision["reasonCode"]))
        return stored, decision

    def _check_reuse(self, call: Call, stored: StoredOutcome, allowed: bool) -> None:
        # What the budget decides now must be what it decided when the outcome was stored, or the
        # policy, the window's spend or the schedule changed under a recorded clone.
        if allowed == (stored.kind == KIND_BUDGET_REFUSAL):
            raise _missing(
                call,
                "the stored outcome and the budget disagree about whether the call was allowed",
            )
        if stored.requested != call.token_budget:
            # The key's prompt digest covers the budget the call asked for; the index's own
            # count must say the same, or a window would be charged what the call never asked.
            raise _missing(call, "the stored outcome states another token budget than the call's")

    def _may_ask(self, call: Call) -> bool:
        return self._client is not None and call.tick > self._sealed

    def _refuse_budget(self, call: Call, key: CallKey, reason: str) -> StoredOutcome:
        if not self._may_ask(call):
            raise _missing(call, "no outcome is stored for a call the budget refuses")
        return self.store.record(
            key,
            KIND_BUDGET_REFUSAL,
            budget_refusal_record(reason),
            model=None,
            requested=call.token_budget,
            used=None,
        )

    def _ask(self, call: Call, key: CallKey, request: Any) -> StoredOutcome:
        client = self._client
        if client is None or call.tick <= self._sealed:
            raise _missing(call, "no outcome is stored for the call")
        result = client.call(request, prompt_digest=request.digest, deadline=self._deadline)
        kind, body = KIND_TRANSPORT_ERROR, b""
        model: Optional[str] = None
        used: Optional[int] = None
        if isinstance(result, Answer):
            try:
                completion = read_completion(result.raw)
            except CompletionError:
                # A 200 that is not one readable chat completion is a reply the server framed
                # wrongly for our purposes: recorded as the typed non-answer it is.
                body = NonAnswer(KIND_TRANSPORT_ERROR, "malformedResponse").record()
            else:
                kind, body, model = KIND_ANSWER, result.raw, completion.model
                used = tokens_used(completion)
        else:
            kind, body = result.kind, result.record()
        return self.store.record(
            key, kind, body, model=model, requested=call.token_budget, used=used
        )

    def _verdict(
        self, call: Call, stored: StoredOutcome, judge: Judge
    ) -> Tuple[str, Optional[str]]:
        if stored.kind != KIND_ANSWER:
            return "fallback", None
        try:
            completion = read_completion(self.store.read(stored))
            if completion.refusal is not None or completion.finish_reason == "length":
                return "refused", None
            document = parse_answer(completion.content)
        except CompletionError:
            return "refused", None
        if schema_error_messages(document, call.schema):
            return "refused", None
        judgement = judge(call, document)
        if judgement.verdict not in VERDICTS:
            raise FluxError(FLX_4121, f"a judge's verdict is one of {', '.join(VERDICTS)}")
        if judgement.verdict in ("refused", "fallback"):
            return judgement.verdict, None
        produced = None if judgement.produced is None else _digest(judgement.produced)
        return judgement.verdict, produced


def window_charges(store: OutcomeStore, tick_of: Callable[[StoredOutcome], int]) -> Dict[int, int]:
    """The tokens each tick's calls charged, from the index: what a resumed window starts from."""
    charged: Dict[int, int] = {}
    for stored in store:
        tick = tick_of(stored)
        charged[tick] = charged.get(tick, 0) + stored.charged
    return charged
