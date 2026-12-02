# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim clone``: run a recorded world forward on a clock, and check the record (ADR 0043)."""

from __future__ import annotations

import argparse
import json
import os
import shlex
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from flux_engine.cli._args import (
    _BUNDLE_HELP,
    _RUN_ID_HELP,
    _add_json_flag,
    _add_state_dir,
    _digest_type,
)
from flux_engine.cli._output import _print_result
from flux_engine.cli._parser import Example

EXAMPLES: Dict[str, Tuple[Example, ...]] = {
    "clone": (
        Example(
            "fluxsim clone start ./bundle --run-id de72fa4b22711c52 --clone-dir ./clone --ticks 30",
            "start a clone of a recorded run and step it 30 ticks",
        ),
        Example("fluxsim clone status ./clone", "where a clone stands, and its head"),
    ),
    "clone start": (
        Example(
            "fluxsim clone start ./bundle --run-id de72fa4b22711c52 --clone-dir ./clone "
            "--tick PT6H --to 2026-03-01",
            "step a clone in six-hour ticks up to a date",
        ),
    ),
    "clone step": (
        Example(
            "fluxsim clone step ./clone --ticks 7 --pace x3600",
            "step seven more ticks, one world hour per wall second",
        ),
    ),
    "clone resume": (
        Example(
            "fluxsim clone resume ./clone --ticks 7",
            "resume from the latest checkpoint and step seven more ticks",
        ),
        Example(
            "fluxsim clone resume ./clone --from genesis --ticks 0",
            "read no checkpoint: regenerate every tick from the bundle and check each leaf",
        ),
    ),
    "clone status": (Example("fluxsim clone status ./clone --json", "the same, as JSON"),),
    "clone verify": (
        Example(
            "fluxsim clone verify ./clone",
            "read a clone back: its record, the order of its rows and each week's enforced lines",
        ),
        Example(
            "fluxsim clone verify ./clone --through 14 --json",
            "the same through tick 14, as JSON",
        ),
    ),
    "clone try": (
        Example("fluxsim clone try", "ten days of the built-in demo world, in seconds"),
        Example("fluxsim clone try --save ./library", "write the demo world out as a bundle"),
        Example(
            "fluxsim clone try ./library --watch",
            "try a bundle again each time one of its files changes",
        ),
    ),
    "clone replay": (
        Example(
            "fluxsim clone replay ./bundle --run-id de72fa4b22711c52 --through 30 \\\n"
            "    --assert-head sha256:42d923fd6f4b8c0a1e7d59b2c8a4f36e0d15927acb3e8f6410d2b7c95e8a3f01",
            "recompute the head after 30 ticks; refuse unless it is the one asserted",
        ),
    ),
}

_PACE_HELP = (
    "how world time maps to wall time, outside every digest: max (no wait), realtime, xN "
    "(N world seconds per wall second) or live (catch up, then follow the wall clock)"
)
_BEHIND_HELP = (
    "when a paced run falls a whole tick behind: wait (catch up, the default) or fail "
    "(stop with a refusal); a tick is never skipped or reordered"
)


def _add_stop(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--ticks", type=int, default=None, metavar="N", help="stop after N more ticks"
    )
    group.add_argument(
        "--to",
        default=None,
        metavar="T",
        help="stop at the last tick that ends by T, an ISO 8601 date or UTC instant",
    )


def _add_pace(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--pace", default="max", help=_PACE_HELP)
    parser.add_argument("--behind", choices=("wait", "fail"), default="wait", help=_BEHIND_HELP)


def configure(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add ``fluxsim clone`` to *sub*, the commands of the ``fluxsim`` parser."""
    clone_p = sub.add_parser(
        "clone",
        help="run a recorded world forward on a clock: start, step, resume, status, replay, verify",
        description=(
            "A living clone runs the world of a recorded run on past the end of its history, "
            "one tick at a time, and keeps a record any tool can verify: one leaf per tick and a "
            "Merkle tree head over them. Nothing about the pace or where a run paused is in a "
            "digest. No row depends on the tick size, but the head does."
        ),
    )
    clone_sub = clone_p.add_subparsers(dest="clone_command", title="commands", metavar="<command>")

    start_p = clone_sub.add_parser(
        "start",
        help="start a clone of a recorded run",
        description=(
            "Start a clone in a new directory from a bundle and its recorded run. The bundle must "
            "declare a continuation block and be the one the run was made from."
        ),
    )
    start_p.add_argument("bundle", help=_BUNDLE_HELP)
    start_p.add_argument("--run-id", required=True, help=_RUN_ID_HELP)
    start_p.add_argument("--clone-dir", required=True, help="the new directory the clone lives in")
    start_p.add_argument(
        "--tick",
        default="P1D",
        metavar="DURATION",
        help="the length of a tick: whole days, hours, minutes or seconds (default P1D)",
    )
    _add_pace(start_p)
    _add_stop(start_p)
    start_p.add_argument("--simulation-id", default=None, help="the Simulation to clone")
    _add_state_dir(start_p)
    _add_json_flag(start_p)

    step_p = clone_sub.add_parser(
        "step",
        help="step a clone on",
        description=(
            "Step a clone on from its latest checkpoint. The committed ticks after the checkpoint "
            "are regenerated from the bundle and the run first, and the first leaf that differs "
            "from the recorded one is refused."
        ),
    )
    step_p.add_argument("clone", help="the clone directory")
    step_p.add_argument(
        "--bundle", default=None, help="the bundle (default: the one it started from)"
    )
    _add_pace(step_p)
    _add_stop(step_p)
    _add_state_dir(step_p)
    _add_json_flag(step_p)

    resume_p = clone_sub.add_parser(
        "resume",
        help="resume a clone from its latest checkpoint, or from genesis",
        description=(
            "Resume a clone after a stop or a crash. The latest checkpoint the clone keeps is "
            "checked against the recorded leaves, the kernel and the clone, the ticks after it are "
            "regenerated and checked, and the clone steps on. A checkpoint is a cache, trusted only "
            "as far as the clone directory is: with --from genesis no checkpoint is read and every "
            "tick is regenerated from the bundle."
        ),
    )
    resume_p.add_argument("clone", help="the clone directory")
    resume_p.add_argument(
        "--from",
        dest="from_",
        choices=("genesis",),
        default=None,
        help="genesis: read no checkpoint, regenerate every committed tick from the bundle",
    )
    resume_p.add_argument(
        "--bundle", default=None, help="the bundle (default: the one it started from)"
    )
    _add_pace(resume_p)
    _add_stop(resume_p)
    _add_state_dir(resume_p)
    _add_json_flag(resume_p)

    try_p = clone_sub.add_parser(
        "try",
        help="the first ticks of a clone, printed: a built-in demo world, or a bundle",
        description=(
            "Run a bundle's genesis and the first ticks of a clone of it, print each tick, and "
            "remove everything: the run, the clone and the directory they lived in. With no "
            "bundle it runs the built-in demo world, a lending library, which needs no data, no "
            "model, no network and no container. Nothing is sent anywhere."
        ),
    )
    try_p.add_argument(
        "bundle",
        nargs="?",
        default=None,
        help="a bundle directory with a continuation block (default: the built-in demo world)",
    )
    try_p.add_argument(
        "--ticks", type=int, default=10, metavar="N", help="how many ticks to run (default 10)"
    )
    try_p.add_argument(
        "--rows",
        type=int,
        default=3,
        metavar="N",
        help="how many rows of each stream to print per tick (default 3)",
    )
    try_p.add_argument(
        "--tick",
        default="P1D",
        metavar="DURATION",
        help="the length of a tick: whole days, hours, minutes or seconds (default P1D)",
    )
    try_p.add_argument(
        "--watch",
        action="store_true",
        help=(
            "try the bundle again each time one of its .flux.yml or .fluid.yml documents (or "
            ".yaml) or its flux.lock changes, until interrupted"
        ),
    )
    try_p.add_argument(
        "--save",
        default=None,
        metavar="DIR",
        help="write the demo world's bundle into DIR, a new or empty directory, and run nothing",
    )
    _add_json_flag(try_p)

    status_p = clone_sub.add_parser(
        "status",
        help="show where a clone stands",
        description=(
            "Show a clone's committed tick, head, G, tick, reach, rows per stream and the ticks of "
            "the checkpoints it keeps."
        ),
    )
    status_p.add_argument("clone", help="the clone directory")
    _add_json_flag(status_p)

    replay_p = clone_sub.add_parser(
        "replay",
        help="recompute a clone's head from the bundle and the run alone",
        description=(
            "Recompute the head after N ticks from the bundle and the recorded run, in memory, "
            "and refuse unless it is the one asserted."
        ),
    )
    replay_p.add_argument("bundle", help=_BUNDLE_HELP)
    replay_p.add_argument("--run-id", required=True, help=_RUN_ID_HELP)
    replay_p.add_argument("--through", type=int, required=True, metavar="N", help="the last tick")
    replay_p.add_argument(
        "--assert-head",
        required=True,
        type=_head_type,
        metavar="sha256:HEX",
        help="the head the replay must reproduce, as sha256:<64 hex chars>",
    )
    replay_p.add_argument(
        "--tick", default="P1D", metavar="DURATION", help="the length of a tick (default P1D)"
    )
    replay_p.add_argument("--simulation-id", default=None, help="the Simulation to clone")
    _add_state_dir(replay_p)
    _add_json_flag(replay_p)

    verify_p = clone_sub.add_parser(
        "verify",
        help="read a clone back and check its record, its row order and its windows",
        description=(
            "Read a clone directory without writing to it and check it. The record: every stored "
            "stream file is digested again, the head is rebuilt, and the world is regenerated from "
            "the bundle and the recorded run, so each tick's stored bytes and leaf must equal what the "
            "bundle gives, and the head the report prints is the bundle's. The order: the stored rows of a tick are in record order and record times do "
            "not go back. Each window of seven days from G: the history's lines (ADR 0017 section "
            "14) and the events' lines (ADR 0027 section 10) on the versions table as the "
            "continuation made it, one violating entity failing the line. The directory's own "
            "check also covers every committed tick's stored file, its manifest and the head, "
            "whatever --through says, and a directory that does not hold is refused (FLX-3408); "
            "the regeneration, the order and the windows run through --through. "
            "When a tick is not what the bundle gives, later ticks are not checked, and the report "
            "names them. The report names the bundle and the state directory it used, each with where "
            "it came from, and the run id, the input digest and the run digest it checked; a "
            "failing entity is named by its ordinal, never by its key. The privacy receipt (none recorded: never a pass), the entries and the "
            "statistical lines are not yet checked. Exit 0 when the record, the order and every "
            "window hold; exit 1 when one does not, and for a directory that does not hold "
            "(FLX-3408), a recorded run that does not generate again (FLX-3407) or whose files do "
            "not give its run digest (FLX-2110); exit 2 for a --through outside the committed ticks "
            "and for a clone with no committed tick."
        ),
    )
    verify_p.add_argument("clone", help="the clone directory")
    verify_p.add_argument(
        "--through",
        type=int,
        default=None,
        metavar="N",
        help="the last tick to check, from 1 to the committed tick (default: the committed tick)",
    )
    verify_p.add_argument(
        "--bundle",
        default=None,
        help="the bundle (default: the one it started from, an absolute path in its source.json)",
    )
    verify_p.add_argument(
        "--state-dir",
        default=None,
        help=(
            "the run-state directory of the recorded run "
            "(default: the one the clone started from, an absolute path in its source.json)"
        ),
    )
    _add_json_flag(verify_p)

    start_p.set_defaults(stage_name="clone-start")
    step_p.set_defaults(stage_name="clone-step")
    resume_p.set_defaults(stage_name="clone-resume")
    try_p.set_defaults(stage_name="clone-try")
    status_p.set_defaults(stage_name="clone-status")
    replay_p.set_defaults(stage_name="clone-replay")
    verify_p.set_defaults(stage_name="clone-verify")


def _head_type(value: str) -> str:
    """:func:`_digest_type` for ``--assert-head``: its refusal names this flag, not another."""
    try:
        return _digest_type(value)
    except argparse.ArgumentTypeError as error:
        raise argparse.ArgumentTypeError(
            str(error).replace("--assert-digest", "--assert-head")
        ) from None


def _rows_text(rows: Any) -> str:
    """The per-stream row counts, each name as the engine writes a name into a diagnostic."""
    from flux_engine.seam.coverage import printable

    return ", ".join(f"{printable(name)}={count}" for name, count in rows.items()) or "no stream"


def _report_text(report: Any) -> str:
    rows = _rows_text(report.rows)
    text = (
        f"clone {report.clone_id}\n"
        f"tick {report.tick}, head {report.head}\n"
        f"stopped at {report.stopped} after {report.stepped} ticks; rows: {rows}"
    )
    start = getattr(report, "resumed_from", None)
    regenerated = getattr(report, "regenerated", 0)
    if start is not None:
        text += f"\nresumed from the checkpoint of tick {start}, {regenerated} ticks regenerated"
    elif regenerated:
        text += f"\nresumed from genesis, {regenerated} ticks regenerated"
    for note in getattr(report, "notes", ()):
        text += f"\n{note}"
    return text


def _in_clone_dir(error: OSError, where: Any) -> bool:
    """Whether *error* names a path inside the clone directory *where*."""
    if where is None or not isinstance(error.filename, (str, bytes, os.PathLike)):
        return False
    base = os.path.abspath(os.fsdecode(where))
    named = os.path.abspath(os.fsdecode(error.filename))
    return named == base or named.startswith(base + os.sep)


def _guarded(
    args: argparse.Namespace,
    stage: str,
    work: Callable[[], Tuple[Any, ...]],
    where: Any = None,
    next_steps: Sequence[str] = (),
) -> int:
    """Run *work*, which returns ``(artifacts, stdout)``, ``(artifacts, stdout, exit code)`` or ``(artifacts, stdout, exit code, stderr)``; a refusal becomes the stage's result.

    An ``OSError`` that names a path inside the clone directory *where* is ``FLX-3408``; any
    other reaches the CLI's own handler, as it does for every other command.
    """
    from flux_engine.api.stages import StageResult
    from flux_engine.clone.directory import CloneDirectoryError
    from flux_engine.clone.run import CloneError, CloneUsageError
    from flux_engine.clone.ticks import TickError
    from flux_engine.core.errors import FluxError

    try:
        try:
            done = work()
            artifacts, stdout = done[0], done[1]
            code = done[2] if len(done) > 2 else 0
            message = done[3] if len(done) > 3 else ""
        except OSError as error:
            if isinstance(error, FluxError) or not _in_clone_dir(error, where):
                raise
            raise CloneDirectoryError(
                f"the clone directory cannot be used: {error.strerror or error}: {error.filename}"
            ) from error
    except FluxError as error:
        result = StageResult(
            stage=stage,
            exit_code=1,
            _artifacts={"code": error.code.code},
            stderr=str(error),
            error_code=error.code.code,
        )
    except (CloneUsageError, TickError) as error:
        # A bad argument is a usage error, exit 2, as argparse gives for a flag it cannot read.
        result = StageResult(stage=stage, exit_code=2, stderr=f"clone: {error}")
    except CloneError as error:
        result = StageResult(stage=stage, exit_code=1, stderr=str(error))
    else:
        result = StageResult(
            stage=stage, exit_code=code, _artifacts=artifacts, stdout=stdout, stderr=message
        )
    return _print_result(result, as_json=args.json, next_steps=next_steps)


def _cmd_clone_start(args: argparse.Namespace) -> int:
    def work() -> Tuple[Dict[str, Any], str]:
        from flux_engine.clone.run import parse_instant, start_clone
        from flux_engine.clone.ticks import parse_tick

        report = start_clone(
            args.bundle,
            run_id=args.run_id,
            state_dir=args.state_dir,
            clone_dir=args.clone_dir,
            tick_ms=parse_tick(args.tick),
            pace=args.pace,
            ticks=args.ticks,
            to=None if args.to is None else parse_instant(args.to),
            behind=args.behind,
            simulation_id=args.simulation_id,
        )
        return report.as_document(), _report_text(report)

    return _guarded(args, "clone-start", work, args.clone_dir)


def _cmd_clone_step(args: argparse.Namespace) -> int:
    def work() -> Tuple[Dict[str, Any], str]:
        from flux_engine.clone.run import parse_instant, step_clone

        report = step_clone(
            args.clone,
            ticks=args.ticks,
            to=None if args.to is None else parse_instant(args.to),
            pace=args.pace,
            behind=args.behind,
            bundle_dir=args.bundle,
            state_dir=args.state_dir,
        )
        return report.as_document(), _report_text(report)

    return _guarded(args, "clone-step", work, args.clone)


def _checkpoints_text(held: Any) -> str:
    from flux_engine.seam.coverage import printable

    if held.checkpoint_problem is not None:
        return f"the receipt does not hold ({printable(held.checkpoint_problem)})"
    return ", ".join(str(tick) for tick in held.checkpoints) or "none"


def _cmd_clone_resume(args: argparse.Namespace) -> int:
    def work() -> Tuple[Dict[str, Any], str]:
        from flux_engine.clone.run import parse_instant, resume_clone

        report = resume_clone(
            args.clone,
            from_genesis=args.from_ == "genesis",
            ticks=args.ticks,
            to=None if args.to is None else parse_instant(args.to),
            pace=args.pace,
            behind=args.behind,
            bundle_dir=args.bundle,
            state_dir=args.state_dir,
        )
        return report.as_document(), _report_text(report)

    return _guarded(args, "clone-resume", work, args.clone)


def _cmd_clone_status(args: argparse.Namespace) -> int:
    def work() -> Tuple[Dict[str, Any], str]:
        from flux_engine.clone.run import clone_status
        from flux_engine.seam.coverage import printable

        held = clone_status(args.clone)
        rows = _rows_text(held.rows)
        reach = held.reach
        reach_text = (
            "none (key room)"
            if reach is None
            else f"{printable(reach['until'])} ms "
            f"({printable(reach['emit'])}.{printable(reach['column'])})"
        )
        text = (
            f"clone {held.clone_id}\n"
            f"tick {held.tick}, head {held.head}\n"
            f"G {held.g_ms} ms, tick {held.tick_ms} ms, reach {reach_text}\n"
            f"rows: {rows}\n"
            f"checkpoints: {_checkpoints_text(held)}"
        )
        return held.as_document(), text

    return _guarded(args, "clone-status", work, args.clone)


def _cmd_clone_replay(args: argparse.Namespace) -> int:
    def work() -> Tuple[Dict[str, Any], str]:
        from flux_engine.clone.run import replay_clone
        from flux_engine.clone.ticks import parse_tick

        found = replay_clone(
            args.bundle,
            run_id=args.run_id,
            state_dir=args.state_dir,
            through=args.through,
            assert_head=args.assert_head,
            tick_ms=parse_tick(args.tick),
            simulation_id=args.simulation_id,
        )
        return (
            {"head": found, "through": args.through},
            f"replay through tick {args.through} matches asserted head {found}",
        )

    return _guarded(args, "clone-replay", work)


def _range_text(noun: str, first: int, last: int) -> str:
    return f"{noun} {first}" if first == last else f"{noun}s {first}-{last}"


def _source_text(origin: str) -> str:
    return {
        "flag": "from the flag",
        "clone": "from the clone's source.json",
        "default": "the default",
    }[origin]


def _sources_lines(report: Any) -> List[str]:
    """The lines that say what the clone was checked against: its id, head, bundle, state directory and run."""
    from flux_engine.seam.coverage import printable

    return [
        f"clone {report.clone_id}",
        f"through tick {report.through}, head {report.head}",
        f"bundle {printable(report.bundle[0])} ({_source_text(report.bundle[1])})",
        f"state dir {printable(report.state_dir[0])} ({_source_text(report.state_dir[1])})",
        f"run {printable(report.run_id)}, input digest {printable(report.input_digest)}, "
        f"genesis run digest {printable(report.genesis)}",
    ]


def _record_line(report: Any) -> str:
    from flux_engine.seam.coverage import printable

    record = report.record
    if record.failing is None:
        return f"record: pass, {record.verified_through} ticks equal to the bundle's"
    tick, stream = record.failing
    what = "the leaf" if stream is None else f"stream {printable(stream)}"
    return f"record: FAIL, tick {tick}, {what}, is not what the bundle gives"


def _order_line(report: Any) -> str:
    from flux_engine.seam.coverage import printable

    failing = report.order.failing
    if failing is None:
        through = report.checked_through
        return f"order: pass through tick {through}" if through else "order: no tick checked"
    tick, stream, row = failing
    where = "" if row is None else f", row {row}"
    return f"order: FAIL, tick {tick} of stream {printable(stream)}{where}"


def _line_text(name: str, line: Any) -> str:
    """One enforced line of a window: its status, its entities and, if it fails, the first that does."""
    from flux_engine.seam.coverage import printable

    text = f"  {name}: {line.status}, {line.entities} entities"
    if line.failing is not None:
        entity = "" if line.failing.entity is None else f"entity {line.failing.entity} "
        text += f"; first failing: {entity}of stream {printable(line.failing.stream)}"
        if line.failing.row is not None:
            text += f", its first row in the window: {line.failing.row}"
    return text


def _window_lines(window: Any) -> List[str]:
    """A window's own line and one line for each of its enforced lines."""
    cut = ", partial" if window.partial else ""
    verdict = "pass" if window.ok else "FAIL"
    lines = [f"window {window.window} (ticks {window.first}-{window.last}{cut}): {verdict}"]
    lines.extend(_line_text(name, line) for name, line in window.lines.items())
    return lines


def _not_checked_line(skipped: Any) -> str:
    return (
        f"{_range_text('window', skipped.first_window, skipped.last_window)} "
        f"({_range_text('tick', skipped.first_tick, skipped.last_tick)}): not checked, "
        f"the record does not hold from tick {skipped.first_tick}"
    )


def _verify_text(report: Any) -> str:
    lines = _sources_lines(report)
    lines.append(_record_line(report))
    lines.append(_order_line(report))
    for window in report.windows:
        lines.extend(_window_lines(window))
    if report.not_checked is not None:
        lines.append(_not_checked_line(report.not_checked))
    lines.append(f"privacy receipt: {report.privacy_receipt['detail']}")
    lines.append(f"entries: {report.entries['detail']}")
    lines.append("the clone holds" if report.ok else "the clone does not hold")
    return "\n".join(lines)


def _cmd_clone_verify(args: argparse.Namespace) -> int:
    def work() -> Tuple[Dict[str, Any], str, int, str]:
        from flux_engine.clone.verify import verify_clone

        report = verify_clone(
            args.clone,
            through=args.through,
            bundle_dir=args.bundle,
            state_dir=args.state_dir,
        )
        if report.ok:
            return report.as_document(), _verify_text(report), 0, ""
        return report.as_document(), _verify_text(report), 1, "the clone does not hold"

    return _guarded(args, "clone-verify", work, args.clone)


def _row_text(row: Any) -> str:
    """One row as JSON with every character past ASCII escaped, so no cell reaches the terminal
    as a control, bidi or other invisible character."""
    return json.dumps(row, ensure_ascii=True, separators=(", ", ": "), default=str)


def _try_text(report: Any) -> str:
    from flux_engine.seam.coverage import printable

    world = (
        "the demo world, a lending library: declared numbers only"
        if report.bundle is None
        else f"bundle {printable(report.bundle)}"
    )
    lines = [f"{world}; genesis {report.genesis}, G {report.g}"]
    for tick in report.ticks:
        counts = "  ".join(f"{printable(name)} +{count}" for name, count in tick.counts.items())
        midnight = "T00:00:00Z"
        when = (
            tick.end[:10]
            if tick.start.endswith(midnight) and tick.end.endswith(midnight)
            else f"{tick.start} to {tick.end}"
        )
        lines.append(f"tick {tick.tick:<4} {when}  {counts}")
        named = len(tick.sample) > 1
        for name, rows in tick.sample.items():
            if named and rows:
                lines.append(f"  {printable(name)}")
            lines.extend(f"    {_row_text(row)}" for row in rows)
    count = len(report.ticks)
    lines.append(
        f"{count} tick{'' if count == 1 else 's'}, head {report.head}; the run and the clone "
        "were in a temporary directory, now removed"
    )
    return "\n".join(lines)


def _try_usage(args: argparse.Namespace) -> Optional[str]:
    """The refusal of an argument a try cannot run with, before anything is written or run."""
    if args.bundle == "":
        return "the bundle is an empty path; give a bundle directory, or none for the demo world"
    if args.save == "":
        return "--save is an empty path; give a new or empty directory"
    if args.save is not None and args.bundle is not None:
        return "--save writes the demo world; give it no bundle"
    if args.save is not None and args.watch:
        return "--save writes the demo world and runs nothing; watch the saved bundle afterwards"
    if args.watch and args.bundle is None:
        return "--watch needs a bundle to watch; write the demo out first with --save DIR"
    if args.watch and args.json:
        return "--watch and --json cannot be used together: a watch prints until interrupted"
    return None


def _cmd_clone_try(args: argparse.Namespace) -> int:
    from flux_engine.api.stages import StageResult
    from flux_engine.seam.coverage import printable

    refusal = _try_usage(args)
    if refusal is not None:
        result = StageResult(stage="clone-try", exit_code=2, stderr=f"clone: {refusal}")
        return _print_result(result, as_json=args.json)
    if args.save is not None:
        return _guarded(args, "clone-try", lambda: _save(args))
    if args.watch:
        return _watch(args)

    def work() -> Tuple[Dict[str, Any], str]:
        from flux_engine.clone.demo.sample import try_clone
        from flux_engine.clone.ticks import parse_tick

        report = try_clone(
            args.bundle, ticks=args.ticks, rows=args.rows, tick_ms=parse_tick(args.tick)
        )
        return report.as_document(), _try_text(report)

    hints = (
        ["fluxsim clone try --save ./library   write the demo world out, to edit and watch"]
        if args.bundle is None
        else [
            f"fluxsim clone try {printable(shlex.quote(str(args.bundle)))} --watch   "
            "try it again each time a file changes"
        ]
    )
    try:
        return _guarded(args, "clone-try", work, next_steps=hints)
    except KeyboardInterrupt:
        import sys

        # A signal while the clone steps: the try ran fewer ticks than asked, so it reports none.
        print("clone: interrupted; the try's temporary directory is removed", file=sys.stderr)
        return 130


def _save(args: argparse.Namespace) -> Tuple[Dict[str, Any], str]:
    from flux_engine.clone.demo import save_demo
    from flux_engine.clone.run import CloneUsageError
    from flux_engine.seam.coverage import printable
    from flux_engine.starter import ScaffoldError

    try:
        names = save_demo(args.save)
    except ScaffoldError as error:
        raise CloneUsageError(printable(str(error))) from error
    return {"kind": "save", "saved": str(args.save), "files": list(names)}, (
        f"wrote the demo world to {printable(str(args.save))}: " + ", ".join(names)
    )


def _watch(args: argparse.Namespace) -> int:
    import sys

    from flux_engine.clone.demo.sample import watch_clone
    from flux_engine.clone.run import CloneUsageError
    from flux_engine.clone.ticks import TickError, parse_tick
    from flux_engine.core.errors import FluxError
    from flux_engine.seam.coverage import printable

    def show(report: Any) -> None:
        print(_try_text(report), flush=True)

    def refused(error: Exception) -> None:
        print(
            f"{error}\nwatching {printable(str(args.bundle))} for the next change",
            file=sys.stderr,
            flush=True,
        )

    try:
        tick_ms = parse_tick(args.tick)
        watch_clone(
            args.bundle,
            ticks=args.ticks,
            rows=args.rows,
            tick_ms=tick_ms,
            show=show,
            refused=refused,
        )
    except (CloneUsageError, TickError) as error:
        print(f"clone: {error}", file=sys.stderr)
        return 2
    except FluxError as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0
