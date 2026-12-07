# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim validate``: check a bundle against the FLUX schema and its cross-document rules.

``--contract C --profile P`` with no bundle checks the grade floor alone, before a bundle exists.
"""

from __future__ import annotations

import argparse
from typing import Dict, Tuple

from flux_engine.cli._args import _BUNDLE_HELP, _add_json_flag
from flux_engine.cli._output import _finish
from flux_engine.cli._parser import Example

EXAMPLES: Dict[str, Tuple[Example, ...]] = {
    "validate": (
        Example("fluxsim validate ./bundle", "check a bundle; nothing is written"),
        Example(
            "fluxsim validate ./bundle --profile profile.json",
            "also refuse what plan refuses about the profile the bundle pins (FLX-3105, 3109, 3110, 3113)",
        ),
        Example(
            "fluxsim validate --contract contract.fluid.yaml --profile profile.json",
            "before any bundle exists: refuse a profile whose grade is below a labelled column's floor (FLX-4005)",
        ),
    ),
}


def configure(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add ``fluxsim validate`` to *sub*, the commands of the ``fluxsim`` parser."""
    validate_p = sub.add_parser(
        "validate",
        help="validate a FLUX bundle",
        description=(
            "Check a bundle against the FLUX schema and its cross-document rules. "
            "Reads only; writes nothing. With --contract and --profile and no bundle, check "
            "instead whether the profile's grade meets the floor of every column the contract "
            "labels with a sensitivity (FLX-4005), before any bundle exists."
        ),
    )
    validate_p.add_argument(
        "bundle",
        nargs="?",
        default=None,
        help=_BUNDLE_HELP + "; not given when --contract is",
    )
    validate_p.add_argument(
        "--contract",
        default=None,
        metavar="PATH",
        help=(
            "a FLUID contract, to check without a bundle: refuse (FLX-4005) each column it "
            "labels with a sensitivity whose minimum grade the --profile is below; "
            "takes the place of the bundle and needs --profile"
        ),
    )
    validate_p.add_argument(
        "--profile",
        default=None,
        metavar="PATH",
        help=(
            "the profile document the Simulation pins (docs/spec/PROFILE-SPEC.md): also refuse, "
            "as plan does, an overlay or a parameter of the register that names a table or column "
            "it does not describe, and a profile that is not the pinned one (FLX-3105, 3109, "
            "3110, 3113); a profile given to a Simulation that pins none and the grade floor "
            "(FLX-4005) are left to plan; without it no profile is read; with --contract, "
            "the profile whose grade the floors are held to"
        ),
    )
    _add_json_flag(validate_p)

    validate_p.set_defaults(stage_name="validate")


def check_validate_options(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    """A bundle or a contract, never both and never neither; a contract needs its profile."""
    if args.contract is not None and args.bundle is not None:
        parser.error("a bundle and --contract do not go together; give one of them")
    if args.contract is not None and args.profile is None:
        parser.error("--contract needs --profile: the grade is the profile's")
    if args.contract is None and args.bundle is None:
        parser.error("give a bundle directory, or --contract and --profile")


def _cmd_validate(args: argparse.Namespace) -> int:
    if args.contract is not None:
        from flux_engine.stages.validate import validate_grades

        return _finish(args, validate_grades(args.contract, args.profile))
    from flux_engine.stages.validate import validate

    return _finish(args, validate(args.bundle, profile=args.profile))
