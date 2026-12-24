# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``flux_engine.safeio``: writes and reads that never follow a link."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.safeio import (
    append_text,
    is_inside,
    is_regular_file,
    open_append,
    read_bytes_nofollow,
    read_text_nofollow,
    refuse_links_within,
    require_real_directory,
    write_blocks_atomic,
    write_bytes_atomic,
    write_text_atomic,
    write_text_new,
)

pytestmark = pytest.mark.unit

SYMLINKS = pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symbolic links")


def _victim(tmp_path: Path) -> Path:
    victim = tmp_path / "outside" / "victim.txt"
    victim.parent.mkdir()
    victim.write_text("original", encoding="utf-8")
    return victim


@SYMLINKS
@pytest.mark.parametrize(
    "write",
    [
        write_text_atomic,
        lambda p, t: write_bytes_atomic(p, t.encode()),
        lambda p, t: write_blocks_atomic(p, [t[:1].encode(), t[1:].encode()]),
    ],
)
def test_an_atomic_write_replaces_a_link_and_leaves_its_target_alone(tmp_path: Path, write) -> None:
    victim = _victim(tmp_path)
    target = tmp_path / "state" / "out.txt"
    target.parent.mkdir()
    target.symlink_to(victim)

    write(target, "new")

    assert victim.read_text(encoding="utf-8") == "original"
    assert not target.is_symlink()
    assert target.read_text(encoding="utf-8") == "new"


def test_an_atomic_write_leaves_no_staged_file_and_makes_parents(tmp_path: Path) -> None:
    target = tmp_path / "a" / "b" / "out.txt"
    write_text_atomic(target, "x\n")
    assert [p.name for p in target.parent.iterdir()] == ["out.txt"]


def test_an_atomic_write_does_not_translate_newlines(tmp_path: Path) -> None:
    target = tmp_path / "out.txt"
    write_text_atomic(target, "a\nb\n")
    assert target.read_bytes() == b"a\nb\n"


def test_blocks_written_atomically_are_the_file_their_bytes_joined_make(tmp_path: Path) -> None:
    blocks = [b"[1]\n[2]\n", b"", b"[3]\n"]
    write_blocks_atomic(tmp_path / "blocks.ndjson", blocks)
    write_bytes_atomic(tmp_path / "joined.ndjson", b"".join(blocks))
    assert (tmp_path / "blocks.ndjson").read_bytes() == (tmp_path / "joined.ndjson").read_bytes()
    write_blocks_atomic(tmp_path / "none.ndjson", [])
    assert (tmp_path / "none.ndjson").read_bytes() == b""
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "blocks.ndjson",
        "joined.ndjson",
        "none.ndjson",
    ]


def test_a_new_name_is_created_whole_and_nothing_is_staged_beside_it(tmp_path: Path) -> None:
    target = tmp_path / "new.txt"
    assert write_text_new(target, "line\r\n") == target
    assert target.read_bytes() == b"line\r\n"
    assert [path.name for path in tmp_path.iterdir()] == ["new.txt"]


def test_a_name_that_is_taken_is_never_replaced(tmp_path: Path) -> None:
    target = tmp_path / "taken.txt"
    target.write_text("original", encoding="utf-8")
    with pytest.raises(FileExistsError):
        write_text_new(target, "other")
    assert target.read_text(encoding="utf-8") == "original"
    assert [path.name for path in tmp_path.iterdir()] == ["taken.txt"]


@SYMLINKS
def test_a_link_at_the_name_is_not_written_through_even_when_it_dangles(tmp_path: Path) -> None:
    victim = _victim(tmp_path)
    live = tmp_path / "live-link"
    live.symlink_to(victim)
    dangling = tmp_path / "dangling-link"
    dangling.symlink_to(tmp_path / "outside" / "not-yet.txt")
    for link in (live, dangling):
        with pytest.raises(FileExistsError):
            write_text_new(link, "written through")
    assert victim.read_text(encoding="utf-8") == "original"
    assert not (tmp_path / "outside" / "not-yet.txt").exists()


def test_a_missing_directory_is_not_made(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        write_text_new(tmp_path / "absent" / "new.txt", "text")
    assert not (tmp_path / "absent").exists()


def test_a_filesystem_that_cannot_link_is_a_catalogued_refusal_with_nothing_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_links(*_args: object, **_kwargs: object) -> None:
        raise NotImplementedError("links are not supported")

    monkeypatch.setattr(os, "link", no_links)
    with pytest.raises(FluxError) as caught:
        write_text_new(tmp_path / "new.txt", "text")
    assert caught.value.code.code == "FLX-2117"
    assert list(tmp_path.iterdir()) == []


def test_a_name_near_the_limit_of_the_file_system_can_still_be_written(tmp_path: Path) -> None:
    name = "n" * 240 + ".txt"
    assert write_text_new(tmp_path / name, "text").name == name
    assert write_text_atomic(tmp_path / ("m" * 240 + ".txt"), "text").exists()
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith(".")) == []


def test_a_staged_file_that_cannot_be_removed_after_the_link_does_not_fail_the_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = Path.unlink

    def refuse(self: Path, missing_ok: bool = False) -> None:
        if self.name.endswith(".tmp"):
            raise PermissionError("cannot remove")
        real(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", refuse)
    target = write_text_new(tmp_path / "out.txt", "text")
    assert target.read_text(encoding="utf-8") == "text"


def test_running_out_of_staged_names_is_not_reported_as_a_taken_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import secrets

    monkeypatch.setattr(secrets, "token_hex", lambda _n: "00")
    (tmp_path / ".d.txt-00.tmp").write_text("x", encoding="utf-8")
    with pytest.raises(OSError) as caught:
        write_text_new(tmp_path / "d.txt", "text")
    assert not isinstance(caught.value, FileExistsError)
    assert not (tmp_path / "d.txt").exists()


@pytest.mark.skipif(not os.path.isdir("/dev/fd"), reason="needs /dev/fd")
def test_a_descriptor_is_not_leaked_when_the_stream_cannot_be_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = len(os.listdir("/dev/fd"))

    def broken(*_args: object, **_kwargs: object) -> None:
        raise OSError(24, "too many open files")

    monkeypatch.setattr(os, "fdopen", broken)
    with pytest.raises(OSError):
        write_text_new(tmp_path / "out.txt", "text")
    monkeypatch.undo()
    assert len(os.listdir("/dev/fd")) == before
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("number", ["ENOTSUP", "EOPNOTSUPP", "EPERM", "EMLINK"])
def test_a_filesystem_that_has_no_hard_links_is_a_refusal_never_a_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, number: str
) -> None:
    import errno

    def no_links(*_args: object, **_kwargs: object) -> None:
        raise OSError(getattr(errno, number), "no links")

    monkeypatch.setattr(os, "link", no_links)
    with pytest.raises(FluxError) as caught:
        write_text_new(tmp_path / "new.txt", "text")
    assert caught.value.code.code == "FLX-2117"
    assert "hard link" in str(caught.value)
    assert list(tmp_path.iterdir()) == []


def test_a_directory_that_may_not_be_written_is_not_called_a_missing_link_feature(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno

    def denied(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(os, "link", denied)
    with pytest.raises(PermissionError):
        write_text_new(tmp_path / "new.txt", "text")


def test_the_mode_a_new_file_is_given_is_the_one_asked_for(tmp_path: Path) -> None:
    import stat as stat_module

    target = write_text_new(tmp_path / "private.txt", "text", mode=0o600)
    assert stat_module.S_IMODE(target.stat().st_mode) == 0o600


@SYMLINKS
def test_a_staged_file_swapped_for_a_link_before_it_is_linked_is_refused_and_not_left_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    victim = _victim(tmp_path)
    real = os.link

    def swap_then_link(source: Any, target: Any, **kwargs: Any) -> None:
        Path(source).unlink()
        Path(source).symlink_to(victim)
        real(source, target, **kwargs)

    monkeypatch.setattr(os, "link", swap_then_link)
    out = tmp_path / "out"
    out.mkdir()
    with pytest.raises(FluxError) as caught:
        write_text_new(out / "new.txt", "text")
    assert caught.value.code.code == "FLX-2117"
    assert victim.read_text(encoding="utf-8") == "original"
    assert list(out.iterdir()) == []


@SYMLINKS
def test_a_swap_whose_cleanup_fails_is_still_the_catalogued_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    victim = _victim(tmp_path)
    real_link = os.link
    real_unlink = Path.unlink

    def swap_then_link(source: Any, target: Any, **kwargs: Any) -> None:
        Path(source).unlink()
        Path(source).symlink_to(victim)
        real_link(source, target, **kwargs)

    def no_unlink(self: Path, missing_ok: bool = False) -> None:
        if self.name == "new.txt":
            raise PermissionError("cannot remove")
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(os, "link", swap_then_link)
    monkeypatch.setattr(Path, "unlink", no_unlink)
    out = tmp_path / "out"
    out.mkdir()
    with pytest.raises(FluxError) as caught:
        write_text_new(out / "new.txt", "text")
    assert caught.value.code.code == "FLX-2117"
    assert victim.read_text(encoding="utf-8") == "original"


def test_a_name_that_cannot_be_inspected_after_the_link_is_the_catalogued_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = os.lstat

    def fail(path: Any, *args: Any, **kwargs: Any) -> Any:
        if Path(path).name == "new.txt":
            raise FileNotFoundError("gone")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", fail)
    with pytest.raises(FluxError) as caught:
        write_text_new(tmp_path / "new.txt", "text")
    assert caught.value.code.code == "FLX-2117"


def test_a_staged_name_keeps_at_most_a_hundred_bytes_of_the_name_and_whole_characters() -> None:
    from flux_engine.safeio import _short

    wide = "\u6f22" * 80
    cut = _short(wide)
    assert len(cut.encode("utf-8")) <= 100
    assert wide.startswith(cut) and len(cut) == 33
    assert _short("a" * 300) == "a" * 100
    assert _short("short.txt") == "short.txt"


def test_a_long_name_of_wide_characters_can_still_be_written(tmp_path: Path) -> None:
    name = "\u6f22" * 80 + ".txt"
    assert write_text_new(tmp_path / name, "text").name == name
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".")] == []


@SYMLINKS
def test_an_append_to_a_link_is_refused_and_writes_nothing(tmp_path: Path) -> None:
    victim = _victim(tmp_path)
    target = tmp_path / "state" / "lineage.ndjson"
    target.parent.mkdir()
    target.symlink_to(victim)

    with pytest.raises(FluxError) as refused:
        append_text(target, "line\n")

    assert refused.value.code.code == "FLX-2117"
    assert victim.read_text(encoding="utf-8") == "original"


def test_an_append_to_a_directory_is_refused(tmp_path: Path) -> None:
    (tmp_path / "lineage.ndjson").mkdir()
    with pytest.raises(FluxError) as refused:
        append_text(tmp_path / "lineage.ndjson", "line\n")
    assert refused.value.code.code == "FLX-2117"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
def test_an_append_to_a_pipe_is_refused_without_blocking(tmp_path: Path) -> None:
    pipe = tmp_path / "lineage.ndjson"
    os.mkfifo(pipe)
    with pytest.raises(FluxError) as refused:
        append_text(pipe, "line\n")
    assert refused.value.code.code == "FLX-2117"


def test_an_append_creates_and_then_extends_a_regular_file(tmp_path: Path) -> None:
    target = tmp_path / "new" / "lineage.ndjson"
    append_text(target, "one\n")
    with open_append(target) as stream:
        stream.write(b"two\n")
    assert target.read_bytes() == b"one\ntwo\n"


@SYMLINKS
def test_a_read_of_a_link_is_a_catalogued_refusal_that_is_also_an_oserror(tmp_path: Path) -> None:
    victim = _victim(tmp_path)
    target = tmp_path / "ledger.ndjson"
    target.symlink_to(victim)
    with pytest.raises(FluxError) as refused:
        read_bytes_nofollow(target)
    assert refused.value.code.code == "FLX-2117"
    assert isinstance(refused.value, OSError)
    assert not is_regular_file(target)


def test_a_read_of_a_directory_is_a_catalogued_refusal_and_a_missing_name_is_not(
    tmp_path: Path,
) -> None:
    with pytest.raises(FluxError) as refused:
        read_bytes_nofollow(tmp_path)
    assert refused.value.code.code == "FLX-2117"
    with pytest.raises(OSError) as missing:
        read_bytes_nofollow(tmp_path / "missing")
    assert not isinstance(missing.value, FluxError)


def test_an_atomic_write_syncs_the_directory_that_holds_the_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine import safeio

    synced = []
    monkeypatch.setattr(safeio, "_fsync_directory", lambda directory, **_: synced.append(directory))
    write_text_atomic(tmp_path / "sub" / "f.txt", "x")
    assert synced == [tmp_path / "sub"]


def test_a_junction_is_treated_as_a_link(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    directory = tmp_path / "runs"
    directory.mkdir()
    monkeypatch.setattr(os.path, "isjunction", lambda path: Path(path) == directory, raising=False)
    with pytest.raises(FluxError) as refused:
        require_real_directory(directory)
    assert refused.value.code.code == "FLX-2118"
    assert not is_regular_file(directory)


@SYMLINKS
def test_a_read_of_a_link_to_a_device_is_refused_not_streamed(tmp_path: Path) -> None:
    target = tmp_path / "ledger.ndjson"
    target.symlink_to("/dev/zero")
    with pytest.raises(OSError):
        read_text_nofollow(target)


def test_a_read_of_a_directory_or_a_missing_name_is_an_oserror(tmp_path: Path) -> None:
    with pytest.raises(OSError):
        read_bytes_nofollow(tmp_path)
    with pytest.raises(OSError):
        read_bytes_nofollow(tmp_path / "missing")


def test_a_read_of_a_regular_file_returns_its_bytes(tmp_path: Path) -> None:
    target = tmp_path / "f"
    target.write_bytes(b"\x00abc")
    assert read_bytes_nofollow(target) == b"\x00abc"
    assert read_text_nofollow(target) == "\x00abc"
    assert is_regular_file(target)


@SYMLINKS
def test_a_linked_directory_is_refused_by_name(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "runs"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(FluxError) as refused:
        require_real_directory(link, create=True)
    assert refused.value.code.code == "FLX-2118"


def test_a_file_where_a_directory_belongs_is_refused(tmp_path: Path) -> None:
    (tmp_path / "runs").write_text("x", encoding="utf-8")
    with pytest.raises(FluxError) as refused:
        require_real_directory(tmp_path / "runs", create=True)
    assert refused.value.code.code == "FLX-2118"


def test_a_real_or_missing_directory_is_accepted(tmp_path: Path) -> None:
    assert require_real_directory(tmp_path / "missing") == tmp_path / "missing"
    assert not (tmp_path / "missing").exists()
    made = require_real_directory(tmp_path / "a" / "b", create=True)
    assert made.is_dir()


@SYMLINKS
def test_a_link_anywhere_under_a_directory_is_found(tmp_path: Path) -> None:
    root = tmp_path / "run"
    (root / "emits").mkdir(parents=True)
    refuse_links_within(root)
    (root / "emits" / "x.ndjson").symlink_to(tmp_path)
    with pytest.raises(FluxError) as refused:
        refuse_links_within(root)
    assert refused.value.code.code == "FLX-2118"


# --- the sites outside the stages that write under the state directory ----------


def _event():
    from flux_engine.api.lineage import LineageEvent, LineageEventType

    return LineageEvent(
        event_type=LineageEventType.START,
        event_time="2026-01-01T00:00:00Z",
        run_id="r",
        job_namespace="flux://x",
        job_name="j",
    )


def test_a_path_is_inside_a_directory_by_its_ancestors(tmp_path: Path) -> None:
    root = tmp_path / "state"
    (root / "runs").mkdir(parents=True)

    assert is_inside(root, root)
    assert is_inside(root / "runs", root)
    assert is_inside(root / "runs" / "card.json", root), "a name that is not there yet"
    assert is_inside(root / "runs" / "missing" / "deep" / "card.json", root)
    assert not is_inside(tmp_path / "other" / "card.json", root)
    assert not is_inside(
        tmp_path / "state-copy" / "card.json", root
    ), "a shared prefix is no parent"
    assert not is_inside(tmp_path, root), "a parent of the directory is not inside it"


@SYMLINKS
def test_a_path_under_a_link_to_a_directory_is_inside_it(tmp_path: Path) -> None:
    root = tmp_path / "state"
    root.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(root, target_is_directory=True)

    assert is_inside(alias / "card.json", root)


def test_a_spelling_the_file_system_folds_is_inside(tmp_path: Path) -> None:
    root = tmp_path / "State"
    root.mkdir()
    folded = tmp_path / "STATE"
    if not folded.exists():
        pytest.skip("the file system tells letter cases apart")

    assert is_inside(folded / "card.json", root)


@SYMLINKS
def test_the_lineage_emitter_refuses_to_append_through_a_link(tmp_path: Path) -> None:
    from flux_engine.lineage.emitter import NdjsonLineageEmitter

    victim = _victim(tmp_path)
    target = tmp_path / "run" / "lineage.ndjson"
    target.parent.mkdir()
    target.symlink_to(victim)

    with pytest.raises(FluxError) as refused:
        NdjsonLineageEmitter(path=target).emit(_event())

    assert refused.value.code.code == "FLX-2117"
    assert victim.read_text(encoding="utf-8") == "original"


@SYMLINKS
def test_the_decision_log_replaces_links_at_both_ledgers(tmp_path: Path) -> None:
    from flux_engine.governance.audit import DecisionAuditLog

    out = tmp_path / "run"
    out.mkdir()
    victims = []
    for name in ("decisions.ndjson", "decisions.meta.ndjson"):
        victim = out.parent / f"victim-{name}"
        victim.write_text("original", encoding="utf-8")
        (out / name).symlink_to(victim)
        victims.append(victim)

    DecisionAuditLog().write(out)

    assert [v.read_text(encoding="utf-8") for v in victims] == ["original", "original"]
    assert not (out / "decisions.ndjson").is_symlink()
    assert not (out / "decisions.meta.ndjson").is_symlink()


@SYMLINKS
def test_the_decision_log_refuses_a_directory_that_is_a_link(tmp_path: Path) -> None:
    from flux_engine.governance.audit import DecisionAuditLog

    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "run").symlink_to(real, target_is_directory=True)
    with pytest.raises(FluxError) as refused:
        DecisionAuditLog().write(tmp_path / "run")
    assert refused.value.code.code == "FLX-2118"
    assert not list(real.iterdir())


@SYMLINKS
def test_the_calibration_provenance_replaces_a_link(tmp_path: Path) -> None:
    from decimal import Decimal

    from flux_engine.calibrate.provenance import write_calibration_provenance

    victim = _victim(tmp_path)
    target = tmp_path / "calibration.json"
    target.symlink_to(victim)

    write_calibration_provenance(
        target, world_ref="w", dials={"d": Decimal("1")}, generated_at="2026-01-01T00:00:00Z"
    )

    assert victim.read_text(encoding="utf-8") == "original"
    assert not target.is_symlink()
    assert target.read_text(encoding="utf-8").startswith("{")


@SYMLINKS
def test_the_sink_receipts_replace_a_link(tmp_path: Path) -> None:
    from flux_engine.sinks.receipts import SinkReceipt
    from flux_engine.stages.deliver import write_receipts
    from flux_engine.stages.layout import RunLayout

    layout = RunLayout.for_state_dir(tmp_path / "state", "0123456789abcdef")
    layout.run_dir.mkdir(parents=True)
    victim = _victim(tmp_path)
    layout.sink_receipts_path.symlink_to(victim)
    receipt = SinkReceipt(
        sink="memory",
        run_id=layout.run_id,
        expose_id="e",
        output_digest="sha256:" + "0" * 64,
        rows=0,
        target="memory",
    )

    write_receipts(layout, [receipt])

    assert victim.read_text(encoding="utf-8") == "original"
    assert not layout.sink_receipts_path.is_symlink()


# -- a flush to the drive --------------------------------------------------------------------


class _Calls:
    """Records the ``fcntl`` and ``fsync`` calls a flush makes, and answers the first with *error*."""

    def __init__(self, error: "int | None" = None) -> None:
        self.error = error
        self.seen: "list[str]" = []

    def fcntl(self, descriptor: int, command: int) -> int:
        self.seen.append(f"fcntl {command}")
        if self.error is not None:
            raise OSError(self.error, os.strerror(self.error))
        return 0

    def fsync(self, descriptor: int) -> None:
        self.seen.append("fsync")


def _flush(monkeypatch: pytest.MonkeyPatch, calls: _Calls, *, to_drive: bool) -> None:
    import fcntl

    from flux_engine import safeio

    monkeypatch.setattr(safeio, "_F_FULLFSYNC", 51)  # as on macOS, on any host
    monkeypatch.setattr(fcntl, "fcntl", calls.fcntl)
    monkeypatch.setattr(os, "fsync", calls.fsync)
    safeio.sync_file(7, to_drive=to_drive)


needs_fcntl = pytest.mark.skipif(os.name != "posix", reason="needs fcntl")


@needs_fcntl
def test_a_flush_to_the_drive_asks_for_f_fullfsync_where_there_is_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _Calls()
    _flush(monkeypatch, calls, to_drive=True)
    assert calls.seen == ["fcntl 51"]


@needs_fcntl
def test_a_plain_flush_is_fsync_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _Calls()
    _flush(monkeypatch, calls, to_drive=False)
    assert calls.seen == ["fsync"]


@needs_fcntl
@pytest.mark.parametrize("error", ["ENOTSUP", "ENOTTY", "EINVAL"])
def test_a_filesystem_without_f_fullfsync_gets_fsync(
    monkeypatch: pytest.MonkeyPatch, error: str
) -> None:
    import errno

    calls = _Calls(getattr(errno, error))
    _flush(monkeypatch, calls, to_drive=True)
    assert calls.seen == ["fcntl 51", "fsync"]


@needs_fcntl
def test_a_flush_that_fails_for_another_reason_is_the_callers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import errno

    calls = _Calls(errno.EIO)
    with pytest.raises(OSError) as failed:
        _flush(monkeypatch, calls, to_drive=True)
    assert failed.value.errno == errno.EIO and calls.seen == ["fcntl 51"]


@needs_fcntl
def test_where_the_drive_needs_no_extra_flush_a_flush_to_it_is_fsync(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from flux_engine import safeio

    calls = _Calls()
    monkeypatch.setattr(os, "fsync", calls.fsync)
    monkeypatch.setattr(safeio, "_F_FULLFSYNC", None)
    safeio.sync_file(7, to_drive=True)
    assert calls.seen == ["fsync"]


@pytest.mark.skipif(not hasattr(os, "uname") or os.uname().sysname != "Darwin", reason="macOS")
def test_on_macos_the_flush_to_the_drive_is_the_real_f_fullfsync(tmp_path: Path) -> None:
    import fcntl

    from flux_engine import safeio

    assert safeio._F_FULLFSYNC == fcntl.F_FULLFSYNC
    write_bytes_atomic(tmp_path / "receipt.json", b"{}\n", to_drive=True)
    assert (tmp_path / "receipt.json").read_bytes() == b"{}\n"


def test_a_read_with_a_limit_reads_in_pieces_and_stops_at_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import flux_engine.safeio as safeio

    monkeypatch.setattr(safeio, "_READ_PIECE", 3)
    path = tmp_path / "data.bin"
    path.write_bytes(b"abcdefghij")
    assert read_bytes_nofollow(path, limit=4) == b"abcd"
    assert read_bytes_nofollow(path, limit=10**30) == b"abcdefghij"
    assert read_bytes_nofollow(path, limit=0) == b""


@pytest.mark.skipif(os.name != "posix", reason="needs file modes and a umask")
@pytest.mark.parametrize("umask", [0o000, 0o077])
def test_a_write_with_a_mode_gives_the_file_that_mode_whatever_the_umask(
    tmp_path: Path, umask: int
) -> None:
    previous = os.umask(umask)
    try:
        write_bytes_atomic(tmp_path / "private.json", b"{}\n", mode=0o600)
        write_bytes_atomic(tmp_path / "shared.json", b"{}\n", mode=0o644)
    finally:
        os.umask(previous)
    assert (tmp_path / "private.json").stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "shared.json").stat().st_mode & 0o777 == 0o644
    assert (tmp_path / "private.json").read_bytes() == b"{}\n"


@pytest.mark.parametrize(
    ("name", "shown"), [("runs", "runs"), ("läufe 2026", "läufe 2026"), ("a\nb", "a\\nb")]
)
def test_a_refused_name_is_printed_on_one_line(tmp_path: Path, name: str, shown: str) -> None:
    target = tmp_path / name
    target.write_text("x", encoding="utf-8")
    with pytest.raises(FluxError) as refused:
        require_real_directory(target)
    assert "\n" not in str(refused.value) and f"{shown}" in str(refused.value)
    assert ("'" in str(refused.value)) is (name != shown)


@SYMLINKS
def test_a_link_with_a_line_break_in_its_name_is_printed_on_one_line(tmp_path: Path) -> None:
    (tmp_path / "a\nb").symlink_to(tmp_path)
    with pytest.raises(FluxError) as refused:
        refuse_links_within(tmp_path)
    assert "\n" not in str(refused.value) and "a\\nb" in str(refused.value)
    with pytest.raises(FluxError) as refused:
        require_real_directory(tmp_path / "a\nb")
    assert "\n" not in str(refused.value) and "a\\nb" in str(refused.value)
