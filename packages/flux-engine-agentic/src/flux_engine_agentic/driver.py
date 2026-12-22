# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The driver a model-assisted clone asks for its calls, one tick at a time (ADR 0044 sections 1 and 4).

:class:`SkillDriver` is the package's side of :class:`flux_engine.clone.calls.CadenceDriver`. A
skill states, for each cadence it is due at, the calls it wants (:class:`Draft`: the prompt, the
schema and where the call sits in the cadence's canonical order). The driver adds what every call
shares, which no skill chooses: the seed path ``("sim", sim_id, "agentic", skill, "subject", s,
call)`` with ``call`` the cadence number, the call's seed, the model pin and the window's spend. The
runner then answers them, once each, and the tick's leaf binds the result.

A cadence is a whole number of ticks, ``every`` for each skill, and the calls of every skill due at
a tick are one batch in canonical order. A budget window is ``window_ticks`` ticks; its spend is
the tokens its earlier ticks charged, read from the outcome index, so a resumed clone starts a
window where the crash left it.

The outcome index orders its lines by call, and a call's tick follows from its seed path and its
skill's ``every``: ``held_through`` and ``require_held`` count lines by tick from that, and a line
that belongs to no skill of this clone is refused (``FLX-4120``), since it cannot have been written by
this clone.

The driver changes nothing about the world itself. A skill's drafts read the state through the
tick's kernel, and what its judge makes of an answer reaches the entries log only through the
kernel, which decides it as it decides a person's entry; the driver only records what the runner
finished.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from flux_engine.api.agentic import FLX_4120, FLX_4121
from flux_engine.clone.calls import CallBinding, Kernel, TickCalls
from flux_engine.core.canonical import canonical_bytes, sha256_hex
from flux_engine.core.errors import FluxError
from flux_engine_agentic.chat import build_chat_request
from flux_engine_agentic.outcomes import CallKey, OutcomeStore, StoredOutcome
from flux_engine_agentic.runner import Call, Judgement, Runner, window_charges

__all__ = [
    "Draft",
    "SkillDriver",
    "SkillSpec",
    "default_seed",
]

_SEED_LIMIT = 2**31


def default_seed(seed_path: Sequence[Any]) -> int:
    """A call's seed, 0 to 2^31 - 1: the first four bytes of the SHA-256 of its seed path's canonical JSON.

    The path holds the simulation's id and the cadence, so two calls never share a seed unless they
    are the same call. A caller that has the run's seed tree passes its own draw instead.
    """
    digest = bytes.fromhex(sha256_hex(canonical_bytes(list(seed_path))))
    return int.from_bytes(digest[:4], "big") % _SEED_LIMIT


@dataclass(frozen=True)
class Draft:
    """What a skill states for one call of a cadence: its prompt and schema, and its ordinal.

    ``ordinal`` is the call's place in the cadence's canonical order across every skill due, and
    ``subject`` the number in its seed path (0 for the scenario, an archetype's ordinal for an
    archetype). ``longest`` is the longest ``user`` the same call can have at any cadence, when the
    skill can tell: a clone whose longest request is one no client would send is refused at the
    first cadence, before a request is sent, and never half way.
    """

    ordinal: int
    subject: int
    system: str
    user: str
    schema_name: str
    schema: Mapping[str, Any]
    longest: Optional[str] = None


@dataclass(frozen=True)
class SkillSpec:
    """One skill's schedule: its name, its cadence in ticks, the calls it makes and the judge of its answers.

    ``drafts(cadence, tick, kernel)`` returns exactly ``subjects`` drafts for cadence number
    ``cadence``, due at ``tick``, describing the state through *kernel*. ``judge(call, answer,
    kernel)`` says what became of an answer, proposing its entries through *kernel*.
    ``token_budget`` caps each call and is what each is charged.
    """

    name: str
    every: int
    subjects: int
    token_budget: int
    drafts: Callable[[int, int, Kernel], Sequence[Draft]]
    judge: Callable[[Call, Any, Kernel], Judgement]

    def __post_init__(self) -> None:
        for what, value, least in (("every", self.every, 1), ("subjects", self.subjects, 1)):
            if type(value) is not int or value < least:
                raise FluxError(FLX_4121, f"a skill's {what} is a whole number, {least} or more")
        if not isinstance(self.name, str) or not self.name or not self.name.isprintable():
            raise FluxError(FLX_4121, "a skill's name is printable text")


def _require_room(model: str, skill: SkillSpec, draft: Draft, longest: str) -> None:
    """Refuse (``FLX-4118``) a call whose longest request could not be sent."""
    try:
        build_chat_request(
            model=model,
            system=draft.system,
            user=longest,
            schema_name=draft.schema_name,
            schema=draft.schema,
            max_tokens=skill.token_budget,
            seed=_SEED_LIMIT - 1,
        )
    except FluxError as error:
        raise FluxError(
            error.code,
            f"skill {skill.name!r}, the longest prompt of its call {draft.ordinal}: "
            f"{error.detail}; nothing was sent to a model",
        ) from None


def _bound(store: OutcomeStore, bound: Sequence[CallBinding]) -> List[StoredOutcome]:
    """The stored outcome each of *bound* names, by its key and its digest."""
    held = {item.key_digest: item for item in store}
    found: List[StoredOutcome] = []
    for binding in bound:
        stored = held.get(CallKey.from_document(dict(binding.key)).digest())
        if stored is None or stored.descriptor.digest != binding.outcome:
            raise FluxError(
                FLX_4120,
                "a committed leaf binds a call whose outcome the index does not hold as "
                "bound; nothing was sent to a model",
            )
        found.append(stored)
    return found


class SkillDriver:
    """A :class:`~flux_engine.clone.calls.CadenceDriver` over skills, a runner and an outcome store.

    Build one to record (a :class:`Runner` with a client, and no *store*: :meth:`bind` opens the
    clone's) or to replay (a :class:`Runner` with no client, and a *store* opened as a reader).
    """

    def __init__(
        self,
        *,
        runner: Runner,
        skills: Sequence[SkillSpec],
        sim_id: str,
        model_pin: str,
        model: str,
        window_ticks: int,
        store: Optional[OutcomeStore] = None,
        seed_of: Callable[[Sequence[Any]], int] = default_seed,
    ) -> None:
        names = [skill.name for skill in skills]
        if not skills or len(set(names)) != len(names):
            raise FluxError(FLX_4121, "a driver holds one or more skills, each under its own name")
        if type(window_ticks) is not int or window_ticks < 1:
            raise FluxError(FLX_4121, "a budget window is a whole number of ticks, 1 or more")
        self._runner = runner
        self._skills = tuple(skills)
        self._every: Dict[str, int] = {skill.name: skill.every for skill in skills}
        self._sim_id = sim_id
        self._model_pin = model_pin
        self._model = model
        self._window = window_ticks
        self._seed_of = seed_of
        self._store: Optional[OutcomeStore] = None
        self._charged: Dict[int, int] = {}
        if store is not None:
            self._use(store)

    def _use(self, store: OutcomeStore) -> None:
        self._store = store
        self._runner.attach(store)
        self._charged = window_charges(store, self._tick_of)

    def bind(self, clone_dir: Path) -> None:
        """Open the outcome store of *clone_dir* as a writer, if a store was not given."""
        if self._store is None:
            self._use(OutcomeStore.open(clone_dir, writer=True))

    @property
    def store(self) -> OutcomeStore:
        if self._store is None:
            raise FluxError(FLX_4121, "the driver has no outcome store; bind it to a clone first")
        return self._store

    # -- where a call is due -------------------------------------------------------------------

    def _tick_of(self, stored: StoredOutcome) -> int:
        path = stored.key.seed_path
        every = self._every.get(path[3]) if len(path) == 7 and isinstance(path[3], str) else None
        if (
            every is None
            or path[0] != "sim"
            or path[1] != self._sim_id
            or path[2] != "agentic"
            or path[4] != "subject"
            or type(path[6]) is not int
        ):
            raise FluxError(
                FLX_4120,
                "the outcome index holds a call of no skill of this clone; it was not written by it",
            )
        return path[6] * every + 1

    def _expected_through(self, tick: int) -> int:
        if tick < 1:
            return 0
        return sum(skill.subjects * ((tick - 1) // skill.every + 1) for skill in self._skills)

    # -- CadenceDriver -------------------------------------------------------------------------

    def before_tick(self, tick: int, kernel: Kernel) -> TickCalls:
        due = [skill for skill in self._skills if (tick - 1) % skill.every == 0]
        if not due:
            return TickCalls((), None)
        calls: List[Call] = []
        judges: Dict[str, Callable[[Call, Any, Kernel], Judgement]] = {}
        for skill in due:
            cadence = (tick - 1) // skill.every
            drafts = skill.drafts(cadence, tick, kernel)
            if len(drafts) != skill.subjects:
                raise FluxError(
                    FLX_4121,
                    f"tick {tick}, skill {skill.name!r}: {len(drafts)} calls were stated and the "
                    f"skill makes {skill.subjects} a cadence",
                )
            judges[skill.name] = skill.judge
            for draft in drafts:
                if cadence == 0 and draft.longest is not None:
                    _require_room(self._model, skill, draft, draft.longest)
                path = (
                    "sim",
                    self._sim_id,
                    "agentic",
                    skill.name,
                    "subject",
                    draft.subject,
                    cadence,
                )
                calls.append(
                    Call(
                        skill=skill.name,
                        ordinal=draft.ordinal,
                        tick=tick,
                        seed_path=path,
                        seed=self._seed_of(path),
                        model_pin=self._model_pin,
                        model=self._model,
                        system=draft.system,
                        user=draft.user,
                        schema_name=draft.schema_name,
                        schema=draft.schema,
                        token_budget=skill.token_budget,
                    )
                )
        calls.sort(key=lambda call: call.ordinal)

        def route(call: Call, answer: Any) -> Judgement:
            return judges[call.skill](call, answer, kernel)

        window_start = ((tick - 1) // self._window) * self._window + 1
        spent = sum(self._charged.get(past, 0) for past in range(window_start, tick))
        batch = self._runner.run(calls, route, spent=spent)
        self._charged[tick] = sum(item.stored.charged for item in batch.done)
        return batch.tick_calls()

    def held_through(self, tick: int) -> int:
        return sum(1 for stored in self.store if self._tick_of(stored) <= tick)

    def require_held(self, tick: int) -> None:
        held, wanted = self.held_through(tick), self._expected_through(tick)
        if held != wanted:
            raise FluxError(
                FLX_4120,
                f"the outcome index holds {held} outcomes for calls due by tick {tick} and the "
                f"clone's skills make {wanted}; nothing was sent to a model",
            )
        self._runner.seal(tick)

    def require_bound(self, bound: Sequence[CallBinding], tick: int) -> None:
        found = _bound(self.store, bound)
        distinct = {item.key.seed_path for item in found if self._tick_of(item) <= tick}
        wanted = self._expected_through(tick)
        if not len(distinct) == len(found) == wanted:
            raise FluxError(
                FLX_4120,
                f"the leaves through tick {tick} bind {len(found)} calls, {len(distinct)} of them "
                f"distinct and due by it, and the clone's skills make {wanted}; nothing was cut "
                "and nothing was sent to a model",
            )

    def keep_bound(self, bound: Sequence[CallBinding]) -> None:
        self.store.retain([item.key_digest for item in _bound(self.store, bound)])
        self._charged = window_charges(self.store, self._tick_of)
