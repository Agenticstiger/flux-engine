# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim boundary``: the owner's side of the fidelity check (``commit``, ``count``)."""

from __future__ import annotations

import argparse
import re
from typing import Any, Dict, Optional, Tuple

from flux_engine.cli._args import (
    _BUNDLE_HELP,
    _SIMULATION_ID_HELP,
    _SLICE_FORMAT_HELP,
    _add_json_flag,
    _add_max_slice_bytes,
    _add_state_dir,
    _kv_pair_type,
    _kv_pairs,
    _read_signing_key,
    _signing_key_type,
    _slice_bound_type,
)
from flux_engine.cli._output import _finish
from flux_engine.cli._parser import Example

#: The floor of ``count``, spelled here so building the parser imports nothing of the boundary.
#: A test holds them equal to ``flux_engine.concordance.boundary.counts_document``.
DEFAULT_MIN_COUNT = 5
MAX_MIN_COUNT = 1_000
#: The most bytes of an event log ``count`` reads, spelled here for the same reason. A test holds it
#: equal to ``flux_engine.concordance.boundary.ocel.OcelLimits``.
DEFAULT_MAX_LOG_BYTES = 16_777_216

EXAMPLES: Dict[str, Tuple[Example, ...]] = {
    "boundary": (
        Example(
            "fluxsim boundary commit ./bundle \\\n"
            "    --committed-slice payment_recovery_moment=file:///data/slice.ndjson \\\n"
            "    -o ./payment_recovery_moment.boundary-state.json",
            "fix the owner's records for one table and write the document that may leave",
        ),
        Example(
            "fluxsim boundary count \\\n"
            "    --event-log file:///data/loans.ocel.json \\\n"
            "    --declare ./loans.declaration.json \\\n"
            "    -o ./loans.boundary-counts.json",
            "count the declared steps of an event log and write the document that may leave",
        ),
    ),
    "boundary count": (
        Example(
            "fluxsim boundary count \\\n"
            "    --event-log file:///data/loans.ocel.json \\\n"
            "    --declare ./loans.declaration.json \\\n"
            "    -o ./loans.boundary-counts.json",
            "count the declared steps of an event log and write the document that may leave",
        ),
    ),
    "boundary commit": (
        Example(
            "fluxsim boundary commit ./bundle \\\n"
            "    --committed-slice payment_recovery_moment=file:///data/slice.ndjson \\\n"
            "    -o ./payment_recovery_moment.boundary-state.json",
            "fix the owner's records for one table and write the document that may leave",
        ),
    ),
}


def configure(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add ``fluxsim boundary`` to *sub*, the commands of the ``fluxsim`` parser."""
    boundary_p = sub.add_parser(
        "boundary",
        help="the owner's side of the fidelity check: commit, count",
        description=(
            "Run where the real records are. What leaves is a document of aggregates, never a "
            "record: `commit` writes it for one table, and `count` writes the directly-follows "
            "counts of an event log."
        ),
    )
    boundary_sub = boundary_p.add_subparsers(
        dest="boundary_command", title="commands", metavar="<command>"
    )
    commit_p = boundary_sub.add_parser(
        "commit",
        help="write what leaves the owner's side of the fidelity check",
        description=(
            "Run on the owner's side, where the real records are. Fix one table's records as a "
            "committed state and write what may leave the boundary as one JSON document that "
            "names its format (SEAM-FIDELITY-SPEC section 4): the derived statistic, the "
            "commitment to the statistic, the state ordinal, the record count and "
            "the commitment time. It holds no record and no blinding value, and the blinding value "
            "stays in the state directory. The state is the one verify and ship form over the same "
            "slice and state directory, so one record set has one ordinal and one commitment; "
            "writing the document asks no question of the check budget. It reads the bundle for "
            "the table's declarations and never a run. The document is written to a new name: a "
            "name that exists, a link and a directory are refused. The slice is opened as a "
            "regular file only (a link, a pipe, a device and a directory are refused) and "
            "read up to --max-slice-bytes."
        ),
    )
    commit_p.add_argument("bundle", help=_BUNDLE_HELP)
    commit_p.add_argument(
        "--committed-slice",
        required=True,
        action="append",
        type=_kv_pair_type,
        metavar="EXPOSE_ID=file://PATH",
        help=(
            "the owner's records for one table, as EXPOSE_ID=file://PATH, once; the table's "
            "bundle declares a fidelity block; " + _SLICE_FORMAT_HELP
        ),
    )
    commit_p.add_argument(
        "-o",
        "--out",
        required=True,
        metavar="FILE",
        help="where to write the document; a name that exists is refused, and its directory is not made",
    )
    commit_p.add_argument("--simulation-id", default=None, help=_SIMULATION_ID_HELP)
    commit_p.add_argument(
        "--committed-at",
        default=None,
        metavar="RFC3339",
        help=(
            "when the owner fixed these records, as an RFC 3339 instant; it dates the state the "
            "first time this record set is committed in the state directory. A record set the "
            "directory already holds keeps the time it was given, and a different time declared "
            "for it is refused; without the option the time the directory holds is used, or the "
            "instant of the first commit"
        ),
    )
    _add_max_slice_bytes(commit_p)
    commit_p.add_argument(
        "--signing-key",
        default=None,
        type=_signing_key_type,
        metavar="FILE",
        help=(
            "file holding the owner's 32-byte ed25519 seed (raw or hex); the document then carries "
            "the owner's signature over every other member, which a consumer checks with "
            "--trust-owner-key and the public half of this key. Without it the document is unsigned"
        ),
    )
    _add_state_dir(commit_p)
    _add_json_flag(commit_p)

    commit_p.set_defaults(stage_name="boundary-commit")

    count_p = boundary_sub.add_parser(
        "count",
        help="write the directly-follows counts of an event log that may leave the owner's side",
        description=(
            "Run on the owner's side, where the event log is. Read an OCEL 2.0 JSON log and "
            "write, as one JSON document that names its format (SEAM-FIDELITY-SPEC section 4), "
            "how often one activity directly follows another on the same object, for the edges "
            "a declaration file names and only those. It holds no id, no time, no attribute, no "
            "size of the log and no path. It makes no state directory and keeps nothing. An edge "
            "that from 1 to --min-count minus 1 objects took is refused and nothing is written, "
            "so a step that few objects took does not leave, however often they repeat it. The "
            "document records the minimum it was written under and the digest of the "
            "declaration. It is written to a new name: a name that exists, a link and a "
            "directory are refused."
        ),
    )
    count_p.add_argument(
        "--event-log",
        required=True,
        action=_GivenOnce,
        metavar="file://PATH",
        help="the owner's event log, an OCEL 2.0 JSON file, as a file:// URL; a regular file only",
    )
    count_p.add_argument(
        "--declare",
        required=True,
        action=_GivenOnce,
        metavar="FILE",
        help=(
            "the declaration: a JSON file naming each object type and the (from, to) activity "
            "pairs to count (docs/reference/boundary-counts.md); a regular file only"
        ),
    )
    count_p.add_argument(
        "-o",
        "--out",
        required=True,
        action=_GivenOnce,
        metavar="FILE",
        help="where to write the document; a name that exists is refused, and its directory is not made",
    )
    count_p.add_argument(
        "--min-count",
        type=_floor_value,
        action=_GivenOnce,
        default=None,
        metavar="N",
        help=(
            f"refuse the document when a declared edge was taken by 1 to N - 1 objects "
            f"(default: {DEFAULT_MIN_COUNT}; from 1 to {MAX_MIN_COUNT}); an edge no object took "
            "passes. The document records N"
        ),
    )
    count_p.add_argument(
        "--max-log-bytes",
        type=_slice_bound_type,  # a whole number of at least 1, shared with --max-slice-bytes
        action=_GivenOnce,
        default=None,
        metavar="N",
        help=(
            "read at most N bytes of the event log and refuse a larger file "
            f"(default: {DEFAULT_MAX_LOG_BYTES}). The file is held whole and parsed, which takes "
            "up to about fifty times its size in memory. The other bounds on a log stay as they are"
        ),
    )
    _add_json_flag(count_p)

    count_p.set_defaults(stage_name="boundary-count")


def check_boundary_commit_options(
    args: argparse.Namespace, parser: argparse.ArgumentParser
) -> None:
    """One slice, because one document is one table: a second is a usage error, not a dropped one."""
    if len(args.committed_slice) != 1:
        parser.error(
            "--committed-slice is given once: a document holds one table, "
            "so write one document for each table"
        )


class _GivenOnce(argparse.Action):
    """An option that a second occurrence refuses, so no value is dropped without a word."""

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,
        option_string: Optional[str] = None,
    ) -> None:
        if getattr(namespace, self.dest, None) is not None:
            parser.error(f"{option_string} is given once")
        setattr(namespace, self.dest, values)


def _floor_value(text: str) -> int:
    """The floor as ASCII digits only: ``' 5'``, ``'+5'``, ``'5_0'`` and other digits are refused."""
    if re.fullmatch(r"[0-9]{1,4}", text) is None:
        raise argparse.ArgumentTypeError(f"a whole number from 1 to {MAX_MIN_COUNT}")
    return int(text)


def check_boundary_count_options(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    """The floor is a whole number from 1 to 1,000, given once; 5 when not given."""
    if args.min_count is None:
        args.min_count = DEFAULT_MIN_COUNT
    if not 1 <= args.min_count <= MAX_MIN_COUNT:
        parser.error(f"--min-count is a whole number from 1 to {MAX_MIN_COUNT}")


def _cmd_boundary_count(args: argparse.Namespace) -> int:
    from flux_engine.stages.boundary_count import boundary_count

    result = boundary_count(
        event_log_uri=args.event_log,
        declaration=args.declare,
        out=args.out,
        min_count=args.min_count,
        max_log_bytes=(
            args.max_log_bytes if args.max_log_bytes is not None else DEFAULT_MAX_LOG_BYTES
        ),
    )
    return _finish(args, result)


def _cmd_boundary_commit(args: argparse.Namespace) -> int:
    from flux_engine.concordance.boundary.state_document import DEFAULT_MAX_SLICE_BYTES
    from flux_engine.stages.boundary_state import boundary_state

    ((expose_id, slice_uri),) = _kv_pairs(args.committed_slice).items()
    result = boundary_state(
        args.bundle,
        expose_id=expose_id,
        slice_uri=slice_uri,
        out=args.out,
        state_dir=args.state_dir,
        simulation_id=args.simulation_id,
        committed_at=args.committed_at,
        signing_key=_read_signing_key(args),
        max_slice_bytes=(
            args.max_slice_bytes if args.max_slice_bytes is not None else DEFAULT_MAX_SLICE_BYTES
        ),
    )
    return _finish(args, result)
