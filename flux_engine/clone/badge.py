# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The privacy badge of a clone (ADR 0045 section 7): one function, from recorded evidence.

Every surface shows one badge per clone, and none makes it. :func:`badge_for` re-checks the receipt
chain of the run the clone's genesis leaf cites (:func:`~flux_engine.clone.receipt_check.check_receipt`)
on every read, and names what that found:

* A run that pins no profile reads ``declared numbers only``: its numbers come from no records.
* A run that pins a profile and records no privacy receipt reads ``unverified: no privacy receipt``.
* A run whose files cannot be read, or whose chain does not hold, reads ``unverified`` with the
  reason, never a better badge than what was checked.
* A run whose receipt chain holds reads ``receipt verified; full checks not run on this head``,
  with the receipt's digest. That is all a surface that does not run a full verify can say.
  The bare word ``verified`` is only :func:`badge_of_report`'s, for a ``clone verify`` that
  passed in full on the head it read: the receipt chain holds, and so does every line the verify ran.

A surface shows :attr:`~flux_engine.api.clone.CloneBadge.text`, the reason and the receipt's digest,
and never computes any of them.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional, Union

from flux_engine.api.clone import CloneBadge
from flux_engine.clone.directory import CloneDirectory, read_source_file
from flux_engine.clone.receipt_check import (
    FAIL,
    NOT_APPLICABLE,
    NOT_CHECKED,
    NOT_RECORDED,
    PASS,
    RECEIPT_LIMIT,
    ChainUnreadable,
    ReceiptLine,
    check_receipt,
    read_genesis,
)
from flux_engine.core.errors import FluxError

__all__ = [
    "PLAN_LIMIT",
    "badge_for",
    "badge_of_pin",
    "badge_of_receipt",
    "badge_of_report",
]

#: The most bytes of any file of the run the badge reads. The source of a clone names the state
#: directory the files are read from, so each read is capped like any file a clone directory points to.
PLAN_LIMIT = RECEIPT_LIMIT

#: The text of a badge whose receipt chain holds and whose clone no full verify has passed on.
RECEIPT_ONLY = "receipt verified; full checks not run on this head"


def _unreadable(why: str) -> CloneBadge:
    return CloneBadge("unverified: not checked", f"the run's evidence cannot be read: {why}")


def badge_of_pin(pins_profile: bool) -> CloneBadge:
    """The badge of a run that pins a profile, or does not: the one place the two texts are made."""
    if not pins_profile:
        return CloneBadge(
            "declared numbers only", "the bundle pins no profile: its numbers come from no records"
        )
    return CloneBadge(
        "unverified: no privacy receipt",
        "the run pins a profile and records no privacy receipt",
    )


def badge_of_receipt(line: ReceiptLine, *, verified: bool = False) -> CloneBadge:
    """The badge a receipt chain's result supports.

    *verified* is true only for a ``clone verify`` that passed in full on the head it read
    (:func:`badge_of_report`). Without it a chain that holds reads :data:`RECEIPT_ONLY`: the badge
    says what was checked and that the rest was not.
    """
    if line.status == NOT_APPLICABLE:
        return badge_of_pin(False)
    if line.status == NOT_RECORDED:
        return badge_of_pin(True)
    if line.status == NOT_CHECKED:
        return _unreadable(line.detail)
    if line.status == FAIL:
        return CloneBadge("unverified: the run's evidence does not hold", line.detail)
    if line.status != PASS:  # a status this function does not know is not a better badge
        return _unreadable("the receipt check gave a result this reader does not know")
    if verified:
        return CloneBadge(
            "verified",
            "the privacy receipt is the one the run names, its ledger is not recomputed here, "
            "and a full verify passed on this head",
            line.digest,
        )
    return CloneBadge(
        RECEIPT_ONLY,
        "the privacy receipt is the one the run names, and its ledger is not recomputed here; "
        "the clone's own checks were not run on this head, and `fluxsim clone verify` runs them",
        line.digest,
    )


def badge_of_report(report: Any) -> CloneBadge:
    """The badge a :class:`~flux_engine.clone.verify.VerifyReport` supports.

    ``verified`` only for a full check that passed (its receipt line a pass among the rest) and
    reached the clone's last committed tick, so it speaks for the head the clone has. A check from a
    checkpoint, one that stopped short with ``--through``, a line that fails and a run with no
    receipt chain that holds read what :func:`badge_of_receipt` says of the chain.
    """
    held = report.privacy_receipt
    line = ReceiptLine(str(held.get("status")), str(held.get("detail")), held.get("digest"))
    on_head = report.full and report.through == report.committed
    if not report.ok and line.status == PASS:
        return CloneBadge(
            "unverified: a check of this clone failed",
            "the privacy receipt is the one the run names, but a line of `fluxsim clone verify` does not hold",
            line.digest,
        )
    if not on_head and line.status == PASS:
        return CloneBadge(
            RECEIPT_ONLY,
            "the privacy receipt is the one the run names, and its ledger is not recomputed here; "
            "this check started from a checkpoint or stopped before the last committed tick, "
            "so it does not speak for the head",
            line.digest,
        )
    return badge_of_receipt(line, verified=on_head and report.ok)


def badge_for(clone: Union[CloneDirectory, str, Path]) -> CloneBadge:
    """The badge of *clone* (an open directory, or the path of one), from the run its genesis leaf cites.

    Given a path, only ``source.json`` and ``clone.json`` are read of the clone itself. The run's
    files are read from the state directory ``source.json`` names, which may be anywhere: no link
    is followed, no more than :data:`PLAN_LIMIT` bytes of any file are read, and what is read is
    checked against the clone's genesis digest (:func:`~flux_engine.clone.receipt_check.check_receipt`).
    A file above the cap reads ``unverified: not checked``, with that reason.
    """
    try:
        if isinstance(clone, CloneDirectory):
            source = clone.read_source()
            genesis: Optional[str] = clone.manifest.get("genesis")
            root = clone.path
        else:
            source = read_source_file(clone)
            root = Path(clone)
            genesis = read_genesis(root)
        state = source.get("stateDir")
        run_id = source.get("runId")
        if not isinstance(state, str) or not isinstance(run_id, str):
            return _unreadable("the clone does not name its run")
        if not isinstance(genesis, str):
            genesis = read_genesis(root)
    except ChainUnreadable as problem:
        return _unreadable(str(problem))
    except (OSError, ValueError, RecursionError, FluxError):
        return _unreadable("the run's plan is not there")
    return badge_of_receipt(check_receipt(Path(state), run_id, genesis))
