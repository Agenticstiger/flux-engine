# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``fluxsim sample``: rows with the shape of a FLUID contract's ports, from its text alone.

A stage like the others: a function of its arguments returning a
:class:`~flux_engine.api.stages.StageResult`, called by the command line and by
:func:`flux_engine.engine.sample`. It reads no file: the caller passes the contract text.
Its artifacts are the sample (:func:`flux_engine.sample.sample_contract`), and its stdout is
each port's rows, one JSON document per line under a ``#`` header line per port that names
the port's id as a JSON string; the protected view adds a first line that names the view, a
line that says its hash, token and encrypt values are illustrative, and, on a port's header, the
columns it withheld. A refusal is
a failed result carrying its ``FLX-341x`` code.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from typing import Any, List, Optional, Union

from flux_engine.api.stages import StageResult, failure_result
from flux_engine.core.errors import FluxError

__all__ = ["sample"]


def _withheld(port: Any) -> List[str]:
    columns = list(port["columns"]) + list(port.get("keyColumns", ()))
    return [c["name"] for c in columns if c.get("change", {}).get("as") == "withheld"]


def _lines(document: Any) -> str:
    lines: List[str] = []
    protected = document["view"] == "protected"
    if protected:
        who = "no principal" if document["principal"] is None else "a principal was given"
        lines.append(f"# view protected, {who}")
        lines.append(f"# illustrative: {document['protection']['note']}")
    for port in document["ports"]:
        # The id is quoted and escaped as JSON text, so no id can end the line or forge one.
        shown = json.dumps(port["id"])
        header = f"# {port['kind']} {shown}: {port['rowCount']} rows, {port['digest']}"
        withheld = _withheld(port)
        if protected and withheld:
            # Names are escaped as JSON text too.
            header += f"; withheld {json.dumps(withheld)}"
        lines.append(header)
        for item in port.get("rows", port.get("records", ())):
            lines.append(json.dumps(item, ensure_ascii=False, separators=(",", ":")))
    return "\n".join(lines)


def sample(
    contract: Union[str, bytes],
    *,
    port: Optional[str] = None,
    rows: int = 100,
    seed: str = "0",
    as_of: Union[date, str, None] = None,
    input_streams: bool = True,
    view: str = "as-produced",
    principal: Optional[str] = None,
    deadline: Union[int, float, Decimal, None] = None,
) -> StageResult:
    """Sample *contract*, FLUID contract text; see :func:`flux_engine.sample.sample_contract`."""
    from flux_engine import __version__
    from flux_engine.sample import sample_contract

    try:
        document = sample_contract(
            contract,
            port=port,
            rows=rows,
            seed=seed,
            as_of=as_of,
            input_streams=input_streams,
            view=view,
            principal=principal,
            deadline=deadline,
            engine_version=__version__,
        )
    except FluxError as error:
        return failure_result("sample", error)
    return StageResult(stage="sample", exit_code=0, _artifacts=document, stdout=_lines(document))
