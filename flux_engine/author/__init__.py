# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Write a FLUX bundle from a FLUID contract and a profile, for ``fluxsim init --profile``.

:func:`author_bundle` reads the two documents, and no record, and returns the
files of a bundle that validates: the contract, a World, a Persona and a
Simulation whose generator emits are declared from the profile's published
aggregates, with every number labelled in the parameter register.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, List

if TYPE_CHECKING:
    from flux_engine.author.bundle import (
        FLUX_VERSION,
        AuthoredBundle,
        AuthoredExpose,
        AuthorError,
        AuthorInputs,
        Gap,
        StrictFindings,
        author_bundle,
        strict_findings,
    )

__all__ = [
    "FLUX_VERSION",
    "AuthorError",
    "AuthoredBundle",
    "AuthoredExpose",
    "AuthorInputs",
    "Gap",
    "StrictFindings",
    "author_bundle",
    "strict_findings",
]


def __getattr__(name: str) -> Any:
    """Load :mod:`flux_engine.author.bundle` the first time one of its names is asked for.

    A run reads :mod:`flux_engine.author.ranges` for its declared ranges and nothing else of
    authoring, so importing this package must not load the whole author (PEP 562).
    """
    if name in __all__:
        from flux_engine.author import bundle

        value = getattr(bundle, name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> List[str]:
    """The module's names with the ones :func:`__getattr__` loads on first use, none of them loaded."""
    return sorted({*globals(), *__all__})
