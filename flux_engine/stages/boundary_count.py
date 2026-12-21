# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The owner's side of an event log: write the counts that may leave for the edges declared.

SEAM-FIDELITY-SPEC section 4 lets only directly-follows counts leave an event log (ADR 0047). This
stage reads an OCEL 2.0 JSON log from a ``file://`` URL and a declaration of the edges the owner
wants counted, counts them, and writes the counts as one document that names its format (ADR 0050,
:mod:`flux_engine.concordance.boundary.counts_document`).

It reads no bundle and no run, and it keeps nothing: no state directory, no vault, no blinding
value and no ordinal are made, because the counts are exact integers and nothing here commits to
them. It writes the document and nothing else. A count from 1 to the owner's minimum minus one is
refused and nothing is written.

A failure is raised as the :class:`~flux_engine.core.errors.FluxError` it is, and the command
renders it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Union

from flux_engine.api.stages import StageResult
from flux_engine.concordance.boundary.counts_document import (
    COUNTS_DOCUMENT_SCHEMA_URL,
    DEFAULT_MIN_COUNT,
    check_document_fits,
    check_min_count,
    check_output_name,
    write_counts_document,
)
from flux_engine.concordance.boundary.event_declaration import (
    _shown,
    read_event_log_declaration,
)
from flux_engine.concordance.boundary.ocel import directly_follows_counts, read_ocel_log

__all__ = ["STAGE", "boundary_count"]

#: What the result names itself.
STAGE = "boundary-count"


def boundary_count(
    *,
    event_log_uri: str,
    declaration: Union[str, Path],
    out: Union[str, Path],
    min_count: int = DEFAULT_MIN_COUNT,
) -> StageResult:
    """Write the counts of the declared edges of the log at *event_log_uri* to *out*.

    *declaration* is the path of the declaration file. *out* is a name nobody holds. *min_count*
    is the owner's floor: an edge that from 1 to ``min_count - 1`` objects took refuses the
    document before anything is written.
    """
    floor = check_min_count(min_count)
    asked = read_event_log_declaration(declaration)
    # What can be found out without the log is found out first: a document the reader would not
    # read, an output name that is taken, a directory that cannot be written.
    check_document_fits(asked.edges, floor)
    check_output_name(out)
    log = read_ocel_log(event_log_uri)
    counts = directly_follows_counts(log, asked.edges)
    path = write_counts_document(out, counts, min_count=floor)
    rows = len(counts.counts)
    return StageResult(
        stage=STAGE,
        exit_code=0,
        _artifacts={
            "path": str(path),
            "format": COUNTS_DOCUMENT_SCHEMA_URL,
            "rows": rows,
            "declarationDigest": asked.digest,
            "minCount": floor,
        },
        stdout=(
            f"wrote {_shown(str(path))}\n"
            f"{rows} directly-follows counts over {len(asked.edges)} object types, "
            f"minimum count {floor}\n"
            f"declaration {asked.digest}"
        ),
    )
