# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The scenario and archetype skills on a real clone: what reaches the entries log, and what replays (ADR 0044).

The small fleet with two open parameters (the rate of the exponential dwell by model, and the
model's transitions), a model that answers from the schema of each request, and a cadence every
three ticks: calls at ticks 1, 4 and 7. The model here never says anything the kernel has not
bounded: what is tested is the order and the place of what it proposes, and that the stored
outcomes alone give the same entries and the same head again.
"""

from __future__ import annotations

import json
import os
import threading
from decimal import Decimal
from fractions import Fraction
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

if not os.environ.get("FLUX_AGENTIC_INSTALLED"):
    pytest.importorskip("flux_engine_agentic")

from flux_engine.api.clone import CloneBadge  # noqa: E402
from flux_engine.clone import leaf as leaf_mod  # noqa: E402
from flux_engine.clone import replay_clone, resume_clone, start_clone, verify_clone  # noqa: E402
from flux_engine.clone.badge import badge_for  # noqa: E402
from flux_engine.clone.directory import CloneDirectory  # noqa: E402
from flux_engine.clone.entries import ENTRIES_FILE, digest_of, entry_from_line  # noqa: E402
from flux_engine.clone.run import CloneUsageError, add_entry  # noqa: E402
from flux_engine.clone.tilt import row_divergence  # noqa: E402
from flux_engine.core.errors import FluxError  # noqa: E402
from flux_engine_agentic.client import ModelClient  # noqa: E402
from flux_engine_agentic.endpoint import parse_endpoint  # noqa: E402
from flux_engine_agentic.outcomes import OutcomeStore  # noqa: E402
from tests.agentic._scenario import (  # noqa: E402
    DWELL,
    Down,
    Scripted,
    decimals,
    drift,
    gentle,
    keep,
    open_simulation,
    opened,
    push,
    skills_driver,
    stumble,
)
from tests.clone._recorded import HISTORY, NAMESPACE, Recorded, build, tracked_model  # noqa: E402
from tests.clone.test_entries import _leaves, _streams  # noqa: E402

pytestmark = pytest.mark.integration


recorded = pytest.fixture(scope="module", name="recorded")(opened)


def _start(held: Recorded, where: Path, driver: Any, ticks: int = 7) -> Any:
    return start_clone(
        held.bundle,
        run_id=held.run_id,
        state_dir=held.state,
        clone_dir=where,
        ticks=ticks,
        agentic=driver,
    )


def _entries(where: Path) -> List[Dict[str, Any]]:
    path = where / ENTRIES_FILE
    return [json.loads(line) for line in path.read_bytes().splitlines()] if path.exists() else []


def _verdicts(where: Path) -> Dict[int, List[str]]:
    found: Dict[int, List[str]] = {}
    for tick, leaf in enumerate(_leaves(where)[1:], start=1):
        called = leaf_mod.tick_calls_of(leaf)
        assert called is not None
        if called.calls:
            found[tick] = [call.verdict for call in called.calls]
    return found


def _replay(held: Recorded, where: Path, head: str, through: int = 7, **options: Any) -> str:
    store = OutcomeStore.open(where, writer=False)
    return replay_clone(
        held.bundle,
        run_id=held.run_id,
        state_dir=held.state,
        through=through,
        assert_head=head,
        entries=(where / ENTRIES_FILE) if (where / ENTRIES_FILE).exists() else None,
        agentic=skills_driver(None, store=store, **options),
    )


@pytest.fixture(scope="module")
def gentle_clone(recorded: Recorded, tmp_path_factory: pytest.TempPathFactory) -> Path:
    where = tmp_path_factory.mktemp("gentle") / "clone"
    client = Scripted(gentle)
    _start(recorded, where, skills_driver(client))
    assert len(client.asked) == 6
    return where


@pytest.fixture(scope="module")
def plain(recorded: Recorded, tmp_path_factory: pytest.TempPathFactory) -> Path:
    where = tmp_path_factory.mktemp("plain") / "clone"
    start_clone(
        recorded.bundle, run_id=recorded.run_id, state_dir=recorded.state, clone_dir=where, ticks=7
    )
    return where


# -- what reaches the log ------------------------------------------------------------------------


def test_accepted_proposals_reach_the_log_in_canonical_order_from_the_cadence_tick(
    gentle_clone: Path,
) -> None:
    entries = _entries(gentle_clone)
    # The scenario's six entries (three groups of the rate, three rows) and then the archetype's
    # three, each from the tick of the cadence it was asked at, and seq as the kernel numbered them.
    assert [item["author"] for item in entries] == ["scenario"] * 6 + ["archetype"] * 3
    assert [item["seq"] for item in entries] == list(range(1, 10))
    assert {item["from"] for item in entries} == {1}
    assert [item["parameter"].rsplit(".", 2)[-2] for item in entries[:3]] == ["dwell"] * 3
    for item in entries:
        assert entry_from_line(json.dumps(item, sort_keys=True, separators=(",", ":")).encode())
    # The cadences at ticks 4 and 7 asked the same questions, got the same answers, and changed nothing.
    assert {tick for tick in _verdicts(gentle_clone)} == {1, 4, 7}
    assert _verdicts(gentle_clone)[1] == ["accepted", "accepted"]


def test_the_leaf_of_the_tick_binds_the_digest_of_the_entries_taken_at_it(
    gentle_clone: Path,
) -> None:
    lines = (gentle_clone / ENTRIES_FILE).read_bytes().splitlines()
    leaves = _leaves(gentle_clone)
    assert leaves[1]["entries"] == digest_of(lines)
    assert [leaf.get("entries") is not None for leaf in leaves[1:]] == [True] + [False] * 6
    # A leaf binds one call per skill and the digest of the tick's decisions.
    for tick in (1, 4, 7):
        called = leaf_mod.tick_calls_of(leaves[tick])
        assert called is not None and len(called.calls) == 2 and called.decisions is not None
        assert [call.produced is not None for call in called.calls] == [True, True]


def test_a_replay_with_no_model_gives_the_head_and_writes_nothing(
    recorded: Recorded, gentle_clone: Path
) -> None:
    with CloneDirectory.open(gentle_clone) as directory:
        head = directory.head()
    before = (gentle_clone / ENTRIES_FILE).read_bytes()
    assert _replay(recorded, gentle_clone, head) == head
    assert (gentle_clone / ENTRIES_FILE).read_bytes() == before
    # Through an earlier tick, too: the entries of the cadence at tick 1 are in every prefix.
    with CloneDirectory.open(gentle_clone) as directory:
        mid = leaf_mod.head(directory.leaves()[:5])
    assert _replay(recorded, gentle_clone, mid, through=4) == mid


def test_a_replay_that_would_have_to_write_an_entry_is_refused(
    recorded: Recorded, gentle_clone: Path, tmp_path: Path
) -> None:
    with CloneDirectory.open(gentle_clone) as directory:
        head = directory.head()
    store = OutcomeStore.open(gentle_clone, writer=False)
    with pytest.raises(FluxError) as caught:
        replay_clone(
            recorded.bundle,
            run_id=recorded.run_id,
            state_dir=recorded.state,
            through=7,
            assert_head=head,
            agentic=skills_driver(None, store=store),
        )
    assert caught.value.code.code == "FLX-4123"
    assert "tick 1" in caught.value.detail and "sha256:" in caught.value.detail


def test_a_log_that_holds_an_entry_the_outcomes_do_not_yield_is_refused(
    recorded: Recorded, gentle_clone: Path, tmp_path: Path
) -> None:
    where = tmp_path / "extra"
    where.mkdir()
    lines = (gentle_clone / ENTRIES_FILE).read_bytes().splitlines()
    mutated = json.loads(lines[0])
    mutated["value"] = 1200
    (where / ENTRIES_FILE).write_bytes(
        b"\n".join(
            [json.dumps(mutated, sort_keys=True, separators=(",", ":")).encode()] + lines[1:]
        )
        + b"\n"
    )
    with CloneDirectory.open(gentle_clone) as directory:
        head = directory.head()
    store = OutcomeStore.open(gentle_clone, writer=False)
    with pytest.raises(FluxError) as caught:
        replay_clone(
            recorded.bundle,
            run_id=recorded.run_id,
            state_dir=recorded.state,
            through=7,
            assert_head=head,
            entries=where / ENTRIES_FILE,
            agentic=skills_driver(None, store=store),
        )
    assert caught.value.code.code == "FLX-4123"
    assert "entry 1" in caught.value.detail

    # One more entry of a model than the outcomes of its tick yield is refused once they are judged.
    more = tmp_path / "more"
    more.mkdir()
    added = {**json.loads(lines[-1]), "seq": len(lines) + 1, "from": 7}
    (more / ENTRIES_FILE).write_bytes(
        b"\n".join([*lines, json.dumps(added, sort_keys=True, separators=(",", ":")).encode()])
        + b"\n"
    )
    with pytest.raises(FluxError, match="tick 7, entry 10: .* do not yield") as caught:
        replay_clone(
            recorded.bundle,
            run_id=recorded.run_id,
            state_dir=recorded.state,
            through=7,
            assert_head=head,
            entries=more / ENTRIES_FILE,
            agentic=skills_driver(None, store=store),
        )
    assert caught.value.code.code == "FLX-4123"

    # A log that lacks entries the outcomes yield: a replay writes none.
    fewer = tmp_path / "fewer"
    fewer.mkdir()
    (fewer / ENTRIES_FILE).write_bytes(b"\n".join(lines[:5]) + b"\n")
    with pytest.raises(FluxError) as caught:
        replay_clone(
            recorded.bundle,
            run_id=recorded.run_id,
            state_dir=recorded.state,
            through=7,
            assert_head=head,
            entries=fewer / ENTRIES_FILE,
            agentic=skills_driver(None, store=store),
        )
    assert caught.value.code.code == "FLX-4123"


# -- what the kernel decides --------------------------------------------------------------------------


def test_a_bold_answer_is_taken_only_as_far_as_the_caps_allow(
    recorded: Recorded, tmp_path: Path
) -> None:
    where = tmp_path / "bold"
    _start(recorded, where, skills_driver(Scripted(push)), ticks=2)
    entries = _entries(where)
    dwell = [item for item in entries if item["parameter"].endswith("dwell.rate")]
    rows = [item for item in entries if item["parameter"].endswith("transitions.model")]
    # klPerWindow 2: the top of the range, ln 3 = 1.0986 nats, fits for one group and not for two.
    assert [item["value"] for item in dwell] == [3000]
    # A cap of 0.2 nats a step: a row that all but names one state is pulled back inside it.
    assert rows
    for item in rows:
        shares = dict(item["value"])
        assert sum(shares.values()) == 1_000_000
        uniform = {state: Fraction(1) for state in shares}
        assert row_divergence(shares, uniform) <= Decimal("0.2")
    assert _verdicts(where)[1] == ["pulledBack", "pulledBack"]
    # The call's last rates were refused, and the replay refuses them again and gives the head.
    head = CloneDirectory.open(where).head()
    assert _replay(recorded, where, head, through=2) == head


def test_a_tick_whose_last_proposals_are_refused_replays_and_regenerates_with_later_entries_in_the_log(
    recorded: Recorded, tmp_path: Path
) -> None:
    where = tmp_path / "stumble"
    _start(recorded, where, skills_driver(Scripted(stumble), archetypes=False))
    entries = _entries(where)
    # Tick 1 takes one rate and refuses the last two, tick 4 refuses all it proposes, tick 7 is taken.
    assert [item["from"] for item in entries][:2] == [1, 7]
    assert _verdicts(where) == {1: ["accepted"], 4: ["refused"], 7: ["accepted"]}
    head = CloneDirectory.open(where).head()
    log = (where / ENTRIES_FILE).read_bytes()
    assert _replay(recorded, where, head, archetypes=False) == head
    for from_genesis in (False, True):
        report = resume_clone(
            where,
            from_genesis=from_genesis,
            ticks=0,
            agentic=skills_driver(Scripted(stumble), archetypes=False),
        )
        assert report.head == head
    assert (where / ENTRIES_FILE).read_bytes() == log


def test_a_whole_number_written_as_a_decimal_is_a_failed_check_and_the_clone_goes_on(
    recorded: Recorded, plain: Path, tmp_path: Path
) -> None:
    where = tmp_path / "decimals"
    _start(recorded, where, skills_driver(Scripted(decimals)), ticks=4)
    assert _entries(where) == []
    assert _verdicts(where) == {1: ["refused"] * 2, 4: ["refused"] * 2}
    assert all(_streams(where, tick) == _streams(plain, tick) for tick in range(1, 5))
    head = CloneDirectory.open(where).head()
    assert _replay(recorded, where, head, through=4) == head


def test_a_model_that_does_not_answer_leaves_the_law_alone_and_every_row_as_it_was(
    recorded: Recorded, plain: Path, tmp_path: Path
) -> None:
    where = tmp_path / "down"
    _start(recorded, where, skills_driver(Down()))
    assert _entries(where) == [] and not (where / ENTRIES_FILE).exists()
    assert _verdicts(where) == {1: ["fallback"] * 2, 4: ["fallback"] * 2, 7: ["fallback"] * 2}
    # With every proposal refused or never made, the streams are the deterministic mode's.
    assert all(_streams(where, tick) == _streams(plain, tick) for tick in range(1, 8))
    head = CloneDirectory.open(where).head()
    assert _replay(recorded, where, head) == head


def test_an_answer_that_changes_nothing_writes_no_entry_and_leaves_the_streams_alone(
    recorded: Recorded, plain: Path, tmp_path: Path
) -> None:
    where = tmp_path / "keep"
    _start(recorded, where, skills_driver(Scripted(keep)))
    assert _entries(where) == []
    assert _verdicts(where)[1] == ["accepted", "accepted"]
    assert all(_streams(where, tick) == _streams(plain, tick) for tick in range(1, 8))


def test_an_archetype_that_names_every_group_and_parameter_is_refused_and_changes_nothing(
    recorded: Recorded, plain: Path, tmp_path: Path
) -> None:
    where = tmp_path / "wide"
    # Every slot of the schema is answered, and so are slots the call does not have.
    extra = {f"s{place}": 1100 for place in range(3, 40)}
    extra.update({"s99": {"t0": 1}, "t0": 5})
    _start(recorded, where, skills_driver(Scripted(gentle, extra=extra), scenario=False))
    assert _entries(where) == []
    assert _verdicts(where) == {1: ["refused"], 4: ["refused"], 7: ["refused"]}
    assert all(_streams(where, tick) == _streams(plain, tick) for tick in range(1, 8))
    head = CloneDirectory.open(where).head()
    assert _replay(recorded, where, head, scenario=False) == head


def test_the_notes_reach_only_the_scenario_call(recorded: Recorded, tmp_path: Path) -> None:
    client = Scripted(keep)
    _start(recorded, tmp_path / "notes", skills_driver(client, notes="a very cold winter"), ticks=1)
    prompts = {
        body["response_format"]["json_schema"]["name"]: json.loads(body["messages"][1]["content"])
        for body in client.asked
    }
    assert prompts["scenario_entries"]["notes"] == "a very cold winter"
    assert "notes" not in prompts["archetype_entries"]
    # What a prompt holds: counts by level, slots, bounds. No row, no key.
    for document in prompts.values():
        assert set(document) <= {"cadence", "counts", "notes", "skill", "slots", "tick"}
        for columns in document["counts"].values():
            assert set(columns) == {"model"} and set(columns["model"]) == {"levels"}
        text = json.dumps(document)
        assert "vehicle_id" not in text and "vehicle_sk" not in text


# -- resume and the evidence ----------------------------------------------------------------------------


def test_a_resumed_clone_has_the_head_and_the_log_of_an_uninterrupted_one(
    recorded: Recorded, gentle_clone: Path, tmp_path: Path
) -> None:
    where = tmp_path / "split"
    client = Scripted(gentle)
    _start(recorded, where, skills_driver(client), ticks=3)
    resume_clone(where, ticks=2, agentic=skills_driver(client))
    resume_clone(where, ticks=2, agentic=skills_driver(client))
    resume_clone(where, from_genesis=True, ticks=0, agentic=skills_driver(client))
    assert len(client.asked) == 6
    assert CloneDirectory.open(where).leaves() == CloneDirectory.open(gentle_clone).leaves()
    assert (where / ENTRIES_FILE).read_bytes() == (gentle_clone / ENTRIES_FILE).read_bytes()


def test_verify_refuses_a_clone_with_entries_of_a_model_and_its_badge_claims_no_check(
    gentle_clone: Path,
) -> None:
    with pytest.raises(FluxError) as caught:
        verify_clone(gentle_clone)
    assert caught.value.code.code == "FLX-4122"
    badge = badge_for(gentle_clone)
    assert isinstance(badge, CloneBadge)
    # The fleet pins no profile: the badge speaks for the run's numbers and for nothing of the clone.
    # Only a full verify gives "verified", and that is what is refused above.
    assert badge.text == "declared numbers only"


# -- what a replay rebuilds, and what a prompt never holds -----------------------------------------------


def test_a_replay_rebuilds_the_prompt_digest_of_every_call(
    recorded: Recorded, gentle_clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine_agentic import runner as runner_mod

    seen: List[str] = []
    real = runner_mod.build_chat_request

    def spy(**arguments: Any) -> Any:
        request = real(**arguments)
        seen.append(request.digest)
        return request

    monkeypatch.setattr(runner_mod, "build_chat_request", spy)
    with CloneDirectory.open(gentle_clone) as directory:
        head = directory.head()
    assert _replay(recorded, gentle_clone, head) == head
    stored = [item.key.prompt_digest for item in OutcomeStore.open(gentle_clone, writer=False)]
    # Six calls, at ticks 1, 4 and 7, each rebuilt to the digest its stored outcome is keyed by.
    assert len(stored) == 6 and seen == stored


CANARY = "CANARY-6e2f1d90"
#: The bundle's statistics, each with digits nothing else in the fleet has: a transition weight and
#: what is left of its row, a count of rows, and the rate of the dwell as its mean in days.
WEIGHT, OTHER, ROWS, MEAN = "0.487131", "0.512869", 211, "23.7319"


def _canaried(document: Dict[str, Any]) -> None:
    open_simulation(document)
    document["metadata"]["owner"]["team"] = CANARY
    flux = document["extensions"][NAMESPACE]
    flux["emits"][HISTORY]["rows"] = ROWS
    flux["history"][0]["tracked"][0]["transitions"]["sedan"] = {"van": WEIGHT, "truck": OTHER}


def test_no_statistic_of_the_bundle_and_no_field_outside_the_contract_reaches_a_prompt(
    tmp_path: Path,
) -> None:
    block = {"histories": [{"emit": HISTORY, "dwell": {"mean": MEAN, "open": "0.1"}}]}
    held = build(tmp_path / "canary", simulation=_canaried, block=block, **tracked_model())
    written = (held.bundle / "simulation.flux.yml").read_text("utf-8")
    assert all(str(marker) in written for marker in (CANARY, WEIGHT, OTHER, ROWS, MEAN))
    client = Scripted(push)
    where = tmp_path / "clone"
    _start(held, where, skills_driver(client, notes="the winter"), ticks=4)
    assert len(client.asked) == 4
    # Tick 1 left rows in force that the kernel pulled back, which it works out from the bundle's.
    pulled = [item["value"] for item in _entries(where) if isinstance(item["value"], dict)]
    assert pulled and _verdicts(where)[1] == ["pulledBack", "pulledBack"]
    weights = {str(weight) for row in pulled for weight in row.values()}
    digits = {marker.replace(".", "").lstrip("0") for marker in (WEIGHT, OTHER, MEAN)}
    for body in client.asked:
        sent = json.dumps(body)
        for marker in {CANARY, WEIGHT, OTHER, MEAN, str(ROWS)} | digits | weights:
            assert marker not in sent, marker


# -- a server that will not read a prompt ------------------------------------------------------------------


class _Short(BaseHTTPRequestHandler):
    """A server with a small context: 400 for a request over 5,000 bytes, else the script's answer."""

    model = Scripted(gentle)
    refused = 0

    def do_POST(self) -> None:  # noqa: N802 - the name http.server looks for
        body = self.rfile.read(int(self.headers["Content-Length"]))
        status, reply = 400, b'{"error":{"type":"exceed_context_size_error"}}'
        if len(body) <= 5000:
            given = self.model.call(SimpleNamespace(body=body), prompt_digest="", deadline=1.0)
            status, reply = 200, given.raw
        else:
            type(self).refused += 1
        self.send_response(status)
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass


def test_a_prompt_the_server_refuses_as_too_long_is_an_outcome_and_the_clone_goes_on(
    recorded: Recorded, tmp_path: Path
) -> None:
    where = tmp_path / "short"
    notes = "a cold winter. " * 260
    with ThreadingHTTPServer(("127.0.0.1", 0), _Short) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        client = ModelClient(parse_endpoint(f"http://127.0.0.1:{server.server_address[1]}"))
        _start(recorded, where, skills_driver(client, notes=notes))
        server.shutdown()
    # Every scenario call was refused and recorded; the archetype's shorter ones were answered.
    assert _Short.refused == 3
    kinds = [item.kind for item in OutcomeStore.open(where, writer=False)]
    assert kinds == ["transportError", "answer"] * 3
    assert _verdicts(where) == {tick: ["fallback", "accepted"] for tick in (1, 4, 7)}
    assert {item["author"] for item in _entries(where)} == {"archetype"}
    head = CloneDirectory.open(where).head()
    assert _replay(recorded, where, head, notes=notes) == head


class _Two:
    """A model that answers the scenario one way and the archetype another, the same at every cadence."""

    def __init__(self, scenario: Any, archetype: Any) -> None:
        self.models = {
            "scenario_entries": Scripted(scenario),
            "archetype_entries": Scripted(archetype),
        }

    def call(self, request: Any, **options: Any) -> Any:
        name = json.loads(request.body)["response_format"]["json_schema"]["name"]
        return self.models[name].call(request, **options)


def _leaning(first: int, second: int) -> Any:
    def pick(name: str, node: Dict[str, Any], index: int, cadence: int) -> Any:
        if node["type"] == "integer":
            return 1000
        return dict(zip(sorted(node["properties"]), (first, second), strict=True))

    return pick


@pytest.mark.parametrize("weight", [300, 1000], ids=["inside the cap", "pulled back"])
def test_two_skills_that_repeat_their_answers_for_one_group_do_not_take_turns(
    recorded: Recorded, tmp_path: Path, weight: int
) -> None:
    where = tmp_path / "turns"
    least = 250 if weight == 300 else 1
    client = _Two(_leaning(weight, least), _leaning(least, weight))
    _start(recorded, where, skills_driver(client), ticks=8)
    entries = _entries(where)
    # Tick 1 writes both, and the scenario's rows are in force. At ticks 4 and 7 the scenario keeps
    # them, and the archetype's rows, which are not the ones in force, do not take their place.
    assert [(item["from"], item["author"]) for item in entries] == (
        [(1, "scenario")] * 3 + [(1, "archetype")] * 3
    )
    assert entries[0]["value"] != entries[3]["value"]
    first = _verdicts(where)[1][0]
    assert _verdicts(where) == {
        1: [first, first],
        4: [first, "refused"],
        7: [first, "refused"],
    }
    head = CloneDirectory.open(where).head()
    assert _replay(recorded, where, head, through=8) == head


# -- a clone that asks a model, without its skills -------------------------------------------------------


def test_a_clone_that_asks_a_model_is_not_stepped_without_its_skills(
    recorded: Recorded, tmp_path: Path
) -> None:
    where = tmp_path / "bare"
    _start(recorded, where, skills_driver(Scripted(gentle)), ticks=2)
    leaves = CloneDirectory.open(where).leaves()
    for options in ({"ticks": 1}, {"from_genesis": True, "ticks": 1}):
        with pytest.raises(FluxError) as caught:
            resume_clone(where, **options)  # type: ignore[arg-type]
        assert caught.value.code.code == "FLX-4122"
    assert CloneDirectory.open(where).leaves() == leaves


def test_a_clone_cut_off_in_its_first_call_is_known_to_ask_a_model(
    recorded: Recorded, tmp_path: Path
) -> None:
    class Cut:
        def call(self, request: Any, **options: Any) -> Any:
            raise KeyboardInterrupt

    where = tmp_path / "cut"
    with pytest.raises(KeyboardInterrupt):
        _start(recorded, where, skills_driver(Cut()), ticks=2)
    assert not (where / "outcomes.ndjson").exists()
    with pytest.raises(FluxError) as caught:
        resume_clone(where, ticks=1)
    assert caught.value.code.code == "FLX-4122"
    with pytest.raises(CloneUsageError):
        add_entry(where, DWELL, {"model": "van"}, 1500, author="scenario")
    assert resume_clone(where, ticks=1, agentic=skills_driver(Scripted(gentle))).tick == 1


def test_only_a_persons_entry_is_added_to_a_clone_that_asks_a_model(
    recorded: Recorded, tmp_path: Path
) -> None:
    where = tmp_path / "authors"
    _start(recorded, where, skills_driver(Scripted(gentle)), ticks=2)
    before = (where / ENTRIES_FILE).read_bytes()
    for author in ("scenario", "archetype"):
        with pytest.raises(CloneUsageError, match="add it as a person"):
            add_entry(where, DWELL, {"model": "van"}, 1500, author=author)
    assert (where / ENTRIES_FILE).read_bytes() == before
    assert add_entry(where, DWELL, {"model": "van"}, 1500).verdict.accepted


# -- what a refused resume leaves -----------------------------------------------------------------------------


def test_a_committed_tick_whose_entries_the_log_lost_is_refused_and_not_written_again(
    recorded: Recorded, tmp_path: Path
) -> None:
    where = tmp_path / "lost"
    _start(recorded, where, skills_driver(Scripted(drift)))
    lines = (where / ENTRIES_FILE).read_bytes().splitlines(keepends=True)
    assert json.loads(lines[-1])["from"] == 7
    (where / ENTRIES_FILE).write_bytes(b"".join(lines[:-1]))
    with pytest.raises(FluxError) as caught:
        resume_clone(where, from_genesis=True, ticks=1, agentic=skills_driver(Scripted(drift)))
    assert caught.value.code.code == "FLX-4123"
    assert (where / ENTRIES_FILE).read_bytes() == b"".join(lines[:-1])
