# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The ``FLX-nnnn`` codes the fidelity check owns.

Registered here, at import time, into the one catalog
(``flux_engine.core.errors``) except ``FLX-5030`` and ``FLX-5032`` to
``FLX-5034``, which register in :mod:`flux_stats.fidelity` (ADR 0009) and are
re-exported here as the same objects, so ``fluxsim explain FLX-5010`` answers for
this subsystem the same way it answers for the kernel's. KERNEL-SPEC §13
fixes the bands; three of the codes below are named directly by
SEAM-FIDELITY-SPEC (``FLX-5010`` §4, ``FLX-5011`` §8, ``FLX-8001`` §7) and
the rest are this module's allocation inside those bands.

**Which band a refusal belongs in.** SEAM-FIDELITY-SPEC §2 says the block
is checked "by ``fluxsim validate`` (offline)", which might argue for the
3000 (seam/conformance) band. Every code the specification names for this
subsystem is in the 5000 (numerics) band instead -- ``FLX-5001`` and
``FLX-5002`` at compile time, ``FLX-5010`` and ``FLX-5011`` at check time
-- and every refusal below is a refusal to *form a statistic*, not a
refusal to conform a row. They are allocated in the 5000 band for that
reason, with the single exception of the two evidence-pack codes, which
sit in the 8000 band because they are about the pack, not the numbers.

Nothing here reads a clock, draws randomness, or holds state a run
depends on.
"""

from __future__ import annotations

from flux_engine.core.errors import ErrorCode, register
from flux_stats.fidelity import FLX_5030, FLX_5032, FLX_5033, FLX_5034
from flux_stats.reading import FLX_5031

__all__ = [
    "FLX_5010",
    "FLX_5011",
    "FLX_5012",
    "FLX_5013",
    "FLX_5030",
    "FLX_5031",
    "FLX_5032",
    "FLX_5033",
    "FLX_5034",
    "FLX_5035",
    "FLX_5037",
    "FLX_5039",
    "FLX_5043",
    "FLX_5044",
    "FLX_5045",
    "FLX_5046",
    "FLX_8001",
    "FLX_8002",
    "FLX_8003",
    "OWNED_CODES",
]

FLX_5010: ErrorCode = register(
    "FLX-5010",
    "the check budget for this committed state is exhausted",
    "SEAM-FIDELITY-SPEC §4: the boundary counts the checks it answers for "
    "one committed state and refuses beyond budget.maxChecksPerState. The "
    "counter lives inside the boundary because a caller able to reset it "
    "could ask an unbounded number of questions of one fixed record set. "
    "Commit a new state, or raise the declared budget.",
)

FLX_5011: ErrorCode = register(
    "FLX-5011",
    "the committed statistic was formed under different declarations",
    "SEAM-FIDELITY-SPEC §8: a change to anything other than a tolerance, a "
    "minVariance or budget.maxStateAge moves G, and a statistic committed "
    "under the old G no longer answers for the new declarations. A new "
    "committed state is required before the fidelity check can run again.",
)

FLX_5012: ErrorCode = register(
    "FLX-5012",
    "the committed state is older than the declared maximum age",
    "SEAM-FIDELITY-SPEC §7: the ship gate compares the state's commitment "
    "time against budget.maxStateAge. A state older than that is refused "
    "rather than reused, so a fidelity record cannot be carried forward "
    "past the window its own declaration granted it.",
)

FLX_5013: ErrorCode = register(
    "FLX-5013",
    "the boundary store cannot supply this committed state's blinding value",
    "SEAM-FIDELITY-SPEC §4: C2 commits to the derived statistic under a "
    "per-state blinding value that never leaves the boundary. The value is "
    "drawn once, when the state is formed, and kept in the boundary store "
    "under the state directory, so every later check of that same state "
    "recomputes the same C2. This refusal means the store could not hand it "
    "back -- the store is unreadable or unwritable, or the entry for the "
    "state carries no blinding value. It is fail-closed on purpose: drawing "
    "a fresh value would publish a second, different C2 for a record set "
    "that has not changed. Restore the boundary store, or fix its "
    "permissions, and run the check again.",
)

FLX_5035: ErrorCode = register(
    "FLX-5035",
    "the committed slice cannot be read as a committed state",
    "SEAM-FIDELITY-SPEC §4: the owner fixes the record set as a file:// "
    "slice. The slice was unreadable, carried a scheme other than file://, "
    "held a line that is not one JSON object, carried a binary "
    "floating-point number, or held more records than records.max leaves "
    "room to commit.",
)

FLX_5037: ErrorCode = register(
    "FLX-5037",
    "the profile does not answer a declared property",
    "A property read against a profile (docs/spec/PROFILE-SPEC.md) needs the "
    "profile to hold the same statistic over the same shape: a table for the "
    "expose, the property's definition over the same column or pair, the "
    "same groupBy, bin edges, levels or quantile level, the column read in "
    "the same domain, and, for a statistic of encoded values, the same grid. "
    "The message names which of these is missing. Profile the data again "
    "with the declarations the Simulation makes, or check the property "
    "against a committed slice instead.",
)

FLX_5039: ErrorCode = register(
    "FLX-5039",
    "a committed slice cannot answer a relationship's statistics",
    "A fidelity block's relationships entry (SEAM-FIDELITY-SPEC section 2, ADR 0011) "
    "declares statistics over the rows of a child table joined to its parent's. A "
    "committed slice holds one table, so a check against a slice that finds the "
    "declaration refuses it rather than leave a statistic the owner believes was checked "
    "unchecked. A pinned profile that holds the relationship's statistics does answer them: "
    "run verify and ship with --profile and without the slice. To check the other "
    "properties against the slice, take the relationships entry out of the block.",
)

FLX_5043: ErrorCode = register(
    "FLX-5043",
    "an event log cannot be read as an object-centric log",
    "The boundary reads an OCEL 2.0 JSON log from a file:// URL and lets only counts leave "
    "(SEAM-FIDELITY-SPEC section 4). The log was refused: it is not a local file the reader may "
    "open (a link, a directory, a pipe, a path that is not a file:// URL), it is larger than a "
    "declared bound (bytes, containers, events, objects, relationships, nesting, string length), it is not "
    "UTF-8 JSON, it holds a non-finite number or a key twice, a section is missing or of the "
    "wrong shape, an id is repeated or refers to nothing, an object or event has a type the log does not declare, a time is not an RFC 3339 instant "
    "with an offset and at most millisecond precision, or a declaration is malformed or has names that collide in Unicode normal form C. The message "
    "names the file and the place inside it, never a value from it. Fix the log or the "
    "declaration it was read against, or raise a bound if the log is meant to be that large: "
    "--max-log-bytes of `fluxsim boundary count` raises the bound on bytes (16777216 when not given), "
    "and a Python caller of the reader gives any of them.",
)

FLX_5044: ErrorCode = register(
    "FLX-5044",
    "a boundary document cannot be written or read",
    "The owner's side writes what leaves the boundary as one document that names its format and "
    "version (SEAM-FIDELITY-SPEC section 4): a state document or a document of counts. The write "
    "was refused because an edge was taken by fewer objects than the minimum the owner set (the message names the declared edges), because a declaration would give a document past the reader's bounds, because the output name is "
    "taken, is a link, has no directory beside it or cannot be given a name without replacing "
    "one (a file system with no hard links), because the document would not be one this reader "
    "reads (a level of the data longer than the reader's string bound, or with more than 30 "
    "combining marks in a row, say), in which case nothing of the records is kept either, or because the file "
    "could not be written. The read was refused because the file is not a regular file, is larger "
    "than the bound, is not UTF-8 JSON, holds a non-finite number, a binary floating-point "
    "number, an integer past 2^53 - 1, a key twice, or a key or a text past the string bound or with "
    "more than 30 combining marks in a row, names a format or version this reader does "
    "not know, a digest that is not sha256, a minimum outside 1 to 1,000, a name that is not in Unicode normal form C, rows out of order or repeated, more than 16,384 rows, a count above zero beneath its own minimum, or has a member that is missing, unknown or of the wrong shape. The message names "
    "the file and the place inside it, never a value from it. Write to a new name, or fetch the "
    "document again.",
)

FLX_5045: ErrorCode = register(
    "FLX-5045",
    "an event log declaration cannot be read",
    "The owner names the question asked of an event log in a declaration file: object types, each "
    "with the activity pairs whose direct succession is counted (ADR 0050). The file was refused "
    "because it is not a regular file the reader may open (a link, a directory, a pipe), is "
    "larger than a bound (bytes, brackets, nesting, the length of a name, the number of object "
    "types or edges), is not UTF-8 JSON or has a byte order mark, holds a number of any kind, a "
    "non-finite constant or a key twice, names a format or version this reader does not know, has "
    "a member that is missing, unknown or of the wrong shape, names an object type or an edge "
    "twice, gives an object type no edge, or spells one name two ways that differ only in "
    "Unicode form. The message names the file and the place inside it, never a value from it. "
    "Fix the declaration.",
)

FLX_5046: ErrorCode = register(
    "FLX-5046",
    "a consumer refused a boundary state document",
    "verify and ship take the owner's state document in place of the owner's records "
    "(--boundary-state) and check it before they compare anything with it. It was refused "
    "because it is of format 1-0-0, which carries no column commitments (write it again with "
    "fluxsim boundary commit); because it answers for another table, or its statistic, its "
    "record count or its column commitments are not those the consumer's own declarations give; "
    "because --trust-owner-key was given and the document is not signed, its signature does not "
    "verify against that key, or that key is of small order, which identifies no owner; because nothing would be compared with it, since its table declares no "
    "fidelity block or the run was asked neither to verify nor to ship; "
    "or because this state directory has already seen a later state "
    "of the same table signed by the same key, or another document for the same state. The "
    "message names the document and the place, never a value from it. When the document itself was "
    "refused, ask the owner for the current one, signed with the key you trust.",
)

FLX_8001: ErrorCode = register(
    "FLX-8001",
    "the ship gate withheld the bundle",
    "SEAM-FIDELITY-SPEC §7: on any failure the gate writes no bundle and "
    "emits com.agentics.flux.ship.withheld. The decision names every check "
    "that failed -- the recomputed H, the record's binding and signature, "
    "the recomputed output digest and statistics, the re-evaluated "
    "properties, the state's age -- so the reason is in the event, not in "
    "the exit code. The last line of the command and the message of --json "
    "name the first check that failed and what to do about it, and the "
    "reasons list above shows the rest: change the numbers or the margin "
    "the check names, give the profile the statistic a refused property "
    "reads, or apply the run again and ship the new run.",
)

FLX_8003: ErrorCode = register(
    "FLX-8003",
    "the committed slice's records would travel in the evidence pack",
    "The committed slice holds the owner's real records, and the evidence pack is made to be "
    "shared, so ship refuses before it packs anything when the pack would carry them: a slice "
    "file inside the bundle or the run directory, or a file of either with the same bytes as a "
    "slice, a state directory that is the bundle directory itself, or a bundle directory an "
    "earlier run used as its state directory. Ship leaves the state "
    "directory out of the pack. The message names the expose and the file, never a record or a count. Keep "
    "the slice outside the bundle and the run directory, and remove any copy of it from them. "
    "Nothing was written.",
)

FLX_8002: ErrorCode = register(
    "FLX-8002",
    "the fidelity record is malformed or its signature does not verify",
    "SEAM-FIDELITY-SPEC §6 fixes the record's shape and signs it with the "
    "verifier key. A record whose fields are missing or mistyped, whose "
    "scope statement is not the generated one, or whose signature does not "
    "verify against the named key, is refused: an unreadable record is not "
    "a weaker record, it is no record.",
)

#: Every code this subsystem registers, in sorted order. A test walks it
#: against the catalog so a code added here without an explanation, or an
#: explanation that drifts into the register-discipline vocabulary, is a
#: failure rather than a surprise in ``fluxsim explain``. ``FLX-5031`` is
#: raised here (offline, for a column the expose does not declare) and by the
#: record reader (at check time, for a column the rows do not carry); the
#: reader moved to flux-stats (ADR 0009), and registers it there.
OWNED_CODES: tuple[ErrorCode, ...] = (
    FLX_5010,
    FLX_5011,
    FLX_5012,
    FLX_5013,
    FLX_5030,
    FLX_5032,
    FLX_5033,
    FLX_5034,
    FLX_5035,
    FLX_5037,
    FLX_5039,
    FLX_5043,
    FLX_5044,
    FLX_5045,
    FLX_5046,
    FLX_8001,
    FLX_8002,
    FLX_8003,
)
