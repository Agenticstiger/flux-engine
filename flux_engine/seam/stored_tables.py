# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Conditional weight tables a bundle keeps in its artefact store, read back at load (ADR 0040).

A ``levelWeightsGiven`` or ``binWeightsGiven`` a Simulation holds as ``{axes, scale, table}`` cites
its cells by a descriptor of the bundle's ``store/``. :func:`restore_stored_tables` reads each one
through the store reader registered in :mod:`flux_engine.seam.store_reader` and puts in its place the nested mapping of decimal texts the inline form
holds, spelled the same, so the generator, the fidelity check, the register's citations and every
other reader see one structure whichever form the file has. The descriptors it read are returned so
a plan can record them.
"""

from __future__ import annotations

import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Mapping, Tuple

from flux_engine.core.errors import FluxError
from flux_engine.seam import store_reader
from flux_engine.seam.coverage import printable
from flux_engine.seam.parameters import BLOCK_CELLS
from flux_engine.store.descriptor import parse_descriptor
from flux_engine.store.errors import FLX_3800, FLX_3803
from flux_engine.store.media import CLIQUE_TABLE, MEDIA_TYPES
from flux_engine.store.weights import MAX_SCALE, WEIGHT_KEYS, is_stored_form, rebuild

__all__ = ["restore_stored_tables"]

#: The store's directory inside a bundle.
STORE_DIRECTORY = "store"

_MOST_AXES = 32


def _refuse(where: str, check: str) -> FluxError:
    from flux_engine.seam.resolve import FLX_3105

    return FluxError(FLX_3105, f"{printable(where)}: a stored weight table {check}")


def _axes(form: Mapping[str, Any], where: str) -> List[List[str]]:
    raw = form["axes"]
    if not 2 <= len(raw) <= _MOST_AXES:
        raise _refuse(where, "has fewer than two axes or too many")
    axes: List[List[str]] = []
    for axis in raw:
        if (
            not isinstance(axis, list)
            or not axis
            or any(not isinstance(key, str) for key in axis)
            or len(set(axis)) != len(axis)
        ):
            raise _refuse(where, "has an axis that is not a list of distinct names")
        axes.append(axis)
    return axes


class _Budget:
    """The cells a load may still restore: every stored form counts, a repeated citation too.

    *cells* bounds them all, and *listed* those of the tables the parameter register lists cell by
    cell (:data:`flux_engine.seam.parameters.BLOCK_CELLS` cells or fewer), which take about 500
    bytes a cell there where a block takes none.
    """

    def __init__(self, cells: int, listed: int = BLOCK_CELLS) -> None:
        self.left = cells
        self.listed = listed

    def take(self, cells: int, where: str) -> None:
        if cells > self.left:
            raise _refuse(
                where, "would take the stored tables of this bundle past the cells one load holds"
            )
        if cells <= BLOCK_CELLS:
            if cells > self.listed:
                raise _refuse(
                    where,
                    "would take the stored tables the parameter register lists cell by cell past "
                    f"the {BLOCK_CELLS:,} cells one load holds of them",
                )
            self.listed -= cells
        self.left -= cells


def _keyed_as_authored(axes: List[List[str]]) -> bool:
    """Whether every name of every axis is the key the generator reads it under (NFC, no NUL)."""
    return all(
        "\x00" not in name and unicodedata.normalize("NFC", name) == name
        for axis in axes
        for name in axis
    )


def _one(
    form: Mapping[str, Any], store: Path, where: str, budget: _Budget, *, binned: bool
) -> Tuple[Mapping[str, Any], Dict[str, Any]]:
    axes = _axes(form, where)
    scale = form["scale"]
    if isinstance(scale, bool) or not isinstance(scale, int) or not 0 <= scale <= MAX_SCALE:
        raise _refuse(where, f"has a scale that is not a whole number from 0 to {MAX_SCALE}")
    if binned and axes[-1] != [str(index) for index in range(len(axes[-1]))]:
        raise _refuse(where, "has a bin axis that is not the positions 0 up")
    descriptor = parse_descriptor(form["table"])
    if descriptor.media_type != CLIQUE_TABLE:
        raise FluxError(FLX_3800, f"{printable(where)}: the table is not a clique table")
    from flux_engine.store.clique import clique_table_size

    if clique_table_size(tuple(len(axis) for axis in axes)) > MEDIA_TYPES[CLIQUE_TABLE].cap:
        raise _refuse(where, "has more cells than the store holds")
    cells = 1
    for axis in axes:
        cells *= len(axis)
    budget.take(cells, where)
    as_authored = _keyed_as_authored(axes)
    if cells > BLOCK_CELLS and not as_authored:
        raise _refuse(
            where,
            f"of more than {BLOCK_CELLS:,} cells has a name that is not in Unicode NFC or holds a "
            "NUL character",
        )
    hooks = store_reader.registered()
    if hooks is None:
        raise _refuse(where, "cannot be read: no store reader is available")
    read, decode = hooks
    data = read(store, descriptor.as_document())
    array = decode(data, tuple(len(axis) for axis in axes))
    if as_authored:
        from flux_engine.store.dense import DenseTable

        # The table stays the array the blob holds (eight bytes a cell): a row is spelled when a
        # reader takes it, and no cell is built beforehand (ADR 0021).
        if array.size and int(array.min()) < 0:
            raise FluxError(FLX_3803, "a stored weight is negative")
        table = DenseTable(axes, scale, array, binned=binned, digest=str(descriptor.digest))
        return table.nested(), descriptor.as_document()
    return rebuild(axes, scale, array, binned=binned), descriptor.as_document()


def _walk(
    node: Any, store: Path, where: str, found: Dict[str, Dict[str, Any]], budget: _Budget
) -> Any:
    """*node* with each stored table replaced; the same object when it holds none."""
    if isinstance(node, dict):
        changed: Dict[str, Any] = {}
        for key, value in node.items():
            here = f"{where}/{key}"
            if key in WEIGHT_KEYS and is_stored_form(value):
                table, descriptor = _one(
                    value, store, here, budget, binned=key == "binWeightsGiven"
                )
                found[descriptor["digest"]] = descriptor
                changed[key] = table
            elif key in WEIGHT_KEYS:
                continue
            else:
                walked = _walk(value, store, here, found, budget)
                if walked is not value:
                    changed[key] = walked
        if not changed:
            return node
        return {key: changed.get(key, value) for key, value in node.items()}
    if isinstance(node, list):
        items = [
            _walk(item, store, f"{where}/{index}", found, budget) for index, item in enumerate(node)
        ]
        if all(new is old for new, old in zip(items, node, strict=True)):
            return node
        return items
    return node


def restore_stored_tables(
    documents: Mapping[str, Mapping[str, Any]], directory: Path
) -> Tuple[Dict[str, Mapping[str, Any]], Tuple[Dict[str, Any], ...]]:
    """*documents* with every stored table of a Simulation read back, and the descriptors read.

    The store is ``<directory>/store``. A document that holds no stored table is returned as it is,
    and so is the whole mapping's content when none does: nothing is opened. The descriptors are
    sorted by digest and each is listed once.

    One load restores at most the cells one blob at the clique-table cap holds, counted over every
    stored form, a blob cited twice counting twice, since each is read into memory, and of the
    tables the parameter register lists cell by cell at most ``BLOCK_CELLS`` cells together: a form
    past either is refused (``FLX-3105``) before its blob is read. So is a table past ``BLOCK_CELLS``
    cells with a name that is not in NFC or holds a NUL, which could only be held as nested texts.
    """
    store = directory / STORE_DIRECTORY
    budget = _Budget(MEDIA_TYPES[CLIQUE_TABLE].cap // 8)
    found: Dict[str, Dict[str, Any]] = {}
    restored: Dict[str, Mapping[str, Any]] = {}
    for doc_id, document in documents.items():
        extensions = document.get("extensions") if document.get("kind") == "Simulation" else None
        if not isinstance(extensions, dict):
            restored[doc_id] = document
            continue
        walked = _walk(extensions, store, f"{doc_id}/extensions", found, budget)
        restored[doc_id] = document if walked is extensions else {**document, "extensions": walked}
    return restored, tuple(found[digest] for digest in sorted(found))
