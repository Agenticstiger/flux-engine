# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Descriptors are checked before the store is touched."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from flux_engine.core.errors import FluxError
from flux_engine.store import (
    CLIQUE_TABLE,
    MEDIA_TYPES,
    MODEL_WEIGHTS,
    NDJSON_GZIP,
    RECORD_JSON,
    TEXT_MARKDOWN,
    parse_descriptor,
    read_blob,
)

GOOD = {"mediaType": TEXT_MARKDOWN, "digest": "sha256:" + "ab" * 32, "size": 10}


def with_(**changes: Any) -> Dict[str, Any]:
    doc = dict(GOOD)
    doc.update(changes)
    return doc


BAD = {
    "short digest": with_(digest="sha256:" + "ab" * 31),
    "upper case": with_(digest="sha256:" + "AB" * 32),
    "not hex": with_(digest="sha256:" + "zz" * 32),
    "sha512": with_(digest="sha512:" + "ab" * 64),
    "no algorithm": with_(digest="ab" * 32),
    "trailing newline": with_(digest="sha256:" + "ab" * 32 + "\n"),
    "size over cap": with_(size=MEDIA_TYPES[TEXT_MARKDOWN].cap + 1),
    "negative size": with_(size=-1),
    "bool size": with_(size=True),
    "float size": with_(size=1.0),
    "urls": with_(urls=["https://example.org/blob"]),
    "data": with_(data="aGVsbG8="),
    "unknown media type": with_(mediaType="application/x-pickle"),
    "non-text media type": with_(mediaType=7),
    "unknown member": with_(artifactType="x"),
    "missing size": {k: v for k, v in GOOD.items() if k != "size"},
    "missing digest": {k: v for k, v in GOOD.items() if k != "digest"},
    "annotations not a mapping": with_(annotations=["a"]),
    "annotation value not text": with_(annotations={"a": 1}),
    "too many annotations": with_(annotations={f"k{i}": "v" for i in range(65)}),
    "long key": with_(annotations={"k" * 1025: "v"}),
    "long value": with_(annotations={"k": "v" * 1025}),
    "long multibyte value": with_(annotations={"k": "é" * 600}),
    "lone surrogate": with_(annotations={"k": "\ud800"}),
}


@pytest.mark.parametrize("name", sorted(BAD))
def test_a_bad_descriptor_is_refused_before_the_store_is_touched(name: str, tmp_path: Path) -> None:
    absent = tmp_path / "no-such-store"
    with pytest.raises(FluxError) as caught:
        read_blob(absent, BAD[name])
    assert caught.value.code.code == "FLX-3800"
    assert not absent.exists()


def test_not_a_mapping_is_refused() -> None:
    for value in (None, [], "sha256", 3):
        with pytest.raises(FluxError):
            parse_descriptor(value)


def test_a_good_descriptor_round_trips() -> None:
    doc = with_(annotations={"b": "2", "a": "1"})
    descriptor = parse_descriptor(doc)
    assert descriptor.as_document() == doc
    assert parse_descriptor(descriptor.as_document()) == descriptor
    assert hash(descriptor) == hash(parse_descriptor(doc))
    assert descriptor.annotations == (("a", "1"), ("b", "2"))


def test_exactly_the_bounds_are_accepted() -> None:
    parse_descriptor(with_(size=0))
    parse_descriptor(with_(size=MEDIA_TYPES[TEXT_MARKDOWN].cap))
    parse_descriptor(with_(annotations={f"k{i}": "v" * 1024 for i in range(64)}))


def test_the_table_is_closed_and_has_the_caps_the_record_states() -> None:
    caps = {name: row.cap for name, row in MEDIA_TYPES.items()}
    assert caps == {
        CLIQUE_TABLE: 32 * 1024**2,
        TEXT_MARKDOWN: 1024**2,
        RECORD_JSON: 16 * 1024**2,
        NDJSON_GZIP: 1024**3,
        MODEL_WEIGHTS: 1024**3,
    }
    with pytest.raises(TypeError):
        MEDIA_TYPES["text/plain"] = MEDIA_TYPES[TEXT_MARKDOWN]  # type: ignore[index]
    import flux_engine.store as package
    import flux_engine.store.media as media_module

    for module in (package, media_module):
        assert not [name for name in dir(module) if "register" in name.lower()]


json_values = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats() | st.text(max_size=20),
    lambda inner: st.lists(inner, max_size=4)
    | st.dictionaries(st.text(max_size=12), inner, max_size=5),
    max_leaves=12,
)
member_names = st.sampled_from(["mediaType", "digest", "size", "annotations", "urls", "data", "x"])


@settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.one_of(json_values, st.dictionaries(member_names, json_values, max_size=5)))
def test_fuzzed_descriptors_raise_only_flux_errors(value: Any) -> None:
    try:
        parse_descriptor(value)
    except FluxError:
        pass
