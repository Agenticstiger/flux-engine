# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A clone's checkpoints: cadence, prune, resume and what a checkpoint that does not hold is refused for.

ADR 0043 section 4 and threat rows C1 (a forged checkpoint), C7 (a checkpoint bomb) and C9 (links
and pipes). The kill -9 trials (row C10) are in ``test_checkpoint_crash.py``.
"""

from __future__ import annotations

import gzip
import json
import os
from pathlib import Path
from typing import Any, Callable, Dict, List

import pytest

from flux_engine.clone import checkpoint as checkpoint_mod
from flux_engine.clone import clone_status, replay_clone, resume_clone, start_clone, step_clone
from flux_engine.clone.checkpoint import ReceiptEntry, decode_receipt, encode_receipt
from flux_engine.core.canonical import canonical_bytes, sha256_hex
from flux_engine.core.errors import FluxError
from flux_engine.store import NDJSON_GZIP, RECORD_JSON, read_blob, write_blob
from flux_engine.store import blobs as blobs_mod
from tests.clone._recorded import EVENTS, Recorded, build

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Recorded:
    return build(tmp_path_factory.mktemp("recorded"))


def _start(held: Recorded, where: Path, name: str, **options: Any) -> Any:
    return start_clone(
        held.bundle, run_id=held.run_id, state_dir=held.state, clone_dir=where / name, **options
    )


def _receipt(clone: Path) -> List[ReceiptEntry]:
    return decode_receipt((clone / "checkpoints.json").read_bytes())


def _store(clone: Path) -> Path:
    return clone / "checkpoints"


def _header(clone: Path, entry: ReceiptEntry) -> Dict[str, Any]:
    return dict(json.loads(read_blob(_store(clone), entry.header)))


def _body_lines(clone: Path, entry: ReceiptEntry) -> List[Dict[str, Any]]:
    header = _header(clone, entry)
    plain = gzip.decompress(read_blob(_store(clone), header["body"]))
    return [json.loads(line) for line in plain.splitlines()]


def _rewrite(
    clone: Path,
    *,
    tick: int,
    header: Callable[[Dict[str, Any]], None] = lambda document: None,
    lines: Callable[[List[Dict[str, Any]]], None] = lambda found: None,
    entry: Callable[[Dict[str, Any]], None] = lambda document: None,
    encode: Callable[[Any], bytes] = canonical_bytes,
) -> None:
    """Forge the checkpoint of *tick* consistently: a new body and header, and a receipt citing them."""
    entries = _receipt(clone)
    old = next(item for item in entries if item.tick == tick)
    found = _body_lines(clone, old)
    lines(found)
    plain = b"".join(canonical_bytes(line) + b"\n" for line in found)
    body = write_blob(_store(clone), NDJSON_GZIP, gzip.compress(plain, mtime=0))
    document = _header(clone, old)
    document["body"] = body.as_document()
    document["plain"] = {
        "digest": "sha256:" + sha256_hex(plain),
        "size": len(plain),
    }
    header(document)
    written = write_blob(_store(clone), RECORD_JSON, encode(document))
    receipt = json.loads((clone / "checkpoints.json").read_bytes())
    for item in receipt["checkpoints"]:
        if item["tick"] == str(tick):
            item["header"] = written.as_document()
            entry(item)
    (clone / "checkpoints.json").write_bytes(canonical_bytes(receipt) + b"\n")


# -- the head holds across every resume --------------------------------------------------------


def test_the_head_is_the_same_resumed_from_every_kept_checkpoint_and_from_genesis(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    whole = _start(recorded, tmp_path, "whole", ticks=12)
    monkeypatch.setattr(checkpoint_mod, "EVERY_TICKS", 2)
    _start(recorded, tmp_path, "split", ticks=5)
    stepped = step_clone(tmp_path / "split", ticks=7)
    assert stepped.resumed_from == 5 and stepped.regenerated == 0
    assert stepped.head == whole.head and stepped.rows == whole.rows
    # The start writes 0, 2, 4 and its stop 5; the step 7, 9, 11 and its stop 12. Genesis and the
    # last three are kept.
    assert [entry.tick for entry in _receipt(tmp_path / "split")] == [0, 9, 11, 12]
    # A resume from each kept checkpoint: the receipt cut back to it, the ticks after it regenerated.
    for keep in (0, 8, 10):  # a fresh start of 12 ticks keeps 0, 8, 10 and 12
        clone = tmp_path / f"from-{keep}"
        _start(recorded, tmp_path, f"from-{keep}", ticks=12)
        receipt = json.loads((clone / "checkpoints.json").read_bytes())
        receipt["checkpoints"] = [
            item for item in receipt["checkpoints"] if int(item["tick"]) <= keep
        ]
        (clone / "checkpoints.json").write_bytes(canonical_bytes(receipt) + b"\n")
        report = resume_clone(clone, ticks=3)
        assert report.resumed_from == keep and report.regenerated == 12 - keep
        assert report.head == _start(recorded, tmp_path, f"ref-{keep}", ticks=15).head
    genesis = resume_clone(tmp_path / "split", ticks=0, from_genesis=True)
    assert genesis.resumed_from is None and genesis.regenerated == 12
    assert genesis.head == whole.head
    assert [entry.tick for entry in _receipt(tmp_path / "split")] == [0, 12]


def test_a_checkpoint_is_the_same_bytes_for_one_run_and_any_split(
    recorded: Recorded, tmp_path: Path
) -> None:
    _start(recorded, tmp_path, "one", ticks=9)
    _start(recorded, tmp_path, "two", ticks=4)
    step_clone(tmp_path / "two", ticks=5)
    one = _header(tmp_path / "one", _receipt(tmp_path / "one")[-1])
    two = _header(tmp_path / "two", _receipt(tmp_path / "two")[-1])
    assert one.pop("cloneId") != two.pop("cloneId")
    assert one == two and one["tick"] == 9


def test_the_header_is_rfc_11s_record(recorded: Recorded, tmp_path: Path) -> None:
    report = _start(recorded, tmp_path, "c", ticks=6)
    entry = _receipt(tmp_path / "c")[-1]
    header = _header(tmp_path / "c", entry)
    assert sorted(header) == sorted(
        [
            "arrivalCursor",
            "body",
            "checkpoint",
            "cloneId",
            "entries",
            "kernel",
            "outcomes",
            "plain",
            "planDigest",
            "rows",
            "tick",
            "treeEdge",
        ]
    )
    assert header["checkpoint"] == "flux-clone-checkpoint/1"
    assert header["cloneId"] == report.clone_id and header["tick"] == 6
    assert header["rows"] == dict(report.rows)
    assert len(header["treeEdge"]) == bin(7).count("1")
    assert header["body"]["mediaType"] == NDJSON_GZIP
    assert entry.head == report.head
    assert clone_status(tmp_path / "c").checkpoints == (0, 6)


def test_a_wall_clock_cadence_writes_a_checkpoint_before_a_hundred_ticks(
    recorded: Recorded, tmp_path: Path
) -> None:
    from flux_engine.clone import WallClock

    seconds = iter(range(0, 10_000, 200))
    clock = WallClock(lambda: float(next(seconds)), lambda _: None, lambda: 0)
    _start(recorded, tmp_path, "wall", ticks=5, clock=clock)
    # 200 s a reading passes the 300 s cadence within two readings: far more often than every
    # 100 ticks, so genesis and three more are kept from five ticks, the stop's last among them.
    ticks = [entry.tick for entry in _receipt(tmp_path / "wall")]
    assert len(ticks) == 4 and ticks[0] == 0 and ticks[-1] == 5


def test_prune_leaves_only_the_blobs_the_kept_checkpoints_cite(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(checkpoint_mod, "EVERY_TICKS", 1)
    _start(recorded, tmp_path, "p", ticks=9)
    entries = _receipt(tmp_path / "p")
    assert [entry.tick for entry in entries] == [0, 7, 8, 9]
    cited = set()
    for entry in entries:
        cited |= {entry.header.hex, _header(tmp_path / "p", entry)["body"]["digest"][7:]}
    assert set(os.listdir(_store(tmp_path / "p") / "blobs" / "sha256")) == cited


def test_events_a_lag_holds_past_the_tick_resume_as_one_run(tmp_path: Path) -> None:
    held = build(
        tmp_path,
        name="lag",
        last_day="2026-01-10",
        simulation=lambda d: d["extensions"]["com.agentics.flux/1"]["events"][0].update(
            {"lag": {"bins": ["0", "3", "9"], "binWeights": ["0.5", "0.5"]}}
        ),
    )
    whole = _start(held, tmp_path, "whole")
    for split in range(1, whole.tick):
        _start(held, tmp_path, f"at-{split}", ticks=split)
        clone = tmp_path / f"at-{split}"
        lines = _body_lines(clone, _receipt(clone)[-1])
        resumed = step_clone(clone)
        assert resumed.head == whole.head, split
        if any(line["pending"] for line in lines):
            break
    else:
        pytest.fail("no checkpoint held an event waiting on a lag")


# -- refused checkpoints (threat row C1) -------------------------------------------------------


def _forged(recorded: Recorded, tmp_path: Path, name: str, **changes: Any) -> Path:
    _start(recorded, tmp_path, name, ticks=4)
    clone = tmp_path / name
    _rewrite(clone, tick=4, **changes)
    return clone


@pytest.mark.parametrize(
    ("change", "check"),
    [
        ({"header": lambda d: d.update(kernel="0.1.0")}, "another kernel"),
        ({"header": lambda d: d.update(cloneId="sha256:" + "ab" * 32)}, "another clone id"),
        ({"header": lambda d: d.update(planDigest="sha256:" + "ab" * 32)}, "another plan digest"),
        (
            {"header": lambda d: d["treeEdge"].__setitem__(0, "sha256:" + "00" * 32)},
            "tree edge",
        ),
        ({"header": lambda d: d["rows"].update({EVENTS: d["rows"][EVENTS] + 1})}, "row counts"),
        ({"header": lambda d: d.update(entries=1)}, "entries is not 0"),
        ({"entry": lambda d: d.update(head="sha256:" + "00" * 32)}, "receipt's head"),
        ({"lines": lambda found: found.pop()}, "does not name its entities"),
        (
            {"lines": lambda found: found[0]["cursor"].update(block="sha256:" + "00" * 32)},
            "block",
        ),
        ({"lines": lambda found: found[0].update(pending=True)}, "no event waits"),
    ],
)
def test_a_checkpoint_that_does_not_hold_is_refused(
    recorded: Recorded, tmp_path: Path, change: Dict[str, Any], check: str
) -> None:
    clone = _forged(recorded, tmp_path, "forged", **change)
    with pytest.raises(FluxError) as refused:
        step_clone(clone, ticks=1)
    assert refused.value.code.code == "FLX-3409", refused.value
    assert check in str(refused.value) and "tick 4" in str(refused.value)
    # From genesis reads no checkpoint, and the forged one is pruned.
    report = resume_clone(clone, ticks=1, from_genesis=True)
    assert report.head == _start(recorded, tmp_path, "honest", ticks=5).head


def test_a_changed_body_blob_is_refused_by_the_stores_reader(
    recorded: Recorded, tmp_path: Path
) -> None:
    _start(recorded, tmp_path, "flip", ticks=4)
    clone = tmp_path / "flip"
    body = _header(clone, _receipt(clone)[-1])["body"]
    path = _store(clone) / "blobs" / "sha256" / body["digest"][7:]
    os.chmod(path, 0o600)
    data = bytearray(path.read_bytes())
    data[len(data) // 2] ^= 1
    path.write_bytes(bytes(data))
    with pytest.raises(FluxError) as refused:
        step_clone(clone, ticks=1)
    assert refused.value.code.code == "FLX-3409" and "the body fails its read" in str(refused.value)


def test_a_consistent_forgery_resumes_and_replay_against_a_trusted_head_catches_it(
    recorded: Recorded, tmp_path: Path
) -> None:
    def end_every_entity(found: List[Dict[str, Any]]) -> None:
        for line in found:
            line["cursor"]["steps"].update(ended=True, changeAt=None)
            line["pending"] = False

    clone = _forged(recorded, tmp_path, "consistent", lines=end_every_entity)
    forged = step_clone(clone, ticks=20)
    honest = _start(recorded, tmp_path, "honest", ticks=24)
    assert forged.head != honest.head
    with pytest.raises(FluxError) as caught:
        replay_clone(
            recorded.bundle,
            run_id=recorded.run_id,
            state_dir=recorded.state,
            through=24,
            assert_head=forged.head,
        )
    assert caught.value.code.code == "FLX-3407"


def test_a_header_of_an_unknown_format_falls_back_to_an_older_checkpoint(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(checkpoint_mod, "EVERY_TICKS", 2)
    _start(recorded, tmp_path, "newer", ticks=4)
    clone = tmp_path / "newer"
    _rewrite(clone, tick=4, header=lambda d: d.update(checkpoint="flux-clone-checkpoint/9"))
    report = step_clone(clone, ticks=1)
    assert report.resumed_from == 2 and report.regenerated == 2
    assert report.head == _start(recorded, tmp_path, "ref", ticks=5).head


def test_a_receipt_ahead_of_the_committed_ticks_is_refused(
    recorded: Recorded, tmp_path: Path
) -> None:
    _start(recorded, tmp_path, "ahead", ticks=3)
    clone = tmp_path / "ahead"
    entries = _receipt(clone)
    later = ReceiptEntry(9, entries[-1].head, entries[-1].header)
    (clone / "checkpoints.json").write_bytes(encode_receipt([*entries, later]))
    with pytest.raises(FluxError) as refused:
        step_clone(clone, ticks=1)
    assert refused.value.code.code == "FLX-3409" and "after the last committed" in str(
        refused.value
    )


# -- the checkpoint bomb (threat row C7) -------------------------------------------------------


def _plain_json(document: Any) -> bytes:
    """Sorted, compact JSON: RFC 8785 has no spelling for a number above 2**53, a forger does."""
    return json.dumps(document, sort_keys=True, separators=(",", ":")).encode("ascii")


@pytest.mark.parametrize(("size", "check"), [(1 << 60, "canonical form"), (1 << 31, "ceiling")])
def test_a_header_stating_a_huge_body_is_refused_before_the_body_is_opened(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, size: int, check: str
) -> None:
    _start(recorded, tmp_path, "bomb", ticks=4)
    clone = tmp_path / "bomb"
    _rewrite(clone, tick=4, header=lambda d: d["plain"].update(size=size), encode=_plain_json)
    body = _header(clone, _receipt(clone)[-1])["body"]["digest"]
    real = blobs_mod.read_blob
    read: List[str] = []

    def watched(root: Any, descriptor: Any) -> bytes:
        read.append(descriptor.digest if hasattr(descriptor, "digest") else descriptor["digest"])
        return real(root, descriptor)

    def no_inflate(*_: Any, **__: Any) -> bytes:
        raise AssertionError("a body was inflated")

    monkeypatch.setattr(blobs_mod, "read_blob", watched)
    monkeypatch.setattr("flux_engine.store.media.inflate_ndjson", no_inflate)
    with pytest.raises(FluxError) as refused:
        step_clone(clone, ticks=1)
    assert refused.value.code.code == "FLX-3409" and check in str(refused.value)
    assert read and body not in read


def test_a_body_that_inflates_past_its_stated_size_is_refused(
    recorded: Recorded, tmp_path: Path
) -> None:
    _start(recorded, tmp_path, "past", ticks=4)
    clone = tmp_path / "past"
    _rewrite(clone, tick=4, header=lambda d: d["plain"].update(size=d["plain"]["size"] - 1))
    with pytest.raises(FluxError) as refused:
        step_clone(clone, ticks=1)
    assert refused.value.code.code == "FLX-3409"
    assert "inflates past the stated plain size" in str(refused.value)


# -- links and pipes (threat row C9) -----------------------------------------------------------


@pytest.mark.skipif(os.name != "posix", reason="links and pipes are checked on POSIX")
@pytest.mark.parametrize("where", ["receipt", "store", "blobs", "blob", "fifo"])
def test_a_link_or_a_pipe_among_the_checkpoints_is_refused(
    recorded: Recorded, tmp_path: Path, where: str
) -> None:
    _start(recorded, tmp_path, "c", ticks=2)
    clone = tmp_path / "c"
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    entry = _receipt(clone)[-1]
    if where == "receipt":
        target = clone / "checkpoints.json"
    elif where == "store":
        target = _store(clone)
    elif where == "blobs":
        target = _store(clone) / "blobs"
    else:
        target = _store(clone) / "blobs" / "sha256" / entry.header.hex
    moved = elsewhere / target.name
    os.rename(target, moved)
    if where == "fifo":
        os.mkfifo(target)
    else:
        os.symlink(moved, target)
    with pytest.raises(FluxError) as refused:
        step_clone(clone, ticks=1)
    assert refused.value.code.code in ("FLX-3408", "FLX-3409")
