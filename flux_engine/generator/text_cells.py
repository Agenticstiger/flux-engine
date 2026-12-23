# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Text cells written by a pinned Faker (ADR 0030 sections 5 and 6, KERNEL-SPEC-2 section 6.5).

A column the Simulation lists under ``text`` (:mod:`flux_engine.seam.text`) takes each value from
one Faker call. The call's draws come from the cell's own rule stream, ``("rule", R)`` with ``R``
the canonical JSON of ``["text", <column>]``: position 0 picks the locale when there are two or
more, and positions from 1 serve Faker (:class:`~flux_engine.generator.text_random.TextRandom`). So
a cell depends on its row and nothing else, and any ``--jobs`` or ``--shard`` gives the same bytes.

**The pin** (:func:`require_faker`). Faker's values change between patch releases, so a bundle
names its version, and a run under another one is refused (``FLX-3423``). The installed
distribution must lie in one of the interpreter's installation directories, it and the module must
both give the pinned version, and the module must be the one the distribution's ``RECORD`` lists: a
package named ``faker`` in the current directory is refused before it is run.

**A value** is written in NFC, as every string of a row is. One that is no string, that holds a lone
surrogate or that is longer than its column is refused by row (``FLX-3424``) and never repaired.

Only the module-level ``random`` of the interpreter is out of reach here: patching it would reach
the program that embeds the engine. The table of formatters and locales is the guard.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import importlib.util
import re
import site
import sysconfig
import threading
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional

from flux_engine.core import kernel2
from flux_engine.core.canonical import nfc
from flux_engine.core.errors import FluxError, register
from flux_engine.core.kernel2 import CounterStream, Key
from flux_engine.core.rng import bernoulli, categorical
from flux_engine.core.seedtree import FLX_2202, SeedTreeRoot
from flux_engine.generator.families import is_identifier
from flux_engine.generator.paths import CellStreams, column_rule_text
from flux_engine.generator.statistics import ColumnStatistics
from flux_engine.generator.text_random import TextRandom, TextRefused
from flux_engine.seam.contract import CompiledColumn, CompiledExpose, LogicalKind
from flux_engine.seam.coverage import printable
from flux_engine.seam.text import TEXT_KEY, TextColumn
from flux_stats.fidelity import split_type_params

if TYPE_CHECKING:
    import numpy as np

    from flux_engine.generator.rows import ColumnPlan

__all__ = [
    "FLX_3423",
    "FLX_3424",
    "TABLE_FAKER",
    "TextWriter",
    "clear_memos",
    "refuse_text_column",
    "refuse_text_set_elsewhere",
    "require_faker",
    "text_cell",
    "text_values",
    "writer_of",
]

FLX_3423 = register(
    "FLX-3423",
    "the pinned Faker is not the one installed",
    "A Simulation with a `text` block names the exact Faker version it was written for, because "
    "Faker's values change between patch releases. `validate`, `plan`, `apply`, `replay`, "
    "`verify` and the `clone` commands that draw rows refuse to run when Faker is not installed, when the installed distribution or the "
    "module it loads is another version, when the module cannot be imported, or when it is not a "
    "file its distribution installed in this interpreter's own installation directories. The "
    "message says which. Install the pinned one with "
    "`pip install 'flux-sim-engine[text]'`. The engine's table of formatters and locales was "
    "checked on one Faker version, so a bundle that pins another is refused with this code too: "
    "run it with an engine release whose `[text]` extra installs that version.",
)

FLX_3424 = register(
    "FLX-3424",
    "a text cell cannot be written",
    "A column listed under `text` takes each value from one call of a Faker formatter, and nothing "
    "of a value is repaired. The message names the expose, the column, the row, the formatter and "
    "the locale. A value longer than the length its column's type declares needs a longer type in "
    "the contract, or a formatter with shorter values; a clone draws rows that no plan saw, so it can "
    "meet such a value at a later tick. A call the engine's random source gives no "
    "value to, more than 4,096 draws for one cell, or a value that is no text means that the "
    "installed Faker is not the one the engine's table was checked on: install the pinned one "
    "again, and report it if the refusal stays.",
)

#: The Faker version the engine's table of formatters and locales was made and checked on.
TABLE_FAKER = "40.54.0"

_INSTALL = "pip install 'flux-sim-engine[text]'"


def _pin_refused(pin: str, why: str) -> FluxError:
    return FluxError(
        FLX_3423, f"the bundle's text is written for Faker {printable(pin)}, and {why} ({_INSTALL})"
    )


def _installation_folders() -> List[Path]:
    """Where this interpreter installs packages: ``purelib``, ``platlib`` and an enabled user site."""
    folders = [Path(sysconfig.get_path("purelib")), Path(sysconfig.get_path("platlib"))]
    if site.ENABLE_USER_SITE:
        folders.append(Path(site.getusersitepackages()))
    return folders


def _is_same_folder(one: Path, other: Path) -> bool:
    """Whether both name one folder on disk, whatever links lead to it."""
    try:
        return one.samefile(other)
    except (OSError, ValueError):
        return False


def _checked_package(pin: str) -> Path:
    """The folder of the installed Faker's package, checked and nothing of it run, or ``FLX-3423``.

    The rule of ADR 0032 section 3: the metadata lies in one of this interpreter's installation
    directories, the package Python would import is the one beside it, and its ``RECORD`` lists the
    module. A ``faker`` in the current directory is refused, with or without metadata of its own.
    Folders are compared and never files: a link farm links files, and an import reads the folder.
    """
    try:
        dist = importlib.metadata.distribution("faker")
    except importlib.metadata.PackageNotFoundError as error:
        raise _pin_refused(pin, "Faker is not installed") from error
    try:
        version = dist.version
    except (OSError, ValueError):
        version = None
    if version is None:  # no METADATA, or one that names no version
        raise _pin_refused(pin, "the metadata of the installed Faker cannot be read")
    if version != pin:
        raise _pin_refused(pin, f"Faker {printable(version[:40])} is installed")
    holding = Path(str(dist.locate_file("")))
    if not any(_is_same_folder(holding, folder) for folder in _installation_folders()):
        raise _pin_refused(
            pin,
            f"its metadata lies in {printable(str(holding))}, outside this interpreter's own "
            "installation folders; add --ignore-installed to install it there",
        )
    try:
        spec = importlib.util.find_spec("faker")
    except (ImportError, ValueError):  # a stand-in module that some program put in its place
        spec = None
    package = None if spec is None or spec.origin is None else Path(spec.origin).parent
    if package is None or not _is_same_folder(package, holding / "faker"):
        raise _pin_refused(pin, "the module `faker` python finds is not the installed one")
    try:
        record = dist.read_text("RECORD") or ""
    except (OSError, ValueError):
        record = ""
    # An editable install, or a distribution with no RECORD, lists no such file.
    if not any(line.startswith("faker/__init__.py,") for line in record.splitlines()):
        raise _pin_refused(pin, "the module `faker` python finds is not listed in its RECORD")
    return package


@lru_cache(maxsize=1)
def _checked_module(pin: str) -> Any:
    package = _checked_package(pin)
    try:
        module = importlib.import_module("faker")
        importlib.import_module("faker.factory")
    except Exception as error:  # noqa: BLE001 (a broken install is refused by name)
        raise _pin_refused(pin, f"it cannot be imported ({type(error).__name__})") from error
    if not _is_same_folder(Path(getattr(module, "__file__", None) or "").parent, package):
        raise _pin_refused(pin, "the module `faker` this process loaded is not the installed one")
    return module


def require_faker(pin: str) -> Any:
    """Faker's module at exactly version *pin*, or ``FLX-3423``. Nothing of it runs unchecked."""
    if pin != TABLE_FAKER:
        raise _pin_refused(
            pin, f"this engine writes text with Faker {TABLE_FAKER} and with no other version"
        )
    module = _checked_module(pin)
    version = str(getattr(module, "VERSION", None))
    if version != pin:
        raise _pin_refused(pin, f"the module `faker` says it is version {printable(version)}")
    return module


class _Generators(threading.local):
    """This thread's Faker generators, one for each locale, and the random source they share."""

    def __init__(self) -> None:
        self.source = TextRandom()
        self.held: Dict[str, Any] = {}

    def formatter(self, locale: str, name: str) -> Any:
        generator = self.held.get(locale)
        if generator is None:
            generator = importlib.import_module("faker.factory").Factory.create(locale)
            generator.random = self.source
            self.held[locale] = generator
        return getattr(generator, name)


_GENERATORS = _Generators()


@dataclass(frozen=True)
class TextWriter:
    """Writes the cells of one text column, each from its row's own stream."""

    expose_id: str
    column: str
    key: Key
    text: TextColumn
    #: The most characters the column's type allows, or ``None``.
    length: Optional[int]

    def value_at(self, row: int) -> str:
        """The text of *row*, checked, or ``FLX-3424`` naming the row."""
        locale = self.text.locales[0][0]
        if len(self.text.locales) > 1:
            locale = categorical(CounterStream(self.key, (row, 0)), dict(self.text.locales))
        _GENERATORS.source.seat(self.key, row)
        try:
            value = _GENERATORS.formatter(locale, self.text.formatter)()
        except TextRefused as refused:
            raise self._refused(row, locale, str(refused)) from refused
        except Exception as error:  # noqa: BLE001 (Faker's own failure is the cell's refusal)
            raise self._refused(row, locale, f"Faker raised {type(error).__name__}") from error
        why = self._why_not(value)
        if why is not None:
            raise self._refused(row, locale, why)
        return nfc(value)

    def _why_not(self, value: Any) -> Optional[str]:
        if not isinstance(value, str):
            return f"the value is a {type(value).__name__} and no text"
        if any("\ud800" <= character <= "\udfff" for character in value):
            return "the value holds a lone surrogate, which no UTF-8 text does"
        size = len(nfc(value))
        if self.length is not None and size > self.length:
            return f"the value has {size} characters, and the column's type allows {self.length}"
        return None

    def _refused(self, row: int, locale: str, why: str) -> FluxError:
        return FluxError(
            FLX_3424,
            f"expose {self.expose_id!r} column {self.column!r} row {row} "
            f"(formatter {self.text.formatter}, locale {locale}): {why}",
        )


def writer_of(
    streams: CellStreams, column: str, text: TextColumn, length: Optional[int]
) -> TextWriter:
    """The writer of *column*'s cells over a pass's *streams*, its Faker checked."""
    require_faker(text.faker)
    key = streams.rule_key(column_rule_text("text", column))[1]
    return TextWriter(streams._expose_id, column, key, text, length)


def _streams_of(plan: "ColumnPlan", source: Any, sim_id: str, expose_id: str) -> CellStreams:
    """*source* when it is the pass's own streams, or streams over its root, which text needs."""
    if isinstance(source, CellStreams):
        return source
    root = getattr(source, "root", None)
    if not isinstance(root, SeedTreeRoot):
        raise FluxError(FLX_2202, f"{plan.column.name}: text is drawn over the run's root")
    return CellStreams(root, sim_id, expose_id)


#: How a type states its length in characters: ``varchar(40)`` or ``varchar(40 char)``.
_LENGTH = re.compile(r"0*([1-9][0-9]*)(?:\s+char)?")
#: Types that SQL reads as one character when they state no length.
_ONE_CHARACTER = frozenset({"char", "nchar", "character"})
#: A length of more digits than this bounds nothing, and python refuses to read a very long number.
_MOST_LENGTH_DIGITS = 18


def _length_of(column: CompiledColumn) -> Optional[int]:
    """The most characters *column*'s type allows, ``None`` when it states none; ``ValueError`` for another form."""
    name, parameters = split_type_params(column.declared_type.strip().lower())
    if parameters is None or parameters.strip() in ("", "max"):
        if name.strip() in _ONE_CHARACTER:
            raise ValueError(name)
        return None
    found = _LENGTH.fullmatch(parameters.strip())
    if found is None:
        raise ValueError(parameters)
    digits = found.group(1)
    return int(digits) if len(digits) <= _MOST_LENGTH_DIGITS else None


def _writer(plan: "ColumnPlan", streams: CellStreams) -> TextWriter:
    assert plan.column.text is not None
    return writer_of(streams, plan.column.name, plan.column.text, _length_of(plan.column))


def text_cell(plan: "ColumnPlan", source: Any, sim_id: str, expose_id: str, row: int) -> Any:
    """The cell of *plan*'s text column at *row*: NULL by its own cell's draw 0, or its text."""
    streams = _streams_of(plan, source, sim_id, expose_id)
    fraction = plan.statistics.null_fraction
    if fraction is not None and bernoulli(streams.stream_at(row, plan.column.name), fraction):
        return None
    return _writer(plan, streams).value_at(row)


def text_values(plan: "ColumnPlan", streams: CellStreams, rows: "np.ndarray") -> List[Any]:
    """:func:`text_cell` of each of *rows*, the NULL draws as one array."""
    writer = _writer(plan, streams)
    fraction = plan.statistics.null_fraction
    if fraction is None:
        return [writer.value_at(row) for row in rows.tolist()]
    draws = kernel2.column_uniform53(streams.column_key(plan.column.name), rows, 0)
    return [
        None if null else writer.value_at(row)
        for row, null in zip(
            rows.tolist(), kernel2.column_bernoulli(draws, fraction).tolist(), strict=True
        )
    ]


def _refuse(expose_id: str, column: str, reason: str) -> FluxError:
    from flux_engine.seam.resolve import FLX_3105

    return FluxError(
        FLX_3105, f"{TEXT_KEY} lists the column {column!r} of {expose_id!r}, which {reason}"
    )


def refuse_text_column(
    expose_id: str, column: CompiledColumn, declared: ColumnStatistics, draws: bool
) -> None:
    """Refuse (``FLX-3105``) a text column by its own declarations: its type, its key, its statistics.

    *draws* says its statistics declare a draw. Text takes the place of a draw, so a column that
    declares one is refused and neither is left out in silence. A ``nullFraction`` may stand.
    """
    if column.logical_type.kind is not LogicalKind.STRING:
        raise _refuse(expose_id, column.name, f"is {column.type_name}; a text column is a string")
    if is_identifier(column, declared):
        raise _refuse(expose_id, column.name, "is an identifier, whose values the engine derives")
    if column.enum_values:
        raise _refuse(expose_id, column.name, "names its values in its type; declare its levels")
    try:
        _length_of(column)
    except ValueError as error:
        raise _refuse(
            expose_id,
            column.name,
            f"has the type {printable(column.declared_type[:60])!r}, whose length is not given as a "
            "whole number of characters, so nothing would hold a text to it; write varchar(40) or varchar(40 char)",
        ) from error
    others = (declared.max_cardinality, declared.family, declared.allocation)
    if draws or declared.identifier_length is not None or any(item is not None for item in others):
        raise _refuse(
            expose_id,
            column.name,
            f"declares statistics under fidelity.columns[{column.name!r}]; text takes the place of "
            "a draw, so only a nullFraction may stand beside it. Take the others out, and their "
            "entries under parameters",
        )


def refuse_text_set_elsewhere(
    expose: CompiledExpose, elsewhere: Mapping[str, str], *, counter_based: bool
) -> None:
    """Refuse (``FLX-3105``) a text column something else sets, or a run on kernel 0.1.0.

    *elsewhere* gives, by column, what sets it.
    """
    for column in expose.columns:
        if column.text is None:
            continue
        if not counter_based:
            raise _refuse(
                expose.expose_id,
                column.name,
                "kernel 0.2.0 generates; this run is on kernel 0.1.0",
            )
        if nfc(column.name) in elsewhere:
            raise _refuse(expose.expose_id, column.name, f"is {elsewhere[nfc(column.name)]}")


def clear_memos() -> None:
    """Forget the checked module and this thread's generators."""
    _checked_module.cache_clear()
    _GENERATORS.held.clear()
