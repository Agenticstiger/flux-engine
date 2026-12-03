# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The clone records follow the package's rules: frozen, tuples for plurals, no float, no logic."""

from __future__ import annotations

import dataclasses
import inspect

import pytest

import flux_engine.api as api
from flux_engine.api import clone as clone_module

pytestmark = pytest.mark.unit

_RECORDS = (
    "CloneBadge",
    "CloneControlResult",
    "CloneReach",
    "CloneTick",
    "CloneView",
    "StreamRows",
)


def _view() -> api.CloneView:
    return api.CloneView(
        clone_id="sha256:" + "a" * 64,
        tick=3,
        head="sha256:" + "b" * 64,
        g_ms=0,
        tick_ms=86_400_000,
        reach=None,
        rows=(api.StreamRows("membership_change", 12),),
        checkpoints=(0, 3),
        state="running",
        badge=api.CloneBadge("declared numbers only", "no profile is pinned"),
        pace="x60",
        ticks_per_second="2.500",
        lag_ms=0,
    )


@pytest.mark.parametrize("name", _RECORDS)
def test_every_clone_record_is_a_frozen_dataclass_exported_by_the_package(name: str) -> None:
    record = getattr(api, name)
    assert dataclasses.is_dataclass(record)
    assert record.__dataclass_params__.frozen  # type: ignore[attr-defined]
    assert name in api.__all__
    assert name in clone_module.__all__


def test_a_view_cannot_be_edited_after_it_is_handed_over() -> None:
    view = _view()
    with pytest.raises(dataclasses.FrozenInstanceError):
        view.tick = 4  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        view.badge.text = "verified"  # type: ignore[misc]
    assert isinstance(view.rows, tuple) and isinstance(view.checkpoints, tuple)


def test_no_clone_record_field_is_a_float_or_a_mutable_sequence() -> None:
    for name in _RECORDS:
        for item in dataclasses.fields(getattr(api, name)):
            text = str(item.type)
            assert "float" not in text, f"{name}.{item.name}"
            assert not any(
                kind in text for kind in ("list[", "List[", "set[", "Set[")
            ), f"{name}.{item.name}"


def test_a_rate_is_a_decimal_string_and_a_lag_whole_milliseconds() -> None:
    view = _view()
    assert isinstance(view.ticks_per_second, str) and isinstance(view.lag_ms, int)


def test_the_states_are_a_closed_tuple_and_a_view_reads_one_of_them() -> None:
    assert api.CloneState == ("running", "paused", "stopped")
    assert _view().state in api.CloneState


def test_the_badge_carries_a_receipt_digest_only_when_given_one() -> None:
    assert api.CloneBadge("declared numbers only", "why").receipt_digest is None
    digest = "sha256:" + "c" * 64
    assert api.CloneBadge("verified", "why", digest).receipt_digest == digest


def test_a_control_result_names_its_sequence_surface_and_whether_it_was_acknowledged() -> None:
    answered = api.CloneControlResult(
        sequence=4,
        surface="cli",
        acknowledged=True,
        state="pause",
        state_now="paused",
        pace_now="x60",
    )
    unanswered = api.CloneControlResult(sequence=5, surface="api", acknowledged=False, pace="max")
    assert (answered.sequence, answered.surface, answered.acknowledged) == (4, "cli", True)
    assert unanswered.acknowledged is False and unanswered.state_now is None


def test_the_clone_records_module_holds_no_function() -> None:
    functions = [
        name
        for name, value in vars(clone_module).items()
        if inspect.isfunction(value) and value.__module__ == clone_module.__name__
    ]
    assert functions == []


def test_a_tick_with_no_sample_holds_a_read_only_one() -> None:
    from flux_engine.api import CloneTick

    bare = CloneTick(tick=1, start="a", end="b", counts=())
    with pytest.raises(TypeError):
        bare.sample["x"] = ()  # type: ignore[index]
