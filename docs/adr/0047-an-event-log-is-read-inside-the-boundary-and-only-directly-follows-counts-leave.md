---
title: "ADR 0047: an event log is read inside the boundary"
---

# ADR 0047: an event log is read inside the boundary and only directly-follows counts leave

## Status

Accepted 2026-12-20. It builds on the boundary side of [SEAM-FIDELITY-SPEC.md](../spec/SEAM-FIDELITY-SPEC.md) section 4,
which reads one record set from a `file://` slice and lets only aggregates cross, and on the file rules of
`flux_engine.safeio`. It adds an input and one function. It adds no property kind, no profile format and no command.

## Context

The boundary reads a table: one JSON object per line. A great deal of what an owner holds is not a table. It is an
event log, where events of several activities touch several objects (an order, its items, the invoice) and the order
in which the activities happen to one object is the thing worth keeping. A twin that gets every column's marginal right
and the order of activities wrong is not a faithful twin of that data.

The open standard for such a log is OCEL 2.0, the object-centric event log format (specification at ocel-standard.org,
paper arXiv 2403.01975, licensed CC BY 4.0). It has a JSON serialisation with four top-level lists: `objectTypes`,
`eventTypes`, `objects` and `events`, where an event names the objects it touches in `relationships`. The standard
defines the format, not a licence for any code, and the Python libraries that read it are not usable here (see Prior
art).

An event log is records, so it stays inside the boundary. The question is what may leave.

## Decision

- **Input.** `flux_engine.concordance.boundary.ocel.read_ocel_log` reads an OCEL 2.0 JSON log from a `file://` URL. It
  reads only the names in `objectTypes` and `eventTypes`, each object's `id` and `type`, and each event's `id`, `type`,
  `time` and `relationships`; an event with none touches no object. Attributes are bounded in size and otherwise ignored.
- **Output.** `directly_follows_counts` returns, for each declared object type and each declared edge `(a, b)`, how
  often activity `b` directly follows activity `a` on the same object. It is an integer per edge, keyed by the declared
  names in Unicode normal form C. No id, time or attribute is in it, and every declared edge is in it, at zero when nothing followed.
- **Order.** The events of one object are ordered by instant, then by position in the file. An instant is an RFC 3339
  date-time with an offset and at most millisecond precision, read as the virtual clock reads one. An event that names
  an object twice counts once for it.
- **Declarations.** The caller names the edges per object type. Only those edges are counted. An event of any other
  activity is not counted but stays in its object's sequence, so it still separates the events around it: with `A`, `C`,
  `B` on one object and only `(A, B)` declared, the count is zero, and with `A`, `B` it is one. A declared object type or
  activity the log does not hold gives zeros and no refusal, so the returned counts say nothing about what the log holds
  beyond the counts that were asked for (how long the call takes is not hidden). A declaration whose names collide after normalisation (an activity spelled two ways,
  one object type given twice) is refused, because two spellings of one name would be two keys over one count, and so is
  a declaration of the wrong shape.
- **Additivity.** Counts are a sum over objects, so counts over logs that hold disjoint objects add up. A partition must
  hold every event of each of its objects, and an event that touches objects in two partitions is written out in each
  with only the objects that partition holds, because a reference to an object the log does not hold is refused. A partition keeps the file order of events at one instant.
- **Hostile input.** The file is opened through `safeio` (no link, a regular file) after the scheme rule of the slice
  reader. Its size, and the count of its lists and objects, are bounded before it is parsed. Events, objects, relationships,
  nesting depth and string length are bounded, with defaults a caller may raise. A non-finite number and a key that appears twice are refused. A number
  with a fraction or an exponent is never read as a binary float. Every refusal is `FLX-5043`, names the file and the
  place inside it, and repeats no value from the file; it also carries no exception that holds the text it came from, and the
  frame it is raised from holds only the URL and the bounds. The path must be absolute; a URL with a control character, a
  space, a `?` or a `#` is refused, because parsing would drop them (a file name that holds one is percent-encoded); and the last part of the path must not be a
  link (a link in a directory above it is followed, as in `safeio`). A document that is not a JSON object is refused.

## Prior art

- The standard library `json` module, which this uses: `parse_constant` refuses `NaN` and the infinities,
  `object_pairs_hook` refuses a repeated key. Its documentation warns that it limits neither size nor nesting for
  untrusted text, so the reader bounds both itself.
- `pm4py` reads OCEL 2.0 and discovers an object-centric directly-follows graph. Its licence is AGPL-3.0, so it is not a
  dependency; the definition of the count is adapted.
- `ocpa` states GPL-3.0 in its repository and MIT in its package metadata, so it is not used.
- The `ocel-standard` package is GPL-3.0 and predates OCEL 2.0.
- `ijson` and `json-stream` can refuse an oversized array before it is built, but each is a new dependency for a reader
  that must stay on the standard library. The byte bound does that work here, and the limit of that is stated in the
  module.

## Consequences

- The counts are exact. A count over few objects can say something about them, so none is published until a rule for
  that exists. That rule, the statistic kind that carries these counts into the fidelity block and the profile, and the
  profile format it needs are a separate decision.
- Only the JSON serialisation is read. XML needs a hardened parser and SQLite is a binary format read from an untrusted
  file; each is a decision of its own.
- A log with sub-millisecond instants is refused. Round the instants where the log is made.
- Nothing in a run, a plan or a digest changes.

## Amendment 2026-12-21

The result of `directly_follows_counts` also holds, for each declared edge, how many distinct objects took that step at
least once (`objects`). The counts are unchanged. The number of objects is what a disclosure floor is held to, since one
object that repeats a step makes a count that no other object stands behind. It does not leave the boundary on its own.
[ADR 0050](./0050-directly-follows-counts-leave-as-one-document-with-the-floor-the-owner-sets.md) writes the counts as one
document and sets the floor.
