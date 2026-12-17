# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim mcp``: serve the living clones under one project over MCP (ADR 0045 section 6)."""

from __future__ import annotations

import argparse
import importlib.util
import sys
from typing import Dict, Tuple

from flux_engine.cli._output import _print_result
from flux_engine.cli._parser import Example

EXAMPLES: Dict[str, Tuple[Example, ...]] = {
    "mcp": (
        Example(
            "fluxsim mcp --root .",
            "serve read-only tools for the clones under this directory, over standard input and output",
        ),
        Example(
            "fluxsim mcp --root ./library --allow-writes",
            "add the tools that start, steer, fork, export and collect clones, each in two steps",
        ),
    ),
}


def configure(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add ``fluxsim mcp`` to *sub*, the commands of the ``fluxsim`` parser."""
    mcp_p = sub.add_parser(
        "mcp",
        help="serve the living clones under a project to an MCP client",
        description=(
            "Serve MCP tools over standard input and output for the clones under one project "
            "root. By default the tools only read: they list the clones, read a clone's status, "
            "peek at its last committed rows and try the built-in demo world. With --allow-writes "
            "the tools that start a detached clone, pause, resume, speed up, stop, fork and export "
            "one, and collect the forks whose expiry has passed, are added; each takes two steps, a prepare tool that changes nothing and returns the "
            "plan and a single-use token, and a complete tool that takes the token. Every path a "
            "client gives is resolved inside the root and refused if it leaves it or crosses a "
            "link. The root is the project directory: one wider than a project (the top of the file "
            "system, the home directory or a directory above it, a dot directory in it) is refused. "
            "The server opens no network connection. Needs the [mcp] extra: "
            "pip install 'flux-sim-engine[mcp]'. Writes are not offered on Windows."
        ),
    )
    mcp_p.add_argument(
        "--root",
        default=".",
        metavar="DIR",
        help="the project root every path is resolved in (default: the working directory)",
    )
    mcp_p.add_argument(
        "--allow-writes",
        action="store_true",
        help=(
            "also offer the tools that start, pause, resume, speed up, stop, fork and export a "
            "clone, and collect expired forks"
        ),
    )
    mcp_p.set_defaults(stage_name="mcp")


def _usage(message: str) -> int:
    from flux_engine.api.stages import StageResult

    return _print_result(
        StageResult(stage="mcp", exit_code=2, stderr=f"mcp: {message}"), as_json=False
    )


def _cmd_mcp(args: argparse.Namespace) -> int:
    from flux_engine.mcp._errors import ToolFailure
    from flux_engine.mcp.server import INSTALL_HINT, serve
    from flux_engine.mcp.tools import writes_possible

    if importlib.util.find_spec("mcp") is None:
        return _usage(f"the MCP server needs the [mcp] extra: {INSTALL_HINT}")
    if args.allow_writes and not writes_possible():
        print(
            "mcp: writes are not offered on this system (the control file is POSIX only); "
            "serving read-only",
            file=sys.stderr,
        )
    try:
        serve(args.root, allow_writes=bool(args.allow_writes))
    except ToolFailure as failure:
        return _usage(str(failure))
    except ImportError as error:
        return _usage(
            f"the MCP server needs the [mcp] extra at version 2.3 or later (>=2.3; {error}): "
            f"{INSTALL_HINT}"
        )
    return 0
