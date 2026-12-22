# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A rule's stream is keyed as the stream of a date a lifetime sets is (EXPR-SPEC-2 section 7).

``<row path> + ("rule", R)`` is one kind of stream for every ``R``: the key leaves the row out, the
row is the counter's first word, and a position is a draw index. ``R`` of a contract rule, of a
FLUX-side rule and of a date column (ADR 0024 section 6) are told apart by the canonical JSON they
hold, so no two streams share a key, and the dates stream keeps the bytes it had.
"""

from __future__ import annotations

import pytest

from flux_engine.core import kernel2
from flux_engine.core.errors import FluxError
from flux_engine.core.seedtree import derive_root, digest_bytes
from flux_engine.generator.paths import (
    GENERATOR_RULE_PATH_SHAPE,
    CellStreams,
    dates_rule_text,
    generator_rule_path,
)
from flux_engine.generator.rules import bundle_reference, rule_reference

pytestmark = pytest.mark.unit

SIM, EXPOSE = "sim-streams", "ret"


def _streams(counter_based: bool = True) -> CellStreams:
    seam = digest_bytes("sha256:" + "c" * 64)
    root = (
        derive_root(seam, 3, seed_tree_version=kernel2.SEED_TREE_VERSION)
        if counter_based
        else derive_root(seam, 3)
    )
    return CellStreams(root, SIM, EXPOSE)


def test_the_dates_stream_is_a_rule_stream_with_its_own_text() -> None:
    streams = _streams()
    text = dates_rule_text("closed")
    assert text == '["dates","closed"]'
    assert streams.rule_key(text) == streams.dates_key("closed")
    for row, position in ((0, 0), (5, 1), (9, 257)):
        one = streams.rule_stream_at(row, text, position)
        other = streams.dates_stream_at(row, "closed", position)
        assert one.block(position) == other.block(position)
        assert one.uniform53() == other.uniform53()


def test_the_key_label_is_the_rule_path_with_its_row_left_out() -> None:
    streams = _streams()
    text = rule_reference("shop.returns", "late")
    assert text == '["contract","shop.returns","late"]'
    label, _ = streams.rule_key(text)
    path = generator_rule_path(SIM, EXPOSE, 0, text)
    assert path[-2:] == ("rule", text)
    assert GENERATOR_RULE_PATH_SHAPE.pattern[-2] == "rule"
    assert text.encode("utf-8") in label


def test_a_contract_rule_a_flux_side_rule_and_a_date_have_streams_of_their_own() -> None:
    streams = _streams()
    texts = [
        rule_reference("shop.returns", "late"),
        rule_reference("shop.sales", "late"),  # two contracts may reuse an id
        rule_reference(None, "late"),
        bundle_reference("late"),
        dates_rule_text("late"),
    ]
    blocks = {streams.rule_stream_at(4, text, 0).block(0) for text in texts}
    assert len(blocks) == len(texts)
    assert len({streams.rule_key(text)[0] for text in texts}) == len(texts)


def test_the_row_is_the_counter_and_a_position_is_a_draw_index() -> None:
    streams = _streams()
    text = bundle_reference("late")
    first = streams.rule_stream_at(7, text, 3)
    assert first.uniform53() == streams.rule_stream_at(7, text, 3).block(3)[0] >> 11
    assert streams.rule_stream_at(7, text, 0).block(0) != streams.rule_stream_at(8, text, 0).block(
        0
    )
    # Taking draws one at a time reaches the draw a stream opened there starts with.
    walked = streams.rule_stream_at(7, text, 0)
    for _ in range(3):
        walked.bounded(10)
    assert walked.uniform53() == streams.rule_stream_at(7, text, 3).uniform53()


def test_a_rule_stream_is_kernel_0_2_0s() -> None:
    with pytest.raises(FluxError) as caught:
        _streams(counter_based=False).rule_stream_at(0, bundle_reference("late"), 0)
    assert caught.value.code.code == "FLX-2202"
