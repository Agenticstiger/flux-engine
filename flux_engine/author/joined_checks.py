# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The checks of a run against the joined-row statistics its bundle was written from.

:mod:`flux_engine.author.relationship_settings` reads a relationship's statistics into the settings
of a rule. Each statistic it read is declared here in the child's ``fidelity.relationships``
(SEAM-FIDELITY-SPEC section 2), so that ``verify`` compares the run with the numbers it was drawn
from. A statistic that shaped nothing is not declared: the run was never drawn to match it.

A statistic that was read is left out, with the reason, only when ``verify`` would refuse it whatever
the run holds: a date, which a block's expressions do not read; bins that are not on the block's grid; a
parent that keeps versions of its rows under the key; a profile that joins on other columns. The parser
and the checks ``verify`` makes decide (:func:`flux_engine.concordance.joined.refused_before_a_run`), so
the two never disagree.

A declared statistic can still be outside its tolerance. A run draws an expression once for every parent
alike, cuts it to the rule's bounds, and gives a row that violates the rule, or that its ``when`` leaves out, a value of the
column's own statistics (EXPR-SPEC-2 sections 6 and 7). Where the source does otherwise, the run is not
like it, and ``verify`` says so. Nothing the profile publishes tells beforehand, so nothing is left out for it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple

from flux_engine.author.basis import Basis, assumed
from flux_engine.author.columns import DEFAULT_TOLERANCES, TOLERANCE_REASON
from flux_engine.author.relationship_settings import (
    RelationshipSettings,
    RuleSetting,
)
from flux_engine.core.errors import FluxError

__all__ = ["JoinedChecks", "plan_joined_checks"]

_Tokens = Tuple[str, ...]


@dataclass
class JoinedChecks:
    """What the fidelity blocks of a bundle declare over their relationships."""

    #: The ``relationships`` list of each child expose that declares one.
    declared: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)
    #: The statistics each child expose leaves out: what each is, and why.
    left_out: Dict[str, List[Tuple[str, str]]] = field(default_factory=dict)
    #: The edges declared, each with its place below the namespace and the statistic it was read from.
    numbers: List[Tuple[_Tokens, _Tokens, str]] = field(default_factory=list)
    #: The tolerances declared, by their place below the namespace.
    tolerances: List[Tuple[_Tokens, Basis]] = field(default_factory=list)

    def declare_in(self, emits: Mapping[str, Any]) -> None:
        """Write each list into its emit's fidelity block, after the properties."""
        for expose_id, entries in self.declared.items():
            emit = emits[expose_id]
            block: Dict[str, Any] = {}
            for key, value in emit["fidelity"].items():
                block[key] = value
                if key == "properties":
                    block["relationships"] = entries
            emit["fidelity"] = block


@dataclass(frozen=True)
class _Read:
    """One statistic that was read into a rule's settings."""

    expose_id: str
    relationship: str
    #: ``rules`` or ``expressions``.
    kind: str
    #: The rule it set.
    rule: str
    #: Where the profile publishes it, with the note of what it set.
    tokens: _Tokens
    note: str
    #: The entry of the profile's list it belongs to.
    entry: Mapping[str, Any]

    @property
    def name(self) -> str:
        """What it measures, as a person reads it."""
        if self.kind == "rules":
            return f"rule {self.rule} over relationship {self.relationship}"
        ((form, operands),) = self.entry["expression"].items()
        return f"{form} of {operands['column']} and {operands['parent']} over relationship {self.relationship}"

    def declaration(self) -> Dict[str, Any]:
        tolerance = {
            "type": "distance",
            "measure": "totalVariation",
            "max": DEFAULT_TOLERANCES["distance"],
            "sampling": True,
        }
        if self.kind == "rules":
            return {"rule": self.rule, "tolerance": tolerance}
        ((form, operands),) = self.entry["expression"].items()
        statistic = self.entry["statistics"][int(self.tokens[-1])]
        return {
            "expression": {form: dict(operands)},
            "bins": [str(edge) for edge in statistic["bins"]],
            "tolerance": tolerance,
        }


def plan_joined_checks(
    contract: Mapping[str, Any],
    document: Mapping[str, Any],
    profile: Any,
    settings: RelationshipSettings,
    wrote: Set[RuleSetting],
    emits: Mapping[str, Any],
) -> JoinedChecks:
    """The checks of the statistics of *document* that the settings in *wrote* were read from.

    *profile* is *document* as ``verify`` reads it, and *emits* holds each child's fidelity block as
    it stands without the checks.
    """
    checks = JoinedChecks()
    for read in _reads(document, settings, wrote):
        entries = checks.declared.get(read.expose_id, [])
        entries = _with(entries, read)
        block = {**emits[read.expose_id]["fidelity"], "relationships": entries}
        why = _refused(contract, read.expose_id, block, profile)
        if why is not None:
            checks.left_out.setdefault(read.expose_id, []).append((read.name, why))
            continue
        checks.declared[read.expose_id] = entries
        _label(checks, read, entries)
    return checks


def _reads(
    document: Mapping[str, Any], settings: RelationshipSettings, wrote: Set[RuleSetting]
) -> List[_Read]:
    """Each statistic a setting in *wrote* rests on, in the order the profile lists them."""
    found: Dict[_Tokens, _Read] = {}
    for expose_id, rule, key in wrote:
        origin = settings.origins.get((expose_id, rule, key))
        if origin is None:
            continue
        tokens, note = origin
        _, index, kind, position, *_ = tokens
        entry = document["relationships"][int(index)]
        found[tokens] = _Read(
            expose_id, str(entry["name"]), kind, rule, tokens, note, entry[kind][int(position)]
        )
    order = {"rules": 0, "expressions": 1}
    return sorted(
        found.values(),
        key=lambda read: (
            int(read.tokens[1]),
            order[read.kind],
            int(read.tokens[3]),
            int(read.tokens[5]),
        ),
    )


def _with(entries: List[Dict[str, Any]], read: _Read) -> List[Dict[str, Any]]:
    """*entries* and the declaration of *read*, in the entry of its relationship."""
    found = [{**entry} for entry in entries]
    entry = next((each for each in found if each["relationship"] == read.relationship), None)
    if entry is None:
        entry = {"relationship": read.relationship}
        found.append(entry)
    entry[read.kind] = [*entry.get(read.kind, ()), read.declaration()]
    return found


def _refused(
    contract: Mapping[str, Any], expose_id: str, block: Mapping[str, Any], profile: Any
) -> Optional[str]:
    """Why ``verify`` would refuse the last statistic added to *block*, or ``None``.

    Those before it were not refused, so whatever is refused here is the one just added.
    """
    from flux_engine.concordance.joined import refused_before_a_run
    from flux_engine.concordance.predicate import expose_from_contract
    from flux_engine.concordance.relations import relations_from_contract
    from flux_engine.seam.hidden import fidelity_without_hidden
    from flux_stats.fidelity import parse_fidelity_block

    try:
        parsed = parse_fidelity_block(
            fidelity_without_hidden(block, None),  # as `verify` reads it, with no copula
            expose=expose_from_contract(contract, expose_id),
            allow_no_columns=True,
            relations=relations_from_contract(contract, expose_id),
        )
        refusals = refused_before_a_run(contract, parsed, profile)
    except FluxError as error:
        return f"`verify` would refuse it ({error.code.code}): {error.detail}"
    return next(
        (f"`verify` would refuse it ({each.code}): {each.reason}" for each in refusals.values()),
        None,
    )


def _label(checks: JoinedChecks, read: _Read, entries: List[Dict[str, Any]]) -> None:
    """Record where the numbers of the declaration just added to *entries* come from."""
    index = next(
        at for at, entry in enumerate(entries) if entry["relationship"] == read.relationship
    )
    declared = entries[index][read.kind]
    where = ("emits", read.expose_id, "fidelity", "relationships", str(index))
    place: _Tokens = (*where, read.kind, str(len(declared) - 1))
    for edge in range(len(declared[-1].get("bins", ()))):
        checks.numbers.append((place + ("bins", str(edge)), read.tokens, read.note))
    checks.tolerances.append((place + ("tolerance", "max"), assumed(TOLERANCE_REASON)))
