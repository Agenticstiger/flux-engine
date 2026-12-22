# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``plan.json``'s key for a plan with a column that follows an identifier format (ADR 0030 section 2).

``identifierFormats: "permuted"`` says how the values were laid out: each is its row's under two
keyed permutations, one over the rows and one over its pattern's values (KERNEL-SPEC-2 section 6.4).
It is present only when an emit lists a column under ``identifiers``, so every other plan keeps its
bytes and its planDigest. A plan that names another layout was written by an engine that lays formats
out some other way, and is refused rather than run as this one.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, Mapping

from flux_engine.core.errors import FluxError
from flux_engine.seam.coverage import printable
from flux_engine.stages.errors import FLX_2102

__all__ = [
    "IDENTIFIER_FORMATS_PERMUTED",
    "IDENTIFIER_FORMATS_PLAN_KEY",
    "identifier_format_entries",
    "require_known_formats",
]

IDENTIFIER_FORMATS_PLAN_KEY = "identifierFormats"
IDENTIFIER_FORMATS_PERMUTED = "permuted"


def identifier_format_entries(plans: Iterable[Any]) -> Dict[str, Any]:
    """``identifierFormats``, only when a column of one of the generator *plans* follows a format."""
    if any(column.format is not None for plan in plans for column in plan.columns):
        return {IDENTIFIER_FORMATS_PLAN_KEY: IDENTIFIER_FORMATS_PERMUTED}
    return {}


def require_known_formats(plan_document: Mapping[str, Any]) -> None:
    """Refuse (``FLX-2102``) a recorded plan whose identifier formats are laid out another way."""
    if IDENTIFIER_FORMATS_PLAN_KEY not in plan_document:
        return
    named = plan_document[IDENTIFIER_FORMATS_PLAN_KEY]
    if named != IDENTIFIER_FORMATS_PERMUTED:
        raise FluxError(
            FLX_2102,
            f"the recorded plan names {IDENTIFIER_FORMATS_PLAN_KEY} {printable(repr(named))[:40]}, a "
            "value this engine does not know (a plan written by a newer or incompatible version; it "
            f"knows {IDENTIFIER_FORMATS_PERMUTED!r}); plan again with this engine",
        )
