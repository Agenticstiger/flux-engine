# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim clone``: run a recorded world forward on a clock, and check the record (ADR 0043)."""

from __future__ import annotations

import argparse
import dataclasses
import os
import shlex
import sys
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from flux_engine.cli._args import (
    _BUNDLE_HELP,
    _RUN_ID_HELP,
    _add_json_flag,
    _add_state_dir,
    _digest_type,
    _EachKeyOnceAction,
    _kv_pairs,
    _scale_type,
    _signing_key_type,
    _trust_key_type,
)
from flux_engine.cli._output import _print_result
from flux_engine.cli._parser import Example

EXAMPLES: Dict[str, Tuple[Example, ...]] = {
    "clone": (
        Example(
            "fluxsim clone up ./library --clone-dir ./clone --tick PT1H --pace x3600",
            "run a bundle's genesis and keep a clone going until `clone stop`",
        ),
        Example(
            "fluxsim clone start ./bundle --run-id de72fa4b22711c52 --clone-dir ./clone --ticks 30",
            "start a clone of a recorded run and step it 30 ticks",
        ),
        Example("fluxsim clone status ./clone", "where a clone stands, and its head"),
    ),
    "clone up": (
        Example(
            "fluxsim clone up ./library --clone-dir ./clone --tick PT1H --pace x3600",
            "run the genesis, then keep a clone going: one world hour per wall second",
        ),
        Example(
            "fluxsim clone up ./library --clone-dir ./clone --ticks 30 --to -",
            "run 30 ticks and print the committed rows, one JSON line each",
        ),
        Example(
            "fluxsim clone up ./library --clone-dir ./clone --ticks 30 --to ./rows.ndjson",
            "the same into a file, which ends in a line naming the last tick and its head",
        ),
        Example(
            "fluxsim clone up ./bundle --profile profile.yaml --ticks 30 --local \\\n"
            "    --to-opt audience=internal",
            "the same into a Kafka broker that Docker runs for this run and removes after it",
        ),
    ),
    "clone tui": (
        Example("fluxsim clone tui", "list the clones under the working directory"),
        Example("fluxsim clone tui --root ./clones --read-only", "look, and change nothing"),
    ),
    "clone entry": (
        Example(
            "fluxsim clone entry add ./clone ./entry.json",
            "give a stopped clone the entry in entry.json, from its next tick",
        ),
    ),
    "clone entry add": (
        Example(
            "fluxsim clone entry add ./clone ./entry.json",
            'entry.json is {"parameter": "membership_version.end.hazardPerYear", '
            '"group": {"plan": "basic"}, "value": 1500}: 1.5 times the hazard',
        ),
        Example(
            "fluxsim clone entry add ./clone ./entry.json --json",
            "the kernel's verdict (accepted, pulledBack or refused) and the entry as written",
        ),
    ),
    "clone pause": (
        Example("fluxsim clone pause ./clone", "stop after the tick in hand, checkpoint and wait"),
    ),
    "clone speed": (
        Example("fluxsim clone speed ./clone x60", "the running clone takes a new pace"),
        Example("fluxsim clone speed ./clone max --wait 10", "wait up to ten seconds for it"),
    ),
    "clone stop": (
        Example("fluxsim clone stop ./clone", "stop after the tick in hand, checkpoint and exit"),
    ),
    "clone start": (
        Example(
            "fluxsim clone start ./bundle --run-id de72fa4b22711c52 --clone-dir ./clone "
            "--tick PT6H --until 2026-03-01",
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
        Example("fluxsim clone resume ./clone", "run a paused clone on, or resume a stopped one"),
        Example(
            "fluxsim clone resume ./clone --ticks 7",
            "resume from the latest checkpoint and step seven more ticks",
        ),
        Example(
            "fluxsim clone resume ./clone --from genesis --ticks 0",
            "read no checkpoint: regenerate every tick from the bundle and check each leaf",
        ),
    ),
    "clone status": (
        Example("fluxsim clone status ./clone --json", "the same, as JSON"),
        Example("fluxsim clone status ./clone --watch", "ticks per second and lag, every second"),
    ),
    "clone verify": (
        Example(
            "fluxsim clone verify ./clone",
            "read a clone back: its record, the order of its rows and each week's enforced lines",
        ),
        Example(
            "fluxsim clone verify ./clone --through 14 --json",
            "the same through tick 14, as JSON",
        ),
        Example(
            "fluxsim clone verify ./clone --from-checkpoint",
            "check only the ticks after the latest checkpoint, so the time follows the tail",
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
    "clone export": (
        Example(
            "fluxsim clone export ./clone --to ./exported",
            "write the clone as a run that fluxsim verify takes",
        ),
    ),
    "clone fork": (
        Example(
            "fluxsim clone fork ./clone --clone-dir ./what-if --at 14 --ttl P7D",
            "a new clone from tick 14, marked to expire in seven days",
        ),
    ),
    "clone prove": (
        Example(
            "fluxsim clone prove ./clone --leaf 14",
            "print the proof that the leaf of tick 14 is in the clone's tree head",
        ),
        Example(
            "fluxsim clone prove ./clone --consistent-from 10",
            "print the proof that the head at tick 10 is a prefix of the head now",
        ),
        Example(
            "fluxsim clone prove ./clone --check leaf-14.json",
            "check a saved proof, and that its head is the clone's",
        ),
    ),
    "clone head": (
        Example("fluxsim clone head ./clone", "the tree head, and the tick it is through"),
        Example(
            "fluxsim clone head ./clone --json",
            "the same, as JSON: with --signing-key it also carries the signed note",
        ),
    ),
    "clone gc": (
        Example("fluxsim clone gc ./forks --dry-run", "list the forks whose expiry has passed"),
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
_TO_HELP = (
    "where rows go besides the clone directory: - for standard output, a file path, or "
    "kafka:HOST:PORT; each tick is relayed once it is committed. A file or standard output "
    "gets one JSON line per row naming its stream, tick and columns. Kafka gets one "
    "transaction a tick, holding the rows of every stream and the clone's progress on its own "
    "compacted topic. It needs --to-opt audience=internal or audience=external, and a bundle "
    "whose Simulation pins a profile: a run that pins none, such as the built-in demo world, has "
    "no privacy grade and is refused with FLX-3512"
)
_LOCAL_HELP = (
    "start one Apache Kafka broker in Docker for this run, in place of --to kafka:HOST:PORT, and "
    "remove it when the run ends. It publishes one port on 127.0.0.1 (Docker picks the host "
    "port), runs a pinned image on a network of its own, mounts nothing, takes plaintext with no "
    "login (a container on another network can still connect to the published port by the "
    "broker's container address), and is started only after the commands are shown and you "
    "agree (or --yes). Everything --to kafka: needs still applies: --to-opt "
    "audience=, and a bundle whose Simulation pins a profile with --profile FILE (the built-in "
    "demo world is refused). Settings for a login, TLS, a registry or more than one replica are "
    "refused. Needs Docker on a local unix socket (Linux or macOS) and the [kafka] extra; the "
    "broker is gone when the run ends, so the clone cannot be resumed against it"
)
_YES_HELP = (
    "agree to the commands --local shows, and do not ask (needed where there is no terminal)"
)
_TO_OPT_HELP = (
    "a setting of a Kafka --to target, repeatable with each key once, as --sink-opt of fluxsim run takes them "
    "(audience=, topic-prefix=, key.EXPOSE=, timestamp.EXPOSE=, retention=, replication-factor=, "
    "sasl-username-env=VAR); commit-every is read and ignored, since a tick is one transaction; "
    "also progress-topic=NAME (default: one made from the clone's id) "
    "and profile=FILE (the profile an external audience is held to). Never a password: pass "
    "the name of an environment variable"
)
_PROFILE_HELP = (
    "the profile document the bundle's Simulation pins, as fluxsim run --profile takes it: a "
    "bundle that fluxsim init wrote from a profile needs it"
)
_BEHIND_HELP = (
    "when a paced run falls a whole tick behind: wait (catch up, the default) or fail "
    "(stop with a refusal); a tick is never skipped or reordered"
)


_SCALE_COMMON = (
    "the size of the genesis run, as fluxsim run --scale F: F multiplies every emit's rows and the "
    "span of every integer or decimal key column that declares a range, together (above 0, at "
    "most 1000000; 1 changes nothing)"
)
_SCALE_TRY_NOTE = (
    "; a try refuses a genesis of more than 1000000 rows, and the larger worlds are run with "
    "clone up"
)
#: Why ``clone start`` refuses ``--scale``: the run it takes was made at a size.
_SCALE_START_REFUSAL = (
    "--scale sizes a genesis run, and clone start takes a run that was made: the run records its "
    "size, so give --scale to fluxsim run (or use clone up, which runs the genesis itself)"
)


def _to_opt_type(item: str) -> str:
    """``argparse`` ``type=`` callable for ``--to-opt``: the ``KEY=VALUE`` shape, and only that."""
    key, separator, _value = item.partition("=")
    if not separator or not key.strip():
        raise argparse.ArgumentTypeError("expected KEY=VALUE, as audience=internal")
    return item


def _add_genesis_scale(parser: argparse.ArgumentParser, note: str = "") -> None:
    parser.add_argument(
        "--scale", default=None, type=_scale_type, metavar="F", help=_SCALE_COMMON + note
    )


def _add_stop(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--ticks", type=int, default=None, metavar="N", help="stop after N more ticks"
    )
    group.add_argument(
        "--until",
        default=None,
        metavar="T",
        help="stop at the last tick that ends by T, an ISO 8601 date or UTC instant",
    )


def _add_pace(parser: argparse.ArgumentParser, default: Optional[str] = "max") -> None:
    parser.add_argument("--pace", default=default, help=_PACE_HELP)
    parser.add_argument(
        "--behind",
        choices=("wait", "fail"),
        default="wait" if default is not None else None,
        help=_BEHIND_HELP,
    )


def _wait_type(value: str) -> float:
    """A ``--wait``: a finite number of seconds above 0 and at most 600, or a usage error."""
    from flux_engine.clone.control import MAX_WAIT_SECONDS

    try:
        seconds = float(value)
    except ValueError:
        seconds = float("nan")
    if not 0 < seconds <= MAX_WAIT_SECONDS:
        raise argparse.ArgumentTypeError(
            f"--wait is a number of seconds above 0 and at most {MAX_WAIT_SECONDS:g}"
        )
    return seconds


def _add_wait(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--wait",
        type=_wait_type,
        default=5.0,
        metavar="SECONDS",
        help=(
            "how long to wait for the running clone to acknowledge the request: above 0 and at "
            "most 600 (default 5)"
        ),
    )


def _add_start_parser(
    clone_sub: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> None:
    """Add ``fluxsim clone start`` to *clone_sub*."""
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
    start_p.add_argument(
        "--scale",
        default=None,
        type=_scale_type,
        metavar="F",
        help="refused: the run records the size it was made at; give --scale to fluxsim run",
    )
    _add_state_dir(start_p)
    _add_json_flag(start_p)
    start_p.set_defaults(stage_name="clone-start")


def _add_step_parser(
    clone_sub: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> None:
    """Add ``fluxsim clone step`` to *clone_sub*."""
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
    step_p.set_defaults(stage_name="clone-step")


def _add_resume_parser(
    clone_sub: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> None:
    """Add ``fluxsim clone resume`` to *clone_sub*."""
    resume_p = clone_sub.add_parser(
        "resume",
        help="run a paused clone on, or resume a stopped one from its latest checkpoint",
        description=(
            "Two cases, told apart by the clone directory's writer lock. A clone whose process "
            "holds the lock is asked to run on: a paused clone runs on, and one that is running "
            "says so; the flags that step a clone are refused for it. A clone no process runs is "
            "resumed after a stop or a crash: the latest checkpoint the clone keeps is "
            "checked against the recorded leaves, the kernel and the clone, the ticks after it are "
            "regenerated and checked, and the clone steps on. A checkpoint is a cache, trusted only "
            "as far as the clone directory is: with --from genesis no checkpoint is read and every "
            "tick is regenerated from the bundle. The pace defaults to max."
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
    _add_pace(resume_p, default=None)
    _add_stop(resume_p)
    resume_p.add_argument("--to", default=None, metavar="TARGET", help=_TO_HELP)
    resume_p.add_argument(
        "--local",
        action="store_true",
        help=(
            "refused: the broker of clone up --local is removed when the run ends, so a resume "
            "has none to come back to; give --to kafka:HOST:PORT on a broker of your own"
        ),
    )
    resume_p.add_argument(
        "--to-opt",
        action=_EachKeyOnceAction,
        type=_to_opt_type,
        metavar="KEY=VALUE",
        help=_TO_OPT_HELP,
    )
    _add_wait(resume_p)
    _add_state_dir(resume_p)
    _add_json_flag(resume_p)
    resume_p.set_defaults(stage_name="clone-resume")


def _add_try_parser(
    clone_sub: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> None:
    """Add ``fluxsim clone try`` to *clone_sub*."""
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
        "--ticks", type=int, default=None, metavar="N", help="how many ticks to run (default 10)"
    )
    try_p.add_argument(
        "--rows",
        type=int,
        default=None,
        metavar="N",
        help="how many rows of each stream to print per tick (default 3)",
    )
    try_p.add_argument(
        "--tick",
        default=None,
        metavar="DURATION",
        help="the length of a tick: whole days, hours, minutes or seconds (default P1D)",
    )
    try_p.add_argument(
        "--profile",
        default=None,
        metavar="FILE",
        help=_PROFILE_HELP,
    )
    _add_genesis_scale(try_p, _SCALE_TRY_NOTE)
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
    try_p.set_defaults(stage_name="clone-try")


def _add_status_parser(
    clone_sub: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> None:
    """Add ``fluxsim clone status`` to *clone_sub*."""
    status_p = clone_sub.add_parser(
        "status",
        help="show where a clone stands",
        description=(
            "Show a clone's committed tick, head, G, tick, reach, rows per stream and the ticks of "
            "the checkpoints it keeps, its state (running, paused or stopped, told by the "
            "directory's writer lock alone), its pace, ticks per second and lag, the sequence "
            "number and surface of the last request it acknowledged, and its privacy badge."
        ),
    )
    status_p.add_argument("clone", help="the clone directory")
    status_p.add_argument(
        "--watch",
        action="store_true",
        help="read again every second until interrupted, showing ticks per second and lag",
    )
    _add_json_flag(status_p)
    status_p.set_defaults(stage_name="clone-status")


def _add_tui_parser(
    clone_sub: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> None:
    """Add ``fluxsim clone tui`` to *clone_sub*."""
    tui_p = clone_sub.add_parser(
        "tui",
        help="a terminal view of the clones under a directory",
        description=(
            "A terminal view of the clones under a root: each one's state, tick, ticks per second, "
            "rows per stream, lag and privacy badge, refreshed every second, and a detail for the "
            "one you open (enter). Press : for a command line that acts on the selected clone as "
            "the tui surface: pause, resume, speed PACE and stop ask the running clone through its "
            "control file; fork NAME [AT] [TTL] makes a fork of it (a bare name goes under "
            ".flux/clones in the root, a path is taken under the root); export DIR [THROUGH] "
            "writes it as a run under DIR; collect [dry-run] removes it when it is a fork whose "
            "expiry has passed. Press ? for the keys. It needs the [tui] extra: pip install "
            "'flux-sim-engine[tui]'. On Windows it runs read-only."
        ),
    )
    tui_p.add_argument(
        "--root",
        default=".",
        metavar="DIR",
        help="the directory whose clones are listed (default: the working directory)",
    )
    tui_p.add_argument(
        "--read-only",
        "--readonly",
        dest="read_only",
        action="store_true",
        help="hide every action and refuse them",
    )
    tui_p.set_defaults(stage_name="clone-tui", json=False)


def _add_up_parser(
    clone_sub: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> None:
    """Add ``fluxsim clone up`` to *clone_sub*."""
    up_p = clone_sub.add_parser(
        "up",
        help="run a bundle's genesis and keep a clone of it going until stopped",
        description=(
            "Run the bundle's genesis itself (the built-in demo world when there is no bundle), "
            "record its run in the clone, start the clone and "
            "keep it running until `fluxsim clone stop`, a signal, --ticks or --until; with "
            "neither of the last two it needs a --pace other than max. A target "
            "(--to) receives each tick only after the tick is committed in the clone directory: "
            "standard output and a file get one JSON line per row, naming its stream, tick and "
            "columns, and a file ends with a progress line naming its last tick and the head "
            "through it; `kafka:HOST:PORT` (with --to-opt) gets one transaction a tick that holds "
            "the rows and the clone's progress; --local starts a Kafka broker in Docker for the "
            "run and removes it afterwards. `clone resume --to` refuses a file or a progress "
            "record that the clone's leaves do not match."
        ),
    )
    up_p.add_argument(
        "bundle",
        nargs="?",
        default=None,
        help="a bundle directory with a continuation block (default: the built-in demo world)",
    )
    up_p.add_argument(
        "--profile",
        default=None,
        metavar="FILE",
        help=_PROFILE_HELP,
    )
    _add_genesis_scale(up_p)
    up_p.add_argument("--to", default=None, metavar="TARGET", help=_TO_HELP)
    up_p.add_argument("--local", action="store_true", help=_LOCAL_HELP)
    up_p.add_argument("--yes", action="store_true", help=_YES_HELP)
    up_p.add_argument(
        "--to-opt",
        action=_EachKeyOnceAction,
        type=_to_opt_type,
        metavar="KEY=VALUE",
        help=_TO_OPT_HELP,
    )
    up_p.add_argument(
        "--clone-dir",
        default=None,
        help=(
            "the new directory the clone lives in (default: clones/<simulation name> in the "
            "state directory)"
        ),
    )
    up_p.add_argument(
        "--tick",
        default="P1D",
        metavar="DURATION",
        help="the length of a tick: whole days, hours, minutes or seconds (default P1D)",
    )
    _add_pace(up_p)
    _add_stop(up_p)
    _add_state_dir(up_p)
    _add_json_flag(up_p)
    up_p.set_defaults(stage_name="clone-up")


def _add_pause_parser(
    clone_sub: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> None:
    """Add ``fluxsim clone pause`` to *clone_sub*."""
    pause_p = clone_sub.add_parser(
        "pause",
        help="ask a running clone to pause",
        description=(
            "Ask the running clone to stop after the tick in hand, commit it, write a checkpoint "
            "and wait. The request goes through the clone's control file, and the command reports "
            "the state the clone acknowledged, or exits 1 when none came."
        ),
    )
    pause_p.add_argument("clone", help="the clone directory")
    _add_wait(pause_p)
    _add_json_flag(pause_p)
    pause_p.set_defaults(stage_name="clone-pause")


def _add_speed_parser(
    clone_sub: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> None:
    """Add ``fluxsim clone speed`` to *clone_sub*."""
    speed_p = clone_sub.add_parser(
        "speed",
        help="give a running clone a new pace",
        description=(
            "The running clone takes a new pace within 200 ms, from a new anchor, so the ticks "
            "that follow are not counted late. The pace is outside every digest."
        ),
    )
    speed_p.add_argument("clone", help="the clone directory")
    speed_p.add_argument("pace", help=_PACE_HELP)
    _add_wait(speed_p)
    _add_json_flag(speed_p)
    speed_p.set_defaults(stage_name="clone-speed")


def _add_stop_parser(
    clone_sub: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> None:
    """Add ``fluxsim clone stop`` to *clone_sub*."""
    stop_p = clone_sub.add_parser(
        "stop",
        help="ask a running clone to stop",
        description=(
            "Ask the running clone to stop after the tick in hand, commit it, write a checkpoint "
            "and exit. The command waits for the clone to release its directory, up to --wait "
            "seconds."
        ),
    )
    stop_p.add_argument("clone", help="the clone directory")
    _add_wait(stop_p)
    _add_json_flag(stop_p)
    stop_p.set_defaults(stage_name="clone-stop")


def _add_replay_parser(
    clone_sub: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> None:
    """Add ``fluxsim clone replay`` to *clone_sub*."""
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
    replay_p.add_argument(
        "--entries",
        default=None,
        metavar="FILE",
        help=(
            "the entries log the head was made under, a clone's entries.ndjson "
            "(default: none, for a clone no entry changed)"
        ),
    )
    _add_state_dir(replay_p)
    _add_json_flag(replay_p)
    replay_p.set_defaults(stage_name="clone-replay")


def _add_entry_parser(
    clone_sub: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> None:
    """Add ``fluxsim clone entry add`` to *clone_sub*."""
    entry_p = clone_sub.add_parser(
        "entry",
        help="change what a clone's law allows, from its next tick: entry add",
        description=(
            "An entry is the only way to change a running clone's law. The Simulation's "
            "spec.clone.open names each parameter that may change and its bounds. fluxsim clone "
            "entry add CLONE FILE gives a clone no process runs an entry from its next tick: FILE "
            "is a JSON object of parameter, group and value, the kernel sets the author, the "
            "entry's place in the log and its tick, and checks it against its bounds before it "
            "writes the entry to the clone's entries.ndjson. See fluxsim clone entry add --help."
        ),
    )
    entry_sub = entry_p.add_subparsers(dest="entry_command", title="commands", metavar="<command>")
    add_p = entry_sub.add_parser(
        "add",
        help="give a clone an entry, checked and written before the next tick is drawn",
        description=(
            "Give the clone an entry from FILE, a JSON object with parameter, group and value: "
            "the parameter as spec.clone.open keys it, a level for each column of its by, and a "
            "multiplier in thousandths (1500 is 1.5 times the bundle's rate) or a transition row "
            "from each state the bundle allows to a weight in millionths that totals 1000000. "
            "The kernel sets the author, the entry's place in the log and the tick it takes "
            "effect from, the first one not yet generated, and checks the entry against its "
            "bounds: a multiplier outside times, or past klPerDecision or klPerWindow, is refused, "
            "and so is an entry that could take an entity past the cap on its steps in a tick, "
            "and a row past "
            "klPerDecision or what klPerWindow leaves is pulled back towards the bundle's row. The "
            "clone must be one no process runs. Exit 0 when the entry is written, accepted or "
            "pulled back; exit 1 when the kernel refuses it or the clone directory does not hold; "
            "exit 2 for a FILE that is not such an object."
        ),
    )
    add_p.add_argument("clone", help="the clone directory")
    add_p.add_argument("file", metavar="FILE", help="a JSON object: parameter, group and value")
    add_p.add_argument(
        "--bundle",
        default=None,
        help="the bundle (default: the one the clone started from, in its source.json)",
    )
    add_p.add_argument(
        "--state-dir",
        default=None,
        help=(
            "the run-state directory of the recorded run "
            "(default: the one the clone started from, in its source.json)"
        ),
    )
    _add_json_flag(add_p)
    add_p.set_defaults(stage_name="clone-entry-add")


def _add_verify_parser(
    clone_sub: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> None:
    """Add ``fluxsim clone verify`` to *clone_sub*."""
    verify_p = clone_sub.add_parser(
        "verify",
        help="read a clone back and check its record, its row order and its windows",
        description=(
            "Read a clone directory without writing to it and check it. The record: every stored "
            "stream file is digested again, the head is rebuilt, and the world is regenerated from "
            "the bundle and the recorded run, so each tick's stored bytes and leaf must equal what the "
            "bundle gives, and the head the report prints is the bundle's; when a tick is not, the "
            "report prints the stored head and says it is not the bundle's. The report gives the "
            "tick length, which the head depends on. The order: the stored rows of a tick are in record order and record times do "
            "not go back. Each window of seven days from G: the history's lines (ADR 0017 section "
            "14) and the events' lines (ADR 0027 section 10) on the versions table as the "
            "continuation made it, one violating entity failing the line. The directory's own "
            "check also covers every committed tick's stored file, its manifest and the head, "
            "whatever --through says, and a directory that does not hold is refused (FLX-3408); "
            "the regeneration, the order and the windows run through --through. "
            "When a tick is not what the bundle gives, later ticks are not checked, and the report "
            "names them. The report names the bundle and the state directory it used, each with where "
            "it came from, and the run id, the input digest and the run digest it checked; a "
            "failing entity is named by its ordinal, never by its key. The entries log is read into "
            "the regeneration and replayed under the rules that accepted it, each entry in force is "
            "named by the digest of its line, and in a window where a parameter that declares "
            "klPerWindow has an entry in force its groups are held to that cap. Each window also "
            "gets up to two statistical lines for each continued history: the changes of each tracked "
            "column against the row of transitions in force at each change, and the ends against "
            "the hazard each instant at risk carried. A window scores each as a normal score, a "
            "CUSUM runs over the tests, and a line fails when its CUSUM passes a limit that was set by "
            "simulating lawful clones and rises with the number of tests: over twenty years of weekly "
            "windows at most 1 in 1,000 lawful clones fails, in every world simulated. A window with too little to test, or one that is not "
            "complete, is not checked, never a pass: its counts wait for the next window. The privacy "
            "receipt is checked through the run the genesis leaf cites: the run's digest file is "
            "the genesis, its plan is the one it names, and the receipt the plan names is the one "
            "beside it; it is a pass only for a run that records a receipt whose links all hold, "
            "a failure for a link that does not, and no fault for a run that records none. The "
            "report ends with the badge it supports, which reads verified only for a full check "
            "that passed with a receipt that holds, and names what it did not check. Exit 0 "
            "when the record, the order, the entries log and every window hold and the receipt does not "
            "fail (a receipt that cannot be read is no fault); exit 1 when one does not, and for a directory that does not hold "
            "(FLX-3408), a recorded run that does not generate again (FLX-3407) or whose files do "
            "not give its run digest (FLX-2110); exit 2 for a --through outside the committed ticks, "
            "a bundle that is not a directory and a clone with no committed tick. With "
            "--from-checkpoint the latest kept checkpoint before --through is restored, and only "
            "the ticks after it are digested, regenerated and compared, so the time follows the "
            "tail and not the clone's age. The ticks up to the checkpoint stand on its receipt and "
            "tree edge, which must give the recorded head (FLX-3409), as a resume trusts them, and "
            "the ticks after it are regenerated from the checkpoint's state, which no leaf binds; "
            "the window lines are not run. The report says what was not checked, and the command "
            "does not say the clone holds. With no checkpoint after genesis it checks in full."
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
    verify_p.add_argument(
        "--from-checkpoint",
        action="store_true",
        help=(
            "restore the latest kept checkpoint before --through and check only the ticks after "
            "it; the window lines are not run"
        ),
    )
    _add_json_flag(verify_p)
    verify_p.set_defaults(stage_name="clone-verify")


def configure(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add ``fluxsim clone`` to *sub*, the commands of the ``fluxsim`` parser."""
    clone_p = sub.add_parser(
        "clone",
        help=(
            "run a recorded world forward on a clock: up, status, pause, resume, speed, stop, "
            "start, step, replay, entry, verify, export, fork, gc, prove, head, try, tui"
        ),
        description=(
            "A living clone runs the world of a recorded run on past the end of its history, "
            "one tick at a time, and keeps a record: one leaf per tick and a Merkle tree head over "
            "them. `fluxsim clone verify` checks it, and so can another tool that implements the "
            "formats of RFC-11 in the FLUX specification. Nothing about the pace or where a run "
            "paused is in a digest. No row depends on the tick size, but the head does."
        ),
    )
    clone_sub = clone_p.add_subparsers(dest="clone_command", title="commands", metavar="<command>")

    _add_start_parser(clone_sub)
    _add_step_parser(clone_sub)
    _add_resume_parser(clone_sub)
    _add_try_parser(clone_sub)
    _add_status_parser(clone_sub)
    _add_up_parser(clone_sub)
    _add_pause_parser(clone_sub)
    _add_speed_parser(clone_sub)
    _add_stop_parser(clone_sub)
    _add_tui_parser(clone_sub)
    _add_replay_parser(clone_sub)
    _add_entry_parser(clone_sub)
    _add_verify_parser(clone_sub)
    _add_export_parser(clone_sub)
    _add_fork_parser(clone_sub)
    _add_gc_parser(clone_sub)
    _add_prove_parser(clone_sub)
    _add_head_parser(clone_sub)


def _head_type(value: str) -> str:
    """:func:`_digest_type` for ``--assert-head``: its refusal names this flag, not another."""
    try:
        return _digest_type(value)
    except argparse.ArgumentTypeError as error:
        raise argparse.ArgumentTypeError(
            str(error).replace("--assert-digest", "--assert-head")
        ) from None


def _instant(ms: int) -> str:
    """*ms* since the epoch as a UTC instant, as ``clone try`` prints G; the number when it has none."""
    from flux_engine.clone.run import _utc_text

    return _utc_text(ms)


def _ticks(count: int) -> str:
    """A count of ticks as a phrase: ``1 tick``, ``2 ticks``."""
    return f"{count} tick" if count == 1 else f"{count} ticks"


def _rows_text(rows: Any) -> str:
    """The per-stream row counts, each name as the engine writes a name into a diagnostic."""
    from flux_engine.seam.coverage import printable

    return ", ".join(f"{printable(name)}={count}" for name, count in rows.items()) or "no stream"


def _report_text(report: Any, *, until: bool = False) -> str:
    return _document_text(report.as_document(), until=until)


def _stop_words(reason: str, *, until: bool = False) -> str:
    """Why a run stopped, in words: *reason* is the report's ``stopped``, *until* says the run was
    given a date and not a count."""
    if reason == "ticks":
        return "the --until date" if until else "the --ticks count"
    return {"stopped": "a stop request", "reach": "the reach", "signal": "a signal"}.get(
        reason, reason
    )


def _document_text(document: Dict[str, Any], *, until: bool = False) -> str:
    """The text of a start, step, resume or up: from the report's document, so every route agrees."""
    rows = _rows_text(document["rows"])
    why = _stop_words(document["stopped"], until=until)
    text = (
        f"clone {document['cloneId']}\n"
        f"tick {document['tick']}, head {document['head']}\n"
        f"stopped after {_ticks(document['stepped'])}: {why}; rows: {rows}"
    )
    start = document.get("resumedFrom")
    regenerated = document.get("regenerated", 0)
    if start is not None:
        text += f"\nresumed from the checkpoint of tick {start}, {_ticks(regenerated)} regenerated"
    elif regenerated:
        text += f"\nresumed from genesis, {_ticks(regenerated)} regenerated"
    for note in document.get("notes", ()):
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
    if args.scale is not None:
        return _usage("clone-start", _SCALE_START_REFUSAL, as_json=args.json)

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
            to=None if args.until is None else parse_instant(args.until),
            behind=args.behind,
            simulation_id=args.simulation_id,
        )
        return report.as_document(), _report_text(report, until=args.until is not None)

    return _guarded(args, "clone-start", work, args.clone_dir)


def _cmd_clone_step(args: argparse.Namespace) -> int:
    def work() -> Tuple[Dict[str, Any], str]:
        from flux_engine.clone.run import parse_instant, step_clone

        report = step_clone(
            args.clone,
            ticks=args.ticks,
            to=None if args.until is None else parse_instant(args.until),
            pace=args.pace,
            behind=args.behind,
            bundle_dir=args.bundle,
            state_dir=args.state_dir,
        )
        return report.as_document(), _report_text(report, until=args.until is not None)

    return _guarded(args, "clone-step", work, args.clone)


def _checkpoints_text(held: Any) -> str:
    from flux_engine.seam.coverage import printable

    if held.checkpoint_problem is not None:
        return f"the receipt does not hold ({printable(held.checkpoint_problem)})"
    return ", ".join(str(tick) for tick in held.checkpoints) or "none"


_RESUME_LOCAL_REFUSAL = (
    "--local is for clone up: its broker is removed when the run ends, so a resume has none to "
    "come back to. Resume with --to kafka:HOST:PORT on a broker of your own"
)


def _cmd_clone_resume(args: argparse.Namespace) -> int:
    if args.local:
        return _usage("clone-resume", _RESUME_LOCAL_REFUSAL, as_json=args.json)
    if args.to == "-" and args.json:
        return _usage("clone-resume", _TO_JSON_REFUSAL)
    from flux_engine.clone.control import liveness
    from flux_engine.clone.stages import resume_stage

    before = "stopped"
    if _alive(args.clone):
        before = liveness(args.clone)
    result = _stage_call(
        "clone-resume",
        args.clone,
        lambda: resume_stage(
            args.clone,
            from_genesis=args.from_ == "genesis",
            ticks=args.ticks,
            until=args.until,
            pace=args.pace,
            behind=args.behind,
            surface="cli",
            wait=args.wait,
            bundle=args.bundle,
            state_dir=args.state_dir,
            to=args.to,
            foreground=True,
            to_options=_kv_pairs(args.to_opt),
        ),
    )
    hints: List[str] = []
    if result.success and "control" in result.artifacts:
        control = result.artifacts["control"]
        said = (
            "the clone is running"
            if before == "running"
            else f"the clone runs on: {_acknowledged(control)}"
        )
        result = dataclasses.replace(result, stdout=said)
        hints = [f"fluxsim clone status {_arg(args.clone)}   where it stands"]
    elif result.success:
        text = _document_text(dict(result.artifacts), until=args.until is not None)
        if args.to == "-":
            # Standard output holds the rows, so the summary goes to standard error.
            result = dataclasses.replace(result, stdout="", stderr=text)
        else:
            result = dataclasses.replace(result, stdout=text)
    return _print_result(result, as_json=args.json, next_steps=hints)


def _stage_call(stage: str, where: Any, call: Callable[[], Any]) -> Any:
    """The result of *call*, a stage; an ``OSError`` inside the clone directory is ``FLX-3408``."""
    from flux_engine.api.stages import StageResult
    from flux_engine.clone.directory import CloneDirectoryError
    from flux_engine.core.errors import FluxError

    try:
        try:
            return call()
        except OSError as error:
            if isinstance(error, FluxError) or not _in_clone_dir(error, where):
                raise
            raise CloneDirectoryError(
                f"the clone directory cannot be used: {error.strerror or error}: {error.filename}"
            ) from error
    except FluxError as error:
        return StageResult(
            stage=stage,
            exit_code=1,
            _artifacts={"code": error.code.code},
            stderr=str(error),
            error_code=error.code.code,
        )


def _alive(clone: str) -> bool:
    """Whether a process holds the clone's writer lock; a clone that cannot be probed is not."""
    from flux_engine.clone.control import liveness
    from flux_engine.core.errors import FluxError

    try:
        return liveness(clone) != "stopped"
    except (FluxError, OSError):
        return False


def _arg(path: str) -> str:
    from flux_engine.seam.coverage import printable

    return printable(shlex.quote(str(path)))


def _acknowledged(control: Any) -> str:
    """What the writer acknowledged, in a clause."""
    text = f"{control.state_now}"
    if control.pace_now is not None:
        text += f", pace {control.pace_now}"
    return f"{text} (request {control.sequence} from {control.surface})"


def _control(args: argparse.Namespace, verb: str, hints: Sequence[str]) -> int:
    """``pause``, ``speed`` or ``stop``: one request through the control file, as the ``cli`` surface."""
    from flux_engine.clone.stages import control_stage

    result = control_stage(
        verb, args.clone, pace=getattr(args, "pace", None), surface="cli", wait=args.wait
    )
    if result.success:
        said = f"the clone is {_acknowledged(result.artifacts['control'])}"
        if verb == "stop":
            said = _after_stop(args.clone, args.wait, said)
        result = dataclasses.replace(result, stdout=said)
    return _print_result(result, as_json=args.json, next_steps=hints)


def _after_stop(clone: str, wait: float, said: str) -> str:
    """Wait for the clone's writer to release the directory (up to *wait* seconds) and say whether it has.

    A stop is acknowledged once its checkpoint is written, so this only says whether the directory's
    lock is free yet; it says nothing of the process.
    """
    import time

    deadline = time.monotonic() + wait
    while _alive(clone):
        if time.monotonic() >= deadline:
            return f"{said}; the clone directory is not released yet"
        time.sleep(0.05)
    return f"{said}; the clone directory is released"


def _cmd_clone_pause(args: argparse.Namespace) -> int:
    where = _arg(args.clone)
    return _control(
        args,
        "pause",
        [
            f"fluxsim clone resume {where}   run it on",
            f"fluxsim clone status {where}   where it stands",
        ],
    )


def _cmd_clone_speed(args: argparse.Namespace) -> int:
    return _control(
        args, "speed", [f"fluxsim clone status {_arg(args.clone)} --watch   ticks per second"]
    )


def _cmd_clone_stop(args: argparse.Namespace) -> int:
    where = _arg(args.clone)
    return _control(
        args,
        "stop",
        [
            f"fluxsim clone resume {where} --ticks 10   step it on from its checkpoint",
            f"fluxsim clone verify {where}   check its record",
        ],
    )


_TO_JSON_REFUSAL = "--to - and --json cannot be used together: both write standard output"


def _has_terminal() -> bool:
    """Whether standard input is a terminal that can be asked (it is ``None`` when it is closed)."""
    return sys.stdin is not None and sys.stdin.isatty()


def _local_confirm(yes: bool) -> Callable[[str], bool]:
    """Show what ``--local`` will run, on standard error, and say whether to go on.

    ``--yes`` agrees. Without it a terminal is asked, and without a terminal nothing is started: a
    pipe or a job with no one to answer is never taken for a yes.
    """
    from flux_engine.clone.run import CloneUsageError

    def confirm(text: str) -> bool:
        print(text, file=sys.stderr)
        if yes:
            return True
        if not _has_terminal():
            raise CloneUsageError(
                "--local asks before it starts a container, and there is no terminal to ask at: "
                "add --yes to agree to the commands above"
            )
        sys.stderr.write("Start it? [y/N] ")
        sys.stderr.flush()
        return sys.stdin.readline().strip().lower() in ("y", "yes")

    return confirm


def _cmd_clone_up(args: argparse.Namespace) -> int:
    if args.to == "-" and args.json:
        return _usage("clone-up", _TO_JSON_REFUSAL)
    if args.yes and not args.local:
        return _usage("clone-up", "--yes agrees to what --local starts: give --local with it")
    if args.local and not args.yes and not _has_terminal():
        return _usage(
            "clone-up",
            "--local asks before it starts a container, and there is no terminal to ask at: "
            "add --yes to agree to the commands it will show",
        )
    result = _stage_call("clone-up", args.clone_dir, lambda: _up(args))
    return _print_result(result, as_json=args.json, next_steps=_up_hints(args, result))


def _up(args: argparse.Namespace) -> Any:
    from flux_engine.clone.stages import up_stage

    result = up_stage(
        args.bundle,
        ticks=args.ticks,
        until=args.until,
        clone_dir=args.clone_dir,
        tick=args.tick,
        pace=args.pace,
        behind=args.behind,
        state_dir=args.state_dir,
        to=args.to,
        profile=args.profile,
        foreground=True,
        scale=args.scale,
        to_options=_kv_pairs(args.to_opt),
        local=args.local,
        confirm_local=_local_confirm(args.yes) if args.local else None,
    )
    if not result.success:
        return result
    text = _document_text(dict(result.artifacts), until=args.until is not None)
    text = f"genesis run {result.artifacts['runId']}\n{text}"
    if args.to == "-":
        # Standard output holds the rows, so the summary goes to standard error.
        return dataclasses.replace(result, stdout="", stderr=text)
    return dataclasses.replace(result, stdout=text)


def _up_hints(args: argparse.Namespace, result: Any) -> List[str]:
    if not result.success:
        return []
    where = _arg(str(result.artifacts["cloneDir"]))
    return [
        f"fluxsim clone resume {where} --ticks 10   step it on from its checkpoint",
        f"fluxsim clone status {where}   where it stands",
    ]


def _status_reading(clone: str) -> Tuple[Dict[str, Any], str]:
    """One reading of *clone*: its JSON document and its text."""
    from flux_engine.clone.stages import reading_of, status_artifacts
    from flux_engine.seam.coverage import printable

    reading = reading_of(clone)
    held, view = reading.held, reading.view
    rows = _rows_text(held.rows)
    reach = held.reach
    reach_text = (
        "none (key room)"
        if reach is None
        else f"{printable(reach['until'])} ms "
        f"({printable(reach['emit'])}.{printable(reach['column'])})"
    )
    live = (
        f"{view.pace}, {view.ticks_per_second} ticks per second, lag {view.lag_ms} ms"
        if view.pace is not None
        else "no process runs it"
    )
    request = reading.request
    asked = (
        "none"
        if request is None
        else f"number {request.sequence} from {request.surface or 'no surface'}"
    )
    badge = view.badge
    text = (
        f"clone {held.clone_id}\n"
        f"state {view.state}: {live}\n"
        f"last request: {asked}\n"
        f"tick {held.tick}, head {held.head}\n"
        f"G {_instant(held.g_ms)}, tick {held.tick_ms} ms, reach {reach_text}\n"
        f"rows: {rows}\n"
        f"checkpoints: {_checkpoints_text(held)}\n"
        f"badge: {badge.text} ({badge.reason})"
    )
    return status_artifacts(reading), text


def _cmd_clone_status(args: argparse.Namespace) -> int:
    if args.watch and args.json:
        return _usage(
            "clone-status",
            "--watch and --json cannot be used together: a watch prints until interrupted",
        )
    if args.watch:
        return _watch_status(args)

    def work() -> Tuple[Dict[str, Any], str]:
        return _status_reading(args.clone)

    return _guarded(args, "clone-status", work, args.clone)


def _usage(stage: str, message: str, *, as_json: bool = False) -> int:
    from flux_engine.api.stages import StageResult

    result = StageResult(stage=stage, exit_code=2, stderr=f"clone: {message}")
    return _print_result(result, as_json=as_json)


def _pause_between_readings() -> None:
    import time

    time.sleep(1.0)


def _watch_line(glance: Any) -> str:
    """One line of a watch: the tick, the head through it (its first 12 hex), the state, the writer's report."""
    from flux_engine.seam.coverage import printable

    head = printable(glance.head[: len("sha256:") + 12])
    if glance.pace is None:
        return f"tick {glance.tick}  head {head}  {glance.state}"
    return (
        f"tick {glance.tick}  head {head}  {glance.state}  pace {glance.pace}  "
        f"{glance.ticks_per_second} ticks per second  lag {glance.lag_ms} ms"
    )


def _watch_status(args: argparse.Namespace) -> int:
    """One full reading, then a cheap look every second (:func:`~flux_engine.clone.stages.glance_at`).

    A line is printed when the tick, the state or the pace is not what the last line said, so a
    clone that is stopped, or that no one steers, is said once.
    """
    import sys

    from flux_engine.clone.stages import Glance, glance_at, reading_of
    from flux_engine.core.errors import FluxError

    try:
        view = reading_of(args.clone).view
        print(f"clone {view.clone_id}, head {view.head}", flush=True)
        glance = Glance(
            view.tick, view.state, view.pace, view.ticks_per_second, view.lag_ms, view.head
        )
        shown = None
        while True:
            now = (glance.tick, glance.state, glance.pace)
            if now != shown:
                print(_watch_line(glance), flush=True)
                shown = now
            _pause_between_readings()
            glance = glance_at(args.clone, glance.tick, glance.head)
    except KeyboardInterrupt:
        return 0
    except FluxError as error:
        print(str(error), file=sys.stderr)
        return 1


def _cmd_clone_tui(args: argparse.Namespace) -> int:
    """Run the terminal view; Textual is imported by the view, never here."""
    from flux_engine.clone.tui import TuiUnavailable, run_tui

    try:
        return run_tui(args.root, read_only=args.read_only)
    except TuiUnavailable as error:
        return _usage("clone-tui", str(error))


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
            entries=args.entries,
        )
        return (
            {"head": found, "through": args.through},
            f"replay through tick {args.through} matches asserted head {found}",
        )

    return _guarded(args, "clone-replay", work)


#: The most bytes of an entry file read.
_ENTRY_FILE_BYTES = 1024 * 1024


def _entry_document(path: str) -> Dict[str, Any]:
    """The author's entry in *path*: a JSON object of parameter, group (optional) and value."""
    import json

    from flux_engine.clone.run import CloneUsageError
    from flux_engine.safeio import read_bytes_nofollow

    try:
        data = read_bytes_nofollow(path, _ENTRY_FILE_BYTES + 1)
    except OSError as error:
        raise CloneUsageError(f"the entry file cannot be read: {error.strerror or error}") from None
    if len(data) > _ENTRY_FILE_BYTES:
        raise CloneUsageError(f"the entry file is above {_ENTRY_FILE_BYTES} bytes")
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise CloneUsageError("the entry file is not JSON") from None
    if not isinstance(document, dict) or not {"parameter", "value"} <= set(document) <= {
        "parameter",
        "group",
        "value",
    }:
        raise CloneUsageError(
            "an entry file is a JSON object of parameter, group and value; the kernel sets the "
            "author, seq and from"
        )
    group = document.get("group", {})
    if not isinstance(document["parameter"], str) or not isinstance(group, dict):
        raise CloneUsageError("parameter is text and group an object from each column to a level")
    return {"parameter": document["parameter"], "group": group, "value": document["value"]}


def _entry_text(report: Any) -> str:
    verdict = report.verdict
    if verdict.entry is None:
        return f"refused: {verdict.reason}"
    said = "pulled back" if verdict.status == "pulledBack" else "accepted"
    text = (
        f"entry {verdict.entry.seq} {said}: {verdict.entry.parameter} takes effect from tick "
        f"{report.from_tick}"
    )
    if verdict.status == "pulledBack":
        text += f"\n{verdict.reason}"
    return text


def _cmd_clone_entry(args: argparse.Namespace) -> int:
    def work() -> Tuple[Any, ...]:
        from flux_engine.clone.run import add_entry

        held = _entry_document(args.file)
        report = add_entry(
            args.clone,
            held["parameter"],
            held["group"],
            held["value"],
            bundle_dir=args.bundle,
            state_dir=args.state_dir,
        )
        if report.verdict.entry is None:
            return report.as_document(), "", 1, f"clone: refused: {report.verdict.reason}"
        return report.as_document(), _entry_text(report)

    return _guarded(args, "clone-entry-add", work, args.clone)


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
    from flux_engine.clone.run import _tick_text
    from flux_engine.seam.coverage import printable

    if report.bundle_head is None:
        head = f"stored head {report.head}, not the bundle's: the record does not hold"
    elif report.from_checkpoint is not None:
        head = (
            f"head {report.bundle_head} (regenerated after tick {report.from_checkpoint[0]} only)"
        )
    else:
        head = f"head {report.bundle_head}"
    return [
        f"clone {report.clone_id}",
        f"through tick {report.through} of {_tick_text(report.tick_ms)}, {head}",
        f"bundle {printable(report.bundle[0])} ({_source_text(report.bundle[1])})",
        f"state dir {printable(report.state_dir[0])} ({_source_text(report.state_dir[1])})",
        f"run {printable(report.run_id)}, input digest {printable(report.input_digest)}, "
        f"genesis run digest {printable(report.genesis)}",
    ]


def _record_line(report: Any) -> str:
    from flux_engine.seam.coverage import printable

    record = report.record
    tail = record.verified_from > 1
    if record.failing is None:
        span = (
            _range_text("tick", record.verified_from, record.verified_through)
            if tail
            else _ticks(record.verified_through)
        )
        return f"record: pass, {span} equal to the bundle's"
    tick, stream = record.failing
    what = "the leaf" if stream is None else f"stream {printable(stream)}"
    text = f"record: FAIL, tick {tick}, {what}, is not what the bundle gives"
    if tail and tick == record.verified_from:
        text += " (or the checkpoint does not hold: run the full check)"
    return text


def _order_line(report: Any) -> str:
    from flux_engine.seam.coverage import printable

    failing = report.order.failing
    if failing is None:
        through = report.checked_through
        if report.order.status != "pass":
            return "order: no tick checked"
        if report.order.checked_after:
            return f"order: pass, {_range_text('tick', report.order.checked_after + 1, through)}"
        return f"order: pass through tick {through}"
    tick, stream, row = failing
    where = "" if row is None else f", row {row}"
    return f"order: FAIL, tick {tick} of stream {printable(stream)}{where}"


def _line_text(name: str, line: Any) -> str:
    """One enforced line of a window: its status, its entities and, if it fails, the first that does."""
    from flux_engine.seam.coverage import printable

    if name == "divergence:klPerWindow":
        return f"  {name}: {line.status}"
    text = f"  {name}: {line.status}, {line.entities} entities"
    if line.failing is not None:
        entity = "" if line.failing.entity is None else f"entity {line.failing.entity} "
        text += f"; first failing: {entity}of stream {printable(line.failing.stream)}"
        if line.failing.row is not None:
            text += f", its first row in the window: {line.failing.row}"
    return text


def _stat_text(line: Any) -> str:
    """One statistical line of a window: its status, what it compared and where its CUSUM stands."""
    from flux_engine.seam.coverage import printable

    return (
        f"  statistics {line.name} of {printable(line.stream)}: {line.status}, {line.detail}; "
        f"CUSUM {line.cusum:.2f} of {line.limit:.2f}"
    )


def _window_lines(window: Any, *, lines_run: bool = True) -> List[str]:
    """A window's own line and one line for each of its enforced lines.

    A window of a check from a checkpoint ran no line of the history or the events, so it does not say pass.
    """
    cut = ", partial" if window.partial else ""
    if not window.ok:
        verdict = "FAIL"
    else:
        verdict = "pass" if lines_run else "window lines not run"
    lines = [f"window {window.window} (ticks {window.first}-{window.last}{cut}): {verdict}"]
    lines.extend(_line_text(name, line) for name, line in window.lines.items())
    lines.extend(_stat_text(held) for held in window.statistics)
    from decimal import Decimal

    for held in window.divergence:
        cap = "no cap" if held["cap"] is None else f"cap {held['cap']}"
        nats = f"{Decimal(held['nats']):.6g}"
        lines.append(f"  {held['parameter']}: {nats} nats from the bundle's law ({cap})")
    return lines


def _not_checked_line(skipped: Any) -> str:
    return (
        f"{_range_text('window', skipped.first_window, skipped.last_window)} "
        f"({_range_text('tick', skipped.first_tick, skipped.last_tick)}): not checked, "
        f"the record does not hold from tick {skipped.first_tick}"
    )


def _receipt_line(held: Mapping[str, str]) -> str:
    """The privacy receipt line: a pass or a failure says so, the rest is the sentence the check gave."""
    status = held["status"]
    if status == "pass":
        return f"privacy receipt: pass: {held['detail']}"
    if status == "fail":
        return f"privacy receipt: FAIL: {held['detail']}"
    if status == "not-checked":
        return f"privacy receipt: not checked: {held['detail']}"
    return f"privacy receipt: {held['detail']}"


def _why_not(report: Any) -> str:
    """What a verify that fails says last: damage, or rows that hold and a statistical line that does not."""
    if not report.holds:
        return "the clone does not hold"
    return (
        "every row is the bundle's, but a statistical line fails: "
        "chance, or draws that do not follow the declared law"
    )


def _verify_text(report: Any) -> str:
    lines = _sources_lines(report)
    if report.from_checkpoint is not None:
        tick = report.from_checkpoint[0]
        lines.append(
            f"from the checkpoint at tick {tick}: ticks 1-{tick} stand on its receipt and tree edge "
            "and were not regenerated; window lines: not checked"
        )
    lines.append(_record_line(report))
    lines.append(_order_line(report))
    for window in report.windows:
        lines.extend(_window_lines(window, lines_run=report.full))
    if report.not_checked is not None:
        lines.append(_not_checked_line(report.not_checked))
    lines.append(_receipt_line(report.privacy_receipt))
    entries = report.entries
    if entries["status"] == "none":
        lines.append(f"entries: {entries['detail']}")
    else:
        verdict = "pass" if entries["status"] == "pass" else "FAIL"
        lines.append(f"entries: {verdict}: {entries['detail']}")
    lines.append("not yet checked: " + "; ".join(report.not_yet_checked))
    badge = report.badge
    lines.append(f"badge: {badge.text} ({badge.reason})")
    if report.full:
        lines.append("the clone holds" if report.ok else _why_not(report))
    else:
        lines.extend(f"not checked: {item}" for item in report.skipped)
        lines.append(
            "the ticks after the checkpoint hold; this is not a full verify"
            if report.ok
            else "the ticks after the checkpoint do not hold"
        )
    return "\n".join(lines)


def _cmd_clone_verify(args: argparse.Namespace) -> int:
    def work() -> Tuple[Dict[str, Any], str, int, str]:
        from flux_engine.clone.verify import verify_clone

        report = verify_clone(
            args.clone,
            through=args.through,
            bundle_dir=args.bundle,
            state_dir=args.state_dir,
            from_checkpoint=args.from_checkpoint,
        )
        if report.ok:
            return report.as_document(), _verify_text(report), 0, ""
        return report.as_document(), _verify_text(report), 1, _why_not(report)

    return _guarded(args, "clone-verify", work, args.clone)


def _row_text(row: Any) -> str:
    from flux_engine.clone.targets import row_text

    return row_text(row)


def _try_text(report: Any) -> str:
    from flux_engine.seam.coverage import printable

    world = (
        "the demo world, a lending library: declared numbers only"
        if report.bundle is None
        else f"bundle {printable(report.bundle)}"
    )
    sized = "" if report.scale is None else f", --scale {report.scale}"
    lines = [f"{world}; genesis {report.genesis}, G {report.g}{sized}"]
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
    if args.profile is not None and args.bundle is None:
        return "--profile is the profile a bundle pins; the demo world pins none"
    if args.save is not None and args.watch:
        return "--save writes the demo world and runs nothing; watch the saved bundle afterwards"
    if args.save is not None and (
        args.ticks is not None
        or args.rows is not None
        or args.tick is not None
        or args.scale is not None
    ):
        return (
            "--save writes the demo world and runs nothing, so --ticks, --rows, --tick and "
            "--scale do not apply to it"
        )
    if args.watch and args.bundle is None:
        return "--watch needs a bundle to watch; write the demo out first with --save DIR"
    if args.watch and args.json:
        return "--watch and --json cannot be used together: a watch prints until interrupted"
    return None


#: What ``clone try`` runs and shows when ``--ticks``, ``--rows`` and ``--tick`` are not given.
_TRY_TICKS, _TRY_ROWS, _TRY_TICK = 10, 3, "P1D"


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
            args.bundle,
            ticks=_TRY_TICKS if args.ticks is None else args.ticks,
            rows=_TRY_ROWS if args.rows is None else args.rows,
            tick_ms=parse_tick(_TRY_TICK if args.tick is None else args.tick),
            profile=args.profile,
            scale=args.scale,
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
        tick_ms = parse_tick(_TRY_TICK if args.tick is None else args.tick)
        watch_clone(
            args.bundle,
            ticks=_TRY_TICKS if args.ticks is None else args.ticks,
            rows=_TRY_ROWS if args.rows is None else args.rows,
            tick_ms=tick_ms,
            profile=args.profile,
            scale=args.scale,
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


# -- export, fork and gc ----------------------------------------------------------------------------


def _add_export_parser(
    clone_sub: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> None:
    """Add ``fluxsim clone export`` to *clone_sub*."""
    export_p = clone_sub.add_parser(
        "export",
        help="write a clone, as of a tick, as a run that fluxsim verify takes",
        description=(
            "Write the clone as of a tick as a run directory, DIR/runs/<run id>, that "
            "fluxsim verify reads like any other run. The clone is checked first, as clone verify "
            "checks it, and one that does not hold is not exported. A clone whose rows hold and whose "
            "statistical lines do not is exported with a warning (statisticalAlarms in the JSON "
            "report). The events and the history "
            "are the ones the clone made through that tick. Where several events emits read one "
            "history, each with a lag of its own, the export holds the changes every one of them has "
            "recorded: an event about any other is left out, and the report counts them by stream "
            "(eventsLeftOut in the JSON report). The plan carries a clone member that "
            "names the clone, the tick and its head, and the run id is the one its new plan gives. "
            "What fluxsim ship wrote for the recorded run (the scorecard, the evidence report, the "
            "accuracy and calibration records, the sink receipts and the fidelity records) is not "
            "copied, and the report names what was left out; ship the export again for its own "
            "evidence. The export is checked by fluxsim verify. Where the state directory holds a "
            "golden baseline of the recorded run, verify holds the export to it: only the emits "
            "the bundle continues may differ from it; with no baseline the golden leg says so. "
            "fluxsim replay does not apply to an export, which is not a recorded run: replay the "
            "clone with fluxsim clone replay. Nothing is written until the clone, the history "
            "and the target have all held; the folders it makes are for you alone. Exit 0 when "
            "the run is written; exit 1 for a clone that does not hold (FLX-3407), a run "
            "directory DIR/runs/<run id> that already exists, a DIR or DIR/runs that another "
            "user owns or could change, a DIR that is, or lies under, the clone or the recorded "
            "run, a link in the way, or a target that cannot be written; exit 2 for a --through "
            "outside the committed ticks and a clone with no committed tick."
        ),
    )
    export_p.add_argument("clone", help="the clone directory")
    export_p.add_argument(
        "--to",
        required=True,
        metavar="DIR",
        help=(
            "the state directory to write the run under: DIR/runs/<run id>; DIR may exist or be "
            "missing, and only DIR/runs/<run id> must not exist"
        ),
    )
    export_p.add_argument(
        "--through",
        type=int,
        default=None,
        metavar="N",
        help="the last tick to export, from 1 to the committed tick (default: the committed tick)",
    )
    export_p.add_argument(
        "--bundle",
        default=None,
        help="the bundle (default: the one the clone started from, in its source.json)",
    )
    export_p.add_argument(
        "--state-dir",
        default=None,
        help=(
            "the run-state directory of the recorded run "
            "(default: the one the clone started from, in its source.json)"
        ),
    )
    _add_json_flag(export_p)
    export_p.set_defaults(stage_name="clone-export")


def _add_fork_parser(
    clone_sub: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> None:
    """Add ``fluxsim clone fork`` to *clone_sub*."""
    fork_p = clone_sub.add_parser(
        "fork",
        help="make a new clone that holds a clone's first ticks and carries on from them",
        description=(
            "Make a new clone from a clone's first K ticks. The clone is checked through tick K "
            "first, as clone verify checks it, and one that does not hold is not forked. A clone whose "
            "rows hold and whose statistical lines do not is forked with a warning "
            "(statisticalAlarms in the JSON report). The new "
            "clone has a new id and the same history, genesis, tick size and recorded run, so it "
            "has the same privacy receipt and budget; nothing is refreshed. Its leaves and ticks "
            "1 to K are copies of the parent's, it holds a checkpoint at tick K, and its "
            "clone.json names its parent, the tick and the head through it. fluxsim clone resume "
            "carries it on. --ttl only marks when the fork may be collected: nothing removes it "
            "but fluxsim clone gc. Exit 0 when the fork is made; exit 1 for a clone that does not "
            "hold (FLX-3407), a --clone-dir that holds anything, that you do not own, or that "
            "is, or lies under, the clone being forked, or a link in the way; exit 2 for an --at outside the committed ticks, a --ttl that is not a fixed "
            "duration above zero, and a clone with no committed tick."
        ),
    )
    fork_p.add_argument("clone", help="the clone directory to fork")
    fork_p.add_argument(
        "--clone-dir",
        required=True,
        metavar="NEW",
        help=(
            "the directory of the new clone: missing, or an empty directory you own; not the "
            "clone being forked and not inside it"
        ),
    )
    fork_p.add_argument(
        "--at",
        type=int,
        default=None,
        metavar="K",
        help="the tick to fork at, from 1 to the committed tick (default: the committed tick)",
    )
    fork_p.add_argument(
        "--ttl",
        default=None,
        metavar="DURATION",
        help=(
            "mark the fork to expire this long from now, a fixed ISO 8601 duration above zero of "
            "days, hours, minutes or seconds such as P7D or PT6H; only clone gc removes it "
            "(default: no expiry)"
        ),
    )
    fork_p.add_argument(
        "--bundle",
        default=None,
        help="the bundle (default: the one the clone started from, in its source.json)",
    )
    fork_p.add_argument(
        "--state-dir",
        default=None,
        help=(
            "the run-state directory of the recorded run "
            "(default: the one the clone started from, in its source.json)"
        ),
    )
    _add_json_flag(fork_p)
    fork_p.set_defaults(stage_name="clone-fork")


def _add_gc_parser(
    clone_sub: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> None:
    """Add ``fluxsim clone gc`` to *clone_sub*."""
    gc_p = clone_sub.add_parser(
        "gc",
        help="remove the forks whose expiry has passed",
        description=(
            "Remove the forks whose expiry (set by clone fork --ttl) has passed. Each PATH is a "
            "clone directory or a folder whose immediate children are clone directories; nothing "
            "is searched below that. A clone is removed only when its expiry has passed, no "
            "process holds its writer lock, it belongs to this user, neither it nor the folder "
            "that holds it grants group or other write permission, and nothing in it is a link "
            "or other than a regular file or directory. A clone with no expiry is never removed. "
            "Only the names a clone directory makes are removed; a clone that holds anything else "
            "stays, and is reported kept with the reason. --dry-run lists what would be removed "
            "and removes nothing. The report lists what was removed, what was kept and why, and "
            "what has not expired. Exit 0 when the sweep ran, whether or not it removed anything: "
            "a clone it keeps is reported with the reason and is not a failure; exit 2 for a PATH "
            "that does not exist."
        ),
    )
    gc_p.add_argument(
        "paths",
        nargs="+",
        metavar="PATH",
        help="a clone directory, or a folder whose immediate children are clone directories",
    )
    gc_p.add_argument(
        "--dry-run",
        action="store_true",
        help="list what would be removed and remove nothing",
    )
    _add_json_flag(gc_p)
    gc_p.set_defaults(stage_name="clone-gc")


def _alarm_lines(report: Any, more: str = "") -> List[str]:
    """One warning for each statistical line of the clone's verify that fails; *more* ends it."""
    from flux_engine.seam.coverage import printable

    return [
        f"warning: the statistical line {alarm.line} of {printable(alarm.stream)} first fails in window "
        f"{alarm.window} ({alarm.detail}): chance, or draws that do not follow the declared law{more}"
        for alarm in report.statistical_alarms
    ]


def _export_text(report: Any, args: argparse.Namespace) -> str:
    from flux_engine.seam.coverage import printable

    state = _arg(args.to)
    bundle = "BUNDLE" if args.bundle is None else _arg(args.bundle)
    lines = [
        f"clone {report.clone_id}",
        f"exported through tick {report.through}, head {report.head}",
        f"run {report.run_id} written to {printable(report.run_dir)}",
        f"plan digest {report.plan_digest}, run digest {report.run_digest}",
        "rows: " + _rows_text(report.rows),
    ]
    if report.left_out:
        lines.append(
            "left out, ship the export for its own evidence: "
            + ", ".join(printable(name) for name in report.left_out)
        )
    lines.extend(held.text() for held in report.events_left_out)
    lines.extend(_alarm_lines(report))
    lines.append(f"next: fluxsim verify {bundle} --run-id {report.run_id} --state-dir {state}")
    return "\n".join(lines)


def _cmd_clone_export(args: argparse.Namespace) -> int:
    def work() -> Tuple[Dict[str, Any], str]:
        from flux_engine.clone.export import export_clone

        report = export_clone(
            args.clone,
            to=args.to,
            through=args.through,
            bundle_dir=args.bundle,
            state_dir=args.state_dir,
        )
        return report.as_document(), _export_text(report, args)

    return _guarded(args, "clone-export", work, args.clone)


def _fork_text(report: Any) -> str:
    from flux_engine.seam.coverage import printable

    expiry = "no expiry"
    if report.expires_ms is not None:
        expiry = (
            f"marked to expire at {report.as_document()['expiresAt']}; fluxsim clone gc removes it"
        )
    return "\n".join(
        [
            f"clone {report.clone_id}, forked from {report.parent}",
            f"at tick {report.tick}, head {report.head}",
            f"in {printable(report.clone_dir)}, {expiry}",
            *_alarm_lines(report, "; the fork's own verify fails on it too"),
            f"next: fluxsim clone resume {_arg(report.clone_dir)}   carry it on from tick {report.tick}",
        ]
    )


def _cmd_clone_fork(args: argparse.Namespace) -> int:
    def work() -> Tuple[Dict[str, Any], str]:
        from flux_engine.clone.fork import fork_clone

        report = fork_clone(
            args.clone,
            clone_dir_new=args.clone_dir,
            at=args.at,
            ttl=args.ttl,
            bundle_dir=args.bundle,
            state_dir=args.state_dir,
        )
        return report.as_document(), _fork_text(report)

    return _guarded(args, "clone-fork", work, args.clone)


def _gc_entry_text(entry: Any, *, why: bool = False) -> str:
    from flux_engine.seam.coverage import printable

    text = f"  {printable(entry.path)}"
    if entry.clone_id is not None:
        text += f" (clone {entry.clone_id})"
    if why and entry.reason:
        text += f": {printable(entry.reason)}"
    return text


def _gc_text(report: Any) -> str:
    removed = "would remove" if report.dry_run else "removed"
    lines = [
        f"{removed} {len(report.removed)}, kept {len(report.kept)}, not expired {len(report.not_expired)}"
    ]
    for heading, entries, why in (
        (removed, report.removed, False),
        ("kept", report.kept, True),
        ("not expired", report.not_expired, False),
    ):
        if entries:
            lines.append(f"{heading}:")
            lines.extend(_gc_entry_text(entry, why=why) for entry in entries)
    if report.dry_run:
        lines.append("dry run: nothing was removed")
    return "\n".join(lines)


def _cmd_clone_gc(args: argparse.Namespace) -> int:
    def work() -> Tuple[Dict[str, Any], str]:
        from flux_engine.clone.gc import collect

        report = collect(args.paths, dry_run=args.dry_run)
        return report.as_document(), _gc_text(report)

    return _guarded(args, "clone-gc", work)


def _add_prove_parser(
    clone_sub: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> None:
    """Add ``fluxsim clone prove`` to *clone_sub*."""
    prove_p = clone_sub.add_parser(
        "prove",
        help="give a proof about a clone's tree head, or check one",
        description=(
            "Prove something about a clone's tree head, in a document that anyone can check "
            "without the clone, or check such a document. --leaf TICK gives an inclusion proof: "
            "the leaf of that tick is in the tree over the clone's committed leaves (tick 0 is "
            "genesis). --consistent-from TICK gives a consistency proof: the head at that tick is "
            "a prefix of the clone's head now, so a clone that has gone on has kept every tick it "
            "had. Both print the document, canonical JSON, and read the clone without writing to "
            "it. --check FILE checks a document. A check says whether the document agrees with "
            "itself, and the report says which of its facts a trusted source settled: the head it "
            "reaches, the head a consistency proof starts from, and the tick it ends at (a path "
            "does not fix that tick, so it is the document's claim until a source gives it). The "
            "sources are the clone (whose id the document must carry), --head and --old-head, and "
            "--checkpoint, a signed head from clone head, with the --trust-key that signed it and "
            "the origin the document's clone has, or --origin. Every source given is checked, "
            "and none replaces another; --head and --checkpoint are two ways to name the head, "
            "so they are not given together. Exit 0 when the document holds and reaches each source "
            "given; exit 1 when it does not, when FILE is a link or too big, and for a clone "
            "directory that does not hold or is missing (FLX-3408); exit 2 for a tick the clone "
            "does not have, a FILE that is missing and a mix of arguments that has no meaning."
        ),
    )
    prove_p.add_argument(
        "clone",
        nargs="?",
        help="the clone directory (needed to give a proof; with --check, it anchors the document)",
    )
    mode = prove_p.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--leaf",
        type=int,
        default=None,
        metavar="TICK",
        help="give the proof that the leaf of this tick is in the clone's tree head",
    )
    mode.add_argument(
        "--consistent-from",
        type=int,
        default=None,
        metavar="TICK",
        help="give the proof that the head at this tick is a prefix of the clone's head now",
    )
    mode.add_argument(
        "--check",
        default=None,
        metavar="FILE",
        help="check the proof document in FILE",
    )
    prove_p.add_argument(
        "--head",
        type=_proof_head_type,
        default=None,
        metavar="SHA256",
        help="the head the document must reach (an inclusion proof's head, a consistency proof's new head)",
    )
    prove_p.add_argument(
        "--old-head",
        type=_proof_head_type,
        default=None,
        metavar="SHA256",
        help="the head a consistency proof must start from",
    )
    prove_p.add_argument(
        "--checkpoint",
        default=None,
        metavar="FILE",
        help="a signed head (clone head --signing-key) that gives the head and the tick the document must reach; needs --trust-key",
    )
    prove_p.add_argument(
        "--origin",
        default=None,
        metavar="NAME",
        help="the origin and key name --checkpoint must carry (default: the one the document's clone has)",
    )
    prove_p.add_argument(
        "--trust-key",
        type=_trust_key_type,
        default=None,
        metavar="FILE",
        help="file holding the 32-byte ed25519 public key (raw or hex) that signed --checkpoint",
    )
    _add_json_flag(prove_p)
    prove_p.set_defaults(stage_name="clone-prove")


def _add_head_parser(
    clone_sub: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> None:
    """Add ``fluxsim clone head`` to *clone_sub*."""
    head_p = clone_sub.add_parser(
        "head",
        help="print a clone's tree head, signed as a checkpoint, or check a signed one",
        description=(
            "Print the clone's tree head and the tick it is through. With --signing-key, print it "
            "as a signed checkpoint in the C2SP formats (tlog-checkpoint inside a signed-note, "
            "Ed25519): the origin line names the clone, then the number of leaves (the committed "
            "tick plus one) and the root. The origin is also the name of the key: "
            "flux-clone/ and the clone's id unless --origin gives another. The note is printed as "
            "it is, so it can be saved and given to a reader; with --json it comes with the "
            "verifier key text and the public key, which a reader gives back as --trust-key. "
            "--check FILE checks a signed head against --trust-key, the public key a reader trusts, "
            "and prints the checkpoint it holds. Given the clone, it also checks that the origin "
            "is the clone's (or --origin) and that the clone has the head the note signed at that "
            "size; without the clone the origin is the note's own and is not compared with "
            "anything. Exit 0 when the head was printed or the note checks; exit 1 when a note "
            "does not, or does not match the clone, and for a clone directory that does not hold "
            "or is missing (FLX-3408); exit 2 for arguments that have no meaning, such as --check "
            "without --trust-key."
        ),
    )
    head_p.add_argument(
        "clone",
        nargs="?",
        help="the clone directory (needed to print a head; with --check, it is compared with the note)",
    )
    head_p.add_argument(
        "--signing-key",
        type=_signing_key_type,
        default=None,
        metavar="FILE",
        help="file holding the 32-byte ed25519 seed (raw or hex) to sign the head with",
    )
    head_p.add_argument(
        "--origin",
        default=None,
        metavar="NAME",
        help="the origin line and key name to sign under, or the one --check must find (default: the clone's)",
    )
    head_p.add_argument(
        "--check",
        default=None,
        metavar="FILE",
        help="check the signed head in FILE",
    )
    head_p.add_argument(
        "--trust-key",
        type=_trust_key_type,
        default=None,
        metavar="FILE",
        help="file holding the 32-byte ed25519 public key (raw or hex) the note must be signed with",
    )
    _add_json_flag(head_p)
    head_p.set_defaults(stage_name="clone-head")


def _prove_usage(message: str) -> Exception:
    from flux_engine.clone.run import CloneUsageError

    return CloneUsageError(message)


def _proof_head_type(value: str) -> str:
    """:func:`_digest_type` for the head flags of ``clone prove``: its refusal names a head, not a digest."""
    try:
        return _digest_type(value)
    except argparse.ArgumentTypeError as error:
        raise argparse.ArgumentTypeError(str(error).replace("--assert-digest", "a head")) from None


def _read_proof_file(path: str) -> bytes:
    """The bytes of a document or a note: a regular file, read from the file that was opened, bounded."""
    from flux_engine import safeio
    from flux_engine.clone import prove
    from flux_engine.core.errors import FluxError

    try:
        data = safeio.read_bytes_nofollow(path, prove.MAX_BYTES + 1)
    except FluxError:
        raise
    except OSError as error:
        raise _prove_usage(f"{path}: {error.strerror or error}") from error
    if len(data) > prove.MAX_BYTES:
        raise prove.ProofError(f"{path} is more than {prove.MAX_BYTES} bytes")
    return data


def _open_leaves(path: str) -> Tuple[List[bytes], str]:
    """The committed leaves and the id of the clone at *path*, read without taking the writer lock."""
    from flux_engine.clone.directory import CloneDirectory

    with CloneDirectory.open(path) as directory:
        return directory.leaves(), directory.clone_id


def _clone_head_at(leaves: Sequence[bytes], tick: Any) -> str:
    from flux_engine.clone import leaf as leaf_mod
    from flux_engine.clone import prove

    if isinstance(tick, bool) or not isinstance(tick, int) or not 0 <= tick < len(leaves):
        raise prove.ProofError(f"the clone has not reached tick {tick}")
    return leaf_mod.head(leaves[: tick + 1])


def _cmd_clone_prove(args: argparse.Namespace) -> int:
    def work() -> Tuple[Dict[str, Any], str, int, str]:
        from flux_engine.clone import prove

        checking = args.check is not None
        if not checking and (
            args.head is not None
            or args.old_head is not None
            or args.checkpoint is not None
            or args.trust_key is not None
            or args.origin is not None
        ):
            raise _prove_usage(
                "--head, --old-head, --checkpoint, --trust-key and --origin anchor a document; "
                "they go with --check"
            )
        if args.clone is None and not checking:
            raise _prove_usage("giving a proof needs the clone directory")
        if (args.checkpoint is None) != (args.trust_key is None):
            raise _prove_usage("--checkpoint and --trust-key go together")
        if args.origin is not None and args.checkpoint is None:
            raise _prove_usage("--origin names the origin of --checkpoint; it goes with it")
        if args.head is not None and args.checkpoint is not None:
            raise _prove_usage("give one anchor for the head: --head or --checkpoint")

        if not checking:
            leaves, made_of = _open_leaves(args.clone)
            tick = args.leaf if args.leaf is not None else args.consistent_from
            try:
                document = (
                    prove.inclusion_document(leaves, made_of, tick)
                    if args.leaf is not None
                    else prove.consistency_document(leaves, made_of, tick)
                )
            except prove.ProofUsageError as error:
                raise _prove_usage(str(error)) from error
            return document, prove.document_text(document), 0, ""

        try:
            document = prove.read_document(_read_proof_file(args.check))
            kind = prove.kind_of(document)
            if kind == "inclusion" and args.old_head is not None:
                raise _prove_usage(
                    "--old-head is the start of a consistency proof; this is an inclusion proof"
                )
            held: Optional[List[bytes]] = None
            clone_id: Optional[str] = None
            if args.clone is not None:
                held, clone_id = _open_leaves(args.clone)
            checkpoint = None
            if args.checkpoint is not None:
                try:
                    name = (
                        args.origin if args.origin is not None else prove.document_origin(document)
                    )
                    note = _read_proof_file(args.checkpoint)
                    checkpoint = prove.verify_signed_head(note, args.trust_key, name=name)
                except prove.ProofError as error:
                    return (
                        {"ok": False, "reason": str(error)},
                        "",
                        1,
                        f"the checkpoint does not hold: {error}",
                    )
            return _check_proof(document, kind, args, checkpoint, held, clone_id)
        except prove.ProofError as error:
            return {"ok": False, "reason": str(error)}, "", 1, f"the proof does not hold: {error}"

    return _guarded(args, "clone-prove", work, args.clone)


def _check_proof(
    document: Dict[str, Any],
    kind: str,
    args: argparse.Namespace,
    checkpoint: Any,
    leaves: Optional[List[bytes]],
    clone_id: Optional[str],
) -> Tuple[Dict[str, Any], str, int, str]:
    """Check *document* alone, then against every anchor given: each one is checked, none replaces another."""
    from flux_engine.clone import prove

    inclusion = kind == "inclusion"
    check = prove.verify_inclusion_document if inclusion else prove.verify_consistency_document
    end = "throughTick" if inclusion else "newTick"
    end_key = "through" if inclusion else "new_tick"
    head = check(document).head
    head_by: List[str] = []
    ticks_by: List[str] = []
    old_by: List[str] = []

    def against(label: str, **facts: Any) -> None:
        try:
            got = check(document, **facts)
        except prove.ProofError as error:
            raise prove.ProofError(f"{label}: {error}") from error
        for found, settled in (
            (head_by, got.anchored),
            (ticks_by, got.ticks_fixed),
            (old_by, got.old_anchored),
        ):
            if settled:
                found.append(label)

    if leaves is not None:
        if document["cloneId"] != clone_id:
            raise prove.ProofError(
                f"the document is of clone {document['cloneId']}, and this clone is {clone_id}"
            )
        reached = document[end]
        facts: Dict[str, Any] = {
            "head" if inclusion else "new_head": _clone_head_at(leaves, reached),
            end_key: reached,
        }
        if not inclusion:
            facts.update(
                old_head=_clone_head_at(leaves, document["oldTick"]), old_tick=document["oldTick"]
            )
        against("the clone", **facts)
    if args.head is not None or args.old_head is not None:
        facts = {"head" if inclusion else "new_head": args.head}
        if not inclusion:
            facts["old_head"] = args.old_head
        against("--head" if args.head is not None else "--old-head", **facts)
    if checkpoint is not None:
        against(
            "the checkpoint",
            **{"head" if inclusion else "new_head": checkpoint.head, end_key: checkpoint.tick},
        )

    tick = document["tick"] if inclusion else document["oldTick"]
    artifacts: Dict[str, Any] = {
        "ok": True,
        "kind": kind,
        "head": head,
        "anchored": bool(head_by),
        "ticksConfirmed": bool(ticks_by),
        "anchors": sorted(set(head_by + ticks_by + old_by)),
    }
    if inclusion:
        said = f"the leaf of tick {tick} is in the tree through tick {document[end]}"
    else:
        artifacts["oldAnchored"] = bool(old_by)
        said = f"the head at tick {tick} is a prefix of the head at tick {document[end]}"
    lines = [f"the {kind} proof holds: {said}, head {head}"]
    lines.append(
        "head: "
        + (
            f"matched against {_and(head_by)}"
            if head_by
            else "the document's own; nothing trusted was given"
        )
    )
    if not inclusion:
        lines.append(
            "old head: "
            + (
                f"matched against {_and(old_by)}"
                if old_by
                else "the document's own; nothing trusted was given"
            )
        )
    lines.append(
        f"tick {document[end]}: "
        + (
            f"confirmed by {_and(ticks_by)}"
            if ticks_by
            else "the document's claim; a path does not fix it, and only the clone or a signed head does"
        )
    )
    return artifacts, "\n".join(lines), 0, ""


def _and(labels: Sequence[str]) -> str:
    return " and ".join(labels)


def _cmd_clone_head(args: argparse.Namespace) -> int:
    def work() -> Tuple[Dict[str, Any], str, int, str]:
        from flux_engine.clone import prove

        if args.check is None and args.trust_key is not None:
            raise _prove_usage("--trust-key checks a signed head; it goes with --check")
        if args.check is not None:
            if args.signing_key is not None:
                raise _prove_usage("--check reads a signed head, and --signing-key makes one")
            if args.trust_key is None:
                raise _prove_usage(
                    "--check needs --trust-key, the public key the note must verify with"
                )
        elif args.clone is None:
            raise _prove_usage("printing a head needs the clone directory")
        elif args.origin is not None and args.signing_key is None:
            raise _prove_usage(
                "--origin names the key a head is signed under; it goes with --signing-key"
            )

        if args.check is not None:
            try:
                held: Optional[List[bytes]] = None
                clone_id: Optional[str] = None
                if args.clone is not None:
                    held, clone_id = _open_leaves(args.clone)
                name = args.origin
                if name is None and clone_id is not None:
                    name = prove.origin_of(clone_id)
                note = _read_proof_file(args.check)
                checkpoint = prove.verify_signed_head(note, args.trust_key, name=name)
                if held is not None and _clone_head_at(held, checkpoint.tick) != checkpoint.head:
                    raise prove.ProofError(
                        f"the clone's head at tick {checkpoint.tick} is not the head the note signed"
                    )
            except prove.ProofError as error:
                return (
                    {"ok": False, "reason": str(error)},
                    "",
                    1,
                    f"the signed head does not hold: {error}",
                )
            artifacts: Dict[str, Any] = {
                "ok": True,
                "origin": checkpoint.origin,
                "tick": checkpoint.tick,
                "size": checkpoint.size,
                "head": checkpoint.head,
                "matchesClone": held is not None,
            }
            text = (
                f"signed head: {checkpoint.origin}, through tick {checkpoint.tick} "
                f"({checkpoint.size} leaves), head {checkpoint.head}"
            )
            text += (
                f"\nthe clone has this head at that tick, and the origin is {checkpoint.origin}"
                if held is not None
                else "\nnot compared with a clone: give the clone directory to check the origin and the head"
            )
            return artifacts, text, 0, ""

        leaves, clone_id = _open_leaves(args.clone)
        from flux_engine.clone import leaf as leaf_mod

        head = leaf_mod.head(leaves)
        facts: Dict[str, Any] = {
            "cloneId": clone_id,
            "tick": len(leaves) - 1,
            "size": len(leaves),
            "head": head,
        }
        if args.signing_key is None:
            facts["origin"] = prove.origin_of(clone_id)
            return (
                facts,
                f"head {head} through tick {facts['tick']} ({facts['size']} leaves)",
                0,
                "",
            )
        try:
            signed = prove.signed_head(leaves, clone_id, args.signing_key, origin=args.origin)
        except prove.ProofUsageError as error:
            raise _prove_usage(str(error)) from error
        facts.update(
            origin=signed.origin,
            note=signed.note.decode("utf-8"),
            verifierKey=signed.verifier_key,
            publicKey=signed.public_key.hex(),
        )
        return facts, signed.note.decode("utf-8").removesuffix("\n"), 0, ""

    return _guarded(args, "clone-head", work, args.clone)
