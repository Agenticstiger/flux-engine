# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The parameter register: where each number a run declares came from.

docs/spec/PARAMETER-REGISTER-SPEC.md. A Simulation can say, for the numbers its
run reads, what each one rests on: a statistic of the profile it pins, a place
in the FLUID contract it emits from (register format 1-1-0), an assumption with
its reason, or a default. It says so in one list under the engine's namespace,
beside the pin those citations depend on, and it may list the statistics of the
pinned profile that no number rests on, each with its reason (``unused``,
register format 1-2-0)::

    extensions:
      com.agentics.flux/1:
        profile:
          digest: sha256:...
        parameters:
          - document: q3-retention-world
            pointer: /spec/population/size
            source: profile
            statistic: { pointer: /tables/subscriber/rowCount }
          - document: jr-payment-recovery
            pointer: /spec/personaReactions/persona-pragmatic-family/successProbability
            source: assumption
            reason: The campaign team's estimate from the pilot.

**Every number is counted, named or not.** The register's denominator is not
its list of entries. It is every number the register counts (:func:`declared_numbers`):
every JSON number under ``spec`` in each document of the run's cast and in each
Playback bound to its World, and every number at a position the engine's own
namespace names (:data:`ENGINE_BLOCK_NUMBERS`): the numbers of ``emits`` and the scorecard's
thresholds, of the keys beside ``emits`` that declare how rows relate and fall in time
(``counts``, ``history``, ``lifetimes``, ``within``, ``rates``, ``conditions`` and the like) and
of the fidelity block's ``copula``. The numbers of what a patch or a consumer asks for are not
counted. A number no entry names is a ``default``, decided by the
engine rather than by an entry, as an SDMX observation with no status reads as
normal. So the shares always add up to every number the register counts, and a
register that names one number cannot report that number as all of them.

Seeds and the sweep identify runs rather than describe the world, and the
fidelity block's ``encoding`` and ``budget`` set how the check computes, so
they are not counted (:data:`NOT_PARAMETERS`, :data:`ENGINE_BLOCK_NUMBERS`).

**Addresses are RFC 6901 JSON Pointers**, into a document of the run named by
its id. A pointer to a mapping or a list names every number under it, and the
most specific entry decides a number. A statistic is cited by a pointer into the
pinned profile and the registered definition it lands in; ``plan`` checks each
citation against the profile it was handed (:func:`check_profile_citations`),
and nothing of the profile's values is copied anywhere.

**The register is a function of the bundle.** It reads the documents and the
pin, never the profile, so ``apply`` and ``replay`` rebuild exactly the record
the plan's digest names without being handed the profile.

Prior art, as patterns: the ODD protocol's rule that every parameter value
states its basis (Grimm et al. 2020); W3C PROV-O's ``wasDerivedFrom`` and
``hadPrimarySource`` for a measured number, ``wasAttributedTo`` for an
assumption; SDMX ``OBS_STATUS``, a status per observation that reads as
normal when absent; RFC 6901 for the addresses.
"""

from __future__ import annotations

import re
import sys
import unicodedata
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import (
    TYPE_CHECKING,
    Any,
    Dict,
    FrozenSet,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
    Union,
)

from flux_engine.core.canonical import canonicalise, nfc
from flux_engine.core.errors import ErrorCode, FluxError, register
from flux_engine.seam.coverage import printable
from flux_stats import registry as _stats_registry
from flux_stats.cliques import CLIQUE_DEFINITION, CLIQUE_DEFINITION_2
from flux_stats.profile import NULL_COUNT_2
from flux_stats.rank_correlation import RANK_IDENTIFIERS
from flux_stats.spelling import refuse as _refuse_profile

if TYPE_CHECKING:
    from flux_engine.store.dense import DenseTable

__all__ = [
    "BLOCK_CELLS",
    "DEFINITIONS_ADDED_1_4",
    "ENGINE_BLOCK_NUMBERS",
    "NUMBERS_ADDED_1_4",
    "MOST_GIVEN",
    "FLX_3113",
    "FLX_3716",
    "FLX_3717",
    "NOT_PARAMETERS",
    "PARAMETERS_KEY",
    "RESPONSE_CONTROL",
    "RESPONSE_EFFECT",
    "SOURCES_1_0",
    "SOURCES_1_2",
    "SOURCES_1_3",
    "SOURCES_1_4",
    "SOURCES_1_5",
    "UNUSED_KEY",
    "Calibration",
    "Citation",
    "ContractCitation",
    "DeclaredBlock",
    "DeclaredNumber",
    "DerivedEntry",
    "ParameterRegister",
    "PlacesUnder",
    "RegisterEntry",
    "RegisterIndex",
    "RegisteredBlock",
    "RegisteredNumber",
    "ResponseEstimate",
    "ResponseInterval",
    "Source",
    "UnusedStatistic",
    "add_response_estimates",
    "build_parameter_register",
    "changed_by_overlay",
    "check_contract_citations",
    "check_profile_citations",
    "cited_definition",
    "declared_numbers",
    "parse_pointer",
    "refused_in_table",
    "read_parameters_block",
    "read_unused_block",
    "render_pointer",
]

FLX_3113 = register(
    "FLX-3113",
    "a parameter cites a statistic the pinned profile does not publish",
    "docs/spec/PARAMETER-REGISTER-SPEC.md: an entry of "
    "extensions['com.agentics.flux/1'].parameters whose source is `profile` cites a "
    "statistic by a JSON Pointer into the profile the Simulation pins, and `plan` reads "
    "that pointer in the profile it is handed. The pointer has to reach a statistic or a "
    "metric (or a part of one) whose `definition` is the one the entry names, or a "
    "table's `rowCount`, and nothing on the way may be withheld. A statistic listed in "
    "extensions['com.agentics.flux/1'].unused is read the same way, and may also name an "
    "entry of the profile that holds statistics, whole, by the pointer of the entry and "
    "with no `definition`: a calendar entry, a date pair, an exposure, a history, or one "
    "tracked column of a history. An item that gives a `definition` at such a pointer is "
    "refused, as is one that gives a `definition` at a table the profile publishes whole "
    "under `references`, which is named by its pointer alone. A profile overlay "
    "adds two causes: a `profile` entry that cites a number the declared overlay changed, "
    "which names the overlay and has to say `source: overlay` with the overlay's name, "
    "and an `overlay` entry whose pointer reaches no statistic of the overlaid profile "
    "(the pinned profile with the patch merged in), read by the same rules. The message "
    "says which entry and what is wrong, and never quotes a value. Point the entry at a "
    "statistic the profile publishes, or give the number another source: an assumption, "
    "with its reason. Nothing was written.",
)

FLX_3716 = register(
    "FLX-3716",
    "a calibrated parameter declares a held-out gap larger than its tolerance",
    "docs/spec/PARAMETER-REGISTER-SPEC.md: an entry whose source is `calibrated` records, in "
    "calibration.heldOut, the largest gap of the held-out check and the tolerance it was held to. "
    "A value is calibrated only when it passed that check, so an entry whose largestGap is "
    "larger than its tolerance is refused. The engine does not re-run the fit: the bundle "
    "declares the held-out evidence with the digests it names, and a record that contradicts "
    "itself cannot be read as a fit that held. Nothing was written.",
)

FLX_3717 = register(
    "FLX-3717",
    "a calibration names a number inside a large stored table",
    "docs/spec/PARAMETER-REGISTER-SPEC.md: the register lists the cells of a stored weight table "
    "of more than 4,194,304 cells as blocks, whose values are in the bundle's store and not in the "
    "Simulation's text. fluxsim calibrate --fit moves a number by rewriting it where the document "
    "spells it, so a parameter of the calibration block, or a `calibrated` entry of the register, "
    "that names such a table or a place in it is refused. The message names the table and the row. "
    "Fit another number, such as one of the columns the table is given, or publish the fitted "
    "table in a profile and write the bundle again. Nothing was run.",
)

#: The key under the engine's namespace that holds the register.
PARAMETERS_KEY = "parameters"

#: The key under the engine's namespace that lists the statistics of the pinned
#: profile no number of the run rests on, each with its reason (register format 1-2-0).
UNUSED_KEY = "unused"


class Source(str, Enum):
    """What a number rests on. The order is the order every report lists them in.

    ``contract`` came with register format 1-1-0, and ``overlay`` and ``calibrated`` with
    1-3-0. A register no entry of which names any of them is a format 1-0-0 register, and
    lists the three sources that format knows (:meth:`ParameterRegister.sources`).
    """

    PROFILE = "profile"
    CONTRACT = "contract"
    OVERLAY = "overlay"
    ASSUMPTION = "assumption"
    DEFAULT = "default"
    CALIBRATED = "calibrated"


#: The sources of register format 1-0-0, in report order.
SOURCES_1_0: Tuple["Source", ...] = (Source.PROFILE, Source.ASSUMPTION, Source.DEFAULT)

#: The sources of register formats 1-1-0 and 1-2-0, in report order.
SOURCES_1_2: Tuple["Source", ...] = (
    Source.PROFILE,
    Source.CONTRACT,
    Source.ASSUMPTION,
    Source.DEFAULT,
)

#: The sources of register format 1-3-0, in report order.
SOURCES_1_3: Tuple["Source", ...] = (
    Source.PROFILE,
    Source.CONTRACT,
    Source.OVERLAY,
    Source.ASSUMPTION,
    Source.DEFAULT,
    Source.CALIBRATED,
)

#: The sources of register format 1-4-0, in report order: those of format 1-3-0.
SOURCES_1_4: Tuple["Source", ...] = SOURCES_1_3

#: The sources of register format 1-5-0, in report order: those of format 1-4-0.
SOURCES_1_5: Tuple["Source", ...] = SOURCES_1_4

#: The most cells a stored weight table may have and still be listed number by number. A larger one is
#: listed as blocks (register format 1-5-0). It is the most cells a bundle could store before blocks
#: were known, so every bundle that ran then keeps its record, and it does not follow the cap of the
#: clique-table media type (ADR 0021, second amendment of 2026-12-22).
BLOCK_CELLS = 4_194_304

#: Every key one register entry may carry. Closed, as the namespace is.
_ENTRY_KEYS: FrozenSet[str] = frozenset(
    {
        "document",
        "pointer",
        "source",
        "statistic",
        "contract",
        "reason",
        "overlay",
        "replacedBy",
        "calibration",
    }
)
_CITATION_KEYS: FrozenSet[str] = frozenset({"pointer", "definition"})
#: Every key one ``unused`` item may carry.
_UNUSED_ITEM_KEYS: FrozenSet[str] = frozenset({"statistic", "reason"})
_CONTRACT_CITATION_KEYS: FrozenSet[str] = frozenset({"productRef", "pointer"})

#: The longest reason an entry may give. A reason is a sentence for a reader of
#: the evidence, not a document of its own.
MAX_REASON_LENGTH = 1000

#: Numbers under ``spec`` that are not parameters, by kind: the seeds and the
#: sweep say which runs are made, not what the world is like. A position
#: names the number itself or a mapping every number under which is left out.
NOT_PARAMETERS: FrozenSet[Tuple[str, Tuple[str, ...]]] = frozenset(
    {
        ("World", ("spec", "seed")),
        ("Simulation", ("spec", "seed")),
        ("Simulation", ("spec", "sweep")),
        ("Experiment", ("spec", "assignment", "seed")),
    }
)


def _shape(*prefix: str) -> Tuple[Tuple[str, ...], ...]:
    """The numbers of a shape over counts at *prefix*: ``{levels, levelWeights}`` or ``{bins, binWeights}``."""
    return (
        prefix + ("levels", "#"),
        prefix + ("levelWeights", "#"),
        prefix + ("bins", "#"),
        prefix + ("binWeights", "#"),
    )


def _histogram(*prefix: str) -> Tuple[Tuple[str, ...], ...]:
    return (prefix + ("bins", "#"), prefix + ("binWeights", "#"))


def _dwell(*prefix: str) -> Tuple[Tuple[str, ...], ...]:
    """A dwell: a histogram with an ``open`` weight, or an exponential's ``mean`` and ``open``."""
    return (*_histogram(*prefix), prefix + ("open",), prefix + ("mean",))


#: Where the namespace's other keys hold a number (ADR 0016, 0017, 0022, 0024, 0025, 0027, 0028):
#: ``facts``, ``counts``, ``history``, the projections, ``lifetimes``, ``within``, ``rates``,
#: ``conditions`` and the sentinels of ``links``. Each key's closed key set is the one its reader
#: reads, and a test keeps the two in step. A ``levels`` list over the levels of a column is names,
#: not numbers, and so is not here.
_OTHER_KEYS: Tuple[Tuple[str, ...], ...] = (
    ("facts", "#", "tolerance"),
    ("links", "#", "sentinels", "*"),
    ("counts", "#", "minChildren"),
    ("counts", "#", "tolerance"),
    *_shape("counts", "#", "children"),
    ("counts", "#", "childrenGiven", "*", "#"),
    ("history", "#", "entities"),
    ("history", "#", "parent", "minChildren"),
    *_shape("history", "#", "parent", "children"),
    *_shape("history", "#", "versions"),
    *_histogram("history", "#", "start"),
    *_histogram("history", "#", "length"),
    ("history", "#", "tracked", "#", "initial", "levelWeights", "#"),
    ("history", "#", "tracked", "#", "transitions", "*", "*"),
    ("history", "#", "reasons", "levelWeights", "#"),
    ("history", "#", "untracked"),
    ("history", "#", "end", "share"),
    *_histogram("events", "#", "lag"),
    ("periods", "#", "kinds", "#", "count"),
    ("periods", "#", "kinds", "#", "count", "levels", "#"),
    ("periods", "#", "kinds", "#", "count", "levelWeights", "#"),
    ("lifetimes", "#", "target"),
    *_dwell("lifetimes", "#", "duration"),
    *_dwell("lifetimes", "#", "duration", "states", "*"),
    *_dwell("lifetimes", "#", "duration", "otherwise"),
    ("within", "#", "target"),
    *_histogram("within", "#", "offset"),
    ("rates", "#", "month", "#"),
    ("rates", "#", "dayOfWeek", "#"),
    ("rates", "#", "hourOfWeek", "#"),
    ("conditions", "*", "#", "count"),
    ("identifiers", "*", "*", "shares", "*"),
    ("text", "columns", "*", "*", "locales", "*"),
)


#: Where the engine's namespace holds a number, relative to the namespace.
#: ``*`` is any key of a mapping and ``#`` any index of a list. The fidelity
#: block spells most of its numbers as decimal strings, so the positions are
#: named rather than found by type, and a test keeps this list in step with
#: the block's closed key sets. Left out on purpose: ``encoding`` (the grid the
#: check computes on), ``budget`` (when the check runs), and the namespace's
#: ``profile``, ``strictCoverage`` and ``parameters``, which hold no parameter.
ENGINE_BLOCK_NUMBERS: Tuple[Tuple[str, ...], ...] = (
    ("emits", "*", "rows"),
    ("emits", "*", "fidelity", "records", "min"),
    ("emits", "*", "fidelity", "records", "max"),
    ("emits", "*", "fidelity", "columns", "*", "range", "min"),
    ("emits", "*", "fidelity", "columns", "*", "range", "max"),
    ("emits", "*", "fidelity", "columns", "*", "maxCardinality"),
    ("emits", "*", "fidelity", "columns", "*", "bins", "#"),
    ("emits", "*", "fidelity", "columns", "*", "binWeights", "#"),
    ("emits", "*", "fidelity", "columns", "*", "binWeightsGiven", "*", "#"),
    ("emits", "*", "fidelity", "columns", "*", "levels", "*"),
    ("emits", "*", "fidelity", "columns", "*", "levelWeightsGiven", "*", "*"),
    ("emits", "*", "fidelity", "columns", "*", "mean"),
    ("emits", "*", "fidelity", "columns", "*", "stddev"),
    ("emits", "*", "fidelity", "columns", "*", "rate"),
    ("emits", "*", "fidelity", "columns", "*", "nullFraction"),
    ("emits", "*", "fidelity", "columns", "*", "identifierLength"),
    ("emits", "*", "fidelity", "properties", "#", "tolerance", "value"),
    ("emits", "*", "fidelity", "properties", "#", "tolerance", "max"),
    ("emits", "*", "fidelity", "properties", "#", "bins", "#"),
    ("emits", "*", "fidelity", "properties", "#", "level"),
    ("emits", "*", "fidelity", "properties", "#", "minVariance"),
    ("emits", "*", "fidelity", "relationships", "#", "rules", "#", "tolerance", "value"),
    ("emits", "*", "fidelity", "relationships", "#", "rules", "#", "tolerance", "max"),
    ("emits", "*", "fidelity", "relationships", "#", "expressions", "#", "bins", "#"),
    ("emits", "*", "fidelity", "relationships", "#", "expressions", "#", "tolerance", "value"),
    ("emits", "*", "fidelity", "relationships", "#", "expressions", "#", "tolerance", "max"),
    ("emits", "*", "invariants", "*", "target"),
    ("emits", "*", "invariants", "*", "distribution", "bins", "#"),
    ("emits", "*", "invariants", "*", "distribution", "binWeights", "#"),
    ("emits", "*", "rules", "#", "target"),
    ("emits", "*", "rules", "#", "distribution", "bins", "#"),
    ("emits", "*", "rules", "#", "distribution", "binWeights", "#"),
    ("emits", "*", "rules", "#", "mustBe"),
    ("emits", "*", "rules", "#", "mustBeLessThan"),
    ("emits", "*", "rules", "#", "mustBeLessOrEqualTo"),
    ("emits", "*", "rules", "#", "mustBeGreaterThan"),
    ("emits", "*", "rules", "#", "mustBeGreaterOrEqualTo"),
    ("emits", "*", "rules", "#", "mustBeBetween", "#"),
    ("scorecard", "thresholds", "overall", "*"),
    ("scorecard", "thresholds", "dimensions", "*", "*"),
    ("scorecard", "thresholds", "tables", "*", "*"),
)

#: The positions register format 1-4-0 adds: the copula's rank correlations
#: (SEAM-FIDELITY-SPEC.md section 2) and the numbers of the keys beside ``emits``. A record that
#: counts a number at one is format 1-4-0.
NUMBERS_ADDED_1_4: Tuple[Tuple[str, ...], ...] = (
    ("emits", "*", "fidelity", "copula", "rankCorrelations", "pairs", "#", "value"),
    *_OTHER_KEYS,
)
ENGINE_BLOCK_NUMBERS = ENGINE_BLOCK_NUMBERS + NUMBERS_ADDED_1_4

#: The definitions a citation could not name before register format 1-4-0 (``cliqueMarginal/1``
#: was always citable, and a record that names it keeps its format).
DEFINITIONS_ADDED_1_4: FrozenSet[str] = frozenset({*RANK_IDENTIFIERS, CLIQUE_DEFINITION_2})

#: The most columns a ``given`` may list (docs/spec/SEAM-FIDELITY-SPEC.md section 2). A column
#: drawn given several columns nests its weight table one mapping deeper for each, so the numbers
#: sit at a position per depth, up to this one. The generator refuses a longer list, so no number
#: is read that the register does not count.
MOST_GIVEN = 8

#: The positions of a weight table nested under two or more given columns: one more key for each.
_NESTED_GIVEN: Tuple[Tuple[str, ...], ...] = tuple(
    ("emits", "*", "fidelity", "columns", "*", "levelWeightsGiven") + ("*",) * (depth + 1)
    for depth in range(2, MOST_GIVEN + 1)
) + tuple(
    ("emits", "*", "fidelity", "columns", "*", "binWeightsGiven") + ("*",) * depth + ("#",)
    for depth in range(2, MOST_GIVEN + 1)
)
ENGINE_BLOCK_NUMBERS = ENGINE_BLOCK_NUMBERS + _NESTED_GIVEN

_ARRAY_INDEX = re.compile(r"0|[1-9][0-9]*")
_BAD_ESCAPE = re.compile(r"~(?![01])")

#: The status of a value a profile published (SDMX ``CL_CONF_STATUS``).
_FREE = "F"


# ---------------------------------------------------------------------------
# JSON Pointers (RFC 6901)
# ---------------------------------------------------------------------------


def parse_pointer(text: str) -> Tuple[str, ...]:
    """The reference tokens of the RFC 6901 JSON Pointer *text*.

    ``""`` is the whole document. Otherwise the pointer starts with ``/``, and in
    each token ``~1`` stands for ``/`` and ``~0`` for ``~`` (decoded in that
    order, as section 4 says). A ``~`` followed by anything else is not a
    pointer. Raises ``ValueError`` saying why.
    """
    if text == "":
        return ()
    if not text.startswith("/"):
        raise ValueError("a JSON Pointer is empty or starts with '/'")
    tokens = []
    for raw in text[1:].split("/"):
        if _BAD_ESCAPE.search(raw):
            raise ValueError("in a JSON Pointer, '~' is followed by '0' or '1'")
        tokens.append(nfc(raw.replace("~1", "/").replace("~0", "~")))
    return tuple(tokens)


def render_pointer(tokens: Sequence[str]) -> str:
    """The RFC 6901 spelling of *tokens*: the inverse of :func:`parse_pointer`."""
    return "".join("/" + token.replace("~", "~0").replace("/", "~1") for token in tokens)


def _child(node: Any, token: str) -> Any:
    """The member of *node* that *token* names; ``LookupError`` when there is none."""
    if isinstance(node, Mapping):
        for key, value in node.items():
            if nfc(str(key)) == token:
                return value
        raise LookupError(token)
    if isinstance(node, Sequence) and not isinstance(node, (str, bytes)):
        # An index with more digits than the list's length has is past its end,
        # and is not handed to int(), which refuses a string of 4301 digits.
        if (
            _ARRAY_INDEX.fullmatch(token)
            and len(token) <= len(str(len(node)))
            and int(token) < len(node)
        ):
            return node[int(token)]
        raise LookupError(token)
    raise LookupError(token)


def _resolve(document: Any, tokens: Sequence[str]) -> Any:
    """The value *tokens* reach in *document*; ``LookupError`` when they reach nothing."""
    node = document
    for token in tokens:
        node = _child(node, token)
    return node


def _resolved_depth(document: Any, tokens: Sequence[str]) -> Tuple[int, Any]:
    """How many of *tokens* resolve in *document*, and the node the last of them reaches."""
    node = document
    for depth, token in enumerate(tokens):
        try:
            node = _child(node, token)
        except LookupError:
            return depth, node
    return len(tokens), node


def _where_it_stops(document: Any, tokens: Sequence[str]) -> str:
    """Where a pointer that reaches nothing stops, and what is there instead.

    For a bundle document only: its keys are the author's own names, so a
    message may list them. A profile's are never listed (see
    :func:`check_profile_citations`).
    """
    depth, node = _resolved_depth(document, tokens)
    at = printable(render_pointer(tokens[:depth])) or "the document's root"
    missing = printable(tokens[depth]) if depth < len(tokens) else ""
    if len(missing) > 40:  # a message names a token, it does not reprint a long one
        missing = missing[:40] + "..."
    if isinstance(node, Mapping):
        keys = sorted(printable(nfc(str(key))) for key in node)
        listed = ", ".join(keys[:8]) + (", ..." if len(keys) > 8 else "")
        return f"{at} has no key {missing!r} (it has {listed or 'none'})"
    if isinstance(node, Sequence) and not isinstance(node, (str, bytes)):
        return f"{at} has no item {missing!r} (it has {len(node)}, from 0)"
    return f"{at} is a value, not a mapping or a list"


# ---------------------------------------------------------------------------
# The numbers a run declares
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DeclaredNumber:
    """One number the run reads: where it is, and its exact value as written."""

    document: str
    kind: str
    tokens: Tuple[str, ...]
    value: str
    #: Whether the number sits at a position register format 1-4-0 added
    #: (:data:`NUMBERS_ADDED_1_4`).
    added_1_4: bool = False

    @property
    def pointer(self) -> str:
        return render_pointer(self.tokens)


@dataclass(frozen=True)
class DeclaredBlock:
    """The cells of one stored weight table of more than :data:`BLOCK_CELLS` cells, as one item.

    ``tokens`` is where the table is, and each cell is a number of the run at a place under it: a
    name of each axis in turn. No cell is built: the table is the array its blob holds.
    """

    document: str
    kind: str
    tokens: Tuple[str, ...]
    table: "DenseTable" = field(repr=False, compare=False)

    @property
    def pointer(self) -> str:
        return render_pointer(self.tokens)

    @property
    def count(self) -> int:
        """How many numbers the block stands for."""
        return self.table.cells

    @property
    def digest(self) -> str:
        """The digest of the blob the cells are in."""
        return self.table.digest

    def cells_under(self, document: str, tokens: Tuple[str, ...]) -> int:
        """How many of the block's cells lie at or under a place at or below the table; else 0."""
        depth = len(self.tokens)
        if document != self.document or tokens[:depth] != self.tokens:
            return 0
        from flux_engine.store.dense import cells_under

        return cells_under(self.table, tokens[depth:])


#: What :func:`declared_numbers` lists: a number, or a stored table's cells as one block.
Declared = Union[DeclaredNumber, DeclaredBlock]


def _number_text(value: Any, *, strings: bool) -> Optional[str]:
    """*value*'s exact decimal text, or ``None`` when it is not a number.

    A YAML number arrives as an ``int`` or an exact ``Decimal`` (the bundle's
    loader makes no float), and is spelled as the canonical form spells it, so
    the record shows the number the author wrote. With *strings*, a decimal
    written out as text counts too, which is how the fidelity block writes one.
    A boolean is not a number.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, Decimal):
        return str(canonicalise(value))
    if strings and isinstance(value, str):
        return _decimal_text(value)
    return None


def _decimal_text(value: str) -> Optional[str]:
    """A string the fidelity block's readers read as a number, as canonical decimal text.

    The readers (:func:`flux_stats.fidelity._decimal_of`,
    :func:`flux_engine.generator.statistics.exact_decimal`) take whatever
    :class:`~decimal.Decimal` reads, ``"1e4"``, ``".5"`` and ``"+5"`` among
    them, so the register counts the same strings. Text that is no number, such
    as a timestamp bound, is not counted. A number too long to write out is
    refused by those readers' own rule (``FLX-5030``) before it is spelled. The
    record shows the canonical spelling (KERNEL-SPEC §2.1): no exponent, no
    sign on zero, and the declared scale kept.
    """
    from flux_engine.concordance.predicate import require_number_length

    try:
        number = Decimal(value.strip())
    except InvalidOperation:
        return None
    if not number.is_finite():
        return None
    return str(canonicalise(require_number_length(number, "a number the register counts")))


#: How :func:`_leaves` marks a step into a list. Not a string, so no mapping
#: key, ``"#"`` included, can be taken for one.
_LIST_STEP = None


def _leaves(
    node: Any, path: Tuple[str, ...], marks: Tuple[Optional[str], ...]
) -> List[Tuple[Tuple[str, ...], Tuple[Optional[str], ...], Any]]:
    """Every scalar under *node* in a fixed order, with its path and its steps.

    A step into a mapping is marked by the key, a step into a list by
    :data:`_LIST_STEP`. Mapping keys are visited in NFC code-point order and
    lists by index, so the order is a function of the document and nothing else.
    A stored table past :data:`BLOCK_CELLS` cells is one leaf, whole
    (:func:`_large_table`): its cells are not visited.
    """
    if _large_table(node) is not None:
        return [(path, marks, node)]
    found: List[Tuple[Tuple[str, ...], Tuple[Optional[str], ...], Any]] = []
    if isinstance(node, Mapping):
        for key in sorted(node, key=lambda item: nfc(str(item))):
            name = nfc(str(key))
            found.extend(_leaves(node[key], path + (name,), marks + (name,)))
    elif isinstance(node, Sequence) and not isinstance(node, (str, bytes)):
        for index, item in enumerate(node):
            found.extend(_leaves(item, path + (str(index),), marks + (_LIST_STEP,)))
    else:
        found.append((path, marks, node))
    return found


def _large_table(node: Any) -> Optional["DenseTable"]:
    """The stored table *node* is, when it has more than :data:`BLOCK_CELLS` cells; else ``None``.

    The loader holds such a table as its array, and only then is the module of that form loaded.
    """
    module = sys.modules.get("flux_engine.store.dense")
    if module is None or not isinstance(node, module.DenseNode):
        return None
    table: "DenseTable" = node.table
    return table if table.cells > BLOCK_CELLS else None


def _cell_marks(marks: Tuple[Optional[str], ...], table: "DenseTable") -> Tuple[Optional[str], ...]:
    """The steps to a cell of *table*, which is at *marks*: a key for each axis, or a bin's list step."""
    keys = tuple(axis[0] for axis in table.axes)
    return marks + (keys[:-1] + (_LIST_STEP,) if table.binned else keys)


def _matches(marks: Tuple[Optional[str], ...], pattern: Tuple[str, ...]) -> bool:
    """Whether a leaf's steps fit *pattern*: ``#`` is a list step, ``*`` any mapping key."""
    if len(marks) != len(pattern):
        return False
    for mark, part in zip(marks, pattern, strict=True):
        if part == "#":
            if mark is not _LIST_STEP:
                return False
        elif part == "*":
            if mark is _LIST_STEP:
                return False
        elif mark != part:
            return False
    return True


def _excluded(kind: str, path: Tuple[str, ...]) -> bool:
    return any(
        kind == excluded_kind and path[: len(prefix)] == prefix
        for excluded_kind, prefix in NOT_PARAMETERS
    )


def _spec_numbers(doc_id: str, kind: str, spec: Any) -> List[DeclaredNumber]:
    """Every JSON number under a document's ``spec``, except :data:`NOT_PARAMETERS`."""
    numbers: List[DeclaredNumber] = []
    for path, _marks, value in _leaves(spec, ("spec",), ("spec",)) if spec is not None else ():
        text = _number_text(value, strings=False)
        if text is not None and not _excluded(kind, path):
            numbers.append(DeclaredNumber(doc_id, kind, path, text))
    return numbers


def _engine_block_numbers(
    doc_id: str, kind: str, document: Mapping[str, Any], namespace: str
) -> List[Declared]:
    """The numbers at :data:`ENGINE_BLOCK_NUMBERS` in the Simulation's own *namespace* block."""
    extensions = document.get("extensions")
    block = extensions.get(namespace) if isinstance(extensions, Mapping) else None
    if not isinstance(block, Mapping):
        return []
    numbers: List[Declared] = []
    for path, marks, value in _leaves(block, ("extensions", namespace), ()):
        table = _large_table(value)
        if table is not None:
            marks = _cell_marks(marks, table)
        if not any(_matches(marks, pattern) for pattern in ENGINE_BLOCK_NUMBERS):
            continue
        if table is not None:
            numbers.append(DeclaredBlock(doc_id, kind, path, table))
            continue
        text = _number_text(value, strings=True)
        if text is not None:
            added = any(_matches(marks, pattern) for pattern in NUMBERS_ADDED_1_4)
            numbers.append(DeclaredNumber(doc_id, kind, path, text, added))
    return numbers


def counted_positions(block: Any, keys: FrozenSet[str]) -> List[Tuple[str, ...]]:
    """The paths, relative to the namespace *block*, of every counted number under one of its *keys*.

    The positions are those :func:`declared_numbers` counts, found in the document itself, so a
    number added to a key's closed set is found without a list of members kept beside it.
    """
    if not isinstance(block, Mapping):
        return []
    found: List[Tuple[str, ...]] = []
    for path, marks, value in _leaves(block, (), ()):
        if (
            path[:1]
            and path[0] in keys
            and any(_matches(marks, item) for item in ENGINE_BLOCK_NUMBERS)
        ):
            if _number_text(value, strings=True) is not None:
                found.append(path)
    return found


def declared_numbers(
    documents: Mapping[str, Mapping[str, Any]], *, simulation_id: str, namespace: str
) -> Tuple[Declared, ...]:
    """Every number the register counts, in the order every record lists them.

    *documents* are the run's documents by id: its cast and the Playbacks bound
    to its World. Documents are taken in NFC order of their ids. Under each
    ``spec``, every JSON number counts except :data:`NOT_PARAMETERS`; in the
    Simulation's own *namespace*, the numbers at :data:`ENGINE_BLOCK_NUMBERS`.
    The cells of a stored table past :data:`BLOCK_CELLS` cells are one
    :class:`DeclaredBlock` in their place.
    """
    numbers: List[Declared] = []
    for doc_id in sorted(documents, key=nfc):
        document = documents[doc_id]
        kind = str(document.get("kind", ""))
        numbers.extend(_spec_numbers(doc_id, kind, document.get("spec")))
        if doc_id == simulation_id:
            numbers.extend(_engine_block_numbers(doc_id, kind, document, namespace))
    return tuple(numbers)


# ---------------------------------------------------------------------------
# The declaration
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Citation:
    """A statistic of the pinned profile: a pointer into it, and the definition it lands in."""

    pointer: str
    tokens: Tuple[str, ...]
    definition: Optional[str] = None

    def as_document(self) -> Dict[str, Any]:
        document: Dict[str, Any] = {"pointer": self.pointer}
        if self.definition is not None:
            document["definition"] = self.definition
        return document


@dataclass(frozen=True)
class ContractCitation:
    """A position in a FLUID contract the run emits from: the contract's id and a pointer into it."""

    product_ref: str
    pointer: str
    tokens: Tuple[str, ...]

    def as_document(self) -> Dict[str, Any]:
        return {"productRef": self.product_ref, "pointer": self.pointer}


@dataclass(frozen=True)
class RegisterEntry:
    """One entry of the register, as declared: the numbers it names and their source."""

    index: int
    document: str
    pointer: str
    tokens: Tuple[str, ...]
    source: Source
    citation: Optional[Citation] = None
    reason: Optional[str] = None
    #: How a message names the entry: the block's place in the Simulation and
    #: the entry's in the list, as the block's own refusals name it.
    label: str = ""
    #: A ``contract`` entry's citation: where in the contract its numbers come from.
    contract: Optional[ContractCitation] = None
    #: An ``overlay`` entry's overlay: the name the Simulation's ``overlay`` declares (register
    #: format 1-3-0). Its ``citation`` is a statistic of the overlaid profile.
    overlay: Optional[str] = None
    #: An ``assumption`` or ``default`` entry's ``replacedBy`` (register format 1-3-0): the statistic
    #: a profile of the contract would publish for the number, which would replace the assumption.
    replaced_by: Optional[Citation] = None
    #: A ``calibrated`` entry's record of the fit (register format 1-3-0).
    calibration: Optional["Calibration"] = None


@dataclass(frozen=True)
class UnusedStatistic:
    """A statistic of the pinned profile no number of the run rests on, and why."""

    index: int
    citation: Citation
    reason: str
    #: How a message names the item: the block's place in the Simulation and its index.
    label: str = ""

    def as_document(self) -> Dict[str, Any]:
        return {"statistic": self.citation.as_document(), "reason": self.reason}


def _registered_identifiers() -> FrozenSet[str]:
    """Every statistic and metric definition a profile can hold: a clique marginal's, a rank correlation's and a noisy null count's too."""
    return (
        # daysBetween/1 is a property of a fidelity block only: no profile holds it (ADR 0046).
        frozenset(
            entry.identifier
            for entry in _stats_registry.definitions()
            if entry.kind != "daysBetween"
        )
        | frozenset(metric.identifier for metric in _stats_registry.metrics())
        | frozenset({CLIQUE_DEFINITION, CLIQUE_DEFINITION_2, NULL_COUNT_2})
        | RANK_IDENTIFIERS
    )


def _reason(value: Any, where: str, code: ErrorCode) -> str:
    """A reason: one line of text, of at most :data:`MAX_REASON_LENGTH` characters."""
    if not isinstance(value, str) or not value.strip():
        raise FluxError(code, f"{where} is a non-empty string")
    text = nfc(value.strip())
    if len(text) > MAX_REASON_LENGTH:
        raise FluxError(code, f"{where} has at most {MAX_REASON_LENGTH} characters")
    if any(unicodedata.category(character) == "Cc" for character in text):
        raise FluxError(code, f"{where} is one line of text, with no control character")
    return text


def _pointer(value: Any, where: str, code: ErrorCode) -> Tuple[str, Tuple[str, ...]]:
    if not isinstance(value, str):
        raise FluxError(code, f"{where} is a JSON Pointer (RFC 6901), a string")
    try:
        return value, parse_pointer(value)
    except ValueError as error:
        raise FluxError(code, f"{where} is not a JSON Pointer: {error}") from None


def _citation(value: Any, where: str, code: ErrorCode) -> Citation:
    if not isinstance(value, Mapping):
        raise FluxError(code, f"{where} is a mapping holding 'pointer' and, mostly, 'definition'")
    unknown = sorted(str(key) for key in value if nfc(str(key)) not in _CITATION_KEYS)
    if unknown:
        raise FluxError(code, f"{where} declares {unknown}; it carries {sorted(_CITATION_KEYS)}")
    if "pointer" not in value:
        raise FluxError(code, f"{where} names the statistic with 'pointer'")
    text, tokens = _pointer(value["pointer"], f"{where}.pointer", code)
    if not tokens:
        raise FluxError(code, f"{where}.pointer names a part of the profile, not all of it")
    definition = value.get("definition")
    if definition is not None:
        if not isinstance(definition, str) or nfc(definition) not in _registered_identifiers():
            raise FluxError(
                code,
                f"{where}.definition is a registered statistic or metric, one of "
                f"{sorted(_registered_identifiers())}",
            )
        definition = nfc(definition)
    return Citation(pointer=text, tokens=tokens, definition=definition)


def _contract_citation(value: Any, where: str, code: ErrorCode) -> ContractCitation:
    """A ``contract`` entry's citation: ``productRef`` and a ``pointer`` into that contract."""
    if not isinstance(value, Mapping):
        raise FluxError(code, f"{where} is a mapping holding 'productRef' and 'pointer'")
    unknown = sorted(str(key) for key in value if nfc(str(key)) not in _CONTRACT_CITATION_KEYS)
    if unknown:
        raise FluxError(
            code, f"{where} declares {unknown}; it carries {sorted(_CONTRACT_CITATION_KEYS)}"
        )
    product_ref = value.get("productRef")
    if not isinstance(product_ref, str) or not product_ref:
        raise FluxError(
            code, f"{where}.productRef is the id of a contract the run emits from, a string"
        )
    if "pointer" not in value:
        raise FluxError(code, f"{where} names the position in the contract with 'pointer'")
    text, tokens = _pointer(value["pointer"], f"{where}.pointer", code)
    if not tokens:
        raise FluxError(code, f"{where}.pointer names a part of the contract, not all of it")
    return ContractCitation(product_ref=nfc(product_ref), pointer=text, tokens=tokens)


def read_parameters_block(
    block: Any, *, pinned: bool, where: str, code: ErrorCode, overlay: Optional[str] = None
) -> Tuple[RegisterEntry, ...]:
    """Read ``extensions["com.agentics.flux/1"].parameters``, or refuse it with *code*.

    The block is a list of entries, each a mapping with ``document``, ``pointer``
    and ``source``, and nothing else but what its source takes:

    * ``profile``: ``statistic``, a mapping with ``pointer`` (into the pinned
      profile) and ``definition`` (the registered definition it lands in; only a
      table's ``rowCount`` has none). A Simulation that pins no profile cannot
      cite one, so *pinned* must hold.
    * ``contract``: ``contract``, a mapping with ``productRef`` (a contract the
      run emits from) and ``pointer`` (into that contract). Whether the pointer
      reaches anything is :func:`check_contract_citations`' question.
    * ``overlay`` (register format 1-3-0): ``overlay``, the name of the overlay the
      Simulation declares (*overlay* is that name, or ``None`` when it declares none, and
      then no entry may cite one), and ``statistic``, a citation into the overlaid profile
      in the form a ``profile`` entry's takes.
    * ``assumption``: ``reason``, one line of text.
    * ``default``: optionally a ``reason``.

    Two entries that name the same number by the same pointer are refused: the
    second would decide nothing, or decide it differently. Whether a pointer
    reaches anything is :func:`build_parameter_register`'s question, which needs
    the run's documents.
    """
    if isinstance(block, (str, bytes, Mapping)) or not isinstance(block, Sequence):
        raise FluxError(code, f"{where} is a list of entries")
    entries: List[RegisterEntry] = []
    seen: Dict[Tuple[str, Tuple[str, ...]], int] = {}
    for index, raw in enumerate(block):
        entry = _read_entry(
            raw, index, at=f"{where}[{index}]", pinned=pinned, code=code, overlay=overlay
        )
        key = (entry.document, entry.tokens)
        if key in seen:
            raise FluxError(
                code,
                f"{entry.label} names the same numbers as {where}[{seen[key]}], "
                "by the same pointer",
            )
        seen[key] = index
        entries.append(entry)
    return tuple(entries)


def read_unused_block(
    block: Any, *, pinned: bool, where: str, code: ErrorCode
) -> Tuple[UnusedStatistic, ...]:
    """Read ``extensions["com.agentics.flux/1"].unused``, or refuse it with *code*.

    A list of items, each a mapping with ``statistic`` (a citation of the pinned
    profile, as a ``profile`` entry gives one) and ``reason`` (one line of text),
    and nothing else. A Simulation that pins no profile has nothing to list, so
    *pinned* must hold, and two items naming one statistic are refused. Whether a
    pointer reaches a published statistic is :func:`check_profile_citations`'
    question, which needs the profile.
    """
    if isinstance(block, (str, bytes, Mapping)) or not isinstance(block, Sequence):
        raise FluxError(code, f"{where} is a list of statistics, each with its reason")
    if not pinned:
        raise FluxError(
            code,
            f"{where} lists statistics of a profile, and the Simulation pins none under "
            "extensions['com.agentics.flux/1'].profile",
        )
    items: List[UnusedStatistic] = []
    seen: Dict[Tuple[str, ...], int] = {}
    for index, raw in enumerate(block):
        at = f"{where}[{index}]"
        if not isinstance(raw, Mapping):
            raise FluxError(code, f"{at} is a mapping")
        unknown = sorted(str(key) for key in raw if nfc(str(key)) not in _UNUSED_ITEM_KEYS)
        if unknown:
            raise FluxError(
                code, f"{at} declares {unknown}; an item carries {sorted(_UNUSED_ITEM_KEYS)}"
            )
        for required in ("statistic", "reason"):
            if required not in raw:
                raise FluxError(code, f"{at} names its '{required}'")
        citation = _citation(raw["statistic"], f"{at}.statistic", code)
        if citation.tokens in seen:
            raise FluxError(
                code, f"{at} names the same statistic as {where}[{seen[citation.tokens]}]"
            )
        seen[citation.tokens] = index
        items.append(
            UnusedStatistic(
                index=index,
                citation=citation,
                reason=_reason(raw["reason"], f"{at}.reason", code),
                label=at,
            )
        )
    return tuple(items)


def _read_entry(
    raw: Any, index: int, *, at: str, pinned: bool, code: ErrorCode, overlay: Optional[str] = None
) -> RegisterEntry:
    """One entry of the block, named *at* in a refusal, with what its source takes."""
    if not isinstance(raw, Mapping):
        raise FluxError(code, f"{at} is a mapping")
    unknown = sorted(str(key) for key in raw if nfc(str(key)) not in _ENTRY_KEYS)
    if unknown:
        raise FluxError(code, f"{at} declares {unknown}; an entry carries {sorted(_ENTRY_KEYS)}")
    for required in ("document", "pointer", "source"):
        if required not in raw:
            raise FluxError(code, f"{at} names its '{required}'")
    document = raw["document"]
    if not isinstance(document, str) or not document:
        raise FluxError(code, f"{at}.document is the id of a document of the run")
    pointer, tokens = _pointer(raw["pointer"], f"{at}.pointer", code)
    try:
        source = Source(nfc(str(raw["source"])))
    except ValueError:
        raise FluxError(
            code, f"{at}.source is one of {[source.value for source in Source]}"
        ) from None
    calibration = _calibration_fields(raw, source, at=at, code=code)
    citation, contract, reason = _source_fields(raw, source, at=at, pinned=pinned, code=code)
    overlay_name = _overlay_name(raw, source, at=at, declared=overlay, code=code)
    replaced_by = _replaced_by(raw, source, at=at, code=code)
    return RegisterEntry(
        index=index,
        document=nfc(document),
        pointer=pointer,
        tokens=tokens,
        source=source,
        citation=citation,
        reason=reason,
        label=at,
        contract=contract,
        overlay=overlay_name,
        replaced_by=replaced_by,
        calibration=calibration,
    )


def _source_fields(
    raw: Mapping[str, Any], source: Source, *, at: str, pinned: bool, code: ErrorCode
) -> Tuple[Optional[Citation], Optional[ContractCitation], Optional[str]]:
    """What the entry's *source* takes: a citation of the profile or the contract, or a reason.

    Each source takes its own key and refuses the others': ``statistic`` for
    ``profile``, ``contract`` for ``contract``, ``reason`` for the other two.
    """
    if "statistic" in raw and source not in (Source.PROFILE, Source.OVERLAY):
        raise FluxError(
            code, f"{at}: only a number from the profile or an overlay names a 'statistic'"
        )
    if "contract" in raw and source is not Source.CONTRACT:
        raise FluxError(code, f"{at}: only a number from the contract names a 'contract'")
    if source is Source.PROFILE:
        return _profile_fields(raw, at=at, pinned=pinned, code=code), None, None
    if source is Source.OVERLAY:
        return _overlay_fields(raw, at=at, pinned=pinned, code=code), None, None
    if source is Source.CONTRACT:
        return None, _contract_fields(raw, at=at, code=code), None
    if source is Source.CALIBRATED:
        if "reason" in raw:
            raise FluxError(code, f"{at}: a calibrated number carries no 'reason'")
        return None, None, None
    if source is Source.ASSUMPTION and "reason" not in raw:
        raise FluxError(code, f"{at}: an assumption gives its 'reason'")
    if "reason" in raw:
        return None, None, _reason(raw["reason"], f"{at}.reason", code)
    return None, None, None


def _profile_fields(raw: Mapping[str, Any], *, at: str, pinned: bool, code: ErrorCode) -> Citation:
    """A ``profile`` entry's citation; it gives no reason, and its Simulation pins a profile."""
    if "reason" in raw:
        raise FluxError(code, f"{at}: a number from the profile carries no 'reason'")
    if "statistic" not in raw:
        raise FluxError(code, f"{at}: a number from the profile names its 'statistic'")
    if not pinned:
        raise FluxError(
            code,
            f"{at} cites the profile, and the Simulation pins none under "
            "extensions['com.agentics.flux/1'].profile",
        )
    return _citation(raw["statistic"], f"{at}.statistic", code)


def _replaced_by(
    raw: Mapping[str, Any], source: Source, *, at: str, code: ErrorCode
) -> Optional[Citation]:
    """An entry's ``replacedBy``: the statistic a profile would publish for an assumed number.

    Only an ``assumption`` or a ``default`` takes one: a number that rests on the profile, the
    contract or an overlay has nothing to be replaced by. It is a citation (``pointer`` and
    ``definition``) into a profile of the contract, one the Simulation does not pin and ``plan``
    does not read, so it is read for its form alone.
    """
    if "replacedBy" not in raw:
        return None
    if source not in (Source.ASSUMPTION, Source.DEFAULT):
        raise FluxError(
            code, f"{at}: only an assumption or a default names what would replace it, 'replacedBy'"
        )
    return _citation(raw["replacedBy"], f"{at}.replacedBy", code)


def _overlay_fields(raw: Mapping[str, Any], *, at: str, pinned: bool, code: ErrorCode) -> Citation:
    """An ``overlay`` entry's citation of the overlaid profile; it gives no reason."""
    if "reason" in raw:
        raise FluxError(code, f"{at}: a number from an overlay carries no 'reason'")
    if "statistic" not in raw:
        raise FluxError(
            code, f"{at}: a number from an overlay names its 'statistic' in the overlaid profile"
        )
    if not pinned:
        raise FluxError(
            code,
            f"{at} cites an overlay of the profile, and the Simulation pins none under "
            "extensions['com.agentics.flux/1'].profile",
        )
    return _citation(raw["statistic"], f"{at}.statistic", code)


def _overlay_name(
    raw: Mapping[str, Any], source: Source, *, at: str, declared: Optional[str], code: ErrorCode
) -> Optional[str]:
    """The overlay an entry names: required of an ``overlay`` entry, refused of any other.

    It has to be the one the Simulation declares: an entry cannot cite an overlay the run does not
    carry.
    """
    if source is not Source.OVERLAY:
        if "overlay" in raw:
            raise FluxError(code, f"{at}: only a number from an overlay names an 'overlay'")
        return None
    name = raw.get("overlay")
    if not isinstance(name, str) or not name:
        raise FluxError(code, f"{at}: a number from an overlay names its 'overlay', a name")
    if declared is None:
        raise FluxError(
            code,
            f"{at} cites the overlay {printable(name)!r}, and the Simulation declares none under "
            "extensions['com.agentics.flux/1'].overlay",
        )
    if nfc(name) != declared:
        raise FluxError(
            code,
            f"{at}.overlay names {printable(name)!r}, and the Simulation declares the overlay "
            f"{printable(declared)!r}",
        )
    return declared


def _contract_fields(raw: Mapping[str, Any], *, at: str, code: ErrorCode) -> ContractCitation:
    """A ``contract`` entry's citation; it gives no reason."""
    if "reason" in raw:
        raise FluxError(code, f"{at}: a number from the contract carries no 'reason'")
    if "contract" not in raw:
        raise FluxError(code, f"{at}: a number from the contract names its place there, 'contract'")
    return _contract_citation(raw["contract"], f"{at}.contract", code)


# ---------------------------------------------------------------------------
# The register
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RegisteredNumber:
    """A number and its source. ``entry`` is ``None`` for a default no entry named."""

    number: DeclaredNumber
    source: Source
    entry: Optional[RegisterEntry] = None


@dataclass(frozen=True)
class RegisteredBlock:
    """The cells of a stored table that one entry decides, or that none does, counted and not listed.

    ``tokens`` is where they are: the entry's own place when that is in the table, else the table's.
    A cell under it that a more specific entry decides is counted in that entry's block instead.
    """

    block: DeclaredBlock
    tokens: Tuple[str, ...]
    count: int
    source: Source
    entry: Optional[RegisterEntry] = None
    #: How many of the register's single numbers a record lists before this block.
    position: int = 0

    @property
    def pointer(self) -> str:
        return render_pointer(self.tokens)


@dataclass(frozen=True)
class ParameterRegister:
    """Every number the run reads, each with its source, and the entries that gave them.

    ``numbers`` holds the numbers listed one by one, and ``blocks`` the cells of the stored tables
    past :data:`BLOCK_CELLS` cells: ``declared`` and :meth:`counts` count both.
    """

    simulation_id: str
    profile_digest: Optional[str]
    entries: Tuple[RegisterEntry, ...]
    numbers: Tuple[RegisteredNumber, ...]
    #: The statistics of the pinned profile no number rests on, when the Simulation
    #: lists them (register format 1-2-0); ``None`` when it does not.
    unused: Optional[Tuple[UnusedStatistic, ...]] = None
    #: The response estimates added at plan time (register format 1-3-0), numbered
    #: after the declared entries.
    derived: Tuple["DerivedEntry", ...] = ()
    #: The cells of the large stored tables, by the entry that decides them (register format 1-5-0),
    #: in the order a record lists them.
    blocks: Tuple[RegisteredBlock, ...] = ()

    @property
    def declared(self) -> int:
        """How many numbers the register counts, a block's cells included."""
        return len(self.numbers) + sum(block.count for block in self.blocks)

    @property
    def uses_contract(self) -> bool:
        """Whether an entry names the contract as a source: register format 1-1-0."""
        return any(entry.source is Source.CONTRACT for entry in self.entries)

    @property
    def uses_overlay(self) -> bool:
        """Whether an entry names an overlay as a source: register format 1-3-0."""
        return any(entry.source is Source.OVERLAY for entry in self.entries)

    @property
    def uses_1_3_additions(self) -> bool:
        """Whether the register uses anything format 1-3-0 adds, and so is recorded as 1-3-0."""
        return (
            self.uses_overlay
            or self.uses_calibration
            or bool(self.derived)
            or any(entry.replaced_by is not None for entry in self.entries)
        )

    @property
    def uses_1_4_additions(self) -> bool:
        """Whether the register uses anything format 1-4-0 adds, and so is recorded as 1-4-0."""
        return _adds_1_4(self)

    @property
    def uses_1_5_additions(self) -> bool:
        """Whether the register holds a block, and so is recorded as 1-5-0."""
        return bool(self.blocks)

    @property
    def lists_unused(self) -> bool:
        """Whether the Simulation lists the profile's unused statistics: register format 1-2-0."""
        return self.unused is not None

    @property
    def uses_calibration(self) -> bool:
        """Whether an entry names a calibrated value (register format 1-3-0)."""
        return any(entry.source is Source.CALIBRATED for entry in self.entries)

    def sources(self) -> Tuple[Source, ...]:
        """The sources the register's format knows, in report order.

        ``contract`` only when an entry names it or the register is of format
        1-2-0, and ``overlay`` and ``calibrated`` only in format 1-3-0 and later, so a register that
        uses none of the later additions is reported, recorded and counted exactly as it was.
        """
        if self.uses_1_5_additions:
            return SOURCES_1_5
        if self.uses_1_4_additions:
            return SOURCES_1_4
        if self.uses_1_3_additions:
            return SOURCES_1_3
        return SOURCES_1_2 if self.uses_contract or self.lists_unused else SOURCES_1_0

    def counts(self) -> Dict[str, int]:
        """How many numbers rest on each source, every source of the format listed, in order."""
        counts = {source.value: 0 for source in self.sources()}
        for registered in self.numbers:
            counts[registered.source.value] += 1
        for block in self.blocks:
            counts[block.source.value] += block.count
        return counts


class RegisterIndex:
    """A register looked up by place: a document's id and a pointer's tokens."""

    def __init__(self, register: ParameterRegister) -> None:
        self._numbers = {
            (item.number.document, item.number.tokens): item for item in register.numbers
        }
        self._blocks = {(item.block.document, item.tokens): item for item in register.blocks}

    def number_at(self, document: str, tokens: Tuple[str, ...]) -> Optional[RegisteredNumber]:
        """The number listed at a place, or ``None``: a mapping, a list, text, or a cell of a block."""
        return self._numbers.get((document, tokens))

    def table_at(self, document: str, tokens: Tuple[str, ...]) -> Optional[DeclaredBlock]:
        """The stored table listed as blocks that a place is, or is in; ``None`` for any other place."""
        for item in self._blocks.values():
            if item.block.cells_under(document, tokens):
                return item.block
        return None

    def source_of(self, document: str, tokens: Tuple[str, ...]) -> Optional[Source]:
        """The source of the one number at a place, a cell of a block included; else ``None``."""
        listed = self.number_at(document, tokens)
        if listed is not None:
            return listed.source
        table = self.table_at(document, tokens)
        if table is None or len(tokens) != len(table.tokens) + len(table.table.axes):
            return None
        for depth in range(len(tokens), len(table.tokens) - 1, -1):
            found = self._blocks.get((document, tokens[:depth]))
            if found is not None:
                return found.source
        return None


def _adds_1_4(register: ParameterRegister) -> bool:
    """Whether *register* uses what format 1-4-0 added.

    That is a number counted at a position the format added, a citation of a definition it added,
    or an ``unused`` item that names a whole entry of the profile (a calendar entry, a date pair,
    an exposure, a history or a tracked column of one).
    """
    citations = [entry.citation for entry in register.entries]
    citations.extend(entry.replaced_by for entry in register.entries)
    citations.extend(item.citation for item in register.unused or ())
    return (
        any(registered.number.added_1_4 for registered in register.numbers)
        or any(
            citation is not None and citation.definition in DEFINITIONS_ADDED_1_4
            for citation in citations
        )
        or any(
            item.citation.definition is None and _names_whole_entry(item.citation.tokens)
            for item in register.unused or ()
        )
    )


#: A place in a document of the run: the document's id and a pointer's tokens.
_Place = Tuple[str, Tuple[str, ...]]


class PlacesUnder:
    """Every place a counted number lies under, its own included: ``place in places``.

    An entry is then checked with one lookup rather than compared with every number, which
    matters for a wide bundle: a junction tree's weight tables declare one number per cell. A place
    in a block is found by the names of the table's axes, and not from its cells.
    """

    def __init__(self, declared: Iterable[Declared]) -> None:
        items = tuple(declared)
        self._places: FrozenSet[_Place] = frozenset(
            (item.document, item.tokens[:depth])
            for item in items
            for depth in range(len(item.tokens) + 1)
        )
        self._blocks = tuple(item for item in items if isinstance(item, DeclaredBlock))

    def __contains__(self, place: _Place) -> bool:
        return place in self._places or any(block.cells_under(*place) for block in self._blocks)


def _require_counted(
    entry: RegisterEntry,
    documents: Mapping[str, Mapping[str, Any]],
    under: PlacesUnder,
    *,
    at: str,
    code: ErrorCode,
) -> None:
    """Refuse *entry* unless it names a number the register counts.

    Its document has to be one the run reads, its pointer has to reach
    something in it, and a counted number of that document has to lie under
    the pointer: *under* holds every place a counted number lies under.
    """
    if entry.document not in documents:
        raise FluxError(
            code,
            f"{at} names document {printable(entry.document)!r}, which this run does not "
            "read (it reads its cast and the Playbacks bound to its World)",
        )
    try:
        _resolve(documents[entry.document], entry.tokens)
    except LookupError:
        raise FluxError(
            code,
            f"{at}.pointer reaches nothing in {printable(entry.document)!r}: "
            f"{_where_it_stops(documents[entry.document], entry.tokens)}",
        ) from None
    if (entry.document, entry.tokens) not in under:
        raise FluxError(
            code,
            f"{at}.pointer reaches no number the register counts in "
            f"{printable(entry.document)!r} (a seed, the sweep, the fidelity block's "
            "encoding and budget, and text are not counted)",
        )


def _first_at(entries: Sequence[RegisterEntry]) -> Dict[_Place, RegisterEntry]:
    """The first entry at each place: of two entries as specific, the first decides."""
    first: Dict[_Place, RegisterEntry] = {}
    for entry in entries:
        first.setdefault((entry.document, entry.tokens), entry)
    return first


def _deciding_entry(
    number: Declared, first: Mapping[_Place, RegisterEntry]
) -> Optional[RegisterEntry]:
    """The entry whose pointer reaches *number* most specifically; ``None`` when none does.

    *first* is the first entry at each place (:func:`_first_at`). The places above the number
    are tried from its own up to the whole document, so the first one that holds an entry is
    the most specific, and of two entries as specific the first decides. This is a
    longest-prefix match, one lookup per step of the pointer.
    """
    for depth in range(len(number.tokens), -1, -1):
        found = first.get((number.document, number.tokens[:depth]))
        if found is not None:
            return found
    return None


def _registered_blocks(
    block: DeclaredBlock, first: Mapping[_Place, RegisterEntry], position: int
) -> List[RegisteredBlock]:
    """The cells of *block* by the entry that decides each, in the order of their places.

    Every entry in the table takes the cells under its pointer, less those under each entry
    directly below it, which take their own: the rule of :func:`_deciding_entry`, worked out from
    the entries and the lengths of the axes. The cells no entry in the table reaches take the entry
    that reaches the whole table, or none. An entry left with no cell has no block.
    """
    whole = (block.document, block.tokens)
    counts: Dict[_Place, int] = {whole: block.count}
    inside = [place for place in first if place != whole and block.cells_under(*place)]
    for document, tokens in inside:
        counts[(document, tokens)] = block.cells_under(document, tokens)
    for document, tokens in inside:
        above = next(
            (document, tokens[:depth])
            for depth in range(len(tokens) - 1, -1, -1)
            if (document, tokens[:depth]) in counts
        )
        counts[above] -= block.cells_under(document, tokens)
    table_entry = _deciding_entry(block, first)
    found = []
    for place in sorted(counts, key=lambda item: _cell_order(item[1], block)):
        if counts[place]:
            entry = table_entry if place == whole else first[place]
            source = entry.source if entry is not None else Source.DEFAULT
            found.append(RegisteredBlock(block, place[1], counts[place], source, entry, position))
    return found


def _cell_order(tokens: Tuple[str, ...], block: DeclaredBlock) -> Tuple[Any, ...]:
    """The order of places in a table: key order, and a bin's place by its number."""
    if block.table.binned and len(tokens) == len(block.tokens) + len(block.table.axes):
        return (*tokens[:-1], tokens[-1].zfill(len(str(block.count))))
    return tokens


def _require_no_calibrated_cell(
    entry: RegisterEntry, blocks: Sequence[DeclaredBlock], at: str
) -> None:
    """Refuse a calibrated *entry* at a place in a table the register lists as blocks."""
    for block in blocks:
        if block.cells_under(entry.document, entry.tokens):
            raise refused_in_table(f"{at}.pointer", block, entry.tokens)


def refused_in_table(where: str, block: DeclaredBlock, tokens: Tuple[str, ...]) -> FluxError:
    """``FLX-3717`` for a pointer at *where* that names *tokens*, a place in the table *block* is."""
    depth = len(block.tokens)
    row = tokens[: depth + len(block.table.axes) - 1]
    named = f"{printable(render_pointer(row[depth:]))} in " if len(row) > depth else ""
    return FluxError(
        FLX_3717,
        f"{where} names {named}the stored table {printable(block.pointer)} in "
        f"{printable(block.document)!r}: a calibration does not move a number of a stored table "
        f"of more than {BLOCK_CELLS:,} cells (this one has {block.count:,})",
    )


def build_parameter_register(
    *,
    simulation_id: str,
    documents: Mapping[str, Mapping[str, Any]],
    namespace: str,
    entries: Sequence[RegisterEntry],
    profile_digest: Optional[str],
    code: ErrorCode,
    unused: Optional[Sequence[UnusedStatistic]] = None,
) -> ParameterRegister:
    """Give every number of the run its source, or refuse an entry that names none.

    Each entry names a document of the run (*documents*: its cast and the
    Playbacks bound to its World) and a pointer that reaches something in it,
    and that something holds at least one number the register counts. An entry
    that fails any of the three is refused with *code*: it would be a source
    stated for nothing, which no share would show. Each number then takes the
    source of the most specific entry whose pointer reaches it, and a number no
    entry reaches is a ``default`` the engine decided. The cells of a stored
    table past :data:`BLOCK_CELLS` cells are grouped by the entry that decides
    them, one :class:`RegisteredBlock` each, by the same rule.
    """
    declared = declared_numbers(documents, simulation_id=simulation_id, namespace=namespace)
    under = PlacesUnder(declared)
    tables = [item for item in declared if isinstance(item, DeclaredBlock)]
    for entry in entries:
        at = entry.label or f"{simulation_id}: parameters[{entry.index}]"
        _require_counted(entry, documents, under, at=at, code=code)
        if entry.calibration is not None:
            _require_no_calibrated_cell(entry, tables, at)
            _require_calibrated_value(entry, documents[entry.document], at=at, code=code)
    first = _first_at(entries)
    registered: List[RegisteredNumber] = []
    blocks: List[RegisteredBlock] = []
    for number in declared:
        if isinstance(number, DeclaredBlock):
            blocks.extend(_registered_blocks(number, first, len(registered)))
            continue
        deciding = _deciding_entry(number, first)
        registered.append(
            RegisteredNumber(
                number=number,
                source=deciding.source if deciding is not None else Source.DEFAULT,
                entry=deciding,
            )
        )
    return ParameterRegister(
        simulation_id=simulation_id,
        profile_digest=profile_digest,
        entries=tuple(entries),
        numbers=tuple(registered),
        unused=tuple(unused) if unused is not None else None,
        blocks=tuple(blocks),
    )


# ---------------------------------------------------------------------------
# Register format 1-3-0, addition 1: calibrated values
#
# Format 1-3-0 is shared with another change that adds ``source: overlay`` and
# ``replacedBy``. Whichever change lands first defines the format; the other
# extends it. This block holds only the calibrated value.
# ---------------------------------------------------------------------------

#: Every key a ``calibration`` member may carry, and the keys of its two mappings.
_CALIBRATION_KEYS: FrozenSet[str] = frozenset(
    {"queries", "before", "after", "patch", "targets", "heldOut", "versions"}
)
_HELD_OUT_KEYS: FrozenSet[str] = frozenset({"profile", "largestGap", "tolerance"})
_VERSION_KEYS: FrozenSet[str] = frozenset({"cma", "sqlglot", "duckdb"})
_SHA256 = re.compile(r"sha256:[0-9a-f]{64}")
#: An exact decimal text: no exponent, no plus sign, no leading zero, no ``-0``.
_EXACT_DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?")
_MAX_DECIMAL_LENGTH = 1000


@dataclass(frozen=True)
class Calibration:
    """How a calibrated value was fitted: what to, from what, and what held it out."""

    queries: Tuple[str, ...]
    before: str
    after: str
    patch: str
    targets: str
    held_out_profile: str
    largest_gap: str
    tolerance: str
    cma: str
    sqlglot: str
    duckdb: str

    def as_document(self) -> Dict[str, Any]:
        return {
            "queries": list(self.queries),
            "before": self.before,
            "after": self.after,
            "patch": self.patch,
            "targets": self.targets,
            "heldOut": {
                "profile": self.held_out_profile,
                "largestGap": self.largest_gap,
                "tolerance": self.tolerance,
            },
            "versions": {"cma": self.cma, "sqlglot": self.sqlglot, "duckdb": self.duckdb},
        }


def _exact_decimal(value: Any, where: str, code: ErrorCode) -> str:
    """*value* when it is an exact decimal text, else a refusal with *code*."""
    if (
        not isinstance(value, str)
        or len(value) > _MAX_DECIMAL_LENGTH
        or _EXACT_DECIMAL.fullmatch(value) is None
        or (value.startswith("-") and Decimal(value).is_zero())
    ):
        raise FluxError(
            code, f'{where} is an exact decimal text, such as "0.25" (no exponent, no sign on zero)'
        )
    return value


def _sha256(value: Any, where: str, code: ErrorCode) -> str:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise FluxError(code, f"{where} is a sha256 digest, 'sha256:' and 64 lowercase hex digits")
    return value


def _closed_mapping(
    value: Any, keys: FrozenSet[str], where: str, code: ErrorCode
) -> Mapping[str, Any]:
    """*value* when it is a mapping of exactly *keys*, else a refusal with *code*."""
    if not isinstance(value, Mapping):
        raise FluxError(code, f"{where} is a mapping of {sorted(keys)}")
    unknown = sorted(str(key) for key in value if str(key) not in keys)
    if unknown:
        raise FluxError(code, f"{where} declares {unknown}; it carries {sorted(keys)}")
    missing = sorted(key for key in keys if key not in value)
    if missing:
        raise FluxError(code, f"{where} names its {missing}")
    return value


def _calibration_fields(
    raw: Mapping[str, Any], source: Source, *, at: str, code: ErrorCode
) -> Optional[Calibration]:
    """A ``calibrated`` entry's ``calibration`` member; no other source carries one."""
    if "calibration" in raw and source is not Source.CALIBRATED:
        raise FluxError(code, f"{at}: only a calibrated number names a 'calibration'")
    if source is not Source.CALIBRATED:
        return None
    if "calibration" not in raw:
        raise FluxError(code, f"{at}: a calibrated number names its 'calibration'")
    where = f"{at}.calibration"
    member = _closed_mapping(raw["calibration"], _CALIBRATION_KEYS, where, code)
    queries = member["queries"]
    if (
        isinstance(queries, (str, bytes, Mapping))
        or not isinstance(queries, Sequence)
        or not queries
        or any(not isinstance(item, str) or not item for item in queries)
        or len(set(queries)) != len(queries)
    ):
        raise FluxError(code, f"{where}.queries is a list of distinct query ids, at least one")
    held_out = _closed_mapping(member["heldOut"], _HELD_OUT_KEYS, f"{where}.heldOut", code)
    versions = _closed_mapping(member["versions"], _VERSION_KEYS, f"{where}.versions", code)
    for name in sorted(_VERSION_KEYS):
        if not isinstance(versions[name], str) or not versions[name]:
            raise FluxError(code, f"{where}.versions.{name} is a version, a non-empty string")
    found = Calibration(
        queries=tuple(nfc(item) for item in queries),
        before=_exact_decimal(member["before"], f"{where}.before", code),
        after=_exact_decimal(member["after"], f"{where}.after", code),
        patch=_sha256(member["patch"], f"{where}.patch", code),
        targets=_sha256(member["targets"], f"{where}.targets", code),
        held_out_profile=_sha256(held_out["profile"], f"{where}.heldOut.profile", code),
        largest_gap=_exact_decimal(held_out["largestGap"], f"{where}.heldOut.largestGap", code),
        tolerance=_exact_decimal(held_out["tolerance"], f"{where}.heldOut.tolerance", code),
        cma=versions["cma"],
        sqlglot=versions["sqlglot"],
        duckdb=versions["duckdb"],
    )
    _require_gate_passed(found, where)
    return found


def _require_gate_passed(found: Calibration, where: str) -> None:
    """Refuse a calibration whose held-out gap is larger than the tolerance it was held to."""
    if Decimal(found.largest_gap) > Decimal(found.tolerance):
        raise FluxError(
            FLX_3716,
            f"{where}.heldOut.largestGap is larger than {where}.heldOut.tolerance: a value that "
            "missed its own held-out check is not calibrated",
        )


def _require_calibrated_value(
    entry: RegisterEntry, document: Mapping[str, Any], *, at: str, code: ErrorCode
) -> None:
    """Refuse a calibrated *entry* whose ``after`` is not the number *document* holds there."""
    assert entry.calibration is not None
    try:
        held = _number_text(_resolve(document, entry.tokens), strings=True)
    except LookupError:  # _require_counted has refused a pointer that reaches nothing
        return
    if held is None:
        raise FluxError(code, f"{at}.pointer names one number: a calibrated value is a leaf")
    if Decimal(held) != Decimal(entry.calibration.after):
        raise FluxError(
            code,
            f"{at}.calibration.after is not the value {printable(entry.document)!r} holds at "
            "the pointer",
        )


# ---------------------------------------------------------------------------
# Register format 1-3-0, addition 2: response estimates
#
# Derived at plan time by the response runtime, not declared. Each is listed
# among the record's entries, after the declared ones, and is no counted number.
# ---------------------------------------------------------------------------

#: The kinds of a response estimate.
RESPONSE_CONTROL = "responseControl"
RESPONSE_EFFECT = "responseEffect"

#: Where a response's segments sit in the Simulation, as a pointer prefix.
_RESPONSES_PREFIX: Tuple[str, ...] = ("extensions", "com.agentics.flux/1", "responses")
_CELL = re.compile(r"queries/[^/]+/[^/]+")


@dataclass(frozen=True)
class ResponseInterval:
    """The interval of a response effect: its bounds and the confidence, as exact decimal texts."""

    low: str
    high: str
    confidence: str

    def as_document(self) -> Dict[str, Any]:
        return {"low": self.low, "high": self.high, "confidence": self.confidence}


@dataclass(frozen=True)
class ResponseEstimate:
    """A rate or an effect read from the cells of the pinned profile's queries.

    *response* is the index of the response in the Simulation's ``responses`` list,
    *segment* the key of the segment, *value* the estimate as exact decimal text,
    and *cells* the query cells it was read from, ``queries/<query id>/<group key>``:
    the control cell for a control rate, the control cell and then the treated
    cell for an effect, which also has its *interval*.
    """

    kind: str
    response: int
    segment: str
    value: str
    cells: Tuple[str, ...]
    interval: Optional[ResponseInterval] = None


@dataclass(frozen=True)
class DerivedEntry:
    """A response estimate as the register lists it: numbered after the declared entries."""

    index: int
    document: str
    pointer: str
    estimate: ResponseEstimate

    def as_document(self) -> Dict[str, Any]:
        document: Dict[str, Any] = {
            "index": self.index,
            "kind": self.estimate.kind,
            "document": self.document,
            "pointer": self.pointer,
            "value": self.estimate.value,
            "source": Source.PROFILE.value,
            "cells": list(self.estimate.cells),
        }
        if self.estimate.interval is not None:
            document["interval"] = self.estimate.interval.as_document()
        return document


def _check_estimate_cells(estimate: ResponseEstimate, *, where: str, code: ErrorCode) -> None:
    """Refuse an estimate whose cells are not the distinct query cells its kind reads."""
    wanted = 1 if estimate.kind == RESPONSE_CONTROL else 2
    if len(estimate.cells) != wanted or len(set(estimate.cells)) != wanted:
        raise FluxError(
            code,
            f"{where}.cells names {wanted} distinct query cell{'s' if wanted > 1 else ''}",
        )
    for cell in estimate.cells:
        if not isinstance(cell, str) or _CELL.fullmatch(cell) is None:
            raise FluxError(code, f"{where}.cells names a cell as queries/<query id>/<group key>")


def _check_effect_interval(estimate: ResponseEstimate, *, where: str, code: ErrorCode) -> None:
    """Refuse an effect whose interval is missing or not low <= high with a confidence in (0, 1)."""
    interval = estimate.interval
    if interval is None:
        raise FluxError(code, f"{where}: an effect names its interval")
    low = Decimal(_exact_decimal(interval.low, f"{where}.interval.low", code))
    high = Decimal(_exact_decimal(interval.high, f"{where}.interval.high", code))
    confidence = Decimal(_exact_decimal(interval.confidence, f"{where}.interval.confidence", code))
    if low > high or not Decimal(0) < confidence < Decimal(1):
        raise FluxError(code, f"{where}.interval has low at most high, and a confidence in (0, 1)")


def _check_estimate(estimate: ResponseEstimate, *, where: str, code: ErrorCode) -> None:
    """Refuse an estimate that is not a well-formed control rate or effect."""
    if estimate.kind not in (RESPONSE_CONTROL, RESPONSE_EFFECT):
        raise FluxError(code, f"{where}.kind is {RESPONSE_CONTROL} or {RESPONSE_EFFECT}")
    if type(estimate.response) is not int or estimate.response < 0:
        raise FluxError(code, f"{where}.response is the index of a response, from 0")
    if not isinstance(estimate.segment, str) or not estimate.segment:
        raise FluxError(code, f"{where}.segment is the key of a segment, a non-empty string")
    _exact_decimal(estimate.value, f"{where}.value", code)
    _check_estimate_cells(estimate, where=where, code=code)
    if estimate.kind == RESPONSE_CONTROL:
        if estimate.interval is not None:
            raise FluxError(code, f"{where}: a control rate has no interval")
        return
    _check_effect_interval(estimate, where=where, code=code)


def add_response_estimates(
    register: ParameterRegister, estimates: Sequence[ResponseEstimate], *, code: ErrorCode
) -> ParameterRegister:
    """*register* with one derived entry for each of *estimates*, or a refusal with *code*.

    The response runtime calls this at plan time. Each estimate becomes an entry
    of the Simulation, at ``/extensions/com.agentics.flux~11/responses/<index>/segments/<key>``,
    with the source ``profile``, the cells it was read from and, for an effect,
    its interval. No number is counted for it, and an estimate that names the
    same response, segment and kind as one the register holds is refused. A
    register that holds one is format 1-3-0.
    """
    derived = list(register.derived)
    seen = {(item.estimate.kind, item.estimate.response, item.estimate.segment) for item in derived}
    for position, estimate in enumerate(estimates):
        where = f"{register.simulation_id}: response estimate {position}"
        _check_estimate(estimate, where=where, code=code)
        key = (estimate.kind, estimate.response, estimate.segment)
        if key in seen:
            raise FluxError(code, f"{where} repeats a response, a segment and a kind")
        seen.add(key)
        pointer = render_pointer(
            (*_RESPONSES_PREFIX, str(estimate.response), "segments", nfc(estimate.segment))
        )
        derived.append(
            DerivedEntry(
                index=len(register.entries) + len(derived),
                document=register.simulation_id,
                pointer=pointer,
                estimate=estimate,
            )
        )
    return replace(register, derived=tuple(derived))


# ---------------------------------------------------------------------------
# Citations, read against the pinned profile
# ---------------------------------------------------------------------------


def _withheld(node: Mapping[str, Any]) -> bool:
    status = node.get("status")
    return isinstance(status, str) and status != _FREE


def _cited_statistic(
    profile: Mapping[str, Any], tokens: Tuple[str, ...]
) -> Tuple[Optional[str], List[Tuple[Any, Tuple[str, ...]]]]:
    """The definition the pointer lands in, and every node from there to the target.

    Raises ``LookupError`` when the pointer reaches nothing. The definition is
    the one named by the nearest node on the way that is a mapping with a
    registered ``definition``; ``None`` when no node on the way has one.
    """
    chain: List[Tuple[Any, Tuple[str, ...]]] = [(profile, ())]
    node: Any = profile
    for depth, token in enumerate(tokens, start=1):
        node = _child(node, token)
        chain.append((node, tokens[:depth]))
    identifiers = _registered_identifiers()
    for position in range(len(chain) - 1, -1, -1):
        candidate = chain[position][0]
        if isinstance(candidate, Mapping):
            definition = candidate.get("definition")
            if isinstance(definition, str) and nfc(definition) in identifiers:
                return nfc(definition), chain[position:]
    return None, chain


def cited_definition(profile: Mapping[str, Any], tokens: Tuple[str, ...]) -> Optional[str]:
    """The registered definition a citation of *tokens* lands in, or ``None`` when it lands in none.

    ``None`` too when the pointer reaches nothing. The one a ``profile`` entry names is this one.
    """
    try:
        return _cited_statistic(profile, tokens)[0]
    except LookupError:
        return None


def _is_row_count(profile: Mapping[str, Any], tokens: Tuple[str, ...]) -> bool:
    return (
        len(tokens) == 3
        and tokens[0] == "tables"
        and tokens[2] == "rowCount"
        and isinstance(_resolve(profile, tokens), int)
    )


def _is_reference_entry(profile: Mapping[str, Any], tokens: Tuple[str, ...]) -> bool:
    """Whether *tokens* name a table a profile publishes whole under ``references``."""
    return (
        len(tokens) == 2
        and tokens[0] == "references"
        and isinstance(_resolve(profile, tokens), Mapping)
    )


#: The statistics a history holds, and a tracked column of one, beside the keys that name them.
_HISTORY_MEMBERS = (
    "versionsPerEntity",
    "firstStart",
    "versionLength",
    "chain",
    "lastVersion",
    "reasons",
)
_TRACKED_MEMBERS = ("initial", "transitions")

#: The entries of a format 1-3-0 profile the reader refuses without some of their statistics: what
#: each is called, the shape of the pointer at one (a ``None`` is any one token) and the keys of the
#: statistics it holds. A list of unused statistics may name one whole, since leaving out a member of
#: it alone leaves a document the reader refuses. The engine reads one that holds none of its
#: statistics as an entry that holds nothing (the profile reader's ``allow_emptied_entries``).
_ENTRY_KINDS: Tuple[Tuple[str, Tuple[Optional[str], ...], Tuple[str, ...]], ...] = (
    ("calendar entry", ("tables", None, "calendar", None), ("month", "dayOfWeek", "hourOfWeek")),
    ("date pair", ("tables", None, "datePairs", None), ("statistics", "order")),
    ("history", ("tables", None, "history"), _HISTORY_MEMBERS),
    ("tracked column", ("tables", None, "history", "columns", None), _TRACKED_MEMBERS),
    ("date pair", ("relationships", None, "dates", None), ("statistics", "order")),
    ("exposure", ("relationships", None, "exposure", None), ("children", "activeDays")),
)
_WHOLE_ENTRIES: Tuple[Tuple[Optional[str], ...], ...] = tuple(shape for _, shape, _ in _ENTRY_KINDS)


def _names_whole_entry(tokens: Tuple[str, ...]) -> bool:
    """Whether *tokens* have the shape of a pointer at an entry of :data:`_WHOLE_ENTRIES`."""
    return any(
        len(tokens) == len(shape)
        and all(want is None or want == token for want, token in zip(shape, tokens, strict=True))
        for shape in _WHOLE_ENTRIES
    )


def _is_whole_entry(profile: Mapping[str, Any], tokens: Tuple[str, ...]) -> bool:
    """Whether *tokens* name an entry of format 1-3-0 that holds statistics, as a whole."""
    return _names_whole_entry(tokens) and isinstance(_resolve(profile, tokens), Mapping)


def _published(chain: Sequence[Tuple[Any, Tuple[str, ...]]]) -> bool:
    """Whether the profile published what the chain from a statistic to the target reaches.

    Nothing on the way may carry a status other than ``F``; a statistic named
    whole needs one published group; a cell of a count table needs its own
    status to be ``F`` when the group lists one.
    """
    return (
        not any(isinstance(node, Mapping) and _withheld(node) for node, _ in chain)
        and _one_group_published(chain)
        and _one_cell_published(chain)
        and _cited_cells_published(chain)
    )


def _one_group_published(chain: Sequence[Tuple[Any, Tuple[str, ...]]]) -> bool:
    """A statistic named whole, or its ``groups`` list named itself, needs one published group."""
    target = chain[-1][0]
    groups = target.get("groups") if isinstance(target, Mapping) else None
    if chain[-1][1][-1:] == ("groups",):
        groups = target  # the statistic's groups, named as a list
    if isinstance(groups, Sequence) and not isinstance(groups, (str, bytes)):
        return any(isinstance(group, Mapping) and not _withheld(group) for group in groups)
    return True


def _one_cell_published(chain: Sequence[Tuple[Any, Tuple[str, ...]]]) -> bool:
    """A count table named whole needs one published cell, as a statistic needs one group."""
    if len(chain) >= 2 and chain[-1][1][-1:] in (("binCounts",), ("levelCounts",)):
        group = chain[-2][0]
        statuses = group.get("cellStatus") if isinstance(group, Mapping) else None
        if isinstance(statuses, Sequence) and not isinstance(statuses, (str, bytes)):
            if statuses and not any(status == _FREE for status in statuses):
                return False
    return True


def _cited_cells_published(chain: Sequence[Tuple[Any, Tuple[str, ...]]]) -> bool:
    """A cell of a count table: the group lists the cells' statuses beside the counts."""
    return all(
        _cell_published(chain[position][0], chain[position + 1][1][-1], chain[position + 2][1][-1])
        for position in range(len(chain) - 2)
    )


def _cell_published(group: Any, counts_key: str, cell: str) -> bool:
    """Whether *cell* of *group*'s *counts_key* is published, when the group lists the statuses."""
    if not isinstance(group, Mapping) or counts_key not in ("binCounts", "levelCounts"):
        return True
    statuses = group.get("cellStatus")
    if not isinstance(statuses, Sequence) or isinstance(statuses, (str, bytes)):
        return True
    if not _ARRAY_INDEX.fullmatch(cell):
        return False
    return not (int(cell) < len(statuses) and statuses[int(cell)] != _FREE)


def _check_entry_citation(
    entry: RegisterEntry,
    profile: Mapping[str, Any],
    overlay: Optional[Tuple[str, Mapping[str, Any]]],
    at: str,
) -> None:
    """Read one ``profile`` or ``overlay`` entry's citation where it belongs, named *at* in a refusal.

    An ``overlay`` entry is read in the overlaid profile. A ``profile`` entry is read in the pinned
    one, and is refused when the overlay changed the number it cites.
    """
    assert entry.citation is not None
    if entry.source is Source.OVERLAY:
        if overlay is None:
            raise FluxError(
                FLX_3113, f"{at} cites an overlay, and no overlaid profile was handed to read it"
            )
        _refuse_empty_entry_citation(entry.citation, overlay[1], at)
        _check_citation(entry.citation, overlay[1], at)
        return
    _refuse_empty_entry_citation(entry.citation, profile, at)
    _check_citation(entry.citation, profile, at)
    if overlay is not None and changed_by_overlay(profile, overlay[1], entry.citation.tokens):
        raise FluxError(
            FLX_3113,
            f"{at}.pointer reaches a number the overlay {printable(overlay[0])!r} changed; "
            "cite it with source: overlay, and the overlay's name",
        )


def changed_by_overlay(
    pinned: Mapping[str, Any], overlaid: Mapping[str, Any], tokens: Tuple[str, ...]
) -> bool:
    """Whether the overlay changed what *tokens* reach: the value, or anything under it, differs."""
    try:
        before = _resolve(pinned, tokens)
    except LookupError:
        return False  # a pointer that reaches nothing is refused by the citation's own check
    try:
        after = _resolve(overlaid, tokens)
    except LookupError:
        return True  # the overlay removed it
    return bool(before != after)


def check_profile_citations(
    register_: ParameterRegister,
    profile: Mapping[str, Any],
    *,
    where: str,
    overlay: Optional[Tuple[str, Mapping[str, Any]]] = None,
) -> None:
    """Refuse (``FLX-3113``) a citation the pinned *profile* does not publish.

    With *overlay*, the name of the Simulation's overlay and the document of the profile it makes
    (ADR 0030 section 7), an ``overlay`` entry's citation is read in that document, as a
    ``profile`` entry's is read in the pinned one, and a ``profile`` entry that cites a number the
    overlay changed is refused: every number the overlay changed names it.

    *profile* is the profile document as it was read, the one whose digest the
    Simulation pins. Each ``profile`` entry's pointer has to reach something in
    it; the nearest node on the way with a registered ``definition`` has to be
    the one the entry names, or the pointer is a table's ``rowCount`` and the
    entry names none; and nothing it reaches may be withheld. A message names
    the entry and the part of its citation that fails, and no value. The
    statistics the register lists as unused are read the same way: each has to be
    a statistic the profile publishes.
    """
    for entry in register_.entries:
        if entry.citation is None or entry.source not in (Source.PROFILE, Source.OVERLAY):
            continue
        at = f"{entry.label or f'{where}: parameters[{entry.index}]'}.statistic"
        _check_entry_citation(entry, profile, overlay, at)
    # With an overlay the run is scored against the overlaid profile, so the statistics listed as
    # unused are the ones that profile publishes: a statistic the overlay restated is one of them.
    unused_in = overlay[1] if overlay is not None else profile
    for item in register_.unused or ():
        if _names_what_an_empty_entry_dropped(item.citation, unused_in):
            continue  # nothing reads an entry that holds nothing, so listing it as unused is true
        _check_citation(
            item.citation,
            unused_in,
            f"{item.label or f'{where}: unused[{item.index}]'}.statistic",
            whole_entries=True,
        )


def _holds(entry: Mapping[str, Any], key: str) -> bool:
    """Whether *entry* holds the statistic *key*: a ``statistics`` list with no item holds none."""
    return any(nfc(str(each)) == key for each in entry) and not (
        key == "statistics" and entry.get(key) == []
    )


def _holds_nothing(kind: str, entry: Mapping[str, Any], members: Sequence[str]) -> bool:
    """Whether *entry* holds none of *members*, and for a history, no tracked column holds one."""
    if any(_holds(entry, key) for key in members):
        return False
    if kind != "history":
        return True
    columns = entry.get("columns")
    return not isinstance(columns, Mapping) or not any(
        isinstance(each, Mapping) and any(_holds(each, key) for key in _TRACKED_MEMBERS)
        for each in columns.values()
    )


def _emptied_entry(
    citation: Citation, profile: Mapping[str, Any]
) -> Optional[Tuple[str, Tuple[str, ...], Tuple[str, ...]]]:
    """The entry *citation* reaches into when that entry holds nothing: its kind, tokens and members.

    The outermost one: a tracked column under a history that holds nothing is part of it. The
    engine reads an entry of :data:`_ENTRY_KINDS` that holds none of its statistics as an entry
    that holds nothing (the profile reader's ``allow_emptied_entries``), so a pointer at the entry
    or anything under it reaches no statistic. ``None`` when the pointer is under no such entry.
    """
    tokens = citation.tokens
    for depth in range(1, len(tokens) + 1):
        for kind, shape, members in _ENTRY_KINDS:
            if len(shape) != depth or any(
                want is not None and want != token
                for want, token in zip(shape, tokens, strict=False)
            ):
                continue
            try:
                entry = _resolve(profile, tokens[:depth])
            except LookupError:
                continue
            if isinstance(entry, Mapping) and _holds_nothing(kind, entry, members):
                return kind, tokens[:depth], members
    return None


def _names_what_an_empty_entry_dropped(citation: Citation, profile: Mapping[str, Any]) -> bool:
    """Whether *citation* names an entry that holds nothing whole, or one of the keys it dropped."""
    found = _emptied_entry(citation, profile)
    if found is None:
        return False
    kind, entry, members = found
    rest = citation.tokens[len(entry) :]
    if not rest or nfc(rest[0]) in members:
        return True
    # A history names its tracked columns, each of which holds nothing with it.
    return (
        kind == "history"
        and rest[0] == "columns"
        and len(rest) <= 3
        and (len(rest) < 3 or nfc(rest[2]) in _TRACKED_MEMBERS)
    )


def _refuse_empty_entry_citation(citation: Citation, profile: Mapping[str, Any], at: str) -> None:
    """Refuse (``FLX-5036``) a citation at or under an entry that holds none of its statistics.

    A number cited there rests on a statistic the profile does not publish, and the rule of the
    profile format (each of these entries holds statistics) is what an entry read as holding
    nothing leaves unmet, so a citation into it is refused by that rule, naming the entry.
    """
    found = _emptied_entry(citation, profile)
    if found is not None:
        kind, entry, members = found
        raise _refuse_profile(
            f"{at}.pointer",
            f"cites {kind} {printable(render_pointer(entry))}, which holds none of its statistics "
            f"({', '.join(members)}); the engine reads such an entry as holding nothing, so "
            "nothing can be cited under it",
        )


def check_contract_citations(
    register_: ParameterRegister,
    contracts: Mapping[str, Mapping[str, Any]],
    *,
    where: str,
    code: ErrorCode,
) -> None:
    """Refuse (*code*) a ``contract`` citation that reaches nothing in a contract the run emits from.

    *contracts* are the FLUID contracts the run's emits name, by ``productRef``,
    as the bundle holds them. A contract is a document of the bundle, so this
    needs no other input and holds at ``validate`` as at every other command,
    as an entry's own pointer does (:func:`build_parameter_register`). Like a
    profile citation, the pointer is read and no number is compared with the
    value there.
    """
    for entry in register_.entries:
        if entry.source is not Source.CONTRACT or entry.contract is None:
            continue
        at = f"{entry.label or f'{where}: parameters[{entry.index}]'}.contract"
        cited = entry.contract
        contract = contracts.get(cited.product_ref)
        if contract is None:
            named = ", ".join(sorted(printable(ref) for ref in contracts)) or "none"
            raise FluxError(
                code,
                f"{at}.productRef {printable(cited.product_ref)!r} is not a contract this run "
                f"emits from (its emits name: {named})",
            )
        try:
            _resolve(contract, cited.tokens)
        except LookupError:
            raise FluxError(
                code,
                f"{at}.pointer reaches nothing in contract {printable(cited.product_ref)!r}: "
                f"{_where_it_stops(contract, cited.tokens)}",
            ) from None


def _check_citation(
    citation: Citation, profile: Mapping[str, Any], at: str, *, whole_entries: bool = False
) -> None:
    """Refuse (``FLX-3113``) a citation, named *at*, that the pinned *profile* does not publish.

    A citation of an entry that holds statistics (a calendar entry, a date pair, an exposure, a
    history) is read only with *whole_entries*, which only a statistic listed as unused has.
    """
    landing = _landing(citation, profile, at, whole_entries=whole_entries)
    if landing is None:
        return
    found, chain = landing
    if found is None:
        raise FluxError(
            FLX_3113,
            f"{at}.pointer reaches no statistic: it reaches a statistic, a metric, a part "
            "of one, or a table's rowCount",
        )
    if citation.definition is None:
        raise FluxError(
            FLX_3113, f"{at} lands in a {found} statistic; name it with 'definition: {found}'"
        )
    if citation.definition != found:
        raise FluxError(
            FLX_3113,
            f"{at} names {citation.definition}, and the pinned profile holds {found} there",
        )
    if not _published(chain):
        raise FluxError(
            FLX_3113,
            f"{at}.pointer reaches a value the pinned profile withheld; cite a published "
            "one, or state the number as an assumption",
        )


def _landing(
    citation: Citation, profile: Mapping[str, Any], at: str, *, whole_entries: bool = False
) -> Optional[Tuple[Optional[str], List[Tuple[Any, Tuple[str, ...]]]]]:
    """Where *citation* lands: :func:`_cited_statistic`'s answer, or ``None`` for a ``rowCount``.

    Refuses (``FLX-3113``) a pointer that reaches nothing, and a table's
    ``rowCount`` cited with a definition.
    """
    try:
        if _is_row_count(profile, citation.tokens):
            if citation.definition is not None:
                raise FluxError(
                    FLX_3113,
                    f"{at} is a table's rowCount, which has no definition; drop 'definition'",
                )
            return None
        if _is_reference_entry(profile, citation.tokens):
            if citation.definition is not None:
                raise FluxError(
                    FLX_3113,
                    f"{at} is a table published whole under references, which has no "
                    "definition; drop 'definition'",
                )
            return None
        if whole_entries and _is_whole_entry(profile, citation.tokens):
            if citation.definition is not None:
                raise FluxError(
                    FLX_3113,
                    f"{at} is an entry of the profile that holds statistics, which has no "
                    "definition; drop 'definition'",
                )
            return None
        return _cited_statistic(profile, citation.tokens)
    except LookupError:
        depth, _ = _resolved_depth(profile, citation.tokens)
        raise FluxError(
            FLX_3113,
            f"{at}.pointer reaches nothing in the pinned profile past "
            f"{printable(render_pointer(citation.tokens[:depth])) or 'its root'}",
        ) from None
