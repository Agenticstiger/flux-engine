# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Rebuild the text table from the pinned Faker: which formatters each locale may use, and why not.

``flux_engine.seam.text`` holds the table ``text/1`` as data, because the engine reads a bundle
without Faker. This module makes the same table by running every formatter under every locale, and
:mod:`tests.generator.test_text_table` holds the two to each other. A new Faker pin therefore shows
each pair it adds or takes away, with the reason, before the data can be changed to match.

A pair is left out for the first of these that holds:

* ``missing``: Faker has no such formatter under the locale. The Philippine phone providers name
  their methods another way.
* ``refused``: it calls a method of ``random`` that a text cell's stream does not define, such as
  ``sample`` or ``uniform``. The Chilean names and the Chilean and Philippine companies, and the
  ``url`` made from them, draw words without replacement. The user names of ``az_AZ``, ``bg_BG``,
  ``mk_MK`` and ``ru_RU``, and the ``safe_email`` made from them, may hold a year, which Faker draws
  between 1970 and the clock's own time, so they would also change from day to day.
* ``empty``: every value is an empty string. Many locales list no name prefix or no suffix, and a
  column of empty strings is no text.
* ``template``: a value still holds ``{{`` or ``}}``. The ``fil_PH`` and ``tl_PH`` catch phrases return
  the pattern they should be written from.
* ``garbled``: a value holds UTF-8 that was once decoded as Latin-1, such as ``CÃ´te d'Ivoire``. Ten
  locales' lists of countries hold two such names.
* ``renamed``: Faker warns, when it loads the locale, that another has taken its place. The warning
  would reach a run's output, or stop it where warnings are errors.
* ``unstable``: its values move with ``PYTHONHASHSEED``, so two processes disagree. ``it_IT`` builds
  its list of cities from a set.

Run it to print the table as JSON: ``python -m tests.generator.text_table``.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
import subprocess
import sys
import warnings
from pathlib import Path
from typing import Any, Dict, Tuple

from flux_engine.generator.text_random import TextRandom
from flux_engine.seam.text import FORMATTERS

#: How many values of each pair are drawn. The rarest refused call showed within the first 60.
ROWS = 400

MISSING, REFUSED, EMPTY, TEMPLATE, GARBLED, RENAMED, UNSTABLE = REASONS = (
    "missing",
    "refused",
    "empty",
    "template",
    "garbled",
    "renamed",
    "unstable",
)
ROOT = Path(__file__).resolve().parents[2]
#: The two characters that the two bytes of an accented Latin letter become when each is read alone.
_GARBLED = re.compile("[\u00c2\u00c3][\u0080-\u00bf]")


class Refused(Exception):
    """A formatter called a method a text cell's stream does not define."""


class _Watched(random.Random):
    """The interpreter's own generator, with every method the cell's stream lacks refusing."""


def _refusing(name: str) -> Any:
    def refused(*_args: Any, **_kwargs: Any) -> Any:
        raise Refused(name)

    return refused


for _name in dir(random.Random):
    # `seed` starts the watched generator, and a leading underscore marks Random's own workings.
    if not _name.startswith("_") and _name != "seed" and _name not in vars(TextRandom):
        setattr(_Watched, _name, _refusing(_name))


def probe(generator: Any, formatter: str) -> str:
    """A digest of the pair's first :data:`ROWS` values, or the reason it is left out."""
    if not hasattr(generator, formatter):
        return MISSING
    digest, filled = hashlib.sha256(), False
    for row in range(ROWS):
        generator.random = _Watched(row)
        try:
            value = getattr(generator, formatter)()
        except Refused:
            return REFUSED
        if "{{" in value or "}}" in value:
            return TEMPLATE
        if _GARBLED.search(value):
            return GARBLED
        filled = filled or bool(value.strip())
        digest.update(value.encode("utf-8") + b"\x00")
    return digest.hexdigest() if filled else EMPTY


def probe_all() -> Dict[str, Dict[str, str]]:
    """:func:`probe` of every formatter under every locale of the installed Faker."""
    from faker.config import AVAILABLE_LOCALES
    from faker.factory import Factory

    found: Dict[str, Dict[str, str]] = {formatter: {} for formatter in FORMATTERS}
    for locale in sorted(AVAILABLE_LOCALES):
        with warnings.catch_warnings(record=True) as warned:
            warnings.simplefilter("always")
            generator = Factory.create(locale)
        for formatter in FORMATTERS:
            found[formatter][locale] = RENAMED if warned else probe(generator, formatter)
    return found


def rebuilt() -> Tuple[Tuple[str, ...], Dict[str, Dict[str, str]]]:
    """The locales of the installed Faker, and each pair left out with its reason.

    Drawn in two fresh interpreters, one under each of two hash seeds.
    """
    running = [
        subprocess.Popen(
            [sys.executable, "-m", "tests.generator.text_table", "--probe"],
            cwd=ROOT,
            env={**os.environ, "PYTHONHASHSEED": seed, "PYTHONPATH": str(ROOT)},
            stdout=subprocess.PIPE,
            text=True,
        )
        for seed in ("0", "1")
    ]
    texts = [process.communicate()[0] for process in running]
    if any(process.returncode for process in running):
        raise RuntimeError("a probe of the installed Faker failed")
    first, second = (json.loads(text) for text in texts)
    left_out: Dict[str, Dict[str, str]] = {}
    for formatter, by_locale in first.items():
        for locale, held in by_locale.items():
            reason = held if held in REASONS else None
            if held != second[formatter][locale]:
                reason = UNSTABLE
            if reason is not None:
                left_out.setdefault(formatter, {})[locale] = reason
    return tuple(first[FORMATTERS[0]]), left_out


if __name__ == "__main__":
    if sys.argv[1:] == ["--probe"]:
        sys.stdout.write(json.dumps(probe_all()))
    else:
        locales, reasons = rebuilt()
        sys.stdout.write(json.dumps({"locales": locales, "leftOut": reasons}, indent=1) + "\n")
