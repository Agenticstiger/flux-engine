# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Whether a run's identifiers follow the format their contract declares (ADR 0030 section 4).

``verify`` holds each column whose contract declares an ``identifierFormat`` to it: a value holds
when the whole of it matches the format (:func:`flux_engine.seam.identifiers.format_expression`). A
column the Simulation lists under ``identifiers`` is generated in its format, so a value outside it
fails the stage. A column it does not list is reported with its share and fails nothing: the
format is declared and not generated.

NULL is no value, and a value the contract calls a placeholder is exempt, as FLUID says.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import AbstractSet, Any, Iterable, List, Mapping, Sequence, Tuple

from flux_engine.concordance.rule_shares import RuleShare
from flux_engine.concordance.shares import Holds
from flux_engine.core.canonical import nfc
from flux_engine.core.errors import ErrorCode
from flux_engine.seam.identifiers import FORMAT_KEY, Pattern, format_expression, patterns_of

__all__ = ["FORMAT_FORM", "FormatCheck", "format_checks", "format_share"]

#: The form of a format's share in ``verify``'s rules, and the end of its id: ``<column>.identifierFormat``.
FORMAT_FORM = "identifierFormat"


@dataclass(frozen=True)
class FormatCheck:
    """One column's format, its placeholders, and whether the run generated it in the format."""

    column: str
    patterns: Tuple[Pattern, ...]
    placeholders: Tuple[str, ...]
    placeholder_prefixes: Tuple[str, ...]
    generated: bool


def format_checks(
    expose: Mapping[str, Any], listed: AbstractSet[str], *, where: str, code: ErrorCode
) -> Tuple[FormatCheck, ...]:
    """The check of each column of a contract's *expose* that declares a format, in declared order.

    *listed* names the columns the Simulation generates in their format. A format that cannot be
    read is refused with *code*.
    """
    found: List[FormatCheck] = []
    for column in (expose.get("contract") or {}).get("schema") or ():
        if not isinstance(column, Mapping) or column.get(FORMAT_KEY) is None:
            continue
        name = nfc(str(column.get("name")))
        exempt = column.get("placeholders")
        exempt = exempt if isinstance(exempt, Mapping) else {}
        found.append(
            FormatCheck(
                column=name,
                patterns=patterns_of(
                    column[FORMAT_KEY], where=f"{where}.{name}.{FORMAT_KEY}", code=code
                ),
                placeholders=_texts(exempt.get("values")),
                placeholder_prefixes=_texts(exempt.get("prefixes")),
                generated=name in listed,
            )
        )
    return tuple(found)


def _texts(raw: Any) -> Tuple[str, ...]:
    """The strings of a contract's list; an empty one, which every value starts with, is left out."""
    listed: Sequence[Any] = raw if isinstance(raw, (list, tuple)) else ()
    return tuple(nfc(item) for item in listed if isinstance(item, str) and item)


def format_share(expose_id: str, check: FormatCheck, values: Iterable[Any]) -> RuleShare:
    """How many of the column's *values*, NULLs and placeholders aside, follow its format."""
    expression = format_expression(check.patterns)
    exempt = frozenset(check.placeholders)
    satisfied = total = 0
    for value in values:
        if value is None or value in exempt or str(value).startswith(check.placeholder_prefixes):
            continue
        total += 1
        satisfied += expression.fullmatch(str(value)) is not None
    return RuleShare(
        expose_id=expose_id,
        rule_id=f"{check.column}.{FORMAT_FORM}",
        form=FORMAT_FORM,
        origin="contract",
        holds=Holds(satisfied, total),
        enforced=check.generated,
    )
