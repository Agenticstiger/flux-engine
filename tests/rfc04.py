# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""How many RFC-04 conformance vectors flux-spec publishes, as the engine's tests check it.

One mapping, so a flux-spec release that adds vectors moves one line. The count is keyed on
the installed release, so a vector set that changes within a release still fails. A test that
finds another count fails with :data:`TRIPWIRE`: the vectors changed upstream, so read what the
new ones decide before moving the number.
"""

from __future__ import annotations

from flux_engine.spec import SOURCE_VERSION, _version_tuple

#: The vectors in flux-spec's ``enforcement-vectors.json``, by the release that ships them.
VECTOR_COUNTS = {
    (0, 5): 37,
    (0, 6): 55,
}


def expected_vector_count() -> int:
    """The vector count the installed flux-spec release ships, or a failure naming the release."""
    major, minor, _ = _version_tuple(SOURCE_VERSION)
    try:
        return VECTOR_COUNTS[(major, minor)]
    except KeyError:
        raise AssertionError(
            f"tests/rfc04.py has no vector count for flux-spec {SOURCE_VERSION}; "
            "add one after reading what its vectors decide"
        ) from None


#: The vectors in the installed flux-spec release.
VECTOR_COUNT = expected_vector_count()

#: What a test says when flux-spec's vectors are not :data:`VECTOR_COUNT`.
TRIPWIRE = "the RFC-04 conformance vector count changed upstream"
