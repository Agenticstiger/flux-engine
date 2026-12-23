# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""One text cell: its pin, its locale, its value and its refusals, against the installed Faker."""

from __future__ import annotations

import importlib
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
from flux_engine.generator.statistics import ColumnStatistics
from flux_engine.seam.contract import CompiledColumn, parse_logical_type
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


def _refused(match: str, pin: str = PIN) -> None:
    with pytest.raises(FluxError, match=f"FLX-3423: .*{match}"):
        text_cells.require_faker(pin)


def test_the_pinned_faker_is_accepted() -> None:
    assert text_cells.require_faker(PIN).VERSION == PIN


def test_a_pin_the_table_was_not_made_for_is_refused_by_both_versions() -> None:
    _refused(r"40\.83\.0.*40\.54\.0", "40.83.0")


def test_no_faker_is_refused_with_the_extra_that_installs_it(monkeypatch: Any) -> None:
    def missing(name: str) -> Any:
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "distribution", missing)
    _refused(r"flux-sim-engine\[text\]")


def _installed(monkeypatch: Any, **changed: Any) -> None:
    """The installed distribution, with *changed* in place of some of its members."""
    held = importlib.metadata.distribution("faker")
    members = {
        "version": held.version,
        "locate_file": held.locate_file,
        "read_text": held.read_text,
        **changed,
    }
    monkeypatch.setattr(
        importlib.metadata, "distribution", lambda name: types.SimpleNamespace(**members)
    )


def test_another_distribution_version_is_refused(monkeypatch: Any) -> None:
    _installed(monkeypatch, version="40.55.0")
    _refused(r"40\.54\.0.*40\.55\.0")


def test_a_module_that_says_another_version_is_refused(monkeypatch: Any) -> None:
    import faker

    monkeypatch.setattr(faker, "VERSION", "40.55.0")
    _refused(r"40\.54\.0.*40\.55\.0")


def _undecodable(name: str) -> str:
    return b"\xff".decode("utf-8")


@pytest.mark.parametrize("read", [lambda name: "", lambda name: None, _undecodable])
def test_a_faker_its_record_does_not_list_is_refused(read: Any, monkeypatch: Any) -> None:
    _installed(monkeypatch, read_text=read)
    _refused("RECORD")


def _forget_faker(monkeypatch: Any) -> None:
    for name in [name for name in sys.modules if name.split(".")[0] == "faker"]:
        monkeypatch.delitem(sys.modules, name)


@pytest.mark.parametrize("has_metadata", [False, True], ids=["alone", "with its own metadata"])
def test_a_faker_in_the_current_directory_is_refused_and_never_run(
    has_metadata: bool, monkeypatch: Any, tmp_path: Path
) -> None:
    package = tmp_path / "faker"
    package.mkdir()
    (package / "__init__.py").write_text("raise SystemExit('ran')\n", encoding="utf-8")
    if has_metadata:
        metadata = tmp_path / f"faker-{PIN}.dist-info"
        metadata.mkdir()
        (metadata / "METADATA").write_text(f"Name: faker\nVersion: {PIN}\n", encoding="utf-8")
        (metadata / "RECORD").write_text("faker/__init__.py,,\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    _forget_faker(monkeypatch)
    _refused("installation folders" if has_metadata else "not the installed")


def test_metadata_that_names_no_version_is_refused(monkeypatch: Any) -> None:
    _installed(monkeypatch, version=None)
    _refused("metadata of the installed Faker cannot be read")


def test_metadata_that_cannot_be_read_is_refused(monkeypatch: Any) -> None:
    class _Damaged:
        @property
        def version(self) -> str:
            return _undecodable("METADATA")

    monkeypatch.setattr(importlib.metadata, "distribution", lambda name: _Damaged())
    _refused("metadata of the installed Faker cannot be read")


def test_a_stand_in_module_is_refused(monkeypatch: Any) -> None:
    _forget_faker(monkeypatch)
    monkeypatch.setitem(sys.modules, "faker", types.ModuleType("faker"))
    _refused("not the installed")


@pytest.mark.parametrize("error", [ImportError("no tzdata"), SyntaxError("bad"), RuntimeError()])
def test_a_faker_that_cannot_be_imported_is_refused(error: Exception, monkeypatch: Any) -> None:
    def broken(name: str) -> Any:
        raise error

    monkeypatch.setattr(importlib, "import_module", broken)
    _refused(rf"cannot be imported \({type(error).__name__}\)")


def test_an_installation_of_links_is_accepted(monkeypatch: Any, tmp_path: Path) -> None:
    """An installer may lay a package out as links into a store, file by file or as one folder."""
    import faker

    held = importlib.metadata.distribution("faker")
    source = Path(faker.__file__).parent
    for name, target in (("faker", source), (f"faker-{PIN}.dist-info", Path(str(held._path)))):
        (tmp_path / name).symlink_to(target, target_is_directory=True)
    monkeypatch.setattr(text_cells, "_installation_folders", lambda: [tmp_path])
    monkeypatch.syspath_prepend(str(tmp_path))
    _forget_faker(monkeypatch)
    assert text_cells.require_faker(PIN).VERSION == PIN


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


def _cell_refused(row: int, said: str, length: Any = None) -> None:
    named = f"FLX-3424: .*'reader' column 'full_name' row {row} .*{said}"
    with pytest.raises(FluxError, match=named):
        _written(MIXED, length=length)


def test_a_value_longer_than_its_column_is_refused_by_row_and_never_cut() -> None:
    values = _written(MIXED)
    longest = max(map(len, values))
    row = next(index for index, value in enumerate(values) if len(value) == longest)
    _cell_refused(row, f"{longest} characters.*{longest - 1}", length=longest - 1)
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
    _cell_refused(0, said)


def test_a_value_is_written_in_nfc(monkeypatch: Any) -> None:
    from faker.providers.person import Provider

    monkeypatch.setattr(Provider, "name", lambda self: "Zoe\u0308")
    assert _written(MIXED, range(1)) == ("Zo\u00eb",)


@pytest.mark.parametrize(
    ("declared", "length"),
    [
        ("STRING", None),
        ("varchar", None),
        ("varchar(max)", None),
        ("varchar(40)", 40),
        ("VARCHAR2( 40 CHAR )", 40),
        ("varchar(00000000000000000040)", 40),
        (f"varchar({'9' * 5000})", None),
    ],
)
def test_a_length_is_read_as_its_type_states_it(declared: str, length: Any) -> None:
    column = CompiledColumn("full_name", parse_logical_type("STRING"), True, declared)
    assert text_cells._length_of(column) == length


@pytest.mark.parametrize(
    "declared",
    [
        *(f"varchar({stated})" for stated in ("0", "10 byte", "10, 2", "ten", "\u0661\u0660")),
        "char",
        "NCHAR",
        "character()",
    ],
)
def test_a_length_that_could_not_be_held_is_refused(declared: str) -> None:
    column = CompiledColumn("full_name", parse_logical_type("STRING"), True, declared)
    with pytest.raises(
        FluxError, match="FLX-3105.*'full_name'.*not given as a whole number of characters"
    ):
        text_cells.refuse_text_column("reader", column, ColumnStatistics("full_name"), False)
