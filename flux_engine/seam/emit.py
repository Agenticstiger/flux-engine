# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The emit stream: the ordered header, ``outputDigest``, and the seam digest.

Implements KERNEL-SPEC §8 and SEAM-FIDELITY-SPEC §3.

§8 spells the stream exactly::

    header       = {"exposeId", "columns": [name...], "types": [logical type...],
                    "contractDigest"}
    line(row)    = JCS([v1, v2, ...]) + b"\\n"        # values rendered per §9
    outputDigest = "sha256:" + hex(sha256(b"flux-emit/1\\x00" + JCS(header) + b"\\x00"
                                          + concat(line(row) for row in rows)))

**Rows are arrays.** §8 gives the reason in one clause: "JCS sorts object
keys, so objects would erase the order". A row emitted as an object would
be digested in alphabetical column order, and two contracts that declare
the same columns in different orders would produce the same stream --
which is precisely the difference the seam exists to preserve.

**The digest is computed above the sink.** :class:`EmitWriter` renders,
frames and digests; the sink is handed bytes that have already been
accounted for. §8: "Computed **above** the sink; the sink cannot influence
it." :class:`~flux_engine.seam.sinks.NullSink` and
:class:`~flux_engine.seam.sinks.NdjsonSink` therefore produce the same
``outputDigest`` for the same rows, and a test pins that.

**The framing has no ambiguous concatenation.** The label, the header and
the row block are separated by NUL bytes, and every line ends in a
newline, so no two different (header, rows) pairs share a pre-image: JCS
output contains neither a NUL nor a bare newline.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import chain
from typing import Any, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Tuple

from flux_engine.api.emit import EmitHeader, EmitSink
from flux_engine.core.canonical import canonical_array_bytes, canonical_bytes
from flux_engine.core.digest import DigestRef, digest_of_document, digest_of_stream_chunks
from flux_engine.core.errors import FluxError, register
from flux_engine.core.seedtree import digest_bytes, seam_bytes
from flux_engine.seam.asof import ASOF_KEY
from flux_engine.seam.associations import ASSOCIATIONS_KEY
from flux_engine.seam.bridges import BRIDGES_KEY
from flux_engine.seam.conditions import CONDITIONS_KEY
from flux_engine.seam.conform import RenderedRow, Row, render_columns, render_row
from flux_engine.seam.contract import CompiledExpose
from flux_engine.seam.copies import COPIES_KEY
from flux_engine.seam.counts import COUNTS_KEY
from flux_engine.seam.dates import LIFETIMES_KEY, RATES_KEY, WITHIN_KEY
from flux_engine.seam.facts import FACTS_KEY
from flux_engine.seam.hidden import HIDDEN_COLUMNS_KEY, HIDDEN_KEY
from flux_engine.seam.history import HISTORY_KEY
from flux_engine.seam.identifiers import IDENTIFIERS_KEY
from flux_engine.seam.links import LINKS_KEY
from flux_engine.seam.overlay import OVERLAY_KEY
from flux_engine.seam.projections import PROJECTION_KEYS, PROJECTS_KEY
from flux_engine.seam.text import TEXT_KEY

__all__ = [
    "EMIT_LABEL",
    "EXCLUDED_FROM_REUSABLE_DIGEST",
    "FLX_3301",
    "FLX_3302",
    "FLX_3303",
    "EmitWriter",
    "EmitResult",
    "SeamDigests",
    "emit_header_document",
    "output_digest",
    "block_lines",
    "frame_block",
    "frame_rows",
    "row_line",
    "seam_digest",
    "seam_digests",
    "seam_entropy_bytes",
    "seam_reusable_digest",
    "reusable_extension",
    "strip_excluded",
    "strip_excluded_from_fidelity_block",
]

FLX_3301 = register(
    "FLX-3301",
    "emit writer used out of order",
    "A stream is opened once, written to zero or more times, and closed "
    "once. Writing before the header is opened, writing after the stream is "
    "closed, or opening twice would put rows outside the framing the "
    "outputDigest covers (KERNEL-SPEC §8), so the writer refuses rather "
    "than digesting a stream whose shape nobody declared.",
)

FLX_3302 = register(
    "FLX-3302",
    "a required expose column has no runtime attribute mapped onto it",
    "A scenario-driven emit renders each moment onto the expose's declared "
    "columns through the mapping :mod:`flux_engine.seam.mapping` resolves: "
    "an alias declared for the vertical, an override declared on the emit, "
    "or the column's own name matching a runtime attribute. A column the "
    "contract marks required that none of those three resolve leaves the "
    "row with no value to place, and a required column may not be null "
    "(FLX-3202) -- so the run is refused where the mapping is decided, "
    "before a row exists, rather than on every row it would produce. "
    "Declare the source under the emit's mapping block, or add the column "
    "to the vertical's alias table.",
)

FLX_3303 = register(
    "FLX-3303",
    "an INT expose column is mapped onto a source that is not always a whole number",
    "KERNEL-SPEC §9 renders an INT column as a JSON integer. A scenario-driven "
    "emit decides at plan time, from the declarations alone, whether the "
    "source mapped onto an INT column is always a whole number: one of the "
    "integer scalars (subject.ordinal, event.time, moment.firstTime, "
    "moment.lastTime, moment.eventCount), or an attribute, trait or payload "
    "field whose every declared family draws only whole numbers (a rate "
    "count, a bounded normal at scale 0, a constant whole number). Any other "
    "source could put a fraction, a string or a bool into the column, and "
    "whether a run then failed would depend on which values it drew, so the "
    "run is refused before a row exists. Map the column onto a whole-number "
    "source, or declare it DECIMAL(p,s), which renders an exact number at its "
    "declared scale.",
)

#: §8's domain-separation label. Part of the digest pre-image, so a change
#: to it moves every ``outputDigest`` and is a ``kernelVersion`` bump.
EMIT_LABEL = b"flux-emit/1"

_NUL = b"\x00"
_NEWLINE = b"\n"

#: SEAM-FIDELITY-SPEC §3's excluded set: the declarations that may change
#: without invalidating a committed statistic. ``G`` is ``H`` computed with
#: these removed, so "a change that leaves ``G`` unchanged keeps the
#: committed statistic reusable".
#:
#: ``tolerance`` and ``minVariance`` are removed from the *properties* §2
#: declares them on, and ``maxStateAge`` from ``fidelity.budget`` -- the
#: three positions §2 gives them, not every position a key of that name
#: can appear in. A depth-blind filter erased the whole
#: ``fidelity.columns.tolerance`` entry of a contract with a column called
#: ``tolerance`` (a plausible name in a measurement contract): its range,
#: support, null policy and generator family all vanished from ``G``, so
#: editing that column's declared range -- "any other declaration in the
#: block", which §8 says must force a new committed state -- left ``G``
#: unmoved and kept reusing a state committed under the old range.
EXCLUDED_FROM_REUSABLE_DIGEST: Tuple[str, ...] = ("tolerance", "minVariance")

_FIDELITY_KEY = "fidelity"
_PROPERTIES_KEY = "properties"
_RELATIONSHIPS_KEY = "relationships"
#: The lists of a ``relationships`` entry whose items carry a ``tolerance``.
_RELATIONSHIP_TOLERANCE_LISTS: Tuple[str, ...] = ("rules", "expressions")
_BUDGET_KEY = "budget"
_MAX_STATE_AGE_KEY = "maxStateAge"


# ---------------------------------------------------------------------------
# The header and the stream
# ---------------------------------------------------------------------------


def emit_header_document(expose: CompiledExpose, contract_digest: DigestRef) -> Dict[str, Any]:
    """Build §8's header for *expose*.

    The four fields §8 names, and no others: the expose id, the declared
    column names in declared order, the canonical logical type spelling of
    each column, and the referenced contract's digest. The types travel as
    the closed set's own spelling (``DECIMAL(18,4)``, not the contract's
    ``decimal(18, 4)``), so two contracts that spell one type differently
    but mean the same thing produce one stream digest.
    """
    return {
        "exposeId": expose.expose_id,
        "columns": list(expose.column_names),
        "types": list(expose.type_names),
        "contractDigest": contract_digest.value,
    }


def row_line(rendered: Sequence[Any]) -> bytes:
    """``JCS([v1, v2, ...]) + b"\\n"`` -- §8's ``line(row)``."""
    return canonical_array_bytes(rendered) + _NEWLINE


def frame_rows(rows: Sequence[Row], expose: CompiledExpose, *, first_row: int = 0) -> List[bytes]:
    """``row_line(render_row(row))`` for each of *rows*, rendered a column at a time.

    The lines are the lines the row renderer frames, byte for byte. A slice the column
    renderer does not take, or refuses anything of, is rendered row by row, so every refusal
    is the row renderer's own, naming the row (*first_row* is the first row's index).
    """
    try:
        return [line.encode("utf-8") for line in render_columns(rows, expose)]
    except (
        Exception
    ):  # noqa: BLE001 - whatever the column renderer meets is the row renderer's to say
        return [
            row_line(render_row(row, expose, row_index=first_row + offset))
            for offset, row in enumerate(rows)
        ]


def frame_block(
    rows: Sequence[Row], expose: CompiledExpose, *, first_row: int = 0
) -> Tuple[bytes, int]:
    """:func:`frame_rows` of *rows* joined into one block, and how many lines it holds.

    The block's bytes are ``b"".join(frame_rows(rows, expose, first_row=first_row))``, so
    a refusal is the one :func:`frame_rows` gives. A slice travels from a worker as this one
    object, where a tuple of lines was one object a row to pickle, send and unpickle.
    """
    try:
        lines = render_columns(rows, expose)
        return "".join(lines).encode("utf-8"), len(lines)
    except (
        Exception
    ):  # noqa: BLE001 - whatever the column renderer meets is the row renderer's to say
        framed = [
            row_line(render_row(row, expose, row_index=first_row + offset))
            for offset, row in enumerate(rows)
        ]
        return b"".join(framed), len(framed)


def block_lines(block: bytes) -> List[bytes]:
    """The framed lines *block* holds, in order, each with its newline.

    A line ends at ``b"\\n"`` and nowhere else: JCS escapes every control character, so a
    framed line holds no other line break, and the split is the C one when the block has no
    carriage return at all.
    """
    if b"\r" not in block:
        return block.splitlines(keepends=True)
    *whole, tail = block.split(_NEWLINE)
    return [part + _NEWLINE for part in whole] + ([tail] if tail else [])


def output_digest(header: Mapping[str, Any], lines: Iterable[bytes], *, subject: str) -> DigestRef:
    """Digest a framed emit stream in the ``jcs-ndjson-stream`` domain (§8).

    *lines* may be the stream's lines or blocks of them (:func:`frame_block`): the digest
    is over their concatenation, hashed a piece at a time, so the stream is never joined
    into one more copy of itself.
    """
    prefix = EMIT_LABEL + _NUL + canonical_bytes(header) + _NUL
    return digest_of_stream_chunks(chain((prefix,), lines), subject=subject)


# ---------------------------------------------------------------------------
# H and G (SEAM-FIDELITY-SPEC §3)
# ---------------------------------------------------------------------------


def _seam_document(
    contract_document: Mapping[str, Any],
    emit: Mapping[str, Any],
    columns: Sequence[str],
    extension: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """The document §3 hashes: the contract, the emit, the extension, the columns.

    ``extension`` is the emit's entry in the document-level
    ``extensions["com.agentics.flux/1"].emits`` map (SEAM-FIDELITY-SPEC
    §2). The key is **present only when the emit has such an entry**, so
    ``H`` for a bundle that declares none is byte-identical to what it was
    before the block moved out of ``spec.emits[]`` -- the shipped example
    keeps its digest, its seed root and its whole stream.
    """
    document: Dict[str, Any] = {
        "contract": dict(contract_document),
        "emit": dict(emit),
        "columns": list(columns),
    }
    if extension is not None:
        document["extension"] = dict(extension)
    return document


def seam_digest(
    contract_document: Mapping[str, Any],
    emit: Mapping[str, Any],
    columns: Sequence[str],
    *,
    extension: Optional[Mapping[str, Any]] = None,
    subject: str = "H",
) -> DigestRef:
    """``H`` -- SEAM-FIDELITY-SPEC §3 and KERNEL-SPEC §3.

    The ``jcs-document`` digest of ``{"contract": <parsed .fluid.yml>,
    "emit": <emits[] entry>, "extension": <the emit's entry in the
    document-level extension block, when it has one>, "columns": [declared
    column names in order]}``. KERNEL-SPEC §3 derives the run's seed root
    from it, so "changing the contract changes every stream" is a
    mechanical consequence rather than a promise: the canonicaliser
    normalises NFC spellings and key order first, so a re-ordered YAML file
    is the same ``H`` and a re-worded contract is not.
    """
    return digest_of_document(
        _seam_document(contract_document, emit, columns, extension), subject=subject
    )


def strip_excluded_from_fidelity_block(block: Mapping[str, Any]) -> Dict[str, Any]:
    """Remove §3's excluded set from one fidelity block, by position.

    ``tolerance``/``minVariance`` come off the entries of
    ``properties[]``, and ``tolerance`` off each rule and expression of a
    ``relationships[]`` entry; ``maxStateAge`` comes off ``budget``. ``encoding``,
    ``records``, ``columns`` and ``failureAction`` are copied through
    untouched, so a column that happens to be *named* ``tolerance`` keeps
    every declaration ``G`` has to be sensitive to.
    """
    result: Dict[str, Any] = {}
    for key, item in block.items():
        if key == _PROPERTIES_KEY and _is_list(item):
            result[key] = [
                (
                    {k: v for k, v in entry.items() if k not in EXCLUDED_FROM_REUSABLE_DIGEST}
                    if isinstance(entry, Mapping)
                    else entry
                )
                for entry in item
            ]
        elif key == _RELATIONSHIPS_KEY and _is_list(item):
            result[key] = [
                _strip_relationship(entry) if isinstance(entry, Mapping) else entry
                for entry in item
            ]
        elif key == _BUDGET_KEY and isinstance(item, Mapping):
            result[key] = {k: v for k, v in item.items() if k != _MAX_STATE_AGE_KEY}
        else:
            result[key] = item
    return result


def _strip_relationship(entry: Mapping[str, Any]) -> Dict[str, Any]:
    """One ``relationships[]`` entry with its rules' and expressions' tolerances removed."""
    result: Dict[str, Any] = {}
    for key, item in entry.items():
        if key in _RELATIONSHIP_TOLERANCE_LISTS and _is_list(item):
            result[key] = [
                (
                    {k: v for k, v in declared.items() if k != "tolerance"}
                    if isinstance(declared, Mapping)
                    else declared
                )
                for declared in item
            ]
        else:
            result[key] = item
    return result


def _is_list(value: Any) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray))


def strip_excluded(value: Mapping[str, Any], *, keep_facts: bool = False) -> Dict[str, Any]:
    """Remove §3's excluded set from an emit entry or an extension entry.

    The excluded set lives inside the ``fidelity`` block and nowhere else,
    so this walks the entry's own keys and rewrites exactly that one.

    *keep_facts* leaves the ``facts`` member in. The compiler's ``G`` has covered it since 0.9.0
    and the committed states written then are bound to that ``G``, while the plan-side digest
    drops it; the ``G`` the compiler takes keeps it so those states still verify.
    """
    result: Dict[str, Any] = {}
    for key, item in value.items():
        if key == _FIDELITY_KEY and isinstance(item, Mapping):
            result[key] = strip_excluded_from_fidelity_block(item)
        elif key == FACTS_KEY and not keep_facts:
            # The tolerances of a Simulation's facts are part of ``H`` and of nothing a committed
            # state depends on (ADR 0018), so ``G`` is blind to the whole member.
            continue
        elif key in (BRIDGES_KEY, ASSOCIATIONS_KEY):
            # A bridge (ADR 0022 section 8) or an association (ADR 0039) lays two relationships out
            # together after the statistics are drawn, and no committed state depends on it, so
            # ``G`` is blind to it too.
            continue
        elif key == COPIES_KEY:
            # A copy writes a column after the statistics are drawn, from a row the statistics
            # drew, and no committed state depends on it (ADR 0022 section 4), so ``G`` is blind
            # to the member as well.
            continue
        elif key == COUNTS_KEY:
            # A counted layout places each child row under a parent after the statistics are
            # drawn, and no committed state depends on it (ADR 0016 section 1), so ``G`` is blind
            # to the member as well.
            continue
        elif key in (HIDDEN_COLUMNS_KEY, HIDDEN_KEY):
            # A hidden column is drawn, and its statistics are in the fidelity block ``G`` reads;
            # the declaration itself fixes no committed state (ADR 0024 section 2), so ``G`` is
            # blind to the member as it is to a link's.
            continue
        elif key in (LIFETIMES_KEY, WITHIN_KEY, RATES_KEY):
            # A lifetime, a date within one and the seasonal rates of a date decide dates after the
            # statistics are drawn, and no committed state depends on them (ADR 0024 sections 4
            # and 5, ADR 0025 section 2), so ``G`` is blind to each member as it is to a link's.
            continue
        elif key == HISTORY_KEY:
            # A history lays an entity's versions out after the statistics are drawn, and no
            # committed state depends on it (ADR 0017 section 1), so ``G`` is blind to the member
            # as well.
            continue
        elif key == ASOF_KEY:
            # An as-of link reads a version of another emit after the statistics are drawn, and no
            # committed state depends on it (ADR 0017 section 8), so ``G`` is blind to the member
            # as well.
            continue
        elif key in PROJECTION_KEYS or key == PROJECTS_KEY:
            # A projection derives the rows of the emit it names from a history, after the
            # statistics are drawn, and no committed state depends on it (ADR 0027 section 1), so
            # ``G`` is blind to the members as well.
            continue
        elif key == OVERLAY_KEY:
            # An overlay is read by `plan` and `verify` and changes no row and no committed
            # state (ADR 0030 section 7), so ``G`` is blind to the member as well.
            continue
        elif key == IDENTIFIERS_KEY:
            # A format decides how an identifier is written, from ``H`` and the row, and no
            # committed statistic depends on it (ADR 0030 section 1), so ``G`` is blind to the
            # member as well.
            continue
        elif key == TEXT_KEY:
            # A text cell is drawn on a path of its own, and no committed statistic depends on it
            # (ADR 0030 section 5), so ``G`` is blind to the member as well.
            continue
        elif key == LINKS_KEY:
            # A link's condition decides rows after the statistics are drawn, and no committed
            # state depends on it (ADR 0022 section 5), so ``G`` is blind to the member as well.
            continue
        elif key == CONDITIONS_KEY:
            # A group chooses the weights a drawn cell is searched in, after the statistics are
            # drawn, and no committed state depends on it (ADR 0028 section 10), so ``G`` is
            # blind to the member as well.
            continue
        else:
            result[key] = item
    return result


def seam_reusable_digest(
    contract_document: Mapping[str, Any],
    emit: Mapping[str, Any],
    columns: Sequence[str],
    *,
    extension: Optional[Mapping[str, Any]] = None,
    subject: str = "G",
) -> DigestRef:
    """``G`` -- ``H`` with SEAM-FIDELITY-SPEC §3's excluded set removed.

    §8's change table reads: "tolerance / ``minVariance`` / ``maxStateAge``
    only -> ``H`` moves, ``G`` unchanged -> re-run the check against the
    cached ``S``, new record"; "any other declaration in the block or the
    contract -> ``G`` moves -> new committed state required". So ``G`` is
    what decides whether a data owner has to commit a fresh state, and it
    is deliberately blind to exactly three declarations and nothing else.

    The excluded set is removed from the extension member too: since the
    block moved to ``extensions["com.agentics.flux/1"].emits[<exposeId>]``
    (SEAM-FIDELITY-SPEC §2) that is where every ``tolerance``, every
    ``minVariance`` and ``budget.maxStateAge`` now lives, and a ``G`` blind
    only to the emit entry would move on a tolerance edit §8 says leaves
    the committed statistic reusable.
    """
    return digest_of_document(
        _seam_document(
            contract_document,
            strip_excluded(emit),
            columns,
            reusable_extension(extension),
        ),
        subject=subject,
    )


def reusable_extension(
    extension: Optional[Mapping[str, Any]], *, keep_facts: bool = False
) -> Optional[Dict[str, Any]]:
    """The extension entry ``G`` is taken over: ``None`` when it held only bound declarations.

    An emit whose only extension entries are the facts, links, bridges, associations, counts,
    copies, history, projection, asOf, overlay, identifiers, text, conditions, hidden, hiddenColumns, lifetimes,
    within and rates members (:func:`strip_excluded` drops them) has no extension as far as ``G`` is
    concerned, so its ``G`` is the one it had before the Simulation declared them.
    """
    if extension is None:
        return None
    bound = {
        LINKS_KEY,
        BRIDGES_KEY,
        ASSOCIATIONS_KEY,
        COUNTS_KEY,
        COPIES_KEY,
        CONDITIONS_KEY,
        HISTORY_KEY,
        PROJECTS_KEY,
        *PROJECTION_KEYS,
        ASOF_KEY,
        OVERLAY_KEY,
        IDENTIFIERS_KEY,
        TEXT_KEY,
        HIDDEN_KEY,
        HIDDEN_COLUMNS_KEY,
        LIFETIMES_KEY,
        WITHIN_KEY,
        RATES_KEY,
    }
    if not keep_facts:
        bound.add(FACTS_KEY)
    if extension and set(extension) <= bound:
        return None
    return strip_excluded(extension, keep_facts=keep_facts)


@dataclass(frozen=True)
class SeamDigests:
    """``H`` and ``G`` for one emit, and the entropy ``H`` contributes."""

    h: DigestRef
    g: DigestRef

    @property
    def entropy_bytes(self) -> bytes:
        """``H``'s 32 raw bytes -- KERNEL-SPEC §3's ``H_bytes`` for one emit."""
        return digest_bytes(self.h.value)


def seam_digests(
    contract_document: Mapping[str, Any],
    emit: Mapping[str, Any],
    columns: Sequence[str],
    extension: Optional[Mapping[str, Any]] = None,
) -> SeamDigests:
    """Compute ``H`` and ``G`` for one emit in one pass."""
    return SeamDigests(
        h=seam_digest(contract_document, emit, columns, extension=extension),
        g=seam_reusable_digest(contract_document, emit, columns, extension=extension),
    )


def seam_entropy_bytes(digests: Sequence[SeamDigests]) -> bytes:
    """KERNEL-SPEC §3's ``H_bytes`` for a Simulation's whole ``emits[]``.

    "When a Simulation has several ``emits[]``, ``H_bytes`` is the sha256
    of the concatenation of the per-emit digests in ``emits[]`` order."
    The single-emit case is the digest's own bytes; both cases are
    :func:`flux_engine.core.seedtree.seam_bytes`, so the seam and the seed
    tree cannot disagree about the rule.
    """
    return seam_bytes([entry.h.value for entry in digests])


# ---------------------------------------------------------------------------
# The writer
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EmitResult:
    """What one closed emit stream is answerable for."""

    expose_id: str
    header: Mapping[str, Any]
    rows: int
    output_digest: DigestRef


@dataclass
class EmitWriter:
    """Renders, frames and digests one emit stream, then hands bytes to a sink.

    The order of operations is the point. A row is rendered against the
    compiled expose (KERNEL-SPEC §9), framed as ``JCS(array) + b"\\n"``
    (§8), folded into the running digest, and only then offered to the
    sink. A sink that drops every row, buffers them, or writes them to a
    socket that never connects changes nothing about the digest the run
    reports -- which is what makes ``NullSink`` a legitimate way to compute
    an ``outputDigest`` without producing a file.

    The writer holds the framed lines so the stream can be re-digested and
    the rows re-read after close; a caller that only wants the digest can
    pass ``retain_lines=False``, and then no line is handed out. The lines
    are held as blocks, each one or more whole lines in row order (a slice's
    :func:`frame_block`, or one line written alone), so a stream of a few
    million rows is a few objects, not one object a row.
    """

    expose: CompiledExpose
    contract_digest: DigestRef
    sink: Optional[EmitSink] = None
    retain_lines: bool = True

    _header: Optional[Dict[str, Any]] = field(default=None, init=False, repr=False)
    _blocks: List[bytes] = field(default_factory=list, init=False, repr=False)
    _rows: int = field(default=0, init=False)
    _opened: bool = field(default=False, init=False)
    _closed: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        self._header = emit_header_document(self.expose, self.contract_digest)

    @classmethod
    def from_framed(
        cls,
        expose: CompiledExpose,
        contract_digest: DigestRef,
        lines: Iterable[bytes],
        *,
        retain_lines: bool = True,
    ) -> "EmitWriter":
        """A closed writer over *lines* that ``row_line(render_row(row))`` framed elsewhere, in order.

        No sink: no row passes through the writer, but it answers as one that
        wrote the rows itself.
        """
        framed = list(lines)
        return cls.from_blocks(
            expose,
            contract_digest,
            [b"".join(framed)],
            rows=len(framed),
            retain_lines=retain_lines,
        )

    @classmethod
    def from_blocks(
        cls,
        expose: CompiledExpose,
        contract_digest: DigestRef,
        blocks: Iterable[bytes],
        *,
        rows: int,
        retain_lines: bool = True,
    ) -> "EmitWriter":
        """A closed writer over *blocks* of framed lines, in order, that hold *rows* lines.

        The pipeline's workers frame the rows when a run has more than one job,
        one block a slice (:func:`frame_block`). No sink: no row passes through
        the writer, but it answers as one that wrote the rows itself.
        """
        writer = cls(expose=expose, contract_digest=contract_digest, retain_lines=retain_lines)
        writer._blocks = [block for block in blocks if block]
        writer._rows = rows
        writer._opened = True
        writer._closed = True
        return writer

    # -- lifecycle ----------------------------------------------------------

    @property
    def header(self) -> Mapping[str, Any]:
        """§8's header document for this stream."""
        assert self._header is not None  # set in __post_init__
        return self._header

    @property
    def rows(self) -> int:
        """How many rows have been written."""
        return self._rows

    @property
    def closed(self) -> bool:
        """Whether :meth:`close` has run."""
        return self._closed

    def open(self) -> "EmitWriter":
        """Open the sink with this stream's header. Idempotent it is not."""
        if self._opened:
            raise FluxError(FLX_3301, f"expose {self.expose.expose_id!r}: already open")
        self._opened = True
        if self.sink is not None:
            self.sink.open(self._sink_header())
        return self

    def _sink_header(self) -> EmitHeader:
        return EmitHeader(
            expose_id=self.expose.expose_id,
            columns=self.expose.column_names,
            types=self.expose.type_names,
            contract_digest=self.contract_digest,
        )

    def write(self, row: Row) -> RenderedRow:
        """Render, frame, digest and forward one row. Returns what was written."""
        if self._closed:
            raise FluxError(FLX_3301, f"expose {self.expose.expose_id!r}: stream is closed")
        if not self._opened:
            raise FluxError(FLX_3301, f"expose {self.expose.expose_id!r}: write before open")
        rendered = render_row(row, self.expose, row_index=self._rows)
        self._blocks.append(row_line(rendered))
        self._rows += 1
        if self.sink is not None:
            self.sink.write(rendered)
        return rendered

    def write_all(self, rows: Iterable[Row]) -> int:
        """Write every row of *rows* in order; returns how many were written.

        A writer with no sink, or with the :class:`~flux_engine.seam.sinks.NullSink` that
        drops every row, frames the rows a column at a time (:func:`frame_rows`): no sink
        reads a rendered row, so the lines are all it needs. Any other sink is offered each
        rendered row, one at a time.
        """
        from flux_engine.seam.sinks import NullSink

        if (
            self._closed
            or not self._opened
            or not (self.sink is None or type(self.sink) is NullSink)
        ):
            for row in rows:
                self.write(row)
            return self._rows
        batch = rows if isinstance(rows, (list, tuple)) else list(rows)
        block, count = frame_block(batch, self.expose, first_row=self._rows)
        if block:
            self._blocks.append(block)
        self._rows += count
        if self.sink is not None:
            for _ in range(count):
                self.sink.write(())  # NullSink counts the row and keeps nothing of it
        return self._rows

    def close(self) -> EmitResult:
        """Close the sink and return the stream's :class:`EmitResult`.

        Safe to call twice: the second call returns the same result rather
        than closing a sink the run already released. The sink is closed
        even when the digest computation is the last thing that happens, so
        a caller using ``try/finally`` never leaks a handle.
        """
        if not self._opened:
            raise FluxError(FLX_3301, f"expose {self.expose.expose_id!r}: close before open")
        if not self._closed:
            self._closed = True
            if self.sink is not None:
                self.sink.close()
        return self.result()

    # -- what the stream is answerable for ----------------------------------

    def result(self) -> EmitResult:
        """The stream's :class:`EmitResult` as of now."""
        return EmitResult(
            expose_id=self.expose.expose_id,
            header=self.header,
            rows=self._rows,
            output_digest=self.output_digest(),
        )

    def output_digest(self) -> DigestRef:
        """§8's ``outputDigest`` over the rows written so far."""
        return output_digest(
            self.header,
            self._blocks,
            subject=f"outputDigest:{self.expose.expose_id}",
        )

    def _retained(self) -> List[bytes]:
        if not self.retain_lines:
            raise FluxError(
                FLX_3301,
                f"expose {self.expose.expose_id!r}: this writer was built with "
                "retain_lines=False, so the framed lines were not kept",
            )
        return self._blocks

    def lines(self) -> Tuple[bytes, ...]:
        """The framed NDJSON lines, when the writer was asked to retain them."""
        return tuple(self.iter_lines())

    def iter_lines(self) -> Iterator[bytes]:
        """The framed NDJSON lines one at a time, without holding them all at once."""
        for block in self._retained():
            yield from block_lines(block)

    def blocks(self) -> Tuple[bytes, ...]:
        """The framed lines as the blocks the writer holds, in order; they join to :meth:`stream_bytes`."""
        return tuple(self._retained())

    def stream_bytes(self) -> bytes:
        """The concatenated row block -- the NDJSON payload without the header."""
        blocks = self._retained()
        return blocks[0] if len(blocks) == 1 else b"".join(blocks)

    def __enter__(self) -> "EmitWriter":
        return self.open()

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        # §8's sink contract: close() runs on the failure path too.
        if self._opened and not self._closed:
            self.close()
