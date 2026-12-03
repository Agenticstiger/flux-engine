# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim models``: a planned command that lists the models the servers on this machine offer.

The command is a name only, and it is in no release: ``fluxsim --help`` does not list it. Its
work is planned for the ``flux-engine-agentic`` distribution, which is not published and which
:func:`flux_engine.api.agentic.load_agentic_distribution` imports when the command runs and
never on ``--help``, so a core install with no such distribution refuses it with the step that
installs it from a checkout and every other command is unaffected.
"""

from __future__ import annotations

import argparse
from typing import Dict, Tuple

from flux_engine.cli._output import _print_result
from flux_engine.cli._parser import Example

EXAMPLES: Dict[str, Tuple[Example, ...]] = {
    "models": (
        Example("fluxsim models", "ask each default port on this machine which models it offers"),
        Example(
            "fluxsim models --port 9931 --port 8080",
            "ask these ports instead of the default list",
        ),
        Example(
            "fluxsim models --endpoint http://127.0.0.1:9931",
            "ask one endpoint: a literal loopback address and a port",
        ),
    ),
}


def configure(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add ``fluxsim models`` to *sub*, the commands of the ``fluxsim`` parser."""
    # No help line: the parent's help lists only what a release carries, and this command and
    # the model-assisted mode it belongs to are planned. Without ``help`` argparse adds no row
    # for it on any supported Python, while ``fluxsim models --help`` still prints the page.
    models_p = sub.add_parser(
        "models",
        description=(
            "Planned, and in no release: list the models that servers on this machine report. "
            "The model-assisted mode this command belongs to is planned and ships in no release. "
            "The command needs the flux-engine-agentic distribution, which is not published; "
            "from a checkout of the repository it is installed with "
            "pip install ./packages/flux-engine-agentic. It only looks: it sends one "
            "GET /v1/models to each port of the probe list on 127.0.0.1, with no key and no body, "
            "and nothing else. Only a loopback address is ever contacted, nothing is downloaded "
            "and nothing is reported anywhere. What a server says about a model is its own claim "
            "and is listed as unchecked. When no server answers it prints the steps that would "
            "start one and exits 0."
        ),
    )
    models_p.add_argument(
        "--port",
        action="append",
        default=None,
        metavar="PORT",
        help=(
            "probe this port on 127.0.0.1, repeatable; replaces the default list "
            "11434, 1234, 9931, 8080, 8000 and the environment variable "
            "FLUX_MODEL_PROBE_PORTS, a comma-separated list of port numbers"
        ),
    )
    models_p.add_argument(
        "--endpoint",
        default=None,
        metavar="URL",
        help=(
            "probe this one endpoint instead of the port list: http://127.0.0.1:PORT or "
            "http://[::1]:PORT, never a host name; it cannot be combined with --port or "
            "FLUX_MODEL_PROBE_PORTS"
        ),
    )
    models_p.set_defaults(stage_name="models")


def _cmd_models(args: argparse.Namespace) -> int:
    import importlib

    from flux_engine.api.agentic import load_agentic_distribution
    from flux_engine.api.stages import StageResult

    # Refused with FLX-4105 unless the distribution is installed where this environment keeps
    # its packages, and under --json that refusal is the envelope like any other. Only then is
    # anything of it imported, and the submodule through the package that was just checked.
    agentic = load_agentic_distribution()
    if getattr(args, "json", False):
        # A caller that asks for the envelope gets one, and the reason, rather than text.
        return _print_result(
            StageResult(
                stage="models",
                exit_code=2,
                stderr="models prints text only; --json is not offered for it",
            ),
            as_json=True,
        )
    cli = importlib.import_module(f"{agentic.__name__}.cli")
    return int(cli.run_models(args))
