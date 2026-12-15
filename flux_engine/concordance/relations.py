# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""What a contract says about a child expose beyond its own columns (ADR 0011, step 3).

A fidelity block's ``relationships`` entry (SEAM-FIDELITY-SPEC section 2) names one of the
child expose's FLUID relationships, a rule of its contract and a column of its parent. The
grammar is :mod:`flux_stats.fidelity`'s, and it reads those facts through
:class:`~flux_stats.fidelity.RelationsSchema`; this module supplies them from the parsed
contract, as :func:`~flux_stats.fidelity.expose_from_contract` supplies the expose's columns.

* a relationship is an entry of ``exposes[].semantics.relationships[]``, keyed by its ``name``;
  its ``to`` is the parent's ``exposeId`` and its parent columns are the parent expose's
  declared schema, name to the contract's own type spelling, as the child's are read;
* the invariant ids are those of ``exposes[].contract.invariants[]``.

Reading never raises. A contract the pipeline has already accepted is read whole; one it has not
yields fewer relationships, and a declaration over a relationship that is not found is refused
by the grammar (``FLX-5034``), so a malformed contract can only refuse a block, never admit one.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, FrozenSet, Mapping, Optional, Sequence, Tuple

from flux_stats.fidelity import RelationshipSchema, RelationsSchema

__all__ = ["ContractRelations", "ContractRelationship", "relations_from_contract"]


def _nfc(text: Any) -> str:
    return unicodedata.normalize("NFC", str(text))


@dataclass(frozen=True)
class ContractRelationship:
    """One FLUID relationship of the child expose: its parent, and the parent's columns."""

    to: str
    # default_factory, as flux_stats.fidelity.DeclaredExpose does: Python 3.11 dataclasses
    # reject an unhashable default whatever the class's other options.
    parent_column_types: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))


@dataclass(frozen=True)
class ContractRelations:
    """A child expose's relationships and invariant ids, read from its contract."""

    relationships: Mapping[str, ContractRelationship] = field(
        default_factory=lambda: MappingProxyType({})
    )
    invariant_ids: FrozenSet[str] = frozenset()

    def relationship(self, name: str) -> Optional[RelationshipSchema]:
        """The expose's relationship named *name*, or ``None`` when it declares none."""
        return self.relationships.get(_nfc(name))


def _entries(raw: Any) -> Sequence[Mapping[str, Any]]:
    """The mappings of *raw* when it is a list, and nothing otherwise."""
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return ()
    return tuple(entry for entry in raw if isinstance(entry, Mapping))


def _expose(document: Mapping[str, Any], expose_id: str) -> Optional[Mapping[str, Any]]:
    wanted = _nfc(expose_id)
    for entry in _entries(document.get("exposes")):
        if _nfc(entry.get("exposeId", "")) == wanted:
            return entry
    return None


def _column_types(expose: Mapping[str, Any]) -> Mapping[str, str]:
    """Column name -> declared type spelling, sorted by name as the child's are."""
    contract = expose.get("contract")
    schema = contract.get("schema") if isinstance(contract, Mapping) else None
    types = {
        _nfc(column["name"]): str(column.get("type", ""))
        for column in _entries(schema)
        if "name" in column
    }
    return MappingProxyType(dict(sorted(types.items())))


def relations_from_contract(document: Mapping[str, Any], expose_id: str) -> RelationsSchema:
    """The relationships and invariant ids of *expose_id* in the parsed contract *document*.

    The :class:`~flux_stats.fidelity.RelationsSchema` a fidelity block that declares
    ``relationships`` is parsed against. An expose the document does not carry has none.
    """
    expose = _expose(document, expose_id)
    if expose is None:
        return ContractRelations()
    semantics = expose.get("semantics")
    found = {}
    for entry in _entries(
        semantics.get("relationships") if isinstance(semantics, Mapping) else None
    ):
        name, target = entry.get("name"), entry.get("to")
        parent = _expose(document, str(target)) if isinstance(target, str) else None
        if not isinstance(name, str) or parent is None:
            continue
        found[_nfc(name)] = ContractRelationship(
            to=_nfc(target), parent_column_types=_column_types(parent)
        )
    contract = expose.get("contract")
    invariants = contract.get("invariants") if isinstance(contract, Mapping) else None
    ids: Tuple[str, ...] = tuple(
        _nfc(invariant["id"]) for invariant in _entries(invariants) if "id" in invariant
    )
    return ContractRelations(
        relationships=MappingProxyType(dict(sorted(found.items()))),
        invariant_ids=frozenset(ids),
    )
