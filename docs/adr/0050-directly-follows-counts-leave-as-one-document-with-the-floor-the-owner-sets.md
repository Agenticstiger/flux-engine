---
title: "ADR 0050: directly-follows counts leave as one document"
---

# ADR 0050: directly-follows counts leave as one document, with the floor the owner sets

## Status

Accepted 2026-12-21. It builds on [ADR 0047](./0047-an-event-log-is-read-inside-the-boundary-and-only-directly-follows-counts-leave.md),
which reads an event log inside the boundary and lets only counts leave, and on
[ADR 0048](./0048-a-boundary-state-is-written-as-one-document-that-names-its-format.md), which writes what leaves a table
as one document that names its format. It adds a declaration file, a counts document, a floor and one command. It
changes no statistic, no digest, no gate and no recorded run.

## Context

[ADR 0047](./0047-an-event-log-is-read-inside-the-boundary-and-only-directly-follows-counts-leave.md) made the counts. The
function returns exact integers, and the record said that none is published until a rule for that exists, because a count
over few objects can say something about them, and a count made by one object that repeats a step says something about
that object. Nothing wrote the counts to a file. An owner who wants to send out what
the log says about the order of steps had a function and no way to hand over its result, and no way to say which steps
to count except a Python mapping.

The counts are the first thing in the boundary meant to leave that the owner cannot read before it goes. A table's
statistic is a closed list. The counts depend on the question, and an edge that few objects took in a large log is the owner's to find.

## Decision

- **The question is a file.** The owner names object types and, for each, the `(from, to)` activity pairs to count in a
  JSON declaration of one format and version, `event-log-declaration/1-0-0`, named by `_schemaURL` and compared exactly.
  Every member is text or a list: a number anywhere in the file is refused, so there is nothing to round and the whole
  question can be read. Members are closed at every level. The file is read as hostile input: a regular file only, never
  the file itself never a link, no byte order mark, no key twice, and bounds (1 MiB and 100,000 brackets before it is parsed;
  nesting of 6, names of at most 256 characters, 64 object types and 256 edges each once it is, the byte bound keeping
  memory in check). Names are put in Unicode normal form C, and an object type
  twice, an edge twice, an object type with no edge and two spellings of one name are refused. A refusal is `FLX-5045`,
  names the file and the place, and never repeats a value of the file.
- **The answer is one document.** `fluxsim boundary count` writes `boundary-counts/1-0-0`: the rows of
  `DirectlyFollowsCounts.to_document` (every declared edge, in order, zeros kept), the digest of the declaration in normal
  form C with its object types and edges sorted, and the floor. It is in the same envelope as the state document
  (`_producer`, `_schemaURL`), is written the same way as the state document: staged, linked into place under a name nobody holds with mode 0600,
  and read back by its reader before it is written. The reader is strict: closed members, bounds, integers of 0 to 2^53 - 1, rows in order and not
  repeated, at most 16,384 rows. A refusal is `FLX-5044`, whose title now says a boundary document, since it covers both.
- **The digest names the question.** The digest is `sha256` over the RFC 8785 bytes of the declaration as the reader
  normalised it (`_schemaURL` and the object types sorted by name, each with its edges sorted by `from` and then `to`,
  every name in Unicode normal form C, sorted by code point), so the same question has the same digest whatever the order,
  the white space or the Unicode form of the file. Every declared edge is a row, so the declaration is the rows and the
  digest is computed from them: the reader recomputes it and refuses a document whose digest is another question's. It
  holds nothing beyond the declared names, and it is not a commitment to the log.
- **The floor.** `--min-count N`, from 1 to 1,000, is the fewest objects the owner lets stand behind an edge, and it is 5
  when not given. It is held to the number of distinct objects that took the step, and not to the count, because one object
  that repeats a step makes a count that no other object stands behind. An edge that from 1 to `N - 1` objects took
  refuses the whole document, nothing is written, and the refusal names the object type and the two activities and never
  a count or a number of objects. An edge no object took passes, and so does an edge that `N` objects or more took. A zero
  is exact: it says that no object of that type took that step, and a declared name the log does not hold also gives
  zero, so a zero says nothing about which names the log holds. The document records `N` in `minCount`. It does not say
  how many objects stand behind a count, so the reader refuses a document that holds a count from 1 to its own
  `minCount - 1`, which is all it can check; a count is never fewer than the objects behind it, so a document written under
  the floor passes that check.
- **What the floor counts.** It counts objects of the declared type. It does not count the people or units behind them: one
  borrower who holds five loans is five objects. The owner picks the object type that is the unit to protect. It also
  does not bound how much one object contributes to a count above the floor: five objects with a count of 1,004 show that
  at least one repeated the step often. A threshold on contributors does not cover that, and the owner reads a count with
  that in mind.
- **What the floor is not.** It is a threshold on one document. It does not stop a reader who holds two documents over
  logs that overlap from subtracting one from the other, and it is not noise: it keeps an edge that few objects took out
  of a document, not a difference between two documents. The refusal says which edges were small, so it stays on the
  owner's side, and a document written again without such an edge shows, to anyone who knows the question, that the edge
  was small. The command, the reference page and the how-to say so.
- **Nothing of the log is in it.** No id, time, attribute, size, number of events or objects, and no path. A count above
  the floor bounds the log's size from below, as any count does. The command makes no state directory, no vault and no
  blinding value: the counts are exact integers and nothing commits to them.
- **One command group.** `fluxsim boundary count` sits beside `commit`. The two share a writer, an envelope and a
  refusal code, and differ in what they read, so they are two subcommands and not one with an exclusive flag.

## What moves

- Nothing that exists. No statistic, digest, gate, plan or run changes. The result of the function of [ADR 0047](./0047-an-event-log-is-read-inside-the-boundary-and-only-directly-follows-counts-leave.md) also holds the number of objects behind each edge, and its counts are unchanged.
- The title of `FLX-5044` becomes "a boundary document cannot be written or read". The code is not released under the old
  title.
- `FLX-5045` is new, and so are the two formats, the command and the pages that describe them.

## Prior art

- The input is the OCEL 2.0 JSON format (Berti and others, arXiv:2403.01975, with its four top-level arrays and an
  `objectId` and qualifier on each relationship), as [ADR 0047](./0047-an-event-log-is-read-inside-the-boundary-and-only-directly-follows-counts-leave.md)
  reads it. The declaration of the edges is new. The tools looked at discover every edge of a log and count it in
  more than one way: the object-centric directly-follows graph of the pm4py library (AGPL-3.0-or-later, not used as a
  dependency) counts event couples, unique objects and total objects, and its `.dfg` file holds one untyped graph with
  no object type and no choice of edges. No exchange format for a typed set of edges to count was found, so a small
  declaration of text only is justified. The counting rule here is the one of ADR 0047, written out and tested, and
  not that of a tool.
- Minimum counts are an old rule of statistical disclosure control, and the figure differs by agency. The Handbook on
  Statistical Disclosure Control (Hundepool and others, 2nd edition) gives a minimum frequency of 3 as the normal setting. The UK Office for National Statistics
  describes a rule that suppresses counts below 10 and rounds the rest to 5, the US Centers for Medicare and Medicaid
  Services do not report a cell of 1 to 10, and OpenSAFELY redacts counts of 7 or fewer, after redacting counts of 5 or
  fewer. A default of 5 is within that range, and the owner may set any floor from 1 to 1,000, which the document
  records. A zero is not suppressed, as in the CMS rule.
- A threshold on one release does not protect against two. Dwork and Roth (2014) show a differencing attack on
  summary statistics over large sets; Dinur and Nissim (2003) show that answers to many counting queries with small
  error let a reader rebuild the data; the Handbook adds secondary suppression for a cell that a total gives away; and
  the CMS and OpenSAFELY rules bar a cell that another cell derives. The floor here is per document, and the ADR, the
  reference page and the how-to say so. Differential privacy (the Apache-2.0 library of Google, and the accounting in
  `dp-accounting`) is the tool that bounds many releases, at the cost of exact counts, and it is not used here.
- Open-source libraries for disclosure control look at tables and not at a document that must be refused whole. ACRO
  (MIT) checks a cell threshold of 10 by default on pandas outputs and, by default, does not suppress. `sdcMicro` and
  `sdcTable` are GPL R packages. None writes a declaration digest or a floor into its output, and the check here is one
  loop that refuses a document, so none is used.

## Consequences

- A document of counts can be handed over, read by a program in another language from a published schema, and refused
  when it is not the format it names.
- An edge that few objects took in a large log refuses the whole document. The owner learns which edge, drops it from the
  declaration, and runs again; or lowers the floor and the document says so.
- The floor of 5 is a default and not a proof. An owner who must hold a higher floor for a dataset sets it, and the
  document carries it.
- A later change that adds a property kind over directly-follows counts, or a commitment over them, adds it as a format
  version of its own.
