---
title: "Check transition counts and day gaps"
description: "State a transition count table with a levelHistogram grouped by the state a record moves from, and state the days between two DATE columns with a daysBetween property, so the fidelity check scores both against a profile."
---

# Check transition counts and day gaps

Use this page when a table records how things move or how long they take, and you want the fidelity check to
hold the synthetic copy to it. Two questions, two property declarations. Both go in the `properties` list of an
emit's fidelity block ([SEAM-FIDELITY-SPEC](../spec/SEAM-FIDELITY-SPEC.md) section 2). The design of the second is
[ADR 0046](../adr/0046-a-fidelity-property-can-state-the-days-between-two-date-columns.md).

The examples use a bakery. An order row records the state it moved to and the state it moved from, the day it was
ordered and the day it was delivered.

## 1. Transition counts

A row that records a move is a count table of two categorical columns. Declare a `levelHistogram` whose `column` is
the state the record moves to and whose `groupBy` is the state it moves from. Both are `support` columns.

```yaml
properties:
  - { property: levelHistogram, column: status_to, groupBy: status_from,
      tolerance: { type: distance, measure: totalVariation, max: "0.05" } }
```

One emit is one kind of object, so this is the transition count per kind of object: one table for orders, another
for the emit that holds deliveries. A level the data never holds is a cell of count zero, and a value outside the
declared support is refused (`FLX-5005`). A profile publishes the same shape for a history, as
`history.transitions`, so a history's transitions are scored against the profile without a new kind.

## 2. Days between two dates

Declare a `daysBetween` property over two DATE columns, `start` first, with bins in whole days.

```yaml
properties:
  - { property: daysBetween, columns: [ordered_on, delivered_on], groupBy: market,
      bins: ["-1", "2", "5", "10", "30", "120"],
      tolerance: { type: distance, measure: totalVariation, max: "0.08" } }
```

A record's value is `delivered_on - ordered_on` in whole days, negative when the delivery is dated before the
order. A bin holds its lower edge and not its upper, and the last holds both. The first and last edge bound what is
counted: a gap outside them is refused (`FLX-5005`), so choose edges that cover the gaps the profile bins. A NULL in
either column drops the record under `null: exclude`.

This version reads DATE columns only. A TIMESTAMP column is refused (`FLX-5030`), and so are `groupByBins` and a
`groupBy` that is a link or one of the two columns.

## 3. What the profile must hold

The property reads its expected counts from the table's `datePairs` entry (PROFILE-SPEC section 3) for the same
`start` and `end`, in that order. The entry must hold a `marginalHistogram/1` with the same bin edges and the same
`groupBy`. The profile's `fractionalBits` need not match the block's. A profile without the entry refuses the
property with `FLX-5037`, and the message says which part is missing. No profile format changes, so every profile
that holds the entry answers it.

## 4. Read the result

`fluxsim verify` scores the property group by group, and the scorecard gets a `daysBetween` row in the `temporal`
dimension. A scorecard names format `1-7-0` only when it holds such a row. A cell the profile withheld is
censored, never counted as zero.

## Read next

- [Score a run against a profile, in full or sampled](./score-a-run-against-a-profile.md): score a run against a data owner's profile.
- [Keep dates inside their parent's lifetime](./keep-dates-inside-their-parents-lifetime.md): keep dates in order and inside a parent's life.
