# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``verify_clone``: the record, the order of the stored rows and the enforced lines of each window (ADR 0043).

Every test reads a clone of the small continuable fleet (``tests/clone/_recorded.py``), planned and
applied once for the module. The clone has nine one-day ticks, so it spans a full window of seven days
and a partial one of two.
"""

from __future__ import annotations

import datetime
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Set, Tuple

import pytest

from flux_engine.clone import CloneUsageError, start_clone, verify_clone
from flux_engine.clone import verify as verify_module
from flux_engine.clone.directory import CloneDirectory, CloneDirectoryError
from flux_engine.core.errors import FluxError
from flux_engine.stages.layout import RunLayout
from tests.clone._recorded import EVENTS, Recorded, build, timestamp_chain, tracked_model
from tests.clone._stamp import restamp as _restamp
from tests.clone._stamp import restamp_entries as _restamp_entries
from tests.clone._stamp import stream_file as _stream
from tests.stages._fleet import HISTORY

pytestmark = pytest.mark.integration

DAY_MS = 86_400_000
TICKS = 9


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Recorded:
    return build(tmp_path_factory.mktemp("recorded"))


@pytest.fixture(scope="module")
def clone(recorded: Recorded, tmp_path_factory: pytest.TempPathFactory) -> Path:
    where = tmp_path_factory.mktemp("clones") / "clone"
    start_clone(
        recorded.bundle,
        run_id=recorded.run_id,
        state_dir=recorded.state,
        clone_dir=where,
        ticks=TICKS,
    )
    return where


def _copy(source: Path, target: Path) -> Path:
    import shutil

    shutil.copytree(source, target)
    return target


def _tree(root: Path) -> Dict[str, bytes]:
    """Every file under *root* and its bytes, by relative path."""
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _lines(report: Dict[str, Any], window: int) -> Dict[str, Any]:
    found: Dict[str, Any] = report["windows"][window - 1]["lines"]
    return found


def test_a_clean_clone_verifies_through_one_tick(recorded: Recorded, clone: Path) -> None:
    report = verify_clone(clone, through=1, state_dir=recorded.state)
    document = report.as_document()
    assert report.ok
    assert document["through"] == 1
    assert document["record"]["status"] == "pass"
    assert document["order"]["status"] == "pass"
    assert [(w["window"], w["ticks"], w["partial"]) for w in document["windows"]] == [
        (1, [1, 1], True)
    ]


def test_a_clean_clone_verifies_through_its_committed_tick_across_two_windows(
    recorded: Recorded, clone: Path
) -> None:
    report = verify_clone(clone, state_dir=recorded.state)
    document = report.as_document()
    assert report.ok and document["through"] == TICKS
    assert [(w["window"], w["ticks"], w["partial"]) for w in document["windows"]] == [
        (1, [1, 7], False),
        (2, [8, TICKS], True),
    ]
    for window in document["windows"]:
        assert window["lines"], "a window reports its lines"
        assert all(line["status"] == "pass" for line in window["lines"].values())
        assert all(line["failing"] is None for line in window["lines"].values())
    names = set(_lines(document, 1))
    assert {"history:no_gaps_no_overlap", "history:one_current"} <= names
    assert {"event:matches_transition"} <= names


def test_a_full_window_is_not_partial(recorded: Recorded, clone: Path) -> None:
    document = verify_clone(clone, through=7, state_dir=recorded.state).as_document()
    assert [(w["ticks"], w["partial"]) for w in document["windows"]] == [([1, 7], False)]


def test_through_outside_the_committed_ticks_is_refused(recorded: Recorded, clone: Path) -> None:
    for through in (0, -1, TICKS + 1):
        with pytest.raises(CloneUsageError):
            verify_clone(clone, through=through, state_dir=recorded.state)


def test_a_run_that_pins_no_profile_has_no_receipt_to_check_and_never_a_pass(
    recorded: Recorded, clone: Path
) -> None:
    report = verify_clone(clone, through=2, state_dir=recorded.state)
    document = report.as_document()
    assert document["privacyReceipt"]["status"] == "not-applicable"
    assert "pins no profile" in document["privacyReceipt"]["detail"]
    assert "digest" not in document["privacyReceipt"]
    assert document["entries"] == {"status": "none", "detail": "no entries", "count": 0}
    assert report.ok
    assert document["badge"] == {
        "text": "declared numbers only",
        "reason": "the bundle pins no profile: its numbers come from no records",
        "receiptDigest": None,
    }


def test_the_report_keeps_its_list_of_what_it_does_not_check_yet(
    recorded: Recorded, clone: Path
) -> None:
    document = verify_clone(clone, through=2, state_dir=recorded.state).as_document()
    held = " ".join(document["notYetChecked"])
    for what in (
        "statistical lines",
        "arrivals and the population",
        "divergence along entity paths",
    ):
        assert what in held
    assert "entries on dwell and on length rates" in held
    assert document["notYetChecked"] == list(verify_module.NOT_YET_CHECKED)
    assert verify_module.ENDS_OF_NEW_ENTITIES not in held, "no entity comes to this clone"


def _receipt_says(monkeypatch: pytest.MonkeyPatch, status: str, digest: Any = None) -> None:
    """Make the receipt chain give *status*: the chain itself is tested on its own (test_receipt_check)."""
    from flux_engine.clone.receipt_check import ReceiptLine

    line = ReceiptLine(status, f"the chain said {status}", digest)
    monkeypatch.setattr(verify_module, "check_receipt", lambda state, run_id, genesis: line)


def test_a_full_verify_that_passed_with_a_receipt_that_holds_reads_verified(
    recorded: Recorded, clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _receipt_says(monkeypatch, "pass", "sha256:" + "f" * 64)
    report = verify_clone(clone, state_dir=recorded.state)
    assert report.ok and report.full and report.through == report.committed == TICKS
    assert report.badge.text == "verified"
    assert report.badge.receipt_digest == "sha256:" + "f" * 64
    assert report.as_document()["badge"]["text"] == "verified"


def test_a_verify_that_stops_before_the_last_tick_never_reads_verified(
    recorded: Recorded, clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _receipt_says(monkeypatch, "pass", "sha256:" + "f" * 64)
    report = verify_clone(clone, through=3, state_dir=recorded.state)
    assert report.ok and report.full and report.through == 3 < report.committed
    assert report.badge.text == "receipt verified; full checks not run on this head"


def test_a_failing_receipt_fails_the_report_and_never_reads_verified(
    recorded: Recorded, clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _receipt_says(monkeypatch, "fail")
    report = verify_clone(clone, through=2, state_dir=recorded.state)
    assert not report.ok and report.record.status == "pass"
    assert report.badge.text == "unverified: the run's evidence does not hold"
    assert report.badge.receipt_digest is None


@pytest.mark.parametrize("status", ["not-recorded", "not-applicable", "not-checked"])
def test_a_receipt_that_is_not_there_never_reads_verified_and_is_no_fault(
    recorded: Recorded, clone: Path, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    _receipt_says(monkeypatch, status)
    report = verify_clone(clone, through=2, state_dir=recorded.state)
    assert report.ok
    assert report.badge.text != "verified"
    assert not report.badge.text.startswith("receipt verified")


def test_a_check_from_a_checkpoint_never_reads_verified(
    recorded: Recorded, clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import dataclasses

    _receipt_says(monkeypatch, "pass", "sha256:" + "f" * 64)
    report = verify_clone(clone, through=2, state_dir=recorded.state)
    cut = dataclasses.replace(report, from_checkpoint=(1, report.head))
    assert cut.ok and not cut.full
    assert cut.badge.text == "receipt verified; full checks not run on this head"


def test_a_clone_whose_record_does_not_hold_never_reads_verified(
    recorded: Recorded, clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import dataclasses

    _receipt_says(monkeypatch, "pass", "sha256:" + "f" * 64)
    report = verify_clone(clone, through=2, state_dir=recorded.state)
    broken = dataclasses.replace(
        report, record=dataclasses.replace(report.record, failing=(1, None))
    )
    assert not broken.ok
    assert broken.badge.text == "unverified: a check of this clone failed"
    cut = dataclasses.replace(broken, from_checkpoint=(1, report.head))
    assert not cut.ok and cut.badge.text == "unverified: a check of this clone failed"
    whole = verify_clone(clone, state_dir=recorded.state)
    failed = dataclasses.replace(whole, record=dataclasses.replace(whole.record, failing=(1, None)))
    assert failed.full and not failed.ok
    assert failed.badge.text == "unverified: a check of this clone failed"
    assert "does not hold" in failed.badge.reason


def test_export_and_fork_name_a_failing_receipt_when_they_refuse(
    recorded: Recorded, clone: Path
) -> None:
    import dataclasses

    from flux_engine.clone.export import _why
    from flux_engine.clone.fork import _failing_line

    report = verify_clone(clone, through=2, state_dir=recorded.state)
    broken = dataclasses.replace(
        report, privacy_receipt={"status": "fail", "detail": "the receipt does not hash"}
    )
    assert not broken.ok
    assert "privacy receipt does not hold" in _why(broken)
    assert "privacy receipt line fails" in _failing_line(broken)


def test_verify_writes_nothing(recorded: Recorded, clone: Path, tmp_path: Path) -> None:
    held = _copy(clone, tmp_path / "held")
    before = _tree(held)
    stamps = {p: os.lstat(p).st_mtime_ns for p in sorted(held.rglob("*"))}
    verify_clone(held, state_dir=recorded.state)
    assert _tree(held) == before
    assert {p: os.lstat(p).st_mtime_ns for p in sorted(held.rglob("*"))} == stamps
    assert not (held / ".lock").exists()


def test_a_self_consistent_tick_the_bundle_does_not_give_fails_the_record(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    held = _copy(clone, tmp_path / "held")
    original = _stream(held, 3).read_bytes()
    assert original, "tick 3 holds rows"
    changed = original.replace(b'"van","van"', b'"van","truck"', 1)
    if changed == original:
        changed = original.replace(b'"sedan","sedan"', b'"sedan","truck"', 1)
    assert changed != original
    _restamp(held, 3, changed)

    from flux_engine.clone.directory import CloneDirectory

    assert CloneDirectory.open(held).check(), "the directory's own check passes"
    report = verify_clone(held, state_dir=recorded.state)
    document = report.as_document()
    assert not report.ok
    assert document["record"]["status"] == "fail"
    assert document["record"]["failing"] == {"tick": 3, "stream": EVENTS}
    assert "truck" not in json.dumps(document), "a failure never echoes a row"


def test_a_tick_whose_rows_are_reordered_fails_the_record_and_is_not_parsed(
    recorded: Recorded, clone: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = _copy(clone, tmp_path / "held")
    tick = next(
        k for k in range(1, TICKS + 1) if len(_stream(held, k).read_bytes().splitlines()) >= 2
    )
    rows = _stream(held, tick).read_bytes().splitlines(keepends=True)
    rows[0], rows[1] = rows[1], rows[0]
    _restamp(held, tick, b"".join(rows))
    parsed: List[bytes] = []
    original = verify_module._stored_rows_of

    def spy(pair: Any, data: bytes) -> Any:
        parsed.append(data)
        return original(pair, data)

    monkeypatch.setattr(verify_module, "_stored_rows_of", spy)
    document = verify_clone(held, state_dir=recorded.state).as_document()
    assert document["record"]["failing"] == {"tick": tick, "stream": EVENTS}
    assert len(parsed) == tick - 1, "only the ticks before the failing one are parsed"
    assert all(data == _stream(clone, k).read_bytes() for k, data in enumerate(parsed, 1))


def test_the_order_line_in_isolation() -> None:
    ordered = [(3, 1, 1), (3, 2, 1), (4, 1, 1), (4, 1, 2)]
    assert verify_module.first_out_of_order(ordered, previous=None) is None
    assert verify_module.first_out_of_order(ordered, previous=(3, 1, 1)) is None
    assert verify_module.first_out_of_order([(3, 2, 1), (3, 1, 1)], previous=None) == 1
    assert verify_module.first_out_of_order([(4, 1, 1)], previous=(5, 1, 1)) == 0
    assert verify_module.first_out_of_order([(4, 1, 2), (4, 1, 1)], previous=None) == 1


def test_a_link_at_a_stream_file_is_refused(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    held = _copy(clone, tmp_path / "held")
    moved = tmp_path / "moved"
    _stream(held, 2).rename(moved)
    os.symlink(moved, _stream(held, 2))
    with pytest.raises(FluxError) as caught:
        verify_clone(held, state_dir=recorded.state)
    assert isinstance(caught.value, CloneDirectoryError)
    assert caught.value.code.code == "FLX-3408"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs mkfifo")
def test_a_pipe_at_a_stream_file_is_refused(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    held = _copy(clone, tmp_path / "held")
    _stream(held, 2).unlink()
    os.mkfifo(_stream(held, 2))
    with pytest.raises(FluxError) as caught:
        verify_clone(held, state_dir=recorded.state)
    assert caught.value.code.code == "FLX-3408"


def _window_two_changes(recorded: Recorded, clone: Path) -> Set[Tuple[int, ...]]:
    """The ticks of window 2 that hold stored rows."""
    return {(k,) for k in range(8, TICKS + 1) if _stream(clone, k).read_bytes()}


def test_the_event_lines_read_the_continuation_versions_and_not_genesis(
    recorded: Recorded, clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _window_two_changes(recorded, clone), "window 2 holds continued events"
    assert verify_clone(clone, state_dir=recorded.state).ok

    # The same events against the history as genesis left it: no continued version is applied.
    original = verify_module._Pair.apply

    def never(self: Any, end_ms: int) -> Any:
        return original(self, 0)

    monkeypatch.setattr(verify_module._Pair, "apply", never)
    document = verify_clone(clone, state_dir=recorded.state).as_document()
    assert document["windows"][0]["lines"]["event:matches_transition"]["status"] == "fail"
    assert document["windows"][1]["lines"]["event:matches_transition"]["status"] == "fail"


def test_a_window_after_a_continued_change_needs_the_versions_the_earlier_window_made(
    recorded: Recorded, clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Apply the continuation's versions only for the first window: window 2's events then meet a
    # table that is stale by every change window 1 made after the entity's last one, and the lines
    # give another answer than the clone's true table does.
    original = verify_module._Pair.apply

    def first_window_only(self: Any, end_ms: int) -> Any:
        return original(self, end_ms if end_ms <= self.g_ms + 7 * DAY_MS else 0)

    monkeypatch.setattr(verify_module._Pair, "apply", first_window_only)
    document = verify_clone(clone, state_dir=recorded.state).as_document()
    assert document["windows"][0]["lines"]["event:matches_transition"]["status"] == "pass"
    assert document["windows"][1]["lines"]["event:matches_transition"]["status"] == "fail"
    failing = document["windows"][1]["lines"]["event:matches_transition"]["failing"]
    assert failing["stream"] == EVENTS and failing["line"] == "event:matches_transition"
    assert set(failing) == {"stream", "entity", "row", "line"}
    assert type(failing["entity"]) is int and failing["entity"] >= 0, "an ordinal, never a key"
    assert isinstance(
        failing["row"], int
    ), "an events line names the entity's first row in the window"
    json.dumps(failing)


def test_a_history_that_does_not_hold_fails_its_lines_and_names_the_stream(
    recorded: Recorded, clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = verify_module._Pair.apply

    def broken(self: Any, end_ms: int) -> Any:
        touched = original(self, end_ms)
        # Open a gap in the first changed chain: its second version no longer meets the first.
        for key in sorted(touched, key=repr):
            chain = self.chains[key]
            if len(chain) >= 2:
                chain[-1][self.versions.start] = chain[-1][self.versions.start].replace(year=2099)
                break
        return touched

    monkeypatch.setattr(verify_module._Pair, "apply", broken)
    document = verify_clone(clone, state_dir=recorded.state).as_document()
    failed = [
        (w["window"], name, line)
        for w in document["windows"]
        for name, line in w["lines"].items()
        if line["status"] == "fail"
    ]
    assert failed, "a gap in the continued versions fails a line"
    assert any(name == "history:no_gaps_no_overlap" for _, name, _ in failed)
    for _, name, line in failed:
        assert line["failing"]["line"] == name
        assert line["failing"]["stream"] in {EVENTS, "vehicle_version"}
        assert type(line["failing"]["entity"]) is int and line["failing"]["entity"] >= 0
        if line["failing"]["stream"] == "vehicle_version":
            assert line["failing"]["row"] is None, "no one history row is the entity's"
        json.dumps(line["failing"])


def test_windows_are_laid_from_g_in_whole_ticks() -> None:
    week = 7 * DAY_MS
    assert [verify_module.window_of(k, DAY_MS) for k in (1, 7, 8, 14, 15)] == [1, 1, 2, 2, 3]
    assert [verify_module.window_of(k, 3 * DAY_MS) for k in (1, 2, 3, 4)] == [1, 1, 2, 2]
    assert [verify_module.window_of(k, 10 * DAY_MS) for k in (1, 2)] == [2, 3]
    assert verify_module.WINDOW_MS == week


def test_the_json_document_has_its_shape(recorded: Recorded, clone: Path) -> None:
    document = verify_clone(clone, state_dir=recorded.state).as_document()
    assert set(document) == {
        "cloneId",
        "through",
        "head",
        "storedHead",
        "tickMs",
        "ok",
        "holds",
        "statisticalAlarms",
        "checkedThrough",
        "notChecked",
        "record",
        "order",
        "windows",
        "privacyReceipt",
        "badge",
        "notYetChecked",
        "fromCheckpoint",
        "windowLines",
        "scope",
        "skipped",
        "entries",
        "bundle",
        "stateDir",
        "runId",
        "inputDigest",
        "genesis",
    }
    assert set(document["bundle"]) == {"path", "from"}
    assert set(document["badge"]) == {"text", "reason", "receiptDigest"}
    assert set(document["record"]) == {"status", "verifiedFrom", "verifiedThrough", "failing"}
    assert set(document["order"]) == {"status", "failing", "checkedAfter"}
    window: List[Any] = document["windows"]
    assert set(window[0]) == {"window", "ticks", "partial", "lines", "statistics"}
    for line in window[0]["lines"].values():
        assert set(line) == {"status", "entities", "failing"}
    json.dumps(document)


def _lagged(document: Dict[str, Any]) -> None:
    flux = document["extensions"]["com.agentics.flux/1"]
    flux["events"][0]["lag"] = {"bins": ["0", "3", "10"], "binWeights": ["0.5", "0.5"]}


_ENDING = {
    "histories": [
        {"emit": HISTORY, "dwell": {"mean": "20", "open": "0.1"}, "end": {"hazardPerYear": "20"}}
    ]
}
_FINAL = {"mode": "finalVersion", "share": "0.25", "column": "model", "value": "scrapped"}
_MODELS = {"model": {"levels": {"sedan": "0.5", "van": "0.3", "truck": "0.2", "scrapped": "0"}}}

VARIANTS: Dict[str, Dict[str, Any]] = {
    "tracked levels and a lag": {"simulation": _lagged, **tracked_model()},
    "a final version end": {"end": _FINAL, "columns": _MODELS, "block": _ENDING},
    "a close-last end": {"end": {"mode": "closeLast", "share": "0.25"}, "block": _ENDING},
    "a timestamp chain": timestamp_chain(),
}


@pytest.mark.parametrize("name", sorted(VARIANTS))
def test_a_clean_clone_of_each_kind_of_history_verifies_across_windows(
    name: str, tmp_path: Path
) -> None:
    held = build(tmp_path, name="variant", **VARIANTS[name])
    where = tmp_path / "clone"
    start_clone(held.bundle, run_id=held.run_id, state_dir=held.state, clone_dir=where, ticks=16)
    report = verify_clone(where, state_dir=held.state)
    document = report.as_document()
    assert report.ok, document
    assert [w["ticks"] for w in document["windows"]] == [[1, 7], [8, 14], [15, 16]]
    assert any(
        line["entities"] > 0 for w in document["windows"] for line in w["lines"].values()
    ), "the continuation touched entities"


# -- the stored rows ------------------------------------------------------------------------------


def test_a_line_separator_inside_a_cell_does_not_split_a_row(
    recorded: Recorded, clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: List[Any] = []
    original = verify_module._stored_rows_of

    def spy(pair: Any, data: bytes) -> Any:
        seen.append(pair)
        return original(pair, data)

    monkeypatch.setattr(verify_module, "_stored_rows_of", spy)
    assert verify_clone(clone, through=1, state_dir=recorded.state).ok
    data = _stream(clone, 3).read_bytes()
    assert len(data.splitlines()) == 2
    changed = data.replace(b'"van","van"', '"v\u2028an","van"'.encode(), 1)
    assert changed != data
    rows = original(seen[0], changed)
    assert rows is not None and len(rows) == 2


def test_a_record_date_that_is_null_is_out_of_order_and_does_not_raise(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    held = _copy(clone, tmp_path / "held")
    rows = [json.loads(line) for line in _stream(held, 3).read_bytes().splitlines()]
    rows[1][4] = None
    _restamp(
        held, 3, "".join(json.dumps(row, separators=(",", ":")) + "\n" for row in rows).encode()
    )
    document = verify_clone(held, state_dir=recorded.state).as_document()
    assert document["record"]["failing"] == {"tick": 3, "stream": EVENTS}

    for bad in (None, "x"):
        row = {"d": bad, "e": "a"}
        assert verify_module._check_order(_pair(), [_row(5, "a"), row], _TICK, None)[1] == 1
        assert verify_module._check_order(_pair(), [row], _TICK, None)[1] == 0


def _genesis_rows(recorded: Recorded) -> int:
    layout = RunLayout.for_state_dir(recorded.state, recorded.run_id)
    return len(layout.emit_path(EVENTS).read_bytes().splitlines())


def test_the_failing_row_is_numbered_by_its_place_in_the_stream(
    recorded: Recorded, clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    counts = {k: len(_stream(clone, k).read_bytes().splitlines()) for k in range(1, TICKS + 1)}
    tick = next(k for k in range(1, TICKS + 1) if counts[k] >= 2)
    calls: List[int] = []

    def second_row_fails(pair: Any, rows: Any, bounds: Any, previous: Any) -> Any:
        calls.append(1)
        return (previous, 1) if len(calls) == tick else (previous, None)

    monkeypatch.setattr(verify_module, "_check_order", second_row_fails)
    failing = verify_clone(clone, state_dir=recorded.state).as_document()["order"]["failing"]
    placed = sum(counts[k] for k in range(1, tick))
    assert failing["tick"] == tick
    assert failing["row"] == _genesis_rows(recorded) + placed + 1


def _pair(*, entities: bool = True) -> Any:
    return SimpleNamespace(
        entry=SimpleNamespace(date="d", op=None),
        ordinal={("a",): 0, ("b",): 1, ("c",): 2},
        entity_cols=("e",) if entities else None,
    )


def _row(day: int, entity: str) -> Dict[str, Any]:
    return {"d": datetime.date(1970, 1, 1) + datetime.timedelta(days=day), "e": entity}


_TICK = (0, 10 * DAY_MS)


def test_the_order_line_reports_the_first_failing_row_of_the_tick() -> None:
    rows = [_row(5, "a"), _row(4, "b"), _row(99, "c")]
    held, bad = verify_module._check_order(_pair(), rows, _TICK, None)
    assert bad == 1 and held is None
    rows = [_row(5, "a"), _row(99, "b"), _row(4, "c")]
    assert verify_module._check_order(_pair(), rows, _TICK, None)[1] == 1


def test_a_record_outside_its_tick_fails_the_order_line_alone() -> None:
    rows = [_row(5, "a"), _row(11, "b")]
    assert verify_module._check_order(_pair(), rows, _TICK, None)[1] == 1
    assert verify_module._check_order(_pair(), [_row(0, "a")], _TICK, None)[1] == 0


def test_an_entity_the_history_does_not_have_fails_the_order_line_alone() -> None:
    rows = [_row(5, "a"), _row(6, "zzz")]
    assert verify_module._check_order(_pair(), rows, _TICK, None)[1] == 1


def test_an_ordered_tick_gives_the_last_key_and_no_failing_row() -> None:
    held, bad = verify_module._check_order(_pair(), [_row(5, "a"), _row(6, "b")], _TICK, None)
    assert bad is None and held == (6 * DAY_MS, 1, 0)


def test_without_an_entity_column_only_the_record_times_are_ordered() -> None:
    pair = _pair(entities=False)
    assert verify_module._check_order(pair, [_row(5, "zzz"), _row(5, "a")], _TICK, None)[1] is None
    assert verify_module._check_order(pair, [_row(5, "a"), _row(4, "a")], _TICK, None)[1] == 1
    assert verify_module._check_order(pair, [_row(11, "a")], _TICK, None)[1] == 0


def test_a_history_whose_events_hold_no_entity_still_verifies(
    recorded: Recorded, clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(verify_module, "entity_columns", lambda *args, **kwargs: None)
    report = verify_clone(clone, state_dir=recorded.state)
    assert report.ok, report.as_document()


# -- a clone with nothing in it, a record that fails part way, a recorded run that moved -----------


def test_a_clone_with_no_committed_tick_is_refused(recorded: Recorded, tmp_path: Path) -> None:
    where = tmp_path / "empty"
    start_clone(
        recorded.bundle,
        run_id=recorded.run_id,
        state_dir=recorded.state,
        clone_dir=where,
        ticks=0,
    )
    with pytest.raises(CloneUsageError, match="nothing to verify"):
        verify_clone(where, state_dir=recorded.state)
    with pytest.raises(CloneUsageError, match="nothing to verify"):
        verify_clone(where, through=1, state_dir=recorded.state)


def test_a_record_that_fails_says_which_ticks_were_not_checked(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    held = _copy(clone, tmp_path / "held")
    original = _stream(held, 2).read_bytes()
    changed = original.replace(b'"van","van"', b'"van","truck"', 1)
    assert changed != original
    _restamp(held, 2, changed)
    report = verify_clone(held, state_dir=recorded.state)
    document = report.as_document()
    assert document["through"] == TICKS
    assert document["checkedThrough"] == 1 and report.checked_through == 1
    assert document["record"]["failing"] == {"tick": 2, "stream": EVENTS}
    assert [(w["window"], w["ticks"], w["partial"]) for w in document["windows"]] == [
        (1, [1, 1], True)
    ]
    assert all(w["ticks"][1] <= document["checkedThrough"] for w in document["windows"])
    assert document["notChecked"] == {"ticks": [2, TICKS], "windows": [1, 2]}


def test_a_clean_clone_is_checked_through_every_tick(recorded: Recorded, clone: Path) -> None:
    document = verify_clone(clone, state_dir=recorded.state).as_document()
    assert document["checkedThrough"] == document["through"] == TICKS
    assert document["notChecked"] is None


def test_an_edited_recorded_emit_is_a_recorded_run_refusal_and_not_a_window_failure(
    tmp_path: Path,
) -> None:
    held = build(tmp_path, name="edited")
    where = tmp_path / "clone"
    start_clone(held.bundle, run_id=held.run_id, state_dir=held.state, clone_dir=where, ticks=2)
    assert verify_clone(where, state_dir=held.state).ok
    path = RunLayout.for_state_dir(held.state, held.run_id).emit_path(HISTORY)
    data = path.read_bytes()
    edited = data.replace(b"0", b"1", 1)
    assert edited != data
    path.write_bytes(edited)
    with pytest.raises(FluxError) as caught:
        verify_clone(where, state_dir=held.state)
    assert caught.value.code.code == "FLX-2110"
    assert HISTORY in str(caught.value)


# -- the size of a stored tick ----------------------------------------------------------------------


def test_a_stored_tick_larger_than_the_regenerated_one_fails_the_record(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    held = _copy(clone, tmp_path / "held")
    _restamp(held, 4, _stream(held, 4).read_bytes() + b"\n\n")
    document = verify_clone(held, state_dir=recorded.state).as_document()
    assert document["record"]["failing"] == {"tick": 4, "stream": EVENTS}
    assert document["checkedThrough"] == 3


def test_read_stream_tick_gives_none_above_its_limit(clone: Path) -> None:
    size = len(_stream(clone, 4).read_bytes())
    directory = CloneDirectory.open(clone)
    with directory:
        assert directory.read_stream_tick(EVENTS, 4, limit=size) == _stream(clone, 4).read_bytes()
        assert directory.read_stream_tick(EVENTS, 4, limit=size + 100) is not None
        assert directory.read_stream_tick(EVENTS, 4, limit=size - 1) is None
        assert directory.read_stream_tick(EVENTS, 4, limit=0) is None


# -- the leaf, and what the report is bound to ---------------------------------------------------------


def test_a_forged_leaf_field_with_every_stream_byte_the_bundle_gives_fails_the_record(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    held = _copy(clone, tmp_path / "held")
    _restamp_entries(held, 3, "sha256:" + "ab" * 32)
    assert CloneDirectory.open(held).check(), "the directory's own check passes"
    report = verify_clone(held, state_dir=recorded.state)
    document = report.as_document()
    assert not report.ok
    assert document["record"]["status"] == "fail"
    assert document["record"]["failing"] == {"tick": 3, "stream": None}
    assert document["checkedThrough"] == 2


def test_a_tick_swapped_back_after_the_directory_check_does_not_hold(
    recorded: Recorded, clone: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = _copy(clone, tmp_path / "held")
    original = _stream(held, 3).read_bytes()
    _restamp(held, 3, original.replace(b'"van","van"', b'"van","truck"', 1))
    assert _stream(held, 3).read_bytes() != original
    real = verify_module._genesis

    def swapped(*args: Any, **kwargs: Any) -> Any:
        # The directory has checked itself by now; the file goes back to the bundle's bytes.
        _stream(held, 3).write_bytes(original)
        return real(*args, **kwargs)

    monkeypatch.setattr(verify_module, "_genesis", swapped)
    report = verify_clone(held, state_dir=recorded.state)
    assert not report.ok
    assert report.as_document()["record"]["failing"] == {"tick": 3, "stream": None}


def test_the_head_a_passing_report_prints_is_the_one_the_bundle_gives(
    recorded: Recorded, clone: Path
) -> None:
    from flux_engine.clone import replay_clone

    report = verify_clone(clone, through=4, state_dir=recorded.state)
    assert report.ok
    assert (
        replay_clone(
            recorded.bundle,
            run_id=recorded.run_id,
            state_dir=recorded.state,
            through=4,
            assert_head=report.head,
        )
        == report.head
    )


def test_a_failing_report_gives_no_head_as_the_bundles_and_names_the_stored_one(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    passing = verify_clone(clone, through=4, state_dir=recorded.state).as_document()
    assert passing["head"] == passing["storedHead"] is not None
    assert passing["tickMs"] == str(DAY_MS)

    held = _copy(clone, tmp_path / "held")
    original = _stream(held, 3).read_bytes()
    _restamp(held, 3, original.replace(b'"van","van"', b'"van","truck"', 1))
    report = verify_clone(held, through=4, state_dir=recorded.state)
    assert not report.ok and report.bundle_head is None
    document = report.as_document()
    assert document["head"] is None
    with CloneDirectory.open(held) as reader:
        from flux_engine.clone import leaf as leaf_mod

        assert document["storedHead"] == leaf_mod.head(reader.leaves()[:5])
    assert document["storedHead"] != passing["storedHead"]


def test_a_bundle_that_is_not_a_directory_is_a_usage_error(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    with pytest.raises(CloneUsageError, match="is not a directory; give --bundle"):
        verify_clone(clone, bundle_dir=tmp_path / "typo", state_dir=recorded.state)


def test_a_genesis_leaf_that_is_not_the_run_digests_is_refused(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    held = _copy(clone, tmp_path / "held")
    lines = (held / "leaves.ndjson").read_bytes().splitlines(keepends=True)
    assert lines[0].count(b"sha256:") == 1
    lines[0] = lines[0].replace(b"sha256:", b"sha256:0", 1)
    (held / "leaves.ndjson").write_bytes(b"".join(lines))
    with pytest.raises(CloneDirectoryError):
        verify_clone(held, state_dir=recorded.state)


def test_verifys_own_genesis_leaf_guard_refuses_a_leaf_that_is_not_the_run_digests(
    recorded: Recorded, clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.clone import leaf as leaf_mod

    # The directory reads its leaves once, when it opens, so a rewrite of leaves.ndjson after the
    # check cannot reach verify; the guard is reached by handing it another well-formed genesis leaf.
    real = CloneDirectory.leaves
    other = leaf_mod.genesis_leaf("sha256:" + "0" * 64)

    def leaves(self: CloneDirectory) -> List[bytes]:
        found = real(self)
        assert found[0] != other
        return [other, *found[1:]]

    monkeypatch.setattr(CloneDirectory, "leaves", leaves)
    with pytest.raises(
        CloneDirectoryError, match="genesis leaf is not the one the recorded run digest"
    ):
        verify_clone(clone, state_dir=recorded.state)


def test_a_recorded_run_that_does_not_generate_again_is_flx_3407(
    recorded: Recorded, clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import dataclasses
    import importlib

    apply_module = importlib.import_module("flux_engine.stages.apply")

    real = apply_module.apply

    def other_digest(*args: Any, **kwargs: Any) -> Any:
        result = real(*args, **kwargs)
        artifacts = dict(result.artifacts)
        artifacts["run_digest"] = "sha256:" + "0" * 64
        return dataclasses.replace(result, _artifacts=artifacts)

    monkeypatch.setattr(apply_module, "apply", other_digest)
    with pytest.raises(FluxError, match="generating it again gives") as refused:
        verify_clone(clone, state_dir=recorded.state)
    assert refused.value.code.code == "FLX-3407"


def test_a_record_that_fails_at_tick_1_checked_no_order(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    held = _copy(clone, tmp_path / "held")
    original = _stream(held, 1).read_bytes()
    changed = original.replace(b'"van","van"', b'"van","truck"', 1)
    assert changed != original
    _restamp(held, 1, changed)
    document = verify_clone(held, state_dir=recorded.state).as_document()
    assert document["ok"] is False and document["checkedThrough"] == 0
    assert document["record"]["failing"] == {"tick": 1, "stream": EVENTS}
    assert document["order"] == {"status": "not-checked", "failing": None, "checkedAfter": 0}


# -- what the clone is verified against -----------------------------------------------------------------


def _edit_source(root: Path, **changes: Any) -> None:
    path = root / "source.json"
    document = json.loads(path.read_text("utf-8"))
    document.update(changes)
    path.write_text(json.dumps(document), "utf-8")


def test_the_report_names_what_it_was_checked_against_and_where_each_came_from(
    recorded: Recorded, clone: Path
) -> None:
    source = json.loads((clone / "source.json").read_text("utf-8"))
    by_clone = verify_clone(clone, through=1).as_document()
    assert by_clone["bundle"] == {"path": source["bundle"], "from": "clone"}
    assert by_clone["stateDir"] == {"path": source["stateDir"], "from": "clone"}
    assert by_clone["runId"] == recorded.run_id
    manifest = json.loads((clone / "clone.json").read_text("utf-8"))
    assert by_clone["inputDigest"] == manifest["inputDigest"]
    assert by_clone["genesis"] == manifest["genesis"]

    flagged = verify_clone(
        clone, through=1, bundle_dir=recorded.bundle, state_dir=recorded.state
    ).as_document()
    assert flagged["bundle"] == {"path": str(recorded.bundle), "from": "flag"}
    assert flagged["stateDir"] == {"path": str(recorded.state), "from": "flag"}


def test_a_relative_bundle_or_state_dir_in_the_clone_is_refused_unless_a_flag_gives_one(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    held = _copy(clone, tmp_path / "held")
    _edit_source(held, bundle="somewhere/bundle")
    with pytest.raises(CloneDirectoryError, match="bundle.*--bundle"):
        verify_clone(held, state_dir=recorded.state)
    assert verify_clone(held, through=1, bundle_dir=recorded.bundle, state_dir=recorded.state).ok

    other = _copy(clone, tmp_path / "other")
    _edit_source(other, stateDir="somewhere/state")
    with pytest.raises(CloneDirectoryError, match="stateDir.*--state-dir"):
        verify_clone(other)
    assert verify_clone(other, through=1, state_dir=recorded.state).ok


def test_a_bundle_path_from_the_clone_reaches_no_terminal_raw(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    held = _copy(clone, tmp_path / "held")
    _edit_source(held, bundle=str(tmp_path / "\x1b[31mgone\x07"))
    with pytest.raises(CloneUsageError) as caught:
        verify_clone(held, state_dir=recorded.state)
    assert "gone" in str(caught.value)
    assert "\x1b" not in str(caught.value) and "\x07" not in str(caught.value)


def test_a_name_in_the_clone_directory_reaches_no_terminal_raw(
    recorded: Recorded, clone: Path, tmp_path: Path
) -> None:
    held = _copy(clone, tmp_path / "held")
    (held / "stray\x1b[31m\x07").write_text("x", "utf-8")
    with pytest.raises(CloneDirectoryError) as caught:
        verify_clone(held, state_dir=recorded.state)
    assert "stray" in str(caught.value)
    assert "\x1b" not in str(caught.value) and "\x07" not in str(caught.value)


# -- the recorded run's own files -------------------------------------------------------------------------


@pytest.mark.parametrize("which", ["emit", "attestation"])
def test_a_missing_recorded_file_is_a_recorded_run_refusal(which: str, tmp_path: Path) -> None:
    held = build(tmp_path, name="missing")
    where = tmp_path / "clone"
    start_clone(held.bundle, run_id=held.run_id, state_dir=held.state, clone_dir=where, ticks=2)
    layout = RunLayout.for_state_dir(held.state, held.run_id)
    path = layout.emit_path(EVENTS) if which == "emit" else layout.seam_attestation_path(EVENTS)
    path.unlink()
    with pytest.raises(FluxError) as caught:
        verify_clone(where, state_dir=held.state)
    assert caught.value.code.code == "FLX-2110"
    assert EVENTS in str(caught.value)


def test_a_run_digest_swapped_after_genesis_is_a_recorded_run_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = build(tmp_path, name="swapped")
    where = tmp_path / "clone"
    start_clone(held.bundle, run_id=held.run_id, state_dir=held.state, clone_dir=where, ticks=2)
    path = RunLayout.for_state_dir(held.state, held.run_id).run_digest_path
    real = verify_module._genesis

    def swapped(*args: Any, **kwargs: Any) -> Any:
        world = real(*args, **kwargs)
        document = json.loads(path.read_text("utf-8"))
        document["note"] = "added after genesis"
        path.write_text(json.dumps(document), "utf-8")
        return world

    monkeypatch.setattr(verify_module, "_genesis", swapped)
    with pytest.raises(FluxError) as caught:
        verify_clone(where, state_dir=held.state)
    assert caught.value.code.code == "FLX-2110"


# -- a tick whose rows do not parse ---------------------------------------------------------------------------


def test_an_unparsable_tick_with_the_bundles_bytes_still_places_its_lines(
    recorded: Recorded, clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    counts = {k: len(_stream(clone, k).read_bytes().splitlines()) for k in range(1, 8)}
    first = next(k for k in range(1, 8) if counts[k])
    assert any(counts[k] for k in range(first + 1, 8)), "a later tick of the window has rows"
    calls: List[int] = []
    original = verify_module._stored_rows_of

    def unparsable_once(pair: Any, data: bytes) -> Any:
        calls.append(1)
        return None if len(calls) == first else original(pair, data)

    taken: List[List[int]] = []
    finish = verify_module._finish_window

    def spy(*args: Any) -> Any:
        taken.append(list(args[7][EVENTS]))
        return finish(*args)

    monkeypatch.setattr(verify_module, "_stored_rows_of", unparsable_once)
    monkeypatch.setattr(verify_module, "_finish_window", spy)
    report = verify_clone(clone, through=7, state_dir=recorded.state)
    assert report.order.failing == (first, EVENTS, None)
    assert taken[0][-1] == _genesis_rows(recorded) + sum(counts.values()) - 1
