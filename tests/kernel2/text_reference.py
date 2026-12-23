# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The executable reference for KERNEL-SPEC-2 section 6.5: a text cell's stream and its random source.

Written from the specification beside :mod:`tests.kernel2.reference`, whose Philox, key and integer
draws it uses, and from no engine code. It generates ``tests/vectors/text-vectors.json``, and the
engine is held to that file. Running this module writes the file.
"""

from __future__ import annotations

import hashlib
import json
import sys
import unicodedata
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence, Tuple

from . import reference as k2

FAKER = "40.54.0"
PATH = Path(__file__).resolve().parents[1] / "vectors" / "text-vectors.json"
SEAM, SEED = bytes.fromhex("ab" * 32), 7
SIM, EXPOSE, COLUMN = "sim-library", "reader", "full_name"
#: The rows whose values each pair's digest covers.
ROWS = 16
#: Pairs whose first values are written out, for a reader.
SHOWN = (
    ("name", "en_GB"),
    ("name", "ja_JP"),
    ("street_address", "de_DE"),
    ("company", "fr_FR"),
    ("safe_email", "en_US"),
    ("phone_number", "pl_PL"),
    ("text", "la"),
    ("first_name", "ta_IN"),
)
MIXED = {"de_DE": "0.3", "en_GB": "0.7"}


def cell_path(row: int, column: str = COLUMN) -> Tuple[Any, ...]:
    rule = json.dumps(["text", column], separators=(",", ":"), ensure_ascii=False)
    return ("sim", SIM, "gen", EXPOSE, "row", row, "rule", rule)


class ReferenceRandom:
    """The methods Faker's allowed formatters call, each value from the cell's next position."""

    def __init__(self, root: bytes, path: Sequence[Any]) -> None:
        self.root, self.path, self.position = root, path, 1

    def _draw(self) -> int:
        self.position += 1
        return self.position - 1

    def _u53(self) -> int:
        return k2.uniform53(k2.block(self.root, self.path, self._draw())[0])

    def _bounded(self, count: int) -> int:
        return k2.bounded_draw(self.root, self.path, self._draw(), count)

    def random(self) -> float:
        return self._u53() / 2**53

    def getrandbits(self, bits: int) -> int:
        words = k2.block(self.root, self.path, self._draw())
        whole = (words[0] << 192) | (words[1] << 128) | (words[2] << 64) | words[3]
        return whole >> (256 - bits)

    def randrange(self, start: int, stop: Any = None, step: int = 1) -> int:
        if stop is None:
            start, stop = 0, start
        return start + step * self._bounded(len(range(start, stop, step)))

    def randint(self, low: int, high: int) -> int:
        return low + self._bounded(high - low + 1)

    def choice(self, items: Any) -> Any:
        return items[self._bounded(len(items))]

    def choices(self, items: Any, weights: Any = None, *, k: int = 1) -> List[Any]:
        return [self._weighted(items, weights) for _ in range(k)]

    def _weighted(self, items: Any, weights: Any) -> Any:
        if weights is None:
            return self.choice(items)
        point = Fraction(self._u53(), 2**53) * sum(Fraction(weight) for weight in weights)
        running = Fraction(0)
        for item, weight in zip(items, weights, strict=True):
            running += Fraction(weight)
            if running > point:
                return item
        raise AssertionError("the last running sum is the total, which exceeds every point")


_HELD: Dict[str, Any] = {}


def text_of(root: bytes, row: int, formatter: str, locales: Mapping[str, str]) -> str:
    """The text of one cell, in NFC."""
    from faker.factory import Factory

    path = cell_path(row)
    if len(locales) == 1:
        (locale,) = locales
    else:
        shares = {name: Decimal(share) for name, share in locales.items()}
        locale = k2.categorical(k2.uniform53(k2.block(root, path, 0)[0]), shares)
    if locale not in _HELD:
        _HELD[locale] = Factory.create(locale)
    _HELD[locale].random = ReferenceRandom(root, path)
    return unicodedata.normalize("NFC", getattr(_HELD[locale], formatter)())


def digest_of(values: Sequence[str]) -> str:
    """The first 16 hex digits of the sha256 of *values*, each followed by a NUL."""
    joined = b"".join(value.encode("utf-8") + b"\x00" for value in values)
    return hashlib.sha256(joined).hexdigest()[:16]


def _stream(root: bytes) -> Dict[str, Any]:
    label, _ordinals = k2.split_path(cell_path(0))
    return {
        "path": list(cell_path(0)),
        "keyLabel": label.decode("utf-8"),
        "key": [f"{word:016x}" for word in k2.stream_key(root, cell_path(0))],
        "blocks": [
            {
                "row": row,
                "position": position,
                "counter": list(k2.counter(cell_path(row), position)),
                "block": [f"{word:016x}" for word in k2.block(root, cell_path(row), position)],
            }
            for row, position in ((0, 0), (0, 1), (0, 2), (41, 1), (41, 257))
        ],
    }


def _source(root: bytes) -> List[Dict[str, Any]]:
    """One call of each method, in order, on the stream of row 41."""
    source = ReferenceRandom(root, cell_path(41))
    weights = [0.1, 0.2, 0.7]
    return [
        {"call": "random", "args": [], "value": source.random().hex()},
        {"call": "getrandbits", "args": [256], "value": str(source.getrandbits(256))},
        {"call": "getrandbits", "args": [9], "value": str(source.getrandbits(9))},
        {"call": "randrange", "args": [10, 40, 7], "value": source.randrange(10, 40, 7)},
        {"call": "randint", "args": [3, 9], "value": source.randint(3, 9)},
        {"call": "choice", "args": ["abcde"], "value": source.choice("abcde")},
        {"call": "choices", "args": ["abcde"], "k": 3, "value": source.choices("abcde", k=3)},
        {
            "call": "choices",
            "args": ["abc", weights],
            "k": 8,
            "value": source.choices("abc", weights, k=8),
        },
        {"call": "random", "args": [], "value": source.random().hex()},
    ]


def vectors() -> Dict[str, Any]:
    from flux_engine.seam.text import FORMATTERS, allowed_locales

    root = k2.root(SEAM, SEED)
    pairs = {
        formatter: {
            locale: [text_of(root, row, formatter, {locale: "1"}) for row in range(ROWS)]
            for locale in allowed_locales(formatter)
        }
        for formatter in FORMATTERS
    }
    return {
        "specification": "KERNEL-SPEC-2 section 6.5",
        "faker": FAKER,
        "table": "text/1",
        "seam": SEAM.hex(),
        "seed": SEED,
        "stream": _stream(root),
        "randomSource": {"row": 41, "calls": _source(root)},
        "mixed": {
            "formatter": "name",
            "locales": MIXED,
            "values": [text_of(root, row, "name", MIXED) for row in range(12)],
        },
        "values": [
            {"formatter": formatter, "locale": locale, "values": pairs[formatter][locale][:3]}
            for formatter, locale in SHOWN
        ],
        "digests": {
            "rows": ROWS,
            "pairs": {
                formatter: {locale: digest_of(values) for locale, values in by_locale.items()}
                for formatter, by_locale in pairs.items()
            },
        },
    }


def render(document: Mapping[str, Any]) -> str:
    return json.dumps(document, indent=1, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    PATH.write_text(render(vectors()), encoding="utf-8")
    sys.stdout.write(f"wrote {PATH}\n")
