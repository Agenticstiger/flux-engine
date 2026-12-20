# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim boundary``: the owner's side of the fidelity check (``commit``)."""

from __future__ import annotations

import argparse
from typing import Dict, Tuple

from flux_engine.cli._args import (
    _BUNDLE_HELP,
    _SIMULATION_ID_HELP,
    _SLICE_FORMAT_HELP,
    _add_json_flag,
    _add_state_dir,
    _kv_pair_type,
    _kv_pairs,
)
from flux_engine.cli._output import _finish
from flux_engine.cli._parser import Example

EXAMPLES: Dict[str, Tuple[Example, ...]] = {
    "boundary": (
        Example(
            "fluxsim boundary commit ./bundle \\\n"
            "    --committed-slice payment_recovery_moment=file:///data/slice.ndjson \\\n"
            "    -o ./payment_recovery_moment.boundary-state.json",
            "fix the owner's records for one table and write the document that may leave",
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
        help="the owner's side of the fidelity check: commit",
        description=(
            "Run where the real records are. What leaves is a document of aggregates, never a "
            "record: `commit` writes it for one table."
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
    commit_p.add_argument(
        "--max-slice-bytes",
        type=int,
        default=None,
        metavar="N",
        help=(
            "read at most N bytes of the slice and refuse a larger file (default: 67108864). "
            "The file is held whole and parsed, which takes about ten times its size in memory "
            "for typical records and up to about fifty for lines of many small containers"
        ),
    )
    _add_state_dir(commit_p)
    _add_json_flag(commit_p)

    commit_p.set_defaults(stage_name="boundary-commit")


def check_boundary_commit_options(
    args: argparse.Namespace, parser: argparse.ArgumentParser
) -> None:
    """One slice, because one document is one table: a second is a usage error, not a dropped one."""
    if len(args.committed_slice) != 1:
        parser.error(
            "--committed-slice is given once: a document holds one table, "
            "so write one document for each table"
        )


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
        max_slice_bytes=(
            args.max_slice_bytes if args.max_slice_bytes is not None else DEFAULT_MAX_SLICE_BYTES
        ),
    )
    return _finish(args, result)
