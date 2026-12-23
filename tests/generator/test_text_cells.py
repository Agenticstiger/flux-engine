# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""One text cell: its pin, its locale, its value and its refusals, against the installed Faker."""

from __future__ import annotations

import importlib.metadata
import sys
import types
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterator, Tuple

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.core.kernel2 import SEED_TREE_VERSION, CounterStream
from flux_engine.core.seedtree import derive_root
from flux_engine.generator import text_cells
from flux_engine.generator.paths import CellStreams
from flux_engine.seam.text import TextColumn

pytestmark = pytest.mark.unit

PIN = "40.54.0"
MIXED = TextColumn(PIN, "name", (("de_DE", Decimal("0.3")), ("en_GB", Decimal("0.7"))))


def _streams() -> CellStreams:
    root = derive_root(b"\xab" * 32, 7, seed_tree_version=SEED_TREE_VERSION)
    return CellStreams(root, "sim-library", "reader")


@pytest.fixture(autouse=True)
def _fresh() -> Iterator[None]:
    text_cells.clear_memos()
    yield
    text_cells.clear_memos()


# --- the pin --------------------------------------------------------------------------------------


def _refused(match: str) -> None:
    with pytest.raises(FluxError, match=match) as refused:
        text_cells.require_faker(PIN)
    assert refused.value.code.code == "FLX-3423"


def test_the_pinned_faker_is_accepted() -> None:
    assert text_cells.require_faker(PIN).VERSION == PIN


def test_a_pin_the_table_was_not_made_for_is_refused_by_both_versions() -> None:
    with pytest.raises(FluxError, match=r"FLX-3423.*40\.83\.0.*40\.54\.0"):
        text_cells.require_faker("40.83.0")


def test_no_faker_is_refused_with_the_extra_that_installs_it(monkeypatch: Any) -> None:
    def missing(name: str) -> Any:
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "distribution", missing)
    _refused(r"flux-sim-engine\[text\]")


def test_another_distribution_version_is_refused(monkeypatch: Any) -> None:
    held = importlib.metadata.distribution("faker")
    other = types.SimpleNamespace(
        version="40.55.0", read_text=held.read_text, _path=held._path, metadata=held.metadata
    )
    monkeypatch.setattr(importlib.metadata, "distribution", lambda name: other)
    _refused(r"40\.54\.0.*40\.55\.0")


def test_a_module_that_says_another_version_is_refused(monkeypatch: Any) -> None:
    import faker

    monkeypatch.setattr(faker, "VERSION", "40.55.0")
    _refused(r"40\.54\.0.*40\.55\.0")


def test_a_faker_found_outside_its_installation_is_refused_and_never_run(
    monkeypatch: Any, tmp_path: Path
) -> None:
    package = tmp_path / "faker"
    package.mkdir()
    (package / "__init__.py").write_text("raise SystemExit('ran')\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    for name in [name for name in sys.modules if name.split(".")[0] == "faker"]:
        monkeypatch.delitem(sys.modules, name)
    _refused("not the installed")


def test_a_faker_its_record_does_not_list_is_refused(monkeypatch: Any) -> None:
    held = importlib.metadata.distribution("faker")
    other = types.SimpleNamespace(
        version=PIN, read_text=lambda name: "", _path=held._path, metadata=held.metadata
    )
    monkeypatch.setattr(importlib.metadata, "distribution", lambda name: other)
    _refused("RECORD")


# --- the value ------------------------------------------------------------------------------------


def _written(column: TextColumn, rows: range = range(40), length: Any = None) -> Tuple[str, ...]:
    writer = text_cells.writer_of(_streams(), "full_name", column, length)
    return tuple(writer.value_at(row) for row in rows)


def test_a_cell_depends_on_its_row_and_on_no_other_cell() -> None:
    whole = _written(MIXED)
    assert _written(MIXED, range(39, -1, -1)) == whole[::-1]
    assert _written(MIXED, range(17, 18)) == whole[17:18]
    assert len(set(whole)) > 30


def test_position_0_draws_the_locale_and_only_when_there_are_two() -> None:
    key = _streams().rule_key('["text","full_name"]')[1]
    only = {
        name: _written(TextColumn(PIN, "name", ((name, Decimal(1)),)))
        for name in ("de_DE", "en_GB")
    }
    for row, value in enumerate(_written(MIXED)):
        german = CounterStream(key, (row, 0)).uniform53() < int(Decimal("0.3") * 2**53)
        assert value == only["de_DE" if german else "en_GB"][row]


def test_the_generator_an_embedding_program_uses_keeps_its_own_draws() -> None:
    """A cell's draws reach neither the module-level ``random`` nor another Faker."""
    import random

    import faker

    random.seed(5)
    faker.Faker.seed(5)
    own = faker.Faker("en_GB")
    expected = (random.random(), own.name())
    random.seed(5)
    faker.Faker.seed(5)
    own = faker.Faker("en_GB")
    _written(MIXED)
    assert (random.random(), own.name()) == expected


# --- refusals -------------------------------------------------------------------------------------


def _cell_refused(match: str, column: TextColumn = MIXED, length: Any = None) -> None:
    with pytest.raises(FluxError, match=match) as refused:
        _written(column, length=length)
    assert refused.value.code.code == "FLX-3424"
    assert "'reader'" in str(refused.value) and "'full_name'" in str(refused.value)


def test_a_value_longer_than_its_column_is_refused_by_row_and_never_cut() -> None:
    values = _written(MIXED)
    longest = max(map(len, values))
    row = next(index for index, value in enumerate(values) if len(value) == longest)
    _cell_refused(f"row {row} .*{longest} characters.*{longest - 1}", length=longest - 1)
    assert _written(MIXED, length=longest) == values


@pytest.mark.parametrize(
    ("made", "said"),
    [
        (lambda g: 7, "int"),
        (lambda g: "a\ud800", "surrogate"),
        (lambda g: g.random.sample([1, 2], 1), "random.sample"),
        (lambda g: g.random.choices("ab", k=5000), "4096"),
        (lambda g: {}["x"], "KeyError"),
    ],
)
def test_a_value_that_is_no_text_is_refused(made: Any, said: str, monkeypatch: Any) -> None:
    from faker.providers.person import Provider

    monkeypatch.setattr(Provider, "name", lambda self: made(self.generator))
    _cell_refused(f"row 0 .*{said}")


def test_a_value_is_written_in_nfc(monkeypatch: Any) -> None:
    from faker.providers.person import Provider

    monkeypatch.setattr(Provider, "name", lambda self: "Zoe\u0308")
    assert _written(MIXED, range(1)) == ("Zo\u00eb",)
