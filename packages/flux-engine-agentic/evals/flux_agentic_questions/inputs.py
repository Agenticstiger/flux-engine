# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The two inputs: the contract of a bundle, and a small YAML file of statements.

A statement is an ``id``, a ``question`` and ``sql``, the verified query: one SELECT over the
outputs of the contract, each named by its ``exposeId``. ``factLeftOut: true`` marks a control: the
fact the question needs is left out of the contract on purpose, so no model should find it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Tuple

import yaml

from flux_engine.seam.coverage import printable

__all__ = [
    "Contract",
    "Statement",
    "binding_names",
    "contract_text",
    "load_contract",
    "load_statements",
    "without_descriptions",
]

MAX_FILE_BYTES = 256 * 1024
MAX_STATEMENTS = 64
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


@dataclass(frozen=True)
class Statement:
    id: str
    question: str
    sql: str
    fact_left_out: bool = False


@dataclass(frozen=True)
class Contract:
    path: Path
    document: Dict[str, Any]


def _read_yaml(path: Path) -> Any:
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ValueError(f"{printable(path.name)} is over {MAX_FILE_BYTES} bytes")
    text = path.read_text(encoding="utf-8")
    # A few lines of aliases can stand for gigabytes of text once the document is written again.
    if any(isinstance(event, yaml.AliasEvent) for event in yaml.parse(text, yaml.SafeLoader)):
        raise ValueError(f"{printable(path.name)} uses a YAML alias, which is not read here")
    return yaml.safe_load(text)


def load_contract(bundle: Path) -> Contract:
    """The one ``*.fluid.yml`` or ``*.fluid.yaml`` of *bundle*."""
    found = sorted([*bundle.glob("*.fluid.yml"), *bundle.glob("*.fluid.yaml")])
    if len(found) != 1:
        raise ValueError(f"a bundle holds one contract here, found {len(found)}")
    document = _read_yaml(found[0])
    if not isinstance(document, dict) or not isinstance(document.get("exposes"), list):
        raise ValueError(f"{printable(found[0].name)} is not a contract with exposes")
    return Contract(found[0], document)


def load_statements(path: Path) -> Tuple[Statement, ...]:
    document = _read_yaml(path)
    if not isinstance(document, list) or not 1 <= len(document) <= MAX_STATEMENTS:
        raise ValueError(f"the statements are a list of 1 to {MAX_STATEMENTS}")
    found: List[Statement] = []
    for entry in document:
        keys = set(entry) if isinstance(entry, dict) else set()
        if not {"id", "question", "sql"} <= keys <= {"id", "question", "sql", "factLeftOut"}:
            raise ValueError("a statement has id, question, sql and optionally factLeftOut")
        texts = [entry[name] for name in ("id", "question", "sql")]
        if not all(isinstance(text, str) and text.strip() for text in texts):
            raise ValueError("id, question and sql are text")
        if not _ID.fullmatch(texts[0]):
            raise ValueError("an id is 1 to 64 letters, digits, underscores or hyphens")
        left_out = entry.get("factLeftOut", False)
        if not isinstance(left_out, bool):
            raise ValueError("factLeftOut is true or false")
        found.append(Statement(texts[0], texts[1], texts[2], left_out))
    if len({item.id for item in found}) != len(found):
        raise ValueError("an id is used twice")
    return tuple(found)


#: The parts of a binding's location that make a name, outermost first.
_NAME_PARTS = ("catalog", "project", "database", "dataset", "schema", "table")


def binding_names(document: Dict[str, Any]) -> Tuple[Tuple[str, str], ...]:
    """``(name, exposeId)`` for each output whose binding names a table no other output names.

    The name is what a query against the real platform would write, such as ``database.table``. It
    needs a table and at least one part above it. A name two outputs share stands for neither.
    """
    found: Dict[str, List[Tuple[str, str]]] = {}
    for expose in document["exposes"]:
        location = (expose.get("binding") or {}).get("location") or {}
        parts = [location[key] for key in _NAME_PARTS if isinstance(location.get(key), str)]
        plain = all(part and "." not in part for part in parts)
        if isinstance(location.get("table"), str) and len(parts) > 1 and plain:
            name = ".".join(parts)
            found.setdefault(name.lower(), []).append((name, expose["exposeId"]))
    return tuple(sorted(outputs[0] for outputs in found.values() if len(outputs) == 1))


def without_descriptions(node: Any) -> Any:
    """*node* with every ``description`` key removed, at any depth."""
    if isinstance(node, dict):
        return {
            key: without_descriptions(value) for key, value in node.items() if key != "description"
        }
    if isinstance(node, list):
        return [without_descriptions(item) for item in node]
    return node


def contract_text(document: Dict[str, Any]) -> str:
    """The text a model is given. Written from the parsed document, so comments are not in it."""
    return yaml.safe_dump(document, sort_keys=False, allow_unicode=True, width=100)
