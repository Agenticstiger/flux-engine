---
title: "ADR 0046: days between two date columns"
---

# ADR 0046: a fidelity property can state the days between two date columns

## Status

Accepted 2026-12-18. It builds on [ADR 0009](./0009-flux-stats-distribution.md) (flux-stats and its versions),
[ADR 0012](./0012-a-quantile-is-published-as-the-bin-that-holds-it.md) and
[ADR 0035](./0035-number-columns-are-drawn-through-a-gaussian-copula-of-published-rank-correlations.md), whose scorecard
format `1-5-0` is the pattern for a format named only when a row is present (that kind, unlike this one, never enters
S), and on the profile's `datePairs` (PROFILE-SPEC.md section 3, format `1-3-0`). The text is in
[SEAM-FIDELITY-SPEC.md](../spec/SEAM-FIDELITY-SPEC.md), [PROFILE-SPEC.md](../spec/PROFILE-SPEC.md) section 7 and
[SCORECARD-SPEC.md](../spec/SCORECARD-SPEC.md) (scorecard format `1-7-0`).

## Context

A twin's rows carry how long things take: the days from an order to its delivery, from a sign-up to a first
purchase. A profile has published that for a long time: a table's `datePairs` hold a histogram and a quantile of the
whole days from one timestamp column to another, and `init` draws dates from them. The fidelity check cannot say
whether the synthetic rows keep them. Its property kinds (`mean`, `marginalHistogram`, `support`, `correlation`,
`quantile`, `levelHistogram`, `rankCorrelation`) each read one column, or one pair of number columns as a
correlation; none reads the days between two date columns. So a gap that drifts goes unnoticed by `verify` and by
the committed-state check, while every column's own marginal still passes.

The engine already bins one difference of two timestamps: a relationship's `expressions` entry with `difference`
(SEAM-FIDELITY-SPEC section 2), in milliseconds, between a child's column and its parent's. It reads two tables
through a link, in the unit of the column, and is a property of the relationship, so it does not serve a pair of
columns of one row, in days. This kind does not reuse it for that reason.

Two other families that were named for the statistic S are already expressible, so they need no new kind:

- **Transitions.** A row that records a move from one state to another is a count table of two categorical
  columns, which `levelHistogram` with `groupBy` states (`column` is the state it moves to, `groupBy` the state it
  moves from). One emit is one kind of object, so the table is a transition count per object kind. The profile
  publishes the same shape for a history (`history.transitions`).
- **A response by arm and segment.** `mean` and `levelHistogram`, grouped by one support column, state it for one
  of the two. A pair of grouping columns exists nowhere in S or in the profile, so it is a separate decision (see
  Consequences).

## Decision

1. **One new property kind, `daysBetween`, over two DATE columns.** It declares `columns: [start, end]`, in that
   order and as `correlation` declares its pair, two different columns whose declared type is DATE, a list of
   `bins`, an optional `groupBy` (a support column), and a total-variation tolerance. A record's value is the
   difference of the two calendar days, `end - start`, in whole days, as the engine's own `DAYS_BETWEEN` reads two
   dates (EXPR-SPEC-2 section 3). It is negative when `end` is before `start`. A TIMESTAMP or TIMESTAMPTZ column is
   refused (`FLX-5030`) in this version: how a timestamp gap rounds (calendar days, floor, truncation, local time)
   is not stated by the profile format, so the kind states none; lifting the refusal later is additive. A record in
   which either column is NULL is dropped under `null: exclude` and refused under `null: fail`, as every property
   drops it; the profile states a pair over the rows where both are known, so the two agree. A day value that is not
   whole (a DATE cell written as a fraction) is `FLX-5005`.
2. **Bins are whole days, and they bound the values counted.** They are strictly increasing integers written as
   decimal strings, at least two. A bin holds its lower edge and not its upper, and the last holds both. The first
   and the last edge bound the values counted, as they do for a relationship expression's `difference`: a record
   whose gap is outside them is `FLX-5005`. They need not equal an envelope of the two declared ranges, because the
   gaps a profile bins are the observed ones. Bins that are not whole numbers, are fewer than two edges or do not
   increase are `FLX-5032`. Because a day count is an integer and the edges are integers, the grid adds no error:
   the compiled `epsilon` is 0.
3. **One registered definition, `daysBetween/1`,** whose quantities are a histogram's: a count per bin and the
   group's `k`. It spells `{group, k, binCounts}`, as `marginalHistogram/1` does, so the C2 commitment gains no new
   spelling, and it compares by total variation in the integer form of section 5 of SEAM-FIDELITY-SPEC. Its bin
   counts are not on the grid (a day count is already an integer), and a group's cells may be suppressed one by one
   under the disclosure rules (`cell_table`).
4. **The profile does not change.** A `daysBetween` property reads its expected statistic from the table's
   `datePairs` entry for the same `start` and `end`, in that order: its `marginalHistogram/1` with the same bins and
   the same `groupBy`, a support column of the table (a number `groupBy` that `datePairs` allows, `groupByBins` and a
   link `groupBy` are refused with `FLX-5030` in this version). The profile's `fractionalBits` need not equal the
   block's, since a day count does not depend on the grid. The run is compared over the cells the profile publishes.
   A profile with no such entry refuses the property with `FLX-5037`, as for any other kind, so the engine works
   with every profile that lacks the entry, and every `1-8-0` profile stays valid. No profile format `1-9-0` is
   needed. The profiler that writes `datePairs` is untouched.
5. **The scorecard gains a row,** `daysBetween`, in the `temporal` dimension whether the property is grouped or not
   (the rule that sends grouped kinds to `joint` does not apply), `censored` under `reference: declarations` as every
   profile-only row is, and a scorecard names format `1-7-0` only when it holds one. Every other scorecard names the
   format it named before and keeps its bytes, as format `1-5-0` did for `rankCorrelation`.
6. **Nothing moves for a bundle that does not use it.** `H` binds a declared property and `G` binds it without its
   tolerance, so a bundle with no `daysBetween` keeps both. A recorded plan, a golden and a digest keep their
   bytes; no plan-era key is needed, since a plan carries the property only when it is declared. The kernel version
   does not move: the check reads the rows, it does not draw them.
7. **Transitions are documented, not built.** A how-to states the recipe above:
   [check transition counts and day gaps](../how-to/check-transition-counts-and-day-gaps.md). (A test vector for it
   is optional: existing tests already pin `levelHistogram` bytes.)

## Consequences

- S and the signed record gain the property by name: S's property id reads `<n>:daysBetween:<start>+<end>`, and the
  record's `properties` row is `{property: "daysBetween", columns: [start, end], groupBy?}`. Neither carries the
  definition's identifier. The definition is registered with `binned` false, and the plan's formed intermediates gain
  `totalVariationComparison` for it, which fixes the property's `magnitudeBits`.
- A new statistic definition joins flux-stats, so the next release is a minor version of flux-stats (ADR 0009), and
  the CHANGELOG entry says so.
- What this locks in publicly: the kind's name and its declaration keys (`columns`, `bins`, `groupBy`), the
  DATE-only whole-day gap, the definition's identifier `daysBetween/1` and its spelling (a histogram's), the profile
  statistic that answers it, and the scorecard row and format `1-7-0`. Each can be extended, never changed: a
  different rounding is `daysBetween/2`; a TIMESTAMP gap later is a lifted refusal, not a change.
- Left out on purpose, each for a later decision: a `quantile` of the gap (the profile already publishes it); gaps in
  hours, months or TIMESTAMP columns; censored gaps (an open end counted as its own cell); a pair of `groupBy`
  columns, which would need a profile format `1-9-0` and a change to the profile request; and an event-log reader
  and a profile command for this kind.
- A gap in a noisy profile (format `1-5-0` on) is compared as any noisy histogram is; this ADR adds no noise rule.
