# Profile request: normative specification (formats 1-0-0, 1-1-0, 1-2-0, 1-3-0, 1-4-0 and 1-5-0)

A profile request lists what a profiler must measure for a bundle. `fluxsim init`, given a
FLUID contract and no profile, writes one (ADR 0018). A profiler reads it, measures exactly
the statistics, column metrics and fact shares it lists where the data lives, and writes a
profile (PROFILE-SPEC.md). `fluxsim init` then runs a second time, with `--contract` and
`--profile`, and writes the bundle. That second run also writes a request of its own, inside the
bundle directory as `requests/assumptions.profile-request.yml`, for exactly the statistics that would
replace the numbers it had to assume (PARAMETER-REGISTER-SPEC.md section 1.3): the same format,
with a table's `rowCount` and the metrics and statistics of the columns it names, and no
relationship and no fact.

A request holds names and registered identifiers and, from format 1-4-0, whole numbers that weigh
them against each other (section 9) and, from format 1-5-0, a decimal share step (section 10), and nothing else. It carries no record, no value of the data,
no budget and no answer: it is the list of questions. It is not one of the bundle's
documents, as a profile is not, so it is not an input of `inputDigest` (ADR 0006): the one `init`
writes with a bundle sits in the `requests/` subdirectory, which the loader does not read.

The reader is `flux_stats.request` in the flux-stats distribution, which a profiler imports
without the engine. Its refusal is `FLX-5038`.

## 1. The document

A request is one YAML document in UTF-8 text. It is read exactly, as a bundle's documents are
(`flux_stats.exact_yaml`): no float and no timestamp is built, an integer is whole, and the
read is bounded. A request holds at most 200 000 values once its aliases are written out,
nests at most 12 levels, writes out at most 8 MiB of characters, and uses no merge key. A
text that holds more than one document, or none, is refused. The reader is given the text of
the document and opens no file: reading a file, and holding it to a size, is the caller's.

| Key | Required | Holds |
|---|---|---|
| `_schemaURL` | yes | `https://agenticstiger.github.io/flux/engine/spec/profile-request/1-0-0/FluxProfileRequest.json`, or, for a request that asks for date pairs, a calendar or an exposure (sections 2 and 3) or uses an addition of section 6, `https://agenticstiger.github.io/flux/engine/spec/profile-request/1-1-0/FluxProfileRequest.json`, or, for a request that uses an addition of section 7, `https://agenticstiger.github.io/flux/engine/spec/profile-request/1-2-0/FluxProfileRequest.json`, or, for a request that uses an addition of section 8, `https://agenticstiger.github.io/flux/engine/spec/profile-request/1-3-0/FluxProfileRequest.json`, or, for a request that holds `weights` (section 9), `https://agenticstiger.github.io/flux/engine/spec/profile-request/1-4-0/FluxProfileRequest.json`, or, for a request that holds `tier`, `coarsening` or `transforms` (section 10), `https://agenticstiger.github.io/flux/engine/spec/profile-request/1-5-0/FluxProfileRequest.json`. Any other string is refused. It names the format and its version, as a profile's names its own; the reader compares the string, and no JSON Schema document is published for a request's format. |
| `contract` | no | `{ digest }`: the `jcs-document` digest of the contract the request was made from, so a profiler and `init` can tell that a request and a contract belong together. |
| `encoding` | no | `{ fractionalBits, rounding }`: the grid the profile's encoded quantities are formed on (PROFILE-SPEC.md section 2). `rounding` is `floor`. Absent means 16 fractional bits. |
| `tables` | yes | One entry per table, keyed by the FLUID `exposeId` (section 2). |
| `relationships` | no | The children-per-parent statistics asked of each declared relationship (section 3). |
| `facts` | no | The fact shares asked of the rules of the contract (section 4). |
| `queries` | no | Format 1-1-0: the consumers' queries a profiler answers (section 6). |
| `weights` | no | Format 1-4-0: how a profiler that releases under differential privacy should divide its budget among the classes of statistics asked, relative to each other (section 9). |
| `tier` | no | Format 1-5-0: `full` or `coarse`, how coarsely a profiler releases the sensitive columns (section 10). |
| `coarsening` | no | Format 1-5-0: limits that tighten the profiler's own for a coarse release (section 10). |
| `transforms` | no | Format 1-5-0: the columns a profiler transforms before it releases them, and how (section 10). |

A name (a table, a column, a rule, a fact) is a non-empty string of at most 512 characters, in
Unicode Normalization Form C, with no control, format or separator character. The one
separator a name may hold is U+0020, a plain space; any other, a no-break space and the line
and paragraph separators among them, is refused. `fluxsim init` applies these rules before it
writes a request (`flux_stats.request.check_request`) and refuses, as `FLX-5038`, a contract
whose table, column or fact name the reader would refuse, naming it. Every mapping
carries exactly the keys this page names; an unknown key is refused. A request holds at most
1 024 tables, 4 096 columns per table, 4 096 relationships, 4 096 facts, 32 statistics or
metrics per entry, 1 024 date pairs per table and per relationship, 1 024 calendar columns per table and 1 024
exposures per relationship.

## 2. Tables and columns

`tables.<exposeId>` holds `columns` and, optionally, `rowCount: true`, which asks the profile
for the table's row count and, in format 1-1-0, `workload` (section 6) and `datePairs`: a list of `{ start, end }`, two
different `timestamp` columns of the table, for each of which the profile states the days from
`start` to `end` and their order (PROFILE-SPEC.md section 5, `datePairs`). A pair is named once.
Also in format 1-1-0, `calendar` is a list of column names, each a `timestamp` column of the table
and named once: the profile counts its known values by month, day of week and hour of week
(PROFILE-SPEC.md section 5, `calendar`).

`columns.<name>` holds `domain` (`category`, `number` or `timestamp`, as in PROFILE-SPEC.md
section 5) and, optionally:

- `metrics`: names of registered column metrics (`count`, `nullCount`, `distinctCount`, `min`,
  `max`, `sum`, `quantiles`), each of which must apply to the column's domain (PROFILE-SPEC.md
  section 4);
- `statistics`: identifiers of registered statistics that read the domain: `mean/1`,
  `marginalHistogram/1`, `quantile/1` and `quantile/2` for a `number` or `timestamp` column,
  `levelHistogram/1` and `support/1` for a `category` column, and, in format 1-3-0, `nullCount/2` for a column of any domain (section 8).

A list names each entry once. A writer lists a table's columns, and the tables, in name order,
which is the order the reader gives them back in, so a request that is read and written again
is the same text; `fluxsim init` does.

## 3. Relationships

`relationships` is a list of `{ parent, child, statistics }`. `parent` and `child` are
`{ table, columns }`: a table of this request and key columns of it, the same number on both
sides. `statistics` are registered statistics over the number of child rows each parent row
has: `mean/1`, `marginalHistogram/1`, `quantile/1` and `quantile/2`. In format 1-1-0 a relationship
may also hold `dates`, a list of `{ parent, child }`: a `timestamp` column of the parent's table
and one of the child's, for each of which the profile states the days from the parent's date to
the child's and their order (PROFILE-SPEC.md section 5, `dates`). A pair is named once. Also in
format 1-1-0 it may hold `exposure`, a list of `{ start, end }`: `start` a `timestamp` column of the
parent's table and `end`, optional, another one. For each, the profile states how many child rows
have a parent whose start is known and the days those parents are active inside a window the
profiler states (PROFILE-SPEC.md section 5, `exposure`). A `(start, end)` pair is named once.

## 4. Facts

`facts` is a list of `{ name, table, rule }`. `rule` is the id of a rule that holds on rows of
`table`. A profiler measures, per fact, the number of rows that satisfy the rule and the
number that do not, and writes them as the profile's `invariants` entry of the same `name`
(PROFILE-SPEC.md section 5, format 1-2-0). A name is used once.

## 5. Compatibility

The format grows as the profile does (PROFILE-SPEC.md section 8): a minor version only adds,
and a document that uses an addition names its minor version in `_schemaURL`. Format 1-1-0 adds
`datePairs` and `calendar` to a table and `dates` and `exposure` to a relationship, and the `queries`
and `workload` additions of section 6, all optional, and changes nothing 1-0-0 says. A request that
asks for none of them is written as 1-0-0, byte for byte as before, so a profiler that reads only
1-0-0 reads every request that asks for none. A document that names 1-0-0 and holds an addition of
1-1-0 is refused with `FLX-5038`, naming the addition, since a reader of 1-0-0 would otherwise
ignore what it does not know. A request that names 1-0-0 or 1-1-0 and holds an addition of 1-2-0 is refused with `FLX-5038`, naming the addition and the format to name. A request that asks for none of the additions of 1-2-0 keeps the format it named before and its bytes. A request that names 1-0-0, 1-1-0 or 1-2-0 and holds an addition of 1-3-0 is refused with `FLX-5038`, naming the addition and the format to name, and a request that asks for none of the additions of 1-3-0 keeps the format it named before and its bytes. A request that names 1-0-0, 1-1-0, 1-2-0 or 1-3-0 and holds `weights` is refused with `FLX-5038`, naming the addition and the format to name, and a request that holds no `weights` keeps the format it named before and its bytes. A request that names an earlier format and holds `tier`, `coarsening` or `transforms` is refused with `FLX-5038`, naming the addition and the format to name, and a request that holds none of them keeps the format it named before and its bytes. A reader of format 1-5-0 reads formats 1-0-0, 1-1-0, 1-2-0, 1-3-0, 1-4-0 and 1-5-0 and refuses any other URL. Format 1-5-0 is defined here; the reader `flux_stats.request` reads formats 1-0-0 to 1-4-0 until its reader follows, and refuses any other URL.

## 6. Format 1-1-0: consumer queries and a column workload

Format 1-1-0 is the one new version of the request in its release. It also carries the date
additions (`datePairs` and `calendar`) that other changes of the release define, and this page
describes them where they land. The additions below belong to the consumers' queries (ADR 0028
section 6): `fluxsim init --consumers FILE`, given a contract and no profile, writes them.

**`queries`** is a list of at most 1 024 entries `{ name, sql, unit, groupBy }`, one per
calibration query that has a unit:

- `name` is a name (section 1), and each is used once.
- `sql` is the query's canonical text over the `exposeId`s of the request, in the DuckDB
  dialect, with its comments dropped. A text is at most 65 536 UTF-8 bytes, in Unicode
  Normalization Form C, with no control character but newline and tab.
- `unit` is `{ table }`, a table of this request, or `{ sql }`, the canonical text of a view
  (written under the same rules as `sql`). Exactly one of the two is given.
- `groupBy` is optional: a name, a column of the unit.

A query's text is the consumers' question: its literals come from the consumers, never from the
data. A query that is held out is never in this list (see below).

**`tables.<exposeId>.workload`** is a list of `{ columns, weight }`, the sets of columns that the
calibration queries read together in their predicates and groupings:

- `columns` names 1 to 8 distinct columns of that table, each listed in the request with the
  domain `category`, in sorted order;
- `weight` is a whole number from 1 to 1 000 000: the number of calibration queries that read
  exactly that set of the table's categorical columns;
- each set is listed once, and the list is sorted by `columns`; at most 4 096 sets per table.

The workload holds no value. A private release may weigh the marginals it selects by it; how a
profiler uses it is the profiler's.

**The held-out request.** When the consumers hold queries back to check a fit against, `init`
also writes `<directory>.held-out-request.yml` beside the profile request: one of the format its own
content needs (section 5; it names format 1-4-0 only when it holds `weights`, section 9) that lists only those queries, with the table of each unit under `tables` and no column
(`columns: {}`). A reader accepts an empty `columns`. Its answer is a separate profile document,
which `verify` and `calibrate` read, and which no bundle pins. `init` never overwrites either file.

**What a profiler owes.** For each query of `queries`, and for each query of the held-out
request, the profiler answers with a `levelHistogram/1` over `["false", "true"]` in the
profile's `queries` section under the same `name`, grouped per `groupBy` when the entry has one
(profile format 1-3-0): `k` is the number of records of the unit, and the `true` count is the
number of rows the query returns. Each entry is untrusted text. The profiler checks it again
under ADR 0028 section 2, and runs it under the locks of section 3 or stronger ones. Its
disclosure checks look at the queries as a set and not one at a time, because two queries that
differ by one literal can reveal one record by differencing.

## 7. Format 1-2-0: rank correlations, clique columns and grouped relationships

Format 1-2-0 holds everything 1-1-0 does and adds four optional keys, which ask for the statistics of profile
format 1-4-0 (PROFILE-SPEC.md). A request that uses any of them names
`https://agenticstiger.github.io/flux/engine/spec/profile-request/1-2-0/FluxProfileRequest.json`. A request
still holds names and registered identifiers only, and no budget: how much noise to add, and where, is the data
owner's choice, stated in the profile. From request format 1-4-0 a request may weigh classes of statistics
against each other (section 9), which is still no budget.

- `tables.<exposeId>.rankCorrelations`: a list of `{ "definition", "columns" }`. `definition` is `kendallTau/1`
  or `spearmanRho/1`, each at most once per table. `columns` names 2 to 64 distinct columns of the table, each
  listed in the request with the domain `number` or `timestamp`. The profile states the statistic over every
  pair of them (PROFILE-SPEC.md section 5).
- `tables.<exposeId>.cliqueColumns`: a list of the columns of the table that a profiler may join into cliques,
  `category`, `number` or `timestamp`, each named once, at most 1 024. The profiler chooses the cliques, their
  method and the bins of a number column, and states them (PROFILE-SPEC.md section 5a).
- `relationships[].groupBy`: a list of columns of the relationship's parent table, each named once, at most 64.
  The profile states the relationship's statistics grouped by each (PROFILE-SPEC.md section 5): by its levels for
  a `category` column, and by bins the profiler chooses for a `number` or `timestamp` column. The request carries
  column names only, so a profiler should cut a relationship's `groupByBins` on the parent column's own histogram
  bins: `fluxsim init` draws children per parent given a number column only when the grouping's bins are those
  bins, and sets any other grouping aside, with the reason in the ledger.
- `relationships[].linked`: a list of `{ "column", "parentColumn" }`, a column of the child table and one of the
  parent table, each pair named once, at most 1 024. The profile states the child column's statistics grouped by
  the parent column through this relationship (`groupByLink`, PROFILE-SPEC.md section 3).

A name that no column of its table holds is refused with `FLX-5038`, naming where.

**What `fluxsim init` asks for.** Given a contract and no profile, `fluxsim init` writes a request of format 1-2-0
only when it asks for one of the keys above and for nothing of section 8 (a contract that declares a validity window
makes it format 1-4-0, sections 8 and 9), and a request with none of them keeps its bytes and the format it named before. For each table it asks for `kendallTau/1` over the number and timestamp columns it would draw from
histograms (at most 64, and none when the table has fewer than two), and names as `cliqueColumns` the columns a
clique could hold that the contract requires, since a clique column holds no null (at most 1 024, and none when the
table has fewer than two). For each relationship it could lay
out on the counted layout, one column on each side and to another table, whose foreign key no key, other
relationship or rule of the contract sets, it asks to be grouped by every column its parent draws (at most 64) and
lists as `linked` the pairs of a child column and a `category` column of the parent (at most 1 024). A column that a
key, a relationship, a rule or a hidden or identifier column of the contract sets is asked for none of these. The
request holds candidates: which of them a profile answers, and so which `init` draws that way, is the profile's.

When the profile answers, `init` reads its rank correlations into one copula for each table and its grouped
histograms of children per parent into the `given` of a `counts` entry. A column is left out of the copula when
two independent draws of it are equal with probability at least 1/20, the sum over its bins of the squared share of
a bin divided by the number of grid values in it, since the statistics carry no tie correction. The copula's
measure is Kendall's when the profile publishes it for any pair of the copula's columns, and Spearman's
otherwise. The ledger of `init` says why each statistic was used or left unused (the reference
[How init reads a profile](../reference/how-init-reads-a-profile.md)).

## 8. Format 1-3-0: a history and a null count

Format 1-3-0 holds everything 1-2-0 does and adds two optional asks (PROFILE-SPEC.md): `history`, which a profile
answers from format 1-3-0 and with noisy members from format 1-5-0, and `nullCount/2`, which belongs to profile
format 1-5-0. A request that uses either names
`https://agenticstiger.github.io/flux/engine/spec/profile-request/1-3-0/FluxProfileRequest.json`. A request still
holds names and registered identifiers only, and no budget; request format 1-4-0 adds relative weights (section 9).

- `tables.<exposeId>.history`: an object, `{}` to ask with the defaults. It asks the profile for the history of the
  table (PROFILE-SPEC.md section 5). Its entity, start and end are not in the request: they are the contract's, the
  validity window and the natural entity of the expose, and the request's `contract.digest` names that contract. A
  profiler refuses the ask when the contract declares no window for the table. The object holds one optional key,
  `columns`: a list of column names, the candidate tracked columns. Each is a `category` column of the table other
  than its entity, start and end columns, each is named once, and the list is in name order. When `columns` is
  absent the candidates are the contract's categorical columns of the table other than those three.
- `columns.<name>.statistics` may list `nullCount/2`, for a column of any domain. The profile states, for the column,
  the rows where it is known and the rows where it is NULL (PROFILE-SPEC.md section 3a).

A `history.columns` name that is not a column of its table is refused with `FLX-5038`, naming where. Whether a name is the
entity, start or end column is the profiler's to refuse, against the contract. A request that names 1-0-0, 1-1-0 or
1-2-0 and holds either ask is refused with `FLX-5038`, naming the addition and the format to name.

**What `fluxsim init` asks for.** Here a table whose contract declares a validity window is one whose expose
declares exactly one natural entity, and a start and an end of its validity window that are two columns of one `DATE`
or `TIMESTAMP` type: the three a history is read over. `init` asks no history of any other table. It asks
`history: {}` of such a table in these cases:

- The first request, written from a contract alone, asks it of every such table. So a first request for a contract
  that declares a validity window asks a history, holds `weights` and names request format 1-4-0 (section 9), and
  one for a contract that declares none keeps the format and the bytes it had.
- A request `init` writes beside a bundle (the one for the assumptions, above) asks it only of the tables it already
  holds. It asks it of each such table for which the profile publishes no `history` member. When the profile has a
  `privacy` block (a private release), it asks it of every such table, whether or not the profile publishes a
  `history` member for it. A request beside a bundle that asks a history holds `weights` and names request format
  1-4-0 (section 9) only when the profile has a `privacy` block; beside a profile released exactly it holds none and
  names 1-3-0.

`nullCount/2` is asked only for a private release: a request `init` writes beside a bundle then asks it for each
column of a table it holds that the contract does not make required. The new `nullCount/2` follows the column's other
statistics, so no pointer a `replacedBy` names moves. A request that asks `nullCount/2` and no history names 1-3-0.
Every other request that asks for neither addition keeps the format and the bytes it had. A first request asks for no `nullCount/2`; its `cliqueColumns` list changed as section 7
says, only the columns the contract requires.

## 9. Format 1-4-0: relative weights for the budget

Format 1-4-0 holds everything 1-3-0 does and adds one optional key at the top of the document, `weights`. A request
that holds it names `https://agenticstiger.github.io/flux/engine/spec/profile-request/1-4-0/FluxProfileRequest.json`.
It asks a profiler that releases under differential privacy (PROFILE-SPEC.md section 3a) to divide its budget among
the classes of statistics below in the proportions it gives. It asks for no statistic of its own, changes nothing a
profile states, and means nothing to an exact release.

**`weights`** maps a class to its weight, a whole number from 1 to 1 000 000. Only the ratios matter:
`{ columns: 1, history: 3 }` and `{ columns: 2, history: 6 }` ask for the same split. The classes are closed, and each
names the asks of the document it covers:

| Class | Covers |
|---|---|
| `cliques` | each table's `cliqueColumns`: choosing the cliques and measuring them |
| `columns` | each table's `rowCount`, and each column's `metrics` and its `statistics` other than `nullCount/2` |
| `dates` | each table's `datePairs` and `calendar` |
| `history` | each table's `history` |
| `linked` | each relationship's `linked` |
| `nullCounts` | each column's `nullCount/2` |
| `queries` | `queries` |
| `rankCorrelations` | each table's `rankCorrelations` |
| `relationships` | each relationship's `statistics`, `groupBy`, `dates` and `exposure` |

A class is asked when the document holds at least one of the asks it covers: a non-empty list, a `history` object or
`rowCount: true`. `weights` names every asked class and no
other class. An unknown class, a class that is not asked, and an asked class it does not weigh are each refused with
`FLX-5038`, naming the class. `facts`, `workload`, `contract` and `encoding` belong to no class and take no weight: a
fact's share is never released with noise (PROFILE-SPEC.md section 3a), and the others ask for no statistic. A writer lists the classes in name order. A held-out request (section 6) asks only
`queries`, so its `weights`, when it holds any, name `queries` alone.

```yaml
_schemaURL: https://agenticstiger.github.io/flux/engine/spec/profile-request/1-4-0/FluxProfileRequest.json
tables:
  leases:
    rowCount: true
    columns:
      status: { domain: category, statistics: [levelHistogram/1] }
    history: {}
weights:
  columns: 1
  history: 1
```

**How a profiler splits.** Before it reads any record, a profiler plans which statistics it releases with noise, from
the contract, this document and its owner's settings alone. Let `C` be the classes of which that plan releases at
least one noisy statistic, and `W` the sum of their weights. When `C` is empty there is nothing to split, and the
weights are set aside. Each class `c` of `C` receives the share `w_c / W` of the
total (the profile's `privacyLoss`: `rho` under zero-concentrated DP, and `epsilon` and `delta` each under approximate
DP), and a class outside `C` receives none. The profiler divides a class's share among the statistics of that class
and the steps that serve them (choosing the cliques serves `cliques`) as it would divide a total without weights.
Each noisy statistic states its part in its own `privacyLoss` (PROFILE-SPEC.md section 3a), so the profile shows the
split it was made with, and the plan a profiler prints before it reads records shows each class's share of the
owner's total. A share may be rounded down and never up, so the parts never add up to more than the total. A
statistic the profiler withholds after it has read records keeps its share unspent: what the records hold never
moves a share to another class.

**What a request still does not hold.** No total, no noise scale, no mechanism, no absolute share and no value of the
data.
The weights are a consumer's relative priorities, chosen from the contract and from public information, before and
apart from any record. They are not a budget. Whatever they are, the parts add up to at most the owner's total, since
the loss of a release is the sum of its parts (ADR 0019): weights move accuracy from one class of statistics to
another, and never the loss of the release. A request is untrusted input to the owner: a consumer that puts nearly
all of its weight on one class gains precision there and loses it everywhere else, within the same total, and the
owner's other checks (the disclosure checks on queries of section 6 among them) apply as before.

**The owner decides.** The weights are an ask, not a rule for the owner. The owner may follow them, replace them with
weights of its own for the same classes, or set them aside and split as it would without them; it may also decline
to release for a request whose weights it will not follow. Which it did, and each class's share, belong in the owner's
own record of the release, which stays with the owner and which the engine does not read; the profile shows the
result in the share each noisy statistic states. A request with no `weights` leaves the split to the profiler, as before.

**What `fluxsim init` asks for.** `init` writes `weights` in a first request that asks a `history` (section 8), and in
a request beside a bundle that asks a `history` when the bundle's profile has a `privacy` block, and in no other. The members of a history are what it reads to draw versions, and a member that stays inside the noise is read
as withheld, so `init` asks, as a default inside the owner's total that the owner's own weights replace, at least half
of the budget for them (exactly half when the profiler releases a noisy
statistic in every class asked, more when it releases none in some): each class the document asks something of other than
`history` has weight 1, and `history` has the number of those classes as its weight, or 1 when it is the only class.
A first request for a contract whose versioned table also asks for rank correlations and clique columns holds
`weights: { cliques: 1, columns: 1, history: 3, rankCorrelations: 1 }`. Any other request `init` writes holds
no weights, and keeps the format and the bytes it had.

## 10. Format 1-5-0: a tier and transforms

Format 1-5-0 holds everything 1-4-0 does and adds three optional keys at the top of the document: `tier`, `coarsening`
and `transforms`. A request that holds any of them names
`https://agenticstiger.github.io/flux/engine/spec/profile-request/1-5-0/FluxProfileRequest.json`. They ask a profiler how
confidential its release should be (PROFILE-SPEC.md section 5c). They ask for no statistic of their own, and they mean
nothing to a profiler that releases nothing about a sensitive column.

**`tier`** is `full` or `coarse`. Absent means `full`. A profiler that cannot release the tier refuses such a request before
it reads a record.

**`coarsening`** holds `maxBins`, `maxLevels` and `shareStep`, each optional, with the bounds and the meaning they have
in PROFILE-SPEC.md section 5c. It is allowed only with `tier: coarse`. A profiler has limits of its own and applies the
stricter of its own and a request's: a request tightens a limit and never loosens it, and a limit it leaves out is
the profiler's. For `maxBins` and `maxLevels` a smaller value is stricter, and for `shareStep` a larger one.

**`transforms`** is a list of one or more `{ table, column, kind }`. `table` is a key of `tables`, and `column` a column
that entry names. `kind` is `scale` for a `number` column, `shift` for a `timestamp` column and `permute` for a
`category` column. A column is named once, and the list is sorted by `table` and then by `column`. A request names a
transform and never its parameter: no factor, no offset, no permutation and no secret. A profiler forms the families
from the contract and draws each parameter from a secret that stays with its owner (PROFILE-SPEC.md section 5c).

A profiler that answers writes a `confidentiality` block that names the tier it released, and holds each transform it
applied. It may state more than a request asks for and never less: a profile that answers a coarse request is coarse,
and each transform a request names is in the profile's `transforms`. A profiler that answers a transform states, for
that column, a sensitivity of `confidential` or `restricted`, or its table's classification is one of them, since a
transformed column is sensitive (PROFILE-SPEC.md section 5c). The reader refuses with `FLX-5038`: a tier that is
neither `full` nor `coarse`, a `coarsening` beside any other tier, a limit outside its bounds, a transform of a column that
`tables` does not name or whose kind does not fit its domain, a column named twice, and a `transforms` list that is
empty or not sorted.

```yaml
_schemaURL: https://agenticstiger.github.io/flux/engine/spec/profile-request/1-5-0/FluxProfileRequest.json
tables:
  dues:
    rowCount: true
    columns:
      amount: { domain: number, metrics: [sum], statistics: [marginalHistogram/1] }
      paid_on: { domain: timestamp, metrics: [min, max] }
tier: coarse
coarsening:
  maxBins: 4
transforms:
  - { table: dues, column: amount, kind: scale }
  - { table: dues, column: paid_on, kind: shift }
```

**What a request still does not hold.** No factor, offset or permutation, no secret and no value of the data. The tier and
the transforms are a consumer's ask, chosen from the contract and from public information, before any record is read.
