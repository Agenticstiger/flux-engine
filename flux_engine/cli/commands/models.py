# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim models``: a planned command that lists the models the servers on this machine offer.

``fluxsim models lock`` and ``fluxsim models check`` are planned with it: they write and read a
model lock, the file that pins the model files a person lets a model-assisted run use.

The command is a name only, and it is in no release: ``fluxsim --help`` does not list it. Its
work is planned for the ``flux-engine-agentic`` distribution, which is not published and which
:func:`flux_engine.api.agentic.load_agentic_distribution` imports when the command runs and
never on ``--help``, so a core install with no such distribution refuses it with the step that
installs it from a checkout and every other command is unaffected.
"""

from __future__ import annotations

import argparse
from typing import Dict, Tuple

from flux_engine.cli._args import _add_json_flag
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
    "models lock": (
        Example(
            "fluxsim models lock models/olmo-2-0425-1b-instruct-q4_k_m.gguf --name olmo-2-1b-instruct "
            "--source-uri https://huggingface.co/allenai/OLMo-2-0425-1B-Instruct-GGUF "
            "--revision 9d2c4e6f8a0b1c3d5e7f9a1b3c5d7e9f0a2b4c6d --provider 'Allen Institute for AI' "
            "--licence open --spdx Apache-2.0 --disclosure full --not-trained-on-records",
            "hash one GGUF file below this directory and add it to ./flux-model-lock.json",
        ),
    ),
    "models check": (
        Example("fluxsim models check", "check ./flux-model-lock.json and the files it names"),
        Example(
            "fluxsim models check --lock kit/flux-model-lock.json "
            "--model local/olmo-2-1b-instruct@sha256:<digest>",
            "check a lock, and that it holds the model a clone names",
        ),
    ),
}

_PLANNED = (
    "Planned, and in no release, like the model-assisted mode it belongs to. The command needs "
    "the flux-engine-agentic distribution, which is not published; from a checkout of the "
    "repository it is installed with pip install ./packages/flux-engine-agentic. "
)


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
    models_sub = models_p.add_subparsers(
        dest="models_command", title="commands", metavar="<command>", required=False
    )

    lock_p = models_sub.add_parser(
        "lock",
        help="planned, and in no release: hash model files and add them to a model lock",
        description=(
            _PLANNED
            + "Hash model files and add them to a model lock, a JSON file that pins each file by "
            "its sha256 and size, with where it came from, its licence and what its publisher "
            "discloses about the training data. Every FILE must lie below the lock's directory "
            "and is opened without following a link. The command cannot know the source, the "
            "revision, the licence or the disclosure, so you give them, and "
            "--not-trained-on-records is your own declaration that the model was not trained or "
            "tuned on the records a profile was made from, which the engine cannot check. "
            "Nothing is fetched. It prints the entry's name and digest."
        ),
    )
    lock_p.add_argument(
        "files", nargs="+", metavar="FILE", help="a model file below the lock's directory"
    )
    lock_p.add_argument(
        "--lock",
        default=None,
        metavar="PATH",
        help="the lock to write, or to add to (default ./flux-model-lock.json)",
    )
    lock_p.add_argument("--name", required=True, help="the model's name in the lock")
    lock_p.add_argument(
        "--format",
        choices=("gguf", "safetensors"),
        default=None,
        help="how the weights are stored; one .gguf file infers gguf, anything else needs it",
    )
    lock_p.add_argument(
        "--source-uri", required=True, metavar="URI", help="where the files were published (https)"
    )
    revision = lock_p.add_mutually_exclusive_group(required=True)
    revision.add_argument(
        "--revision", default=None, metavar="REV", help="the commit or tag the files were taken at"
    )
    revision.add_argument(
        "--no-revision", action="store_true", help="the publisher gives no commit or tag"
    )
    lock_p.add_argument(
        "--provider", required=True, metavar="TEXT", help="who published the weights"
    )
    lock_p.add_argument(
        "--licence",
        required=True,
        choices=("open", "custom"),
        help="open: Apache-2.0, MIT, BSD-2-Clause, BSD-3-Clause or ISC, named by --spdx; "
        "custom: any other terms, named by --licence-uri, labelled so and never the default",
    )
    lock_p.add_argument("--spdx", default=None, metavar="ID", help="the licence's SPDX identifier")
    lock_p.add_argument(
        "--licence-uri", default=None, metavar="URI", help="where the licence text is published"
    )
    lock_p.add_argument(
        "--disclosure",
        required=True,
        choices=("full", "partial", "none"),
        help="what the publisher discloses about the training data: full when every dataset is "
        "published, partial when some are, none otherwise",
    )
    lock_p.add_argument(
        "--training-data-uri",
        default=None,
        metavar="URI",
        help="where the publisher describes the training data",
    )
    lock_p.add_argument(
        "--not-trained-on-records",
        action="store_true",
        help="your declaration that the model was not trained or tuned on the records a profile "
        "was made from; required, and not checked by the engine",
    )
    lock_p.add_argument(
        "--parameters",
        default=None,
        metavar="TEXT",
        help="the parameter count as stated, such as 1B",
    )
    lock_p.add_argument(
        "--quantization", default=None, metavar="TEXT", help="the quantization, such as Q4_K_M"
    )
    lock_p.add_argument(
        "--replace",
        action="store_true",
        help="replace a model of the same name already in the lock",
    )
    lock_p.set_defaults(stage_name="models-lock")

    check_p = models_sub.add_parser(
        "check",
        help="planned, and in no release: check a model lock and the files it names",
        description=(
            _PLANNED
            + "Read a model lock and check it: the lock's own rules, each model's digest, the "
            "size and sha256 of every file below the lock's directory (opened without following "
            "a link), and, with --model, that the lock holds local/NAME@DIGEST. Models are "
            "printed in the order the engine would choose among them, with their terms (custom "
            "terms are labelled and never the default), their training data disclosure and "
            "whether they name a signature, which is reported and not checked. Exit 0 when "
            "every check passes and 1 on a refusal. Nothing is fetched."
        ),
    )
    check_p.add_argument(
        "--lock",
        default=None,
        metavar="PATH",
        help="the lock to check (default ./flux-model-lock.json)",
    )
    check_p.add_argument(
        "--model",
        default=None,
        metavar="local/NAME@DIGEST",
        help="also check that the lock holds this model, by name and digest",
    )
    _add_json_flag(check_p)
    check_p.set_defaults(stage_name="models-check")


def _cmd_models(args: argparse.Namespace) -> int:
    import importlib

    from flux_engine.api.agentic import load_agentic_distribution
    from flux_engine.api.stages import StageResult

    # Refused with FLX-4105 unless the distribution is installed where this environment keeps
    # its packages, and under --json that refusal is the envelope like any other. Only then is
    # anything of it imported, and the submodule through the package that was just checked.
    agentic = load_agentic_distribution()
    if getattr(args, "json", False) and getattr(args, "models_command", None) != "check":
        # A caller that asks for the envelope gets one, and the reason, rather than text.
        return _print_result(
            StageResult(
                stage="models",
                exit_code=2,
                stderr="models prints text only; --json is offered for models check alone",
            ),
            as_json=True,
        )
    cli = importlib.import_module(f"{agentic.__name__}.cli")
    return int(cli.run_models(args))
