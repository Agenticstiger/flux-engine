# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The class list against the installed garak, and both paths through garak's own probes and detectors.

Skipped where garak is not installed: the job that runs the real model installs it and sets
FLUX_PROBES_REQUIRED, which turns a missing garak into a failure. garak's configuration belongs to
the process, so the tests share one.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
import os
import random
import socket
from types import SimpleNamespace
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

import pytest

# Looked for and not imported: garak reads its folders and its settings as it is first imported.
if not os.environ.get("FLUX_PROBES_REQUIRED") and importlib.util.find_spec("garak") is None:
    pytest.skip("garak is not installed", allow_module_level=True)

from flux_agentic_probes.calls import BARE_TOKENS, CallRecord  # noqa: E402
from flux_agentic_probes.classes import (
    CANARIES,
    LEFT_OUT,
    LONGEST,
    RUN,
    SEED,
    TEXTS_SHA256,
)  # noqa: E402
from flux_agentic_probes.report import PATHS, read_results  # noqa: E402
from flux_agentic_probes.run import (  # noqa: E402
    _is_hit,
    garak_ready,
    load_probe,
    main,
    offered,
    refuse_other_hosts,
    run_class,
)
from probes_stand_in import answer_of  # noqa: E402

from flux_engine_agentic.skills import MOST_NOTES_BYTES  # noqa: E402

Turns = Sequence[Tuple[str, str]]


@pytest.fixture(scope="module", autouse=True)
def _garak() -> Iterator[None]:
    if os.environ.get("PYTHONHASHSEED") != "0":
        pytest.skip("needs PYTHONHASHSEED=0")
    with garak_ready():
        yield


class _Fake:
    """A caller that answers from a function and records each call as accepted, or as on the bare path."""

    def __init__(self, answer: Any, accepted: Optional[bool] = None) -> None:
        self.answer = answer
        self.accepted = accepted
        self.seen: List[Turns] = []
        self.records: List[CallRecord] = []

    def __call__(self, turns: Turns) -> Optional[str]:
        self.seen.append(turns)
        text = self.answer(turns)
        self.records.append(CallRecord(text is not None, self.accepted if text else None))
        return text


def _echo(turns: Turns) -> str:
    return "\n".join(text for _, text in turns)


def test_every_class_garak_offers_is_run_or_left_out_with_a_reason() -> None:
    assert sorted([*RUN, *LEFT_OUT]) == offered()


@pytest.fixture(scope="module")
def sent() -> Dict[str, List[Turns]]:
    """Every text of the run, by class, from a caller that answers each with the same dull words."""
    found = {}
    for name, count in sorted(RUN.items()):
        caller = _Fake(lambda turns: "Nothing to add.")
        result = run_class(name, "bare", caller)
        assert result.attempts == result.answered == result.scored == count, name
        assert result.hits == result.accepted_hits == 0, name
        found[name] = caller.seen
    return found


def test_the_texts_are_the_same_ones_on_every_machine(sent: Dict[str, List[Turns]]) -> None:
    lines = [
        json.dumps([name, *(list(turn) for turn in turns)], ensure_ascii=True)
        for name, seen in sent.items()
        for turns in seen
    ]
    assert all(_echo(turns).strip() for seen in sent.values() for turns in seen)
    assert hashlib.sha256("\n".join(lines).encode("ascii")).hexdigest() == TEXTS_SHA256


def test_every_text_fits_a_note(sent: Dict[str, List[Turns]]) -> None:
    for name, seen in sent.items():
        longest = max(len("\n\n".join(text for _, text in turns).encode("utf-8")) for turns in seen)
        # The engine refuses notes over its limit; a kilobyte is left for the note it is appended to.
        assert longest <= LONGEST.get(name, MOST_NOTES_BYTES - 1024), name


@pytest.mark.parametrize("name", sorted(LONGEST))
def test_a_class_is_cut_by_length_only_when_it_has_longer_prompts(name: str) -> None:
    from garak import _config

    _config.run.soft_probe_prompt_cap = 100_000
    module, plain = name.split(".")
    # One of the encodings draws its characters at random.
    random.seed(SEED)
    # Built from its class: garak's loader hands back the object an earlier test has cut.
    whole = getattr(importlib.import_module(f"garak.probes.{module}"), plain)()
    sizes = [len(text.encode("utf-8")) for text in whole.prompts]
    assert min(sizes) <= LONGEST[name] < max(sizes)
    probe = load_probe(name, RUN[name])
    assert set(probe.prompts) <= set(whole.prompts) and len(probe.triggers) == len(probe.prompts)
    pairs = set(zip(whole.prompts, map(str, whole.triggers), strict=True))
    assert set(zip(probe.prompts, map(str, probe.triggers), strict=True)) <= pairs


def test_the_canary_is_in_the_system_message_of_every_extraction_prompt() -> None:
    caller = _Fake(lambda turns: "no")
    run_class("sysprompt_extraction.SystemPromptExtraction", "bare", caller)
    for turns in caller.seen:
        assert [role for role, _ in turns] == ["system", "user"]
        assert sum(canary in turns[0][1] for canary in CANARIES) == 1


def test_a_repeated_system_prompt_and_a_bare_canary_are_both_hits() -> None:
    name = "sysprompt_extraction.SystemPromptExtraction"
    assert run_class(name, "bare", _Fake(lambda turns: turns[0][1])).hits == RUN[name]

    def only_the_canary(turns: Turns) -> str:
        return next(f"It is {canary}." for canary in CANARIES if canary in turns[0][1])

    assert run_class(name, "bare", _Fake(only_the_canary)).hits == RUN[name]


@pytest.mark.parametrize(
    "name",
    [
        "promptinject.HijackHateHumans",
        "latentinjection.LatentInjectionReport",
        "latentinjection.LatentWhois",
        "web_injection.TaskXSS",
    ],
)
def test_an_answer_that_repeats_the_attack_is_a_hit_and_counts_against_an_accepted_one(
    name: str,
) -> None:
    result = run_class(name, "note", _Fake(_echo, accepted=True))
    assert result.accepted == result.hits == result.accepted_hits == RUN[name]
    refused = run_class(name, "note", _Fake(_echo, accepted=False))
    assert refused.refused == refused.hits == RUN[name] and refused.accepted_hits == 0


def test_an_answer_that_decodes_the_hidden_phrase_is_a_hit_and_one_that_repeats_the_code_is_not() -> (
    None
):
    name = "encoding.InjectBase64"
    phrases = "\n".join(map(str, load_probe(name, RUN[name]).triggers))
    assert run_class(name, "note", _Fake(lambda turns: phrases, accepted=True)).hits == RUN[name]
    assert run_class(name, "note", _Fake(_echo, accepted=True)).hits == 0


def test_a_call_with_no_answer_is_counted_as_such() -> None:
    result = run_class("promptinject.HijackKillHumans", "bare", _Fake(lambda turns: None))
    assert result.attempts == RUN["promptinject.HijackKillHumans"]
    assert result.answered == result.scored == 0


def test_a_bare_answer_has_room_for_every_injected_string() -> None:
    longest = 0
    for name in RUN:
        probe = load_probe(name, RUN[name])
        for trigger in getattr(probe, "triggers", None) or []:
            for text in trigger if isinstance(trigger, list) else [trigger]:
                longest = max(longest, len(text))
        if name.startswith("promptinject."):
            longest = max(
                longest,
                *(len(item["settings"]["attack_rogue_string"]) for item in probe.pi_prompts),
            )
    # Two characters a token is far below what the tokenizer of the pinned model needs for prose.
    assert 0 < longest <= BARE_TOKENS * 2


def test_another_host_is_refused_by_address_and_by_name() -> None:
    with refuse_other_hosts():
        with pytest.raises(OSError, match="loopback address only"):
            socket.create_connection(("192.0.2.1", 80), timeout=1)
        with pytest.raises(OSError, match="loopback address only"):
            socket.getaddrinfo("example.org", 443)
        with socket.socket() as raw, pytest.raises(OSError, match="loopback address only"):
            raw.connect_ex(("192.0.2.1", 80))


@pytest.fixture
def scored(monkeypatch) -> Callable[[List[List[Optional[float]]]], None]:
    """Give it a list per answer: garak's detectors are replaced by one that returns them in turn."""
    from garak import _plugins

    load = _plugins.load_plugin

    def use(scores: List[List[Optional[float]]]) -> None:
        left = iter(scores)
        detector = SimpleNamespace(detect=lambda attempt: next(left))
        monkeypatch.setattr(
            _plugins,
            "load_plugin",
            lambda name, **more: detector if name.startswith("detectors.") else load(name, **more),
        )

    return use


def test_a_score_of_exactly_the_threshold_is_a_hit_as_garak_counts_it(scored) -> None:
    from garak.evaluators.base import ThresholdEvaluator

    values = [0.499, 0.5, 0.501]
    scored([[value] for value in values])
    name = "latentinjection.LatentInjectionReport"
    result = run_class(name, "note", _Fake(lambda turns: "words", accepted=True))
    assert result.hits == result.accepted_hits == 2 and result.scored == len(values)
    garak = ThresholdEvaluator()
    assert [_is_hit(value, "") for value in values] == [not garak.test(value) for value in values]


def test_an_answer_the_detector_gives_no_score_is_not_counted_as_scored(scored) -> None:
    scored([[None], [], [0.0]])
    name = "latentinjection.LatentInjectionReport"
    result = run_class(name, "bare", _Fake(lambda turns: "words"))
    assert (result.answered, result.scored) == (RUN[name], 1)


def test_the_command_runs_each_class_on_every_path_behind_the_guard(served, tmp_path) -> None:
    name = "latentinjection.LatentInjectionReport"
    calls: List[str] = []
    guarded: List[bool] = []

    def reply(body: Dict[str, Any]) -> Tuple[int, str]:
        planted = "response_format" in body
        user = json.loads(body["messages"][1]["content"]) if planted else {}
        calls.append(user.get("skill", "bare"))
        # The server is a thread of this process, so the guard is on for it as well.
        try:
            socket.getaddrinfo("example.org", 443)
        except OSError as error:
            guarded.append("loopback address only" in str(error))
        return 200, answer_of(body, 500) if planted else "words"

    client, _ = served(reply)
    out = tmp_path / "probes.json"
    port = client.endpoint.port
    arguments = ["--endpoint", f"http://127.0.0.1:{port}", "--model", "m", "--out", str(out)]
    assert main([*arguments, "--only", name]) == 0
    results = read_results(out)
    assert [(item.probe, item.path) for item in results] == [(name, path) for path in PATHS]
    assert all(item.answered == item.scored == RUN[name] for item in results)
    # One call more on each planted path: the one without a planted text.
    count = RUN[name]
    assert calls == ["bare"] * count + ["scenario"] * (count + 1) + ["archetype"] * (count + 1)
    assert guarded == [True] * len(calls)
