# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""What each sandbox's policy is, as a document that holds no path of the machine it ran on.

The plan records the engine's digest of this document beside the mechanism's name, so a reader can
tell that two runs were confined by the same policy, on one machine or on two. A path (the
interpreter, an installation directory, the plugin's directory) is never part of it: Seatbelt's
profile names each directory as a parameter, bubblewrap's flags are listed without their arguments,
and the Linux document holds the seccomp programs and the Landlock rights, which are the same on
every machine of the architecture.

Standard library only; the digest itself is taken where the plan is written.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Sequence

__all__ = [
    "BUBBLEWRAP_FIXED",
    "PROFILE",
    "SEATBELT_EXEC_RULE",
    "document",
    "seatbelt_read_rule",
]

#: The Seatbelt profile the worker runs under, before the rules the engine appends.
PROFILE = Path(__file__).with_name("seatbelt.sb")

#: The rule that lets the worker execute the interpreter, by three parameters: the interpreter as
#: started, as resolved, and the binary a framework build's launcher runs (the resolved one again
#: where the build has no launcher).
SEATBELT_EXEC_RULE = (
    '(allow process-exec (literal (param "EXEC0")) (literal (param "EXEC1"))'
    ' (literal (param "EXEC2")))'
)

#: The flags bubblewrap starts with, before the system's libraries and the engine's reads.
BUBBLEWRAP_FIXED: Sequence[str] = (
    "--unshare-all",
    "--die-with-parent",
    "--new-session",
    "--cap-drop",
    "ALL",
)

#: The flags that take paths, which the policy document lists without them.
_BUBBLEWRAP_WITH_PATHS: Sequence[str] = (
    "--ro-bind",
    "--symlink",
    "--proc",
    "--dev",
    "--chdir",
)


def seatbelt_read_rule(count: int) -> str:
    """The rule that lets the worker read *count* directories, each one a parameter."""
    return (
        "(allow file-read* "
        + " ".join(f'(subpath (param "READ{index}"))' for index in range(count))
        + ")"
    )


def _seatbelt() -> Dict[str, Any]:
    return {
        "mechanism": "seatbelt",
        "profile": PROFILE.read_text(encoding="utf-8"),
        "appended": [SEATBELT_EXEC_RULE, seatbelt_read_rule(1)],
    }


def _confinement() -> Dict[str, Any]:
    """What the worker applies to itself on Linux, under bubblewrap as under Landlock alone."""
    from flux_engine.generators.sandbox import _linux

    rights = {}
    for abi in range(1, _linux.LANDLOCK_ABIS + 1):
        files, network, scoped = _linux.landlock_handled(abi)
        rights[str(abi)] = {"files": files, "network": network, "scoped": scoped}
    return {
        # The one word of the program that is not the same on every run is the worker's own process
        # id, in the rule that lets it signal itself; it is 0 here.
        "seccomp": {
            arch: _linux.seccomp_program(arch, 0).hex() for arch in sorted(_linux.ARCHITECTURES)
        },
        "landlock": rights,
    }


def _landlock() -> Dict[str, Any]:
    return {"mechanism": "landlock", **_confinement()}


def _bubblewrap() -> Dict[str, Any]:
    return {
        "mechanism": "bubblewrap",
        "flags": [*BUBBLEWRAP_FIXED, *_BUBBLEWRAP_WITH_PATHS],
        **_confinement(),
    }


def document(mechanism: str) -> Dict[str, Any]:
    """The path-free policy document of *mechanism*: a sandbox's name, or ``none``."""
    if mechanism == "seatbelt":
        return _seatbelt()
    if mechanism == "landlock":
        return _landlock()
    if mechanism == "bubblewrap":
        return _bubblewrap()
    return {"mechanism": "none"}
