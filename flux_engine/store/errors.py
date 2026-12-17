# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``FLX-38nn`` codes of the artefact store (ADR 0040).

The seam and conformance band holds them because the first reader of a blob is
the bundle loader. Every message names the store, the digest and the check that
failed, and none quotes a byte of a blob.
"""

from __future__ import annotations

from flux_engine.core.errors import ErrorCode, register

__all__ = ["FLX_3800", "FLX_3801", "FLX_3802", "FLX_3803"]

FLX_3800: ErrorCode = register(
    "FLX-3800",
    "a store descriptor is not one the engine accepts",
    "A blob of the artefact store is cited by a descriptor with a media type, a digest, a size and "
    "optional annotations, and nothing else. The engine refuses a descriptor before it opens the store "
    "when its media type is not in the store's closed table, when its digest is not `sha256:` followed "
    "by 64 lowercase hex digits, when its size is not a whole number from zero to the media type's cap, "
    "when its annotations are not strings to strings (at most 64 entries of at most 1 KiB each), or when "
    "it carries a member the descriptor does not define, `urls` and `data` included: the engine never "
    "fetches anything. Correct the descriptor in the document that cites it (ADR 0040 section 2).",
)

FLX_3801: ErrorCode = register(
    "FLX-3801",
    "a blob of the artefact store fails a read check",
    "The engine reads a blob only when the store's root is a directory and not a link, `blobs` and "
    "`sha256` are directories and not links, and the blob is a regular file with one link whose size "
    "equals the descriptor's, all checked before a byte is read. It then reads exactly that many bytes and "
    "requires their SHA-256 to equal the descriptor's digest, so a swapped, truncated, extended or "
    "altered file is refused. The message names the store, the digest and the check that failed, never "
    "a byte of the blob. Restore the blob the descriptor names, or name the right store (for a generator "
    "plugin's model, with --generator-store on the command; a bundle never names one) "
    "(ADR 0040 section 4).",
)

FLX_3802: ErrorCode = register(
    "FLX-3802",
    "the artefact store cannot be written as it stands",
    "The writer creates the store's directories when they are missing and refuses to go through a link "
    "or a file of the wrong kind in the layout. When a blob is already under the digest's name, the "
    "writer reads it back as a reader would: the same bytes are kept, and anything else under that name "
    "is a damaged store and is refused rather than replaced. The message names the store, the digest and "
    "the check. Nothing is ever deleted by the engine: remove the entry named, or choose another store "
    "(ADR 0040 section 6).",
)

FLX_3803: ErrorCode = register(
    "FLX-3803",
    "the bytes of a store blob are not a body its media type defines",
    "Every media type of the store has a reader that runs no code from the bytes and refuses what its "
    "format does not define: text must be UTF-8 in its NFC form with no control character but line ends "
    "and tabs, a clique table must be exactly the array the bound shape states, and a compressed record "
    "must inflate to no more than the plain size its caller states and to the plain digest it states. The "
    "message names the check, never a byte of the body. Write the blob again with the store's own "
    "writer (ADR 0040 section 5).",
)
