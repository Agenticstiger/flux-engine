---
title: "ADR 0041: one privacy ledger per set of records"
---

# ADR 0041: one privacy ledger per set of records: each entry is a DP event that says what it covers, the full-cover entries compose in Rényi DP and convert to (ε, δ) once, and a partial account is stated apart and never meets a floor

## Status

Accepted 2026-11-29. The computation of sections 2 to 5 and 8 is built (`flux_engine.governance.ledger`). Since
2026-12-02 so are the profile fields, the run's ledger, the ceiling and the evidence of sections 1, 6, 7, 9 and 10
(`flux_engine.governance.ledger_wiring`, with the ceiling's reader in `flux_engine.governance.ledger_ceiling`, which
the seam imports): `plan` and `ship` hold a run that meets a floor of `P3` or `P4` to the
ceiling, and `apply --run-id` and `replay` read the grade their run recorded without recomputing the ledger. A profile
graded `P3` releases no exact row count, so its run's ceiling is at delta `1e-9`. The engine hands a generator plugin no
profile, so the one path by which a profile seeds a generator is the account's `ledger`, where a profile with a partial
account is refused (`FLX-4006`) when the run must meet a floor of `P3` or `P4`. A profile under approximate DP whose
`cliqueSelection` share names no mechanism is refused there too: section 4 adds such a share only as an entry of its
own, and one release is one entry. It amends [ADR 0019](./0019-one-privacy-budget-per-profile-release.md) (one budget
per profile release) with a total across the releases of the same records, [ADR 0020](./0020-privacy-grades.md)
(privacy grades) with a ceiling and the grade of a partial account, and
[ADR 0032](./0032-a-generator-plugin-is-declared-graded-and-stored.md) (a plugin's account) with a recomputation. The
unit of privacy is [ADR 0037](./0037-child-columns-and-child-counts-follow-their-parent-and-a-unit-can-follow-its-children.md)'s.

**Amended 2026-12-01:** section 2 names the Laplace event's field `noise_multiplier`, which is dp-accounting
0.7.0's name, not `parameter`. dp-accounting is not a development dependency group: version 0.7.0 pins
`typing-extensions~=4.9.0`, `attrs<24` and `dm-tree~=0.1.8` (no wheels past CPython 3.12), which the engine's lock
cannot hold beside its own. It runs in an isolated environment (`scripts/ledger_oracle.py` says how), and its output
is committed as `tests/vectors/privacy-ledger-oracle.json`, which the tests compare against. The refusals of
section 8 and the split of section 4 take the codes `FLX-4006` to `FLX-4009`.

*The tail.* For a Poisson-sampled Gaussian at a fractional order, the series stops where the library's does, at
`exp(-30)` of the total, and only once `i > alpha`; the neglected tail is allowed for as `4 (i + 1) exp(-30)` of the
total. The argument: each term is `|c_i| g_i`, with `c_i` the binomial coefficient of `alpha`. `g_i` does not rise
with `i` on either side, because `f(u) = u^2 + ln erfc(u)` is strictly decreasing (trivially for `u <= 0`, and for
`u > 0` by the Mills-ratio bound `erfc(u) < exp(-u^2) / (u sqrt(pi))`) and both arguments of `erfc` rise with `i`. For
`i > alpha`, `|c_n| / |c_i| <= (i / n)^(alpha + 1)`, since each ratio `1 - (alpha + 1) / (m + 1)` is at most
`(m / (m + 1))^(alpha + 1)`. So each side's tail beyond `i` is at most `s_i i / alpha`, which is at most
`2 (i + 1) s_i` for `alpha >= 1.1`.

*What a call may ask for.* Beyond section 8's bounds, which hold over every entry of one call together (full and
partial) and for an event built in code as for one read from a document, the work is bounded: at most 65,536 event
nodes, at most 4 distinct Poisson-sampled `(sampling_probability, noise_multiplier)` pairs and at most 256 distinct
Laplace scales (`MAX_EVENTS`, `MAX_SAMPLED_PAIRS`, `MAX_LAPLACE_SCALES`), each refused with `FLX-4006` before any
arithmetic. One Poisson-sampled Gaussian curve costs 0.3 to 8 seconds and one Laplace curve about 18 milliseconds, and
each distinct event's curve is computed once in a call. The curve of a composition does not depend on how its parts are
nested. A stated epsilon is checked against every bound the engine knows for the entry alone: the ledger's conversion;
the closed form `rho + 2 sqrt(rho ln(1/delta))` for an event made only of zCDP-shaped parts, with rho their sum; and,
for an event made only of Laplace parts, the pure-DP sum of `count / noise_multiplier` at any delta. Entries that name
one release digest count once when they give the same account (event, unit, group size and cover), each one's stated
epsilon is still checked, and a total with a partial entry in it says it is not complete.

## Context

**What the engine accounts for today.** A profile release states one budget, split across its statistics: under
zero-concentrated DP the parts' rho adds, under approximate DP their epsilon and delta add, and the engine refuses a
profile whose parts exceed its total (ADR 0019). `flux_stats.noise` checks each part against its mechanism exactly; for
a Gaussian under approximate DP it requires epsilon at least `rho + 2 sqrt(rho ln(1/delta))` (Bun and Steinke 2016,
Proposition 1.3), computed in 60-digit `decimal` with every inexact step rounded up. A generator plugin graded `P4`
states an account that the engine checks for form only: each part named, each loss finite and positive, delta below
one (ADR 0032 section 4). `flux_engine/evidence/grades.py` states the plugin's account beside the profile's.

**What that leaves open.**

1. Releases of the same records are never added. A `P3` profile and a `P4` model trained on the same records each
   state their own loss, and the loss of releasing both is their composition, which nothing states.
2. Any finite epsilon meets a floor. ADR 0032 accepts epsilon 500 from a plugin, and that meets the `P3` floor that
   `pii` sets.
3. A loss at one unit is not a loss at another. Rho spent per row of a child table is not rho per customer when a
   customer has up to k rows.
4. Some accounts cover part of a release. A profile can publish noisy cliques under a zCDP account beside exact one-way
   counts. The account bounds the cliques; it bounds nothing about the counts. Read as a guarantee for the profile, it
   overstates what holds.
5. The engine takes a stated loss it could have recomputed.

**Borrow before build.** Checked: `flux_stats.noise` (the exact checks and the rounded-up conversion above),
`flux_engine/evidence/grades.py`, and the lock file (no accountant library). Read:

- Google's dp-accounting 0.7.0 (Apache-2.0), `dp_event.py` at `32f113c7`: the event vocabulary, `ZCDpEvent`,
  `GaussianDpEvent`, `DiscreteGaussianDpEvent`, `LaplaceDpEvent`, `PoissonSampledDpEvent`, `SelfComposedDpEvent`,
  `ComposedDpEvent` and `EpsilonDeltaDpEvent` among them. Its `RdpAccountant` composes events in Rényi DP over
  `DEFAULT_RDP_ORDERS` (1.1 to 10.9 in steps of 0.1, 11 to 63, then 128, 256, 512 and 1024: 156 orders), adds
  `rho * orders` for a `ZCDpEvent`, composes an `EpsilonDeltaDpEvent` through the curve of randomized response with
  its delta added apart, and converts with `compute_epsilon`, which uses "the improved bound" of Canonne, Kamath and
  Steinke.
- Canonne, Kamath and Steinke 2020, "The Discrete Gaussian for Differential Privacy" (arXiv 2004.00010),
  Proposition 12, rearranged as its equation 13.
- Mironov 2017, "Rényi Differential Privacy" (arXiv 1702.07476): composition adds at each order (Proposition 1); the
  basic conversion `epsilon(alpha) + ln(1/delta)/(alpha - 1)` (Proposition 3); group privacy only at reduced orders,
  `alpha >= 2^(c+1)`, with a factor `3^c` (Proposition 2).
- Bun and Steinke 2016 (arXiv 1605.02065): rho adds under composition (Lemma 1.7); epsilon-DP is
  `(epsilon^2 / 2)`-zCDP (Proposition 1.4); a rho-zCDP mechanism is `(k^2 rho)`-zCDP for groups of size k
  (Proposition 1.9).
- OpenDP 0.16.0 (MIT): fully adaptive composition through an odometer, and a conversion applied at the end
  (`make_zCDP_to_approxDP`, `make_fix_delta`). Tumult Analytics 0.21.0 (Apache-2.0): a session holds one budget.
  opacus 1.6.0 (Apache-2.0): an RDP accountant for DP-SGD whose `get_privacy_spent` uses the same improved bound.

The pattern taken: one budget per set of records, entries in dp-accounting's vocabulary, composition in one currency,
and one conversion at the end. dp-accounting stays a reference the tests compare against, run apart from the
engine; the engine depends on nothing new.

## Decision

### 1. A ledger

A ledger belongs to one set of records and one unit of privacy.

- **The records** are named by an identifier their owner chooses, `records`, carried by every release made from them:
  a profile's `privacy` block gains it in profile format 1-6-0, and a generator's account states it. The engine cannot check that two identifiers
  name different records, so it takes the owner's word, and the evidence says the total covers the releases that name
  these records. Every release a run rests on enters the run's one ledger unless both releases carry `records` values that differ; a
missing identifier, as on every profile today, is composed with the pinned profile, never kept apart.
- **The unit** is ADR 0037's: an expose, optionally followed through relationships whose child counts a public
  `maxChildren` caps.
- **An entry** is one release's account: `release`, the digest of the release (a profile's `jcs-document` digest, a
  model's digest); `event`, one DP event (section 2); `covers` (section 6); `unit`, the unit the event is stated at;
  and, optionally, `stated`, the epsilon and delta the release itself states.

The ledger's version is `flux-ledger/1`. The orders and the conversion of section 3 are part of it.

### 2. The events

An event is one of dp-accounting's, with its class name and field names, and numbers written as decimal strings,
never as floats: `ZCDpEvent` (`rho`; `xi` must be zero), `GaussianDpEvent` (`noise_multiplier`),
`DiscreteGaussianDpEvent` (`sigma`, `sensitivity`), `LaplaceDpEvent` (`noise_multiplier`), `PoissonSampledDpEvent`
(`sampling_probability`, `event`), `SelfComposedDpEvent` (`event`, `count`), `ComposedDpEvent` (`events`) and
`EpsilonDeltaDpEvent` (`epsilon`, `delta`). Any other class is refused, and so is an event the engine cannot
recompute, so an unknown mechanism cannot support `P3` or `P4`.

A release that publishes its mechanism and scale is entered as that mechanism's event, never as the epsilon and delta
it states. `EpsilonDeltaDpEvent` is for a part whose only published guarantee is an epsilon and a delta that its own
release format checks against a mechanism, as `flux_stats.noise` checks a part. A stated epsilon and delta with no
mechanism behind them is refused.

### 3. Composition, and the one conversion

- **The curve.** The engine turns every full-cover entry at the ledger's unit, other than an `EpsilonDeltaDpEvent`,
  into a Rényi DP curve at the 156 pinned orders, from the event's parameters and with its own arithmetic: `rho alpha`
  for zCDP; `alpha / (2 sigma^2)` for the Gaussian with its noise multiplier; `sensitivity^2 alpha / (2 sigma^2)` for
  the discrete Gaussian; Mironov 2017's curve for the Laplace mechanism (Proposition 6); for the Poisson-sampled
  Gaussian, the subsampled Gaussian's RDP of Mironov, Talwar and Zhang 2019, ported to the standard library after
  opacus and TensorFlow Privacy, at integer and fractional orders; `count` times the curve for a self-composed event;
  and the sum for a composed one. Curves add order by order (Mironov 2017, Proposition 1). That holds when each release
  was chosen after seeing the last one, so the order in which releases were made does not matter.
- **The conversion.** The composed curve `r(alpha)` converts once, at the conversion's delta `delta_c`:

  ```text
  epsilon = max(0, min over the pinned orders alpha > 1.01 of e(alpha))
  e(alpha) = r(alpha) + ln(1 - 1/alpha) - ln(delta_c * alpha) / (alpha - 1)
  e(alpha) = 0 where delta_c^2 > 1 - exp(-r(alpha))
  ```

  This is Proposition 12 of Canonne, Kamath and Steinke 2020 in the form of its equation 13, over dp-accounting
  0.7.0's default orders, which is what that library's `RdpAccountant` computes. The orders are copied into the
  engine's vectors file with the commit they came from, so a later default of the library moves nothing. The
  arithmetic is `decimal` at 60 digits with every inexact step rounded in the direction that makes epsilon larger, as
  `flux_stats.noise` rounds its own, so the printed epsilon is never below the bound.
- **Against the closed form.** `rho + 2 sqrt(rho ln(1/delta))` is the continuous minimum of Mironov's basic conversion
  on a zCDP curve. It stays the check `flux_stats.noise` applies to the epsilon a single release states, and it is the
  looser of the two: rho 1 at delta `1e-5` is epsilon 7.077392 in the ledger and 7.786140 by the closed form. Both bound
  the same loss. Below about rho `1e-6` the pinned orders end before the closed form's best order, and there the ledger's
  figure is the larger (rho `1e-7` at delta `1e-5`: 0.003604 against 0.002146). The ledger keeps its one conversion and
  takes the conservative side.

### 4. Approximate-DP entries

An `EpsilonDeltaDpEvent` adds to the conversion's result by basic composition: the total epsilon is the conversion's
epsilon plus each such entry's, and the total delta is `delta_c` plus each such entry's. The delta is split once:
`delta_c` is the ledger's delta (section 7) less the sum of those entries' deltas, and a split that leaves `delta_c` at
zero or below is refused. `EVIDENCE.md` prints both parts of the split. Basic composition is looser than
dp-accounting's treatment of the same entry, so for a ledger that holds one the tests assert that the ledger's
epsilon is never below the library's, not that the two are equal.

### 5. Units

An entry at the ledger's unit adds as it is. A zCDP entry at a finer unit, where one ledger unit contributes at most k
of the entry's units by a public bound (ADR 0037's `maxChildren`), converts to `rho k^2` (Bun and Steinke 2016,
Proposition 1.9) and is printed as converted, with k. Any other entry at another unit is refused: Rényi DP's group
property holds only at reduced orders and with a factor that grows as `3^c` (Mironov 2017, Proposition 2), and this
ledger pins none. An entry whose unit is neither the ledger's nor a finer one of it is refused.

A unit is named by its expose and the child table of each relationship it follows, in the order its `follows` lists
them, never sorted, as a privacy statement names it (PRIVACY-STATEMENT-SPEC.md section 3.4). A finer unit is one that
stops earlier on the same chain, so its relationships are a prefix of the ledger's: a unit that skips a step, or lists
the steps in another order, is not finer. The child table alone names a step because a unit reaches each table by one
followed relationship only: the profile reader refuses a second path into a table, or a followed relationship into the
unit's own expose (`FLX-5036`), and a generator's account is refused the same (`FLX-3105`), since a table reached from
two parents would count one unit's rows there once where it changes them twice, and so understate the loss. A
generator's `follows` must also reach each parent from the unit's expose, with no cycle, as the profile reader's must.

### 6. What an entry covers

- `full`: the event bounds everything the release published from the records.
- `partial`, with `leavesOut`: the release published more than the event bounds, and the entry lists what. A profile
  whose cliques are noisy and whose one-way counts are exact has the entry `partial`, `leavesOut: ["exact one-way
  counts"]`.

A profile states its cover in its `privacy` block from profile format 1-6-0, as `covers` with `leavesOut`; a profile
of an earlier format that carries a `privacy` block is read as `full` only when the engine grades it `P3` today, and
otherwise as `partial`, with `leavesOut` taken from the reasons its grader gives for `P1` (exact parts beside the noisy
ones), so an older profile with exact counts never enters the total, meets a floor, or seeds a generator. Only
full-cover entries enter the total. A partial-cover entry is printed apart, under the total, with what it leaves
out, and it never counts toward the ceiling of section 7 or toward any floor. A release whose account is partial is
graded `P1`, with its account stated beside the grade in these words: "the account covers the cliques only" (or the
parts it does cover). ADR 0020's `P3` needs an account that covers the whole release. When a ledger holds a
partial-cover entry, `EVIDENCE.md` also says that no total bounds every release of these records, because one of them
published something no account bounds. A profile with a partial-cover account is refused as a generator's domain
source and as the release that seeds a generator's ledger.

### 7. The ceiling

A run meets a floor of `P3` or `P4` (the floors that `pii`, `phi`, `restricted`, `pseudonymized` and `tokenized` set
under ADR 0020 section 7, or a floor a bundle raised) only when its ledger's full-cover total is within the ceiling:

- the bundle's own `privacy.maximumLoss`, an epsilon and a delta under `extensions['com.agentics.flux/1']`, when it
  declares one;
- otherwise the built-in ceiling: epsilon at most 10 at delta at most `min(1/N^2, 1e-6)`, where N is the number of
  units in the records as a release publishes it, or at delta at most `1e-9` when no release publishes N.

A bundle may only tighten the ceiling, as ADR 0020 section 9 lets it only raise a floor: a `maximumLoss` whose epsilon
is above 10, or whose delta is above the built-in delta, is refused (`FLX-3105`). The ledger converts at the smaller of
the two deltas, which is the ledger's delta of section 4, so a bundle can never buy a smaller epsilon with a larger
delta.
A run outside the ceiling is refused by the gate that refuses a floor today (`FLX-4005`, raised in
`flux_engine/governance/privacy.py`), which names the column, the floor, the total and the ceiling. A run that meets no such floor states its ledger and is not refused by it.

### 8. What the engine recomputes and refuses

- Every event is recomputed from its parameters. A `stated` epsilon is refused when it lies below every bound the
  engine knows for that entry alone at the stated delta: the ledger's conversion and, for a zCDP entry, the closed
  form `rho + 2 sqrt(rho ln(1/delta))`. A release checked by `flux_stats.noise` therefore stays accepted where the
  pinned orders make the ledger's figure the larger, below rho of about `1e-6`, and a release that states less than
  both understated its loss.
- Refused before any arithmetic: an unknown class, `xi` other than zero, a parameter that is negative, zero where the
  mechanism needs it positive, or not finite, a sampling probability outside `(0, 1]`, a count that is not a whole
  number, more than 65,536 entries, events nested deeper than 8, and a decimal operation that would overflow.
- The engine checks the arithmetic of an account, not the training or the noise behind it, and `EVIDENCE.md` says so.
- A total stated by a generator's account must be at least the engine's composition of the entries it lists; the run
  states the engine's figure.

### 9. One ledger across releases

- A run's ledger holds the entries of every release it rests on that names the same records and unit: the pinned
  profile's release, and each generator's account, which carries the owner's ledger it was charged to, charged before a
  record was read and seeded with the pinned profile's release.
- An entry is counted once per release digest, however many ledgers list it.
- A generator's ledger that names the pinned profile's records but not the pinned profile's release is refused: two
  ledgers of one set of records that disagree.
- The engine cannot see a release that no ledger lists. `EVIDENCE.md` says that the total covers the releases listed,
  and that any other release of these records is its owner's to declare.

### 10. What `EVIDENCE.md` says, in this order

1. The full-cover total: epsilon at delta, the split between `delta_c` and the approximate-DP part, the conversion's
   name and the orders' source.
2. Each full-cover entry: its release, its event, whether it was recomputed or checked, its unit and any conversion by k.
3. Each partial-cover entry, apart: its release, its event, what it leaves out, and the grade with its words.
4. What the total does not cover: releases not listed, whatever a partial-cover entry leaves out, and that the engine
   checked arithmetic and not training.

### 11. Vectors

Computed with the formula of section 3 in 60-digit `decimal` over the pinned orders, and equal within `1e-15` to the
same algorithm in binary64, as dp-accounting runs it:

| Ledger | delta | epsilon, the ledger | best order | `rho + 2 sqrt(rho ln(1/delta))` |
|---|---|---|---|---|
| `ZCDpEvent` rho 1 | `1e-5` | 7.077391578166641 | 4.2 | 7.786140 |
| `ZCDpEvent` rho 0.25 | `1e-5` | 3.188991562633588 | 7.2 | 3.643070 |
| `ZCDpEvent` rho 0.08 | `1e-6` | 1.897504059035025 | 13 | 2.182609 |
| `ZCDpEvent` rho 0.02 | `1e-6` | 0.899938504173218 | 24 | 1.071304 |
| `ZCDpEvent` rho 2 | `1e-9` | 14.150182513018306 | 4.1 | 14.875796 |
| `ZCDpEvent` rho `1e-7` | `1e-5` | 0.003603809677072 | 1024 | 0.002146 |
| rho 0.25, plus `EpsilonDeltaDpEvent` (0.5, `1e-7`) | `1e-5` | 3.690613, with `delta_c` `9.9e-6` | 7.2 | not defined |
| rho 0.01 at a finer unit, k 10 | `1e-5` | 7.077392, after rho 1 by group privacy | 4.2 | not defined |

The vectors file holds 30 digits of each. The change that builds the ledger checks every zCDP and Gaussian vector
against dp-accounting 0.7.0's `RdpAccountant` at the same orders within `1e-9`, the mixed ledger as never below it, and
every ledger as never below the library's `PLDAccountant` where that accountant supports the events, since a tighter
accountant can only report less. It adds Poisson-sampled Gaussian cases computed by the library, each with its
parameters.

## Threat model

The four steps of OWASP's Threat Modeling Cheat Sheet (CC BY-SA 4.0): decompose the application, identify and rank
threats with Microsoft's STRIDE categories as prompts, mitigate, then review and validate.

**1. Decompose.** Principals: the data owner, who releases profiles and models and keeps their ledger; a release's
author, who states its account; the engine, which grades the run; the person who reads `EVIDENCE.md`. Assets: the
truth of the grade and of the total it states. Flows: accounts from releases into the run's ledger, the ledger into the
grade and the ceiling, the grade into the evidence. Trust boundaries: a stated account against the engine's
recomputation, and the owner's word (which releases exist, which records they came from) against what the engine can
see.

**2 and 3. Threats and mitigations.**

| # | STRIDE | Threat | Mitigation | Test that checks it |
|---|---|---|---|---|
| L1 | Spoofing | An entry that claims to be a release it is not | entries carry release digests; the profile's entry is built by the engine from the pinned profile, a model's from the account `model.digest` binds | an entry naming another release's digest is refused |
| L2 | Tampering | An understated epsilon, rho or noise | every event recomputed; a stated loss below the recomputation refused | understatement tests; the dp-accounting comparisons of section 11 |
| L3 | Tampering | Losses summed wrongly: rho added to epsilon, a row's loss to a customer's, deltas at different splits | one currency, one conversion, basic composition only after it, the unit rule, one delta split | Hypothesis properties: the order of entries changes nothing, an added entry never lowers epsilon, a converted entry equals `rho k^2` |
| L4 | Repudiation | A release left out: a training run not charged, a model not listed | the owner's ledger charged before a record is read; a stated total below the engine's refused; counted once per digest; the evidence states what the total covers | broken-trainer tests: one that skips the charge, one that understates, one that lists a release twice |
| L5 | Information disclosure | A partial account read as a guarantee | the covers field; partial entries apart; `P1` with its words; never toward a floor or the ceiling; the no-total statement | a profile with noisy cliques beside exact counts: graded `P1`, printed apart, refused as a domain source and as a seed |
| L6 | Elevation of privilege | A large epsilon that meets a floor, or a bundle that buys a small epsilon with a large delta | the ceiling; `maximumLoss` only tightens, in epsilon and in delta; conversion at the smaller delta; `1e-9` when N is unknown | ceiling tests at 10 and just above it; a `maximumLoss` with epsilon above 10, or delta 0.5 with no N, or delta above `1/N^2`, each refused |
| L11 | Repudiation | Releases kept apart by leaving out their identifier | a missing `records` composes with the pinned profile | a generator account with no `records` is composed with the pinned profile |
| L7 | Denial of service | A ledger built to exhaust the engine: many entries, deep nesting, extreme numbers | the bounds of section 8; decimal traps; a refusal and never a hang | bound tests; Hypothesis over extreme parameters |
| L8 | Tampering | Two conversions in two places that disagree | one function; orders pinned in the vectors file; the evidence names the conversion; the per-release check named as a different, looser bound | the vectors; an evidence test for the conversion's name |
| L9 | Spoofing | Two ledgers of one set of records that disagree | a generator ledger naming the pinned profile's records must list its release | the disagreeing-seed test |
| L10 | Information disclosure | The records' identity leaked through the ledger | `records` is an identifier the owner chooses, never a digest of the records' content | a test that the ledger holds no digest computed from records |

What stays outside: releases that no ledger lists, and records named by two identifiers. The engine cannot see
either, and the evidence says the total covers what is listed.

**4. Review and validate.** The change that builds the ledger maps each row to its test in its description, and each
privacy claim it prints is read against this record before it merges.

## Consequences

- `EVIDENCE.md` leads with one total for the records a run rests on, and two releases of the same records are no
  longer stated as if each were alone.
- A run graded `P3` or `P4` by an account with epsilon above 10 no longer meets a `pii` or `phi` floor.
- A profile that publishes noisy cliques beside exact statistics is honest about it: `P1`, with what its account
  covers.
- The ledger's epsilon for a zCDP release is lower than the closed form `flux_stats.noise` uses to check that release,
  and the evidence names which conversion made each figure.
- No dependency is added. dp-accounting is a reference the tests compare against, run in an environment of its own.

## What would change this decision

- A tighter accountant made standard, such as privacy loss distributions for every event: the conversion would change
  in a new ledger version, with new vectors, and recorded ledgers would keep theirs.
- A public bound on group privacy for a subsampled curve: section 5 would convert such an entry instead of refusing it.
- Records whose identity the engine can check without reading them: section 1 would stop resting on the owner's word.

## Amendment of 2026-12-02: one lifetime budget, and a receipt

**The budget.** Every release of one set of records shares one lifetime budget, rho 1 under zero-concentrated DP,
and no option raises it. It is held in rho, release by release. A release counts by the rho its loss bounds: its
stated rho; a pure-DP epsilon (a Laplace of multiplier `m` has epsilon `1/m`, and `EpsilonDeltaDpEvent` at delta 0)
as `epsilon^2 / 2` (Bun and Steinke 2016, Proposition 1.4); a Gaussian of multiplier `m` as `1/(2 m^2)`; a discrete
Gaussian as `D^2/(2 s^2)` (Canonne, Kamath and Steinke 2020); a Poisson-subsampled Gaussian as its inner Gaussian,
since subsampling never raises a Renyi divergence; compositions add, and an entry at a finer unit of group `k` counts
`k^2` times. The pinned release counts by its stated loss's bound, which the profile reader has shown
bounds its parts, and by its parts' where the stated loss has none (an approximate-DP profile). A partial entry
counts too: its event bounds at least what it covers, so a set that holds one states its spend as a lower bound. A
`P4` generator whose account states a loss and no event enters no total a floor reads, yet spends its stated loss,
at the pinned profile's unit; a generator whose model digest is the pinned profile's is refused (`FLX-4006`). The
releases of one set of records may spend at most rho 1,
whatever floor the run must meet (`FLX-4010`, named by the rho spent). A release with no rho bound, an
approximate-DP event at a delta above 0, cannot be held to the budget and is
refused: the budget fails closed. So is a set of records the ledger cannot compose, with or without a floor, rather
than leaving its other releases unchecked. Measured as an epsilon at a delta instead, a Laplace release of epsilon 9.5
would pass under the ceiling at `1e-9` while spending rho 45; held in rho it is refused.

The built-in ceiling of section 7 becomes the smaller of epsilon 10 and the ledger's own conversion of rho 1 (section
3), at the same delta: about 9.52 at `1e-9` and 7.77 at `1e-6`; epsilon 10 binds only at a delta below about
`1.17e-10`. A `maximumLoss` may only tighten it: an epsilon above the built-in ceiling's, at the built-in delta or at
its own, is refused (`FLX-3105`), so a smaller delta buys no larger epsilon. A ledger past a ceiling a bundle tightens
is refused too (`FLX-4010`), and a run that must meet a floor of `P3` or `P4` is still refused a partial ledger or a
total outside the ceiling by the floor gate (`FLX-4005`). A release whose stated loss alone is past the budget is
refused when `plan` or `ship` reads it, before any row is made: a rho above 1, a pure-DP epsilon above `sqrt 2`, an
approximate-DP epsilon above the ceiling at its own delta, or a delta above `1e-6`; a `P4` generator's stated loss is
read the same way. The ledger's 30-digit noise multipliers may raise an exact rho by less than `1e-25` (a Gaussian
of scale 1 at squared sensitivity 2 has the irrational multiplier `1/sqrt 2`), and a spend within that of rho 1 is
within the budget. The fixed bound, set once and never raised, follows OpenDP's privacy filter and diffprivlib's
`BudgetAccountant`. `init` still authors a bundle from such a profile, since reading a release spends nothing; the
bundle cannot be planned.

**The receipt.** A plan whose run rests on a release with an account writes `privacy-receipt.json` beside `plan.json`:
the budget, the mechanisms the entries name, and per set of records what it spends in rho and its ledger as a privacy
statement carries it (PRIVACY-STATEMENT-SPEC.md section 3.4): unit, entries with their events in dp-accounting's
names, the pinned release entered with the event its stated loss defines, and the full-cover total, its epsilon
rounded up to six places and its deltas exact. A set of records with no entry that covers in full has no full-cover
total, so it is written under `uncovered`, its entries and no total. `plan.json` names the receipt's `jcs-document`
digest under `privacyReceipt`, and the run digest carries the same key, so the receipt is bound to the plan digest and
the run digest and travels with the run in the evidence pack. Both keys are present only for such a run, so every
plan of a run with no account, and every recorded plan, keeps its bytes; a new plan of a run that rests on a private
release gains the key, so its digest and run id differ from a plan made before it. `apply` refuses a run whose
receipt is missing, does not hash to the plan's key, writes a key twice or holds a value the canonical form cannot
hold, and a receipt
beside a plan that names none (`FLX-2102`); a replay and a clone copy the receipt into their scratch run with the
plan. The accountant is named by the arithmetic's version, `flux-ledger/1`, not the engine's, so an engine release
that keeps the arithmetic keeps the receipt's bytes.

## Amendment of 2026-12-03: a statement is checked against its run

`fluxsim verify --statement` reads a privacy statement (PRIVACY-STATEMENT-SPEC.md) signed in a DSSE envelope, bare or
in a Sigstore bundle of format v0.3, and verifies its one signature offline with the public key the reader gives
(Ed25519, or ECDSA over P-256 or P-384, the key cosign makes), over DSSE's pre-authentication encoding, never reading
the envelope again after it verified. A bundle that carries a certificate is a keyless signature, which needs a trust
root and a transparency log an offline reader does not hold, so it is refused as unverifiable here. The statement is
then held to every rule of section 5 by flux-stats's checker, the one implementation of them, with this record's
reader and composition as its ledger hooks, against the run: the bundle's `inputDigest`, the plan's digest, the
profile the plan pins. Its ledger must also be, after
canonicalisation, the ledger the run's privacy receipt holds for the same release (`receipt-ledger`): section 5 lets a
statement overstate its total, the receipt does not. Every rule broken, and every check that could not be made, is
named and refused (`FLX-4011`).

## Amendment notes elsewhere

ADR 0019, ADR 0020 and ADR 0032 each carry a dated note pointing here, since this record changes what each says about
totals, grades and a plugin's account.
