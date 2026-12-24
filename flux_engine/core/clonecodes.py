# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The codes of a continued history and of a living clone (KERNEL-SPEC-2 section 8.8, ADR 0043).

``FLX-3406`` is the per-tick step cap, ``FLX-3407`` a clone's record that its recomputation does not
reproduce, ``FLX-3408`` a clone directory that cannot be used and ``FLX-3409`` a checkpoint that does
not hold.

Light on purpose, like :mod:`flux_engine.core.sizing`: ``fluxsim explain`` lists the codes without
loading the continuation kernel (:mod:`flux_engine.clone`), which raises them.
"""

from __future__ import annotations

from flux_engine.core.errors import ErrorCode, register

__all__ = ["FLX_3406", "FLX_3407", "FLX_3408", "FLX_3409"]

FLX_3406: ErrorCode = register(
    "FLX-3406",
    "a continued history takes more steps in one tick than the cap allows",
    "A continued history is read one tick at a time, and one entity takes at most 4096 steps in "
    "a tick: a tick is one call that brings an entity's steps or events up to an instant. A dwell "
    "or a length whose mean is a unit or two gives a step every unit or two, so a tick of many "
    "units would loop for millions of steps. The continuation is refused before any draw when a "
    "dwell's mean, or the mean of the history's own length, in the chain's unit, gives more than "
    "4096 expected steps for one entity in one tick, and a call is refused when an entity takes "
    "more than the cap in it. The message names the history's emit, the entity and the instant "
    "the call went through. Raise the dwell's mean or cut the tick to fewer units. An entry that "
    "could take an entity past the cap is refused when it is given: one that speeds up the dwell, "
    "lowers the hazard of ending or changes a row of transitions. A clone whose log holds one from "
    "an earlier version can stop at a tick. Give the group the bundle's own value (1000 for a rate) with "
    "fluxsim clone entry add, which takes effect from that tick. If the tick is still refused, a lag "
    "can have held back steps drawn before it: fork the clone at the tick before the entry's with fluxsim "
    "clone fork --at, and go on from the fork, or start the clone again when that entry is of tick 1.",
)

FLX_3407: ErrorCode = register(
    "FLX-3407",
    "a clone's record and its recomputation disagree",
    "A clone is a record that anyone can recompute from the bundle and the recorded run: one leaf "
    "for each tick and a head over the leaves. This code is raised when the recomputation does not "
    "give the record: a replay whose head is not the one asserted with --assert-head, a tick "
    "whose regenerated leaf is not the recorded one when a clone is stepped on, and a recorded run "
    "whose run digest is not the one generating it again gives. The message names the tick and the "
    "two heads or digests, and nothing else the records hold. It is also raised when a clone is "
    "started from a clone export, a record of a clone as of a tick, which is not a recorded run "
    "to start from; start from the run the clone was made from. Check that the bundle, the state "
    "directory and the run id are the ones the clone was made from, and that the clone directory "
    "was not edited; a clone whose record does not hold is not stepped on.",
)

FLX_3408: ErrorCode = register(
    "FLX-3408",
    "a clone directory cannot be used",
    "A clone lives in a directory of its own, written by one process at a time, and a command "
    "refuses one it cannot trust: the lock is held by another writer, the directory is not empty "
    "when a clone starts in it, it holds a link or a file that is not a plain file or directory, a "
    "segment or a manifest is missing, changed or not the clone's, source.json or the bundle it "
    "names is missing or changed, or the bundle gives a clone other than the one recorded (its "
    "continuation block, plan, run digest, input digest, G or streams differ). Start the clone in "
    "a new directory, wait for the other writer, or restore the directory and the bundle it was "
    "made from.",
)

FLX_3409: ErrorCode = register(
    "FLX-3409",
    "a clone's checkpoint does not hold",
    "A clone keeps a checkpoint now and then, so that it resumes without regenerating every tick "
    "from genesis: a header and a body in the store at checkpoints/ in the clone directory, cited "
    "by checkpoints.json. A checkpoint is a cache and never evidence, and one is refused when it "
    "does not hold: a blob that fails the store's read checks, a header stating a body larger than "
    "1 GiB, a body that inflates past what its header states or to other bytes, a header of "
    "another kernel, clone or plan, a tree edge whose root is not the head the receipt records or "
    "the recorded leaves give, row counts other than the segments', or a cursor that is not its "
    "stream's. The message names the tick and the check, never a byte of the checkpoint. Resume "
    "with --from genesis, which regenerates from the bundle and reads no checkpoint; across a "
    "trust boundary, resume from genesis and check the head with clone replay --assert-head.",
)
