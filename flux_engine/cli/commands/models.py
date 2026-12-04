# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim models``: a planned command that lists the models the servers on this machine offer.

``fluxsim models lock``, ``fluxsim models claim``, ``fluxsim models check`` and
``fluxsim models bom`` are planned with it: they write and read a model lock, the file that
pins the model files a person lets a model-assisted run use, write and check the owner's signed
claim that the models were not trained on the records, and write the CycloneDX BOM of the
models.

The command is a name only, and it is in no release: ``fluxsim --help`` does not list it. Its
work is planned for the ``flux-engine-agentic`` distribution, which is not published and which
:func:`flux_engine.api.agentic.load_agentic_distribution` imports when the command runs and
never on ``--help``, so a core install with no such distribution refuses it with the step that
installs it from a checkout and every other command is unaffected.

``fluxsim offline-kit build`` and ``verify`` are planned and in no release too (a kit to install from
a medium, ``docs/spec/MODEL-LOCK-SPEC.md`` section 6); they live here so the cold path loads no
further module for them.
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
        Example(
            "fluxsim models check --verify-signatures --signature-key signer.pub.pem",
            "check each model's signature offline, with the public key that made it",
        ),
        Example(
            "fluxsim models check --claim training-claim.json --claim-key owner.pub",
            "check the owner's signed training claim against a trusted ed25519 public key",
        ),
    ),
    "models claim": (
        Example(
            "fluxsim models claim --model local/olmo-2-1b-instruct@sha256:<digest> "
            "--owner 'Example Garden Society' --records 'the garden lease register' "
            "--signing-key owner.key --key-id owner-2026 --out training-claim.json",
            "write the owner's signed claim that a locked model was not trained on the records",
        ),
    ),
    "models bom": (
        Example(
            "fluxsim models bom --lock kit/flux-model-lock.json "
            "--model local/olmo-2-1b-instruct@sha256:<digest> --out ml-bom.cdx.json",
            "write the CycloneDX ML-BOM of a locked model and the servers the lock names",
        ),
    ),
    "offline-kit": (
        Example(
            "fluxsim offline-kit build kit --requirements requirements.txt --python-version 3.12 "
            "--platform manylinux2014_x86_64 --lock flux-model-lock.json",
            "pack the wheels, and the model files a lock names, into a new directory",
        ),
        Example("fluxsim offline-kit verify kit", "check a kit with the installed engine"),
    ),
    "offline-kit build": (
        Example(
            "fluxsim offline-kit build kit --requirements requirements.txt --python-version 3.12 "
            "--platform manylinux2014_x86_64",
            "download the hashed wheels for one Python and platform into a new directory",
        ),
    ),
    "offline-kit verify": (
        Example(
            "fluxsim offline-kit verify kit", "check every file of a kit and the lock it holds"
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

    claim_p = models_sub.add_parser(
        "claim",
        help="planned, and in no release: sign the owner's claim that models were not trained on the records",
        description=(
            _PLANNED
            + "Check a model lock (the lock's own rules, each digest and each file) and that "
            "every --model resolves, then write the owner's training claim: an in-toto "
            "statement that the models it names were not trained or tuned on the records, in a "
            "DSSE envelope signed with your ed25519 key. It is your declaration. The engine "
            "cannot check it, and a signature shows who made the claim, not that it is true; it "
            "can be checked only against a published training data list. Nothing is fetched."
        ),
    )
    claim_p.add_argument(
        "--lock",
        default=None,
        metavar="PATH",
        help="the lock the models are in (default ./flux-model-lock.json)",
    )
    claim_p.add_argument(
        "--model",
        action="append",
        required=True,
        metavar="local/NAME@DIGEST",
        help="a model the claim covers, by name and digest; repeatable",
    )
    claim_p.add_argument(
        "--owner", required=True, metavar="TEXT", help="who makes the declaration (free text)"
    )
    claim_p.add_argument(
        "--records",
        required=True,
        metavar="TEXT",
        help="what records the declaration is about (free text)",
    )
    claim_p.add_argument(
        "--stated-at",
        default=None,
        metavar="RFC3339",
        help="when it was made, in UTC to the second, as 2026-12-03T09:00:00Z (default: now)",
    )
    claim_p.add_argument(
        "--signing-key",
        required=True,
        metavar="PATH",
        help="a file holding a 32-byte ed25519 seed, raw or as hex; it is read by the command, "
        "not by the parser",
    )
    claim_p.add_argument(
        "--key-id",
        required=True,
        metavar="ID",
        help="the label the claim gives your key; it is not covered by the signature",
    )
    claim_p.add_argument(
        "--out", required=True, metavar="PATH", help="where to write the signed claim"
    )
    claim_p.set_defaults(stage_name="models-claim")

    bom_p = models_sub.add_parser(
        "bom",
        help="planned, and in no release: write the CycloneDX ML-BOM of locked models",
        description=(
            _PLANNED
            + "Check a model lock (the lock's own rules, each digest and each file) and that "
            "every --model resolves, then write the CycloneDX 1.7 BOM of those models and of "
            "the servers the lock names, as RFC 8785 canonical JSON with no timestamp. It is "
            "built from the lock alone, so the same lock and models give the same bytes, in any "
            "order of --model. An existing file is refused unless --replace is given. Nothing "
            "is fetched."
        ),
    )
    bom_p.add_argument(
        "--lock",
        default=None,
        metavar="PATH",
        help="the lock the models are in (default ./flux-model-lock.json)",
    )
    bom_p.add_argument(
        "--model",
        action="append",
        required=True,
        metavar="local/NAME@DIGEST",
        help="a model the BOM covers, by name and digest; repeatable",
    )
    bom_p.add_argument("--out", required=True, metavar="PATH", help="where to write the BOM")
    bom_p.add_argument(
        "--replace", action="store_true", help="replace the file at --out when there is one"
    )
    bom_p.set_defaults(stage_name="models-bom")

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
            "whether they name a signature, which is reported and not checked unless "
            "--verify-signatures is given: then each signature is checked offline with the key "
            "or certificate you give, and never with Sigstore's keyless method, a transparency "
            "log or the network. That needs the model-signing library: pip install "
            "'./packages/flux-engine-agentic[model-signing]'. With --claim and --claim-key the "
            "owner's signed training claim is checked against the lock and printed beside the "
            "models it covers; it is the owner's declaration, and a signature shows who made "
            "it, not that it is true. Exit 0 when every check passes and 1 on a refusal. "
            "Nothing is fetched."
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
    check_p.add_argument(
        "--verify-signatures",
        action="store_true",
        help="check each model's signature offline; give --signature-key or --signature-certificate",
    )
    method = check_p.add_mutually_exclusive_group()
    method.add_argument(
        "--signature-key",
        default=None,
        metavar="PEM",
        help="the PEM public key that signed the models the lock says are signed with a key",
    )
    method.add_argument(
        "--signature-certificate",
        default=None,
        metavar="PEM",
        help="the PEM signing certificate of the models the lock says are signed with a certificate",
    )
    check_p.add_argument(
        "--certificate-chain",
        action="append",
        default=None,
        metavar="PEM",
        help="a PEM file of roots to trust for --signature-certificate, repeatable; with none the "
        "certificate must be self-signed",
    )
    check_p.add_argument(
        "--claim",
        default=None,
        metavar="PATH",
        help="also check the owner's signed training claim at PATH against the lock",
    )
    check_p.add_argument(
        "--claim-key",
        action="append",
        default=None,
        metavar="PATH",
        help="a file holding a trusted ed25519 public key, 32 raw bytes or hex, repeatable; the "
        "claim's signature must verify under one of them",
    )
    _add_json_flag(check_p)
    check_p.set_defaults(stage_name="models-check")
    _configure_offline_kit(sub)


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


_KIT_PLANNED = (
    "Planned, and in no release, like the model-assisted mode it belongs to. The command needs "
    "the flux-engine-agentic distribution, which is not published; from a checkout of the "
    "repository it is installed with pip install ./packages/flux-engine-agentic. "
)


def _configure_offline_kit(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add ``fluxsim offline-kit`` to *sub*; no help line, as for ``models``."""
    # No help line, as for ``models``: the parent's help lists only what a release carries.
    kit_p = sub.add_parser(
        "offline-kit",
        description=(
            "Planned, and in no release: build and check an offline kit, one directory that "
            "carries the engine, flux-engine-agentic and their dependencies as hashed wheels, "
            "and the model and server files a model lock names, to a machine with no network. "
            "The command needs the flux-engine-agentic distribution, which is not published; "
            "from a checkout of the repository it is installed with "
            "pip install ./packages/flux-engine-agentic. It downloads no model and no server."
        ),
    )
    kit_p.set_defaults(stage_name="offline-kit")
    kit_sub = kit_p.add_subparsers(
        dest="offline_kit_command", title="commands", metavar="<command>", required=True
    )

    build_p = kit_sub.add_parser(
        "build",
        help="planned, and in no release: build an offline kit",
        description=(
            _KIT_PLANNED
            + "Build an offline kit in OUT, a directory that must not exist. The wheelhouse is "
            "made with one pip download, for the Python version and platform you name, from a "
            "requirements file whose every line is pinned with == and carries --hash=sha256: "
            "(the engine (flux-sim-engine) and flux-engine-agentic must both be in it); a line "
            "without a pin or a hash, an option, a marker or an extra is refused, and the "
            "hashes are never taken from what was downloaded. pip runs as the interpreter that "
            "runs this command, isolated, and reads its own configuration: a PIP_ variable that "
            "can name another index is listed in the output by name, and what protects the kit "
            "is the hashes you pinned, which every downloaded wheel is compared with. With "
            "--lock, the model, server and signature files the lock names are copied in from the "
            "lock's directory, each checked against the lock, opened without following a link; "
            "they must lie under models/, runtime/ and signatures/. KIT.json is written last, "
            "and the command prints its sha256 and the commands to run on the machine the kit "
            "goes to. No model and no server is downloaded."
        ),
    )
    build_p.add_argument("out", metavar="OUT", help="the directory to create; it must not exist")
    build_p.add_argument(
        "--requirements",
        required=True,
        metavar="FILE",
        help="every wheel to pack, one per line, as NAME==VERSION --hash=sha256:HEX",
    )
    build_p.add_argument(
        "--python-version",
        required=True,
        metavar="X.Y",
        help="the Python version the wheelhouse is for, as pip download --python-version, such as 3.12",
    )
    build_p.add_argument(
        "--platform",
        required=True,
        metavar="TAG",
        help="the platform tag the wheelhouse is for, as pip download --platform",
    )
    build_p.add_argument(
        "--lock",
        default=None,
        metavar="PATH",
        help="a model lock whose model, server and signature files are packed with it",
    )
    build_p.add_argument(
        "--find-links",
        default=None,
        metavar="DIR",
        help="take the wheels from this directory and from no index (pip download --no-index "
        "--find-links)",
    )
    build_p.set_defaults(stage_name="offline-kit-build")

    verify_p = kit_sub.add_parser(
        "verify",
        help="planned, and in no release: check an offline kit with the installed engine",
        description=(
            _KIT_PLANNED
            + "Check a kit: KIT.json, every listed file (a regular file reached through no "
            "link, with its size and sha256), that the kit holds no unlisted file, no directory without a listed file, and no symbolic link or junction, "
            "that every wheel is named in requirements.txt with its hash, and, when the kit "
            "carries a model lock, the lock as fluxsim models check does and that every file it "
            "names is listed with the lock's sha256. Exit 0 when every check passes and 1 when "
            "one fails. Nothing is fetched."
        ),
    )
    verify_p.add_argument("kit", metavar="KIT", help="the kit directory")
    verify_p.set_defaults(stage_name="offline-kit-verify")


def _cmd_offline_kit(args: argparse.Namespace) -> int:
    import importlib

    from flux_engine.api.agentic import load_agentic_distribution
    from flux_engine.api.stages import StageResult

    # Refused with FLX-4105 unless the distribution is installed where this environment keeps
    # its packages; only then is anything of it imported.
    agentic = load_agentic_distribution()
    if getattr(args, "json", False):
        return _print_result(
            StageResult(
                stage="offline-kit",
                exit_code=2,
                stderr="offline-kit prints text only; --json is not offered",
            ),
            as_json=True,
        )
    cli = importlib.import_module(f"{agentic.__name__}.cli")
    return int(cli.run_offline_kit(args))
