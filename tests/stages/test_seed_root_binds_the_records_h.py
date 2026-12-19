# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The seed root of a run is derived from the same ``H`` the fidelity record binds.

``H`` is the digest of an emit's contract, its emit entry, its extension block and its columns. The
fidelity record binds it (``record.H``), and the ship gate recomputes it. The run's seed root is derived
from the per-emit ``H`` digests too (KERNEL-SPEC section 3). These tests read both from one run and hold
them to one number, for one emit, for several, and at a scale, so a change that fed the root another
digest would fail here and not only in a golden.

The one exception is by design: a run asked to draw on another bundle's draws (``common_draws_of``, which
``calibrate --fit`` uses so that its candidates are compared on the same rows) derives its root from that
bundle's ``H`` while its record still binds its own.
"""

from __future__ import annotations

import hashlib
import shutil
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Optional

import pytest

from flux_engine.core.kernels import KERNEL_V1, KERNEL_V2
from flux_engine.core.seedtree import derive_root, seam_bytes
from flux_engine.stages import pipeline
from tests.bundles import edit_simulation

from .conftest import FIXTURE_BUNDLE, REPO_ROOT

pytestmark = pytest.mark.integration

NAMESPACE = "com.agentics.flux/1"
RELATED_STAR = REPO_ROOT / "tests" / "fixtures" / "related-star"


def _hs(result: pipeline.PipelineResult) -> list[str]:
    """The ``H`` of every emit the run seeded from, in ``emits[]`` order (the run's own)."""
    return [outcome.digests.h.value for outcome in (*result.emits, *result.hidden_emits)]


def _root_of(result: pipeline.PipelineResult, digests: list[str]) -> str:
    return derive_root(
        seam_bytes(digests), result.seed, seed_tree_version=result.root.seed_tree_version
    ).hex


def _copy(source: Path, target: Path) -> Path:
    shutil.copytree(source, target)
    return target


@pytest.mark.parametrize("kernel", [KERNEL_V1, KERNEL_V2], ids=["kernel-0.1.0", "kernel-0.2.0"])
def test_the_root_of_a_run_with_one_emit_is_derived_from_the_h_its_record_binds(kernel) -> None:
    result = pipeline.execute(FIXTURE_BUNDLE, kernel=kernel)
    (outcome,) = result.emits
    assert outcome.compiled_fidelity is not None, "the fixture declares a fidelity block"
    record_h = outcome.compiled_fidelity.h.value
    assert outcome.digests.h.value == record_h
    # One emit: its own 32 bytes seed the root, folded through no second digest.
    assert result.root.seam_bytes == bytes.fromhex(record_h.removeprefix("sha256:"))
    assert result.root.hex == _root_of(result, [record_h])


def test_the_root_of_a_run_with_several_emits_folds_every_h_in_emit_order() -> None:
    result = pipeline.execute(RELATED_STAR, kernel=KERNEL_V2)
    outcomes = [*result.emits, *result.hidden_emits]
    assert len(outcomes) > 1
    # The fold below is read in the order of `emits[]`; that is this order only while no hidden table is listed.
    assert not result.hidden_emits, "a hidden table would reorder the emits this test folds"
    held = [o for o in outcomes if o.compiled_fidelity is not None]
    assert held, "at least one emit of the fixture declares a fidelity block"
    for outcome in held:
        assert outcome.compiled_fidelity is not None
        assert outcome.digests.h.value == outcome.compiled_fidelity.h.value
    # Several emits: the sha256 of the concatenated digests, in the order the Simulation lists them.
    assert result.root.hex == _root_of(result, _hs(result))
    # The fold is the sha256 of the concatenated digest bytes, computed here without the engine's function.
    raw = b"".join(bytes.fromhex(h.removeprefix("sha256:")) for h in _hs(result))
    assert result.root.seam_bytes == hashlib.sha256(raw).digest()


def test_a_scaled_run_seeds_from_the_h_of_the_scaled_block_its_record_binds() -> None:
    plain = pipeline.execute(FIXTURE_BUNDLE, kernel=KERNEL_V2)
    scaled = pipeline.execute(FIXTURE_BUNDLE, kernel=KERNEL_V2, scale=Decimal("0.5"))
    (outcome,) = scaled.emits
    assert outcome.compiled_fidelity is not None
    assert outcome.digests.h.value == outcome.compiled_fidelity.h.value
    assert scaled.root.hex == _root_of(scaled, _hs(scaled))
    # The scaled block is another block, so it is another H and another root.
    assert outcome.digests.h.value != plain.emits[0].digests.h.value
    assert scaled.root.hex != plain.root.hex


def _with_tolerance(source: Path, target: Path, value: str) -> Path:
    bundle = _copy(source, target)

    def change(document: Dict[str, Any]) -> None:
        block = next(iter(document["extensions"][NAMESPACE]["emits"].values()))["fidelity"]
        mean = next(entry for entry in block["properties"] if entry["property"] == "mean")
        mean["tolerance"]["value"] = value

    return edit_simulation(bundle, change)


def test_a_run_on_the_draws_of_another_bundle_is_seeded_from_that_bundles_h(tmp_path: Path) -> None:
    base = _with_tolerance(FIXTURE_BUNDLE, tmp_path / "base", "50")
    candidate = _with_tolerance(FIXTURE_BUNDLE, tmp_path / "candidate", "75")
    own = pipeline.execute(candidate, kernel=KERNEL_V2)
    shared = pipeline.execute(candidate, kernel=KERNEL_V2, common_draws_of=base)
    base_run = pipeline.execute(base, kernel=KERNEL_V2)

    own_record: Optional[Any] = own.emits[0].compiled_fidelity
    shared_record: Optional[Any] = shared.emits[0].compiled_fidelity
    assert own_record is not None and shared_record is not None
    # A tolerance is in H and not in G: the two bundles have two H and one G.
    assert own_record.h.value != base_run.emits[0].compiled_fidelity.h.value
    assert own_record.g.value == base_run.emits[0].compiled_fidelity.g.value
    # Without the option the root is the candidate's own, from the H its record binds.
    assert own.root.hex == _root_of(own, [own_record.h.value])
    # With it the root is the other bundle's, and the record still binds the candidate's own H.
    assert shared_record.h.value == own_record.h.value
    assert shared.root.hex == base_run.root.hex
    assert shared.root.hex != own.root.hex
    assert shared.root.seam_bytes == bytes.fromhex(
        base_run.emits[0].digests.h.value.removeprefix("sha256:")
    )


def test_a_scaled_run_on_the_draws_of_another_bundle_takes_that_bundles_scaled_h(
    tmp_path: Path,
) -> None:
    """``calibrate --fit`` runs at a scale: the other bundle's ``H`` is the one it has at that scale."""
    base = _with_tolerance(FIXTURE_BUNDLE, tmp_path / "base", "50")
    candidate = _with_tolerance(FIXTURE_BUNDLE, tmp_path / "candidate", "75")
    scale = Decimal("0.5")
    base_run = pipeline.execute(base, kernel=KERNEL_V2, scale=scale)
    shared = pipeline.execute(candidate, kernel=KERNEL_V2, scale=scale, common_draws_of=base)
    assert shared.root.hex == base_run.root.hex
    assert shared.root.seam_bytes == bytes.fromhex(
        base_run.emits[0].digests.h.value.removeprefix("sha256:")
    )
    own = shared.emits[0].compiled_fidelity
    assert own is not None and own.h.value == shared.emits[0].digests.h.value
    assert own.h.value != base_run.emits[0].digests.h.value
