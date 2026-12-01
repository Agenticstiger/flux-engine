# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The descriptor that cites a blob of the artefact store (ADR 0040 section 2)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Tuple

from flux_engine.core.errors import FluxError
from flux_engine.store.errors import FLX_3800
from flux_engine.store.media import MEDIA_TYPES

__all__ = ["MAX_ANNOTATIONS", "MAX_ANNOTATION_BYTES", "Descriptor", "parse_descriptor"]

MAX_ANNOTATIONS = 64
MAX_ANNOTATION_BYTES = 1024

_MEMBERS = ("mediaType", "digest", "size", "annotations")
_DIGEST = re.compile(r"\Asha256:[0-9a-f]{64}\Z")


def _refuse(check: str) -> FluxError:
    return FluxError(FLX_3800, check)


@dataclass(frozen=True)
class Descriptor:
    """A blob's media type, digest, size and annotations, as a bound document states them.

    *annotations* is a tuple of ``(key, value)`` pairs sorted by key, so a
    descriptor is hashable and two equal descriptors are equal.
    """

    media_type: str
    digest: str
    size: int
    annotations: Tuple[Tuple[str, str], ...] = ()

    @property
    def hex(self) -> str:
        """The 64 lowercase hex digits of the digest: the blob's file name."""
        return self.digest[len("sha256:") :]

    def as_document(self) -> Dict[str, Any]:
        """The descriptor as the mapping a document holds, which :func:`parse_descriptor` reads back."""
        document: Dict[str, Any] = {
            "mediaType": self.media_type,
            "digest": self.digest,
            "size": self.size,
        }
        if self.annotations:
            document["annotations"] = dict(self.annotations)
        return document


def _text_bytes(text: str) -> int:
    try:
        return len(text.encode("utf-8"))
    except UnicodeEncodeError:
        raise _refuse("an annotation is not valid text") from None


def _annotations(value: Any) -> Tuple[Tuple[str, str], ...]:
    if not isinstance(value, Mapping):
        raise _refuse("annotations is not a mapping")
    if len(value) > MAX_ANNOTATIONS:
        raise _refuse(f"annotations holds more than {MAX_ANNOTATIONS} entries")
    pairs = []
    for key, item in value.items():
        if not isinstance(key, str) or not isinstance(item, str):
            raise _refuse("an annotation is not a string to a string")
        if _text_bytes(key) > MAX_ANNOTATION_BYTES or _text_bytes(item) > MAX_ANNOTATION_BYTES:
            raise _refuse(f"an annotation key or value is longer than {MAX_ANNOTATION_BYTES} bytes")
        pairs.append((key, item))
    return tuple(sorted(pairs))


def parse_descriptor(mapping: Any) -> Descriptor:
    """The :class:`Descriptor` a mapping states, or ``FLX-3800``. Nothing is opened."""
    if not isinstance(mapping, Mapping):
        raise _refuse("a descriptor is not a mapping")
    for member in mapping:
        if not isinstance(member, str) or member not in _MEMBERS:
            name = (
                member
                if isinstance(member, str) and len(member) <= 40
                else "a non-text or long name"
            )
            if name in ("urls", "data"):
                raise _refuse(f"the member {name!r} is refused: the engine fetches nothing")
            raise _refuse(f"the descriptor holds a member the engine does not accept ({name!r})")
    for required in ("mediaType", "digest", "size"):
        if required not in mapping:
            raise _refuse(f"the descriptor has no {required}")
    media_type = mapping["mediaType"]
    if not isinstance(media_type, str) or media_type not in MEDIA_TYPES:
        raise _refuse("the media type is not in the store's table")
    digest = mapping["digest"]
    if not isinstance(digest, str) or _DIGEST.match(digest) is None:
        raise _refuse("the digest is not sha256 and 64 lowercase hex digits")
    size = mapping["size"]
    if isinstance(size, bool) or not isinstance(size, int):
        raise _refuse("the size is not a whole number")
    if size < 0 or size > MEDIA_TYPES[media_type].cap:
        raise _refuse("the size is outside zero and the media type's cap")
    annotations = _annotations(mapping["annotations"]) if "annotations" in mapping else ()
    return Descriptor(media_type, digest, size, annotations)
