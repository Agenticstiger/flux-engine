# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The store a per-run table is kept in, noted for a pool's workers and handed to them.

What is pinned: a table is built once and found after; a store that is full is emptied before it
takes another; while a recording is open every table returned is noted, found or built; a table a
process was handed is found before one is built, and only a build counts as one; the memo check
builds a handed table again and compares; a table handed to a process is kept in its own store after the first lookup; a recording notes only
what its own thread returned; and the run's end forgets what was handed.
"""

from __future__ import annotations

import threading
from typing import Any, Dict, Iterator, List, Tuple

import pytest

from flux_engine.generator import handover, memo_check
from flux_engine.generator.rows import clear_memos

pytestmark = pytest.mark.unit

MEMO = "test tables"


@pytest.fixture(autouse=True)
def _nothing_handed(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(handover, "_BUILT", {})
    monkeypatch.setattr(memo_check, "CHECKING", False)
    handover.clear()
    yield
    handover.clear()


def _builder(value: Any, calls: List[int]) -> Any:
    def build() -> Any:
        calls.append(1)
        return value

    return build


def test_a_table_is_built_once_and_found_after() -> None:
    held: Dict[Tuple[Any, ...], Any] = {}
    calls: List[int] = []

    first = handover.table(MEMO, held, 4, ("a",), _builder([1, 2], calls))
    again = handover.table(MEMO, held, 4, ("a",), _builder([9], calls))

    assert first is again and calls == [1]
    assert handover.builds() == {MEMO: 1}


def test_a_full_store_is_emptied_before_it_takes_another() -> None:
    held: Dict[Tuple[Any, ...], Any] = {}
    handover.table(MEMO, held, 2, ("a",), lambda: "a")
    handover.table(MEMO, held, 2, ("b",), lambda: "b")
    handover.table(MEMO, held, 2, ("c",), lambda: "c")

    assert held == {("c",): "c"}


def test_a_recording_notes_every_table_returned_built_or_found() -> None:
    held: Dict[Tuple[Any, ...], Any] = {("kept",): "old"}
    with handover.recording() as tables:
        handover.table(MEMO, held, 4, ("kept",), lambda: "rebuilt")
        handover.table(MEMO, held, 4, ("new",), lambda: "new")
    handover.table(MEMO, held, 4, ("after",), lambda: "after")

    assert tables == {MEMO: {("kept",): "old", ("new",): "new"}}


def test_a_handed_table_is_found_before_one_is_built() -> None:
    handover.seed({MEMO: {("a",): "handed"}})
    calls: List[int] = []

    found = handover.table(MEMO, {}, 4, ("a",), _builder("built", calls))
    other = handover.table(MEMO, {}, 4, ("b",), _builder("built", calls))

    assert (found, other) == ("handed", "built")
    assert calls == [1] and handover.builds() == {MEMO: 1}


def test_the_memo_check_builds_a_handed_table_again_and_compares(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(memo_check, "CHECKING", True)
    handover.seed({MEMO: {("a",): (1, 2)}})

    with pytest.raises(memo_check.MemoKeyMismatch, match="handed test tables"):
        handover.table(MEMO, {}, 4, ("a",), lambda: (1, 3))


def test_the_end_of_a_run_forgets_what_was_handed() -> None:
    handover.seed({MEMO: {("a",): "handed"}})
    clear_memos()

    assert handover.table(MEMO, {}, 4, ("a",), lambda: "built") == "built"


def test_a_handed_table_is_kept_by_the_process_after_its_first_lookup() -> None:
    handover.seed({MEMO: {("a",): "handed"}})
    held: Dict[Tuple[Any, ...], Any] = {}

    handover.table(MEMO, held, 4, ("a",), lambda: "built")
    handover.clear()

    assert held == {("a",): "handed"}
    assert handover.table(MEMO, held, 4, ("a",), lambda: "built") == "handed"
    assert handover.builds() == {}


def test_a_recording_notes_only_the_tables_its_own_thread_returned() -> None:
    held: Dict[Tuple[Any, ...], Any] = {}
    other_started, other_done = threading.Event(), threading.Event()

    def other_run() -> None:
        other_started.set()
        handover.table(MEMO, {}, 4, ("other",), lambda: "other")
        other_done.set()

    with handover.recording() as tables:
        thread = threading.Thread(target=other_run)
        thread.start()
        other_started.wait()
        other_done.wait()
        thread.join()
        handover.table(MEMO, held, 4, ("mine",), lambda: "mine")

        # A second recording in the other thread does not end this one.
        def other_recording() -> None:
            with handover.recording():
                handover.table(MEMO, {}, 4, ("inner",), lambda: "inner")

        again = threading.Thread(target=other_recording)
        again.start()
        again.join()
        handover.table(MEMO, held, 4, ("after",), lambda: "after")

    assert tables == {MEMO: {("mine",): "mine", ("after",): "after"}}
