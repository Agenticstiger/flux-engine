---
title: "ADR 0038: a Kafka sink with keyed, exactly-once streams"
---

# ADR 0038: a Kafka sink keys every record by its entity, delivers each stream exactly once in event time, writes a history's changes in Debezium's envelope, paces outside the digest, and sends only what its audience may see

## Status

Accepted 2026-11-24. Builds on [ADR 0017](./0017-an-entity-is-a-chain-of-versions.md) (an entity is a chain of
versions), [ADR 0020](./0020-privacy-grades.md) (privacy grades), [ADR 0027](./0027-a-history-projects-snapshots-events-and-periods.md)
(a history projects a snapshot, change events and periodic rows) and
[ADR 0031](./0031-the-report-the-story-and-publishing.md) (sinks take credentials only from the environment).

**Amended 2026-11-29:** a living clone keeps its progress on a compacted topic of its own (see the amendment of
that date).

**Amended 2026-12-17:** a topic keeps the stream it was sent: the sink creates topics without a retention limit and
refuses a topic whose retention would delete the stream; and on three brokers or more a topic keeps three replicas and
needs two in sync (see the two amendments of that date).

**Amended 2026-12-20:** a login that must stay on this machine is given the addresses its target's names were judged
to be, and the text of the check of the advertised brokers says when that check runs (see the amendment of that date).

**Amended 2026-12-20:** the sink logs in with a token from an identity provider (SASL/OAUTHBEARER), presents a client
certificate (mutual TLS), and sends a bearer token and a client certificate to a registry (see the amendment of that
date).

**Amended 2026-12-22:** a keyed entity stream may be written to a compacted topic (`compact.EXPOSE`), an event history
or a table whose keys repeat is refused on a compacted topic, `retention` applies to topics that delete and is said to
be left out on a compacted one, a large stream on one partition is logged, and records may name the run's lineage job
and dataset (`lineage-headers`) (see the amendment of that date).

**Amended 2026-12-23:** a snapshot whose key leaves out a column of its history's entity is refused, and so is a table whose
rows come from the scenario on a compacted topic (see the amendment of that date).

**Amended 2026-12-25:** a record whose time the topic's limits refuse stops its stream before the first record is sent,
wherever in the stream it comes (see the amendment of that date).

## Context

A simulation lands in files, databases, Iceberg and Delta through the sinks of `flux_engine.sinks`. Kafka is where
many consumers read data: keyed records in the partitions a Java producer would choose, event time in the record
timestamp, values in a schema registry's schemas, a table's changes as change-data-capture records, and no duplicates
when a delivery is retried. A sink that writes that shape lets those consumers read synthetic data with the code
they already run. Two rules hold for every sink and shape this one. The rows a sink receives are the digest's own
pre-image, so nothing a sink does (how fast, in what order, through which client) may change them. And a run's privacy
grade (ADR 0020) says what its numbers rest on, so a stream for readers outside the data's owner must carry the grade
those readers need.

## Decision

### 1. The sink and its target

`fluxsim run BUNDLE --sink kafka:HOST:PORT[,HOST:PORT...]` delivers every stream of the run to the Kafka cluster
those bootstrap servers name. The sink is the optional `[kafka]` extra, on confluent-kafka-python 2.16 (Apache-2.0,
over librdkafka), a built-in sink of `flux_engine.sinks.registry` that needs the extra the way the Delta sink needs
`[publish]`: its factory is imported only when it is selected, so listing sinks and every run without it load none of
confluent-kafka, and selecting it without the extra is `FLX-3501`, naming `pip install 'flux-sim-engine[kafka]'`.
Its settings are `--sink-opt
KEY=VALUE`, a closed set (section 12); an unknown one is `FLX-3504`, as for every sink. Nothing is contacted until
every check that needs no network has passed: the options when the target is opened, before the run, and the gate
(section 2) and each stream's declarations (sections 4 to 7) when the sink is built for a stream, before any row.

### 2. The audience gate

Every Kafka target declares its audience, `--sink-opt audience=internal` or `audience=external`; there is no
default, and a target without one is `FLX-3504`. Internal readers work for the data's owner; external readers do
not. The minimum grade is `P1` (checked) for an internal audience and `P3` (differentially private marginals) for
an external one, compared in ADR 0020's order, so `P3`, `P4` and `P0` reach an external audience and `P5` reaches
neither.

The grade is worked out again from the run's bound record and its bundle, never taken from `plan.json`'s
`privacyGrade` alone. Before delivery the engine checks the record as `apply` does: the plan still digests to its
`planDigest`, it is this run directory's plan, and `run-digest.json` names it. It then checks that `receipt.json`
belongs to that plan, by three comparisons (the receipt's `planDigest` is the plan's, its `runDigest` is the digest of
`run-digest.json`, and each stream's `outputDigest` is the component `run-digest.json` records for that expose), and
that the bundle is the plan's (its input digest, worked out as `apply` works it out, is the plan's `inputDigest`).
The grade is then read the way `apply` reads it: what the plan records, clamped for a run that pins a profile (a
recorded `P0` or `P4` is read as `P1`), and weakened by every generator plugin the bundle declares (ADR 0032). The
pin and the plugins are read from the bundle, which `inputDigest` covers. The result goes to the sink with the
stream (`StreamContext.privacy_grade`).

An internal audience is held to that grade. An external audience is held to a grade worked out from the pinned
profile itself, as `ship` works it out, so `--profile` must be given to `run` and to `apply --run-id`, and must be the
profile the Simulation pins (`FLX-3109`, `FLX-3110`). The receipt's writer records it as `profileGrade`, and its
`privacyGrade` is then the weaker of the run's grade and that one, so a receipt never records a better grade than
the profile gives, for either audience. Its `gradeSource` says where the grade comes from: `profile` then, and
`plan` when no profile graded the run, so a grade read from the run's own files alone is not taken for one checked
against the profile. A plan alone never unlocks an external target.

The gate fails closed: a run that pins no profile and declares no plugin has no grade and goes to no Kafka target; a
plan, run digest or receipt that does not check, a bundle that is not the plan's, or a stream handed no grade at all
is refused with `FLX-3512` for every audience, naming what is missing; so is an external target given no profile or
a profile that is not the pinned one (the message names `--profile`), and so is a grade below the audience's
minimum. All of it happens before anything is contacted, and the refusal names the grade, the audience and its
minimum, never a value of the data. Other sinks are not gated: they receive the same rows as before. A column's
`sensitivity` floor stays where ADR 0020 put it, at `plan`, `apply` and `ship`.

#### Threat model

The state directory is writable by whoever runs the engine, so the files of a run are evidence, not authority.

- An internal audience trusts the run's bound record: the plan digest, `run-digest.json`, and the receipt and its
  streams bound to them. Editing the plan's grade, or swapping in another run's receipt and streams, is refused.
- An external audience is re-derived from the pinned profile, which the command must be given. A forged
  `privacyGrade` in the plan does not reach it.
- What stays possible: someone able to rewrite every file of a run directory consistently (plan, run digest, receipt
  and streams) can make a run look like another one. For an external target that still needs the pinned profile to
  grade `P3`.
- A run that pins no profile cannot go to an external audience.

### 3. What the sink reads, and what it touches

The engine also hands each stream's sink the bundle directory and the Simulation's id
(`StreamContext.bundle_directory`, `StreamContext.simulation_id`), only so that the sink can find the stream's
declarations: the contract's keys and Kafka binding, and the Simulation's `history`, `snapshots`, `events` and
`periods` entries. The sink never reads a grade from them; the engine does (section 2). The contract digest of the
header the sink is opened with must be the bundle's, else `FLX-3504`.

The sink connects to the bootstrap servers of its target, the brokers they name, and the registry its `registry`
option names, and to nothing else. A registry URL, a topic or a credential written in the contract is never
contacted: the contract names a subject, and the operator names the registry that holds it. The synthetic data
never goes to the topic the contract names either (section 4).

### 4. Topics

A stream's topic is a prefix and a name. The name is `--sink-opt topic.EXPOSE=NAME`, else the contract's
`binding.location.topic` when the expose is bound to Kafka, else the expose id. The prefix is `topic-prefix`, `sim.`
by default, and it may not be empty, so a synthetic topic never has the name of the topic the contract declares.
The whole name must be a legal Kafka topic name, and two streams of one delivery may not share a topic
(`FLX-3513`). A synthetic topic may not be the topic any expose's contract binding names (`FLX-3513`), and the
`<topic>-value` subject a derived schema is registered under may not be a subject any binding names (`FLX-3515`):
the refusal names both exposes and the option (`topic-prefix` or `topic.EXPOSE`) that gives one of them another
name.

A missing topic is created with the broker's default partitions and replication unless `partitions` and
`replication-factor` say otherwise; a snapshot's topic is created with `cleanup.policy=compact`. An existing topic
is checked first (`FLX-3514`): its `message.timestamp.type` must be `CreateTime`, since `LogAppendTime` would
replace event time with the time of the write, and a snapshot's topic must be compacted.

### 5. Keys and partitions

Every record is keyed by its entity, so each entity's records keep their order in one partition. The entity of a
history's emit and of each projection of it (its snapshot, events and periodic rows) is the history's natural
entity (ADR 0017); the entity of any other expose is its primary entity. `key.EXPOSE=COLUMN[,COLUMN...]` names the
key columns instead. An expose with neither is `FLX-3513`, naming the option. `key-format=string`, the default,
writes a one-column key as its rendered text, as Kafka's `StringSerializer` would; `key-format=json` writes the key
columns as one compact JSON object, the columns in the order `key.EXPOSE` names them, the shape Debezium's JSON
converter gives a key. A key of several columns needs `json`, and a null key value is `FLX-3513`, naming the column
and the row's position.

The producer's partitioner is librdkafka's `murmur2_random`: Java's murmur2 over the key bytes, so a record lands
on the partition a Java producer would choose for the same key bytes and partition count. librdkafka's own default,
`consistent_random`, chooses differently.

### 6. Event time

The record timestamp is the event's time, set explicitly, in milliseconds since 1970 in UTC (a DATE at its
midnight):

| stream | timestamp |
|---|---|
| a history's emit | the version's validity start |
| events | the `date` column (when the change was recorded) |
| snapshot | the validity start of the entity's last version when the snapshot carries it, else the history's `until` |
| periodic rows | the period column |
| any other expose | `timestamp.EXPOSE=COLUMN`, else the contract's `defaultAggTimeDimension`, else its one time dimension |

An expose with no timestamp column is `FLX-3513`, naming the option. Before each record is sent, its timestamp is
checked against the topic's `message.timestamp.before.max.ms` and `message.timestamp.after.max.ms` (KIP-937; the
latter is one hour by default from Kafka 4.0) and against the epoch: a timestamp at or before
1970-01-01T00:00:00Z is refused, since brokers refuse a negative timestamp and a producer reads 0 as "the current
time". A record outside them stops the stream with `FLX-3514`, naming the limit and the remedy: a topic configured
for a backfill, or a run window nearer the present (after the epoch). The record's bytes never move to fit a limit.

### 7. Values: rows, Debezium's envelope and tombstones

A history's events (ADR 0027 section 4) are written in Debezium's envelope:

- `op` is the event's `op` column, `c`, `u` or `d`. An events entry without `op` is `FLX-3513`: nothing else says
  which change a row is.
- `before` and `after` are records of the history's columns. A field comes from the event column the entry's
  `before` or `after` maps to it, or from the event column named like it, which holds the version the event is
  about. `before` is null on a `c`, and holds the key and the mapped previous values on a `u` and the last version
  on a `d`; `after` is null on a `d`.
- `ts_ms` is the event's `date`, and `source` is `{version, connector: "flux", name, ts_ms, snapshot, db, table}`:
  the engine's version, the Simulation's id, the change's instant (`at`, else `date`), the product and the
  history's emit. Every other event column is a field of `source`, as a connector's own fields are, and one named
  like a field `source` already has is `FLX-3513`.
- Each `d` is followed by a tombstone: the same key, a null value and the same timestamp, so a compacted topic drops
  the key.

A snapshot is the table's first load, in the same envelope with `op: r`, `before` null, `after` the row and
`source.snapshot` `true` (`last` on its last record), on its compacted topic. A history's emit, periodic rows and
every other expose are written as their rows: one record per row, the value an object of the row's columns.

When the contract binds an expose to a Kafka topic with a registry subject (`binding.properties.registry`), the
subject's schema decides the value, so the stream is written as its rows against that subject whatever its role.

### 8. Schemas

With `--sink-opt registry=URL`, values go through confluent-kafka's registry serializers:

- An expose whose contract names a subject is serialized against it, in the format `binding.serialization.value`
  names (Avro unless it names JSON), at the version `registry.version` names. The sink never registers a schema
  under a subject the contract names. A field of the subject that no column fills, a column the subject has no
  field for, or a value the field's type cannot hold exactly is `FLX-3515`, found before the first record is sent
  where the schema shows it. A Protobuf subject and a Glue registry are `FLX-3515` in this version.
- Any other stream's schema is derived from its columns (Avro by default, `value-format=json` for JSON Schema) and
  registered under the synthetic topic's `-value` subject in the named registry. The Avro types are those of
  forge's registry derivation: a DATE is `int` with `logicalType: date`, a TIMESTAMP is `long` with
  `timestamp-millis`, a DECIMAL is `bytes` with `logicalType: decimal`; every field is nullable.

Values are converted exactly. A decimal is checked against `decimal(precision, scale)` in a context wide enough for
any value that fits (`decimal(38, s)` included), so only a value that does not fit is refused. An Avro `int` holds
-2^31 to 2^31-1 and a `long` -2^63 to 2^63-1; a value outside the range is `FLX-3515`, naming the field and never
the value.

How the bytes are written does not change what they are. A derived Avro schema is registered once, when the
stream opens, and each value is then written behind the registry's framing (a zero byte and the schema's id), the
bytes confluent-kafka's `AvroSerializer` writes for the same schema and value. The sink's own writer makes them for
the types a stream's columns and a typical contract use (text, integers, booleans, bytes, dates, timestamps,
decimals, nested records and a union with null), with the converter's checks, and fastavro makes them for any other
schema. A subject the
contract names is written the same way when its schema carries no `ruleSet` and references no other schema; a
schema with data-contract rules keeps confluent-kafka's serializer, since the rules run inside it. A derived JSON
Schema is registered once and each value is written as compact JSON behind the same framing, the bytes
`JSONSerializer` writes. It does not validate each value again with `jsonschema`: the value converter, built from
the same schema, already holds every field to the schema's type and nullability and writes no field the schema
does not list. A contract's JSON subject keeps `JSONSerializer` and its validation, since the schema is the
author's.

Without `registry`, a value is the compact JSON of its object with the rendered values (no spaces, text written as
it is, not escaped), which needs no registry to read. The fields come in the order the stream declares them: a
row's columns in the order of its header, an envelope as `before`, `after`, `source`, `op`, `ts_ms`, and a
record inside it in the order of the history's columns. The order is a function of the declarations, so the
bytes are the same at every pace and every `--jobs`, and no sorting of every object's keys (RFC 8785) is paid for
on every record; an expose whose contract names a subject is then `FLX-3515`, since its readers expect
registry framing.

### 9. Exactly once: one transaction per horizon, and progress inside it

The producer is idempotent and transactional: `enable.idempotence` (librdkafka leaves it off by default) and a
`transactional.id` stable for the run, the stream and the topic, so a retried delivery fences an earlier one and
aborts what it left open. The producer is opened before the stream's progress is read, so a producer of an earlier
delivery is fenced first and nothing it still holds can commit after the read; a stream found complete closes the
producer again and sends nothing. A stream unpaced (`pace=max`) is one transaction, the whole horizon, committed only
when every row arrived and every record was acknowledged, and aborted otherwise (the amendment of 2026-12-18 below
makes it commit in parts by default).

A transaction is bounded by `transaction-timeout=SECONDS` (900 by default, Kafka's default for the brokers'
`transaction.max.timeout.ms`; at least 1, the producer's minimum of 1000 ms), which is the producer's
`transaction.timeout.ms` and no longer depends on `timeout`.
A brokers' setting below it fails the producer's `init_transactions` with `FLX-3505`, naming both
`transaction-timeout` and `transaction.max.timeout.ms`. An unpaced stream that is not given `commit-every` must fit in
its one transaction: when the open transaction reaches 90% of `transaction-timeout` (checked every 1,024 records and
before the commit flushes) it is aborted and the stream refused with `FLX-3514`, nothing committed, naming
`transaction-timeout`, the brokers' setting and `commit-every=SECONDS`. With `commit-every`, an unpaced stream also
commits every that many seconds (the age is checked every 1,024 records), each commit recording its progress as a
paced stream's does, so resume and exactly once hold. A `commit-every` above a third of `transaction-timeout` is
`FLX-3504`.

Each transaction also commits the stream's progress, the pattern Kafka Connect's exactly-once source support uses
(KIP-618): an offset under a consumer group named like the `transactional.id`, on partition 0 of the topic, whose
value and metadata count the records sent, the order they were sent in, and whether the stream is complete. The
offset commits with the records or not at all. A delivery that starts reads it: a complete stream is not sent again,
and a partial one resumes after its last committed record. A read-committed consumer (`isolation.level` is
`read_committed` by default in librdkafka and `read_uncommitted` in Java) sees each record exactly once, across a
failure, a forced abort and a second delivery of the same run.

The brokers drop that progress: it is a memberless group's committed offset, and the brokers expire it after
`offsets.retention.minutes` (7 days by default). Without it a re-run would send every finished stream again, resend
the committed part of an unfinished one, and lose the fingerprint guard below, so the run keeps a record of its own in
`sink-receipts.json`. It holds the receipt of each stream delivered and, after every commit the brokers take (each
part of a stream sent in parts with `commit-every` or a pace, and the last commit of any stream), a receipt of the
stream so far under `progress`, counting the records committed; the sink hands that receipt to the engine
(`StreamContext.record_committed`) once the brokers have committed, and the stream's own receipt replaces every such
entry of that stream on that cluster when it lands. The engine hands each stream what the record
holds for it (`StreamContext.delivered` and `StreamContext.committed`; only the sink that needs them reads them). When
the stream's topic is already there, the brokers hold no progress for the stream and an entry of the same sink and
topic counts records sent, skipped or committed there, on the same cluster, the stream is refused with `FLX-3514`
before anything is sent. A topic the delivery has to create holds nothing to duplicate, so a cluster made again under
the id it had (a fixed `CLUSTER_ID`, a recreated compose cluster) is delivered to. An entry is about
the same cluster when it names the cluster id the brokers name (`clusterId`), however the target was written; when the
entry or the brokers name none, when it names the same target. The message says the brokers no longer hold the
progress, that sending again would duplicate what reached the topic, and the two ways to do that on purpose: another
`topic-prefix`, or removing that stream's entry from `sink-receipts.json`. The bounds that remain: without the local
record (another machine, or a removed run directory) a re-send after the retention duplicates, and a part is recorded
just after the brokers commit it, so a delivery stopped between the two leaves that last part out of the record.
Every write of the record (a receipt, a part) holds an advisory lock across its read, change and write: `fcntl.flock`
on the run directory, or `msvcrt.locking` on a lock file beside it where there is no `fcntl`. Two deliveries of one
run, to two targets say, therefore keep each other's entries.

The progress also records a fingerprint (16 hex digits of a digest) of the settings that decide a record's bytes
beside its row: the key columns and the key format, the event-time column and its default, and the value form
(plain JSON, or the registry's value format, subject and a contract subject's pinned version, never the schema id).
A stream found complete or partial under another fingerprint is refused with
`FLX-3504`, since resuming or skipping it would mix two shapes in one topic: deliver it to another topic
(`topic-prefix` or `topic.EXPOSE`), or delete the topic and the consumer group.

The producer's batching suits the stream. An unpaced stream waits up to 20 ms to fill a batch of up to 100,000
records and queues up to a million, so the brokers are sent few, large requests; a paced stream keeps librdkafka's
5 ms, so a record is not held back from its time. `compression=none|gzip|snappy|lz4|zstd` sets the codec of the
batches (`lz4` by default) and is recorded in the receipt. The producer drains its delivery reports once for every
1,000 records, and waits 50 ms and tries again when its queue is full.

### 10. Pacing outside the digest

`pace=max` (the default) sends as fast as the brokers take, in the stream's order. `pace=realtime` and `pace=xN` (N a
number of at least 0.001, `x2` twice as fast as real time) hold the stream until its last row, put its records in
event-time order while keeping each entity's order, and send each one when the wall clock, counted from the first
record, reaches its offset from the first event time divided by N. A paced stream commits a transaction at least every
`commit-every` seconds (1 by default; an unpaced stream commits only when `commit-every` is given) and before every
wait longer than that, so read-committed consumers see the records as they are sent, and each transaction carries the
progress of section 9. A delivery resumes only in the order it began: a paced delivery and an unpaced one of the same
stream do not mix (`FLX-3504`). Keys, values, timestamps and headers are the same at every pace and every `--jobs`:
pacing chooses when a record is sent, never what it holds. A paced stream is held in memory until its last row, so one
whose serialized keys and values pass 1 GiB is refused with `FLX-3504` before anything is sent, pointing to
`pace=max`.

### 11. Headers and the receipt

Every record carries headers that label it synthetic and name its stream: `flux.synthetic: true`, `flux.run-id`,
`flux.expose`, `flux.output-digest` and `flux.row`, the row's position in the stream. The receipt names the topic,
its partition count, the shape (`debezium` or `row`), the value format and subject, the key format, the pace, the
compression, the transactions, the records sent and skipped as already delivered, the audience, the grade and, when
the command was given the pinned profile, the grade worked out from it (`profileGrade`); the grade is then the weaker
of the run's and that one, and `gradeSource` says which it was held to (`profile` or `plan`). A stream that stopped
after committing part of itself has, under `progress` instead, a receipt of the stream so far that counts the records
`committed`. Neither holds a credential.

### 12. Credentials and options

A credential is never an option (`FLX-3508`) and never part of the target. SASL credentials come from the environment
variables `sasl-username-env` and `sasl-password-env` name, with `security-protocol` and `sasl-mechanism` (`OAUTHBEARER` is in the amendment of 2026-12-20; `PLAIN`,
`SCRAM-SHA-256` or `SCRAM-SHA-512`); the registry's basic credentials come from the variable `registry-auth-env`
names, as `USER:PASSWORD`. A credential is sent only over TLS (`SASL_SSL`, an `https` registry), except a SASL
credential to brokers that are all this machine's loopback addresses. The registry's credential never goes in clear:
with `registry-auth-env`, every registry URL must be `https` (`FLX-3504`), because the registry client follows the
environment's proxies (`HTTP_PROXY`, `ALL_PROXY`) and would send the `Authorization` header to a proxy in clear even
for a registry on this machine. An `http` registry, on this machine or another, is allowed only without credentials.
`ssl-ca-location` and `registry-ca-location` name certificate files. A credential over `SASL_PLAINTEXT`, allowed only
on this machine, needs `sasl-mechanism=SCRAM-SHA-256` or `SCRAM-SHA-512`: `PLAIN` sends the password itself and is
`FLX-3504`, as is a `transaction-timeout` below 1 second or above 2147483 seconds (librdkafka takes 1000 ms to an
int32 of milliseconds). When a
credential goes over `SASL_PLAINTEXT` on this machine, the first request of every client reads the brokers the cluster
advertises (the admin client's metadata, the producer's before `init_transactions` and the progress consumer's before
its read), and one that is not a loopback address is `FLX-3504` once that metadata is read (the amendment of 2026-12-20 says what that does and does not stop). A name is this machine
only when it resolves and every address it resolves to is loopback (an IPv4-mapped IPv6 address counts by its IPv4
address; `0.0.0.0` and a name that does not resolve are not loopback; `localhost` is not trusted by its spelling): the
bootstrap servers may be local while the brokers they name are not, and `SASL_PLAINTEXT` does not encrypt the login.
`registry` may name several URLs, separated by commas, as the registry client fails over between them; each is checked
by the same rules, and with `registry-auth-env` every one must be `https`. The registry client carries the `timeout`
option, is opened when a stream needs it and closed when that stream's delivery ends, and every client is told not to
send the brokers metrics of its own (`enable.metrics.push` off, KIP-714). A missing variable is `FLX-3504`, naming the
variable and never a value, and an error a library raises is scrubbed of every credential before it is shown.
librdkafka's log goes to the `flux_engine.sinks.kafka` logger, never to the terminal directly.

The options are `audience`, `registry`, `registry-auth-env`, `registry-ca-location` (the options of a bearer token and a client certificate are in the amendment of 2026-12-20), `topic-prefix`,
`topic.EXPOSE`, `key.EXPOSE`, `key-format`, `timestamp.EXPOSE`, `value-format`, `pace`, `commit-every`,
`transaction-timeout`, `compression`, `partitions`, `replication-factor`, `timeout`, `security-protocol`,
`sasl-mechanism`, `sasl-username-env`, `sasl-password-env` and `ssl-ca-location`. Their numbers are bounded, each
refusal `FLX-3504` naming the option and the limit: `partitions` at most 2147483647, `replication-factor` at most
32767, `pace=xN` with N at least 0.001, `commit-every` at least 0.1 seconds, `timeout` at most 3600 seconds and
`transaction-timeout` from 1 to 2147483 seconds. librdkafka's log lines go through the same scrubber as an error.

Metadata that is not yet settled is waited out, up to `timeout`: a retriable error on a topic or a partition (a leader
not yet elected) and a topic the configuration read does not yet know right after it was created. A flush that still
holds unacknowledged records is repeated while their number falls, and is a failure only after a whole `timeout`
with no progress. A progress read that a partition error answers is `FLX-3505`, never "no progress".

## Consequences

- The engine's bytes and digests do not change: the sink reads the rows the digest covers and adds nothing to them.
- A run's privacy grade, worked out from its bound record and bundle, travels with its streams, so a stream for
  outside readers is refused before it leaves, and a run that pins no profile and declares no plugin is not streamed
  to Kafka at all. An external target needs `--profile`.
- Kafka consumers read synthetic records with the keys, partitions, timestamps, schemas and change-data-capture
  shape of the real topics, and can tell them apart by their headers and their topic's prefix.
- A paced stream is held in memory until its last row arrives.
- Streams are delivered one after another, so pacing orders records within a stream, not across streams.

## What would change this decision

- A Protobuf subject or a Glue registry asked for by a real deployment.
- A need to interleave several topics in one event-time order, which needs the deliver stage to hand the sink every
  stream at once.
- A consumer that needs Debezium's connector-specific `source` fields, which the sink would fill from the bundle.

## Prior art

- confluent-kafka-python 2.16.2 and librdkafka 2.16.0 (Apache-2.0, BSD-2-Clause): idempotence off by default,
  `consistent_random` by default, `murmur2_random` for Java's partitioning, explicit timestamps, transactions and
  `send_offsets_to_transaction`, and the registry serializers this sink uses.
- fastavro 1.13 (MIT): the Avro writer confluent-kafka's `AvroSerializer` calls for each record. The sink calls it
  directly behind the registry's framing once the schema's id is known, and writes the common types itself, with the
  same bytes; the tests compare both with fastavro's.
- KIP-618 (Kafka Connect exactly-once source support): records and their source progress in one transaction, and
  fencing by a stable `transactional.id`.
- KIP-937 and KIP-1030: the `message.timestamp.before.max.ms` and `after.max.ms` limits, and their defaults.
- Debezium: the change event envelope (`before`, `after`, `source`, `op`, `ts_ms`), `op` values `c`, `u`, `d` and
  `r`, `source.snapshot` values `true`, `last` and `false`, and a tombstone after a delete.
- Karapace 6.2.4 (Apache-2.0): a registry with Confluent's REST API, which the integration tests run.
- ShadowTraffic's per-key state machines produce CDC-shaped streams too; here the changes come from declared
  histories instead.

## Amendment of 2026-11-29: a clone's progress lives on a compacted topic

Section 9 keeps a run's progress in a consumer group offset, which brokers drop after seven days, too short for a clone
that pauses. A living clone ([ADR 0043](./0043-a-living-clone-runs-a-world-forward-on-a-clock.md)) writes, in each
segment's transaction, a progress record `{tick, record, head}` with section 9's settings fingerprint, keyed by its clone
id, to a compacted topic of the clone's own, with one `transactional.id` per clone and target. Resume opens the
producer, which fences any earlier one, before it reads that record, and refuses a head or fingerprint that differs
from its own. `fluxsim run --sink kafka:` keeps section 9 exactly: the group
offset and `sink-receipts.json`, no new topic and no new rights. A clone needs the right to create its own compacted
topic, or a topic named by an option, with Write granted to the clone's principal only. The audience gate and the secret handling of this record apply to a clone's streams
unchanged.

## Amendment of 2026-12-17: a topic keeps the stream it was sent

Section 4 created a missing topic with the brokers' default retention and read no retention on an existing one.
Brokers delete by record time: a log segment goes once the latest timestamp in it is older than `retention.ms`, at
the next retention check. Section 6 writes event time, and a simulated history is usually older than the default
seven days, so a delivery was committed in full and then deleted. On Apache Kafka 4.4.0, with the retention check
every 5 seconds, 1,000 committed records with a 2024 timestamp read back 1,000 right after the commit and 0 a minute
later on a topic with the default retention; with `retention.ms=-1` all 1,000 stayed. A `retention.bytes` limit drops
a partition's oldest records the same way once its log outgrows the limit.

A topic the sink creates now keeps every record: `retention.ms=-1` and `retention.bytes=-1`, beside section 4's
`partitions`, `replication-factor` and compaction. The option `retention` (`forever`, the default, or a number of
seconds, at least 7200 and at most 9007199254740) sets `retention.ms` instead, for a topic meant to forget; it shapes
only a topic the sink creates, and a stream it then refuses leaves that topic behind, empty. The sink's clients also set `allow.auto.create.topics=false`: a producer or admin client that asks for a topic's metadata makes brokers that allow auto-creation create it with their defaults, before the sink can create it with its own configuration. Both values are read on every topic with the others section 4 checks, and a topic
whose cleanup policy deletes (`delete`, alone or with `compact`) is held to them (`FLX-3514`):

- a `retention.bytes` limit is refused when the topic is checked, before a producer opens, since a stream is read
  row by row and its size is not known before it is sent;
- a `retention.ms` limit stops the stream before the first record with less than an hour of it left, read against
  the wall clock like section 6's limits: the brokers check every 5 minutes by default, and their clocks and the
  sink's may differ, so a record just inside the limit would be gone soon after the commit. An unpaced stream in one
  transaction is aborted with nothing committed; parts that `commit-every` committed earlier hold only records inside the limit. Rows are not in event-time order and the sink sees them one at a time, so the first record past the limit can come late in the stream; no record past it is ever sent. A
  paced stream is held whole until its last row (section 10), so its oldest record is checked, with every limit of
  section 6, before the first wait.

A compacted topic without `delete` deletes nothing by time or size and is not held to either value. A topic that
reports neither (a stand-in broker) is not refused, and the sink logs a warning that it could not check it. A record
inside a topic's `retention.ms` still goes when it ages past it, as the topic's owner chose; the sink refuses only
what the brokers would delete within the hour, and what it cannot show to fit. The refusal names the topic, the limit and the remedies: lift the limit, choose another topic with
`topic.EXPOSE`, or run a window nearer the present. Nothing about the records' bytes, keys or timestamps changes,
and no digest moves.

## Amendment of 2026-12-17: three replicas on three brokers

Section 4 created a missing topic with the brokers' default replication, which is one replica unless the cluster says
otherwise (`default.replication.factor`), and read neither the replication of an existing topic nor its
`min.insync.replicas`. The producer is idempotent, so it waits for every replica in sync (`acks=all`), but with one
replica, or with `min.insync.replicas=1`, a committed transaction lives on one broker's disk, and a broker that fails
loses it after section 9 has recorded it as delivered.

The adapter now reads the fewest replicas any partition of a topic has from the metadata it already reads, and
`min.insync.replicas` with section 4's other values, and it keeps the number of brokers that metadata names, as it
keeps the cluster's id. On a cluster of three brokers or more:

- a topic the sink creates gets `replication-factor` 3, or the option when it is larger, and
  `min.insync.replicas=2`; a `replication-factor` below 3 is `FLX-3504` before the topic is created;
- a topic with fewer than three replicas of a partition, or a `min.insync.replicas` below 2, is `FLX-3514` when it is
  checked, before a producer opens, naming the topic and the value.

A cluster of one or two brokers cannot hold three replicas, so there the sink creates topics as before and checks
neither value; a run against one broker, as in the tests and the how-to's sketch, is unchanged. A topic that reports
neither value (a stand-in broker) is not held to them. Nothing about the records, the receipts or any digest changes.

## Amendment of 2026-12-18: a transaction commits every twenty seconds, times out in sixty, and its errors are classed

Section 9 made an unpaced stream one transaction, bounded by a `transaction-timeout` of 900 seconds. Two things follow
from that. A producer that is killed holds back every read-committed consumer of its topic until the brokers abort its
transaction, up to 15 minutes. And a stream that outgrows the transaction is refused after the work is done.

- `transaction-timeout` is 60 seconds by default, so a reader waits at most that, plus the brokers' sweep for
  transactions past it, for a dead producer.
- An unpaced stream commits every `commit-every` seconds as it goes, by default a third of `transaction-timeout`, at
  most 30 (20 at the default timeout): the rule that keeps a commit's two thirds of the timeout. Each commit records
  the progress as section 9 describes, so resume and exactly once hold, and a stream that finishes inside the interval
  is one transaction, as before. `commit-every=never` keeps the one transaction, and the refusal at 90% of the timeout,
  for a stream that must be seen whole or not at all. It is `FLX-3504` for a paced stream.
- The client's errors in a transaction are sorted as librdkafka's transactional API sorts them, and the adapter acts on
  the class: a retriable error is answered by calling again (three calls in all); an error that requires abort aborts
  the transaction at once, so nothing of it is visible and a new delivery resumes after the last commit; a fatal error
  ends the producer, which is neither used again nor asked to abort. The `FLX-3505` message names the class and what a
  new delivery will do. An error of the transactional calls that the client puts in none of the three is treated as fatal, as librdkafka advises; one that is not the client's (a flush that timed out) is shown as before, and the stream's close aborts.

A delivery that commits in parts shows a reader a stream in parts, and a refusal part-way leaves what was committed (the
resume skips it). No record's bytes, keys or timestamps change, and no digest moves.

## Amendment of 2026-12-20: the addresses a local login is given

Section 12 judges a target's names by what they resolve to when the options are read, and the client library resolves
them again when it connects. A name that answers differently the second time would take the login to another address.

- Each client is now given, as its bootstrap servers, the loopback addresses the names resolve to when it is built, and a
  name that then resolves to anything else, or to nothing, is `FLX-3504`. Addresses written as literals are kept, and
  the addresses are masked in an error or a log line like the target.
- The check of the brokers a cluster advertises is unchanged, and its message now says when it runs. It reads the
  cluster's metadata when a client opens, which comes after the client library has begun to log in to the brokers that
  metadata names, so it stops the run and cannot stop the first exchange with a broker it refuses. It does not look
  again at brokers the cluster names later, or at a name that answers differently later. Over `SASL_PLAINTEXT` that exchange is
  SCRAM, since `PLAIN` is refused there, and it does not carry the password. A cluster the operator does not run is
  reached with `SASL_SSL`.
- This was measured against a broker that advertised a host that was not this machine, with a proxy at that host
  counting what reached it: the connection arrived a few milliseconds before the check raised.

Nothing about the records, the receipts or any digest changes.

## Amendment of 2026-12-20: a bearer token, a client certificate and a registry token

Section 12 let the sink log in with a user and a password, and named OAuth credentials among the things that would
change the decision. Brokers behind an identity provider, or that ask for a client certificate, were refused. Three
ways in are added. Every secret is still the value of an environment variable that an option names (never an option,
`FLX-3508`), goes only over TLS, and is scrubbed from every error and log line (a secret of three characters or more, as
before).

- **`sasl-mechanism=OAUTHBEARER`** is the client library's own OIDC login (`sasl.oauthbearer.method=oidc`): the OAuth
  2.0 client credentials grant, for which the library asks the issuer's token endpoint, keeps the token and asks again
  before it expires. The options are `oauth-client-id-env` and `oauth-client-secret-env` (the variables the client's
  id and secret are in), `oauth-endpoint` (an `https` URL with no user information, query or fragment), `oauth-scope`
  (scope names of letters, digits and `. _ : / -` joined by single spaces: the library puts the scope into the token
  request as it is given, so the sink sends each space as `%20` and refuses a character a form gives a meaning) and
  `oauth-ca-location` (a file or a directory of authorities for the issuer's certificate, `https.ca.location`; the
  system's without it). The protocol is `SASL_SSL` and nothing else, on this machine too: whoever sees a bearer token can replay it, so
  the loopback exception for a password does not apply (`FLX-3504`). It is not given with the user and the password
  options. The sink never reads, stores or logs a token, and the library's checks of the issuer's and the brokers'
  certificates stay at their defaults.
- **Mutual TLS** is `mtls-certificate-location` and `mtls-key-location` (PEM files, given together) and
  `mtls-key-password-env` (the variable of the key's passphrase), with `SSL`, which is the protocol when no SASL option
  is given, or `SASL_SSL`. The files are looked at when a stream starts, and a missing one is `FLX-3504` that names its
  option and never its path. The key is opened there too, so an encrypted key with no passphrase, a wrong passphrase or
  a file that is no PEM private key is `FLX-3504` naming the option, and never the passphrase.
- **The registry** takes `registry-token-env`, a bearer token sent as `Authorization: Bearer TOKEN`, and
  `registry-certificate-location`, `registry-key-location` and `registry-key-password-env`, a client certificate. Each
  needs every registry URL to be `https`, for the reason section 12 gives for `registry-auth-env`, and the token and
  `registry-auth-env` are not given together. A token is one run of the characters RFC 6750 allows (letters, digits, `- . _ ~ + /`, and `=` at the end), so a space or a line
  break cannot end the header's value. The registry client's own bearer mode is Confluent Cloud's: it requires the
  `target-sr-cluster` header of a logical cluster and sends it with every request, which another registry has no use
  for. The token is set as a default header of the client's HTTP session instead. The sink does not fetch a token for
  the registry; a deployment that needs that, or a registry that signs in with the client credentials grant, passes a
  token it fetched.

Nothing about the records, the receipts or any digest changes.

Prior art for this amendment: librdkafka 2.16's `sasl.oauthbearer.*`, `https.ca.location`, `ssl.certificate.location`
and `ssl.key.*` settings (BSD-2-Clause); KIP-768 (the OIDC login the Java client and the brokers share); KIP-887's
`EnvVarConfigProvider`, for secrets that come from the environment.

## Amendment of 2026-12-22: compaction, one partition, and lineage headers

Three options, one refusal and one rule for `retention`, each about what a topic keeps or what a record says. A delivery that sets none of the
options writes the same records, receipts and settings fingerprints as before.

**A keyed entity stream may be compacted.** `--sink-opt compact.EXPOSE=true` writes the stream of `EXPOSE` to a
compacted topic: a topic the sink creates gets `cleanup.policy=compact` beside `retention.ms=-1` and
`retention.bytes=-1`, as a snapshot's topic does, and an existing one must compact (`compact`, alone or with `delete`),
else `FLX-3514`. Apache Kafka's log compaction keeps the latest value of each key, so the option is for a stream that
holds one value per key: a table keyed by its whole primary entity, which is the default key of a table whose primary
entity is one column, or a `key.EXPOSE` that names exactly its primary columns (with `key-format=json` for more than
one). It is refused (`FLX-3504`) for an event history (`history`,
`events`, `periods`), where compaction would keep only each entity's last event and delete the rest of the stream, and
for a table keyed by other columns, whose repeated keys would keep only their last row. On a snapshot it changes
nothing. The receipt of such a stream says `cleanupPolicy`.

**Compaction meets the 2026-12-17 rule this way.** A topic that compacts and deletes (`compact,delete`, KIP-71) is
held to its `retention.ms` and `retention.bytes` as that amendment holds any deleting topic. A topic that only compacts
deletes nothing by time or size. Neither shortens a stream that holds one value per key. Two cases needed a rule:

- **`retention` applies to a topic that deletes.** The option is given for the whole delivery, and a delivery may hold
  compacted entity tables beside event histories kept for a time. A compacted topic the sink creates (a snapshot's, or
  one `compact.EXPOSE` names) gets `cleanup.policy=compact`, `retention.ms=-1` and `retention.bytes=-1` whatever
  `retention` says. Before, a snapshot's topic was made with the option's `retention.ms`, which a compact-only topic
  ignores, so the option did nothing there and nothing said so. Now a warning names each compacted topic the option was
  not applied to, and when `retention` is given each receipt says it under `retention`: the option's milliseconds, the
  topic's `retention.ms`, and whether the topic holds the option's value (`applied`: a topic that deletes and keeps
  that `retention.ms`, made by this delivery or by an earlier attempt of it). A topic that deletes keeps the 2026-12-17 behaviour and its checks.
- **A stream compaction would shorten, on a compacted topic,** is `FLX-3514` before anything is sent: an existing topic
  whose `cleanup.policy` includes `compact` keeps only each key's last value, so an event history (`history`,
  `events`, `periods`) would keep only each entity's last event, and a table not keyed by its whole primary entity
  only the last row of each repeated key. A living clone's topics are held to it too.

**A large stream on one partition is logged.** A stream of `LARGE_STREAM_ROWS` (1,000,000) rows or more on a topic of
one partition is a warning on the `flux_engine.sinks.kafka` logger: one consumer of a group then reads all of it. The
line names the topic and the remedies (`partitions=N` for a topic the sink creates; adding partitions to an existing
topic moves keys to other partitions). It refuses nothing and changes no byte the sink writes. A partition count has no
one right value; Confluent's guidance has many users settle on 12 to 24 a topic and names no fixed throughput of one.

**Records may name the run's lineage.** `--sink-opt lineage-headers=true` adds four headers to each record, before
`flux.row`: `flux.lineage.job-namespace` (`flux://` and the Simulation's id) and `flux.lineage.job-name` (that id), and
`flux.lineage.dataset-namespace` and `flux.lineage.dataset-name`, the expose's dataset. They are the names the run's own
OpenLineage event gives, so a consumer can join a record to that event. The dataset comes from the engine's dataset
naming, which never holds a credential the binding's location carries, and each value is checked again when the header
is made: one that holds a credential, or is empty, is left out. The dataset names the contract's own binding, its real
host and topic, so the option is refused for `audience=external` (`FLX-3504`). The settings fingerprint names the
option when it is set, so a delivery is not resumed with records of the other kind, and a living clone's records carry
the same headers.

Prior art for this amendment: Apache Kafka's log compaction and KIP-71 (`compact,delete`); the CloudEvents Kafka
protocol binding, which carries an event's attributes as headers under one prefix (`ce_`), as the sink carries its own
under `flux.`; OpenLineage's naming of jobs and datasets, whose Kafka transport keys its own messages by the job and
run but defines no record headers.

## Amendment of 2026-12-23: a compacted topic takes only a key that cannot repeat

The amendment of 2026-12-22 left two ways to lose rows to compaction with no message.

**A snapshot's key.** Its topic is always compacted, and its key was not looked at, so `key.EXPOSE` on a column whose values
repeat kept one record of each value. A snapshot has one row per entity of its history, so its key must now hold every
column of that entity, alone or with more columns. Any other key is `FLX-3504`, and the message names the key to use. A
snapshot that lacks one of those columns is told that it needs it.

**A table of the scenario's rows.** The engine lays a primary entity out unique in the rows it generates, from a fidelity
block or with a generator plugin, and refuses a reference expose whose keys repeat. A table that declares none of the
three takes its rows from the scenario, one for each moment, and nothing checks their keys: a subscriber with two moments
has two rows. Such a table is refused on a compacted topic whatever its key.

**Why not every key a contract declares unique.** A contract's `unique` entity is a claim about the owner's data. The
engine does not hold every row to it: a history's version carries a unique foreign key over, a history writes its own validity
columns, and a snapshot copies both. The check rests on what cannot repeat by construction, and is stricter than
needed for some keys that happen not to.

**When.** `FLX-3504` stops a delivery before anything is sent. `FLX-3514`, for an existing topic that compacts, comes as the
stream's own topic is checked: no record of that stream is sent, but the streams of a run are sent one after another,
and an earlier one may have been delivered. Every stream still accepted keeps its bytes.

## Amendment of 2026-12-25: a stream's times are checked before its first record

The amendment of 2026-12-17 stopped a stream at the first record past the topic's `retention.ms`. No record past it was
ever sent, but an unpaced stream commits as it goes (`commit-every`, 20 seconds by default) and its rows are not in
event-time order, so a record that came late could stop a stream whose first parts were already on the topic. A paced
stream was checked for its oldest record alone, at the time of the first one: slower than real time, a record that was
inside the limit then could be outside it when its turn came. The timestamp limits of section 6 had both gaps too.

**An unpaced stream** has every event time still to send checked against the wall clock before its first record. The
caller gives the sink a way to read the rows once more (`StreamContext.read_again`), and the sink reads only the event
times, after it knows how much of the stream an earlier delivery committed. It does so when the topic has a limit on
time. From Kafka 4.0 nearly every topic has one: `message.timestamp.after.max.ms` is an hour unless the topic says
otherwise. A caller that cannot read the rows again gives `None`, and its stream is checked as before. So is a stream on
a topic with no limit on time, where only a time at or before 1970-01-01T00:00:00Z is refused.

**A paced stream** is held whole before it is sent, so each record is checked at the time the pace will send it, before
the first wait.

**The refusal** is `FLX-3514` as before. It adds that nothing of the stream was sent, or how many of its records the topic
holds from an earlier delivery.

**What is still possible.** The check holds for the moment it is made. Each record is checked again when it is sent, so
one that grew too old meanwhile is still not sent, and the parts committed before it stay on the topic. That takes a
send that uses up what a record had left beyond the hour, or a machine that slept during it. A run's streams are sent one
after another, so an earlier stream may have been delivered when a later one is refused. Nothing about the records'
bytes, keys or timestamps changes, and no digest moves.
