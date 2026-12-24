# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``FLUX_CHECK_MEMOS`` builds every kept value again on a hit, and a key that misses an input fails.

Each memo on the generation path keeps a value under a key. The check is off by default; on, a hit
builds the value again and compares the two, so a key that leaves out something the build reads
stops the run and names the memo. The mutants here drop one part of a key on purpose.
"""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass, replace
from decimal import Decimal
from enum import Enum
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import pytest

from flux_engine.generator import history, memo_check, parent_bounds, projections, relations
from flux_engine.generator import rows as generator_rows
from flux_engine.generator.counts import CountedLayout
from flux_engine.generator.memo_check import MemoKeyMismatch, first_difference
from flux_engine.generator.rows import GeneratorPlan
from flux_engine.seam.contract import LogicalKind  # noqa: F401  (the history plans' import order)
from flux_engine.seam.history import END_SHARE_OF_ENTITIES, HistoryParent

from .test_end_share_memos import _counted_under
from .test_history_layout import root_for
from .test_projection_plan import fresh_sources  # noqa: F401  (an autouse fixture)

pytestmark = pytest.mark.unit


def _read_in_a_fresh_process(value: Optional[str]) -> str:
    """What a new process that imports the pipeline sets the switch to, with *value* in its environment."""
    environment = {key: text for key, text in os.environ.items() if key != memo_check.ENV_VAR}
    if value is not None:
        environment[memo_check.ENV_VAR] = value
    script = (
        "import flux_engine.stages.pipeline\n"
        "from flux_engine.generator import memo_check\n"
        "print(memo_check.CHECKING)"
    )
    done = subprocess.run(
        [sys.executable, "-c", script],
        env=environment,
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


@pytest.mark.parametrize(
    ("value", "expected"), [(None, "False"), ("", "False"), ("1", "True"), ("yes", "True")]
)
def test_the_switch_is_off_unless_the_variable_holds_a_value(
    value: Optional[str], expected: str
) -> None:
    assert _read_in_a_fresh_process(value) == expected


def test_the_generator_alone_reads_no_environment() -> None:
    """The kernel packages that import the generator may not read the environment."""
    environment = {**os.environ, memo_check.ENV_VAR: "1"}
    script = "from flux_engine.generator import memo_check; print(memo_check.CHECKING)"
    done = subprocess.run(
        [sys.executable, "-c", script],
        env=environment,
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        check=True,
    )
    assert done.stdout.strip() == "False"


def test_the_variable_carries_the_engines_prefix() -> None:
    assert memo_check.ENV_VAR == "FLUX_CHECK_MEMOS"


@dataclass(frozen=True, eq=False)
class _Kept:
    counts: np.ndarray
    rows: int
    parts: Any = ()


class _View:
    """A plain object: its public attributes are compared, its private caches are not."""

    def __init__(self, entities: np.ndarray, cache: Any = None) -> None:
        self.entities = entities
        self._cache = cache


def test_equal_values_have_no_difference() -> None:
    one = _Kept(np.arange(4, dtype=np.int64), 4, ({"a": (1, 2.5)}, b"x"))
    two = _Kept(np.arange(4, dtype=np.int64), 4, ({"a": (1, 2.5)}, b"x"))
    assert first_difference(one, two) is None


class _Colour(Enum):
    RED = 1
    BLUE = 2


class _Slotted:
    __slots__ = ("rows", "_cache")

    def __init__(self, rows: int) -> None:
        self.rows = rows
        self._cache = object()


@pytest.mark.parametrize(
    ("kept", "built", "where"),
    [
        (_Colour.RED, _Colour.BLUE, "value"),
        (_Colour.RED, _Colour.RED, None),
        (-0.0, 0.0, "value"),
        (np.array([-0.0]), np.array([0.0]), "value"),
        (np.array(["NaT"], dtype="datetime64[D]"), np.array(["NaT"], dtype="datetime64[D]"), None),
        (_Slotted(3), _Slotted(3), None),
        (_Slotted(3), _Slotted(4), "value.rows"),
        (Fraction(1, 3), Fraction(2, 3), "value"),
        ((Fraction(1, 3),), (Fraction(1, 3),), None),
        ((1, 2, 3), (1, 2, 4), "value[2]"),
        ((1, True), (1, 1), "value[1]"),
        (tuple(range(200_000)), tuple(range(200_000)), None),
        (Decimal("1.0"), Decimal("1.00"), "value"),
        (Decimal("0"), Decimal("-0"), "value"),
        (Decimal("1.50"), Decimal("1.50"), None),
        ({"a": 1, "b": 2}, {"b": 2, "a": 1}, "value (key order)"),
        (np.float32("nan"), np.float32("nan"), None),
        (np.float64(-0.0), np.float64(0.0), "value"),
    ],
)
def test_enums_signed_zeros_missing_times_and_slots(kept: Any, built: Any, where: Any) -> None:
    assert first_difference(kept, built) == where


def test_not_a_number_equals_itself() -> None:
    assert first_difference((float("nan"),), (float("nan"),)) is None
    assert first_difference(np.array([np.nan]), np.array([np.nan])) is None


_PARTS = ({"a": 1},)


@pytest.mark.parametrize(
    ("other", "where"),
    [
        (_Kept(np.arange(4, dtype=np.int32), 4, _PARTS), "value.counts (dtype)"),
        (_Kept(np.arange(5, dtype=np.int64), 4, _PARTS), "value.counts (shape)"),
        (_Kept(np.array([0, 1, 2, 4], dtype=np.int64), 4, _PARTS), "value.counts"),
        (_Kept(np.arange(4, dtype=np.int64), 5, _PARTS), "value.rows"),
        (_Kept(np.arange(4, dtype=np.int64), 4, ({"b": 1},)), "value.parts[0] (keys)"),
        (_Kept(np.arange(4, dtype=np.int64), 4, [{"a": 1}]), "value.parts (type)"),
        (_Kept(np.arange(4, dtype=np.int64), 4, ({"a": 2},)), "value.parts[0][key #0: str]"),
    ],
)
def test_the_first_difference_is_named_by_its_path(other: _Kept, where: str) -> None:
    kept = _Kept(np.arange(4, dtype=np.int64), 4, _PARTS)
    assert first_difference(kept, other) == where


def test_a_plain_object_is_compared_by_its_public_attributes() -> None:
    filled = _View(np.arange(3), cache={"filled": True})
    assert first_difference(filled, _View(np.arange(3))) is None
    assert first_difference(filled, _View(np.arange(4))) == "value.entities (shape)"


class _Plan:
    """An input the value holds: known by its digest, whatever else it carries."""

    def __init__(self, digest: str, hidden: bool) -> None:
        self.hidden = hidden
        self._digest = digest

    def digest(self) -> str:
        return self._digest


def test_a_plan_the_value_holds_compares_by_its_digest() -> None:
    assert first_difference((_Plan("a", False),), (_Plan("a", True),)) is None
    assert first_difference((_Plan("a", False),), (_Plan("b", False),)) == "value[0].digest()"


class _FreshPlan:
    """A plan whose digest is a new object at every call, freed once the walk moves on."""

    def __init__(self, digest: str) -> None:
        self._digest = digest

    def digest(self) -> List[str]:
        return [self._digest]


def test_the_walk_holds_what_it_compared_until_it_ends() -> None:
    """A digest the walk makes is not freed while it walks, so no later pair can take its address.

    The pairs it has seen are known by their identities; a freed object's address can be given to
    a new one, which would then pass as already seen and hide a difference.
    """
    seen: Dict[Any, Any] = {}
    kept, built = [_FreshPlan("one"), _FreshPlan("two")], [_FreshPlan("one"), _FreshPlan("three")]
    assert memo_check._walk(kept, built, "value", seen) == "value[1].digest()[0]"
    held = [pair for pair in seen.values() if isinstance(pair[0], list) and pair[0][:1] == ["one"]]
    assert held, "the first plan's digests were let go during the walk"
    for _ in range(5):
        assert first_difference(kept, built) == "value[1].digest()[0]"


def test_a_cycle_ends_the_walk() -> None:
    one: list = [1]
    one.append(one)
    two: list = [1]
    two.append(two)
    assert first_difference(one, two) is None


def test_a_path_names_a_keys_place_and_type_never_its_value() -> None:
    """A key can hold a value from the input, and the error must not carry it."""
    kept = {"first": 1, "a value from a row": 2}
    where = first_difference(kept, {"first": 1, "a value from a row": 3})
    assert where == "value[key #1: str]"


def test_a_hit_is_left_alone_when_the_check_is_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(memo_check, "CHECKING", False)
    built = []
    memo_check.check_hit("some memo", 1, lambda: built.append(1) or 2)
    assert built == []


def test_a_hit_asked_once_for_its_callers_is_built_again_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A lookup made for every row is checked once for the objects that hold its inputs."""
    monkeypatch.setattr(memo_check, "CHECKING", True)
    monkeypatch.setattr(memo_check, "_ONCE", {})
    reader, driver, other = object(), object(), object()
    built: List[int] = []
    for _ in range(100):
        memo_check.check_hit(
            "rows", (1,), lambda: built.append(1) or (1,), once_for=(reader, driver)
        )
    memo_check.check_hit("rows", (1,), lambda: built.append(1) or (1,), once_for=(reader, other))
    assert len(built) == 2
    with pytest.raises(MemoKeyMismatch):
        memo_check.check_hit("rows", (1,), lambda: (2,), once_for=(object(), driver))


def test_the_pipeline_never_turns_off_a_switch_the_host_set() -> None:
    environment = {key: text for key, text in os.environ.items() if key != memo_check.ENV_VAR}
    script = (
        "from flux_engine.generator import memo_check\n"
        "memo_check.check_memos(True)\n"
        "import flux_engine.stages.pipeline\n"
        "print(memo_check.CHECKING)"
    )
    done = subprocess.run(
        [sys.executable, "-c", script],
        env=environment,
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        check=True,
    )
    assert done.stdout.strip() == "True"


def test_a_hit_that_differs_from_its_rebuild_names_the_memo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(memo_check, "CHECKING", True)
    memo_check.check_hit("some memo", (1, 2), lambda: (1, 2))
    with pytest.raises(MemoKeyMismatch, match=r"the some memo memo .* value\[1\]"):
        memo_check.check_hit("some memo", (1, 2), lambda: (1, 3))


def _shifted(layout: CountedLayout) -> CountedLayout:
    """*layout* with one more child under its first parent: what a changed hidden input would give."""
    counts = layout.counts.copy()
    counts[0] += 1
    return replace(layout, counts=counts)


def _hidden_input(monkeypatch: pytest.MonkeyPatch, module: Any, name: str, change: Any) -> None:
    """From now on *module*.*name* builds a different value from the same key.

    That is what a key that leaves out an input looks like at its next hit: the input changed and
    the key did not.
    """
    original = getattr(module, name)
    monkeypatch.setattr(module, name, lambda *args, **kwargs: change(original(*args, **kwargs)))


def _counted_child() -> GeneratorPlan:
    return _counted_under(END_SHARE_OF_ENTITIES)


def test_a_counted_layout_built_from_an_input_its_key_misses_fails_the_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(memo_check, "CHECKING", True)
    monkeypatch.setattr(relations, "_LAYOUTS", {})
    root = root_for()
    generator_rows.generate_rows(_counted_child(), root=root)
    _hidden_input(monkeypatch, relations, "counted_layout", _shifted)
    with pytest.raises(MemoKeyMismatch, match=r"counted layouts memo .* value\.counts"):
        generator_rows.generate_rows(_counted_child(), root=root)


def test_a_counted_layout_hit_passes_the_check_when_nothing_changed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(memo_check, "CHECKING", True)
    monkeypatch.setattr(relations, "_LAYOUTS", {})
    root = root_for()
    built = []
    original = relations.counted_layout
    monkeypatch.setattr(
        relations, "counted_layout", lambda *a, **k: built.append(1) or original(*a, **k)
    )
    first = generator_rows.generate_rows(_counted_child(), root=root)
    second = generator_rows.generate_rows(_counted_child(), root=root)
    assert first == second
    assert len(built) == 2, "the hit was built again and compared"


def _history_plans() -> Dict[str, GeneratorPlan]:
    from .test_history_layout import entry, plans_of

    held_entry = entry(parent=HistoryParent("customer", parent_when="c_score > 4"))
    return plans_of(history_entry=held_entry, entities=4, rows=16)


@pytest.mark.parametrize(
    ("module", "name", "change", "memo"),
    [
        (
            history,
            "_chain",
            lambda chain: replace(chain, versions=_shifted(chain.versions)),
            "history chains",
        ),
    ],
)
def test_a_history_layout_built_from_an_input_its_key_misses_fails_the_check(
    monkeypatch: pytest.MonkeyPatch, module: Any, name: str, change: Any, memo: str
) -> None:
    from .test_history_layout import layout_of

    monkeypatch.setattr(memo_check, "CHECKING", True)
    monkeypatch.setattr(history, "_OUTERS", {})
    monkeypatch.setattr(history, "_PLANS", {})
    monkeypatch.setattr(relations, "_LAYOUTS", {})
    layout_of(_history_plans())
    _hidden_input(monkeypatch, module, name, change)
    with pytest.raises(MemoKeyMismatch, match=f"{memo} memo"):
        layout_of(_history_plans())


def test_an_entity_layout_built_from_an_input_its_key_misses_fails_the_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the entities per parent change (the build that reads ``eligible``), not the versions."""
    from .test_history_layout import layout_of

    monkeypatch.setattr(memo_check, "CHECKING", True)
    monkeypatch.setattr(history, "_OUTERS", {})
    monkeypatch.setattr(history, "_PLANS", {})
    monkeypatch.setattr(relations, "_LAYOUTS", {})
    layout_of(_history_plans())
    original = history.counted_layout

    def entities_changed(*args: Any, **kwargs: Any) -> CountedLayout:
        built = original(*args, **kwargs)
        return _shifted(built) if "eligible" in kwargs else built

    monkeypatch.setattr(history, "counted_layout", entities_changed)
    with pytest.raises(MemoKeyMismatch, match="entity layouts memo"):
        layout_of(_history_plans())


def test_a_handed_history_chain_is_checked_without_its_parents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A worker's handed chain has no entities per parent; the check compares it the same way."""
    from .test_history_layout import layout_of

    monkeypatch.setattr(memo_check, "CHECKING", True)
    monkeypatch.setattr(history, "_OUTERS", {})
    monkeypatch.setattr(history, "_PLANS", {})
    monkeypatch.setattr(history, "_HANDED", {})
    monkeypatch.setattr(relations, "_LAYOUTS", {})
    chain = layout_of(_history_plans())[0]
    handed = history.hand_chains(list(history._PLANS.values()))
    assert handed, "the run kept a chain to hand over"
    history._PLANS.clear()
    history.seed_chains(handed)
    assert layout_of(_history_plans())[0].rows == chain.rows
    history._PLANS.clear()
    _hidden_input(
        monkeypatch,
        history,
        "_chain",
        lambda built: replace(built, versions=_shifted(built.versions)),
    )
    with pytest.raises(MemoKeyMismatch, match="handed history chains memo"):
        layout_of(_history_plans())


def test_a_parent_lifetime_built_from_an_input_its_key_misses_fails_the_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A chain built again reads the parent's lifetimes from their memo, which checks its hit."""
    from .test_history_parent_bound import entry as bound_entry
    from .test_history_parent_bound import layout_of as bound_layout
    from .test_history_parent_bound import plans_for

    monkeypatch.setattr(memo_check, "CHECKING", True)
    for module, name in (
        (relations, "_LAYOUTS"),
        (parent_bounds, "_BOUNDS"),
        (history, "_PLANS"),
        (history, "_OUTERS"),
    ):
        monkeypatch.setattr(module, name, {})
    plans = plans_for(bound_entry())
    bound_layout(plans)
    history._PLANS.clear()
    history._OUTERS.clear()
    bound_layout(plans)  # a hit that matches its rebuild passes
    history._PLANS.clear()
    history._OUTERS.clear()
    _hidden_input(
        monkeypatch,
        parent_bounds,
        "_read_bound",
        lambda bound: replace(bound, starts=bound.starts + 1),
    )
    with pytest.raises(MemoKeyMismatch, match=r"parent lifetimes memo .* value\.starts"):
        bound_layout(plans)


def test_a_whole_projected_emit_is_checked_once_for_its_slices(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every slice of a windowed projected emit asks for the whole emit; one check covers them."""
    from types import SimpleNamespace

    monkeypatch.setattr(memo_check, "CHECKING", True)
    monkeypatch.setattr(memo_check, "_ONCE", {})
    monkeypatch.setattr(projections, "_WHOLE", {})
    monkeypatch.setattr(relations, "run_set_key", lambda plan: ())
    monkeypatch.setattr(projections, "sources_of", lambda plan, root: np.arange(plan.rows))
    monkeypatch.setattr(projections, "with_rules", lambda own, rows, start, root: rows)
    plan = SimpleNamespace(digest=lambda: SimpleNamespace(value="plan"), rows=3)
    root = SimpleNamespace(digest="root", seed_tree_version=1)
    own = object()
    offset = [0]
    built: List[int] = []

    def made(plan: Any, sources: Any, start: int, stop: int, root: Any) -> Any:
        built.append(1)
        return tuple((int(source) + offset[0],) for source in sources[start:stop])

    whole = projections._whole(plan, own, made, root)
    for _ in range(5):
        assert projections._whole(plan, own, made, root) == whole
    assert len(built) == 2, "the first hit was built again, the others were not"
    offset[0] = 1
    with pytest.raises(MemoKeyMismatch, match=r"whole projected emits memo .* value\[0\]"):
        projections._whole(plan, object(), made, root)


def _recipe(makefile: str, target: str) -> List[str]:
    """The recipe lines of *target* in the Makefile, without their leading tab."""
    body = makefile.split(f"\n{target}:\n", 1)[1]
    lines = []
    for line in body.splitlines():
        if not line.startswith("\t"):
            break
        lines.append(line[1:])
    return lines


def test_a_merge_gate_runs_the_generation_suites_with_the_check_on() -> None:
    import yaml

    root = Path(__file__).resolve().parents[2]
    workflow = yaml.safe_load((root / ".github" / "workflows" / "ci.yml").read_text("utf-8"))
    job = workflow["jobs"]["memo-check"]
    assert "memo-check" in workflow["jobs"]["ci-gate"]["needs"]
    assert "if" not in job and "continue-on-error" not in job, "it must run on every event"
    shard_run = "make test-memo-check-shard SHARD=${{ matrix.shard }}"
    assert any(step.get("run") == shard_run for step in job["steps"])
    checkouts = [step for step in job["steps"] if "actions/checkout" in step.get("uses", "")]
    assert len(checkouts) == 2
    engine, flux = checkouts
    assert engine["with"]["persist-credentials"] is False
    # tests/test_workflow_pins.py holds that this action keeps no credentials either.
    assert flux["uses"] == "./flux-engine/.github/actions/checkout-flux"
    makefile = (root / "Makefile").read_text("utf-8")
    for target in ("test-memo-check", "test-memo-check-shard"):
        recipe = _recipe(makefile, target)
        assert recipe and all(f"{memo_check.ENV_VAR}=1 " in line for line in recipe), target


def test_the_memo_shards_are_every_group_of_the_split() -> None:
    """Each group the split makes runs in a job of its own, splitting by the run's one file.

    pytest-split refuses a group above its split count but not a group no job asks for, so a shard
    list shorter than ``MEMO_SHARDS`` would leave the tests of the missing group unchecked, and
    ``make memo-partition``, which checks that the groups cover the suites, would still pass.
    """
    import re

    import yaml

    root = Path(__file__).resolve().parents[2]
    workflow = yaml.safe_load((root / ".github" / "workflows" / "ci.yml").read_text("utf-8"))
    job = workflow["jobs"]["memo-check"]
    makefile = (root / "Makefile").read_text("utf-8")
    (shards,) = re.findall(r"^MEMO_SHARDS \?= (\d+)$", makefile, flags=re.MULTILINE)
    assert job["strategy"]["matrix"]["shard"] == list(range(1, int(shards) + 1))
    assert job["strategy"]["fail-fast"] is False
    assert job["needs"] == "durations"
    downloads = [step for step in job["steps"] if "download-artifact" in step.get("uses", "")]
    assert [step["with"]["name"] for step in downloads] == ["fast-durations"]
    assert f"/{shards})" in job["name"]
    partition = workflow["jobs"]["fast-partition"]["steps"]
    assert any(step.get("run") == "make memo-partition" for step in partition)
