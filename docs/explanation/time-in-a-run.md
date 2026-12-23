---
title: "Time: lifetimes, versions, rates and clones"
description: "How FLUX keeps dates in order, lets an entity change over time, shapes busy and quiet seasons, and runs a world on after its history ends, and what it does not do."
---

# Time: lifetimes, versions, rates and clones

FLUX can keep dates consistent in four ways, and each one is something a bundle asks for. A date can stay inside the life of the row it belongs to. An entity can be a chain of dated versions. Events can follow busy and quiet seasons. A recorded run can carry on past its last day, on a clock. All four repeat exactly: the same [bundle](../reference/glossary.md#bundle) and [seed](../reference/glossary.md#seed) give the same rows, and a clone with the same tick length and entries log reaches the same head. This page explains each one, then lists what FLUX does not do.

## One example

A small lending library has members, loans and memberships. In this invented example, a member joins in March and borrows a book. She returns it, moves from the Basic plan to the Plus plan in June, borrows again in July and leaves in November.

```text
member       joined 3 Mar ------------------------------ left 14 Nov
membership   Basic ------------- | Plus (from 9 Jun) ---- ended
loans            12 Mar - 20 Mar               1 Jul - 9 Jul
```

A loan should never come before the member exists. A membership changes, and each version is true for a span of days. Loans bunch up in some months. Without the entries below, FLUX draws each date column on its own, so a loan is dated before the member joined as often as the two columns overlap by chance ([ADR 0024](../adr/0024-dates-follow-their-parent-rows-lifetime.md)).

## A date follows the lifetime of its parent

A **lifetime** is the span from a row's start date to its end date. The end is optional, and a row with no end is open. A `within` entry in the bundle puts a date, or a whole period, inside the lifetime of the row that a link reaches. A loan falls inside its member's life. Chains hold level by level when each middle row is itself a period (`lifetime: true`) or the entry names the whole chain: an invoice falls inside its account's life, and the account inside its customer's, so the invoice falls inside the customer's too.

What happens when a fact would fall outside depends on the entry.

- **No target.** The fact is enforced. For a column that declares a range, `plan` refuses a bundle whose declared date ranges can leave a row with no valid day (`FLX-6204`). `fluxsim verify` fails the run on one violating row.
- **A target.** The target is a percent of rows that may break the fact. FLUX then draws violations, up to that share, on purpose, because real data has late and backdated records, and traces each one. `verify` fails the run only when the share is above the target by more than a small allowance.
- **No room on a row.** Under a target, a row can have no value that holds the fact. The date keeps the value its own column drew, and `verify` counts the row as a violation.

The code is `flux_engine/generator/dates.py` (`interval_of` cuts a lifetime at the window), `flux_engine/stages/pipeline.py` (`_refuse_empty_intersections`, the refusal) and `flux_engine/concordance/date_facts.py` (`date_shares`, the score). A test is `tests/stages/test_within_run.py::test_an_invoice_is_issued_within_its_account_and_its_customer_through_the_chain`. The how-to is [Keep dates inside their parent's lifetime](../how-to/keep-dates-inside-their-parents-lifetime.md).

## An entity is a chain of versions

A `history` entry makes each entity a chain of dated versions ([ADR 0017](../adr/0017-an-entity-is-a-chain-of-versions.md)). FLUX draws the first start, then each version's length. Each version starts where the one before ended (the day after, with `chain: dayBefore`), and an entity that has not ended keeps one open version. Each ordinary change moves exactly one tracked column, such as the plan, unless the entry sets `untracked`, the share of changes that move none. The change into an ending version sets the end column instead. If the drawn lengths overrun the room before `until`, FLUX shortens them. With `parent.lifetime: true`, an entity ends when its parent does, if the parent's last day is on or before `until`. A parent that ends later only limits the room. See `tests/generator/test_history_chain.py` and `tests/generator/test_history_parent_bound.py`.

A history can be **projected** ([ADR 0027](../adr/0027-a-history-projects-snapshots-events-and-periods.md)) into three tables:

- a **snapshot**: one row per entity, holding its last version (`ended: drop` leaves out entities that have ended);
- **change events**: one create, update or delete per change, as a change-capture tool writes them (`on` and `when` choose which);
- **periodic rows**: by default one row per version for each period it covers, such as each month (`match` and `kinds` change the count).

Their row counts come from the plan alone. A longer window appends periods and rewrites nothing before them (`tests/stages/test_projection_window_e2e.py::test_a_longer_window_keeps_the_events_and_appends_periods_after_the_old_ones`; the histories and the snapshot do not move either, `tests/stages/test_history_window_e2e.py`). See [Give an entity a history](../how-to/give-an-entity-a-history.md) and [Project a history](../how-to/project-a-history.md).

## Busy and quiet seasons

[ADR 0025](../adr/0025-dates-follow-seasonal-rates-dwell-times-and-exposure.md) adds three things.

- **Seasonal rates** weight a date column that a `within` entry or a lifetime duration draws, by month, day of week and hour of week. FLUX proposes up to 128 values and keeps the first that passes a weighted test. If none passes, the row takes the first proposal and the run's receipt counts a rates fallback. An hour of the week needs a TIMESTAMP column (`flux_engine/generator/rates.py`, `tests/generator/test_rates_arithmetic.py`).
- **Dwell times** set how long a lifetime lasts, and how long the later versions of a continued clone last. A dwell is a histogram or an exponential with a mean, and it can differ by state. A generated history draws its version lengths from a histogram only ([ADR 0025](../adr/0025-dates-follow-seasonal-rates-dwell-times-and-exposure.md) section 3, [ADR 0017](../adr/0017-an-entity-is-a-chain-of-versions.md); `flux_engine/generator/dwell.py`, `draw_family`).
- **Exposure** makes a parent's number of children follow its active days. A member active for two months gets about a thirtieth of the loans of one active for five years, when both lifetimes sit inside the run's window, because exposure counts only the days inside it, and when the entry has no `children` shape (with one, parents are ranked by exposure instead). Exposure needs `spec.timeBounds` (`flux_engine/generator/exposure.py`, `tests/stages/test_exposure_run.py::test_accounts_follow_the_exposure_of_their_customer`).

A fidelity check can also hold the days between two DATE columns to a profile ([ADR 0046](../adr/0046-a-fidelity-property-can-state-the-days-between-two-date-columns.md), [check day gaps](../how-to/check-transition-counts-and-day-gaps.md)).

## A world that keeps going: the living clone

A **living clone** runs the world of a recorded run on past the end of its history ([ADR 0043](../adr/0043-a-living-clone-runs-a-world-forward-on-a-clock.md)). Call the history's `until`, as an instant, `G`. Tick `k` covers the span after `G + (k - 1) * tick` up to `G + k * tick`, and a tick is one day unless you set another length in whole days, hours, minutes or seconds. In each tick the open versions run on, later versions get lengths and values, some entities end, and change events are written. With no entries in force, no draw reads the tick: every draw is addressed by entity and version, so the rows are the same at any tick size (`tests/clone/test_run.py::test_the_rows_are_the_same_at_any_tick_size`). An entry takes effect from a tick, so the same entries log at another tick length changes the law at a different instant.

Each tick is one **leaf**: the digest and row count of each stream, plus any entries that took effect. The genesis is leaf 0, so N ticks make N + 1 leaves. A tree head over the leaves is the clone's digest, a [Merkle root](../reference/glossary.md#merkle-root) (`flux_engine/clone/leaf.py`, `head`). `clone replay --through N --assert-head H` recomputes the head from the bundle and the recorded run, with the same tick length and entries log, and refuses a different one.

**Pace** sets how world time maps to wall time: `max`, `realtime`, `xN` or `live`. A paced clone never skips or reorders a tick. Pace, a pause and a stop are in no digest.

A **fork** is a new clone made from the first `K` ticks of another. The parent is checked through `K` first. The fork gets a new id and copies of the leaves and streams, so its head through `K` equals the parent's, and it carries the entries in force and a checkpoint at `K`. It then runs on by itself (`tests/clone/test_fork.py::test_a_fork_holds_the_parents_first_ticks_under_a_new_identity`). The built-in demo world is also a lending library, with branches, memberships, loans and membership changes ([ADR 0045](../adr/0045-a-living-clone-is-reached-through-one-api.md)).

## Time and determinism

The kernel reads no wall clock. Its time is whole milliseconds from the start of the run's window ([Determinism and the seed tree](./determinism-and-the-seed-tree.md#order-and-time)). The same bundle and seed give the same rows. The same bundle, seed, tick length and entries log give the same head: for one run, for single steps, for any split, for a resume from a checkpoint and at every pace (`tests/clone/test_run.py::test_the_head_is_the_same_at_every_pace`). The clone's id differs, and so does any record that names it, such as a checkpoint: every start gets a new id.

The head depends on the tick length, because leaves cut at tick boundaries, so a one-hour clone and a one-day clone over the same stretch of world time have equal rows and different heads. The entries log is also an input, and so is a replay's tick length. Pace is outside the digests.

## What it does not do

- **Nothing changes unless a bundle asks.** Every key for lifetimes, rates, histories and projections is read under kernel 0.2.0 only, and a bundle that declares none of them keeps its bytes ([ADR 0024](../adr/0024-dates-follow-their-parent-rows-lifetime.md) section 1 for lifetimes, and the same rule in [ADR 0025](../adr/0025-dates-follow-seasonal-rates-dwell-times-and-exposure.md) for rates, [ADR 0017](../adr/0017-an-entity-is-a-chain-of-versions.md) for histories and [ADR 0027](../adr/0027-a-history-projects-snapshots-events-and-periods.md) for projections). The day-gap check is the exception: it reads rows and does not move the kernel version (ADR 0046).
- **Seasons have three factors.** A year-by-year trend would need another factor ([ADR 0025](../adr/0025-dates-follow-seasonal-rates-dwell-times-and-exposure.md), "What would change this decision"). Rates are read in UTC (section 2), and no record offers another time zone.
- **Periods follow the window, not the calendar.** Calendar-aligned periods, TIMESTAMP period columns and grains below a day are not built ([ADR 0027](../adr/0027-a-history-projects-snapshots-events-and-periods.md)). A day-gap check reads DATE columns only, and a TIMESTAMP column is refused (`FLX-5030`, ADR 0046).
- **A history stops at `until`.** A longer window adds periods, not versions, and no entity starts in the last few units before `until` ([ADR 0017](../adr/0017-an-entity-is-a-chain-of-versions.md), Consequences). A history that keeps to its parent's lifetime can write fewer rows than declared when no entity has room, and the plan records the `declaredRows` and the `shortfall`.
- **A clone cannot continue every history.** Among others, it refuses `parent.lifetime`, a parent that is itself a history, snapshots and periods of a continued history, exact allocation, an exposure entry, and a tick so long that one entity would take more than 4,096 steps (`FLX-3406`) (`flux_engine/clone/refusals.py`, `check_continuable`; `tests/clone/test_keys_and_refusals.py`). It refuses a step past its reach, the earliest range end or key room.
- **New entities come only where a bundle asks.** A history whose continuation declares `arrivals` gains entities at that rate, times the season. Without it, a clone's population can only shrink. The entity's key needs room to go on: a key spread over a declared range has none, and a clone with arrivals is not exported yet ([ADR 0043](../adr/0043-a-living-clone-runs-a-world-forward-on-a-clock.md), the amendment on arrivals; `tests/clone/test_arrivals_clone.py`).
- **A clone does not decide alone.** Its law changes only through bounded entries that someone adds. A model-assisted mode is in [ADR 0044](../adr/0044-a-model-proposes-to-a-clone-the-engine-decides.md), and it is in no release: its skill runner, outcome store and first skills are in a separate package that is not published, and no `fluxsim` command uses them yet.
- **Some clone checks are missing.** `clone verify` does not yet check the lengths of versions, the window at the seam, arrivals and the population, divergence along entity paths, or entries on dwell and on length rates. For a clone with `arrivals`, the ends of the entities that came after the clone started are not checked yet either. Its report ends with that list ([clone reference](../reference/cli/clone.md)).
- **A checkpoint is trusted.** Whoever can write the clone directory can forge one, and a replay against a trusted head catches it (ADR 0043, section 4).
- **No claim about the world.** The seasons, dwells and rates are the numbers the bundle declares ([FLUX in plain words](./in-plain-words.md)).

## Read next

- [Determinism and the seed tree](./determinism-and-the-seed-tree.md): why the same bundle and seed give the same bytes.
- [Keep dates inside their parent's lifetime](../how-to/keep-dates-inside-their-parents-lifetime.md): write lifetimes, rates and exposure and read the `verify` lines.
- [The `fluxsim clone` reference](../reference/cli/clone.md): every command that starts, steps, forks and verifies a clone.
