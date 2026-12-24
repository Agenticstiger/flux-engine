# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""FLUX settings for a contract's rules, read from a profile's statistics over joined rows.

A profile of format 1-8-0 may publish, for a relationship, the share of its joined rows that
violate a contract rule (``rules``) and the histogram of a difference or a ratio of a child column
and a parent column (``expressions``). They are released without noise, so they are read only when
the document names ``joinedRows`` in ``withoutNoise`` (PROFILE-SPEC section 3a); the profile
reader refuses them otherwise.

Under an emit's ``invariants`` (the block a rule's FLUX settings are read from, EXPR-SPEC-2
section 1) :func:`plan_relationship_settings` writes:

* ``target`` for a rule share: the percent of joined rows that violate the rule, when the rule has
  a ``percent`` band of positive width and the percent lies strictly inside it (EXPR-SPEC-2
  section 7). Outside the band, or with no such band, nothing is written and the engine takes the
  middle of the band.
* ``generates`` and ``distribution`` for an expression: when exactly one ``check`` of the child
  expose is of bounds form (one or two comparisons of a column ``c`` with expressions that do not
  read ``c``, joined by AND), bounds the expression's column, and reads the expression's parent
  column through the relationship (EXPR-SPEC-2 section 6, the bounds draw over a relationship).
  The published bins and counts become the draw's ``bins`` and ``binWeights``.

A setting the bundle already holds is never replaced. Each statistic that was placed is reported as
read, and each that was not, with the reason, so that the ledger leaves it unused and ``--strict``
says so.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_EVEN, Decimal
from fractions import Fraction
from typing import Any, Dict, FrozenSet, List, Mapping, NamedTuple, Optional, Sequence, Set, Tuple

from flux_engine.author.derived import _invariants
from flux_engine.author.derived_dates import _schema_entry
from flux_engine.expr2.ast import Column, Compare, Node, quote_name
from flux_engine.expr2.errors import Expr2Error
from flux_engine.expr2.parser import Side, parse
from flux_engine.expr2.rules import subtrees
from flux_engine.expr2.types import Kind, column_type
from flux_engine.generator.rules import Band, _bounds_leaves
from flux_engine.seam.keys import ContractKeys, Relationship
from flux_stats.definitions import LEVEL_HISTOGRAM, MARGINAL_HISTOGRAM

__all__ = [
    "RelationshipSettings",
    "RuleSetting",
    "Tie",
    "plan_relationship_settings",
]

#: The name a document gives the choice to release joined-row statistics without noise.
JOINED_ROWS = "joinedRows"

_FREE = "F"
_DAY_MILLISECONDS = 86_400_000
_PERCENT_PLACES = Decimal("0.0001")

#: A pointer into the profile, with how it was used or why it was not.
_Note = Tuple[Tuple[str, ...], str]

#: A setting of a rule of an emit: the emit's expose id, the rule's id and the setting's key.
RuleSetting = Tuple[str, str, str]

#: A number a setting wrote: its position below the namespace, and the profile pointer and note
#: of the statistic it was read from.
_Number = Tuple[Tuple[str, ...], Tuple[str, ...], str]


class Tie(NamedTuple):
    """How a ``given`` or a copula ties a column to another one."""

    #: In words, after the column's name.
    how: str
    #: Whether the other one is a column of a linked row, which leaves a rule without violations its draw.
    linked: bool


@dataclass
class RelationshipSettings:
    """What the joined-row statistics of a profile made of the bundle's rule settings."""

    #: The settings to write, by the emit's expose id and the rule's id.
    settings: Dict[str, Dict[str, Dict[str, Any]]] = field(default_factory=dict)
    #: The statistics that were placed, each with what it set.
    used: List[_Note] = field(default_factory=list)
    #: The statistics that were not, each with why.
    unused: List[_Note] = field(default_factory=list)

    #: The statistics a rule could draw a column from, with the column, in the profile's order: one that is
    #: held back, or that another statistic of the column comes before, is among them.
    candidates: List[Tuple[Tuple[str, ...], str]] = field(default_factory=list)

    #: The statistic each setting was read from, by the emit's expose id, the rule's id and the key.
    origins: Dict[RuleSetting, Tuple[Tuple[str, ...], str]] = field(default_factory=dict)

    def merge_into(self, emits: Mapping[str, Any]) -> Set[RuleSetting]:
        """Write the settings under each emit's ``invariants``, never replacing one already there.

        Returns the settings it wrote: one the emit already held is kept, and is not among them.
        """
        wrote: Set[RuleSetting] = set()
        for expose_id, rules in self.settings.items():
            emit = emits.get(expose_id)
            if not isinstance(emit, dict):
                continue
            held = emit.setdefault("invariants", {})
            for rule, setting in rules.items():
                kept = held.setdefault(rule, {})
                for key, value in setting.items():
                    if key not in kept:
                        kept[key] = value
                        wrote.add((expose_id, rule, key))
        return wrote

    def drawn(self, wrote: Set[RuleSetting]) -> FrozenSet[Tuple[str, str]]:
        """Each column a setting in *wrote* has a rule draw, by expose id."""
        return frozenset(
            (expose, str(self.settings[expose][rule]["generates"]))
            for expose, rule, key in wrote
            if key == "generates"
        )

    def generated(self, expose_id: str, wrote: Set[RuleSetting]) -> Set[str]:
        """The columns of *expose_id* that a setting in *wrote* has a rule draw."""
        return {
            str(self.settings[expose][rule]["generates"])
            for expose, rule, key in wrote
            if expose == expose_id and key == "generates"
        }

    def written_numbers(self, wrote: Set[RuleSetting]) -> List[_Number]:
        """What each number of the settings in *wrote* rests on, for the parameter register.

        Each is the number's position below the emit's namespace (``emits``, the expose id,
        ``invariants``, the rule and the setting, with a list position as text), the profile
        statistic it was read from and a note of how. A rule's ``target`` is one number, and a
        draw's ``bins`` and ``binWeights`` one for each of their entries.
        """
        found: List[_Number] = []
        for expose_id, rule, key in sorted(wrote):
            origin = self.origins.get((expose_id, rule, key))
            value = self.settings.get(expose_id, {}).get(rule, {}).get(key)
            if origin is None:
                continue
            place = ("emits", expose_id, "invariants", rule, key)
            if key == "target":
                found.append((place, *origin))
            elif key == "distribution" and isinstance(value, Mapping):
                for member in ("bins", "binWeights"):
                    for index in range(len(value.get(member) or ())):
                        found.append((place + (member, str(index)), *origin))
        return found

    def _put(
        self,
        expose_id: str,
        rule: str,
        origin: Tuple[Tuple[str, ...], str],
        **setting: Any,
    ) -> None:
        """Plan *setting* for the rule, read from the statistic and for the reason in *origin*."""
        self.settings.setdefault(expose_id, {}).setdefault(rule, {}).update(setting)
        for key in setting:
            self.origins[(expose_id, rule, key)] = origin


def plan_relationship_settings(
    contract: Mapping[str, Any],
    profile: Mapping[str, Any],
    keys: Optional[ContractKeys],
    written: FrozenSet[str],
    held: Optional[Mapping[str, Any]] = None,
    laid_out: Optional[Mapping[str, Mapping[str, str]]] = None,
    tied: Optional[Mapping[str, Mapping[str, Tie]]] = None,
    held_back: Optional[Mapping[Tuple[str, ...], str]] = None,
) -> RelationshipSettings:
    """The settings the joined-row statistics of *profile* give the rules of *contract*.

    *written* are the exposes the bundle writes a generator emit for, and *held* the ``invariants``
    blocks the bundle already has, by expose id: a setting there is kept. *laid_out* is the columns
    each written history sets, by expose id, with the role of each: no rule may generate one. *tied* is the
    columns of each expose that a ``given`` or a copula ties to another one, with how, and *held_back* the
    statistics no rule draws a column from, by their pointers, each with why. Nothing is
    planned unless the document names ``joinedRows`` in ``withoutNoise``.
    """
    plan = RelationshipSettings()
    chosen = profile.get("withoutNoise")
    if keys is None or not isinstance(chosen, list) or JOINED_ROWS not in chosen:
        return plan
    exposes = _exposes_by_id(contract)
    already = held or {}
    claimed: Set[Tuple[str, str]] = set()
    found = profile.get("relationships")
    for index, entry in enumerate(found if isinstance(found, list) else ()):
        if not isinstance(entry, Mapping) or not (entry.get("rules") or entry.get("expressions")):
            continue
        relationship = _relationship_of(entry, keys)
        child = relationship.source if relationship is not None else None
        parent = relationship.target if relationship is not None else None
        place = ("relationships", str(index))
        if relationship is None or child not in written or parent not in written:
            if relationship is None:
                _leave_all(plan, place, entry, _NO_RELATIONSHIP)
            continue
        expose = exposes.get(child)
        context = _Context(
            plan,
            str(child),
            relationship,
            expose or {},
            already,
            claimed,
            exposes.get(parent) or {},
            (laid_out or {}).get(str(child), {}),
            (tied or {}).get(str(child), {}),
            held_back or {},
        )
        # Expressions first: a check generates only once a setting names its column, and a
        # target is for a rule that generates.
        for position, expression in enumerate(_listed(entry.get("expressions"))):
            _place_expression(context, place + ("expressions", str(position)), expression)
        for position, rule in enumerate(_listed(entry.get("rules"))):
            _place_rule(context, place + ("rules", str(position)), rule)
    return plan


_NO_RELATIONSHIP = (
    "the contract declares no relationship of this name between these two tables, so no rule "
    "of it takes a setting from this statistic"
)


@dataclass
class _Context:
    """One relationship of the profile, as the contract's child expose declares it."""

    plan: RelationshipSettings
    expose_id: str
    relationship: Relationship
    expose: Mapping[str, Any]
    held: Mapping[str, Any]
    claimed: Set[Tuple[str, str]]
    #: The relationship's parent expose, whose column types the draw's form reads.
    parent: Mapping[str, Any] = field(default_factory=dict)
    #: The columns the child's written history sets, each with its role there.
    laid_out: Mapping[str, str] = field(default_factory=dict)
    #: The columns a ``given`` or a copula ties to another one, each with how.
    tied: Mapping[str, Tie] = field(default_factory=dict)
    #: The statistics no rule draws a column from, by their pointers, each with why.
    held_back: Mapping[Tuple[str, ...], str] = field(default_factory=dict)

    def holds(self, rule: str, key: str) -> bool:
        block = self.held.get(self.expose_id)
        setting = block.get(rule) if isinstance(block, Mapping) else None
        return isinstance(setting, Mapping) and key in setting

    def generates(self, rule: str, invariant: Mapping[str, Any]) -> bool:
        """Whether the rule generates its column: a ``derive`` with ``expr``, or a check named one."""
        if "derive" in invariant:
            return "expr" in invariant
        planned = self.plan.settings.get(self.expose_id, {}).get(rule, {})
        return self.holds(rule, "generates") or "generates" in planned

    def unused(self, tokens: Tuple[str, ...], why: str) -> None:
        self.plan.unused.append((tokens, why))


def _listed(found: Any) -> List[Mapping[str, Any]]:
    return [
        item for item in (found if isinstance(found, list) else ()) if isinstance(item, Mapping)
    ]


def _exposes_by_id(contract: Mapping[str, Any]) -> Dict[str, Mapping[str, Any]]:
    found = contract.get("exposes")
    return {
        str(item.get("exposeId")): item
        for item in (found if isinstance(found, list) else ())
        if isinstance(item, Mapping)
    }


def _relationship_of(entry: Mapping[str, Any], keys: ContractKeys) -> Optional[Relationship]:
    """The contract's relationship the profile entry names, over the same two tables."""
    name = entry.get("name")
    parent, child = entry.get("parent"), entry.get("child")
    if (
        not isinstance(name, str)
        or not isinstance(parent, Mapping)
        or not isinstance(child, Mapping)
    ):
        return None
    for relationship in keys.expose(str(child.get("table"))).relationships:
        if (
            relationship.name == name
            and relationship.source == child.get("table")
            and relationship.target == parent.get("table")
        ):
            return relationship
    return None


def _leave_all(
    plan: RelationshipSettings, place: Tuple[str, ...], entry: Mapping[str, Any], why: str
) -> None:
    for key in ("rules", "expressions"):
        for position, item in enumerate(_listed(entry.get(key))):
            for number in range(len(_listed(item.get("statistics")))):
                plan.unused.append((place + (key, str(position), "statistics", str(number)), why))


# -- rule shares -------------------------------------------------------------------------------


def _published(statistic: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
    """The one published, ungrouped group of *statistic*, or ``None``."""
    groups = statistic.get("groups")
    if not isinstance(groups, list) or len(groups) != 1 or not isinstance(groups[0], Mapping):
        return None
    group = groups[0]
    return group if group.get("status") == _FREE and group.get("group", "") == "" else None


def _whole_numbers(found: Any) -> Optional[List[int]]:
    if not isinstance(found, list):
        return None
    try:
        counts = [int(str(each)) for each in found]
    except ValueError:
        return None
    return counts if all(count >= 0 for count in counts) else None


def _place_rule(context: _Context, place: Tuple[str, ...], rule: Mapping[str, Any]) -> None:
    statistics = _listed(rule.get("statistics"))
    rule_id = rule.get("rule")
    for number, statistic in enumerate(statistics):
        tokens = place + ("statistics", str(number))
        if statistic.get("definition") != LEVEL_HISTOGRAM.identifier:
            continue
        group = _published(statistic)
        counts = _whole_numbers(group.get("levelCounts")) if group is not None else None
        if counts is None:
            continue  # withheld: the ledger says so
        why = _rule_target(context, rule_id, counts, tokens)
        if why is not None:
            context.unused(tokens, why)


def _rule_target(
    context: _Context, rule_id: Any, counts: Sequence[int], tokens: Tuple[str, ...]
) -> Optional[str]:
    """Write the rule's ``target``; the reason it was not, or ``None`` when it was."""
    invariant = _invariant(context.expose, rule_id)
    if invariant is None:
        return (
            f"the child expose declares no invariant {rule_id!r}, so there is no rule whose "
            "target this share could set"
        )
    try:
        band = Band.read(invariant, "invariant")
    except ValueError:
        band = None
    interior = _interior(band)
    if band is None or interior is None:
        return (
            "the rule has no percent band of positive width, so it takes no target and the "
            "engine's draw needs none"
        )
    if len(counts) != 2 or sum(counts) <= 0:
        return "the share counts no joined row"
    rule = str(rule_id)
    if not context.generates(rule, invariant):
        return (
            "the rule generates no column (a check that no setting names a column for), so a "
            "target would set nothing"
        )
    if context.holds(rule, "target"):
        return "the bundle already holds a target for this rule, and it is kept"
    if (context.expose_id, rule, "target") in context.plan.origins:
        return "another statistic already sets the target of this rule"
    share = (Decimal(counts[0]) * 100 / Decimal(sum(counts))).quantize(
        _PERCENT_PLACES, rounding=ROUND_HALF_EVEN
    )
    low, high = interior
    if not low < share < high:
        return (
            f"the share of joined rows that violate the rule, {_plain(share)} percent, is not "
            f"strictly inside the rule's band, so the engine takes the middle of the band"
        )
    note = f"the percent of joined rows that violate rule {rule} is its target ({_plain(share)})"
    context.plan._put(context.expose_id, rule, (tokens, note), target=_plain(share))
    context.plan.used.append((tokens, note))
    return None


def _allows_violations(expose: Mapping[str, Any], rule_id: str) -> bool:
    """Whether a run violates the rule at a target: it has a ``percent`` band of positive width."""
    try:
        return _interior(Band.read(_invariant(expose, rule_id) or {}, "invariant")) is not None
    except ValueError:
        return False


def _interior(band: Optional[Band]) -> Optional[Tuple[Decimal, Decimal]]:
    """The open interval of violating percents a ``percent`` band of positive width allows."""
    if band is None or not band.needs_a_target():
        return None
    low, high = band.violation_range()
    return (low, high) if low < high else None


def _plain(number: Decimal) -> str:
    """A decimal without an exponent and without trailing zeros."""
    text = format(number.normalize(), "f")
    return text


def _invariant(expose: Mapping[str, Any], rule_id: Any) -> Optional[Mapping[str, Any]]:
    return next((item for item in _invariants(expose) if item.get("id") == rule_id), None)


# -- expressions -------------------------------------------------------------------------------


def _place_expression(
    context: _Context, place: Tuple[str, ...], expression: Mapping[str, Any]
) -> None:
    written = expression.get("expression")
    form = next(iter(written)) if isinstance(written, Mapping) and len(written) == 1 else None
    operands = written.get(form) if isinstance(written, Mapping) and form is not None else None
    if form not in ("difference", "ratio") or not isinstance(operands, Mapping):
        return
    column, parent = str(operands.get("column")), str(operands.get("parent"))
    for number, statistic in enumerate(_listed(expression.get("statistics"))):
        tokens = place + ("statistics", str(number))
        if statistic.get("definition") != MARGINAL_HISTOGRAM.identifier:
            continue
        group = _published(statistic)
        counts = _whole_numbers(group.get("binCounts")) if group is not None else None
        if counts is None:
            continue  # withheld: the ledger says so
        why = _expression_draw(context, form, column, parent, statistic, counts, tokens)
        if why is not None:
            context.unused(tokens, why)


def _expression_draw(
    context: _Context,
    form: str,
    column: str,
    parent: str,
    statistic: Mapping[str, Any],
    counts: Sequence[int],
    tokens: Tuple[str, ...],
) -> Optional[str]:
    """Write ``generates`` and ``distribution``; the reason they were not, or ``None``."""
    if column in context.laid_out:
        return (
            f"the history of the child expose sets column {column!r} itself, as its "
            f"{context.laid_out[column]}, so no rule draws it"
        )
    relationship = context.relationship.name
    rules = _bounding_rules(context.expose, column, relationship, parent)
    if not rules:
        return (
            f"no check of the child expose is of bounds form, bounds column {column!r} and "
            f"reads {relationship}.{parent}, so no draw takes this distribution"
        )
    if len(rules) > 1:
        return (
            f"{len(rules)} checks of the child expose ({', '.join(sorted(rules))}) bound column "
            f"{column!r} by {relationship}.{parent}, and exactly one is needed"
        )
    rule = rules[0]
    tie = context.tied.get(column)
    if tie is not None and not tie.linked:
        return f"column {column!r} {tie.how}, and a rule draws no such column"
    if tie is not None and _allows_violations(context.expose, rule):
        return (
            f"column {column!r} {tie.how}, and a rule whose band allows violations draws no such "
            "column"
        )
    # The draw reads c - p and c / p over two numbers, and DAYS_BETWEEN(p, c) over two dates
    # (EXPR-SPEC-2 section 6); names are written as the core writes them, quoted where needed.
    child_kind = _kind_of(context.expose, column)
    parent_kind = _kind_of(context.parent, parent)
    linked = f"{quote_name(relationship)}.{quote_name(parent)}"
    days = form == "difference" and child_kind is Kind.DATE and parent_kind is Kind.DATE
    if days:
        of = f"DAYS_BETWEEN({linked}, {quote_name(column)})"
    elif child_kind is Kind.NUMBER and parent_kind is Kind.NUMBER:
        of = f"{quote_name(column)} {'-' if form == 'difference' else '/'} {linked}"
    else:
        return (
            f"the draw reads a difference of two numbers or of two dates, or a ratio of two "
            f"numbers, and this {form} reads a {_kind_name(child_kind)} column and a "
            f"{_kind_name(parent_kind)} parent column"
        )
    edges = _bins(statistic.get("bins"), days=days)
    if edges is None or len(edges) != len(counts) + 1:
        return "the bins are not edges the draw can read" + (
            ", for a date they are whole days in milliseconds" if days else ""
        )
    if not any(counts):
        return "the histogram counts no joined row, so it gives the draw no weight"
    key = (context.expose_id, column)
    if context.holds(rule, "generates") or context.holds(rule, "distribution"):
        return "the bundle already holds a setting that generates this column, and it is kept"
    context.plan.candidates.append((tokens, column))
    if tokens in context.held_back:
        return (
            f"{context.held_back[tokens]}. Unless another statistic draws the column for rule {rule!r}, "
            "nothing makes the rows hold that rule, and `fluxsim verify` fails a run in which more rows "
            "break it than it allows"
        )
    if key in context.claimed:
        return f"another statistic already sets the draw of column {column!r}"
    context.claimed.add(key)
    note = f"its bins and counts are the draw of column {column} under rule {rule}"
    context.plan._put(
        context.expose_id,
        rule,
        (tokens, note),
        generates=column,
        distribution={"of": of, "bins": edges, "binWeights": [str(count) for count in counts]},
    )
    context.plan.used.append((tokens, note))
    return None


def _kind_of(expose: Mapping[str, Any], name: str) -> Optional[Kind]:
    """The kind of a column of *expose*, read from its declared type as the checker reads it."""
    declared = _column_type(expose, name)
    return column_type(declared).kind if declared else None


def _kind_name(kind: Optional[Kind]) -> str:
    return kind.value if kind is not None else "untyped"


def _column_type(expose: Mapping[str, Any], name: str) -> Optional[str]:
    entry = _schema_entry(expose, name)
    kind = entry.get("type") if entry is not None else None
    return kind.upper() if isinstance(kind, str) else None


def _bins(found: Any, *, days: bool) -> Optional[List[str]]:
    """The edges as decimal strings; for dates, milliseconds become whole days."""
    if not isinstance(found, list) or len(found) < 2:
        return None
    edges: List[Fraction] = []
    try:
        for each in found:
            edges.append(Fraction(Decimal(str(each))))
    except (ArithmeticError, ValueError):
        return None
    if any(low >= high for low, high in zip(edges, edges[1:], strict=False)):
        return None
    if days:
        if any(edge % _DAY_MILLISECONDS != 0 for edge in edges):
            return None
        edges = [edge / _DAY_MILLISECONDS for edge in edges]
    return [_edge_text(edge) for edge in edges]


def _edge_text(edge: Fraction) -> str:
    if edge.denominator == 1:
        return str(edge.numerator)
    return _plain(Decimal(edge.numerator) / Decimal(edge.denominator))


def _bounding_rules(
    expose: Mapping[str, Any], column: str, relationship: str, parent: str
) -> List[str]:
    """The ids of the checks of bounds form that bound *column* with bounds reading ``relationship.parent``."""
    rules: List[str] = []
    for item in _invariants(expose):
        if not isinstance(item.get("id"), str):
            continue
        text = item.get("check")
        if not isinstance(text, str):
            continue
        try:
            tree = parse(text, side=Side.CORE).tree
        except Expr2Error:
            continue
        bounds = _bounds_of(tree, column)
        if bounds is not None and _when_reads(item.get("when"), column):
            continue
        if bounds is not None and any(_reads(side, relationship, parent) for side in bounds):
            rules.append(str(item["id"]))
    return rules


def _when_reads(text: Any, column: str) -> bool:
    """Whether a rule's ``when`` reads *column*, which a bounds draw of it cannot be guarded by."""
    if not isinstance(text, str):
        return False
    try:
        return _mentions(parse(text, side=Side.CORE).tree, column)
    except Expr2Error:
        return True


def _bounds_of(tree: Node, column: str) -> Optional[List[Node]]:
    """The bounds of *column* when *tree* is of bounds form on it alone, else ``None``."""
    leaves = _bounds_leaves(tree)
    if leaves is None:
        return None
    bounds: List[Node] = []
    for leaf in leaves:
        assert isinstance(leaf, Compare)
        if _is_own(leaf.left, column) and not _mentions(leaf.right, column):
            bounds.append(leaf.right)
        elif _is_own(leaf.right, column) and not _mentions(leaf.left, column):
            bounds.append(leaf.left)
        else:
            return None
    return bounds


def _is_own(node: Node, column: str) -> bool:
    return isinstance(node, Column) and node.relationship is None and node.name == column


def _mentions(node: Node, column: str) -> bool:
    return _is_own(node, column) or any(_mentions(part, column) for part in subtrees(node))


def _reads(node: Node, relationship: str, column: str) -> bool:
    if isinstance(node, Column) and node.relationship == relationship and node.name == column:
        return True
    return any(_reads(part, relationship, column) for part in subtrees(node))
