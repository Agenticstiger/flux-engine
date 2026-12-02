# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim sample``: rows with the shape of a FLUID contract's ports, from the contract alone."""

from __future__ import annotations

import argparse
import sys
from typing import Dict, Tuple

from flux_engine.cli._args import _add_json_flag
from flux_engine.cli._output import _finish
from flux_engine.cli._parser import Example

EXAMPLES: Dict[str, Tuple[Example, ...]] = {
    "sample": (
        Example(
            "fluxsim sample contract.fluid.yaml", "100 rows of every port, one JSON row per line"
        ),
        Example(
            "fluxsim sample contract.fluid.yaml --port orders --rows 1000 --seed demo --json",
            "1,000 rows of one port, as the versioned result document",
        ),
        Example(
            "fluxsim sample contract.fluid.yaml --view protected --principal group:analysts",
            "the rows as the contract's policy lets one reader see them",
        ),
        Example(
            "fluxsim sample contract.fluid.yaml --as-of 2026-01-31",
            "dates and timestamps counted back from a fixed day, so the bytes reproduce",
        ),
    ),
}


def configure(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add ``fluxsim sample`` to *sub*, the commands of the ``fluxsim`` parser."""
    sample_p = sub.add_parser(
        "sample",
        help="sample a FLUID contract's ports from its text alone",
        description=(
            "Make rows with the exact shape of a FLUID contract's ports (columns, types, "
            "nesting, input streams and declared constraints) from the contract text and a "
            "seed. The rows show shape only: they are not realistic data and not a privacy "
            "tool. Reads the one contract file; writes nothing."
        ),
    )
    sample_p.add_argument(
        "contract", help="the FLUID contract, YAML or JSON (`-` reads it from standard input)"
    )
    sample_p.add_argument(
        "--port",
        default=None,
        metavar="ID",
        help="sample one port: an exposeId, or `<build id>/stream` for an input stream",
    )
    sample_p.add_argument(
        "--rows",
        type=int,
        default=100,
        metavar="N",
        # The bound is written out, not read from flux_engine.sample.bounds, so building the
        # parser imports nothing of the sample package; tests/sample holds the two equal.
        help="rows per port, 1 to 10000 (default 100)",
    )
    sample_p.add_argument(
        "--seed", default="0", help="the seed, 1 to 64 printable ASCII characters (default 0)"
    )
    sample_p.add_argument(
        "--as-of",
        default=None,
        metavar="DATE",
        dest="as_of",
        help="the ISO date dates and timestamps count back from (default: today, UTC; recorded)",
    )
    sample_p.add_argument(
        "--no-input-streams",
        action="store_false",
        dest="input_streams",
        help="leave out the input streams the builds read",
    )
    sample_p.add_argument(
        "--view",
        default="as-produced",
        metavar="VIEW",
        help=(
            "as-produced (default), or protected: the rows as the ports' policy and the "
            "columns' sensitivity let a reader see them, refused when a policy cannot be applied; "
            "the text output names the view and the columns it withheld"
        ),
    )
    sample_p.add_argument(
        "--principal",
        default=None,
        metavar="TEXT",
        help="the reader of the protected view, as the contract's policy names it (with --view protected only)",
    )
    sample_p.add_argument(
        "--deadline",
        type=float,
        default=None,
        metavar="SECONDS",
        help="stop with FLX-3417 once this many seconds have passed (checked between chunks)",
    )
    _add_json_flag(sample_p)
    sample_p.set_defaults(stage_name="sample")


def _read_contract(path: str) -> bytes:
    from flux_engine.core.errors import FluxError
    from flux_engine.sample.bounds import BOUNDS
    from flux_engine.sample.errors import FLX_3410, FLX_3414
    from flux_engine.sample.model import safe_text

    shown = safe_text(path)
    limit = BOUNDS.max_text_bytes
    if path == "-":
        if sys.stdin is None:
            raise FluxError(FLX_3410, "standard input is closed")
        data: bytes = sys.stdin.buffer.read(limit + 1)
    else:
        import os

        from flux_engine.safeio import read_bytes_nofollow

        try:
            size = os.lstat(path).st_size
            if size > limit:
                raise FluxError(
                    FLX_3414, f"{shown}: {size} bytes, above the {limit} bytes a sample reads"
                )
            data = read_bytes_nofollow(path, limit=limit + 1)
        except FluxError as error:
            # A path may hold a control character; the message writes it escaped.
            if safe_text(error.detail) == error.detail:
                raise
            raise FluxError(error.code, safe_text(error.detail)) from None
        except OSError as error:
            raise FluxError(FLX_3410, f"{shown}: cannot be read ({type(error).__name__})") from None
    if len(data) > limit:
        raise FluxError(FLX_3414, f"{shown}: above the {limit} bytes a sample reads")
    return data


def _cmd_sample(args: argparse.Namespace) -> int:
    from flux_engine.stages.sample import sample

    result = sample(
        _read_contract(args.contract),
        port=args.port,
        rows=args.rows,
        seed=args.seed,
        as_of=args.as_of,
        input_streams=args.input_streams,
        view=args.view,
        principal=args.principal,
        deadline=args.deadline,
    )
    return _finish(args, result)
