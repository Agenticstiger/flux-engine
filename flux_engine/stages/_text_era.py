# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``plan.json``'s key for a run with text cells, and the check of the Faker it names (ADR 0030 section 5).

``text: {"faker": "40.54.0", "formatters": "text/1"}`` says which Faker wrote the text and which
table of formatters and locales it was held to. The key is present only when a column is listed
under ``text``, so every other plan keeps its bytes and its planDigest.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, Mapping, Optional

from flux_engine.core.errors import FluxError
from flux_engine.seam.coverage import printable
from flux_engine.seam.text import TextBlock, is_faker_version
from flux_engine.stages.errors import FLX_2102

__all__ = [
    "TEXT_PLAN_KEY",
    "TEXT_TABLE",
    "require_block_faker",
    "require_known_text",
    "require_planned_faker",
    "text_entries",
]

TEXT_PLAN_KEY = "text"
#: The table of formatters and locales in :mod:`flux_engine.seam.text`.
TEXT_TABLE = "text/1"


def text_entries(plans: Iterable[Any]) -> Dict[str, Any]:
    """The key's entry, only when a column of one of the generator *plans* is a text column."""
    for plan in plans:
        for column in plan.columns:
            if column.column.text is not None:
                pinned = {"faker": column.column.text.faker, "formatters": TEXT_TABLE}
                return {TEXT_PLAN_KEY: pinned}
    return {}


def require_known_text(plan_document: Mapping[str, Any]) -> None:
    """Refuse (``FLX-2102``) a recorded plan whose text another table or another engine wrote."""
    if TEXT_PLAN_KEY not in plan_document:
        return
    named = plan_document[TEXT_PLAN_KEY]
    known = isinstance(named, Mapping) and set(named) == {"faker", "formatters"}
    if known and is_faker_version(named["faker"]) and named["formatters"] == TEXT_TABLE:
        return
    raise FluxError(
        FLX_2102,
        f"the recorded plan names {TEXT_PLAN_KEY} {printable(repr(named)[:80])}, a value this "
        "engine does not know (a plan written by a newer or incompatible version; it knows the "
        f"table {TEXT_TABLE!r}); plan again with this engine",
    )


def _require_faker(pin: str) -> None:
    from flux_engine.generator.text_cells import require_faker

    require_faker(pin)


def require_block_faker(block: Optional[TextBlock]) -> None:
    """Refuse (``FLX-3423``) a Simulation whose text pins a Faker that is not the installed one."""
    if block is not None:
        _require_faker(block.faker)


def require_planned_faker(plan_document: Mapping[str, Any]) -> None:
    """Refuse (``FLX-3423``) a run whose text a Faker wrote that is not the installed one."""
    if TEXT_PLAN_KEY in plan_document:
        _require_faker(plan_document[TEXT_PLAN_KEY]["faker"])
