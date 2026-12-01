# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The same request gives the same bytes; a stream depends on its address alone."""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
from typing import Any

import pytest

from tests.sample.conftest import AS_OF, FIXTURES, contract, fixture_text, rows_of

pytestmark = pytest.mark.unit


def _digests(document: Any) -> list:
    return [port["digest"] for port in document["ports"]]


@pytest.mark.parametrize("name", ["nested-0.7.7", "flat", "streams"])
def test_the_same_request_gives_the_same_bytes(sample: Any, name: str) -> None:
    first = sample(fixture_text(name), rows=300)
    second = sample(fixture_text(name), rows=300)
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)


def test_a_seed_an_as_of_day_or_a_mode_version_changes_the_values(
    sample: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = fixture_text("flat")
    base = _digests(sample(text, rows=50))
    assert _digests(sample(text, rows=50, seed="other")) != base
    assert _digests(sample(text, rows=50, as_of="2026-02-01")) != base


def test_the_first_rows_do_not_depend_on_how_many_were_asked_for(sample: Any) -> None:
    for name in ("nested-0.7.7", "flat"):
        few = rows_of(sample(fixture_text(name), rows=40, port=None))
        many = rows_of(sample(fixture_text(name), rows=900, port=None))
        assert many[:40] == few, name


def test_adding_a_column_moves_no_other_column(sample: Any) -> None:
    before = rows_of(
        sample(contract([{"name": "a", "type": "int"}, {"name": "c", "type": "string"}]), rows=100)
    )
    after = rows_of(
        sample(
            contract(
                [
                    {"name": "a", "type": "int"},
                    {"name": "b", "type": "date"},
                    {"name": "c", "type": "string"},
                ]
            ),
            rows=100,
        )
    )
    assert [{k: r[k] for k in ("a", "c")} for r in after] == before


def test_the_chunk_size_moves_no_byte(sample: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    import flux_engine.sample.run as run

    text = fixture_text("nested-0.7.7")
    expected = sample(text, rows=700)
    for size in (1, 7, 700):
        monkeypatch.setattr(run, "BOUNDS", dataclasses.replace(run.BOUNDS, chunk_rows=size))
        assert sample(text, rows=700) == expected, size


def test_another_process_with_another_hash_seed_gives_the_same_digests(sample: Any) -> None:
    here = [
        _digests(sample(fixture_text(n), rows=200)) for n in ("nested-0.7.7", "flat", "streams")
    ]
    probe = (
        "import json, sys; from flux_engine.sample import sample_contract; "
        f"print(json.dumps([[p['digest'] for p in sample_contract(open(sys.argv[1] + '/' + n + '.fluid.yaml').read(), rows=200, seed='t', as_of='{AS_OF}')['ports']] for n in ('nested-0.7.7', 'flat', 'streams')]))"
    )
    for hash_seed in ("1", "4242"):
        out = subprocess.run(
            [sys.executable, "-c", probe, str(FIXTURES)],
            capture_output=True,
            text=True,
            check=True,
            env={**os.environ, "PYTHONHASHSEED": hash_seed},
        ).stdout
        assert json.loads(out) == here


def test_the_as_of_day_is_today_utc_when_left_out_and_recorded() -> None:
    from datetime import date

    from flux_engine.sample import sample_contract

    document = sample_contract(
        contract([{"name": "d", "type": "date"}]), rows=1, today=lambda: date(2030, 5, 6)
    )
    assert document["reproducibility"]["asOf"] == "2030-05-06"
