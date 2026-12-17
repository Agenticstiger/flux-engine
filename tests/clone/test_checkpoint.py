# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A clone's checkpoints: cadence, prune, resume and what a checkpoint that does not hold is refused for.

ADR 0043 section 4 and threat rows C1 (a forged checkpoint), C7 (a checkpoint bomb) and C9 (links
and pipes). The kill -9 trials (row C10) are in ``test_checkpoint_crash.py``.
"""

from __future__ import annotations

import functools
import gzip
import json
import os
import shutil
from pathlib import Path
from typing import Any, Callable, Dict, List

import pytest

from flux_engine.clone import checkpoint as checkpoint_mod
from flux_engine.clone import clone_status, replay_clone, resume_clone, start_clone, step_clone
from flux_engine.clone import leaf as leaf_mod
from flux_engine.clone.checkpoint import ReceiptEntry, decode_receipt, encode_receipt
from flux_engine.clone.directory import CloneDirectory
from flux_engine.core.canonical import canonical_bytes, sha256_hex
from flux_engine.core.errors import FluxError
from flux_engine.core.kernels import KERNEL_V2
from flux_engine.store import NDJSON_GZIP, RECORD_JSON, prune_blobs, read_blob, write_blob
from flux_engine.store import blobs as blobs_mod
from tests.clone._recorded import EVENTS, Recorded, build, prepare
from tests.stages._fleet import apply_module, plan_module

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
        ({"header": lambda d: d.update(entries=1)}, "count of entries"),
        ({"header": lambda d: d.update(outcomes=1)}, "outcomes is not 0"),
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


# -- the prune's guards ------------------------------------------------------------------------


def _blobs(clone: Path) -> List[str]:
    return sorted(os.listdir(_store(clone) / "blobs" / "sha256"))


def test_prune_deletes_a_blob_no_kept_checkpoint_cites_and_keeps_every_cited_one(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(checkpoint_mod, "EVERY_TICKS", 1)
    _start(recorded, tmp_path, "g", ticks=2)
    clone = tmp_path / "g"
    stray = write_blob(_store(clone), RECORD_JSON, b'{"bed":"compost"}')
    step_clone(clone, ticks=3)
    entries = _receipt(clone)
    cited = {item.header.hex for item in entries}
    cited |= {_header(clone, item)["body"]["digest"][7:] for item in entries}
    assert stray.hex not in _blobs(clone) and set(_blobs(clone)) == cited


def test_prune_deletes_nothing_when_the_receipt_on_disk_cannot_be_read(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(checkpoint_mod, "EVERY_TICKS", 1)
    real = CloneDirectory.write_receipt

    def unreadable(self: Any, data: bytes) -> None:
        real(self, data[:-2] + b"\n")  # cut: not JSON

    monkeypatch.setattr(CloneDirectory, "write_receipt", unreadable)
    _start(recorded, tmp_path, "u", ticks=6)
    # Seven checkpoints (genesis and ticks 1 to 6), a header and a body each: none pruned.
    assert len(_blobs(tmp_path / "u")) == 14


def test_prune_deletes_nothing_when_a_kept_header_cannot_be_read(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(checkpoint_mod, "EVERY_TICKS", 1)
    _start(recorded, tmp_path, "h", ticks=3)
    clone = tmp_path / "h"
    genesis = _receipt(clone)[0]
    path = _store(clone) / "blobs" / "sha256" / genesis.header.hex
    os.chmod(path, 0o600)
    path.write_bytes(path.read_bytes() + b" ")
    before = set(_blobs(clone))
    step_clone(clone, ticks=2)
    # Ticks 4 and 5 are written and tick 1 falls out of the kept set, but genesis's header no
    # longer reads, so its body cannot be named and the prune deletes nothing.
    assert before <= set(_blobs(clone))


@pytest.mark.skipif(os.name != "posix", reason="links are checked on POSIX")
def test_prune_stays_in_the_store_and_follows_no_link(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(checkpoint_mod, "EVERY_TICKS", 1)
    _start(recorded, tmp_path, "l", ticks=2)
    clone = tmp_path / "l"
    outside = tmp_path / "outside"
    outside.mkdir()
    keep = outside / ("ab" * 32)
    keep.write_bytes(b"not the store's")
    planted = _store(clone) / "blobs" / "sha256" / ("ab" * 32)
    os.symlink(keep, planted)
    # The clone's audit refuses the link before anything is read or pruned (row C9); the store's
    # own prune removes a link without following it (tests/store/test_prune.py).
    with pytest.raises(FluxError) as refused:
        step_clone(clone, ticks=3)
    assert refused.value.code.code == "FLX-3408"
    assert keep.read_bytes() == b"not the store's" and os.path.islink(planted)
    os.unlink(planted)
    os.symlink(keep, planted)
    prune_blobs(_store(clone), [])
    assert keep.read_bytes() == b"not the store's" and _blobs(clone) == []


# -- what a checkpoint is bound to -------------------------------------------------------------


def test_a_checkpoint_copied_from_another_clone_of_the_same_world_is_refused(
    recorded: Recorded, tmp_path: Path
) -> None:
    _start(recorded, tmp_path, "mine", ticks=4)
    _start(recorded, tmp_path, "theirs", ticks=4)
    mine, theirs = tmp_path / "mine", tmp_path / "theirs"
    for name in ("checkpoints", "checkpoints.json"):
        target = mine / name
        if target.is_dir():
            shutil.rmtree(target)
            shutil.copytree(theirs / name, target)
        else:
            target.write_bytes((theirs / name).read_bytes())
    # The two heads are equal (the head never reads the clone id), so the clone id refuses it.
    with pytest.raises(FluxError) as refused:
        step_clone(mine, ticks=1)
    assert refused.value.code.code == "FLX-3409" and "another clone id" in str(refused.value)


def test_every_cursor_of_a_checkpoint_names_the_continuation_block_and_the_head_its_genesis(
    recorded: Recorded, tmp_path: Path
) -> None:
    _start(recorded, tmp_path, "b", ticks=3)
    clone = tmp_path / "b"
    manifest = json.loads((clone / "clone.json").read_bytes())
    entry = _receipt(clone)[-1]
    assert {line["cursor"]["block"] for line in _body_lines(clone, entry)} == {
        manifest["preimage"]["clone"]
    }
    leaves = (clone / "leaves.ndjson").read_bytes().splitlines()
    assert leaves[0] == leaf_mod.genesis_leaf(manifest["genesis"])
    assert entry.head == leaf_mod.head(leaves[: entry.tick + 1])


# -- a resume gives the bytes of one run, at --jobs 1 and 4 ------------------------------------


def _record(base: Path, jobs: int) -> Recorded:
    target = prepare(base, name=f"jobs-{jobs}")
    state = base / f"state-jobs-{jobs}"
    planned = plan_module.plan(target, state_dir=state, kernel=KERNEL_V2.version, stage=False)
    assert planned.success, planned.stderr
    applied = apply_module.apply(
        target, run_id=planned.artifacts["run_id"], state_dir=state, jobs=jobs
    )
    assert applied.success, applied.stderr
    return Recorded(target, state, planned.artifacts["run_id"])


def _record_bytes(clone: Path) -> Dict[str, bytes]:
    found = {"leaves.ndjson": (clone / "leaves.ndjson").read_bytes()}
    for path in sorted((clone / "segments").rglob("*")):
        if path.is_file():
            found[path.relative_to(clone).as_posix()] = path.read_bytes()
    return found


@pytest.mark.parametrize("jobs", [1, 4])
def test_a_resumed_clone_writes_the_bytes_of_an_uninterrupted_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, jobs: int
) -> None:
    held = _record(tmp_path, jobs)
    # The clone's own regeneration of genesis runs at the same --jobs.
    monkeypatch.setattr(apply_module, "apply", functools.partial(apply_module.apply, jobs=jobs))
    whole = _start(held, tmp_path, "whole", ticks=10)
    _start(held, tmp_path, "cut", ticks=3)
    step_clone(tmp_path / "cut", ticks=4)
    resumed = resume_clone(tmp_path / "cut", ticks=3)
    assert resumed.resumed_from == 7 and resumed.head == whole.head
    assert _record_bytes(tmp_path / "cut") == _record_bytes(tmp_path / "whole")
    genesis = resume_clone(tmp_path / "cut", ticks=0, from_genesis=True)
    assert genesis.head == whole.head


# -- a clone with no receipt, damaged genesis blobs, a damaged receipt, a body past the ceiling -


@pytest.mark.parametrize("removed", [("checkpoints.json",), ("checkpoints.json", "checkpoints")])
def test_a_clone_with_no_receipt_starts_its_checkpoints_again_from_genesis(
    recorded: Recorded, tmp_path: Path, removed: Any
) -> None:
    _start(recorded, tmp_path, "bare", ticks=3)
    clone = tmp_path / "bare"
    for name in removed:
        target = clone / name
        shutil.rmtree(target) if target.is_dir() else target.unlink()
    first = step_clone(clone, ticks=1)
    assert first.resumed_from is None and first.regenerated == 3
    assert [entry.tick for entry in _receipt(clone)] == [0, 4]
    second = step_clone(clone, ticks=1)
    assert second.resumed_from == 4 and second.head == _start(recorded, tmp_path, "r", ticks=5).head
    assert clone_status(clone).checkpoints == (0, 4, 5)


def test_from_genesis_replaces_a_damaged_genesis_blob(recorded: Recorded, tmp_path: Path) -> None:
    _start(recorded, tmp_path, "g", ticks=3)
    clone = tmp_path / "g"
    path = _store(clone) / "blobs" / "sha256" / _receipt(clone)[0].header.hex
    os.chmod(path, 0o600)
    data = bytearray(path.read_bytes())
    data[3] ^= 1
    path.write_bytes(bytes(data))
    report = resume_clone(clone, ticks=1, from_genesis=True)
    assert report.head == _start(recorded, tmp_path, "r", ticks=4).head
    entries = _receipt(clone)
    assert [entry.tick for entry in entries] == [0, 4]
    assert _header(clone, entries[0])["tick"] == 0
    assert set(_blobs(clone)) == {item.header.hex for item in entries} | {
        _header(clone, item)["body"]["digest"][7:] for item in entries
    }


def test_a_store_the_prune_refuses_keeps_its_blobs_and_the_run_goes_on(
    recorded: Recorded, tmp_path: Path
) -> None:
    _start(recorded, tmp_path, "d", ticks=2)
    clone = tmp_path / "d"
    (_store(clone) / "blobs" / "sha256" / ("ef" * 32)).mkdir()
    report = step_clone(clone, ticks=2)
    assert report.tick == 4 and [entry.tick for entry in _receipt(clone)] == [0, 2, 4]
    assert any("a directory among its blobs" in note for note in report.notes)
    receipt = (clone / "checkpoints.json").read_bytes()
    with pytest.raises(FluxError) as refused:
        resume_clone(clone, ticks=0, from_genesis=True)
    assert refused.value.code.code == "FLX-3802" and "directory" in str(refused.value)
    # Refused before anything was removed: the receipt and its checkpoints stand.
    assert (clone / "checkpoints.json").read_bytes() == receipt
    assert step_clone(clone, ticks=1).resumed_from == 4


def test_status_names_a_receipt_that_does_not_hold_rather_than_refusing(
    recorded: Recorded, tmp_path: Path
) -> None:
    _start(recorded, tmp_path, "s", ticks=2)
    clone = tmp_path / "s"
    (clone / "checkpoints.json").write_bytes(b"not a receipt")
    held = clone_status(clone)
    assert held.tick == 2 and held.checkpoints == ()
    assert held.checkpoint_problem is not None and "line feed" in held.checkpoint_problem
    with pytest.raises(FluxError) as refused:
        step_clone(clone, ticks=1)
    assert refused.value.code.code == "FLX-3409"


def test_a_body_past_the_ceiling_turns_checkpoints_off_and_the_run_goes_on(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _start(recorded, tmp_path, "big", ticks=2)
    clone = tmp_path / "big"
    monkeypatch.setattr(checkpoint_mod, "EVERY_TICKS", 1)
    monkeypatch.setattr(checkpoint_mod, "over_ceiling", lambda plain: True)
    report = step_clone(clone, ticks=3)
    assert report.tick == 5 and report.stopped == "ticks"
    assert any("checkpoints are off from tick 3" in note for note in report.notes)
    assert [entry.tick for entry in _receipt(clone)] == [0, 2]
    monkeypatch.undo()
    assert step_clone(clone, ticks=1).head == _start(recorded, tmp_path, "r", ticks=6).head


# -- after the runtime review ------------------------------------------------------------------


@pytest.mark.parametrize("left", ["empty", "no sha256"])
def test_a_store_a_crash_left_half_laid_out_does_not_block_a_resume(
    recorded: Recorded, tmp_path: Path, left: str
) -> None:
    _start(recorded, tmp_path, "half", ticks=3)
    clone = tmp_path / "half"
    shutil.rmtree(_store(clone))
    _store(clone).mkdir()
    if left == "no sha256":
        (_store(clone) / "blobs").mkdir()
    (clone / "checkpoints.json").unlink()
    report = resume_clone(clone, ticks=1)
    assert report.head == _start(recorded, tmp_path, "r", ticks=4).head
    assert [entry.tick for entry in _receipt(clone)] == [0, 4]


def test_a_signal_while_the_stop_checkpoint_is_written_does_not_cut_it(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import signal as signal_mod

    _start(recorded, tmp_path, "sig", ticks=2)
    clone = tmp_path / "sig"
    real = checkpoint_mod.write_checkpoint

    def interrupted(*args: Any, **kwargs: Any) -> Any:
        os.kill(os.getpid(), signal_mod.SIGINT)
        return real(*args, **kwargs)

    monkeypatch.setattr(checkpoint_mod, "write_checkpoint", interrupted)
    report = step_clone(clone, ticks=2)
    assert report.tick == 4 and _receipt(clone)[-1].tick == 4


def test_a_from_genesis_resume_that_is_refused_keeps_the_old_checkpoints(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.clone import run as run_module

    _start(recorded, tmp_path, "keep", ticks=4)
    clone = tmp_path / "keep"
    before = (clone / "checkpoints.json").read_bytes(), _blobs(clone)
    original = run_module._Stream.tick_bytes

    def changed(self: Any, end_ms: int) -> bytes:
        return original(self, end_ms) + b"[0]\n"

    monkeypatch.setattr(run_module._Stream, "tick_bytes", changed)
    with pytest.raises(FluxError) as refused:
        resume_clone(clone, ticks=1, from_genesis=True)
    assert refused.value.code.code == "FLX-3407"
    assert ((clone / "checkpoints.json").read_bytes(), _blobs(clone)) == before


def test_status_and_the_report_say_when_a_kept_header_stops_the_prune(
    recorded: Recorded, tmp_path: Path
) -> None:
    _start(recorded, tmp_path, "np", ticks=2)
    clone = tmp_path / "np"
    path = _store(clone) / "blobs" / "sha256" / _receipt(clone)[0].header.hex
    os.chmod(path, 0o600)
    path.write_bytes(path.read_bytes()[:-1])
    report = step_clone(clone, ticks=1)
    assert report.stopped == "ticks"
    assert any("the store is not pruned" in note for note in report.notes)
    assert "not pruned" in (clone_status(clone).checkpoint_problem or "")
    resume_clone(clone, ticks=0, from_genesis=True)
    assert clone_status(clone).checkpoint_problem is None


def test_a_body_is_encoded_line_by_line_and_refused_out_of_order() -> None:
    from flux_engine.clone.checkpoint import BodyLine, encode_body

    cursor: Dict[str, Any] = {"x": "y"}
    lines = [BodyLine("a", 2, cursor, False), BodyLine("b", 1, cursor, True)]
    assert encode_body(iter(lines)) == encode_body(lines)
    assert encode_body(lines, limit=10) is None
    with pytest.raises(ValueError):
        encode_body(list(reversed(lines)))


# -- after the security review -----------------------------------------------------------------


def test_a_header_that_does_not_hold_is_refused_before_the_body_is_read(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _start(recorded, tmp_path, "cheap", ticks=4)
    clone = tmp_path / "cheap"
    _rewrite(clone, tick=4, header=lambda d: d.update(kernel="0.1.0"))
    body = _header(clone, _receipt(clone)[-1])["body"]["digest"]
    real = blobs_mod.read_blob
    read: List[str] = []

    def watched(root: Any, descriptor: Any) -> bytes:
        read.append(descriptor.digest)
        return real(root, descriptor)

    monkeypatch.setattr(blobs_mod, "read_blob", watched)
    with pytest.raises(FluxError, match="another kernel"):
        step_clone(clone, ticks=1)
    assert read and body not in read


def test_a_body_stated_larger_than_its_entities_lines_is_refused_before_it_is_read(
    recorded: Recorded, tmp_path: Path
) -> None:
    _start(recorded, tmp_path, "lines", ticks=4)
    clone = tmp_path / "lines"
    # Under the 1 GiB ceiling, but more than one 1 MiB line for each of the fleet's entities.
    _rewrite(clone, tick=4, header=lambda d: d["plain"].update(size=512 * 1024 * 1024))
    with pytest.raises(FluxError) as refused:
        step_clone(clone, ticks=1)
    assert "more than its entities' lines can hold" in str(refused.value)


def test_a_body_with_more_lines_than_entities_is_refused() -> None:
    from flux_engine.clone.checkpoint import BodyLine, CheckpointError, _decode_body, encode_body

    cursor: Dict[str, Any] = {"x": "y"}
    plain = encode_body([BodyLine("a", n, cursor, False) for n in range(3)])
    assert plain is not None
    with pytest.raises(CheckpointError, match="more lines than its 2 entities"):
        _decode_body(plain, ["a"], 1, entities=2)


@pytest.mark.parametrize("where", ["receipt", "header"])
def test_deep_nesting_is_a_refusal_not_a_recursion_error(
    recorded: Recorded, tmp_path: Path, where: str
) -> None:
    _start(recorded, tmp_path, "deep", ticks=2)
    clone = tmp_path / "deep"
    deep = b"[" * 2000 + b"]" * 2000
    if where == "receipt":
        (clone / "checkpoints.json").write_bytes(deep + b"\n")
        assert clone_status(clone).checkpoint_problem is not None
    else:
        written = write_blob(_store(clone), RECORD_JSON, deep)
        receipt = json.loads((clone / "checkpoints.json").read_bytes())
        receipt["checkpoints"][-1]["header"] = written.as_document()
        (clone / "checkpoints.json").write_bytes(canonical_bytes(receipt) + b"\n")
    with pytest.raises(FluxError) as refused:
        step_clone(clone, ticks=1)
    assert refused.value.code.code == "FLX-3409"


def test_a_receipt_longer_than_its_most_entries_is_refused_before_it_is_parsed(
    recorded: Recorded, tmp_path: Path
) -> None:
    _start(recorded, tmp_path, "long", ticks=1)
    clone = tmp_path / "long"
    (clone / "checkpoints.json").write_bytes(b" " * (64 * 1024 + 1) + b"\n")
    held = clone_status(clone)
    assert held.checkpoint_problem is not None and "longer than" in held.checkpoint_problem


def test_a_refused_descriptor_names_no_member_of_the_blob(
    recorded: Recorded, tmp_path: Path
) -> None:
    _start(recorded, tmp_path, "member", ticks=2)
    clone = tmp_path / "member"
    _rewrite(clone, tick=2, header=lambda d: d["body"].update({"MEMBER-CANARY": "x"}))
    with pytest.raises(FluxError) as refused:
        step_clone(clone, ticks=1)
    assert refused.value.code.code == "FLX-3409" and "MEMBER-CANARY" not in str(refused.value)


def test_a_resume_past_a_newer_format_writes_a_checkpoint_of_its_own_at_the_stop(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(checkpoint_mod, "EVERY_TICKS", 2)
    _start(recorded, tmp_path, "fmt", ticks=4)
    clone = tmp_path / "fmt"
    _rewrite(clone, tick=4, header=lambda d: d.update(checkpoint="flux-clone-checkpoint/9"))
    first = step_clone(clone, ticks=0)
    assert first.resumed_from == 2 and first.regenerated == 2
    assert _header(clone, _receipt(clone)[-1])["checkpoint"] == "flux-clone-checkpoint/1"
    again = step_clone(clone, ticks=0)
    assert again.resumed_from == 4 and again.regenerated == 0


def test_a_kept_checkpoint_of_another_format_is_named_as_such_when_it_stops_the_prune(
    recorded: Recorded, tmp_path: Path
) -> None:
    _start(recorded, tmp_path, "older", ticks=2)
    clone = tmp_path / "older"
    _rewrite(clone, tick=0, header=lambda d: d.update(checkpoint="flux-clone-checkpoint/9"))
    report = step_clone(clone, ticks=1)
    assert any("tick 0 is of another format" in note for note in report.notes)
    assert "of another format" in (clone_status(clone).checkpoint_problem or "")


def test_a_receipt_that_does_not_read_back_is_named_in_the_run(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = CloneDirectory.write_receipt

    def unreadable(self: Any, data: bytes) -> None:
        real(self, data[:-2] + b"\n")

    monkeypatch.setattr(CloneDirectory, "write_receipt", unreadable)
    report = _start(recorded, tmp_path, "rb", ticks=1)
    assert any("does not read back" in note for note in report.notes)


def test_a_good_prune_clears_an_earlier_note(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(checkpoint_mod, "EVERY_TICKS", 1)
    _start(recorded, tmp_path, "clear", ticks=1)
    clone = tmp_path / "clear"
    _rewrite(clone, tick=1, header=lambda d: d.update(checkpoint="flux-clone-checkpoint/9"))
    # Tick 1's checkpoint of another format falls out of the kept set at tick 5.
    report = step_clone(clone, ticks=5)
    assert report.notes == ()
