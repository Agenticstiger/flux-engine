# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A run ends the plugin workers it started when it returns or raises, not when they are collected."""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any, Dict

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.core.grades import Pattern
from flux_engine.generators import loading
from flux_engine.seam.generators import GeneratorDeclaration
from flux_engine.stages import pipeline

from ..conftest import EXPOSE, make_distribution
from .conftest import request

pytestmark = pytest.mark.integration

_PLUGIN = """
class Generator:
    def statement(self, request):
        return {"grade": "P5"}

    def generate(self, request, start, stop):
        return []


def factory(options):
    return Generator()
"""


def _declaration() -> GeneratorDeclaration:
    return GeneratorDeclaration(
        expose_id=EXPOSE,
        plugin="learned",
        distribution="fxgen-plugin",
        version="1.0",
        grade=Pattern.P5,
        reproducibility="bytes",
    )


def _load(site: Path) -> Dict[str, Any]:
    return loading.load_declared(
        [_declaration()], ["learned"], generator_path=site, forbidden_roots=[]
    )


def _refused_as_closed(generator: Any) -> None:
    with pytest.raises(FluxError) as refused:
        generator.statement(request())
    assert refused.value.code.code == "FLX-3127"


def test_a_worker_loaded_inside_a_closing_call_is_open_inside_and_closed_after_it(
    site: Path,
) -> None:
    make_distribution(site, plugin_source=_PLUGIN)
    inside: Dict[str, Any] = {}

    @loading.closes_workers
    def run() -> Dict[str, Any]:
        loaded = _load(site)
        inside["statement"] = loaded[EXPOSE].plugin.statement(request())
        return loaded

    loaded = run()
    assert set(loaded) == {EXPOSE}
    assert inside["statement"] == {"grade": "P5"}
    _refused_as_closed(loaded[EXPOSE].plugin)


def test_a_worker_is_closed_when_the_closing_call_raises(site: Path) -> None:
    make_distribution(site, plugin_source=_PLUGIN)
    kept: Dict[str, Any] = {}

    @loading.closes_workers
    def run() -> None:
        kept.update(_load(site))
        raise RuntimeError("the run failed")

    with pytest.raises(RuntimeError, match="the run failed"):
        run()
    _refused_as_closed(kept[EXPOSE].plugin)


def test_a_worker_loaded_outside_a_closing_call_stays_open(site: Path) -> None:
    make_distribution(site, plugin_source=_PLUGIN)
    loaded = _load(site)
    try:
        assert loaded[EXPOSE].plugin.statement(request()) == {"grade": "P5"}
    finally:
        loaded[EXPOSE].plugin.close()


def test_a_closing_call_keeps_the_name_and_signature_of_what_it_wraps() -> None:
    @loading.closes_workers
    def run(first: int, *, second: int = 2) -> int:
        """Adds."""
        return first + second

    assert run(1, second=3) == 4
    assert run.__name__ == "run" and run.__doc__ == "Adds."
    assert list(inspect.signature(run).parameters) == ["first", "second"]


def test_the_pipeline_s_execute_closes_the_workers_it_starts() -> None:
    assert hasattr(pipeline.execute, "__wrapped__")
    assert pipeline.execute.__name__ == "execute"
