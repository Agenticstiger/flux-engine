# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Generating columns from a FLUID contract's rules (EXPR-SPEC-2 §6, ADR 0011 step 1).

A contract rule (``exposes[].contract.invariants[]``) that determines a column
is applied to every generated row, so the column holds what the rule says. Steps 1
and 2 generate the two forms whose value is a function of the row alone, and one
whose value is a function of its key:

* a ``derive`` with ``expr`` that reads only the row's own columns;
* a ``check`` of difference form over days, ``k = DAYS_BETWEEN(x, c)`` or
  ``k = DAYS_BETWEEN(c, x)``, whose column ``c`` the Simulation names under
  ``extensions["com.agentics.flux/1"].emits[<exposeId>].invariants.<id>.generates``.

* a contract ``dependency``, one way, whose band is zero violations or an upper bound
  (EXPR-SPEC-2 section 8, ADR 0011 step 2): each key gets its ``to`` values once, on a
  stream addressed by the key, and every row of the key copies them. Under an upper
  bound the ``to`` columns' NULLs fall on NULL rows, drawn per row, so the share of rows
  they make violate stays inside the band.

* on kernel 0.2.0 only, a ``derive`` with ``expr``, and a difference form over days, that read a
  column of the row a link reaches (EXPR-SPEC-2 section 6, ADR 0022): a contract's one hop
  ``<relationship>.<column>`` and a FLUX-side chain of to-one relationships. The value read is what
  the linked expose's own pass writes at the row the link names, so such a plan is applied by the
  rows, through the plans its ``reads`` carry; a column that declares a ``nullFraction`` keeps its
  own NULLs (NULLs first, section 9), which a rule that allows no violating row cannot meet
  (``FLX-6204``).

* on kernel 0.2.0 only, a FLUX-side ``derive`` whose value holds a window over the row's siblings
  (EXPR-SPEC-2 section 5, ADR 0022 section 7): ``ROW_NUMBER``, ``RANK``, ``DENSE_RANK``,
  ``FIRST_VALUE``, ``LAST_VALUE``, ``LAG`` and ``LEAD``. An
  expose with such a rule is made whole in each process that needs any of its rows
  (:func:`apply_rules_whole`): every row's cells, then the rule steps in order, each step over
  every row before the next, so a window sees every sibling's final values of what it reads.

* on kernel 0.2.0 only, a contract ``derive`` with ``aggregate`` over a relationship the Simulation
  lays out with a ``counts`` entry (EXPR-SPEC-2 section 6, ADR 0016 section 5): the value is the
  summary of the parent's children, the run of child rows the counted layout gives it, as the child's
  own pass writes them. The parent's plan carries the child plans (``GeneratorPlan.sums``), and its rows
  are made a row at a time.
* On a history's emit (kernel 0.2.0, ADR 0017 section 7) a FLUX-side ``derive`` that reads ``previous.<column>``
  or ``previous.<relationship>.<column>``. The previous version of row ``i`` is row ``i - 1``, read as the
  expose's own pass writes it, unless ``i`` opens its entity's chain, where every ``previous`` path is NULL.

* on kernel 0.2.0 only, a ``check`` of bounds form whose FLUX setting names its column
  (EXPR-SPEC-2 section 6, :mod:`flux_engine.generator.rule_draws`): the column is drawn inside the
  interval its comparisons leave on the row, over its own columns and the rows its links reach,
  from its declared statistics or from a ``distribution`` relative to a parent value.

* a FLUX-side ``check`` of either form whose own ``generates`` names its column, by the rules of a
  contract's check: its texts are read in the language it declares, so a bound may follow a chain
  of links or use a function of flux-expr/3. Kernel 0.1.0 takes the difference form over the row.

* on kernel 0.2.0 only, a ``derive`` with ``expr``, a difference form and a bounds form whose band is
  a ``percent`` band of positive width are generated at a target share of violating rows
  (EXPR-SPEC-2 section 7): position 0 of the rule's stream (``<row path> + ("rule", R)``) decides
  whether a covered row holds, and a row that does not takes the first of 16 candidates from the
  column's own statistics that violates the rule. The rows each rule makes ``held``, ``drawn``,
  ``infeasible`` or ``notViolated`` are counted in a :class:`~flux_engine.generator.dates.DatesTally`,
  the one the date facts of ADR 0024 use.

Everything else that would determine a column is refused at plan time with
``FLX-6210`` until a later step brings it: an aggregate over any other relationship, a FLUX-side
text that holds one, a dependency with ``bothWays`` or a
band with a lower bound above zero, a rule that determines a key, or a foreign key other than by a copy of a foreign key
to the same keys or a bounds form over a densely laid out ordered key (EXPR-SPEC-2 section 6), a month or year
difference, a rule that reads ``previous`` outside a history's emit or reads children (and one that
reads a link or a window over siblings, or a bounds form, or a ``percent`` band of positive width, on
kernel 0.1.0), a ``percent`` band of a summary, a window or a dependency, a ``percent`` band of a rule
that determines a foreign key, a relationship's ``toColumns``, a column another is drawn ``given``, and an emit with no
``fidelity`` block.

Borrowed patterns. PostgreSQL's generated columns: a generation expression
reads only the current row, which is the scope this step keeps (``GENERATED
ALWAYS AS (expr) STORED``). dbldatagen's ``baseColumn`` ordering: a derived
column is computed after the columns it reads, here a topological order over
what each rule reads, ties in declared column order.

A ``derive`` or a difference form draws nothing. Each rule is applied after the row's own
cells are drawn, so the cells it replaces still consume their streams and no other cell
moves; the output is a function of the row's index and the plan alone, and ``--jobs``
cannot change it. A dependency's ``to`` column draws on a stream of its own, keyed by the
dependency's key (:func:`flux_engine.generator.paths.dependency_stream`), so its value is a
function of the key and the run, whatever the row; under an upper bound a row's NULLs
draw on the dependency's stream for that row
(:func:`flux_engine.generator.paths.dependency_row_stream`).

:func:`model_from_contract` reads every expose of a contract into the
:class:`~flux_engine.expr2.scope.Model` the checker resolves names against.
A contract's texts are core texts and name no version; a FLUX-side text can, on an expose
whose entity has a validity window, and is then refused as a read of another row.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Context, Decimal, InvalidOperation, localcontext
from fractions import Fraction
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Collection,
    Dict,
    FrozenSet,
    Hashable,
    Iterator,
    List,
    Mapping,
    NoReturn,
    Optional,
    Sequence,
    Set,
    Tuple,
    Union,
)

import numpy as np

from flux_engine.core.canonical import canonical_bytes, nfc
from flux_engine.core.errors import FluxError
from flux_engine.core.seedtree import FLX_2202
from flux_engine.expr2.ast import (
    Aggregate,
    And,
    Arith,
    Call,
    Children,
    Column,
    Compare,
    Node,
    Path,
    Window,
    quote_name,
    unparse,
)
from flux_engine.expr2.check import PREDICATE, VALUE, Checked, Read, check
from flux_engine.expr2.errors import (
    FLX_6111,
    FLX_6112,
    FLX_6113,
    FLX_6201,
    FLX_6202,
    FLX_6203,
    FLX_6204,
    FLX_6205,
    FLX_6208,
    FLX_6210,
    Expr2Error,
)
from flux_engine.expr2.evaluate import Session, key_value
from flux_engine.expr2.parser import Parsed, Side, parse
from flux_engine.expr2.rules import (
    aggregate_tree,
    check_flux_side_rule,
    check_language,
    check_rule_ids,
    subtrees,
)
from flux_engine.expr2.scope import Expose, Link, Model, Versions
from flux_engine.expr2.types import ColumnType, Kind, column_type, fit
from flux_engine.generator.dates import (
    CANDIDATE_POSITION,
    CANDIDATES,
    HOLD_POSITION,
    KIND_DATE,
    TIMESTAMP_MAX_MS,
    TIMESTAMP_MIN_MS,
    DatesTally,
    Duration,
    Lifetime,
    Period,
    WithinLevel,
    cut_end,
    cut_table,
    date_of_days,
    days_of_date,
    draw_within,
    fit_in_bounds,
    holding_probability,
    inside,
    intersect,
    interval_of,
    lifetime_in_units,
    lifetimes_meet,
    offset_table,
    offsets_reach_forward,
    positive_target,
    unit_of,
    window_in_units,
)
from flux_engine.generator.memo_check import MemoKeyMismatch
from flux_engine.generator.paths import dates_rule_text
from flux_engine.generator.rates import Rates, thin
from flux_engine.generator.statistics import DATE_EPOCH_ORDINAL
from flux_engine.seam.asof import AsOfEntry
from flux_engine.seam.contract import declared_enum_values
from flux_engine.seam.copies import declares_copies
from flux_engine.seam.coverage import (
    SOURCE_FLUX_RULE_PREFIX,
    SOURCE_LIFETIME_PREFIX,
    SOURCE_RELATIONSHIP_PREFIX,
    SOURCE_RULE_PREFIX,
    SOURCE_SHARED_ATTRIBUTE_PREFIX,
    SOURCE_WITHIN_PREFIX,
)
from flux_engine.seam.declared import (
    KIND_CHECK,
    KIND_CHECK_OVER_LINK,
    KIND_SHARED_ATTRIBUTE,
    KIND_SHARED_COLUMNS,
    REASON_KEY_COLUMN,
    REASON_SELF_LINK,
    NotGenerated,
)
from flux_engine.seam.history import HistoryEntry, columns_set
from flux_engine.seam.keys import (
    ContractKeys,
    ExposeKeys,
    Relationship,
    compile_keys,
    copied_pick,
    declared_exposes,
    window_ends,
)
from flux_engine.seam.links import LinkEntry
from flux_engine.seam.resolve import FLX_3105

if TYPE_CHECKING:
    from flux_engine.core.seedtree import SeedTreeRoot
    from flux_engine.generator.relative_draw import RelativeDistribution
    from flux_engine.generator.rows import ColumnPlan, GeneratorPlan
    from flux_engine.generator.rule_draws import Grain, ValueDraw

# The draws of a bounds form (``rule_draws``, ``relative_draw``) are imported where a rule of that
# form is read or drawn, so a run without one does not load them.

__all__ = [
    "ORIGIN_BUNDLE",
    "ORIGIN_CONTRACT",
    "ORIGIN_SHARED",
    "Band",
    "ParentCondition",
    "PickCopy",
    "PlannedRule",
    "RulePlan",
    "apply_rules",
    "apply_rules_whole",
    "bundle_reference",
    "new_tally",
    "declared_not_generated",
    "flux_rule_entries",
    "model_from_contract",
    "parent_condition",
    "plan_rules",
    "shared_attribute_members",
    "shared_copy_texts",
    "shared_copy_texts_not_generated",
]

#: The settings a contract rule can carry in the Simulation (EXPR-SPEC-2 §1, §6, §7): the column a
#: check generates, the draw of a bounds form relative to a parent value, and the share of covered
#: rows that violate the rule.
_SETTING_KEYS = frozenset({"generates", "distribution", "target"})
#: The settings kernel 0.1.0 reads: a draw relative to a parent value and a share of violations
#: are kernel 0.2.0's, so under 0.1.0 they are unknown keys (``FLX-3105``), as they always were.
_KERNEL_1_SETTING_KEYS = frozenset({"generates"})

_DIFFERENCES = {"DAYS_BETWEEN": "days", "MONTHS_BETWEEN": "months", "YEARS_BETWEEN": "years"}
_ORDER_OPERATORS = frozenset({"<", "<=", ">", ">="})
_BAND_KEYS = (
    "mustBe",
    "mustBeLessThan",
    "mustBeLessOrEqualTo",
    "mustBeGreaterThan",
    "mustBeGreaterOrEqualTo",
    "mustBeBetween",
)

#: Where a rule was declared: the contract's invariants, or the bundle's FLUX-side rules.
ORIGIN_CONTRACT = "contract"
ORIGIN_BUNDLE = "bundle"
#: A copy read from a relationship's ``sharedColumns`` or a column's ``sharedAttribute``
#: (EXPR-SPEC-2 section 9, ADR 0022 section 4): kernel 0.2.0 only.
ORIGIN_SHARED = "shared"
#: The language a copy through several links is read in.
SHARED_CHAIN_LANGUAGE = "flux-expr/2"

#: The keys a FLUX-side rule entry carries (EXPR-SPEC-2 §1): its texts and its band.
_FLUX_RULE_KEYS = frozenset(
    {
        "id",
        "language",
        "derive",
        "expr",
        "check",
        "when",
        "unit",
        *_BAND_KEYS,
        "generates",
        "distribution",
        "target",
    }
)

_DEPENDENCY_KEYS = frozenset({"from", "to", "bothWays"})

FORM_DERIVE = "derive"
FORM_DEPENDENCY = "dependency"
FORM_BOUNDS = "check-bounds"
FORM_OTHER = "check-other"
#: A lifetime's end drawn as a duration from its start (ADR 0024 section 4), kernel 0.2.0 only.
FORM_DURATION = "lifetime"
#: A date within the lifetime of the row a link reaches (ADR 0024 section 5), kernel 0.2.0 only.
FORM_WITHIN = "within"

#: The position of a date's direct value on its rule stream (ADR 0024 section 6): position 0 is
#: the hold draw, which only a ``target`` above zero takes.
DATES_VALUE_POSITION = 1


# ---------------------------------------------------------------------------
# The model a contract's texts are checked against
# ---------------------------------------------------------------------------


def _placeholders(entry: Mapping[str, Any]) -> Tuple[Tuple[str, ...], Tuple[str, ...]]:
    block = entry.get("placeholders")
    if not isinstance(block, Mapping):
        return (), ()

    def texts(key: str) -> Tuple[str, ...]:
        raw = block.get(key)
        if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
            return ()
        return tuple(item for item in raw if isinstance(item, str) and item)

    return texts("values"), texts("prefixes")


def _column_of(entry: Mapping[str, Any]) -> ColumnType:
    declared = str(entry.get("type"))
    try:
        levels = declared_enum_values(declared)
    except FluxError:
        # An expose the Simulation does not emit is never compiled by the seam, so a
        # level list it cannot read is not this reader's refusal to make.
        levels = ()
    values, prefixes = _placeholders(entry)
    return column_type(
        declared,
        enum=levels or None,
        placeholder_values=values,
        placeholder_prefixes=prefixes,
    )


def _versions_of(
    entry: Mapping[str, Any], keys: Optional[Any], expose_id: str
) -> Optional[Versions]:
    """The versions of an expose whose entity has a validity window, or ``None``.

    The entity is the expose's ``natural`` entity, and the window is its two time dimensions
    with ``typeParams.validityParams`` ``isStart`` and ``isEnd`` (EXPR-SPEC-2 §3).
    """
    if keys is None:
        return None
    natural = tuple(
        entity.column for entity in keys.expose(expose_id).entities if entity.kind == "natural"
    )
    ends = window_ends(entry.get("semantics"))
    if not natural or "start" not in ends:
        return None
    return Versions(natural, ends["start"], ends.get("end"))


@dataclass(frozen=True)
class OpenExpose(Expose):
    """An expose with a validity window that a path may cross (ADR 0017 section 8).

    It holds the same versions as :class:`~flux_engine.expr2.scope.Expose`, so ``previous`` still
    resolves on it, but it does not declare a window to a path that reaches it: the planner then
    decides which of its columns a path may read, and the generator which version it reads.
    """

    @property
    def declares_validity_window(self) -> bool:
        return False


def _contract_columns(entry: Mapping[str, Any]) -> Dict[str, ColumnType]:
    """The columns of an expose's declared schema, in declared order."""
    contract = entry.get("contract")
    schema = contract.get("schema") if isinstance(contract, Mapping) else None
    columns: Dict[str, ColumnType] = {}
    if isinstance(schema, Sequence) and not isinstance(schema, (str, bytes)):
        for column in schema:
            if isinstance(column, Mapping) and isinstance(column.get("name"), str):
                columns.setdefault(nfc(column["name"]), _column_of(column))
    return columns


def _links_and_key(
    keys: Optional[ContractKeys], expose_id: str
) -> Tuple[Dict[str, Link], Tuple[str, ...]]:
    """The links of an expose and the columns of its first ``primary`` entity."""
    links: Dict[str, Link] = {}
    if keys is None:
        return links, ()
    declared = keys.expose(expose_id)
    for relationship in declared.relationships:
        links[relationship.name] = Link(
            relationship.name,
            relationship.target,
            relationship.from_columns,
            relationship.to_columns,
        )
    primary = [entity.column for entity in declared.entities if entity.kind == "primary"]
    return links, ((primary[0],) if primary else ())


def model_from_contract(
    contract_document: Mapping[str, Any], *, open_to: Collection[str] = ()
) -> Model:
    """Every expose of *contract_document* as the row scope a text is checked against.

    * Columns come in declared order, typed through RFC-data-rules.md §2.3
      (:func:`~flux_engine.expr2.types.column_type`); the levels of an
      ``enum(...)`` declared type and a column's ``placeholders`` are read.
    * Links are ``semantics.relationships`` (``name``, ``to``, ``fromColumns``,
      ``toColumns``), read through :func:`~flux_engine.seam.keys.compile_keys`, so
      a relationship that does not resolve is its ``FLX-3005``. A contract
      whose FLUID version carries no relationships has no links.
    * The key is the columns of the expose's first ``primary`` entity.

    An expose whose natural entity has a validity window carries its versions, so a
    FLUX-side ``previous`` resolves there and an unversioned expose refuses it
    (``FLX-6106``). A contract's texts are core texts, in which ``previous.x`` names a
    relationship's column, so none of them reaches a previous version.

    The exposes named by *open_to* are history emits (ADR 0017 section 8): a path may cross a
    relationship that reaches one (:class:`OpenExpose`), and the planner checks what it reads.
    """
    keys = compile_keys(contract_document)
    exposes: Dict[str, Expose] = {}
    for expose_id, entry in declared_exposes(contract_document).items():
        columns = _contract_columns(entry)
        links, key = _links_and_key(keys, expose_id)
        kind = OpenExpose if expose_id in open_to else Expose
        exposes[expose_id] = kind(
            expose_id, columns, links, key, _versions_of(entry, keys, expose_id)
        )
    return Model(exposes)


# ---------------------------------------------------------------------------
# Bands (RFC-data-rules.md §1.4, EXPR-SPEC-2 §7)
# ---------------------------------------------------------------------------


def _number(value: Any, where: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal, str)):
        raise ValueError(f"{where} is a number")
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise ValueError(f"{where} is a number") from None
    if not number.is_finite():
        raise ValueError(f"{where} is a finite number")
    return number


@dataclass(frozen=True)
class Band:
    """The expected number or share of violating rows: one ODCS operator and its ``unit``."""

    operator: str
    values: Tuple[Decimal, ...]
    unit: str

    @classmethod
    def read(cls, invariant: Mapping[str, Any], where: str) -> Optional["Band"]:
        """The band *invariant* declares, or ``None`` when it declares none."""
        named = [key for key in _BAND_KEYS if key in invariant]
        if len(named) > 1:
            raise ValueError(f"{where} declares more than one operator: {named}")
        unit = invariant.get("unit", "rows")
        if unit not in ("rows", "percent"):
            raise ValueError(f"{where}: unit is 'rows' or 'percent'")
        if not named:
            return None
        operator = named[0]
        raw = invariant[operator]
        values: Tuple[Decimal, ...]
        if operator == "mustBeBetween":
            if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)) or len(raw) != 2:
                raise ValueError(f"{where}: mustBeBetween is [low, high]")
            values = (_number(raw[0], where), _number(raw[1], where))
        else:
            values = (_number(raw, where),)
        return cls(operator, values, str(unit))

    def zero_violations_meet(self) -> bool:
        """Whether a run with no violating row is within the band."""
        zero = Decimal(0)
        first = self.values[0]
        if self.operator == "mustBe":
            return first == zero
        if self.operator == "mustBeLessThan":
            return zero < first
        if self.operator == "mustBeLessOrEqualTo":
            return zero <= first
        if self.operator == "mustBeGreaterThan":
            return zero > first
        if self.operator == "mustBeGreaterOrEqualTo":
            return zero >= first
        return first <= zero <= self.values[1]

    def allows_only_zero(self) -> bool:
        """Whether zero violations is the one count the band allows (EXPR-SPEC-2 section 8).

        ``mustBe`` or ``mustBeLessOrEqualTo`` zero, ``mustBeBetween`` ``[0, 0]``, and, in
        ``rows`` only, ``mustBeLessThan`` a value up to one, since a count is a whole number.
        """
        zero = Decimal(0)
        first = self.values[0]
        if self.operator in ("mustBe", "mustBeLessOrEqualTo"):
            return first == zero
        if self.operator == "mustBeLessThan":
            return self.unit == "rows" and zero < first <= 1
        if self.operator == "mustBeBetween":
            return first == zero and self.values[1] == zero
        return False

    def upper(self) -> Optional[Tuple[Decimal, bool]]:
        """The band's upper bound and whether it is strict, or ``None`` when it has none."""
        if self.operator in ("mustBe", "mustBeLessOrEqualTo"):
            return self.values[0], False
        if self.operator == "mustBeLessThan":
            return self.values[0], True
        if self.operator == "mustBeBetween":
            return self.values[1], False
        return None

    def needs_a_target(self) -> bool:
        """Whether a run needs a target strictly inside the band: a ``percent`` band of positive width."""
        if self.unit != "percent":
            return False
        first = self.values[0]
        if self.operator == "mustBe":
            return False
        if self.operator == "mustBeBetween":
            return self.values[1] > first
        if self.operator in ("mustBeLessThan", "mustBeLessOrEqualTo"):
            return first > 0
        return first < 100

    def violation_range(self) -> Tuple[Decimal, Decimal]:
        """The low and high end, in percent, of the share of violating rows the band allows.

        An upper bound alone allows from zero, and a lower bound alone up to a hundred, and every
        range is cut to 0 to 100, the shares a run can have. Only a ``percent`` band for which
        :meth:`needs_a_target` holds can have a target strictly inside it.
        """
        first = self.values[0]
        if self.operator == "mustBe":
            low, high = first, first
        elif self.operator in ("mustBeLessThan", "mustBeLessOrEqualTo"):
            low, high = Decimal(0), first
        elif self.operator == "mustBeBetween":
            low, high = first, self.values[1]
        else:
            low, high = first, Decimal(100)
        return max(low, Decimal(0)), min(high, Decimal(100))

    def as_document(self) -> Dict[str, Any]:
        return {
            "operator": self.operator,
            "values": [str(value) for value in self.values],
            "unit": self.unit,
        }


# ---------------------------------------------------------------------------
# The plan
# ---------------------------------------------------------------------------


def _fraction_text(value: Fraction) -> str:
    """*value*, a fraction whose denominator holds no prime but 2 and 5, as its plain decimal text."""
    with localcontext(Context(prec=200)):
        return format(Decimal(value.numerator) / Decimal(value.denominator), "f")


@dataclass(frozen=True)
class RelativeSetting:
    """A bounds form's ``distribution`` setting, read and checked against its contract (EXPR-SPEC-2 section 6).

    ``of`` is the canonical text of the setting's ``of``, ``form`` which of
    :mod:`~flux_engine.generator.relative_draw`'s forms it is, ``parent`` the canonical text of the
    parent value ``p`` it reads, and ``distribution`` the histogram.
    """

    of: str
    form: str
    parent: str
    distribution: RelativeDistribution

    def as_document(self) -> Dict[str, Any]:
        """The setting as the plan records it: exact decimal texts, so the digest covers what was declared."""
        distribution = self.distribution
        return {
            "of": self.of,
            "bins": [_fraction_text(edge) for edge in distribution.bins],
            "binWeights": [_fraction_text(weight) for weight in distribution.weights],
            "closed": distribution.closed,
        }


@dataclass(frozen=True)
class PlannedRule:
    """One invariant of the emitted expose, as the plan records it.

    ``text`` is the canonical text of the rule: the ``check``, or a ``derive``'s
    ``expr``. ``origin`` says where it was declared, and ``language`` is the one a FLUX-side
    rule (origin ``bundle``) declares, which its texts are read in. ``column`` is the column the rule determines, or ``None`` for a
    rule that only checks. ``k``, ``x`` and ``sign`` are a difference form's two
    sides and its direction (``c = x + sign * k`` days).
    """

    id: str
    form: str
    text: str
    column: Optional[str] = None
    when: Optional[str] = None
    band: Optional[Band] = None
    k: Optional[str] = None
    x: Optional[str] = None
    sign: int = 1
    reads: Tuple[str, ...] = ()
    origin: str = ORIGIN_CONTRACT
    language: Optional[str] = None
    #: A dependency's ``from`` and ``to`` columns, and the ``to`` columns that are foreign keys.
    from_columns: Tuple[str, ...] = ()
    to_columns: Tuple[str, ...] = ()
    foreign_columns: Tuple[str, ...] = ()
    #: The share of covered rows that are NULL rows, when a dependency's band draws its ``to``
    #: columns' NULLs per row (EXPR-SPEC-2 section 8); ``None`` when they are drawn per key.
    null_rows: Optional[Decimal] = None
    #: The relationship paths the rule's texts read (``Read.path`` of each read through a link),
    #: sorted (EXPR-SPEC-2 section 6). Empty for a rule that reads only its own row.
    paths: Tuple[Tuple[str, ...], ...] = ()
    #: Whether a ``derive``'s whole value is a path: its column is then a copy of the linked row's.
    whole_path: bool = False
    #: The coverage source of a copy read from ``sharedColumns`` or ``sharedAttribute``; ``None``
    #: for every other rule, whose source is its id.
    source: Optional[str] = None
    #: What names a copy in a refusal that its path earns: the ``sharedAttribute`` and its members.
    blame: str = ""
    #: Whether a ``derive``'s texts hold a window over the row's siblings (EXPR-SPEC-2 section 5):
    #: the expose is then made whole in each process that needs a row of it (ADR 0022 section 7).
    windowed: bool = False
    #: The text of the sentinel a copy writes on a row whose link reaches no row, in place of NULL
    #: (ADR 0022 section 6); ``None`` for a rule with none.
    sentinel: Optional[str] = None
    #: The child expose and relationship a contract ``derive`` with ``aggregate`` summarises
    #: (EXPR-SPEC-2 section 5, ADR 0016 section 5); ``None`` for every other rule. Its ``text`` is
    #: the summary written as a FLUX-side text.
    summary: Optional[Tuple[str, str]] = None
    #: A lifetime's duration (form ``lifetime``): the end is drawn from the row's own start.
    duration: Optional[Duration] = None
    #: A ``within`` entry (form ``within``): the date is drawn inside the lifetime of the linked row.
    within: Optional[WithinLevel] = None
    #: A lifetime's end that is also a period within a linked row's lifetime (form ``lifetime``).
    period: Optional[Period] = None
    #: Whether a FLUX-side ``derive`` reads the entity's previous version (EXPR-SPEC-2 section 3):
    #: only a history's emit generates it (ADR 0017 section 7), by the rows, one entity at a time.
    previous: bool = False
    #: Whether a dependency holds by construction: a history's parent layout gives every version
    #: of an entity one parent row, so the foreign key is a function of the entity. The layout
    #: sets the columns, the rule draws nothing and sets nothing, and it is still checked.
    by_layout: bool = False
    #: A bounds form's comparisons of the generated column, each as the operator that reads
    #: ``column <op> value`` and the canonical text of the other side (EXPR-SPEC-2 section 6); empty
    #: for every other rule. The rule's interval is the tightest of them.
    bounds: Tuple[Tuple[str, str], ...] = ()
    #: A bounds form's ``distribution`` setting, the draw relative to a parent value.
    relative: Optional[RelativeSetting] = None
    #: The share of covered rows that violate the rule, in percent, as a decimal text: the rule's
    #: ``target`` setting or the middle of its ``percent`` band (EXPR-SPEC-2 section 7). ``None`` for
    #: a rule that generates no violation.
    target: Optional[str] = None
    #: Whether the rule determines a one-column foreign key: a copy of another row's foreign key
    #: to the same keys, or a bounds form over an ordered key (EXPR-SPEC-2 section 6). It is listed
    #: in the plan only when set, so a plan with none keeps every byte it had.
    foreign: bool = False
    #: A copy of a foreign key: the relationship it is read through and the column it reads, which
    #: the relations check reads to refuse a NULL written into a required column. Not in the plan.
    copied_from: Optional[Tuple[str, str]] = None

    @property
    def counted(self) -> bool:
        """Whether a run counts what each covered row came to: a bounds form, or a rule with a target."""
        return bool(self.bounds) or self.target is not None

    @property
    def determines(self) -> Tuple[str, ...]:
        """The columns this rule sets: a dependency's ``to`` columns, else its one column."""
        if self.by_layout:
            return ()
        if self.form == FORM_DEPENDENCY:
            return self.to_columns
        return () if self.column is None else (self.column,)


@dataclass(frozen=True)
class PlannedLink:
    """A conditional link of the emitted expose, as the plan records it (ADR 0022 section 5).

    ``when`` is the canonical predicate over the row's own columns, ``columns`` the relationship's
    ``fromColumns`` and ``reads`` the columns the predicate reads. ``after`` is how many of the
    plan's determined columns are set before this step: it runs once the columns it reads are set
    and before any rule that reads the link's columns.
    """

    relationship: str
    when: str
    columns: Tuple[str, ...]
    reads: Tuple[str, ...] = ()
    after: int = 0


@dataclass
class _LinkStep:
    """A compiled conditional link: the positions of its columns, and its predicate."""

    relationship: str
    positions: Tuple[int, ...]
    when: Checked


@dataclass
class _Dependency:
    """A dependency's compiled reads: where its ``from`` values sit in a row, and their kinds."""

    rule: PlannedRule
    positions: Tuple[int, ...]
    kinds: Tuple[str, ...]
    reference: str
    driver: Optional[Any] = None
    #: The rule's NULL-row share, each ``to`` column's chance of a NULL on a NULL row, in
    #: ``to`` order, and where this step's column sits in that order.
    null_rows: Optional[Decimal] = None
    null_given: Tuple[Decimal, ...] = ()
    slot: int = 0


@dataclass
class _Draw:
    """What a rule that draws needs per row: its stream, its value draw and its hold probability.

    A rule draws when it is a bounds form that generates its column, or carries a share of
    violating rows (EXPR-SPEC-2 section 7). ``text`` is the rule stream's ``R``, ``values`` the
    sampler calls its value takes (``v``, none for a ``derive`` or a difference form) and
    ``hold`` the probability that a covered row holds the rule, ``None`` for a rule that has no
    target.
    """

    rule_id: str
    text: str
    values: int = 0
    #: A bounds form: the grain of its column, its value draw, and the parent value of a
    #: ``distribution`` when it has one.
    grain: Optional[Grain] = None
    value: Optional[ValueDraw] = None
    parent: Optional[Checked] = None
    #: The rule's target in percent, and the probability a covered row holds, which the step
    #: works out once it knows whether the column's NULLs come first.
    target: Optional[str] = None
    hold: Optional[Decimal] = None
    #: A bounds form over a foreign key: the first and last key the parent holds, in the column's
    #: units. The interval is cut to them, and the parent's keys are one per unit between them.
    keys: Optional[Tuple[int, int]] = None


@dataclass
class _Item:
    when: Optional[Checked]
    value: Optional[Checked] = None
    k: Optional[Checked] = None
    x: Optional[Checked] = None
    sign: int = 1
    #: A copy's sentinel as the column holds it, and the path whose first missing hop writes it.
    sentinel: Any = None
    has_sentinel: bool = False
    path: Tuple[str, ...] = ()
    #: A bounds form's comparisons, as ``column <op> value``: the operator and the value's text.
    bounds: Tuple[Tuple[str, Checked], ...] = ()
    draw: Optional[_Draw] = None


@dataclass
class _Step:
    column: str
    position: int
    column_type: ColumnType
    plan: "ColumnPlan"
    items: List[_Item] = field(default_factory=list)
    dependency: Optional[_Dependency] = None
    #: NULLs first (EXPR-SPEC-2 section 9): a column a rule determines through a link, and that
    #: declares a ``nullFraction``, keeps a NULL its own draw made.
    keeps_nulls: bool = False
    #: A lifetime's duration: the end is drawn from the row's own start (ADR 0024 section 4).
    duration: Optional["_DurationStep"] = None
    #: The ``within`` entries of a date column, drawn together (ADR 0024 section 5).
    within: Optional["_WithinStep"] = None
    #: A lifetime's end that is cut at the ends of the parents of its period (ADR 0024 section 5).
    period: Optional["_PeriodStep"] = None
    #: The seasonal rates that thin the column's date (ADR 0025 section 2), when it has an entry.
    rates: Optional[Rates] = None


@dataclass
class _PeriodStep:
    """A compiled period end: where the start sits in a row and the run's window in the end's units."""

    period: Period
    start_position: int
    window: Optional[Tuple[int, int]]


@dataclass
class _WithinStep:
    """A compiled date within linked lifetimes: its entries, nearest first, and the window in its units."""

    levels: Tuple[WithinLevel, ...]
    kind: str
    window: Optional[Tuple[int, int]]
    #: The date column's own declared range ``R`` in its units (ADR 0024 section 5).
    bounds: Optional[Tuple[int, int]] = None


@dataclass
class _DurationStep:
    """A compiled duration: where the start sits in a row and the run's window in the column's units."""

    duration: Duration
    start_position: int
    window: Optional[Tuple[int, int]]
    #: Where the dwell family's ``given`` column sits in a row and its FLUID SQL/1 kind (ADR 0025
    #: section 3), when the duration has one.
    given_position: Optional[int] = None
    given_kind: Optional[str] = None


@dataclass
class _Compiled:
    index: Dict[str, int]
    steps: Tuple[Union[_Step, _LinkStep], ...]


@dataclass(frozen=True)
class RulePlan:
    """The rules of one emitted expose and the order its determined columns are set in.

    The texts are kept as canonical strings and compiled once per process, so
    the plan pickles (a worker process receives it) and the compiled checkers,
    which hold closures, never travel. ``order`` lists the determined columns in
    generation order.
    """

    contract_id: Optional[str]
    expose_id: str
    model: Model
    rules: Tuple[PlannedRule, ...]
    order: Tuple[str, ...]
    #: The conditional links (kernel 0.2.0), each a step ordered with the rules.
    links: Tuple[PlannedLink, ...] = ()
    #: The seasonal rates of the emit's date columns, one entry per column (ADR 0025 section 2).
    rates: Tuple[Rates, ...] = ()
    #: The as-of links of the emit (kernel 0.2.0, ADR 0017 section 8): a path through the relationship
    #: reads the version of the linked entity valid on the row's date.
    asof: Tuple[AsOfEntry, ...] = ()
    #: The copies into a foreign key of another relationship (kernel 0.2.0, ADR 0022 section 4
    #: amendment of 2026-11-24): each sets that relationship's pick instead of a rule's cell.
    pick_copies: Tuple["PickCopy", ...] = ()
    _cache: Dict[str, Any] = field(default_factory=dict, init=False, repr=False, compare=False)

    def __getstate__(self) -> Dict[str, Any]:
        return {key: value for key, value in self.__dict__.items() if key != "_cache"}

    def __setstate__(self, state: Mapping[str, Any]) -> None:
        for key, value in state.items():
            object.__setattr__(self, key, value)
        object.__setattr__(self, "_cache", {})

    @property
    def only_dates(self) -> bool:
        """Whether the plan holds the emit's as-of entries and nothing else: the emit has no rule of its own."""
        return bool(self.asof) and not (self.rules or self.links or self.pick_copies)

    @property
    def determined(self) -> FrozenSet[str]:
        """The columns a rule sets."""
        return frozenset(self.order)

    def date_facts(self) -> Tuple[str, ...]:
        """The ids of the facts of ``lifetimes`` and ``within`` this plan generates (ADR 0024 section 7).

        A lifetime's fact is generated when its end has a duration; each ``within`` entry, a period
        included, is one. They are the ids ``verify`` names a fact by, without the expose.
        """
        facts = [_date_fact(rule) for rule in self.rules]
        return tuple(dict.fromkeys(fact.id for fact in facts if fact is not None))

    @property
    def has_rates(self) -> bool:
        """Whether a date column of the emit has seasonal rates, so its dates are drawn by thinning."""
        return bool(self.rates)

    @property
    def has_date_targets(self) -> bool:
        """Whether a fact of ``lifetimes`` or ``within`` carries a target above zero, so rows violate it."""
        return _has_date_targets(self.rules)

    @property
    def windowed(self) -> bool:
        """Whether a rule holds a window over siblings, so the expose is made whole."""
        return any(rule.windowed for rule in self.rules)

    @property
    def summarised(self) -> FrozenSet[str]:
        """The columns a summary over children sets, and every column a rule computes from one.

        A row of the expose holds none of them until its children are known (ADR 0016 section 5).
        """
        found = {rule.column for rule in self.rules if rule.summary is not None and rule.column}
        grew = bool(found)
        while grew:
            grew = False
            for rule in self.rules:
                new = set(rule.determines) - found
                if new and (set(rule.reads) | set(rule.from_columns)) & found:
                    found |= new
                    grew = True
        return frozenset(found)

    def link_reads(self) -> FrozenSet[Tuple[str, str]]:
        """The ``(exposeId, column)`` each rule reads through a link, in its text and its condition."""
        found: Set[Tuple[str, str]] = set()
        for rule in self.rules:
            if not rule.paths:
                continue
            checked = [
                self._checked(text, rule, value=True)
                for text in _value_texts(rule)
                if text is not None
            ]
            if rule.when is not None:
                checked.append(self._checked(rule.when, rule, value=False))
            found.update(
                (read.expose, read.column)
                for text in checked
                for read in text.reads
                if read.reach == "link" or (read.reach == "previous" and len(read.path) > 1)
            )
        return frozenset(found)

    def carried_from(self, rule: PlannedRule) -> Optional[FrozenSet[str]]:
        """The own columns *rule* falls back on, when it is ``COALESCE(previous.<its own column>, ...)``.

        ``None`` for any other text, one that names ``previous`` again included. The columns are those that
        stand alone as an argument. Every version holds what the first one took, unless that was NULL.
        """
        tree = self._checked(rule.text, rule, value=True).parsed.tree
        if rule.when is not None or not isinstance(tree, Call) or tree.name != "COALESCE":
            return None
        first, others = tree.args[0], tree.args[1:]
        if (
            not isinstance(first, Path)
            or (first.root, first.parts) != ("previous", (rule.column,))
            or any(_names_previous(part) for part in others)
        ):
            return None
        return frozenset(
            part.name for part in others if isinstance(part, Column) and part.relationship is None
        )

    def link_paths(self) -> FrozenSet[Tuple[Tuple[str, ...], str, str]]:
        """The ``(path, exposeId, column)`` each rule reads through a link, in its text and its condition.

        *path* is the relationships followed from the expose, or from its previous version, to the
        row the column is read on.
        """
        return frozenset(read for rule in self.rules for read in self._link_reads(rule))

    def _link_reads(self, rule: PlannedRule) -> Set[Tuple[Tuple[str, ...], str, str]]:
        """What one rule adds to :meth:`link_paths`."""
        if not rule.paths:
            return set()
        checked = [
            self._checked(text, rule, value=True) for text in _value_texts(rule) if text is not None
        ]
        if rule.when is not None:
            checked.append(self._checked(rule.when, rule, value=False))
        return {
            (read.path[1:] if read.reach == "previous" else read.path, read.expose, read.column)
            for text in checked
            for read in text.reads
            if read.reach == "link" or (read.reach == "previous" and len(read.path) > 1)
        }

    def link_reader(self, path: Tuple[str, ...], expose_id: str, column: str) -> str:
        """The id of the first rule that reads *column* of *expose_id* along *path* (:meth:`link_paths`)."""
        return next(
            rule.id for rule in self.rules if (path, expose_id, column) in self._link_reads(rule)
        )

    def asof_date(self, relationship: str) -> Optional[str]:
        """The column that dates a read through *relationship*, or ``None`` when it has no as-of entry."""
        for entry in self.asof:
            if entry.relationship == relationship:
                return entry.date
        return None

    @property
    def has_previous(self) -> bool:
        """Whether a rule reads the entity's previous version."""
        return any(rule.previous for rule in self.rules)

    @property
    def covers_every_row(self) -> FrozenSet[str]:
        """The determined columns a ``derive`` without ``when`` sets on every row.

        Only these may declare no draw of their own. A column whose rules leave a
        row uncovered (every ``derive`` on it has a ``when``), or whose difference
        form can meet an empty interval, takes its own source on those rows
        (EXPR-SPEC-2 section 9), so it is planned like any other column.
        """
        return frozenset(
            rule.column
            for rule in self.rules
            if rule.column is not None
            and (
                (rule.form == FORM_DURATION and rule.duration is not None)
                or (rule.form == FORM_DERIVE and rule.when is None)
            )
        )

    @property
    def bounded(self) -> FrozenSet[str]:
        """The columns a bounds form generates, which may declare no draw of their own."""
        return frozenset(rule.column for rule in self.rules if rule.bounds and rule.column)

    def counted_rules(self) -> Tuple[str, ...]:
        """The ids of the rules whose rows a run counts: a bounds form, and a rule with a target.

        None for a plan whose expose is made whole (a window over siblings), which a run does not
        count (EXPR-SPEC-2 section 7).
        """
        if self.windowed:
            return ()
        return tuple(dict.fromkeys(rule.id for rule in self.rules if rule.counted))

    def refuse_given_on_determined(self, plans: Sequence["ColumnPlan"]) -> None:
        """Refuse what a determined column cannot be in this version (``FLX-6210``).

        No column may be drawn ``given`` a determined one, and a column a difference form
        generates may not be drawn ``given`` another: whether a solved date has weight
        would then depend on the level the other column drew in that row.
        """
        determined = self.determined
        solved = {
            rule.column
            for rule in self.rules
            if rule.column and rule.form not in (FORM_DERIVE, FORM_DURATION, FORM_WITHIN)
        }
        for column_plan in plans:
            parents = column_plan.statistics.parents
            if parents and column_plan.column.name in solved:
                raise Expr2Error(
                    FLX_6210,
                    f"column {column_plan.column.name!r} is generated by a difference form and "
                    f"drawn given {', '.join(repr(name) for name in parents)}; this version does "
                    "not weigh a solved date by the level another column drew",
                )
            for given in parents:
                if given in determined:
                    raise Expr2Error(
                        FLX_6210,
                        f"column {column_plan.column.name!r} is drawn given {given!r}, which a "
                        "rule determines; this version does not generate a determined column "
                        "that another is drawn given",
                    )
        self._refuse_undrawable_targets(plans)
        self._refuse_candidateless_targets(plans)
        self._refuse_undrawable_bounds(plans)
        self._refuse_candidateless_shares(plans)

    def _refuse_undrawable_bounds(self, plans: Sequence["ColumnPlan"]) -> None:
        """Refuse a bounds form whose column the draw cannot be made from, before any row is drawn.

        An interval open on one side over a column that declares nothing to close it is ``FLX-6205``;
        a family the draw does not take (a rate, a copula, an exact allocation) is ``FLX-6210``.
        """
        by_name = {column_plan.column.name: column_plan for column_plan in plans}
        columns = self.model.exposes[self.expose_id].columns
        for rule in self.rules:
            if not rule.bounds or rule.column is None:
                continue
            from flux_engine.generator.rule_draws import compile_value_draw, grain_of

            grain = grain_of(columns[rule.column])
            assert grain is not None  # _Reader._bounds_rule refused any other column
            compile_value_draw(
                rule.id,
                rule.column,
                by_name[rule.column],
                grain,
                distribution=(
                    None
                    if rule.relative is None
                    else (rule.relative.distribution, rule.relative.form)
                ),
                closed=_closed(rule),
            )

    def _refuse_candidateless_shares(self, plans: Sequence["ColumnPlan"]) -> None:
        """Refuse a target on a column its violating rows cannot be drawn for (EXPR-SPEC-2 section 7).

        A violating row draws its candidates from the column's own declared statistics: a column
        that declares none has nothing to draw (``FLX-6205``), and one drawn ``given`` another, as
        part of a copula or by exact allocation needs more than the candidate's own draw
        (``FLX-6210``).
        """
        by_name = {column_plan.column.name: column_plan for column_plan in plans}
        for rule in self.rules:
            if rule.target is None or rule.column is None:
                continue
            column_plan = by_name[rule.column]
            if column_plan.family is None:
                raise Expr2Error(
                    FLX_6205,
                    f"rule {rule.id!r} generates {rule.target} percent violating rows, and column "
                    f"{rule.column!r} declares no statistics its violating rows could be drawn "
                    "from; declare a range, bins or levels for it",
                )
            if column_plan.statistics.parents:
                raise Expr2Error(
                    FLX_6210,
                    f"rule {rule.id!r} generates {rule.target} percent violating rows, and column "
                    f"{rule.column!r} is drawn given another column; this version draws a "
                    "violating row's candidates without a given level",
                )
            if column_plan.copula is not None or column_plan.allocated_rows is not None:
                raise Expr2Error(
                    FLX_6210,
                    f"rule {rule.id!r} generates {rule.target} percent violating rows, and column "
                    f"{rule.column!r} is drawn as part of a copula or by exact allocation; this "
                    "version draws a violating row's candidates from the column's own statistics",
                )

    def _refuse_candidateless_targets(self, plans: Sequence["ColumnPlan"]) -> None:
        """Refuse a target whose violating rows have no statistics to draw candidates from (ADR 0024 section 7).

        A violating row draws its candidates from the column's own statistics: a column that
        declares none (a lifetime's end that only its duration draws) has nothing to draw
        (``FLX-6205``, as EXPR-SPEC-2 section 7 refuses a target with no statistics), and one drawn
        ``given`` another would need that column's level in the row (``FLX-6210``).
        """
        by_name = {column_plan.column.name: column_plan for column_plan in plans}
        for rule in self.rules:
            fact = _date_fact(rule)
            if fact is None or rule.column is None or not positive_target(fact.target):
                continue
            column_plan = by_name[rule.column]
            if column_plan.family is None:
                raise Expr2Error(
                    FLX_6205,
                    f"rule {rule.id!r} declares a target, and column {rule.column!r} declares no "
                    "statistics its violating rows could be drawn from; declare a range or "
                    "bins for it",
                )
            if column_plan.statistics.parents:
                raise Expr2Error(
                    FLX_6210,
                    f"rule {rule.id!r} declares a target, and column {rule.column!r} is drawn "
                    "given another column; this version draws a violating row's candidates "
                    "without a given level",
                )

    def _refuse_undrawable_targets(self, plans: Sequence["ColumnPlan"]) -> None:
        """Refuse a dependency's ``to`` column that has nothing to draw on its own stream (``FLX-6210``).

        An identifier is a function of the row index, a column drawn ``given`` another needs
        that column's level in the row, and a column that is not a foreign key and declares no
        draw has no statistics: none can be drawn once per key.
        """
        from flux_engine.generator.families import ColumnType as _PlannedType

        by_name = {column_plan.column.name: column_plan for column_plan in plans}
        for rule in self.rules:
            if rule.form != FORM_DEPENDENCY or rule.by_layout:
                continue
            for column in rule.to_columns:
                column_plan = by_name[column]
                if column_plan.column_type is _PlannedType.IDENTIFIER:
                    reason = "is an identifier, a function of the row index"
                elif column_plan.statistics.parents:
                    reason = "is drawn given " + ", ".join(
                        repr(name) for name in column_plan.statistics.parents
                    )
                elif column_plan.family is None and column not in rule.foreign_columns:
                    reason = "declares no draw and is not a foreign key"
                else:
                    continue
                raise Expr2Error(
                    FLX_6210,
                    f"dependency {rule.id!r} determines {column!r}, which {reason}; this version "
                    "draws a 'to' column once per key from the column's own declared statistics",
                )

    def rules_of(self, column: str) -> Tuple[PlannedRule, ...]:
        """The rules that determine *column*, in declaration order."""
        return tuple(rule for rule in self.rules if column in rule.determines)

    def checks(self) -> Tuple[PlannedRule, ...]:
        """The rules that only check: they set no column, and are not a dependency.

        An expose whose values a generator plugin makes is held to these on every row it covers
        (:func:`flux_engine.generator.plugin.check_rows`).
        """
        return tuple(
            rule
            for rule in self.rules
            if rule.column is None and rule.form not in (FORM_DERIVE, FORM_DEPENDENCY)
        )

    def other_reads(self) -> Tuple[Tuple[PlannedRule, str, Tuple[str, ...], str], ...]:
        """What the rules read through a link that :meth:`link_paths` leaves out, in declared order.

        That is what a check that sets no column reads, for which the plan records no path since it
        draws nothing, and what a window reads on the siblings of a row. Each is the rule, the expose
        the path starts at, the path and the column: the expose is the emit's own, or the child of a
        summary.
        """
        found: List[Tuple[PlannedRule, str, Tuple[str, ...], str]] = []
        checks = {id(rule) for rule in self.checks()}
        for rule in self.rules:
            texts: List[Optional[Checked]] = []
            if id(rule) in checks:
                texts.extend(self.predicate_of(rule))
            elif rule.windowed:
                texts.extend(
                    self._checked(text, rule, value=True)
                    for text in _value_texts(rule)
                    if text is not None
                )
            reads = {
                (*start, read.column)
                for text in texts
                if text is not None
                for read in text.reads
                if (read.reach != "link" or rule.column is None)
                and (start := self._from_where(read)) is not None
            }
            found.extend((rule, start, path, column) for start, path, column in sorted(reads))
        return tuple(found)

    def _from_where(self, read: Read) -> Optional[Tuple[str, Tuple[str, ...]]]:
        """The expose whose row *read* follows a link from, and the path; ``None`` when it follows none.

        In a summary that is a child, or a child's child where one summary is inside another.
        """
        here, path = self.expose_id, read.path
        if read.reach in ("previous", "siblings"):
            path = path[1:]
        elif read.reach == "children":
            exposes = self.model.exposes
            if path[0] not in exposes:
                path = path[1:]  # the partition of the window the summary is in
            while len(path) > 1 and path[0] in exposes:
                link = exposes[path[0]].links.get(path[1])
                if link is None or link.target != here:
                    break
                here, path = path[0], path[2:]
        return (here, path) if path else None

    def predicate_of(self, rule: PlannedRule) -> Tuple[Checked, Optional[Checked]]:
        """A check's predicate, and the predicate of its ``when``, compiled to evaluate on a row."""
        when = None if rule.when is None else self._checked(rule.when, rule, value=False)
        return self._checked(rule.text, rule, value=False), when

    @staticmethod
    def _rule_document(rule: PlannedRule, position: Mapping[str, int]) -> Dict[str, Any]:
        if rule.period is not None or rule.within is not None or rule.duration is not None:
            return RulePlan._dated_document(rule, position)
        if rule.form == FORM_DEPENDENCY:
            return {
                "id": rule.id,
                "form": rule.form,
                "from": list(rule.from_columns),
                "to": list(rule.to_columns),
                "band": None if rule.band is None else rule.band.as_document(),
                "order": [position[column] for column in rule.to_columns if column in position],
                "origin": rule.origin,
                "nullRows": None if rule.null_rows is None else str(rule.null_rows),
                **({"byLayout": True} if rule.by_layout else {}),
            }
        return RulePlan._text_document(rule, position)

    @staticmethod
    def _dated_document(rule: PlannedRule, position: Mapping[str, int]) -> Dict[str, Any]:
        """The document of a rule a period, a within entry or a duration sets.

        Only an emit that declares one lists it, so a plan with none keeps every byte it had.
        """
        assert rule.column is not None
        document: Dict[str, Any] = {
            "id": rule.id,
            "form": rule.form,
            "column": rule.column,
            "order": position[rule.column],
        }
        if rule.period is not None:
            document["period"] = rule.period.as_document()
            if rule.duration is not None:
                document["lifetime"] = rule.duration.as_document()
        elif rule.within is not None:
            document["within"] = rule.within.as_document()
        elif rule.duration is not None:
            document["lifetime"] = rule.duration.as_document()
        return document

    @staticmethod
    def _text_document(rule: PlannedRule, position: Mapping[str, int]) -> Dict[str, Any]:
        """The document of a rule written as a text."""
        document: Dict[str, Any] = {
            "id": rule.id,
            "form": rule.form,
            "text": rule.text,
            "column": rule.column,
            "when": rule.when,
            "band": None if rule.band is None else rule.band.as_document(),
            "order": None if rule.column is None else position[rule.column],
        }
        if rule.paths:
            # Only a rule that reads through a link lists its paths, so a plan with none keeps
            # every byte it had.
            document["paths"] = [list(path) for path in rule.paths]
        if rule.previous:
            document["previous"] = True
        if rule.bounds:
            # Only a bounds form that generates its column lists its comparisons and its draw,
            # and only a rule with a share of violations lists its target, so a plan with none
            # keeps every byte it had.
            document["bounds"] = [[operator, text] for operator, text in rule.bounds]
        if rule.relative is not None:
            document["distribution"] = rule.relative.as_document()
        if rule.target is not None:
            document["target"] = rule.target
        if rule.foreign:
            document["foreignKey"] = True
        if rule.sentinel is not None:
            document["sentinel"] = rule.sentinel
        if rule.origin == ORIGIN_SHARED:
            # Only a copy says so, and a chain of links says it is read as a FLUX-side text, so a
            # plan with none keeps every byte it had.
            document["origin"] = rule.origin
            if rule.language is not None:
                document["language"] = rule.language
        elif rule.origin != ORIGIN_CONTRACT:
            # Only a FLUX-side rule says where it came from and in which language its text
            # is read, so a plan with none keeps every byte it had.
            document["origin"] = rule.origin
            document["language"] = rule.language
        return document

    def as_document(self) -> Dict[str, Any]:
        """The rules as canonical-ready JSON, for ``generatorDigest``."""
        position = {column: index for index, column in enumerate(self.order)}
        document: Dict[str, Any] = {
            "contractId": self.contract_id,
            "rules": [self._rule_document(rule, position) for rule in self.rules],
        }
        if self.links:
            # Only a plan with a conditional link lists them, so a plan with none keeps every
            # byte it had.
            document["links"] = [
                {"relationship": link.relationship, "when": link.when, "order": link.after}
                for link in self.links
            ]
        if self.rates:
            # Only an emit that declares seasonal rates lists them, so a plan with none keeps
            # every byte it had.
            document["rates"] = [rates.as_document() for rates in self.rates]
        if self.asof:
            # Only a plan with an as-of link lists them, so a plan with none keeps every byte it had.
            document["asOf"] = [entry.as_member() for entry in self.asof]
        return document

    # ------------------------------------------------------------ compiling

    def _compiled(self, plan: "GeneratorPlan") -> _Compiled:
        # The steps read the plan's column statistics, so they are compiled per plan: a
        # RulePlan handed to a second build_plan compiles again rather than reuse the first.
        cached = self._cache.get("compiled")
        if cached is not None and cached[0] is plan:
            compiled_for_plan = cached[1]
            assert isinstance(compiled_for_plan, _Compiled)
            return compiled_for_plan
        index = {column_plan.column.name: i for i, column_plan in enumerate(plan.columns)}
        steps: List[Union[_Step, _LinkStep]] = []
        for slot, column in enumerate(self.order):
            steps.extend(self._link_steps(slot, index))
            steps.append(self._column_step(column, index, plan))
        steps.extend(self._link_steps(len(self.order), index))
        compiled = _Compiled(index, tuple(steps))
        self._cache["compiled"] = (plan, compiled)
        return compiled

    def _column_step(self, column: str, index: Mapping[str, int], plan: "GeneratorPlan") -> _Step:
        """The compiled step of one determined *column*, with its rules' items and dependency."""
        column_plan = plan.column_plan(column)
        step = _Step(
            column=column,
            position=index[column],
            column_type=self.model.exposes[self.expose_id].columns[column],
            plan=column_plan,
        )
        within_levels: List[WithinLevel] = []
        for rule in self.rules_of(column):
            if rule.summary is not None and not plan.sums:
                continue  # the copy of a parent a child reads: no child plan to summarise
            if rule.form == FORM_DEPENDENCY:
                step.dependency = self._dependency_step(rule, column, index, plan)
            elif rule.within is not None:
                within_levels.append(rule.within)
                # NULLs first (EXPR-SPEC-2 section 9): the date's own NULL stands.
                step.keeps_nulls = column_plan.statistics.null_fraction is not None
            elif rule.duration is not None or rule.period is not None:
                self._lifetime_steps(step, rule, index, plan)
                # NULLs first (EXPR-SPEC-2 section 9): the end's own NULL stands.
                step.keeps_nulls = column_plan.statistics.null_fraction is not None
            else:
                step.items.append(self._item(rule, column, column_plan, plan))
                if rule.paths and column_plan.statistics.null_fraction is not None:
                    step.keeps_nulls = True
        _set_holds(step, column_plan.statistics.null_fraction if step.keeps_nulls else None)
        if within_levels:
            ordered = tuple(sorted(within_levels, key=lambda level: len(level.relationship)))
            step.within = _WithinStep(
                ordered,
                ordered[0].kind,
                window_in_units(ordered[0].kind, plan.time_bounds),
                ordered[0].bounds,
            )
        step.rates = next((rates for rates in self.rates if rates.column == column), None)
        return step

    def _lifetime_steps(
        self, step: _Step, rule: PlannedRule, index: Mapping[str, int], plan: "GeneratorPlan"
    ) -> None:
        """Set *step*'s duration and period from *rule*, each as the plan's window and columns read them."""
        if rule.duration is not None:
            given = rule.duration.given
            columns = self.model.exposes[self.expose_id].columns
            given_kind = None if given is None else columns[given].kind
            step.duration = _DurationStep(
                rule.duration,
                index[rule.duration.start],
                window_in_units(rule.duration.kind, plan.time_bounds),
                None if given is None else index[given],
                None if given_kind is None else given_kind.value,
            )
        if rule.period is not None:
            step.period = _PeriodStep(
                rule.period,
                index[rule.period.start],
                window_in_units(rule.period.kind, plan.time_bounds),
            )

    def _link_steps(self, slot: int, index: Mapping[str, int]) -> List[_LinkStep]:
        """The conditional links set once *slot* determined columns are, as compiled steps."""
        steps: List[_LinkStep] = []
        for link in self.links:
            if link.after != slot:
                continue
            checked = check(
                parse(link.when, side=Side.CORE), self.model, self.expose_id, position=PREDICATE
            )
            steps.append(
                _LinkStep(link.relationship, tuple(index[name] for name in link.columns), checked)
            )
        return steps

    def _dependency_step(
        self, rule: PlannedRule, column: str, index: Mapping[str, int], plan: "GeneratorPlan"
    ) -> _Dependency:
        columns = self.model.exposes[self.expose_id].columns
        kinds: List[str] = []
        for name in rule.from_columns:
            kind = columns[name].kind
            assert kind is not None  # _Reader._dependency refuses an untyped column
            kinds.append(kind.value)
        driver = None
        if column in rule.foreign_columns:
            driver = None if plan.relations is None else plan.relations.driver(column)
            from flux_engine.generator.relations import ForeignKey

            if not isinstance(driver, ForeignKey):
                raise Expr2Error(
                    FLX_6210,
                    f"dependency {rule.id!r} determines {column!r}, a foreign key, but the plan "
                    "relates no foreign key to it; relate the plan before generating its rows",
                )
        null_given: Tuple[Decimal, ...] = ()
        if rule.null_rows is not None:
            null_given = tuple(
                _given_a_null_row(plan.column_plan(name).statistics.null_fraction, rule.null_rows)
                for name in rule.to_columns
            )
        return _Dependency(
            rule=rule,
            positions=tuple(index[name] for name in rule.from_columns),
            kinds=tuple(kinds),
            reference=rule_reference(self.contract_id, rule.id),
            driver=driver,
            null_rows=rule.null_rows,
            null_given=null_given,
            slot=rule.to_columns.index(column),
        )

    def _checked(
        self, text: str, rule: PlannedRule, *, value: bool, target: Optional[str] = None
    ) -> Checked:
        if rule.origin == ORIGIN_BUNDLE:
            assert rule.language is not None
            parsed = parse(text, side=Side.FLUX, language=rule.language)
        elif rule.summary is not None:
            parsed = parse(text, side=Side.FLUX)  # a summary is written in the FLUX-side text
        elif rule.origin == ORIGIN_SHARED:
            parsed = parse(text, side=Side.CORE if rule.language is None else Side.FLUX)
        else:
            parsed = parse(text, side=Side.CORE)
        return check(
            parsed,
            self.model,
            self.expose_id,
            position=VALUE if value else PREDICATE,
            target=target,
        )

    def reference(self, rule: PlannedRule) -> str:
        """EXPR-SPEC-2 section 7's ``R`` of *rule*: a contract rule's, or a FLUX-side rule's."""
        if rule.origin == ORIGIN_BUNDLE:
            return bundle_reference(rule.id)
        return rule_reference(self.contract_id, rule.id)

    def _draw(
        self, rule: PlannedRule, column: str, column_plan: "ColumnPlan", plan: "GeneratorPlan"
    ) -> Optional[_Draw]:
        """What *rule* draws per row, or ``None`` for a rule that draws nothing (the one before section 7)."""
        if rule.form != FORM_BOUNDS and rule.target is None:
            return None
        text = self.reference(rule)
        if rule.form != FORM_BOUNDS:
            return _Draw(rule.id, text, target=rule.target)
        from flux_engine.generator.rule_draws import compile_value_draw, grain_of

        grain = grain_of(self.model.exposes[self.expose_id].columns[column])
        assert grain is not None  # _Reader._bounds_rule refused any other column
        value = compile_value_draw(
            rule.id,
            column,
            column_plan,
            grain,
            distribution=(
                None if rule.relative is None else (rule.relative.distribution, rule.relative.form)
            ),
            # a foreign key's interval is cut to the parent's keys, so it always has both ends
            closed=_closed(rule) or rule.foreign,
        )
        parent = None
        if rule.relative is not None:
            parent = self._checked(rule.relative.parent, rule, value=True)
        keys = _parent_keys(rule, column, plan, grain) if rule.foreign else None
        return _Draw(rule.id, text, value.calls, grain, value, parent, rule.target, keys=keys)

    def _item(
        self, rule: PlannedRule, column: str, column_plan: "ColumnPlan", plan: "GeneratorPlan"
    ) -> _Item:
        when = None if rule.when is None else self._checked(rule.when, rule, value=False)
        draw = self._draw(rule, column, column_plan, plan)
        if rule.form == FORM_DERIVE:
            item = _Item(
                when, value=self._checked(rule.text, rule, value=True, target=column), draw=draw
            )
            if rule.sentinel is not None:
                item.has_sentinel = True
                item.path = rule.paths[0]
                item.sentinel = sentinel_value(
                    rule.sentinel, self.model.exposes[self.expose_id].columns[column], column
                )
            return item
        if rule.form == FORM_BOUNDS:
            return _Item(
                when,
                bounds=tuple(
                    (operator, self._checked(text, rule, value=True))
                    for operator, text in rule.bounds
                ),
                draw=draw,
            )
        assert rule.k is not None and rule.x is not None
        return _Item(
            when,
            k=self._checked(rule.k, rule, value=True),
            x=self._checked(rule.x, rule, value=True),
            sign=rule.sign,
            draw=draw,
        )


def _parent_keys(
    rule: PlannedRule, column: str, plan: "GeneratorPlan", grain: Grain
) -> Optional[Tuple[int, int]]:
    """The first and last key of the parent a bounds form of foreign key *column* draws from, in units.

    ``None`` for a copy. The bounds form draws among the keys the parent holds inside its interval
    (EXPR-SPEC-2 section 6), which are every unit between the first and the last when the parent's
    ordered key is laid out densely, so the draw of any other column's value over the cut interval
    is a key. A key laid out sparsely, or that the plan does not lay out in order, is ``FLX-6210``.
    """
    if rule.form != FORM_BOUNDS:
        return None
    from flux_engine.generator.relations import ForeignKey, ordered_keys

    driver = None if plan.relations is None else plan.relations.driver(column)
    if not isinstance(driver, ForeignKey):
        raise Expr2Error(
            FLX_6210,
            f"rule {rule.id!r} generates {column!r}, a foreign key, but the plan relates no foreign "
            "key to it; relate the plan before generating its rows",
        )
    found = ordered_keys(driver)
    if found is None:
        raise Expr2Error(
            FLX_6210,
            f"rule {rule.id!r} generates {column!r}, a foreign key to {driver.parent.expose_id!r}, "
            "whose key is not laid out in ascending order with every value between its first and "
            "its last; this version generates a bounds form over a foreign key to such a key",
        )
    first, last = found
    return math.ceil(grain.units(first)), math.floor(grain.units(last))


def _closed(rule: PlannedRule) -> bool:
    """Whether a bounds form has a lower and an upper comparison, so its interval has both ends."""
    operators = {operator for operator, _ in rule.bounds}
    return bool(operators & {">", ">="}) and bool(operators & {"<", "<="})


def _hold_probability(target: str, null_fraction: Optional[Decimal]) -> Decimal:
    """The probability that a covered row holds its rule: ``1 - s``, for ``bernoulli`` at position 0.

    ``s`` is the target as a share of the covered rows. Where the column's NULLs come first
    (*null_fraction* is its declared share), they count towards the target: the rows with a value
    take ``s = (t - n) / (1 - n)``, and none when ``t`` is not above ``n`` (EXPR-SPEC-2 sections 6
    and 7). The division works at 60 digits, rounding half to even.
    """
    held = holding_probability(target)
    if null_fraction is None or not null_fraction:
        return held
    with localcontext(Context(prec=60, rounding=ROUND_HALF_EVEN)):
        if Decimal(target) / 100 <= null_fraction:
            return Decimal(1)
        return held / (1 - null_fraction)


def _set_holds(step: _Step, null_fraction: Optional[Decimal]) -> None:
    """Give each item of *step* that draws at a target its hold probability.

    *null_fraction* is the column's declared share of NULLs where they come first, else ``None``.
    """
    for item in step.items:
        if item.draw is not None and item.draw.target is not None:
            item.draw.hold = _hold_probability(item.draw.target, null_fraction)


# ---------------------------------------------------------------------------
# Reading the rules of an emit
# ---------------------------------------------------------------------------


def _invariants(entry: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    contract = entry.get("contract")
    raw = contract.get("invariants") if isinstance(contract, Mapping) else None
    if raw is None:
        return []
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise ValueError("contract.invariants is a list")
    found: List[Mapping[str, Any]] = []
    for index, invariant in enumerate(raw):
        if not isinstance(invariant, Mapping):
            raise ValueError(f"contract.invariants[{index}] is an object")
        found.append(invariant)
    return found


def flux_rule_entries(raw: Any, *, where: str) -> List[Any]:
    """The FLUX-side rule entries an emit declares under ``rules``, as declared.

    ``None`` is none declared. Anything but a list is ``FLX-3105``; what each entry holds is
    checked where the entry is read (:meth:`_Reader.flux_rule`).
    """
    if raw is None:
        return []
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise FluxError(FLX_3105, f"{where}: rules is {type(raw).__name__}, not a list")
    return list(raw)


def _settings_for(
    settings: Any, ids: Sequence[str], *, where: str, counter_based: bool
) -> Dict[str, Mapping[str, Any]]:
    """The FLUX settings of the emit's rules, checked against the ids that exist (``FLX-3105``).

    Under kernel 0.1.0 (*counter_based* false) a setting carries ``generates`` alone.
    """
    keys = _SETTING_KEYS if counter_based else _KERNEL_1_SETTING_KEYS
    if settings is None:
        return {}
    if not isinstance(settings, Mapping):
        raise FluxError(
            FLX_3105, f"{where}: invariants is {type(settings).__name__}, not a mapping"
        )
    known = set(ids)
    found: Dict[str, Mapping[str, Any]] = {}
    for raw_id, setting in settings.items():
        rule_id = str(raw_id)
        if rule_id not in known:
            raise FluxError(
                FLX_3105,
                f"{where}: invariants[{rule_id!r}] names no invariant of this expose; "
                f"it declares {sorted(known)}",
            )
        if not isinstance(setting, Mapping):
            raise FluxError(
                FLX_3105,
                f"{where}: invariants[{rule_id!r}] is {type(setting).__name__}, not a mapping",
            )
        unknown = sorted(str(key) for key in setting if key not in keys)
        if unknown:
            raise FluxError(
                FLX_3105,
                f"{where}: invariants[{rule_id!r}] declares {unknown}; a rule's FLUX setting "
                f"carries {sorted(keys)}"
                + (
                    ""
                    if counter_based
                    else " under kernel 0.1.0, and kernel 0.2.0 reads all of "
                    f"{sorted(_SETTING_KEYS)}"
                ),
            )
        generates = setting.get("generates")
        if generates is not None and (not isinstance(generates, str) or not generates):
            raise FluxError(
                FLX_3105, f"{where}: invariants[{rule_id!r}].generates is a column name"
            )
        _read_target(setting.get("target"), f"{where}: invariants[{rule_id!r}].target")
        found[rule_id] = setting
    return found


def _read_target(raw: Any, where: str) -> Optional[Decimal]:
    """The ``target`` of a rule's FLUX setting, a finite decimal percent written as a string (``FLX-3105``)."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise FluxError(
            FLX_3105, f"{where} is a decimal percent written as a string, not {type(raw).__name__}"
        )
    try:
        value = Decimal(raw)
    except InvalidOperation:
        value = Decimal("NaN")
    if not value.is_finite():
        raise FluxError(FLX_3105, f"{where} is {raw!r}, which is not a finite decimal percent")
    return value


def _band_text(band: Optional[Band]) -> str:
    """A band as a rule's message names it: its operator, values and unit; ``none`` without one."""
    if band is None:
        return "none"
    return f"{band.operator} {' and '.join(str(value) for value in band.values)} {band.unit}"


def _plain_decimal(value: Decimal) -> str:
    """*value* as plain decimal text, with no exponent and no trailing zeros after the point."""
    return format(value.normalize(), "f")


def _is_column(node: Node, name: str) -> bool:
    return isinstance(node, Column) and node.relationship is None and nfc(node.name) == name


def _value_texts(rule: PlannedRule) -> List[Optional[str]]:
    """The value texts a rule reads rows with: a ``derive``'s, a bounds form's bounds and parent, a difference's ``k`` and ``x``."""
    if rule.form == FORM_DERIVE:
        return [rule.text]
    if rule.form == FORM_BOUNDS:
        texts: List[Optional[str]] = [text for _, text in rule.bounds]
        if rule.relative is not None:
            texts.append(rule.relative.parent)
        return texts
    return [rule.k, rule.x]


def _difference(tree: Node) -> Optional[Tuple[str, Call, Node]]:
    """``(unit, the difference call, the other side)`` of ``k = DIFF(a, b)``, either way round."""
    if not isinstance(tree, Compare) or tree.op != "=":
        return None
    sides = (tree.left, tree.right)
    calls = [
        i for i, side in enumerate(sides) if isinstance(side, Call) and side.name in _DIFFERENCES
    ]
    if len(calls) != 1:
        return None
    call = sides[calls[0]]
    assert isinstance(call, Call)
    return _DIFFERENCES[call.name], call, sides[1 - calls[0]]


#: A comparison read from the other side: ``value < column`` is ``column > value``.
_MIRROR = {"<": ">", "<=": ">=", ">": "<", ">=": "<="}


def _relative_form(tree: Node, column: str) -> Tuple[Optional[str], Optional[Node]]:
    """The form of a ``distribution``'s ``of`` and its parent value ``p``, or ``(None, None)``.

    ``column - p`` and ``column / p`` (EXPR-SPEC-2 section 6), and ``DAYS_BETWEEN(p, column)``.
    """
    from flux_engine.generator.relative_draw import FORM_DAYS, FORM_DIFFERENCE, FORM_RATIO

    if isinstance(tree, Arith) and tree.op in ("-", "/") and _is_column(tree.left, column):
        return (FORM_DIFFERENCE if tree.op == "-" else FORM_RATIO), tree.right
    if (
        isinstance(tree, Call)
        and tree.name == "DAYS_BETWEEN"
        and len(tree.args) == 2
        and _is_column(tree.args[1], column)
    ):
        return FORM_DAYS, tree.args[0]
    return None, None


def _bounds_leaves(tree: Node) -> Optional[List[Compare]]:
    """The comparisons of a bounds-shaped check, or ``None``: one comparison, or two joined by AND."""
    if isinstance(tree, And):
        left, right = _bounds_leaves(tree.left), _bounds_leaves(tree.right)
        if left is None or right is None or len(left) + len(right) != 2:
            return None
        return left + right
    if isinstance(tree, Compare) and tree.op in _ORDER_OPERATORS:
        return [tree]
    return None


def _check_form(tree: Node) -> str:
    difference = _difference(tree)
    if difference is not None:
        return f"check-difference-{difference[0]}"
    return FORM_BOUNDS if _bounds_leaves(tree) is not None else FORM_OTHER


def _mentions(node: Node, name: str) -> bool:
    if _is_column(node, name):
        return True
    return any(_mentions(part, name) for part in subtrees(node))


def _own_columns(checked: Checked) -> Tuple[Tuple[str, ...], bool]:
    """The columns a text reads on its own row, and whether it reads anything beyond the row."""
    own = sorted({read.column for read in checked.reads if read.reach == "row"})
    beyond = any(read.reach != "row" for read in checked.reads)
    return tuple(own), beyond


def _names_a_collection(node: Node) -> bool:
    """Whether *node* holds an aggregate or a children collection, which no link reaches."""
    if isinstance(node, (Aggregate, Children)):
        return True
    return any(_names_a_collection(part) for part in subtrees(node))


def _windows_of(node: Node) -> List[Window]:
    """Every window *node* holds, in the order the text writes them."""
    found: List[Window] = [node] if isinstance(node, Window) else []
    for part in subtrees(node):
        found.extend(_windows_of(part))
    return found


def _sort_read(read: Any, own: Set[str], paths: Set[Tuple[str, ...]], previous: bool) -> bool:
    """File *read* under the row's own columns or the paths; False when it reads more than that."""
    if read.reach == "row":
        own.add(read.column)
    elif read.reach == "link":
        paths.add(read.path)
    elif read.reach == "siblings":
        through = read.path[1:]  # path[0] is the partition's relationship
        if through:
            paths.add(through)
        else:
            own.add(read.column)
    elif read.reach == "previous" and previous:
        if len(read.path) > 1:
            paths.add(read.path[1:])
    else:
        return False
    return True


def _split_reads(
    checked: Optional[Checked], *, previous: bool = False
) -> Tuple[Tuple[str, ...], Tuple[Tuple[str, ...], ...], bool]:
    """What a text reads: its own row's columns, the paths through links, and whether it reads more.

    A read inside a window is a read of a sibling (EXPR-SPEC-2 section 6): the sibling's own
    column is one of the row's own columns, since the siblings are rows of the same expose, and
    its path through a link is a path of the row's. *More* is a read of the previous version or of
    children, or an aggregate that reads no column at all: none of them generates. On a history's
    emit (*previous*) a read of the previous version generates: its column is the previous row's,
    and a path through a link after ``previous`` is a path of the previous row's.
    """
    if checked is None:
        return (), (), False
    own: Set[str] = set()
    paths: Set[Tuple[str, ...]] = set()
    beyond = False
    for read in checked.reads:
        if not _sort_read(read, own, paths, previous):
            beyond = True
    return (
        tuple(sorted(own)),
        tuple(sorted(paths)),
        beyond or _names_a_collection(checked.parsed.tree),
    )


def _reads_previous(*texts: Optional[Checked]) -> bool:
    """Whether any of *texts* reads the entity's previous version."""
    return any(
        read.reach == "previous"
        for checked in texts
        if checked is not None
        for read in checked.reads
    )


def _names_previous(node: Node) -> bool:
    """Whether *node* holds a path to the entity's previous version."""
    return (isinstance(node, Path) and node.root == "previous") or any(
        _names_previous(part) for part in subtrees(node)
    )


def _is_whole_path(tree: Node) -> bool:
    """Whether *tree* is one column read through a link (``account.region``, ``a.b.region``)."""
    if isinstance(tree, Column):
        return tree.relationship is not None
    return isinstance(tree, Path) and tree.root != "previous"


def _parsed_as(text: str, plain: PlannedRule) -> Parsed:
    """*text* parsed as the texts of *plain* are: a contract's, or a FLUX-side rule's in its language."""
    if plain.origin == ORIGIN_BUNDLE:
        assert plain.language is not None
        return parse(text, side=Side.FLUX, language=plain.language)
    return parse(text, side=Side.CORE)


def _generating_reads(
    checked: Optional[Checked],
) -> Tuple[Tuple[str, ...], Tuple[Tuple[str, ...], ...], bool]:
    """:func:`_split_reads` for a text of a check that generates, which holds no window either.

    A window's reads are rows of the same expose, so :func:`_split_reads` files them as the row's
    own. A check that generates draws one row at a time and reads no sibling, so a window counts
    as reading more. Only a FLUX-side text can hold one.
    """
    own, paths, beyond = _split_reads(checked)
    return own, paths, beyond or (checked is not None and bool(_windows_of(checked.parsed.tree)))


def _flux_entry_shape(entry: Mapping[str, Any], where: str) -> None:
    """Refuse a FLUX-side entry whose keys or value types are not the shape of §1 (``FLX-3105``)."""
    bad = [key for key in entry if not isinstance(key, str)]
    unknown = sorted(str(key) for key in entry if key not in _FLUX_RULE_KEYS)
    if bad or unknown:
        raise FluxError(
            FLX_3105,
            f"{where} declares {unknown or [str(key) for key in bad]}; a FLUX-side rule carries "
            f"{sorted(_FLUX_RULE_KEYS)}",
        )
    if ("check" in entry) == ("derive" in entry):
        raise FluxError(FLX_3105, f"{where} has exactly one of 'check', and 'derive' with 'expr'")
    if "derive" in entry and "expr" not in entry:
        raise FluxError(FLX_3105, f"{where} has a 'derive' and no 'expr'")
    if "check" in entry and "expr" in entry:
        raise FluxError(FLX_3105, f"{where} has an 'expr' and no 'derive'")
    for key in ("check", "derive", "expr", "when", "generates"):
        if key in entry and (not isinstance(entry[key], str) or not entry[key]):
            raise FluxError(FLX_3105, f"{where}: {key!r} is a non-empty text")
    _read_target(entry.get("target"), f"{where}: 'target'")


def _flux_band(entry: Mapping[str, Any], where: str) -> Optional[Band]:
    try:
        return Band.read(entry, where)
    except ValueError as error:
        raise FluxError(FLX_3105, str(error)) from None


class _Reader:
    """Reads one emit's rules into :class:`PlannedRule` objects, refusing what cannot generate."""

    def __init__(
        self,
        model: Model,
        expose_id: str,
        settings: Mapping[str, Mapping[str, Any]],
        keys: Optional[ExposeKeys] = None,
        related: FrozenSet[str] = frozenset(),
        counter_based: bool = False,
        counted: FrozenSet[Tuple[str, str]] = frozenset(),
        history: bool = False,
    ) -> None:
        self.model = model
        self.expose_id = expose_id
        self.settings = settings
        self.keys = keys
        self.related = related
        self.counter_based = counter_based
        self.counted = counted
        self.history = history
        self.columns = model.exposes[expose_id].columns

    def _links_generate(self, paths: Sequence[Tuple[str, ...]]) -> bool:
        """Whether a rule that reads *paths* generates: only kernel 0.2.0 reads through a link."""
        return not paths or self.counter_based

    def _first_columns(self, paths: Sequence[Tuple[str, ...]]) -> Tuple[str, ...]:
        """The ``fromColumns`` of each path's first relationship, which the rule reads as well."""
        links = self.model.exposes[self.expose_id].links
        return tuple(sorted({name for path in paths for name in links[path[0]].from_columns}))

    def _predicate(self, text: Any, where: str) -> Checked:
        if not isinstance(text, str):
            raise ValueError(f"{where} is a FLUID SQL/1 text")
        return check(parse(text, side=Side.CORE), self.model, self.expose_id, position=PREDICATE)

    def rule(self, invariant: Mapping[str, Any]) -> PlannedRule:
        rule_id = invariant["id"]
        where = f"rule {rule_id!r}"
        forms = [key for key in ("check", "derive", "dependency") if key in invariant]
        if len(forms) != 1:
            raise ValueError(f"{where} has exactly one of check, derive and dependency")
        setting = self.settings.get(rule_id, {})
        generates = setting.get("generates")
        distribution = setting.get("distribution")
        target = setting.get("target")
        band = Band.read(invariant, where)
        if "dependency" in invariant:
            if generates is not None:
                raise Expr2Error(
                    FLX_6202, f"{where} is a dependency, and a FLUX setting generates {generates!r}"
                )
            if distribution is not None:
                raise Expr2Error(
                    FLX_6202, f"{where} is a dependency, and a FLUX setting declares a distribution"
                )
            if target is not None:
                raise Expr2Error(
                    FLX_6204,
                    f"emit {self.expose_id!r}, {where} is a dependency, which this version "
                    "generates with no violating row, so a FLUX setting gives it no target",
                )
            return self._dependency(invariant, where, band)
        when = None
        if invariant.get("when") is not None:
            when = self._predicate(invariant["when"], f"{where} when")
        if "derive" in invariant:
            return self._derive(invariant, where, generates, when, band, distribution, target)
        return self._check(invariant, where, generates, when, band, distribution, target)

    def _target(self, rule_id: str, band: Optional[Band], raw: Any) -> Optional[str]:
        """The share of covered rows, in percent, that a rule that generates violates (EXPR-SPEC-2 section 7).

        The rule's ``target`` setting, which must lie strictly inside its ``percent`` band of
        positive width, or the middle of that band when the setting has none. A rule with no such
        band generates no violation and has no target: a setting that gives one is ``FLX-6204``.
        """
        declared = _read_target(raw, f"rule {rule_id!r}: the FLUX setting target")
        where = f"emit {self.expose_id!r}, rule {rule_id!r}"
        if band is None or not band.needs_a_target():
            if declared is None:
                return None
            raise Expr2Error(
                FLX_6204,
                f"{where}: the target {raw} has no band to lie in: the rule's band is "
                f"{_band_text(band)}, and a target needs a `percent` band of positive width",
            )
        low, high = band.violation_range()
        if not low < high:
            raise Expr2Error(
                FLX_6204,
                f"{where}: the rule's band ({_band_text(band)}) allows no share of rows between 0 "
                "and 100 percent to violate it, so no target lies inside it",
            )
        if declared is None:
            with localcontext(Context(prec=60)):
                return _plain_decimal((low + high) / 2)
        if not low < declared < high:
            raise Expr2Error(
                FLX_6204,
                f"{where}: the target {raw} is not strictly inside the rule's band "
                f"({_band_text(band)}), which allows between {_plain_decimal(low)} and "
                f"{_plain_decimal(high)} percent of rows to violate it",
            )
        return _plain_decimal(declared)

    def shared_rule(self, copy: "_Copy") -> PlannedRule:
        """The copy rule of one ``sharedColumns`` entry or ``sharedAttribute`` member.

        It is ``derive: <column>`` with the expression ``<path>.<column read>``, with no ``when``,
        so it covers every row; a row whose path reaches no row takes NULL (EXPR-SPEC-2 sections 6
        and 9). One hop is a core text, exactly the contract's own ``derive``; a chain of links is
        read as a FLUX-side text (``flux-expr/2``).
        """
        language = copy.language
        checked = check(
            parse(copy.text, side=Side.CORE if language is None else Side.FLUX),
            self.model,
            self.expose_id,
            position=VALUE,
            target=copy.column,
        )
        own, paths, _ = _split_reads(checked)
        return PlannedRule(
            id=copy.rule_id,
            form=FORM_DERIVE,
            text=checked.canonical,
            column=copy.column,
            reads=tuple(sorted(set(own) | set(self._first_columns(paths)))),
            origin=ORIGIN_SHARED,
            language=language,
            paths=paths,
            whole_path=True,
            source=copy.source,
            blame=copy.blame,
        )

    def _column_list(self, raw: Any, where: str, side: str) -> Tuple[str, ...]:
        if (
            not isinstance(raw, Sequence)
            or isinstance(raw, (str, bytes))
            or not raw
            or not all(isinstance(name, str) and name for name in raw)
        ):
            raise ValueError(f"{where}: dependency.{side} is a non-empty list of column names")
        names = tuple(nfc(name) for name in raw)
        if len(set(names)) != len(names):
            raise ValueError(f"{where}: dependency.{side} names a column twice")
        for name in names:
            if name not in self.columns:
                raise Expr2Error(
                    FLX_6113,
                    f"{where}: dependency.{side} names {name!r}, which is not a column of "
                    f"{self.expose_id}",
                )
        return names

    def _dependency(
        self, invariant: Mapping[str, Any], where: str, band: Optional[Band]
    ) -> PlannedRule:
        """One contract ``dependency`` (EXPR-SPEC-2 section 8), or the refusal it earns."""
        if "when" in invariant:
            raise ValueError(f"{where} is a dependency, which has no 'when'")
        raw = invariant["dependency"]
        if not isinstance(raw, Mapping) or sorted(
            str(key) for key in raw if key not in _DEPENDENCY_KEYS
        ):
            raise ValueError(f"{where}: dependency is {{from, to, bothWays}}")
        sources = self._column_list(raw.get("from"), where, "from")
        targets = self._column_list(raw.get("to"), where, "to")
        shared = [name for name in sources if name in targets]
        if shared:
            raise Expr2Error(
                FLX_6208,
                f"{where}: dependency names {', '.join(map(repr, shared))} on both sides; a "
                "column cannot be read to determine itself, so `from` and `to` share none",
            )
        both_ways = raw.get("bothWays", False)
        if not isinstance(both_ways, bool):
            raise ValueError(f"{where}: dependency.bothWays is true or false")
        for name in sources:
            if self.columns[name].kind is None:
                raise Expr2Error(
                    FLX_6111,
                    f"{where}: dependency.from names {name!r}, whose declared type "
                    f"{self.columns[name].declared!r} has no FLUID SQL/1 type, so it has no key",
                )
        if both_ways:
            raise Expr2Error(
                FLX_6210,
                f"{where} is a dependency with bothWays; this version generates a dependency one way",
            )
        # Whether the NULLs are drawn per key or per row, and on how many rows, plan_rules
        # decides once it has the declared row count and null fractions.
        foreign = tuple(name for name in targets if self._refuse_target(where, name))
        return PlannedRule(
            id=invariant["id"],
            form=FORM_DEPENDENCY,
            text=f"{', '.join(sources)} -> {', '.join(targets)}",
            band=band,
            reads=tuple(sorted(sources)),
            from_columns=sources,
            to_columns=targets,
            foreign_columns=foreign,
        )

    def _refuse_target(self, where: str, column: str) -> bool:
        """Whether *column* is a foreign key a dependency may set; ``FLX-6210`` if it is a key it may not.

        A ``to`` column that is a single-column foreign key draws the foreign key's own
        statistics on the dependency's stream (EXPR-SPEC-2 section 8). A key column, a column
        of a composite foreign key and a one-to-one foreign key are refused.
        """
        keys = self.keys
        if keys is None:
            if column in self.related:
                raise Expr2Error(
                    FLX_6210,
                    f"{where}: 'to' column {column!r} is a key or foreign key; this version "
                    "does not generate one",
                )
            return False
        owners = [r for r in keys.relationships if column in r.from_columns]
        for relationship in owners:
            if len(relationship.from_columns) > 1:
                raise Expr2Error(
                    FLX_6210,
                    f"{where}: 'to' column {column!r} is part of the composite foreign key "
                    f"{relationship.name!r}; this version generates a single-column foreign key",
                )
            if relationship.cardinality == "one_to_one":
                raise Expr2Error(
                    FLX_6210,
                    f"{where}: 'to' column {column!r} is a one_to_one foreign key "
                    f"({relationship.name!r}), which references each parent row once; this "
                    "version does not generate one",
                )
        key_columns = {name for key in (*keys.keys, *keys.instant_keys) for name in key}
        key_columns |= {e.column for e in keys.entities if e.kind in ("primary", "unique")}
        if column in key_columns:
            raise Expr2Error(
                FLX_6210,
                f"{where}: 'to' column {column!r} is a key column of {self.expose_id}; this "
                "version does not generate one",
            )
        return bool(owners)

    def flux_rule(self, entry: Mapping[str, Any]) -> PlannedRule:
        """One FLUX-side rule of the emit (EXPR-SPEC-2 §1), or the refusal it earns.

        A ``derive`` generates, and so does a ``check`` whose ``generates`` names a column, by the
        rules of a contract's check (:meth:`_check_rule`); any other ``check`` generates nothing.
        A malformed entry is ``FLX-3105``: the ``rules`` block has no schema of its own.
        """
        check_language(entry, where=f"FLUX-side rule {entry.get('id')!r}")
        where = f"FLUX-side rule {entry.get('id')!r}"
        _flux_entry_shape(entry, where)
        band = _flux_band(entry, where)
        if "derive" in entry:
            entry = {**entry, "derive": nfc(entry["derive"])}
        flux_rule = check_flux_side_rule(entry, self.model, self.expose_id)
        language = entry["language"]
        when = flux_rule.when
        when_text = None if when is None else when.canonical
        if flux_rule.derive is None:
            plain = PlannedRule(
                id=flux_rule.id,
                form=_check_form(flux_rule.value.parsed.tree),
                text=flux_rule.value.canonical,
                when=when_text,
                band=band,
                origin=ORIGIN_BUNDLE,
                language=language,
            )
            return self._check_rule(
                flux_rule.value,
                plain,
                where,
                entry.get("generates"),
                when,
                entry.get("distribution"),
                entry.get("target"),
            )
        if "generates" in entry:
            raise Expr2Error(FLX_6202, f"{where} is a derive, and it declares 'generates'")
        if "distribution" in entry:
            raise Expr2Error(FLX_6202, f"{where} is a derive, and it declares a 'distribution'")
        share = self._target(flux_rule.id, band, entry.get("target"))
        column = flux_rule.derive
        own, paths, partitions = self._own_row_reads(flux_rule.value, when, column, where)
        # A path after ``previous`` leaves the previous row's columns, not this row's.
        own_paths = tuple(
            sorted(set(_split_reads(flux_rule.value)[1]) | set(_split_reads(when)[1]))
        )
        return PlannedRule(
            id=flux_rule.id,
            form=FORM_DERIVE,
            text=flux_rule.value.canonical,
            column=column,
            when=when_text,
            band=band,
            reads=tuple(sorted(set(own) | set(self._first_columns(own_paths)) | set(partitions))),
            origin=ORIGIN_BUNDLE,
            language=language,
            paths=paths,
            whole_path=_is_whole_path(flux_rule.value.parsed.tree),
            windowed=bool(partitions),
            previous=_reads_previous(flux_rule.value, when),
            target=share,
        )

    def _own_row_reads(
        self, value: Checked, when: Optional[Checked], column: str, where: str
    ) -> Tuple[Tuple[str, ...], Tuple[Tuple[str, ...], ...], Tuple[str, ...]]:
        """The row's own columns a FLUX-side derive reads, its paths through links, and its partitions.

        A read of the previous version or of children is refused, and so is a path or a window
        under kernel 0.1.0. The third item is the columns the windows' partitions join on, which
        the rule reads as well; it is empty for a rule with no window.
        """
        own, paths, beyond = _split_reads(value, previous=self.history)
        when_own, when_paths, when_beyond = _split_reads(when, previous=self.history)
        if beyond or when_beyond:
            raise Expr2Error(
                FLX_6210,
                f"{where} derives {column!r} from another row (previous, a path, children or "
                "siblings); this version generates a FLUX-side derive that reads the row's own "
                "columns. A summary over children generates as a contract `derive` with "
                "`aggregate` over a relationship laid out with a counts entry, not as a "
                "FLUX-side text",
            )
        windows = _windows_of(value.parsed.tree)
        if when is not None:
            windows += _windows_of(when.parsed.tree)
        found = tuple(sorted(set(paths) | set(when_paths)))
        if windows and _reads_previous(value, when):
            raise Expr2Error(
                FLX_6210,
                f"{where} derives {column!r} from the previous version and over its siblings; "
                "this version generates a read of the previous version on its own",
            )
        if (windows or found) and not self.counter_based:
            raise Expr2Error(
                FLX_6210,
                f"{where} derives {column!r} from another row (previous, a path, children or "
                "siblings); this version generates a FLUX-side derive that reads the row's own "
                "columns. Kernel 0.2.0 generates one that reads through a link"
                + (" or over its siblings" if windows else ""),
            )
        links = self.model.exposes[self.expose_id].links
        partitions: Set[str] = set()
        for window in windows:
            partitions.update(links[window.partition].from_columns)
        return tuple(sorted(set(own) | set(when_own))), found, tuple(sorted(partitions))

    def _derive(
        self,
        invariant: Mapping[str, Any],
        where: str,
        generates: Optional[str],
        when: Optional[Checked],
        band: Optional[Band],
        distribution: Any = None,
        target: Any = None,
    ) -> PlannedRule:
        if generates is not None:
            raise Expr2Error(
                FLX_6202, f"{where} is a derive, and a FLUX setting generates {generates!r}"
            )
        if distribution is not None:
            raise Expr2Error(
                FLX_6202,
                f"{where} is a derive, and a FLUX setting declares a distribution, which draws a "
                "bounds form",
            )
        has_expr, has_aggregate = "expr" in invariant, "aggregate" in invariant
        if has_expr == has_aggregate:
            raise ValueError(f"{where} has exactly one of expr and aggregate with derive")
        column = nfc(str(invariant["derive"]))
        if has_aggregate:
            if target is not None:
                raise Expr2Error(
                    FLX_6210,
                    f"{where} derives {column!r} from an aggregate and a FLUX setting gives it a "
                    "target; this version generates no violation of a summary",
                )
            return self._summary(invariant, where, column, when, band)
        share = self._target(invariant["id"], band, target)
        expr = invariant["expr"]
        if not isinstance(expr, str):
            raise ValueError(f"{where} expr is a FLUID SQL/1 text")
        checked = check(
            parse(expr, side=Side.CORE),
            self.model,
            self.expose_id,
            position=VALUE,
            target=column,
        )
        own, paths, beyond = _split_reads(checked)
        when_own, when_paths, when_beyond = _split_reads(when)
        if beyond or when_beyond:
            raise Expr2Error(
                FLX_6210,
                f"{where} derives {column!r} from another row (a link, previous, children or "
                "siblings); this version generates a derive that reads the row's own columns",
            )
        found = tuple(sorted(set(paths) | set(when_paths)))
        if not self._links_generate(found):
            raise Expr2Error(
                FLX_6210,
                f"{where} derives {column!r} from another row (a link, previous, children or "
                "siblings); this version generates a derive that reads the row's own columns. "
                "Kernel 0.2.0 generates one that reads through a link",
            )
        foreign = column in self.related
        copied_from = self._foreign_copy(where, column, checked, share) if foreign else None
        return PlannedRule(
            id=invariant["id"],
            form=FORM_DERIVE,
            text=checked.canonical,
            column=column,
            when=None if when is None else when.canonical,
            band=band,
            reads=tuple(sorted(set(own) | set(when_own) | set(self._first_columns(found)))),
            paths=found,
            whole_path=_is_whole_path(checked.parsed.tree),
            target=share,
            foreign=foreign,
            copied_from=copied_from,
        )

    def _summary(
        self,
        invariant: Mapping[str, Any],
        where: str,
        column: str,
        when: Optional[Checked],
        band: Optional[Band],
    ) -> PlannedRule:
        """A contract ``derive`` with ``aggregate``: the summary of the children of a counted layout.

        It generates on kernel 0.2.0 when the relationship ``via`` of ``from`` has a ``counts``
        entry (ADR 0016 section 5); otherwise it is ``FLX-6210``. The summary is checked as the
        FLUX-side text EXPR-SPEC-2 section 5 maps it to, on the parent: the column and the filter
        resolve in the child (``FLX-6113``), a sum takes a number of bounded scale and the value
        fits the column (``FLX-6110``). A filter reads the child's own columns; one that reads
        another row is ``FLX-6210``.
        """
        aggregate = invariant["aggregate"]
        source, via = str(aggregate.get("from")), str(aggregate.get("via"))
        if not self.counter_based:
            raise Expr2Error(
                FLX_6210,
                f"{where} derives {column!r} from an aggregate over {source}.{via}; kernel 0.2.0 "
                "generates a summary over a relationship laid out with a counts entry, and this "
                "run is kernel 0.1.0",
            )
        if (source, via) not in self.counted:
            raise Expr2Error(
                FLX_6210,
                f"{where} derives {column!r} from an aggregate over {source}.{via}, which is not "
                "on the counted layout; this version generates a summary only over a relationship "
                f"the Simulation lays out with a counts entry: lay {source}.{via} out with one",
            )
        checked = check(
            aggregate_tree(aggregate),
            self.model,
            self.expose_id,
            position=VALUE,
            target=column,
        )
        if any(read.reach == "children" and len(read.path) > 2 for read in checked.reads):
            raise Expr2Error(
                FLX_6210,
                f"{where} filters the children of {source}.{via} on another row (a link); this "
                "version generates a filter over the child's own columns",
            )
        when_own, when_paths, when_beyond = _split_reads(when)
        if when_paths or when_beyond:
            raise Expr2Error(
                FLX_6210,
                f"{where} derives {column!r} from an aggregate when a condition that reads another "
                "row holds; this version generates a condition over the row's own columns",
            )
        return PlannedRule(
            id=invariant["id"],
            form=FORM_DERIVE,
            text=checked.canonical,
            column=column,
            when=None if when is None else when.canonical,
            band=band,
            reads=when_own,
            summary=(source, via),
        )

    def _check(
        self,
        invariant: Mapping[str, Any],
        where: str,
        generates: Optional[str],
        when: Optional[Checked],
        band: Optional[Band],
        distribution: Any = None,
        target: Any = None,
    ) -> PlannedRule:
        checked = self._predicate(invariant["check"], f"{where} check")
        form = _check_form(checked.parsed.tree)
        plain = PlannedRule(
            id=invariant["id"],
            form=form,
            text=checked.canonical,
            when=None if when is None else when.canonical,
            band=band,
        )
        return self._check_rule(checked, plain, where, generates, when, distribution, target)

    def _check_rule(
        self,
        checked: Checked,
        plain: PlannedRule,
        where: str,
        generates: Optional[str],
        when: Optional[Checked],
        distribution: Any,
        target: Any,
    ) -> PlannedRule:
        """The check *plain*, with the column *generates* names planned, or the refusal it earns.

        A contract's check and a FLUX-side one generate by the same rules (EXPR-SPEC-2 section 6),
        each part of the text read on the side *plain* comes from (:meth:`_part`).
        """
        form = plain.form
        own = plain.origin == ORIGIN_BUNDLE  # a FLUX-side rule's settings are in its own entry
        if generates is None:
            if distribution is not None or target is not None:
                raise Expr2Error(
                    FLX_6202,
                    f"{where} is a check "
                    + ("with no 'generates'" if own else "no FLUX setting names a column for")
                    + ", so it generates nothing, and "
                    + ("its entry" if own else "a FLUX setting")
                    + " declares a distribution or a target for it",
                )
            return plain
        column = nfc(generates)
        if column not in self.columns:
            raise Expr2Error(
                FLX_6113,
                f"{where}: {'its entry' if own else 'the FLUX setting'} generates {column!r}, "
                f"which is not a column of {self.expose_id}",
            )
        if form == FORM_OTHER:
            raise Expr2Error(
                FLX_6202,
                f"{where} is neither a bounds nor a difference form, so no column is generated "
                f"from it ({column!r})",
            )
        if form == FORM_BOUNDS:
            return self._bounds_rule(checked, plain, where, column, when, distribution, target)
        if distribution is not None:
            raise Expr2Error(
                FLX_6202,
                f"{where} is a difference form, and {'its entry' if own else 'a FLUX setting'} "
                "declares a distribution, which draws a bounds form",
            )
        rule = self._difference_rule(checked, plain, where, column, when)
        return replace(rule, target=self._target(plain.id, plain.band, target))

    def _part(self, node: Node, plain: PlannedRule) -> Checked:
        """*node*, a part of the text of *plain*, checked as a value on the side the rule is read on."""
        text = unparse(
            node, flux_side=plain.origin == ORIGIN_BUNDLE, columns=frozenset(self.columns)
        )
        return check(_parsed_as(text, plain), self.model, self.expose_id, position=VALUE)

    def _bounds_fit(self, leaves: Sequence[Compare], column: str, when: Optional[Checked]) -> bool:
        for leaf in leaves:
            left_is, right_is = _is_column(leaf.left, column), _is_column(leaf.right, column)
            if left_is == right_is:
                return False
            other = leaf.right if left_is else leaf.left
            if _mentions(other, column):
                return False
        return when is None or column not in _own_columns(when)[0]

    def _bounds_rule(
        self,
        checked: Checked,
        plain: PlannedRule,
        where: str,
        column: str,
        when: Optional[Checked],
        distribution: Any,
        target: Any,
    ) -> PlannedRule:
        """A bounds form whose FLUX setting names *column* (EXPR-SPEC-2 section 6): kernel 0.2.0 generates it.

        Each comparison is kept as the operator that reads ``column <op> value`` and the canonical
        text of its other side. The column is a number (an integer, or a decimal at its declared
        scale), a date or a timestamp (``FLX-6202``); the bounds and the ``when`` read the row and
        the rows its links reach (``FLX-6210`` for anything else, and for kernel 0.1.0).
        """
        leaves = _bounds_leaves(checked.parsed.tree)
        assert leaves is not None
        if not self._bounds_fit(leaves, column, when):
            raise Expr2Error(
                FLX_6202,
                f"{where} does not compare {column!r} alone with expressions that do not read it",
            )
        if not self.counter_based:
            # Before anything else is read, as before kernel 0.2.0 generated the form.
            raise Expr2Error(
                FLX_6210,
                f"{where} generates {column!r} from a bounds form, which kernel 0.1.0 does not "
                "generate. Kernel 0.2.0 generates it",
            )
        foreign = column in self.related
        if foreign:
            self._foreign_bounds(where, column, self._target(plain.id, plain.band, target))
        column_type = self.columns[column]
        from flux_engine.generator.rule_draws import grain_of

        if grain_of(column_type) is None:
            raise Expr2Error(
                FLX_6202,
                f"{where}: {column!r} is {column_type.declared!r}, and a bounds form generates "
                "a number (an integer, or a decimal at its declared scale), a date or a timestamp",
            )
        relative = self._relative(where, column, column_type, distribution, plain)
        own: Set[str] = set()
        paths: Set[Tuple[str, ...]] = set()
        bounds: List[Tuple[str, str]] = []
        for leaf in leaves:
            column_first = _is_column(leaf.left, column)
            other = leaf.right if column_first else leaf.left
            value = self._part(other, plain)
            read_own, read_paths, beyond = _generating_reads(value)
            if beyond:
                raise self._from_another_row(where, column)
            own.update(read_own)
            paths.update(read_paths)
            bounds.append((leaf.op if column_first else _MIRROR[leaf.op], value.canonical))
        when_own, when_paths, when_beyond = _generating_reads(when)
        if when_beyond:
            raise self._from_another_row(where, column)
        if relative is not None:
            own.update(relative[1])
            paths.update(relative[2])
        link_paths = tuple(sorted(paths | set(when_paths)))
        if not self._links_generate(link_paths):
            raise Expr2Error(
                FLX_6210,
                f"{where} generates {column!r} from another row; this version generates a bounds "
                "form that reads the row's own columns. Kernel 0.2.0 generates one that reads "
                "through a link",
            )
        return replace(
            plain,
            column=column,
            reads=tuple(sorted(set(own) | set(when_own) | set(self._first_columns(link_paths)))),
            paths=link_paths,
            bounds=tuple(bounds),
            relative=None if relative is None else relative[0],
            target=self._target(plain.id, plain.band, target),
            foreign=foreign,
        )

    def _foreign_target(self, where: str, column: str) -> Relationship:
        """The relationship whose one-column foreign key *column* is, for a rule that determines it.

        A rule sets a one-column foreign key of a many-to-one, left-joined relationship of an
        emit with no history (EXPR-SPEC-2 section 6, "A foreign key a rule determines"). A key, a
        column of a composite foreign key, the foreign key of a one-to-one relationship, an inner
        join (a rule never writes NULL into one) and a history's emit are ``FLX-6210``.
        """
        keys = self.keys
        owners = [] if keys is None else [r for r in keys.relationships if column in r.from_columns]
        reason: Optional[str] = None
        if keys is None or not owners:
            reason = (
                "is a key of the expose (a primary or unique entity, or a relationship's toColumns)"
            )
        elif len(owners) > 1:
            reason = (
                "is a column of more than one relationship ("
                + ", ".join(repr(r.name) for r in owners)
                + "), so the row its key names is not one pick's"
            )
        else:
            relationship = owners[0]
            key_columns = {name for key in (*keys.keys, *keys.instant_keys) for name in key}
            key_columns |= {e.column for e in keys.entities if e.kind in ("primary", "unique")}
            if len(relationship.from_columns) > 1:
                reason = f"is part of the composite foreign key {relationship.name!r}"
            elif relationship.cardinality == "one_to_one":
                reason = f"is the foreign key of the one_to_one relationship {relationship.name!r}"
            elif column in key_columns or keys.versioned or self.history:
                reason = f"is a key, or a column of a history or a versioned expose ({column!r})"
            elif relationship.join_type == "inner":
                reason = (
                    f"is the foreign key of the inner relationship {relationship.name!r}, which a "
                    "rule would have to write NULL into"
                )
        if reason is not None:
            raise Expr2Error(
                FLX_6210,
                f"{where} determines {column!r}, which {reason}; this version generates a rule "
                "that determines a one-column foreign key of a many_to_one left relationship",
            )
        return owners[0]

    def _foreign_copy(
        self, where: str, column: str, checked: Checked, share: Optional[str]
    ) -> Tuple[str, str]:
        """Accept a ``derive`` of *column*, a foreign key, only as a copy of a foreign key to the same keys.

        The value is a whole path ``<relationship>.<column>`` of one hop whose column is itself a
        one-column foreign key of the reached expose to the keys *column* points at, so the value is a
        key the parent holds by construction (EXPR-SPEC-2 section 6). Anything else, and a share
        of violating rows, is ``FLX-6210``.
        """
        relationship = self._foreign_target(where, column)
        reads = [read for read in checked.reads if read.reach == "link"]
        links = self.model.exposes[self.expose_id].links
        source = reads[0] if len(reads) == 1 else None
        hop = None if source is None or len(source.path) != 1 else links.get(source.path[0])
        reached = None if hop is None else self.model.exposes[hop.target].links.values()
        copied = None
        if source is not None and reached is not None and _is_whole_path(checked.parsed.tree):
            copied = next((link for link in reached if link.from_columns == (source.column,)), None)
        if (
            copied is None
            or copied.target != relationship.target
            or copied.to_columns != relationship.to_columns
        ):
            raise Expr2Error(
                FLX_6210,
                f"{where} determines {column!r}, a foreign key to {relationship.target!r}, from a "
                "value that is not a foreign key to the same keys read through one relationship "
                "(a copy, `<relationship>.<column>`); this version generates no other value",
            )
        if source is not None and source.path[0] == relationship.name:
            raise Expr2Error(
                FLX_6208,
                f"{where} determines {column!r} from the link {relationship.name!r} that column "
                "is the foreign key of",
            )
        self._refuse_foreign_share(where, column, share)
        assert source is not None
        return source.path[0], source.column

    def _foreign_bounds(self, where: str, column: str, share: Optional[str]) -> None:
        """Accept a bounds form of *column*, a foreign key, only over an ordered key.

        The parent's key is a one-column number, date or timestamp (KERNEL-SPEC section 8.2 lays
        it out in ascending order), so the keys the parent holds inside the interval are the
        values the form can write. Any other key, and a share of violating rows, is ``FLX-6210``.
        """
        relationship = self._foreign_target(where, column)
        from flux_engine.generator.rule_draws import grain_of

        key = self.model.exposes[relationship.target].columns[relationship.to_columns[0]]
        if grain_of(key) is None:
            raise Expr2Error(
                FLX_6210,
                f"{where} generates {column!r}, a foreign key to {relationship.target!r}, whose key "
                f"{relationship.to_columns[0]!r} is {key.declared!r}; this version generates a "
                "bounds form over a foreign key to an ordered key (a number, a date or a timestamp)",
            )
        self._refuse_foreign_share(where, column, share)

    def _refuse_foreign_share(self, where: str, column: str, share: Optional[str]) -> None:
        if share is not None:
            raise Expr2Error(
                FLX_6210,
                f"{where} determines {column!r}, a foreign key, and its band asks for a share of "
                "violating rows; this version generates a rule over a foreign key that every "
                "covered row holds",
            )

    def _from_another_row(self, where: str, column: str) -> Expr2Error:
        return Expr2Error(
            FLX_6210,
            f"{where} generates {column!r} from another row (previous, children or siblings); "
            "this version generates a bounds form that reads the row's own columns and the rows "
            "its links reach",
        )

    def _relative(
        self,
        where: str,
        column: str,
        column_type: ColumnType,
        setting: Any,
        plain: PlannedRule,
    ) -> Optional[Tuple[RelativeSetting, Tuple[str, ...], Tuple[Tuple[str, ...], ...]]]:
        """A bounds form's ``distribution`` setting, read against its contract (EXPR-SPEC-2 section 6).

        ``of`` is ``c - p`` or ``c / p`` over a number column, or ``DAYS_BETWEEN(p, c)`` over a date
        column, where ``p`` reads the row or a path and not ``c`` (``FLX-6202`` otherwise). Returns
        the setting, and the columns and paths ``p`` reads.
        """
        if setting is None:
            return None
        from flux_engine.generator.relative_draw import FORM_DAYS, read_distribution

        distribution = read_distribution(setting, where=where)
        text = setting["of"]
        if not isinstance(text, str) or not text:
            raise Expr2Error(FLX_6202, f"{where}: the distribution's `of` is a text")
        parsed = _parsed_as(text, plain)
        form, parent = _relative_form(parsed.tree, column)
        if form is None or parent is None:
            raise Expr2Error(
                FLX_6202,
                f"{where}: the distribution's `of` is {text!r}, and it is none of `{column} - p`, "
                f"`{column} / p` and `DAYS_BETWEEN(p, {column})`",
            )
        wants = Kind.DATE if form == FORM_DAYS else Kind.NUMBER
        if column_type.kind is not wants:
            raise Expr2Error(
                FLX_6202,
                f"{where}: the distribution's `of` is a {'date' if form == FORM_DAYS else 'number'} "
                f"form, and {column!r} is {column_type.declared!r}",
            )
        if _mentions(parent, column):
            raise Expr2Error(
                FLX_6202,
                f"{where}: the distribution's `of` reads {column!r} in the parent value `p`",
            )
        of = check(parsed, self.model, self.expose_id, position=VALUE)
        value = self._part(parent, plain)
        own, paths, beyond = _generating_reads(value)
        if beyond:
            raise Expr2Error(
                FLX_6202,
                f"{where}: the distribution's parent value `p` reads beyond the row and the rows "
                "its links reach (previous, children or siblings)",
            )
        return RelativeSetting(of.canonical, form, value.canonical, distribution), own, paths

    def _difference_rule(
        self, checked: Checked, plain: PlannedRule, where: str, column: str, when: Optional[Checked]
    ) -> PlannedRule:
        found = _difference(checked.parsed.tree)
        assert found is not None
        unit, call, k_node = found
        first, second = call.args
        first_is, second_is = _is_column(first, column), _is_column(second, column)
        if first_is == second_is:
            raise Expr2Error(
                FLX_6202,
                f"{where}: {column!r} is not exactly one argument of its date difference",
            )
        x_node = second if first_is else first
        k = self._part(k_node, plain)
        x = self._part(x_node, plain)
        k_own, k_paths, k_beyond = _generating_reads(k)
        x_own, x_paths, x_beyond = _generating_reads(x)
        when_own, when_paths, when_beyond = _generating_reads(when)
        for name, reads in (("value side", k_own + x_own), ("when", when_own)):
            if column in reads:
                raise Expr2Error(
                    FLX_6202, f"{where}: the {name} reads {column!r}, the column it generates"
                )
        if unit != "days":
            raise Expr2Error(
                FLX_6210,
                f"{where} generates {column!r} from a {unit[:-1]} difference; this version "
                "generates a difference over days",
            )
        if k_beyond or x_beyond or when_beyond:
            raise Expr2Error(
                FLX_6210,
                f"{where} generates {column!r} from another row; this version generates a "
                "difference that reads the row's own columns",
            )
        link_paths = tuple(sorted(set(k_paths) | set(x_paths) | set(when_paths)))
        if not self._links_generate(link_paths):
            raise Expr2Error(
                FLX_6210,
                f"{where} generates {column!r} from another row; this version generates a "
                "difference that reads the row's own columns. Kernel 0.2.0 generates one that "
                "reads through a link",
            )
        # DAYS_BETWEEN(x, c) = (c - x).days = k, so c = x + k; DAYS_BETWEEN(c, x) = k gives c = x - k.
        return replace(
            plain,
            column=column,
            k=k.canonical,
            x=x.canonical,
            sign=1 if second_is else -1,
            reads=tuple(
                sorted(
                    set(k_own) | set(x_own) | set(when_own) | set(self._first_columns(link_paths))
                )
            ),
            paths=link_paths,
        )


def _order(
    rules: Sequence[PlannedRule],
    declared: Sequence[str],
    determined: FrozenSet[str],
    links: Sequence[PlannedLink] = (),
    asof: Sequence[AsOfEntry] = (),
) -> Tuple[Tuple[str, ...], Tuple[PlannedLink, ...]]:
    """The determined columns, each after those its rules read; ties in declared column order.

    A conditional link is a step of its own (ADR 0022 section 5). It comes after the rules that
    determine the columns its predicate reads, or that set the link's own columns, and before
    every rule that reads one of the link's columns, so a copy, a window's partition or a rule
    over the link sees the NULL it clears. The links come back with ``after`` set to the number
    of determined columns set before each.
    """
    nodes = _order_nodes(rules, determined, links, asof)
    rank = {column: i for i, column in enumerate(declared)}
    remaining = {node: set(before) for node, before in nodes.items()}
    ordered: List[str] = []
    placed: Dict[int, int] = {}
    while remaining:
        ready = sorted(
            (n for n, before in remaining.items() if not before),
            key=lambda n: (0, int(n[1])) if n[0] == 0 else (1, rank[n[1]]),
        )
        if not ready:
            raise _order_cycle(rules, links, remaining, rank)
        node = ready[0]
        if node[0] == 0:
            placed[int(node[1])] = len(ordered)
        else:
            ordered.append(node[1])
        del remaining[node]
        for before in remaining.values():
            before.discard(node)
    return tuple(ordered), tuple(
        replace(link, after=placed[number]) for number, link in enumerate(links)
    )


def _order_nodes(
    rules: Sequence[PlannedRule],
    determined: FrozenSet[str],
    links: Sequence[PlannedLink],
    asof: Sequence[AsOfEntry] = (),
) -> Dict[Tuple[int, str], Set[Tuple[int, str]]]:
    """The steps of :func:`_order` and what each waits for: a determined column is ``(1, name)``, a link
    ``(0, number)``.

    A rule that reads through a relationship with an as-of entry waits for the entry's ``date``, so a
    ``date`` such a rule sets is a cycle (ADR 0017 section 8).
    """
    nodes: Dict[Tuple[int, str], Set[Tuple[int, str]]] = {}
    dates = {entry.relationship: entry.date for entry in asof}
    for column in determined:
        nodes[(1, column)] = set()
    for rule in rules:
        for column in rule.determines:
            before = nodes[(1, column)]
            before.update((1, name) for name in rule.reads if name in determined)
            before.update(
                (1, dates[path[0]])
                for path in rule.paths
                if path[0] in dates and dates[path[0]] in determined
            )
            for number, link in enumerate(links):
                if column not in link.columns and set(rule.reads) & set(link.columns):
                    before.add((0, str(number)))
    for number, link in enumerate(links):
        nodes[(0, str(number))] = {
            (1, name) for name in (*link.reads, *link.columns) if name in determined
        }
    return nodes


def _order_cycle(
    rules: Sequence[PlannedRule],
    links: Sequence[PlannedLink],
    remaining: Mapping[Tuple[int, str], Set[Tuple[int, str]]],
    rank: Mapping[str, int],
) -> Expr2Error:
    """The refusal for steps that wait on each other: the rules, and the links when one is in the cycle."""
    stuck = {name for _, name in remaining}
    names = [rule.id for rule in rules if stuck & set(rule.determines)]
    columns = sorted((c for kind, c in remaining if kind == 1), key=rank.__getitem__)
    return Expr2Error(
        FLX_6208,
        (
            f"rules {names} determine columns {columns} in a cycle"
            if not any(kind == 0 for kind, _ in remaining)
            else f"rules {names} and the conditional links of "
            f"{sorted(links[int(c)].relationship for k, c in remaining if k == 0)} "
            f"set columns {columns} in a cycle"
        ),
    )


def sentinel_value(text: str, column: ColumnType, name: str) -> Any:
    """*text*, a link's sentinel for column *name*, as the column holds a value (ADR 0022 section 6).

    Read as the column's type, as a declared level's text is: a string as it is, a bool as
    ``true`` or ``false``, a number at the column's scale and within its range (a count of
    decimal places or a precision it does not hold is refused), a date as ``YYYY-MM-DD``.
    ``ValueError`` for a text the type does not read, and for a type that takes no sentinel.
    """
    kind = column.kind
    if kind is Kind.STRING:
        return text
    if kind is Kind.BOOL:
        if text not in ("true", "false"):
            raise ValueError(f"a BOOL sentinel is 'true' or 'false', not {text!r}")
        return text == "true"
    if kind is Kind.NUMBER:
        try:
            number = Decimal(text)
            exact = Fraction(number)
        except (InvalidOperation, ValueError):
            raise ValueError(f"{text!r} is not a number") from None
        try:
            return fit(exact, column, column_name=name)
        except Expr2Error as error:
            raise ValueError(str(error)) from None
    if kind is Kind.DATE:
        try:
            return date.fromisoformat(text)
        except ValueError:
            raise ValueError(f"{text!r} is not a date, YYYY-MM-DD") from None
    raise ValueError(f"a sentinel of a {kind.value if kind else 'untyped'} column is not read")


def _with_sentinels(
    rules: Sequence[PlannedRule],
    entries: Sequence[LinkEntry],
    model: Model,
    expose_id: str,
    where: str,
) -> Tuple[PlannedRule, ...]:
    """*rules* with each declared sentinel set on the copies it names (ADR 0022 section 6).

    A sentinel's column must be copied through the entry's relationship: a ``derive`` whose
    whole value is a path whose first relationship it is (a ``sharedColumns`` copy, a
    ``sharedAttribute`` copy that starts with it, or a contract's or a bundle's own ``derive``),
    and its text must read as the column's type and fit it (``FLX-3105``).
    """
    wanted = {
        (entry.relationship, column): text for entry in entries for column, text in entry.sentinels
    }
    if not wanted:
        return tuple(rules)
    columns = model.exposes[expose_id].columns
    out = list(rules)
    for (relationship, column), text in sorted(wanted.items()):
        at = f"{where}: the sentinel of {column!r} on link {relationship!r}"
        found = [
            index
            for index, rule in enumerate(out)
            if rule.column == column
            and rule.form == FORM_DERIVE
            and rule.whole_path
            and len(rule.paths) == 1
            and rule.paths[0][0] == relationship
        ]
        if not found:
            raise FluxError(
                FLX_3105,
                f"{at} names a column that relationship does not copy; a sentinel is for a "
                "sharedColumns column of the relationship, a sharedAttribute copy through it, or "
                "a derive whose whole value is a path that starts with it",
            )
        for index in found:
            if out[index].when is not None:
                raise FluxError(
                    FLX_3105,
                    f"{at} on expose {expose_id!r} cannot be written where the derive "
                    f"{out[index].id!r} of column {column!r} has the when "
                    f"{out[index].when!r}: a row that fails the when keeps a drawn value, not "
                    "the sentinel; drop the when or drop the sentinel",
                )
        try:
            sentinel_value(text, columns[column], column)
        except ValueError as error:
            raise FluxError(FLX_3105, f"{at} is not a value of the column: {error}") from None
        for index in found:
            out[index] = replace(out[index], sentinel=text)
    return tuple(out)


def _plan_links(
    model: Model, expose_id: str, entries: Sequence[LinkEntry], where: str
) -> Tuple[PlannedLink, ...]:
    """The conditional links an emit declares, or the refusal each earns.

    A condition is a FLUID SQL/1 predicate over the row's own columns: a read of another row is
    ``FLX-6210``. The relationship must be one the expose declares (``FLX-3105``).
    """
    links = model.exposes[expose_id].links
    planned: List[PlannedLink] = []
    for entry in entries:
        link = links.get(entry.relationship)
        if link is None:
            raise FluxError(
                FLX_3105,
                f"{where}: links configure the relationship {entry.relationship!r}, which "
                f"{expose_id!r} does not declare",
            )
        if entry.when is None:
            continue
        try:
            checked = check(parse(entry.when, side=Side.CORE), model, expose_id, position=PREDICATE)
        except Expr2Error as error:
            # The text's own refusal, with the key it came from in front of it.
            raise Expr2Error(
                error.code,
                f"links[{expose_id}.{entry.relationship}].when {entry.when!r}: "
                + error.detail.rsplit(" (at offset", 1)[0],
                position=error.position,
            ) from None
        own, paths, beyond = _split_reads(checked)
        if paths or beyond or _windows_of(checked.parsed.tree):
            raise Expr2Error(
                FLX_6210,
                f"{where}: the condition of link {entry.relationship!r} reads beyond the row "
                "(a link, previous, children, siblings or a window); a condition reads the "
                "emit's own columns",
            )
        planned.append(
            PlannedLink(
                relationship=entry.relationship,
                when=checked.canonical,
                columns=tuple(link.from_columns),
                reads=own,
            )
        )
    return tuple(planned)


@dataclass(frozen=True)
class ParentCondition:
    """A ``parentWhen`` predicate over one expose's own columns, checked (ADR 0016 section 4).

    ``when`` is the canonical text, ``reads`` the columns it reads. :meth:`holds` evaluates it on
    rows as the expose's own pass writes them, with the evaluator a rule's ``when`` uses. The
    contract model rides along to compile it and is no part of the condition's identity.
    """

    expose_id: str
    when: str
    reads: Tuple[str, ...]
    model: Any = field(compare=False, repr=False)

    def holds(
        self, columns: Sequence[str], rows: Sequence[Tuple[Any, ...]], start: int = 0
    ) -> List[bool]:
        """Whether the predicate is TRUE on each of *rows* (NULL and FALSE are not), by column order."""
        checked = check(
            parse(self.when, side=Side.CORE), self.model, self.expose_id, position=PREDICATE
        )
        index = {name: position for position, name in enumerate(columns)}
        return [
            checked.evaluate(_Values(index, list(row), start + offset), None) is True
            for offset, row in enumerate(rows)
        ]


def parent_condition(
    contract_document: Mapping[str, Any], expose_id: str, text: str
) -> Tuple[ParentCondition, bool]:
    """*text* checked as a predicate over *expose_id*'s own row, and whether it reads beyond it.

    The second value is ``True`` when the text reads a link, a previous version, children,
    siblings or a window, which a ``parentWhen`` may not. A text that does not parse or check is
    refused as any rule's is (``FLX-61nn``), and one that is not a predicate is ``FLX-6206``.
    """
    model = model_from_contract(contract_document)
    target = nfc(expose_id)
    checked = check(parse(text, side=Side.CORE), model, target, position=PREDICATE)
    own, paths, beyond = _split_reads(checked)
    reaches = bool(paths) or beyond or bool(_windows_of(checked.parsed.tree))
    return ParentCondition(target, checked.canonical, own, model), reaches


def plan_rules(
    *,
    contract_document: Mapping[str, Any],
    expose_id: str,
    settings: Any,
    related: FrozenSet[str],
    mapping: Optional[Mapping[str, Any]],
    has_fidelity: bool,
    strict: bool,
    where: str = "",
    flux_rules: Any = None,
    keys: Optional[ExposeKeys] = None,
    rows: Optional[int] = None,
    null_fractions: Optional[Mapping[str, Any]] = None,
    counter_based: bool = False,
    links: Sequence[LinkEntry] = (),
    copies: bool = False,
    counted: FrozenSet[Tuple[str, str]] = frozenset(),
    duration: Optional[Duration] = None,
    within: Sequence[WithinLevel] = (),
    windowed: bool = True,
    period: Optional[Period] = None,
    rates: Sequence[Rates] = (),
    history: Sequence[HistoryEntry] = (),
    asof: Sequence[AsOfEntry] = (),
    history_emits: Collection[str] = (),
    history_targets: bool = False,
    lone_asof: Optional[Sequence[AsOfEntry]] = None,
    shared_counts: bool = False,
) -> Optional[RulePlan]:
    """Read the rules of one emitted expose and decide what they generate, or refuse.

    Returns ``None`` when the expose declares no rule and has no as-of entry, or when the emit
    takes its rows from the run (no ``fidelity`` block) and no rule determines a
    column. The emit's FLUX-side rules (*flux_rules*, EXPR-SPEC-2 §1) are read with the
    contract's and set in one order. Raises ``FLX-6201`` for ids, the ``FLX-61nn`` codes of a text that
    does not check, ``FLX-3105`` for a FLUX setting that names no invariant,
    ``FLX-6202``, ``FLX-6203``, ``FLX-6204``, ``FLX-6208`` and ``FLX-6210``
    (EXPR-SPEC-2 §12). *related* is the columns the contract makes keys or foreign keys of
    the expose (:func:`flux_engine.generator.relations.related_columns`); *settings* is the emit's ``invariants`` block as
    declared; *flux_rules* is its ``rules`` list as declared; *strict* says that the run refuses what coverage leaves open
    (``FLX-3304``). *keys* is the expose's declared keys and relationships, which say whether a
    dependency's ``to`` column is a key (refused) or a single foreign key (drawn, then held at the
    parent's nearest key); without them every related column is taken to be a key. *rows* is the
    emit's declared row count and *null_fractions* the ``nullFraction`` each column declares
    under the emit's ``fidelity.columns``, as declared; a dependency's band is read against
    them, and decides how its ``to`` columns' NULLs are drawn (EXPR-SPEC-2 section 8).
    *counter_based* says that the run is kernel 0.2.0's, the only kernel on which a rule reads
    the row a link reaches (EXPR-SPEC-2 section 6); on kernel 0.1.0 such a rule is ``FLX-6210``.
    *links* is the emit's conditional links (:mod:`flux_engine.seam.links`, ADR 0022 section 5):
    each becomes a step that clears the relationship's columns where its condition is not TRUE,
    ordered with the rules, and kernel 0.1.0 refuses them (``FLX-3105``). *copies* says that the
    Simulation asks for copies (``copies: true``, ADR 0022 section 4): only then, on kernel 0.2.0,
    is a ``sharedColumns`` or ``sharedAttribute`` copied; otherwise it is read as it always was.
    *counted* is the ``(exposeId, relationship)`` pairs the Simulation lays out with a ``counts``
    entry (ADR 0016): on kernel 0.2.0 a contract ``derive`` with ``aggregate`` over one of them
    generates (:class:`RulePlan` ``summary``), and over any other it is ``FLX-6210``.
    *duration* is the emit's lifetime when it has a duration (ADR 0024 section 4): its end becomes
    a column a rule determines, set per row from the row's own start, on kernel 0.2.0.
    *within* is the emit's ``within`` entries for a date (ADR 0024 section 5), one level each: a
    date column they name becomes a column a rule determines, set per row inside the lifetimes of
    the rows its links reach, which the plan of the emit reads as a path does. *windowed* says
    that the run declares ``spec.timeBounds``; without it an entry that cannot bound its date
    from above is ``FLX-6205``. *period* is the end of the emit's lifetime when the emit has a
    period among its *within* entries (ADR 0024 section 5): the end is set per row, cut at the
    ends of the rows its period entries reach, and it replaces the duration's own rule. *rates*
    is the emit's seasonal rates, one entry per date column its dates steps set (ADR 0025
    section 2): they are listed in the plan and thin those columns' draws.
    *history* is the emit's history (:mod:`flux_engine.seam.history`, ADR 0017 section 2):
    kernel 0.1.0 refuses it (``FLX-3105``), and on kernel 0.2.0 a FLUX-side ``derive`` that reads
    ``previous`` generates (ADR 0017 section 7): an emit with no history keeps ``FLX-6210``.
    *asof* is the emit's as-of links (:mod:`flux_engine.seam.asof`, ADR 0017 section 8): kernel 0.1.0
    refuses them (``FLX-3105``), and a ``date`` that a rule reading through the same link sets is
    ``FLX-6208``. *history_emits* is the exposes the Simulation declares a history for, which a path
    may cross: what it reads there is checked when the plans are related. *history_targets* lets a
    rule set a column the emit's history sets, and *shared_counts* lets an invariant and a FLUX-side
    rule whose rows a run counts have one id, each for a recorded plan that does. *lone_asof* is the
    entries of *asof* an emit with no rule keeps, for the rules of other emits that read through
    them (:attr:`RulePlan.only_dates`): every one unless the caller names fewer, and none for a
    recorded plan that read none of them. An emit left with none has no plan.
    """
    prefix = f"{where}: " if where else ""
    target = nfc(expose_id)
    _refuse_links_on_kernel_1(links, counter_based, prefix, target)
    _refuse_history(history, counter_based, prefix, target)
    _refuse_asof(asof, counter_based, prefix, target)
    by_id = declared_exposes(contract_document)
    _check_contract_ids(by_id, contract_document, prefix)
    entry = by_id.get(target)
    invariants = _invariants(entry) if entry is not None else []
    ids = [str(invariant["id"]) for invariant in invariants]
    declared_settings = _settings_for(
        settings, ids, where=f"{prefix}emit {target!r}", counter_based=counter_based
    )
    entries = _flux_entries(flux_rules, f"{prefix}emit {target!r}")
    shared_declared = (
        counter_based and copies and has_fidelity and entry is not None and _declares_copies(entry)
    )
    lone = tuple(asof if lone_asof is None else lone_asof)
    if _no_source(invariants, entries, shared_declared, links, duration, within) and not lone:
        return None
    model = model_from_contract(
        contract_document,
        open_to=(
            frozenset(nfc(name) for name in history_emits if nfc(name) != target)
            if counter_based
            else frozenset()
        ),
    )
    reader = _Reader(
        model, target, declared_settings, keys, related, counter_based, counted, bool(history)
    )
    rules = tuple(reader.rule(invariant) for invariant in invariants) + tuple(
        reader.flux_rule(flux_entry) for flux_entry in entries
    )
    if not shared_counts:
        _refuse_shared_counts(rules, f"{prefix}emit {target!r}")
    copy_rules: Tuple[PlannedRule, ...] = ()
    pick_copies: Tuple[PickCopy, ...] = ()
    if shared_declared:
        assert entry is not None
        copy_rules, pick_copies = _shared_rules(
            reader, contract_document, entry, model, target, related
        )
    planned_links = _plan_links(model, target, links, f"{prefix}emit {target!r}")
    copied = copy_rules or pick_copies
    if _no_source(invariants, entries, copied, planned_links, duration, within):
        # No rule: nothing is declared, or every declared copy is one a copy cannot set.
        if not lone:
            return None
        asof = lone
    rules = _with_sentinels(rules + copy_rules, links, model, target, f"{prefix}emit {target!r}")
    if period is not None:
        rules = rules + (_period_rule(period, model, target),)
    elif duration is not None:
        rules = rules + (_duration_rule(duration),)
    if within:
        rules = rules + _within_rules(model, target, within, windowed, f"{prefix}emit {target!r}")
    rules = _held_by_layout(rules, history, keys, null_fractions or {})
    determining = [rule for rule in rules if rule.determines]
    rates, asof = tuple(rates), tuple(asof)
    contract_id = _contract_id(contract_document)
    _refuse_links_without_fidelity(planned_links, has_fidelity, prefix, target)
    if not determining:
        if not has_fidelity:
            return None
        placed = _order(rules, [], frozenset(), planned_links)[1]
        return RulePlan(contract_id, target, model, rules, (), placed, rates, asof, pick_copies)
    _refuse_two_sources(rules, mapping)
    _refuse_targets_on_windows(rules, f"{prefix}emit {target!r}")
    _refuse_shares_on_windows(rules, f"{prefix}emit {target!r}")
    _refuse_undeliverable(determining, related, has_fidelity, f"{prefix}emit {target!r}")
    _check_bands(determining, strict, counter_based)
    _refuse_nulls_that_violate(determining, null_fractions or {}, f"{prefix}emit {target!r}")
    rules = _plan_dependency_nulls(rules, rows, null_fractions or {}, strict)
    determined = frozenset(column for rule in determining for column in rule.determines)
    order, placed = _order(
        rules, list(model.exposes[target].columns), determined, planned_links, asof
    )
    if entry is not None and not history_targets:  # after the refusals that say more of the rule
        _refuse_history_columns(determining, history, entry, keys, f"{prefix}emit {target!r}")
    return RulePlan(contract_id, target, model, rules, order, placed, rates, asof, pick_copies)


def _set_by_history(
    entry: HistoryEntry, expose: Mapping[str, Any], keys: Optional[ExposeKeys]
) -> Dict[str, str]:
    """The columns *entry* gives their values, by its layout or its changes, each with its role.

    A tracked column that is also the entry's end column is not here: a rule on an end column is
    ``FLX-6203``, which says what to change (:mod:`flux_engine.generator.relations`).
    """
    ends = window_ends(expose.get("semantics"))
    natural = [e.column for e in keys.entities if e.kind == "natural"] if keys else []
    laid_out = columns_set(natural, ends.get("start"), ends.get("end"), entry.activation)
    end = nfc(entry.end.column) if entry.end is not None and entry.end.column is not None else None
    tracked = {nfc(item.column) for item in entry.tracked} - {end}
    return {
        **dict.fromkeys(tracked, "a tracked column"),
        **{column: f"the {role}" for column, role in laid_out.items()},
    }


def _refuse_history_columns(
    determining: Sequence[PlannedRule],
    history: Sequence[HistoryEntry],
    expose: Mapping[str, Any],
    keys: Optional[ExposeKeys],
    where: str,
) -> None:
    """``FLX-6210`` for a rule that sets a column the emit's history sets (EXPR-SPEC-2 section 8).

    The rule would write over the history's own value: two entities would share a key, a version
    would end before it starts, or a change would change nothing. A recorded plan that holds such a
    rule runs as it was made.
    """
    for entry in history:
        sets = _set_by_history(entry, expose, keys)
        for rule in determining:
            column = next((name for name in rule.determines if name in sets), None)
            if column is not None:
                raise Expr2Error(
                    FLX_6210,
                    f"{where}: rule {rule.id!r} determines {column!r}, {sets[column]} of the "
                    "emit's history, which sets the column itself; let the rule read the column "
                    "and determine one the history does not set",
                )


def _held_by_layout(
    rules: Tuple[PlannedRule, ...],
    history: Sequence[HistoryEntry],
    keys: Optional[ExposeKeys],
    null_fractions: Mapping[str, Any],
) -> Tuple[PlannedRule, ...]:
    """*rules*, with each dependency a history's parent layout already holds marked ``by_layout``.

    A history with a ``parent`` lays its entities out over the parent's rows, so every version of
    an entity carries one parent: the relationship's foreign key is a function of the natural
    entity. A dependency from columns that include that entity's column to columns that are all
    foreign-key columns of the parent relationship therefore holds by construction (ADR 0017,
    amendment of 2026-11-25). Any other dependency is left to be refused or drawn as before.
    """
    if keys is None or not any(entry.parent is not None for entry in history):
        return rules
    parent = next(entry.parent for entry in history if entry.parent is not None)
    relationship = next((r for r in keys.relationships if r.name == parent.relationship), None)
    natural = {entity.column for entity in keys.entities if entity.kind == "natural"}
    if relationship is None or len(natural) != 1:
        return rules
    foreign = set(relationship.from_columns)
    held: List[PlannedRule] = []
    for rule in rules:
        if (
            rule.form == FORM_DEPENDENCY
            and set(rule.to_columns) <= foreign
            and natural <= set(rule.from_columns)
            and not any(column in null_fractions for column in rule.to_columns)
        ):
            rule = replace(rule, by_layout=True)
        held.append(rule)
    return tuple(held)


def _no_source(
    invariants: Sequence[Any],
    entries: Sequence[Any],
    copies: Any,
    links: Sequence[Any],
    duration: Optional[Duration],
    within: Sequence[WithinLevel],
) -> bool:
    """Whether an emit has nothing that makes a rule: no invariant, FLUX-side rule, copy, link, duration or within entry."""
    return not (invariants or entries or copies or links or duration is not None or within)


def _date_fact(rule: PlannedRule) -> Optional[Union[WithinLevel, Duration]]:
    """The fact of ``lifetimes`` or ``within`` a rule generates, or ``None`` for any other rule."""
    return rule.within if rule.within is not None else rule.duration


def _has_date_targets(rules: Sequence[PlannedRule]) -> bool:
    """Whether a fact among *rules* carries a target above zero."""
    facts = [_date_fact(rule) for rule in rules]
    return any(fact is not None and positive_target(fact.target) for fact in facts)


def new_tally(plan: "GeneratorPlan") -> Optional[DatesTally]:
    """A tally for *plan*'s date facts and rules, or ``None`` when it has nothing to count.

    A date fact is counted when one carries a target above zero or a column has rates; a rule is
    counted when it is a bounds form or carries a target (EXPR-SPEC-2 section 7). A plan with none
    of them counts nothing, so a run without one keeps the receipt it had. A plan with seasonal
    rates also counts the rows that fell back from their thinning (ADR 0025 section 2).
    """
    rules = plan.rules
    if rules is None:
        return None
    dated = rules.has_date_targets or rules.has_rates
    counted = rules.counted_rules()
    if not (dated or counted):
        return None
    return DatesTally(
        rules.date_facts() if dated else (), rates=rules.has_rates, rules=counted, dated=dated
    )


def _refuse_targets_on_windows(rules: Sequence[PlannedRule], where: str) -> None:
    """Refuse (``FLX-3105``) a target on an emit whose rules hold a window over siblings.

    Such an expose is made whole, once per process, and a row of it is read from a kept copy, so
    the rows a run counts are not the rows one pass makes (ADR 0022 section 7).
    """
    if _has_date_targets(rules) and any(rule.windowed for rule in rules):
        raise FluxError(
            FLX_3105,
            f"{where}: a target on a lifetime or a within entry is counted over the rows one "
            "pass makes, and a rule of the emit holds a window over its siblings, which makes "
            "the expose whole; declare the dates without a target",
        )


def _refuse_shares_on_windows(rules: Sequence[PlannedRule], where: str) -> None:
    """Refuse (``FLX-6210``) a target on an emit whose rules hold a window over siblings.

    Such an expose is made whole, once per process, and a row of it is read from a kept copy, so
    the rows a run counts are not the rows one pass makes (ADR 0022 section 7).
    """
    if not any(rule.windowed for rule in rules):
        return
    for rule in rules:
        if rule.target is not None:
            raise Expr2Error(
                FLX_6210,
                f"{where}: rule {rule.id!r} has a target, and a rule of the emit holds a window "
                "over its siblings, which makes the expose whole; this version generates the "
                "one or the other",
            )


def _duration_reads(duration: Duration) -> Tuple[str, ...]:
    """The columns a duration reads: the row's start and, for a dwell family, its ``given`` state."""
    return (duration.start,) if duration.given is None else (duration.start, duration.given)


def _duration_rule(duration: Duration) -> PlannedRule:
    """The step that draws a lifetime's end: it reads the row's own start and determines the end."""
    return PlannedRule(
        id=f"lifetime:{duration.start}.{duration.end}",
        form=FORM_DURATION,
        text="",
        column=duration.end,
        reads=_duration_reads(duration),
        origin=ORIGIN_BUNDLE,
        source=f"{SOURCE_LIFETIME_PREFIX}{duration.end}",
        duration=duration,
    )


def _period_rule(period: Period, model: Model, expose_id: str) -> PlannedRule:
    """The step that draws the end of a lifetime that is a period: its own start and its parents' ends.

    It reads the row's own start and the foreign keys of each period entry's first relationship,
    and the rows its entries reach as a rule over a path does. It sets the end column, from the
    lifetime's duration when it has one and otherwise from the column's own cell.
    """
    links = model.exposes[expose_id].links
    reads = [period.start]
    if period.duration is not None and period.duration.given is not None:
        reads.append(period.duration.given)  # the dwell is chosen by the row's final state
    for level in period.levels:
        reads.extend(links[level.relationship[0]].from_columns)
    return PlannedRule(
        id=f"lifetime:{period.start}.{period.end}",
        form=FORM_DURATION,
        text="",
        column=period.end,
        reads=tuple(dict.fromkeys(reads)),
        origin=ORIGIN_BUNDLE,
        paths=tuple(sorted({level.relationship for level in period.levels})),
        source=f"{SOURCE_LIFETIME_PREFIX}{period.end}",
        duration=period.duration,
        period=period,
    )


def _within_rules(
    model: Model, expose_id: str, levels: Sequence[WithinLevel], windowed: bool, where: str
) -> Tuple[PlannedRule, ...]:
    """The rules of an emit's ``within`` entries: one per entry, each reading its path (ADR 0024 section 5).

    An entry reads the first relationship's foreign key columns of its own row, and the lifetime
    of the row its whole path reaches, so the plan reads that row as a rule over a path does and
    refuses a cycle among such reads (``FLX-6210``). A run with no ``spec.timeBounds`` leaves a
    date's interval open above wherever its parent's lifetime is open, so it needs an ``offset``
    for the date that puts weight on a day from 0 up (``FLX-6205``).
    """
    links = model.exposes[expose_id].links
    if not windowed:
        by_column: Dict[str, List[WithinLevel]] = {}
        for level in levels:
            by_column.setdefault(level.column, []).append(level)
        for column, held in by_column.items():
            offsets = [level.offset for level in held if level.offset is not None]
            if not offsets or not offsets_reach_forward(offsets[0]):
                raise Expr2Error(
                    FLX_6205,
                    f"{where}: column {column!r} is within a linked row's lifetime, which may "
                    "have no end, and the run declares no spec.timeBounds to cut it at; declare "
                    "an offset with a positive weight on a day from 0 up, or the time bounds",
                )
    return tuple(
        PlannedRule(
            id=level.id,
            form=FORM_WITHIN,
            text="",
            column=level.column,
            reads=tuple(links[level.relationship[0]].from_columns),
            origin=ORIGIN_BUNDLE,
            paths=(level.relationship,),
            source=f"{SOURCE_WITHIN_PREFIX}{level.column}",
            within=level,
        )
        for level in levels
    )


def _refuse_links_on_kernel_1(
    links: Sequence[LinkEntry], counter_based: bool, prefix: str, target: str
) -> None:
    """Refuse (``FLX-3105``) links on kernel 0.1.0, which has no step that clears a relationship."""
    if links and not counter_based:
        raise FluxError(
            FLX_3105,
            f"{prefix}emit {target!r} configures links, which need kernel 0.2.0; this run is "
            "kernel 0.1.0",
        )


def _refuse_asof(asof: Sequence[AsOfEntry], counter_based: bool, prefix: str, target: str) -> None:
    """Refuse an as-of link on kernel 0.1.0 (``FLX-3105``), which has no chain of versions to read."""
    if asof and not counter_based:
        raise FluxError(
            FLX_3105,
            f"{prefix}emit {target!r} configures asOf, which needs kernel 0.2.0; this run is "
            "kernel 0.1.0",
        )


def _refuse_history(
    history: Sequence[HistoryEntry], counter_based: bool, prefix: str, target: str
) -> None:
    """Refuse a history on kernel 0.1.0 (``FLX-3105``), which has no chain of versions."""
    if history and not counter_based:
        raise FluxError(
            FLX_3105,
            f"{prefix}emit {target!r} configures a history, which needs kernel 0.2.0; this run is "
            "kernel 0.1.0",
        )


def _refuse_links_without_fidelity(
    planned_links: Sequence[Any], has_fidelity: bool, prefix: str, target: str
) -> None:
    """Refuse (``FLX-6210``) a link with a condition on an emit that has no fidelity block."""
    if planned_links and not has_fidelity:
        raise Expr2Error(
            FLX_6210,
            f"{prefix}emit {target!r} declares no fidelity block, and its link "
            f"{planned_links[0].relationship!r} has a condition; this version clears a link only "
            "where the emit generates its rows from a fidelity block",
        )


def _shared_rules(
    reader: "_Reader",
    contract_document: Mapping[str, Any],
    entry: Mapping[str, Any],
    model: Any,
    target: str,
    related: FrozenSet[str],
) -> Tuple[Tuple[PlannedRule, ...], Tuple["PickCopy", ...]]:
    """The rules of the columns the expose's shared columns and attributes copy, and its pick copies.

    A copy into the foreign key of another relationship sets that relationship's pick and makes no
    rule (ADR 0022 section 4).
    """
    copies = _copies_of(contract_document, entry, model, target, related)[0]
    return (
        tuple(reader.shared_rule(copy) for copy in copies if copy.pick is None),
        tuple(copy.pick for copy in copies if copy.pick is not None),
    )


#: The ways a read crosses a relationship; ``previous`` stays on the entity's own rows.
_LINK_REACHES = frozenset({"link", "children", "siblings"})


@dataclass(frozen=True)
class PickCopy:
    """A ``sharedColumns`` copy into the foreign key of another relationship (ADR 0022 section 4).

    ``column`` is the child's foreign key column and ``relationship`` the relationship it belongs
    to (the one whose pick is set). ``through`` is the relationship the column is copied through
    and ``reach`` its target. ``source`` is the relationship of ``reach`` that holds ``column`` as
    its own foreign key to the same keys: the row ``relationship`` reaches is the row ``source``
    reaches from the row ``through`` reaches.
    """

    column: str
    relationship: str
    through: str
    reach: str
    source: str


@dataclass(frozen=True)
class _Copy:
    """One column a ``sharedColumns`` entry or a ``sharedAttribute`` makes a copy.

    ``path`` is the relationships followed from the expose, ``read`` the column read at the end of
    them (``column`` itself for a ``sharedColumns`` entry), and ``source`` the coverage source.
    """

    column: str
    path: Tuple[str, ...]
    read: str
    rule_id: str
    source: str
    blame: str = ""
    #: Set when the copy is into the foreign key of another relationship: it sets that
    #: relationship's pick and makes no rule.
    pick: Optional["PickCopy"] = None

    @property
    def text(self) -> str:
        """The expression the copy is: ``<relationship>.<column>``, or a chain of links."""
        return ".".join(quote_name(part) for part in (*self.path, self.read))

    @property
    def language(self) -> Optional[str]:
        """``None`` for a core text (one hop at most), else the FLUX-side language of the chain."""
        return SHARED_CHAIN_LANGUAGE if len(self.path) > 1 else None


def _list_of(raw: Any) -> List[Any]:
    return list(raw) if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)) else []


def _shared_lists(entry: Mapping[str, Any]) -> List[Tuple[str, Tuple[str, ...]]]:
    """Each relationship of the expose with its ``sharedColumns``, in declared order, none empty."""
    semantics = entry.get("semantics")
    found: List[Tuple[str, Tuple[str, ...]]] = []
    for relationship in _list_of(
        semantics.get("relationships") if isinstance(semantics, Mapping) else None
    ):
        if not isinstance(relationship, Mapping):
            continue
        name = relationship.get("name")
        raw = _list_of(relationship.get("sharedColumns"))
        if isinstance(name, str) and raw:
            found.append((name, tuple(nfc(c) for c in raw if isinstance(c, str))))
    return found


def _pick_copy(
    contract_document: Optional[Mapping[str, Any]],
    expose_id: str,
    reached_by: Tuple[str, Any],
    column: str,
    model: Model,
    related: FrozenSet[str],
) -> Optional[PickCopy]:
    """The copy of *column* through *through* into another relationship's pick, or ``None``.

    ``None`` when *column* is no one-column foreign key of a relationship of the expose other than
    *through* (a key, a key part, or the foreign key of *through* itself stays listed as before).
    Otherwise the copy is accepted only when the value is known to be a key of that relationship's
    target: *column* is itself the one-column foreign key, in the expose *through* reaches, of a
    relationship to the same target over the same keys. Anything else is ``FLX-6210``. A
    relationship that is ``inner`` while the copy may be NULL is also ``FLX-6210``.
    """
    through, link = reached_by
    if contract_document is None or column not in related or link is None:
        return None
    if link.target == expose_id or column not in model.exposes[link.target].columns:
        return None
    keys = compile_keys(contract_document)
    if keys is None:
        return None
    found = copied_pick(keys, expose_id, through, column)
    if found is None:
        return None
    relationship, reached = found
    source = next(
        (
            r
            for r in keys.expose(link.target).relationships
            if r.from_columns == (column,)
            and r.target == relationship.target
            and r.to_columns == relationship.to_columns
        ),
        None,
    )
    where = (
        f"sharedColumns {column!r} of relationship {through!r} of {expose_id!r} copies into "
        f"{column!r}, the foreign key of relationship {relationship.name!r} to "
        f"{relationship.target!r}"
    )
    if source is None:
        _refuse_unknown_source(where, link.target, relationship, column)
    if relationship.join_type == "inner" and (
        reached.join_type != "inner" or source.join_type != "inner"
    ):
        _refuse_nullable_copy(where, (through, source.name), link.target)
    return PickCopy(column, relationship.name, through, link.target, source.name)


def _refuse_unknown_source(where: str, reached: str, relationship: Any, column: str) -> NoReturn:
    """``FLX-6210``: the table a copy goes through does not hold the column as a key of the target."""
    raise Expr2Error(
        FLX_6210,
        f"{where}: {reached!r} does not hold {column!r} as a foreign key to "
        f"{relationship.target!r} on the same keys, so the copied value is not known to be a "
        f"key of {relationship.target!r}; declare that relationship on {reached!r}, or "
        "remove the column from sharedColumns",
    )


def _refuse_nullable_copy(where: str, relationships: Tuple[str, str], reached: str) -> NoReturn:
    """``FLX-6210``: an inner relationship's copy may be NULL through a left one."""
    through, source = relationships
    raise Expr2Error(
        FLX_6210,
        f"{where}, which has joinType inner, but the copy may be NULL: relationship "
        f"{through!r} or relationship {source!r} of {reached!r} is a left join; "
        "make them inner, or make the joinType left",
    )


def _left_out(
    column: str, link: Any, expose_id: str, model: Model, related: FrozenSet[str]
) -> Optional[str]:
    """Why a ``sharedColumns`` column stays declared and not generated, or ``None`` when it is copied."""
    if column in related:
        return REASON_KEY_COLUMN
    if link is not None and link.target == expose_id:
        return REASON_SELF_LINK
    held = model.exposes[expose_id].columns
    if link is None or column not in held or column not in model.exposes[link.target].columns:
        return ""
    return None


def _shared_columns_copies(
    entry: Mapping[str, Any],
    model: Model,
    expose_id: str,
    related: FrozenSet[str],
    contract_document: Optional[Mapping[str, Any]] = None,
) -> Tuple[List[_Copy], List[NotGenerated]]:
    """The copies kernel 0.2.0 makes of an expose's ``sharedColumns``, and what stays listed.

    With the *contract_document*, a column that is the one-column foreign key of another
    relationship of the expose is a copy into that relationship's pick (:func:`_pick_copy`).

    Each listed column is the copy ``derive: <column>``, ``expr: <relationship>.<column>``. A column
    that is a key or a foreign key of the expose stays declared and not generated, with its reason
    (ADR 0022 section 4), and so does one copied through a relationship of the expose to itself,
    which would read a row of its own expose, and one the relationship's two exposes do not both hold.
    """
    links = model.exposes[expose_id].links
    copies: List[_Copy] = []
    left: List[NotGenerated] = []
    for name, listed in _shared_lists(entry):
        link = links.get(name)
        stays: Dict[str, List[str]] = {REASON_KEY_COLUMN: [], REASON_SELF_LINK: [], "": []}
        for column in dict.fromkeys(listed):
            picked = _pick_copy(contract_document, expose_id, (name, link), column, model, related)
            reason = (
                None if picked is not None else _left_out(column, link, expose_id, model, related)
            )
            if reason is not None:
                stays[reason].append(column)
                continue
            copies.append(
                _Copy(
                    column=column,
                    path=(name,),
                    read=column,
                    rule_id=f"{name}.{column}",
                    source=f"{SOURCE_RELATIONSHIP_PREFIX}{name}.sharedColumns.{column}",
                    pick=picked,
                )
            )
        locator = f"semantics.relationships.{name}.sharedColumns"
        for reason, names in stays.items():
            if names:
                left.append(
                    NotGenerated(expose_id, KIND_SHARED_COLUMNS, locator, tuple(names), reason)
                )
    return copies, left


def _shared_attribute_declarations(entry: Mapping[str, Any], expose_id: str) -> List[NotGenerated]:
    """The ``sharedAttribute`` of the expose's columns, as declared."""
    found: List[NotGenerated] = []
    contract = entry.get("contract")
    for column in _list_of(contract.get("schema") if isinstance(contract, Mapping) else None):
        if not isinstance(column, Mapping):
            continue
        name, attribute = column.get("name"), column.get("sharedAttribute")
        if isinstance(name, str) and isinstance(attribute, str) and attribute:
            found.append(
                NotGenerated(
                    expose_id,
                    KIND_SHARED_ATTRIBUTE,
                    f"contract.schema.{nfc(name)}.sharedAttribute",
                    (attribute,),
                )
            )
    return found


def _members_of(contract_document: Mapping[str, Any]) -> Dict[str, List[Tuple[str, str]]]:
    """Each ``sharedAttribute`` of the contract with its members, ``(expose, column)`` in schema order."""
    found: Dict[str, List[Tuple[str, str]]] = {}
    for expose_id, entry in declared_exposes(contract_document).items():
        contract = entry.get("contract")
        for column in _list_of(contract.get("schema") if isinstance(contract, Mapping) else None):
            if not isinstance(column, Mapping):
                continue
            name, attribute = column.get("name"), column.get("sharedAttribute")
            if isinstance(name, str) and isinstance(attribute, str) and attribute:
                found.setdefault(attribute, []).append((expose_id, nfc(name)))
    return found


def _paths_between(model: Model, start: str, goal: str) -> List[Tuple[str, ...]]:
    """Every path of relationships from *start* to *goal* that visits no expose twice."""
    found: List[Tuple[str, ...]] = []

    def walk(here: str, trail: Tuple[str, ...], seen: FrozenSet[str]) -> None:
        for name, link in sorted(model.exposes[here].links.items()):
            if link.target == goal:
                found.append((*trail, name))
            elif link.target not in seen and link.target in model.exposes:
                walk(link.target, (*trail, name), seen | {link.target})

    walk(start, (), frozenset({start}))
    return found


def _attribute_owner(
    attribute: str, members: Sequence[Tuple[str, str]], model: Model
) -> Tuple[str, str, Dict[str, Tuple[str, ...]]]:
    """The owner of *attribute*: its expose, its column, and the one path each other expose follows to it.

    The owner is the member that every other member reaches by following relationships, on exactly
    one path (RFC-data-rules section 5). Several members in the owner's expose copy its first
    member within the row. ``FLX-6210`` when no member is reached by all the others, when two are,
    or when a member reaches the owner on two paths.
    """
    listed = ", ".join(f"{expose}.{column}" for expose, column in members)
    where = f"sharedAttribute {attribute!r} (members {listed})"
    exposes = list(dict.fromkeys(expose for expose, _ in members))
    reach = {
        (start, goal): _paths_between(model, start, goal)
        for start in exposes
        for goal in exposes
        if start != goal
    }
    owners = [
        goal for goal in exposes if all(reach[(start, goal)] for start in exposes if start != goal)
    ]
    if not owners:
        raise Expr2Error(
            FLX_6210,
            f"{where} has no owner: no member is reached through relationships by every other "
            "member, so there is nothing to generate once and copy",
        )
    if len(owners) > 1:
        raise Expr2Error(
            FLX_6210,
            f"{where} has more than one owner, {', '.join(owners)}: each is reached through "
            "relationships by every other member, so the owner is not one expose",
        )
    (owner,) = owners
    paths: Dict[str, Tuple[str, ...]] = {}
    for start in exposes:
        if start == owner:
            continue
        found = reach[(start, owner)]
        if len(found) > 1:
            named = " and ".join(".".join(path) for path in found)
            raise Expr2Error(
                FLX_6210,
                f"{where}: {start!r} reaches the owner {owner!r} on more than one path, {named}; "
                "an owner is reached on exactly one",
            )
        paths[start] = found[0]
    owner_column = next(column for expose, column in members if expose == owner)
    return owner, owner_column, paths


def _shared_attribute_copies(
    contract_document: Mapping[str, Any],
    model: Model,
    expose_id: str,
    related: FrozenSet[str],
) -> Tuple[List[_Copy], List[NotGenerated]]:
    """The copies kernel 0.2.0 makes of the ``sharedAttribute`` members of an expose, and what stays listed.

    Every member but the owner copies the owner's column along the one path to it (a copy in the
    owner's own expose reads the owner column of the row), named by the attribute. A member that is
    a key or a foreign key is not copied and stays declared and not generated, with its reason.
    """
    copies: List[_Copy] = []
    left: List[NotGenerated] = []
    for attribute, members in _members_of(contract_document).items():
        mine = [column for expose, column in members if expose == expose_id]
        if not mine or len(members) < 2:
            continue
        owner, owner_column, paths = _attribute_owner(attribute, members, model)
        listed = ", ".join(f"{expose}.{column}" for expose, column in members)
        copying = [column for column in mine if not (expose_id == owner and column == owner_column)]
        for column in copying:
            if column in related:
                left.append(
                    NotGenerated(
                        expose_id,
                        KIND_SHARED_ATTRIBUTE,
                        f"contract.schema.{column}.sharedAttribute",
                        (attribute,),
                        REASON_KEY_COLUMN,
                    )
                )
                continue
            copies.append(
                _Copy(
                    column=column,
                    path=() if expose_id == owner else paths[expose_id],
                    read=owner_column,
                    rule_id=attribute if len(copying) == 1 else f"{attribute}.{column}",
                    source=f"{SOURCE_SHARED_ATTRIBUTE_PREFIX}{attribute}",
                    blame=f"sharedAttribute {attribute!r} (members {listed})",
                )
            )
    return copies, left


def _declares_copies(entry: Mapping[str, Any]) -> bool:
    """Whether the expose declares a ``sharedColumns`` or a ``sharedAttribute``, which ``copies: true`` copies."""
    return declares_copies(entry)


def _copies_of(
    contract_document: Mapping[str, Any],
    entry: Mapping[str, Any],
    model: Model,
    expose_id: str,
    related: FrozenSet[str],
) -> Tuple[List[_Copy], List[NotGenerated]]:
    """Every copy kernel 0.2.0 makes in *expose_id*, and every declaration of it that stays listed."""
    columns, left = _shared_columns_copies(entry, model, expose_id, related, contract_document)
    attributes, kept = _shared_attribute_copies(contract_document, model, expose_id, related)
    return [*columns, *attributes], [*left, *kept]


def shared_copy_texts(
    contract_document: Mapping[str, Any], expose_id: str, related: FrozenSet[str]
) -> Tuple[Tuple[str, str, str, Optional[str]], ...]:
    """The copies kernel 0.2.0 makes in *expose_id*: ``(id, column, text, language)`` of each.

    ``language`` is ``None`` for a core text. ``fluxsim verify`` scores each as the ``derive`` it is.
    """
    target = nfc(expose_id)
    entry = declared_exposes(contract_document).get(target)
    if entry is None or not _declares_copies(entry):
        return ()
    model = model_from_contract(contract_document)
    return tuple(
        (copy.rule_id, copy.column, copy.text, copy.language)
        for copy in _copies_of(contract_document, entry, model, target, related)[0]
    )


def shared_copy_texts_not_generated(
    contract_document: Mapping[str, Any],
    expose_id: str,
    related: FrozenSet[str],
    *,
    generates: bool,
) -> Tuple[Tuple[str, str, str, Optional[str]], ...]:
    """The copies *expose_id* declares and the run does not make, as :func:`shared_copy_texts` gives them.

    Under kernel 0.1.0, or in an emit with no fidelity block (*generates* false), that is every
    copy; otherwise it is the members that are a key or a foreign key, which a copy does not set,
    and a ``sharedColumns`` entry through a relationship of the expose to itself. ``fluxsim
    verify`` reports each as the ``derive`` it would be and fails nothing for it. A contract
    kernel 0.2.0 would refuse (no owner for an attribute) gives none: the plan is what refuses it.
    """
    target = nfc(expose_id)
    entry = declared_exposes(contract_document).get(target)
    if entry is None or not _declares_copies(entry):
        return ()
    model = model_from_contract(contract_document)
    made: Set[Tuple[str, str]] = set()
    try:
        if generates:
            made = {
                (copy.rule_id, copy.column)
                for copy in _copies_of(contract_document, entry, model, target, related)[0]
            }
        columns, _ = _shared_columns_copies(entry, model, target, frozenset())
        attributes, _ = _shared_attribute_copies(contract_document, model, target, frozenset())
    except (Expr2Error, FluxError):
        return ()
    links = model.exposes[target].links
    own = model.exposes[target].columns
    selves = [
        _Copy(
            column=column,
            path=(name,),
            read=column,
            rule_id=f"{name}.{column}",
            source="",
        )
        for name, listed in _shared_lists(entry)
        if name in links and links[name].target == target
        for column in dict.fromkeys(listed)
        if column in own
    ]
    return tuple(
        (copy.rule_id, copy.column, copy.text, copy.language)
        for copy in (*columns, *selves, *attributes)
        if (copy.rule_id, copy.column) not in made
    )


def shared_attribute_members(
    contract_document: Mapping[str, Any], expose_id: str, related: FrozenSet[str]
) -> Dict[str, str]:
    """The columns of *expose_id* that copy a ``sharedAttribute``: column -> attribute.

    A contract the plan would refuse (no owner, two paths) gives none; the plan raises it.
    """
    target = nfc(expose_id)
    try:
        model = model_from_contract(contract_document)
        copies = _shared_attribute_copies(contract_document, model, target, related)[0]
    except (Expr2Error, FluxError):
        return {}
    return {copy.column: copy.source[len(SOURCE_SHARED_ATTRIBUTE_PREFIX) :] for copy in copies}


def _shared_declarations(
    contract_document: Mapping[str, Any],
    entry: Mapping[str, Any],
    expose_id: str,
    model: Optional[Model] = None,
    related: FrozenSet[str] = frozenset(),
) -> List[NotGenerated]:
    """The ``sharedColumns`` and ``sharedAttribute`` declarations of the expose that are not generated.

    With a *model* (kernel 0.2.0, an emit generated from statistics) only what a copy cannot set
    stays listed; without one every declaration does.
    """
    if model is not None:
        try:
            return _copies_of(contract_document, entry, model, expose_id, related)[1]
        except Expr2Error:
            pass  # `plan` refused it before this was read; list it as declared
    found: List[NotGenerated] = []
    for name, listed in _shared_lists(entry):
        found.append(
            NotGenerated(
                expose_id,
                KIND_SHARED_COLUMNS,
                f"semantics.relationships.{name}.sharedColumns",
                listed,
            )
        )
    found.extend(_shared_attribute_declarations(entry, expose_id))
    return found


def _check_not_generated(
    expose_id: str, locator: str, texts: Sequence[Optional[Checked]]
) -> NotGenerated:
    """One check that determines no column: over a link when a text reads through a relationship."""
    links = sorted(
        {
            ".".join((*read.path, read.column))
            for text in texts
            if text is not None
            for read in text.reads
            if read.reach in _LINK_REACHES
        }
    )
    kind = KIND_CHECK_OVER_LINK if links else KIND_CHECK
    return NotGenerated(expose_id, kind, locator, tuple(links))


def declared_not_generated(
    *,
    contract_document: Mapping[str, Any],
    expose_id: str,
    settings: Any,
    flux_rules: Any = None,
    where: str = "",
    counter_based: bool = False,
    has_fidelity: bool = False,
    related: FrozenSet[str] = frozenset(),
    copies: bool = False,
    enforced_checks: bool = False,
    history_emits: Collection[str] = (),
) -> Tuple[NotGenerated, ...]:
    """What the expose declares that this version accepts and does not generate.

    A relationship's ``sharedColumns`` and a column's ``sharedAttribute`` are read by nothing
    under kernel 0.1.0, and under kernel 0.2.0 unless the Simulation asks for copies (*copies*).
    Under kernel 0.2.0 (*counter_based*) with *copies*, in an emit generated from
    statistics (*has_fidelity*), they are copied, and only what a copy cannot set stays listed:
    a column that is a key or a foreign key (*related*, as :func:`plan_rules` takes it). A
    ``check`` generates only where a ``generates`` names its column, the FLUX setting of a
    contract's or a FLUX-side one's own, so a ``check`` with none determines no column and is
    not enforced on the rows. Each is listed
    once, in a fixed order. A declaration this version refuses (``FLX-6210`` and its
    kin) is not listed: ``plan`` raised before this is read. With *enforced_checks* (an expose whose
    values a generator plugin makes) a check is not listed: the engine holds the plugin's values to it.
    *history_emits* is as :func:`plan_emit_rules` takes it: a path may cross those exposes.
    """
    prefix = f"{where}: " if where else ""
    target = nfc(expose_id)
    entry = declared_exposes(contract_document).get(target)
    if entry is None:
        return ()
    copies_made = counter_based and copies and has_fidelity
    found = _shared_declarations(
        contract_document,
        entry,
        target,
        model_from_contract(contract_document) if copies_made else None,
        related,
    )
    invariants = _invariants(entry)
    entries = _flux_entries(flux_rules, f"{prefix}emit {target!r}")
    if (invariants or entries) and not enforced_checks:
        ids = [str(invariant["id"]) for invariant in invariants]
        declared_settings = _settings_for(
            settings, ids, where=f"{prefix}emit {target!r}", counter_based=counter_based
        )
        model = model_from_contract(
            contract_document,
            open_to=(
                frozenset(nfc(name) for name in history_emits if nfc(name) != target)
                if counter_based
                else frozenset()
            ),
        )
        reader = _Reader(model, target, declared_settings)
        for invariant in invariants:
            rule_id = str(invariant["id"])
            if "check" not in invariant or declared_settings.get(rule_id, {}).get("generates"):
                continue
            when = (
                reader._predicate(invariant["when"], f"rule {rule_id!r} when")
                if invariant.get("when") is not None
                else None
            )
            found.append(
                _check_not_generated(
                    target,
                    f"{SOURCE_RULE_PREFIX}{rule_id}",
                    [reader._predicate(invariant["check"], f"rule {rule_id!r} check"), when],
                )
            )
        for flux_entry in entries:
            flux_rule = check_flux_side_rule(flux_entry, model, target)
            if flux_rule.derive is None and "generates" not in flux_entry:
                found.append(
                    _check_not_generated(
                        target,
                        f"{SOURCE_FLUX_RULE_PREFIX}{flux_rule.id}",
                        [flux_rule.value, flux_rule.when],
                    )
                )
    return tuple(sorted(found, key=NotGenerated.sort_key))


def _check_contract_ids(
    by_id: Mapping[str, Any], contract_document: Mapping[str, Any], prefix: str
) -> None:
    """Every invariant id of the contract is present, an identifier and unique (``FLX-6201``)."""
    all_ids: List[Optional[str]] = []
    for declared_expose in by_id.values():
        for invariant in _invariants(declared_expose):
            rule_id = invariant.get("id")
            all_ids.append(rule_id if isinstance(rule_id, str) else None)
    if all_ids:
        label = str(contract_document.get("id", "the contract"))
        check_rule_ids(all_ids, where=f"{prefix}{label}")


def _flux_entries(flux_rules: Any, where: str) -> List[Mapping[str, Any]]:
    """The emit's FLUX-side entries: each a mapping with its own id, unique within the emit."""
    entries = flux_rule_entries(flux_rules, where=where)
    for index, entry in enumerate(entries):
        if not isinstance(entry, Mapping):
            raise Expr2Error(
                FLX_6201, f"{where}: rules[{index}] is {type(entry).__name__}, not a mapping"
            )
    if entries:
        check_rule_ids([entry.get("id") for entry in entries], where=f"{where} rules")
    return entries


def _refuse_shared_counts(rules: Sequence[PlannedRule], where: str) -> None:
    """Refuse two rules of one id whose rows a run counts, an invariant and a FLUX-side rule (``FLX-6201``).

    A run counts by rule id what each covered row came to, so the two would share one count, in the
    receipt and in the evidence. Two rules of one side cannot share an id (:func:`check_rule_ids`).
    A recorded plan that holds such a pair runs as it was made. An emit whose rules hold a window is
    made whole and counts nothing (:func:`_refuse_shares_on_windows`), so there is no count to share.
    """
    if any(rule.windowed for rule in rules):
        return
    counted = [rule.id for rule in rules if rule.counted]
    for rule_id in sorted({found for found in counted if counted.count(found) > 1}):
        raise Expr2Error(
            FLX_6201,
            f"{where}: an invariant of the contract and a FLUX-side rule both have the id "
            f"{rule_id!r}, and a run counts the rows of each by its id; change one of the two ids",
        )


def _refuse_undeliverable(
    determining: Sequence[PlannedRule], related: FrozenSet[str], has_fidelity: bool, where: str
) -> None:
    """Refuse a determined column that is a key or foreign key, or an emit with no fidelity block."""
    for rule in determining:
        if rule.column is not None and rule.column in related and not rule.foreign:
            raise Expr2Error(
                FLX_6210,
                f"rule {rule.id!r} determines {rule.column!r}, a key or foreign key of "
                f"{where} (a primary or unique entity, a relationship's toColumns or "
                "fromColumns); this version does not generate one",
            )
    if not has_fidelity:
        raise Expr2Error(
            FLX_6210,
            f"{where} declares no fidelity block, and rule {determining[0].id!r} determines "
            f"{determining[0].determines[0]!r}; this version generates a determined column only "
            "where the emit generates its rows from a fidelity block",
        )


def _shares_violations(rule: PlannedRule) -> bool:
    """Whether a rule can generate a share of violating rows (EXPR-SPEC-2 section 7).

    A ``derive`` with ``expr``, a difference form over days and a bounds form can. A summary over
    children, a window over siblings and a dependency cannot.
    """
    if rule.summary is not None or rule.windowed or rule.form == FORM_DEPENDENCY:
        return False
    return rule.form in (FORM_DERIVE, FORM_BOUNDS, "check-difference-days")


def _check_bands(determining: Sequence[PlannedRule], strict: bool, counter_based: bool) -> None:
    for rule in determining:
        band = rule.band
        if band is None or rule.form == FORM_DEPENDENCY:
            continue  # a dependency's band is read when it is read (EXPR-SPEC-2 section 8)
        if band.needs_a_target():
            if _shares_violations(rule) and counter_based:
                continue  # generated at its target: the band's middle, or the rule's own
            raise _no_violations(rule)
        if strict and not band.zero_violations_meet():
            raise Expr2Error(
                FLX_6204,
                f"rule {rule.id!r}: its band needs violating rows, and this version generates "
                "none, so a strict run cannot meet it",
            )


def _no_violations(rule: PlannedRule) -> Expr2Error:
    """The refusal (``FLX-6210``) of *rule*'s percent band of positive width, which no draw meets."""
    if _shares_violations(rule):
        return Expr2Error(
            FLX_6210,
            f"rule {rule.id!r} has a percent band of positive width, which needs a target "
            "and violating rows; kernel 0.1.0 generates no violation. Kernel 0.2.0 "
            "generates it",
        )
    return Expr2Error(
        FLX_6210,
        f"rule {rule.id!r} has a percent band of positive width, which needs a target "
        "and violating rows; this version generates no violation of "
        + (
            "a rule over the siblings of a window"
            if rule.windowed
            else "a summary over children" if rule.summary is not None else "this rule"
        ),
    )


def _refuse_nulls_that_violate(
    determining: Sequence[PlannedRule], null_fractions: Mapping[str, Any], where: str
) -> None:
    """Refuse (``FLX-6204``) a column whose own NULLs come first and would violate its rule.

    A column that a rule over a link determines keeps its own NULL on every row whose own draw
    is NULL (EXPR-SPEC-2 section 6, "NULLs come first"), and the check counts such a row as a
    violation of the rule. A rule that allows no violating row (no band, or a band of zero
    violations) on a column that declares a ``nullFraction`` above zero is therefore one the rows
    cannot meet, in every run; a rule with a ``rows`` band that admits violations keeps NULLs
    first. The refusal is the plan's, so ``plan``, ``apply`` and ``verify`` agree.
    """
    for rule in determining:
        column = rule.column
        if not rule.paths or column is None or rule.form in (FORM_DEPENDENCY, FORM_WITHIN):
            continue  # a within date keeps its own NULLs, which satisfy its fact (ADR 0024 section 5)
        if rule.period is not None:
            continue  # a period's end replaces its own NULL by its parent's end
        if rule.band is not None and not rule.band.allows_only_zero():
            continue
        declared = null_fractions.get(column)
        if not _fraction(declared):
            continue
        source = f" (read from {rule.source})" if rule.source else ""
        raise Expr2Error(
            FLX_6204,
            f"{where}: column {column!r} declares a nullFraction of {declared}, and "
            f"rule {rule.id!r}{source} determines it through a link and allows no violating row; the "
            "column's own NULLs come first and would violate the rule, so drop the "
            "nullFraction or give the rule a `rows` band that admits them",
        )


#: The working precision of a dependency's NULL-row share, and the bisection that finds it.
_SHARE_CONTEXT = Context(prec=34, rounding=ROUND_HALF_EVEN)
_SHARE_HALVINGS = 64
#: How many standard deviations of the violating count a band's upper bound is kept away from.
_SHARE_SIGMAS = 4


def _fraction(declared: Any) -> Decimal:
    """A declared ``nullFraction`` as a share, ``0`` when the column declares none.

    A value that is not a share in [0, 1] is left to the plan, which refuses it in its own words.
    """
    if declared is None or isinstance(declared, bool):
        return Decimal(0)
    try:
        fraction = Decimal(str(declared))
    except InvalidOperation:
        return Decimal(0)
    return fraction if fraction.is_finite() and 0 <= fraction <= 1 else Decimal(0)


def _violating_share(null_rows: Decimal, fractions: Sequence[Decimal]) -> Decimal:
    """``A(q) = q * (1 - prod(1 - p / q))``: the expected share of covered rows with a NULL."""
    clean = Decimal(1)
    for fraction in fractions:
        clean *= 1 - fraction / null_rows
    return null_rows * (1 - clean)


def _given_a_null_row(fraction: Optional[Decimal], null_rows: Decimal) -> Decimal:
    """A ``to`` column's chance of a NULL on a NULL row: its null fraction over the share."""
    if fraction is None or not fraction:
        return Decimal(0)
    with localcontext(_SHARE_CONTEXT):
        return min(fraction / null_rows, Decimal(1))


def _plan_dependency_nulls(
    rules: Tuple[PlannedRule, ...],
    rows: Optional[int],
    null_fractions: Mapping[str, Any],
    strict: bool,
) -> Tuple[PlannedRule, ...]:
    """*rules*, with each dependency's NULL-row share set, or the refusal its band earns."""
    planned: List[PlannedRule] = []
    for rule in rules:
        if rule.form == FORM_DEPENDENCY:
            share = _null_rows(rule, rows, null_fractions, strict)
            if share is not None:
                rule = replace(rule, null_rows=share)
        planned.append(rule)
    return tuple(planned)


def _null_rows(
    rule: PlannedRule, rows: Optional[int], null_fractions: Mapping[str, Any], strict: bool
) -> Optional[Decimal]:
    """The share of covered rows that are NULL rows (EXPR-SPEC-2 section 8), ``None`` per key.

    No band, or one whose only count is zero, draws the NULLs per key. A band that allows
    fewer than zero violating rows is ``FLX-6204``, and one with a lower bound above zero is
    ``FLX-6210``: its violations wait for section 7. A band with no upper bound, no ``to``
    column that declares a NULL, or no covered row to violate it, takes ``1``. An emit with
    no declared row count has no ``N``: a ``rows`` band there is ``FLX-6204``, and so is any
    upper bound in a strict run, until the emit declares its ``rows``. Otherwise the upper
    bound ``u``, as a share of the ``N`` covered rows, is ``FLX-6204`` below the share
    ``max p`` the column with the most NULLs can make violate on its own; a ``percent`` band
    of an emit with no declared row count takes ``max p``, the fewest violating rows. With
    ``N``, the target is ``min(S, u - 4 sqrt(u (1 - u) / N))``, never below ``max p``, and a
    strict run refuses a ``u`` that leaves less room than that above ``max p``. The share is
    ``1`` when the target is ``S``, ``max p`` when it is ``max p``, else the ``q`` whose
    ``A(q)`` it is.
    """
    band = rule.band
    if band is None or band.allows_only_zero():
        return None
    where = f"dependency {rule.id!r}"
    upper = band.upper()
    _refuse_a_band_nulls_cannot_meet(band, upper, where)
    if upper is None:
        return Decimal(1)
    with localcontext(_SHARE_CONTEXT):
        fractions = [_fraction(null_fractions.get(column)) for column in rule.to_columns]
        largest = max(fractions, default=Decimal(0))
        if not largest:
            return Decimal(1)  # no 'to' column declares a NULL, so no row violates
        covered = _covered_rows(rule, rows, null_fractions)
        if covered is not None and not covered:
            return Decimal(1)  # no covered row, so nothing to violate
        values = f"{band.operator} {[str(v) for v in band.values]} {band.unit}"
        if covered is None and (band.unit != "percent" or strict):
            reason = (
                "a count of rows the plan cannot read as a share"
                if band.unit != "percent"
                else "a bound whose room a strict run needs the row count to size"
            )
            raise Expr2Error(
                FLX_6204,
                f"{where}: the band {values} is {reason}, and the emit declares no 'rows'; "
                "declare the emit's rows so the plan can hold its NULLs to the band",
            )
        if band.unit == "percent":
            bound = upper[0] / 100
        else:
            assert covered is not None
            bound = upper[0] / covered
        if bound >= 1:
            return Decimal(1)
        heaviest = rule.to_columns[fractions.index(largest)]
        if largest > bound or (upper[1] and largest >= bound):
            raise Expr2Error(
                FLX_6204,
                f"{where}: {heaviest!r} declares a null fraction of {largest}, so its NULLs can "
                f"make that share of rows violate on their own, above the band {values}, "
                "however the NULLs fall",
            )
        if covered is None:
            return largest  # a percent band, no row count: the fewest violating rows
        room = bound - _SHARE_SIGMAS * (bound * (1 - bound) / covered).sqrt()
        if strict and largest > room:
            raise Expr2Error(
                FLX_6204,
                f"{where}: the band {values} leaves less than {_SHARE_SIGMAS} standard deviations "
                f"of the count over {covered} covered rows above the share {heaviest!r}'s NULLs "
                f"make violate on their own ({largest}), so a strict run cannot promise it",
            )
        independent = _violating_share(Decimal(1), fractions)
        target = max(min(independent, room), largest)
        if target >= independent:
            return Decimal(1)
        if target <= largest:
            return largest  # every NULL on the rows of the column with the most
        return _share_for(fractions, largest, target)


def _refuse_a_band_nulls_cannot_meet(
    band: Band, upper: Optional[Tuple[Decimal, bool]], where: str
) -> None:
    """``FLX-6204`` for a band below zero, ``FLX-6210`` for one with a lower bound above zero."""
    values = f"{band.operator} {[str(v) for v in band.values]}"
    if upper is not None and (upper[0] < 0 or (upper[1] and upper[0] <= 0)):
        raise Expr2Error(
            FLX_6204, f"{where}: its band {values} allows fewer violating rows than none"
        )
    if not band.zero_violations_meet():
        raise Expr2Error(
            FLX_6210,
            f"{where}: its band {values} has a lower bound above zero, so it needs violating "
            "rows; this version generates none beyond the 'to' columns' own NULLs, and cannot "
            "hold those to a lower bound",
        )


def _covered_rows(
    rule: PlannedRule, rows: Optional[int], null_fractions: Mapping[str, Any]
) -> Optional[Decimal]:
    """``N``: the declared row count times ``prod(1 - f)`` over the ``from`` columns' fractions."""
    if rows is None:
        return None
    covered = Decimal(rows)
    for column in rule.from_columns:
        covered *= 1 - _fraction(null_fractions.get(column))
    return covered


def _share_for(fractions: Sequence[Decimal], largest: Decimal, target: Decimal) -> Decimal:
    """The ``q`` in ``[max p, 1]`` with ``A(q)`` the target: 64 halvings, keeping the upper end."""
    low, high = largest, Decimal(1)
    for _ in range(_SHARE_HALVINGS):
        middle = (low + high) / 2
        if _violating_share(middle, fractions) < target:
            low = middle
        else:
            high = middle
    return high


def _contract_id(contract_document: Mapping[str, Any]) -> Optional[str]:
    value = contract_document.get("id")
    return value if isinstance(value, str) else None


#: How the message of ``FLX-6203`` calls the rules of each origin.
_ORIGIN_NAMES = {
    ORIGIN_CONTRACT: "contract's rules",
    ORIGIN_BUNDLE: "FLUX-side rules",
    ORIGIN_SHARED: "copies of sharedColumns or sharedAttribute",
}


def _refuse_two_sources(rules: Sequence[PlannedRule], mapping: Optional[Mapping[str, Any]]) -> None:
    by_column: Dict[str, List[PlannedRule]] = {}
    for rule in rules:
        for column in rule.determines:
            by_column.setdefault(column, []).append(rule)
    for column, sources in by_column.items():
        origins = {rule.origin for rule in sources}
        copies = sorted(rule.id for rule in sources if rule.origin == ORIGIN_SHARED)
        if len(origins) > 1 or len(copies) > 1:
            by_origin = {
                origin: sorted(rule.id for rule in sources if rule.origin == origin)
                for origin in _ORIGIN_NAMES
                if origin in origins
            }
            described = " and ".join(
                f"the {_ORIGIN_NAMES[origin]} {ids}" for origin, ids in by_origin.items()
            )
            raise Expr2Error(FLX_6203, f"column {column!r} has more than one source: {described}")
        derived = [rule for rule in sources if rule.form == FORM_DERIVE]
        # The within entries of one date are one source: they draw it together.
        generated = [rule for rule in sources if rule.form not in (FORM_DERIVE, FORM_WITHIN)]
        if any(rule.form == FORM_WITHIN for rule in sources):
            generated.append(next(rule for rule in sources if rule.form == FORM_WITHIN))
        if generated and (derived or len(generated) > 1):
            names = sorted(rule.id for rule in sources)
            raise Expr2Error(
                FLX_6203,
                f"column {column!r} has more than one source among the rules {names}: a derive "
                "and a generates, a dependency or another dependency, or two generates",
            )
    if mapping:
        named = {nfc(str(key)) for key in mapping}
        for column, sources in by_column.items():
            if column in named:
                raise Expr2Error(
                    FLX_6203,
                    f"column {column!r} is set by a mapping override and by rule {sources[0].id!r}",
                )


# ---------------------------------------------------------------------------
# Applying the rules to rows
# ---------------------------------------------------------------------------


class _Values:
    """One row's values as a :class:`~flux_engine.expr2.evaluate.RowView` over its own columns.

    ``follow`` reaches the row a link names, as its expose's own pass writes it (ADR 0022
    section 3), through the pass that holds the plan and the reader. ``children`` is the rows of
    a child expose that name this row, as the child's own pass writes them (ADR 0016 section 5),
    for a plan that carries the child plan. ``siblings`` is the rows of the whole table that share
    the row's partition (ADR 0022 section 7), which only a pass over the whole expose holds.
    ``previous`` is the row before this one in the entity's chain of versions, as the expose's own
    pass writes it (ADR 0017 section 7), and ``None`` on an entity's first version.
    """

    __slots__ = ("_context", "_index", "_values", "row")

    def __init__(
        self,
        index: Mapping[str, int],
        values: List[Any],
        row: int,
        context: Optional["_Pass"] = None,
    ) -> None:
        self._index = index
        self._values = values
        self.row = row
        self._context = context

    @property
    def key(self) -> Hashable:
        return self.row

    def get(self, column: str) -> Any:
        return self._values[self._index[column]]

    def follow(self, relationship: str) -> Optional["_Followed"]:
        assert self._context is not None, "a rule that reads another row is applied by the rows"
        context = self._context
        return context.follow(context.plan, self.row, self._values, relationship)

    def previous(self) -> Optional["_Followed"]:
        assert self._context is not None, "a rule that reads another row is applied by the rows"
        return self._context.previous(self._context.plan, self.row)

    def children(self, expose: str, relationship: str) -> Sequence[Any]:
        assert self._context is not None, "a summary over children is applied by the rows"
        return self._context.children(self.row, expose, relationship)

    def siblings(self, relationship: str) -> Sequence["_Values"]:
        context = self._context
        assert (
            context is not None and context.table is not None
        ), "a rule over siblings is applied over the whole expose"
        return context.table.siblings(self, relationship)


class _Table:
    """Every row of an expose, held as the rule steps set them, for the windows over siblings.

    ``values[i]`` is row *i*'s list, which the steps set in place, and ``views[i]`` is the row
    as a :class:`~flux_engine.expr2.evaluate.RowView`. A partition is the rows whose relationship
    columns are equal, NULL equal to NULL and numbers equal by value, in row order, as
    :meth:`flux_engine.expr2.rows.Rows.partition_index` groups them. The partitions are worked
    out from the values as they stand when a step starts (:meth:`begin`), since an earlier step
    can set a relationship's column.
    """

    def __init__(
        self,
        rules: "RulePlan",
        index: Mapping[str, int],
        values: List[List[Any]],
        context: "_Pass",
    ) -> None:
        self._rules = rules
        self._index = index
        self.values = values
        self.views = [_Values(index, row, i, context) for i, row in enumerate(values)]
        self._partitions: Dict[str, Dict[Tuple[Any, ...], List[_Values]]] = {}
        self.session = Session()

    def begin(self) -> None:
        """Start a step: forget the partitions and the windows the last step worked out."""
        self._partitions = {}
        self.session = Session()

    def siblings(self, view: _Values, relationship: str) -> List[_Values]:
        groups = self._partitions.get(relationship)
        columns = self._rules.model.exposes[self._rules.expose_id].columns
        link = self._rules.model.exposes[self._rules.expose_id].links[relationship]
        if groups is None:
            groups = {}
            for other in self.views:
                groups.setdefault(self._key(columns, link.from_columns, other), []).append(other)
            self._partitions[relationship] = groups
        return groups[self._key(columns, link.from_columns, view)]

    def _key(
        self, columns: Mapping[str, ColumnType], names: Sequence[str], view: _Values
    ) -> Tuple[Any, ...]:
        return tuple(key_value(columns[name], view.get(name)) for name in names)


class _Followed:
    """The row a link names, as its expose's own pass writes it, and the links it has in turn."""

    __slots__ = ("_context", "_index", "_plan", "_values", "row")

    def __init__(
        self,
        context: "_Pass",
        plan: "GeneratorPlan",
        row: int,
        values: Tuple[Any, ...],
        index: Mapping[str, int],
    ) -> None:
        self._context = context
        self._plan = plan
        self.row = row
        self._values = values
        self._index = index

    @property
    def key(self) -> Hashable:
        return (self._plan.expose.expose_id, self.row)

    def get(self, column: str) -> Any:
        return self._values[self._index[column]]

    def follow(self, relationship: str) -> Optional["_Followed"]:
        return self._context.follow(self._plan, self.row, self._values, relationship)

    def previous(self) -> Optional["_Followed"]:
        return self._context.previous(self._plan, self.row)

    def children(self, expose: str, relationship: str) -> Sequence[Any]:  # pragma: no cover
        raise NotImplementedError("a rule that reads another row is refused at plan time")

    def siblings(self, relationship: str) -> Sequence[Any]:  # pragma: no cover
        raise NotImplementedError("a rule that reads another row is refused at plan time")


def _has_weight(plan: "ColumnPlan", day: date) -> bool:
    """Whether *plan*'s declared statistics give *day* any weight.

    A column that declares no draw of its own (its range came from the run's
    time bounds, or it has none) gives every date weight. Otherwise the date
    must lie inside the declared range and fall in a bin that carries weight. A
    DATE column is drawn uniformly, over bins or a range, or by a rate from a
    declared minimum, never from levels (§1's family table), so a level has no
    meaning here.
    """
    from flux_engine.generator.rows import _declares_a_draw

    statistics = plan.statistics
    if plan.defaulted or not _declares_a_draw(statistics):
        return True
    ordinal = Decimal(day.toordinal() - DATE_EPOCH_ORDINAL)
    if statistics.bins is not None:
        edges = statistics.bins
        weights: Sequence[Decimal]
        # A solved column is never drawn given another (refuse_given_on_determined), so its
        # bins carry their own weights or none.
        if statistics.bin_weights is not None:
            weights = statistics.bin_weights
        else:
            weights = [Decimal(1)] * (len(edges) - 1)
        for i, weight in enumerate(weights):
            last = i == len(edges) - 2
            if edges[i] <= ordinal and (
                ordinal <= edges[i + 1] if last else ordinal < edges[i + 1]
            ):
                return bool(weight > 0)
        return False
    if statistics.range_min is not None and ordinal < statistics.range_min:
        return False
    if statistics.range_max is not None and ordinal > statistics.range_max:
        return False
    return True


def _set(step: _Step, value: Any, row: int) -> Any:
    """*value* in the class the generator writes for *step*'s column; ``FLX-6112`` if it does not fit."""
    column_type_ = step.column_type
    if column_type_.kind is Kind.NUMBER and value is not None:
        return fit(value, column_type_, column_name=step.column, row=row)
    return value


def _own_null(step: _Step, view: _Values, values: List[Any], row: int) -> bool:
    """Whether the row's own value of *step*'s column is NULL, for NULLs first.

    A column that declares a draw made its NULL in its own cell. One that declares only a
    ``nullFraction`` draws nothing in its cell, so its NULL is the null draw that cell would
    make first, at position 0 of its own stream (EXPR-SPEC-2 section 6, "NULLs come first").
    """
    if step.plan.family is not None:
        return values[step.position] is None
    context = view._context
    assert context is not None, "a rule that reads another row is applied by the rows"
    return context.own_null(step.plan, row)


def _reaches_no_row(view: Any, path: Tuple[str, ...]) -> bool:
    """Whether *path*, followed from *view*, meets a hop that reaches no row."""
    here = view
    for relationship in path:
        here = here.follow(relationship)
        if here is None:
            return True
    return False


def _apply_link(
    step: _LinkStep, view: _Values, values: List[Any], session: Optional[Session] = None
) -> None:
    """Clear the link's columns on a row where its condition is not TRUE (ADR 0022 section 5).

    The foreign key was drawn on every row, so no draw moves: a row that holds the condition
    keeps the value it drew, and any other row holds no link.
    """
    if step.when.evaluate(view, session) is not True:
        for position in step.positions:
            values[position] = None


def _apply_step(
    step: _Step,
    view: _Values,
    values: List[Any],
    row: int,
    session: Optional[Session] = None,
) -> None:
    if step.period is not None:
        _apply_period(step, step.period, view, values, row)
        return
    if step.keeps_nulls and _own_null(step, view, values, row):
        values[step.position] = None
        return  # NULLs first (EXPR-SPEC-2 section 9): the row's own NULL stands
    if step.duration is not None:
        _apply_duration(step, step.duration, view, values, row)
        return
    if step.within is not None:
        _apply_within(step, step.within, view, values, row)
        return
    _apply_items(step, view, values, row, session)


def _apply_items(
    step: _Step, view: _Values, values: List[Any], row: int, session: Optional[Session]
) -> None:
    """Set the column from the first item whose condition covers the row (declaration order decides)."""
    for item in step.items:
        if item.when is not None and not item.when.evaluate(view, session):
            continue
        # The first rule in declaration order that covers the row decides it.
        if item.draw is not None:
            _apply_drawn(step, item, view, values, row, session)
            return
        if item.value is not None:
            values[step.position] = _derived_value(step, item, view, row, session)
            return
        moved = _moved_date(step, item, view, session)
        if moved is not None:
            values[step.position] = moved
        return


def _derived_value(
    step: _Step, item: _Item, view: _Values, row: int, session: Optional[Session]
) -> Any:
    """The value a ``derive`` gives the row: its text's, or its sentinel where a link reaches no row."""
    assert item.value is not None
    value = item.value.evaluate(view, session)
    if value is None and item.has_sentinel and _reaches_no_row(view, item.path):
        return item.sentinel  # a missing link writes its sentinel
    return _set(step, value, row)


def _count_rule(context: _Pass, draw: _Draw, outcome: str) -> None:
    """Count one row of *draw*'s rule as *outcome*, when the caller counts."""
    if context.tally is not None:
        context.tally.add_rule(draw.rule_id, outcome)


def _bounds_value(
    step: _Step,
    item: _Item,
    draw: _Draw,
    context: _Pass,
    view: _Values,
    row: int,
    session: Optional[Session],
) -> Optional[Tuple[Any, Tuple[int, int]]]:
    """The value a bounds form draws for the row, and its interval; ``None`` where the row cannot hold.

    The interval is the tightest of the comparisons, in units of the column's grain: a strict one
    moves its bound one unit, and the column's type holds the rest. A NULL bound, crossed bounds,
    or a draw that finds no weight inside leave nothing to draw.
    """
    assert draw.grain is not None and draw.value is not None
    grain = draw.grain
    lo, hi = grain.domain
    if draw.keys is not None:
        lo, hi = max(lo, draw.keys[0]), min(hi, draw.keys[1])
    for operator, checked in item.bounds:
        bound = checked.evaluate(view, session)
        if bound is None:
            return None
        edge = grain.units(bound)
        if operator == ">=":
            lo = max(lo, math.ceil(edge))
        elif operator == ">":
            lo = max(lo, math.floor(edge) + 1)
        elif operator == "<=":
            hi = min(hi, math.floor(edge))
        else:
            hi = min(hi, math.ceil(edge) - 1)
    if lo > hi:
        return None
    parent = None
    if draw.parent is not None:
        found = draw.parent.evaluate(view, session)
        parent = None if found is None else grain.units(found)
    stream = _stream_of(context, row, draw.text, DATES_VALUE_POSITION)
    from flux_engine.generator.rule_draws import draw_value

    units = draw_value(draw.value, stream, lo, hi, parent)
    if units is None:
        return None
    return _set(step, grain.written(units), row), (lo, hi)


def _distinct(left: Any, right: Any) -> bool:
    """``left IS DISTINCT FROM right`` for two values of one column: numbers by value, NULL equal to NULL."""
    if left is None or right is None:
        return (left is None) != (right is None)
    if isinstance(left, bool) or isinstance(right, bool):
        return bool(left != right)
    if isinstance(left, (int, Decimal, Fraction)) and isinstance(right, (int, Decimal, Fraction)):
        return Fraction(left) != Fraction(right)
    return bool(left != right)


def _fixed_values(step: _Step) -> Iterator[Any]:
    """The values tried when none of the 16 candidates violates: the declared levels in order, then the range's ends.

    The low end of the declared range comes first (EXPR-SPEC-2 section 7).
    """
    from flux_engine.generator import rows as _rows

    plan = step.plan
    statistics = plan.statistics
    names = tuple(statistics.levels) if statistics.levels is not None else statistics.support or ()
    with localcontext(_rows._KERNEL_CONTEXT):
        for level in names:
            yield _rows._level_to_value(level, plan.column)
        for end in (statistics.range_min, statistics.range_max):
            if end is not None:
                yield _rows._from_grid(end, plan.column)


def _violation(
    step: _Step,
    draw: _Draw,
    context: _Pass,
    row: int,
    held: Any,
    interval: Optional[Tuple[int, int]],
) -> Tuple[bool, Any]:
    """The value a violating row takes, and whether one was found (EXPR-SPEC-2 section 7).

    Candidate ``j``, from 0 to 15, is a draw from the column's own declared statistics (the
    sampler and plan its cell uses, with no null draw) on the rule's stream at ``1 + v + j * m``,
    ``v`` being the sampler calls the rule's value takes and ``m`` those of one candidate
    (:func:`_candidates`). The first candidate the rule does not hold for is the value: a bounds
    form does not hold for a value outside its *interval*, and a ``derive`` or a difference form
    for one distinct from *held*. When none of the 16 violates, the first value of the fixed order
    that does is. ``False`` and *held* when no value does.
    """
    grain = draw.grain

    def violates(candidate: Any) -> bool:
        if interval is None or grain is None:
            return _distinct(candidate, held)
        units = grain.units(candidate)
        return not interval[0] <= units <= interval[1]

    for candidate in _candidates(step, context, row, draw.text, 1 + draw.values):
        if violates(candidate):
            return True, candidate
    for candidate in _fixed_values(step):
        if violates(candidate):
            return True, candidate
    return False, held


def _apply_drawn(
    step: _Step,
    item: _Item,
    view: _Values,
    values: List[Any],
    row: int,
    session: Optional[Session],
) -> None:
    """Set the column of a rule that draws: a bounds form's value, or a share of violating rows.

    The value the rule gives the row is its holding value: a ``derive``'s, a difference form's
    date, or the one a bounds form draws inside the interval. A row whose interval is empty, or
    whose difference reads a NULL, cannot hold the rule: it keeps the value its own source drew
    and is counted ``infeasible``. A rule with a target then draws, at position 0 of its stream,
    whether the row holds (EXPR-SPEC-2 section 7); a row that does not takes the first of 16
    candidates that violates the rule (counted ``drawn``), and one for which none does keeps the
    holding value (``notViolated``).
    """
    draw = item.draw
    assert draw is not None
    context = view._context
    assert context is not None, "a rule that draws is applied by the rows"
    interval: Optional[Tuple[int, int]] = None
    if item.bounds:
        found = _bounds_value(step, item, draw, context, view, row, session)
        if found is None:
            _count_rule(context, draw, "infeasible")
            return
        held, interval = found
    elif item.value is not None:
        held = _derived_value(step, item, view, row, session)
    else:
        held = _moved_date(step, item, view, session)
        if held is None:
            _count_rule(context, draw, "infeasible")
            return
    if draw.hold is None or draw.hold == 1 or _hold(context, row, draw.text, draw.hold):
        values[step.position] = held
        _count_rule(context, draw, "held")
        return
    violated, value = _violation(step, draw, context, row, held, interval)
    values[step.position] = value
    _count_rule(context, draw, "drawn" if violated else "notViolated")


def _stream_of(context: _Pass, row: int, rule_text: str, position: int) -> Any:
    """A new stream of the rule whose ``R`` is *rule_text* at *row*, whose next draw is *position*.

    ``<row path> + ("rule", R)`` (EXPR-SPEC-2 section 7): a rule's draws, and a date a lifetime or a
    ``within`` entry sets (ADR 0024 section 6), are on this one kind of stream, told apart by ``R``.
    """
    return (
        context.reader()
        .streams(context.plan.sim_id, context.plan.expose.expose_id)
        .rule_stream_at(row, rule_text, position)
    )


def _dates_stream(context: _Pass, row: int, column: str, position: int) -> Any:
    """A new stream of *column*'s dates rule at *row*, whose next draw is *position* (ADR 0024 section 6)."""
    return _stream_of(context, row, dates_rule_text(column), position)


def _hold(context: _Pass, row: int, rule_text: str, probability: Decimal) -> bool:
    """Whether the row holds its rule: ``bernoulli(probability)`` at position 0 of the rule's stream.

    The probability is ``1 - s`` for the share ``s`` of covered rows that violate the rule. Drawn
    only for a rule with a target above zero, on a covered row whose own value is not NULL.
    """
    from flux_engine.core.rng import bernoulli, kernel_context

    stream = _stream_of(context, row, rule_text, HOLD_POSITION)
    with localcontext(kernel_context()):
        return bernoulli(stream, probability)


def _holds(context: _Pass, row: int, column: str, target: str) -> bool:
    """Whether the row holds its fact: ``bernoulli(1 - t / 100)`` at position 0 of the dates stream."""
    return _hold(context, row, dates_rule_text(column), holding_probability(target))


def _candidates(step: _Step, context: _Pass, row: int, rule_text: str, first: int) -> Iterator[Any]:
    """The 16 violation candidates of a row, drawn one at a time (EXPR-SPEC-2 section 7).

    Candidate ``j``, from 0 to 15, is a draw from the column's own statistics (the sampler and
    plan its cell uses, with no null draw) on the rule's stream at ``first + j * m``, ``m`` being the
    sampler calls one such draw makes (:func:`~flux_engine.generator.rows.candidate_calls`).
    """
    from flux_engine.generator import rows as _rows

    calls = _rows.candidate_calls(step.plan)
    for j in range(CANDIDATES):
        stream = _stream_of(context, row, rule_text, first + j * calls)
        yield _rows._cell_on_stream(step.plan, stream, skip_null=True)


def _violating_value(
    step: _Step, context: _Pass, row: int, kind: str, accepts: Callable[[int], bool]
) -> Optional[int]:
    """The value a violating row takes: the first candidate *accepts*, else an end of the declared range.

    The candidates are those of :func:`_candidates` on the dates stream, from ``257``. When none is
    accepted, the first of the statistics' minimum and maximum that is. ``None`` when no value is.
    In the column's units, epoch days or milliseconds.
    """
    for candidate in _candidates(
        step, context, row, dates_rule_text(step.column), CANDIDATE_POSITION
    ):
        value = _epoch_of(candidate, kind)
        if accepts(value):
            return value
    statistics = step.plan.statistics
    for end in (statistics.range_min, statistics.range_max):
        if end is not None and accepts(int(end)):
            return int(end)
    return None


def _stored(
    step: _Step, values: List[Any], value: Optional[int], kind: str, row: int, what: str
) -> None:
    """Write *value*, epoch days or milliseconds, as the column holds it; ``FLX-6112`` for a DATE out of range."""
    if value is None:
        values[step.position] = None
        return
    if kind != KIND_DATE:
        if not TIMESTAMP_MIN_MS <= value <= TIMESTAMP_MAX_MS:
            raise Expr2Error(
                FLX_6112,
                f"column {step.column!r}, row {row}: {what} is outside the milliseconds a "
                "TIMESTAMP column holds",
            )
        values[step.position] = value
        return
    try:
        values[step.position] = date_of_days(value)
    except (ValueError, OverflowError):
        raise Expr2Error(
            FLX_6112,
            f"column {step.column!r}, row {row}: {what} is outside the dates a DATE column holds",
        ) from None


def _lifetime_outcome(
    step: _Step,
    duration: Duration,
    context: _Pass,
    row: int,
    start: int,
    end: Optional[int],
    fell_back: bool = False,
) -> Optional[int]:
    """The end a row of a lifetime with a duration holds, after its hold draw (ADR 0024 section 7).

    *end* is the end the duration drew, ``None`` for a row with no end, which no violation covers.
    With a target above zero, position 0 decides whether the row holds; a row that does not takes
    the first candidate before its *start*, and one with none keeps the end that holds. A row whose
    end is the one thinning fell back to (*fell_back*, ADR 0025 section 2) counts a rates fallback
    when it keeps that end.
    """
    if end is None:
        return None
    tally = context.tally
    if (
        duration.target is not None
        and positive_target(duration.target)
        and not _holds(context, row, step.column, duration.target)
    ):
        found = _violating_value(
            step, context, row, duration.kind, lambda candidate: candidate < start
        )
        _count_lifetime(tally, duration, "notViolated" if found is None else "drawn", fell_back)
        return end if found is None else found
    _count_lifetime(tally, duration, "held", fell_back)
    return end


def _count_lifetime(tally: Any, duration: Duration, outcome: str, fell_back: bool) -> None:
    """Count a row's *outcome* for *duration*, and a rates fallback when it keeps the end thinning fell back to."""
    if tally is None:
        return
    tally.add(duration.id, outcome)
    if fell_back and outcome != "drawn":
        tally.add(duration.id, "ratesFallbacks")


def _state_text(drawn: _DurationStep, values: Sequence[Any]) -> Optional[str]:
    """The text of the row's final value of a dwell family's ``given``, ``None`` for NULL or no family.

    The text is EXPR-SPEC-2 section 8's, as a ``from`` value of a dependency is keyed by it, in NFC.
    """
    if drawn.given_position is None:
        return None
    value = values[drawn.given_position]
    if value is None:
        return None
    assert drawn.given_kind is not None
    return nfc(_value_text(drawn.given_kind, value))


def _apply_duration(
    step: _Step, drawn: _DurationStep, view: _Values, values: List[Any], row: int
) -> None:
    """Set a lifetime's end to the row's start plus a duration drawn on the row's dates stream.

    The start is the row's final value, so a start that a rule sets is read after that rule. A row
    whose start is NULL keeps the value its own cell drew. The value is one ``uniform53`` at
    position 1 of the stream (ADR 0024 section 6); the end is NULL when the draw is the ``open``
    slot, or, under ``endPastWindow: open``, when it falls after the run's window. A lifetime with
    a target above zero draws at position 0 whether a row with an end holds it, and a row that does
    not ends before its start (:func:`_lifetime_outcome`).

    A dwell family (ADR 0025 section 3) picks the dwell by the text of the row's final value of its
    ``given`` column; a row it has no dwell for keeps the end its own cell drew, as a NULL start does.
    """
    start = values[drawn.start_position]
    if start is None:
        return
    context = view._context
    assert context is not None, "a duration is applied by the rows"
    kind = drawn.duration.kind
    start_epoch = _epoch_of(start, kind)
    stream = _dates_stream(context, row, step.column, DATES_VALUE_POSITION)
    state = _state_text(drawn, values)
    applies, drawn_end = drawn.duration.draw(start_epoch, stream.uniform53(), state)
    if not applies:
        return
    end = drawn.duration.past_window(drawn_end, drawn.window)
    fell_back = False
    if step.rates is not None:
        # ADR 0025 section 2: the draw above is proposal 0, and each proposal is the same draw
        # under the window rule, so an end past the window under ``open`` is a NULL proposal.
        end, fell_back = thin(
            step.rates,
            stream,
            end,
            lambda: drawn.duration.end_of(start_epoch, stream.uniform53(), drawn.window, state),
        )
    end = _lifetime_outcome(step, drawn.duration, context, row, start_epoch, end, fell_back)
    _stored(step, values, end, kind, row, "the end a duration draws")


def _apply_period(
    step: _Step, drawn: _PeriodStep, view: _Values, values: List[Any], row: int
) -> None:
    """Set the end of a period: the lifetime's end, cut at its parents' ends (ADR 0024 section 5).

    A row whose start is NULL, and a row no period entry covers (a link that reaches no row, or a
    parent whose start is NULL), keeps the end the lifetime alone gives it: the duration's, or the
    cell's own value (NULLs first). On a covered row the end is drawn as it is without a period
    (the duration's ``uniform53`` at position 1 of the dates stream, the open slot ``None``, or
    the cell's value, which is ``None`` for the row's own NULL), and then cut by
    :func:`~flux_engine.generator.dates.cut_end`. The cut draws nothing. A row whose start the
    entries for the start column violated, so that it lies outside a parent's lifetime, is a
    violating row (ADR 0024 section 7) and is not cut: its end follows from its start alone.
    """
    start = values[drawn.start_position]
    covered = _covered_lifetimes(view, drawn, start)
    own_null = step.keeps_nulls and _own_null(step, view, values, row)
    kind = drawn.period.kind
    if not covered:
        if own_null:
            values[step.position] = None
        elif step.duration is not None:
            _apply_duration(step, step.duration, view, values, row)
        return
    context = view._context
    assert context is not None, "a period is applied by the rows"
    start_epoch = _epoch_of(start, kind)
    end, applies, fell_back = _period_end(step, drawn, context, row, values, start_epoch, own_null)
    lifetimes = [lifetime for _, lifetime in covered]
    leaves = drawn.period.start_targeted and any(
        not inside(lifetime, start_epoch) for lifetime in lifetimes
    )
    end = cut_end(
        end,
        [] if leaves else [lifetime[1] for lifetime in lifetimes],
        drawn.window,
        drawn.period.end_past_window,
    )
    if end is not None and _below_range(end, drawn.period.end_range):
        # The parents' end cut the end below the end column's own declared range: no end holds the
        # period and stays inside the range, so the row keeps the end its own cell drew.
        _count_period_infeasible(context, covered)
        return
    if step.duration is not None and not own_null and applies:
        end = _lifetime_outcome(
            step, step.duration.duration, context, row, start_epoch, end, fell_back
        )
    _stored(step, values, end, kind, row, "the end a period draws")


def _below_range(end: int, bounds: Optional[Tuple[int, int]]) -> bool:
    """Whether *end* lies below the declared range *bounds*' minimum."""
    return bounds is not None and end < bounds[0]


def _count_period_infeasible(context: Any, covered: Sequence[Tuple[WithinLevel, Lifetime]]) -> None:
    """Count the row as ``infeasible`` for the period entry whose parent's end cut the end furthest.

    The entry of the earliest end among the covered parents that have ended.
    """
    tally = context.tally
    if tally is None:
        return
    ended = [(lifetime[1], level) for level, lifetime in covered if lifetime[1] is not None]
    if ended:
        tally.add(min(ended, key=lambda found: found[0])[1].id, "infeasible")


def _covered_lifetimes(
    view: _Values, drawn: _PeriodStep, start: Any
) -> List[Tuple[WithinLevel, Lifetime]]:
    """The entries of a period and the lifetimes of the parents they reach (none for a row whose start is NULL)."""
    covered: List[Tuple[WithinLevel, Lifetime]] = []
    if start is None:
        return covered
    for level in drawn.period.levels:
        found = _parent_lifetime(view, level, drawn.period.kind)
        if found is not None:
            covered.append((level, found[0]))
    return covered


def _period_end(
    step: _Step,
    drawn: _PeriodStep,
    context: _Pass,
    row: int,
    values: Sequence[Any],
    start_epoch: int,
    own_null: bool,
) -> Tuple[Optional[int], bool, bool]:
    """The end a covered row has before it is cut, whether the duration applied, and whether thinning fell back.

    The end is the row's own NULL, the duration's draw (thinned under ``rates``, ADR 0025 section
    2), or the cell's own value: for a lifetime with no duration, and for a dwell family with no
    dwell for the row's state.
    """
    end: Optional[int] = None
    applies = True
    fell_back = False
    period_duration = drawn.period.duration
    if not own_null and period_duration is not None:
        assert step.duration is not None
        stream = _dates_stream(context, row, step.column, DATES_VALUE_POSITION)
        state = _state_text(step.duration, values)
        applies, end = period_duration.draw(start_epoch, stream.uniform53(), state)
        if applies and step.rates is not None:
            end, fell_back = thin(
                step.rates,
                stream,
                end,
                lambda: period_duration.drawn_end(start_epoch, stream.uniform53(), state),
            )
    if not applies or (not own_null and period_duration is None):
        cell = values[step.position]
        end = None if cell is None else _epoch_of(cell, drawn.period.kind)
    return end, applies, fell_back


def _epoch_of(value: Any, kind: str) -> int:
    """A date value of a row as epoch days (``DATE``) or epoch milliseconds (``TIMESTAMP``)."""
    return days_of_date(value) if kind == KIND_DATE else int(value)


def _parent_lifetime(view: Any, level: WithinLevel, kind: str) -> Optional[Tuple[Lifetime, int]]:
    """The lifetime of the row *level*'s links reach from *view*, in *kind*'s units, and its start.

    ``None`` where the row is not covered: a link that reaches no row (its foreign key is NULL),
    or a parent whose start is NULL. The start comes back too, in the column's units, since an
    offset counts the days from it.
    """
    here = view
    for relationship in level.relationship:
        here = here.follow(relationship)
        if here is None:
            return None
    start = here.get(level.start)
    if start is None:
        return None
    end = None if level.end is None else here.get(level.end)
    found = lifetime_in_units(
        _epoch_of(start, level.parent_kind),
        None if end is None else _epoch_of(end, level.parent_kind),
        level.parent_kind,
        kind,
    )
    assert found is not None
    return found, found[0]


def _apply_within(
    step: _Step, drawn: _WithinStep, view: _Values, values: List[Any], row: int
) -> bool:
    """Set a date inside the lifetimes of the rows its entries reach (ADR 0024 section 5).

    The lifetimes are the parents' final values. The lifetimes of the entries that cover the row
    are intersected and cut at the window to ``J``, and the date is one draw on position 1 of the
    dates stream: the cut histogram of the entry that carries an ``offset``, or, with none or
    where no bin keeps a value in ``J``, uniform over ``J``. A row no entry covers keeps the value
    its own cell drew. Returns whether the row fell back from its offset.

    The entry that carries a target above zero (one per column) lets position 0 decide whether the
    row holds. A row that does not takes the first candidate outside that entry's lifetime and
    inside every other covering entry's, and one with none keeps the date that holds (ADR 0024
    section 7). Lifetimes that do not meet (a middle row left its parent) leave no date that holds
    every entry: the date is drawn inside the nearest entry's interval, and the row counts as a
    violation of the outermost covering entry, ``infeasible``.

    The interval is ``J`` cut to the column's own declared range ``R`` (ADR 0024 section 5), so a
    date never leaves its column's range. A row where ``J`` and ``R`` do not meet keeps the date its
    own cell drew, which its own statistics drew inside ``R``, draws nothing more, and counts as a
    violation of the outermost covering entry, ``infeasible``.
    """
    lifetimes, covering, offset = _covering_levels(view, drawn)
    if not lifetimes:
        return False
    context = view._context
    assert context is not None, "a date within a lifetime is applied by the rows"
    tally = context.tally
    outcomes = ["held"] * len(covering)
    # ``J`` cut to the column's own declared range: ``J`` and ``R`` that do not meet leave no date
    # that holds the fact and that the column's own statistics allow.
    interval = fit_in_bounds(interval_of(intersect(lifetimes), drawn.window), drawn.bounds)
    if not lifetimes_meet(lifetimes):
        outcomes[-1] = "infeasible"
    else:
        found_value = _violating_date(step, drawn, context, row, covering, lifetimes, outcomes)
        if found_value is not None:
            _tally_outcomes(tally, covering, outcomes)
            _stored(step, values, found_value, drawn.kind, row, "the date drawn within a lifetime")
            return False
        if interval is None:
            outcomes[-1] = "infeasible"
    _tally_outcomes(tally, covering, outcomes)
    if interval is None:
        return False  # the row keeps the date its own cell drew, inside the declared range
    value, fell_back, thinned = _date_in_lifetimes(step, drawn, context, row, interval, offset)
    if tally is not None:
        if fell_back:
            assert offset is not None
            tally.add(offset[0].id, "offsetFallbacks")
        if thinned:
            tally.add(covering[0].id, "ratesFallbacks")
    _stored(step, values, value, drawn.kind, row, "the date drawn within a lifetime")
    return fell_back


def _covering_levels(
    view: _Values, drawn: _WithinStep
) -> Tuple[List[Lifetime], List[WithinLevel], Optional[Tuple[WithinLevel, int]]]:
    """The lifetimes of the entries that cover the row, those entries, and the one with an ``offset``.

    An entry covers the row when its parent's lifetime is read (:func:`_parent_lifetime`); the
    offset entry comes back with the start of its parent's lifetime, in the column's units.
    """
    lifetimes: List[Lifetime] = []
    covering: List[WithinLevel] = []
    offset: Optional[Tuple[WithinLevel, int]] = None
    for level in drawn.levels:
        found = _parent_lifetime(view, level, drawn.kind)
        if found is None:
            continue
        lifetimes.append(found[0])
        covering.append(level)
        if level.offset is not None:
            offset = (level, found[1])
    return lifetimes, covering, offset


def _tally_outcomes(tally: Any, covering: Sequence[WithinLevel], outcomes: Sequence[str]) -> None:
    """Count each covering entry's outcome for the row, when the run keeps a tally."""
    if tally is not None:
        for level, outcome in zip(covering, outcomes, strict=True):
            tally.add(level.id, outcome)


def _violating_date(
    step: _Step,
    drawn: _WithinStep,
    context: Any,
    row: int,
    covering: Sequence[WithinLevel],
    lifetimes: Sequence[Lifetime],
    outcomes: List[str],
) -> Optional[Any]:
    """The date a targeted entry makes the row violate, or ``None`` when the row keeps the date that holds.

    The entry that carries a target above zero lets position 0 decide whether the row holds. A row
    that does not takes the first candidate outside that entry's lifetime and inside every other
    covering entry's, and *outcomes* then says ``drawn`` for the entry; with no such candidate it
    says ``notViolated``.
    """
    targeted = next((i for i, level in enumerate(covering) if positive_target(level.target)), None)
    if targeted is None:
        return None
    index: int = targeted
    target = covering[index].target
    assert target is not None
    if _holds(context, row, step.column, target):
        return None
    found_value = _violating_value(
        step,
        context,
        row,
        drawn.kind,
        lambda candidate: not inside(lifetimes[index], candidate)
        and all(inside(lifetime, candidate) for i, lifetime in enumerate(lifetimes) if i != index),
    )
    outcomes[index] = "notViolated" if found_value is None else "drawn"
    return found_value


def _date_in_lifetimes(
    step: _Step,
    drawn: _WithinStep,
    context: Any,
    row: int,
    interval: Lifetime,
    offset: Optional[Tuple[WithinLevel, int]],
) -> Tuple[Any, bool, bool]:
    """The date drawn over *interval*, the lifetimes' intersection cut at the window and the range, and whether it fell back or was thinned.

    One draw on position 1 of the dates stream: the cut histogram of the entry that carries an
    ``offset``, or, with none or where no bin keeps a value, uniform over the interval. A column
    with ``rates`` thins it (ADR 0025 section 2). An interval with no upper end that the offset
    keeps no value in is ``FLX-6205``.
    """
    cut = (
        None
        if offset is None or offset[0].offset is None
        else cut_table(offset_table(offset[0].offset), offset[1], interval, unit_of(drawn.kind))
    )
    stream = _dates_stream(context, row, step.column, DATES_VALUE_POSITION)
    has_offset = offset is not None
    thinned = False
    try:
        value, fell_back = draw_within(interval, cut, has_offset, stream)
        if step.rates is not None:
            # ADR 0025 section 2: the draw above is proposal 0; each later proposal is the same
            # draw, which does not move the offset fallback (it depends on the interval alone).
            chosen, thinned = thin(
                step.rates,
                stream,
                value,
                lambda: draw_within(interval, cut, has_offset, stream)[0],
            )
            assert chosen is not None  # a date drawn within a lifetime is a value, never NULL
            value = chosen
    except ValueError:
        raise Expr2Error(
            FLX_6205,
            f"column {step.column!r}, row {row}: its interval has no upper end and its offset "
            "keeps no value inside it, so nothing declares a draw over it",
        ) from None
    return value, fell_back, thinned


def _moved_date(step: _Step, item: Any, view: _Values, session: Optional[Session]) -> Any:
    """The date an interval rule moves the row's date to, or ``None`` to keep the value as it is.

    An empty interval, a date out of range, or one the column gives no weight keeps the value
    the column's own source gave it.
    """
    assert item.k is not None and item.x is not None
    k, x = item.k.evaluate(view, session), item.x.evaluate(view, session)
    if k is None or x is None or not isinstance(k, Fraction) or k.denominator != 1:
        return None
    try:
        moved = x + timedelta(days=item.sign * int(k))
    except OverflowError:
        return None
    return moved if _has_weight(step.plan, moved) else None


def rule_reference(contract_id: Optional[str], rule_id: str) -> str:
    """EXPR-SPEC-2 section 7's ``R``: the canonical JSON of ``["contract", <contract id>, <id>]``."""
    return canonical_bytes(["contract", contract_id, rule_id]).decode("utf-8")


def bundle_reference(rule_id: str) -> str:
    """EXPR-SPEC-2 section 7's ``R`` of a FLUX-side rule: the canonical JSON of ``["bundle", <id>]``."""
    return canonical_bytes(["bundle", rule_id]).decode("utf-8")


def _number_text(value: Any) -> str:
    """A number as its exact value in canonical decimal text (EXPR-SPEC-2 section 8).

    No exponent, no leading zeros, no trailing zeros after the point, ``0`` for zero, so equal
    values are one key whatever their scale. A float is first the shortest decimal that
    converts back to the same double. Worked on the digits, so no ``decimal`` context rounds it.
    """
    number = Decimal(repr(value)) if isinstance(value, float) else Decimal(value)
    sign, digit_tuple, exponent = number.as_tuple()
    if not isinstance(exponent, int):
        raise ValueError(f"{value!r} is not a finite number, so it has no key text")
    digits = list(digit_tuple)
    while digits and digits[-1] == 0:
        digits.pop()
        exponent += 1
    if not digits:
        return "0"
    text = "".join(str(digit) for digit in digits)
    if exponent >= 0:
        text += "0" * exponent
    else:
        point = len(text) + exponent
        text = f"{text[:point]}.{text[point:]}" if point > 0 else "0." + "0" * -point + text
    return f"-{text}" if sign else text


def _value_text(kind: str, value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if kind in ("timestamp", "timestamptz"):
        if isinstance(value, datetime):
            stamp = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
            return str(int(stamp.timestamp() * 1000))
        return str(int(value))
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (int, float, Decimal)):
        return _number_text(value)
    return str(value)


def key_text(kinds: Sequence[str], values: Sequence[Any]) -> str:
    """EXPR-SPEC-2 section 8's ``K``: the canonical JSON of the pairs ``[type, text]`` of a key's values.

    The type is the column's FLUID SQL/1 kind and the text is the value written as that
    section says, so ``1`` and ``'1'`` are two keys and no value can forge another's path.
    """
    pairs = [[kind, _value_text(kind, value)] for kind, value in zip(kinds, values, strict=True)]
    # For strings, RFC 8785's output is the standard encoder's with ensure_ascii off and no
    # whitespace (canonical_array_bytes relies on the same fact), which is far quicker; a
    # string that encoder cannot write as UTF-8 goes through the canonical writer, which refuses it.
    text = "[" + ",".join(f"[{_json(kind)},{_json(nfc(text))}]" for kind, text in pairs) + "]"
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return canonical_bytes(pairs).decode("utf-8")
    return text


def _json(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)


#: How many keys' values one pass remembers before it forgets them all. The values are a
#: function of the key, so forgetting one only costs the draw again.
_KEY_CACHE_LIMIT = 16384

#: The child rows a summary reads in one call to the child's pass.
_CHILD_CHUNK = 4096

#: How many chunks of one child expose a pass keeps.
_CHUNKS_KEPT = 2


class _ChildRows(Sequence[Any]):
    """The children of one parent row: a run of the child's rows, each read as its own pass writes it."""

    def __init__(self, context: "_Pass", plan: "GeneratorPlan", run: range) -> None:
        self._context = context
        self._plan = plan
        self._run = run

    def __len__(self) -> int:
        return len(self._run)

    def __getitem__(self, index: Any) -> Any:
        if not isinstance(index, int):
            raise TypeError("the children of a row are read one at a time")
        return self._context.child(self._plan, self._run[index])

    def __iter__(self) -> Iterator[Any]:
        # The same rows as indexing yields, in order, without the per-row index check.
        child = self._context.child
        plan = self._plan
        for row in self._run:
            yield child(plan, row)


class _Pass:
    """What one :func:`apply_rules` call needs for dependencies: the run root and a small memo."""

    def __init__(
        self,
        plan: "GeneratorPlan",
        root: Optional["SeedTreeRoot"],
        tally: Optional[DatesTally] = None,
    ) -> None:
        self.plan = plan
        self.root = root
        #: What each row of a date fact came to, when the caller counts (ADR 0024 section 7).
        self.tally = tally
        self.memo: Dict[Tuple[str, str, str], Any] = {}
        #: The parent row each key of a dependency drew for a foreign key, as :attr:`memo` keeps values.
        self._named: Dict[Tuple[str, str, str], Optional[int]] = {}
        #: The key of each dependency for the row being set, which its columns share, and
        #: which of its ``to`` columns are NULL in the row when it draws them per row.
        self.row_keys: Dict[str, str] = {}
        self.row_nulls: Dict[str, Tuple[bool, ...]] = {}
        self._reader: Any = None
        self._indexes: Dict[Tuple[str, str], Dict[str, int]] = {}
        #: The whole expose, for a pass that applies windows over siblings (:func:`apply_rules_whole`).
        self.table: Optional[_Table] = None
        #: The last chunks of rows read of each summed child expose, the latest first: the first and
        #: end row of each and its rows. Two are kept, so that the rules of a parent whose children
        #: run across the end of one chunk read both again without making either again.
        self._chunks: Dict[str, List[Tuple[int, int, Tuple[Tuple[Any, ...], ...]]]] = {}
        #: The rows ``[start, stop)`` of this pass's own expose the call sets, when the caller says so
        #: (:func:`_apply_by_rows`), and the run of child rows of each summed child expose that
        #: those rows name, so that no chunk of child rows reaches past what the call reads.
        self.span: Optional[Tuple[int, int]] = None
        self._child_spans: Dict[str, Tuple[int, int]] = {}
        self._spanned: Set[Tuple[str, str]] = set()
        #: The rows this pass has finished, by row, for the previous version of the next row.
        self.finished: Dict[int, Tuple[Any, ...]] = {}
        #: The child rows each summary of the row last asked for reads, so that the rules of one
        #: row that summarise the same children lay them out once (the layout is a function of
        #: the row alone).
        self._children_row = -1
        self._children_held: Dict[Tuple[str, str], "_ChildRows"] = {}
        self._child_plans: Optional[Dict[Tuple[str, str], "GeneratorPlan"]] = None

    def reader(self) -> Any:
        if self._reader is None:
            from flux_engine.generator.relations import RelationReader

            self._reader = RelationReader(_run_root(self))
            # The history a rule's ``previous`` walks may keep to its parent's lifetime, whose
            # layout reads the parents through this plan's own foreign key (ADR 0017).
            self._reader.know(self.plan)
        return self._reader

    def own_null(self, column_plan: "ColumnPlan", row: int) -> bool:
        """The null draw *column_plan*'s own cell makes first at *row*, on its own stream."""
        from flux_engine.core.rng import bernoulli, kernel_context

        null_fraction = column_plan.statistics.null_fraction
        assert null_fraction is not None  # only a column that declares one keeps its NULLs
        stream = (
            self.reader()
            .streams(self.plan.sim_id, self.plan.expose.expose_id)
            .stream_at(row, column_plan.column.name)
        )
        with localcontext(kernel_context()):
            return bernoulli(stream, null_fraction)

    def follow(
        self, plan: "GeneratorPlan", row: int, values: Sequence[Any], relationship: str
    ) -> Optional[_Followed]:
        """The row *relationship* names at *row* of *plan*, whose values are *values*, or ``None``.

        The parent row is the one the key picked (ADR 0022 section 2), and the row is made by
        the plan of the expose it belongs to, which the reading plan carries in ``reads``. A link
        with an as-of entry reads the version of the picked row's entity valid on the row's date.
        """
        reader = self.reader()
        parent = self._named_row(plan, row, values, relationship)
        if parent is None:
            return None
        target = self._target(plan, relationship)
        index = self._index_of(target)
        date_column = plan.rules.asof_date(relationship) if plan.rules is not None else None
        if date_column is not None:
            # An as-of link reads the version of the picked row's entity valid on this row's date
            # (ADR 0017 section 8); a row that has no date, or an entity no version on it, reaches none.
            moment = values[self._index_of(plan)[date_column]]
            parent = None if moment is None else reader.asof_row(target, parent, moment)
            if parent is None:
                return None
        return _Followed(self, target, parent, reader.final_row(target, parent), index)

    def _named_row(
        self, plan: "GeneratorPlan", row: int, values: Sequence[Any], relationship: str
    ) -> Optional[int]:
        """The row *relationship*'s key names at *row*, or ``None`` for a NULL key.

        The relationship's own pick, but for a key a dependency sets: that is the row the dependency
        draws for the values it depends on, on the stream the key was drawn on. A row with a NULL
        among them is not covered, and keeps its own pick (EXPR-SPEC-2 section 8).
        """
        step = self._dependency_of(plan, relationship)
        if step is not None and values[step.position] is not None:
            named = self._drawn_row(plan, step, values)
            if named is not None:
                return named
        return self.reader().parent_row(plan, relationship, row, values)

    def _dependency_of(self, plan: "GeneratorPlan", relationship: str) -> Optional[_Step]:
        """The step that sets *relationship*'s key from a dependency, or ``None`` for any other key."""
        from flux_engine.generator.relations import _foreign_driver

        driver = _foreign_driver(plan, relationship)
        if driver is None or not driver.by_dependency:
            return None
        assert plan.rules is not None  # relate_plans marks a key one of its dependencies sets
        return next(
            step
            for step in plan.rules._compiled(plan).steps
            if isinstance(step, _Step) and step.column == driver.from_columns[0]
        )

    def _drawn_row(
        self, plan: "GeneratorPlan", step: _Step, values: Sequence[Any]
    ) -> Optional[int]:
        """The parent row *step*'s dependency draws for *values*, or ``None`` with a NULL among its sources."""
        from flux_engine.generator.paths import dependency_stream

        dependency = step.dependency
        assert dependency is not None and dependency.driver is not None
        sources = [values[position] for position in dependency.positions]
        if any(value is None for value in sources):
            return None
        key = key_text(dependency.kinds, sources)
        memo_key = (dependency.reference, key, step.column)
        if memo_key not in self._named:
            if len(self._named) >= _KEY_CACHE_LIMIT:
                self._named.clear()
            stream = dependency_stream(
                _run_root(self), plan.sim_id, dependency.reference, key, step.column
            )
            self._named[memo_key] = self.reader().row_on_stream(
                step.plan, dependency.driver, stream, skip_null=dependency.null_rows is not None
            )
        return self._named[memo_key]

    def named_ahead(self, relationship: str, cells: Sequence[Sequence[Any]]) -> List[int]:
        """The rows a dependency-set *relationship* names from *cells*, rows no rule has set yet.

        None when a rule or a conditional link sets a source: its cell is not the value the key is drawn for.
        """
        step, rules = self._dependency_of(self.plan, relationship), self.plan.rules
        assert step is not None and step.dependency is not None and rules is not None
        ruled = rules.determined | {name for link in rules.links for name in link.columns}
        if ruled & set(step.dependency.rule.from_columns):
            return []
        found = {self._drawn_row(self.plan, step, row) for row in cells}
        return sorted(row for row in found if row is not None)

    def previous(self, plan: "GeneratorPlan", row: int) -> Optional[_Followed]:
        """The previous version of row *row* of *plan*, or ``None`` on its entity's first version.

        Row ``i - 1`` is the previous version of row ``i`` unless ``i`` opens its entity's chain
        (ADR 0017 section 7), and it is read as its own pass writes it, its rules included. A row
        this pass has finished is held; any other is made from its entity's first row up, one
        row at a time, so that a long chain does not nest.
        """
        from flux_engine.generator.relations import history_pick_of, owner_of

        pick = history_pick_of(plan)
        assert pick is not None, "a rule that reads previous is planned on a history's emit"
        reader = self.reader()
        owner = owner_of(plan)
        first = reader.first_row_of(owner, pick, row)
        if row == first:
            return None
        values = self.finished.get(row - 1) if plan is self.plan else None
        if values is None:
            for earlier in range(first, row - 1):
                reader.final_row(plan, earlier)
            values = reader.final_row(plan, row - 1)
        return _Followed(self, plan, row - 1, values, self._index_of(plan))

    def _index_of(self, plan: "GeneratorPlan") -> Dict[str, int]:
        """The position of each column in *plan*'s rows."""
        found = self._indexes.get((plan.sim_id, plan.expose.expose_id))
        if found is None:
            found = {column_plan.column.name: i for i, column_plan in enumerate(plan.columns)}
            self._indexes[(plan.sim_id, plan.expose.expose_id)] = found
        return found

    def children(self, row: int, expose: str, relationship: str) -> "_ChildRows":
        """The rows of *expose* that name row *row* of this pass's plan through *relationship*.

        The plan carries the plan of each child it summarises (``sums``); the layout is worked out
        through that plan's own foreign key, as the child's pass does (ADR 0016 section 5).
        """
        if row != self._children_row:
            self._children_row = row
            self._children_held = {}
        held = self._children_held.get((expose, relationship))
        if held is not None:
            return held
        plans = self._child_plans
        if plans is None:
            plans = {}
            for source, via, plan in self.plan.sums:
                plans.setdefault((source, via), plan)  # the first plan that matches is the one read
            self._child_plans = plans
        child = plans.get((expose, relationship))
        if child is None:  # pragma: no cover - relate_plans attaches every plan a summary reads
            raise KeyError((expose, relationship))
        held = _ChildRows(self, child, self.reader().children_of(child, relationship, row))
        self._children_held[(expose, relationship)] = held
        if self.span is not None and (expose, relationship) not in self._spanned:
            self._spanned.add((expose, relationship))
            self._note_span(child, relationship)
        return held

    def _note_span(self, child: "GeneratorPlan", relationship: str) -> None:
        """Take the child rows of the rows this call sets into the span of *child*'s chunks.

        The child rows of a run of parent rows are one run of rows (ADR 0016), so the chunks of
        child rows a call reads stop where its own parents' children stop. A row outside the span
        is still read, in a chunk that reaches it, so the span only decides how much is made.
        """
        assert self.span is not None
        first, last = self.span[0], self.span[1] - 1
        if last < first:
            return
        reader = self.reader()
        low = reader.children_of(child, relationship, first).start
        high = reader.children_of(child, relationship, last).stop
        known = self._child_spans.get(child.expose.expose_id)
        if known is not None:
            low, high = min(low, known[0]), max(high, known[1])
        self._child_spans[child.expose.expose_id] = (low, high)

    def child(self, plan: "GeneratorPlan", row: int) -> _Followed:
        """Row *row* of the child *plan*, as its own pass writes it, read a chunk of rows at a time."""
        kept = self._chunks.setdefault(plan.expose.expose_id, [])
        for held in kept:
            if held[0] <= row < held[1]:
                break
        else:
            from flux_engine.generator import rows as _rows

            start = row - row % _CHILD_CHUNK
            stop = min(start + _CHILD_CHUNK, plan.rows)
            span = self._child_spans.get(plan.expose.expose_id)
            if span is not None:
                # What this call's parents name, and the row asked for, whatever the span says.
                start = min(max(start, span[0]), row)
                stop = max(min(stop, span[1]), row + 1)
            held = (start, stop, _rows.generate_row_slice(plan, start, stop, root=_run_root(self)))
            kept.insert(0, held)
            del kept[_CHUNKS_KEPT:]
        return _Followed(self, plan, row, held[2][row - held[0]], self._index_of(plan))

    def _target(self, plan: "GeneratorPlan", relationship: str) -> "GeneratorPlan":
        """The plan of the expose *relationship* of *plan*'s expose reaches."""
        rules = self.plan.rules
        assert rules is not None
        link = rules.model.exposes[nfc(plan.expose.expose_id)].links[relationship]
        for source in (plan.reads, self.plan.reads):
            for expose_id, reached in source:
                if expose_id == link.target:
                    return reached
        raise KeyError(link.target)  # pragma: no cover - relate_plans attaches every plan read


def _apply_dependency(step: _Step, values: List[Any], context: _Pass, row: int) -> None:
    """Set *step*'s ``to`` column to its key's value, on the rows the dependency covers.

    A dependency that draws its NULLs per row first draws, once for row *row*, whether the row
    is a NULL row and which of its ``to`` columns are NULL there (EXPR-SPEC-2 section 8).
    """
    dependency = step.dependency
    assert dependency is not None
    key = context.row_keys.get(dependency.reference)
    if key is None:
        key_values = [values[position] for position in dependency.positions]
        if any(value is None for value in key_values):
            return  # a NULL in a 'from' column is not covered: the row keeps its own source
        key = key_text(dependency.kinds, key_values)
        context.row_keys[dependency.reference] = key
    skip_null = False
    if dependency.null_rows is not None:
        # The row's NULLs come from its own draw on the dependency's row stream, so a NULL
        # row can hold a NULL in any 'to' column and every other row copies the key's value.
        nulls = context.row_nulls.get(dependency.reference)
        if nulls is None:
            nulls = _row_nulls(dependency, context, row)
            context.row_nulls[dependency.reference] = nulls
        if nulls[dependency.slot]:
            values[step.position] = None
            return
        skip_null = True
    values[step.position] = _dependency_value(step, context, key, skip_null)


def _dependency_value(step: _Step, context: _Pass, key: str, skip_null: bool) -> Any:
    """The value of *step*'s ``to`` column for the key text *key*: one draw per key, remembered."""
    from flux_engine.generator import rows as _rows
    from flux_engine.generator.paths import dependency_stream

    dependency = step.dependency
    assert dependency is not None
    memo_key = (dependency.reference, key, step.column)
    if memo_key in context.memo:
        return context.memo[memo_key]
    stream = dependency_stream(
        _run_root(context), context.plan.sim_id, dependency.reference, key, step.column
    )
    if dependency.driver is not None:
        value = context.reader().foreign_on_stream(
            step.plan, dependency.driver, stream, skip_null=skip_null
        )
    else:
        value = _rows._cell_on_stream(step.plan, stream, skip_null=skip_null)
    if len(context.memo) >= _KEY_CACHE_LIMIT:
        context.memo.clear()
    context.memo[memo_key] = value
    return value


def _run_root(context: _Pass) -> "SeedTreeRoot":
    """The run root a dependency draws its streams from, which a plan with one needs."""
    if context.root is None:
        raise FluxError(
            FLX_2202,
            "a plan with a dependency, a rule that reads through a link or a summary over children "
            "is generated over the run root: pass root=",
        )
    return context.root


def _row_nulls(dependency: _Dependency, context: _Pass, row: int) -> Tuple[bool, ...]:
    """Which of *dependency*'s ``to`` columns are NULL in row *row*, in ``to`` order.

    One stream per row: its first draw says whether the row is a NULL row, at the rule's
    NULL-row share, then one draw per ``to`` column at the column's chance on a NULL row. Every
    draw is taken, so each lands at the same position whatever the others drew.
    """
    from flux_engine.core.rng import bernoulli
    from flux_engine.generator.paths import dependency_row_stream

    assert dependency.null_rows is not None
    stream = dependency_row_stream(
        _run_root(context), context.plan.sim_id, dependency.reference, row
    )
    null_row = bernoulli(stream, dependency.null_rows)
    draws = [bernoulli(stream, given) for given in dependency.null_given]
    return tuple(null_row and drawn for drawn in draws)


def apply_rules(
    plan: "GeneratorPlan",
    rows: Sequence[Tuple[Any, ...]],
    start: int,
    root: Optional["SeedTreeRoot"] = None,
    tally: Optional[DatesTally] = None,
) -> Tuple[Tuple[Any, ...], ...]:
    """*rows*, which are rows *start* onward of *plan*, with every determined column set.

    *root* is the run root a dependency draws its streams from; a plan with none needs no root.
    A *tally* counts what each row of a date fact came to (:func:`new_tally`); a plan whose rows
    are set a window at a time takes none (``FLX-3105`` at plan).

    Under kernel 0.2.0 a slice is set a rule at a time on arrays where the rule allows it
    (:func:`_apply_on_arrays`); anything that path does not take, or meets an error in, is
    set row by row, so what is raised is what the per-row path raises, at the row and rule it
    raises it for. A memo mismatch is no such error: it stops the run.
    """
    if plan.rules is not None and plan.rules.windowed:
        if start != 0 or len(rows) != plan.rows:
            raise ValueError("a plan with a window over siblings is applied to its whole expose")
        return apply_rules_whole(plan, rows, root)
    if plan.counter_based and rows:
        try:
            done = _apply_on_arrays(plan, rows, start, root, tally)
        except MemoKeyMismatch:
            raise  # a defect of the engine, not a reason to take the rows' path
        except Exception:
            done = None
        if done is not None:
            return done
    return _apply_by_rows(plan, rows, start, root, tally)


def apply_rules_at(
    plan: "GeneratorPlan",
    rows: Sequence[Tuple[Any, ...]],
    numbers: Sequence[int],
    root: Optional["SeedTreeRoot"] = None,
) -> Optional[Tuple[Tuple[Any, ...], ...]]:
    """*rows*, the rows of *plan* numbered *numbers*, with every determined column set; or ``None``.

    What :func:`apply_rules` makes for rows that need not lie side by side, set a rule at a time on
    arrays (:func:`_apply_on_arrays`). ``None`` where the array path does not take the rows, or
    meets an error in them (a memo mismatch excepted, which stops the run): the caller sets each
    run of rows that count up by one, as a slice.
    """
    if not plan.counter_based or not rows or (plan.rules is not None and plan.rules.windowed):
        return None
    try:
        return _apply_on_arrays(plan, rows, numbers[0], root, None, numbers)
    except MemoKeyMismatch:
        raise  # a defect of the engine, not a reason to take the rows' path
    except Exception:
        return None


def apply_rules_whole(
    plan: "GeneratorPlan",
    rows: Sequence[Tuple[Any, ...]],
    root: Optional["SeedTreeRoot"] = None,
) -> Tuple[Tuple[Any, ...], ...]:
    """*rows*, every row of *plan*, with every determined column set, a step at a time.

    For an expose whose rules hold a window over siblings (ADR 0022 section 7). Each step is
    applied to every row before the next, in the order the plan sets its columns, so a window
    sees every sibling's final value of each column it reads. The windows are evaluated by the
    expr2 evaluator with one session for the step, over views whose siblings are the rows of the
    whole table that share the partition. A step that is not a window gives each row what
    :func:`_apply_by_rows` gives it: the key a dependency works out is kept per row.
    """
    rules = plan.rules
    assert rules is not None
    compiled = rules._compiled(plan)
    context = _Pass(plan, root)
    values = [list(row) for row in rows]
    table = _Table(rules, compiled.index, values, context)
    context.table = table
    keys: List[Dict[str, str]] = [{} for _ in values]
    nulls: List[Dict[str, Tuple[bool, ...]]] = [{} for _ in values]
    for step in compiled.steps:
        table.begin()
        for row, row_values in enumerate(values):
            if isinstance(step, _LinkStep):
                _apply_link(step, table.views[row], row_values, table.session)
            elif step.dependency is not None:
                context.row_keys, context.row_nulls = keys[row], nulls[row]
                _apply_dependency(step, row_values, context, row)
            else:
                _apply_step(step, table.views[row], row_values, row, table.session)
    return tuple(tuple(row) for row in values)


def _apply_by_rows(
    plan: "GeneratorPlan",
    rows: Sequence[Tuple[Any, ...]],
    start: int,
    root: Optional["SeedTreeRoot"],
    tally: Optional[DatesTally] = None,
) -> Tuple[Tuple[Any, ...], ...]:
    """The rules, a row at a time and exactly: the oracle the array path is held to."""
    rules = plan.rules
    assert rules is not None
    compiled = rules._compiled(plan)
    context = _Pass(plan, root, tally)
    context.span = (start, start + len(rows))
    out: List[Tuple[Any, ...]] = []
    # Imported here: relations imports this module. The parent rows the links reach are made ahead.
    from flux_engine.generator.relations import read_ahead

    for offset, row in enumerate(read_ahead(context, rows, start)):
        values = list(row)
        view = _Values(compiled.index, values, start + offset, context)
        context.row_keys.clear()
        context.row_nulls.clear()
        for step in compiled.steps:
            if isinstance(step, _LinkStep):
                _apply_link(step, view, values)
            elif step.dependency is not None:
                _apply_dependency(step, values, context, start + offset)
            else:
                _apply_step(step, view, values, start + offset)
        out.append(tuple(values))
        if rules.has_previous:
            context.finished[start + offset] = out[-1]
    return tuple(out)


def _apply_on_arrays(
    plan: "GeneratorPlan",
    rows: Sequence[Tuple[Any, ...]],
    start: int,
    root: Optional["SeedTreeRoot"],
    tally: Optional[DatesTally] = None,
    numbers: Optional[Sequence[int]] = None,
) -> Optional[Tuple[Tuple[Any, ...], ...]]:
    """The rules a step at a time over the whole slice, or ``None`` when it is the rows'.

    The rows are numbered *start* onward, or *numbers* where they do not lie side by side. No
    rule reads another row of the expose (a plan with a rule that reads through a link is the
    rows', but for a ``within`` entry, whose parent rows no step of this pass sets), so a
    step set for every row at once leaves each row what setting it row by row would. A ``derive`` whose texts :mod:`~flux_engine.generator.rulearrays`
    evaluates, and whose results fit, is computed on scaled integers; any other ``derive`` is
    set per row, for its step alone. A dependency draws once per distinct key. A dependency that
    draws NULLs per row, or sets a foreign key, takes the whole slice to the per-row path, and so
    does a date within lifetimes that :mod:`~flux_engine.generator.datearrays` does not take.
    What a *tally* counts is added only when every step has been set.
    """
    from flux_engine.generator.datearrays import takes, within_column
    from flux_engine.generator.rulearrays import Evaluator, Unfit

    rules = plan.rules
    assert rules is not None
    if (
        any(
            (rule.paths and rule.within is None)
            or rule.summary
            or rule.duration is not None
            or rule.previous
            or rule.bounds
            or rule.target is not None
            for rule in rules.rules
        )
        or rules.links
    ):
        # a rule that reads a linked row or summarises children, a duration's end (drawn on the
        # row's own stream), a bounds form or a rule with a target (drawn on the rule's stream), a
        # rule reading the previous version or a link a condition clears is the rows'
        return None
    compiled = rules._compiled(plan)
    steps = [step for step in compiled.steps if isinstance(step, _Step)]
    for step in steps:
        dependency = step.dependency
        if dependency is not None and (
            dependency.null_rows is not None or dependency.driver is not None
        ):
            return None
        if step.within is not None and not takes(step, plan):
            return None
    count = len(rows)
    if numbers is None:
        numbers = range(start, start + count)
    cols: List[Sequence[Any]] = list(zip(*rows, strict=True))
    columns = rules.model.exposes[rules.expose_id].columns
    names = {index: name for name, index in compiled.index.items()}
    evaluator = Evaluator(
        count, lambda name: columns[name], lambda name: cols[compiled.index[name]]
    )
    context = _Pass(plan, root)
    keys: Dict[str, List[Optional[str]]] = {}
    counted: List[Dict[Tuple[str, str], int]] = []
    for step in steps:
        if step.dependency is not None:
            cols[step.position] = _dependency_column(step, cols, context, keys)
        elif step.within is not None:
            try:
                cols[step.position], found = within_column(
                    step, cols, compiled.index, numbers, context
                )
            except Unfit:
                return None
            counted.append(found)
        else:
            try:
                column = _derive_column(step, cols, evaluator, start)
            except Unfit:
                column = None
            if column is None:
                column = _derive_by_rows(step, compiled.index, cols, numbers)
            cols[step.position] = column
        evaluator.forget(names[step.position])
    made = tuple(zip(*cols, strict=True))
    if tally is not None:
        for found in counted:
            for (fact, outcome), rows_counted in found.items():
                tally.add_many(fact, outcome, rows_counted)
    return made


def _derive_column(
    step: _Step, cols: Sequence[Sequence[Any]], evaluator: Any, start: int
) -> Optional[List[Any]]:
    """*step*'s column on scaled integers, or ``None`` when its rules are not evaluated so.

    Raises :class:`~flux_engine.generator.rulearrays.Unfit` for a rule or a result the array
    evaluator does not take, which leaves the step to the rows.
    """
    from flux_engine.generator.rulearrays import NULL, Num, Unfit, units_to_decimals

    target = step.column_type
    if target.kind is not Kind.NUMBER or target.scale is None or target.is_float:
        raise Unfit("a derive target that is not a decimal or an integer")
    if any(item.value is None for item in step.items):
        raise Unfit("a difference rule is evaluated per row")
    count = evaluator.rows
    out: List[Any] = list(cols[step.position])
    decided = np.zeros(count, dtype=bool)
    for item in step.items:
        if decided.all():
            break
        covered = ~decided
        if item.when is not None:
            covered = covered & evaluator.predicate(item.when.parsed.tree)
        if not covered.any():
            continue
        assert item.value is not None
        result = evaluator.value(item.value.parsed.tree)
        positions = np.flatnonzero(covered)
        if not isinstance(result, Num):
            if result is not NULL:
                raise Unfit("a derive whose value is not a number")
            for position in positions.tolist():
                out[position] = None
            decided |= covered
            continue
        units, scale = result.units[positions], result.scale
        present = np.ones(positions.shape[0], dtype=bool)
        if result.valid is not None:
            present = result.valid[positions]
        units = units[present]
        if scale > target.scale:
            factor = 10 ** (scale - target.scale)
            if factor > 10**18 or bool((units % factor != 0).any()):
                raise Unfit("more decimal places than the column's scale")
            units = units // factor
        elif scale < target.scale:
            factor = 10 ** (target.scale - scale)
            if units.size and max(abs(int(units.min())), abs(int(units.max()))) * factor > (
                (1 << 63) - 1
            ):
                raise Unfit("a value outside int64 at the column's scale")
            units = units * factor
        if units.size:
            low, high = int(units.min()), int(units.max())  # Python ints: no wrap
            if target.precision is not None and max(abs(low), abs(high)) >= 10**target.precision:
                raise Unfit("a value past the column's precision")
            if target.integer_range is not None and not (
                target.integer_range[0] <= low and high <= target.integer_range[1]
            ):
                raise Unfit("a value outside the column's integer range")
        if target.integer_range is not None:
            written: List[Any] = units.tolist()
        else:
            written = units_to_decimals(units.tolist(), target.scale)
        slots = iter(written)
        for position, here in zip(positions.tolist(), present.tolist(), strict=True):
            out[position] = next(slots) if here else None
        decided |= covered
    return out


def _derive_by_rows(
    step: _Step, index: Mapping[str, int], cols: Sequence[Sequence[Any]], numbers: Sequence[int]
) -> List[Any]:
    """*step*'s column set row by row, exactly: the per-row path's own function, for one step."""
    column = list(cols[step.position])
    for offset, row in enumerate(zip(*cols, strict=True)):
        values = list(row)
        _apply_step(step, _Values(index, values, numbers[offset]), values, numbers[offset])
        column[offset] = values[step.position]
    return column


def _dependency_column(
    step: _Step,
    cols: Sequence[Sequence[Any]],
    context: _Pass,
    keys: Dict[str, List[Optional[str]]],
) -> List[Any]:
    """A dependency's ``to`` column: each row's key's value, drawn once per distinct key.

    A row whose ``from`` columns hold a NULL is not covered and keeps its own value. The key
    of a row is worked out at the dependency's first step and shared by its other ``to``
    columns, as the per-row path shares it.
    """
    dependency = step.dependency
    assert dependency is not None
    reference = dependency.reference
    column = list(cols[step.position])
    sources = [cols[position] for position in dependency.positions]
    known = keys.get(reference)
    if known is None:
        known = keys[reference] = [None] * len(column)
        pending: Sequence[int] = range(len(column))
    else:
        pending = [i for i, key in enumerate(known) if key is None]
    texts: Dict[Tuple[Any, ...], Optional[str]] = {}
    for i in pending:
        point = tuple(source[i] for source in sources)
        if point not in texts:
            texts[point] = (
                None if any(value is None for value in point) else key_text(dependency.kinds, point)
            )
        known[i] = texts[point]
    drawn: Dict[str, Any] = {}
    for i, key in enumerate(known):
        if key is None:
            continue
        if key not in drawn:
            drawn[key] = _dependency_value(step, context, key, False)
        column[i] = drawn[key]
    return column
