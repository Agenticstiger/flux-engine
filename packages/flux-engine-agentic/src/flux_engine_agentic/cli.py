# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim models``: what the servers on this machine report, and what it takes to have one.

The core command (:mod:`flux_engine.cli.commands.models`) loads this module after it has
checked where the distribution comes from, and calls :func:`run_models` with the parsed
arguments. Nothing here starts a server, downloads a file or writes one.

The output has two sections, which are never joined. The first is what each server reported,
labelled as its own claim and unchecked. The second is the models a model lock pins; the probe
does not read a lock, so it says that, and that a model is used only through a lock
(``fluxsim models check`` reads one, in :mod:`flux_engine_agentic.lock_cli`):
a model id a server reports proves nothing about the weights it runs, so no server's model is
ever printed as locked.

When no server answers, it prints the steps that would start one and exits 0: having no model
is a normal state. A refused endpoint or port list exits 2 with its ``FLX`` code.
"""

from __future__ import annotations

import os
import sys
from typing import Any, List, Mapping, Optional

from flux_engine.core.errors import FluxError
from flux_engine.seam.coverage import printable
from flux_engine_agentic.endpoint import parse_endpoint
from flux_engine_agentic.kit import run_offline_kit_build, run_offline_kit_verify
from flux_engine_agentic.lock_cli import (
    run_models_bom,
    run_models_check,
    run_models_claim,
    run_models_lock,
)
from flux_engine_agentic.probe import (
    DEFAULT_TIMEOUT,
    PORTS_ENVIRONMENT_VARIABLE,
    ModelReport,
    ServerReport,
    ports_from,
    probe,
    probe_endpoint,
)

__all__ = [
    "INSTALL_STEPS",
    "run_models",
    "run_offline_kit",
    "run_models_bom",
    "run_models_check",
    "run_models_claim",
    "run_models_lock",
]

#: The steps for the documented default model, printed when no server answers and never run.
INSTALL_STEPS = (
    "To have a model server here, run these steps yourself; fluxsim never runs them and "
    "never downloads a model.",
    "",
    "  The documented default is OLMo 2 1B Instruct (allenai/OLMo-2-0425-1B-Instruct, "
    "Apache-2.0,",
    "  every training dataset published), from its publisher's GGUF repository.",
    "",
    "  With llama.cpp:",
    "    1. download the GGUF file from the publisher's repository, at a revision you note",
    "    2. llama-server --offline --host 127.0.0.1 --port <port> -m <file>",
    "",
    "  With Ollama, which lists no 1B tag of this model:",
    "    1. write a Modelfile whose FROM line names the GGUF file",
    "    2. ollama create <name> -f Modelfile",
    "",
    "  Then lock the file: fluxsim models lock <file> ... (planned, and in no release)",
)

_SERVERS_HEADING = "Servers on this machine (what each reported; unchecked)"
_LOCKED_HEADING = "Models in a model lock (checked against the files)"
_LOCKED_NOTE = (
    "  none shown here: a model is used only through a model lock; `fluxsim models check` "
    "reads one and checks its files."
)


def _model_line(model: ModelReport) -> str:
    parts = [f"    {printable(model.id)}"]
    if model.size is not None:
        parts.append(f"size {model.size} bytes")
    if model.parameters is not None:
        parts.append(f"parameters {model.parameters}")
    return "  ".join(parts)


def _server_lines(reports: List[ServerReport]) -> List[str]:
    """The first section: each endpoint that answered or was reached, then the ports with nothing."""
    lines = [_SERVERS_HEADING]
    silent: List[str] = []
    for report in reports:
        where = report.endpoint.authority
        if report.answered:
            count = len(report.models)
            noun = "model" if count == 1 else "models"
            lines.append(
                f"  {where}  answered with {count} {noun}; every value is the server's claim"
            )
            lines.extend(_model_line(model) for model in report.models)
        elif report.listening:
            lines.append(
                f"  {where}  something is listening but gave no model list: {report.reason}"
            )
        else:
            silent.append(where)
    if silent:
        lines.append(f"  no server on {', '.join(silent)}")
    return lines


def run_offline_kit(args: Any) -> int:
    """Run ``fluxsim offline-kit build`` or ``verify`` for the parsed arguments; return the status."""
    if getattr(args, "offline_kit_command", None) == "build":
        return run_offline_kit_build(args)
    return run_offline_kit_verify(args)


def run_models(
    args: Any,
    *,
    environment: Optional[Mapping[str, str]] = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> int:
    """Run ``fluxsim models`` for the parsed arguments; return the exit status.

    *args* has ``port`` (the values of ``--port``, or ``None``) and ``endpoint`` (the text of
    ``--endpoint``, or ``None``). With an endpoint, only it is probed; naming it and a port
    list as well, by ``--port`` or ``FLUX_MODEL_PROBE_PORTS``, is a usage error (exit 2) that
    names both, since which one was meant is not for the command to guess. *environment* is
    the process environment unless given. ``models lock``, ``models claim``, ``models check`` and ``models bom``
    (``args`` has a ``models_command``) are the commands over a model lock and send nothing to
    any port.
    """
    command = getattr(args, "models_command", None)
    if command == "lock":
        return run_models_lock(args)
    if command == "check":
        return run_models_check(args)
    if command == "claim":
        return run_models_claim(args)
    if command == "bom":
        return run_models_bom(args)
    env = os.environ if environment is None else environment
    if args.endpoint is not None and (args.port or env.get(PORTS_ENVIRONMENT_VARIABLE)):
        given = "--port" if args.port else PORTS_ENVIRONMENT_VARIABLE
        print(
            f"models: --endpoint probes one endpoint and cannot be combined with {given}, "
            "which sets the port list; give one of them",
            file=sys.stderr,
        )
        return 2
    try:
        if args.endpoint is not None:
            reports = [probe_endpoint(parse_endpoint(args.endpoint), timeout=timeout)]
        else:
            reports = probe(ports_from(args.port, env), timeout=timeout)
    except FluxError as refused:
        print(str(refused), file=sys.stderr)
        return 2
    lines = _server_lines(reports)
    lines.append("")
    lines.extend((_LOCKED_HEADING, _LOCKED_NOTE))
    if not any(report.answered for report in reports):
        lines.extend(("", "No model server answered. Having no model is a normal state.", ""))
        lines.extend(INSTALL_STEPS)
    print("\n".join(lines))
    return 0
