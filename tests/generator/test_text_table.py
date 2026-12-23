# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Every formatter and locale the text table allows, held to ``tests/vectors/text-vectors.json``.

The file was written by :mod:`tests.kernel2.text_reference`, an implementation of KERNEL-SPEC-2
section 6.5 that shares no code with the engine's. Each pair is drawn in fresh interpreters under two
``PYTHONHASHSEED`` values, with every function of the module-level ``random`` and of Faker's own
shared generator replaced by one that fails, so a formatter that reached them would fail here. A
formatter that read the clock would leave the values the file holds.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List

import pytest

from flux_engine.core.kernel2 import SEED_TREE_VERSION
from flux_engine.core.seedtree import derive_root
from flux_engine.generator.paths import CellStreams, column_rule_text
from flux_engine.generator.text_cells import TABLE_FAKER, writer_of
from flux_engine.generator.text_random import TextRandom
from flux_engine.seam.text import FORMATTERS, LOCALES, TextColumn, allowed_locales
from tests.generator import text_table
from tests.kernel2 import text_reference

VECTORS: Dict[str, Any] = json.loads(text_reference.PATH.read_text(encoding="utf-8"))
ROOT = Path(__file__).resolve().parents[2]

#: Draws *rows* rows of every allowed pair, and prints one digest for each.
_DRAW_ALL = """
import json, random, sys

def fail(*args, **kwargs):
    raise AssertionError("the module-level random was called")

import faker.generator
from flux_engine.seam.text import FORMATTERS, TextColumn, allowed_locales
from tests.generator.test_text_table import streams, written
from tests.kernel2.text_reference import digest_of

for name in dir(random.Random):
    if not name.startswith("_"):
        setattr(random, name, fail)
        setattr(faker.generator.random, name, fail)
rows = int(sys.argv[1])
print(json.dumps({
    formatter: {
        locale: digest_of(written(formatter, {locale: "1"}, rows))
        for locale in allowed_locales(formatter)
    }
    for formatter in FORMATTERS
}))
"""


def streams() -> CellStreams:
    root = derive_root(
        bytes.fromhex(VECTORS["seam"]), VECTORS["seed"], seed_tree_version=SEED_TREE_VERSION
    )
    return CellStreams(root, text_reference.SIM, text_reference.EXPOSE)


def written(formatter: str, locales: Dict[str, str], rows: int) -> List[str]:
    column = TextColumn(
        VECTORS["faker"],
        formatter,
        tuple((name, Decimal(share)) for name, share in sorted(locales.items())),
    )
    writer = writer_of(streams(), text_reference.COLUMN, column, None)
    return [writer.value_at(row) for row in range(rows)]


def _drawn(rows: int) -> List[Dict[str, Dict[str, str]]]:
    """What two fresh interpreters, each with a hash seed of its own, draw for every pair."""
    running = [
        subprocess.Popen(
            [sys.executable, "-c", _DRAW_ALL, str(rows)],
            cwd=ROOT,
            env={**os.environ, "PYTHONHASHSEED": seed, "PYTHONPATH": str(ROOT)},
            stdout=subprocess.PIPE,
            text=True,
        )
        for seed in ("0", "1")
    ]
    found = [process.communicate()[0] for process in running]
    assert [process.returncode for process in running] == [0, 0]
    return [json.loads(text) for text in found]


@pytest.mark.integration
def test_every_allowed_pair_draws_the_reference_values_whatever_the_hash_seed() -> None:
    digests = VECTORS["digests"]
    first, second = _drawn(digests["rows"])
    assert first == digests["pairs"]
    assert second == digests["pairs"]


@pytest.mark.slow
@pytest.mark.integration
def test_no_allowed_pair_calls_what_the_stream_refuses_in_many_rows() -> None:
    first, second = _drawn(120)
    assert first == second


@pytest.mark.slow
@pytest.mark.integration
def test_the_vector_file_is_what_the_reference_writes() -> None:
    assert text_reference.render(text_reference.vectors()) == text_reference.PATH.read_text(
        encoding="utf-8"
    )


@pytest.mark.slow
@pytest.mark.integration
def test_the_table_is_what_the_pinned_faker_gives() -> None:
    """A new pin shows each pair it adds, takes away or leaves out for another reason."""
    locales, left_out = text_table.rebuilt()
    assert locales == LOCALES
    assert {
        name: tuple(locale for locale in locales if locale not in left_out.get(name, {}))
        for name in FORMATTERS
    } == {name: allowed_locales(name) for name in FORMATTERS}
    counted = Counter(reason for reasons in left_out.values() for reason in reasons.values())
    assert counted == {"empty": 105, "refused": 17, "missing": 3, "unstable": 1}


@pytest.mark.unit
def test_the_file_and_the_engine_name_one_faker_and_one_table() -> None:
    assert VECTORS["faker"] == TABLE_FAKER == text_reference.FAKER
    assert {name: tuple(held) for name, held in VECTORS["digests"]["pairs"].items()} == {
        name: allowed_locales(name) for name in FORMATTERS
    }


@pytest.mark.unit
def test_the_stream_is_the_reference_stream() -> None:
    held = VECTORS["stream"]
    assert held["path"][-1] == column_rule_text("text", text_reference.COLUMN)
    label, key = streams().rule_key(held["path"][-1])
    assert label.decode("utf-8") == held["keyLabel"]
    assert [f"{word:016x}" for word in key] == held["key"]
    for case in held["blocks"]:
        stream = streams().rule_stream_at(case["row"], held["path"][-1])
        block = stream.block(case["position"])
        assert [f"{word:016x}" for word in block] == case["block"]


@pytest.mark.unit
def test_the_random_source_gives_the_reference_values_call_by_call() -> None:
    held = VECTORS["randomSource"]
    source = TextRandom()
    source.seat(streams().rule_key(column_rule_text("text", text_reference.COLUMN))[1], held["row"])
    for case in held["calls"]:
        extra = {"k": case["k"]} if "k" in case else {}
        value = getattr(source, case["call"])(*case["args"], **extra)
        if case["call"] == "random":
            value = value.hex()
        elif case["call"] == "getrandbits":
            value = str(value)
        assert value == case["value"], case


@pytest.mark.unit
def test_the_shown_values_and_the_two_locale_column_are_the_references() -> None:
    for case in VECTORS["values"]:
        assert written(case["formatter"], {case["locale"]: "1"}, 3) == case["values"]
    mixed = VECTORS["mixed"]
    assert written(mixed["formatter"], mixed["locales"], len(mixed["values"])) == mixed["values"]
