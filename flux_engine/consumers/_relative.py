# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The SQL tree walk behind the verify skip rule: which transformed column a question uses absolutely.

:mod:`flux_engine.stages._query_skips` decides which consumer questions ``verify`` does not run
against a profile whose figures were moved (PROFILE-SPEC.md section 5c). The part of that rule that
reads a question's parsed tree lives here, in the consumer-query package, the one place that may
import sqlglot. :func:`absolute_value_of` returns the first transformed column a question names in
a way that is not provably relative, and never a value.
"""

from __future__ import annotations

from typing import List, Optional, Sequence, Tuple, Union

from sqlglot import exp
from sqlglot.optimizer.scope import Scope, build_scope

from flux_engine.consumers.check import CheckedQuery
from flux_engine.consumers.requirements import column_origin
from flux_engine.consumers.schema import BundleSchema
from flux_stats.confidentiality import Confidentiality

__all__ = ["absolute_value_of"]


_CAPS = (exp.Sum, exp.Avg, exp.Min, exp.Max)
_ORDER = (exp.LT, exp.LTE, exp.GT, exp.GTE)


def _is_count(column: exp.Column) -> bool:
    """Whether *column* is only counted: ``COUNT(col)``, ``COUNT(DISTINCT col)`` or ``col IS [NOT] NULL``."""
    parent = column.parent
    if isinstance(parent, exp.Distinct):
        parent = parent.parent
    if isinstance(parent, exp.Count):
        return True
    return isinstance(parent, exp.Is) and isinstance(parent.expression, exp.Null)


def _is_projection(column: exp.Column) -> bool:
    """Whether *column* is a bare item of the select list of the question's own outermost select."""
    parent = column.parent
    if isinstance(parent, exp.Alias):
        parent = parent.parent
    return isinstance(parent, exp.Select) and parent.parent is None


def _kind_family(
    block: Confidentiality, scope: Scope, schema: BundleSchema, node: Optional[exp.Expr]
) -> Optional[Tuple[str, str]]:
    """``(kind, family)`` of the transform of a plain column *node*, or ``None``."""
    if not isinstance(node, exp.Column):
        return None
    origin = column_origin(node, scope, schema)
    found = block.transform_of(*origin) if origin is not None else None
    return (found.kind, found.family) if found is not None else None


def _summed(side: exp.Expr) -> Optional[exp.Expr]:
    """What an aggregate sums, averages or takes an extreme of: a column, or a column kept by one ``WHEN``."""
    while isinstance(side, exp.Paren):
        side = side.this
    if not isinstance(side, _CAPS):
        return None
    inner = side.this
    if isinstance(inner, exp.Case) and len(inner.args.get("ifs") or []) == 1:
        default = inner.args.get("default")
        if default is None or isinstance(default, exp.Null):
            return inner.args["ifs"][0].args.get("true")
    return inner


def _scale_family(
    block: Confidentiality, scope: Scope, schema: BundleSchema, side: exp.Expr
) -> Optional[str]:
    """The family of the ``scale`` column that *side* aggregates, or ``None``."""
    found = _kind_family(block, scope, schema, _summed(side))
    if found is None or found[0] != "scale" or not block.shares_factor(found[1]):
        return None
    return found[1]


def _is_ratio(
    block: Confidentiality, scope: Scope, schema: BundleSchema, column: exp.Column
) -> bool:
    """Whether *column* sits in ``AGG(a) / AGG(b)`` with a and b columns of one ``scale`` family.

    Only a family that says its factor is one shared factor: a factor drawn for each contributor
    moves a sum and an average of a column by different amounts, so the ratio is not the source's.
    """
    node: exp.Expr = column
    while node.parent is not None and not isinstance(node.parent, exp.Div):
        parent = node.parent
        if isinstance(parent, exp.If) and node.arg_key != "true":
            return False
        if isinstance(parent, exp.Case) and node.arg_key != "ifs":
            return False
        if not isinstance(parent, (exp.Paren, exp.Case, exp.If, *_CAPS)):
            return False
        node = parent
    div = node.parent
    if not isinstance(div, exp.Div):
        return False
    left = _scale_family(block, scope, schema, div.this)
    return left is not None and left == _scale_family(block, scope, schema, div.expression)


def _summarised(side: exp.Expr, kind: str) -> Optional[exp.Select]:
    """The select of a subquery *side* that is one summary of one column: ``(SELECT AVG(col) ...)``.

    A ``scale`` column may be set against an average, a sum, an extreme or a quantile, when its
    family says its factor is one shared factor (a factor drawn for each contributor, or a negative
    one, would not keep the order of a summary); a ``shift`` column against an extreme only; any
    other kind (a permutation) against none.
    """
    while isinstance(side, exp.Paren):
        side = side.this
    select = side.this if isinstance(side, exp.Subquery) else None
    if not isinstance(select, exp.Select) or len(select.expressions) != 1:
        return None
    item = select.expressions[0].unalias()
    if kind == "scale":
        allowed: tuple[type[exp.Expr], ...] = (*_CAPS, exp.Quantile)
    elif kind == "shift":
        allowed = (exp.Min, exp.Max)
    else:
        return None  # a permutation keeps no order, so no summary of it is relative
    return select if isinstance(item, allowed) and isinstance(item.this, exp.Column) else None


def _inner_scope(scope: Scope, select: exp.Select) -> Optional[Scope]:
    return next((inner for inner in scope.subquery_scopes if inner.expression is select), None)


def _is_order(
    block: Confidentiality, scope: Scope, schema: BundleSchema, column: exp.Column
) -> bool:
    """Whether *column* takes part in an order comparison with nothing absolute in it.

    Either two columns of one shift family, or a scale (shift) column against a summary of a column
    of its family: ``amount > (SELECT AVG(amount) ...)``, with no literal and no arithmetic.
    """
    parent = column.parent
    summary = _summary_side(column)
    if summary is not None:
        return _summary_is_relative(block, scope, schema, column, summary)
    if not isinstance(parent, _ORDER):
        return False
    mine = _kind_family(block, scope, schema, column)
    other = parent.expression if parent.this is column else parent.this
    if mine is None:
        return False
    if isinstance(other, exp.Column):
        return mine[0] == "shift" and mine == _kind_family(block, scope, schema, other)
    if mine[0] == "scale" and not block.shares_factor(mine[1]):
        return False
    chosen = _summarised(other, mine[0])
    inner = _inner_scope(scope, chosen) if chosen is not None else None
    if chosen is None or inner is None:
        return False
    return mine == _kind_family(block, inner, schema, chosen.expressions[0].unalias().this)


def _summary_side(column: exp.Column) -> Optional[exp.Select]:
    """The select of a summary *column* is the argument of, when that subquery is one side of an order comparison."""
    summary = column.parent
    if not isinstance(summary, (*_CAPS, exp.Quantile)) or summary.this is not column:
        return None
    select = summary.parent.parent if isinstance(summary.parent, exp.Alias) else summary.parent
    if not isinstance(select, exp.Select) or len(select.expressions) != 1:
        return None
    holder = select.parent
    return (
        select if isinstance(holder, exp.Subquery) and isinstance(holder.parent, _ORDER) else None
    )


def _summary_is_relative(
    block: Confidentiality,
    scope: Scope,
    schema: BundleSchema,
    column: exp.Column,
    select: exp.Select,
) -> bool:
    """Whether the summary *column* feeds is set against a plain column of its own family."""
    holder = select.parent
    assert holder is not None and holder.parent is not None
    comparison = holder.parent
    other = comparison.this if comparison.expression is holder else comparison.expression
    outer = scope.parent
    mine = _kind_family(block, scope, schema, column)
    if outer is None or mine is None or not isinstance(other, exp.Column):
        return False
    if mine[0] == "scale" and not block.shares_factor(mine[1]):
        return False
    if _summarised(holder, mine[0]) is not select:
        return False
    return mine == _kind_family(block, outer, schema, other)


def _relative(
    block: Confidentiality, scope: Scope, schema: BundleSchema, column: exp.Column
) -> bool:
    """Whether the way *column* is used asks for nothing absolute: the provably relative forms."""
    return (
        _is_count(column)
        or _is_projection(column)
        or _is_ratio(block, scope, schema, column)
        or _is_order(block, scope, schema, column)
    )


def _source_tables(scope: Scope, column: exp.Column, reads: Sequence[str]) -> List[str]:
    """The tables *column* may be read from: its own table when it names one, then each table read."""
    walker: Optional[Scope] = scope
    source: Union[exp.Table, Scope, None] = None
    while walker is not None and source is None:
        source = walker.sources.get(str(column.table))
        walker = walker.parent
    own = [str(source.name)] if isinstance(source, exp.Table) else []
    return own + list(reads)


def _reference(
    block: Confidentiality,
    scope: Scope,
    schema: BundleSchema,
    column: exp.Column,
    reads: Sequence[str],
) -> Optional[str]:
    """What names *column* as a transformed column used in an absolute way, or ``None``.

    A column that cannot be resolved to one column of one expose is taken to be a transformed column
    of the table it is read from when that table has any (the rule fails closed).
    """
    origin = column_origin(column, scope, schema)
    if origin is not None:
        if block.transform_of(*origin) is None or _relative(block, scope, schema, column):
            return None
        return f"{origin[0]}.{origin[1]}"
    if _is_count(column) or _is_projection(column):
        return None
    transformed = {item.table for item in block.transforms}
    table = next(
        (name for name in _source_tables(scope, column, reads) if name in transformed), None
    )
    return None if table is None else f"of {table}"


def absolute_value_of(
    block: Confidentiality, query: CheckedQuery, schema: BundleSchema
) -> Optional[str]:
    """The transformed column *query* uses in an absolute way (``table.column``), or ``None``."""
    root = build_scope(query.tree)
    if root is None:
        table = next((t.table for t in block.transforms if t.table in query.exposes), None)
        return None if table is None else f"of {table}"
    for scope in root.traverse():
        for node in scope.walk():
            if isinstance(node, exp.Column):
                named = _reference(block, scope, schema, node, query.exposes)
                if named is not None:
                    return named
    return None
