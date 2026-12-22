# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A clone whose skills ask a model, recorded, and replayed with no model at all (ADR 0044 sections 4 and 5).

A fake client stands in for the model server: it answers a schema-shaped document that depends on
the chat request's bytes, and counts what it was asked. The skills are the tests' own, with a judge that
takes every well-formed answer. Real HTTP is the package's own tests' business
(``packages/flux-engine-agentic/tests``); what is held here is the clone's: that every outcome is
stored before the tick that rests on it, that a leaf binds it, that a replay, a regeneration and a
resume never call a model, and that an outcome that was changed, deleted or planted is refused or cut.

The tests need ``flux-engine-agentic`` importable; they skip where it is not (``FLUX_AGENTIC_INSTALLED=1``
makes that a failure, as in ``tests/api/test_agentic_loading.py``).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

if not os.environ.get("FLUX_AGENTIC_INSTALLED"):
    pytest.importorskip("flux_engine_agentic")

from flux_engine.clone import leaf as leaf_mod  # noqa: E402
from flux_engine.clone import replay_clone, resume_clone, start_clone  # noqa: E402
from flux_engine.clone.directory import CloneDirectory  # noqa: E402
from flux_engine.clone.verify import asks_a_model  # noqa: E402
from flux_engine.core.errors import FluxError  # noqa: E402
from flux_engine_agentic.driver import SkillDriver  # noqa: E402
from flux_engine_agentic.outcomes import INDEX_FILE, OutcomeStore  # noqa: E402
from tests.agentic._skills import FakeClient, NoClient  # noqa: E402
from tests.agentic._skills import driver as _driver  # noqa: E402
from tests.clone._recorded import Recorded, build  # noqa: E402

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Recorded:
    return build(tmp_path_factory.mktemp("recorded"))


def _start(held: Recorded, where: Path, name: str, driver: SkillDriver, **options: Any) -> Any:
    return start_clone(
        held.bundle,
        run_id=held.run_id,
        state_dir=held.state,
        clone_dir=where / name,
        agentic=driver,
        **options,
    )


def _replay(held: Recorded, clone: Path, report: Any) -> str:
    """The head from the stored outcomes alone: a reader's store and a runner with no client."""
    store = OutcomeStore.open(clone, writer=False)
    return replay_clone(
        held.bundle,
        run_id=held.run_id,
        state_dir=held.state,
        through=report.tick,
        assert_head=report.head,
        agentic=_driver(None, store=store),
    )


def test_a_clone_that_asks_no_model_keeps_every_leaf_byte() -> None:
    parts = {"s": leaf_mod.StreamTick.of(b"")}
    plain = leaf_mod.tick_leaf(1, parts, None)
    assert b"calls" not in plain and b"decisions" not in plain
    assert plain == leaf_mod.tick_leaf(1, parts, None, None)


def test_each_cadence_stores_its_outcomes_and_the_leaf_binds_them(
    recorded: Recorded, tmp_path: Path
) -> None:
    client = FakeClient()
    report = _start(recorded, tmp_path, "c", _driver(client), ticks=7)
    # Cadences start at ticks 1, 4 and 7: two calls each.
    assert len(client.asked) == 6
    store = OutcomeStore.open(tmp_path / "c", writer=False)
    assert len(store) == 6
    with CloneDirectory.open(tmp_path / "c") as directory:
        bound = []
        for number, data in enumerate(directory.leaves()[1:], start=1):
            document = leaf_mod.read_leaf(data)
            assert ("calls" in document) and ("decisions" in document)
            assert (document["decisions"] is None) == (not document["calls"])
            assert bool(document["calls"]) == (number in (1, 4, 7))
            bound += [call["outcome"] for call in document["calls"]]
    assert bound == [item.descriptor.digest for item in store]
    assert report.tick == 7


def test_a_replay_with_no_model_at_all_gives_the_same_head(
    recorded: Recorded, tmp_path: Path
) -> None:
    report = _start(recorded, tmp_path, "c", _driver(FakeClient()), ticks=7)
    assert _replay(recorded, tmp_path / "c", report) == report.head


def test_a_replay_refuses_an_outcome_that_was_changed(recorded: Recorded, tmp_path: Path) -> None:
    report = _start(recorded, tmp_path, "c", _driver(FakeClient()), ticks=4)
    store = OutcomeStore.open(tmp_path / "c", writer=False)
    first = store.outcomes()[0]
    blob = store.root / "blobs" / "sha256" / first.descriptor.digest.split(":")[1]
    blob.write_bytes(blob.read_bytes().replace(b"stop", b"step"))
    with pytest.raises(FluxError):
        _replay(recorded, tmp_path / "c", report)


def test_a_replay_refuses_an_outcome_that_was_deleted(recorded: Recorded, tmp_path: Path) -> None:
    report = _start(recorded, tmp_path, "c", _driver(FakeClient()), ticks=4)
    index = tmp_path / "c" / INDEX_FILE
    lines = index.read_bytes().split(b"\n")
    index.write_bytes(b"\n".join(lines[:-2]) + b"\n")  # the last outcome's line, gone
    with pytest.raises(FluxError, match=r"holds 3 outcomes for calls due by tick 4") as refused:
        _replay(recorded, tmp_path / "c", report)
    assert refused.value.code.code == "FLX-4120"


def test_a_resume_reuses_stored_outcomes_and_reaches_the_head_of_one_run(
    recorded: Recorded, tmp_path: Path
) -> None:
    whole = _start(recorded, tmp_path, "whole", _driver(FakeClient()), ticks=9)
    first = _start(recorded, tmp_path, "split", _driver(FakeClient()), ticks=4)
    client = FakeClient()
    second = resume_clone(tmp_path / "split", ticks=5, agentic=_driver(client))
    assert second.head == whole.head
    assert second.tick == first.tick + 5
    # Only the cadence at tick 7 is new; the earlier ones were stored, and a regeneration sends nothing.
    assert len(client.asked) == 2


def test_a_resume_refuses_an_index_that_lost_an_outcome(recorded: Recorded, tmp_path: Path) -> None:
    _start(recorded, tmp_path, "c", _driver(FakeClient()), ticks=4)
    index = tmp_path / "c" / INDEX_FILE
    lines = index.read_bytes().split(b"\n")
    index.write_bytes(b"\n".join(lines[:-2]) + b"\n")
    client = NoClient()
    with pytest.raises(FluxError) as refused:
        resume_clone(tmp_path / "c", ticks=1, agentic=_driver(client))
    assert refused.value.code.code == "FLX-4120"


def test_a_checkpoint_states_how_many_outcomes_the_index_held(
    recorded: Recorded, tmp_path: Path
) -> None:
    _start(recorded, tmp_path, "c", _driver(FakeClient()), ticks=4)
    store = OutcomeStore.open(tmp_path / "c", writer=False)
    from flux_engine.clone import checkpoint as checkpoint_mod
    from flux_engine.store.blobs import read_blob

    receipt = (tmp_path / "c" / "checkpoints.json").read_bytes()
    last = checkpoint_mod.decode_receipt(receipt)[-1]
    header = json.loads(read_blob(tmp_path / "c" / "checkpoints", last.header))
    assert header["outcomes"] == 4 == len(store)


def test_an_outcome_written_ahead_of_a_tick_that_never_committed_is_reused_on_resume(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    whole = _start(recorded, tmp_path, "whole", _driver(FakeClient()), ticks=9)
    real = CloneDirectory.write_tick

    def crash_at_seven(self: Any, k: int, *args: Any, **kwargs: Any) -> None:
        if k == 7:
            raise KeyboardInterrupt("the process died after tick 7's outcomes were stored")
        real(self, k, *args, **kwargs)

    monkeypatch.setattr(CloneDirectory, "write_tick", crash_at_seven)
    with pytest.raises(KeyboardInterrupt):
        _start(recorded, tmp_path, "c", _driver(FakeClient()), ticks=9)
    monkeypatch.setattr(CloneDirectory, "write_tick", real)
    assert len(OutcomeStore.open(tmp_path / "c", writer=False)) == 6
    # Tick 7's outcomes are stored and no leaf binds them yet: a resume reuses them and asks nothing.
    resumed = resume_clone(tmp_path / "c", ticks=3, agentic=_driver(NoClient()))
    assert resumed.head == whole.head


def test_a_resume_from_genesis_cuts_an_outcome_no_leaf_binds(
    recorded: Recorded, tmp_path: Path
) -> None:
    _start(recorded, tmp_path, "c", _driver(FakeClient()), ticks=4)
    planted = tmp_path / "plant"
    planted.mkdir()
    store = OutcomeStore.open(tmp_path / "c", writer=False)
    stolen = store.outcomes()[0]
    # A line for the cadence at tick 7, which no leaf binds yet, appended to the index.
    forged = _forged_line(stolen, cadence=2)
    index = tmp_path / "c" / INDEX_FILE
    index.write_bytes(index.read_bytes() + forged + b"\n")
    client = FakeClient()
    resume_clone(tmp_path / "c", from_genesis=True, ticks=3, agentic=_driver(client))
    # The planted line was cut, so tick 7 asked the server for itself: two calls.
    assert len(client.asked) == 2


def _forged_line(stolen: Any, *, cadence: int) -> bytes:
    from flux_engine_agentic.outcomes import CallKey, StoredOutcome

    path = list(stolen.key.seed_path)
    path[-1] = cadence
    key = CallKey(
        tuple(path), stolen.key.model_pin, stolen.key.prompt_digest, stolen.key.policy_digest
    )
    return StoredOutcome(
        key, stolen.kind, stolen.descriptor, stolen.model, stolen.requested, stolen.used
    ).line()


def test_a_window_budget_that_the_calls_pass_is_a_recorded_refusal_that_replays(
    recorded: Recorded, tmp_path: Path
) -> None:
    # Two calls of 100 tokens a cadence, a window of two cadences, a policy of 300: the fourth
    # call of the window (tick 4's second) is refused, and the refusal is an outcome.
    client = FakeClient()
    report = _start(
        recorded,
        tmp_path,
        "c",
        _driver(client, policy_budget=300, window_ticks=6),
        ticks=6,
    )
    store = OutcomeStore.open(tmp_path / "c", writer=False)
    kinds = [item.kind for item in store]
    assert kinds == ["answer", "answer", "answer", "budgetRefusal"]
    assert len(client.asked) == 3
    assert _replay_with(recorded, tmp_path / "c", report, policy_budget=300) == report.head


def _replay_with(held: Recorded, clone: Path, report: Any, **options: Any) -> str:
    store = OutcomeStore.open(clone, writer=False)
    return replay_clone(
        held.bundle,
        run_id=held.run_id,
        state_dir=held.state,
        through=report.tick,
        assert_head=report.head,
        agentic=_driver(None, store=store, **options),
    )


def test_a_call_that_got_no_answer_is_recorded_and_changes_nothing(
    recorded: Recorded, tmp_path: Path
) -> None:
    report = _start(recorded, tmp_path, "c", _driver(FakeClient(answers=False)), ticks=4)
    store = OutcomeStore.open(tmp_path / "c", writer=False)
    assert {item.kind for item in store} == {"timeout"}
    with CloneDirectory.open(tmp_path / "c") as directory:
        document = leaf_mod.read_leaf(directory.leaves()[1])
    assert {call["verdict"] for call in document["calls"]} == {"fallback"}
    assert _replay(recorded, tmp_path / "c", report) == report.head


# -- the commands that do not read outcomes yet ------------------------------------------------


@pytest.mark.parametrize("command", ["verify", "export", "fork"])
def test_a_command_that_does_not_read_outcomes_refuses_a_clone_that_asks_a_model(
    recorded: Recorded, tmp_path: Path, command: str
) -> None:
    from flux_engine.clone import verify_clone
    from flux_engine.clone.export import export_clone
    from flux_engine.clone.fork import fork_clone

    _start(recorded, tmp_path, "c", _driver(FakeClient()), ticks=4)
    target = tmp_path / command
    actions = {
        "verify": lambda: verify_clone(tmp_path / "c", state_dir=recorded.state),
        "export": lambda: export_clone(tmp_path / "c", to=target, state_dir=recorded.state),
        "fork": lambda: fork_clone(tmp_path / "c", clone_dir_new=target, state_dir=recorded.state),
    }
    with pytest.raises(FluxError, match="asks a model") as refused:
        actions[command]()
    assert refused.value.code.code == "FLX-4122"
    # Nothing was written: no export run, no fork directory.
    assert not target.exists() or not any(target.iterdir())


def test_the_leaves_alone_mark_a_clone_that_asks_a_model(
    recorded: Recorded, tmp_path: Path
) -> None:
    import shutil

    from flux_engine.clone import verify_clone

    _start(recorded, tmp_path, "c", _driver(FakeClient()), ticks=5)
    shutil.rmtree(tmp_path / "c" / "outcomes")
    (tmp_path / "c" / INDEX_FILE).unlink()
    with CloneDirectory.open(tmp_path / "c") as directory:
        assert asks_a_model(directory)
    with pytest.raises(FluxError, match="asks a model"):
        verify_clone(tmp_path / "c", state_dir=recorded.state)


def test_a_clone_that_asks_no_model_is_not_marked_and_verifies(
    recorded: Recorded, tmp_path: Path
) -> None:
    from flux_engine.clone import verify_clone

    start_clone(
        recorded.bundle,
        run_id=recorded.run_id,
        state_dir=recorded.state,
        clone_dir=tmp_path / "c",
        ticks=5,
    )
    with CloneDirectory.open(tmp_path / "c") as directory:
        assert not asks_a_model(directory)
        for data in directory.leaves()[1:]:
            assert b'"calls"' not in data and b'"decisions"' not in data
    assert not (tmp_path / "c" / INDEX_FILE).exists()
    assert verify_clone(tmp_path / "c", state_dir=recorded.state).ok


def test_a_driver_that_gives_anything_but_its_calls_is_refused(
    recorded: Recorded, tmp_path: Path
) -> None:
    class Silent:
        """A driver that forgets to say what is due: its leaves would bind no calls."""

        def bind(self, clone_dir: Path) -> None:
            pass

        def before_tick(self, tick: int, kernel: Any) -> Any:
            return None

        def held_through(self, tick: int) -> int:
            return 0

        def require_held(self, tick: int) -> None:
            pass

        def require_bound(self, bound: Any, tick: int) -> None:
            pass

        def keep_bound(self, bound: Any) -> None:
            pass

    with pytest.raises(TypeError, match="TickCalls"):
        _start(recorded, tmp_path, "c", Silent(), ticks=2)  # type: ignore[arg-type]


def test_a_segment_manifest_with_a_call_of_another_shape_is_refused(
    recorded: Recorded, tmp_path: Path
) -> None:
    from flux_engine.clone.directory import CloneDirectoryError

    _start(recorded, tmp_path, "c", _driver(FakeClient()), ticks=1)
    manifest = tmp_path / "c" / "segments" / f"{1:012d}.manifest.json"
    document = json.loads(manifest.read_bytes())
    document["calls"] = [{"key": "not a key"}]
    manifest.write_text(json.dumps(document, sort_keys=True) + "\n")
    with pytest.raises(CloneDirectoryError, match="segment manifest 1"):
        with CloneDirectory.open(tmp_path / "c") as directory:
            directory.check()


def test_a_reused_outcome_that_states_another_token_budget_is_refused(
    recorded: Recorded, tmp_path: Path
) -> None:
    from flux_engine_agentic.outcomes import StoredOutcome

    report = _start(recorded, tmp_path, "c", _driver(FakeClient()), ticks=4)
    index = tmp_path / "c" / INDEX_FILE
    store = OutcomeStore.open(tmp_path / "c", writer=False)
    first = store.outcomes()[0]
    cheaper = StoredOutcome(
        first.key, first.kind, first.descriptor, first.model, first.requested - 1, first.used
    )
    lines = index.read_bytes().split(b"\n")
    lines[0] = cheaper.line()
    index.write_bytes(b"\n".join(lines))
    with pytest.raises(FluxError, match="another token budget") as refused:
        _replay(recorded, tmp_path / "c", report)
    assert refused.value.code.code == "FLX-4120"


def test_a_replay_asks_no_model_even_when_its_driver_holds_a_client(
    recorded: Recorded, tmp_path: Path
) -> None:
    report = _start(recorded, tmp_path, "c", _driver(FakeClient()), ticks=4)
    index = tmp_path / "c" / INDEX_FILE
    lines = index.read_bytes().split(b"\n")
    index.write_bytes(b"\n".join(lines[:-2]) + b"\n")
    client = FakeClient()
    store = OutcomeStore.open(tmp_path / "c", writer=False)
    with pytest.raises(FluxError) as refused:
        replay_clone(
            recorded.bundle,
            run_id=recorded.run_id,
            state_dir=recorded.state,
            through=report.tick,
            assert_head=report.head,
            agentic=_driver(client, store=store),
        )
    assert refused.value.code.code == "FLX-4120"
    assert client.asked == []
